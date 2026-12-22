"""Règles métier des lots A4 (fiches techniques dynamiques) et A5 (calculs scientifiques)."""
import keyword
import os
import re
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from labo_referentiels import services as ref
from labo_referentiels.models import ParametreAnalytique
from qualite.models import CompteurSequence, ResultatEssai

from . import moteur
from .models import FicheSaisie, GabaritFiche, HistoriqueSaisie, PieceFiche, VersionGabarit

TYPES_CHAMPS = {
    "TEXTE": "Texte court", "TEXTE_LONG": "Texte long (observations)", "NOMBRE": "Nombre", "DATE": "Date", "CHOIX": "Liste de choix", "CASE": "Case à cocher",
    "TABLEAU": "Tableau de mesures", "FICHIER": "Photo ou pièce jointe", "CALCUL": "Valeur calculée (formule)", "EQUIPEMENT": "Équipement utilisé", "REACTIF": "Réactif utilisé (lot)",
}
TYPES_COLONNES = ("NOMBRE", "TEXTE")
CODE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
MOTS_RESERVES = set(keyword.kwlist) | {"et", "ou", "non", "true", "false", "none"}
EXTENSIONS_PIECES = {".jpg", ".jpeg", ".png", ".webp", ".pdf"}
TAILLE_PIECE_MAX = 10 * 1024 * 1024
ROLES_RESPONSABLES = ("GESTIONNAIRE", "ADMIN")


def _err(message, champ="detail"):
    return ValidationError({champ: message})


def champs(structure):
    return [c for s in (structure or {}).get("sections", []) for c in s.get("champs", [])]


