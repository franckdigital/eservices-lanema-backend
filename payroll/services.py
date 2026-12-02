"""Règles métier du Lot 10. Codes de rubriques, taux de charges, plafond d'avance et règles de simulation sont des hypothèses à valider avec la DAAF et le service RH."""
import calendar
import csv
import io
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from referentiels.permissions import est_admin_daaf
from referentiels.services import get_parametre
from workflow import engine
from workflow.models import CircuitValidation

from .models import AgentPaie, AvancePersonnel, EffectifBudgetaire, LignePaie, PeriodePaie, RubriquePaie, SimulationMasse

D0 = Decimal("0")
CENT = Decimal("0.01")
MOIS = ["", "janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]


def q2(x):
    return Decimal(x).quantize(CENT, rounding=ROUND_HALF_UP)


def fmt(x):
    return f"{Decimal(x):,.0f}".replace(",", " ") + " FCFA"


def montant(v):
    """Lit un montant au format français ou anglais (« 1 234 567,50 », « 1234567.5 »)."""
    if v is None or v == "":
        return D0
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v))
    s = re.sub(r"[\s  ]", "", str(v)).replace("FCFA", "")
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    else:
        s = s.replace(",", ".")
    try:
        return Decimal(s)
    except InvalidOperation:
        raise ValueError(f"montant illisible « {v} »")


# ---------------------------------------------------------------- Import de la paie
def _lire(fichier):
    nom = (getattr(fichier, "name", "") or "").lower()
    if nom.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook

        ws = load_workbook(fichier, read_only=True, data_only=True).active
        rows = [[("" if c is None else c) for c in r] for r in ws.iter_rows(values_only=True)]
    else:
        brut = fichier.read()
        texte = brut.decode("utf-8-sig") if isinstance(brut, bytes) else brut
        try:
            dialect = csv.Sniffer().sniff(texte[:2000], delimiters=";,\t")
        except csv.Error:
            dialect = csv.excel
            dialect.delimiter = ";"
        rows = list(csv.reader(io.StringIO(texte), dialect))
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    if len(rows) < 2:
        raise ValidationError({"fichier": "Le fichier ne contient aucune donnée."})
    entete = [str(c).strip() for c in rows[0]]
    return entete, rows[1:]


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s).lower().replace("é", "e").replace("è", "e"))


def _direction(valeur):
    from core.models import Direction

    v = str(valeur or "").strip()
    if not v:
        return None
    return Direction.objects.filter(nom__iexact=v).first()


def _agent(matricule, nom, direction_txt, emploi, creer, nouveaux):
    from core.models import FicheAgent

    a = AgentPaie.objects.filter(matricule=matricule).first()
    if a is None:
        if not creer:
            raise ValueError(f"matricule {matricule} inconnu")
        fiche = FicheAgent.objects.filter(matricule=matricule).first()
        a = AgentPaie.objects.create(matricule=matricule, nom=(nom or (f"{fiche.nom} {fiche.prenoms}" if fiche else matricule))[:200], fiche=fiche,
                                     direction=_direction(direction_txt) or (fiche.direction if fiche else None), emploi=(emploi or (fiche.emploi if fiche else ""))[:200],
                                     categorie=(fiche.grade if fiche else "")[:100], date_entree=fiche.date_prise_service if fiche else None)
        nouveaux.append(matricule)
    else:
        d = _direction(direction_txt)
        if d and d.pk != a.direction_id:
            a.direction = d
            a.save(update_fields=["direction"])
    return a


