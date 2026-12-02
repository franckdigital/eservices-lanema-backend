"""Règles métier de la trésorerie (Lot 5)."""
import csv
import hashlib
import io
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from comptabilite_caisse.models import Caisse, MouvementCaisse
from comptabilite_tresorerie.models import CompteBancaire, MouvementBancaire, RapprochementBancaire
from referentiels.services import get_parametre

from .models import ArreteCaisse, LigneReleve, LiaisonFlux, PrevisionManuelle, Rapprochement, ReleveBancaire, VirementInterne

ZERO = Decimal("0")


def fmt(v):
    return f"{Decimal(v):,.0f} FCFA".replace(",", " ")


def _dec(v, nom="montant"):
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError, TypeError):
        raise ValidationError({nom: "Montant invalide."})
    return d


# ----- Soldes -----
def solde_compte(compte, jour=None):
    qs = compte.mouvements.all()
    if jour:
        qs = qs.filter(date_mouvement__lte=jour)
    cr = qs.filter(type_mouvement="CREDIT").aggregate(t=Sum("montant"))["t"] or ZERO
    de = qs.filter(type_mouvement="DEBIT").aggregate(t=Sum("montant"))["t"] or ZERO
    return compte.solde_initial + cr - de


def solde_caisse(caisse, jour=None):
    qs = caisse.mouvements.all()
    if jour:
        qs = qs.filter(date_mouvement__date__lte=jour)
    en = qs.filter(type_mouvement="ENTREE").aggregate(t=Sum("montant"))["t"] or ZERO
    so = qs.filter(type_mouvement="SORTIE").aggregate(t=Sum("montant"))["t"] or ZERO
    return caisse.solde_initial + en - so


def position(jour=None):
    """Position de trésorerie : soldes de tous les comptes et caisses actifs."""
    comptes = [{"id": c.id, "type": c.type_compte, "libelle": f"{c.nom_banque} - {c.intitule or c.numero_compte}", "numero": c.numero_compte, "solde": solde_compte(c, jour),
                "seuil": c.seuil_alerte, "devise": c.devise} for c in CompteBancaire.objects.filter(actif=True)]
    caisses = [{"id": c.id, "libelle": c.nom, "solde": solde_caisse(c, jour), "seuil": c.seuil_alerte, "plafond": c.plafond} for c in Caisse.objects.filter(actif=True)]
    return {"comptes": comptes, "caisses": caisses, "total_comptes": sum((c["solde"] for c in comptes), ZERO), "total_caisses": sum((c["solde"] for c in caisses), ZERO),
            "total": sum((c["solde"] for c in comptes), ZERO) + sum((c["solde"] for c in caisses), ZERO)}


# ----- Mouvements -----
@transaction.atomic
def mouvement_bancaire(user, compte, sens, montant, jour=None, libelle="", reference="", source="MANUEL"):
    montant = _dec(montant)
    if montant <= 0:
        raise ValidationError({"montant": "Le montant doit être strictement positif."})
    if sens not in ("CREDIT", "DEBIT"):
        raise ValidationError({"sens": "Sens invalide (CREDIT ou DEBIT)."})
    if not compte.actif:
        raise ValidationError({"compte": "Ce compte est inactif."})
    jour = jour or timezone.localdate()
    if jour > timezone.localdate():
        raise ValidationError({"date": "La date d'un mouvement ne peut pas être dans le futur."})
    return MouvementBancaire.objects.create(compte=compte, type_mouvement=sens, montant=montant, date_mouvement=jour, libelle=libelle or "", reference=reference or "",
                                            source=source, saisi_par=user)


@transaction.atomic
def mouvement_caisse(user, caisse, sens, montant, motif="", reference=""):
    montant = _dec(montant)
    if montant <= 0:
        raise ValidationError({"montant": "Le montant doit être strictement positif."})
    if sens not in ("ENTREE", "SORTIE"):
        raise ValidationError({"sens": "Sens invalide (ENTREE ou SORTIE)."})
    if not caisse.actif:
        raise ValidationError({"caisse": "Cette caisse est inactive."})
    solde = solde_caisse(caisse)
    if sens == "SORTIE" and montant > solde:
        raise ValidationError({"montant": f"Encaisse insuffisante : {fmt(solde)} disponibles."})
    if sens == "ENTREE" and caisse.plafond is not None and solde + montant > caisse.plafond:
        raise ValidationError({"montant": f"Le plafond de la caisse ({fmt(caisse.plafond)}) serait dépassé : effectuez un versement en banque."})
    return MouvementCaisse.objects.create(caisse=caisse, type_mouvement=sens, montant=montant, motif=motif or "", reference=reference or "", saisi_par=user)


