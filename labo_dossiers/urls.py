from django.urls import path

from . import views as v

urlpatterns = [
    path("", v.DossiersView.as_view()),
    path("<int:pk>/", v.DossierView.as_view()),
    path("client/<int:client_id>/", v.DossierClientView.as_view()),
]
