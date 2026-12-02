"""DFIR - Lot 10 : suivi financier des activités.

Aucune saisie en double : les devis, titres de recettes, encaissements, avoirs et dossiers de dépense sont ceux du système financier
(modules Recettes et Dépenses). La DFIR rattache ces documents à ses activités et lit leurs montants. Les vacations (Lot 3) et les frais de
mission (Lot 6) sont repris automatiquement. Les anciennes factures DFIR restent comptées pour ne pas perdre l'historique.
"""
from collections import defaultdict
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from dfir_socle import services as socle
from workflow import engine
from workflow.models import CircuitValidation

from .models import FactureDFIR, LienFinancierDFIR, PropositionTarif

D0 = Decimal("0")
CENT = Decimal("100")
DEVIS_PREVUS = ("VALIDE", "ENVOYE", "ACCEPTE", "FACTURE")  # recette prévue : devis validé par la DAAF (et non refusé ni annulé)
TITRES_ACTIFS = ("EMIS", "TRANSMIS_AC", "REJETE_AC", "PRIS_EN_CHARGE", "ENCAISSE_PARTIEL", "ENCAISSE")
DOSSIERS_EXCLUS = ("BROUILLON", "REJETE", "REJETE_AC", "ANNULE")
NIVEAU_DOSSIER = {"PAYE": "Payé", "PRIS_EN_CHARGE": "Liquidé", "TRANSMIS_AC": "Liquidé", "ORDONNANCE": "Liquidé", "EN_ORDONNANCEMENT": "Liquidé",
                  "LIQUIDE": "Liquidé", "SERVICE_FAIT": "Engagé", "COMMANDE": "Engagé", "ENGAGE": "Engagé"}
CATEGORIES = [("VACATIONS", "Vacations des intervenants"), ("DEPLACEMENTS", "Déplacements et missions"), ("LOGISTIQUE", "Logistique et fonctionnement"),
              ("MATERIEL", "Matériel et consommables"), ("PRESTATIONS", "Prestations sous-traitées")]
CATEGORIE_DEPENSE = {"MISSION": "DEPLACEMENTS", "ACHAT": "MATERIEL", "PRESTATION": "PRESTATIONS", "FONCTIONNEMENT": "LOGISTIQUE"}

# Activités auxquelles un document financier peut être rattaché : code -> (champ du lien, libellé)
ACTIVITES = {
    "session": ("session", "Session de formation"), "demande_formation": ("demande_formation", "Demande de formation"),
    "mission": ("mission", "Mission d'assistance"), "demande_assistance": ("demande_assistance", "Demande d'assistance"),
    "projet_recherche": ("projet_recherche", "Projet de recherche / étude"), "projet_innovation": ("projet_innovation", "Projet d'innovation"),
}


def q(v):
    return Decimal(v or 0).quantize(Decimal("1"))


def _modele(code):
    from dfir_assistance.models import DemandeAssistance, MissionAssistance
    from dfir_formations.models import DemandeFormation, SessionFormation
    from dfir_innovation.models import ProjetInnovation
    from dfir_recherche.models import ProjetRecherche

    return {"session": SessionFormation, "demande_formation": DemandeFormation, "mission": MissionAssistance, "demande_assistance": DemandeAssistance,
            "projet_recherche": ProjetRecherche, "projet_innovation": ProjetInnovation}[code]


def activite(code, pk):
    if code not in ACTIVITES:
        raise ValidationError({"activite": "Type d'activité inconnu."})
    obj = _modele(code).objects.filter(pk=pk).first()
    if obj is None:
        raise ValidationError({"activite": "Activité introuvable."})
    return obj


def libelle_activite(code, o):
    if code == "session":
        return f"{o.formation.titre} ({o.code or format(o.date_debut, '%d/%m/%Y')})"
    if code == "demande_formation":
        return f"{o.numero or 'Demande'} · {o.intitule}"
    if code == "mission":
        return f"{o.reference} · {o.objet or o.entreprise.nom}"
    if code == "demande_assistance":
        return f"{o.numero or 'Demande'} · {o.objet}"
    return f"{o.reference} · {o.titre}"


