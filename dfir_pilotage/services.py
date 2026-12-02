"""DFIR - Lot 12 : profils de tableaux de bord, objectifs annuels (prévu / réalisé), droits de pilotage."""
from datetime import date
from decimal import Decimal

from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from core.direction_access import is_full_access_user
from dfir_socle import services as socle

from . import kpis
from .models import ObjectifAnnuel

MODULE = "PILOTAGE"
SEUIL_BONNE_VOIE = Decimal("0.9")  # hypothèse à valider : en dessous de 90 % du rythme attendu, un objectif est « à risque »

# Profil -> (libellé, catégories d'indicateurs). La Direction générale et le directeur voient tout.
PROFILS = {
    "directeur": ("Directeur de la DFIR", [c for c, _ in kpis.CATEGORIES]),
    "dg": ("Direction générale", [c for c, _ in kpis.CATEGORIES]),
    "chef_formation": ("Chef du service Formation", ["FORMATIONS", "PARTICIPANTS", "RESSOURCES", "INTERVENANTS", "QUALITE"]),
    "chef_recherche": ("Chef du service Recherche et Innovation", ["RECHERCHE", "INNOVATION", "PILOTAGE"]),
    "resp_assistance": ("Responsable de l'assistance technique", ["ASSISTANCE", "QUALITE"]),
    "resp_qualite": ("Responsable qualité", ["QUALITE", "PARTICIPANTS"]),
    "gestionnaire_financier": ("Gestionnaire financier", ["FINANCES"]),
    "formateur": ("Formateur ou expert", []),
}
FONCTION_PROFIL = {"DFIR_DIRECTEUR": "directeur", "DFIR_CHEF_FORMATION": "chef_formation", "DFIR_CHEF_RECHERCHE": "chef_recherche", "DFIR_RESP_ASSISTANCE": "resp_assistance",
                   "DFIR_RESP_QUALITE": "resp_qualite", "DFIR_GESTIONNAIRE_FIN": "gestionnaire_financier", "DFIR_FORMATEUR": "formateur", "DFIR_EXPERT": "formateur"}
SERVICES = {"Service Formation": ["FORMATIONS", "PARTICIPANTS", "RESSOURCES", "INTERVENANTS"], "Service Recherche et Innovation": ["RECHERCHE", "INNOVATION"],
            "Service Assistance technique": ["ASSISTANCE"]}


def niveau(user):
    return socle.niveau(user, MODULE) if socle.membre_dfir(user) else 0


def direction_generale(user):
    return bool(user and user.is_authenticated and is_full_access_user(user))


def profils_de(user):
    """Profils de tableau de bord accessibles à l'utilisateur, le plus large d'abord."""
    if direction_generale(user):
        return ["dg", "directeur"] + [p for p in PROFILS if p not in ("dg", "directeur", "formateur")]
    out = []
    for f in socle.fonctions_de(user):
        p = FONCTION_PROFIL.get(f)
        if p and p not in out and (p == "formateur" or niveau(user) >= 1):
            out.append(p)
    ordre = list(PROFILS)
    return sorted(out, key=ordre.index)


def exiger_lecture(user):
    if not (direction_generale(user) or niveau(user) >= 1 or profils_de(user)):
        raise PermissionDenied("Droits insuffisants sur le pilotage de la DFIR.")


def exiger_validation(user):
    if not (direction_generale(user) or niveau(user) >= 3):
        raise PermissionDenied("Seul le directeur de la DFIR (ou la Direction générale) arrête les objectifs et gère les accès externes.")


def exiger_profil(user, profil):
    if profil not in PROFILS:
        raise ValidationError({"profil": "Profil inconnu."})
    if profil not in profils_de(user):
        raise PermissionDenied("Ce tableau de bord n'est pas accessible avec vos fonctions.")


def tableau(user, profil, annee=None):
    """Tableau de bord d'un profil : les indicateurs de ses catégories, les objectifs de l'année et l'évolution mensuelle."""
    exiger_profil(user, profil)
    libelle, cats = PROFILS[profil]
    if profil == "formateur":
        return _tableau_formateur(user, annee, libelle)
    res = kpis.calculer(annee)
    indicateurs = [i for i in res["indicateurs"] if i["categorie"] in cats]
    codes = {i["code"] for i in indicateurs}
    suivi = [o for o in suivi_objectifs(res["annee"], res["indicateurs"]) if o["indicateur"] in codes]
    return {"profil": profil, "libelle": libelle, "annee": res["annee"], "categories": [{"code": c, "libelle": kpis.LIBELLE_CATEGORIE[c]} for c in cats],
            "indicateurs": indicateurs, "objectifs": suivi, "evolution": res["evolution"], "genere_le": timezone.now()}


def _tableau_formateur(user, annee, libelle):
    from dfir_formateurs.models import FormateurDFIR
    from dfir_formateurs import services as sfo

    annee = annee or timezone.localdate().year
    f = FormateurDFIR.objects.filter(user=user).first()
    if f is None:
        return {"profil": "formateur", "libelle": libelle, "annee": annee, "categories": [], "indicateurs": [], "objectifs": [], "evolution": [], "formateur": None,
                "genere_le": timezone.now()}
    st = sfo.statistiques(f, annee)
    ind = [("sessions_animees", "Sessions animées", "nb", st["sessions"]), ("autres_interventions", "Autres interventions (missions, études)", "nb", st["autres_interventions"]),
           ("heures_realisees", "Heures réalisées", "h", st["heures_realisees"]), ("note_participants", "Note des participants", "note", st["note_participants"]),
           ("note_responsables", "Note des responsables", "note", st["note_responsables"]), ("avis_participants", "Avis de participants", "nb", st["nombre_avis_participants"])]
    return {"profil": "formateur", "libelle": libelle, "annee": annee, "categories": [{"code": "INTERVENANTS", "libelle": "Mon activité"}], "objectifs": [], "evolution": [],
            "formateur": f.nom_complet, "genere_le": timezone.now(),
            "indicateurs": [{"code": c, "categorie": "INTERVENANTS", "categorie_libelle": "Mon activité", "libelle": l, "unite": u, "sens": "haut", "cumul": True, "annuel": True, "note": "",
                             "valeur": float(v) if v is not None else None} for c, l, u, v in ind]}


