"""Règles métier de la chaîne de dépense (Lot 3)."""
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from budget import services as bsvc
from budget.models import LigneBudgetaire, MouvementExecution
from budget.permissions import est_agence_comptable, est_responsable
from referentiels.models import ExerciceBudgetaire
from referentiels.permissions import est_encadrement_finance, est_membre_finance
from workflow import engine
from workflow.audit import journaliser
from workflow.models import CircuitValidation

from .models import DepenseRecurrente, DossierDepense, HistoriqueDossier, TransmissionAC

AVEC_COMMANDE = ("ACHAT", "PRESTATION")
ETAPES = [  # (code, libellé) - frise des 10 étapes du workflow
    ("BESOIN", "Expression du besoin"), ("VALIDATION", "Validation du responsable de service"), ("CONTROLE", "Contrôle budgétaire DAAF"),
    ("ENGAGEMENT", "Engagement"), ("COMMANDE", "Commande et livraison"), ("SERVICE_FAIT", "Certification du service fait"),
    ("LIQUIDATION", "Liquidation"), ("ORDONNANCEMENT", "Ordonnancement"), ("TRANSMISSION", "Transmission à l'Agence comptable"),
    ("PAIEMENT", "Prise en charge et paiement"),
]
# étape atteinte (1..10) selon le statut, pour la frise
RANG = {"BROUILLON": 1, "EN_VALIDATION": 2, "VALIDE": 4, "ENGAGE": 5, "COMMANDE": 6, "SERVICE_FAIT": 7, "LIQUIDE": 8, "EN_ORDONNANCEMENT": 8,
        "ORDONNANCE": 9, "TRANSMIS_AC": 10, "PRIS_EN_CHARGE": 10, "PAYE": 11, "REJETE": 2, "REJETE_AC": 9, "ANNULE": 0}


def hist(d, action, libelle, user=None, commentaire=""):
    HistoriqueDossier.objects.create(dossier=d, action=action, libelle=libelle, acteur=user, commentaire=commentaire or "")


def fmt(v):
    return f"{Decimal(v):,.0f} FCFA".replace(",", " ")


def circuit(code):
    try:
        return CircuitValidation.objects.get(code=code)
    except CircuitValidation.DoesNotExist:
        raise ValidationError({"detail": f"Circuit de validation « {code} » introuvable : lancez setup_daaf_lot1."})


def exercice_en_cours(jour=None):
    jour = jour or timezone.localdate()
    ex = ExerciceBudgetaire.objects.filter(date_debut__lte=jour, date_fin__gte=jour).first() or ExerciceBudgetaire.objects.filter(est_courant=True).first()
    if ex is None:
        raise ValidationError({"detail": "Aucun exercice budgétaire défini."})
    return ex


def verifier_exercice_ouvert(d):
    if d.exercice.statut != "OUVERT":
        raise ValidationError({"detail": f"L'exercice {d.exercice.code} n'est pas ouvert."})


# ----- Droits métier -----
def peut_certifier(user, d):
    if user.pk == d.demandeur_id and not est_encadrement_finance(user):
        return False
    if est_encadrement_finance(user):
        return True
    if user in engine.superieurs_de(d.demandeur):
        return True
    p = getattr(user, "profile", None)
    return bool(est_responsable(user) and p and p.direction_id == d.direction_id)


def peut_voir(user, d):
    if est_membre_finance(user) or d.demandeur_id == user.pk:
        return True
    p = getattr(user, "profile", None)
    return bool(est_responsable(user) and p and p.direction_id == d.direction_id)


