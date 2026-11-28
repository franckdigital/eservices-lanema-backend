from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import CircuitViewSet, DelegationViewSet, HierarchieView, InstanceViewSet, JournalViewSet

router = DefaultRouter()
router.register(r"circuits", CircuitViewSet, basename="fin-circuit")
router.register(r"delegations", DelegationViewSet, basename="fin-delegation")
router.register(r"instances", InstanceViewSet, basename="fin-instance")
router.register(r"journal", JournalViewSet, basename="fin-journal")

urlpatterns = [
    path("hierarchie/", HierarchieView.as_view(), name="fin-hierarchie"),
    path("", include(router.urls)),
]
