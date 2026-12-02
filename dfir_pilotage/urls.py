from django.urls import path

from . import externe, gestion

urlpatterns = [
    path("references/", gestion.ReferencesView.as_view()),
    path("tableau/", gestion.TableauView.as_view()),
    path("indicateurs/", gestion.IndicateursView.as_view()),
    path("objectifs/", gestion.ObjectifsView.as_view()),
    path("objectifs/<int:pk>/", gestion.ObjectifDetailView.as_view()),
    path("rapports/telecharger/", gestion.RapportTelechargerView.as_view()),
    path("rapports/archiver/", gestion.RapportArchiverView.as_view()),
    path("cles/", gestion.ClesView.as_view()),
    path("cles/<int:pk>/revoquer/", gestion.CleRevoquerView.as_view()),
]

# API externe (clé d'API, lecture seule) : /api/dfir/externe/v1/
externe_urlpatterns = [
    path("", externe.IndexView.as_view()),
    path("openapi.json", externe.OpenApiView.as_view()),
    path("indicateurs/", externe.IndicateursView.as_view()),
    path("sessions/", externe.SessionsView.as_view()),
    path("missions/", externe.MissionsView.as_view()),
    path("intervenants/", externe.IntervenantsView.as_view()),
]
