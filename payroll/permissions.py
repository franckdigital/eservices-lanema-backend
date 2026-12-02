from rest_framework import permissions

from referentiels.permissions import est_encadrement_finance, est_membre_finance


class PaieAgregats(permissions.BasePermission):
    """États agrégés (par direction, par nature) : pôle financier, y compris l'Agence comptable."""

    def has_permission(self, request, view):
        return est_membre_finance(request.user)


class PaieDetail(permissions.BasePermission):
    """Données individuelles (agents, montants par agent), import et écritures : encadrement du pôle financier (DAAF, Service financier)."""

    def has_permission(self, request, view):
        return est_encadrement_finance(request.user)
