from django.apps import AppConfig


class DfirAssistanceConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'dfir_assistance'
    verbose_name = 'DFIR - Assistance technique'

    def ready(self):
        from . import signals  # noqa: F401