@transaction.atomic
def importer_paie(user, exercice, mois, fichier, creer_agents=True, remplacer=False):
    """Importe le résultat mensuel du logiciel de paie. Deux formats acceptés :
    - « long » : colonnes matricule, rubrique, montant (et facultativement nom, direction, emploi) ;
    - « large » : colonnes matricule, nom, direction, emploi puis une colonne par code de rubrique."""
    mois = int(mois)
    if not 1 <= mois <= 12:
        raise ValidationError({"mois": "Mois invalide."})
    if exercice.statut != "OUVERT":
        raise ValidationError({"detail": f"L'exercice {exercice.code} n'est pas ouvert."})
    p = PeriodePaie.objects.filter(exercice=exercice, mois=mois).first()
    if p and p.statut != "IMPORTEE":
        raise ValidationError({"detail": f"La paie de {MOIS[mois]} est déjà validée : elle ne peut plus être réimportée."})
    if p and not remplacer:
        raise ValidationError({"detail": f"La paie de {MOIS[mois]} est déjà importée : cochez « remplacer » pour la réimporter."})
    entete, lignes = _lire(fichier)
    cols = {_norm(c): i for i, c in enumerate(entete)}
    if "matricule" not in cols:
        raise ValidationError({"fichier": "Colonne « matricule » introuvable."})
    rubriques = {r.code.upper(): r for r in RubriquePaie.objects.filter(actif=True)}
    long_format = "rubrique" in cols and "montant" in cols
    col_rub = {} if long_format else {i: rubriques[c.strip().upper()] for i, c in enumerate(entete) if c.strip().upper() in rubriques}
    if not long_format and not col_rub:
        raise ValidationError({"fichier": "Aucune colonne ne correspond à un code de rubrique de paie (voir Rubriques)."})
    if p:
        p.lignes.all().delete()
        p.importee_par = user
    else:
        p = PeriodePaie(exercice=exercice, mois=mois, importee_par=user)
    if hasattr(fichier, "seek"):
        fichier.seek(0)
    p.fichier = fichier if hasattr(fichier, "name") else None
    p.statut = "IMPORTEE"
    p.save()

    def cell(row, cle):
        i = cols.get(cle)
        return str(row[i]).strip() if i is not None and i < len(row) and row[i] is not None else ""

    cumul, erreurs, nouveaux = {}, [], []
    for n, row in enumerate(lignes, start=2):
        mat = cell(row, "matricule")
        if not mat:
            continue
        try:
            agent = _agent(mat, cell(row, "nom"), cell(row, "direction"), cell(row, "emploi"), creer_agents, nouveaux)
            if long_format:
                r = rubriques.get(cell(row, "rubrique").upper())
                if r is None:
                    raise ValueError(f"rubrique « {cell(row, 'rubrique')} » inconnue")
                paires = [(r, montant(row[cols["montant"]]))]
            else:
                paires = [(r, montant(row[i] if i < len(row) else "")) for i, r in col_rub.items()]
        except ValueError as e:
            erreurs.append(f"Ligne {n} : {e}")
            continue
        for r, m in paires:
            if m:
                cumul[(agent.pk, r.pk)] = cumul.get((agent.pk, r.pk), D0) + m
    agents = {a.pk: a for a in AgentPaie.objects.filter(pk__in={k[0] for k in cumul})}
    LignePaie.objects.bulk_create([LignePaie(periode=p, agent=agents[a], rubrique_id=r, direction=agents[a].direction, montant=m) for (a, r), m in cumul.items()])
    sb = RubriquePaie.objects.filter(nature="SALAIRE_BASE").values_list("pk", flat=True)
    for (a, r), m in cumul.items():
        if r in sb:
            AgentPaie.objects.filter(pk=a).update(salaire_base=m, statut="ACTIF")
    p.rapport_import = {"lignes": len(cumul), "agents": len(agents), "nouveaux_agents": nouveaux, "erreurs": erreurs[:200], "format": "long" if long_format else "large",
                        "masse": str(masse_periode(p))}
    p.save(update_fields=["rapport_import"])
    if not cumul:
        raise ValidationError({"fichier": "Aucun montant importé.", "erreurs": erreurs[:20]})
    return p


def masse_periode(p, direction=None):
    qs = p.lignes.filter(rubrique__nature__in=RubriquePaie.BRUT + ("CHARGE_PATRONALE",))
    if direction:
        qs = qs.filter(direction=direction)
    return qs.aggregate(s=Sum("montant"))["s"] or D0


