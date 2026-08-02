from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower

from apps.common.models import ActivatableModel, ActorTrackedModel, TimeStampedModel
from apps.common.normalization import normalize_code, normalize_spaces


class ProtectedWarehouseAccessQuerySet(models.QuerySet):
    """Keep warehouse access changes behind the audited service layer."""

    def update(self, **kwargs):
        raise ValidationError("Los accesos por almacén solo pueden cambiar mediante servicios.")

    def delete(self):
        raise ValidationError("Los accesos por almacén no pueden eliminarse.")

    def service_update(self, **kwargs):
        return super().update(**kwargs)


class Warehouse(ActivatableModel, ActorTrackedModel, TimeStampedModel):
    class WarehouseKind(models.TextChoices):
        GENERAL = "GENERAL", "General"
        REAGENTS = "REAGENTS", "Reactivos"
        MEDICAL_EQUIPMENT = "MEDICAL_EQUIPMENT", "Equipos médicos"
        SPARE_PARTS = "SPARE_PARTS", "Repuestos"
        COLD_CHAIN = "COLD_CHAIN", "Cadena de frío"
        QUARANTINE = "QUARANTINE", "Cuarentena"
        OBSERVED = "OBSERVED", "Observados"
        EXPIRED = "EXPIRED", "Vencidos"
        RETURNS = "RETURNS", "Devoluciones"
        IN_TRANSIT = "IN_TRANSIT", "En tránsito"
        OTHER = "OTHER", "Otro"

    code = models.CharField("código", max_length=50)
    name = models.CharField("nombre", max_length=150, db_index=True)
    warehouse_kind = models.CharField(
        "clasificación operativa",
        max_length=30,
        choices=WarehouseKind.choices,
        db_index=True,
    )
    description = models.TextField("descripción", blank=True)
    address = models.CharField("dirección", max_length=255, blank=True)
    responsible_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="responsable",
        related_name="warehouses_responsible_for",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    allows_commercial_reservations = models.BooleanField(
        "admite reservas comerciales", default=False, db_index=True
    )
    reservation_priority = models.PositiveIntegerField("prioridad de reserva", default=100)

    class Meta:
        ordering = ("code",)
        verbose_name = "almacén"
        verbose_name_plural = "almacenes"
        constraints = [
            models.UniqueConstraint(Lower("code"), name="warehouses_warehouse_code_ci_uniq"),
            models.CheckConstraint(
                condition=Q(reservation_priority__gte=0),
                name="warehouses_reservation_priority_nonnegative",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.code} · {self.name}"

    def clean(self) -> None:
        self.code = normalize_code(self.code)
        self.name = normalize_spaces(self.name)
        self.address = normalize_spaces(self.address)
        super().clean()
        if self.responsible_user_id and not self.responsible_user.is_active:
            raise ValidationError(
                {"responsible_user": "El responsable debe ser un usuario activo."}
            )
        if self.allows_commercial_reservations and self.warehouse_kind in {
            self.WarehouseKind.QUARANTINE,
            self.WarehouseKind.OBSERVED,
            self.WarehouseKind.EXPIRED,
            self.WarehouseKind.RETURNS,
            self.WarehouseKind.IN_TRANSIT,
        }:
            raise ValidationError(
                {"allows_commercial_reservations": "Este tipo de almacén no admite reservas."}
            )

    @property
    def can_accept_reservations(self) -> bool:
        return bool(
            self.is_active
            and self.allows_commercial_reservations
            and self.warehouse_kind
            not in {
                self.WarehouseKind.QUARANTINE,
                self.WarehouseKind.OBSERVED,
                self.WarehouseKind.EXPIRED,
                self.WarehouseKind.RETURNS,
                self.WarehouseKind.IN_TRANSIT,
            }
        )

    def save(self, *args, **kwargs) -> None:
        self.code = normalize_code(self.code)
        self.name = normalize_spaces(self.name)
        self.address = normalize_spaces(self.address)
        super().save(*args, **kwargs)


class WarehouseLocation(ActivatableModel, ActorTrackedModel, TimeStampedModel):
    warehouse = models.ForeignKey(
        Warehouse,
        verbose_name="almacén",
        related_name="locations",
        on_delete=models.PROTECT,
    )
    code = models.CharField("código", max_length=50)
    name = models.CharField("nombre", max_length=150, blank=True, db_index=True)
    aisle = models.CharField("pasillo", max_length=50, blank=True)
    rack = models.CharField("rack", max_length=50, blank=True)
    shelf = models.CharField("estante", max_length=50, blank=True)
    bin = models.CharField("posición", max_length=50, blank=True)
    description = models.TextField("descripción", blank=True)

    class Meta:
        ordering = ("warehouse", "code")
        verbose_name = "ubicación de almacén"
        verbose_name_plural = "ubicaciones de almacén"
        constraints = [
            models.UniqueConstraint(
                models.F("warehouse"),
                Lower("code"),
                name="warehouses_location_code_ci_uniq",
            )
        ]

    def __str__(self) -> str:
        return f"{self.warehouse.code} · {self.code}"

    def clean(self) -> None:
        self.code = normalize_code(self.code)
        self.name = normalize_spaces(self.name)
        self.aisle = normalize_spaces(self.aisle)
        self.rack = normalize_spaces(self.rack)
        self.shelf = normalize_spaces(self.shelf)
        self.bin = normalize_spaces(self.bin)
        super().clean()
        if self.is_active and self.warehouse_id and not self.warehouse.is_active:
            raise ValidationError({"is_active": "Una ubicación activa requiere un almacén activo."})

    def save(self, *args, **kwargs) -> None:
        self.code = normalize_code(self.code)
        self.name = normalize_spaces(self.name)
        self.aisle = normalize_spaces(self.aisle)
        self.rack = normalize_spaces(self.rack)
        self.shelf = normalize_spaces(self.shelf)
        self.bin = normalize_spaces(self.bin)
        super().save(*args, **kwargs)


class WarehouseUserAccess(ActivatableModel, ActorTrackedModel, TimeStampedModel):
    class AccessLevel(models.TextChoices):
        VIEW = "VIEW", "Consulta"
        OPERATE = "OPERATE", "Operación"
        MANAGE = "MANAGE", "Gestión"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="usuario",
        related_name="warehouse_accesses",
        on_delete=models.PROTECT,
    )
    warehouse = models.ForeignKey(
        Warehouse,
        verbose_name="almacén",
        related_name="user_accesses",
        on_delete=models.PROTECT,
    )
    access_level = models.CharField(
        "nivel de acceso",
        max_length=12,
        choices=AccessLevel.choices,
        db_index=True,
    )
    version = models.PositiveIntegerField("versión", default=1)
    objects = ProtectedWarehouseAccessQuerySet.as_manager()

    class Meta:
        ordering = ("warehouse__code", "user__username")
        verbose_name = "acceso de usuario a almacén"
        verbose_name_plural = "accesos de usuarios a almacenes"
        permissions = [
            ("manage_warehouse_access", "Puede gestionar accesos por almacén"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=("user", "warehouse"),
                name="warehouses_access_user_warehouse_uniq",
            ),
            models.CheckConstraint(
                condition=Q(access_level__in=("VIEW", "OPERATE", "MANAGE")),
                name="warehouses_access_level_valid",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1),
                name="warehouses_access_version_positive",
            ),
        ]
        indexes = [
            models.Index(
                fields=("user", "is_active", "access_level"),
                name="wh_access_user_state_idx",
            ),
            models.Index(
                fields=("warehouse", "is_active", "access_level"),
                name="wh_access_wh_state_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user} · {self.warehouse.code} · {self.get_access_level_display()}"

    def clean(self) -> None:
        super().clean()
        errors = {}
        must_validate_principals = self._state.adding or self.is_active
        if must_validate_principals and self.user_id and not self.user.is_active:
            errors["user"] = "El usuario debe estar activo para crear o activar el acceso."
        if must_validate_principals and self.warehouse_id and not self.warehouse.is_active:
            errors["warehouse"] = "El almacén debe estar activo para crear o activar el acceso."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:
        if not getattr(self, "_warehouse_access_service_write", False):
            raise ValidationError("Los accesos por almacén solo pueden cambiar mediante servicios.")
        try:
            super().save(*args, **kwargs)
        finally:
            del self._warehouse_access_service_write

    def delete(self, *args, **kwargs):
        raise ValidationError("Los accesos por almacén no pueden eliminarse.")