def actions_possibles(user, d):
    """Actions que `user` peut déclencher sur ce dossier dans son état actuel."""
    fin, ac = est_encadrement_finance(user), est_agence_comptable(user)
    st, a = d.statut, []
    est_dem = d.demandeur_id == user.pk
    if st == "BROUILLON":
        if est_dem or fin:
            a += [("soumettre", "Soumettre à validation"), ("annuler", "Annuler")]
    elif st == "REJETE":
        if est_dem or fin:
            a.append(("reouvrir", "Corriger et resoumettre"))
    elif st == "VALIDE" and fin:
        a += [("engager", "Engager la dépense"), ("annuler", "Annuler")]
    elif st == "ENGAGE":
        if fin and d.type_depense in AVEC_COMMANDE:
            a.append(("commander", "Passer la commande"))
        if d.type_depense not in AVEC_COMMANDE and peut_certifier(user, d):
            a.append(("certifier", "Certifier le service fait"))
        if fin:
            a.append(("annuler", "Annuler (libère le crédit)"))
    elif st == "COMMANDE":
        if peut_certifier(user, d):
            a.append(("certifier", "Certifier le service fait"))
        if fin:
            a.append(("annuler", "Annuler (libère le crédit)"))
    elif st == "SERVICE_FAIT" and fin:
        a += [("liquider", "Liquider (facture)"), ("annuler", "Annuler (libère le crédit)")]
    elif st == "LIQUIDE" and fin and not engine.est_qualifie(user, "DAAF"):
        a.append(("ordonnancer", "Soumettre à l'ordonnancement"))
    elif st == "ORDONNANCE" and fin:
        a.append(("transmettre", "Transmettre à l'Agence comptable"))
    elif st == "TRANSMIS_AC" and ac:
        a += [("prendre_en_charge", "Prendre en charge"), ("rejeter_ac", "Rejeter")]
    elif st == "PRIS_EN_CHARGE" and ac:
        a.append(("payer", "Enregistrer le paiement"))
    elif st == "REJETE_AC" and fin:
        a.append(("reprendre", "Reprendre le dossier"))
    if st not in ("PAYE", "ANNULE") and (est_dem or fin or ac):
        a.append(("ajouter_piece", "Ajouter une pièce"))
    return [{"code": c, "libelle": l} for c, l in a]


def controle_budgetaire(d):
    """Aide à la décision de la DAAF : crédit disponible de la ligne visée."""
    if not d.ligne_id:
        return {"ligne": None, "suffisant": None, "message": "Aucune ligne budgétaire n'est encore rattachée à ce dossier."}
    s = bsvc.situation_ligne(d.ligne)
    dispo = s["disponible"]
    return {"ligne": {"id": d.ligne_id, "code": d.ligne.code, "libelle": d.ligne.libelle}, "credit_actuel": s["credit_actuel"], "engage": s["engage"],
            "disponible": dispo, "montant_demande": d.montant_estime, "suffisant": dispo >= d.montant_estime,
            "message": "Crédit suffisant." if dispo >= d.montant_estime else f"Crédit insuffisant : disponible {fmt(dispo)}."}


# ----- Création et besoin -----
@transaction.atomic
def creer_dossier(user, **champs):
    ex = champs.pop("exercice", None) or exercice_en_cours()
    p = getattr(user, "profile", None)
    direction = champs.pop("direction", None) or (p.direction if p else None)
    if direction is None:
        raise ValidationError({"direction": "Votre compte n'est rattaché à aucune direction."})
    if not est_membre_finance(user) and p and p.direction_id != direction.pk:
        raise ValidationError({"direction": "Vous ne pouvez créer des demandes que pour votre propre direction."})
    marche = champs.get("marche")
    if marche is not None:
        from procurement.services import verifier_depense

        verifier_depense(marche, champs.get("montant_estime") or 0)
    d = DossierDepense.objects.create(exercice=ex, direction=direction, demandeur=user, **champs)
    hist(d, "BESOIN", "Besoin exprimé", user)
    return d


@transaction.atomic
def soumettre(d, user, request=None):
    if d.statut != "BROUILLON":
        raise ValidationError({"detail": "Seul un brouillon peut être soumis."})
    verifier_exercice_ouvert(d)
    if d.montant_estime <= 0:
        raise ValidationError({"montant_estime": "Le montant estimé doit être strictement positif."})
    if d.ligne_id and d.ligne.exercice_id != d.exercice_id:
        raise ValidationError({"ligne": "La ligne budgétaire n'appartient pas à l'exercice du dossier."})
    if engine.est_qualifie(d.demandeur, "DAAF"):
        raise ValidationError({"detail": "La DAAF valide les dossiers : un autre agent doit saisir la demande."})
    if not engine.superieurs_de(d.demandeur):
        raise ValidationError({"detail": "Aucun supérieur hiérarchique n'est défini pour le demandeur : la DAAF doit le renseigner (Administration financière > Hiérarchie)."})
    try:
        inst = engine.demarrer(circuit("DEPENSE_BESOIN"), objet_type="expenses.DossierDepense", objet_id=d.pk, objet_ref=d.numero, libelle=d.objet,
                               montant=d.montant_estime, demandeur=d.demandeur, request=request)
    except engine.ValidationError as e:
        raise ValidationError({"detail": str(e)})
    d.instance_validation, d.statut, d.soumis_le = inst, "EN_VALIDATION", timezone.now()
    d.save(update_fields=["instance_validation", "statut", "soumis_le"])
    hist(d, "SOUMISSION", "Soumis à validation (responsable de service puis DAAF)", user)
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return d