# ---------------------------------------------------------------- Contrôle de la structure d'une fiche
def valider_structure(structure):
    """Vérifie le gabarit ; renvoie la structure nettoyée ou lève ValidationError avec la liste des erreurs."""
    if not isinstance(structure, dict):
        raise _err("Structure invalide.", "structure")
    erreurs, sections, vus, numeriques = [], [], set(), {}
    for i, s in enumerate(structure.get("sections") or [], 1):
        if not isinstance(s, dict):
            erreurs.append(f"Section {i} invalide.")
            continue
        titre = str(s.get("titre") or "").strip() or f"Section {i}"
        propres = []
        for c in s.get("champs") or []:
            if not isinstance(c, dict):
                erreurs.append(f"{titre} : champ invalide.")
                continue
            code, t, lib = str(c.get("code") or "").strip(), c.get("type"), str(c.get("libelle") or "").strip()
            nom = f"« {lib or code or '?'} »"
            if not CODE.match(code):
                erreurs.append(f"{nom} : code invalide (minuscules, chiffres et _, commence par une lettre).")
            elif code in MOTS_RESERVES:
                erreurs.append(f"{nom} : le code « {code} » est réservé.")
            elif code in vus:
                erreurs.append(f"{nom} : le code « {code} » est déjà utilisé.")
            vus.add(code)
            if not lib:
                erreurs.append(f"Champ {code} : libellé obligatoire.")
            if t not in TYPES_CHAMPS:
                erreurs.append(f"{nom} : type inconnu.")
                continue
            p = {"code": code, "libelle": lib, "type": t, "obligatoire": bool(c.get("obligatoire")), "aide": str(c.get("aide") or "").strip()[:300], "unite": str(c.get("unite") or "").strip()[:30]}
            if t in ("NOMBRE", "CALCUL"):
                dec = c.get("decimales")
                if dec not in (None, ""):
                    try:
                        dec = int(dec)
                        assert 0 <= dec <= 12
                    except (TypeError, ValueError, AssertionError):
                        erreurs.append(f"{nom} : nombre de décimales entre 0 et 12.")
                        dec = None
                p["decimales"] = None if dec in (None, "") else dec
                numeriques[code] = t
            if t == "NOMBRE":
                for borne in ("min", "max"):
                    v = c.get(borne)
                    if v not in (None, ""):
                        try:
                            p[borne] = moteur.formater(moteur.nombre(v))
                        except moteur.ErreurCalcul:
                            erreurs.append(f"{nom} : borne {borne} non numérique.")
            if t == "CHOIX":
                choix = [str(x).strip() for x in (c.get("choix") or []) if str(x).strip()]
                if len(choix) < 2:
                    erreurs.append(f"{nom} : indiquez au moins deux choix.")
                p["choix"] = choix
            if t == "TABLEAU":
                cols, codes_col = [], set()
                for col in c.get("colonnes") or []:
                    cc, ct = str(col.get("code") or "").strip(), col.get("type", "NOMBRE")
                    if not CODE.match(cc) or cc in codes_col:
                        erreurs.append(f"{nom} : code de colonne invalide ou en double (« {cc} »).")
                    if ct not in TYPES_COLONNES:
                        erreurs.append(f"{nom} : type de colonne inconnu.")
                    codes_col.add(cc)
                    cols.append({"code": cc, "libelle": str(col.get("libelle") or cc).strip(), "type": ct, "unite": str(col.get("unite") or "").strip()[:30]})
                    if ct == "NOMBRE":
                        numeriques[f"{code}.{cc}"] = "COLONNE"
                if not cols:
                    erreurs.append(f"{nom} : indiquez au moins une colonne.")
                try:
                    lignes = int(c.get("lignes") or 3)
                    assert 1 <= lignes <= 50
                except (TypeError, ValueError, AssertionError):
                    erreurs.append(f"{nom} : nombre de lignes entre 1 et 50.")
                    lignes = 3
                p["colonnes"], p["lignes"] = cols, lignes
            if t == "CASE":
                numeriques[code] = "CASE"
            if t == "CALCUL":
                p["formule"] = str(c.get("formule") or "").strip()
            if c.get("parametre"):
                if t not in ("NOMBRE", "CALCUL", "CHOIX", "TEXTE"):
                    erreurs.append(f"{nom} : seul un champ nombre, calculé, choix ou texte peut porter un résultat.")
                elif not ParametreAnalytique.objects.filter(code=c["parametre"]).exists():
                    erreurs.append(f"{nom} : paramètre analytique « {c['parametre']} » inconnu.")
                p["parametre"] = c["parametre"]
            propres.append(p)
        sections.append({"titre": titre, "champs": propres})
    formules = {}
    for p in [c for s in sections for c in s["champs"] if c["type"] == "CALCUL"]:
        if not p["formule"]:
            erreurs.append(f"« {p['libelle']} » : formule obligatoire.")
            continue
        try:
            refs = moteur.references(p["formule"])
        except moteur.ErreurFormule as e:
            erreurs.append(f"« {p['libelle']} » : {e}")
            continue
        inconnues = sorted(r for r in refs if r not in numeriques)
        if inconnues:
            erreurs.append(f"« {p['libelle']} » : {', '.join(inconnues)} n'est pas un champ numérique de la fiche.")
        formules[p["code"]] = p["formule"]
    if not erreurs:
        try:
            moteur.ordre_calcul(formules)
        except moteur.ErreurFormule as e:
            erreurs.append(str(e))
    controles = []
    for i, ctl in enumerate(structure.get("controles") or [], 1):
        cond, msg = str(ctl.get("condition") or "").strip(), str(ctl.get("message") or "").strip()
        if not cond or not msg:
            erreurs.append(f"Contrôle {i} : condition et message obligatoires.")
            continue
        try:
            inconnues = sorted(r for r in moteur.references(cond) if r not in numeriques)
            if inconnues:
                erreurs.append(f"Contrôle « {msg} » : {', '.join(inconnues)} n'est pas un champ numérique de la fiche.")
        except moteur.ErreurFormule as e:
            erreurs.append(f"Contrôle « {msg} » : {e}")
        controles.append({"condition": cond, "message": msg[:255], "bloquant": bool(ctl.get("bloquant"))})
    if erreurs:
        raise ValidationError({"structure": erreurs})
    return {"sections": sections, "controles": controles}


# ---------------------------------------------------------------- Calculs, contrôles et conformité
def _valeur_vide(v):
    return v is None or v == "" or v == [] or (isinstance(v, str) and not v.strip())


def _contexte_formules(structure, valeurs):
    ctx = {}
    for c in champs(structure):
        v = valeurs.get(c["code"])
        if c["type"] == "NOMBRE":
            ctx[c["code"]] = None if _valeur_vide(v) else v
        elif c["type"] == "CASE":
            ctx[c["code"]] = Decimal(1 if v else 0)
        elif c["type"] == "TABLEAU":
            lignes = v if isinstance(v, list) else []
            for col in c["colonnes"]:
                if col["type"] == "NOMBRE":
                    ctx[f"{c['code']}.{col['code']}"] = [l.get(col["code"]) for l in lignes if isinstance(l, dict)]
    return ctx


def _brut(v):
    if isinstance(v, bool):
        return moteur.formater(v)
    return moteur.formater(Decimal(v).quantize(Decimal("1e-12")) if abs(Decimal(v)) < Decimal("1e15") else v)


def _specification(l):
    u = f" {l.unite.symbole}" if l.unite_id else ""
    f = moteur.formater
    if l.type_limite == "MAX":
        texte = f"≤ {f(l.valeur_max)}{u}"
    elif l.type_limite == "MIN":
        texte = f"≥ {f(l.valeur_min)}{u}"
    elif l.type_limite == "PLAGE":
        texte = f"{f(l.valeur_min)} à {f(l.valeur_max)}{u}"
    else:
        texte = "Absence"
    if l.mention:
        texte += f" ({l.mention})"
    ref_txt = l.norme.reference if l.norme_id else l.reference_texte
    return f"{texte} - {ref_txt}" if ref_txt else texte


