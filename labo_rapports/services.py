"""Règles des rapports en grille : critères, calculs, conformité, relevé paramètres x échantillons, report vers les résultats d'essai."""
import re
from decimal import Decimal

from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from labo_fiches import moteur
from qualite.models import ResultatEssai

from .models import ColonneReleve, LigneModele, LigneReleve, ModeleRapport, Releve, Signataire

CHAMPS_LIGNE = ("code", "libelle", "unite", "methode", "critere_texte", "critere_type", "critere_min", "critere_max", "accredite", "secondaire", "decimales",
                "mode", "entrees", "formule", "parametre_id", "ordre")
CODE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def _err(message, champ="detail"):
    return ValidationError({champ: message})


def _dec(v):
    if v in (None, ""):
        return None
    try:
        return moteur.nombre(v)
    except moteur.ErreurCalcul:
        raise _err(f"« {v} » n'est pas un nombre.")


# ---------------------------------------------------------------- Critères d'acceptation
def lire_critere(texte):
    """« ≤15 » -> MAX 15 ; « ≥ 2 » -> MIN ; « 6,5-8,5 » -> PLAGE ; « Pas de critère » ou vide -> AUCUN ; autre -> TEXTE (imprimé, non évalué)."""
    t = (texte or "").strip().replace(",", ".").replace(" ", "")
    if not t or "pasdecri" in t.lower():
        return "AUCUN", None, None
    m = re.fullmatch(r"(?:≤|<=|<)(-?\d+(?:\.\d+)?)", t)
    if m:
        return "MAX", None, Decimal(m.group(1))  # (type, minimum, maximum)
    m = re.fullmatch(r"(?:≥|>=|>)(-?\d+(?:\.\d+)?)", t)
    if m:
        return "MIN", Decimal(m.group(1)), None
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)[-–à](-?\d+(?:\.\d+)?)", t)
    if m:
        a, b = Decimal(m.group(1)), Decimal(m.group(2))
        return "PLAGE", min(a, b), max(a, b)
    return "TEXTE", None, None


def conformite(valeur, ligne):
    """True / False / None (sans objet ou non évaluable). « <2 » (sous la limite de quantification) est conforme à un maximum supérieur ou égal."""
    if ligne.critere_type in ("AUCUN", "TEXTE") or valeur in (None, ""):
        return None
    s = str(valeur).strip().replace(",", ".").replace(" ", "")
    inferieur = s.startswith("<")
    try:
        v = Decimal(s.lstrip("<>≤≥"))
    except Exception:  # noqa: BLE001 - valeur qualitative
        return None
    mn, mx = ligne.critere_min, ligne.critere_max
    if inferieur:
        return True if ligne.critere_type == "MAX" and mx is not None and v <= mx else None
    if ligne.critere_type == "MAX":
        return v <= mx if mx is not None else None
    if ligne.critere_type == "MIN":
        return v >= mn if mn is not None else None
    if mn is None or mx is None:
        return None
    return mn <= v <= mx