def entreprise_de(code, o):
    if code in ("demande_formation", "mission", "demande_assistance", "projet_recherche", "projet_innovation"):
        return getattr(o, "entreprise", None)
    if code == "session":
        return o.entreprise or (o.demande.entreprise if o.demande_id else None)
    return None


# ---------------------------------------------------------------- Montants lus dans le système financier
def montant_dossier(d):
    """Montant retenu pour un dossier de dépense : liquidé, sinon engagé, sinon estimé ; et le niveau d'avancement correspondant."""
    if d.montant_liquide:
        return d.montant_liquide, NIVEAU_DOSSIER.get(d.statut, "Liquidé")
    if d.montant_engage:
        return d.montant_engage, "Engagé"
    return d.montant_estime or D0, "Estimé"


def _liens(code, o):
    """Liens explicites de l'activité ; une session reprend aussi ceux de la demande d'origine, une mission ceux de sa demande."""
    from django.db.models import Q

    champ = ACTIVITES[code][0]
    filtre = Q(**{champ: o})
    if code == "session" and o.demande_id:
        filtre |= Q(demande_formation_id=o.demande_id)
    if code == "mission" and o.demande_id:
        filtre |= Q(demande_assistance_id=o.demande_id)
    return list(LienFinancierDFIR.objects.filter(filtre).select_related("devis__titre", "titre", "dossier"))


def recettes(liens, factures_anciennes=()):
    """Prévu (devis validés), facturé (titres émis, avoirs déduits), encaissé et reste à recouvrer, en TTC ; produits HT pour la rentabilité."""
    r = {"prevu": D0, "facture": D0, "encaisse": D0, "reste": D0, "produits_ht": D0, "devis": [], "titres": []}
    vus_devis, vus_titres = set(), set()
    titres = []
    for l in liens:
        part = l.part_pct / CENT
        d = l.devis
        if d and d.pk not in vus_devis:
            vus_devis.add(d.pk)
            r["devis"].append({"id": d.pk, "numero": d.numero, "objet": d.objet, "statut": d.statut, "statut_libelle": d.get_statut_display(),
                               "montant_ttc": q(d.montant_ttc * part), "lien": l.pk})
            if d.statut in DEVIS_PREVUS:
                r["prevu"] += d.montant_ttc * part
            t = getattr(d, "titre", None)
            if t is not None:
                titres.append((t, part, l.pk))
        if l.titre_id:
            titres.append((l.titre, part, l.pk))
    for t, part, lien in titres:
        if t.pk in vus_titres:
            continue
        vus_titres.add(t.pk)
        r["titres"].append({"id": t.pk, "numero": t.numero, "libelle": t.libelle, "statut": t.statut, "statut_libelle": t.get_statut_display(),
                            "montant_net": q(t.montant_net * part), "encaisse": q(t.montant_encaisse * part), "reste": q(t.reste_a_encaisser * part),
                            "echeance": t.date_echeance, "lien": lien})
        if t.statut in TITRES_ACTIFS:
            ratio = (t.montant_net / t.montant_ttc) if t.montant_ttc else Decimal(1)
            r["facture"] += t.montant_net * part
            r["encaisse"] += t.montant_encaisse * part
            r["produits_ht"] += t.montant_ht * ratio * part
    for f in factures_anciennes:  # historique (ancien module de factures DFIR)
        r["titres"].append({"id": None, "numero": f.reference, "libelle": "Ancienne facture DFIR", "statut": f.statut, "statut_libelle": f.get_statut_display(),
                            "montant_net": q(f.montant_ttc), "encaisse": q(f.montant_ttc if f.statut == "PAYEE" else 0),
                            "reste": q(0 if f.statut == "PAYEE" else f.montant_ttc), "echeance": None, "lien": None, "ancienne": True})
        r["facture"] += f.montant_ttc
        r["produits_ht"] += f.montant_ht
        if f.statut == "PAYEE":
            r["encaisse"] += f.montant_ttc
    if r["prevu"] < r["facture"]:  # un titre émis sans devis reste une recette prévue
        r["prevu"] = r["facture"]
    r["reste"] = max(r["facture"] - r["encaisse"], D0)
    for k in ("prevu", "facture", "encaisse", "reste", "produits_ht"):
        r[k] = q(r[k])
    return r


