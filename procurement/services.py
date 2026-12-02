"""Règles métier du Lot 7. Les seuils, pondérations et plafonds sont des paramètres (non définis = non contrôlés) à confirmer avec la DAAF."""
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from referentiels.permissions import est_admin_daaf, est_encadrement_finance
from referentiels.services import get_parametre, verifier_exercice_ouvert
from workflow import engine
from workflow.models import CircuitValidation

from .models import (
    Avenant, BesoinAnnuel, Commande, Contrat, EvaluationFournisseur, Garantie, HistoriqueMarche, LignePlan, Livraison, Marche, Offre, Penalite,
    QualificationFournisseur, Reception,
)

D0 = Decimal("0")
CENT = Decimal("0.01")
EN_EXECUTION = ("CONTRACTE", "EN_EXECUTION")


def q(x):
    return Decimal(x).quantize(CENT, rounding=ROUND_HALF_UP)


def fmt(x):
    return f"{Decimal(x):,.0f}".replace(",", " ") + " FCFA"


def hist(m, etape, detail, user=None):
    HistoriqueMarche.objects.create(marche=m, etape=etape, detail=detail[:500], par=user)


def _jour(v):
    if not v:
        return timezone.localdate()
    return v if isinstance(v, date) else date.fromisoformat(str(v))


def _refuser_si_daaf(user):
    if engine.est_qualifie(user, "DAAF"):
        raise ValidationError({"detail": "La DAAF valide les attributions : la proposition est faite par le Service financier."})


# ---------------------------------------------------------------- Besoins et plan
def creer_besoin(user, **champs):
    from referentiels.services import exercice_pour_date

    ex = champs.pop("exercice", None) or exercice_pour_date(timezone.localdate())
    if ex is None:
        raise ValidationError({"exercice": "Aucun exercice pour la date du jour."})
    p = getattr(user, "profile", None)
    direction = champs.pop("direction", None) or (p.direction if p else None)
    if direction is None:
        raise ValidationError({"direction": "Votre compte n'est rattaché à aucune direction."})
    if champs.get("montant_estime") is None or Decimal(champs["montant_estime"]) <= 0:
        raise ValidationError({"montant_estime": "Le montant estimé doit être strictement positif."})
    verifier_exercice_ouvert_date(ex)
    return BesoinAnnuel.objects.create(exercice=ex, direction=direction, cree_par=user, **champs)


def verifier_exercice_ouvert_date(ex):
    if ex.statut != "OUVERT":
        raise ValidationError({"detail": f"L'exercice {ex.code} n'est pas ouvert."})


def decider_besoin(b, user, decision, motif=""):
    if b.statut not in ("SOUMIS", "RETENU", "REJETE"):
        raise ValidationError({"detail": "Ce besoin est déjà intégré au plan."})
    if decision not in ("RETENU", "REJETE"):
        raise ValidationError({"decision": "Décision invalide."})
    if decision == "REJETE" and not motif.strip():
        raise ValidationError({"motif": "Motivez le rejet."})
    b.statut, b.motif_decision = decision, motif
    b.save(update_fields=["statut", "motif_decision"])
    return b


def procedure_suggeree(montant):
    """Procédure indicative selon des seuils paramétrés (marche_seuil_cotation, marche_seuil_consultation). None si non définis."""
    s1 = get_parametre("marche_seuil_cotation", 0) or 0
    s2 = get_parametre("marche_seuil_consultation", 0) or 0
    montant = Decimal(montant)
    if not s1 and not s2:
        return None
    if s1 and montant <= Decimal(str(s1)):
        return "DEMANDE_COTATION"
    if s2 and montant <= Decimal(str(s2)):
        return "CONSULTATION"
    return "AOO"


@transaction.atomic
def integrer_au_plan(b, user, **champs):
    if b.statut != "RETENU":
        raise ValidationError({"detail": "Seul un besoin retenu peut être intégré au plan de passation."})
    ligne = LignePlan.objects.create(exercice=b.exercice, besoin=b, direction=b.direction, objet=b.objet, nature=b.nature, montant_estime=b.montant_estime,
                                     procedure=champs.pop("procedure", None) or procedure_suggeree(b.montant_estime) or "DEMANDE_COTATION", cree_par=user, **champs)
    b.statut = "INTEGRE"
    b.save(update_fields=["statut"])
    return ligne


@transaction.atomic
def creer_marche(user, ligne=None, **champs):
    if ligne is not None:
        if ligne.statut != "PLANIFIE":
            raise ValidationError({"detail": "Cette ligne du plan a déjà donné lieu à un marché ou a été abandonnée."})
        champs.setdefault("objet", ligne.objet)
        champs.setdefault("nature", ligne.nature)
        champs.setdefault("procedure", ligne.procedure)
        champs.setdefault("montant_estime", ligne.montant_estime)
        champs.setdefault("direction", ligne.direction)
        champs.setdefault("exercice", ligne.exercice)
        champs.setdefault("ligne_budgetaire", ligne.ligne_budgetaire)
    for k in ("objet", "montant_estime", "direction", "exercice"):
        if not champs.get(k):
            raise ValidationError({k: "Obligatoire."})
    if Decimal(champs["montant_estime"]) <= 0:
        raise ValidationError({"montant_estime": "Le montant estimé doit être strictement positif."})
    verifier_exercice_ouvert_date(champs["exercice"])
    m = Marche.objects.create(ligne_plan=ligne, cree_par=user, **champs)
    m.numero = f"MAR-{m.exercice.code}-{m.pk:04d}"
    m.save(update_fields=["numero"])
    if ligne is not None:
        ligne.statut = "LANCE"
        ligne.save(update_fields=["statut"])
    hist(m, "CREATION", "Marché créé", user)
    return m