# ---------------------------------------------------------------- Lignes (modèle et relevé)
def _nettoyer_ligne(data, existants, ligne=None):
    """Contrôle et normalise les champs d'une ligne ; `existants` : codes déjà pris dans le modèle ou le relevé."""
    out = {}
    for champ in CHAMPS_LIGNE:
        cle = "parametre" if champ == "parametre_id" else champ
        if cle in data:
            out[champ] = data[cle]
    if "code" in out:
        out["code"] = str(out["code"] or "").strip().lower()
        if not CODE.match(out["code"]):
            raise _err("Code invalide : minuscules, chiffres et _, commençant par une lettre (ex. ph, conductivite_25).", "code")
        if out["code"] in existants and (ligne is None or ligne.code != out["code"]):
            raise _err(f"Le code « {out['code']} » est déjà utilisé.", "code")
    if "libelle" in out and not str(out["libelle"] or "").strip():
        raise _err("Libellé obligatoire.", "libelle")
    if "critere_texte" in out and "critere_type" not in out:
        out["critere_type"], out["critere_min"], out["critere_max"] = lire_critere(out["critere_texte"])
    for champ in ("critere_min", "critere_max"):
        if champ in out:
            out[champ] = _dec(out[champ])
    if out.get("critere_type") and out["critere_type"] not in dict(LigneModele._meta.get_field("critere_type").choices):
        raise _err("Type de critère inconnu.", "critere_type")
    if "decimales" in out:
        out["decimales"] = None if out["decimales"] in (None, "") else int(out["decimales"])
        if out["decimales"] is not None and not 0 <= out["decimales"] <= 12:
            raise _err("Décimales entre 0 et 12.", "decimales")
    if "entrees" in out:
        propres, vus = [], set()
        for e in out["entrees"] or []:
            c = str(e.get("code") or "").strip().lower()
            if not CODE.match(c) or c in vus:
                raise _err(f"Code de valeur brute invalide ou en double : « {c} ».", "entrees")
            vus.add(c)
            propres.append({"code": c, "libelle": str(e.get("libelle") or c).strip()[:120], "unite": str(e.get("unite") or "").strip()[:30]})
        out["entrees"] = propres
    if "parametre_id" in out:
        out["parametre_id"] = out["parametre_id"] or None
    return out


def verifier_formules(lignes):
    """Formules : syntaxe, références connues (codes de lignes et valeurs brutes de la ligne), pas de boucle."""
    codes = {l.code for l in lignes}
    formules = {}
    for l in lignes:
        if l.mode != "CALCUL":
            continue
        if not l.formule.strip():
            raise _err(f"« {l.libelle} » : formule obligatoire pour une valeur calculée.", "formule")
        try:
            refs = moteur.references(l.formule)
        except moteur.ErreurFormule as e:
            raise _err(f"« {l.libelle} » : {e}", "formule")
        propres = {e["code"] for e in l.entrees}
        inconnues = sorted(r for r in refs if r not in codes and r not in propres)
        if inconnues:
            raise _err(f"« {l.libelle} » : {', '.join(inconnues)} n'est ni une valeur brute de la ligne ni le code d'un autre paramètre.", "formule")
        formules[l.code] = " + ".join(sorted(r for r in refs if r in codes and r not in propres)) or "0"
    try:
        moteur.ordre_calcul(formules)
    except moteur.ErreurFormule as e:
        raise _err(str(e), "formule")


# ---------------------------------------------------------------- Modèle de rapport du service
def modele_du_service(service):
    return ModeleRapport.objects.filter(service=service).first()


def maj_modele(m, user, data):
    for champ in ("titre", "code_document", "version", "reference_criteres", "notes", "conclusion_generale"):
        if champ in data:
            setattr(m, champ, data[champ] or "")
    for champ in ("date_creation", "date_revision"):
        if champ in data:
            setattr(m, champ, data[champ] or None)
    if "colonnes_par_page" in data:
        n = int(data["colonnes_par_page"] or 4)
        if not 1 <= n <= 8:
            raise _err("Entre 1 et 8 échantillons par page.", "colonnes_par_page")
        m.colonnes_par_page = n
    m.modifie_par = user
    m.save()
    return m


@transaction.atomic
def enregistrer_ligne_modele(m, user, data, ligne=None):
    existants = set(m.lignes.values_list("code", flat=True))
    champs = _nettoyer_ligne(data, existants, ligne)
    if ligne is None:
        if not champs.get("code") or not champs.get("libelle"):
            raise _err("Code et libellé obligatoires.")
        champs.setdefault("ordre", (m.lignes.aggregate(o=Max("ordre"))["o"] or 0) + 1)
        ligne = LigneModele(modele=m, **champs)
    else:
        for k, v in champs.items():
            setattr(ligne, k, v)
    if "actif" in data:
        ligne.actif = bool(data["actif"])
    ligne.save()
    verifier_formules(list(m.lignes.all()))
    m.modifie_par = user
    m.save(update_fields=["modifie_par", "updated_at"])
    return ligne