def _conforme(l, v):
    if l.type_limite == "MAX":
        return v <= l.valeur_max
    if l.type_limite == "MIN":
        return v >= l.valeur_min
    if l.type_limite == "PLAGE":
        return l.valeur_min <= v <= l.valeur_max
    return v == 0


def calculer(structure, valeurs, contexte=None, nb_pieces=None):
    """Calcule les champs à formule et contrôle la fiche.

    contexte : {"version_methode", "matrice", "jour"} ; nb_pieces : {code_champ: nombre} pour les champs FICHIER.
    Renvoie {"calculs", "anomalies", "conformites"} ; une anomalie de niveau ERREUR bloque la soumission."""
    contexte, valeurs, nb_pieces = contexte or {}, valeurs or {}, nb_pieces or {}
    tous = champs(structure)
    par_code = {c["code"]: c for c in tous}
    ctx = _contexte_formules(structure, valeurs)
    calculs, anomalies, conformites = {}, [], {}

    def anomalie(niveau, champ, message):
        anomalies.append({"niveau": niveau, "champ": champ, "message": message})

    for c in tous:  # saisie : champs obligatoires, nombres et plages de saisie
        v = valeurs.get(c["code"])
        if c["type"] == "CALCUL":
            continue
        if c["type"] == "FICHIER":
            if c["obligatoire"] and not nb_pieces.get(c["code"]):
                anomalie("ERREUR", c["code"], f"{c['libelle']} : pièce jointe obligatoire.")
            continue
        if c["type"] == "TABLEAU":
            lignes = [l for l in (v if isinstance(v, list) else []) if isinstance(l, dict) and any(not _valeur_vide(x) for x in l.values())]
            if c["obligatoire"] and not lignes:
                anomalie("ERREUR", c["code"], f"{c['libelle']} : au moins une ligne de mesures.")
            continue
        if c["type"] == "CASE":
            if c["obligatoire"] and not v:
                anomalie("ERREUR", c["code"], f"{c['libelle']} : à cocher.")
            continue
        if _valeur_vide(v):
            if c["obligatoire"]:
                anomalie("ERREUR", c["code"], f"{c['libelle']} : valeur manquante.")
            continue
        if c["type"] == "NOMBRE":
            n = moteur.nombre(v)
            if c.get("min") is not None and n < Decimal(c["min"]):
                anomalie("ALERTE", c["code"], f"{c['libelle']} : {moteur.formater(n)} inférieur au minimum attendu ({c['min']}).")
            if c.get("max") is not None and n > Decimal(c["max"]):
                anomalie("ALERTE", c["code"], f"{c['libelle']} : {moteur.formater(n)} supérieur au maximum attendu ({c['max']}).")

    formules = {c["code"]: c["formule"] for c in tous if c["type"] == "CALCUL"}
    for code in moteur.ordre_calcul(formules):
        c = par_code[code]
        try:
            r = moteur.evaluer(c["formule"], ctx)
            ctx[code] = r
            calculs[code] = {"valeur": moteur.formater(r, None if isinstance(r, bool) else c.get("decimales")), "brut": _brut(r), "formule": c["formule"], "erreur": None}
        except (moteur.ErreurCalcul, moteur.ErreurFormule) as e:
            ctx[code] = None
            calculs[code] = {"valeur": None, "brut": None, "formule": c["formule"], "erreur": str(e)}
            anomalie("ERREUR" if (c["obligatoire"] or c.get("parametre")) else "ALERTE", code, f"{c['libelle']} : {e}")

    for ctl in (structure or {}).get("controles", []):
        try:
            if moteur.evaluer(ctl["condition"], ctx):
                anomalie("ERREUR" if ctl["bloquant"] else "ALERTE", "", ctl["message"])
        except (moteur.ErreurCalcul, moteur.ErreurFormule):
            pass  # données incomplètes : le contrôle sera fait quand les valeurs seront saisies

    vm, matrice, jour = contexte.get("version_methode"), contexte.get("matrice"), contexte.get("jour") or timezone.localdate()
    params_methode = {pm.parametre.code: pm for pm in vm.parametres.select_related("parametre", "unite")} if vm else {}
    for c in [c for c in tous if c.get("parametre")]:
        if c["type"] == "CALCUL":
            texte = calculs.get(c["code"], {}).get("valeur")
        else:
            v = valeurs.get(c["code"])
            texte = None if _valeur_vide(v) else (moteur.formater(moteur.nombre(v), c.get("decimales")) if c["type"] == "NOMBRE" else str(v).strip())
        param = ParametreAnalytique.objects.filter(code=c["parametre"]).select_related("unite_defaut").first()
        if param is None:
            continue
        info = {"champ": c["code"], "parametre": param.code, "libelle": param.libelle, "valeur": texte, "unite": c.get("unite") or "", "specification": "", "conforme": None, "remarque": ""}
        conformites[c["code"]] = info
        if texte is None or c["type"] not in ("NOMBRE", "CALCUL"):
            continue
        n = Decimal(texte)
        pm = params_methode.get(param.code)
        unite_attendue = (pm.unite.symbole if pm and pm.unite_id else None) or (param.unite_defaut.symbole if param.unite_defaut_id else None)
        if unite_attendue and info["unite"] and info["unite"] != unite_attendue:
            anomalie("ALERTE", c["code"], f"{c['libelle']} : unité « {info['unite']} » différente de l'unité attendue ({unite_attendue}).")
        if pm:
            if pm.plage_min is not None and n < pm.plage_min or pm.plage_max is not None and n > pm.plage_max:
                anomalie("ALERTE", c["code"], f"{c['libelle']} : {texte} hors du domaine de mesure de la méthode.")
            if pm.limite_quantification is not None and n < pm.limite_quantification:
                info["remarque"] = f"< LQ ({moteur.formater(pm.limite_quantification)})"
        limites = ref.limites_applicables(param, matrice, jour)
        if limites:
            l = limites[0]
            info["specification"] = _specification(l)
            if l.unite_id and info["unite"] and l.unite.symbole != info["unite"]:
                anomalie("ALERTE", c["code"], f"{c['libelle']} : la limite est exprimée en {l.unite.symbole}, la conformité n'est pas évaluée.")
            else:
                info["conforme"] = _conforme(l, n)

    from labo_qualite import moyens  # lot A6 : état des équipements et des lots (étalonnage, panne, péremption, quarantaine, stock)

    for c in tous:
        v = valeurs.get(c["code"])
        if _valeur_vide(v) or c["type"] not in ("EQUIPEMENT", "REACTIF") or (isinstance(v, dict) and _valeur_vide(v.get("lot"))):
            continue
        for niveau, message in moyens.controler(c, v, jour, contexte.get("fiche")):
            anomalie(niveau, c["code"], message)
    return {"calculs": calculs, "anomalies": anomalies, "conformites": conformites}