def _lignes_vacation(code, o):
    from dfir_formateurs.models import LigneVacation

    filtre = {"session": {"session": o}, "mission": {"affectation__mission": o}, "projet_recherche": {"affectation__projet": o},
              "projet_innovation": {"affectation__projet_innovation": o}}.get(code)
    if not filtre:
        return []
    return list(LigneVacation.objects.filter(**filtre).exclude(vacation__statut="ANNULEE").select_related("vacation__intervenant", "vacation__dossier_depense"))


def couts(code, o, liens):
    """Coûts directs de l'activité par catégorie, calculés à partir des pièces existantes."""
    par_cat = {c: D0 for c, _ in CATEGORIES}
    pieces = []
    for lv in _lignes_vacation(code, o):
        m = lv.heures * lv.tarif_horaire
        v = lv.vacation
        par_cat["VACATIONS"] += m
        pieces.append({"categorie": "VACATIONS", "libelle": f"{v.numero} · {v.intervenant.nom_complet} ({lv.heures} h)", "montant": q(m),
                       "niveau": "Transmise" if v.statut == "TRANSMISE" else "Préparée", "dossier": v.dossier_depense.numero if v.dossier_depense_id else None})
    dossiers = []
    if code == "mission" and o.dossier_frais_id and o.dossier_frais.statut not in DOSSIERS_EXCLUS:
        dossiers.append((o.dossier_frais, Decimal(1), "DEPLACEMENTS", None))
    for l in liens:
        if l.dossier_id and l.dossier.statut not in DOSSIERS_EXCLUS:
            dossiers.append((l.dossier, l.part_pct / CENT, CATEGORIE_DEPENSE.get(l.dossier.type_depense, "LOGISTIQUE"), l.pk))
    vus = set()
    for d, part, cat, lien in dossiers:
        if d.pk in vus:
            continue
        vus.add(d.pk)
        m, niveau = montant_dossier(d)
        par_cat[cat] += m * part
        pieces.append({"categorie": cat, "libelle": f"{d.numero} · {d.objet}" + (f" ({q(part * CENT)} %)" if part != 1 else ""), "montant": q(m * part),
                       "niveau": niveau, "dossier": d.numero, "lien": lien})
    total = sum(par_cat.values(), D0)
    source = "PIECES"
    if code == "session" and total == 0 and o.cout_revient:  # coût de revient saisi avant le Lot 10
        total, source = o.cout_revient, "SAISI"
    return {"par_categorie": {k: q(v) for k, v in par_cat.items()}, "total": q(total), "source": source, "pieces": pieces}


def _factures_anciennes(code, o):
    champ = {"session": "session", "mission": "mission", "projet_recherche": "projet_recherche"}.get(code)
    return list(FactureDFIR.objects.filter(**{champ: o})) if champ else []


def synthese(code, o, detail=False):
    liens = _liens(code, o)
    rec = recettes(liens, _factures_anciennes(code, o))
    c = couts(code, o, liens)
    res = {"type": code, "type_libelle": ACTIVITES[code][1], "id": o.pk, "libelle": libelle_activite(code, o),
           "prevu": rec["prevu"], "facture": rec["facture"], "encaisse": rec["encaisse"], "reste": rec["reste"], "produits_ht": rec["produits_ht"],
           "couts": c["total"], "cout_source": c["source"], "marge": rec["produits_ht"] - c["total"],
           "taux_marge": round(float((rec["produits_ht"] - c["total"]) / rec["produits_ht"] * 100), 1) if rec["produits_ht"] else None}
    if detail:
        e = entreprise_de(code, o)
        res.update({"devis": rec["devis"], "titres": rec["titres"], "couts_detail": c, "categories": dict(CATEGORIES),
                    "entreprise": {"id": e.pk, "nom": e.nom, "tiers": e.tiers_id} if e else None,
                    "liens": [{"id": l.pk, "document": "devis" if l.devis_id else "titre" if l.titre_id else "dossier",
                               "numero": (l.devis or l.titre or l.dossier).numero, "part_pct": l.part_pct} for l in liens]})
    return res


