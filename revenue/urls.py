from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    AvoirViewSet, BordereauViewSet, CalculerView, ClientsView, CreancesView, DashboardView, DevisViewSet, EncaissementViewSet, PrestationViewSet, RelancesView,
    StatistiquesView, TitreViewSet,
)

router = DefaultRouter()
router.register(r"prestations", PrestationViewSet, basename="rec-prestation")
router.register(r"devis", DevisViewSet, basename="rec-devis")
router.register(r"titres", TitreViewSet, basename="rec-titre")
router.register(r"encaissements", EncaissementViewSet, basename="rec-encaissement")
router.register(r"avoirs", AvoirViewSet, basename="rec-avoir")
router.register(r"bordereaux", BordereauViewSet, basename="rec-bordereau")

urlpatterns = [
    path("clients/", ClientsView.as_view(), name="rec-clients"),
    path("calculer/", CalculerView.as_view(), name="rec-calculer"),
    path("creances/", CreancesView.as_view(), name="rec-creances"),
    path("relances/", RelancesView.as_view(), name="rec-relances"),
    path("statistiques/", StatistiquesView.as_view(), name="rec-statistiques"),
    path("dashboard/", DashboardView.as_view(), name="rec-dashboard"),
    path("", include(router.urls)),
]
