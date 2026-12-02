from django.urls import path

from . import views as v

urlpatterns = [
    path("references/", v.ReferencesView.as_view()),
    path("formules/verifier/", v.VerifierFormuleView.as_view()),
    path("formules/traduire/", v.TraduireFormuleView.as_view()),
    path("formules/import/", v.FormulesImportView.as_view()),
    path("gabarits/", v.GabaritsView.as_view()),
    path("gabarits/<int:pk>/", v.GabaritView.as_view()),
    path("gabarits/<int:pk>/nouvelle-version/", v.NouvelleVersionView.as_view()),
    path("versions/<int:pk>/", v.VersionView.as_view()),
    path("versions/<int:pk>/<str:action>/", v.VersionActionView.as_view()),
    path("fiches/", v.FichesView.as_view()),
    path("fiches/<int:pk>/", v.FicheView.as_view()),
    path("fiches/<int:pk>/pieces/", v.PiecesFicheView.as_view()),
    path("fiches/<int:pk>/pieces/<int:piece>/", v.PieceFicheView.as_view()),
    path("fiches/<int:pk>/<str:action>/", v.FicheActionView.as_view()),
    path("analyses/<int:pk>/", v.GabaritsAnalyseView.as_view()),
]
