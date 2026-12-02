"""Règles métier de la comptabilité de l'Agent comptable (Lot 6) - modèle PROVISOIRE à valider."""
import json
import string
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from comptabilite_ecritures.models import CompteComptable, JournalComptable
from referentiels.models import ExerciceBudgetaire, Tiers

from .models import AnnexeCompteFinancier, CompteFinancier, Ecriture, LigneEcriture, ParametrageComptable, PeriodeComptable, PoursuiteRecouvrement

ZERO = Decimal("0")
COMPTES_AVEC_TIERS = ("401", "411")  # un compte collectif de tiers exige l'identification du tiers

# clé de paramétrage -> (libellé, numéro de compte SYSCOHADA par défaut - HYPOTHÈSES à valider avec l'Agent comptable)
PARAMETRAGE_DEFAUT = {
    "CLIENTS": ("Clients (créances sur titres de recettes)", "411"), "FOURNISSEURS": ("Fournisseurs (dettes sur dépenses liquidées)", "401"),
    "TIERS_DIVERS": ("Créditeurs divers (dépenses sans fournisseur : missions, abonnements…)", "47"),
    "PRODUIT_DEFAUT": ("Produit des prestations de services (hors catalogue)", "706"), "TVA_COLLECTEE": ("TVA facturée sur recettes", "443"),
    "BANQUE": ("Banque (si le compte n'a pas de compte comptable)", "521"), "CAISSE": ("Caisse (si la caisse n'a pas de compte comptable)", "571"),
    "CHARGE_ACHAT": ("Charge - achats de biens", "605"), "CHARGE_PRESTATION": ("Charge - prestations de services", "62"), "CHARGE_MISSION": ("Charge - missions", "63"),
    "CHARGE_FONCTIONNEMENT": ("Charge - dépenses de fonctionnement", "62"), "IMMOBILISATION": ("Immobilisations (dépenses d'investissement)", "24"),
    "RESULTAT": ("Résultat net de l'exercice", "13"), "VIREMENTS_INTERNES": ("Virements internes", "58"),
}


def fmt(v):
    return f"{Decimal(v):,.0f} FCFA".replace(",", " ")


def _d(v):
    return v if v is not None else ZERO


# ----- Paramétrage et périodes -----
def seed_parametrage():
    n = 0
    for cle, (lib, numero) in PARAMETRAGE_DEFAUT.items():
        compte = CompteComptable.objects.filter(numero=numero).first()
        if compte and not ParametrageComptable.objects.filter(cle=cle).exists():
            ParametrageComptable.objects.create(cle=cle, libelle=lib, compte=compte)
            n += 1
    return n


def compte_param(cle):
    p = ParametrageComptable.objects.select_related("compte").filter(cle=cle).first()
    if p is None:
        raise ValidationError({"detail": f"Paramétrage comptable « {cle} » manquant : lancez setup_daaf_lot1 ou renseignez-le dans Comptabilité > Paramétrage."})
    return p.compte


def ensure_periodes(exercice):
    """Crée les 12 périodes mensuelles de l'exercice (relançable)."""
    d = exercice.date_debut
    while d <= exercice.date_fin:
        suivant = (d.replace(day=1) + timedelta(days=32)).replace(day=1)
        PeriodeComptable.objects.get_or_create(exercice=exercice, code=d.strftime("%Y-%m"), defaults={"date_debut": d, "date_fin": min(suivant - timedelta(days=1), exercice.date_fin)})
        d = suivant
    return exercice.periodes_comptables.all()


def periode_pour(jour):
    ex = ExerciceBudgetaire.objects.filter(date_debut__lte=jour, date_fin__gte=jour).first()
    if ex is None:
        raise ValidationError({"date": f"Aucun exercice ne couvre le {jour:%d/%m/%Y}."})
    ensure_periodes(ex)
    return PeriodeComptable.objects.get(exercice=ex, date_debut__lte=jour, date_fin__gte=jour)


def journal(code):
    j = JournalComptable.objects.filter(code=code).first()
    if j is None:
        raise ValidationError({"detail": f"Journal « {code} » introuvable : lancez setup_daaf_lot1."})
    return j


# ----- Écritures -----
def _normaliser(lignes):
    res = []
    for l in lignes or []:
        compte = l.get("compte")
        compte = compte if isinstance(compte, CompteComptable) else CompteComptable.objects.filter(pk=compte).first()
        if compte is None:
            raise ValidationError({"lignes": "Compte comptable introuvable."})
        tiers = l.get("tiers")
        tiers = tiers if isinstance(tiers, Tiers) or tiers is None else Tiers.objects.filter(pk=tiers).first()
        debit, credit = Decimal(str(l.get("debit") or 0)), Decimal(str(l.get("credit") or 0))
        if debit < 0 or credit < 0 or (debit == 0) == (credit == 0) or (debit > 0 and credit > 0):
            raise ValidationError({"lignes": f"Ligne {compte.numero} : saisissez un montant au débit OU au crédit (strictement positif)."})
        if compte.numero.startswith(COMPTES_AVEC_TIERS) and tiers is None:
            raise ValidationError({"lignes": f"Le compte {compte.numero} exige l'identification du tiers (fournisseur ou client)."})
        res.append({"compte": compte, "tiers": tiers, "debit": debit, "credit": credit, "libelle": (l.get("libelle") or "")[:255]})
    if len(res) < 2:
        raise ValidationError({"lignes": "Une écriture comporte au moins deux lignes."})
    td, tc = sum((l["debit"] for l in res), ZERO), sum((l["credit"] for l in res), ZERO)
    if td != tc:
        raise ValidationError({"lignes": f"Écriture déséquilibrée : débit {fmt(td)} ≠ crédit {fmt(tc)}."})
    return res