@transaction.atomic
def valider_periode(p, user):
    if p.statut != "IMPORTEE":
        raise ValidationError({"detail": "Cette paie est déjà validée."})
    if not est_admin_daaf(user):
        raise ValidationError({"detail": "La paie importée est validée par la DAAF."})
    if p.importee_par_id == user.pk:
        raise ValidationError({"detail": "La paie est validée par une autre personne que celle qui l'a importée."})
    p.statut, p.validee_par, p.validee_le = "VALIDEE", user, timezone.now()
    p.save()
    solder_avances()
    return p


def lignes_personnel(exercice):
    from budget.models import LigneBudgetaire

    out = {}
    for l in LigneBudgetaire.objects.filter(exercice=exercice, actif=True, compte__numero__startswith="66").select_related("direction").order_by("code"):
        out.setdefault(l.direction_id, l)
    return out


@transaction.atomic
def imputer_budget(p, user):
    """Engage et liquide la masse salariale du mois sur la ligne de personnel (compte 66) de chaque direction."""
    from budget.models import MouvementExecution
    from budget.services import situation_ligne

    if p.statut != "VALIDEE":
        raise ValidationError({"detail": "Seule une paie validée peut être imputée au budget."})
    if not est_admin_daaf(user):
        raise ValidationError({"detail": "L'imputation budgétaire de la paie est faite par la DAAF."})
    lignes = lignes_personnel(p.exercice)
    jour = date(p.exercice.date_debut.year, p.mois, calendar.monthrange(p.exercice.date_debut.year, p.mois)[1])
    imputes, non_imputes, depassements = [], [], []
    par_dir = p.lignes.filter(rubrique__nature__in=RubriquePaie.BRUT + ("CHARGE_PATRONALE",)).values("direction", "direction__nom").annotate(s=Sum("montant"))
    for r in par_dir:
        l = lignes.get(r["direction"])
        nom = r["direction__nom"] or "Sans direction"
        if l is None:
            non_imputes.append({"direction": nom, "montant": str(r["s"])})
            continue
        dispo = situation_ligne(l)["disponible"]
        for t in ("ENGAGEMENT", "LIQUIDATION"):
            MouvementExecution.objects.create(ligne=l, type_mouvement=t, montant=r["s"], date_mouvement=jour, reference=f"PAIE-{p.code}", libelle=f"Paie de {MOIS[p.mois]} {jour.year}", saisi_par=user)
        imputes.append({"direction": nom, "ligne": l.code, "montant": str(r["s"])})
        if r["s"] > dispo:
            depassements.append({"direction": nom, "ligne": l.code, "depassement": str(r["s"] - dispo)})
    p.imputation = {"imputes": imputes, "non_imputes": non_imputes, "depassements": depassements}
    p.statut = "IMPUTEE"
    p.save(update_fields=["imputation", "statut"])
    return p


# ---------------------------------------------------------------- Avances au personnel
def circuit_avance():
    try:
        return CircuitValidation.objects.get(code="AVANCE_PERSONNEL")
    except CircuitValidation.DoesNotExist:
        raise ValidationError({"detail": "Circuit « AVANCE_PERSONNEL » introuvable : lancez setup_daaf_lot1."})


def situation_avances(agent=None):
    """Affecte les remboursements (rubriques « remboursement d'avance » des paies validées) aux avances autorisées, de la plus ancienne à la plus récente."""
    qs = AvancePersonnel.objects.filter(statut__in=("AUTORISEE", "SOLDEE")).select_related("agent").order_by("agent_id", "autorisee_le", "id")
    if agent:
        qs = qs.filter(agent=agent)
    rembourse = {r["agent"]: r["s"] for r in LignePaie.objects.filter(rubrique__nature="RETENUE_AVANCE", periode__statut__in=("VALIDEE", "IMPUTEE"), **({"agent": agent} if agent else {}))
                 .values("agent").annotate(s=Sum("montant"))}
    out = {}
    for a in qs:
        dispo = rembourse.get(a.agent_id, D0)
        pris = min(dispo, a.montant)
        rembourse[a.agent_id] = dispo - pris
        out[a.pk] = {"rembourse": pris, "reste": a.montant - pris, "echeance": q2(a.montant / a.nombre_echeances)}
    return out


