"""Règles métier du Lot 8. Durées, méthode d'amortissement et comptes sont des hypothèses à valider avec l'Agent comptable."""
import io
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from referentiels.permissions import est_admin_daaf, est_encadrement_finance
from referentiels.services import get_parametre
from workflow import engine
from workflow.models import CircuitValidation

from .models import (
    CategorieImmobilisation, Depreciation, Immobilisation, Inventaire, LigneAmortissement, LigneInventaire, Maintenance, Mouvement, SortiePatrimoine,
)

D0 = Decimal("0")
UNITE = Decimal("1")


def q0(x):
    return Decimal(x).quantize(UNITE, rounding=ROUND_HALF_UP)


def fmt(x):
    return f"{Decimal(x):,.0f}".replace(",", " ") + " FCFA"


def _jour(v):
    if not v:
        return timezone.localdate()
    return v if isinstance(v, date) else date.fromisoformat(str(v))


def _refuser_si_daaf(user):
    if engine.est_qualifie(user, "DAAF"):
        raise ValidationError({"detail": "La DAAF valide les sorties : la demande est faite par le Service financier."})


# ---------------------------------------------------------------- Création et affectation
def mouvement(imm, type_mouvement, user, jour=None, motif="", depuis=""):
    return Mouvement.objects.create(immobilisation=imm, type_mouvement=type_mouvement, date_mouvement=_jour(jour), direction=imm.direction, localisation=imm.localisation,
                                    responsable=imm.responsable, motif=motif[:255], depuis=depuis[:255], par=user)


@transaction.atomic
def creer_immobilisation(user, **c):
    from referentiels.services import exercice_pour_date

    for k in ("designation", "categorie", "date_acquisition", "valeur_acquisition"):
        if not c.get(k):
            raise ValidationError({k: "Obligatoire."})
    if Decimal(c["valeur_acquisition"]) <= 0:
        raise ValidationError({"valeur_acquisition": "La valeur d'acquisition doit être strictement positive."})
    seuil = get_parametre("patrimoine_seuil_capitalisation", 0) or 0
    if seuil and Decimal(c["valeur_acquisition"]) < Decimal(str(seuil)):
        raise ValidationError({"valeur_acquisition": f"En dessous du seuil de capitalisation ({fmt(seuil)}) : ce bien n'est pas une immobilisation."})
    cat = c["categorie"]
    c.setdefault("date_mise_en_service", c["date_acquisition"])
    ex = exercice_pour_date(c["date_acquisition"])
    # Un bien acquis avant le premier exercice du système (reprise d'historique) n'a pas d'exercice d'acquisition.
    if cat.amortissable and not (c.get("duree_ans") or cat.duree_ans):
        raise ValidationError({"duree_ans": "Durée d'amortissement requise (catégorie amortissable sans durée par défaut)."})
    if Decimal(c.get("valeur_residuelle") or 0) > Decimal(c["valeur_acquisition"]):
        raise ValidationError({"valeur_residuelle": "La valeur résiduelle dépasse la valeur d'acquisition."})
    c["duree_ans"] = (c.get("duree_ans") or cat.duree_ans) if cat.amortissable else None
    imm = Immobilisation.objects.create(exercice_acquisition=ex, cree_par=user, **c)
    imm.numero = f"{cat.prefixe}-{imm.date_acquisition.year}-{imm.pk:05d}"
    imm.save(update_fields=["numero"])
    mouvement(imm, "ACQUISITION", user, imm.date_acquisition, "Entrée au patrimoine")
    return imm


@transaction.atomic
def immobiliser_depense(d, user, **c):
    """Crée l'immobilisation correspondant à un dossier de dépense liquidé ou payé (la dépense est déjà comptabilisée en classe 2 par le Lot 6)."""
    if d.statut not in ("LIQUIDE", "EN_ORDONNANCEMENT", "ORDONNANCE", "TRANSMIS_AC", "PRIS_EN_CHARGE", "PAYE"):
        raise ValidationError({"detail": "Le dossier doit être au moins liquidé pour être immobilisé."})
    deja = d.immobilisations.aggregate(s=Sum("valeur_acquisition"))["s"] or D0
    valeur = Decimal(c.get("valeur_acquisition") or (d.montant_liquide or d.montant_engage or d.montant_estime))
    if deja + valeur > (d.montant_liquide or d.montant_engage or d.montant_estime):
        raise ValidationError({"valeur_acquisition": "Le total immobilisé dépasse le montant du dossier de dépense."})
    c.setdefault("designation", d.objet)
    c.setdefault("date_acquisition", d.facture_date or d.date_commande or timezone.localdate())
    c.setdefault("fournisseur", d.fournisseur)
    c.setdefault("marche", d.marche)
    c.setdefault("direction", d.direction)
    c["valeur_acquisition"] = valeur
    return creer_immobilisation(user, dossier_depense=d, **c)


