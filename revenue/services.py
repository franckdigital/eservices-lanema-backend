"""Règles métier des recettes (Lot 4)."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Count, Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from budget.permissions import est_agence_comptable, est_responsable
from budget.services import _refuser_si_daaf
from referentiels.models import ExerciceBudgetaire, Tiers
from referentiels.permissions import est_encadrement_finance, est_membre_finance
from referentiels.services import get_parametre, verifier_exercice_ouvert
from workflow import engine
from workflow.models import CircuitValidation

from .models import Avoir, BordereauTitres, Devis, Encaissement, LigneDevis, Prestation, Relance, TitreRecette

ZERO = Decimal("0")
ACTIFS = ("EMIS", "TRANSMIS_AC", "PRIS_EN_CHARGE", "ENCAISSE_PARTIEL")  # titres à recouvrer ou en cours de recouvrement
RECOUVRABLES = ("TRANSMIS_AC", "PRIS_EN_CHARGE", "ENCAISSE_PARTIEL", "EMIS")


def arrondi(v):
    return Decimal(v).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def fmt(v):
    return f"{Decimal(v):,.0f} FCFA".replace(",", " ")


def circuit(code):
    try:
        return CircuitValidation.objects.get(code=code)
    except CircuitValidation.DoesNotExist:
        raise ValidationError({"detail": f"Circuit de validation « {code} » introuvable : lancez setup_daaf_lot1."})


def exercice_pour(jour=None):
    jour = jour or timezone.localdate()
    ex = ExerciceBudgetaire.objects.filter(date_debut__lte=jour, date_fin__gte=jour).first() or ExerciceBudgetaire.objects.filter(est_courant=True).first()
    if ex is None:
        raise ValidationError({"detail": "Aucun exercice budgétaire défini."})
    return ex


def tva_defaut():
    return Decimal(str(get_parametre("tva_taux_defaut", 18)))


def delai_paiement():
    return int(get_parametre("delai_paiement_jours", 30))


# ----- Catalogue et calcul des devis -----
def calculer(lignes, jour=None):
    """Calcule les montants d'un devis à partir de lignes {prestation?, libelle, quantite, prix_unitaire_ht?, remise_pct?}.
    Le prix unitaire par défaut est le tarif en vigueur de la prestation ; la TVA est celle de la prestation, sinon le taux par défaut."""
    res, tot = [], {"ht": ZERO, "remise": ZERO, "tva": ZERO}
    for l in lignes:
        presta = l.get("prestation")
        if isinstance(presta, int):
            presta = Prestation.objects.filter(pk=presta).first()
        qte = Decimal(str(l.get("quantite", 1)))
        pu = l.get("prix_unitaire_ht")
        if pu in (None, ""):
            pu = presta.tarif_a(jour) if presta else None
        if pu is None:
            raise ValidationError({"detail": f"Aucun tarif en vigueur pour « {l.get('libelle') or (presta.libelle if presta else 'la ligne')} » : saisissez un prix unitaire."})
        pu = Decimal(str(pu))
        remise = Decimal(str(l.get("remise_pct") or 0))
        if qte <= 0 or pu < 0 or not (0 <= remise <= 100):
            raise ValidationError({"detail": "Quantité, prix ou remise invalide."})
        brut = qte * pu
        ht = arrondi(brut * (100 - remise) / 100)
        taux = presta.tva_taux if presta is not None and presta.tva_taux is not None else tva_defaut()
        tva = arrondi(ht * taux / 100)
        res.append({"prestation": presta, "libelle": l.get("libelle") or (presta.libelle if presta else ""), "quantite": qte, "prix_unitaire_ht": pu,
                    "remise_pct": remise, "tva_taux": taux, "montant_ht": ht, "montant_tva": tva})
        tot["ht"] += ht
        tot["remise"] += arrondi(brut) - ht
        tot["tva"] += tva
    return res, {"montant_ht": tot["ht"], "montant_remise": tot["remise"], "montant_tva": tot["tva"], "montant_ttc": tot["ht"] + tot["tva"]}


# ----- Droits métier -----
def peut_gerer(user, direction_id):
    p = getattr(user, "profile", None)
    return bool(est_encadrement_finance(user) or (est_responsable(user) and p and p.direction_id == direction_id))


def peut_voir(user, direction_id):
    return est_membre_finance(user) or peut_gerer(user, direction_id)


def actions_devis(user, d):
    gere = peut_gerer(user, d.direction_id)
    a = []
    if d.statut == "BROUILLON" and gere:
        a += [("soumettre", "Soumettre à validation"), ("annuler", "Annuler")]
    elif d.statut == "REJETE" and gere:
        a.append(("reouvrir", "Corriger et resoumettre"))
    elif d.statut == "VALIDE" and gere:
        a += [("envoyer", "Marquer comme envoyé au client"), ("annuler", "Annuler")]
    elif d.statut == "ENVOYE" and gere:
        a += [("accepter", "Enregistrer l'acceptation du client"), ("refuser", "Enregistrer le refus du client")]
    elif d.statut == "ACCEPTE" and est_encadrement_finance(user):
        a.append(("emettre", "Émettre le titre de recette"))
    return [{"code": c, "libelle": l} for c, l in a]


def actions_titre(user, t):
    fin, ac, st, a = est_encadrement_finance(user), est_agence_comptable(user), t.statut, []
    echu = bool(t.date_echeance and t.date_echeance < timezone.localdate() and t.reste_a_encaisser > 0)
    if st == "BROUILLON" and fin:
        a += [("soumettre", "Soumettre à validation"), ("annuler", "Annuler")]
    elif st == "REJETE" and fin:
        a.append(("reouvrir", "Corriger et resoumettre"))
    elif st == "EMIS" and fin:
        a += [("transmettre", "Transmettre à l'Agence comptable"), ("annuler", "Annuler le titre")]
    elif st == "TRANSMIS_AC" and ac:
        a += [("prendre_en_charge", "Prendre en charge"), ("rejeter_ac", "Rejeter")]
    elif st == "REJETE_AC" and fin:
        a.append(("reprendre", "Reprendre le titre"))
    if st in ("PRIS_EN_CHARGE", "ENCAISSE_PARTIEL") and ac:
        a.append(("encaisser", "Enregistrer un encaissement"))
    if st in ("EMIS", "TRANSMIS_AC", "PRIS_EN_CHARGE", "ENCAISSE_PARTIEL") and fin:
        a.append(("autoriser_acompte", "Retirer l'autorisation d'acompte" if t.acompte_autorise else "Autoriser les acomptes"))
        if not engine.est_qualifie(user, "DAAF") and t.reste_a_encaisser > 0:
            a.append(("demander_avoir", "Établir un avoir"))
    if echu and fin and st in ("TRANSMIS_AC", "PRIS_EN_CHARGE", "ENCAISSE_PARTIEL"):
        a.append(("relancer", "Enregistrer une relance"))
    return [{"code": c, "libelle": l} for c, l in a]


# ----- Devis -----
@transaction.atomic
def enregistrer_devis(devis, lignes):
    if devis.statut != "BROUILLON":
        raise ValidationError({"detail": "Seul un devis en brouillon est modifiable."})
    if not lignes:
        raise ValidationError({"lignes": "Un devis comporte au moins une ligne."})
    calc, tot = calculer(lignes, devis.date_devis)
    devis.lignes.all().delete()
    for c in calc:
        LigneDevis.objects.create(devis=devis, **c)
    for k, v in tot.items():
        setattr(devis, k, v)
    devis.save()
    return devis


@transaction.atomic
def creer_devis(user, *, tiers, direction, objet, lignes, notes="", date_validite=None, exercice=None):
    if not peut_gerer(user, direction.pk):
        raise ValidationError({"direction": "Vous ne pouvez établir des devis que pour votre direction (ou comme membre du pôle financier)."})
    if tiers.bloque or not tiers.actif:
        raise ValidationError({"tiers": "Ce client est bloqué ou inactif."})
    d = Devis.objects.create(exercice=exercice or exercice_pour(), tiers=tiers, direction=direction, objet=objet, notes=notes, cree_par=user,
                             date_validite=date_validite or (timezone.localdate() + timedelta(days=30)))
    return enregistrer_devis(d, lignes)


@transaction.atomic
def soumettre_devis(d, user, request=None):
    if d.statut != "BROUILLON":
        raise ValidationError({"detail": "Seul un brouillon peut être soumis."})
    if d.montant_ttc <= 0:
        raise ValidationError({"detail": "Le montant du devis doit être strictement positif."})
    _refuser_si_daaf(user)
    try:
        inst = engine.demarrer(circuit("DEVIS_ACTIVITE"), objet_type="revenue.Devis", objet_id=d.pk, objet_ref=d.numero, libelle=d.objet, montant=d.montant_ttc,
                               demandeur=user, request=request)
    except engine.ValidationError as e:
        raise ValidationError({"detail": str(e)})
    d.instance_validation, d.statut = inst, "EN_VALIDATION"
    d.save(update_fields=["instance_validation", "statut"])
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return d


def reouvrir_devis(d):
    if d.statut != "REJETE":
        raise ValidationError({"detail": "Seul un devis rejeté peut être rouvert."})
    d.statut = "BROUILLON"
    d.save(update_fields=["statut"])
    return d


def transition_devis(d, de, vers, message=None):
    if d.statut not in de:
        raise ValidationError({"detail": message or "Action impossible dans l'état actuel du devis."})
    d.statut = vers
    d.save(update_fields=["statut"])
    return d


def annuler_devis(d, motif):
    if not (motif or "").strip():
        raise ValidationError({"motif": "Le motif de l'annulation est obligatoire."})
    transition_devis(d, ("BROUILLON", "VALIDE"), "ANNULE", "Ce devis ne peut plus être annulé.")
    d.motif_rejet = motif
    d.save(update_fields=["motif_rejet"])
    return d


# ----- Titres -----
def _titre_depuis_montants(user, exercice, **champs):
    return TitreRecette.objects.create(exercice=exercice, cree_par=user, **champs)


@transaction.atomic
def emettre_depuis_devis(d, user):
    if d.statut != "ACCEPTE":
        raise ValidationError({"detail": "Seul un devis accepté par le client donne lieu à un titre de recette."})
    ex = exercice_pour()
    if ex.statut != "OUVERT":
        raise ValidationError({"detail": f"L'exercice {ex.code} n'est pas ouvert."})
    presta = d.lignes.exclude(prestation__isnull=True).values_list("prestation", flat=True).first()
    jour = timezone.localdate()
    t = _titre_depuis_montants(user, ex, source="DEVIS", tiers=d.tiers, direction=d.direction, devis=d, prestation_id=presta, libelle=d.objet,
                               montant_ht=d.montant_ht, montant_tva=d.montant_tva, montant_ttc=d.montant_ttc, date_emission=jour,
                               date_echeance=jour + timedelta(days=delai_paiement()), statut="EMIS")
    d.statut = "FACTURE"
    d.save(update_fields=["statut"])
    sync_kpi(t)
    return t


@transaction.atomic
def creer_titre_manuel(user, *, tiers, direction, libelle, montant_ht, tva_taux=None, prestation=None, date_echeance=None):
    if not est_encadrement_finance(user):
        raise ValidationError({"detail": "Seul le pôle financier saisit un titre de recette."})
    ht = arrondi(Decimal(str(montant_ht)))
    if ht <= 0:
        raise ValidationError({"montant_ht": "Le montant doit être strictement positif."})
    taux = Decimal(str(tva_taux)) if tva_taux not in (None, "") else (prestation.tva_taux if prestation and prestation.tva_taux is not None else tva_defaut())
    tva = arrondi(ht * taux / 100)
    jour = timezone.localdate()
    return _titre_depuis_montants(user, exercice_pour(), source="MANUEL", tiers=tiers, direction=direction, prestation=prestation, libelle=libelle, montant_ht=ht,
                                  montant_tva=tva, montant_ttc=ht + tva, date_emission=jour, date_echeance=date_echeance or jour + timedelta(days=delai_paiement()))


@transaction.atomic
def soumettre_titre(t, user, request=None):
    if t.statut != "BROUILLON":
        raise ValidationError({"detail": "Seul un brouillon peut être soumis."})
    _refuser_si_daaf(user)
    try:
        inst = engine.demarrer(circuit("TITRE_RECETTE"), objet_type="revenue.TitreRecette", objet_id=t.pk, objet_ref=t.numero, libelle=t.libelle, montant=t.montant_ttc,
                               demandeur=user, request=request)
    except engine.ValidationError as e:
        raise ValidationError({"detail": str(e)})
    t.instance_validation, t.statut = inst, "EN_VALIDATION"
    t.save(update_fields=["instance_validation", "statut"])
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return t


def reouvrir_titre(t):
    if t.statut != "REJETE":
        raise ValidationError({"detail": "Seul un titre rejeté peut être rouvert."})
    t.statut = "BROUILLON"
    t.save(update_fields=["statut"])
    return t


@transaction.atomic
def transmettre(titres, user, observation=""):
    if not titres:
        raise ValidationError({"detail": "Sélectionnez au moins un titre émis."})
    if any(t.statut != "EMIS" for t in titres):
        raise ValidationError({"detail": "Seuls des titres émis peuvent être transmis."})
    if len({t.exercice_id for t in titres}) > 1:
        raise ValidationError({"detail": "Un bordereau ne regroupe que des titres d'un même exercice."})
    b = BordereauTitres.objects.create(exercice=titres[0].exercice, transmis_par=user, observation=observation or "")
    for t in titres:
        t.statut, t.bordereau = "TRANSMIS_AC", b
        t.save(update_fields=["statut", "bordereau"])
        sync_kpi(t)
    return b


def prendre_en_charge(t, user):
    if t.statut != "TRANSMIS_AC":
        raise ValidationError({"detail": "Seul un titre transmis peut être pris en charge."})
    t.statut, t.pris_en_charge_le, t.pris_en_charge_par = "PRIS_EN_CHARGE", timezone.localdate(), user
    t.save(update_fields=["statut", "pris_en_charge_le", "pris_en_charge_par"])
    return t


def rejeter_ac(t, user, motif):
    if t.statut != "TRANSMIS_AC":
        raise ValidationError({"detail": "Seul un titre transmis peut être rejeté."})
    if not (motif or "").strip():
        raise ValidationError({"motif": "Le motif du rejet est obligatoire."})
    t.statut, t.motif_rejet, t.bordereau = "REJETE_AC", motif, None
    t.save(update_fields=["statut", "motif_rejet", "bordereau"])
    return t


def reprendre(t):
    if t.statut != "REJETE_AC":
        raise ValidationError({"detail": "Seul un titre rejeté par l'Agence comptable peut être repris."})
    t.statut = "EMIS"
    t.save(update_fields=["statut"])
    return t


def autoriser_acompte(t, autorise):
    if t.statut not in ("EMIS", "TRANSMIS_AC", "PRIS_EN_CHARGE", "ENCAISSE_PARTIEL"):
        raise ValidationError({"detail": "Ce titre n'est plus modifiable."})
    t.acompte_autorise = autorise
    t.save(update_fields=["acompte_autorise"])
    return t


@transaction.atomic
def annuler_titre(t, user, motif):
    if t.statut not in ("BROUILLON", "EMIS"):
        raise ValidationError({"detail": "Un titre transmis ne peut plus être annulé : établissez un avoir."})
    if not (motif or "").strip():
        raise ValidationError({"motif": "Le motif de l'annulation est obligatoire."})
    if t.devis_id:
        d, t.devis = t.devis, None
        t.save(update_fields=["devis"])
        d.statut = "ACCEPTE"
        d.save(update_fields=["statut"])
    t.statut, t.motif_rejet = "ANNULE", motif
    t.save(update_fields=["statut", "motif_rejet"])
    sync_kpi(t)
    return t


# ----- Encaissements, avoirs -----
def recalculer(t):
    """Recalcule les cumuls et le statut d'un titre après encaissement ou avoir."""
    t.montant_encaisse = t.encaissements.aggregate(s=Sum("montant"))["s"] or ZERO
    t.montant_avoirs = t.avoirs.filter(statut="APPLIQUE").aggregate(s=Sum("montant"))["s"] or ZERO
    if t.statut in ("PRIS_EN_CHARGE", "ENCAISSE_PARTIEL", "ENCAISSE"):
        if t.montant_net <= 0 and t.montant_encaisse == 0:
            t.statut = "ANNULE"
        elif t.reste_a_encaisser == 0:
            t.statut = "ENCAISSE"
        elif t.montant_encaisse > 0:
            t.statut = "ENCAISSE_PARTIEL"
        else:
            t.statut = "PRIS_EN_CHARGE"
    t.save(update_fields=["montant_encaisse", "montant_avoirs", "statut"])
    sync_kpi(t)
    return t