@transaction.atomic
def creer_ecriture(user, *, journal, date_ecriture, libelle, lignes, reference_piece="", origine="MANUELLE", source_type="", source_id=None, autoriser_cloture=False):
    periode = periode_pour(date_ecriture)
    if periode.statut != "OUVERTE" and not autoriser_cloture:
        raise ValidationError({"date": f"La période {periode.code} est clôturée : aucune écriture n'y est possible."})
    norm = _normaliser(lignes)
    e = Ecriture.objects.create(journal=journal, periode=periode, date_ecriture=date_ecriture, libelle=libelle[:255], reference_piece=reference_piece or "", origine=origine,
                                source_type=source_type, source_id=source_id, cree_par=user)
    for l in norm:
        LigneEcriture.objects.create(ecriture=e, **l)
    return e


@transaction.atomic
def modifier_ecriture(user, e, *, journal=None, date_ecriture=None, libelle=None, lignes=None, reference_piece=None):
    if e.statut != "BROUILLON":
        raise ValidationError({"detail": "Une écriture validée est immuable : utilisez l'extourne."})
    if date_ecriture:
        p = periode_pour(date_ecriture)
        if p.statut != "OUVERTE":
            raise ValidationError({"date": f"La période {p.code} est clôturée."})
        e.date_ecriture, e.periode = date_ecriture, p
    if journal:
        e.journal = journal
    if libelle is not None:
        e.libelle = libelle[:255]
    if reference_piece is not None:
        e.reference_piece = reference_piece
    if lignes is not None:
        norm = _normaliser(lignes)
        e.lignes.all().delete()
        for l in norm:
            LigneEcriture.objects.create(ecriture=e, **l)
    e.save()
    return e


def supprimer_ecriture(e):
    if e.statut != "BROUILLON":
        raise ValidationError({"detail": "Seule une écriture en brouillon peut être supprimée."})
    e.delete()


def _prochain_numero(e):
    prefixe = f"{e.journal.code}-{e.periode.exercice.code}-"
    dernier = Ecriture.objects.filter(numero__startswith=prefixe).order_by("-numero").values_list("numero", flat=True).first()
    seq = int(dernier.rsplit("-", 1)[1]) + 1 if dernier else 1
    return f"{prefixe}{seq:05d}"


@transaction.atomic
def valider_ecriture(user, e, autoriser_cloture=False):
    if e.statut != "BROUILLON":
        raise ValidationError({"detail": "Cette écriture est déjà validée."})
    if e.periode.statut != "OUVERTE" and not autoriser_cloture:
        raise ValidationError({"detail": f"La période {e.periode.code} est clôturée."})
    _normaliser([{"compte": l.compte, "tiers": l.tiers, "debit": l.debit, "credit": l.credit} for l in e.lignes.all()])  # équilibre et tiers
    e.numero, e.statut, e.valide_par, e.valide_le = _prochain_numero(e), "VALIDEE", user, timezone.now()
    e.save(update_fields=["numero", "statut", "valide_par", "valide_le"])
    return e


def valider_lot(user, ids):
    """Valide plusieurs brouillons ; retourne (validées, erreurs)."""
    ok, erreurs = 0, []
    for e in Ecriture.objects.filter(pk__in=ids, statut="BROUILLON").order_by("date_ecriture", "id"):
        try:
            valider_ecriture(user, e)
            ok += 1
        except ValidationError as ex:
            erreurs.append(f"Écriture #{e.pk} : {ex.detail if not isinstance(ex.detail, dict) else '; '.join(str(v) for v in ex.detail.values())}")
    return ok, erreurs


@transaction.atomic
def extourner(user, e, jour=None, libelle=None):
    if e.statut != "VALIDEE":
        raise ValidationError({"detail": "Seule une écriture validée peut être extournée."})
    if e.extournes.exists():
        raise ValidationError({"detail": "Cette écriture a déjà été extournée."})
    if e.origine == "EXTOURNE":
        raise ValidationError({"detail": "Une extourne ne peut pas être extournée."})
    jour = jour or timezone.localdate()
    contre = creer_ecriture(user, journal=e.journal, date_ecriture=jour, libelle=libelle or f"Extourne de {e.numero} - {e.libelle}",
                            lignes=[{"compte": l.compte, "tiers": l.tiers, "debit": l.credit, "credit": l.debit, "libelle": l.libelle} for l in e.lignes.all()],
                            reference_piece=e.numero, origine="EXTOURNE")
    contre.extourne_de = e
    contre.save(update_fields=["extourne_de"])
    return valider_ecriture(user, contre)


# ----- Génération automatique depuis les lots 3, 4 et 5 -----
def _compte_tresorerie(liaison):
    if liaison is None:
        return compte_param("BANQUE"), "BQ"
    if liaison.mouvement_caisse_id:
        return (liaison.mouvement_caisse.caisse.compte_comptable or compte_param("CAISSE")), "CA"
    return (liaison.mouvement_bancaire.compte.compte_comptable or compte_param("BANQUE")), "BQ"