# ---------------------------------------------------------------- Procédure
def _statut(m, attendu, message):
    if m.statut not in (attendu if isinstance(attendu, (tuple, list)) else (attendu,)):
        raise ValidationError({"detail": message})


@transaction.atomic
def lancer(m, user, date_limite_offres=None, reference_appel="", date_lancement=None):
    _statut(m, "PREPARATION", "Seul un marché en préparation peut être lancé.")
    if m.procedure == "GRE_A_GRE" and not m.description.strip():
        raise ValidationError({"description": "Un marché de gré à gré doit être justifié (description obligatoire)."})
    limite = _jour(date_limite_offres) if date_limite_offres else m.date_limite_offres
    if limite is None and m.procedure != "GRE_A_GRE":
        raise ValidationError({"date_limite_offres": "Indiquez la date limite de dépôt des offres."})
    m.date_lancement = _jour(date_lancement)
    m.date_limite_offres = limite
    m.reference_appel = reference_appel or m.reference_appel
    if limite and limite < m.date_lancement:
        raise ValidationError({"date_limite_offres": "La date limite précède la date de lancement."})
    m.statut = "LANCE"
    m.save()
    hist(m, "LANCEMENT", f"Procédure lancée ({m.get_procedure_display()})" + (f", offres avant le {limite:%d/%m/%Y}" if limite else ""), user)
    return m


@transaction.atomic
def enregistrer_offre(m, user, soumissionnaire, montant, date_reception=None, delai_jours=None, observation=""):
    _statut(m, "LANCE", "Les offres se reçoivent tant que le marché est lancé.")
    jour = _jour(date_reception)
    if m.date_limite_offres and jour > m.date_limite_offres:
        raise ValidationError({"date_reception": f"Offre hors délai : la date limite était le {m.date_limite_offres:%d/%m/%Y}."})
    if Decimal(montant) <= 0:
        raise ValidationError({"montant": "Le montant doit être strictement positif."})
    if soumissionnaire.bloque or not soumissionnaire.actif:
        raise ValidationError({"soumissionnaire": "Ce fournisseur est bloqué ou inactif."})
    if Offre.objects.filter(marche=m, soumissionnaire=soumissionnaire).exists():
        raise ValidationError({"soumissionnaire": "Ce fournisseur a déjà remis une offre."})
    o = Offre.objects.create(marche=m, soumissionnaire=soumissionnaire, montant=montant, date_reception=jour, delai_jours=delai_jours, observation=observation, cree_par=user)
    hist(m, "OFFRE", f"Offre de {soumissionnaire.raison_sociale} : {fmt(montant)}", user)
    return o


@transaction.atomic
def cloturer_offres(m, user):
    _statut(m, "LANCE", "Le marché n'est pas en réception des offres.")
    n = m.offres.count()
    minimum = int(get_parametre("marche_offres_minimum", 1) or 1)
    if n < minimum:
        raise ValidationError({"detail": f"{n} offre(s) reçue(s) : {minimum} au minimum sont requises (paramètre marche_offres_minimum). Déclarez le marché infructueux ou relancez."})
    m.statut, m.date_ouverture_plis = "OFFRES_RECUES", timezone.localdate()
    m.save(update_fields=["statut", "date_ouverture_plis"])
    hist(m, "OUVERTURE", f"Ouverture des plis : {n} offre(s)", user)
    return m