def _actif_requis(imm):
    if not imm.actif:
        raise ValidationError({"detail": "Ce bien est sorti du patrimoine."})


@transaction.atomic
def affecter(imm, user, direction=None, localisation=None, responsable=None, jour=None, motif=""):
    _actif_requis(imm)
    depuis = " / ".join(x for x in (imm.direction.nom if imm.direction else "", imm.localisation.chemin() if imm.localisation else "",
                                    (imm.responsable.get_full_name() or imm.responsable.username) if imm.responsable else "") if x)
    if not any((direction, localisation, responsable)):
        raise ValidationError({"detail": "Indiquez une direction, une localisation ou un responsable."})
    nouveau = bool(imm.direction_id or imm.localisation_id or imm.responsable_id)
    if direction:
        imm.direction = direction
    if localisation:
        imm.localisation = localisation
    if responsable:
        imm.responsable = responsable
    imm.save(update_fields=["direction", "localisation", "responsable"])
    return mouvement(imm, "TRANSFERT" if nouveau else "AFFECTATION", user, jour, motif, depuis)


@transaction.atomic
def restituer(imm, user, jour=None, motif=""):
    _actif_requis(imm)
    depuis = imm.responsable.get_full_name() if imm.responsable else ""
    imm.responsable = None
    imm.save(update_fields=["responsable"])
    return mouvement(imm, "RESTITUTION", user, jour, motif or "Restitution au service", depuis)


# ---------------------------------------------------------------- Amortissements
def base_amortissable(imm):
    return imm.valeur_acquisition - imm.valeur_residuelle


def fin_amortissement(imm):
    """Date de fin du plan d'amortissement (None si non amortissable)."""
    if not imm.categorie.amortissable or not imm.duree_ans:
        return None
    d = imm.date_mise_en_service
    try:
        return d.replace(year=d.year + imm.duree_ans) - timedelta(days=1)
    except ValueError:  # 29 février
        return d.replace(year=d.year + imm.duree_ans, day=28) - timedelta(days=1)


def amortissement_cumule(imm, au):
    """Cumul linéaire prorata temporis (en jours) au `au` inclus, arrêté à la date de sortie et plafonné à la base amortissable."""
    fin = fin_amortissement(imm)
    if fin is None or au < imm.date_mise_en_service:
        return D0
    limite = min(au, imm.date_sortie) if imm.date_sortie else au
    if limite < imm.date_mise_en_service:
        return D0
    if limite >= fin:
        return base_amortissable(imm)
    jours = (limite - imm.date_mise_en_service).days + 1
    total = (fin - imm.date_mise_en_service).days + 1
    return min(q0(base_amortissable(imm) * jours / total), base_amortissable(imm))


def depreciation_cumulee(imm, au=None):
    qs = imm.depreciations.all()
    if au:
        qs = qs.filter(date_constat__lte=au)
    return qs.aggregate(s=Sum("montant"))["s"] or D0


def vnc(imm, au=None):
    au = au or timezone.localdate()
    return imm.valeur_acquisition - amortissement_cumule(imm, au) - depreciation_cumulee(imm, au)


def plan_amortissement(imm):
    """Plan théorique par exercice (années civiles de l'exercice d'acquisition à la fin du plan)."""
    fin = fin_amortissement(imm)
    if fin is None:
        return []
    rows, annee = [], imm.date_mise_en_service.year
    while date(annee, 1, 1) <= (min(fin, imm.date_sortie) if imm.date_sortie else fin):
        debut, finy = date(annee, 1, 1), date(annee, 12, 31)
        cum_fin, cum_deb = amortissement_cumule(imm, finy), amortissement_cumule(imm, debut - timedelta(days=1))
        rows.append({"annee": annee, "dotation": cum_fin - cum_deb, "cumul": cum_fin, "vnc": imm.valeur_acquisition - cum_fin})
        annee += 1
    return rows


@transaction.atomic
def calculer_dotations(exercice, user):
    """(Re)calcule les dotations de l'exercice pour toutes les immobilisations amortissables ; les lignes déjà comptabilisées sont conservées."""
    veille = exercice.date_debut - timedelta(days=1)
    n = 0
    for imm in Immobilisation.objects.filter(date_mise_en_service__lte=exercice.date_fin, categorie__amortissable=True).select_related("categorie"):
        if imm.date_sortie and imm.date_sortie < exercice.date_debut:
            continue
        cum_fin = amortissement_cumule(imm, exercice.date_fin)
        dotation = cum_fin - amortissement_cumule(imm, veille)
        if dotation <= 0:
            continue
        ligne, cree = LigneAmortissement.objects.get_or_create(immobilisation=imm, exercice=exercice, defaults={"dotation": dotation, "cumul": cum_fin, "vnc": imm.valeur_acquisition - cum_fin})
        if not cree and ligne.statut == "CALCULE":
            ligne.dotation, ligne.cumul, ligne.vnc = dotation, cum_fin, imm.valeur_acquisition - cum_fin
            ligne.save()
        n += 1
    return n


