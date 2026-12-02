from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import ged_views
from .views import AffectationViewSet, AgentsView, CircuitsView, DroitsView, JournalView, MoiView, ReferentielViewSet, RetardsView

router = DefaultRouter()
router.register(r"affectations", AffectationViewSet, basename="dfir-affectation")
router.register(r"referentiels", ReferentielViewSet, basename="dfir-referentiel")

urlpatterns = [
    path("moi/", MoiView.as_view()),
    path("agents/", AgentsView.as_view()),
    path("droits/", DroitsView.as_view()),
    path("circuits/", CircuitsView.as_view()),
    path("retards/", RetardsView.as_view()),
    path("journal/", JournalView.as_view()),
    path("ged/references/", ged_views.ReferencesView.as_view()),
    path("ged/dossiers/", ged_views.DossiersView.as_view()),
    path("ged/categories/<int:pk>/conservation/", ged_views.ConservationView.as_view()),
    path("", include(router.urls)),
]
