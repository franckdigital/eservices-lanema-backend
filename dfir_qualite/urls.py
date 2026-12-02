from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import gestion
from .views import AmeliorationProgrammeViewSet, AuditDFIRViewSet, QualiteKPIView, ReclamationDFIRViewSet

router = DefaultRouter()
router.register(r"reclamations", ReclamationDFIRViewSet, basename="dfir-reclamation")
router.register(r"ameliorations", AmeliorationProgrammeViewSet, basename="dfir-amelioration")
router.register(r"audits", AuditDFIRViewSet, basename="dfir-audit")

# Lot 9 DFIR : qualité et amélioration continue
g = DefaultRouter()
g.register(r"questionnaires", gestion.QuestionnaireViewSet, basename="dfir-g-questionnaire")
g.register(r"enquetes", gestion.EnqueteViewSet, basename="dfir-g-enquete")
g.register(r"reclamations", gestion.ReclamationViewSet, basename="dfir-g-reclamation")
g.register(r"non-conformites", gestion.NCViewSet, basename="dfir-g-nc")
g.register(r"actions", gestion.ActionViewSet, basename="dfir-g-capa")
g.register(r"referentiels", gestion.ReferentielViewSet, basename="dfir-g-referentiel-qualite")
g.register(r"exigences", gestion.ExigenceViewSet, basename="dfir-g-exigence")
g.register(r"propositions", gestion.PropositionViewSet, basename="dfir-g-proposition")

urlpatterns = [
    path("kpis/", QualiteKPIView.as_view(), name="dfir-qualite-kpis"),
    path("enquete/<uuid:token>/", gestion.EnquetePubliqueView.as_view(), name="dfir-qualite-enquete-publique"),
    path("gestion/tableau/", gestion.TableauView.as_view(), name="dfir-g-qualite-tableau"),
    path("gestion/references/", gestion.ReferencesView.as_view(), name="dfir-g-qualite-references"),
    path("gestion/", include(g.urls)),
    path("", include(router.urls)),
]