def _liaison(flux_type, flux_id):
    from treasury.models import LiaisonFlux

    return LiaisonFlux.objects.select_related("mouvement_bancaire__compte__compte_comptable", "mouvement_caisse__caisse__compte_comptable").filter(flux_type=flux_type, flux_id=flux_id).first()


def _compte_charge(d):
    from expenses.models import DossierDepense  # noqa: F401

    if d.ligne and d.ligne.compte:
        return d.ligne.compte
    if d.ligne and d.ligne.nature == "INVESTISSEMENT":
        return compte_param("IMMOBILISATION")
    return compte_param({"ACHAT": "CHARGE_ACHAT", "PRESTATION": "CHARGE_PRESTATION", "MISSION": "CHARGE_MISSION"}.get(d.type_depense, "CHARGE_FONCTIONNEMENT"))


def generer_auto(user, jusqu_a=None):
    """Crée en brouillon les écritures des événements non encore comptabilisés : prise en charge des titres de recettes,
    encaissements, avoirs appliqués, prise en charge des dépenses liquidées et paiements. Idempotent."""
    from budget.models import MouvementExecution
    from expenses.models import DossierDepense
    from revenue.models import Avoir, Encaissement, TitreRecette

    jusqu_a = jusqu_a or timezone.localdate()
    rapport = {"creees": 0, "deja": 0, "ignorees": []}

    def deja(source_type, source_id):
        return Ecriture.objects.filter(source_type=source_type, source_id=source_id).exists()

    def poster(source_type, source_id, **kw):
        if deja(source_type, source_id):
            rapport["deja"] += 1
            return
        try:
            creer_ecriture(user, origine="AUTO", source_type=source_type, source_id=source_id, **kw)
            rapport["creees"] += 1
        except ValidationError as ex:
            rapport["ignorees"].append(f"{source_type} #{source_id} : {ex.detail if not isinstance(ex.detail, dict) else '; '.join(str(v) for v in ex.detail.values())}")

    for t in TitreRecette.objects.filter(pris_en_charge_le__isnull=False, pris_en_charge_le__lte=jusqu_a).select_related("tiers", "prestation__compte"):
        produit = t.prestation.compte if t.prestation and t.prestation.compte else compte_param("PRODUIT_DEFAUT")
        lignes = [{"compte": compte_param("CLIENTS"), "tiers": t.tiers, "debit": t.montant_ttc, "libelle": t.libelle}, {"compte": produit, "credit": t.montant_ht, "libelle": t.libelle}]
        if t.montant_tva > 0:
            lignes.append({"compte": compte_param("TVA_COLLECTEE"), "credit": t.montant_tva, "libelle": f"TVA {t.numero}"})
        poster("TITRE", t.pk, journal=journal("VE"), date_ecriture=t.pris_en_charge_le, libelle=f"Prise en charge du titre {t.numero} - {t.tiers.raison_sociale}", lignes=lignes, reference_piece=t.numero)
    for e in Encaissement.objects.filter(date_encaissement__lte=jusqu_a).select_related("titre__tiers"):
        if not e.titre.pris_en_charge_le:
            rapport["ignorees"].append(f"ENCAISSEMENT #{e.pk} : le titre {e.titre.numero} n'est pas pris en charge")
            continue
        compte_tr, code_j = _compte_tresorerie(_liaison("ENCAISSEMENT", e.pk))
        poster("ENCAISSEMENT", e.pk, journal=journal(code_j), date_ecriture=e.date_encaissement, libelle=f"Encaissement {e.numero_recu} - {e.titre.tiers.raison_sociale}",
               lignes=[{"compte": compte_tr, "debit": e.montant}, {"compte": compte_param("CLIENTS"), "tiers": e.titre.tiers, "credit": e.montant}], reference_piece=e.numero_recu)
    for a in Avoir.objects.filter(statut="APPLIQUE", created_at__date__lte=jusqu_a).select_related("titre__tiers", "titre__prestation__compte"):
        t = a.titre
        ht = (a.montant * t.montant_ht / t.montant_ttc).quantize(Decimal("1")) if t.montant_ttc else a.montant
        produit = t.prestation.compte if t.prestation and t.prestation.compte else compte_param("PRODUIT_DEFAUT")
        lignes = [{"compte": produit, "debit": ht}, {"compte": compte_param("CLIENTS"), "tiers": t.tiers, "credit": a.montant}]
        if a.montant - ht > 0:
            lignes.insert(1, {"compte": compte_param("TVA_COLLECTEE"), "debit": a.montant - ht})
        poster("AVOIR", a.pk, journal=journal("VE"), date_ecriture=a.created_at.date(), libelle=f"Avoir {a.numero} sur {t.numero}", lignes=lignes, reference_piece=a.numero)
    for d in DossierDepense.objects.filter(pris_en_charge_le__isnull=False, pris_en_charge_le__lte=jusqu_a, montant_liquide__isnull=False).select_related("fournisseur", "ligne__compte"):
        credit = compte_param("FOURNISSEURS") if d.fournisseur_id else compte_param("TIERS_DIVERS")
        poster("DEPENSE", d.pk, journal=journal("AC"), date_ecriture=d.pris_en_charge_le, libelle=f"Prise en charge {d.numero} - {d.objet}"[:255],
               lignes=[{"compte": _compte_charge(d), "debit": d.montant_liquide, "libelle": d.objet}, {"compte": credit, "tiers": d.fournisseur if d.fournisseur_id else None, "credit": d.montant_liquide}], reference_piece=d.numero)
    dossiers = {d.numero: d for d in DossierDepense.objects.select_related("fournisseur")}
    for m in MouvementExecution.objects.filter(type_mouvement="PAIEMENT", date_mouvement__lte=jusqu_a):
        d = dossiers.get(m.reference)
        if d is None:
            rapport["ignorees"].append(f"PAIEMENT #{m.pk} : aucun dossier de dépense ({m.reference or 'sans référence'}) : à comptabiliser à la main")
            continue
        if not d.pris_en_charge_le:
            rapport["ignorees"].append(f"PAIEMENT #{m.pk} : le dossier {d.numero} n'est pas pris en charge")
            continue
        compte_tr, code_j = _compte_tresorerie(_liaison("PAIEMENT", m.pk))
        debit = compte_param("FOURNISSEURS") if d.fournisseur_id else compte_param("TIERS_DIVERS")
        poster("PAIEMENT", m.pk, journal=journal(code_j), date_ecriture=m.date_mouvement, libelle=f"Paiement {d.numero} - {d.objet}"[:255],
               lignes=[{"compte": debit, "tiers": d.fournisseur if d.fournisseur_id else None, "debit": m.montant}, {"compte": compte_tr, "credit": m.montant}], reference_piece=d.numero)
    return rapport