@transaction.atomic
def evaluer(m, user, notes):
    """`notes` : liste de {offre, recevable?, motif_rejet?, note_technique}. La note financière est calculée (100 x moins-disante / offre)."""
    _statut(m, ("OFFRES_RECUES", "EVALUATION"), "L'évaluation se fait après l'ouverture des plis.")
    pt = Decimal(str(get_parametre("marche_ponderation_technique", 70) or 70))
    pf = 100 - pt
    offres = {o.pk: o for o in m.offres.all()}
    for n in notes:
        o = offres.get(int(n.get("offre", 0)))
        if o is None:
            raise ValidationError({"detail": "Offre inconnue pour ce marché."})
        o.recevable = bool(n.get("recevable", True))
        o.motif_rejet = (n.get("motif_rejet") or "")[:255]
        if not o.recevable and not o.motif_rejet.strip():
            raise ValidationError({"detail": f"Motivez le rejet de l'offre de {o.soumissionnaire.raison_sociale}."})
        if o.recevable:
            nt = n.get("note_technique")
            if nt is None or not (0 <= Decimal(str(nt)) <= 100):
                raise ValidationError({"detail": f"Note technique (0 à 100) obligatoire pour {o.soumissionnaire.raison_sociale}."})
            o.note_technique = q(nt)
        else:
            o.note_technique = None
        o.save()
    recevables = [o for o in offres.values() if o.recevable]
    for o in recevables:
        if o.note_technique is None:
            raise ValidationError({"detail": f"Note technique manquante pour {o.soumissionnaire.raison_sociale}."})
    if not recevables:
        raise ValidationError({"detail": "Aucune offre recevable : déclarez le marché infructueux."})
    moins_disante = min(o.montant for o in recevables)
    for o in offres.values():
        if o.recevable:
            o.note_financiere = q(Decimal("100") * moins_disante / o.montant)
            o.note_globale = q((o.note_technique * pt + o.note_financiere * pf) / 100)
        else:
            o.note_financiere = o.note_globale = o.rang = None
            o.save()
    for rang, o in enumerate(sorted(recevables, key=lambda x: (-x.note_globale, x.montant)), 1):
        o.rang = rang
        o.save()
    m.statut = "EVALUATION"
    m.save(update_fields=["statut"])
    hist(m, "EVALUATION", f"Évaluation : {len(recevables)} offre(s) recevable(s), pondération {pt}/{pf}", user)
    return m


def verifier_fournisseur_apte(tiers):
    if tiers.bloque or not tiers.actif:
        raise ValidationError({"detail": f"{tiers.raison_sociale} est bloqué ou inactif."})
    qual = getattr(tiers, "qualification", None)
    if qual and qual.statut in ("SUSPENDU", "LISTE_NOIRE"):
        raise ValidationError({"detail": f"{tiers.raison_sociale} est {qual.get_statut_display().lower()} : attribution impossible."})
    today = timezone.localdate()
    if qual:
        for champ, lib in (("regularite_fiscale_jusqu", "régularité fiscale"), ("regularite_sociale_jusqu", "régularité sociale"), ("registre_commerce_jusqu", "registre du commerce")):
            d = getattr(qual, champ)
            if d and d < today:
                raise ValidationError({"detail": f"{tiers.raison_sociale} : {lib} expirée depuis le {d:%d/%m/%Y}."})


def circuit_attribution():
    try:
        return CircuitValidation.objects.get(code="ATTRIBUTION_MARCHE")
    except CircuitValidation.DoesNotExist:
        raise ValidationError({"detail": "Circuit « ATTRIBUTION_MARCHE » introuvable : lancez setup_daaf_lot1."})


@transaction.atomic
def proposer_attribution(m, user, offre, request=None):
    _refuser_si_daaf(user)
    _statut(m, ("EVALUATION", "LANCE", "OFFRES_RECUES"), "L'attribution se propose après l'évaluation des offres.")
    if m.procedure == "GRE_A_GRE":
        pass  # pas d'évaluation comparative en gré à gré
    elif m.statut != "EVALUATION":
        raise ValidationError({"detail": "Évaluez d'abord les offres."})
    if offre.marche_id != m.pk:
        raise ValidationError({"offre": "Cette offre n'appartient pas au marché."})
    if not offre.recevable:
        raise ValidationError({"offre": "Une offre rejetée ne peut être attribuée."})
    verifier_fournisseur_apte(offre.soumissionnaire)
    if m.ligne_budgetaire_id:
        from budget.services import situation_ligne

        dispo = situation_ligne(m.ligne_budgetaire)["disponible"]
        if offre.montant > dispo:
            raise ValidationError({"detail": f"Crédit disponible insuffisant sur la ligne {m.ligne_budgetaire.code} ({fmt(dispo)}) pour {fmt(offre.montant)}."})
    m.attributaire, m.montant_attribue = offre.soumissionnaire, offre.montant
    try:
        inst = engine.demarrer(circuit_attribution(), objet_type="procurement.Marche", objet_id=m.pk, objet_ref=m.numero, libelle=f"Attribution : {m.objet}",
                               montant=offre.montant, demandeur=user, request=request)
    except engine.ValidationError as e:
        raise ValidationError({"detail": str(e)})
    m.instance_validation, m.statut = inst, "ATTRIBUTION"
    m.save()
    hist(m, "PROPOSITION", f"Attribution proposée à {offre.soumissionnaire.raison_sociale} pour {fmt(offre.montant)}", user)
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return m


def appliquer_decision(instance):
    if instance.objet_type != "procurement.Marche":
        return
    m = Marche.objects.filter(pk=instance.objet_id).first()
    if m is None or m.statut != "ATTRIBUTION":
        return
    if instance.statut == "APPROUVEE":
        m.statut, m.date_attribution = "ATTRIBUE", timezone.localdate()
        if m.ligne_plan_id:
            LignePlan.objects.filter(pk=m.ligne_plan_id).update(statut="ATTRIBUE")
        hist(m, "ATTRIBUTION", f"Attribution validée : {m.attributaire.raison_sociale}, {fmt(m.montant_attribue)}")
    else:
        m.statut = "EVALUATION" if m.procedure != "GRE_A_GRE" else "LANCE"
        hist(m, "ATTRIBUTION_REJETEE", "Attribution rejetée par la validation")
        m.attributaire = m.montant_attribue = None
    m.save()


