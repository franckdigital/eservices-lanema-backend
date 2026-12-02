"""Lot 1 DFIR. La matrice des droits, les délais et les circuits proposés sont des hypothèses à valider avec le directeur de la DFIR."""
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core.direction_access import DIRECTION_CODE_MAP, is_full_access_user

from .models import FONCTIONS, MODULES, AffectationFonction, DroitModule, Referentiel

NOM_DFIR = next((nom for nom, code in DIRECTION_CODE_MAP.items() if code == "DFIR"), "Direction de la Formation, de l'Innovation et de la Recherche")
SERVICES_DFIR = ["Service Formation", "Service Recherche et Innovation", "Service Assistance technique"]
LIBELLES_FONCTIONS = dict(FONCTIONS)
CODES_MODULES = [m for m, _ in MODULES]


# ---------------------------------------------------------------- Fonctions et droits
def direction_dfir():
    from core.models import Direction

    return Direction.objects.filter(nom=NOM_DFIR).first()


def _profil(user):
    return getattr(user, "profile", None)


def fonctions_de(user):
    """Fonctions DFIR actives de l'utilisateur, explicites (affectations) ou implicites (rôle sur la plateforme)."""
    if not (user and user.is_authenticated and user.is_active):
        return set()
    jour = timezone.localdate()
    f = set(AffectationFonction.objects.filter(user=user, actif=True).filter(Q(date_debut__isnull=True) | Q(date_debut__lte=jour)).filter(Q(date_fin__isnull=True) | Q(date_fin__gte=jour))
            .values_list("fonction", flat=True))
    p = _profil(user)
    if user.is_superuser or (p and p.role == "ADMIN"):
        f.add("DFIR_ADMIN")
    elif is_full_access_user(user):
        f.add("DFIR_CONSULTATION_DG")
    if p and p.role == "DIRECTEUR" and p.direction_id and p.direction.nom == NOM_DFIR:
        f.add("DFIR_DIRECTEUR")
    return f


def droits_de(user):
    f = fonctions_de(user)
    res = {m: 0 for m in CODES_MODULES}
    for d in DroitModule.objects.filter(fonction__in=f):
        res[d.module] = max(res[d.module], d.niveau)
    if "DFIR_ADMIN" in f:
        res = {m: 4 for m in CODES_MODULES}
    return res


def niveau(user, module):
    return droits_de(user).get(module, 0)


def peut(user, module, minimum):
    return niveau(user, module) >= minimum


def membre_dfir(user):
    p = _profil(user)
    return bool(fonctions_de(user) or (p and p.direction_id and p.direction.nom == NOM_DFIR))


def a_la_fonction(code):
    return lambda user: code in fonctions_de(user)


def titulaires_fonction(code):
    def _t():
        ids = set(AffectationFonction.objects.filter(fonction=code, actif=True).values_list("user_id", flat=True))
        if code == "DFIR_DIRECTEUR":
            ids |= set(User.objects.filter(profile__role="DIRECTEUR", profile__direction__nom=NOM_DFIR).values_list("pk", flat=True))
        return [u for u in User.objects.filter(pk__in=ids, is_active=True) if code in fonctions_de(u)]
    return _t


def enregistrer_fonctions_workflow():
    from workflow.engine import enregistrer_fonction

    for code, _ in FONCTIONS:
        enregistrer_fonction(code, a_la_fonction(code), titulaires_fonction(code))


# ---------------------------------------------------------------- Retards de validation
def retards():
    from workflow import engine
    from workflow.models import InstanceValidation

    qs = InstanceValidation.objects.filter(statut="EN_COURS", circuit__code__startswith="DFIR_")
    out = []
    for inst, etape, jours in engine.en_retard(qs):
        resp = engine.titulaires(etape.approbateur, inst.demandeur, etape.fonction)
        out.append({"instance": inst.pk, "circuit": inst.circuit.libelle, "objet": inst.objet_ref or inst.libelle, "libelle": inst.libelle, "etape": etape.libelle, "delai_jours": etape.delai_jours,
                    "retard_jours": jours, "depuis": engine.debut_etape_courante(inst), "demandeur": inst.demandeur.get_full_name() or inst.demandeur.username,
                    "responsables": [u.get_full_name() or u.username for u in resp]})
    return sorted(out, key=lambda r: -r["retard_jours"])


