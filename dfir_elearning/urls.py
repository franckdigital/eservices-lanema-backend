from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import gestion
from .views import (
    CertificatFormationViewSet,
    CertificatPDFView,
    CertificatVerifyView,
    ClasseVirtuelleViewSet,
    LeconViewSet,
    MonEspaceView,
    ProgressionUpdateView,
)

router = DefaultRouter()
router.register(r"lecons", LeconViewSet, basename="dfir-lecon")
router.register(r"classes-virtuelles", ClasseVirtuelleViewSet, basename="dfir-classe-virtuelle")
router.register(r"certificats", CertificatFormationViewSet, basename="dfir-certificat")

# Lot 8 DFIR : bibliothèque, cours, quiz, classes virtuelles, forum
g = DefaultRouter()
g.register(r"ressources", gestion.RessourceViewSet, basename="dfir-g-ressource")
g.register(r"cours", gestion.CoursViewSet, basename="dfir-g-cours")
g.register(r"modules", gestion.ModuleViewSet, basename="dfir-g-module")
g.register(r"lecons", gestion.LeconGestionViewSet, basename="dfir-g-lecon")
g.register(r"quiz", gestion.QuizViewSet, basename="dfir-g-quiz")
g.register(r"questions", gestion.QuestionViewSet, basename="dfir-g-question")
g.register(r"classes", gestion.ClasseViewSet, basename="dfir-g-classe")

urlpatterns = [
    path("mon-espace/", MonEspaceView.as_view(), name="dfir-mon-espace"),
    path("lecons/<int:lecon_id>/progression/", ProgressionUpdateView.as_view(), name="dfir-progression"),
    path("certificats/<int:pk>/pdf/", CertificatPDFView.as_view(), name="dfir-certificat-pdf"),
    path("verifier/<uuid:code>/", CertificatVerifyView.as_view(), name="dfir-certificat-verify"),
    path("gestion/tableau/", gestion.TableauView.as_view(), name="dfir-g-lms-tableau"),
    path("gestion/references/", gestion.ReferencesView.as_view(), name="dfir-g-lms-references"),
    path("gestion/forum/", gestion.ForumGestionView.as_view(), name="dfir-g-forum"),
    path("gestion/", include(g.urls)),
    path("apprenant/cours/<int:formation_id>/", gestion.CoursApprenantView.as_view(), name="dfir-apprenant-cours"),
    path("apprenant/quiz/<int:pk>/", gestion.QuizApprenantView.as_view(), name="dfir-apprenant-quiz"),
    path("apprenant/ressources/<int:pk>/", gestion.RessourceApprenantView.as_view(), name="dfir-apprenant-ressource"),
    path("apprenant/forum/<int:formation_id>/", gestion.ForumApprenantView.as_view(), name="dfir-apprenant-forum"),
    path("", include(router.urls)),
]
