"""Règles métier du Lot 11. Les règles d'éligibilité, de répartition et de calcul des coûts sont des hypothèses à valider avec la DAAF et l'Agent comptable."""
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import (
    AffectationAnalytique, CentreCout, CleRepartition, ComposantCout, Convention, CoutStandard, LigneBudgetProjet, ProjetFinance, TrancheFinancement,
)

D0 = Decimal("0")
CENT = Decimal("0.01")
CENT_POUR = Decimal("100")
DEPENSES_REALISEES = ("LIQUIDE", "EN_ORDONNANCEMENT", "ORDONNANCE", "TRANSMIS_AC", "PRIS_EN_CHARGE", "PAYE")
DEPENSES_ENGAGEES = ("ENGAGE", "COMMANDE", "SERVICE_FAIT") + DEPENSES_REALISEES
TITRES_RETENUS = ("EMIS", "TRANSMIS_AC", "PRIS_EN_CHARGE", "ENCAISSE_PARTIEL", "ENCAISSE")


def q2(x):
    return Decimal(x).quantize(CENT, rounding=ROUND_HALF_UP)


def fmt(x):
    return f"{Decimal(x):,.0f}".replace(",", " ") + " FCFA"


# ---------------------------------------------------------------- Centres de coûts
SUPPORT = ("DAAF", "DAAF_SF", "AC", "DG")


def seed_centres():
    """Un centre par direction (centre par défaut). DAAF, Service financier, Agence comptable et Direction générale sont des centres de support."""
    from core.direction_access import DIRECTION_CODE_MAP
    from core.models import Direction

    noms_support = {nom for nom, code in DIRECTION_CODE_MAP.items() if code in SUPPORT or code.startswith("DG_")}
    n = 0
    for d in Direction.objects.all():
        if CentreCout.objects.filter(direction=d, centre_defaut=True).exists():
            continue
        support = d.nom in noms_support or d.type_direction == "direction_generale"
        code = f"CC-{d.pk:03d}"
        if CentreCout.objects.filter(code=code).exists():
            continue
        CentreCout.objects.create(code=code, libelle=d.nom[:150], type_centre="SUPPORT" if support else "DIRECTION", principal=not support, direction=d, centre_defaut=True)
        n += 1
    return n


def centre_defaut(direction_id, cache=None):
    cache = cache if cache is not None else {}
    if direction_id not in cache:
        cache[direction_id] = CentreCout.objects.filter(direction_id=direction_id, centre_defaut=True, actif=True).first()
    return cache[direction_id]


@transaction.atomic
def definir_cles(centre, cles):
    """`cles` : [{centre_cible, pourcentage, base}] ; total 100 %."""
    if centre.principal:
        raise ValidationError({"detail": "Seul un centre de support est réparti sur d'autres centres."})
    total = sum((Decimal(str(c["pourcentage"])) for c in cles), D0)
    if cles and total != CENT_POUR:
        raise ValidationError({"detail": f"Les clés doivent totaliser 100 % (actuellement {total} %)."})
    for c in cles:
        if c["centre_cible"].pk == centre.pk:
            raise ValidationError({"detail": "Un centre ne peut pas se répartir sur lui-même."})
    centre.cles.all().delete()
    for c in cles:
        CleRepartition.objects.create(centre_source=centre, centre_cible=c["centre_cible"], pourcentage=c["pourcentage"], base=c.get("base", ""))
    return centre


# ---------------------------------------------------------------- Projets financés
@transaction.atomic
def creer_projet(user, **c):
    for k in ("intitule", "direction", "date_debut", "date_fin"):
        if not c.get(k):
            raise ValidationError({k: "Obligatoire."})
    if c["date_fin"] < c["date_debut"]:
        raise ValidationError({"date_fin": "La date de fin précède la date de début."})
    p = ProjetFinance.objects.create(cree_par=user, **c)
    p.code = f"PRJ-{p.date_debut.year}-{p.pk:04d}"
    p.centre = CentreCout.objects.create(code=p.code, libelle=p.intitule[:150], type_centre="PROJET", principal=True, direction=p.direction)
    p.save(update_fields=["code", "centre"])
    return p


