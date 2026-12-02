from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import gestion
from .views import InnovationKPIView, ProjetInnovationViewSet

router = DefaultRouter()
router.register(r"projets", ProjetInnovationViewSet, basename="dfir-projet-innovation")

# Lot 5 DFIR : innovation et transfert de compétences
g = DefaultRouter()
g.register(r"idees", gestion.IdeeViewSet, basename="dfir-g-idee")
g.register(r"projets", gestion.ProjetViewSet, basename="dfir-g-projet-innovation")
g.register(r"etapes", gestion.EtapeViewSet, basename="dfir-g-etape-innovation")
g.register(r"prototypes", gestion.PrototypeViewSet, basename="dfir-g-prototype")
g.register(r"methodes", gestion.MethodeViewSet, basename="dfir-g-methode")
g.register(r"transferts", gestion.ActionViewSet, basename="dfir-g-transfert")
g.register(r"beneficiaires", gestion.BeneficiaireViewSet, basename="dfir-g-beneficiaire")

urlpatterns = [
    path("kpis/", InnovationKPIView.as_view(), name="dfir-innovation-kpis"),
    path("gestion/impact/", gestion.ImpactView.as_view(), name="dfir-g-impact"),
    path("gestion/references/", gestion.ReferencesView.as_view(), name="dfir-g-innovation-references"),
    path("gestion/", include(g.urls)),
    path("", include(router.urls)),
]
