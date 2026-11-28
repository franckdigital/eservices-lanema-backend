"""Indicateurs de pilotage enrichis de la DAAF : tendances financières,
répartitions, validations en cours (Lot 1), exercice, tiers, alertes."""
from collections import OrderedDict
from datetime import date, timedelta

from django.db.models import Avg, Count, DurationField, ExpressionWrapper, F, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone

from daaf_finance.models import Budget, Depense, Recette
from referentiels.models import ExerciceBudgetaire, Tiers
from workflow.models import ActionValidation, Delegation, InstanceValidation

MOIS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]


def _f(v):
    return float(v or 0)


def _derniers_mois(n=12, fin=None):
    fin = fin or date.today()
    y, m = fin.year, fin.month
    res = []
    for _ in range(n):
        res.append((y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return list(reversed(res))


def _serie_mensuelle(qs, champ_date, champ_montant, mois):
    agg = qs.annotate(m=TruncMonth(champ_date)).values("m").annotate(total=Sum(champ_montant))
    par_mois = {(a["m"].year, a["m"].month): _f(a["total"]) for a in agg if a["m"]}
    return [par_mois.get(k, 0.0) for k in mois]


def tendances_financieres(nb_mois=12):
    mois = _derniers_mois(nb_mois)
    debut = date(mois[0][0], mois[0][1], 1)
    depenses = _serie_mensuelle(Depense.objects.filter(date_engagement__gte=debut), "date_engagement", "montant", mois)
    recettes = _serie_mensuelle(Recette.objects.filter(date_emission__gte=debut), "date_emission", "montant", mois)
    encaisse = _serie_mensuelle(
        Recette.objects.filter(statut="ENCAISSEE", date_encaissement__gte=debut), "date_encaissement", "montant", mois)
    cumul, solde = 0.0, []
    for r, d in zip(encaisse, depenses):
        cumul += r - d
        solde.append(round(cumul, 2))
    return {
        "labels": [f"{MOIS[m - 1]} {str(y)[2:]}" for y, m in mois],
        "depenses": depenses, "recettes_emises": recettes, "recettes_encaissees": encaisse,
        "solde_cumule": solde,
    }


def repartition_depenses():
    lignes = Depense.objects.values("categorie").annotate(total=Sum("montant")).order_by("-total")
    libelles = dict(Depense.CATEGORIE_CHOICES)
    return [{"categorie": libelles.get(l["categorie"], l["categorie"]), "montant": _f(l["total"])} for l in lignes]


def top_fournisseurs(n=5):
    lignes = (Depense.objects.exclude(fournisseur_nom="").values("fournisseur_nom")
              .annotate(total=Sum("montant"), nb=Count("id")).order_by("-total")[:n])
    return [{"fournisseur": l["fournisseur_nom"], "montant": _f(l["total"]), "nombre": l["nb"]} for l in lignes]


def budget_par_direction():
    lignes = (Budget.objects.values("direction__nom")
              .annotate(prevu=Sum("montant_prevu"), engage=Sum("montant_engage"), realise=Sum("montant_realise")).order_by("-prevu"))
    res = []
    for l in lignes:
        prevu = _f(l["prevu"])
        res.append({
            "direction": l["direction__nom"] or "Non affecté", "prevu": prevu, "engage": _f(l["engage"]), "realise": _f(l["realise"]),
            "taux_engagement": round(_f(l["engage"]) / prevu * 100, 1) if prevu else None,
        })
    return res


def creances_par_anciennete(aujourdhui=None):
    """Recettes non encaissées, par tranche d'ancienneté."""
    aujourdhui = aujourdhui or date.today()
    tranches = OrderedDict([("0-30 j", 0.0), ("31-60 j", 0.0), ("61-90 j", 0.0), ("> 90 j", 0.0)])
    for r in Recette.objects.exclude(statut="ENCAISSEE").only("montant", "date_emission"):
        age = (aujourdhui - r.date_emission).days
        cle = "0-30 j" if age <= 30 else "31-60 j" if age <= 60 else "61-90 j" if age <= 90 else "> 90 j"
        tranches[cle] += _f(r.montant)
    return [{"tranche": k, "montant": v} for k, v in tranches.items()]


def exercice_courant(aujourdhui=None):
    aujourdhui = aujourdhui or date.today()
    ex = ExerciceBudgetaire.objects.filter(est_courant=True).first()
    if not ex:
        return None
    total = (ex.date_fin - ex.date_debut).days or 1
    ecoule = min(max((aujourdhui - ex.date_debut).days, 0), total)
    return {
        "code": ex.code, "statut": ex.statut, "statut_libelle": ex.get_statut_display(),
        "date_debut": ex.date_debut.isoformat(), "date_fin": ex.date_fin.isoformat(),
        "pourcentage_ecoule": round(ecoule / total * 100, 1), "jours_restants": max((ex.date_fin - aujourdhui).days, 0),
    }


def validations():
    maintenant = timezone.now()
    en_cours = InstanceValidation.objects.filter(statut="EN_COURS")
    ages = [(maintenant - i.created_at).days for i in en_cours.only("created_at")]
    il_y_a_30j = maintenant - timedelta(days=30)
    recentes = InstanceValidation.objects.filter(created_at__gte=il_y_a_30j)
    termines = InstanceValidation.objects.exclude(termine_le__isnull=True).annotate(
        duree=ExpressionWrapper(F("termine_le") - F("created_at"), output_field=DurationField()))
    duree_moy = termines.aggregate(d=Avg("duree"))["d"]
    par_circuit = list(en_cours.values("circuit__libelle").annotate(nb=Count("id"), montant=Sum("montant")).order_by("-nb"))
    return {
        "en_attente": en_cours.count(),
        "montant_en_attente": _f(en_cours.aggregate(t=Sum("montant"))["t"]),
        "plus_ancienne_jours": max(ages) if ages else 0,
        "en_retard": sum(1 for a in ages if a >= 3),
        "approuvees_30j": recentes.filter(statut="APPROUVEE").count(),
        "rejetees_30j": recentes.filter(statut="REJETEE").count(),
        "delai_moyen_heures": round(duree_moy.total_seconds() / 3600, 1) if duree_moy else None,
        "par_circuit": [{"circuit": l["circuit__libelle"], "nombre": l["nb"], "montant": _f(l["montant"])} for l in par_circuit],
        "decisions_par_delegation_30j": ActionValidation.objects.filter(created_at__gte=il_y_a_30j, au_titre_de__isnull=False).count(),
    }


def delegations(aujourdhui=None):
    aujourdhui = aujourdhui or date.today()
    actives = Delegation.objects.filter(revoquee=False, date_debut__lte=aujourdhui, date_fin__gte=aujourdhui)
    bientot = actives.filter(date_fin__lte=aujourdhui + timedelta(days=7))
    return {"actives": actives.count(), "expirent_sous_7_jours": bientot.count()}


def tiers():
    qs = Tiers.objects.all()
    return {
        "total": qs.count(),
        "fournisseurs": qs.filter(type_tiers__in=["FOURNISSEUR", "FOURNISSEUR_CLIENT"]).count(),
        "clients": qs.filter(type_tiers__in=["CLIENT", "FOURNISSEUR_CLIENT"]).count(),
        "bloques": qs.filter(bloque=True).count(),
    }


def alertes(val, deleg, ex, creances, aujourdhui=None):
    """Alertes de pilotage classées par gravité (critique, attention, info)."""
    res = []
    if val["en_retard"]:
        res.append({"niveau": "critique", "titre": f"{val['en_retard']} validation(s) en attente depuis 3 jours ou plus",
                    "lien": "/daaf/validations"})
    if deleg["expirent_sous_7_jours"]:
        res.append({"niveau": "attention", "titre": f"{deleg['expirent_sous_7_jours']} délégation(s) expirent dans moins de 7 jours",
                    "lien": "/daaf/administration#delegations"})
    if ex and ex["statut"] == "OUVERT" and ex["jours_restants"] <= 30:
        res.append({"niveau": "attention", "titre": f"L'exercice {ex['code']} se termine dans {ex['jours_restants']} jour(s)",
                    "lien": "/daaf/administration#exercices"})
    if ex is None:
        res.append({"niveau": "info", "titre": "Aucun exercice courant défini", "lien": "/daaf/administration#exercices"})
    vieux = next((c["montant"] for c in creances if c["tranche"] == "> 90 j"), 0)
    if vieux:
        res.append({"niveau": "attention", "titre": f"Créances de plus de 90 jours : {vieux:,.0f} FCFA".replace(",", " "),
                    "lien": "/kpi-daaf/recettes"})
    ordre = {"critique": 0, "attention": 1, "info": 2}
    return sorted(res, key=lambda a: ordre[a["niveau"]])


def compute_pilotage():
    val, deleg, ex, creances = validations(), delegations(), exercice_courant(), creances_par_anciennete()
    return {
        "tendances": tendances_financieres(),
        "repartition_depenses": repartition_depenses(),
        "top_fournisseurs": top_fournisseurs(),
        "budget_par_direction": budget_par_direction(),
        "creances_par_anciennete": creances,
        "exercice": ex,
        "validations": val,
        "delegations": deleg,
        "tiers": tiers(),
        "alertes": alertes(val, deleg, ex, creances),
    }
