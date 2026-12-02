from rest_framework import permissions

from budget.permissions import est_responsable
from referentiels.permissions import est_encadrement_finance, est_membre_finance


class MarchesLecture(permissions.BasePermission):
    """Lecture : pôle financier. Écriture : encadrement du pôle financier (DAAF, Service financier)."""

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return est_membre_finance(request.user)
        return est_encadrement_finance(request.user)


class BesoinPermission(permissions.BasePermission):
    """Les responsables de direction expriment et lisent les besoins de leur direction ; le pôle financier voit tout."""

    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and (est_membre_finance(u) or est_responsable(u)))