# ----- États : journal, grand livre, balance -----
def _lignes(du=None, au=None, statut="VALIDEE", exclure_cloture=False):
    qs = LigneEcriture.objects.select_related("ecriture__journal", "compte", "tiers")
    if statut:
        qs = qs.filter(ecriture__statut=statut)
    if du:
        qs = qs.filter(ecriture__date_ecriture__gte=du)
    if au:
        qs = qs.filter(ecriture__date_ecriture__lte=au)
    if exclure_cloture:
        qs = qs.exclude(ecriture__origine="CLOTURE")
    return qs


def grand_livre(compte, du, au, tiers=None):
    qs = _lignes(None, au).filter(compte=compte)
    if tiers:
        qs = qs.filter(tiers=tiers)
    avant = qs.filter(ecriture__date_ecriture__lt=du)
    report = _d(avant.aggregate(t=Sum("debit"))["t"]) - _d(avant.aggregate(t=Sum("credit"))["t"])
    solde, lignes = report, []
    for l in qs.filter(ecriture__date_ecriture__gte=du).order_by("ecriture__date_ecriture", "ecriture_id", "id"):
        solde += l.debit - l.credit
        lignes.append({"id": l.id, "date": l.ecriture.date_ecriture, "journal": l.ecriture.journal.code, "numero": l.ecriture.numero, "libelle": l.libelle or l.ecriture.libelle,
                       "tiers": l.tiers.raison_sociale if l.tiers else None, "debit": l.debit, "credit": l.credit, "solde": solde, "lettrage": l.lettrage})
    return {"compte": {"id": compte.id, "numero": compte.numero, "intitule": compte.intitule}, "report": report, "lignes": lignes, "solde": solde,
            "total_debit": sum((l["debit"] for l in lignes), ZERO), "total_credit": sum((l["credit"] for l in lignes), ZERO)}


def balance(du, au, classe=None):
    """Balance générale : mouvements de la période, cumuls et soldes par compte (écritures validées)."""
    base = _lignes(None, au)
    if classe:
        base = base.filter(compte__numero__startswith=str(classe))
    par_compte = defaultdict(lambda: {"report_d": ZERO, "report_c": ZERO, "mvt_d": ZERO, "mvt_c": ZERO})
    for r in base.values("compte_id", "compte__numero", "compte__intitule").annotate(d_avant=Sum("debit", filter=Q(ecriture__date_ecriture__lt=du)), c_avant=Sum("credit", filter=Q(ecriture__date_ecriture__lt=du)),
                                                                                    d_mvt=Sum("debit", filter=Q(ecriture__date_ecriture__gte=du)), c_mvt=Sum("credit", filter=Q(ecriture__date_ecriture__gte=du))):
        par_compte[(r["compte__numero"], r["compte__intitule"])] = {"report_d": _d(r["d_avant"]), "report_c": _d(r["c_avant"]), "mvt_d": _d(r["d_mvt"]), "mvt_c": _d(r["c_mvt"])}
    lignes = []
    for (numero, intitule), v in sorted(par_compte.items()):
        td, tc = v["report_d"] + v["mvt_d"], v["report_c"] + v["mvt_c"]
        solde = td - tc
        if td == 0 and tc == 0:
            continue
        lignes.append({"compte": numero, "intitule": intitule, "report_debit": v["report_d"], "report_credit": v["report_c"], "mouvement_debit": v["mvt_d"], "mouvement_credit": v["mvt_c"],
                       "cumul_debit": td, "cumul_credit": tc, "solde_debiteur": solde if solde > 0 else ZERO, "solde_crediteur": -solde if solde < 0 else ZERO})
    tot = {k: sum((l[k] for l in lignes), ZERO) for k in ("report_debit", "report_credit", "mouvement_debit", "mouvement_credit", "cumul_debit", "cumul_credit", "solde_debiteur", "solde_crediteur")}
    return {"du": du, "au": au, "lignes": lignes, "totaux": tot, "equilibree": tot["cumul_debit"] == tot["cumul_credit"] and tot["solde_debiteur"] == tot["solde_crediteur"]}