@transaction.atomic
def clore_sans_suite(m, user, statut, motif):
    if statut not in ("INFRUCTUEUX", "ANNULE"):
        raise ValidationError({"statut": "Statut invalide."})
    if m.statut in ("CONTRACTE", "EN_EXECUTION", "RECEPTIONNE", "CLOTURE", "INFRUCTUEUX", "ANNULE", "ATTRIBUTION"):
        raise ValidationError({"detail": "Ce marché ne peut plus être annulé ou déclaré infructueux à ce stade."})
    if not (motif or "").strip():
        raise ValidationError({"motif": "Indiquez le motif."})
    m.statut, m.motif_cloture = statut, motif
    m.save(update_fields=["statut", "motif_cloture"])
    if m.ligne_plan_id and statut == "INFRUCTUEUX":
        LignePlan.objects.filter(pk=m.ligne_plan_id).update(statut="PLANIFIE")  # peut être relancé
    hist(m, statut, motif, user)
    return m


# ---------------------------------------------------------------- Contrat
@transaction.atomic
def contractualiser(m, user, date_signature=None, delai_execution_jours=None, taux_penalite_jour=None, plafond_penalite_pct=None, taux_retenue_garantie=None):
    _statut(m, "ATTRIBUE", "Le contrat se signe après l'attribution validée.")
    if hasattr(m, "contrat"):
        raise ValidationError({"detail": "Un contrat existe déjà."})
    c = Contrat.objects.create(marche=m, numero=f"CTR-{m.numero}", fournisseur=m.attributaire, objet=m.objet, montant_initial=m.montant_attribue,
                               date_signature=_jour(date_signature), delai_execution_jours=delai_execution_jours, taux_penalite_jour=taux_penalite_jour,
                               plafond_penalite_pct=plafond_penalite_pct, taux_retenue_garantie=taux_retenue_garantie, signe_par=user)
    m.statut = "CONTRACTE"
    m.save(update_fields=["statut"])
    hist(m, "CONTRAT", f"Contrat {c.numero} signé avec {c.fournisseur.raison_sociale} ({fmt(c.montant_initial)})", user)
    return c


@transaction.atomic
def demarrer_execution(m, user, date_demarrage=None):
    _statut(m, "CONTRACTE", "L'exécution démarre après la signature du contrat.")
    c = m.contrat
    c.date_demarrage, c.statut = _jour(date_demarrage), "EN_COURS"
    c.save(update_fields=["date_demarrage", "statut"])
    m.statut = "EN_EXECUTION"
    m.save(update_fields=["statut"])
    hist(m, "DEMARRAGE", f"Ordre de service de démarrage au {c.date_demarrage:%d/%m/%Y}", user)
    return m


def montant_actuel(c):
    return c.montant_initial + (c.avenants.filter(statut="APPROUVE").aggregate(s=Sum("variation_montant"))["s"] or D0)


def date_fin_contractuelle(c):
    if not c.date_demarrage or not c.delai_execution_jours:
        return None
    jours = c.delai_execution_jours + (c.avenants.filter(statut="APPROUVE").aggregate(s=Sum("variation_delai_jours"))["s"] or 0)
    return c.date_demarrage + timedelta(days=jours)


@transaction.atomic
def proposer_avenant(c, user, objet, variation_montant=0, variation_delai_jours=0, date_avenant=None):
    if c.statut not in ("SIGNE", "EN_COURS"):
        raise ValidationError({"detail": "Un avenant ne se propose que sur un contrat en cours."})
    if not objet.strip():
        raise ValidationError({"objet": "Objet obligatoire."})
    if Decimal(variation_montant) == 0 and int(variation_delai_jours) == 0:
        raise ValidationError({"detail": "Un avenant doit modifier le montant ou le délai."})
    plafond = get_parametre("marche_plafond_avenants_pct", 0) or 0
    if plafond and Decimal(variation_montant) > 0:
        cumul = (c.avenants.exclude(statut="REJETE").aggregate(s=Sum("variation_montant"))["s"] or D0) + Decimal(variation_montant)
        if cumul > c.montant_initial * Decimal(str(plafond)) / 100:
            raise ValidationError({"variation_montant": f"Le cumul des avenants dépasse {plafond} % du montant initial (paramètre marche_plafond_avenants_pct)."})
    numero = (c.avenants.order_by("-numero").values_list("numero", flat=True).first() or 0) + 1
    a = Avenant.objects.create(contrat=c, numero=numero, objet=objet, variation_montant=variation_montant, variation_delai_jours=variation_delai_jours,
                               date_avenant=_jour(date_avenant), propose_par=user)
    hist(c.marche, "AVENANT", f"Avenant n°{numero} proposé : {objet}", user)
    return a


