from django.urls import path

from . import views as v

urlpatterns = [
    path("references/", v.ReferencesView.as_view()),
    path("echantillons/", v.EchantillonsView.as_view()),
    path("echantillons/<int:pk>/", v.EchantillonView.as_view()),
    path("echantillons/<int:pk>/refuser/", v.RefusView.as_view()),
    path("echantillons/<int:pk>/informer-client/", v.InformerClientView.as_view()),
    path("echantillons/<int:pk>/pieces/", v.PiecesView.as_view()),
    path("echantillons/<int:pk>/pieces/<int:piece>/", v.PieceView.as_view()),
    path("echantillons/<int:pk>/mouvements/", v.MouvementsView.as_view()),
    path("echantillons/<int:pk>/etiquette/", v.EtiquetteView.as_view()),
    path("echantillons/<int:pk>/analyses/", v.AnalysesEchantillonView.as_view()),
    path("etiquettes/", v.EtiquettesView.as_view()),
    path("analyses/", v.AnalysesView.as_view()),
    path("analyses/charge/", v.ChargeView.as_view()),
    path("analyses/planning/", v.PlanningView.as_view()),
    path("analyses/<int:pk>/<str:action>/", v.AnalyseActionView.as_view()),
]
