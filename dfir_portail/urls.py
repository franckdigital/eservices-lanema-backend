from django.urls import path

from . import views as v

urlpatterns = [
    # Entreprise cliente
    path("auth/login/", v.LoginView.as_view()),
    path("auth/mot-de-passe/", v.MotDePasseView.as_view()),
    path("moi/", v.MoiView.as_view()),
    path("dossiers/", v.DossiersView.as_view()),
    path("demandes/", v.DemandesView.as_view()),
    path("devis/", v.DevisView.as_view()),
    path("devis/<int:pk>/pdf/", v.DevisPdfView.as_view()),
    path("documents/", v.DocumentsView.as_view()),
    path("documents/<int:pk>/telecharger/", v.DocumentTelechargerView.as_view()),
    path("attestations/", v.AttestationsView.as_view()),
    path("attestations/<int:pk>/pdf/", v.AttestationPdfView.as_view()),
    path("evaluations/", v.EvaluationsView.as_view()),
    # Gestion par la DFIR
    path("gestion/references/", v.GReferencesView.as_view()),
    path("gestion/comptes/", v.GComptesView.as_view()),
    path("gestion/comptes/<int:pk>/<str:action>/", v.GCompteActionView.as_view()),
    path("gestion/partages/", v.GPartagesView.as_view()),
    path("gestion/partages/<int:pk>/", v.GPartageDetailView.as_view()),
    path("gestion/partageables/", v.GPartageablesView.as_view()),
    path("gestion/demandes/", v.GDemandesView.as_view()),
]