def journal_general(code_journal, du, au, statut="VALIDEE"):
    qs = Ecriture.objects.filter(date_ecriture__range=(du, au)).select_related("journal", "periode").prefetch_related("lignes__compte", "lignes__tiers")
    if code_journal:
        qs = qs.filter(journal__code=code_journal)
    if statut:
        qs = qs.filter(statut=statut)
    return qs.order_by("date_ecriture", "id")


# ----- Lettrage -----
def _lettre_suivante(compte):
    codes = set(LigneEcriture.objects.filter(compte=compte).exclude(lettrage="").values_list("lettrage", flat=True))
    L = string.ascii_uppercase
    for a in L:
        for b in L:
            if a + b not in codes:
                return a + b
    raise ValidationError({"detail": "Plus de code de lettrage disponible sur ce compte."})


@transaction.atomic
def lettrer(user, ligne_ids):
    lignes = list(LigneEcriture.objects.select_related("compte", "ecriture").filter(pk__in=ligne_ids))
    if len(lignes) != len(set(ligne_ids)) or len(lignes) < 2:
        raise ValidationError({"detail": "Sélectionnez au moins deux lignes."})
    if any(l.lettrage or l.ecriture.statut != "VALIDEE" for l in lignes):
        raise ValidationError({"detail": "Seules des lignes validées et non lettrées peuvent être lettrées."})
    if len({l.compte_id for l in lignes}) > 1 or len({l.tiers_id for l in lignes}) > 1:
        raise ValidationError({"detail": "Les lignes doivent concerner le même compte et le même tiers."})
    td, tc = sum((l.debit for l in lignes), ZERO), sum((l.credit for l in lignes), ZERO)
    if td != tc:
        raise ValidationError({"detail": f"Le lettrage exige un solde nul : débit {fmt(td)} ≠ crédit {fmt(tc)}."})
    code = _lettre_suivante(lignes[0].compte)
    LigneEcriture.objects.filter(pk__in=ligne_ids).update(lettrage=code, lettre_le=timezone.localdate())
    return code


def delettrer(compte_id, code):
    n = LigneEcriture.objects.filter(compte_id=compte_id, lettrage=code).update(lettrage="", lettre_le=None)
    if not n:
        raise ValidationError({"detail": "Aucune ligne avec ce code de lettrage."})
    return n


@transaction.atomic
def lettrage_auto(user, compte):
    """Lettre automatiquement, pour chaque tiers, les débits et crédits de même montant (un pour un)."""
    n = 0
    base = LigneEcriture.objects.filter(compte=compte, ecriture__statut="VALIDEE", lettrage="")
    for tiers_id in set(base.values_list("tiers_id", flat=True)):
        lignes = list(base.filter(tiers_id=tiers_id).order_by("ecriture__date_ecriture", "id"))
        debits, credits = [l for l in lignes if l.debit > 0], [l for l in lignes if l.credit > 0]
        for d in debits:
            c = next((x for x in credits if x.credit == d.debit), None)
            if c:
                credits.remove(c)
                lettrer(user, [d.pk, c.pk])
                n += 1
    return n


def balance_auxiliaire(type_tiers, au=None):
    """Soldes par tiers sur les comptes collectifs (clients 411, fournisseurs 401) : suivi des fournisseurs et des débiteurs."""
    prefixe = "401" if type_tiers == "FOURNISSEUR" else "411"
    qs = _lignes(None, au).filter(compte__numero__startswith=prefixe, tiers__isnull=False)
    res = []
    for r in qs.values("tiers_id", "tiers__raison_sociale", "tiers__code").annotate(d=Sum("debit"), c=Sum("credit")):
        solde = _d(r["d"]) - _d(r["c"])
        ouvert = qs.filter(tiers_id=r["tiers_id"], lettrage="").count()
        res.append({"tiers": r["tiers_id"], "raison_sociale": r["tiers__raison_sociale"], "code": r["tiers__code"], "debit": _d(r["d"]), "credit": _d(r["c"]),
                    "solde": solde if prefixe == "411" else -solde, "lignes_non_lettrees": ouvert})
    return {"type": type_tiers, "compte": prefixe, "lignes": sorted(res, key=lambda x: -abs(x["solde"])), "total": sum((x["solde"] for x in res), ZERO)}


# ----- Justification des comptes -----
def justification(au=None):
    from comptabilite_caisse.models import Caisse
    from comptabilite_tresorerie.models import CompteBancaire
    from expenses.models import DossierDepense
    from revenue.models import TitreRecette
    from treasury import services as ts

    def solde(prefixes, sens):
        qs = _lignes(None, au)
        f = Q()
        for p in prefixes:
            f |= Q(compte__numero__startswith=p)
        a = qs.filter(f).aggregate(d=Sum("debit"), c=Sum("credit"))
        return (_d(a["d"]) - _d(a["c"])) if sens == "D" else (_d(a["c"]) - _d(a["d"]))

    creances = sum((t.reste_a_encaisser for t in TitreRecette.objects.filter(pris_en_charge_le__isnull=False, statut__in=("PRIS_EN_CHARGE", "ENCAISSE_PARTIEL"))), ZERO)
    dettes = sum(((d.montant_liquide or ZERO) - (d.montant_paye or ZERO) for d in DossierDepense.objects.filter(pris_en_charge_le__isnull=False, statut="PRIS_EN_CHARGE")), ZERO)
    banques = sum((ts.solde_compte(c) for c in CompteBancaire.objects.filter(actif=True)), ZERO)
    caisses = sum((ts.solde_caisse(c) for c in Caisse.objects.filter(actif=True)), ZERO)
    lignes = [
        ("411", "Clients : comptabilité ↔ restes à recouvrer des titres pris en charge (Lot 4)", solde(["411"], "D"), creances),
        ("401/47", "Fournisseurs et créditeurs : comptabilité ↔ dossiers pris en charge non payés (Lot 3)", solde(["401", "47"], "C"), dettes),
        ("52", "Banques : comptabilité ↔ soldes des comptes financiers (Lot 5)", solde(["52"], "D"), banques),
        ("57", "Caisses : comptabilité ↔ encaisses des caisses (Lot 5)", solde(["57"], "D"), caisses),
    ]
    return [{"compte": c, "libelle": l, "solde_comptable": sc, "solde_justifie": sj, "ecart": sc - sj, "justifie": abs(sc - sj) < Decimal("0.5")} for c, l, sc, sj in lignes]


