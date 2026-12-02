from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import gestion
from .views import FactureDFIRViewSet, FinanciersKPIView

router = DefaultRouter()
router.register(r"factures", FactureDFIRViewSet, basename="dfir-facture")

urlpatterns = [
    path("kpis/", FinanciersKPIView.as_view(), name="dfir-financiers-kpis"),
    # Lot 10 : suivi financier (lecture du système financier)
    path("gestion/references/", gestion.ReferencesView.as_view(), name="dfir-g-fin-references"),
    path("gestion/tableau/", gestion.TableauView.as_view(), name="dfir-g-fin-tableau"),
    path("gestion/rentabilite/", gestion.RentabiliteView.as_view(), name="dfir-g-fin-rentabilite"),
    path("gestion/recouvrement/", gestion.RecouvrementView.as_view(), name="dfir-g-fin-recouvrement"),
    path("gestion/activites/<str:code>/<int:pk>/", gestion.ActiviteView.as_view(), name="dfir-g-fin-activite"),
    path("gestion/activites/<str:code>/<int:pk>/devis/", gestion.DevisActiviteView.as_view(), name="dfir-g-fin-activite-devis"),
    path("gestion/activites/<str:code>/<int:pk>/rattacher/", gestion.RattacherView.as_view(), name="dfir-g-fin-rattacher"),
    path("gestion/liens/<int:pk>/", gestion.LienView.as_view(), name="dfir-g-fin-lien"),
    path("gestion/devis/", gestion.DevisListeView.as_view(), name="dfir-g-fin-devis"),
    path("gestion/devis/<int:pk>/agir/", gestion.DevisAgirView.as_view(), name="dfir-g-fin-devis-agir"),
    path("gestion/devis/<int:pk>/pdf/", gestion.DevisPdfView.as_view(), name="dfir-g-fin-devis-pdf"),
    path("gestion/tarifs/", gestion.TarifsView.as_view(), name="dfir-g-fin-tarifs"),
    path("", include(router.urls)),
]
