import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="SecurityAuditEvent",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="fecha"),
                ),
                (
                    "event_type",
                    models.CharField(
                        choices=[
                            ("LOGIN_SUCCEEDED", "Inicio de sesión correcto"),
                            ("LOGIN_FAILED", "Inicio de sesión fallido"),
                            ("LOGOUT", "Cierre de sesión"),
                            ("USER_CREATED", "Usuario creado"),
                            ("USER_UPDATED", "Usuario actualizado"),
                            ("USER_ACTIVATED", "Usuario activado"),
                            ("USER_DEACTIVATED", "Usuario desactivado"),
                            ("ROLES_CHANGED", "Roles modificados"),
                            ("PASSWORD_CHANGED", "Contraseña modificada"),
                        ],
                        db_index=True,
                        max_length=32,
                        verbose_name="tipo",
                    ),
                ),
                (
                    "ip_address",
                    models.GenericIPAddressField(
                        blank=True,
                        null=True,
                        verbose_name="dirección IP",
                    ),
                ),
                (
                    "user_agent",
                    models.CharField(
                        blank=True,
                        max_length=255,
                        verbose_name="agente de usuario",
                    ),
                ),
                ("metadata", models.JSONField(blank=True, default=dict, verbose_name="metadatos")),
                (
                    "actor",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="security_events_performed",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="actor",
                    ),
                ),
                (
                    "target_user",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="security_events_received",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="usuario objetivo",
                    ),
                ),
            ],
            options={
                "verbose_name": "evento de auditoría de seguridad",
                "verbose_name_plural": "eventos de auditoría de seguridad",
                "ordering": ("-created_at", "-pk"),
            },
        ),
    ]
