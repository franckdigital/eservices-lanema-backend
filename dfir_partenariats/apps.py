from django.apps import AppConfig


class DfirPartenariatsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "dfir_partenariats"
    verbose_name = "DFIR - Partenariats et coopération"

    def ready(self):
        from . import signals  # noqa: F401
