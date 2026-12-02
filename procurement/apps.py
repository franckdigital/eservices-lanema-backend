from django.apps import AppConfig


class ProcurementConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "procurement"
    verbose_name = "Marchés publics et achats"

    def ready(self):
        from . import signals  # noqa: F401
