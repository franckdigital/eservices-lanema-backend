from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import AlertesView, BesoinViewSet, DashboardView, FournisseurViewSet, GarantieViewSet, LignePlanViewSet, MarcheViewSet, ParametresView, SuiviView

router = DefaultRouter()
router.register(r"besoins", BesoinViewSet, basename="mp-besoin")
router.register(r"plan", LignePlanViewSet, basename="mp-plan")
router.register(r"marches", MarcheViewSet, basename="mp-marche")
router.register(r"fournisseurs", FournisseurViewSet, basename="mp-fournisseur")
router.register(r"garanties", GarantieViewSet, basename="mp-garantie")

urlpatterns = [
    path("dashboard/", DashboardView.as_view()),
    path("alertes/", AlertesView.as_view()),
    path("suivi/", SuiviView.as_view()),
    path("parametres/", ParametresView.as_view()),
    path("", include(router.urls)),
]