@transaction.atomic
def virement_interne(user, montant, jour=None, motif="", compte_source=None, caisse_source=None, compte_cible=None, caisse_cible=None):
    montant = _dec(montant)
    if bool(compte_source) == bool(caisse_source) or bool(compte_cible) == bool(caisse_cible):
        raise ValidationError({"detail": "Indiquez exactement une source et une cible (compte ou caisse)."})
    if (compte_source and compte_cible and compte_source.pk == compte_cible.pk) or (caisse_source and caisse_cible and caisse_source.pk == caisse_cible.pk):
        raise ValidationError({"detail": "La source et la cible doivent être différentes."})
    jour = jour or timezone.localdate()
    libelle = motif or "Virement interne"
    if compte_source:
        mouvement_bancaire(user, compte_source, "DEBIT", montant, jour, libelle, source="VIREMENT_INTERNE")
    else:
        mouvement_caisse(user, caisse_source, "SORTIE", montant, libelle)
    if compte_cible:
        mouvement_bancaire(user, compte_cible, "CREDIT", montant, jour, libelle, source="VIREMENT_INTERNE")
    else:
        mouvement_caisse(user, caisse_cible, "ENTREE", montant, libelle)
    return VirementInterne.objects.create(montant=montant, date_virement=jour, motif=motif, compte_source=compte_source, caisse_source=caisse_source,
                                          compte_cible=compte_cible, caisse_cible=caisse_cible, cree_par=user)


@transaction.atomic
def arreter_caisse(user, caisse, solde_compte_physique, observation="", jour=None):
    theorique = solde_caisse(caisse)
    physique = _dec(solde_compte_physique, "solde_compte")
    if physique < 0:
        raise ValidationError({"solde_compte": "Le solde compté ne peut pas être négatif."})
    ecart = physique - theorique
    if ecart != 0 and not (observation or "").strip():
        raise ValidationError({"observation": "Expliquez l'écart constaté entre l'encaisse comptée et l'encaisse théorique."})
    return ArreteCaisse.objects.create(caisse=caisse, date_arrete=jour or timezone.localdate(), solde_theorique=theorique, solde_compte=physique, ecart=ecart,
                                       observation=observation or "", arrete_par=user)


# ----- Flux métier à rattacher (encaissements de recettes, paiements de dépenses) -----
def flux_a_rattacher():
    """Encaissements et paiements enregistrés dans les lots 3 et 4 mais pas encore rattachés à un compte ou une caisse."""
    from budget.models import MouvementExecution
    from revenue.models import Encaissement

    deja_e = set(LiaisonFlux.objects.filter(flux_type="ENCAISSEMENT").values_list("flux_id", flat=True))
    deja_p = set(LiaisonFlux.objects.filter(flux_type="PAIEMENT").values_list("flux_id", flat=True))
    res = []
    for e in Encaissement.objects.exclude(mode="BON_COMMANDE").exclude(pk__in=deja_e).select_related("titre", "titre__tiers"):
        res.append({"flux_type": "ENCAISSEMENT", "flux_id": e.pk, "date": e.date_encaissement, "montant": e.montant, "sens": "CREDIT", "mode": e.mode,
                    "libelle": f"Encaissement {e.numero_recu} - {e.titre.tiers.raison_sociale}", "reference": e.reference or e.titre.numero, "suggestion": "caisse" if e.mode == "ESPECES" else "compte"})
    for m in MouvementExecution.objects.filter(type_mouvement="PAIEMENT").exclude(pk__in=deja_p).select_related("ligne"):
        res.append({"flux_type": "PAIEMENT", "flux_id": m.pk, "date": m.date_mouvement, "montant": m.montant, "sens": "DEBIT", "mode": "",
                    "libelle": f"Paiement {m.reference} - {m.libelle}"[:250], "reference": m.reference, "suggestion": "compte"})
    return sorted(res, key=lambda x: x["date"], reverse=True)