def solder_avances():
    for pk, s in situation_avances().items():
        if s["reste"] <= 0:
            AvancePersonnel.objects.filter(pk=pk, statut="AUTORISEE").update(statut="SOLDEE")


@transaction.atomic
def demander_avance(user, agent, montant_, motif, nombre_echeances=1, request=None):
    if engine.est_qualifie(user, "DAAF"):
        raise ValidationError({"detail": "La DAAF valide les avances : la demande est saisie par le Service financier."})
    montant_ = Decimal(str(montant_))
    if montant_ <= 0 or not (motif or "").strip():
        raise ValidationError({"detail": "Montant positif et motif obligatoires."})
    if agent.statut != "ACTIF":
        raise ValidationError({"detail": "Cet agent n'est plus actif."})
    if not 1 <= int(nombre_echeances) <= 24:
        raise ValidationError({"nombre_echeances": "Entre 1 et 24 échéances."})
    plafond = get_parametre("paie_plafond_avance_pct", 0) or 0
    if plafond and agent.salaire_base and montant_ > agent.salaire_base * Decimal(str(plafond)) / 100:
        raise ValidationError({"montant": f"L'avance dépasse {plafond} % du salaire de base ({fmt(agent.salaire_base * Decimal(str(plafond)) / 100)})."})
    sit = situation_avances(agent)
    en_cours = [a for a in agent.avances.filter(statut="AUTORISEE") if sit.get(a.pk, {}).get("reste", a.montant) > 0]
    if en_cours or agent.avances.filter(statut="DEMANDEE").exists():
        raise ValidationError({"detail": "Cet agent a déjà une avance en cours de remboursement ou en validation."})
    a = AvancePersonnel.objects.create(agent=agent, montant=montant_, motif=motif, nombre_echeances=nombre_echeances, date_demande=timezone.localdate(), saisie_par=user)
    a.numero = f"AVP-{timezone.localdate().year}-{a.pk:05d}"
    a.save(update_fields=["numero"])
    try:
        inst = engine.demarrer(circuit_avance(), objet_type="payroll.AvancePersonnel", objet_id=a.pk, objet_ref=a.numero, libelle=f"Avance sur salaire : {agent.nom}", montant=montant_,
                               demandeur=user, request=request)
    except engine.ValidationError as e:
        raise ValidationError({"detail": str(e)})
    a.instance_validation = inst
    a.save(update_fields=["instance_validation"])
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return a


def appliquer_decision(instance):
    if instance.objet_type != "payroll.AvancePersonnel":
        return
    a = AvancePersonnel.objects.filter(pk=instance.objet_id, statut="DEMANDEE").first()
    if a is None:
        return
    a.statut = "AUTORISEE" if instance.statut == "APPROUVEE" else "REJETEE"
    a.autorisee_le = timezone.localdate() if a.statut == "AUTORISEE" else None
    a.save(update_fields=["statut", "autorisee_le"])


# ---------------------------------------------------------------- États
def periodes_comptees(exercice, validees=False):
    qs = PeriodePaie.objects.filter(exercice=exercice)
    return qs.filter(statut__in=("VALIDEE", "IMPUTEE")) if validees else qs


def _lignes(exercice, direction=None, mois=None):
    qs = LignePaie.objects.filter(periode__exercice=exercice)
    if direction:
        qs = qs.filter(direction=direction)
    if mois:
        qs = qs.filter(periode__mois=mois)
    return qs