def _compte(cat, champ, defaut_cle=None):
    c = getattr(cat, champ)
    if c is None:
        raise ValidationError({"detail": f"La catégorie {cat.code} n'a pas de compte ({champ.replace('compte_', '')}) : renseignez-le dans Catégories."})
    return c


@transaction.atomic
def comptabiliser_dotations(exercice, user):
    """Crée en brouillon l'écriture de dotation de l'exercice (journal OD), groupée par catégorie. Réservé à l'Agent comptable (contrôlé par la vue)."""
    from comptabilite_ecritures.models import JournalComptable
    from public_accounting.services import creer_ecriture

    lignes = list(LigneAmortissement.objects.filter(exercice=exercice, statut="CALCULE").select_related("immobilisation__categorie"))
    if not lignes:
        raise ValidationError({"detail": "Aucune dotation à comptabiliser : calculez d'abord les dotations de l'exercice."})
    par_cat = {}
    for l in lignes:
        par_cat.setdefault(l.immobilisation.categorie, D0)
        par_cat[l.immobilisation.categorie] += l.dotation
    corps = []
    for cat, montant in par_cat.items():
        corps.append({"compte": _compte(cat, "compte_dotation"), "debit": montant, "libelle": f"Dotation {cat.libelle}"})
        corps.append({"compte": _compte(cat, "compte_amortissement"), "credit": montant, "libelle": f"Amortissements {cat.libelle}"})
    e = creer_ecriture(user, journal=JournalComptable.objects.get(code="OD"), date_ecriture=exercice.date_fin, libelle=f"Dotations aux amortissements {exercice.code}",
                       lignes=corps, origine="AUTO", source_type="assets.dotations", source_id=exercice.pk, autoriser_cloture=True)
    LigneAmortissement.objects.filter(pk__in=[l.pk for l in lignes]).update(statut="COMPTABILISE", ecriture=e)
    return e, len(lignes)


@transaction.atomic
def constater_depreciation(imm, user, montant, motif, jour=None):
    montant = Decimal(montant)
    if montant == 0 or not (motif or "").strip():
        raise ValidationError({"detail": "Indiquez un montant non nul et un motif."})
    jour = _jour(jour)
    if montant > 0 and montant > vnc(imm, jour):
        raise ValidationError({"montant": f"La dépréciation dépasse la valeur nette comptable ({fmt(vnc(imm, jour))})."})
    if montant < 0 and -montant > depreciation_cumulee(imm, jour):
        raise ValidationError({"montant": "La reprise dépasse les dépréciations constatées."})
    return Depreciation.objects.create(immobilisation=imm, date_constat=jour, montant=montant, motif=motif, constate_par=user)


# ---------------------------------------------------------------- Maintenances
@transaction.atomic
def planifier_maintenance(imm, user, **c):
    _actif_requis(imm)
    if not c.get("description") or not c.get("date_prevue"):
        raise ValidationError({"detail": "Description et date prévue obligatoires."})
    return Maintenance.objects.create(immobilisation=imm, cree_par=user, **c)


@transaction.atomic
def demarrer_maintenance(m, user, jour=None):
    if m.statut != "PLANIFIEE":
        raise ValidationError({"detail": "Seule une maintenance planifiée peut démarrer."})
    _actif_requis(m.immobilisation)
    m.statut, m.date_debut = "EN_COURS", _jour(jour)
    m.save(update_fields=["statut", "date_debut"])
    m.immobilisation.statut = "EN_MAINTENANCE"
    m.immobilisation.save(update_fields=["statut"])
    return m


@transaction.atomic
def terminer_maintenance(m, user, cout=0, jour=None):
    if m.statut not in ("PLANIFIEE", "EN_COURS"):
        raise ValidationError({"detail": "Cette maintenance est déjà clôturée."})
    if Decimal(cout) < 0:
        raise ValidationError({"cout": "Coût invalide."})
    m.statut, m.date_fin, m.cout = "TERMINEE", _jour(jour), cout
    m.date_debut = m.date_debut or m.date_fin
    m.save()
    imm = m.immobilisation
    if imm.statut == "EN_MAINTENANCE" and not imm.maintenances.filter(statut="EN_COURS").exists():
        imm.statut = "EN_SERVICE"
        imm.save(update_fields=["statut"])
    if m.type_maintenance == "PREVENTIVE" and m.periodicite_jours and imm.actif:
        Maintenance.objects.create(immobilisation=imm, type_maintenance="PREVENTIVE", date_prevue=m.date_fin + timedelta(days=m.periodicite_jours), description=m.description,
                                   prestataire=m.prestataire, periodicite_jours=m.periodicite_jours, cree_par=user)
    return m