# ---------------------------------------------------------------- Jeux de test (A5)
def _decimales_de(texte):
    s = str(texte).strip().replace(",", ".")
    return len(s.split(".")[1]) if "." in s else 0


def executer_tests(structure, jeux):
    """Exécute les cas de vérification : le calcul arrondi au nombre de décimales de la valeur attendue doit être égal à celle-ci."""
    cas = []
    for i, j in enumerate(jeux or [], 1):
        res = calculer(structure, j.get("entrees") or {})
        details = []
        for code, attendu in (j.get("attendus") or {}).items():
            calc = res["calculs"].get(code)
            d = {"champ": code, "attendu": str(attendu), "obtenu": None, "ok": False, "erreur": None}
            if calc is None:
                d["erreur"] = "Ce champ n'est pas un champ calculé."
            elif calc["erreur"]:
                d["erreur"] = calc["erreur"]
            else:
                try:
                    att = moteur.nombre(attendu)
                    obtenu = moteur.formater(Decimal(calc["brut"]), _decimales_de(attendu))
                    d["obtenu"], d["ok"] = obtenu, Decimal(obtenu) == att
                except (moteur.ErreurCalcul, ArithmeticError, ValueError):
                    d["erreur"] = "Valeur attendue non numérique."
            details.append(d)
        cas.append({"libelle": j.get("libelle") or f"Cas {i}", "ok": bool(details) and all(d["ok"] for d in details), "details": details})
    return {"ok": bool(cas) and all(c["ok"] for c in cas), "cas": cas, "date": timezone.now().isoformat()}


def _nettoyer_jeux(jeux):
    if not isinstance(jeux, list):
        raise _err("Les jeux de test doivent être une liste.", "jeux_test")
    propres = []
    for j in jeux:
        if not isinstance(j, dict) or not isinstance(j.get("entrees", {}), dict) or not isinstance(j.get("attendus", {}), dict):
            raise _err("Jeu de test invalide.", "jeux_test")
        propres.append({"libelle": str(j.get("libelle") or "").strip()[:160], "entrees": j.get("entrees") or {}, "attendus": j.get("attendus") or {}})
    return propres