@transaction.atomic
def decider_avenant(a, user, decision, motif=""):
    if a.statut != "PROPOSE":
        raise ValidationError({"detail": "Cet avenant est déjà décidé."})
    if not est_admin_daaf(user):
        raise ValidationError({"detail": "Seule la DAAF approuve un avenant."})
    if a.propose_par_id == user.pk:
        raise ValidationError({"detail": "Vous ne pouvez pas approuver l'avenant que vous avez proposé."})
    if decision not in ("APPROUVE", "REJETE"):
        raise ValidationError({"decision": "Décision invalide."})
    if decision == "REJETE" and not motif.strip():
        raise ValidationError({"motif": "Motivez le rejet."})
    a.statut, a.decide_par, a.decide_le, a.motif_decision = decision, user, timezone.localdate(), motif
    a.save()
    hist(a.contrat.marche, "AVENANT", f"Avenant n°{a.numero} {'approuvé' if decision == 'APPROUVE' else 'rejeté'}", user)
    return a


# ---------------------------------------------------------------- Garanties
@transaction.atomic
def liberer_garantie(g, user, jour=None):
    if g.statut not in ("ACTIVE", "ECHUE"):
        raise ValidationError({"detail": "Cette garantie n'est plus active."})
    g.statut, g.liberee_le = "LIBEREE", _jour(jour)
    g.save(update_fields=["statut", "liberee_le"])
    hist(g.contrat.marche, "GARANTIE", f"{g.get_type_garantie_display()} libérée ({fmt(g.montant)})", user)
    return g


# ---------------------------------------------------------------- Exécution
def _execution_ouverte(c):
    if c.statut not in ("SIGNE", "EN_COURS"):
        raise ValidationError({"detail": "Le contrat n'est plus en cours."})


@transaction.atomic
def passer_commande(c, user, reference, objet, montant, date_commande=None, date_livraison_prevue=None):
    _execution_ouverte(c)
    montant = Decimal(montant)
    if montant <= 0:
        raise ValidationError({"montant": "Le montant doit être strictement positif."})
    deja = c.commandes.exclude(statut="ANNULEE").aggregate(s=Sum("montant"))["s"] or D0
    if deja + montant > montant_actuel(c):
        raise ValidationError({"montant": f"Les commandes ({fmt(deja + montant)}) dépasseraient le montant du contrat ({fmt(montant_actuel(c))})."})
    cmd = Commande.objects.create(contrat=c, reference=reference, objet=objet, montant=montant, date_commande=_jour(date_commande),
                                  date_livraison_prevue=date_livraison_prevue, cree_par=user)
    hist(c.marche, "COMMANDE", f"Commande {reference} : {fmt(montant)}", user)
    return cmd


@transaction.atomic
def enregistrer_livraison(cmd, user, montant, date_livraison=None, bon_livraison="", conforme=True, observation=""):
    if cmd.statut == "ANNULEE":
        raise ValidationError({"detail": "Cette commande est annulée."})
    montant = Decimal(montant)
    if montant <= 0:
        raise ValidationError({"montant": "La valeur livrée doit être strictement positive."})
    deja = cmd.livraisons.filter(conforme=True).aggregate(s=Sum("montant"))["s"] or D0
    if conforme and deja + montant > cmd.montant:
        raise ValidationError({"montant": f"Les livraisons ({fmt(deja + montant)}) dépasseraient la commande ({fmt(cmd.montant)})."})
    liv = Livraison.objects.create(commande=cmd, montant=montant, date_livraison=_jour(date_livraison), bon_livraison=bon_livraison, conforme=conforme,
                                   observation=observation, recu_par=user)
    total = deja + (montant if conforme else D0)
    cmd.statut = "LIVREE" if total >= cmd.montant else "PARTIELLE" if total > 0 else cmd.statut
    cmd.save(update_fields=["statut"])
    hist(cmd.contrat.marche, "LIVRAISON", f"Livraison sur {cmd.reference} : {fmt(montant)}" + ("" if conforme else " (non conforme)"), user)
    return liv


@transaction.atomic
def enregistrer_reception(c, user, type_reception, date_reception=None, reserves="", conforme=True, pv_numero=""):
    m = c.marche
    if m.statut not in ("EN_EXECUTION", "RECEPTIONNE"):
        raise ValidationError({"detail": "La réception se fait pendant l'exécution du marché."})
    if type_reception == "DEFINITIVE":
        if not c.receptions.filter(type_reception="PROVISOIRE", conforme=True).exists():
            raise ValidationError({"detail": "Une réception provisoire conforme est requise avant la réception définitive."})
        if not conforme:
            raise ValidationError({"detail": "Une réception définitive ne peut être prononcée avec une non-conformité."})
    elif type_reception != "PROVISOIRE":
        raise ValidationError({"type_reception": "Type invalide."})
    r = Reception.objects.create(contrat=c, type_reception=type_reception, date_reception=_jour(date_reception), reserves=reserves, conforme=conforme,
                                 pv_numero=pv_numero, cree_par=user)
    if type_reception == "DEFINITIVE":
        m.statut = "RECEPTIONNE"
        m.save(update_fields=["statut"])
        c.statut = "TERMINE"
        c.save(update_fields=["statut"])
    hist(m, "RECEPTION", f"{r.get_type_reception_display()}" + ("" if conforme else " avec réserves"), user)
    return r