# ---------------------------------------------------------------- Rentabilité et indicateurs
def _sessions(annee=None):
    from dfir_formations.models import SessionFormation

    qs = SessionFormation.objects.select_related("formation__prestation", "formateur", "demande")
    return qs.filter(date_debut__year=annee) if annee else qs


def _activites_hors_sessions(annee=None):
    from dfir_assistance.models import MissionAssistance
    from dfir_innovation.models import ProjetInnovation
    from dfir_recherche.models import ProjetRecherche

    missions = MissionAssistance.objects.select_related("entreprise", "dossier_frais").exclude(statut="ANNULEE")
    projets = ProjetRecherche.objects.exclude(statut__in=("REJETE", "PROPOSE"))
    innov = ProjetInnovation.objects.exclude(statut="ABANDONNE")
    if annee:
        missions = missions.filter(date_demande__year=annee)
        projets = projets.filter(date_debut__year=annee)
        innov = innov.filter(date_lancement__year=annee)
    return [("mission", m) for m in missions] + [("projet_recherche", p) for p in projets] + [("projet_innovation", p) for p in innov]


def _prestation_de(code, o):
    if code == "session":
        return o.formation.prestation
    from revenue.models import LigneDevis

    l = LigneDevis.objects.filter(devis__liens_dfir__in=LienFinancierDFIR.objects.filter(**{ACTIVITES[code][0]: o}), prestation__isnull=False).select_related("prestation").first()
    return l.prestation if l else None


def rentabilite(annee=None):
    lignes_sessions, par_formation, par_prestation, par_formateur = [], {}, {}, defaultdict(lambda: {"produits_ht": D0, "sessions": 0})
    couts_sessions = []
    for s in _sessions(annee):
        syn = synthese("session", s)
        if not (syn["produits_ht"] or syn["couts"] or syn["prevu"]):
            continue
        syn["formation"] = s.formation.titre
        syn["date"] = s.date_debut.date()
        lignes_sessions.append(syn)
        if syn["couts"]:
            couts_sessions.append(syn["couts"])
        f = par_formation.setdefault(s.formation_id, {"id": s.formation_id, "libelle": s.formation.titre, "sessions": 0, "produits_ht": D0, "couts": D0})
        f["sessions"] += 1
        f["produits_ht"] += syn["produits_ht"]
        f["couts"] += syn["couts"]
        _cumul_prestation(par_prestation, s.formation.prestation, syn)
        if s.formateur_id:
            pf = par_formateur[s.formateur.nom_complet]
            pf["produits_ht"] += syn["produits_ht"]
            pf["sessions"] += 1
    lignes_autres = []
    for code, o in _activites_hors_sessions(annee):
        syn = synthese(code, o)
        if syn["produits_ht"] or syn["couts"] or syn["prevu"]:
            lignes_autres.append(syn)
            _cumul_prestation(par_prestation, _prestation_de(code, o), syn)
    for f in list(par_formation.values()) + list(par_prestation.values()):
        f["marge"] = f["produits_ht"] - f["couts"]
        f["taux_marge"] = round(float(f["marge"] / f["produits_ht"] * 100), 1) if f["produits_ht"] else None
    cout_moyen = q(sum(couts_sessions, D0) / len(couts_sessions)) if couts_sessions else None
    return {"sessions": lignes_sessions, "activites": lignes_autres, "formations": sorted(par_formation.values(), key=lambda x: -x["marge"]),
            "prestations": sorted(par_prestation.values(), key=lambda x: -x["marge"]), "cout_moyen_formation": cout_moyen,
            "formateurs": sorted(({"formateur": k, **v} for k, v in par_formateur.items()), key=lambda x: -x["produits_ht"])}


