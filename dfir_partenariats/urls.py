from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import gestion

router = DefaultRouter()
router.register(r"partenaires", gestion.PartenaireViewSet, basename="dfir-partenaire")
router.register(r"contacts", gestion.ContactViewSet, basename="dfir-contact-partenaire")
router.register(r"conventions", gestion.ConventionViewSet, basename="dfir-convention")
router.register(r"engagements", gestion.EngagementViewSet, basename="dfir-engagement")
router.register(r"collaborations", gestion.CollaborationViewSet, basename="dfir-collaboration-partenaire")
router.register(r"evaluations", gestion.EvaluationViewSet, basename="dfir-evaluation-partenaire")

urlpatterns = [
    path("tableau/", gestion.TableauView.as_view(), name="dfir-partenariats-tableau"),
    path("references/", gestion.ReferencesView.as_view(), name="dfir-partenariats-references"),
    path("", include(router.urls)),
]
