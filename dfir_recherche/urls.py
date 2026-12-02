from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    CollaborationRechercheViewSet,
    ProjetRechercheViewSet,
    PublicationScientifiqueViewSet,
    RapportRechercheViewSet,
    RechercheKPIView,
    RecommandationRechercheViewSet,
)

from . import gestion

g = DefaultRouter()
g.register(r"projets", gestion.ProjetViewSet, basename="dfir-g-projet")
g.register(r"etapes", gestion.EtapeViewSet, basename="dfir-g-etape")
g.register(r"rapports", gestion.RapportViewSet, basename="dfir-g-rapport")
g.register(r"recommandations", gestion.RecommandationViewSet, basename="dfir-g-recommandation")
g.register(r"publications", gestion.PublicationViewSet, basename="dfir-g-publication")

router = DefaultRouter()
router.register(r"projets", ProjetRechercheViewSet, basename="dfir-projet-recherche")
router.register(r"publications", PublicationScientifiqueViewSet, basename="dfir-publication")
router.register(r"rapports", RapportRechercheViewSet, basename="dfir-rapport-recherche")
router.register(r"recommandations", RecommandationRechercheViewSet, basename="dfir-recommandation")
router.register(r"collaborations", CollaborationRechercheViewSet, basename="dfir-collaboration")

urlpatterns = [
    path("gestion/tableau/", gestion.TableauView.as_view(), name="dfir-g-recherche-tableau"),
    path("gestion/references/", gestion.ReferencesView.as_view(), name="dfir-g-recherche-references"),
    path("gestion/", include(g.urls)),
    path("kpis/", RechercheKPIView.as_view(), name="dfir-recherche-kpis"),
    path("", include(router.urls)),
]