def _cumul_prestation(acc, prestation, syn):
    cle = prestation.pk if prestation else None
    p = acc.setdefault(cle, {"id": cle, "libelle": prestation.libelle if prestation else "Sans prestation du catalogue", "activites": 0, "produits_ht": D0, "couts": D0})
    p["activites"] += 1
    p["produits_ht"] += syn["produits_ht"]
    p["couts"] += syn["couts"]


def recouvrement(annee=None):
    """Titres de recettes de la DFIR (y compris ceux non rattachés à une activité)."""
    from revenue.models import TitreRecette

    jour = timezone.localdate()
    qs = TitreRecette.objects.filter(direction=socle.direction_dfir(), statut__in=TITRES_ACTIFS).select_related("tiers")
    if annee:
        qs = qs.filter(date_emission__year=annee)
    facture = encaisse = echu = D0
    echus = []
    for t in qs:
        facture += t.montant_net
        encaisse += t.montant_encaisse
        if t.reste_a_encaisser and t.date_echeance and t.date_echeance < jour:
            echu += t.reste_a_encaisser
            echus.append({"id": t.pk, "numero": t.numero, "client": t.tiers.raison_sociale, "libelle": t.libelle, "reste": q(t.reste_a_encaisser),
                          "echeance": t.date_echeance, "retard_jours": (jour - t.date_echeance).days})
    anciennes = FactureDFIR.objects.all()
    if annee:
        anciennes = anciennes.filter(date_emission__year=annee)
    for f in anciennes:
        facture += f.montant_ttc
        if f.statut == "PAYEE":
            encaisse += f.montant_ttc
    return {"facture": q(facture), "encaisse": q(encaisse), "reste": q(max(facture - encaisse, D0)), "echu": q(echu),
            "taux": round(float(encaisse / facture * 100), 1) if facture else None, "titres_echus": sorted(echus, key=lambda x: -x["retard_jours"])}


def tableau(annee=None):
    from revenue.models import Devis

    r = rentabilite(annee)
    rec = recouvrement(annee)
    tout = r["sessions"] + r["activites"]
    devis = Devis.objects.filter(direction=socle.direction_dfir())
    if annee:
        devis = devis.filter(date_devis__year=annee)
    couts_cat = {c: D0 for c, _ in CATEGORIES}
    for code, o in [("session", s) for s in _sessions(annee)] + _activites_hors_sessions(annee):
        for k, v in couts(code, o, _liens(code, o))["par_categorie"].items():
            couts_cat[k] += v
    par_type = {}
    for syn in tout:
        t = par_type.setdefault(syn["type"], {"type": syn["type"], "libelle": syn["type_libelle"], "prevu": D0, "facture": D0, "encaisse": D0, "produits_ht": D0, "couts": D0})
        for k in ("prevu", "facture", "encaisse", "produits_ht", "couts"):
            t[k] += syn[k]
    produits, charges = sum((s["produits_ht"] for s in tout), D0), sum((s["couts"] for s in tout), D0)
    hors_activite = max(rec["facture"] - sum((s["facture"] for s in tout), D0), D0)  # titres de la DFIR non rattachés à une activité : recette prévue aussi
    return {"annee": annee, "prevu": sum((s["prevu"] for s in tout), D0) + hors_activite, "facture_hors_activite": hors_activite, "facture": rec["facture"], "encaisse": rec["encaisse"], "reste": rec["reste"],
            "echu": rec["echu"], "taux_recouvrement": rec["taux"], "produits_ht": produits, "couts": charges, "marge": produits - charges,
            "cout_moyen_formation": r["cout_moyen_formation"], "devis_en_validation": devis.filter(statut="EN_VALIDATION").count(),
            "devis_a_suivre": devis.filter(statut__in=("VALIDE", "ENVOYE")).count(), "par_type": list(par_type.values()),
            "couts_par_categorie": [{"code": c, "libelle": l, "montant": q(couts_cat[c])} for c, l in CATEGORIES],
            "propositions_en_validation": PropositionTarif.objects.filter(statut="EN_VALIDATION").count()}