@transaction.atomic
def rattacher_flux(user, flux_type, flux_id, compte=None, caisse=None):
    if bool(compte) == bool(caisse):
        raise ValidationError({"detail": "Choisissez un compte bancaire ou une caisse."})
    flux = next((f for f in flux_a_rattacher() if f["flux_type"] == flux_type and f["flux_id"] == int(flux_id)), None)
    if flux is None:
        raise ValidationError({"detail": "Ce flux est introuvable ou déjà rattaché."})
    if compte:
        m = mouvement_bancaire(user, compte, flux["sens"], flux["montant"], min(flux["date"], timezone.localdate()), flux["libelle"], flux["reference"],
                               source="ENCAISSEMENT" if flux_type == "ENCAISSEMENT" else "PAIEMENT")
        return LiaisonFlux.objects.create(flux_type=flux_type, flux_id=flux["flux_id"], mouvement_bancaire=m, created_by=user)
    m = mouvement_caisse(user, caisse, "ENTREE" if flux["sens"] == "CREDIT" else "SORTIE", flux["montant"], flux["libelle"], flux["reference"])
    return LiaisonFlux.objects.create(flux_type=flux_type, flux_id=flux["flux_id"], mouvement_caisse=m, created_by=user)


# ----- Import des relevés bancaires -----
def _parse_date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v or "").strip()
    for f in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%y", "%d.%m.%Y"):
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            continue
    raise ValueError(f"date illisible « {s} »")


def _parse_montant(v):
    if v in (None, ""):
        return ZERO
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v))
    s = re.sub(r"[\s ]", "", str(v)).replace(",", ".")
    if s in ("", "-"):
        return ZERO
    try:
        return Decimal(s)
    except InvalidOperation:
        raise ValueError(f"montant illisible « {v} »")


ALIAS = {
    "date": ("date", "date operation", "date opération", "date op", "date comptable"), "libelle": ("libelle", "libellé", "description", "intitule", "intitulé", "operation", "opération"),
    "reference": ("reference", "référence", "ref", "n piece", "n° pièce", "numero"), "debit": ("debit", "débit", "sortie", "retrait"), "credit": ("credit", "crédit", "entree", "entrée", "versement"),
    "montant": ("montant", "amount"),
}


def _norm(s):
    return re.sub(r"\s+", " ", str(s or "").strip().lower())


def lire_fichier(fichier):
    """Retourne la liste de lignes brutes (dicts) d'un relevé CSV ou Excel."""
    nom = (getattr(fichier, "name", "") or "").lower()
    contenu = fichier.read()
    if nom.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(contenu), data_only=True, read_only=True)
        rows = [list(r) for r in wb.active.iter_rows(values_only=True)]
    else:
        for enc in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                texte = contenu.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        delim = ";" if texte.count(";") >= texte.count(",") else ","
        rows = list(csv.reader(io.StringIO(texte), delimiter=delim))
    rows = [r for r in rows if any(str(c or "").strip() for c in r)]
    if len(rows) < 2:
        raise ValidationError({"fichier": "Le fichier ne contient pas de lignes exploitables."})
    entete = [_norm(c) for c in rows[0]]
    idx = {}
    for cle, alias in ALIAS.items():
        for i, h in enumerate(entete):
            if h in alias and cle not in idx:
                idx[cle] = i
    if "date" not in idx or not ({"debit", "credit"} & set(idx) or "montant" in idx):
        raise ValidationError({"fichier": "Colonnes introuvables : le fichier doit contenir au minimum « Date » et « Débit/Crédit » (ou « Montant »)."})
    return rows[1:], idx