# ---------------------------------------------------------------- Sorties et réformes
def circuit_sortie():
    try:
        return CircuitValidation.objects.get(code="SORTIE_PATRIMOINE")
    except CircuitValidation.DoesNotExist:
        raise ValidationError({"detail": "Circuit « SORTIE_PATRIMOINE » introuvable : lancez setup_daaf_lot1."})


@transaction.atomic
def demander_sortie(imm, user, type_sortie, date_sortie=None, motif="", valeur_cession=0, acquereur="", request=None):
    _refuser_si_daaf(user)
    _actif_requis(imm)
    if type_sortie not in dict(SortiePatrimoine.TYPE_CHOICES):
        raise ValidationError({"type_sortie": "Type invalide."})
    if not (motif or "").strip():
        raise ValidationError({"motif": "Motivez la sortie."})
    if imm.sorties.filter(statut="DEMANDEE").exists():
        raise ValidationError({"detail": "Une demande de sortie est déjà en cours pour ce bien."})
    jour = _jour(date_sortie)
    if jour < imm.date_acquisition:
        raise ValidationError({"date_sortie": "La date de sortie précède l'acquisition."})
    if type_sortie == "CESSION" and Decimal(valeur_cession or 0) < 0:
        raise ValidationError({"valeur_cession": "Prix de cession invalide."})
    s = SortiePatrimoine.objects.create(immobilisation=imm, type_sortie=type_sortie, date_sortie=jour, motif=motif, valeur_cession=valeur_cession or 0, acquereur=acquereur,
                                        demande_par=user)
    try:
        inst = engine.demarrer(circuit_sortie(), objet_type="assets.SortiePatrimoine", objet_id=s.pk, objet_ref=imm.numero, libelle=f"{s.get_type_sortie_display()} : {imm.designation}",
                               montant=vnc(imm, jour), demandeur=user, request=request)
    except engine.ValidationError as e:
        raise ValidationError({"detail": str(e)})
    s.instance_validation = inst
    s.save(update_fields=["instance_validation"])
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return s


def appliquer_decision(instance):
    if instance.objet_type != "assets.SortiePatrimoine":
        return
    s = SortiePatrimoine.objects.select_related("immobilisation").filter(pk=instance.objet_id).first()
    if s is None or s.statut != "DEMANDEE":
        return
    imm = s.immobilisation
    if instance.statut != "APPROUVEE":
        s.statut = "REJETEE"
        s.save(update_fields=["statut"])
        return
    s.vnc_sortie = vnc(imm, s.date_sortie)
    s.statut = "APPROUVEE"
    s.save(update_fields=["vnc_sortie", "statut"])
    imm.statut, imm.date_sortie = SortiePatrimoine.STATUT_FINAL[s.type_sortie], s.date_sortie
    imm.save(update_fields=["statut", "date_sortie"])
    Maintenance.objects.filter(immobilisation=imm, statut__in=("PLANIFIEE", "EN_COURS")).update(statut="ANNULEE")
    mouvement(imm, "SORTIE", s.demande_par, s.date_sortie, f"{s.get_type_sortie_display()} : {s.motif}")