# ---------------------------------------------------------------- Mise en place
NIV = {"A": 4, "V": 3, "S": 2, "L": 1, "-": 0}
# Ordre des colonnes : FORMATIONS FORMATEURS RECHERCHE INNOVATION ASSISTANCE PARTENARIATS LMS QUALITE FINANCES GED PILOTAGE ADMINISTRATION
MATRICE = {
    "DFIR_DIRECTEUR":        "VVVVVVVVVVVA",
    "DFIR_CHEF_FORMATION":   "VVLLLLVSLSL-",
    "DFIR_CHEF_RECHERCHE":   "LLVVLSLLLSL-",
    "DFIR_RESP_ASSISTANCE":  "LLLLVLLSLSL-",
    "DFIR_CHARGE_ETUDES":    "--SSSL--LS--",
    "DFIR_GESTIONNAIRE_FIN": "LLLLL---SLL-",
    "DFIR_RESP_QUALITE":     "LLLLLLLVLSL-",
    "DFIR_FORMATEUR":        "L-----S--L--",
    "DFIR_EXPERT":           "--LLL----L--",
    "DFIR_AGENT_ADMIN":      "SSLLSSLLLS--",
    "DFIR_ADMIN":            "AAAAAAAAAAAA",
    "DFIR_CONSULTATION_DG":  "LLLLLLLLLLL-",
}

REFERENTIELS = {
    "TYPE_FORMATION": ["Inter-entreprises", "Intra-entreprise", "Sur mesure", "Certifiante", "Formation interne du personnel"],
    "DOMAINE_FORMATION": ["Métrologie", "Essais et analyses de laboratoire", "Qualité et accréditation (ISO/CEI 17025)", "Hygiène, sécurité et environnement",
                          "Agroalimentaire", "Matériaux et BTP", "Énergie et électricité", "Management"],
    "CATEGORIE_PRESTATION": ["Formation", "Étude technique", "Assistance technique", "Diagnostic", "Accompagnement à l'accréditation"],
    "DOMAINE_RECHERCHE": ["Métrologie", "Chimie analytique", "Microbiologie", "Matériaux", "Environnement", "Énergie"],
    "TYPE_PROJET": ["Recherche fondamentale", "Recherche appliquée", "Étude technique", "Innovation", "Transfert de compétences"],
    "CATEGORIE_PARTENAIRE": ["Université", "Grande école", "Centre de recherche", "Laboratoire", "Entreprise", "Administration", "Organisation internationale", "Expert ou consultant"],
    "TYPE_DOCUMENT": ["Programme de formation", "Support pédagogique", "Rapport d'étude", "Rapport de recherche", "Convention", "Compte rendu de mission", "Attestation"],
    "STATUT_DOSSIER": ["Brouillon", "Soumis", "En validation", "Validé", "Rejeté", "En cours", "Clôturé", "Archivé"],
    "UNITE": ["Heure", "Jour", "Session", "Participant", "Forfait", "Mission"],
    "COMPETENCE": ["Étalonnage des masses et balances", "Métrologie des températures", "Métrologie dimensionnelle", "Métrologie électrique",
                   "Estimation des incertitudes de mesure", "Analyses physico-chimiques", "Microbiologie alimentaire", "Essais sur matériaux de construction",
                   "Exigences ISO/CEI 17025", "Audit qualité", "Ingénierie pédagogique", "Animation de formation", "Sécurité en laboratoire", "Rédaction de rapports d'étude"],
    "SECTEUR_ACTIVITE": ["Industrie", "Agroalimentaire", "BTP", "Énergie", "Mines", "Santé", "Administration", "Enseignement et recherche", "Commerce"],
}

