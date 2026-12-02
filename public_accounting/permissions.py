from rest_framework import permissions

from referentiels.permissions import est_membre_finance
from treasury.permissions import est_comptable


class LectureComptabilite(permissions.BasePermission):
    """Lecture : pôle financier (DAAF, Service financier, Agence comptable). Écriture : Agent comptable."""

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return est_membre_finance(request.user)
        return est_comptable(request.user)