# ---------------------------------------------------------------- Gabarits et versions
@transaction.atomic
def creer_gabarit(data, user):
    code = str(data.get("code") or "").strip().upper()
    if not code or not data.get("titre"):
        raise _err("Code et titre obligatoires.")
    if GabaritFiche.objects.filter(code=code).exists():
        raise _err("Ce code est déjà utilisé.", "code")
    g = GabaritFiche.objects.create(code=code, titre=str(data["titre"]).strip()[:255], categorie=data.get("categorie") or "AUTRE", methode_id=data.get("methode") or None,
                                    service_id=data.get("service") or None, modele_source_id=data.get("modele_source") or None, description=data.get("description") or "", cree_par=user)
    structure = valider_structure(data["structure"]) if data.get("structure") else {"sections": [{"titre": "Identification", "champs": []}], "controles": []}
    VersionGabarit.objects.create(gabarit=g, numero=1, structure=structure, redigee_par=user, motif="Création")
    return g


def _brouillon(v):
    if v.statut != "BROUILLON":
        raise _err("Seule une version en brouillon est modifiable : créez une nouvelle version.")


def modifier_version(v, user, data):
    _brouillon(v)
    if "structure" in data:
        v.structure = valider_structure(data["structure"])
        v.resultats_tests = {}
    if "jeux_test" in data:
        v.jeux_test = _nettoyer_jeux(data["jeux_test"])
        v.resultats_tests = {}
    if "motif" in data:
        v.motif = str(data["motif"] or "")[:255]
    v.redigee_par = v.redigee_par or user
    v.save()
    return v


def tester_version(v):
    v.resultats_tests = executer_tests(v.structure, v.jeux_test)
    v.save(update_fields=["resultats_tests"])
    return v.resultats_tests


def _exiger_tests(v):
    calcules = [c for c in champs(v.structure) if c["type"] == "CALCUL"]
    if not calcules:
        return
    if not v.jeux_test:
        raise _err("La fiche contient des calculs : ajoutez au moins un jeu de test fourni par le responsable scientifique.")
    res = tester_version(v)
    if not res["ok"]:
        raise _err("Les jeux de test ne sont pas tous vérifiés : corrigez les formules ou les valeurs attendues.")
    testes = {code for j in v.jeux_test for code in (j.get("attendus") or {})}
    manquants = [c["libelle"] for c in calcules if c["code"] not in testes]
    if manquants:
        raise _err(f"Chaque calcul doit être vérifié par au moins un jeu de test (manquant : {', '.join(manquants)}).")


def soumettre_version(v, user):
    _brouillon(v)
    v.structure = valider_structure(v.structure)
    if not champs(v.structure):
        raise _err("Ajoutez au moins un champ à la fiche.")
    _exiger_tests(v)
    v.statut, v.motif_rejet = "EN_VALIDATION", ""
    v.save(update_fields=["statut", "motif_rejet", "structure"])
    from notifications.models import notifier_permission

    notifier_permission("referentiels.valider", f"Fiche technique à valider : {v.gabarit.code} v{v.numero}", f"{v.gabarit.titre} - soumise par {user.get_full_name() or user.username}",
                        type_notification="QUALITE", priorite="HAUTE", lien="/app/fiches#concepteur", exclure=user)
    return v


@transaction.atomic
def valider_version(v, user):
    if v.statut != "EN_VALIDATION":
        raise _err("Seule une version soumise à validation peut être validée.")
    if v.redigee_par_id == user.pk:
        raise _err("La validation est faite par une autre personne que le rédacteur de la fiche.")
    _exiger_tests(v)
    v.gabarit.versions.filter(statut="VALIDEE").exclude(pk=v.pk).update(statut="OBSOLETE")
    v.statut, v.validee_par, v.validee_le = "VALIDEE", user, timezone.now()
    v.save()
    _notifier_redacteur(v, f"Fiche technique validée : {v.gabarit.code} v{v.numero}", f"{v.gabarit.titre} - validée par {user.get_full_name() or user.username}")
    return v


def rejeter_version(v, user, motif):
    if v.statut != "EN_VALIDATION":
        raise _err("Seule une version soumise à validation peut être renvoyée.")
    if not (motif or "").strip():
        raise _err("Indiquez ce qui doit être corrigé.", "motif")
    v.statut, v.motif_rejet = "BROUILLON", motif.strip()
    v.save(update_fields=["statut", "motif_rejet"])
    if v.redigee_par_id != user.pk:
        _notifier_redacteur(v, f"Fiche technique à corriger : {v.gabarit.code} v{v.numero}", v.motif_rejet[:300], alerte=True)
    return v


def _notifier_redacteur(v, titre, message, alerte=False):
    if v.redigee_par_id:
        from notifications.models import creer_notification

        creer_notification(v.redigee_par, titre, message, type_notification="ALERTE" if alerte else "QUALITE", priorite="HAUTE" if alerte else "NORMALE", lien="/app/fiches#concepteur")


