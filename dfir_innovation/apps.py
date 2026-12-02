from django.apps import AppConfig


class DfirInnovationConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'dfir_innovation'
    verbose_name = 'DFIR - Innovation'

    def ready(self):
        from . import signals  # noqa: F401