# ---------------------------------------------------------------- Devis DFIR (module Recettes)
def lignes_par_defaut(code, o):
    if code == "session" and o.formation.prestation_id:
        n = o.inscriptions.filter(statut="INSCRIT").count() or (o.demande.nombre_participants if o.demande_id else 1)
        return [{"prestation": o.formation.prestation, "libelle": f"{o.formation.titre} - session {o.code or format(o.date_debut, '%d/%m/%Y')}", "quantite": n}]
    if code == "demande_formation" and o.formation_id and o.formation.prestation_id:
        return [{"prestation": o.formation.prestation, "libelle": o.intitule, "quantite": o.nombre_participants or 1}]
    return []


@transaction.atomic
def creer_devis(user, code, o, *, lignes=None, objet="", notes="", tiers=None, date_validite=None):
    """Établit dans le module Recettes un devis pour une activité DFIR, et l'y rattache. Le devis suit ensuite son circuit (validation DAAF)."""
    from revenue import services as rsv
    from revenue.models import Devis, Prestation

    if tiers is None:
        e = entreprise_de(code, o)
        if e is None:
            raise ValidationError({"tiers": "Indiquez le client : cette activité n'est liée à aucune entreprise."})
        if not e.tiers_id:
            raise ValidationError({"tiers": f"L'entreprise « {e.nom} » n'est pas rattachée au référentiel des tiers : demandez sa fiche client au Service financier."})
        tiers = e.tiers
    if tiers.bloque or not tiers.actif:
        raise ValidationError({"tiers": "Ce client est bloqué ou inactif."})
    direction = socle.direction_dfir()
    if direction is None:
        raise ValidationError({"detail": "Direction DFIR introuvable."})
    lignes = lignes or lignes_par_defaut(code, o)
    if not lignes:
        raise ValidationError({"lignes": "Ajoutez au moins une ligne (prestation du catalogue ou libellé et prix)."})
    for l in lignes:
        p = l.get("prestation")
        if p is not None and not isinstance(p, Prestation):
            l["prestation"] = Prestation.objects.filter(pk=p, direction=direction, actif=True).first()
            if l["prestation"] is None:
                raise ValidationError({"lignes": "Prestation introuvable au catalogue de la DFIR."})
    d = Devis.objects.create(exercice=rsv.exercice_pour(), tiers=tiers, direction=direction, objet=objet or libelle_activite(code, o), notes=notes, cree_par=user,
                             date_validite=date_validite or _plus_jours(30))
    rsv.enregistrer_devis(d, lignes)
    LienFinancierDFIR.objects.create(**{ACTIVITES[code][0]: o}, devis=d, cree_par=user)
    return d


def _plus_jours(n):
    from datetime import timedelta

    return timezone.localdate() + timedelta(days=n)


def actions_devis(d):
    return {"BROUILLON": [("soumettre", "Soumettre à la DAAF")], "REJETE": [("reouvrir", "Corriger")], "VALIDE": [("envoyer", "Marquer comme envoyé au client")],
            "ENVOYE": [("accepter", "Acceptation du client"), ("refuser", "Refus du client")]}.get(d.statut, [])


def agir_devis(d, user, code, request=None):
    from revenue import services as rsv

    if code not in {c for c, _ in actions_devis(d)}:
        raise ValidationError({"detail": "Action impossible dans l'état actuel du devis."})
    if code == "soumettre":
        return rsv.soumettre_devis(d, user, request)
    if code == "reouvrir":
        return rsv.reouvrir_devis(d)
    vers = {"envoyer": ("VALIDE", "ENVOYE"), "accepter": ("ENVOYE", "ACCEPTE"), "refuser": ("ENVOYE", "REFUSE")}[code]
    return rsv.transition_devis(d, (vers[0],), vers[1])


