"""API de l'espace documentaire DFIR (/api/dfir/socle/ged/). Les documents eux-mêmes passent par l'API de la GED (/api/ged/documents/?espace=dfir)."""
from django.shortcuts import get_object_or_404
from rest_framework import permissions
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from workflow.audit import journaliser

from . import ged, services


class Membre(permissions.BasePermission):
    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and services.membre_dfir(u))


class ReferencesView(APIView):
    permission_classes = [Membre]

    def get(self, request):
        n = ged.niveau(request.user)
        return Response({"niveau": n, "intervenant_seul": ged.intervenant_seul(request.user), "categories": ged.categories(),
                         "dossiers": [{"code": c, "libelle": v[2]} for c, v in ged.DOSSIERS.items()],
                         "peut_deposer": n >= 2, "peut_valider": n >= 3})


class DossiersView(APIView):
    permission_classes = [Membre]

    def get(self, request):
        return Response(ged.dossiers(request.query_params.get("type"), request.query_params.get("q")))


class ConservationView(APIView):
    """Durée de conservation d'une catégorie de la DFIR (valeur à arrêter par le LANEMA ; vide = durée par défaut de la GED à l'archivage)."""
    permission_classes = [Membre]

    def post(self, request, pk):
        from core.models import CategorieDocument

        ged.exiger(request.user, 3)
        cat = get_object_or_404(CategorieDocument, pk=pk, pk__in=ged.ids_categories())
        duree = request.data.get("duree_conservation_ans")
        if duree in ("", None):
            duree = None
        else:
            try:
                duree = int(duree)
            except (TypeError, ValueError):
                raise ValidationError({"duree_conservation_ans": "Nombre d'années invalide."})
            if not (1 <= duree <= 100):
                raise ValidationError({"duree_conservation_ans": "La durée est comprise entre 1 et 100 ans."})
        cat.duree_conservation_ans = duree
        cat.save(update_fields=["duree_conservation_ans"])
        journaliser(request, "UPDATE", cat, changements={"duree_conservation_ans": duree})
        return Response({"id": cat.pk, "duree_conservation_ans": duree})