def reouvrir(d, user):
    if d.statut != "REJETE":
        raise ValidationError({"detail": "Seul un dossier rejeté peut être rouvert."})
    d.statut = "BROUILLON"
    d.save(update_fields=["statut"])
    hist(d, "REOUVERTURE", "Dossier rouvert pour correction", user)
    return d


# ----- Réaction aux circuits de validation -----
def appliquer_decision(instance):
    d = DossierDepense.objects.filter(pk=instance.objet_id).first()
    if d is None:
        return
    code = instance.circuit.code
    dernier = instance.actions.last()
    motif = dernier.commentaire if dernier and dernier.decision == "REJETE" else ""
    if code == "DEPENSE_BESOIN" and d.statut == "EN_VALIDATION":
        if instance.statut == "APPROUVEE":
            d.statut = "VALIDE"
            hist(d, "VALIDATION", "Besoin validé (responsable de service et DAAF)")
        else:
            d.statut, d.motif_rejet = "REJETE", motif
            hist(d, "REJET", "Besoin rejeté", dernier.acteur if dernier else None, motif)
        d.save(update_fields=["statut", "motif_rejet"])
    elif code == "ORDONNANCEMENT" and d.statut == "EN_ORDONNANCEMENT":
        if instance.statut == "APPROUVEE":
            try:
                _ordonnancer_effectif(d, dernier.acteur if dernier else None)
            except ValidationError as e:  # cohérence budgétaire rompue entre-temps
                d.statut = "LIQUIDE"
                d.save(update_fields=["statut"])
                hist(d, "REJET", "Ordonnancement impossible", None, str(e.detail))
        else:
            d.statut = "LIQUIDE"
            d.save(update_fields=["statut"])
            hist(d, "REJET", "Ordonnancement refusé par la DAAF", dernier.acteur if dernier else None, motif)


# ----- Mouvements budgétaires -----
def _mouvement(d, typ, montant, user, jour=None, libelle=""):
    jour = jour or timezone.localdate()
    bsvc.verifier_mouvement(d.ligne, typ, montant, jour)
    m = MouvementExecution.objects.create(ligne=d.ligne, type_mouvement=typ, montant=montant, date_mouvement=jour, reference=d.numero,
                                          libelle=libelle or d.objet[:250], saisi_par=user)
    bsvc.synchroniser_kpi(d.exercice)
    return m


def _sync_kpi(d):
    from daaf_finance.models import Depense

    cat = "INVESTISSEMENT" if d.ligne and d.ligne.nature == "INVESTISSEMENT" else "FONCTIONNEMENT"
    vals = dict(direction=d.direction, categorie=cat, prestation_associee=d.objet[:255], fournisseur_nom=(d.fournisseur.raison_sociale if d.fournisseur else ""),
                montant=d.montant_engage or d.montant_estime, date_engagement=d.engage_le or timezone.localdate(),
                statut="PAYEE" if d.statut == "PAYE" else "ENGAGEE", date_paiement=d.date_paiement)
    if d.depense_kpi_id:
        for k, v in vals.items():
            setattr(d.depense_kpi, k, v)
        d.depense_kpi.save()
    else:
        d.depense_kpi = Depense.objects.create(reference=d.numero, **vals)
        d.save(update_fields=["depense_kpi"])