# ---------------------------------------------------------------------------- Objectifs annuels
def _prorata(annee, jour=None):
    jour = jour or timezone.localdate()
    if annee > jour.year:
        return Decimal(0)
    if annee < jour.year:
        return Decimal(1)
    debut = date(annee, 1, 1)
    return Decimal((jour - debut).days + 1) / Decimal((date(annee, 12, 31) - debut).days + 1)


def evaluer(o, realise, annee, jour=None):
    """Compare le réalisé à l'objectif. Un indicateur cumulatif (nombre, montant) est comparé au rythme attendu à la date du jour ; un taux ou une moyenne, à la cible."""
    ind = kpis.PAR_CODE[o.indicateur]
    cible, haut = Decimal(o.cible), ind["sens"] == "haut"
    jour = jour or timezone.localdate()
    r = Decimal(str(realise)) if realise is not None else None
    p = _prorata(annee, jour)
    attendu = (cible * p) if ind["cumul"] else cible
    res = {"id": o.pk, "annee": o.annee, "indicateur": o.indicateur, "libelle": ind["libelle"], "categorie": ind["categorie"], "unite": ind["unite"], "sens": ind["sens"],
           "cumul": ind["cumul"], "cible": cible, "attendu": round(attendu, 2), "realise": r, "commentaire": o.commentaire,
           "taux_atteinte": round(float(r / cible * 100), 1) if (r is not None and cible) else None, "ecart": round(r - cible, 2) if r is not None else None}
    termine = annee < jour.year
    if annee > jour.year:
        statut = "A_VENIR"
    elif r is None:
        statut = "NON_CALCULE"
    elif haut:
        statut = "ATTEINT" if r >= cible else ("NON_ATTEINT" if termine else ("EN_BONNE_VOIE" if r >= attendu * SEUIL_BONNE_VOIE else "A_RISQUE"))
    else:
        statut = "ATTEINT" if (termine and r <= cible) else ("NON_ATTEINT" if termine else ("EN_BONNE_VOIE" if r * SEUIL_BONNE_VOIE <= attendu else "A_RISQUE"))
        if not termine and not ind["cumul"] and r <= cible:
            statut = "ATTEINT"
    res["statut"] = statut
    return res


def suivi_objectifs(annee, indicateurs=None):
    """Suivi prévu / réalisé des objectifs de l'année ; `indicateurs` : valeurs déjà calculées (évite un second calcul)."""
    objectifs = list(ObjectifAnnuel.objects.filter(annee=annee))
    if not objectifs:
        return []
    valeurs = {i["code"]: i["valeur"] for i in (indicateurs if indicateurs is not None else kpis.calculer(annee)["indicateurs"])}
    return [evaluer(o, valeurs.get(o.indicateur), annee) for o in objectifs if o.indicateur in kpis.PAR_CODE]


def definir_objectif(user, annee, indicateur, cible, commentaire=""):
    exiger_validation(user)
    if indicateur not in kpis.PAR_CODE:
        raise ValidationError({"indicateur": "Indicateur inconnu du catalogue."})
    try:
        cible = Decimal(str(cible))
    except Exception:
        raise ValidationError({"cible": "Valeur cible invalide."})
    if cible <= 0:
        raise ValidationError({"cible": "La cible doit être strictement positive."})
    if not (2000 <= int(annee) <= 2100):
        raise ValidationError({"annee": "Année invalide."})
    o, _ = ObjectifAnnuel.objects.update_or_create(annee=int(annee), indicateur=indicateur, defaults={"cible": cible, "commentaire": (commentaire or "")[:255], "cree_par": user})
    return o


# ---------------------------------------------------------------------------- Périodes
def periode(periodicite, annee, numero=None):
    """Bornes (début, fin) et libellé d'une période mensuelle, trimestrielle, semestrielle ou annuelle."""
    annee = int(annee)
    n = int(numero or 1)
    if periodicite not in ("mensuel", "trimestriel", "semestriel", "annuel"):
        raise ValidationError({"periodicite": "Périodicité inconnue (mensuel, trimestriel, semestriel, annuel)."})
    from datetime import timedelta

    pas, maxi = {"mensuel": (1, 12), "trimestriel": (3, 4), "semestriel": (6, 2), "annuel": (12, 1)}[periodicite]
    if not (1 <= n <= maxi):
        raise ValidationError({"periode": f"Numéro de période invalide (1 à {maxi})."})
    m1 = (n - 1) * pas + 1
    m2 = m1 + pas
    debut = date(annee, m1, 1)
    fin = (date(annee + 1, 1, 1) if m2 > 12 else date(annee, m2, 1)) - timedelta(days=1)
    noms = {"mensuel": f"{['janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août', 'septembre', 'octobre', 'novembre', 'décembre'][n - 1]} {annee}",
            "trimestriel": f"{n}{'er' if n == 1 else 'e'} trimestre {annee}", "semestriel": f"{n}{'er' if n == 1 else 'e'} semestre {annee}", "annuel": f"Année {annee}"}
    return debut, fin, noms[periodicite]
