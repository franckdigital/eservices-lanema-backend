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
    path("versions/<int:pk>/pdf/", v.VersionPdfView.as_view()),
    path("versions/<int:pk>/<str:action>/", v.VersionActionView.as_view()),
    path("fiches/", v.FichesView.as_view()),
    path("fiches/<int:pk>/", v.FicheView.as_view()),
    path("fiches/<int:pk>/pieces/", v.PiecesFicheView.as_view()),
    path("fiches/<int:pk>/pieces/<int:piece>/", v.PieceFicheView.as_view()),
    path("fiches/<int:pk>/<str:action>/", v.FicheActionView.as_view()),
    path("analyses/<int:pk>/", v.GabaritsAnalyseView.as_view()),
    path("traitements/", v.TraitementsView.as_view()),
    path("traitements/echantillons/", v.EchantillonsTraitementView.as_view()),
    path("traitements/<int:pk>/", v.TraitementView.as_view()),
    path("traitements/<int:pk>/parametres/", v.TraitementParametresView.as_view()),
    path("traitements/<int:pk>/pieces/", v.TraitementPiecesView.as_view()),
    path("traitements/<int:pk>/pieces/<int:piece>/", v.PieceTraitementView.as_view()),
    path("traitements/<int:pk>/transcription/", v.TranscriptionView.as_view()),
    path("traitements/<int:pk>/pdf/", v.TraitementPdfView.as_view()),
    path("traitements/<int:pk>/excel/", v.TraitementExcelView.as_view()),
]
