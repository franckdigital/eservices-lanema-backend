"""Catalogue des permissions du portail staff labo (/app) et matrice de
droits par defaut par role (ClientProfile.role).

Le catalogue est statique (code, libelle, module) : les permissions
elles-memes ne sont pas creees/supprimees depuis l'UI, seul leur octroi par
role l'est (cf. clients.models.LaboRolePermission, ecran Administration >
Permissions)."""

PERMISSION_CATALOG = [
    ("dashboard.view", "Voir le tableau de bord", "Tableau de bord"),

    ("clients.view", "Voir les clients", "Clients"),
    ("clients.manage", "Gerer les clients", "Clients"),

    ("echantillons.view", "Voir les echantillons", "Echantillons"),
    ("echantillons.manage", "Gerer les echantillons", "Echantillons"),

    ("essais.view", "Voir les essais", "Essais"),
    ("essais.manage", "Gerer les essais", "Essais"),

    ("metrologie.view", "Voir la metrologie", "Metrologie"),
    ("metrologie.manage", "Gerer la metrologie", "Metrologie"),

    ("facturation.view", "Voir la facturation", "Facturation"),
    ("facturation.manage", "Gerer la facturation", "Facturation"),
    ("facturation.valider_paiement", "Valider un paiement recu", "Facturation"),
    ("facturation.encaisser", "Encaisser un paiement au guichet (caisse)", "Facturation"),
    ("facturation.valider_responsable", "Signer en tant que responsable labo (devis/bon de commande/facture)", "Facturation"),

    ("qualite.view", "Voir la qualite", "Qualite"),
    ("qualite.manage", "Gerer la qualite", "Qualite"),

    ("referentiels.view", "Voir les referentiels et methodes d'analyse", "Referentiels"),
    ("referentiels.manage", "Gerer les referentiels et methodes d'analyse", "Referentiels"),
    ("referentiels.valider", "Valider les methodes et limites (responsable scientifique)", "Referentiels"),

    ("resultats.verifier", "Verifier les resultats d'analyse (chef de service)", "Resultats et rapports"),
    ("resultats.valider", "Valider les resultats d'analyse (sous-directeur)", "Resultats et rapports"),
    ("rapports.editer", "Editer la page de garde et envoyer les rapports d'essai", "Resultats et rapports"),

    ("stock.view", "Voir le stock", "Stock"),
    ("stock.manage", "Gerer le stock", "Stock"),

    ("reporting.view", "Voir le reporting", "Reporting"),
    ("notifications.view", "Voir les notifications", "Notifications"),

    ("admin.users", "Administrer les utilisateurs", "Administration"),
    ("admin.proformas", "Administrer les devis", "Administration"),
    ("admin.bons_commande", "Administrer les bons de commande", "Administration"),
    ("admin.analyses", "Administrer les demandes d'analyse", "Administration"),
    ("admin.permissions", "Administrer les permissions", "Administration"),
    ("admin.vitrine", "Administrer la vitrine du site", "Administration"),
]

PERMISSION_CODES = [code for code, _label, _module in PERMISSION_CATALOG]

# Matrice de droits par defaut, appliquee a la premiere migration puis
# librement modifiable ensuite depuis l'ecran Administration > Permissions.
DEFAULT_ROLE_PERMISSIONS = {
    "ADMIN": list(PERMISSION_CODES),  # toujours tout, cf. user_permission_codes
    "GESTIONNAIRE": [
        "dashboard.view",
        "clients.view", "clients.manage",
        "echantillons.view", "echantillons.manage",
        "essais.view", "essais.manage",
        "metrologie.view", "metrologie.manage",
        "facturation.view", "facturation.manage",
        "facturation.valider_paiement", "facturation.valider_responsable", "facturation.encaisser",
        "qualite.view", "qualite.manage",
        "referentiels.view", "referentiels.manage", "referentiels.valider",
        "resultats.verifier", "rapports.editer",
        "stock.view", "stock.manage",
        "reporting.view",
        "notifications.view",
    ],
    "TECHNICIEN": [
        "dashboard.view",
        "echantillons.view", "echantillons.manage",
        "essais.view", "essais.manage",
        "metrologie.view",
        "qualite.view",
        "referentiels.view",
        "notifications.view",
    ],
    "COMPTABLE": [
        # Role « Facturation » : uniquement les ecrans de facturation (factures, caisse, devis, bons de
        # commande) et les notifications ; arrivee sur /app/facturation (cf. migration 0014).
        "facturation.view", "facturation.manage",
        "facturation.valider_paiement", "facturation.encaisser",
        "admin.proformas", "admin.bons_commande",
        "notifications.view",
    ],
    "RECEPTION": [
        # Service reception : signature "bon pour accord" des devis, reception
        # des echantillons/equipements et transmission au laboratoire (cf.
        # pages/app/StaffReception.js) — perimetre volontairement restreint,
        # sans acces a la facturation, au stock ni a l'administration.
        "dashboard.view",
        "clients.view",
        "echantillons.view", "echantillons.manage",
        "qualite.view",
        "referentiels.view",
        "rapports.editer",
        "notifications.view",
    ],
    "SOUS_DIRECTEUR": [
        # Verifie et valide les resultats transmis par les chefs de service, puis transmet le rapport pour edition de la page de garde.
        "dashboard.view",
        "clients.view",
        "echantillons.view",
        "essais.view",
        "qualite.view",
        "referentiels.view", "referentiels.valider",
        "resultats.valider",
        "reporting.view",
        "notifications.view",
    ],
    "SECRETAIRE": [
        # Edite la page de garde des rapports d'essai valides et les envoie au client.
        "dashboard.view",
        "clients.view",
        "echantillons.view",
        "rapports.editer",
        "notifications.view",
    ],
}


def user_has_permission(user, code):
    """Vrai si `user` (compte labo, clients.ClientProfile) a la permission
    `code` accordee : role ADMIN toujours autorise, sinon lookup dans la
    matrice LaboRolePermission (Administration > Permissions). Reutilisable
    depuis n'importe quelle app (facturation, qualite...) sans dependance
    circulaire, tant que l'import de LaboRolePermission reste local a la
    fonction."""
    from .models import LaboRolePermission

    profile = getattr(user, "client_profile", None)
    role = getattr(profile, "role", None)
    if role is None:
        return False
    if role == "ADMIN":
        return True
    return LaboRolePermission.objects.filter(
        role=role, permission_code=code, is_granted=True
    ).exists()