@transaction.atomic
def comptabiliser_sortie(s, user):
    """Écriture de sortie en brouillon : annulation du brut et des amortissements, valeur comptable de cession (81) et produit de cession (82)."""
    from comptabilite_ecritures.models import JournalComptable
    from public_accounting.services import compte_param, creer_ecriture

    if s.statut != "APPROUVEE":
        raise ValidationError({"detail": "Seule une sortie approuvée peut être comptabilisée."})
    imm = s.immobilisation
    cat = imm.categorie
    cumul = amortissement_cumule(imm, s.date_sortie)
    depre = depreciation_cumulee(imm, s.date_sortie)
    vnc_s = imm.valeur_acquisition - cumul - depre
    lignes = [{"compte": _compte(cat, "compte_immobilisation"), "credit": imm.valeur_acquisition, "libelle": f"Sortie {imm.numero}"}]
    if cumul > 0:
        lignes.append({"compte": _compte(cat, "compte_amortissement"), "debit": cumul, "libelle": "Annulation des amortissements"})
    if depre > 0:
        from comptabilite_ecritures.models import CompteComptable

        c29 = CompteComptable.objects.filter(numero="29").first()
        if c29 is None:
            raise ValidationError({"detail": "Compte 29 (dépréciations) introuvable."})
        lignes.append({"compte": c29, "debit": depre, "libelle": "Annulation des dépréciations"})
    if vnc_s > 0:
        from comptabilite_ecritures.models import CompteComptable

        c81 = CompteComptable.objects.filter(numero="81").first()
        if c81 is None:
            raise ValidationError({"detail": "Compte 81 (valeurs comptables des cessions) introuvable."})
        lignes.append({"compte": c81, "debit": vnc_s, "libelle": "Valeur comptable de la sortie"})
    if s.valeur_cession > 0:
        from comptabilite_ecritures.models import CompteComptable

        c82 = CompteComptable.objects.filter(numero="82").first()
        if c82 is None:
            raise ValidationError({"detail": "Compte 82 (produits des cessions) introuvable."})
        lignes.append({"compte": compte_param("TIERS_DIVERS"), "debit": s.valeur_cession, "libelle": f"Prix de cession {s.acquereur}".strip(), "tiers": imm.fournisseur})
        lignes.append({"compte": c82, "credit": s.valeur_cession, "libelle": "Produit de cession"})
    e = creer_ecriture(user, journal=JournalComptable.objects.get(code="OD"), date_ecriture=s.date_sortie, libelle=f"Sortie du patrimoine {imm.numero}", lignes=lignes,
                       origine="AUTO", source_type="assets.SortiePatrimoine", source_id=s.pk)
    s.ecriture, s.statut = e, "COMPTABILISEE"
    s.save(update_fields=["ecriture", "statut"])
    return e


# ---------------------------------------------------------------- Inventaires physiques
@transaction.atomic
def ouvrir_inventaire(user, libelle, exercice, date_inventaire=None, direction=None, localisation=None):
    if not (libelle or "").strip():
        raise ValidationError({"libelle": "Libellé obligatoire."})
    inv = Inventaire.objects.create(libelle=libelle, exercice=exercice, date_inventaire=_jour(date_inventaire), direction=direction, localisation=localisation, cree_par=user)
    qs = Immobilisation.objects.filter(statut__in=Immobilisation.ACTIFS)
    if direction:
        qs = qs.filter(direction=direction)
    if localisation:
        ids = {localisation.pk}
        front = [localisation.pk]
        from .models import Localisation

        while front:
            front = list(Localisation.objects.filter(parent_id__in=front).values_list("pk", flat=True))
            ids.update(front)
        qs = qs.filter(localisation_id__in=ids)
    LigneInventaire.objects.bulk_create([LigneInventaire(inventaire=inv, immobilisation=i) for i in qs])
    if not inv.lignes.exists():
        raise ValidationError({"detail": "Aucun bien à inventorier dans ce périmètre."})
    return inv


@transaction.atomic
def pointer(inv, user, immobilisation=None, code=None, constat="PRESENT", localisation=None, observation=""):
    if inv.statut != "OUVERT":
        raise ValidationError({"detail": "Cet inventaire est clos."})
    if constat not in dict(LigneInventaire.CONSTAT_CHOICES) or constat == "A_VERIFIER":
        raise ValidationError({"constat": "Constat invalide."})
    if immobilisation is None and code:
        code = code.strip()
        if code.upper().startswith("LANEMA|"):
            code = code.split("|", 1)[1]
        immobilisation = Immobilisation.objects.filter(Q(numero__iexact=code) | Q(qr_jeton=code)).first()
    if immobilisation is None:
        raise ValidationError({"detail": "Bien introuvable."})
    ligne = inv.lignes.filter(immobilisation=immobilisation).first()
    if ligne is None:
        raise ValidationError({"detail": f"{immobilisation.numero} n'est pas attendu dans ce périmètre d'inventaire."})
    if localisation and constat == "PRESENT" and localisation.pk != immobilisation.localisation_id:
        constat = "DEPLACE"
    ligne.constat, ligne.localisation_constatee, ligne.observation = constat, localisation, observation[:255]
    ligne.verifie_par, ligne.verifie_le = user, timezone.now()
    ligne.save()
    return ligne


def resume_inventaire(inv):
    c = {k: 0 for k, _ in LigneInventaire.CONSTAT_CHOICES}
    for r in inv.lignes.values("constat").annotate(n=Count("id")):
        c[r["constat"]] = r["n"]
    total = sum(c.values())
    return {"total": total, "constats": c, "verifies": total - c["A_VERIFIER"], "ecarts": c["ABSENT"] + c["DEPLACE"] + c["ENDOMMAGE"], "avancement": round((total - c["A_VERIFIER"]) * 100 / total, 1) if total else 0.0}


