from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q, Sum

from apps.catalog.models import Product
from apps.common.models import ActorTrackedModel, TimeStampedModel
from apps.inventory.models import StockBalance
from apps.orders.models import CommercialRequest, CommercialRequestLine
from apps.traceability.models import Batch, QualityStatus, SerialNumber
from apps.warehouses.models import Warehouse, WarehouseLocation


class ProtectedReservationQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Las reservas solo pueden cambiar mediante servicios.")

    def delete(self):
        raise ValidationError("Las reservas y su historial no pueden eliminarse.")

    def service_update(self, **kwargs):
        return super().update(**kwargs)


class StockReservation(ActorTrackedModel, TimeStampedModel):
    class Status(models.TextChoices):
        PARTIALLY_RESERVED = "PARTIALLY_RESERVED", "Parcialmente reservada"
        RESERVED = "RESERVED", "Reservada"
        RELEASED = "RELEASED", "Liberada"
        CANCELLED = "CANCELLED", "Cancelada"
        EXPIRED = "EXPIRED", "Vencida"

    class ReservationMode(models.TextChoices):
        FULL_ONLY = "FULL_ONLY", "Solo completa"
        ALLOW_PARTIAL = "ALLOW_PARTIAL", "Permitir parcial"

    ACTIVE_STATUSES = {Status.PARTIALLY_RESERVED, Status.RESERVED}
    TERMINAL_STATUSES = {Status.RELEASED, Status.CANCELLED, Status.EXPIRED}

    commercial_request = models.ForeignKey(
        CommercialRequest,
        verbose_name="solicitud comercial",
        related_name="stock_reservations",
        on_delete=models.PROTECT,
    )
    status = models.CharField("estado", max_length=24, choices=Status.choices, db_index=True)
    reservation_mode = models.CharField("modo", max_length=20, choices=ReservationMode.choices)
    preferred_warehouse = models.ForeignKey(
        Warehouse,
        verbose_name="almacén preferido",
        related_name="preferred_stock_reservations",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    allow_cross_warehouse = models.BooleanField("permitir varios almacenes", default=True)
    request_version = models.PositiveIntegerField("versión aprobada de solicitud")
    expires_at = models.DateTimeField("vence el", null=True, blank=True, db_index=True)
    reserved_at = models.DateTimeField("reservada el", db_index=True)
    reserved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="reservada por",
        related_name="stock_reservations_created",
        on_delete=models.PROTECT,
    )
    released_at = models.DateTimeField("liberada el", null=True, blank=True)
    released_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="liberada por",
        related_name="stock_reservations_released",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    release_reason = models.CharField("motivo de liberación", max_length=500, blank=True)
    version = models.PositiveIntegerField("versión", default=1)
    objects = ProtectedReservationQuerySet.as_manager()

    class Meta:
        ordering = ("-reserved_at", "-pk")
        verbose_name = "reserva de inventario"
        verbose_name_plural = "reservas de inventario"
        permissions = [
            ("preview_stock_reservation", "Puede consultar propuestas de reserva"),
            ("create_stock_reservation", "Puede crear reservas completas"),
            ("create_partial_stock_reservation", "Puede crear reservas parciales"),
            ("top_up_stock_reservation", "Puede completar reservas parciales"),
            ("release_stock_reservation", "Puede liberar reservas"),
            ("process_expired_stock_reservations", "Puede procesar reservas vencidas"),
            ("view_all_stock_reservations", "Puede consultar todas las reservas"),
            ("view_own_stock_reservation", "Puede consultar reservas propias"),
            ("view_reservation_ledger", "Puede consultar el libro de reservas"),
            ("view_reservation_audit", "Puede consultar la auditoría de reservas"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=("commercial_request",),
                condition=Q(status__in=("PARTIALLY_RESERVED", "RESERVED")),
                name="reservations_one_active_per_request",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1), name="reservations_version_positive"
            ),
        ]
        indexes = [
            models.Index(fields=("commercial_request", "status"), name="reserv_req_status_idx"),
            models.Index(fields=("status", "expires_at"), name="reserv_status_expiry_idx"),
            models.Index(fields=("preferred_warehouse",), name="reserv_preferred_wh_idx"),
            models.Index(fields=("reserved_at",), name="reserv_reserved_at_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.reservation_number} · {self.commercial_request.request_number}"

    @property
    def reservation_number(self) -> str:
        return f"RSV-{self.pk:08d}" if self.pk else "RSV-NUEVA"

    @property
    def is_active(self) -> bool:
        return self.status in self.ACTIVE_STATUSES

    @property
    def total_requested_quantity(self) -> Decimal:
        return sum((line.requested_quantity_snapshot for line in self.lines.all()), Decimal("0"))

    @property
    def total_reserved_quantity(self) -> Decimal:
        return sum((line.reserved_quantity for line in self.lines.all()), Decimal("0"))

    @property
    def total_shortage_quantity(self) -> Decimal:
        return max(self.total_requested_quantity - self.total_reserved_quantity, Decimal("0"))

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.commercial_request_id:
            if self.commercial_request.status != CommercialRequest.Status.APPROVED:
                errors["commercial_request"] = "Solo una solicitud aprobada puede reservarse."
            if self.request_version != self.commercial_request.version:
                errors["request_version"] = "La versión no coincide con la solicitud aprobada."
        if not self.allow_cross_warehouse and not self.preferred_warehouse_id:
            errors["preferred_warehouse"] = "Debes elegir un almacén cuando no se permite cruce."
        if self.preferred_warehouse_id and not self.preferred_warehouse.can_accept_reservations:
            errors["preferred_warehouse"] = "El almacén preferido no admite reservas."
        if not self.pk and self.expires_at:
            from django.utils import timezone

            if self.expires_at <= timezone.now():
                errors["expires_at"] = "El vencimiento debe estar en el futuro."
        if not self.reserved_by_id or not self.reserved_by.is_active:
            errors["reserved_by"] = "El usuario que reserva debe estar activo."
        if self.version < 1:
            errors["version"] = "La versión debe iniciar en uno."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:  # noqa: DJ012
        if self.pk:
            persisted = type(self).objects.filter(pk=self.pk).values("status").first()
            if persisted and not getattr(self, "_reservation_service_write", False):
                raise ValidationError("Las reservas solo pueden cambiar mediante servicios.")
            if persisted and persisted["status"] in self.TERMINAL_STATUSES:
                raise ValidationError("Una reserva terminal es inmutable.")
        elif not getattr(self, "_reservation_service_write", False):
            raise ValidationError("Las reservas solo pueden crearse mediante servicios.")
        super().save(*args, **kwargs)
        if hasattr(self, "_reservation_service_write"):
            del self._reservation_service_write

    def delete(self, *args, **kwargs):
        raise ValidationError("Las reservas no pueden eliminarse.")


class ImmutableReservationChildQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("El historial de reservas es inmutable.")

    def delete(self):
        raise ValidationError("El historial de reservas es inmutable.")


class StockReservationLine(models.Model):
    reservation = models.ForeignKey(
        StockReservation, related_name="lines", on_delete=models.PROTECT
    )
    commercial_request_line = models.ForeignKey(
        CommercialRequestLine, related_name="reservation_lines", on_delete=models.PROTECT
    )
    line_number = models.PositiveIntegerField("línea")
    product = models.ForeignKey(
        Product, related_name="stock_reservation_lines", on_delete=models.PROTECT
    )
    requested_quantity_snapshot = models.DecimalField(
        "cantidad solicitada", max_digits=20, decimal_places=6
    )
    created_at = models.DateTimeField("creada el", auto_now_add=True)
    objects = ImmutableReservationChildQuerySet.as_manager()

    class Meta:
        ordering = ("line_number", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("reservation", "commercial_request_line"),
                name="reserv_line_request_line_uniq",
            ),
            models.UniqueConstraint(
                fields=("reservation", "line_number"), name="reserv_line_number_uniq"
            ),
            models.CheckConstraint(
                condition=Q(requested_quantity_snapshot__gt=0),
                name="reserv_line_requested_positive",
            ),
        ]
        indexes = [models.Index(fields=("reservation", "product"), name="reserv_line_prod_idx")]

    def __str__(self) -> str:
        return f"{self.reservation.reservation_number} · línea {self.line_number}"

    @property
    def reserved_quantity(self) -> Decimal:
        prefetched = getattr(self, "_prefetched_objects_cache", {}).get("allocations")
        if prefetched is not None:
            return sum(
                (item.quantity for item in prefetched if item.status == item.Status.ACTIVE),
                Decimal("0"),
            )
        return self.allocations.filter(status=StockReservationAllocation.Status.ACTIVE).aggregate(
            total=Sum("quantity")
        )["total"] or Decimal("0")

    @property
    def shortage_quantity(self) -> Decimal:
        return max(self.requested_quantity_snapshot - self.reserved_quantity, Decimal("0"))

    @property
    def is_fully_reserved(self) -> bool:
        return self.shortage_quantity == 0

    def clean(self) -> None:
        super().clean()
        errors = {}
        if self.commercial_request_line_id and self.reservation_id:
            if self.commercial_request_line.request_id != self.reservation.commercial_request_id:
                errors["commercial_request_line"] = "La línea no pertenece a la solicitud."
            if self.product_id != self.commercial_request_line.product_id:
                errors["product"] = "El producto no coincide con la línea comercial."
            if self.requested_quantity_snapshot != self.commercial_request_line.requested_quantity:
                errors["requested_quantity_snapshot"] = (
                    "La cantidad debe copiar exactamente la línea comercial."
                )
        if self.requested_quantity_snapshot is not None and self.requested_quantity_snapshot <= 0:
            errors["requested_quantity_snapshot"] = "La cantidad debe ser positiva."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:  # noqa: DJ012
        if self.pk or not getattr(self, "_reservation_service_write", False):
            raise ValidationError("Las líneas de reserva son inmutables.")
        super().save(*args, **kwargs)
        if hasattr(self, "_reservation_service_write"):
            del self._reservation_service_write

    def delete(self, *args, **kwargs):
        raise ValidationError("Las líneas de reserva no pueden eliminarse.")


class StockReservationAllocation(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Activa"
        RELEASED = "RELEASED", "Liberada"
        CANCELLED = "CANCELLED", "Cancelada"
        EXPIRED = "EXPIRED", "Vencida"

    reservation_line = models.ForeignKey(
        StockReservationLine, related_name="allocations", on_delete=models.PROTECT
    )
    stock_balance = models.ForeignKey(
        StockBalance, related_name="reservation_allocations", on_delete=models.PROTECT
    )
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT)
    location = models.ForeignKey(WarehouseLocation, null=True, blank=True, on_delete=models.PROTECT)
    batch = models.ForeignKey(Batch, null=True, blank=True, on_delete=models.PROTECT)
    serial_number = models.ForeignKey(SerialNumber, null=True, blank=True, on_delete=models.PROTECT)
    quality_status = models.CharField(max_length=24, choices=QualityStatus.choices)
    quantity = models.DecimalField(max_digits=20, decimal_places=6)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)
    reserved_at = models.DateTimeField()
    reserved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, related_name="stock_allocations_created", on_delete=models.PROTECT
    )
    released_at = models.DateTimeField(null=True, blank=True)
    released_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="stock_allocations_released",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    release_reason = models.CharField(max_length=500, blank=True)
    objects = ProtectedReservationQuerySet.as_manager()

    class Meta:
        ordering = ("reserved_at", "pk")
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gt=0), name="reserv_alloc_qty_positive"),
            models.CheckConstraint(
                condition=~Q(serial_number__isnull=False) | Q(quantity=1),
                name="reserv_alloc_serial_unit",
            ),
            models.UniqueConstraint(
                fields=("serial_number",),
                condition=Q(status="ACTIVE", serial_number__isnull=False),
                name="reserv_alloc_active_serial_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=("reservation_line", "status"), name="reserv_alloc_line_status"),
            models.Index(fields=("stock_balance", "status"), name="reserv_alloc_balance_status"),
            models.Index(fields=("product", "warehouse"), name="reserv_alloc_prod_wh"),
            models.Index(fields=("batch", "status"), name="reserv_alloc_batch_status"),
            models.Index(fields=("serial_number", "status"), name="reserv_alloc_serial_status"),
        ]

    def __str__(self) -> str:
        return f"{self.reservation_line} · {self.quantity}"

    def clean(self) -> None:
        super().clean()
        errors = {}
        if self.quantity is not None and self.quantity <= 0:
            errors["quantity"] = "La cantidad debe ser positiva."
        if self.stock_balance_id:
            balance = self.stock_balance
            dimensions = (
                self.product_id,
                self.warehouse_id,
                self.location_id,
                self.batch_id,
                self.serial_number_id,
                self.quality_status,
            )
            expected = (
                balance.product_id,
                balance.warehouse_id,
                balance.location_id,
                balance.batch_id,
                balance.serial_number_id,
                balance.quality_status,
            )
            if dimensions != expected:
                errors["stock_balance"] = "Las dimensiones no coinciden con el saldo."
            if (
                not self.pk
                and self.status == self.Status.ACTIVE
                and self.quantity is not None
                and self.quantity > balance.allocatable_quantity
            ):
                errors["quantity"] = "El saldo no tiene cantidad asignable suficiente."
        if self.quality_status != QualityStatus.RELEASED:
            errors["quality_status"] = "Solo stock liberado puede reservarse."
        if self.warehouse_id and not self.warehouse.can_accept_reservations:
            errors["warehouse"] = "El almacén no admite reservas."
        if self.location_id and (
            not self.location.is_active or self.location.warehouse_id != self.warehouse_id
        ):
            errors["location"] = "La ubicación no está activa o no pertenece al almacén."
        if self.batch_id and (not self.batch.is_active or self.batch.is_expired):
            errors["batch"] = "El lote debe estar activo y vigente."
        if self.serial_number_id and not self.serial_number.is_active:
            errors["serial_number"] = "La serie debe estar activa."
        if self.product_id:
            if not self.product.is_active:
                errors["product"] = "El producto debe estar activo."
            mode = self.product.tracking_mode
            if mode == Product.TrackingMode.NONE and (self.batch_id or self.serial_number_id):
                errors["product"] = "El producto no admite trazabilidad."
            if mode == Product.TrackingMode.BATCH and (not self.batch_id or self.serial_number_id):
                errors["batch"] = "El producto requiere exclusivamente un lote."
            if mode == Product.TrackingMode.SERIAL and (
                not self.serial_number_id or self.batch_id or self.quantity != Decimal("1")
            ):
                errors["serial_number"] = "El producto requiere una serie y cantidad uno."
        if not self.reserved_by_id or not self.reserved_by.is_active:
            errors["reserved_by"] = "El usuario que reserva debe estar activo."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:  # noqa: DJ012
        if self.pk:
            if not getattr(self, "_reservation_service_write", False):
                raise ValidationError("Las asignaciones solo cambian mediante servicios.")
        elif not getattr(self, "_reservation_service_write", False):
            raise ValidationError("Las asignaciones solo se crean mediante servicios.")
        super().save(*args, **kwargs)
        if hasattr(self, "_reservation_service_write"):
            del self._reservation_service_write

    def delete(self, *args, **kwargs):
        raise ValidationError("Las asignaciones no pueden eliminarse.")


