"""Règles métier du budget : crédits, situation, consolidation, virements,
rectificatifs, synchronisation avec les KPI DAAF."""
from collections import defaultdict
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from referentiels.services import verifier_exercice_ouvert
from workflow import engine
from workflow.models import CircuitValidation

from .models import BudgetVersion, Dotation, LigneBudgetaire, MouvementExecution, PropositionBudgetaire, VirementCredit

ZERO = Decimal("0")
TYPES = ("ENGAGEMENT", "LIQUIDATION", "ORDONNANCEMENT", "PAIEMENT")


def version_active(exercice):
    """Dernière version validée de l'exercice (budget initial puis rectificatifs)."""
    return exercice.budgets_versions.filter(statut="VALIDE").order_by("-numero").first()


def _d(v):
    return v if v is not None else ZERO


def situation_lignes(exercice, lignes_qs=None):
    """Situation de toutes les lignes de l'exercice, calculée en un petit nombre
    de requêtes. Retourne une liste de dicts (une par ligne)."""
    lignes = (lignes_qs if lignes_qs is not None else LigneBudgetaire.objects.filter(exercice=exercice)).select_related("direction", "compte", "service")
    ids = [l.id for l in lignes]
    va = version_active(exercice)
    dot = {d["ligne_id"]: d["montant"] for d in Dotation.objects.filter(version=va, ligne_id__in=ids).values("ligne_id", "montant")} if va else {}
    recus = {v["ligne_cible_id"]: v["t"] for v in VirementCredit.objects.filter(statut="APPLIQUE", ligne_cible_id__in=ids).values("ligne_cible_id").annotate(t=Sum("montant"))}
    emis = {v["ligne_source_id"]: v["t"] for v in VirementCredit.objects.filter(statut="APPLIQUE", ligne_source_id__in=ids).values("ligne_source_id").annotate(t=Sum("montant"))}
    mvts = defaultdict(lambda: defaultdict(lambda: ZERO))
    for m in MouvementExecution.objects.filter(ligne_id__in=ids).values("ligne_id", "type_mouvement").annotate(t=Sum("montant")):
        mvts[m["ligne_id"]][m["type_mouvement"]] = m["t"]
    res = []
    for l in lignes:
        initial = _d(dot.get(l.id))
        vir = _d(recus.get(l.id)) - _d(emis.get(l.id))
        credit = initial + vir
        m = mvts[l.id]
        engage, liquide, ordo, paye = m["ENGAGEMENT"], m["LIQUIDATION"], m["ORDONNANCEMENT"], m["PAIEMENT"]
        pct = lambda x: round(float(x) / float(credit) * 100, 1) if credit else None
        res.append({
            "id": l.id, "code": l.code, "libelle": l.libelle, "direction": l.direction_id, "direction_nom": l.direction.nom,
            "service": l.service_id, "service_nom": l.service.nom if l.service else None, "nature": l.nature,
            "compte": l.compte.numero if l.compte else None, "actif": l.actif,
            "credit_initial": initial, "virements_nets": vir, "credit_actuel": credit,
            "engage": engage, "liquide": liquide, "ordonnance": ordo, "paye": paye, "disponible": credit - engage,
            "taux_engagement": pct(engage), "taux_liquidation": pct(liquide), "taux_ordonnancement": pct(ordo), "taux_paiement": pct(paye),
        })
    return res


def situation_ligne(ligne):
    return situation_lignes(ligne.exercice, LigneBudgetaire.objects.filter(pk=ligne.pk))[0]


def totaux(situation):
    cles = ("credit_initial", "virements_nets", "credit_actuel", "engage", "liquide", "ordonnance", "paye", "disponible")
    t = {c: sum((s[c] for s in situation), ZERO) for c in cles}
    t["taux_engagement"] = round(float(t["engage"]) / float(t["credit_actuel"]) * 100, 1) if t["credit_actuel"] else None
    t["taux_paiement"] = round(float(t["paye"]) / float(t["credit_actuel"]) * 100, 1) if t["credit_actuel"] else None
    return t