@transaction.atomic
def encaisser(t, user, montant=None, jour=None, mode="VIREMENT", reference="", force_statut=False):
    if t.statut not in ("PRIS_EN_CHARGE", "ENCAISSE_PARTIEL") and not force_statut:
        raise ValidationError({"detail": "L'encaissement suit la prise en charge du titre par l'Agence comptable."})
    reste = t.reste_a_encaisser
    montant = arrondi(Decimal(str(montant))) if montant not in (None, "") else reste
    if montant <= 0 or montant > reste:
        raise ValidationError({"montant": f"Le montant doit être compris entre 1 et le reste à encaisser ({fmt(reste)})."})
    jour = jour or timezone.localdate()
    if jour > timezone.localdate():
        raise ValidationError({"date": "La date d'encaissement ne peut pas être dans le futur."})
    verifier_exercice_ouvert(jour)
    if mode not in dict(Encaissement.MODE_CHOICES):
        raise ValidationError({"mode": "Mode d'encaissement invalide."})
    partiel = montant < reste
    if partiel and not t.acompte_autorise:
        raise ValidationError({"montant": f"Le paiement doit solder le titre ({fmt(reste)}) : les acomptes ne sont pas autorisés sur ce titre."})
    e = Encaissement.objects.create(titre=t, montant=montant, date_encaissement=jour, mode=mode, reference=reference or "", est_acompte=partiel, saisi_par=user)
    recalculer(t)
    return e


