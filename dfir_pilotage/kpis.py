"""DFIR - Lot 12 : catalogue des indicateurs de pilotage (10 catégories), calculés à partir des données des lots 2 à 11.

Chaque indicateur est calculé par les modules qui possèdent la donnée (aucune ressaisie) :
  - les indicateurs « historiques » viennent des fonctions compute_*_kpis des modules DFIR (période libre) ;
  - les indicateurs « annuels » viennent du tableau de bord de chaque module (année civile) : ils sont signalés `annuel` et, dans un rapport
    de période plus courte que l'année, ils sont calculés sur l'année de la période.
Un module en erreur ne bloque pas les autres : l'indicateur concerné vaut alors None.
"""
import logging
from datetime import date

from django.utils import timezone

log = logging.getLogger(__name__)

CATEGORIES = [("FORMATIONS", "Formations"), ("PARTICIPANTS", "Participants"), ("RESSOURCES", "Ressources pédagogiques"), ("INTERVENANTS", "Formateurs et experts"),
              ("INNOVATION", "Innovation"), ("RECHERCHE", "Recherche et études"), ("ASSISTANCE", "Assistance technique"), ("QUALITE", "Qualité"),
              ("FINANCES", "Finances"), ("PILOTAGE", "Partenariats, documents et pilotage")]
LIBELLE_CATEGORIE = dict(CATEGORIES)
UNITES = {"nb": "", "%": " %", "FCFA": " FCFA", "j": " j", "h": " h", "note": "/5"}

INDICATEURS = []


def _ajouter(categorie, code, libelle, unite, calcul, sens="haut", cumul=False, annuel=False, note=""):
    INDICATEURS.append({"code": code, "categorie": categorie, "libelle": libelle, "unite": unite, "sens": sens, "cumul": cumul, "annuel": annuel, "note": note, "calcul": calcul})


def _h(cat, source, cle, libelle, unite="nb", sens="haut", cumul=False):
    """Indicateur historique : lu dans le résultat de compute_<source>_kpis."""
    _ajouter(cat, cle, libelle, unite, lambda c, s=source, k=cle: (c.get(s) or {}).get(k), sens, cumul)


def _a(cat, code, libelle, unite, calcul, sens="haut", cumul=False, note=""):
    """Indicateur annuel : calculé à partir du tableau de bord du module."""
    _ajouter(cat, code, libelle, unite, calcul, sens, cumul, True, note)


def _g(c, source, *chemin):
    v = c.get(source) or {}
    for k in chemin:
        v = v.get(k) if isinstance(v, dict) else None
        if v is None:
            return None
    return v


def _somme(c, source, *chemin, cles):
    d = _g(c, source, *chemin) or {}
    return sum(d.get(k, 0) or 0 for k in cles)


# ----------------------------------------------------------------------------------------------- Formations
F = "FORMATIONS"
_h(F, "formations", "nombre_formations_organisees", "Formations organisées", cumul=True)
_h(F, "formations", "nombre_sessions_realisees", "Sessions réalisées", cumul=True)
_h(F, "formations", "nombre_formations_inter_entreprises", "Formations inter-entreprises", cumul=True)
_h(F, "formations", "nombre_formations_intra_entreprises", "Formations intra-entreprise", cumul=True)
_h(F, "formations", "nombre_formations_sur_mesure", "Formations sur mesure", cumul=True)
_h(F, "formations", "nombre_formations_certifiantes", "Formations certifiantes", cumul=True)
_h(F, "formations", "nombre_formations_en_ligne", "Formations en ligne", cumul=True)
_h(F, "formations", "nombre_formations_presentielles", "Formations en présentiel", cumul=True)
_h(F, "formations", "nombre_formations_hybrides", "Formations hybrides", cumul=True)
_h(F, "formations", "taux_realisation_plan_annuel", "Réalisation du plan de formation annuel", "%")
_a(F, "demandes_formation_recues", "Demandes de formation reçues", "nb", lambda c: sum((_g(c, "t_form", "demandes") or {}).values()) or 0, cumul=True)
_a(F, "inscrits_sessions", "Inscrits aux sessions", "nb", lambda c: _g(c, "t_form", "inscrits"), cumul=True)
_a(F, "documents_delivres", "Attestations et certificats délivrés", "nb", lambda c: _g(c, "t_form", "documents_delivres"), cumul=True)