def synthese(exercice, direction=None):
    """Masse salariale de l'exercice : par nature, par direction et par mois."""
    qs = _lignes(exercice, direction)
    natures = {k: D0 for k, _ in RubriquePaie.NATURES}
    for r in qs.values("rubrique__nature").annotate(s=Sum("montant")):
        natures[r["rubrique__nature"]] = r["s"]
    brut = sum((natures[n] for n in RubriquePaie.BRUT), D0)
    masse = brut + natures["CHARGE_PATRONALE"]
    mensuel = []
    for p in periodes_comptees(exercice).order_by("mois"):
        pq = qs.filter(periode=p)
        mensuel.append({"mois": p.mois, "libelle": MOIS[p.mois], "statut": p.statut, "masse": pq.filter(rubrique__nature__in=RubriquePaie.BRUT + ("CHARGE_PATRONALE",)).aggregate(s=Sum("montant"))["s"] or D0,
                        "effectif": pq.filter(rubrique__nature="SALAIRE_BASE").values("agent").distinct().count()})
    credits = {}
    from budget.services import situation_lignes
    from budget.models import LigneBudgetaire

    for s in situation_lignes(exercice, LigneBudgetaire.objects.filter(exercice=exercice, compte__numero__startswith="66")):
        credits[s["direction_nom"]] = credits.get(s["direction_nom"], D0) + s["credit_actuel"]
    par_dir = []
    for r in qs.filter(rubrique__nature__in=RubriquePaie.BRUT + ("CHARGE_PATRONALE",)).values("direction__nom").annotate(s=Sum("montant")).order_by("-s"):
        nom = r["direction__nom"] or "Sans direction"
        credit = credits.get(nom)
        par_dir.append({"direction": nom, "masse": r["s"], "credit": credit, "taux": round(float(r["s"]) * 100 / float(credit), 1) if credit else None})
    return {"natures": natures, "brut": brut, "charges_patronales": natures["CHARGE_PATRONALE"], "masse": masse, "mensuel": mensuel, "par_direction": par_dir,
            "credits_personnel": sum(credits.values(), D0), "mois_importes": len(mensuel)}


def etat_agents(periode):
    """Détail par agent d'une période (données personnelles : accès restreint et journalisé par la vue)."""
    out = {}
    for l in periode.lignes.select_related("agent", "rubrique", "direction"):
        a = out.setdefault(l.agent_id, {"matricule": l.agent.matricule, "nom": l.agent.nom, "direction": l.direction.nom if l.direction else None, "emploi": l.agent.emploi,
                                         **{k: D0 for k, _ in RubriquePaie.NATURES}})
        a[l.rubrique.nature] += l.montant
    for a in out.values():
        a["brut"] = sum((a[n] for n in RubriquePaie.BRUT), D0)
        a["cout_employeur"] = a["brut"] + a["CHARGE_PATRONALE"]
        a["net_estime"] = a["brut"] - a["RETENUE"] - a["RETENUE_AVANCE"]
    return sorted(out.values(), key=lambda r: (r["direction"] or "", r["nom"]))


def effectifs(exercice):
    """Effectifs budgétaires comparés aux effectifs réels (agents actifs) par direction et emploi."""
    reels = {}
    for a in AgentPaie.objects.filter(statut="ACTIF").values("direction", "direction__nom", "emploi").annotate(n=Count("id")):
        reels[(a["direction"], (a["emploi"] or "").strip().lower())] = a["n"]
    rows, vus = [], set()
    for e in EffectifBudgetaire.objects.filter(exercice=exercice).select_related("direction"):
        k = (e.direction_id, e.emploi.strip().lower())
        vus.add(k)
        reel = reels.get(k, 0)
        rows.append({"id": e.pk, "direction": e.direction.nom, "direction_id": e.direction_id, "emploi": e.emploi, "categorie": e.categorie, "budgete": e.effectif, "reel": reel,
                     "ecart": reel - e.effectif, "cout_mensuel_moyen": e.cout_mensuel_moyen, "cout_annuel_budgete": e.cout_mensuel_moyen * 12 * e.effectif})
    from core.models import Direction

    noms = dict(Direction.objects.values_list("pk", "nom"))
    for (d, emploi), n in reels.items():
        if (d, emploi) not in vus:
            rows.append({"id": None, "direction": noms.get(d, "Sans direction"), "direction_id": d, "emploi": emploi or "Non renseigné", "categorie": "", "budgete": 0, "reel": n, "ecart": n,
                         "cout_mensuel_moyen": D0, "cout_annuel_budgete": D0})
    tot_b, tot_r = sum(r["budgete"] for r in rows), sum(r["reel"] for r in rows)
    return {"lignes": sorted(rows, key=lambda r: (r["direction"], r["emploi"])), "budgete": tot_b, "reel": tot_r, "ecart": tot_r - tot_b,
            "cout_annuel_budgete": sum((r["cout_annuel_budgete"] for r in rows), D0)}