@transaction.atomic
def cloturer_marche(m, user):
    _statut(m, "RECEPTIONNE", "Seul un marché réceptionné peut être clôturé.")
    m.statut = "CLOTURE"
    m.save(update_fields=["statut"])
    hist(m, "CLOTURE", "Marché clôturé", user)
    return m


# ---------------------------------------------------------------- Pénalités
def retard_jours(c, jusqu_a=None):
    fin = date_fin_contractuelle(c)
    if fin is None:
        return 0
    ref = c.receptions.filter(type_reception="PROVISOIRE").order_by("date_reception").values_list("date_reception", flat=True).first() or (jusqu_a or timezone.localdate())
    return max((ref - fin).days, 0)


def total_penalites(c):
    return c.penalites.filter(statut="APPLIQUEE").aggregate(s=Sum("montant"))["s"] or D0


@transaction.atomic
def calculer_penalite_retard(c, user):
    if not c.taux_penalite_jour:
        raise ValidationError({"detail": "Le taux de pénalité de retard n'est pas défini sur ce contrat."})
    jours = retard_jours(c)
    if jours <= 0:
        raise ValidationError({"detail": "Aucun retard constaté."})
    base = montant_actuel(c)
    montant = q(base * c.taux_penalite_jour / 100 * jours)
    if c.plafond_penalite_pct:
        plafond = q(base * c.plafond_penalite_pct / 100)
        restant = max(plafond - (c.penalites.exclude(statut="ANNULEE").aggregate(s=Sum("montant"))["s"] or D0), D0)
        montant = min(montant, restant)
    if montant <= 0:
        raise ValidationError({"detail": "Le plafond des pénalités est atteint."})
    p = Penalite.objects.create(contrat=c, motif=f"Retard d'exécution de {jours} jour(s)", jours_retard=jours, montant=montant, date_penalite=timezone.localdate(), cree_par=user)
    hist(c.marche, "PENALITE", f"Pénalité proposée : {fmt(montant)} ({jours} j)", user)
    return p


@transaction.atomic
def decider_penalite(p, user, decision):
    if p.statut != "PROPOSEE":
        raise ValidationError({"detail": "Cette pénalité est déjà décidée."})
    if not est_encadrement_finance(user):
        raise ValidationError({"detail": "Droits insuffisants."})
    if decision not in ("APPLIQUEE", "ANNULEE"):
        raise ValidationError({"decision": "Décision invalide."})
    p.statut, p.decide_par = decision, user
    p.save(update_fields=["statut", "decide_par"])
    hist(p.contrat.marche, "PENALITE", f"Pénalité de {fmt(p.montant)} {'appliquée' if decision == 'APPLIQUEE' else 'annulée'}", user)
    return p


# ---------------------------------------------------------------- Paiements et contrôle des dépenses
def execution(m):
    """Montants du marché et situation des dépenses rattachées (Lot 3)."""
    c = getattr(m, "contrat", None)
    dossiers = m.dossiers_depense.exclude(statut__in=("ANNULE", "REJETE", "BROUILLON"))
    agg = dossiers.aggregate(engage=Sum("montant_engage"), liquide=Sum("montant_liquide"), ordonnance=Sum("montant_ordonnance"), paye=Sum("montant_paye"))
    engage, liquide, paye = (agg[k] or D0 for k in ("engage", "liquide", "paye"))
    base = montant_actuel(c) if c else (m.montant_attribue or m.montant_estime)
    cmd = c.commandes.exclude(statut="ANNULEE").aggregate(s=Sum("montant"))["s"] if c else None
    liv = Livraison.objects.filter(commande__contrat=c, conforme=True).aggregate(s=Sum("montant"))["s"] if c else None
    pen = total_penalites(c) if c else D0
    return {
        "montant_contrat": base, "commandes": cmd or D0, "livre": liv or D0, "engage": engage, "liquide": liquide, "paye": paye,
        "reste_a_payer": max(base - paye - pen, D0), "penalites": pen,
        "taux_paiement": float(q(paye * 100 / base)) if base else 0.0, "taux_livraison": float(q((liv or D0) * 100 / base)) if base and c else 0.0,
        "retard_jours": retard_jours(c) if c and c.statut == "EN_COURS" else 0, "date_fin_prevue": date_fin_contractuelle(c) if c else None,
    }


def verifier_depense(m, montant, dossier=None):
    """Contrôle appelé à la création d'un dossier de dépense lié à un marché."""
    if m.statut not in EN_EXECUTION:
        raise ValidationError({"marche": "Ce marché n'est pas en cours d'exécution (contrat signé requis)."})
    c = m.contrat
    reste = montant_actuel(c) - (m.dossiers_depense.exclude(statut__in=("ANNULE", "REJETE")).exclude(pk=getattr(dossier, "pk", None))
                                 .aggregate(s=Sum("montant_estime"))["s"] or D0)
    if Decimal(montant) > reste:
        raise ValidationError({"montant_estime": f"Le montant dépasse le solde du marché ({fmt(max(reste, D0))})."})