@transaction.atomic
def importer_releve(user, compte, fichier, solde_initial=None, solde_final=None):
    lignes, idx = lire_fichier(fichier)
    releve = ReleveBancaire.objects.create(compte=compte, nom_fichier=getattr(fichier, "name", "")[:255], importe_par=user,
                                           solde_initial=_dec(solde_initial, "solde_initial") if solde_initial not in (None, "") else None,
                                           solde_final=_dec(solde_final, "solde_final") if solde_final not in (None, "") else None)
    cree, doublons, erreurs = 0, 0, []
    get = lambda row, k: row[idx[k]] if k in idx and idx[k] < len(row) else None
    dates = []
    for n, row in enumerate(lignes, start=2):
        try:
            d = _parse_date(get(row, "date"))
            if "montant" in idx and "credit" not in idx and "debit" not in idx:
                m = _parse_montant(get(row, "montant"))
                cr, de = (m, ZERO) if m >= 0 else (ZERO, -m)
            else:
                cr, de = _parse_montant(get(row, "credit")), _parse_montant(get(row, "debit"))
            if cr == 0 and de == 0:
                continue
            cr, de = abs(cr), abs(de)  # certains relevés écrivent les débits avec un signe moins
        except ValueError as e:
            erreurs.append(f"Ligne {n} : {e}")
            continue
        lib = str(get(row, "libelle") or "").strip()[:255]
        ref = str(get(row, "reference") or "").strip()[:100]
        empreinte = hashlib.sha1(f"{compte.pk}|{d}|{lib}|{ref}|{cr}|{de}".encode()).hexdigest()
        if LigneReleve.objects.filter(releve__compte=compte, empreinte=empreinte).exists():
            doublons += 1
            continue
        LigneReleve.objects.create(releve=releve, date_operation=d, libelle=lib, reference=ref, credit=cr, debit=de, empreinte=empreinte)
        dates.append(d)
        cree += 1
    if not cree:
        raise ValidationError({"fichier": "Aucune ligne importée" + (f" ({doublons} doublon(s) déjà importé(s))." if doublons else ".") + (" " + " ".join(erreurs[:3]) if erreurs else "")})
    releve.date_debut, releve.date_fin = min(dates), max(dates)
    releve.save(update_fields=["date_debut", "date_fin"])
    return releve, {"importees": cree, "doublons": doublons, "erreurs": erreurs[:10]}


# ----- Rapprochement -----
TOLERANCE_JOURS = 5


def _candidats(ligne):
    return MouvementBancaire.objects.filter(compte=ligne.releve.compte, type_mouvement=ligne.sens, montant=ligne.montant, rapproche=False,
                                            date_mouvement__range=(ligne.date_operation - timedelta(days=TOLERANCE_JOURS), ligne.date_operation + timedelta(days=TOLERANCE_JOURS)),
                                            ).exclude(lignes_releve__statut="RAPPROCHEE")


@transaction.atomic
def rapprocher_auto(releve):
    """Associe chaque ligne du relevé au mouvement comptable de même sens et de même montant, dans une fenêtre de ±5 jours,
    en privilégiant la même référence puis la date la plus proche. Un mouvement n'est associé qu'à une seule ligne."""
    pris, n = set(), 0
    for l in releve.lignes.filter(statut="A_TRAITER"):
        cands = [m for m in _candidats(l) if m.pk not in pris]
        if not cands:
            continue
        cands.sort(key=lambda m: (0 if l.reference and m.reference == l.reference else 1, abs((m.date_mouvement - l.date_operation).days), m.pk))
        m = cands[0]
        l.mouvement, l.statut = m, "RAPPROCHEE"
        l.save(update_fields=["mouvement", "statut"])
        pris.add(m.pk)
        n += 1
    return n


def lier_ligne(ligne, mouvement):
    if ligne.releve.rapprochement.statut != "EN_COURS":
        raise ValidationError({"detail": "Ce rapprochement est validé."})
    if mouvement.compte_id != ligne.releve.compte_id or mouvement.type_mouvement != ligne.sens or mouvement.montant != ligne.montant:
        raise ValidationError({"detail": "Le mouvement doit être du même compte, du même sens et du même montant que la ligne du relevé."})
    if LigneReleve.objects.filter(mouvement=mouvement, statut="RAPPROCHEE").exclude(pk=ligne.pk).exists():
        raise ValidationError({"detail": "Ce mouvement est déjà rapproché d'une autre ligne."})
    ligne.mouvement, ligne.statut = mouvement, "RAPPROCHEE"
    ligne.save(update_fields=["mouvement", "statut"])
    return ligne


