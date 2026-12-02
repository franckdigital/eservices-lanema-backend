from django.apps import AppConfig


class DfirFinanceConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'dfir_finance'
    verbose_name = 'DFIR - Financiers'

    def ready(self):
        from . import signals  # noqa: F401
