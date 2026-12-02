from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    AlertesView, ArreteViewSet, CaisseViewSet, CompteViewSet, DashboardView, EtatView, FluxView, LigneReleveViewSet, MouvementCaisseViewSet,
    MouvementViewSet, PrevisionViewSet, ProjectionView, ReleveViewSet, VirementInterneViewSet,
)

router = DefaultRouter()
router.register(r"comptes", CompteViewSet, basename="tre-compte")
router.register(r"caisses", CaisseViewSet, basename="tre-caisse")
router.register(r"mouvements", MouvementViewSet, basename="tre-mouvement")
router.register(r"mouvements-caisse", MouvementCaisseViewSet, basename="tre-mouvement-caisse")
router.register(r"arretes-caisse", ArreteViewSet, basename="tre-arrete")
router.register(r"virements-internes", VirementInterneViewSet, basename="tre-virement")
router.register(r"releves", ReleveViewSet, basename="tre-releve")
router.register(r"lignes-releve", LigneReleveViewSet, basename="tre-ligne")
router.register(r"previsions", PrevisionViewSet, basename="tre-prevision")

urlpatterns = [
    path("flux/", FluxView.as_view(), name="tre-flux"),
    path("projection/", ProjectionView.as_view(), name="tre-projection"),
    path("alertes/", AlertesView.as_view(), name="tre-alertes"),
    path("etat/", EtatView.as_view(), name="tre-etat"),
    path("dashboard/", DashboardView.as_view(), name="tre-dashboard"),
    path("", include(router.urls)),
]