# ----- Clôtures -----
def cloturer_periode(user, periode):
    if periode.statut == "CLOTUREE":
        raise ValidationError({"detail": "Cette période est déjà clôturée."})
    brouillons = periode.ecritures.filter(statut="BROUILLON").count()
    if brouillons:
        raise ValidationError({"detail": f"{brouillons} écriture(s) en brouillon dans la période {periode.code} : validez-les ou supprimez-les avant la clôture."})
    anterieures = PeriodeComptable.objects.filter(exercice=periode.exercice, date_debut__lt=periode.date_debut, statut="OUVERTE").count()
    if anterieures:
        raise ValidationError({"detail": "Clôturez d'abord les périodes antérieures."})
    periode.statut, periode.cloturee_par, periode.cloturee_le = "CLOTUREE", user, timezone.now()
    periode.save(update_fields=["statut", "cloturee_par", "cloturee_le"])
    return periode


def rouvrir_periode(user, periode):
    if periode.statut != "CLOTUREE":
        raise ValidationError({"detail": "Cette période n'est pas clôturée."})
    if periode.exercice.statut in ("CLOS", "VERROUILLE"):
        raise ValidationError({"detail": "L'exercice est clos : la période ne peut plus être rouverte."})
    posterieures = PeriodeComptable.objects.filter(exercice=periode.exercice, date_debut__gt=periode.date_debut, statut="CLOTUREE").count()
    if posterieures:
        raise ValidationError({"detail": "Rouvrez d'abord les périodes postérieures."})
    periode.statut, periode.cloturee_par, periode.cloturee_le = "OUVERTE", None, None
    periode.save(update_fields=["statut", "cloturee_par", "cloturee_le"])
    return periode


def _soldes_par_compte(exercice, classes, exclure_cloture=True):
    qs = _lignes(exercice.date_debut, exercice.date_fin, exclure_cloture=exclure_cloture)
    f = Q()
    for c in classes:
        f |= Q(compte__numero__startswith=str(c))
    return qs.filter(f).values("compte_id", "compte__numero", "tiers_id").annotate(d=Sum("debit"), c=Sum("credit"))