def delier_ligne(ligne):
    if ligne.releve.rapprochement.statut != "EN_COURS":
        raise ValidationError({"detail": "Ce rapprochement est validé."})
    ligne.mouvement, ligne.statut = None, "A_TRAITER"
    ligne.save(update_fields=["mouvement", "statut"])
    return ligne


@transaction.atomic
def creer_mouvement_depuis_ligne(user, ligne, libelle=""):
    """Enregistre en comptabilité une opération présente sur le relevé mais absente des livres (frais bancaires, intérêts...)."""
    if ligne.releve.rapprochement.statut != "EN_COURS":
        raise ValidationError({"detail": "Ce rapprochement est validé."})
    if ligne.statut == "RAPPROCHEE":
        raise ValidationError({"detail": "Cette ligne est déjà rapprochée."})
    m = mouvement_bancaire(user, ligne.releve.compte, ligne.sens, ligne.montant, min(ligne.date_operation, timezone.localdate()), libelle or ligne.libelle, ligne.reference, source="IMPORT")
    ligne.mouvement, ligne.statut = m, "RAPPROCHEE"
    ligne.save(update_fields=["mouvement", "statut"])
    return m


def justifier_ecart(ligne, commentaire):
    if ligne.releve.rapprochement.statut != "EN_COURS":
        raise ValidationError({"detail": "Ce rapprochement est validé."})
    if not (commentaire or "").strip():
        raise ValidationError({"commentaire": "Expliquez l'écart."})
    ligne.statut, ligne.commentaire, ligne.mouvement = "ECART", commentaire, None
    ligne.save(update_fields=["statut", "commentaire", "mouvement"])
    return ligne


def ouvrir_rapprochement(releve):
    r, _ = Rapprochement.objects.get_or_create(releve=releve, defaults={"compte": releve.compte, "date_arrete": releve.date_fin or timezone.localdate()})
    return r


def situation_rapprochement(r):
    """État du rapprochement : solde du relevé, solde des livres, opérations en suspens et écart résiduel.
    écart résiduel = solde relevé - (solde livres - crédits en suspens + débits en suspens) ; il doit être nul."""
    releve = r.releve
    sb = solde_compte(r.compte, r.date_arrete)
    ids_releve = releve.lignes.filter(statut="RAPPROCHEE", mouvement__isnull=False).values("mouvement_id")
    suspens = MouvementBancaire.objects.filter(compte=r.compte, date_mouvement__lte=r.date_arrete, rapproche=False).exclude(pk__in=ids_releve)
    cr_susp = suspens.filter(type_mouvement="CREDIT").aggregate(t=Sum("montant"))["t"] or ZERO
    de_susp = suspens.filter(type_mouvement="DEBIT").aggregate(t=Sum("montant"))["t"] or ZERO
    lignes = releve.lignes.all()
    en_ecart = lignes.filter(statut="ECART")
    ecart_cr = en_ecart.aggregate(t=Sum("credit"))["t"] or ZERO
    ecart_de = en_ecart.aggregate(t=Sum("debit"))["t"] or ZERO
    sr = releve.solde_final
    attendu = sb - cr_susp + de_susp + ecart_cr - ecart_de
    residuel = (sr - attendu) if sr is not None else None
    return {"solde_releve": sr, "solde_comptable": sb, "credits_en_suspens": cr_susp, "debits_en_suspens": de_susp, "ecarts_justifies": ecart_cr - ecart_de,
            "ecart": (sr - sb) if sr is not None else None, "ecart_residuel": residuel, "lignes_a_traiter": lignes.filter(statut="A_TRAITER").count(),
            "lignes_rapprochees": lignes.filter(statut="RAPPROCHEE").count(), "lignes_ecart": en_ecart.count(), "suspens": list(suspens[:50])}


