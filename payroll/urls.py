from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import AgentViewSet, AvanceViewSet, DashboardView, EffectifViewSet, EtatsView, ModeleImportView, PeriodeViewSet, RubriqueViewSet, SimulationViewSet

router = DefaultRouter()
router.register(r"rubriques", RubriqueViewSet, basename="paie-rubrique")
router.register(r"agents", AgentViewSet, basename="paie-agent")
router.register(r"effectifs", EffectifViewSet, basename="paie-effectif")
router.register(r"periodes", PeriodeViewSet, basename="paie-periode")
router.register(r"avances", AvanceViewSet, basename="paie-avance")
router.register(r"simulations", SimulationViewSet, basename="paie-simulation")

urlpatterns = [
    path("dashboard/", DashboardView.as_view()),
    path("etats/<str:etat>/", EtatsView.as_view()),
    path("modele-import/", ModeleImportView.as_view()),
    path("", include(router.urls)),
]