def agreger(situation, cle):
    groupes = defaultdict(list)
    for s in situation:
        groupes[s[cle]].append(s)
    return {k: totaux(v) for k, v in groupes.items()}


# ----- Contrôle des mouvements d'exécution -----
def verifier_mouvement(ligne, type_mouvement, montant, date_mouvement, exclure=None):
    """Valide un mouvement avant enregistrement (cohérence de la chaîne de dépense)."""
    if montant is None or montant <= 0:
        raise ValidationError({"montant": "Le montant doit être strictement positif."})
    verifier_exercice_ouvert(date_mouvement)
    if ligne.exercice.statut != "OUVERT":
        raise ValidationError({"detail": f"L'exercice {ligne.exercice.code} n'est pas ouvert."})
    if not ligne.actif:
        raise ValidationError({"ligne": "Cette ligne budgétaire est désactivée."})
    s = situation_ligne(ligne)
    deja = {t: s[k] for t, k in (("ENGAGEMENT", "engage"), ("LIQUIDATION", "liquide"), ("ORDONNANCEMENT", "ordonnance"), ("PAIEMENT", "paye"))}
    if exclure is not None:  # modification : on retire l'ancien montant du cumul
        deja[exclure.type_mouvement] -= exclure.montant
    if type_mouvement == "ENGAGEMENT":
        if deja["ENGAGEMENT"] + montant > s["credit_actuel"]:
            dispo = s["credit_actuel"] - deja["ENGAGEMENT"]
            raise ValidationError({"montant": f"Crédit insuffisant : disponible {dispo:,.0f} FCFA, demandé {montant:,.0f} FCFA.".replace(",", " ")})
    else:
        amont = {"LIQUIDATION": "ENGAGEMENT", "ORDONNANCEMENT": "LIQUIDATION", "PAIEMENT": "ORDONNANCEMENT"}[type_mouvement]
        if deja[type_mouvement] + montant > deja[amont]:
            libelles = {"ENGAGEMENT": "engagé", "LIQUIDATION": "liquidé", "ORDONNANCEMENT": "ordonnancé"}
            raise ValidationError({"montant": f"Dépasse le montant {libelles[amont]} ({deja[amont]:,.0f} FCFA) moins ce qui est déjà traité.".replace(",", " ")})


def verifier_coherence(ligne):
    """Après suppression ou modification : la chaîne doit rester décroissante
    (engagé >= liquidé >= ordonnancé >= payé) et l'engagé <= crédit."""
    s = situation_ligne(ligne)
    if not (s["engage"] >= s["liquide"] >= s["ordonnance"] >= s["paye"]) or s["engage"] > s["credit_actuel"]:
        raise ValidationError({"detail": "Opération impossible : elle rendrait la chaîne engagement > liquidation > ordonnancement > paiement incohérente."})


# ----- Versions de budget -----
def prochain_numero(exercice):
    d = exercice.budgets_versions.order_by("-numero").first()
    return (d.numero + 1) if d else 1


@transaction.atomic
def creer_version(exercice, type_budget, user, libelle="", motif=""):
    en_cours = exercice.budgets_versions.filter(statut__in=("BROUILLON", "EN_VALIDATION")).exists()
    if en_cours:
        raise ValidationError({"detail": "Une version de budget est déjà en cours (brouillon ou en validation) pour cet exercice."})
    if exercice.statut in ("CLOS", "VERROUILLE"):
        raise ValidationError({"detail": "Cet exercice est clos : aucun budget ne peut être créé."})
    active = version_active(exercice)
    if type_budget == "INITIAL":
        if exercice.budgets_versions.filter(type_budget="INITIAL", statut="VALIDE").exists():
            raise ValidationError({"detail": "Le budget initial de cet exercice est déjà validé : créez un budget rectificatif."})
    else:
        if not active:
            raise ValidationError({"detail": "Aucun budget validé : un rectificatif suppose un budget initial validé."})
        if not (motif or "").strip():
            raise ValidationError({"motif": "Le motif est obligatoire pour un budget rectificatif."})
    v = BudgetVersion.objects.create(exercice=exercice, numero=prochain_numero(exercice), type_budget=type_budget, cree_par=user,
                                     libelle=libelle or ("Budget initial" if type_budget == "INITIAL" else "Budget rectificatif"), motif=motif or "")
    if type_budget == "RECTIFICATIF":  # reprend les dotations actuelles (virements inclus)
        for s in situation_lignes(exercice):
            Dotation.objects.create(version=v, ligne_id=s["id"], montant=s["credit_actuel"])
    return v