@transaction.atomic
def valider_rapprochement(user, r, commentaire="", avec_ecart=False):
    if r.statut != "EN_COURS":
        raise ValidationError({"detail": "Ce rapprochement est déjà validé."})
    if r.releve.solde_final is None:
        raise ValidationError({"detail": "Renseignez le solde final du relevé pour valider le rapprochement."})
    s = situation_rapprochement(r)
    if s["lignes_a_traiter"]:
        raise ValidationError({"detail": f"{s['lignes_a_traiter']} ligne(s) du relevé restent à traiter (rapprocher, enregistrer ou justifier l'écart)."})
    if s["ecart_residuel"] != 0 and not avec_ecart:
        raise ValidationError({"detail": f"Écart résiduel de {fmt(s['ecart_residuel'])} : vérifiez les soldes ou validez avec écart en motivant."})
    if avec_ecart and s["ecart_residuel"] != 0 and not (commentaire or "").strip():
        raise ValidationError({"commentaire": "Un commentaire est obligatoire pour valider avec un écart."})
    ids = list(r.releve.lignes.filter(statut="RAPPROCHEE").exclude(mouvement__isnull=True).values_list("mouvement_id", flat=True))
    MouvementBancaire.objects.filter(pk__in=ids).update(rapproche=True)
    r.solde_releve, r.solde_comptable, r.ecart, r.ecart_residuel = s["solde_releve"], s["solde_comptable"], s["ecart"], s["ecart_residuel"]
    r.statut = "VALIDE" if s["ecart_residuel"] == 0 else "VALIDE_AVEC_ECART"
    r.commentaire, r.valide_par, r.valide_le = commentaire or "", user, timezone.now()
    r.save()
    RapprochementBancaire.objects.create(compte=r.compte, solde_releve=r.solde_releve, solde_comptable=r.solde_comptable, ecart=r.ecart, valide=True)  # KPI comptabilité existants
    return r


# ----- Prévisions et échéanciers -----
def echeancier(du, au):
    """Encaissements et décaissements attendus entre `du` et `au` (échéanciers calculés + prévisions manuelles)."""
    from expenses.models import DepenseRecurrente, DossierDepense
    from expenses.services import _avancer
    from revenue.models import TitreRecette
    from revenue.services import ACTIFS

    aujourdhui = timezone.localdate()
    delai_retard = int(get_parametre("delai_recouvrement_retard_jours", 30))
    delai_dec = int(get_parametre("delai_decaissement_jours", 15))
    delai_prob = int(get_parametre("prevision_engagements_jours", 45))
    items = []
    # échéancier des recettes : reste à encaisser des titres à leur échéance ; les titres échus sont attendus sous `delai_retard` jours
    for t in TitreRecette.objects.filter(statut__in=ACTIFS).select_related("tiers"):
        reste = t.reste_a_encaisser
        if reste <= 0 or not t.date_echeance:
            continue
        jour = t.date_echeance if t.date_echeance >= aujourdhui else aujourdhui + timedelta(days=delai_retard)
        items.append({"sens": "ENCAISSEMENT", "date": jour, "montant": reste, "libelle": f"{t.numero} - {t.tiers.raison_sociale}", "origine": "TITRE", "certitude": "ECHU" if t.date_echeance < aujourdhui else "ATTENDU"})
    # échéancier des paiements : dossiers ordonnancés non soldés (payables sous `delai_dec` jours après l'ordonnancement)
    for d in DossierDepense.objects.filter(statut__in=("ORDONNANCE", "TRANSMIS_AC", "PRIS_EN_CHARGE", "REJETE_AC")).select_related("fournisseur"):
        reste = (d.montant_ordonnance or ZERO) - (d.montant_paye or ZERO)
        if reste > 0:
            jour = max((d.ordonnance_le or aujourdhui) + timedelta(days=delai_dec), aujourdhui)
            items.append({"sens": "DECAISSEMENT", "date": jour, "montant": reste, "libelle": f"{d.numero} - {d.objet}"[:120], "origine": "DEPENSE", "certitude": "ORDONNANCE"})
    # dépenses engagées mais pas encore ordonnancées : décaissement probable
    for d in DossierDepense.objects.filter(statut__in=("ENGAGE", "COMMANDE", "SERVICE_FAIT", "LIQUIDE", "EN_ORDONNANCEMENT")):
        base = d.montant_liquide or d.montant_engage or ZERO
        if base > 0:
            ref = d.date_livraison_prevue or d.engage_le or aujourdhui
            items.append({"sens": "DECAISSEMENT", "date": max(ref + timedelta(days=delai_prob), aujourdhui), "montant": base, "libelle": f"{d.numero} - {d.objet}"[:120], "origine": "DEPENSE", "certitude": "PROBABLE"})
    # dépenses récurrentes
    for r in DepenseRecurrente.objects.filter(actif=True):
        echeance = r.prochaine_echeance
        while echeance <= au:
            if echeance >= du:
                items.append({"sens": "DECAISSEMENT", "date": max(echeance, aujourdhui), "montant": r.montant, "libelle": f"{r.libelle} (récurrente)", "origine": "RECURRENTE", "certitude": "RECURRENT"})
            echeance = _avancer(echeance, r.periodicite)
    for p in PrevisionManuelle.objects.filter(statut="PREVU"):
        items.append({"sens": p.sens, "date": max(p.date_prevue, aujourdhui) if p.date_prevue < aujourdhui else p.date_prevue, "montant": p.montant, "libelle": p.libelle, "origine": "MANUEL",
                      "certitude": "PREVU", "id": p.pk})
    return sorted([i for i in items if du <= i["date"] <= au], key=lambda i: (i["date"], i["sens"]))


