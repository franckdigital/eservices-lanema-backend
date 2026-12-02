from rest_framework import permissions

from core.direction_access import is_full_access_user, user_direction_code, user_tier

PORTAILS_FINANCE = {"DAAF", "DAAF_SF", "AC"}


def est_membre_finance(user):
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or is_full_access_user(user):
        return True
    return user_direction_code(user) in PORTAILS_FINANCE


def est_admin_daaf(user):
    """Accès complet, ou DAAF de palier encadrement/direction."""
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or is_full_access_user(user):
        return True
    return user_direction_code(user) == "DAAF" and user_tier(user) in ("direction", "encadrement")


def est_encadrement_finance(user):
    if est_admin_daaf(user):
        return True
    return user_direction_code(user) == "DAAF_SF" and user_tier(user) in ("direction", "encadrement")


class LectureFinance(permissions.BasePermission):
    """Lecture : membres des portails DAAF / Service financier / Agence comptable.
    Écriture : DAAF (encadrement ou direction) ou accès complet."""

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return est_membre_finance(request.user)
        return est_admin_daaf(request.user)


class LectureFinanceEcritureEncadrement(permissions.BasePermission):
    """Idem, mais l'encadrement du Service financier peut aussi écrire (tiers)."""

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return est_membre_finance(request.user)
        return est_encadrement_finance(request.user)


def est_admin_comptable(user):
    """Plan comptable et journaux : DAAF (encadrement), Agent comptable (direction ou encadrement) ou accès complet."""
    if est_admin_daaf(user):
        return True
    return user_direction_code(user) == "AC" and user_tier(user) in ("direction", "encadrement")


class LectureFinanceEcritureComptable(permissions.BasePermission):
    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return est_membre_finance(request.user)
        return est_admin_comptable(request.user)