def reordonner(qs, ids):
    """Nouvel ordre d'affichage des lignes (ou colonnes) : liste d'identifiants."""
    par_id = {o.pk: o for o in qs}
    for i, pk in enumerate(ids, 1):
        o = par_id.get(int(pk))
        if o and o.ordre != i:
            o.ordre = i
            o.save(update_fields=["ordre"])


def enregistrer_signataire(m, data, s=None):
    if not (data.get("fonction") or "").strip() or not (data.get("nom") or "").strip():
        raise _err("Fonction et nom obligatoires.")
    s = s or Signataire(modele=m, ordre=m.signataires.count() + 1)
    s.fonction, s.nom, s.utilisateur_id = data["fonction"].strip()[:255], data["nom"].strip()[:255], data.get("utilisateur") or None
    s.save()
    return s


# ---------------------------------------------------------------- Relevé des résultats
def verrou(releve):
    """Message si le relevé ne peut plus être modifié (résultats en cours de validation ou validés)."""
    from labo_circuit.models import ValidationResultats

    v = ValidationResultats.objects.filter(suivi_id=releve.suivi_id).first()  # relu en base : l'état change pendant la validation
    if v and v.statut in ("A_VERIFIER", "A_VALIDER", "VALIDE"):
        return f"Résultats {v.get_statut_display().lower()} : une modification passe par un renvoi du chef de service."
    return None


def _modifiable(releve):
    msg = verrou(releve)
    if msg:
        raise _err(msg)
    if releve.statut == "FINALISE":
        raise _err("Relevé finalisé : rouvrez-le pour le modifier.")


def _copier(ligne_modele):
    return {c: getattr(ligne_modele, c) for c in CHAMPS_LIGNE}


@transaction.atomic
def creer_releve(suivi, user):
    """Relevé d'une FET pour un service : colonnes = échantillons confiés au service, lignes = paramètres actifs du modèle du service."""
    existant = Releve.objects.filter(suivi=suivi).first()
    if existant:
        return existant
    m = modele_du_service(suivi.laboratoire)
    if m is None:
        raise _err(f"Aucun modèle de rapport pour {suivi.laboratoire.nom} : créez-le dans « Paramètres du rapport ».")
    sig = m.signataires.first()
    r = Releve.objects.create(suivi=suivi, modele=m, cree_par=user, conclusion_generale=m.conclusion_generale, notes=m.notes, reference_criteres=m.reference_criteres,
                              signataire_fonction=sig.fonction if sig else "", signataire_nom=sig.nom if sig else "", signataire_utilisateur=sig.utilisateur if sig else None)
    for i, e in enumerate(suivi.fiche.echantillons.filter(laboratoires=suivi.laboratoire).order_by("id"), 1):
        debut = e.analyses.filter(essai__isnull=False).order_by("essai__created_at").values_list("essai__created_at", flat=True).first()
        ColonneReleve.objects.create(releve=r, ordre=i, echantillon=e, reference=e.code_echantillon, descriptif=e.designation[:255], localisation=e.lieu_prelevement[:255],
                                     date_debut_analyse=debut)
    for lm in m.lignes.filter(actif=True):
        LigneReleve.objects.create(releve=r, **_copier(lm))
    reprendre_fiches(r)
    return r


def _cle(texte):
    return re.sub(r"\(\*+\)|\(°\)", "", (texte or "")).strip().lower()


def reprendre_fiches(releve, ecraser=False):
    """Reprend dans la grille les résultats des fiches de traitement soumises (ResultatEssai) : même paramètre du catalogue ou même libellé."""
    n = 0
    lignes = list(releve.lignes.select_related("parametre"))
    for col in releve.colonnes.exclude(echantillon__isnull=True):
        resultats = {_cle(x.parametre): x for x in ResultatEssai.objects.filter(echantillon=col.echantillon, laboratoire=releve.suivi.laboratoire)}
        for l in lignes:
            if l.mode == "CALCUL":
                continue
            x = resultats.get(_cle(l.parametre.libelle)) if l.parametre_id else None
            x = x or resultats.get(_cle(l.libelle))
            cell = l.valeurs.get(str(col.pk), {})
            if x is None or (cell.get("saisie") not in (None, "") and not ecraser):
                continue
            l.valeurs[str(col.pk)] = {"saisie": x.resultat, "source": "FICHE"}
            l.save(update_fields=["valeurs"])
            n += 1
    recalculer(releve)
    return n