def verifier_fournisseur_depense(d, fournisseur):
    if d.marche_id and d.marche.contrat.fournisseur_id != fournisseur.pk:
        raise ValidationError({"fournisseur": f"Ce dossier relève du marché {d.marche.numero} : le fournisseur doit être {d.marche.contrat.fournisseur.raison_sociale}."})


# ---------------------------------------------------------------- Fournisseurs
@transaction.atomic
def qualifier_fournisseur(tiers, user, statut, motif="", **champs):
    if tiers.type_tiers == "CLIENT":
        raise ValidationError({"detail": "Ce tiers n'est pas un fournisseur."})
    if statut not in dict(QualificationFournisseur.STATUT_CHOICES):
        raise ValidationError({"statut": "Statut invalide."})
    if statut in ("SUSPENDU", "LISTE_NOIRE") and not (motif or "").strip():
        raise ValidationError({"motif": "Motivez la suspension ou l'inscription sur liste noire."})
    qual, _ = QualificationFournisseur.objects.get_or_create(tiers=tiers)
    for k, v in champs.items():
        setattr(qual, k, v or None)
    qual.statut, qual.motif, qual.mis_a_jour_par = statut, motif or "", user
    if statut == "AGREE" and not qual.date_agrement:
        qual.date_agrement = timezone.localdate()
    qual.save()
    bloque = statut in ("SUSPENDU", "LISTE_NOIRE")
    tiers.bloque, tiers.motif_blocage = bloque, (motif if bloque else "")
    tiers.save(update_fields=["bloque", "motif_blocage"])
    return qual


def evaluer_fournisseur(tiers, user, note, marche=None, delais=None, qualite=None, commentaire="", jour=None):
    if not 1 <= int(note) <= 5:
        raise ValidationError({"note": "La note va de 1 à 5."})
    return EvaluationFournisseur.objects.create(tiers=tiers, marche=marche, note=note, delais=delais, qualite=qualite, commentaire=commentaire, date=_jour(jour), evalue_par=user)


def fiche_fournisseur(t):
    qual = getattr(t, "qualification", None)
    ev = t.evaluations.aggregate(n=Count("id"))
    notes = list(t.evaluations.values_list("note", flat=True))
    today = timezone.localdate()
    docs = []
    if qual:
        for champ, lib in (("regularite_fiscale_jusqu", "Régularité fiscale"), ("regularite_sociale_jusqu", "Régularité sociale"), ("registre_commerce_jusqu", "Registre du commerce")):
            d = getattr(qual, champ)
            if d:
                docs.append({"libelle": lib, "jusqu": d, "etat": "expire" if d < today else "bientot" if d <= today + timedelta(days=30) else "valide"})
    execution_tot = Contrat.objects.filter(fournisseur=t).aggregate(s=Sum("montant_initial"))["s"] or D0
    return {
        "marches_attribues": t.marches_attribues.count(), "contrats": t.contrats.count(), "montant_contrats": execution_tot,
        "offres": t.offres.count(), "evaluations": ev["n"], "note_moyenne": round(sum(notes) / len(notes), 2) if notes else None, "documents": docs,
    }


# ---------------------------------------------------------------- Alertes et tableaux de bord
def alertes(exercice=None):
    today = timezone.localdate()
    horizon = today + timedelta(days=int(get_parametre("marche_alerte_jours", 30) or 30))
    out = []

    def add(niveau, titre, detail, lien):
        out.append({"niveau": niveau, "titre": titre, "detail": detail, "lien": lien})

    for m in Marche.objects.filter(statut="LANCE", date_limite_offres__lt=today):
        add("avertissement", f"{m.numero} : date limite d'offres dépassée", f"{m.objet} - {m.offres.count()} offre(s) reçue(s). Ouvrez les plis ou relancez.", "marches")
    for g in Garantie.objects.filter(statut="ACTIVE", date_echeance__isnull=False, date_echeance__lte=horizon).select_related("contrat"):
        niveau = "critique" if g.date_echeance < today else "avertissement"
        add(niveau, f"{g.contrat.numero} : {g.get_type_garantie_display().lower()} " + ("échue" if g.date_echeance < today else "bientôt échue"),
            f"{fmt(g.montant)} - échéance le {g.date_echeance:%d/%m/%Y}", "garanties")
    for c in Contrat.objects.filter(statut="EN_COURS").select_related("marche"):
        r = retard_jours(c)
        if r > 0:
            add("critique", f"{c.numero} : {r} jour(s) de retard", f"Fin contractuelle le {date_fin_contractuelle(c):%d/%m/%Y} - pénalités à examiner.", "marches")
    for cmd in Commande.objects.filter(statut__in=("PASSEE", "PARTIELLE"), date_livraison_prevue__lt=today).select_related("contrat"):
        add("avertissement", f"Commande {cmd.reference} en retard de livraison", f"Prévue le {cmd.date_livraison_prevue:%d/%m/%Y}", "marches")
    for qual in QualificationFournisseur.objects.filter(statut="AGREE").select_related("tiers"):
        for champ, lib in (("regularite_fiscale_jusqu", "régularité fiscale"), ("regularite_sociale_jusqu", "régularité sociale"), ("registre_commerce_jusqu", "registre du commerce")):
            d = getattr(qual, champ)
            if d and d <= horizon:
                add("critique" if d < today else "avertissement", f"{qual.tiers.raison_sociale} : {lib} " + ("expirée" if d < today else "bientôt expirée"), f"Échéance le {d:%d/%m/%Y}", "fournisseurs")
    for l in LignePlan.objects.filter(statut="PLANIFIE", date_lancement_prevue__lt=today, **({"exercice": exercice} if exercice else {})):
        add("avertissement", f"Plan : « {l.objet} » devait être lancé le {l.date_lancement_prevue:%d/%m/%Y}", "Ligne du plan de passation en retard.", "plan")
    ordre = {"critique": 0, "avertissement": 1}
    return sorted(out, key=lambda a: ordre[a["niveau"]])


