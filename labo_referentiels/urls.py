from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views as v

router = DefaultRouter()
router.register("domaines", v.DomaineViewSet, basename="labo-domaine")
router.register("familles", v.FamilleViewSet, basename="labo-famille")
router.register("unites", v.UniteViewSet, basename="labo-unite")
router.register("types-echantillon", v.TypeEchantillonViewSet, basename="labo-type-echantillon")
router.register("matrices", v.MatriceViewSet, basename="labo-matrice")
router.register("parametres", v.ParametreViewSet, basename="labo-parametre")
router.register("normes", v.NormeViewSet, basename="labo-norme")
router.register("methodes", v.MethodeViewSet, basename="labo-methode")
router.register("versions-methodes", v.VersionViewSet, basename="labo-version-methode")
router.register("etapes", v.EtapeViewSet, basename="labo-etape")
router.register("parametres-methode", v.ParametreMethodeViewSet, basename="labo-parametre-methode")
router.register("limites", v.LimiteViewSet, basename="labo-limite")
router.register("modeles", v.ModeleViewSet, basename="labo-modele")
router.register("versions-modeles", v.VersionModeleViewSet, basename="labo-version-modele")
router.register("imports", v.ImportViewSet, basename="labo-import")

urlpatterns = [
    path("references/", v.ReferencesView.as_view()),
    path("", include(router.urls)),
]
