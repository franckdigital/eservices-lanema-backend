from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import gestion
from .views import AssistanceKPIView, MissionAssistanceViewSet

router = DefaultRouter()
router.register(r"missions", MissionAssistanceViewSet, basename="dfir-mission-assistance")

# Lot 6 DFIR : assistance technique
g = DefaultRouter()
g.register(r"entreprises", gestion.EntrepriseViewSet, basename="dfir-g-entreprise")
g.register(r"contacts", gestion.ContactViewSet, basename="dfir-g-contact")
g.register(r"demandes", gestion.DemandeViewSet, basename="dfir-g-demande-assistance")
g.register(r"missions", gestion.MissionViewSet, basename="dfir-g-mission")
g.register(r"diagnostics", gestion.DiagnosticViewSet, basename="dfir-g-diagnostic")
g.register(r"actions", gestion.ActionViewSet, basename="dfir-g-action")

urlpatterns = [
    path("kpis/", AssistanceKPIView.as_view(), name="dfir-assistance-kpis"),
    path("gestion/tableau/", gestion.TableauView.as_view(), name="dfir-g-assistance-tableau"),
    path("gestion/references/", gestion.ReferencesView.as_view(), name="dfir-g-assistance-references"),
    path("satisfaction/<uuid:token>/", gestion.EnquetePubliqueView.as_view(), name="dfir-assistance-satisfaction"),
    path("gestion/", include(g.urls)),
    path("", include(router.urls)),
]
