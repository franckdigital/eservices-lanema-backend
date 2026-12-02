from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    DashboardView, DotationViewSet, ExercicesView, LigneViewSet, MouvementViewSet, PropositionViewSet, SituationExportView, SituationView,
    VersionViewSet, VirementViewSet,
)

router = DefaultRouter()
router.register(r"lignes", LigneViewSet, basename="bud-ligne")
router.register(r"versions", VersionViewSet, basename="bud-version")
router.register(r"dotations", DotationViewSet, basename="bud-dotation")
router.register(r"propositions", PropositionViewSet, basename="bud-proposition")
router.register(r"virements", VirementViewSet, basename="bud-virement")
router.register(r"mouvements", MouvementViewSet, basename="bud-mouvement")

urlpatterns = [
    path("situation/", SituationView.as_view(), name="bud-situation"),
    path("situation/export/", SituationExportView.as_view(), name="bud-situation-export"),
    path("dashboard/", DashboardView.as_view(), name="bud-dashboard"),
    path("exercices/", ExercicesView.as_view(), name="bud-exercices"),
    path("", include(router.urls)),
]
