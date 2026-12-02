from django.apps import AppConfig


class DfirFormationsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'dfir_formations'
    verbose_name = 'DFIR - Formations & Ressources pédagogiques'

    def ready(self):
        from . import signals  # noqa: F401