def verifier_tranches(convention, montant_prevu, exclure=None):
    autres = convention.tranches.exclude(statut="ANNULEE").exclude(pk=getattr(exclure, "pk", None)).aggregate(s=Sum("montant_prevu"))["s"] or D0
    if autres + Decimal(str(montant_prevu)) > convention.montant:
        raise ValidationError({"montant_prevu": f"Les tranches ({fmt(autres + Decimal(str(montant_prevu)))}) dépasseraient le montant de la convention ({fmt(convention.montant)})."})


def recevoir_tranche(t, montant, jour=None, reference=""):
    if t.statut in ("RECUE", "ANNULEE"):
        raise ValidationError({"detail": "Cette tranche est déjà reçue ou annulée."})
    montant = Decimal(str(montant))
    if montant <= 0:
        raise ValidationError({"montant_recu": "Montant invalide."})
    t.statut, t.montant_recu, t.date_reception, t.reference_reception = "RECUE", montant, jour or timezone.localdate(), reference
    t.save()
    return t


def appeler_tranche(t, jour=None):
    if t.statut != "PREVUE":
        raise ValidationError({"detail": "Seule une tranche prévue peut être appelée."})
    t.statut, t.date_appel = "APPELEE", jour or timezone.localdate()
    t.save(update_fields=["statut", "date_appel"])
    return t


def montants_dossier(d):
    """Engagé, réalisé (liquidé) et payé d'un dossier de dépense."""
    return d.montant_engage or D0, d.montant_liquide or D0, d.montant_paye or D0


def date_depense(d):
    return d.engage_le or d.created_at.date()


@transaction.atomic
def affecter_depense(user, dossier, repartitions):
    """Remplace les affectations analytiques d'un dossier. `repartitions` : [{centre, projet?, ligne_projet?, pourcentage, eligible?, motif_ineligibilite?}], total 100 %."""
    if dossier.statut in ("BROUILLON", "ANNULE", "REJETE"):
        raise ValidationError({"detail": "Seul un dossier validé ou en cours d'exécution peut être affecté."})
    if not repartitions:
        raise ValidationError({"detail": "Indiquez au moins une affectation."})
    total = sum((Decimal(str(r["pourcentage"])) for r in repartitions), D0)
    if total != CENT_POUR:
        raise ValidationError({"detail": f"Les affectations doivent totaliser 100 % (actuellement {total} %)."})
    dossier.affectations_analytiques.all().delete()
    out = []
    for r in repartitions:
        projet, ligne = r.get("projet"), r.get("ligne_projet")
        eligible, motif = bool(r.get("eligible", True)), (r.get("motif_ineligibilite") or "").strip()
        if projet is not None:
            if projet.statut not in ("PREPARATION", "EN_COURS"):
                raise ValidationError({"detail": f"Le projet {projet.code} n'est pas en cours."})
            if ligne is not None and ligne.projet_id != projet.pk:
                raise ValidationError({"detail": "La ligne budgétaire n'appartient pas au projet."})
            jour = date_depense(dossier)
            if eligible and not (projet.date_debut <= jour <= projet.date_fin):
                eligible, motif = False, f"Hors période du projet ({projet.date_debut:%d/%m/%Y} - {projet.date_fin:%d/%m/%Y})"
            centre = r.get("centre") or projet.centre
        else:
            centre = r.get("centre")
            if ligne is not None:
                raise ValidationError({"detail": "Une ligne de budget de projet suppose un projet."})
        if centre is None:
            raise ValidationError({"detail": "Centre de coûts obligatoire."})
        if not eligible and not motif:
            raise ValidationError({"detail": "Motivez l'inéligibilité de la dépense."})
        out.append(AffectationAnalytique.objects.create(dossier=dossier, centre=centre, projet=projet, ligne_projet=ligne, pourcentage=r["pourcentage"], eligible=eligible,
                                                         motif_ineligibilite=motif if not eligible else "", cree_par=user))
    return out


