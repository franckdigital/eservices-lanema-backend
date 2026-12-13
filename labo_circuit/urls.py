from django.urls import path

from . import views as v

urlpatterns = [
    path("references/", v.ReferencesView.as_view()),
    path("registre/", v.RegistreView.as_view()),
    path("registre/export/", v.RegistreExportView.as_view()),
    path("registre/<int:pk>/", v.EntreeView.as_view()),
    path("complements/", v.ComplementsView.as_view()),
    path("complements/<int:pk>/<str:action>/", v.ComplementActionView.as_view()),
    path("validations/", v.ValidationsView.as_view()),
    path("validations/<int:pk>/", v.ValidationView.as_view()),
    path("validations/<int:pk>/<str:action>/", v.ValidationActionView.as_view()),
    path("rapports/", v.RapportsView.as_view()),
    path("rapports/<int:pk>/envoi/", v.RapportEnvoiView.as_view()),
    path("rapports/<int:pk>/envoi/<str:canal>/", v.RapportEnvoiView.as_view()),
    path("tracabilite/", v.TracabiliteView.as_view()),
]