# ----------------------------------------------------------------------------------------------- Participants
P = "PARTICIPANTS"
_h(P, "participants", "nombre_total_participants", "Participants formés", cumul=True)
_h(P, "participants", "nombre_nouveaux_participants", "Nouveaux participants", cumul=True)
_h(P, "participants", "nombre_entreprises_formees", "Entreprises formées", cumul=True)
_h(P, "participants", "nombre_participants_certifies", "Participants certifiés", cumul=True)
_h(P, "participants", "taux_reussite_evaluations", "Réussite aux évaluations", "%")
_h(P, "participants", "taux_assiduite", "Assiduité", "%")
_h(P, "participants", "taux_abandon", "Abandon", "%", "bas")
_h(P, "participants", "taux_satisfaction_apprenants", "Satisfaction des apprenants", "%")
_h(P, "participants", "nombre_moyen_participants_par_session", "Participants par session (moyenne)", "nb")
_h(P, "participants", "taux_fidelisation_entreprises", "Fidélisation des entreprises", "%")

# ----------------------------------------------------------------------------------------------- Ressources pédagogiques (LMS)
R = "RESSOURCES"
_h(R, "ressources", "nombre_supports_crees", "Supports pédagogiques créés", cumul=True)
_h(R, "ressources", "nombre_modules_disponibles", "Modules de cours disponibles")
_h(R, "ressources", "nombre_contenus_numeriques_produits", "Contenus numériques produits", cumul=True)
_h(R, "ressources", "taux_mise_a_jour_contenus", "Contenus mis à jour", "%")
_h(R, "ressources", "nombre_telechargements_ressources", "Téléchargements de ressources", cumul=True)
_h(R, "ressources", "taux_utilisation_plateforme_elearning", "Utilisation de la plateforme e-learning", "%")
_a(R, "ressources_en_vigueur", "Ressources en vigueur (bibliothèque)", "nb", lambda c: _g(c, "t_lms", "ressources_en_vigueur"))
_a(R, "quiz_publies", "Quiz publiés", "nb", lambda c: _g(c, "t_lms", "quiz_publies"))

# ----------------------------------------------------------------------------------------------- Formateurs et experts
I = "INTERVENANTS"
_h(I, "formateurs", "nombre_heures_formation_dispensees", "Heures de formation dispensées", "h", cumul=True)
_h(I, "formateurs", "taux_occupation_formateurs", "Occupation des formateurs", "%")
_h(I, "formateurs", "evaluation_moyenne_formateurs", "Évaluation moyenne des formateurs", "note")
_h(I, "formateurs", "taux_disponibilite_formateurs", "Disponibilité des formateurs", "%")
_h(I, "formateurs", "nombre_nouveaux_formateurs_qualifies", "Nouveaux formateurs qualifiés", cumul=True)
_a(I, "intervenants_actifs", "Formateurs et experts actifs", "nb", lambda c: _g(c, "t_intv", "intervenants"))
_a(I, "affectations_en_cours", "Affectations en cours", "nb", lambda c: _g(c, "t_intv", "affectations_en_cours"))

# ----------------------------------------------------------------------------------------------- Innovation
N = "INNOVATION"
_h(N, "innovation", "nombre_projets_lances", "Projets d'innovation lancés", cumul=True)
_h(N, "innovation", "nombre_projets_acheves", "Projets d'innovation achevés", cumul=True)
_h(N, "innovation", "taux_reussite_projets", "Réussite des projets d'innovation", "%")
_h(N, "innovation", "nombre_nouvelles_methodes", "Nouvelles méthodes et procédés", cumul=True)
_h(N, "innovation", "nombre_prototypes_realises", "Prototypes réalisés", cumul=True)
_h(N, "innovation", "nombre_innovations_mises_en_oeuvre", "Innovations mises en œuvre", cumul=True)
_h(N, "innovation", "nombre_partenariats_innovation", "Partenariats d'innovation", cumul=True)
_h(N, "innovation", "delai_moyen_realisation_projets_jours", "Délai moyen de réalisation d'un projet", "j", "bas")

# ----------------------------------------------------------------------------------------------- Recherche et études
H = "RECHERCHE"
_h(H, "recherche", "nombre_projets_recherche", "Projets de recherche", cumul=True)
_h(H, "recherche", "nombre_etudes_techniques", "Études techniques", cumul=True)
_h(H, "recherche", "nombre_etudes_entreprises", "Études pour entreprises", cumul=True)
_h(H, "recherche", "nombre_publications", "Publications scientifiques", cumul=True)
_h(H, "recherche", "nombre_rapports_valides", "Rapports validés", cumul=True)
_h(H, "recherche", "nombre_recommandations_appliquees", "Recommandations appliquées", cumul=True)
_h(H, "recherche", "nombre_collaborations", "Collaborations de recherche", cumul=True)
_h(H, "recherche", "taux_realisation_projets_recherche", "Réalisation des projets de recherche", "%")
_a(H, "etapes_en_retard", "Étapes de projets en retard", "nb", lambda c: _g(c, "t_rech", "a_traiter", "etapes_en_retard"), "bas")