def depenses_projet(projet):
    """Dépenses imputées au projet, au prorata des affectations."""
    rows = []
    for a in projet.affectations.select_related("dossier", "dossier__fournisseur", "ligne_projet").prefetch_related("dossier__pieces"):
        d = a.dossier
        if d.statut in ("BROUILLON", "ANNULE", "REJETE"):
            continue
        k = a.pourcentage / CENT_POUR
        engage, liquide, paye = (q2(x * k) for x in montants_dossier(d))
        rows.append({"affectation": a.pk, "dossier": d.pk, "numero": d.numero, "objet": d.objet, "statut": d.get_statut_display(), "date": date_depense(d),
                     "fournisseur": d.fournisseur.raison_sociale if d.fournisseur else None, "ligne": a.ligne_projet_id, "ligne_libelle": a.ligne_projet.libelle if a.ligne_projet else None,
                     "categorie": a.ligne_projet.categorie if a.ligne_projet else None, "pourcentage": a.pourcentage, "engage": engage, "liquide": liquide, "paye": paye,
                     "eligible": a.eligible, "motif_ineligibilite": a.motif_ineligibilite, "justifiee": any(p.type_piece == "FACTURE" for p in d.pieces.all())})
    return rows


def rapport_projet(projet):
    today = timezone.localdate()
    deps = depenses_projet(projet)
    conventions = []
    for c in projet.conventions.select_related("partenaire").prefetch_related("tranches"):
        tr = [t for t in c.tranches.all() if t.statut != "ANNULEE"]
        conventions.append({"id": c.pk, "reference": c.reference, "partenaire": c.partenaire.nom, "montant": c.montant, "statut": c.get_statut_display(), "date_fin": c.date_fin,
                            "taux_frais_gestion": c.taux_frais_gestion, "tranches_prevues": sum((t.montant_prevu for t in tr), D0),
                            "recu": sum((t.montant_recu or D0 for t in tr if t.statut == "RECUE"), D0), "nb_tranches": len(tr)})
    financement = sum((c["montant"] for c in conventions), D0)
    recu = sum((c["recu"] for c in conventions), D0)
    lignes = []
    for l in projet.lignes_budget.all():
        ds = [d for d in deps if d["ligne"] == l.pk]
        eng, liq, pay = (sum((d[k] for d in ds), D0) for k in ("engage", "liquide", "paye"))
        lignes.append({"id": l.pk, "categorie": l.categorie, "categorie_libelle": l.get_categorie_display(), "libelle": l.libelle, "prevu": l.montant_prevu, "engage": eng, "liquide": liq, "paye": pay,
                       "disponible": l.montant_prevu - eng, "taux": round(float(eng) * 100 / float(l.montant_prevu), 1) if l.montant_prevu else None})
    sans_ligne = [d for d in deps if d["ligne"] is None]
    tot = {k: sum((d[k] for d in deps), D0) for k in ("engage", "liquide", "paye")}
    budget = sum((l["prevu"] for l in lignes), D0)
    eligibles = sum((d["liquide"] for d in deps if d["eligible"]), D0)
    alertes = []
    for l in lignes:
        if l["engage"] > l["prevu"]:
            alertes.append({"niveau": "critique", "titre": f"Ligne dépassée : {l['libelle']}", "detail": f"Engagé {fmt(l['engage'])} pour {fmt(l['prevu'])} prévus"})
    for c in projet.conventions.all():
        for t in c.tranches.filter(statut__in=("PREVUE", "APPELEE"), date_prevue__lt=today):
            alertes.append({"niveau": "avertissement", "titre": f"Tranche {t.numero} de {c.reference} en retard", "detail": f"{fmt(t.montant_prevu)} attendus le {t.date_prevue:%d/%m/%Y}"})
        if c.date_fin and today <= c.date_fin <= today + timedelta(days=60) and c.statut in ("SIGNEE", "EN_COURS"):
            alertes.append({"niveau": "avertissement", "titre": f"Convention {c.reference} bientôt échue", "detail": f"Fin le {c.date_fin:%d/%m/%Y}"})
    non_justifiees = [d for d in deps if d["liquide"] > 0 and not d["justifiee"]]
    if non_justifiees:
        alertes.append({"niveau": "avertissement", "titre": f"{len(non_justifiees)} dépense(s) liquidée(s) sans facture jointe", "detail": "Justificatifs à fournir au partenaire."})
    if sans_ligne:
        alertes.append({"niveau": "avertissement", "titre": f"{len(sans_ligne)} dépense(s) sans ligne du budget du projet", "detail": "Rattachez-les à une ligne pour le rapport financier."})
    if tot["paye"] > recu and recu > 0:
        alertes.append({"niveau": "avertissement", "titre": "Préfinancement par le LANEMA", "detail": f"Payé {fmt(tot['paye'])} pour {fmt(recu)} reçus du partenaire"})
    return {
        "financement": financement, "recu": recu, "a_recevoir": financement - recu, "budget": budget, **tot, "eligibles": eligibles, "non_eligibles": tot["liquide"] - eligibles,
        "tresorerie": recu - tot["paye"], "taux_execution": round(float(tot["engage"]) * 100 / float(budget), 1) if budget else None,
        "conventions": conventions, "lignes": lignes, "depenses": deps, "sans_ligne": len(sans_ligne), "non_justifiees": len(non_justifiees), "alertes": alertes,
    }