def nouvelle_version(g, user, motif=""):
    if g.versions.filter(statut__in=("BROUILLON", "EN_VALIDATION")).exists():
        raise _err("Une version est déjà en cours de rédaction ou de validation.")
    derniere = g.versions.order_by("-numero").first()
    return VersionGabarit.objects.create(gabarit=g, numero=(derniere.numero + 1) if derniere else 1, structure=derniere.structure if derniere else {}, jeux_test=derniere.jeux_test if derniere else [],
                                         redigee_par=user, motif=(motif or "")[:255])


def formules_a_traduire(analyse):
    """Formules relevées dans un ancien classeur (analyse du lot A1) avec la proposition de traduction, à relire."""
    out = []
    for f in (analyse or {}).get("feuilles", []):
        for x in f.get("formules", []):
            out.append({"feuille": f.get("nom"), "cellule": x.get("cellule"), "libelle": x.get("libelle"), "formule": x.get("formule"), **moteur.traduire_excel(x.get("formule"))})
    return out


# ---------------------------------------------------------------- Fiches remplies
def contexte_fiche(f):
    a, vm, matrice = f.analyse, None, None
    methode = (a.methode if a and a.methode_id else None) or f.version.gabarit.methode
    if methode:
        vm = ref.version_en_vigueur(methode)
    e = f.echantillon
    r = getattr(e, "reception", None) if e else None
    if r and r.matrice_id:
        matrice = r.matrice
    return {"version_methode": vm, "matrice": matrice, "jour": timezone.localdate(), "fiche": f}


def recalculer(f):
    nb = {}
    for p in f.pieces.all():
        nb[p.champ] = nb.get(p.champ, 0) + 1
    res = calculer(f.version.structure, f.valeurs, contexte_fiche(f), nb)
    f.calculs, f.anomalies, f.conformites = res["calculs"], res["anomalies"], res["conformites"]
    return res


def _peut_modifier(f, user):
    role = getattr(getattr(user, "client_profile", None), "role", None)
    if f.technicien_id not in (None, user.pk) and role not in ROLES_RESPONSABLES and not user.is_superuser:
        raise _err("Seul le technicien de la fiche ou un responsable peut la modifier.")


@transaction.atomic
def creer_fiche(user, gabarit, analyse=None, traitement=None):
    if not gabarit.actif:
        raise _err("Ce gabarit de fiche est désactivé.")
    version = gabarit.version_validee()
    if version is None:
        raise _err("Ce gabarit n'a aucune version validée : faites valider la fiche avant de l'utiliser.")
    if analyse is not None:
        if analyse.statut != "EN_COURS":
            raise _err("La fiche se remplit pour une analyse en cours : démarrez l'analyse d'abord.")
        if gabarit.methode_id and analyse.methode_id and gabarit.methode_id != analyse.methode_id:
            raise _err("Ce gabarit correspond à une autre méthode que celle de l'analyse.")
    annee = timezone.localdate().year
    from . import traitement as trt

    echantillon = analyse.echantillon if analyse else (traitement.echantillon if traitement else None)
    if traitement is None and echantillon is not None:
        traitement = trt.traitement_pour(echantillon, user, analyse.service if analyse else gabarit.service)
    f = FicheSaisie.objects.create(numero=f"FT-{annee}-{CompteurSequence.suivant(f'FICHE-{annee}'):04d}", version=version, analyse=analyse, traitement=traitement,
                                   echantillon=echantillon, technicien=(analyse.technicien if analyse and analyse.technicien_id else user))
    recalculer(f)
    f.save()
    HistoriqueSaisie.objects.create(fiche=f, type_evenement="CREATION", libelle=f"Fiche créée ({version})", auteur=user)
    return f


