import json

from django.conf import settings
from django.db import models


class SecurityAuditEvent(models.Model):
    class EventType(models.TextChoices):
        LOGIN_SUCCEEDED = "LOGIN_SUCCEEDED", "Inicio de sesión correcto"
        LOGIN_FAILED = "LOGIN_FAILED", "Inicio de sesión fallido"
        LOGOUT = "LOGOUT", "Cierre de sesión"
        USER_CREATED = "USER_CREATED", "Usuario creado"
        USER_UPDATED = "USER_UPDATED", "Usuario actualizado"
        USER_ACTIVATED = "USER_ACTIVATED", "Usuario activado"
        USER_DEACTIVATED = "USER_DEACTIVATED", "Usuario desactivado"
        ROLES_CHANGED = "ROLES_CHANGED", "Roles modificados"
        PASSWORD_CHANGED = "PASSWORD_CHANGED", "Contraseña modificada"

    created_at = models.DateTimeField("fecha", auto_now_add=True, db_index=True)
    event_type = models.CharField("tipo", max_length=32, choices=EventType.choices, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="actor",
        related_name="security_events_performed",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    target_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="usuario objetivo",
        related_name="security_events_received",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    ip_address = models.GenericIPAddressField("dirección IP", null=True, blank=True)
    user_agent = models.CharField("agente de usuario", max_length=255, blank=True)
    metadata = models.JSONField("metadatos", default=dict, blank=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        verbose_name = "evento de auditoría de seguridad"
        verbose_name_plural = "eventos de auditoría de seguridad"

    def __str__(self) -> str:
        return f"{self.get_event_type_display()} · {self.created_at:%Y-%m-%d %H:%M:%S}"

    @property
    def metadata_display(self) -> str:
        return json.dumps(self.metadata, ensure_ascii=False, indent=2, sort_keys=True)