def recalculer(releve):
    """Calcule les lignes à formule colonne par colonne et évalue la conformité de chaque cellule."""
    lignes = list(releve.lignes.all())
    colonnes = list(releve.colonnes.all())
    par_code = {l.code: l for l in lignes}
    deps = {}
    for l in lignes:
        if l.mode == "CALCUL" and l.formule.strip():
            try:
                refs = moteur.references(l.formule)
            except moteur.ErreurFormule:
                refs = set()
            deps[l.code] = " + ".join(sorted(r for r in refs if r in par_code and r not in {e["code"] for e in l.entrees})) or "0"
    try:
        ordre = moteur.ordre_calcul(deps)
    except moteur.ErreurFormule:
        ordre = list(deps)
    for col in colonnes:
        k = str(col.pk)
        ctx = {}
        for l in lignes:
            if l.mode == "SAISIE":
                s = l.valeurs.get(k, {}).get("saisie")
                try:
                    ctx[l.code] = moteur.nombre(str(s).lstrip("<>")) if s not in (None, "") else None
                except moteur.ErreurCalcul:
                    ctx[l.code] = None
        for code in ordre:
            l = par_code[code]
            cell = dict(l.valeurs.get(k, {}))
            entrees = cell.get("entrees") or {}
            try:
                r = moteur.evaluer(l.formule, {**ctx, **{e["code"]: entrees.get(e["code"]) for e in l.entrees}})
                cell.update({"valeur": moteur.formater(r, l.decimales), "brut": moteur.formater(r), "erreur": None})
                ctx[code] = r
            except (moteur.ErreurCalcul, moteur.ErreurFormule) as e:
                # tant que rien n'est saisi, une valeur manquante n'est pas une erreur à afficher
                attendu = any(v not in (None, "") for v in entrees.values()) if l.entrees else not str(e).startswith("Valeur manquante")
                cell.update({"valeur": None, "brut": None, "erreur": str(e) if attendu else None})
                ctx[code] = None
            l.valeurs[k] = cell
        for l in lignes:
            cell = dict(l.valeurs.get(k, {}))
            if l.mode == "SAISIE":
                if cell.get("saisie") in (None, ""):
                    l.valeurs.pop(k, None)  # cellule vidée
                    continue
                cell["valeur"] = cell["saisie"]
            if cell or l.mode == "CALCUL":
                cell["conforme"] = conformite(cell.get("valeur"), l)
                l.valeurs[k] = cell
    for l in lignes:
        l.save(update_fields=["valeurs"])
    return releve


@transaction.atomic
def saisir(releve, user, ligne, colonne, saisie=None, entrees=None):
    _modifiable(releve)
    k = str(colonne.pk)
    cell = dict(ligne.valeurs.get(k, {}))
    if ligne.mode == "SAISIE":
        v = (str(saisie).strip() if saisie is not None else "")
        cell = {"saisie": v[:60], "source": "SAISIE", "par": user.pk, "le": timezone.now().isoformat()} if v else {}
    else:
        propres = {}
        for e in ligne.entrees:
            x = (entrees or {}).get(e["code"])
            if x not in (None, ""):
                try:
                    moteur.nombre(x)
                except moteur.ErreurCalcul:
                    raise _err(f"{e['libelle']} : « {x} » n'est pas un nombre.")
                propres[e["code"]] = str(x).strip().replace(",", ".")
        cell = {**cell, "entrees": propres, "source": "CALCUL", "par": user.pk, "le": timezone.now().isoformat()}
    ligne.valeurs[k] = cell
    ligne.save(update_fields=["valeurs"])
    recalculer(releve)
    return releve