@transaction.atomic
def cloturer_exercice(user, exercice, confirmer=False):
    """Clôture de l'exercice : détermination du résultat (soldes des classes 6, 7, 8 virés au compte 13), à-nouveaux dans l'exercice suivant,
    passage de l'exercice à « clos ». Irréversible sans réouverture : demande une confirmation explicite."""
    if not confirmer:
        raise ValidationError({"detail": "Confirmation requise : la clôture de l'exercice est une opération lourde."})
    if exercice.statut != "OUVERT":
        raise ValidationError({"detail": "Seul un exercice ouvert peut être clôturé comptablement."})
    ensure_periodes(exercice)
    periodes = list(exercice.periodes_comptables.order_by("date_debut"))
    if any(p.statut == "OUVERTE" for p in periodes[:-1]):
        raise ValidationError({"detail": "Clôturez toutes les périodes de l'exercice (sauf la dernière) avant de clôturer l'exercice."})
    derniere = periodes[-1]
    if Ecriture.objects.filter(periode__exercice=exercice, statut="BROUILLON").exists():
        raise ValidationError({"detail": "Des écritures en brouillon subsistent dans l'exercice : validez-les ou supprimez-les."})
    suivant = ExerciceBudgetaire.objects.filter(date_debut__gt=exercice.date_fin).order_by("date_debut").first()
    if suivant is None:
        raise ValidationError({"detail": "Créez d'abord l'exercice suivant (Administration financière > Exercices) : les à-nouveaux y seront reportés."})
    resultat_compte = compte_param("RESULTAT")
    # 1. détermination du résultat
    lignes, produits, charges = [], ZERO, ZERO
    for r in _soldes_par_compte(exercice, (6, 7, 8)):
        solde = _d(r["d"]) - _d(r["c"])
        if solde == 0:
            continue
        compte = CompteComptable.objects.get(pk=r["compte_id"])
        lignes.append({"compte": compte, "tiers": None, "debit": -solde if solde < 0 else ZERO, "credit": solde if solde > 0 else ZERO})
        if solde > 0:
            charges += solde
        else:
            produits += -solde
    net = produits - charges
    if lignes:
        lignes.append({"compte": resultat_compte, "tiers": None, "debit": -net if net < 0 else ZERO, "credit": net if net > 0 else ZERO})
        e = creer_ecriture(user, journal=journal("OD"), date_ecriture=exercice.date_fin, libelle=f"Détermination du résultat de l'exercice {exercice.code}", lignes=lignes,
                           origine="CLOTURE", autoriser_cloture=True)
        valider_ecriture(user, e, autoriser_cloture=True)
    # 2. à-nouveaux (comptes de bilan, y compris le résultat) dans l'exercice suivant
    ensure_periodes(suivant)
    an = []
    for r in _soldes_par_compte(exercice, (1, 2, 3, 4, 5), exclure_cloture=False):
        solde = _d(r["d"]) - _d(r["c"])
        if solde == 0:
            continue
        an.append({"compte": CompteComptable.objects.get(pk=r["compte_id"]), "tiers": Tiers.objects.filter(pk=r["tiers_id"]).first() if r["tiers_id"] else None,
                   "debit": solde if solde > 0 else ZERO, "credit": -solde if solde < 0 else ZERO})
    if an:
        # on regroupe les lignes de même compte et même tiers
        reg = {}
        for l in an:
            k = (l["compte"].pk, l["tiers"].pk if l["tiers"] else None)
            reg[k] = {**l, "debit": reg.get(k, {}).get("debit", ZERO) + l["debit"], "credit": reg.get(k, {}).get("credit", ZERO) + l["credit"]}
        e = creer_ecriture(user, journal=journal("AN"), date_ecriture=suivant.date_debut, libelle=f"À-nouveaux de l'exercice {exercice.code}", lignes=list(reg.values()),
                           origine="A_NOUVEAU", source_type="A_NOUVEAU", source_id=exercice.pk, autoriser_cloture=True)
        valider_ecriture(user, e, autoriser_cloture=True)
    derniere.refresh_from_db()
    if derniere.statut == "OUVERTE":
        derniere.statut, derniere.cloturee_par, derniere.cloturee_le = "CLOTUREE", user, timezone.now()
        derniere.save(update_fields=["statut", "cloturee_par", "cloturee_le"])
    exercice.statut, exercice.date_cloture, exercice.cloture_par = "CLOS", timezone.now(), user
    exercice.save(update_fields=["statut", "date_cloture", "cloture_par"])
    return {"resultat": net, "produits": produits, "charges": charges, "a_nouveaux": len(an), "exercice_suivant": suivant.code}


# ----- Compte financier -----
RUBRIQUES_ANNEXES = [
    "Balance générale des comptes", "Grand livre", "Journal général", "Tableau d'exécution budgétaire", "Situation de trésorerie et rapprochements bancaires",
    "État des restes à recouvrer", "État des restes à payer", "Justification des comptes de tiers et de trésorerie", "Inventaire des immobilisations", "Notes explicatives",
]


def ouvrir_compte_financier(exercice):
    cf, cree = CompteFinancier.objects.get_or_create(exercice=exercice)
    if cree:
        for r in RUBRIQUES_ANNEXES:
            AnnexeCompteFinancier.objects.create(compte_financier=cf, rubrique=r)
    return cf


def compte_de_resultat(exercice):
    qs = _lignes(exercice.date_debut, exercice.date_fin, exclure_cloture=True).filter(Q(compte__numero__startswith="6") | Q(compte__numero__startswith="7") | Q(compte__numero__startswith="8"))
    charges, produits = defaultdict(lambda: ZERO), defaultdict(lambda: ZERO)
    noms = {}
    for r in qs.values("compte__numero", "compte__intitule").annotate(d=Sum("debit"), c=Sum("credit")):
        n2 = r["compte__numero"][:2]
        solde = _d(r["d"]) - _d(r["c"])
        noms.setdefault(n2, CompteComptable.objects.filter(numero=n2).values_list("intitule", flat=True).first() or r["compte__intitule"])
        (charges if solde > 0 else produits)[n2] += abs(solde)
    ch = [{"compte": k, "intitule": noms[k], "montant": v} for k, v in sorted(charges.items())]
    pr = [{"compte": k, "intitule": noms[k], "montant": v} for k, v in sorted(produits.items())]
    tc, tp = sum((x["montant"] for x in ch), ZERO), sum((x["montant"] for x in pr), ZERO)
    return {"charges": ch, "produits": pr, "total_charges": tc, "total_produits": tp, "resultat": tp - tc}


def bilan(exercice):
    qs = _lignes(exercice.date_debut, exercice.date_fin, exclure_cloture=True).filter(compte__numero__regex=r"^[1-5]")
    actif, passif, noms = defaultdict(lambda: ZERO), defaultdict(lambda: ZERO), {}
    for r in qs.values("compte__numero", "compte__intitule").annotate(d=Sum("debit"), c=Sum("credit")):
        n2 = r["compte__numero"][:2]
        solde = _d(r["d"]) - _d(r["c"])
        noms.setdefault(n2, CompteComptable.objects.filter(numero=n2).values_list("intitule", flat=True).first() or r["compte__intitule"])
        (actif if solde > 0 else passif)[n2] += abs(solde)
    cr = compte_de_resultat(exercice)
    a = [{"compte": k, "intitule": noms[k], "montant": v} for k, v in sorted(actif.items())]
    p = [{"compte": k, "intitule": noms[k], "montant": v} for k, v in sorted(passif.items())]
    if cr["resultat"]:
        p.append({"compte": "13", "intitule": "Résultat net de l'exercice (avant affectation)", "montant": cr["resultat"]})
    ta, tp = sum((x["montant"] for x in a), ZERO), sum((x["montant"] for x in p), ZERO)
    return {"actif": a, "passif": p, "total_actif": ta, "total_passif": tp, "equilibre": ta == tp}


