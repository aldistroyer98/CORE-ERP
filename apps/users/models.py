from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    """Internal CORE ERP user authenticated with Django's username flow."""

    employee_code = models.CharField(
        "código de empleado",
        max_length=50,
        unique=True,
        null=True,
        blank=True,
    )
    phone = models.CharField("teléfono", max_length=32, blank=True)
    job_title = models.CharField("cargo", max_length=150, blank=True)
    must_change_password = models.BooleanField(
        "debe cambiar la contraseña",
        default=False,
    )
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta(AbstractUser.Meta):
        permissions = [
            ("manage_users", "Puede gestionar usuarios"),
            ("assign_roles", "Puede asignar roles"),
            ("view_security_audit", "Puede consultar la auditoría de seguridad"),
        ]

    @property
    def display_name(self) -> str:
        """Return a friendly name without requiring profile data."""
        return self.get_full_name().strip() or self.username

    def save(self, *args, **kwargs) -> None:
        """Normalize optional identifiers and email before persistence."""
        self.employee_code = self.employee_code.strip() if self.employee_code else None
        self.email = self.email.strip().lower() if self.email else ""
        super().save(*args, **kwargs)