# ----------------------------------------------------------------------------------------------- Assistance technique
A = "ASSISTANCE"
_h(A, "assistance", "nombre_missions", "Missions d'assistance", cumul=True)
_h(A, "assistance", "nombre_entreprises_accompagnees", "Entreprises accompagnées", cumul=True)
_h(A, "assistance", "nombre_diagnostics_realises", "Diagnostics réalisés", cumul=True)
_h(A, "assistance", "nombre_plans_amelioration", "Plans d'amélioration élaborés", cumul=True)
_h(A, "assistance", "taux_satisfaction_entreprises", "Satisfaction des entreprises", "%")
_h(A, "assistance", "temps_moyen_traitement_jours", "Délai moyen de traitement d'une demande", "j", "bas")
_a(A, "demandes_assistance_recues", "Demandes d'assistance reçues", "nb", lambda c: sum((_g(c, "t_assist", "demandes") or {}).values()) or 0, cumul=True)
_a(A, "missions_actives", "Missions en cours de traitement", "nb", lambda c: _somme(c, "t_assist", "missions", cles=("PREPARATION", "OM_VALIDATION", "PLANIFIEE", "EN_COURS", "RAPPORT", "RAPPORT_VALIDATION")))
_a(A, "actions_amelioration_en_retard", "Actions d'amélioration en retard", "nb", lambda c: _g(c, "t_assist", "actions", "en_retard"), "bas")

# ----------------------------------------------------------------------------------------------- Qualité
Q = "QUALITE"
_h(Q, "qualite", "taux_satisfaction_global_formations", "Satisfaction globale des formations", "%")
_h(Q, "qualite", "nombre_reclamations", "Réclamations reçues", "nb", "bas", True)
_h(Q, "qualite", "taux_traitement_reclamations", "Réclamations traitées", "%")
_h(Q, "qualite", "nombre_ameliorations_programmes", "Améliorations de programmes", cumul=True)
_h(Q, "qualite", "respect_calendrier_formations", "Respect du calendrier des formations", "%")
_h(Q, "qualite", "taux_conformite_referentiels_qualite", "Conformité aux référentiels qualité", "%")
_a(Q, "reclamations_ouvertes", "Réclamations ouvertes", "nb", lambda c: _g(c, "t_qual", "reclamations", "ouvertes"), "bas")
_a(Q, "non_conformites_ouvertes", "Non-conformités en cours", "nb", lambda c: _somme(c, "t_qual", "non_conformites", cles=("OUVERTE", "ANALYSEE", "ACTIONS", "A_VERIFIER")), "bas")
_a(Q, "actions_correctives_en_retard", "Actions correctives et préventives en retard", "nb", lambda c: _g(c, "t_qual", "actions_en_retard"), "bas")
_a(Q, "efficacite_actions", "Efficacité des actions vérifiées", "%",
   lambda c: round((_g(c, "t_qual", "efficacite", "efficaces") or 0) / _g(c, "t_qual", "efficacite", "verifiees") * 100, 1) if _g(c, "t_qual", "efficacite", "verifiees") else None)

# ----------------------------------------------------------------------------------------------- Finances
M = "FINANCES"
_h(M, "financiers", "chiffre_affaires_formations", "Chiffre d'affaires des formations", "FCFA", cumul=True)
_h(M, "financiers", "chiffre_affaires_assistance", "Chiffre d'affaires de l'assistance technique", "FCFA", cumul=True)
_h(M, "financiers", "chiffre_affaires_recherche", "Chiffre d'affaires de la recherche et des études", "FCFA", cumul=True)
_h(M, "financiers", "cout_moyen_formation", "Coût moyen d'une formation", "FCFA", "bas")
_h(M, "financiers", "taux_recouvrement", "Taux de recouvrement", "%")
_a(M, "marge_activites", "Marge sur les activités rattachées", "FCFA", lambda c: _g(c, "t_fin", "marge"), cumul=True)
_a(M, "reste_a_recouvrer", "Reste à recouvrer", "FCFA", lambda c: _g(c, "t_fin", "reste"), "bas")
_a(M, "recouvrement_echu", "Créances échues", "FCFA", lambda c: _g(c, "t_fin", "echu"), "bas")

# ----------------------------------------------------------------------------------------------- Partenariats, documents et pilotage
L = "PILOTAGE"
_h(L, "strategique", "indice_global_performance_dfir", "Indice global de performance de la DFIR", "%")
_h(L, "strategique", "taux_croissance_activites_formation", "Croissance de l'activité de formation (mois)", "%")
_h(L, "strategique", "taux_croissance_activites_recherche", "Croissance de l'activité de recherche (mois)", "%")
_h(L, "strategique", "taux_renouvellement_clients", "Renouvellement des clients", "%")
_a(L, "conventions_en_vigueur", "Conventions de partenariat en vigueur", "nb", lambda c: _g(c, "t_part", "conventions", "EN_VIGUEUR"))
_a(L, "collaborations_annee", "Collaborations de l'année", "nb", lambda c: _g(c, "t_part", "collaborations_annee"), cumul=True)
_a(L, "documents_dfir", "Documents de la DFIR dans la GED", "nb", lambda c: _g(c, "ged", "total"))
_a(L, "documents_archives", "Documents archivés", "nb", lambda c: _g(c, "ged", "archives"))