def seuil_minimum():
    return Decimal(str(get_parametre("seuil_tresorerie_minimum", 0)))


def projection(horizon_jours=None, pas_jours=7):
    """Projection du solde de trésorerie par période (par défaut hebdomadaire sur 90 jours)."""
    horizon = int(horizon_jours or get_parametre("tresorerie_horizon_jours", 90))
    aujourdhui = timezone.localdate()
    fin = aujourdhui + timedelta(days=horizon)
    items = echeancier(aujourdhui, fin)
    solde = position()["total"]
    seuil = seuil_minimum()
    periodes, courant, premier_manque, plus_bas = [], aujourdhui, None, (solde, aujourdhui)
    while courant < fin:
        limite = min(courant + timedelta(days=pas_jours - 1), fin)
        enc = sum((i["montant"] for i in items if i["sens"] == "ENCAISSEMENT" and courant <= i["date"] <= limite), ZERO)
        dec = sum((i["montant"] for i in items if i["sens"] == "DECAISSEMENT" and courant <= i["date"] <= limite), ZERO)
        ouverture = solde
        solde = solde + enc - dec
        periodes.append({"debut": courant, "fin": limite, "ouverture": ouverture, "encaissements": enc, "decaissements": dec, "cloture": solde})
        if solde < seuil and premier_manque is None:
            premier_manque = limite
        if solde < plus_bas[0]:
            plus_bas = (solde, limite)
        courant = limite + timedelta(days=1)
    besoin = max(seuil - plus_bas[0], ZERO)
    return {"solde_initial": position()["total"], "seuil": seuil, "periodes": periodes, "solde_minimum": plus_bas[0], "date_solde_minimum": plus_bas[1], "premier_manque": premier_manque,
            "besoin_de_financement": besoin, "total_encaissements": sum((p["encaissements"] for p in periodes), ZERO), "total_decaissements": sum((p["decaissements"] for p in periodes), ZERO),
            "echeancier": items}