# ----- Étapes d'exécution -----
@transaction.atomic
def engager(d, user, ligne=None, montant=None):
    if d.statut != "VALIDE":
        raise ValidationError({"detail": "Seul un besoin validé peut être engagé."})
    verifier_exercice_ouvert(d)
    ligne = ligne or d.ligne
    if ligne is None:
        raise ValidationError({"ligne": "Choisissez la ligne budgétaire à imputer."})
    if ligne.exercice_id != d.exercice_id:
        raise ValidationError({"ligne": "La ligne n'appartient pas à l'exercice du dossier."})
    montant = Decimal(montant) if montant is not None else d.montant_estime
    d.ligne = ligne
    _mouvement(d, "ENGAGEMENT", montant, user, libelle=f"Engagement {d.objet}"[:250])
    d.statut, d.montant_engage, d.engage_le, d.engage_par = "ENGAGE", montant, timezone.localdate(), user
    d.numero_engagement = f"ENG-{d.exercice.code}-{d.pk:05d}"
    d.save()
    _sync_kpi(d)
    hist(d, "ENGAGEMENT", f"Engagé : {fmt(montant)} sur {ligne.code} ({d.numero_engagement})", user)
    return d


@transaction.atomic
def commander(d, user, fournisseur, reference="", date_commande=None, date_livraison_prevue=None):
    if d.statut != "ENGAGE" or d.type_depense not in AVEC_COMMANDE:
        raise ValidationError({"detail": "Une commande ne se passe que sur un achat ou une prestation engagé."})
    if fournisseur is None:
        raise ValidationError({"fournisseur": "Le fournisseur est obligatoire."})
    if fournisseur.bloque or not fournisseur.actif:
        raise ValidationError({"fournisseur": "Ce fournisseur est bloqué ou inactif."})
    if d.marche_id:
        from procurement.services import verifier_fournisseur_depense

        verifier_fournisseur_depense(d, fournisseur)
    d.fournisseur, d.reference_commande = fournisseur, reference or ""
    d.date_commande, d.date_livraison_prevue = date_commande or timezone.localdate(), date_livraison_prevue
    d.statut = "COMMANDE"
    d.save()
    _sync_kpi(d)
    hist(d, "COMMANDE", f"Commande passée à {fournisseur.raison_sociale}" + (f" ({reference})" if reference else ""), user)
    return d


@transaction.atomic
def certifier(d, user, jour=None, montant=None, commentaire=""):
    attendu = "COMMANDE" if d.type_depense in AVEC_COMMANDE else "ENGAGE"
    if d.statut != attendu:
        raise ValidationError({"detail": "Le service fait se certifie après la commande (achats, prestations) ou l'engagement (autres dépenses)."})
    if not peut_certifier(user, d):
        raise ValidationError({"detail": "Vous ne pouvez pas certifier ce service fait (ni le demandeur lui-même)."})
    montant = Decimal(montant) if montant is not None else d.montant_engage
    if montant <= 0 or montant > d.montant_engage:
        raise ValidationError({"montant": f"Le montant certifié doit être compris entre 1 et {fmt(d.montant_engage)}."})
    d.statut, d.service_fait_le, d.service_fait_par = "SERVICE_FAIT", jour or timezone.localdate(), user
    d.service_fait_montant, d.service_fait_commentaire = montant, commentaire or ""
    d.save()
    hist(d, "SERVICE_FAIT", f"Service fait certifié : {fmt(montant)}", user, commentaire)
    return d


@transaction.atomic
def liquider(d, user, facture_numero, facture_date, montant=None):
    if d.statut != "SERVICE_FAIT":
        raise ValidationError({"detail": "La liquidation suit la certification du service fait."})
    if not (facture_numero or "").strip():
        raise ValidationError({"facture_numero": "Le numéro de la facture est obligatoire."})
    if d.type_depense in AVEC_COMMANDE and not d.pieces.filter(type_piece="FACTURE").exists():
        raise ValidationError({"detail": "Joignez la facture du fournisseur (pièce justificative) avant de liquider."})
    montant = Decimal(montant) if montant is not None else d.service_fait_montant
    if montant <= 0 or montant > d.service_fait_montant:
        raise ValidationError({"montant": f"Le montant liquidé ne peut dépasser le service fait certifié ({fmt(d.service_fait_montant)})."})
    _mouvement(d, "LIQUIDATION", montant, user, libelle=f"Liquidation {facture_numero}")
    d.statut, d.facture_numero, d.facture_date, d.montant_liquide, d.liquide_le = "LIQUIDE", facture_numero, facture_date, montant, timezone.localdate()
    d.save()
    hist(d, "LIQUIDATION", f"Liquidé : {fmt(montant)} (facture {facture_numero})", user)
    return d