def rattacher(user, code, o, *, devis=None, titre=None, dossier=None, part_pct=100):
    docs = [x for x in (devis, titre, dossier) if x is not None]
    if len(docs) != 1:
        raise ValidationError({"detail": "Indiquez un seul document : devis, titre de recettes ou dossier de dépense."})
    part = Decimal(str(part_pct))
    if not (0 < part <= 100):
        raise ValidationError({"part_pct": "La part imputée est comprise entre 0 et 100 %."})
    dfir = socle.direction_dfir()
    if (devis or titre) and (devis or titre).direction_id != getattr(dfir, "pk", None):
        raise ValidationError({"detail": "Seuls les devis et titres de la DFIR peuvent être rattachés à ses activités."})
    if dossier is not None and dossier.statut in DOSSIERS_EXCLUS:
        raise ValidationError({"dossier": "Ce dossier de dépense est en brouillon, rejeté ou annulé."})
    champ = ACTIVITES[code][0]
    if LienFinancierDFIR.objects.filter(**{champ: o}, devis=devis, titre=titre, dossier=dossier).exists():
        raise ValidationError({"detail": "Ce document est déjà rattaché à cette activité."})
    if dossier is not None:
        deja = sum((l.part_pct for l in LienFinancierDFIR.objects.filter(dossier=dossier)), D0)
        if deja + part > 100:
            raise ValidationError({"part_pct": f"Ce dossier est déjà imputé à {deja} % sur d'autres activités."})
    return LienFinancierDFIR.objects.create(**{champ: o}, devis=devis, titre=titre, dossier=dossier, part_pct=part, cree_par=user)


# ---------------------------------------------------------------- Tarifs (catalogue des prestations)
def catalogue():
    from revenue.models import Prestation

    jour = timezone.localdate()
    out = []
    for p in Prestation.objects.filter(direction=socle.direction_dfir()).prefetch_related("tarifs").order_by("categorie", "libelle"):
        tarifs = sorted(p.tarifs.all(), key=lambda t: (t.date_effet, t.pk), reverse=True)
        en_vigueur = next((t for t in tarifs if t.date_effet <= jour), None)
        a_venir = next((t for t in reversed(tarifs) if t.date_effet > jour), None)
        out.append({"id": p.pk, "code": p.code, "libelle": p.libelle, "categorie": p.categorie, "categorie_libelle": p.get_categorie_display(), "unite": p.unite,
                    "actif": p.actif, "tarif": en_vigueur.montant_ht if en_vigueur else None, "depuis": en_vigueur.date_effet if en_vigueur else None,
                    "a_venir": {"montant_ht": a_venir.montant_ht, "date_effet": a_venir.date_effet} if a_venir else None,
                    "historique": [{"date_effet": t.date_effet, "montant_ht": t.montant_ht, "motif": t.motif} for t in tarifs[:6]]})
    return out


@transaction.atomic
def proposer_tarif(user, data, request=None):
    from revenue.models import CATEGORIES as CATS_PRESTATION, Prestation

    presta = data.get("prestation")
    if presta is not None and not isinstance(presta, Prestation):
        presta = Prestation.objects.filter(pk=presta, direction=socle.direction_dfir()).first()
        if presta is None:
            raise ValidationError({"prestation": "Prestation introuvable au catalogue de la DFIR."})
    nouvelle = (data.get("nouvelle_prestation") or "").strip()
    if not presta and not nouvelle:
        raise ValidationError({"prestation": "Choisissez une prestation du catalogue ou indiquez le libellé d'une nouvelle prestation."})
    if nouvelle and data.get("categorie", "FORMATION") not in dict(CATS_PRESTATION):
        raise ValidationError({"categorie": "Catégorie inconnue."})
    try:
        montant = Decimal(str(data.get("montant_ht")))
    except Exception:
        raise ValidationError({"montant_ht": "Montant invalide."})
    if montant <= 0:
        raise ValidationError({"montant_ht": "Le tarif doit être strictement positif."})
    if not (data.get("justification") or "").strip():
        raise ValidationError({"justification": "Justifiez le tarif proposé (coût de revient, marché, décision...)."})
    if not data.get("date_effet"):
        raise ValidationError({"date_effet": "Indiquez la date d'effet."})
    p = PropositionTarif.objects.create(prestation=presta, nouvelle_prestation="" if presta else nouvelle, categorie="" if presta else data.get("categorie", "FORMATION"),
                                        unite="" if presta else (data.get("unite") or "participant"), montant_ht=montant, date_effet=data["date_effet"],
                                        justification=data["justification"].strip(), propose_par=user)
    try:
        c = CircuitValidation.objects.get(code="DFIR_TARIF")
        inst = engine.demarrer(c, objet_type="dfir_finance.PropositionTarif", objet_id=p.pk, objet_ref=f"TARIF-{p.pk}",
                               libelle=f"Tarif : {presta.libelle if presta else nouvelle}", montant=montant, demandeur=user, request=request)
    except CircuitValidation.DoesNotExist:
        raise ValidationError({"detail": "Circuit DFIR_TARIF absent : lancez setup_dfir_lot1."})
    except engine.ValidationError as e:
        raise ValidationError({"detail": str(e)})
    p.instance_validation = inst
    p.save(update_fields=["instance_validation"])
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return p