@transaction.atomic
def enregistrer_ligne_releve(releve, user, data, ligne=None):
    _modifiable(releve)
    if ligne is None and data.get("depuis_modele"):
        lm = LigneModele.objects.get(pk=data["depuis_modele"], modele=releve.modele)
        if releve.lignes.filter(code=lm.code).exists():
            raise _err(f"« {lm.libelle} » figure déjà dans le relevé.")
        data = {**_copier(lm), "parametre": lm.parametre_id}
        data.pop("parametre_id", None)
        data["ordre"] = (releve.lignes.aggregate(o=Max("ordre"))["o"] or 0) + 1
    champs = _nettoyer_ligne(data, set(releve.lignes.values_list("code", flat=True)), ligne)
    if ligne is None:
        if not champs.get("code") or not champs.get("libelle"):
            raise _err("Code et libellé obligatoires.")
        champs.setdefault("ordre", (releve.lignes.aggregate(o=Max("ordre"))["o"] or 0) + 1)
        ligne = LigneReleve(releve=releve, **champs)
    else:
        for k, v in champs.items():
            setattr(ligne, k, v)
    ligne.save()
    verifier_formules(list(releve.lignes.all()))
    recalculer(releve)
    return ligne


def supprimer_ligne_releve(releve, ligne):
    _modifiable(releve)
    autres = [l for l in releve.lignes.exclude(pk=ligne.pk) if l.mode == "CALCUL"]
    for l in autres:
        try:
            if ligne.code in moteur.references(l.formule):
                raise _err(f"« {l.libelle} » utilise ce paramètre dans sa formule.")
        except moteur.ErreurFormule:
            pass
    ligne.delete()
    recalculer(releve)


@transaction.atomic
def enregistrer_colonne(releve, data, colonne=None):
    _modifiable(releve)
    if colonne is None:
        e = None
        if data.get("echantillon"):
            from qualite.models import Echantillon

            e = Echantillon.objects.get(pk=data["echantillon"])
            if releve.colonnes.filter(echantillon=e).exists():
                raise _err("Cet échantillon a déjà sa colonne.")
        ref = (data.get("reference") or (e.code_echantillon if e else "")).strip()
        if not ref:
            raise _err("Référence de l'échantillon obligatoire.", "reference")
        colonne = ColonneReleve(releve=releve, echantillon=e, ordre=(releve.colonnes.aggregate(o=Max("ordre"))["o"] or 0) + 1, reference=ref[:60],
                                descriptif=(data.get("descriptif") or (e.designation if e else ""))[:255], localisation=(data.get("localisation") or (e.lieu_prelevement if e else ""))[:255])
    for champ in ("reference", "descriptif", "localisation", "conclusion"):
        if champ in data and data[champ] is not None:
            setattr(colonne, champ, str(data[champ])[:255] if champ != "conclusion" else str(data[champ]))
    if "date_debut_analyse" in data:
        colonne.date_debut_analyse = data["date_debut_analyse"] or None
    colonne.save()
    return colonne


def supprimer_colonne(releve, colonne):
    _modifiable(releve)
    k = str(colonne.pk)
    for l in releve.lignes.all():
        if k in l.valeurs:
            l.valeurs.pop(k)
            l.save(update_fields=["valeurs"])
    colonne.delete()


def maj_releve(releve, data):
    _modifiable(releve)
    for champ in ("conclusion_generale", "notes", "reference_criteres", "signataire_fonction", "signataire_nom"):
        if champ in data:
            setattr(releve, champ, data[champ] or "")
    if "signataire" in data and data["signataire"]:
        s = Signataire.objects.get(pk=data["signataire"], modele=releve.modele)
        releve.signataire_fonction, releve.signataire_nom, releve.signataire_utilisateur = s.fonction, s.nom, s.utilisateur
    releve.save()
    return releve