@transaction.atomic
def ordonnancer(d, user, request=None):
    if d.statut != "LIQUIDE":
        raise ValidationError({"detail": "Seul un dossier liquidé peut être soumis à l'ordonnancement."})
    if engine.est_qualifie(user, "DAAF"):
        raise ValidationError({"detail": "La DAAF valide l'ordonnancement : la soumission est faite par le Service financier."})
    try:
        inst = engine.demarrer(circuit("ORDONNANCEMENT"), objet_type="expenses.DossierDepense", objet_id=d.pk, objet_ref=d.numero,
                               libelle=f"Ordonnancement {d.objet}", montant=d.montant_liquide, demandeur=user, request=request)
    except engine.ValidationError as e:
        raise ValidationError({"detail": str(e)})
    d.instance_validation, d.statut = inst, "EN_ORDONNANCEMENT"
    d.save(update_fields=["instance_validation", "statut"])
    hist(d, "ORDONNANCEMENT_DEMANDE", "Soumis à l'ordonnancement (validation DAAF)", user)
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return d


def _ordonnancer_effectif(d, user):
    _mouvement(d, "ORDONNANCEMENT", d.montant_liquide, user, libelle=f"Ordonnancement {d.objet}"[:250])
    d.statut, d.ordonnance_le, d.montant_ordonnance = "ORDONNANCE", timezone.localdate(), d.montant_liquide
    d.numero_ordonnancement = f"ORD-{d.exercice.code}-{d.pk:05d}"
    d.save()
    hist(d, "ORDONNANCEMENT", f"Ordonnancé : {fmt(d.montant_ordonnance)} ({d.numero_ordonnancement})", user)


@transaction.atomic
def transmettre(dossiers, user, observation="", jour=None):
    if not dossiers:
        raise ValidationError({"detail": "Sélectionnez au moins un dossier ordonnancé."})
    if any(x.statut != "ORDONNANCE" for x in dossiers):
        raise ValidationError({"detail": "Seuls des dossiers ordonnancés peuvent être transmis."})
    exercices = {x.exercice_id for x in dossiers}
    if len(exercices) > 1:
        raise ValidationError({"detail": "Un bordereau ne regroupe que des dossiers d'un même exercice."})
    t = TransmissionAC.objects.create(exercice=dossiers[0].exercice, transmis_par=user, date_transmission=jour or timezone.localdate(), observation=observation or "")
    for x in dossiers:
        x.statut, x.transmission = "TRANSMIS_AC", t
        x.save(update_fields=["statut", "transmission"])
        hist(x, "TRANSMISSION", f"Transmis à l'Agence comptable (bordereau {t.numero})", user, observation)
    return t


def prendre_en_charge(d, user):
    if d.statut != "TRANSMIS_AC":
        raise ValidationError({"detail": "Seul un dossier transmis peut être pris en charge."})
    d.statut, d.pris_en_charge_le, d.pris_en_charge_par = "PRIS_EN_CHARGE", timezone.localdate(), user
    d.save(update_fields=["statut", "pris_en_charge_le", "pris_en_charge_par"])
    hist(d, "PRISE_EN_CHARGE", "Pris en charge par l'Agence comptable", user)
    return d


def rejeter_ac(d, user, motif):
    if d.statut != "TRANSMIS_AC":
        raise ValidationError({"detail": "Seul un dossier transmis peut être rejeté."})
    if not (motif or "").strip():
        raise ValidationError({"motif": "Le motif du rejet est obligatoire."})
    d.statut, d.motif_rejet, d.transmission = "REJETE_AC", motif, None
    d.save(update_fields=["statut", "motif_rejet", "transmission"])
    hist(d, "REJET_AC", "Rejeté par l'Agence comptable", user, motif)
    return d


