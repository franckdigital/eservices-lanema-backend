from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    AnnexeViewSet, BalanceAuxiliaireView, BalanceView, ClotureExerciceView, CompteFinancierView, ControleDossiersView, DashboardView, EcritureViewSet,
    EtatsCompteFinancierView, GrandLivreView, JournalView, JustificationView, LettrageView, ParametrageViewSet, PeriodeViewSet, PoursuiteViewSet,
)

router = DefaultRouter()
router.register(r"periodes", PeriodeViewSet, basename="cpt-periode")
router.register(r"parametrage", ParametrageViewSet, basename="cpt-parametrage")
router.register(r"ecritures", EcritureViewSet, basename="cpt-ecriture")
router.register(r"poursuites", PoursuiteViewSet, basename="cpt-poursuite")
router.register(r"annexes", AnnexeViewSet, basename="cpt-annexe")

urlpatterns = [
    path("dashboard/", DashboardView.as_view(), name="cpt-dashboard"),
    path("journal/", JournalView.as_view(), name="cpt-journal"),
    path("grand-livre/", GrandLivreView.as_view(), name="cpt-grand-livre"),
    path("balance/", BalanceView.as_view(), name="cpt-balance"),
    path("lettrage/", LettrageView.as_view(), name="cpt-lettrage"),
    path("balance-auxiliaire/", BalanceAuxiliaireView.as_view(), name="cpt-balance-aux"),
    path("justification/", JustificationView.as_view(), name="cpt-justification"),
    path("controle-dossiers/", ControleDossiersView.as_view(), name="cpt-controle"),
    path("cloture-exercice/", ClotureExerciceView.as_view(), name="cpt-cloture"),
    path("compte-financier/", CompteFinancierView.as_view(), name="cpt-cf"),
    path("compte-financier/etats/", EtatsCompteFinancierView.as_view(), name="cpt-cf-etats"),
    path("", include(router.urls)),
]