def _normaliser(c, v):
    t = c["type"]
    if _valeur_vide(v):
        return [] if t == "TABLEAU" else (False if t == "CASE" else None)
    if t == "NOMBRE":
        try:
            moteur.nombre(v)
        except moteur.ErreurCalcul:
            raise _err(f"{c['libelle']} : « {v} » n'est pas un nombre.", c["code"])
        return str(v).strip().replace(",", ".").replace(" ", "")
    if t == "CASE":
        return bool(v)
    if t == "CHOIX":
        if str(v) not in c["choix"]:
            raise _err(f"{c['libelle']} : choix non prévu.", c["code"])
        return str(v)
    if t == "DATE":
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", str(v)):
            raise _err(f"{c['libelle']} : date invalide (AAAA-MM-JJ).", c["code"])
        return str(v)
    if t == "REACTIF" and isinstance(v, dict):  # lot utilisé et quantité consommée (lot A6)
        if _valeur_vide(v.get("lot")):
            return None
        try:
            lot = int(v["lot"])
        except (TypeError, ValueError):
            raise _err(f"{c['libelle']} : sélection invalide.", c["code"])
        q = v.get("quantite")
        if not _valeur_vide(q):
            try:
                if moteur.nombre(q) <= 0:
                    raise moteur.ErreurCalcul("")
            except moteur.ErreurCalcul:
                raise _err(f"{c['libelle']} : quantité utilisée invalide.", c["code"])
            return {"lot": lot, "quantite": str(q).strip().replace(",", ".")}
        return {"lot": lot}
    if t in ("EQUIPEMENT", "REACTIF"):
        try:
            return int(v)
        except (TypeError, ValueError):
            raise _err(f"{c['libelle']} : sélection invalide.", c["code"])
    if t == "TABLEAU":
        if not isinstance(v, list) or len(v) > 200:
            raise _err(f"{c['libelle']} : tableau invalide.", c["code"])
        lignes = []
        for ligne in v:
            ligne = ligne if isinstance(ligne, dict) else {}
            propre = {}
            for col in c["colonnes"]:
                x = ligne.get(col["code"])
                if col["type"] == "NOMBRE" and not _valeur_vide(x):
                    try:
                        moteur.nombre(x)
                    except moteur.ErreurCalcul:
                        raise _err(f"{c['libelle']} / {col['libelle']} : « {x} » n'est pas un nombre.", c["code"])
                    x = str(x).strip().replace(",", ".").replace(" ", "")
                propre[col["code"]] = None if _valeur_vide(x) else (x if col["type"] == "NOMBRE" else str(x)[:255])
            lignes.append(propre)
        return lignes
    return str(v)[:5000 if t == "TEXTE_LONG" else 255]


@transaction.atomic
def enregistrer(f, user, valeurs=None, observations=None):
    """Enregistre la saisie, trace chaque modification (horodatage, auteur) et recalcule la fiche."""
    if f.statut not in FicheSaisie.MODIFIABLES:
        raise _err("Cette fiche n'est plus modifiable : rouvrez-la pour correction.")
    _peut_modifier(f, user)
    correction = f.statut == "EN_CORRECTION"
    type_evt = "CORRECTION" if correction else "SAISIE"
    saisissables = {c["code"]: c for c in champs(f.version.structure) if c["type"] not in ("CALCUL", "FICHIER")}
    nouvelles = dict(f.valeurs)
    for code, v in (valeurs or {}).items():
        c = saisissables.get(code)
        if c is None:
            continue
        propre = _normaliser(c, v)
        ancienne = f.valeurs.get(code)
        if (ancienne if not _valeur_vide(ancienne) else None) != (propre if not _valeur_vide(propre) else None):
            HistoriqueSaisie.objects.create(fiche=f, type_evenement=type_evt, champ=code, libelle=c["libelle"], ancienne=ancienne, nouvelle=propre, auteur=user,
                                            motif=f.motif_correction if correction else "")
        nouvelles[code] = propre
    f.valeurs = nouvelles
    if observations is not None and observations != f.observations:
        HistoriqueSaisie.objects.create(fiche=f, type_evenement=type_evt, champ="observations", libelle="Observations", ancienne=f.observations, nouvelle=observations, auteur=user,
                                        motif=f.motif_correction if correction else "")
        f.observations = observations
    recalculer(f)
    f.save()
    return f


def _publier_resultats(f, user):
    """Reporte les résultats de la fiche dans les résultats d'essai de l'échantillon (repris par le rapport d'essai)."""
    if not f.conformites:
        return
    if f.echantillon_id is None:
        raise _err("La fiche porte des résultats mais n'est rattachée à aucun échantillon.")
    service = (f.analyse.service if f.analyse and f.analyse.service_id else None) or f.version.gabarit.service
    if service is None:
        raise _err("Indiquez le service du laboratoire (sur l'analyse ou le gabarit) pour enregistrer les résultats.")
    methode = (f.analyse.methode if f.analyse and f.analyse.methode_id else None) or f.version.gabarit.methode
    existants = {r.parametre: r for r in f.resultats.all()}
    gardes = []
    for i, info in enumerate(f.conformites.values()):
        if info["valeur"] is None:
            continue
        valeur = f"{info['valeur']} {info['remarque']}".strip() if info.get("remarque") else info["valeur"]
        r = existants.get(info["libelle"]) or ResultatEssai(echantillon_id=f.echantillon_id, laboratoire=service, parametre=info["libelle"])
        r.methode = (methode.code if methode else f.version.gabarit.titre)[:255]
        r.unite, r.resultat, r.specification, r.conforme = info["unite"][:50], valeur[:255], info["specification"][:255], info["conforme"]
        r.accredite, r.ordre, r.analyste, r.date_analyse = bool(methode and methode.accreditee), i, f.technicien, timezone.localdate()
        r.save()
        gardes.append(r)
    for r in existants.values():
        if r not in gardes:
            r.delete()
    f.resultats.set(gardes)