def reprendre(d, user, commentaire=""):
    if d.statut != "REJETE_AC":
        raise ValidationError({"detail": "Seul un dossier rejeté par l'Agence comptable peut être repris."})
    d.statut = "ORDONNANCE"
    d.save(update_fields=["statut"])
    hist(d, "REPRISE", "Dossier repris par le Service financier après rejet", user, commentaire)
    return d


@transaction.atomic
def payer(d, user, jour=None, reference="", montant=None):
    if d.statut != "PRIS_EN_CHARGE":
        raise ValidationError({"detail": "Le paiement suit la prise en charge par l'Agence comptable."})
    reste = d.montant_ordonnance - (d.montant_paye or 0)
    montant = Decimal(montant) if montant is not None else reste
    if montant <= 0 or montant > reste:
        raise ValidationError({"montant": f"Le montant payé doit être compris entre 1 et le reste à payer ({fmt(reste)})."})
    _mouvement(d, "PAIEMENT", montant, user, jour, libelle=f"Paiement {reference}".strip())
    d.montant_paye = (d.montant_paye or 0) + montant
    d.reference_paiement, d.date_paiement = reference or d.reference_paiement, jour or timezone.localdate()
    if d.montant_paye >= d.montant_ordonnance:
        d.statut = "PAYE"
    d.save()
    _sync_kpi(d)
    hist(d, "PAIEMENT", f"Paiement de {fmt(montant)}" + (" - dossier soldé" if d.statut == "PAYE" else f" - reste {fmt(d.montant_ordonnance - d.montant_paye)}"), user, reference)
    return d


@transaction.atomic
def annuler(d, user, motif):
    if d.statut not in ("BROUILLON", "VALIDE", "ENGAGE", "COMMANDE", "SERVICE_FAIT"):
        raise ValidationError({"detail": "Ce dossier ne peut plus être annulé à ce stade."})
    if not (motif or "").strip():
        raise ValidationError({"motif": "Le motif de l'annulation est obligatoire."})
    if d.statut != "BROUILLON" and not est_encadrement_finance(user):
        raise ValidationError({"detail": "Seul le pôle financier peut annuler un dossier engagé."})
    if d.montant_engage:
        MouvementExecution.objects.filter(ligne=d.ligne, reference=d.numero, type_mouvement="ENGAGEMENT").delete()
        bsvc.verifier_coherence(d.ligne)
        bsvc.synchroniser_kpi(d.exercice)
    if d.depense_kpi_id:
        kpi, d.depense_kpi = d.depense_kpi, None
        d.save(update_fields=["depense_kpi"])
        kpi.delete()
    d.statut, d.motif_rejet = "ANNULE", motif
    d.save(update_fields=["statut", "motif_rejet"])
    hist(d, "ANNULATION", "Dossier annulé" + (" - crédit libéré" if d.montant_engage else ""), user, motif)
    return d


# ----- Dépenses récurrentes -----
def _avancer(echeance, periodicite):
    mois = {"MENSUELLE": 1, "TRIMESTRIELLE": 3, "ANNUELLE": 12}[periodicite]
    m = echeance.month - 1 + mois
    y, m = echeance.year + m // 12, m % 12 + 1
    jour = min(echeance.day, [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1])
    return date(y, m, jour)


@transaction.atomic
def generer_recurrentes(jour=None):
    """Crée un dossier (brouillon) pour chaque dépense récurrente échue ; relançable sans doublon."""
    jour = jour or timezone.localdate()
    crees = []
    for r in DepenseRecurrente.objects.filter(actif=True, prochaine_echeance__lte=jour).select_related("demandeur", "direction"):
        while r.prochaine_echeance <= jour:
            ex = exercice_en_cours(r.prochaine_echeance)
            d = DossierDepense.objects.create(
                exercice=ex, direction=r.direction, demandeur=r.demandeur, type_depense=r.type_depense, objet=f"{r.libelle} ({r.prochaine_echeance:%m/%Y})",
                montant_estime=r.montant, ligne=r.ligne, fournisseur=r.fournisseur, recurrence=r)
            hist(d, "BESOIN", "Dossier généré automatiquement (dépense récurrente)")
            crees.append(d)
            r.prochaine_echeance = _avancer(r.prochaine_echeance, r.periodicite)
        r.save(update_fields=["prochaine_echeance"])
    return crees