class ReservationLedgerEntry(models.Model):
    class EventType(models.TextChoices):
        RESERVED = "RESERVED", "Reservado"
        RELEASED = "RELEASED", "Liberado"
        CANCELLED = "CANCELLED", "Cancelado"
        EXPIRED = "EXPIRED", "Vencido"

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    effective_at = models.DateTimeField(db_index=True)
    reservation = models.ForeignKey(
        StockReservation, related_name="ledger_entries", on_delete=models.PROTECT
    )
    reservation_line = models.ForeignKey(
        StockReservationLine, related_name="ledger_entries", on_delete=models.PROTECT
    )
    allocation = models.ForeignKey(
        StockReservationAllocation, related_name="ledger_entries", on_delete=models.PROTECT
    )
    stock_balance = models.ForeignKey(
        StockBalance, related_name="reservation_ledger_entries", on_delete=models.PROTECT
    )
    event_type = models.CharField(max_length=12, choices=EventType.choices)
    quantity_delta = models.DecimalField(max_digits=20, decimal_places=6)
    reserved_balance_after = models.DecimalField(max_digits=20, decimal_places=6)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    reason = models.CharField(max_length=500, blank=True)
    objects = ImmutableReservationChildQuerySet.as_manager()

    class Meta:
        ordering = ("effective_at", "pk")
        constraints = [
            models.CheckConstraint(
                condition=~Q(quantity_delta=0), name="reserv_ledger_delta_nonzero"
            ),
            models.CheckConstraint(
                condition=Q(reserved_balance_after__gte=0), name="reserv_ledger_balance_nonnegative"
            ),
            models.UniqueConstraint(
                fields=("allocation", "event_type"), name="reserv_ledger_alloc_event_uniq"
            ),
        ]
        indexes = [
            models.Index(fields=("reservation", "effective_at"), name="reserv_ledger_res_date"),
            models.Index(fields=("stock_balance", "effective_at"), name="reserv_ledger_bal_date"),
        ]

    def __str__(self) -> str:
        return f"{self.reservation.reservation_number} · {self.quantity_delta}"

    def clean(self) -> None:
        super().clean()
        if self.event_type == self.EventType.RESERVED and self.quantity_delta <= 0:
            raise ValidationError("Una reserva requiere delta positivo.")
        if self.event_type != self.EventType.RESERVED and self.quantity_delta >= 0:
            raise ValidationError("Una liberación requiere delta negativo.")
        if self.allocation_id:
            if self.reservation_id != self.allocation.reservation_line.reservation_id:
                raise ValidationError("La reserva no coincide con la asignación.")
            if self.reservation_line_id != self.allocation.reservation_line_id:
                raise ValidationError("La línea no coincide con la asignación.")
            if self.stock_balance_id != self.allocation.stock_balance_id:
                raise ValidationError("El saldo no coincide con la asignación.")
            if abs(self.quantity_delta) != self.allocation.quantity:
                raise ValidationError("El delta debe coincidir con la asignación.")

    def save(self, *args, **kwargs) -> None:  # noqa: DJ012
        if self.pk or not getattr(self, "_reservation_service_write", False):
            raise ValidationError("El libro de reservas es inmutable y de escritura interna.")
        super().save(*args, **kwargs)
        if hasattr(self, "_reservation_service_write"):
            del self._reservation_service_write

    def delete(self, *args, **kwargs):
        raise ValidationError("El libro de reservas es inmutable.")