# ---------------------------------------------------------------- Comptabilité analytique
def charges_par_centre(exercice):
    """Charges directes de l'exercice par centre et par nature. Pour éviter les doubles comptes, les achats entrés en stock sont comptés à la consommation
    et les achats immobilisés au travers de leurs amortissements."""
    from assets.models import LigneAmortissement
    from expenses.models import DossierDepense
    from inventory.models import MouvementStock
    from payroll.models import LignePaie, RubriquePaie

    cache, res = {}, {}

    def add(centre, nature, montant):
        cle = centre.pk if centre else None
        r = res.setdefault(cle, {"centre": centre, "DEPENSES": D0, "PERSONNEL": D0, "AMORTISSEMENTS": D0, "CONSOMMATIONS": D0})
        r[nature] += montant

    dossiers = (DossierDepense.objects.filter(exercice=exercice, statut__in=DEPENSES_REALISEES).exclude(bons_entree__isnull=False).exclude(immobilisations__isnull=False)
                .distinct().prefetch_related("affectations_analytiques__centre"))
    for d in dossiers:
        montant = d.montant_liquide or D0
        affs = list(d.affectations_analytiques.all())
        if affs:
            for a in affs:
                add(a.centre, "DEPENSES", q2(montant * a.pourcentage / CENT_POUR))
        else:
            add(centre_defaut(d.direction_id, cache), "DEPENSES", montant)
    for r in (LignePaie.objects.filter(periode__exercice=exercice, periode__statut__in=("VALIDEE", "IMPUTEE"), rubrique__nature__in=RubriquePaie.BRUT + ("CHARGE_PATRONALE",))
              .values("direction").annotate(s=Sum("montant"))):
        add(centre_defaut(r["direction"], cache), "PERSONNEL", r["s"])
    for r in LigneAmortissement.objects.filter(exercice=exercice).values("immobilisation__direction").annotate(s=Sum("dotation")):
        add(centre_defaut(r["immobilisation__direction"], cache), "AMORTISSEMENTS", r["s"])
    for r in (MouvementStock.objects.filter(type_mouvement="SORTIE", date_mouvement__range=(exercice.date_debut, exercice.date_fin)).values("direction").annotate(s=Sum("valeur"))):
        add(centre_defaut(r["direction"], cache), "CONSOMMATIONS", r["s"])
    for r in res.values():
        r["total"] = r["DEPENSES"] + r["PERSONNEL"] + r["AMORTISSEMENTS"] + r["CONSOMMATIONS"]
    return res


def recettes_par_centre(exercice):
    """Recettes (titres émis, hors TVA) par centre : centre de la fiche de coût de la prestation, sinon centre par défaut de la direction."""
    from revenue.models import TitreRecette

    cache, res = {}, {}
    centres_prest = {c.prestation_id: c.centre for c in CoutStandard.objects.filter(exercice=exercice, centre__isnull=False).select_related("centre")}
    for t in TitreRecette.objects.filter(exercice=exercice, statut__in=TITRES_RETENUS):
        c = centres_prest.get(t.prestation_id) or centre_defaut(t.direction_id, cache)
        cle = c.pk if c else None
        res[cle] = res.get(cle, D0) + (t.montant_ht or D0)
    return res


