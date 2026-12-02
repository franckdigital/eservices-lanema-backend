from rest_framework import permissions

from referentiels.permissions import est_encadrement_finance, est_membre_finance

from . import services


class Connecte(permissions.BasePermission):
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and getattr(request.user, "profile", None))


class CatalogueEcriture(permissions.BasePermission):
    """Catalogue : lecture pour tout utilisateur rattaché à une direction (pour formuler ses demandes). Écriture : encadrement financier ou gestionnaire de magasin."""

    def has_permission(self, request, view):
        u = request.user
        if not (u and u.is_authenticated):
            return False
        if request.method in permissions.SAFE_METHODS:
            return bool(getattr(u, "profile", None))
        return est_encadrement_finance(u) or bool(services.magasins_geres(u))


class ReferentielEcriture(permissions.BasePermission):
    """Magasins et catégories : lecture pour tous ; écriture réservée à l'encadrement du pôle financier."""

    def has_permission(self, request, view):
        u = request.user
        if not (u and u.is_authenticated):
            return False
        if request.method in permissions.SAFE_METHODS:
            return bool(getattr(u, "profile", None))
        return est_encadrement_finance(u)


class AccesStock(permissions.BasePermission):
    """Stocks, documents, inventaires, états : pôle financier et gestionnaires de magasin."""

    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and (est_membre_finance(u) or services.magasins_geres(u)))