def total_version(version):
    return version.dotations.aggregate(t=Sum("montant"))["t"] or ZERO


def circuit_budget():
    try:
        return CircuitValidation.objects.get(code="BUDGET")
    except CircuitValidation.DoesNotExist:
        raise ValidationError({"detail": "Circuit de validation « BUDGET » introuvable : lancez setup_daaf_lot1."})


def _refuser_si_daaf(user):
    """La DAAF valide les circuits : elle ne peut pas être aussi le demandeur (séparation des tâches)."""
    if engine.est_qualifie(user, "DAAF"):
        raise ValidationError({"detail": "La DAAF valide les demandes : la soumission est faite par le Service financier."})


@transaction.atomic
def soumettre_version(version, user, request=None):
    _refuser_si_daaf(user)
    if version.statut != "BROUILLON":
        raise ValidationError({"detail": "Seule une version en brouillon peut être soumise."})
    if not version.dotations.exists():
        raise ValidationError({"detail": "Le budget ne contient aucune dotation."})
    try:
        inst = engine.demarrer(circuit_budget(), objet_type="budget.BudgetVersion", objet_id=version.pk, objet_ref=f"BUD-{version.exercice.code}-{version.numero}",
                               libelle=f"{version.libelle} {version.exercice.code}", montant=total_version(version), demandeur=user, request=request)
    except engine.ValidationError as e:
        raise ValidationError({"detail": str(e)})
    version.instance_validation = inst
    version.statut = "EN_VALIDATION"
    version.save(update_fields=["instance_validation", "statut"])
    if inst.statut != "EN_COURS":  # aucune étape applicable : décision immédiate
        appliquer_decision(inst)
    return version


# ----- Propositions et consolidation -----
@transaction.atomic
def consolider(exercice, user):
    """Intègre les propositions retenues dans le budget initial (brouillon)."""
    retenues = list(exercice.propositions_budgetaires.filter(statut__in=("RETENUE", "AJUSTEE")))
    if not retenues:
        raise ValidationError({"detail": "Aucune proposition retenue à intégrer. Arbitrez d'abord les propositions."})
    version = exercice.budgets_versions.filter(statut="BROUILLON", type_budget="INITIAL").first()
    if version is None:
        version = creer_version(exercice, "INITIAL", user)
    n = 0
    for p in retenues:
        ligne = LigneBudgetaire.objects.create(exercice=exercice, libelle=p.libelle, direction=p.direction, service=p.service, nature=p.nature, compte=p.compte)
        montant = p.montant_arbitre if p.montant_arbitre is not None else p.montant_demande
        Dotation.objects.create(version=version, ligne=ligne, montant=montant)
        p.ligne, p.statut = ligne, "INTEGREE"
        p.save(update_fields=["ligne", "statut"])
        n += 1
    return version, n


