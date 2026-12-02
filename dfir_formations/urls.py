from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    EvaluationSatisfactionView,
    FormationsKPIView,
    FormationViewSet,
    InscriptionParticipantViewSet,
    ParticipantsKPIView,
    RessourcesPedagogiquesKPIView,
    SessionFormationViewSet,
    SupportPedagogiqueViewSet,
)

from . import gestion

g = DefaultRouter()
g.register(r"catalogue", gestion.FormationCatalogueViewSet, basename="dfir-g-catalogue")
g.register(r"demandes", gestion.DemandeViewSet, basename="dfir-g-demande")
g.register(r"sessions", gestion.SessionGestionViewSet, basename="dfir-g-session")
g.register(r"seances", gestion.SeanceViewSet, basename="dfir-g-seance")
g.register(r"inscriptions", gestion.InscriptionGestionViewSet, basename="dfir-g-inscription")
g.register(r"documents", gestion.DocumentViewSet, basename="dfir-g-document")
g.register(r"plans", gestion.PlanViewSet, basename="dfir-g-plan")
g.register(r"lignes-plan", gestion.LignePlanViewSet, basename="dfir-g-ligne-plan")

router = DefaultRouter()
router.register(r"formations", FormationViewSet, basename="dfir-formation")
router.register(r"sessions", SessionFormationViewSet, basename="dfir-session")
router.register(r"inscriptions", InscriptionParticipantViewSet, basename="dfir-inscription")
router.register(r"supports", SupportPedagogiqueViewSet, basename="dfir-support")

urlpatterns = [
    path("gestion/tableau/", gestion.TableauView.as_view(), name="dfir-g-tableau"),
    path("gestion/references/", gestion.ReferencesView.as_view(), name="dfir-g-references"),
    path("gestion/", include(g.urls)),
    path("kpis/", FormationsKPIView.as_view(), name="dfir-formations-kpis"),
    path("kpis/participants/", ParticipantsKPIView.as_view(), name="dfir-participants-kpis"),
    path("kpis/ressources-pedagogiques/", RessourcesPedagogiquesKPIView.as_view(), name="dfir-ressources-pedagogiques-kpis"),
    path("satisfaction/<uuid:token>/", EvaluationSatisfactionView.as_view(), name="dfir-satisfaction"),
    path("", include(router.urls)),
]