def actions_possibles(user, m):
    ecr = est_encadrement_finance(user)
    a = []
    if not ecr and not est_admin_daaf(user):
        return a
    s = m.statut
    if s == "PREPARATION":
        a += ["lancer", "annuler"]
    elif s == "LANCE":
        a += ["offre", "cloturer_offres", "annuler"] + (["proposer"] if m.procedure == "GRE_A_GRE" and m.offres.exists() else [])
    elif s in ("OFFRES_RECUES", "EVALUATION"):
        a += ["evaluer", "infructueux", "annuler"] + (["proposer"] if s == "EVALUATION" else [])
    elif s == "ATTRIBUE":
        a += ["contractualiser"]
    elif s == "CONTRACTE":
        a += ["demarrer"]
    elif s == "EN_EXECUTION":
        a += ["commande", "reception", "avenant", "garantie", "penalite"]
    elif s == "RECEPTIONNE":
        a += ["cloturer", "garantie"]
    if s == "CONTRACTE":
        a += ["avenant", "garantie"]
    return a


def tableau_suivi(exercice=None, **filtres):
    qs = Marche.objects.select_related("direction", "attributaire", "exercice").prefetch_related("dossiers_depense")
    if exercice:
        qs = qs.filter(exercice=exercice)
    for k, v in filtres.items():
        if v:
            qs = qs.filter(**{k: v})
    rows = []
    for m in qs:
        e = execution(m)
        rows.append({"id": m.pk, "numero": m.numero, "objet": m.objet, "direction": m.direction.nom, "procedure": m.get_procedure_display(), "statut": m.statut,
                     "statut_libelle": m.get_statut_display(), "attributaire": m.attributaire.raison_sociale if m.attributaire else None, "montant_estime": m.montant_estime,
                     **e})
    return rows


def dashboard(exercice):
    qs = Marche.objects.filter(exercice=exercice)
    par_statut = {s: 0 for s, _ in Marche.STATUT_CHOICES}
    for r in qs.values("statut").annotate(n=Count("id")):
        par_statut[r["statut"]] = r["n"]
    plan = LignePlan.objects.filter(exercice=exercice)
    plan_total = plan.count()
    lancees = plan.exclude(statut="PLANIFIE").exclude(statut="ABANDONNE").count()
    contrats = Contrat.objects.filter(marche__exercice=exercice)
    montant_contrats = sum((montant_actuel(c) for c in contrats), D0)
    paye = sum((execution(m)["paye"] for m in qs.filter(statut__in=("EN_EXECUTION", "CONTRACTE", "RECEPTIONNE", "CLOTURE"))), D0)
    al = alertes(exercice)
    return {
        "marches": qs.count(), "par_statut": par_statut, "en_cours": qs.exclude(statut__in=("CLOTURE", "ANNULE", "INFRUCTUEUX")).count(),
        "estime": qs.aggregate(s=Sum("montant_estime"))["s"] or D0, "contracte": montant_contrats, "paye": paye,
        "plan": {"lignes": plan_total, "lancees": lancees, "montant": plan.aggregate(s=Sum("montant_estime"))["s"] or D0,
                 "taux": round(lancees * 100 / plan_total, 1) if plan_total else 0.0},
        "besoins": {"soumis": BesoinAnnuel.objects.filter(exercice=exercice, statut="SOUMIS").count(), "retenus": BesoinAnnuel.objects.filter(exercice=exercice, statut="RETENU").count()},
        "fournisseurs": {"agrees": QualificationFournisseur.objects.filter(statut="AGREE").count(), "suspendus": QualificationFournisseur.objects.filter(statut__in=("SUSPENDU", "LISTE_NOIRE")).count()},
        "garanties_actives": Garantie.objects.filter(statut="ACTIVE").count(), "penalites": Penalite.objects.filter(statut="APPLIQUEE", contrat__marche__exercice=exercice).aggregate(s=Sum("montant"))["s"] or D0,
        "alertes": al, "avenants_a_decider": Avenant.objects.filter(statut="PROPOSE").count(),
    }
