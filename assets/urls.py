from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    AlertesView, AmortissementView, CategorieViewSet, DashboardView, EtatsView, ImmobilisationViewSet, InventaireViewSet, LocalisationViewSet, MaintenanceViewSet, ParametresView,
    SortieViewSet,
)

router = DefaultRouter()
router.register(r"immobilisations", ImmobilisationViewSet, basename="pat-immobilisation")
router.register(r"categories", CategorieViewSet, basename="pat-categorie")
router.register(r"localisations", LocalisationViewSet, basename="pat-localisation")
router.register(r"maintenances", MaintenanceViewSet, basename="pat-maintenance")
router.register(r"sorties", SortieViewSet, basename="pat-sortie")
router.register(r"inventaires", InventaireViewSet, basename="pat-inventaire")

urlpatterns = [
    path("dashboard/", DashboardView.as_view()),
    path("alertes/", AlertesView.as_view()),
    path("amortissements/", AmortissementView.as_view()),
    path("etats/<str:etat>/", EtatsView.as_view()),
    path("parametres/", ParametresView.as_view()),
    path("", include(router.urls)),
]
