from rest_framework import permissions

from budget.permissions import est_responsable
from referentiels.permissions import est_encadrement_finance, est_membre_finance


class PatrimoineLecture(permissions.BasePermission):
    """Lecture : pôle financier. Écriture : encadrement du pôle financier."""

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return est_membre_finance(request.user)
        return est_encadrement_finance(request.user)


class RegistreLecture(permissions.BasePermission):
    """Les responsables de direction consultent le registre de leur direction ; l'écriture reste au pôle financier."""

    def has_permission(self, request, view):
        u = request.user
        if request.method in permissions.SAFE_METHODS:
            return bool(u and u.is_authenticated and (est_membre_finance(u) or est_responsable(u)))
        return est_encadrement_finance(u)


class InventairePermission(permissions.BasePermission):
    """Tout membre du pôle financier peut pointer ; ouverture et clôture : encadrement."""

    def has_permission(self, request, view):
        return est_membre_finance(request.user)


class ComptabilisationPermission(permissions.BasePermission):
    """Dotations et sorties : lecture par le pôle financier ; écriture par l'encadrement financier ou l'Agent comptable (le détail est contrôlé par action)."""

    def has_permission(self, request, view):
        from treasury.permissions import est_comptable

        if request.method in permissions.SAFE_METHODS:
            return est_membre_finance(request.user)
        return est_encadrement_finance(request.user) or est_comptable(request.user)
