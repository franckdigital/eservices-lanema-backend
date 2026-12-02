from django.apps import AppConfig


class DfirRechercheConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'dfir_recherche'
    verbose_name = 'DFIR - Recherche'

    def ready(self):
        from . import signals  # noqa: F401