def missions(exercice):
    """Frais de mission : dossiers de dépense « mission » (Lot 3) et ordres de mission du module RH."""
    from core.models import MissionRH
    from expenses.models import DossierDepense

    par = {}
    for d in DossierDepense.objects.filter(exercice=exercice, type_depense="MISSION").exclude(statut__in=("BROUILLON", "REJETE", "ANNULE")).select_related("direction"):
        r = par.setdefault(d.direction.nom, {"direction": d.direction.nom, "dossiers": 0, "engage": D0, "paye": D0, "ordres_mission": 0, "frais_alloues": D0})
        r["dossiers"] += 1
        r["engage"] += d.montant_engage or D0
        r["paye"] += d.montant_paye or D0
    for m in MissionRH.objects.filter(date_debut__range=(exercice.date_debut, exercice.date_fin)).exclude(statut__in=("demande", "rejetee")).select_related("agent__profile__direction"):
        prof = getattr(m.agent, "profile", None)
        nom = prof.direction.nom if prof and prof.direction else "Sans direction"
        r = par.setdefault(nom, {"direction": nom, "dossiers": 0, "engage": D0, "paye": D0, "ordres_mission": 0, "frais_alloues": D0})
        r["ordres_mission"] += 1
        r["frais_alloues"] += m.frais_alloues or D0
    lignes = sorted(par.values(), key=lambda r: -r["engage"])
    return {"lignes": lignes, "engage": sum((r["engage"] for r in lignes), D0), "paye": sum((r["paye"] for r in lignes), D0), "frais_alloues": sum((r["frais_alloues"] for r in lignes), D0)}


# ---------------------------------------------------------------- Prévision et simulation
def _base_mensuelle(exercice):
    """Coût employeur mensuel par agent : dernière paie de l'exercice (sinon de l'exercice précédent), à défaut salaire de base x (1 + taux de charges)."""
    p = PeriodePaie.objects.filter(lignes__isnull=False).order_by("-exercice__date_debut", "-mois").distinct().first()
    base = {}
    if p:
        for r in p.lignes.filter(rubrique__nature__in=RubriquePaie.BRUT + ("CHARGE_PATRONALE",)).values("agent", "rubrique__nature").annotate(s=Sum("montant")):
            b = base.setdefault(r["agent"], {"brut": D0, "charges": D0})
            b["charges" if r["rubrique__nature"] == "CHARGE_PATRONALE" else "brut"] += r["s"]
    for a in AgentPaie.objects.filter(statut="ACTIF").exclude(pk__in=base.keys()):
        base[a.pk] = {"brut": a.salaire_base, "charges": D0}
    return base, p