@transaction.atomic
def demander_avoir(t, user, montant, motif, request=None):
    if t.statut not in ("EMIS", "TRANSMIS_AC", "PRIS_EN_CHARGE", "ENCAISSE_PARTIEL"):
        raise ValidationError({"detail": "Un avoir ne peut porter que sur un titre en cours de recouvrement."})
    _refuser_si_daaf(user)
    montant = arrondi(Decimal(str(montant)))
    en_attente = t.avoirs.filter(statut="EN_VALIDATION").aggregate(s=Sum("montant"))["s"] or ZERO
    dispo = t.reste_a_encaisser - en_attente
    if montant <= 0 or montant > dispo:
        raise ValidationError({"montant": f"Un avoir ne peut dépasser le reste à encaisser ({fmt(dispo)}, avoirs en attente déduits)."})
    if not (motif or "").strip():
        raise ValidationError({"motif": "Le motif de l'avoir est obligatoire."})
    a = Avoir.objects.create(titre=t, montant=montant, motif=motif, demandeur=user)
    try:
        inst = engine.demarrer(circuit("AVOIR"), objet_type="revenue.Avoir", objet_id=a.pk, objet_ref=a.numero, libelle=f"Avoir sur {t.numero}", montant=montant,
                               demandeur=user, request=request)
    except engine.ValidationError as e:
        raise ValidationError({"detail": str(e)})
    a.instance_validation = inst
    a.save(update_fields=["instance_validation"])
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return a


