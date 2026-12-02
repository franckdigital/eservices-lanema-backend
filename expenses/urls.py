from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import DossierViewSet, LignesDisponiblesView, RecurrenteViewSet, TransmissionViewSet

router = DefaultRouter()
router.register(r"dossiers", DossierViewSet, basename="dep-dossier")
router.register(r"transmissions", TransmissionViewSet, basename="dep-transmission")
router.register(r"recurrentes", RecurrenteViewSet, basename="dep-recurrente")

urlpatterns = [
    path("lignes/", LignesDisponiblesView.as_view(), name="dep-lignes"),
    path("", include(router.urls)),
]
