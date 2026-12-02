from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    AccesView, AlertesView, ArticleViewSet, BonEntreeViewSet, BonSortieViewSet, BonTransfertViewSet, CategorieViewSet, DashboardView, DemandeViewSet, EtatsView, ImportView,
    InventaireViewSet, LotViewSet, MagasinViewSet, MouvementViewSet,
)

router = DefaultRouter()
router.register(r"magasins", MagasinViewSet, basename="stk-magasin")
router.register(r"categories", CategorieViewSet, basename="stk-categorie")
router.register(r"articles", ArticleViewSet, basename="stk-article")
router.register(r"lots", LotViewSet, basename="stk-lot")
router.register(r"mouvements", MouvementViewSet, basename="stk-mouvement")
router.register(r"entrees", BonEntreeViewSet, basename="stk-entree")
router.register(r"sorties", BonSortieViewSet, basename="stk-sortie")
router.register(r"transferts", BonTransfertViewSet, basename="stk-transfert")
router.register(r"demandes", DemandeViewSet, basename="stk-demande")
router.register(r"inventaires", InventaireViewSet, basename="stk-inventaire")

urlpatterns = [
    path("acces/", AccesView.as_view()),
    path("dashboard/", DashboardView.as_view()),
    path("alertes/", AlertesView.as_view()),
    path("etats/<str:etat>/", EtatsView.as_view()),
    path("importer-existant/", ImportView.as_view()),
    path("", include(router.urls)),
]
