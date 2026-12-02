from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import gestion
from .views import FormateurDFIRViewSet, FormateursKPIView

router = DefaultRouter()
router.register(r"formateurs", FormateurDFIRViewSet, basename="dfir-formateur")

# Lot 3 DFIR : formateurs et experts
g = DefaultRouter()
g.register(r"intervenants", gestion.IntervenantViewSet, basename="dfir-g-intervenant")
g.register(r"qualifications", gestion.QualificationViewSet, basename="dfir-g-qualification")
g.register(r"experiences", gestion.ExperienceViewSet, basename="dfir-g-experience")
g.register(r"competences", gestion.CompetenceViewSet, basename="dfir-g-competence")
g.register(r"indisponibilites", gestion.IndisponibiliteViewSet, basename="dfir-g-indisponibilite")
g.register(r"affectations", gestion.AffectationViewSet, basename="dfir-g-affectation")
g.register(r"evaluations", gestion.EvaluationViewSet, basename="dfir-g-evaluation")
g.register(r"vacations", gestion.VacationViewSet, basename="dfir-g-vacation")

urlpatterns = [
    path("kpis/", FormateursKPIView.as_view(), name="dfir-formateurs-kpis"),
    path("gestion/disponibles/", gestion.DisponiblesView.as_view(), name="dfir-g-disponibles"),
    path("gestion/tableau/", gestion.TableauView.as_view(), name="dfir-g-intervenants-tableau"),
    path("gestion/references/", gestion.ReferencesView.as_view(), name="dfir-g-intervenants-references"),
    path("gestion/moi/", gestion.MoiView.as_view(), name="dfir-g-intervenant-moi"),
    path("gestion/", include(g.urls)),
    path("", include(router.urls)),
]