def simuler(exercice, hyp):
    """Projette la masse salariale de l'exercice. Les mois déjà payés (paies validées) sont repris au réel ; les autres sont projetés.
    Hypothèses : augmentation_pct + mois_augmentation, taux_charges_pct (si la paie n'en contient pas), recrutements [{direction, emploi, nombre, cout_mensuel, mois_debut}],
    departs [{matricule, mois}], mesures [{libelle, mois, montant}]."""
    from core.models import Direction

    base, ref = _base_mensuelle(exercice)
    aug = Decimal(str(hyp.get("augmentation_pct") or 0)) / 100
    mois_aug = int(hyp.get("mois_augmentation") or 1)
    taux = Decimal(str(hyp.get("taux_charges_pct") or get_parametre("paie_taux_charges_patronales", 0) or 0)) / 100
    departs = {d["matricule"]: int(d["mois"]) for d in hyp.get("departs") or [] if d.get("matricule") and d.get("mois")}
    agents = {a.pk: a for a in AgentPaie.objects.filter(pk__in=base.keys()).select_related("direction")}
    noms = dict(Direction.objects.values_list("pk", "nom"))
    reel = {p.mois: p for p in periodes_comptees(exercice, validees=True)}
    mensuel, par_dir = [], {}

    def ajouter(direction, mt):
        par_dir[direction] = par_dir.get(direction, D0) + mt

    for m in range(1, 13):
        if m in reel:
            for r in reel[m].lignes.filter(rubrique__nature__in=RubriquePaie.BRUT + ("CHARGE_PATRONALE",)).values("direction__nom").annotate(s=Sum("montant")):
                ajouter(r["direction__nom"] or "Sans direction", r["s"])
            mensuel.append({"mois": m, "libelle": MOIS[m], "nature": "REEL", "montant": masse_periode(reel[m])})
            continue
        total = D0
        for pk, b in base.items():
            a = agents.get(pk)
            if a is None or (a.matricule in departs and m >= departs[a.matricule]):
                continue
            brut = b["brut"] * (1 + aug) if m >= mois_aug else b["brut"]
            charges = (b["charges"] * (1 + aug) if m >= mois_aug else b["charges"]) if b["charges"] else brut * taux
            mt = q2(brut + charges)
            total += mt
            ajouter(a.direction.nom if a.direction else "Sans direction", mt)
        for rec in hyp.get("recrutements") or []:
            if m >= int(rec.get("mois_debut") or 1):
                mt = q2(Decimal(str(rec.get("cout_mensuel") or 0)) * int(rec.get("nombre") or 1))
                total += mt
                ajouter(noms.get(int(rec["direction"])) if rec.get("direction") else "Recrutements", mt)
        for mes in hyp.get("mesures") or []:
            if int(mes.get("mois") or 0) == m:
                mt = Decimal(str(mes.get("montant") or 0))
                total += mt
                ajouter("Mesures générales", mt)
        mensuel.append({"mois": m, "libelle": MOIS[m], "nature": "PROJETE", "montant": total})
    total = sum((x["montant"] for x in mensuel), D0)
    s = synthese(exercice)
    return {"total": total, "mensuel": mensuel, "par_direction": [{"direction": k, "montant": v} for k, v in sorted(par_dir.items(), key=lambda x: -x[1])],
            "credits_personnel": s["credits_personnel"], "ecart_credits": s["credits_personnel"] - total, "reference": ref.code if ref else None, "mois_reels": sorted(reel)}


def jsonable(x):
    if isinstance(x, Decimal):
        return str(x)
    if isinstance(x, dict):
        return {k: jsonable(v) for k, v in x.items()}
    if isinstance(x, list):
        return [jsonable(v) for v in x]
    return x


def enregistrer_simulation(user, exercice, libelle, hyp):
    if not (libelle or "").strip():
        raise ValidationError({"libelle": "Libellé obligatoire."})
    return SimulationMasse.objects.create(exercice=exercice, libelle=libelle, hypotheses=hyp, resultat=jsonable(simuler(exercice, hyp)), cree_par=user)


@transaction.atomic
def retenir_simulation(s, user):
    if not est_admin_daaf(user):
        raise ValidationError({"detail": "La prévision officielle est arrêtée par la DAAF."})
    SimulationMasse.objects.filter(exercice=s.exercice, retenue=True).update(retenue=False)
    s.retenue = True
    s.save(update_fields=["retenue"])
    return s