@transaction.atomic
def cloturer_inventaire(inv, user, forcer=False):
    if inv.statut != "OUVERT":
        raise ValidationError({"detail": "Cet inventaire est déjà clos."})
    r = resume_inventaire(inv)
    if r["constats"]["A_VERIFIER"] and not forcer:
        raise ValidationError({"detail": f"{r['constats']['A_VERIFIER']} bien(s) restent à vérifier : pointez-les ou confirmez la clôture (ils seront considérés introuvables)."})
    inv.lignes.filter(constat="A_VERIFIER").update(constat="ABSENT", observation="Non pointé à la clôture")
    inv.statut, inv.clos_le = "CLOS", timezone.localdate()
    inv.save(update_fields=["statut", "clos_le"])
    return inv


@transaction.atomic
def regulariser_ligne(ligne, user):
    """Régularise un écart de localisation en transférant le bien à l'emplacement constaté."""
    if ligne.inventaire.statut != "CLOS":
        raise ValidationError({"detail": "Régularisez après la clôture de l'inventaire."})
    if ligne.constat != "DEPLACE" or ligne.localisation_constatee is None:
        raise ValidationError({"detail": "Seul un écart de localisation peut être régularisé."})
    if ligne.regularise:
        raise ValidationError({"detail": "Écart déjà régularisé."})
    affecter(ligne.immobilisation, user, localisation=ligne.localisation_constatee, motif=f"Régularisation de l'inventaire « {ligne.inventaire.libelle} »")
    ligne.regularise = True
    ligne.save(update_fields=["regularise"])
    return ligne


# ---------------------------------------------------------------- QR codes et étiquettes
def contenu_qr(imm):
    return f"LANEMA|{imm.numero}"


def qr_svg(imm):
    from reportlab.graphics import renderSVG
    from reportlab.graphics.barcode import qr
    from reportlab.graphics.shapes import Drawing

    w = qr.QrCodeWidget(contenu_qr(imm))
    x0, y0, x1, y1 = w.getBounds()
    d = Drawing(200, 200, transform=[200.0 / (x1 - x0), 0, 0, 200.0 / (y1 - y0), 0, 0])
    d.add(w)
    return renderSVG.drawToString(d)