def appliquer_decision(instance):
    """Réaction à la fin d'un circuit de validation (devis, titre manuel, avoir)."""
    ok = instance.statut == "APPROUVEE"
    dernier = instance.actions.last()
    motif = dernier.commentaire if dernier and dernier.decision == "REJETE" else ""
    if instance.objet_type == "revenue.Devis":
        d = Devis.objects.filter(pk=instance.objet_id).first()
        if d and d.statut == "EN_VALIDATION":
            d.statut, d.motif_rejet = ("VALIDE", "") if ok else ("REJETE", motif)
            d.save(update_fields=["statut", "motif_rejet"])
    elif instance.objet_type == "revenue.TitreRecette":
        t = TitreRecette.objects.filter(pk=instance.objet_id).first()
        if t and t.statut == "EN_VALIDATION":
            t.statut, t.motif_rejet = ("EMIS", "") if ok else ("REJETE", motif)
            if ok:
                t.date_emission = timezone.localdate()
            t.save(update_fields=["statut", "motif_rejet", "date_emission"])
            sync_kpi(t)
    elif instance.objet_type == "revenue.Avoir":
        a = Avoir.objects.filter(pk=instance.objet_id).first()
        if a and a.statut == "EN_VALIDATION":
            t = a.titre
            if ok and a.montant <= t.reste_a_encaisser:
                a.statut = "APPLIQUE"
                a.save(update_fields=["statut"])
                recalculer(t)
            else:  # rejet, ou reste à encaisser consommé entre-temps
                a.statut = "REJETE"
                a.save(update_fields=["statut"])