# (code, libellé, description, [(étape, fonction, délai en jours, délégable)])
CIRCUITS = [
    ("DFIR_DEMANDE_FORMATION", "Demande de formation (DFIR)", "Analyse par le chef de service Formation, puis validation du directeur.",
     [("Analyse et faisabilité", "DFIR_CHEF_FORMATION", 3, False), ("Validation du directeur DFIR", "DFIR_DIRECTEUR", 3, True)]),
    ("DFIR_PROGRAMME", "Programme de formation sur mesure", "Validation du programme adapté par le chef de service Formation.",
     [("Validation du programme", "DFIR_CHEF_FORMATION", 5, False)]),
    ("DFIR_DEMANDE_ASSISTANCE", "Demande d'assistance technique", "Qualification par le responsable Assistance, puis validation du directeur.",
     [("Qualification et faisabilité", "DFIR_RESP_ASSISTANCE", 3, False), ("Validation du directeur DFIR", "DFIR_DIRECTEUR", 3, True)]),
    ("DFIR_MISSION", "Ordre de mission d'assistance", "Validation de l'ordre de mission.",
     [("Visa du responsable Assistance", "DFIR_RESP_ASSISTANCE", 2, False), ("Validation du directeur DFIR", "DFIR_DIRECTEUR", 2, True)]),
    ("DFIR_ETUDE", "Étude technique", "Validation de la demande d'étude.",
     [("Avis du chef de service Recherche", "DFIR_CHEF_RECHERCHE", 5, False), ("Validation du directeur DFIR", "DFIR_DIRECTEUR", 3, True)]),
    ("DFIR_PROJET_RECHERCHE", "Projet de recherche", "Validation scientifique puis validation du directeur.",
     [("Validation scientifique", "DFIR_CHEF_RECHERCHE", 7, False), ("Validation du directeur DFIR", "DFIR_DIRECTEUR", 5, True)]),
    ("DFIR_IDEE", "Idée d'innovation", "Évaluation de l'idée par le chef de service Recherche et Innovation.",
     [("Évaluation de l'idée", "DFIR_CHEF_RECHERCHE", 10, False)]),
    ("DFIR_RAPPORT", "Rapport (étude, recherche, mission)", "Validation du rapport par le directeur.",
     [("Validation du rapport", "DFIR_DIRECTEUR", 7, True)]),
    ("DFIR_RAPPORT_RECHERCHE", "Rapport de recherche ou d'étude", "Validation scientifique par le chef de service Recherche et Innovation, puis directeur.",
     [("Validation scientifique", "DFIR_CHEF_RECHERCHE", 7, False), ("Validation du directeur DFIR", "DFIR_DIRECTEUR", 5, True)]),
    ("DFIR_TARIF", "Tarif de prestation DFIR", "Proposition du service financier de la DFIR, validée par le directeur puis par la DAAF avant d'entrer au catalogue des prestations.",
     [("Validation du directeur DFIR", "DFIR_DIRECTEUR", 5, True), ("Validation de la DAAF", "DAAF", 7, False)]),
    ("DFIR_CONVENTION", "Convention de partenariat", "Validation par le directeur DFIR puis par le Directeur général.",
     [("Validation du directeur DFIR", "DFIR_DIRECTEUR", 7, True), ("Validation du Directeur général", None, 10, False)]),
]


@transaction.atomic
def mettre_en_place():
    """Services, droits, référentiels et circuits de la DFIR. Relançable : n'écrase ni les droits ni les référentiels modifiés."""
    from core.models import Direction, Service
    from workflow.models import CircuitValidation, EtapeCircuit

    rapport = {"direction": False, "services": 0, "droits": 0, "referentiels": 0, "circuits": 0}
    d = direction_dfir()
    if d is None:
        d = Direction.objects.create(nom=NOM_DFIR)
        rapport["direction"] = True
    for nom in SERVICES_DFIR:
        _, cree = Service.objects.get_or_create(nom=nom, direction=d)
        rapport["services"] += cree
    for fonction, ligne in MATRICE.items():
        for module, lettre in zip(CODES_MODULES, ligne):
            _, cree = DroitModule.objects.get_or_create(fonction=fonction, module=module, defaults={"niveau": NIV[lettre]})
            rapport["droits"] += cree
    for type_ref, valeurs in REFERENTIELS.items():
        for i, lib in enumerate(valeurs, 1):
            code = "".join(ch for ch in lib.upper().replace(" ", "_") if ch.isalnum() or ch == "_")[:40]
            _, cree = Referentiel.objects.get_or_create(type_referentiel=type_ref, code=code, defaults={"libelle": lib, "ordre": i})
            rapport["referentiels"] += cree
    for code, lib, desc, etapes in CIRCUITS:
        c, cree = CircuitValidation.objects.get_or_create(code=code, defaults={"libelle": lib, "description": desc})
        if cree:
            for i, (lib_e, fonction, delai, deleg) in enumerate(etapes, 1):
                fonction_dfir = bool(fonction and fonction.startswith("DFIR_"))  # sinon approbateur de la plateforme (DG, DAAF)
                EtapeCircuit.objects.create(circuit=c, ordre=i, libelle=lib_e, approbateur="FONCTION" if fonction_dfir else (fonction or "DG"),
                                            fonction=fonction if fonction_dfir else "", delai_jours=delai, delegable=deleg)
            rapport["circuits"] += 1
    from . import ged

    rapport["categories_ged"] = ged.mettre_en_place_categories()
    return rapport