PAR_CODE = {i["code"]: i for i in INDICATEURS}


def _ged():
    from core.models import Document
    from dfir_socle import ged

    qs = Document.objects.filter(ged.q_dfir(), est_supprime=False)
    return {"total": qs.count(), "archives": qs.filter(statut="archive").count(), "en_validation": qs.filter(statut="en_validation").count()}


def _essayer(nom, fn, *args):
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001 - un module en erreur ne bloque pas les autres
        log.exception("Indicateurs DFIR : %s indisponible", nom)
        return {}


def contexte(debut, fin, annee):
    from dfir_assistance import services as sas
    from dfir_assistance.views import compute_assistance_kpis
    from dfir_dashboard.views import compute_strategique_kpis
    from dfir_elearning import services as sel
    from dfir_finance import services as sfi
    from dfir_finance.views import compute_financiers_kpis
    from dfir_formateurs import services as sfo
    from dfir_formateurs.views import compute_formateurs_kpis
    from dfir_formations import services as sfm
    from dfir_formations.views import compute_formations_kpis, compute_participants_kpis, compute_ressources_pedagogiques_kpis
    from dfir_innovation.views import compute_innovation_kpis
    from dfir_partenariats import services as spa
    from dfir_qualite import services as squ
    from dfir_qualite.views import compute_qualite_kpis
    from dfir_recherche import services as sre
    from dfir_recherche.views import compute_recherche_kpis

    c = {"formations": _essayer("formations", compute_formations_kpis, debut, fin), "participants": _essayer("participants", compute_participants_kpis, debut, fin),
         "ressources": _essayer("ressources", compute_ressources_pedagogiques_kpis, debut, fin), "formateurs": _essayer("formateurs", compute_formateurs_kpis, debut, fin),
         "innovation": _essayer("innovation", compute_innovation_kpis, debut, fin), "recherche": _essayer("recherche", compute_recherche_kpis, debut, fin),
         "assistance": _essayer("assistance", compute_assistance_kpis, debut, fin), "qualite": _essayer("qualite", compute_qualite_kpis, debut, fin),
         "financiers": _essayer("financiers", compute_financiers_kpis, debut, fin)}
    c["strategique"] = _essayer("strategique", compute_strategique_kpis, c["formations"], c["participants"], c["innovation"], c["recherche"], c["assistance"], debut, fin)
    c["t_form"], c["t_intv"] = _essayer("t_form", sfm.tableau_de_bord, annee), _essayer("t_intv", sfo.tableau_de_bord, annee)
    c["t_assist"], c["t_rech"] = _essayer("t_assist", sas.tableau_de_bord, annee), _essayer("t_rech", sre.tableau_de_bord, annee)
    c["t_part"], c["t_qual"] = _essayer("t_part", spa.tableau_de_bord, annee), _essayer("t_qual", squ.tableau_de_bord, annee)
    c["t_lms"], c["t_fin"] = _essayer("t_lms", sel.tableau_de_bord), _essayer("t_fin", sfi.tableau, annee)
    c["ged"] = _essayer("ged", _ged)
    return c


def _nombre(v):
    try:
        return None if v is None else round(float(v), 2)
    except (TypeError, ValueError):
        return None


def calculer(annee=None, debut=None, fin=None):
    """Valeur de chaque indicateur du catalogue pour la période (par défaut l'année civile courante)."""
    jour = timezone.localdate()
    annee = annee or (fin.year if fin else jour.year)
    debut, fin = debut or date(annee, 1, 1), fin or date(annee, 12, 31)
    c = contexte(debut, fin, annee)
    out = []
    for i in INDICATEURS:
        try:
            v = _nombre(i["calcul"](c))
        except Exception:  # noqa: BLE001
            log.exception("Indicateur %s", i["code"])
            v = None
        out.append({k: i[k] for k in ("code", "categorie", "libelle", "unite", "sens", "cumul", "annuel", "note")} | {"categorie_libelle": LIBELLE_CATEGORIE[i["categorie"]], "valeur": v})
    return {"annee": annee, "debut": debut, "fin": fin, "indicateurs": out, "evolution": (c.get("strategique") or {}).get("evolution_mensuelle_activites") or []}


def catalogue():
    return [{k: i[k] for k in ("code", "categorie", "libelle", "unite", "sens", "cumul", "annuel", "note")} | {"categorie_libelle": LIBELLE_CATEGORIE[i["categorie"]]} for i in INDICATEURS]
