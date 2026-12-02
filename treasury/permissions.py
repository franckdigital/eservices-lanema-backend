from rest_framework import permissions

from budget.permissions import est_agence_comptable
from referentiels.permissions import est_encadrement_finance, est_membre_finance


def est_comptable(user):
    """Opérations de trésorerie : Agent comptable (direction ou encadrement de l'Agence comptable) ou accès complet."""
    if not (user and user.is_authenticated):
        return False
    return bool(user.is_superuser or est_agence_comptable(user) or getattr(getattr(user, "profile", None), "role", None) == "ADMIN")


def peut_prevoir(user):
    """Vision et saisie prévisionnelle : DAAF, Service financier (encadrement) ou Agence comptable."""
    return bool(est_encadrement_finance(user) or est_comptable(user))


class LectureTresorerie(permissions.BasePermission):
    """Lecture : pôle financier (DAAF, Service financier, Agence comptable). Écriture : Agent comptable."""

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return est_membre_finance(request.user)
        return est_comptable(request.user)


class PrevisionPermission(permissions.BasePermission):
    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return est_membre_finance(request.user)
        return peut_prevoir(request.user)