# ----- Relances et créances -----
def seuils_relance():
    try:
        return sorted(int(x) for x in str(get_parametre("relance_delais_jours", "7,21,45")).split(",") if x.strip())
    except ValueError:
        return [7, 21, 45]


MODELES_RELANCE = {
    1: "Madame, Monsieur,\n\nSauf erreur ou omission de notre part, le titre {numero} ({libelle}) d'un montant restant dû de {reste}, échu le {echeance}, n'a pas encore été réglé. "
       "Nous vous remercions de bien vouloir procéder à son règlement dans les meilleurs délais.\n\nCordialement,\nLe Service financier",
    2: "Madame, Monsieur,\n\nMalgré notre précédent rappel, le titre {numero} ({libelle}) d'un montant restant dû de {reste}, échu le {echeance}, demeure impayé. "
       "Nous vous demandons de régulariser votre situation sous huit jours.\n\nCordialement,\nLe Service financier",
    3: "Madame, Monsieur,\n\nDernier avis avant engagement des procédures de recouvrement : le titre {numero} ({libelle}) d'un montant restant dû de {reste}, échu le {echeance}, "
       "reste impayé malgré nos relances. À défaut de règlement sous huit jours, le dossier sera transmis à l'Agent comptable pour recouvrement.\n\nLe Service financier",
}


