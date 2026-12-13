from django.urls import path

from . import views as v

urlpatterns = [
    path("references/", v.ReferencesView.as_view()),
    path("modeles/", v.ModelesView.as_view()),
    path("modeles/<int:pk>/", v.ModeleView.as_view()),
    path("modeles/<int:pk>/lignes/", v.LignesModeleView.as_view()),
    path("modeles/<int:pk>/lignes/<str:ligne>/", v.LignesModeleView.as_view()),
    path("modeles/<int:pk>/signataires/", v.SignatairesView.as_view()),
    path("modeles/<int:pk>/signataires/<int:sig>/", v.SignatairesView.as_view()),
    path("releves/", v.RelevesView.as_view()),
    path("releves/<int:pk>/", v.ReleveView.as_view()),
    path("releves/<int:pk>/cellule/", v.CelluleView.as_view()),
    path("releves/<int:pk>/lignes/", v.LignesReleveView.as_view()),
    path("releves/<int:pk>/lignes/<str:ligne>/", v.LignesReleveView.as_view()),
    path("releves/<int:pk>/colonnes/", v.ColonnesReleveView.as_view()),
    path("releves/<int:pk>/colonnes/<str:col>/", v.ColonnesReleveView.as_view()),
    path("releves/<int:pk>/<str:action>/", v.ReleveActionView.as_view()),
]
