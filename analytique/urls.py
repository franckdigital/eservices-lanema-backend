from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    AffectationView, AnalytiqueView, CentreViewSet, ComposantViewSet, ConventionViewSet, CoutViewSet, DashboardView, LigneBudgetViewSet, PartenaireViewSet, ProjetViewSet,
    SeedCentresView, TrancheViewSet,
)

router = DefaultRouter()
router.register(r"centres", CentreViewSet, basename="ana-centre")
router.register(r"partenaires", PartenaireViewSet, basename="ana-partenaire")
router.register(r"projets", ProjetViewSet, basename="ana-projet")
router.register(r"conventions", ConventionViewSet, basename="ana-convention")
router.register(r"tranches", TrancheViewSet, basename="ana-tranche")
router.register(r"lignes-budget", LigneBudgetViewSet, basename="ana-ligne")
router.register(r"couts", CoutViewSet, basename="ana-cout")
router.register(r"composants", ComposantViewSet, basename="ana-composant")

urlpatterns = [
    path("dashboard/", DashboardView.as_view()),
    path("affectations/", AffectationView.as_view()),
    path("resultat/", AnalytiqueView.as_view()),
    path("centres-par-defaut/", SeedCentresView.as_view()),
    path("", include(router.urls)),
]
