from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    AlertesView, AnomaliesView, AuditViewSet, DroitsView, ExportIndicateursView, IndicateursView, PointViewSet, RapportViewSet, RecommandationViewSet, TableauView, TendancesView,
)

router = DefaultRouter()
router.register(r"audits", AuditViewSet, basename="pil-audit")
router.register(r"recommandations", RecommandationViewSet, basename="pil-reco")
router.register(r"controles", PointViewSet, basename="pil-controle")
router.register(r"rapports", RapportViewSet, basename="pil-rapport")

urlpatterns = [
    path("droits/", DroitsView.as_view()),
    path("tableaux/<str:tableau>/", TableauView.as_view()),
    path("indicateurs/", IndicateursView.as_view()),
    path("tendances/", TendancesView.as_view()),
    path("alertes/", AlertesView.as_view()),
    path("anomalies/", AnomaliesView.as_view()),
    path("export/", ExportIndicateursView.as_view()),
    path("", include(router.urls)),
]
