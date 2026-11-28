from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    DeviseViewSet, ExerciceViewSet, JournauxComptablesViewSet, ParametreViewSet,
    PlanComptableViewSet, TauxChangeViewSet, TiersViewSet,
)

router = DefaultRouter()
router.register(r"exercices", ExerciceViewSet, basename="fin-exercice")
router.register(r"devises", DeviseViewSet, basename="fin-devise")
router.register(r"taux-change", TauxChangeViewSet, basename="fin-taux")
router.register(r"tiers", TiersViewSet, basename="fin-tiers")
router.register(r"parametres", ParametreViewSet, basename="fin-parametre")
router.register(r"plan-comptable", PlanComptableViewSet, basename="fin-compte")
router.register(r"journaux-comptables", JournauxComptablesViewSet, basename="fin-journal-comptable")

urlpatterns = [path("", include(router.urls))]
