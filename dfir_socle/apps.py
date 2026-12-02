from django.apps import AppConfig


class DfirSocleConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "dfir_socle"
    verbose_name = "DFIR - Socle (fonctions, droits, référentiels, circuits)"

    def ready(self):
        from .services import enregistrer_fonctions_workflow

        enregistrer_fonctions_workflow()
        from . import ged_signals  # noqa: F401