@transaction.atomic
def appliquer_decision(instance):
    from revenue.models import Prestation, Tarif

    if instance.objet_type != "dfir_finance.PropositionTarif":
        return
    p = PropositionTarif.objects.select_for_update().filter(pk=instance.objet_id).first()
    if p is None or p.statut != "EN_VALIDATION":
        return
    if instance.statut != "APPROUVEE":
        dernier = instance.actions.last()
        p.statut, p.motif = "REJETEE", (dernier.commentaire if dernier else "")
        p.save(update_fields=["statut", "motif"])
        if p.propose_par:
            engine.notifier(p.propose_par, "Tarif rejeté", f"La proposition de tarif ({p.montant_ht:.0f} FCFA HT) a été rejetée.", "/dfir/finances#tarifs")
        return
    presta = p.prestation
    if presta is None:
        presta = Prestation.objects.create(libelle=p.nouvelle_prestation, categorie=p.categorie or "FORMATION", direction=socle.direction_dfir(), unite=p.unite or "participant")
        p.prestation = presta
    p.tarif = Tarif.objects.create(prestation=presta, date_effet=p.date_effet, montant_ht=p.montant_ht, motif=f"Proposition DFIR validée : {p.justification[:200]}",
                                   cree_par=instance.actions.last().acteur if instance.actions.exists() else None)
    p.statut = "VALIDEE"
    p.save(update_fields=["prestation", "tarif", "statut"])
    if p.propose_par:
        engine.notifier(p.propose_par, "Tarif validé", f"Le tarif de « {presta.libelle} » ({p.montant_ht:.0f} FCFA HT) entre au catalogue le {p.date_effet:%d/%m/%Y}.",
                        "/dfir/finances#tarifs")


def encaissements_par_type(date_debut=None, date_fin=None):
    """Encaissements des titres de recettes rattachés aux activités, par type d'activité (indicateurs historiques de la DFIR)."""
    type_de = {"session": "FORMATION", "demande_formation": "FORMATION", "mission": "ASSISTANCE", "demande_assistance": "ASSISTANCE", "projet_recherche": "RECHERCHE"}
    res, vus = {"FORMATION": 0.0, "ASSISTANCE": 0.0, "RECHERCHE": 0.0}, set()
    for l in LienFinancierDFIR.objects.select_related("devis__titre", "titre"):
        t = l.titre or (getattr(l.devis, "titre", None) if l.devis_id else None)
        code = next((c for c, (champ, _) in ACTIVITES.items() if getattr(l, f"{champ}_id")), None)
        if t is None or code not in type_de or t.statut not in TITRES_ACTIFS or (t.pk, code) in vus:
            continue
        if date_debut and date_fin and not (str(date_debut) <= str(t.date_emission) <= str(date_fin)):
            continue
        vus.add((t.pk, code))
        res[type_de[code]] += float(t.montant_encaisse * l.part_pct / CENT)
    return res
