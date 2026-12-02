"""Règles du Lot 12. Seuils des indicateurs, règles d'anomalies et de tendances sont des hypothèses à valider avec la DG, la DAAF et l'Agent comptable."""
import calendar
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from referentiels.services import get_parametre

from .models import Audit, ExecutionControle, PointControle, RapportPeriodique, Recommandation, SuiviRecommandation, TraitementAnomalie

D0 = Decimal("0")
LIQUIDES = ("LIQUIDE", "EN_ORDONNANCEMENT", "ORDONNANCE", "TRANSMIS_AC", "PRIS_EN_CHARGE", "PAYE")
NON_PAYES = ("LIQUIDE", "EN_ORDONNANCEMENT", "ORDONNANCE", "TRANSMIS_AC", "PRIS_EN_CHARGE")
TITRES_EMIS = ("EMIS", "TRANSMIS_AC", "PRIS_EN_CHARGE", "ENCAISSE_PARTIEL", "ENCAISSE")
MOIS = ["", "janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]


def fmt(x):
    return f"{Decimal(x or 0):,.0f}".replace(",", " ") + " FCFA"


def pct(a, b):
    return round(float(a) * 100 / float(b), 1) if b else None


def exercice_de(jour):
    from referentiels.models import ExerciceBudgetaire

    return ExerciceBudgetaire.objects.filter(date_debut__lte=jour, date_fin__gte=jour).first() or ExerciceBudgetaire.objects.filter(est_courant=True).first()


# ---------------------------------------------------------------- Synthèse consolidée
def synthese(du, au, direction=None):
    """Indicateurs financiers consolidés de la période (et de l'exercice qui la contient pour le budget)."""
    from budget.models import LigneBudgetaire
    from budget.services import situation_lignes, totaux
    from expenses.models import DossierDepense
    from revenue.models import Encaissement, TitreRecette

    ex = exercice_de(au)
    lignes = LigneBudgetaire.objects.filter(exercice=ex, **({"direction": direction} if direction else {})) if ex else LigneBudgetaire.objects.none()
    budget = totaux(situation_lignes(ex, lignes)) if ex else {}
    titres = TitreRecette.objects.filter(statut__in=TITRES_EMIS, date_emission__range=(du, au), **({"direction": direction} if direction else {}))
    emis = sum((t.montant_net for t in titres), D0)
    enc_qs = Encaissement.objects.filter(date_encaissement__range=(du, au), **({"titre__direction": direction} if direction else {}))
    encaisse = enc_qs.aggregate(s=Sum("montant"))["s"] or D0
    delais = []
    for t in TitreRecette.objects.filter(statut="ENCAISSE", date_emission__range=(du, au), **({"direction": direction} if direction else {})):
        dern = t.encaissements.order_by("-date_encaissement").values_list("date_encaissement", flat=True).first()
        if dern:
            delais.append((dern - t.date_emission).days)
    dep = DossierDepense.objects.filter(statut__in=LIQUIDES, liquide_le__range=(du, au), **({"direction": direction} if direction else {}))
    liquide = dep.aggregate(s=Sum("montant_liquide"))["s"] or D0
    paye_qs = DossierDepense.objects.filter(date_paiement__range=(du, au), **({"direction": direction} if direction else {}))
    paye = paye_qs.aggregate(s=Sum("montant_paye"))["s"] or D0
    delais_p = [(d.date_paiement - d.liquide_le).days for d in paye_qs.filter(liquide_le__isnull=False) if d.date_paiement]
    dettes = sum(((d.montant_liquide or D0) - (d.montant_paye or D0) for d in DossierDepense.objects.filter(statut__in=NON_PAYES, **({"direction": direction} if direction else {}))), D0)
    from revenue.services import creances as calcul_creances

    cr = calcul_creances(au) if not direction else None
    if direction:
        tot = sum((t.reste_a_encaisser for t in TitreRecette.objects.filter(statut__in=("EMIS", "TRANSMIS_AC", "PRIS_EN_CHARGE", "ENCAISSE_PARTIEL"), direction=direction)), D0)
        cr = {"total": tot, "echu": None, "tranches": []}
    masse = D0
    if ex:
        from payroll.services import synthese as synth_paie

        masse = synth_paie(ex, direction)["masse"]
    tresorerie = None
    if not direction:
        from treasury.services import position

        tresorerie = position(au)["total"]
    return {
        "du": du, "au": au, "exercice": ex.code if ex else None,
        "budget": {"credit": budget.get("credit_actuel", D0), "engage": budget.get("engage", D0), "liquide": budget.get("liquide", D0), "paye": budget.get("paye", D0),
                   "disponible": budget.get("disponible", D0), "taux_engagement": budget.get("taux_engagement"), "taux_paiement": pct(budget.get("paye", D0), budget.get("credit_actuel", D0))},
        "recettes": {"emis": emis, "encaisse": encaisse, "taux_recouvrement": pct(encaisse, emis), "nombre": titres.count(), "delai_moyen": round(sum(delais) / len(delais)) if delais else None},
        "depenses": {"liquide": liquide, "paye": paye, "nombre": dep.count(), "delai_moyen_paiement": round(sum(delais_p) / len(delais_p)) if delais_p else None},
        "tresorerie": tresorerie, "creances": cr, "dettes": dettes, "masse_salariale": masse,
    }


# ---------------------------------------------------------------- Indicateurs de performance
def _statut(valeur, bon, moyen, inverse=False):
    if valeur is None:
        return "na"
    if inverse:
        return "bon" if valeur <= bon else "moyen" if valeur <= moyen else "mauvais"
    return "bon" if valeur >= bon else "moyen" if valeur >= moyen else "mauvais"


def indicateurs(du, au, s=None):
    s = s or synthese(du, au)
    ex = exercice_de(au)
    prorata = None
    if ex:
        total_j = (ex.date_fin - ex.date_debut).days + 1
        prorata = round(min(max((min(au, ex.date_fin) - ex.date_debut).days + 1, 0), total_j) * 100 / total_j, 1)
    te = s["budget"]["taux_engagement"]
    ecart_rythme = round(te - prorata, 1) if te is not None and prorata is not None else None
    charges = s["depenses"]["liquide"] + s["masse_salariale"]
    reco = Recommandation.objects.exclude(statut="NON_RETENUE")
    ex_ctrl = ExecutionControle.objects.filter(date_controle__range=(du, au))
    from analytique.services import DEPENSES_REALISEES
    from expenses.models import DossierDepense

    realisees = DossierDepense.objects.filter(statut__in=DEPENSES_REALISEES, liquide_le__range=(du, au))
    affectees = realisees.filter(affectations_analytiques__isnull=False).distinct().count()
    nb_anom = len(anomalies())
    k = [
        ("EXECUTION_BUDGET", "Taux d'engagement du budget", te, "%", f"Rythme attendu : {prorata} % de l'exercice écoulé" if prorata is not None else "",
         "na" if ecart_rythme is None else "bon" if abs(ecart_rythme) <= 10 else "moyen" if abs(ecart_rythme) <= 20 else "mauvais"),
        ("RECOUVREMENT", "Taux de recouvrement", s["recettes"]["taux_recouvrement"], "%", "Encaissé / émis sur la période", _statut(s["recettes"]["taux_recouvrement"], 80, 60)),
        ("DELAI_RECOUVREMENT", "Délai moyen de recouvrement", s["recettes"]["delai_moyen"], "jours", "Émission → encaissement complet", _statut(s["recettes"]["delai_moyen"], 30, 60, True)),
        ("DELAI_PAIEMENT", "Délai moyen de paiement", s["depenses"]["delai_moyen_paiement"], "jours", "Liquidation → paiement", _statut(s["depenses"]["delai_moyen_paiement"], 30, 60, True)),
        ("COUVERTURE", "Couverture des charges par les recettes", pct(s["recettes"]["emis"], charges), "%", "Recettes émises / (dépenses liquidées + masse salariale)",
         _statut(pct(s["recettes"]["emis"], charges), 50, 25)),
        ("MASSE_SALARIALE", "Poids de la masse salariale", pct(s["masse_salariale"], charges), "%", "Masse salariale / charges de la période", "info"),
        ("AFFECTATION", "Dépenses affectées en analytique", pct(affectees, realisees.count()), "%", "Dépenses liquidées avec affectation explicite", _statut(pct(affectees, realisees.count()), 70, 40)),
        ("RECOMMANDATIONS", "Recommandations mises en œuvre", pct(reco.filter(statut="CLOSE").count(), reco.count()), "%", f"{reco.filter(statut='CLOSE').count()} close(s) sur {reco.count()}",
         _statut(pct(reco.filter(statut="CLOSE").count(), reco.count()), 70, 40)),
        ("CONFORMITE", "Contrôles internes conformes", pct(ex_ctrl.filter(resultat="CONFORME").count(), ex_ctrl.count()), "%", f"{ex_ctrl.count()} contrôle(s) sur la période",
         _statut(pct(ex_ctrl.filter(resultat="CONFORME").count(), ex_ctrl.count()), 90, 70)),
        ("ANOMALIES", "Anomalies non traitées", nb_anom, "", "Détection automatique", "bon" if nb_anom == 0 else "moyen" if nb_anom <= 5 else "mauvais"),
    ]
    return [{"code": c, "libelle": l, "valeur": v, "unite": u, "detail": d, "statut": st} for c, l, v, u, d, st in k]


# ---------------------------------------------------------------- Tendances
def _mois_glissants(n, fin):
    out, y, m = [], fin.year, fin.month
    for _ in range(n):
        out.append((y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return list(reversed(out))


def tendances(nb_mois=12, fin=None, direction=None):
    from expenses.models import DossierDepense
    from payroll.models import LignePaie, RubriquePaie
    from revenue.models import Encaissement, TitreRecette

    fin = fin or timezone.localdate()
    mois = _mois_glissants(nb_mois + 12, fin)
    debut = date(mois[0][0], mois[0][1], 1)
    f = {"direction": direction} if direction else {}
    series = defaultdict(lambda: defaultdict(lambda: D0))
    for t in TitreRecette.objects.filter(statut__in=TITRES_EMIS, date_emission__gte=debut, **f):
        series["recettes"][(t.date_emission.year, t.date_emission.month)] += t.montant_net
    for e in Encaissement.objects.filter(date_encaissement__gte=debut, **({"titre__direction": direction} if direction else {})):
        series["encaissements"][(e.date_encaissement.year, e.date_encaissement.month)] += e.montant
    for d in DossierDepense.objects.filter(liquide_le__gte=debut, statut__in=LIQUIDES, **f):
        series["depenses"][(d.liquide_le.year, d.liquide_le.month)] += d.montant_liquide or D0
    for d in DossierDepense.objects.filter(date_paiement__gte=debut, **f):
        series["paiements"][(d.date_paiement.year, d.date_paiement.month)] += d.montant_paye or D0
    for r in (LignePaie.objects.filter(rubrique__nature__in=RubriquePaie.BRUT + ("CHARGE_PATRONALE",), **({"direction": direction} if direction else {}))
              .values("periode__exercice__date_debut", "periode__mois").annotate(s=Sum("montant"))):
        series["masse_salariale"][(r["periode__exercice__date_debut"].year, r["periode__mois"])] += r["s"]
    noms = ("recettes", "encaissements", "depenses", "paiements", "masse_salariale")
    rows = []
    for (y, m) in mois[-nb_mois:]:
        row = {"mois": f"{y}-{m:02d}", "libelle": f"{MOIS[m]} {str(y)[2:]}"}
        for n in noms:
            row[n] = series[n][(y, m)]
            row[f"{n}_n1"] = series[n][(y - 1, m)]
        rows.append(row)
    for n in noms:
        for i, r in enumerate(rows):
            fen = [rows[j][n] for j in range(max(0, i - 2), i + 1)]
            r[f"{n}_mm3"] = sum(fen, D0) / len(fen)
    resume = {}
    for n in noms:
        recents = sum((r[n] for r in rows[-3:]), D0)
        precedents = sum((r[n] for r in rows[-6:-3]), D0)
        n1 = sum((r[f"{n}_n1"] for r in rows[-3:]), D0)
        resume[n] = {"trois_derniers_mois": recents, "variation_trimestre": pct(recents - precedents, precedents), "variation_n1": pct(recents - n1, n1)}
    return {"mois": rows, "resume": resume}


# ---------------------------------------------------------------- Détection d'anomalies
REGLES = {
    "DOUBLON_FACTURE": "Même facture d'un fournisseur liquidée plusieurs fois",
    "DOUBLON_MONTANT": "Même fournisseur, même montant liquidé à moins de 7 jours",
    "PAIEMENT_SUPERIEUR": "Paiement supérieur au montant liquidé",
    "PAYE_SANS_FACTURE": "Dépense payée sans facture jointe",
    "FRACTIONNEMENT": "Fractionnement possible d'un achat sous le seuil de mise en concurrence",
    "LIGNE_DEPASSEE": "Ligne budgétaire engagée au-delà de son crédit",
    "FOURNISSEUR_BLOQUE": "Dossier en cours avec un fournisseur bloqué",
    "ENCAISSEMENT_SUPERIEUR": "Encaissement supérieur au montant du titre",
    "ECRITURES_ANCIENNES": "Écritures comptables en brouillon depuis plus de 30 jours",
    "AGENT_SORTI_PAYE": "Agent sorti présent dans une paie postérieure",
    "VARIATION_SALAIRE": "Salaire de base en variation de plus de 30 % d'un mois à l'autre",
    "CAISSE_PLAFOND": "Caisse au-delà de son plafond",
}


def anomalies(inclure_traitees=False):
    from budget.models import LigneBudgetaire
    from budget.services import situation_lignes
    from expenses.models import DossierDepense
    from payroll.models import LignePaie, PeriodePaie
    from public_accounting.models import Ecriture
    from revenue.models import TitreRecette
    from treasury.services import position

    today = timezone.localdate()
    out = []

    def add(regle, cle, niveau, titre, detail, lien, montant=None):
        out.append({"cle": f"{regle}:{cle}", "regle": regle, "regle_libelle": REGLES[regle], "niveau": niveau, "titre": titre, "detail": detail, "lien": lien, "montant": montant})

    actifs = DossierDepense.objects.exclude(statut__in=("BROUILLON", "ANNULE", "REJETE")).select_related("fournisseur")
    par_facture = defaultdict(list)
    for d in actifs.filter(fournisseur__isnull=False).exclude(facture_numero=""):
        par_facture[(d.fournisseur_id, d.facture_numero.strip().upper())].append(d)
    for (f, num), ds in par_facture.items():
        if len(ds) > 1:
            add("DOUBLON_FACTURE", f"{f}-{num}", "critique", f"Facture {num} de {ds[0].fournisseur.raison_sociale} liquidée {len(ds)} fois", ", ".join(d.numero or str(d.pk) for d in ds), "/daaf/depenses#tous",
                sum((d.montant_liquide or D0 for d in ds), D0))
    liq = list(actifs.filter(fournisseur__isnull=False, liquide_le__isnull=False, montant_liquide__isnull=False).order_by("fournisseur_id", "montant_liquide", "liquide_le"))
    for a, b in zip(liq, liq[1:]):
        if a.fournisseur_id == b.fournisseur_id and a.montant_liquide == b.montant_liquide and abs((b.liquide_le - a.liquide_le).days) <= 7 and (a.facture_numero or "") != (b.facture_numero or "x"):
            add("DOUBLON_MONTANT", f"{a.pk}-{b.pk}", "avertissement", f"{a.fournisseur.raison_sociale} : deux liquidations de {fmt(a.montant_liquide)}", f"{a.numero} et {b.numero} à {abs((b.liquide_le - a.liquide_le).days)} jour(s) d'intervalle", "/daaf/depenses#tous", a.montant_liquide)
    for d in actifs.filter(montant_paye__gt=F("montant_liquide")):
        add("PAIEMENT_SUPERIEUR", d.pk, "critique", f"{d.numero} : payé {fmt(d.montant_paye)} pour {fmt(d.montant_liquide)} liquidés", d.objet, "/daaf/depenses#tous", d.montant_paye - d.montant_liquide)
    for d in actifs.filter(statut="PAYE").exclude(pieces__type_piece="FACTURE").exclude(type_depense__in=("MISSION", "FONCTIONNEMENT")):
        add("PAYE_SANS_FACTURE", d.pk, "avertissement", f"{d.numero} payé sans facture jointe", d.objet, "/daaf/depenses#tous", d.montant_paye)
    seuil = Decimal(str(get_parametre("marche_seuil_cotation", 0) or 0))
    if seuil:
        par_f = defaultdict(list)
        for d in actifs.filter(fournisseur__isnull=False, marche__isnull=True, created_at__date__gte=today - timedelta(days=90)):
            m = d.montant_engage or d.montant_estime
            if m < seuil:
                par_f[d.fournisseur_id].append(d)
        for f, ds in par_f.items():
            ds.sort(key=lambda x: x.created_at)
            for i in range(len(ds)):
                fen = [x for x in ds[i:] if (x.created_at - ds[i].created_at).days <= 30]
                total = sum(((x.montant_engage or x.montant_estime) for x in fen), D0)
                if len(fen) >= 2 and total >= seuil:
                    add("FRACTIONNEMENT", f"{f}-{fen[0].pk}", "avertissement", f"{fen[0].fournisseur.raison_sociale} : {len(fen)} achats pour {fmt(total)} en 30 jours",
                        f"Chacun sous le seuil de {fmt(seuil)} ; total au-dessus", "/daaf/depenses#tous", total)
                    break
    ex = exercice_de(today)
    if ex:
        for s in situation_lignes(ex, LigneBudgetaire.objects.filter(exercice=ex)):
            if s["engage"] > s["credit_actuel"] and s["engage"] > 0:
                add("LIGNE_DEPASSEE", s["id"], "critique", f"Ligne {s['code']} engagée au-delà du crédit", f"{s['libelle']} : engagé {fmt(s['engage'])} pour {fmt(s['credit_actuel'])}", "/daaf/budget#execution",
                    s["engage"] - s["credit_actuel"])
    for d in actifs.filter(fournisseur__bloque=True).exclude(statut="PAYE"):
        add("FOURNISSEUR_BLOQUE", d.pk, "critique", f"{d.numero} : fournisseur bloqué ({d.fournisseur.raison_sociale})", d.fournisseur.motif_blocage or "", "/daaf/depenses#tous", d.montant_engage)
    for t in TitreRecette.objects.filter(statut__in=TITRES_EMIS):
        if t.montant_encaisse > t.montant_net and t.montant_net > 0:
            add("ENCAISSEMENT_SUPERIEUR", t.pk, "avertissement", f"{t.numero} : encaissé {fmt(t.montant_encaisse)} pour {fmt(t.montant_net)}", t.libelle, "/daaf/recettes#titres", t.montant_encaisse - t.montant_net)
    vieilles = Ecriture.objects.filter(statut="BROUILLON", created_at__date__lt=today - timedelta(days=30)).count()
    if vieilles:
        add("ECRITURES_ANCIENNES", today.strftime("%Y%m"), "avertissement", f"{vieilles} écriture(s) en brouillon depuis plus de 30 jours", "À valider ou supprimer par l'Agent comptable", "/ac/comptabilite#ecritures")
    for l in LignePaie.objects.filter(agent__statut="SORTI", agent__date_sortie__isnull=False).select_related("agent", "periode", "periode__exercice"):
        debut_mois = date(l.periode.exercice.date_debut.year, l.periode.mois, 1)
        if l.agent.date_sortie < debut_mois:
            add("AGENT_SORTI_PAYE", f"{l.agent_id}-{l.periode_id}", "critique", f"Agent {l.agent.matricule} sorti le {l.agent.date_sortie:%d/%m/%Y} présent dans la paie {l.periode.code}", "", "/daaf/personnel#paie", l.montant)
    periodes = list(PeriodePaie.objects.order_by("-exercice__date_debut", "-mois")[:2])
    if len(periodes) == 2:
        sb = lambda p: {r["agent"]: r["s"] for r in LignePaie.objects.filter(periode=p, rubrique__nature="SALAIRE_BASE").values("agent").annotate(s=Sum("montant"))}  # noqa: E731
        der, prec = sb(periodes[0]), sb(periodes[1])
        for a, m in der.items():
            if a in prec and prec[a] and abs(m - prec[a]) / prec[a] > Decimal("0.3"):
                add("VARIATION_SALAIRE", f"{a}-{periodes[0].pk}", "avertissement", f"Salaire de base en variation de {round(float((m - prec[a]) / prec[a]) * 100)} % (paie {periodes[0].code})",
                    f"{fmt(prec[a])} → {fmt(m)}", "/daaf/personnel#paie", m - prec[a])
    for c in position(today)["caisses"]:
        if c.get("plafond") and c["solde"] > c["plafond"]:
            add("CAISSE_PLAFOND", c["id"], "avertissement", f"Caisse {c['libelle']} au-delà de son plafond", f"Solde {fmt(c['solde'])} pour un plafond de {fmt(c['plafond'])}", "/daaf/tresorerie#caisses", c["solde"] - c["plafond"])
    traitees = {t.cle: t for t in TraitementAnomalie.objects.filter(cle__in=[a["cle"] for a in out])}
    if inclure_traitees:
        for a in out:
            t = traitees.get(a["cle"])
            a["traitement"] = {"decision": t.get_decision_display(), "commentaire": t.commentaire, "par": t.par.get_full_name() or t.par.username, "le": t.le} if t else None
        return out
    return [a for a in out if a["cle"] not in traitees]


def traiter_anomalie(user, cle, decision, commentaire):
    if decision not in dict(TraitementAnomalie.DECISIONS):
        raise ValidationError({"decision": "Décision invalide."})
    if not (commentaire or "").strip():
        raise ValidationError({"commentaire": "Expliquez la décision."})
    regle = cle.split(":", 1)[0]
    if regle not in REGLES:
        raise ValidationError({"cle": "Anomalie inconnue."})
    t, _ = TraitementAnomalie.objects.update_or_create(cle=cle, defaults={"regle": regle, "decision": decision, "commentaire": commentaire, "par": user})
    return t


# ---------------------------------------------------------------- Alertes consolidées
LIENS = {"procurement": "/daaf/marches#", "assets": "/daaf/patrimoine#", "inventory": "/daaf/stocks#", "payroll": "/daaf/personnel#"}


def alertes_consolidees(jour=None):
    """Toutes les alertes des modules, plus les anomalies, les tendances inhabituelles, les recommandations échues et les contrôles en retard, triées par priorité."""
    from assets import services as pat
    from inventory import services as stk
    from payroll import services as paie
    from procurement import services as mp
    from treasury import services as tre

    jour = jour or timezone.localdate()
    ex = exercice_de(jour)
    out = []

    def add(module, a, lien=None):
        out.append({"module": module, "niveau": "critique" if a.get("niveau") == "critique" else "avertissement", "titre": a["titre"], "detail": a.get("detail", ""), "lien": lien or a.get("lien", "")})

    for a in tre.alertes():
        add("Trésorerie", a)
    for nom, mod, fn in (("Marchés", "procurement", lambda: mp.alertes(ex)), ("Patrimoine", "assets", pat.alertes), ("Stocks", "inventory", stk.alertes), ("Personnel", "payroll", lambda: paie.alertes(ex) if ex else [])):
        try:
            for a in fn():
                add(nom, a, LIENS[mod] + (a.get("lien") or ""))
        except Exception:  # un module en erreur ne doit pas masquer les autres alertes
            continue
    if ex:
        from analytique.services import tableau_bord

        for a in tableau_bord(ex)["alertes"]:
            add("Projets", a, "/daaf/analytique#projets")
    for a in anomalies():
        add("Anomalies", a)
    t = tendances(6, jour)["resume"]
    seuil = float(get_parametre("pilotage_seuil_tendance_pct", 25) or 25)
    if t["recettes"]["variation_trimestre"] is not None and t["recettes"]["variation_trimestre"] <= -seuil:
        add("Tendances", {"niveau": "critique", "titre": f"Recettes en baisse de {-t['recettes']['variation_trimestre']} % sur trois mois", "detail": "Comparaison avec les trois mois précédents"}, "/directions-360/pilotage#tendances")
    if t["depenses"]["variation_trimestre"] is not None and t["depenses"]["variation_trimestre"] >= seuil:
        add("Tendances", {"niveau": "avertissement", "titre": f"Dépenses en hausse de {t['depenses']['variation_trimestre']} % sur trois mois", "detail": "Comparaison avec les trois mois précédents"}, "/directions-360/pilotage#tendances")
    for r in Recommandation.objects.filter(statut__in=("OUVERTE", "EN_COURS"), echeance__lt=jour).select_related("audit"):
        add("Audit", {"niveau": "critique" if r.criticite == "HAUTE" else "avertissement", "titre": f"Recommandation échue : {r.libelle[:90]}", "detail": f"Échéance {r.echeance:%d/%m/%Y} · {r.audit.reference if r.audit else 'contrôle interne'}"},
            "/directions-360/pilotage#audits")
    for p, due in controles_en_retard(jour):
        add("Contrôle interne", {"niveau": "avertissement", "titre": f"Contrôle {p.code} à réaliser", "detail": f"{p.libelle} - attendu depuis le {due:%d/%m/%Y}"}, "/directions-360/pilotage#controles")
    vus, uniques = set(), []
    for a in out:
        if a["titre"] in vus:
            continue
        vus.add(a["titre"])
        uniques.append(a)
    ordre = {"critique": 0, "avertissement": 1}
    return sorted(uniques, key=lambda a: (ordre.get(a["niveau"], 2), a["module"]))


# ---------------------------------------------------------------- Tableaux de bord
def periode_exercice(jour=None):
    jour = jour or timezone.localdate()
    ex = exercice_de(jour)
    return (ex.date_debut if ex else date(jour.year, 1, 1)), min(jour, ex.date_fin) if ex else jour


def tableau_dg(jour=None):
    du, au = periode_exercice(jour)
    s = synthese(du, au)
    al = alertes_consolidees(jour)
    ex = exercice_de(au)
    res = None
    if ex:
        from analytique.services import resultat_analytique

        r = resultat_analytique(ex)
        res = {k: r[k] for k in ("total_recettes", "total_cout_complet", "resultat")}
    return {"synthese": s, "indicateurs": indicateurs(du, au, s), "tendances": tendances(12, au), "alertes": [a for a in al if a["niveau"] == "critique"][:12], "nb_alertes": len(al),
            "analytique": res, "audits": resume_audits()}


def tableau_daaf(jour=None):
    from budget.models import LigneBudgetaire
    from budget.services import agreger, situation_lignes
    from expenses.models import DossierDepense
    from workflow.models import InstanceValidation

    du, au = periode_exercice(jour)
    s = synthese(du, au)
    ex = exercice_de(au)
    par_dir = sorted(({"cle": k, **v} for k, v in agreger(situation_lignes(ex, LigneBudgetaire.objects.filter(exercice=ex)), "direction_nom").items()),
                     key=lambda x: -x["credit_actuel"]) if ex else []
    statuts = dict(DossierDepense.STATUT_CHOICES)
    dep = [{"statut": statuts[r["statut"]], "nombre": r["n"]} for r in DossierDepense.objects.filter(exercice=ex).exclude(statut__in=("ANNULE", "REJETE")).values("statut").annotate(n=Count("id")).order_by("statut")] if ex else []
    from assets.services import dashboard as d_pat
    from inventory.services import dashboard as d_stk
    from procurement.services import dashboard as d_mp

    mp = d_mp(ex) if ex else {}
    return {"synthese": s, "indicateurs": indicateurs(du, au, s), "validations_en_attente": InstanceValidation.objects.filter(statut="EN_COURS").count(), "budget_par_direction": par_dir,
            "depenses_par_statut": dep, "marches": {k: mp.get(k) for k in ("en_cours", "contracte", "paye")} if mp else None,
            "patrimoine": {k: v for k, v in d_pat(ex).items() if k in ("nombre", "brut", "vnc")} if ex else None,
            "stocks": {"valeur": d_stk_valeur()}, "alertes": alertes_consolidees(jour)[:15], "tendances": tendances(12, au)}


def d_stk_valeur():
    from inventory.models import NiveauStock

    return NiveauStock.objects.aggregate(v=Sum("valeur"))["v"] or D0


def tableau_ac(jour=None):
    from expenses.models import DossierDepense
    from public_accounting.models import CompteFinancier, Ecriture
    from revenue.models import TitreRecette
    from treasury.services import flux_a_rattacher, position

    du, au = periode_exercice(jour)
    s = synthese(du, au)
    ex = exercice_de(au)
    cf = CompteFinancier.objects.filter(exercice=ex).first() if ex else None
    return {"synthese": s, "tresorerie": position(au),
            "travail": {"depenses_a_prendre_en_charge": DossierDepense.objects.filter(statut="TRANSMIS_AC").count(), "depenses_a_payer": DossierDepense.objects.filter(statut="PRIS_EN_CHARGE").count(),
                        "titres_a_prendre_en_charge": TitreRecette.objects.filter(statut="TRANSMIS_AC").count(), "titres_a_encaisser": TitreRecette.objects.filter(statut__in=("PRIS_EN_CHARGE", "ENCAISSE_PARTIEL")).count(),
                        "ecritures_brouillon": Ecriture.objects.filter(statut="BROUILLON").count(), "flux_a_rattacher": len(flux_a_rattacher())},
            "compte_financier": cf.get_statut_display() if cf else "En préparation", "alertes": [a for a in alertes_consolidees(jour) if a["module"] in ("Trésorerie", "Anomalies", "Audit")][:12],
            "tendances": tendances(12, au)}


def tableau_direction(direction, jour=None):
    from analytique.models import ProjetFinance
    from budget.models import LigneBudgetaire
    from budget.services import situation_lignes

    du, au = periode_exercice(jour)
    s = synthese(du, au, direction)
    ex = exercice_de(au)
    lignes = situation_lignes(ex, LigneBudgetaire.objects.filter(exercice=ex, direction=direction)) if ex else []
    from inventory.services import consommations

    conso = consommations(du, au, direction)
    return {"direction": direction.nom, "synthese": s, "lignes_budget": lignes, "consommations": {"total": conso["total"], "par_categorie": conso["par_categorie"]},
            "projets": [{"code": p.code, "intitule": p.intitule, "statut": p.get_statut_display()} for p in ProjetFinance.objects.filter(direction=direction)],
            "recommandations": [{"id": r.pk, "libelle": r.libelle, "statut": r.get_statut_display(), "echeance": r.echeance, "avancement": r.avancement}
                                for r in Recommandation.objects.filter(direction=direction).exclude(statut__in=("CLOSE", "NON_RETENUE"))],
            "tendances": tendances(12, au, direction)}


# ---------------------------------------------------------------- Audits et recommandations
def creer_audit(user, **c):
    if not (c.get("titre") or "").strip() or not c.get("date_debut"):
        raise ValidationError({"detail": "Titre et date de début obligatoires."})
    a = Audit.objects.create(cree_par=user, **c)
    a.reference = f"AUD-{a.date_debut.year}-{a.pk:03d}"
    a.save(update_fields=["reference"])
    return a


def creer_recommandation(user, audit=None, **c):
    if not (c.get("libelle") or "").strip():
        raise ValidationError({"libelle": "Libellé obligatoire."})
    r = Recommandation.objects.create(audit=audit, cree_par=user, **c)
    if not r.numero:
        r.numero = f"{audit.reference if audit else 'RCI'}-R{(audit.recommandations.count() if audit else Recommandation.objects.filter(audit__isnull=True).count()):02d}"
        r.save(update_fields=["numero"])
    return r


@transaction.atomic
def suivre(r, user, avancement, commentaire, preuve=None, jour=None):
    if r.statut in ("CLOSE", "NON_RETENUE"):
        raise ValidationError({"detail": "Cette recommandation est close."})
    avancement = int(avancement)
    if not 0 <= avancement <= 100 or not (commentaire or "").strip():
        raise ValidationError({"detail": "Avancement (0 à 100) et commentaire obligatoires."})
    SuiviRecommandation.objects.create(recommandation=r, date=jour or timezone.localdate(), avancement=avancement, commentaire=commentaire, preuve=preuve, par=user)
    r.avancement = avancement
    r.statut = "MISE_EN_OEUVRE" if avancement >= 100 else "EN_COURS" if avancement > 0 else "OUVERTE"
    r.save(update_fields=["avancement", "statut"])
    return r


def verifier(r, user, conforme=True, commentaire=""):
    if r.statut != "MISE_EN_OEUVRE":
        raise ValidationError({"detail": "Seule une recommandation déclarée mise en œuvre peut être vérifiée."})
    if r.responsable_id == user.pk:
        raise ValidationError({"detail": "La vérification est faite par une autre personne que le responsable de la mise en œuvre."})
    if conforme:
        r.statut, r.verifiee_par, r.verifiee_le = "CLOSE", user, timezone.localdate()
    else:
        if not (commentaire or "").strip():
            raise ValidationError({"commentaire": "Expliquez pourquoi la mise en œuvre n'est pas probante."})
        r.statut, r.avancement = "EN_COURS", min(r.avancement, 90)
        SuiviRecommandation.objects.create(recommandation=r, date=timezone.localdate(), avancement=r.avancement, commentaire=f"Vérification non concluante : {commentaire}", par=user)
    r.save()
    return r


def ne_pas_retenir(r, user, motif):
    if r.statut in ("CLOSE", "NON_RETENUE"):
        raise ValidationError({"detail": "Cette recommandation est déjà close."})
    if not (motif or "").strip():
        raise ValidationError({"motif": "Motivez la décision."})
    r.statut, r.motif_non_retenue = "NON_RETENUE", motif
    r.save(update_fields=["statut", "motif_non_retenue"])
    return r


def resume_audits():
    reco = Recommandation.objects.exclude(statut="NON_RETENUE")
    today = timezone.localdate()
    return {"audits_en_cours": Audit.objects.exclude(statut="CLOS").count(), "recommandations": reco.count(), "closes": reco.filter(statut="CLOSE").count(),
            "echues": reco.filter(statut__in=("OUVERTE", "EN_COURS"), echeance__lt=today).count(), "haute_ouvertes": reco.filter(criticite="HAUTE").exclude(statut="CLOSE").count(),
            "taux_mise_en_oeuvre": pct(reco.filter(statut="CLOSE").count(), reco.count())}


# ---------------------------------------------------------------- Contrôle interne
JOURS = {"MENSUELLE": 31, "TRIMESTRIELLE": 92, "SEMESTRIELLE": 183, "ANNUELLE": 366}


def controles_en_retard(jour=None):
    jour = jour or timezone.localdate()
    out = []
    for p in PointControle.objects.filter(actif=True):
        dernier = p.executions.order_by("-date_controle").values_list("date_controle", flat=True).first()
        due = (dernier + timedelta(days=JOURS[p.frequence])) if dernier else None
        if due is None or due < jour:
            out.append((p, due or jour))
    return out


def executer_controle(user, point, resultat, periode, constat="", preuve=None, jour=None, creer_reco=False, responsable=None, echeance=None):
    if resultat not in dict(ExecutionControle.RESULTATS):
        raise ValidationError({"resultat": "Résultat invalide."})
    if resultat != "CONFORME" and not (constat or "").strip():
        raise ValidationError({"constat": "Décrivez le constat de non-conformité."})
    reco = None
    if creer_reco and resultat != "CONFORME":
        reco = creer_recommandation(user, None, libelle=f"[{point.code}] {constat}", processus=point.processus, criticite="HAUTE" if resultat == "NON_CONFORME" else "MOYENNE",
                                    direction=point.direction, responsable=responsable, echeance=echeance)
    return ExecutionControle.objects.create(point=point, date_controle=jour or timezone.localdate(), periode=periode or "", resultat=resultat, constat=constat, preuve=preuve, recommandation=reco, par=user)


def executer_automatique(user, point):
    """Contrôle adossé à une règle de détection : conforme s'il n'y a aucune anomalie non traitée pour cette règle."""
    if not point.regle_anomalie or point.regle_anomalie not in REGLES:
        raise ValidationError({"detail": "Ce point de contrôle n'est pas adossé à une règle automatique."})
    trouvees = [a for a in anomalies() if a["regle"] == point.regle_anomalie]
    constat = "; ".join(a["titre"] for a in trouvees[:10])
    return executer_controle(user, point, "CONFORME" if not trouvees else "NON_CONFORME", timezone.localdate().strftime("%m/%Y"),
                             constat if trouvees else "Aucune anomalie détectée", jour=timezone.localdate())


POINTS_DEFAUT = [
    ("CI-DEP-01", "Absence de double liquidation d'une même facture", "DEPENSES", "MENSUELLE", "DOUBLON_FACTURE"),
    ("CI-DEP-02", "Paiements conformes aux montants liquidés", "DEPENSES", "MENSUELLE", "PAIEMENT_SUPERIEUR"),
    ("CI-DEP-03", "Présence de la facture pour toute dépense payée", "DEPENSES", "MENSUELLE", "PAYE_SANS_FACTURE"),
    ("CI-ACH-01", "Respect des seuils de mise en concurrence (pas de fractionnement)", "ACHATS", "TRIMESTRIELLE", "FRACTIONNEMENT"),
    ("CI-ACH-02", "Aucune commande auprès d'un fournisseur bloqué", "ACHATS", "MENSUELLE", "FOURNISSEUR_BLOQUE"),
    ("CI-BUD-01", "Aucun engagement au-delà des crédits", "BUDGET", "MENSUELLE", "LIGNE_DEPASSEE"),
    ("CI-REC-01", "Encaissements cohérents avec les titres émis", "RECETTES", "MENSUELLE", "ENCAISSEMENT_SUPERIEUR"),
    ("CI-CPT-01", "Validation régulière des écritures comptables", "COMPTABILITE", "MENSUELLE", "ECRITURES_ANCIENNES"),
    ("CI-PAI-01", "Aucun agent sorti dans la paie", "PAIE", "MENSUELLE", "AGENT_SORTI_PAYE"),
    ("CI-PAI-02", "Variations de salaire justifiées", "PAIE", "MENSUELLE", "VARIATION_SALAIRE"),
    ("CI-TRE-01", "Respect des plafonds d'encaisse", "TRESORERIE", "MENSUELLE", "CAISSE_PLAFOND"),
    ("CI-TRE-02", "Rapprochement bancaire mensuel effectué et validé", "TRESORERIE", "MENSUELLE", ""),
    ("CI-PAT-01", "Inventaire physique annuel des immobilisations", "PATRIMOINE", "ANNUELLE", ""),
    ("CI-STK-01", "Inventaire des magasins et ajustement des écarts", "STOCKS", "SEMESTRIELLE", ""),
]


def seed_points():
    n = 0
    for code, lib, proc, freq, regle in POINTS_DEFAUT:
        _, cree = PointControle.objects.get_or_create(code=code, defaults={"libelle": lib, "processus": proc, "frequence": freq, "regle_anomalie": regle})
        n += cree
    return n


# ---------------------------------------------------------------- Rapports périodiques
def bornes(type_rapport, reference):
    y, m = reference.year, reference.month
    if type_rapport == "MENSUEL":
        return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])
    if type_rapport == "TRIMESTRIEL":
        t = (m - 1) // 3
        return date(y, 3 * t + 1, 1), date(y, 3 * t + 3, calendar.monthrange(y, 3 * t + 3)[1])
    if type_rapport == "SEMESTRIEL":
        return (date(y, 1, 1), date(y, 6, 30)) if m <= 6 else (date(y, 7, 1), date(y, 12, 31))
    return date(y, 1, 1), date(y, 12, 31)


@transaction.atomic
def generer_rapport(user, type_rapport, du=None, au=None, reference=None):
    from django.core.files.base import ContentFile

    from . import exports

    if type_rapport not in dict(RapportPeriodique.TYPES):
        raise ValidationError({"type_rapport": "Type invalide."})
    if type_rapport != "PERSONNALISE":
        du, au = bornes(type_rapport, reference or timezone.localdate())
    if not du or not au or au < du:
        raise ValidationError({"detail": "Période invalide."})
    s = synthese(du, au)
    k = indicateurs(du, au, s)
    t = tendances(12, au)
    an = anomalies()
    au_ = resume_audits()
    titre = f"Rapport {dict(RapportPeriodique.TYPES)[type_rapport].lower()} de gestion financière - du {du:%d/%m/%Y} au {au:%d/%m/%Y}"
    r = RapportPeriodique.objects.create(type_rapport=type_rapport, titre=titre, du=du, au=au, genere_par=user, indicateurs=exports.jsonable({"synthese": s, "indicateurs": k, "audits": au_}))
    nom = f"rapport-{type_rapport.lower()}-{du:%Y%m%d}-{au:%Y%m%d}"
    r.fichier_pdf.save(f"{nom}.pdf", ContentFile(exports.rapport_pdf(titre, s, k, t, an, au_)), save=False)
    r.fichier_xlsx.save(f"{nom}.xlsx", ContentFile(exports.rapport_xlsx(titre, s, k, t, an)), save=False)
    r.save()
    return r