def resultat_analytique(exercice):
    """Coût complet par centre : charges directes, répartition des centres de support (ordre des codes, en cascade), recettes, contribution et résultat."""
    charges = charges_par_centre(exercice)
    recettes = recettes_par_centre(exercice)
    centres = {c.pk: c for c in CentreCout.objects.filter(actif=True)}
    recu = {pk: D0 for pk in centres}
    reparti = {pk: D0 for pk in centres}
    a_repartir = {pk: (charges.get(pk, {}).get("total", D0)) for pk in centres}
    for pk in sorted((pk for pk, c in centres.items() if not c.principal), key=lambda x: centres[x].code):
        montant = a_repartir[pk] + recu[pk]
        cles = list(CleRepartition.objects.filter(centre_source_id=pk))
        if not cles or montant == 0:
            continue
        deja = D0
        for i, k in enumerate(cles):
            part = (montant - deja) if i == len(cles) - 1 else q2(montant * k.pourcentage / CENT_POUR)
            deja += part
            if k.centre_cible_id in recu:
                recu[k.centre_cible_id] += part
        reparti[pk] = montant
    rows = []
    for pk, c in sorted(centres.items(), key=lambda x: (not x[1].principal, x[1].code)):
        ch = charges.get(pk, {"DEPENSES": D0, "PERSONNEL": D0, "AMORTISSEMENTS": D0, "CONSOMMATIONS": D0, "total": D0})
        rec = recettes.get(pk, D0)
        directes = ch["total"]
        complet = directes + recu[pk] - reparti[pk]
        if not (directes or rec or recu[pk]):
            continue
        rows.append({"id": pk, "code": c.code, "libelle": c.libelle, "type": c.get_type_centre_display(), "principal": c.principal, "recettes": rec,
                     "depenses": ch["DEPENSES"], "personnel": ch["PERSONNEL"], "amortissements": ch["AMORTISSEMENTS"], "consommations": ch["CONSOMMATIONS"],
                     "charges_directes": directes, "charges_recues": recu[pk], "charges_reparties": reparti[pk], "cout_complet": complet,
                     "contribution": rec - directes if c.principal else None, "resultat": rec - complet if c.principal else None,
                     "taux_couverture": round(float(rec) * 100 / float(complet), 1) if c.principal and complet else None,
                     "non_reparti": (directes + recu[pk]) if not c.principal and not reparti[pk] else D0})
    non_affecte = charges.get(None, {}).get("total", D0)
    tot = lambda k: sum((r[k] or D0 for r in rows if r["principal"]), D0)  # noqa: E731
    return {"centres": rows, "non_affecte": non_affecte, "recettes_non_affectees": recettes.get(None, D0), "total_recettes": tot("recettes"), "total_cout_complet": tot("cout_complet"),
            "resultat": tot("recettes") - tot("cout_complet"), "support_non_reparti": sum((r["non_reparti"] for r in rows), D0)}


def comparaison_laboratoires(exercice):
    return [r for r in resultat_analytique(exercice)["centres"] if r["principal"] and CentreCout.objects.filter(pk=r["id"], type_centre="LABORATOIRE").exists()]


# ---------------------------------------------------------------- Coûts des prestations
def cmup_article(article):
    from inventory.models import NiveauStock

    a = NiveauStock.objects.filter(article=article).aggregate(q=Sum("quantite"), v=Sum("valeur"))
    return (a["v"] / a["q"]) if a["q"] else article.prix_reference


def dotation_annuelle(imm, annee):
    from assets.services import plan_amortissement

    for l in plan_amortissement(imm):
        if l["annee"] == annee:
            return l["dotation"]
    return D0