@transaction.atomic
def soumettre(f, user, terminer_analyse=False):
    if f.statut not in FicheSaisie.MODIFIABLES:
        raise _err("Cette fiche a déjà été soumise.")
    _peut_modifier(f, user)
    recalculer(f)
    erreurs = [a["message"] for a in f.anomalies if a["niveau"] == "ERREUR"]
    from labo_qualite import controle, moyens  # lots A6 et A7

    erreurs += controle.verifier_serie(f.analyse)
    if erreurs:
        f.save()
        raise ValidationError({"detail": "La fiche contient des erreurs à corriger avant soumission.", "anomalies": erreurs})
    _publier_resultats(f, user)
    moyens.enregistrer_utilisations(f, user)
    correction = f.statut == "EN_CORRECTION"
    f.statut, f.soumise_par, f.soumise_le = "SOUMISE", user, timezone.now()
    f.save()
    HistoriqueSaisie.objects.create(fiche=f, type_evenement="SOUMISSION", libelle="Fiche soumise" + (" après correction" if correction else ""), auteur=user, motif=f.motif_correction if correction else "",
                                    nouvelle={c: v["valeur"] for c, v in f.calculs.items()})
    if terminer_analyse and f.analyse and f.analyse.statut == "EN_COURS":
        from labo_reception import services as reception

        reception.terminer(f.analyse, user)
    if f.traitement_id:
        from . import traitement as trt

        trt.maj_statut(f.traitement)
    return f


def reouvrir(f, user, motif):
    if f.statut != "SOUMISE":
        raise _err("Seule une fiche soumise peut être rouverte.")
    from labo_circuit.services import verrou_correction

    verrou = verrou_correction(f)
    if verrou:
        raise _err(verrou)
    if not (motif or "").strip():
        raise _err("Indiquez le motif de la correction.", "motif")
    _peut_modifier(f, user)
    f.statut, f.motif_correction = "EN_CORRECTION", motif.strip()[:255]
    f.save(update_fields=["statut", "motif_correction", "updated_at"])
    HistoriqueSaisie.objects.create(fiche=f, type_evenement="REOUVERTURE", libelle="Fiche rouverte pour correction", motif=f.motif_correction, auteur=user)
    if f.traitement_id:
        from . import traitement as trt

        trt.maj_statut(f.traitement)
    return f


def annuler(f, user, motif):
    if f.statut != "EN_COURS":
        raise _err("Seule une fiche en cours de saisie peut être annulée.")
    if not (motif or "").strip():
        raise _err("Indiquez le motif de l'annulation.", "motif")
    _peut_modifier(f, user)
    f.statut = "ANNULEE"
    f.save(update_fields=["statut", "updated_at"])
    HistoriqueSaisie.objects.create(fiche=f, type_evenement="ANNULATION", libelle="Fiche annulée", motif=motif.strip()[:255], auteur=user)
    if f.traitement_id:
        from . import traitement as trt

        trt.maj_statut(f.traitement)
    return f


def ajouter_piece(f, fichier, user, champ="", legende=""):
    if f.statut not in FicheSaisie.MODIFIABLES:
        raise _err("Cette fiche n'est plus modifiable.")
    _peut_modifier(f, user)
    ext = os.path.splitext(fichier.name)[1].lower()
    if ext not in EXTENSIONS_PIECES:
        raise _err("Formats acceptés : JPG, PNG, WEBP, PDF.", "fichier")
    if fichier.size > TAILLE_PIECE_MAX:
        raise _err("Fichier trop volumineux (10 Mo maximum).", "fichier")
    if champ and champ not in {c["code"] for c in champs(f.version.structure) if c["type"] == "FICHIER"}:
        raise _err("Champ de pièce jointe inconnu.", "champ")
    p = PieceFiche.objects.create(fiche=f, champ=champ, fichier=fichier, nom_original=os.path.basename(fichier.name)[:255], taille=fichier.size, legende=(legende or "")[:255], ajoute_par=user)
    HistoriqueSaisie.objects.create(fiche=f, type_evenement="PIECE", champ=champ, libelle=f"Pièce ajoutée : {p.nom_original}", auteur=user)
    recalculer(f)
    f.save()
    return p


def supprimer_piece(p, user):
    f = p.fiche
    if f.statut not in FicheSaisie.MODIFIABLES:
        raise _err("Cette fiche n'est plus modifiable.")
    _peut_modifier(f, user)
    HistoriqueSaisie.objects.create(fiche=f, type_evenement="PIECE", champ=p.champ, libelle=f"Pièce retirée : {p.nom_original}", auteur=user)
    p.fichier.delete(save=False)
    p.delete()
    recalculer(f)
    f.save()