def etats_compte_financier(exercice):
    from budget import services as bsvc
    from expenses.models import DossierDepense
    from revenue import services as rsvc
    from treasury import services as ts

    lignes = bsvc.situation_lignes(exercice)
    payer = DossierDepense.objects.filter(pris_en_charge_le__isnull=False, statut="PRIS_EN_CHARGE").select_related("fournisseur")
    return {
        "exercice": {"id": exercice.id, "code": exercice.code, "statut": exercice.statut, "du": exercice.date_debut, "au": exercice.date_fin},
        "compte_de_resultat": compte_de_resultat(exercice), "bilan": bilan(exercice), "balance": balance(exercice.date_debut, exercice.date_fin),
        "execution_budgetaire": {"lignes": lignes, "totaux": bsvc.totaux(lignes)}, "situation_tresorerie": ts.etat_tresorerie(exercice.date_debut, min(exercice.date_fin, timezone.localdate())),
        "restes_a_recouvrer": rsvc.creances(),
        "restes_a_payer": [{"numero": d.numero, "objet": d.objet, "fournisseur": d.fournisseur.raison_sociale if d.fournisseur else None, "reste": (d.montant_liquide or ZERO) - (d.montant_paye or ZERO)} for d in payer],
        "justification": justification(exercice.date_fin),
    }


def _json_safe(data):
    return json.loads(json.dumps(data, default=str))


@transaction.atomic
def arreter_compte_financier(user, exercice, observation=""):
    cf = ouvrir_compte_financier(exercice)
    if cf.statut != "EN_PREPARATION":
        raise ValidationError({"detail": "Le compte financier est déjà arrêté."})
    ensure_periodes(exercice)
    if exercice.periodes_comptables.filter(statut="OUVERTE").exists():
        raise ValidationError({"detail": "Toutes les périodes comptables de l'exercice doivent être clôturées avant l'arrêté du compte financier."})
    cf.snapshot, cf.statut, cf.arrete_par, cf.arrete_le, cf.observation = _json_safe(etats_compte_financier(exercice)), "ARRETE", user, timezone.now(), observation or ""
    cf.save()
    return cf


def transmettre_compte_financier(user, cf, destinataire, reference="", date_transmission=None, observation=""):
    from .models import TransmissionCompteFinancier

    if cf.statut not in ("ARRETE", "TRANSMIS"):
        raise ValidationError({"detail": "Le compte financier doit être arrêté avant d'être transmis."})
    if not (destinataire or "").strip():
        raise ValidationError({"destinataire": "Le destinataire est obligatoire."})
    t = TransmissionCompteFinancier.objects.create(compte_financier=cf, destinataire=destinataire, reference=reference or "", date_transmission=date_transmission or timezone.localdate(),
                                                   observation=observation or "", transmis_par=user)
    cf.statut = "TRANSMIS"
    cf.save(update_fields=["statut"])
    return t


# ----- Dépenses : justification des dossiers -----
PIECES_REQUISES = {"ACHAT": ("FACTURE", "BON_COMMANDE"), "PRESTATION": ("FACTURE",), "MISSION": (), "FONCTIONNEMENT": ()}


def controle_dossiers():
    """Contrôle des pièces des dossiers pris en charge ou transmis (service Dépenses). Pièces requises : hypothèses à valider."""
    from expenses.models import DossierDepense, PieceDossier

    libelles = dict(PieceDossier.TYPE_CHOICES)
    res = []
    for d in DossierDepense.objects.filter(statut__in=("TRANSMIS_AC", "PRIS_EN_CHARGE", "PAYE", "REJETE_AC")).select_related("fournisseur").prefetch_related("pieces"):
        presentes = {p.type_piece for p in d.pieces.all()}
        manquantes = [libelles[t] for t in PIECES_REQUISES.get(d.type_depense, ()) if t not in presentes]
        res.append({"id": d.id, "numero": d.numero, "objet": d.objet, "statut": d.statut, "statut_libelle": d.get_statut_display(), "montant": d.montant_liquide or d.montant_engage,
                    "fournisseur": d.fournisseur.raison_sociale if d.fournisseur else None, "pieces": len(presentes), "manquantes": manquantes, "conforme": not manquantes})
    return sorted(res, key=lambda r: (r["conforme"], r["numero"]))


# ----- Recouvrement : poursuites -----
def enregistrer_poursuite(user, titre, etape, observation="", jour=None):
    if etape not in dict(PoursuiteRecouvrement.ETAPE_CHOICES):
        raise ValidationError({"etape": "Étape invalide."})
    if titre.pris_en_charge_le is None:
        raise ValidationError({"detail": "Seul un titre pris en charge peut faire l'objet de poursuites."})
    if etape != "REGLE" and titre.reste_a_encaisser <= 0:
        raise ValidationError({"detail": "Ce titre est soldé : aucune poursuite n'est possible."})
    if etape == "ADMISSION_NON_VALEUR" and not (observation or "").strip():
        raise ValidationError({"observation": "Motivez la demande d'admission en non-valeur."})
    return PoursuiteRecouvrement.objects.create(titre=titre, etape=etape, observation=observation or "", date_etape=jour or timezone.localdate(), par=user)