def detail_cout(cs):
    lignes = []
    for c in cs.composants.select_related("article", "immobilisation", "immobilisation__categorie"):
        if c.article_id:
            unitaire, source = cmup_article(c.article), "Coût moyen du stock"
        elif c.immobilisation_id and c.utilisations_annuelles:
            unitaire, source = dotation_annuelle(c.immobilisation, cs.exercice.date_debut.year) / c.utilisations_annuelles, "Amortissement / utilisations"
        else:
            unitaire, source = c.cout_unitaire, "Saisi"
        lignes.append({"id": c.pk, "type": c.type_composant, "type_libelle": c.get_type_composant_display(), "libelle": c.libelle, "quantite": c.quantite, "cout_unitaire": q2(unitaire),
                       "montant": q2(c.quantite * unitaire), "source": source, "article": c.article_id, "immobilisation": c.immobilisation_id, "utilisations_annuelles": c.utilisations_annuelles})
    directs = sum((l["montant"] for l in lignes), D0)
    fg = q2(directs * cs.taux_frais_generaux / CENT_POUR)
    return lignes, directs, fg, directs + fg


def tarif_en_vigueur(prestation, jour=None):
    t = prestation.tarifs.filter(date_effet__lte=jour or timezone.localdate()).order_by("-date_effet").first()
    return t.montant_ht if t else None


def analyse_prestation(cs):
    from revenue.models import LigneDevis, TitreRecette

    lignes, directs, fg, cout = detail_cout(cs)
    prix = tarif_en_vigueur(cs.prestation)
    ex = cs.exercice
    volume = (LigneDevis.objects.filter(prestation=cs.prestation, devis__exercice=ex, devis__statut__in=("ACCEPTE", "FACTURE")).aggregate(s=Sum("quantite"))["s"] or D0)
    recettes = TitreRecette.objects.filter(prestation=cs.prestation, exercice=ex, statut__in=TITRES_RETENUS).aggregate(s=Sum("montant_ht"))["s"] or D0
    marge_u = (prix - cout) if prix is not None else None
    return {"id": cs.pk, "prestation": cs.prestation_id, "prestation_code": cs.prestation.code, "prestation_libelle": cs.prestation.libelle, "centre": cs.centre_id,
            "centre_libelle": cs.centre.libelle if cs.centre else None, "composants": lignes, "couts_directs": directs, "taux_frais_generaux": cs.taux_frais_generaux,
            "frais_generaux": fg, "cout_unitaire": cout, "tarif": prix, "marge_unitaire": marge_u,
            "taux_marge": round(float(marge_u) * 100 / float(prix), 1) if prix else None, "volume": volume, "recettes": recettes,
            "cout_total_estime": q2(cout * volume), "contribution_estimee": recettes - q2(cout * volume) if volume else None, "commentaire": cs.commentaire}


def tableau_bord(exercice):
    from expenses.models import DossierDepense

    projets = ProjetFinance.objects.exclude(statut="CLOTURE")
    rapports = [(p, rapport_projet(p)) for p in projets]
    res = resultat_analytique(exercice)
    realisees = DossierDepense.objects.filter(exercice=exercice, statut__in=DEPENSES_REALISEES)
    affectees = realisees.filter(affectations_analytiques__isnull=False).distinct().count()
    return {
        "projets": {"en_cours": projets.filter(statut="EN_COURS").count(), "total": ProjetFinance.objects.count(), "financement": sum((r["financement"] for _, r in rapports), D0),
                    "recu": sum((r["recu"] for _, r in rapports), D0), "paye": sum((r["paye"] for _, r in rapports), D0), "alertes": sum(len(r["alertes"]) for _, r in rapports)},
        "analytique": {k: res[k] for k in ("total_recettes", "total_cout_complet", "resultat", "non_affecte", "support_non_reparti")},
        "centres": [r for r in res["centres"] if r["principal"]][:8],
        "depenses": {"realisees": realisees.count(), "affectees": affectees},
        "couts_standard": CoutStandard.objects.filter(exercice=exercice).count(),
        "alertes": [{**a, "titre": f"{p.code} : {a['titre']}", "lien": "projets"} for p, r in rapports for a in r["alertes"]][:20],
    }