# ---------------------------------------------------------------- Tableau de bord
def alertes(exercice):
    out = []
    today = timezone.localdate()
    if exercice.date_debut <= today <= exercice.date_fin and today.month > 1:
        attendu = today.month - 1
        if not PeriodePaie.objects.filter(exercice=exercice, mois=attendu).exists():
            out.append({"niveau": "avertissement", "titre": f"Paie de {MOIS[attendu]} non importée", "detail": "Importez le fichier du logiciel de paie.", "lien": "paie"})
    for p in PeriodePaie.objects.filter(exercice=exercice, statut="IMPORTEE"):
        out.append({"niveau": "avertissement", "titre": f"Paie de {MOIS[p.mois]} à valider", "detail": f"Masse {fmt(masse_periode(p))}", "lien": "paie"})
    for p in PeriodePaie.objects.filter(exercice=exercice, statut="VALIDEE"):
        out.append({"niveau": "avertissement", "titre": f"Paie de {MOIS[p.mois]} à imputer au budget", "detail": "", "lien": "paie"})
    for p in PeriodePaie.objects.filter(exercice=exercice, statut="IMPUTEE"):
        for d in p.imputation.get("depassements", []):
            out.append({"niveau": "critique", "titre": f"Crédits de personnel dépassés : {d['direction']}", "detail": f"Paie de {MOIS[p.mois]} : dépassement de {fmt(d['depassement'])} sur la ligne {d['ligne']}", "lien": "masse"})
        for d in p.imputation.get("non_imputes", []):
            out.append({"niveau": "critique", "titre": f"Paie non imputée : {d['direction']}", "detail": f"{fmt(d['montant'])} en {MOIS[p.mois]} - aucune ligne budgétaire de personnel (compte 66) pour cette direction", "lien": "paie"})
    prev = SimulationMasse.objects.filter(exercice=exercice, retenue=True).first()
    if prev:
        ecart = Decimal(prev.resultat.get("ecart_credits", "0"))
        if ecart < 0:
            out.append({"niveau": "critique", "titre": "La prévision de masse salariale dépasse les crédits", "detail": f"Dépassement prévu : {fmt(-ecart)} ({prev.libelle})", "lien": "previsions"})
    eff = effectifs(exercice)
    for l in eff["lignes"]:
        if l["budgete"] and l["ecart"] > 0:
            out.append({"niveau": "avertissement", "titre": f"Effectif dépassé : {l['emploi']} ({l['direction']})", "detail": f"{l['reel']} agents pour {l['budgete']} postes budgétés", "lien": "effectifs"})
    ordre = {"critique": 0, "avertissement": 1}
    return sorted(out, key=lambda a: ordre[a["niveau"]])


def dashboard(exercice):
    s = synthese(exercice)
    eff = effectifs(exercice)
    sit = situation_avances()
    en_cours = AvancePersonnel.objects.filter(statut="AUTORISEE")
    prev = SimulationMasse.objects.filter(exercice=exercice, retenue=True).first()
    return {
        **{k: s[k] for k in ("natures", "brut", "charges_patronales", "masse", "mensuel", "par_direction", "credits_personnel", "mois_importes")},
        "effectifs": {"budgete": eff["budgete"], "reel": eff["reel"], "ecart": eff["ecart"]},
        "avances": {"nombre": en_cours.count(), "reste": sum((sit.get(a.pk, {}).get("reste", a.montant) for a in en_cours), D0), "en_validation": AvancePersonnel.objects.filter(statut="DEMANDEE").count()},
        "missions": {k: v for k, v in missions(exercice).items() if k != "lignes"},
        "prevision": {"libelle": prev.libelle, "total": prev.resultat.get("total"), "ecart_credits": prev.resultat.get("ecart_credits")} if prev else None,
        "alertes": alertes(exercice),
    }


# ---------------------------------------------------------------- Mise en place
RUBRIQUES_DEFAUT = [
    ("SB", "Salaire de base", "SALAIRE_BASE", "661"), ("IND_LOG", "Indemnité de logement", "INDEMNITE", "661"), ("IND_TRANSP", "Indemnité de transport", "INDEMNITE", "661"),
    ("IND_FONC", "Indemnité de fonction", "INDEMNITE", "661"), ("PRIME_REND", "Prime de rendement", "PRIME", "661"), ("PRIME_ANC", "Prime d'ancienneté", "PRIME", "661"),
    ("HS", "Heures supplémentaires", "HEURES_SUP", "661"), ("CH_PAT", "Charges sociales patronales", "CHARGE_PATRONALE", "66"),
    ("RET_SAL", "Retenues salariales (cotisations, impôts)", "RETENUE", "42"), ("RET_AVANCE", "Remboursement d'avance sur salaire", "RETENUE_AVANCE", "42"),
]


def seed_rubriques():
    from comptabilite_ecritures.models import CompteComptable

    n = 0
    for code, lib, nature, compte in RUBRIQUES_DEFAUT:
        _, cree = RubriquePaie.objects.get_or_create(code=code, defaults={"libelle": lib, "nature": nature, "compte": CompteComptable.objects.filter(numero=compte).first()})
        n += cree
    return n