def message_relance(t, niveau):
    return MODELES_RELANCE[min(max(niveau, 1), 3)].format(numero=t.numero, libelle=t.libelle, reste=fmt(t.reste_a_encaisser), echeance=t.date_echeance.strftime("%d/%m/%Y"))


def titres_echus(jour=None, qs=None):
    jour = jour or timezone.localdate()
    qs = qs if qs is not None else TitreRecette.objects.all()
    return [t for t in qs.filter(statut__in=ACTIFS, date_echeance__lt=jour).select_related("tiers", "direction") if t.reste_a_encaisser > 0]


def relances_a_faire(jour=None):
    jour = jour or timezone.localdate()
    seuils, res = seuils_relance(), []
    for t in titres_echus(jour):
        retard = (jour - t.date_echeance).days
        requis = sum(1 for s in seuils if s <= retard)
        deja = max([r.niveau for r in t.relances.all()] or [0])
        if requis > deja:
            niveau = min(deja + 1, len(seuils), 3)
            res.append({"titre": t, "niveau": niveau, "jours_retard": retard, "message": message_relance(t, niveau)})
    return sorted(res, key=lambda r: -r["jours_retard"])


def enregistrer_relance(t, user, niveau, canal, message=""):
    if t.statut not in ("TRANSMIS_AC", "PRIS_EN_CHARGE", "ENCAISSE_PARTIEL") or not t.date_echeance or t.date_echeance >= timezone.localdate() or t.reste_a_encaisser <= 0:
        raise ValidationError({"detail": "Une relance ne se fait que sur un titre échu et non soldé."})
    if canal not in dict(Relance.CANAL_CHOICES):
        raise ValidationError({"canal": "Canal invalide."})
    return Relance.objects.create(titre=t, niveau=niveau or 1, canal=canal, message=message or message_relance(t, niveau or 1), envoyee_par=user)


