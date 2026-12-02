from django.apps import AppConfig


class RevenueConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "revenue"
    verbose_name = "Gestion des recettes"

    def ready(self):
        from . import signals  # noqa: F401