# ----- Alertes -----
def alertes():
    res, aujourdhui = [], timezone.localdate()
    pos = position()
    seuil = seuil_minimum()
    for c in pos["comptes"]:
        s = c["seuil"] if c["seuil"] is not None else seuil
        if c["solde"] < 0:
            res.append({"niveau": "critique", "titre": f"Compte {c['libelle']} à découvert : {fmt(c['solde'])}", "lien": "/daaf/tresorerie#comptes"})
        elif s and c["solde"] < s:
            res.append({"niveau": "attention", "titre": f"Solde de {c['libelle']} sous le seuil d'alerte ({fmt(c['solde'])} pour {fmt(s)})", "lien": "/daaf/tresorerie#comptes"})
    for c in pos["caisses"]:
        if c["plafond"] is not None and c["solde"] > c["plafond"]:
            res.append({"niveau": "attention", "titre": f"Encaisse de {c['libelle']} au-dessus du plafond ({fmt(c['solde'])} pour {fmt(c['plafond'])}) : versement en banque à faire", "lien": "/daaf/tresorerie#caisses"})
        elif c["seuil"] is not None and c["solde"] < c["seuil"]:
            res.append({"niveau": "info", "titre": f"Encaisse de {c['libelle']} basse ({fmt(c['solde'])}) : approvisionnement à prévoir", "lien": "/daaf/tresorerie#caisses"})
    if seuil > 0 and pos["total"] < seuil:
        res.append({"niveau": "critique", "titre": f"Trésorerie globale ({fmt(pos['total'])}) sous le seuil minimum ({fmt(seuil)})", "lien": "/daaf/tresorerie#previsions"})
    pj = projection()
    if pj["premier_manque"]:
        res.append({"niveau": "critique" if pj["premier_manque"] <= aujourdhui + timedelta(days=30) else "attention",
                    "titre": f"Besoin de financement prévu : {fmt(pj['besoin_de_financement'])} (point bas le {pj['date_solde_minimum']:%d/%m/%Y})", "lien": "/daaf/tresorerie#previsions"})
    anciens = MouvementBancaire.objects.filter(rapproche=False, date_mouvement__lt=aujourdhui - timedelta(days=30)).count()
    if anciens:
        res.append({"niveau": "attention", "titre": f"{anciens} mouvement(s) bancaire(s) non rapproché(s) depuis plus de 30 jours", "lien": "/daaf/tresorerie#rapprochement"})
    for c in CompteBancaire.objects.filter(actif=True, type_compte__in=("BANQUE", "TRESOR")):
        dernier = c.releves.order_by("-date_fin").first()
        if c.mouvements.exists() and (dernier is None or (dernier.date_fin and dernier.date_fin < aujourdhui - timedelta(days=45))):
            res.append({"niveau": "info", "titre": f"Aucun relevé récent importé pour {c.nom_banque} ({c.numero_compte})", "lien": "/daaf/tresorerie#rapprochement"})
    n = len(flux_a_rattacher())
    if n:
        res.append({"niveau": "attention", "titre": f"{n} encaissement(s) ou paiement(s) à rattacher à un compte ou une caisse", "lien": "/daaf/tresorerie#mouvements"})
    ordre = {"critique": 0, "attention": 1, "info": 2}
    return sorted(res, key=lambda a: ordre[a["niveau"]])


# ----- États de trésorerie -----
def etat_tresorerie(du, au):
    """Tableau des flux par compte et par caisse sur la période, avec soldes d'ouverture et de clôture."""
    veille = du - timedelta(days=1)
    lignes = []
    for c in CompteBancaire.objects.filter(actif=True):
        mv = c.mouvements.filter(date_mouvement__range=(du, au))
        enc = mv.filter(type_mouvement="CREDIT").aggregate(t=Sum("montant"))["t"] or ZERO
        dec = mv.filter(type_mouvement="DEBIT").aggregate(t=Sum("montant"))["t"] or ZERO
        lignes.append({"type": "Compte", "libelle": f"{c.nom_banque} - {c.numero_compte}", "ouverture": solde_compte(c, veille), "encaissements": enc, "decaissements": dec, "cloture": solde_compte(c, au)})
    for c in Caisse.objects.filter(actif=True):
        mv = c.mouvements.filter(date_mouvement__date__range=(du, au))
        enc = mv.filter(type_mouvement="ENTREE").aggregate(t=Sum("montant"))["t"] or ZERO
        dec = mv.filter(type_mouvement="SORTIE").aggregate(t=Sum("montant"))["t"] or ZERO
        lignes.append({"type": "Caisse", "libelle": c.nom, "ouverture": solde_caisse(c, veille), "encaissements": enc, "decaissements": dec, "cloture": solde_caisse(c, au)})
    total = {k: sum((l[k] for l in lignes), ZERO) for k in ("ouverture", "encaissements", "decaissements", "cloture")}
    origine = defaultdict(lambda: [ZERO, ZERO])
    for m in MouvementBancaire.objects.filter(date_mouvement__range=(du, au)):
        origine[m.source][0 if m.type_mouvement == "CREDIT" else 1] += m.montant
    libelles = {"MANUEL": "Saisies manuelles", "ENCAISSEMENT": "Encaissements de recettes", "PAIEMENT": "Paiements de dépenses", "IMPORT": "Opérations issues des relevés", "VIREMENT_INTERNE": "Virements internes"}
    par_origine = [{"origine": libelles.get(k, k), "encaissements": v[0], "decaissements": v[1]} for k, v in origine.items()]
    return {"du": du, "au": au, "lignes": lignes, "total": total, "par_origine": par_origine}