def creances(jour=None):
    jour = jour or timezone.localdate()
    tranches = {"Non échu": ZERO, "1-30 j": ZERO, "31-60 j": ZERO, "61-90 j": ZERO, "> 90 j": ZERO}
    debiteurs = defaultdict(lambda: {"montant": ZERO, "nombre": 0, "echu": ZERO})
    total = echu = ZERO
    for t in TitreRecette.objects.filter(statut__in=ACTIFS).select_related("tiers"):
        r = t.reste_a_encaisser
        if r <= 0:
            continue
        retard = (jour - t.date_echeance).days if t.date_echeance else 0
        cle = "Non échu" if retard <= 0 else "1-30 j" if retard <= 30 else "31-60 j" if retard <= 60 else "61-90 j" if retard <= 90 else "> 90 j"
        tranches[cle] += r
        total += r
        d = debiteurs[t.tiers.raison_sociale]
        d["montant"] += r
        d["nombre"] += 1
        if retard > 0:
            d["echu"] += r
            echu += r
    top = sorted(({"debiteur": k, **v} for k, v in debiteurs.items()), key=lambda x: -x["montant"])[:8]
    return {"total": total, "echu": echu, "tranches": [{"tranche": k, "montant": v} for k, v in tranches.items()], "debiteurs": top}


# ----- Statistiques -----
def statistiques(exercice=None):
    qs = TitreRecette.objects.exclude(statut__in=("BROUILLON", "EN_VALIDATION", "REJETE", "ANNULE"))
    if exercice:
        qs = qs.filter(exercice=exercice)
    titres = list(qs.select_related("direction", "prestation"))
    emis = sum((t.montant_net for t in titres), ZERO)
    encaisse = sum((t.montant_encaisse for t in titres), ZERO)
    par_dir, par_presta, par_cat, par_mois = defaultdict(lambda: [ZERO, ZERO, 0]), defaultdict(lambda: [ZERO, ZERO, 0]), defaultdict(lambda: [ZERO, ZERO]), defaultdict(lambda: [ZERO, ZERO])
    for t in titres:
        for k, bucket in ((t.direction.nom, par_dir), (t.prestation.libelle if t.prestation else "Hors catalogue", par_presta)):
            bucket[k][0] += t.montant_net
            bucket[k][1] += t.montant_encaisse
            bucket[k][2] += 1
        cat = dict(Prestation._meta.get_field("categorie").choices).get(t.prestation.categorie, "Autre") if t.prestation else "Hors catalogue"
        par_cat[cat][0] += t.montant_net
        par_cat[cat][1] += t.montant_encaisse
        par_mois[t.date_emission.strftime("%Y-%m")][0] += t.montant_net
    for e in Encaissement.objects.filter(titre__in=[t.pk for t in titres]):
        par_mois[e.date_encaissement.strftime("%Y-%m")][1] += e.montant
    modes = {m["mode"]: m["s"] for m in Encaissement.objects.filter(titre__in=[t.pk for t in titres]).values("mode").annotate(s=Sum("montant"))}
    libelle_modes = dict(Encaissement.MODE_CHOICES)
    fmt_b = lambda d, cle: sorted(([{cle: k, "emis": v[0], "encaisse": v[1], **({"nombre": v[2]} if len(v) > 2 else {})} for k, v in d.items()]), key=lambda x: -x["emis"])
    return {
        "emis": emis, "encaisse": encaisse, "reste": emis - encaisse, "nombre": len(titres),
        "taux_recouvrement": round(float(encaisse) / float(emis) * 100, 1) if emis else None,
        "par_direction": fmt_b(par_dir, "direction"), "par_prestation": fmt_b(par_presta, "prestation")[:10], "par_categorie": fmt_b(par_cat, "categorie"),
        "par_mois": [{"mois": k, "emis": v[0], "encaisse": v[1]} for k, v in sorted(par_mois.items())],
        "par_mode": [{"mode": libelle_modes.get(k, k), "montant": v} for k, v in modes.items()],
    }


