from django.urls import path

from . import views as v

urlpatterns = [
    path("references/", v.ReferencesView.as_view()),
    path("synthese/", v.SyntheseView.as_view()),
    path("equipements/", v.EquipementsView.as_view()),
    path("equipements/<int:pk>/", v.EquipementView.as_view()),
    path("lots/", v.LotsView.as_view()),
    path("lots/<int:pk>/", v.LotView.as_view()),
    path("alertes-stock/", v.AlertesStockView.as_view()),
    path("criteres/", v.CriteresView.as_view()),
    path("criteres/<int:pk>/", v.CritereView.as_view()),
    path("criteres/<int:pk>/<str:action>/", v.CritereActionView.as_view()),
    path("controles/", v.ControlesView.as_view()),
    path("controles/evaluer/", v.EvaluerView.as_view()),
    path("non-conformites/", v.NonConformitesView.as_view()),
    path("non-conformites/<int:pk>/", v.NonConformiteView.as_view()),
    path("non-conformites/<int:pk>/<str:action>/", v.NonConformiteActionView.as_view()),
]
