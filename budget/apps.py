from django.apps import AppConfig


class BudgetConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "budget"
    verbose_name = "Gestion budgétaire"

    def ready(self):
        from . import signals  # noqa: F401  (branche la réaction aux validations)