# ----- Virements de crédits -----
@transaction.atomic
def demander_virement(exercice, source, cible, montant, motif, user, request=None):
    _refuser_si_daaf(user)
    verifier_exercice_ouvert(timezone.localdate())
    if exercice.statut != "OUVERT":
        raise ValidationError({"detail": "L'exercice doit être ouvert pour effectuer un virement."})
    if source.pk == cible.pk:
        raise ValidationError({"detail": "La ligne source et la ligne cible doivent être différentes."})
    if source.exercice_id != exercice.id or cible.exercice_id != exercice.id:
        raise ValidationError({"detail": "Les deux lignes doivent appartenir à l'exercice."})
    if montant <= 0:
        raise ValidationError({"montant": "Le montant doit être strictement positif."})
    s = situation_ligne(source)
    en_attente = VirementCredit.objects.filter(ligne_source=source, statut="EN_VALIDATION").aggregate(t=Sum("montant"))["t"] or ZERO
    dispo = s["disponible"] - en_attente
    if montant > dispo:
        raise ValidationError({"montant": f"Crédit disponible insuffisant sur la ligne source ({dispo:,.0f} FCFA, virements en attente déduits).".replace(",", " ")})
    v = VirementCredit.objects.create(exercice=exercice, ligne_source=source, ligne_cible=cible, montant=montant, motif=motif, demandeur=user)
    try:
        inst = engine.demarrer(CircuitValidation.objects.get(code="VIREMENT_CREDIT"), objet_type="budget.VirementCredit", objet_id=v.pk,
                               objet_ref=f"VIR-{v.pk:05d}", libelle=f"Virement {source.code} → {cible.code}", montant=montant, demandeur=user, request=request)
    except (engine.ValidationError, CircuitValidation.DoesNotExist) as e:
        raise ValidationError({"detail": str(e) or "Circuit VIREMENT_CREDIT introuvable : lancez setup_daaf_lot1."})
    v.instance_validation = inst
    v.save(update_fields=["instance_validation"])
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return v


def appliquer_decision(instance):
    """Réagit à la fin d'un circuit de validation (approuvé ou rejeté)."""
    if instance.objet_type == "budget.BudgetVersion":
        v = BudgetVersion.objects.filter(pk=instance.objet_id).first()
        if v and v.statut == "EN_VALIDATION":
            v.statut = "VALIDE" if instance.statut == "APPROUVEE" else "REJETE"
            if v.statut == "VALIDE":
                v.date_validation = timezone.now()
            v.save(update_fields=["statut", "date_validation"])
            if v.statut == "VALIDE":
                synchroniser_kpi(v.exercice)
    elif instance.objet_type == "budget.VirementCredit":
        vir = VirementCredit.objects.filter(pk=instance.objet_id).first()
        if vir and vir.statut == "EN_VALIDATION":
            if instance.statut == "APPROUVEE":
                s = situation_ligne(vir.ligne_source)
                if vir.montant > s["disponible"]:  # le crédit a été consommé entre-temps
                    vir.statut = "REJETE"
                else:
                    vir.statut, vir.applique_le = "APPLIQUE", timezone.now()
            else:
                vir.statut = "REJETE"
            vir.save(update_fields=["statut", "applique_le"])
            if vir.statut == "APPLIQUE":
                synchroniser_kpi(vir.exercice)


# ----- Lien avec les KPI DAAF existants -----
def synchroniser_kpi(exercice):
    """Met à jour daaf_finance.Budget (utilisé par les tableaux de bord et les
    alertes de dépassement) à partir de la situation budgétaire de l'exercice."""
    from daaf_finance.models import Budget

    if version_active(exercice) is None:
        return
    cat = {"FONCTIONNEMENT": "FONCTIONNEMENT", "INVESTISSEMENT": "INVESTISSEMENT"}
    agreg = defaultdict(lambda: {"prevu": ZERO, "engage": ZERO, "realise": ZERO})
    for s in situation_lignes(exercice):
        a = agreg[(s["direction"], s["nature"])]
        a["prevu"] += s["credit_actuel"]
        a["engage"] += s["engage"]
        a["realise"] += s["paye"]
    for (direction_id, nature), a in agreg.items():
        b = Budget.objects.filter(direction_id=direction_id, annee=exercice.code, categorie=cat[nature]).first()
        if b is None:
            Budget.objects.create(direction_id=direction_id, annee=exercice.code, categorie=cat[nature],
                                  montant_prevu=a["prevu"], montant_engage=a["engage"], montant_realise=a["realise"])
        else:
            b.montant_prevu, b.montant_engage, b.montant_realise = a["prevu"], a["engage"], a["realise"]
            b.save(update_fields=["montant_prevu", "montant_engage", "montant_realise"])