# ---------------------------------------------------------------- Finalisation et report vers les résultats d'essai
def synchroniser_resultats(releve, user):
    """Les cellules renseignées deviennent les résultats d'essai des échantillons pour ce service (repris par le rapport, la validation et l'espace client)."""
    service = releve.suivi.laboratoire
    for col in releve.colonnes.exclude(echantillon__isnull=True):
        ResultatEssai.objects.filter(echantillon=col.echantillon, laboratoire=service).delete()
        for i, l in enumerate(releve.lignes.all()):
            cell = l.valeurs.get(str(col.pk), {})
            if cell.get("valeur") in (None, ""):
                continue
            ResultatEssai.objects.create(echantillon=col.echantillon, laboratoire=service, parametre=l.libelle[:255], methode=l.methode[:255], unite=l.unite[:50],
                                         resultat=str(cell["valeur"])[:255], specification=l.critere_texte[:255], conforme=cell.get("conforme"), accredite=l.accredite,
                                         ordre=i, analyste=user, date_analyse=timezone.localdate())


@transaction.atomic
def finaliser(releve, user, transcription_verifiee):
    _modifiable(releve)
    if not transcription_verifiee:
        raise _err("Confirmez que la transcription de la fiche d'exécution a été vérifiée.", "transcription")
    vides = [c.reference for c in releve.colonnes.all() if not any(l.valeurs.get(str(c.pk), {}).get("valeur") not in (None, "") for l in releve.lignes.all())]
    if vides:
        raise _err(f"Aucun résultat pour : {', '.join(vides)}.")
    erreurs = [f"{l.libelle} ({c.reference})" for l in releve.lignes.filter(mode="CALCUL") for c in releve.colonnes.all() if l.valeurs.get(str(c.pk), {}).get("erreur")]
    if erreurs:
        raise _err("Calculs en erreur : " + ", ".join(erreurs[:6]) + ".")
    releve.statut, releve.finalise_par, releve.finalise_le = "FINALISE", user, timezone.now()
    releve.transcription_verifiee_par, releve.transcription_verifiee_le = user, timezone.now()
    releve.save()
    synchroniser_resultats(releve, user)
    return releve


def rouvrir(releve, user):
    msg = verrou(releve)
    if msg:
        raise _err(msg)
    releve.statut = "BROUILLON"
    releve.save(update_fields=["statut", "updated_at"])
    return releve


# ---------------------------------------------------------------- Création d'un modèle à partir d'une liste de paramètres
@transaction.atomic
def installer_modele(service, lignes, signataires=(), **entete):
    """Crée ou complète le modèle d'un service (n'écrase pas les lignes existantes de même code)."""
    from labo_referentiels.models import ParametreAnalytique

    m, _ = ModeleRapport.objects.get_or_create(service=service, defaults=entete)
    deja = set(m.lignes.values_list("code", flat=True))
    catalogue = {_cle(p.libelle): p for p in ParametreAnalytique.objects.all()}
    ordre = (m.lignes.aggregate(o=Max("ordre"))["o"] or 0)
    ajoutees = 0
    for l in lignes:
        if l["code"] in deja:
            continue
        ordre += 1
        t, mn, mx = lire_critere(l.get("critere", ""))
        LigneModele.objects.create(modele=m, ordre=ordre, code=l["code"], libelle=l["libelle"], unite=l.get("unite", ""), methode=l.get("methode", ""),
                                   critere_texte=l.get("critere", ""), critere_type=t, critere_min=mn, critere_max=mx, accredite=l.get("accredite", False),
                                   secondaire=l.get("secondaire", False), decimales=l.get("decimales"), parametre=catalogue.get(_cle(l["libelle"])), actif=l.get("actif", True))
        ajoutees += 1
    if not m.signataires.exists():
        for i, (fonction, nom) in enumerate(signataires, 1):
            Signataire.objects.create(modele=m, ordre=i, fonction=fonction, nom=nom)
    return m, ajoutees