# ----- Lien avec le suivi KPI DAAF (daaf_finance.Recette) -----
def sync_kpi(t):
    from daaf_finance.models import Recette

    if t.statut in ("BROUILLON", "EN_VALIDATION", "REJETE"):
        return
    if t.statut == "ANNULE":
        if t.recette_kpi_id:
            kpi, t.recette_kpi = t.recette_kpi, None
            t.save(update_fields=["recette_kpi"])
            kpi.delete()
        return
    echu = bool(t.date_echeance and t.date_echeance < timezone.localdate() and t.reste_a_encaisser > 0)
    dernier = t.encaissements.order_by("-date_encaissement").first()
    vals = dict(direction=t.direction, type_prestation=(t.prestation.libelle if t.prestation else t.libelle)[:255], client_nom=t.tiers.raison_sociale[:255], montant=t.montant_net,
                date_emission=t.date_emission, statut="ENCAISSEE" if t.statut == "ENCAISSE" else "IMPAYEE" if echu else "EMISE",
                date_encaissement=dernier.date_encaissement if t.statut == "ENCAISSE" and dernier else None)
    if t.recette_kpi_id:
        for k, v in vals.items():
            setattr(t.recette_kpi, k, v)
        t.recette_kpi.save()
    else:
        t.recette_kpi = Recette.objects.create(reference=t.numero, **vals)
        t.save(update_fields=["recette_kpi"])


# ----- Rattachement des factures du laboratoire (module facturation en production) -----
def _direction_facture(facture):
    from core.direction_access import DIRECTION_CODE_MAP
    from core.models import Direction
    from facturation.travaux import TYPES_METROLOGIE

    dd = facture.proforma.demande_devis if facture.proforma_id else None
    code = "DMCT" if dd and dd.type_analyse in TYPES_METROLOGIE else "DEAL"
    nom = next((n for n, c in DIRECTION_CODE_MAP.items() if c == code), None)
    return Direction.objects.filter(nom=nom).first() or Direction.objects.filter(nom__icontains="DAAF").first()


def _tiers_client(user):
    t = Tiers.objects.filter(source_client_user=user).first()
    if t:
        return t
    cp = getattr(user, "client_profile", None)
    nom = (getattr(cp, "raison_sociale", "") or user.get_full_name() or user.username)[:255]
    return Tiers.objects.create(source_client_user=user, raison_sociale=nom, email=user.email or "", type_tiers="CLIENT")


@transaction.atomic
def titre_depuis_facture(facture, user=None):
    """Crée (ou met à jour) le titre de recette d'une facture du laboratoire réglée ou engagée.
    La prise en charge est automatique : la facture a déjà été validée par le service facturation.
    Idempotent. Retourne None si la facture n'est pas éligible."""
    if facture.statut not in ("PAYEE", "ENGAGEE"):
        return None
    t = TitreRecette.objects.filter(facture_labo=facture).first()
    if t is None:
        direction = _direction_facture(facture)
        if direction is None:
            return None
        jour = facture.date_emission or timezone.localdate()
        t = TitreRecette.objects.create(
            source="FACTURE_LABO", exercice=exercice_pour(jour), tiers=_tiers_client(facture.client), direction=direction, facture_labo=facture,
            libelle=f"Facture {facture.numero}", montant_ht=facture.montant_ht, montant_tva=facture.montant_ttc - facture.montant_ht, montant_ttc=facture.montant_ttc,
            date_emission=jour, date_echeance=facture.date_echeance or jour + timedelta(days=delai_paiement()), statut="PRIS_EN_CHARGE",
            pris_en_charge_le=timezone.localdate(), cree_par=user)
    if facture.statut == "PAYEE" and t.reste_a_encaisser > 0 and t.statut in ("PRIS_EN_CHARGE", "ENCAISSE_PARTIEL"):
        mode = {"CHEQUE": "CHEQUE", "COMPTANT": "ESPECES", "BON_COMMANDE": "BON_COMMANDE"}.get(facture.mode_paiement, "VIREMENT")
        e = Encaissement.objects.create(titre=t, montant=t.reste_a_encaisser, date_encaissement=facture.date_paiement or timezone.localdate(), mode=mode,
                                        reference=facture.reference_paiement or facture.numero, saisi_par=user)
        del e
        recalculer(t)
    else:
        sync_kpi(t)
    return t


def generer_titres_factures():
    """Rattrapage : un titre pour chaque facture réglée ou engagée qui n'en a pas encore."""
    from facturation.models import Facture

    crees = []
    for f in Facture.objects.filter(statut__in=("PAYEE", "ENGAGEE"), titre_recette__isnull=True).select_related("client", "proforma"):
        try:
            t = titre_depuis_facture(f)
        except ValidationError:
            continue
        if t:
            crees.append(t)
    return crees
