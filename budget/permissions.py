from rest_framework import permissions

from core.direction_access import user_direction_code, user_tier
from referentiels.permissions import est_admin_daaf, est_encadrement_finance, est_membre_finance

ROLES_RESPONSABLES = ("DIRECTEUR", "SOUS_DIRECTEUR", "CHEF_SERVICE")


def est_responsable(user):
    """Responsable (directeur, sous-directeur, chef de service) d'une direction :
    peut soumettre les besoins budgétaires de sa direction."""
    p = getattr(user, "profile", None)
    return bool(user and user.is_authenticated and p and p.direction_id and p.role in ROLES_RESPONSABLES)


def est_agence_comptable(user):
    return user_direction_code(user) == "AC" and user_tier(user) in ("direction", "encadrement")


class BudgetLecture(permissions.BasePermission):
    """Lecture : pôle financier. Écriture : encadrement du pôle financier (DAAF, Service financier)."""

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return est_membre_finance(request.user)
        return est_encadrement_finance(request.user)


class PropositionPermission(permissions.BasePermission):
    """Les responsables de direction lisent et soumettent leurs propres besoins ;
    le pôle financier voit tout ; l'arbitrage est réservé à la DAAF (action dédiée)."""

    def has_permission(self, request, view):
        u = request.user
        if not (u and u.is_authenticated):
            return False
        if est_membre_finance(u):
            return True
        return est_responsable(u)