def etiquettes_pdf(biens):
    from reportlab.graphics import renderPDF
    from reportlab.graphics.barcode import qr
    from reportlab.graphics.shapes import Drawing
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import cm
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    larg, haut, cols, rows = 6.4 * cm, 3.6 * cm, 3, 7
    for i, imm in enumerate(biens):
        pos = i % (cols * rows)
        if i and pos == 0:
            c.showPage()
        x, y = 1 * cm + (pos % cols) * larg, A4[1] - 1.2 * cm - (pos // cols + 1) * haut
        c.setStrokeColorRGB(0.8, 0.8, 0.8)
        c.rect(x, y, larg - 0.2 * cm, haut - 0.2 * cm)
        w = qr.QrCodeWidget(contenu_qr(imm))
        x0, y0, x1, y1 = w.getBounds()
        taille = 2.8 * cm
        d = Drawing(taille, taille, transform=[taille / (x1 - x0), 0, 0, taille / (y1 - y0), 0, 0])
        d.add(w)
        renderPDF.draw(d, c, x + 0.2 * cm, y + 0.3 * cm)
        c.setFont("Helvetica-Bold", 8)
        c.drawString(x + 3.2 * cm, y + 2.5 * cm, "LANEMA")
        c.setFont("Helvetica-Bold", 7.5)
        c.drawString(x + 3.2 * cm, y + 2.0 * cm, imm.numero or "")
        c.setFont("Helvetica", 6.5)
        for k, ligne in enumerate(_couper(imm.designation, 22)[:3]):
            c.drawString(x + 3.2 * cm, y + 1.5 * cm - k * 0.35 * cm, ligne)
    c.save()
    return buf.getvalue()


def _couper(texte, n):
    mots, lignes, cur = texte.split(), [], ""
    for m in mots:
        if len(cur) + len(m) + 1 > n and cur:
            lignes.append(cur)
            cur = m
        else:
            cur = f"{cur} {m}".strip()
    return lignes + ([cur] if cur else [])


# ---------------------------------------------------------------- États patrimoniaux
def ligne_registre(imm, au):
    cumul = amortissement_cumule(imm, au)
    depre = depreciation_cumulee(imm, au)
    return {
        "id": imm.pk, "numero": imm.numero, "designation": imm.designation, "categorie": imm.categorie.libelle, "categorie_code": imm.categorie.code, "statut": imm.statut,
        "statut_libelle": imm.get_statut_display(), "date_acquisition": imm.date_acquisition, "valeur_acquisition": imm.valeur_acquisition, "amortissements": cumul,
        "depreciations": depre, "vnc": imm.valeur_acquisition - cumul - depre, "direction": imm.direction.nom if imm.direction else None,
        "localisation": imm.localisation.chemin() if imm.localisation else None, "responsable": (imm.responsable.get_full_name() or imm.responsable.username) if imm.responsable else None,
        "fournisseur": imm.fournisseur.raison_sociale if imm.fournisseur else None, "numero_serie": imm.numero_serie,
    }


def registre(au=None, **filtres):
    au = au or timezone.localdate()
    qs = Immobilisation.objects.filter(date_acquisition__lte=au).select_related("categorie", "direction", "localisation", "responsable", "fournisseur")
    for k, v in filtres.items():
        if v:
            qs = qs.filter(**{k: v})
    rows = [ligne_registre(i, au) for i in qs if not (i.date_sortie and i.date_sortie <= au and not filtres.get("statut"))]
    return rows


def etat_par_categorie(exercice):
    """Tableau patrimonial : brut, acquisitions, sorties, amortissements, VNC par catégorie à la fin de l'exercice."""
    fin, deb = exercice.date_fin, exercice.date_debut
    out = {}
    for imm in Immobilisation.objects.filter(date_acquisition__lte=fin).select_related("categorie"):
        sorti = imm.date_sortie and imm.date_sortie <= fin
        c = out.setdefault(imm.categorie.pk, {"categorie": imm.categorie.libelle, "code": imm.categorie.code, "ouverture": D0, "acquisitions": D0, "sorties": D0, "brut": D0,
                                              "amortissements": D0, "dotation": D0, "depreciations": D0, "vnc": D0, "nombre": 0})
        if imm.date_acquisition < deb:
            c["ouverture"] += imm.valeur_acquisition
        else:
            c["acquisitions"] += imm.valeur_acquisition
        if sorti:
            c["sorties"] += imm.valeur_acquisition
            continue
        cum = amortissement_cumule(imm, fin)
        dep = depreciation_cumulee(imm, fin)
        c["brut"] += imm.valeur_acquisition
        c["amortissements"] += cum
        c["dotation"] += cum - amortissement_cumule(imm, deb - timedelta(days=1))
        c["depreciations"] += dep
        c["vnc"] += imm.valeur_acquisition - cum - dep
        c["nombre"] += 1
    return sorted(out.values(), key=lambda r: r["code"])


def fiche_vie(imm):
    return {"mouvements": list(imm.mouvements.values("type_mouvement", "date_mouvement", "motif", "depuis", "direction__nom", "localisation__libelle", "par__username")),
            "plan": plan_amortissement(imm), "vnc": vnc(imm), "amortissement_cumule": amortissement_cumule(imm, timezone.localdate()), "depreciation_cumulee": depreciation_cumulee(imm)}


# ---------------------------------------------------------------- Alertes et tableau de bord
def alertes():
    today = timezone.localdate()
    horizon = today + timedelta(days=int(get_parametre("patrimoine_alerte_jours", 30) or 30))
    out = []

    def add(niveau, titre, detail, lien):
        out.append({"niveau": niveau, "titre": titre, "detail": detail, "lien": lien})

    for i in Immobilisation.objects.filter(statut__in=Immobilisation.ACTIFS, garantie_fin__isnull=False, garantie_fin__lte=horizon, garantie_fin__gte=today - timedelta(days=30)):
        add("critique" if i.garantie_fin < today else "avertissement", f"{i.numero} : garantie " + ("expirée" if i.garantie_fin < today else "bientôt expirée"), f"{i.designation} - échéance le {i.garantie_fin:%d/%m/%Y}", "registre")
    for m in Maintenance.objects.filter(statut="PLANIFIEE", date_prevue__lte=horizon).select_related("immobilisation"):
        add("critique" if m.date_prevue < today else "avertissement", f"{m.immobilisation.numero} : maintenance " + ("en retard" if m.date_prevue < today else "à prévoir"), f"{m.description} - prévue le {m.date_prevue:%d/%m/%Y}", "maintenances")
    for i in Immobilisation.objects.filter(statut__in=Immobilisation.ACTIFS).filter(Q(localisation__isnull=True) | Q(responsable__isnull=True)).select_related("categorie")[:50]:
        manque = "localisation" if i.localisation_id is None else "responsable"
        add("avertissement", f"{i.numero} : {manque} non renseigné(e)", i.designation, "registre")
    mois = int(get_parametre("patrimoine_inventaire_mois", 12) or 12)
    dernier = Inventaire.objects.filter(statut="CLOS").order_by("-date_inventaire").values_list("date_inventaire", flat=True).first()
    if Immobilisation.objects.filter(statut__in=Immobilisation.ACTIFS).exists() and (dernier is None or dernier < today - timedelta(days=30 * mois)):
        add("avertissement", "Inventaire physique à réaliser", "Aucun inventaire clos depuis plus de %d mois." % mois if dernier else "Aucun inventaire physique n'a été réalisé.", "inventaires")
    for s in SortiePatrimoine.objects.filter(statut="APPROUVEE"):
        add("avertissement", f"Sortie de {s.immobilisation.numero} à comptabiliser", s.get_type_sortie_display(), "sorties")
    ordre = {"critique": 0, "avertissement": 1}
    return sorted(out, key=lambda a: ordre[a["niveau"]])


def actions_possibles(user, imm):
    a = []
    if not est_encadrement_finance(user):
        return a
    if imm.actif:
        a += ["affecter", "restituer", "maintenance", "depreciation", "sortie"]
    return a


def dashboard(exercice):
    today = timezone.localdate()
    actifs = Immobilisation.objects.filter(statut__in=Immobilisation.ACTIFS).select_related("categorie")
    brut = cum = depre = D0
    par_cat = {}
    for i in actifs:
        c, d = amortissement_cumule(i, today), depreciation_cumulee(i, today)
        brut, cum, depre = brut + i.valeur_acquisition, cum + c, depre + d
        r = par_cat.setdefault(i.categorie.libelle, {"nombre": 0, "brut": D0, "vnc": D0})
        r["nombre"] += 1
        r["brut"] += i.valeur_acquisition
        r["vnc"] += i.valeur_acquisition - c - d
    acq = Immobilisation.objects.filter(date_acquisition__range=(exercice.date_debut, exercice.date_fin)).aggregate(s=Sum("valeur_acquisition"), n=Count("id"))
    par_statut = {s: 0 for s, _ in Immobilisation.STATUT_CHOICES}
    for r in Immobilisation.objects.values("statut").annotate(n=Count("id")):
        par_statut[r["statut"]] = r["n"]
    inv = Inventaire.objects.filter(statut="OUVERT").first()
    return {
        "nombre": actifs.count(), "brut": brut, "amortissements": cum, "depreciations": depre, "vnc": brut - cum - depre, "par_categorie": par_cat, "par_statut": par_statut,
        "acquisitions": {"nombre": acq["n"] or 0, "montant": acq["s"] or D0},
        "maintenances": {"en_cours": Maintenance.objects.filter(statut="EN_COURS").count(), "planifiees": Maintenance.objects.filter(statut="PLANIFIEE").count(),
                         "cout_exercice": Maintenance.objects.filter(statut="TERMINEE", date_fin__range=(exercice.date_debut, exercice.date_fin)).aggregate(s=Sum("cout"))["s"] or D0},
        "inventaire_en_cours": {"id": inv.pk, **resume_inventaire(inv), "libelle": inv.libelle} if inv else None,
        "sorties_en_validation": SortiePatrimoine.objects.filter(statut="DEMANDEE").count(), "dotations_a_comptabiliser": LigneAmortissement.objects.filter(exercice=exercice, statut="CALCULE").count(),
        "alertes": alertes(),
    }


# ---------------------------------------------------------------- Mise en place des catégories
CATEGORIES_DEFAUT = [
    # code, libellé, préfixe, compte immo, amortissable, durée (hypothèse à confirmer)
    ("TERRAIN", "Terrains", "TER", "22", False, None),
    ("BATIMENT", "Bâtiments et agencements", "BAT", "23", True, 20),
    ("LABO", "Matériel et équipements de laboratoire", "LAB", "24", True, 8),
    ("INFO", "Matériel informatique", "INF", "24", True, 3),
    ("MOBILIER", "Mobilier et matériel de bureau", "MOB", "24", True, 10),
    ("TRANSPORT", "Matériel de transport", "VEH", "24", True, 5),
    ("INCORP", "Logiciels et immobilisations incorporelles", "INC", "21", True, 3),
]


def seed_categories():
    from comptabilite_ecritures.models import CompteComptable

    c28, c68 = CompteComptable.objects.filter(numero="28").first(), CompteComptable.objects.filter(numero="68").first()
    n = 0
    for code, lib, pre, immo, amort, duree in CATEGORIES_DEFAUT:
        _, cree = CategorieImmobilisation.objects.get_or_create(code=code, defaults={
            "libelle": lib, "prefixe": pre, "compte_immobilisation": CompteComptable.objects.filter(numero=immo).first(),
            "compte_amortissement": c28 if amort else None, "compte_dotation": c68 if amort else None, "amortissable": amort, "duree_ans": duree})
        n += cree
    return n
