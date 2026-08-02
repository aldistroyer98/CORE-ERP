from django.apps import AppConfig


class AuditConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.audit"
    verbose_name = "Auditoría de seguridad"

    def ready(self) -> None:
        from . import signals  # noqa: F401
