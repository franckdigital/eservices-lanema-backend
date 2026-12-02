from django.apps import AppConfig


class PayrollConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "payroll"
    verbose_name = "Charges de personnel et paie"

    def ready(self):
        from . import signals  # noqa: F401
