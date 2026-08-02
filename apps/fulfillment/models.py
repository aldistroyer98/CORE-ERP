from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

from apps.catalog.models import Product
from apps.common.models import ActorTrackedModel, TimeStampedModel
from apps.orders.models import CommercialRequest, CommercialRequestLine
from apps.reservations.models import StockReservation, StockReservationAllocation
from apps.traceability.models import Batch, QualityStatus, SerialNumber
from apps.warehouses.models import Warehouse, WarehouseLocation


class ProtectedOperationalQuerySet(models.QuerySet):
    """Block business writes that bypass the fulfillment services."""

    def update(self, **kwargs):
        raise ValidationError("Los registros de fulfillment solo cambian mediante servicios.")

    def service_update(self, **kwargs):
        return super().update(**kwargs)

    def delete(self):
        raise ValidationError("El historial de fulfillment no puede eliminarse.")


class ServiceWriteModel:
    service_flag = "_fulfillment_service_write"

    def _require_service_write(self) -> None:
        if not getattr(self, self.service_flag, False):
            raise ValidationError(
                "El registro solo puede cambiar mediante servicios de fulfillment."
            )

    def _save_from_service(self, *args, **kwargs) -> None:
        self._require_service_write()
        try:
            super().save(*args, **kwargs)
        finally:
            if hasattr(self, self.service_flag):
                delattr(self, self.service_flag)


class FulfillmentOrder(ServiceWriteModel, ActorTrackedModel, TimeStampedModel):
    class Status(models.TextChoices):
        RELEASED_TO_WAREHOUSE = "RELEASED_TO_WAREHOUSE", "Liberado a almacén"
        IN_PICKING = "IN_PICKING", "En picking"
        PICKING_DISCREPANCY = "PICKING_DISCREPANCY", "Discrepancia de picking"
        PICKED = "PICKED", "Recogido"
        VERIFIED = "VERIFIED", "Verificado"
        PACKING = "PACKING", "En embalaje"
        PACKED = "PACKED", "Embalado"
        PARTIALLY_DISPATCHED = "PARTIALLY_DISPATCHED", "Despachado parcialmente"
        DISPATCHED = "DISPATCHED", "Despachado"
        PARTIALLY_DELIVERED = "PARTIALLY_DELIVERED", "Entregado parcialmente"
        DELIVERED = "DELIVERED", "Entregado"
        CLOSED = "CLOSED", "Cerrado"
        CANCELLED = "CANCELLED", "Cancelado"

    TERMINAL_STATUSES = {Status.CLOSED, Status.CANCELLED}
    ACTIVE_STATUSES = set(Status.values) - TERMINAL_STATUSES

    commercial_request = models.ForeignKey(
        CommercialRequest,
        related_name="fulfillment_orders",
        on_delete=models.PROTECT,
    )
    reservation = models.ForeignKey(
        StockReservation,
        related_name="fulfillment_orders",
        on_delete=models.PROTECT,
    )
    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.RELEASED_TO_WAREHOUSE,
        db_index=True,
    )
    priority_snapshot = models.CharField(
        max_length=10,
        choices=CommercialRequest.Priority.choices,
    )
    requested_delivery_date_snapshot = models.DateField(db_index=True)
    allow_partial_fulfillment = models.BooleanField(default=False)
    partial_fulfillment_reason = models.TextField(blank=True)
    released_at = models.DateTimeField()
    released_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="fulfillment_orders_released",
        on_delete=models.PROTECT,
    )
    completed_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="fulfillment_orders_closed",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="fulfillment_orders_cancelled",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    cancellation_reason = models.TextField(blank=True)
    version = models.PositiveIntegerField(default=1)
    objects = ProtectedOperationalQuerySet.as_manager()

    class Meta:
        ordering = ("-created_at", "-pk")
        permissions = [
            ("release_to_warehouse", "Puede liberar solicitudes a almacén"),
            ("view_fulfillment_orders", "Puede consultar órdenes de fulfillment"),
            ("assign_picking", "Puede asignar picking"),
            ("perform_picking", "Puede ejecutar picking"),
            ("verify_picking", "Puede verificar picking"),
            ("resolve_picking_discrepancy", "Puede resolver discrepancias de picking"),
            ("manage_packages", "Puede gestionar paquetes"),
            ("allow_partial_fulfillment", "Puede autorizar fulfillment parcial"),
            ("view_fulfillment_audit", "Puede consultar auditoría de fulfillment"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=("commercial_request",),
                condition=~Q(status__in=("CLOSED", "CANCELLED")),
                name="fulfillment_active_request_uniq",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1),
                name="fulfillment_order_version_positive",
            ),
            models.CheckConstraint(
                condition=Q(allow_partial_fulfillment=False) | ~Q(partial_fulfillment_reason=""),
                name="fulfillment_partial_reason_required",
            ),
        ]
        indexes = [
            models.Index(
                fields=("status", "requested_delivery_date_snapshot"), name="fulfill_status_due"
            ),
            models.Index(fields=("commercial_request", "status"), name="fulfill_request_status"),
            models.Index(fields=("reservation", "status"), name="fulfill_reserv_status"),
        ]

    @property
    def fulfillment_number(self) -> str:
        return f"FUL-{self.pk:08d}" if self.pk else "FUL-NUEVA"

    @property
    def is_terminal(self) -> bool:
        return self.status in self.TERMINAL_STATUSES

    def __str__(self) -> str:
        return self.fulfillment_number

    def clean(self) -> None:
        super().clean()
        errors = {}
        if self.version < 1:
            errors["version"] = "La versión debe ser positiva."
        if not self.pk and self.commercial_request_id:
            if self.commercial_request.status != CommercialRequest.Status.APPROVED:
                errors["commercial_request"] = "La solicitud comercial debe estar aprobada."
        if self.reservation_id and self.commercial_request_id:
            if self.reservation.commercial_request_id != self.commercial_request_id:
                errors["reservation"] = "La reserva no pertenece a la solicitud comercial."
        if self.allow_partial_fulfillment and not self.partial_fulfillment_reason.strip():
            errors["partial_fulfillment_reason"] = "Debes justificar el fulfillment parcial."
        if self.released_by_id and not self.released_by.is_active:
            errors["released_by"] = "El actor de liberación debe estar activo."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:
        if self.pk:
            persisted = type(self).objects.filter(pk=self.pk).values("status").first()
            if persisted and persisted["status"] in self.TERMINAL_STATUSES:
                raise ValidationError("Las órdenes de fulfillment terminales son inmutables.")
        self._save_from_service(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Las órdenes de fulfillment no pueden eliminarse.")


class PickingList(ServiceWriteModel, ActorTrackedModel, TimeStampedModel):
    class Status(models.TextChoices):
        UNASSIGNED = "UNASSIGNED", "Sin asignar"
        ASSIGNED = "ASSIGNED", "Asignado"
        IN_PROGRESS = "IN_PROGRESS", "En curso"
        DISCREPANCY = "DISCREPANCY", "Con discrepancia"
        PICKED = "PICKED", "Recogido"
        VERIFIED = "VERIFIED", "Verificado"
        CANCELLED = "CANCELLED", "Cancelado"

    TERMINAL_STATUSES = {Status.CANCELLED}

    fulfillment_order = models.ForeignKey(
        FulfillmentOrder,
        related_name="picking_lists",
        on_delete=models.PROTECT,
    )
    warehouse = models.ForeignKey(
        Warehouse,
        related_name="picking_lists",
        on_delete=models.PROTECT,
    )
    wave_number = models.PositiveIntegerField()
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.UNASSIGNED,
        db_index=True,
    )
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="assigned_picking_lists",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    started_at = models.DateTimeField(null=True, blank=True)
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="picking_lists_started",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="picking_lists_completed",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="picking_lists_verified",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    verification_notes = models.TextField(blank=True)
    version = models.PositiveIntegerField(default=1)
    objects = ProtectedOperationalQuerySet.as_manager()

    class Meta:
        ordering = ("fulfillment_order_id", "warehouse__code", "wave_number", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("fulfillment_order", "warehouse", "wave_number"),
                name="fulfillment_pick_wave_uniq",
            ),
            models.CheckConstraint(
                condition=Q(wave_number__gte=1),
                name="fulfillment_wave_positive",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1),
                name="fulfillment_pick_version_positive",
            ),
        ]
        indexes = [
            models.Index(fields=("warehouse", "status"), name="fulfill_pick_wh_status"),
            models.Index(fields=("assigned_to", "status"), name="fulfill_pick_user_status"),
        ]

    @property
    def picking_number(self) -> str:
        return f"PCK-{self.pk:08d}" if self.pk else "PCK-NUEVA"

    def __str__(self) -> str:
        return self.picking_number

    def clean(self) -> None:
        super().clean()
        errors = {}
        if self.wave_number < 1:
            errors["wave_number"] = "El número de ola debe ser positivo."
        if self.version < 1:
            errors["version"] = "La versión debe ser positiva."
        if self.warehouse_id and not self.warehouse.is_active:
            errors["warehouse"] = "El almacén debe estar activo."
        if self.assigned_to_id and not self.assigned_to.is_active:
            errors["assigned_to"] = "El operador asignado debe estar activo."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:
        if self.pk:
            persisted = type(self).objects.filter(pk=self.pk).values("status").first()
            if persisted and persisted["status"] in self.TERMINAL_STATUSES:
                raise ValidationError("Las listas terminales son inmutables.")
        self._save_from_service(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Las listas de picking no pueden eliminarse.")


class PickingLine(ServiceWriteModel, TimeStampedModel):
    class DiscrepancyType(models.TextChoices):
        NOT_FOUND = "NOT_FOUND", "No encontrado"
        DAMAGED = "DAMAGED", "Dañado"
        LOCATION_MISMATCH = "LOCATION_MISMATCH", "Ubicación diferente"
        BATCH_MISMATCH = "BATCH_MISMATCH", "Lote diferente"
        SERIAL_MISMATCH = "SERIAL_MISMATCH", "Serie diferente"
        QUANTITY_SHORTAGE = "QUANTITY_SHORTAGE", "Faltante de cantidad"
        EXPIRED = "EXPIRED", "Vencido"
        QUALITY_BLOCK = "QUALITY_BLOCK", "Bloqueo de calidad"
        OTHER = "OTHER", "Otro"

    picking_list = models.ForeignKey(
        PickingList,
        related_name="lines",
        on_delete=models.PROTECT,
    )
    reservation_allocation = models.OneToOneField(
        StockReservationAllocation,
        related_name="picking_line",
        on_delete=models.PROTECT,
    )
    commercial_request_line = models.ForeignKey(
        CommercialRequestLine,
        related_name="picking_lines",
        on_delete=models.PROTECT,
    )
    product = models.ForeignKey(Product, related_name="picking_lines", on_delete=models.PROTECT)
    warehouse = models.ForeignKey(
        Warehouse,
        related_name="picking_lines",
        on_delete=models.PROTECT,
    )
    location = models.ForeignKey(
        WarehouseLocation,
        related_name="picking_lines",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    batch = models.ForeignKey(
        Batch,
        related_name="picking_lines",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    serial_number = models.ForeignKey(
        SerialNumber,
        related_name="picking_lines",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    quality_status = models.CharField(max_length=20, choices=QualityStatus.choices)
    reserved_quantity_snapshot = models.DecimalField(max_digits=20, decimal_places=6)
    picked_quantity = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    verified_quantity = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    discrepancy_type = models.CharField(
        max_length=24,
        choices=DiscrepancyType.choices,
        blank=True,
    )
    discrepancy_reason = models.TextField(blank=True)
    picked_at = models.DateTimeField(null=True, blank=True)
    picked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="picking_lines_picked",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="picking_lines_verified",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    objects = ProtectedOperationalQuerySet.as_manager()

    class Meta:
        ordering = ("picking_list_id", "pk")
        constraints = [
            models.CheckConstraint(
                condition=Q(reserved_quantity_snapshot__gt=0),
                name="fulfillment_pick_reserved_positive",
            ),
            models.CheckConstraint(
                condition=Q(picked_quantity__gte=0),
                name="fulfillment_picked_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(picked_quantity__lte=models.F("reserved_quantity_snapshot")),
                name="fulfillment_picked_lte_reserved",
            ),
            models.CheckConstraint(
                condition=Q(verified_quantity__gte=0),
                name="fulfillment_verified_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(verified_quantity__lte=models.F("picked_quantity")),
                name="fulfillment_verified_lte_picked",
            ),
            models.CheckConstraint(
                condition=Q(serial_number__isnull=True) | Q(picked_quantity__in=(0, 1)),
                name="fulfillment_serial_picked_binary",
            ),
            models.CheckConstraint(
                condition=Q(serial_number__isnull=True) | Q(verified_quantity__in=(0, 1)),
                name="fulfillment_serial_verified_binary",
            ),
        ]
        indexes = [
            models.Index(fields=("warehouse", "product"), name="fulfill_line_wh_product"),
            models.Index(fields=("batch", "quality_status"), name="fulfill_line_batch_quality"),
            models.Index(fields=("serial_number",), name="fulfill_line_serial"),
        ]

    @property
    def remaining_to_pick(self) -> Decimal:
        return max(self.reserved_quantity_snapshot - self.picked_quantity, Decimal("0"))

    def __str__(self) -> str:
        return f"{self.picking_list.picking_number} · {self.product}"

    def clean(self) -> None:
        super().clean()
        errors = {}
        allocation = self.reservation_allocation if self.reservation_allocation_id else None
        if allocation:
            dimensions = {
                "product": (self.product_id, allocation.product_id),
                "warehouse": (self.warehouse_id, allocation.warehouse_id),
                "location": (self.location_id, allocation.location_id),
                "batch": (self.batch_id, allocation.batch_id),
                "serial_number": (self.serial_number_id, allocation.serial_number_id),
                "quality_status": (self.quality_status, allocation.quality_status),
            }
            for field, (current, expected) in dimensions.items():
                if current != expected:
                    errors[field] = "La dimensión no coincide con la asignación reservada."
        if self.picking_list_id and self.warehouse_id:
            if self.picking_list.warehouse_id != self.warehouse_id:
                errors["warehouse"] = "La línea debe pertenecer al almacén de la lista."
        if self.reserved_quantity_snapshot is not None and self.reserved_quantity_snapshot <= 0:
            errors["reserved_quantity_snapshot"] = "La cantidad reservada debe ser positiva."
        if self.picked_quantity is not None and self.picked_quantity < 0:
            errors["picked_quantity"] = "La cantidad recogida no puede ser negativa."
        if self.picked_quantity > self.reserved_quantity_snapshot:
            errors["picked_quantity"] = "No se puede recoger más de lo reservado."
        if self.verified_quantity < 0 or self.verified_quantity > self.picked_quantity:
            errors["verified_quantity"] = (
                "La cantidad verificada debe estar entre cero y lo recogido."
            )
        if self.serial_number_id and (
            self.picked_quantity not in {Decimal("0"), Decimal("1")}
            or self.verified_quantity not in {Decimal("0"), Decimal("1")}
        ):
            errors["picked_quantity"] = "Una serie solo admite cantidades cero o uno."
        if self.discrepancy_type and not self.discrepancy_reason.strip():
            errors["discrepancy_reason"] = "La discrepancia requiere un motivo."
        if self.location_id and (
            not self.location.is_active or self.location.warehouse_id != self.warehouse_id
        ):
            errors["location"] = "La ubicación debe estar activa y pertenecer al almacén."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:
        if self.pk:
            persisted = type(self).objects.select_related("picking_list").get(pk=self.pk)
            if persisted.picking_list.status == PickingList.Status.VERIFIED:
                raise ValidationError("Las líneas verificadas son inmutables.")
        self._save_from_service(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Las líneas de picking no pueden eliminarse.")


class Package(ServiceWriteModel, ActorTrackedModel, TimeStampedModel):
    class PackageType(models.TextChoices):
        BOX = "BOX", "Caja"
        COOLER = "COOLER", "Conservadora"
        PALLET = "PALLET", "Pallet"
        ENVELOPE = "ENVELOPE", "Sobre"
        OTHER = "OTHER", "Otro"

    class Status(models.TextChoices):
        OPEN = "OPEN", "Abierto"
        SEALED = "SEALED", "Sellado"
        DISPATCHED = "DISPATCHED", "Despachado"

    fulfillment_order = models.ForeignKey(
        FulfillmentOrder,
        related_name="packages",
        on_delete=models.PROTECT,
    )
    origin_warehouse = models.ForeignKey(
        Warehouse,
        related_name="packages",
        on_delete=models.PROTECT,
    )
    package_number = models.PositiveIntegerField()
    package_type = models.CharField(max_length=16, choices=PackageType.choices)
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.OPEN,
        db_index=True,
    )
    weight_kg = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    length_cm = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    width_cm = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    height_cm = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    seal_number = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)
    sealed_at = models.DateTimeField(null=True, blank=True)
    sealed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="packages_sealed",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    reopened_at = models.DateTimeField(null=True, blank=True)
    reopened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="packages_reopened",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    dispatched_at = models.DateTimeField(null=True, blank=True)
    dispatched_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="packages_dispatched",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    version = models.PositiveIntegerField(default=1)
    objects = ProtectedOperationalQuerySet.as_manager()

    class Meta:
        ordering = ("fulfillment_order_id", "package_number", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("fulfillment_order", "package_number"),
                name="fulfillment_package_number_uniq",
            ),
            models.CheckConstraint(
                condition=Q(package_number__gte=1),
                name="fulfillment_package_number_positive",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1),
                name="fulfillment_package_version_positive",
            ),
            models.CheckConstraint(
                condition=Q(weight_kg__isnull=True) | Q(weight_kg__gt=0),
                name="fulfillment_package_weight_positive",
            ),
            models.CheckConstraint(
                condition=Q(length_cm__isnull=True) | Q(length_cm__gt=0),
                name="fulfillment_package_length_positive",
            ),
            models.CheckConstraint(
                condition=Q(width_cm__isnull=True) | Q(width_cm__gt=0),
                name="fulfillment_package_width_positive",
            ),
            models.CheckConstraint(
                condition=Q(height_cm__isnull=True) | Q(height_cm__gt=0),
                name="fulfillment_package_height_positive",
            ),
        ]
        indexes = [
            models.Index(fields=("origin_warehouse", "status"), name="fulfill_package_wh_status"),
        ]

    @property
    def package_code(self) -> str:
        if not self.fulfillment_order_id:
            return "PKG-NUEVO"
        return f"{self.fulfillment_order.fulfillment_number}-PKG-{self.package_number:03d}"

    def __str__(self) -> str:
        return self.package_code

    def clean(self) -> None:
        super().clean()
        errors = {}
        if self.package_number < 1:
            errors["package_number"] = "El número de paquete debe ser positivo."
        if self.version < 1:
            errors["version"] = "La versión debe ser positiva."
        for field in ("weight_kg", "length_cm", "width_cm", "height_cm"):
            value = getattr(self, field)
            if value is not None and value <= 0:
                errors[field] = "El valor debe ser positivo."
        if self.origin_warehouse_id and not self.origin_warehouse.is_active:
            errors["origin_warehouse"] = "El almacén de origen debe estar activo."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:
        if self.pk:
            persisted = type(self).objects.filter(pk=self.pk).values("status").first()
            if persisted and persisted["status"] == self.Status.DISPATCHED:
                raise ValidationError("Los paquetes despachados son inmutables.")
        self._save_from_service(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.pk and self.items.exists():
            raise ValidationError("No se puede eliminar un paquete con contenido.")
        raise ValidationError("Los paquetes no se eliminan operativamente.")


class PackageItem(ServiceWriteModel, models.Model):
    package = models.ForeignKey(Package, related_name="items", on_delete=models.PROTECT)
    picking_line = models.ForeignKey(
        PickingLine,
        related_name="package_items",
        on_delete=models.PROTECT,
    )
    product = models.ForeignKey(Product, related_name="package_items", on_delete=models.PROTECT)
    batch = models.ForeignKey(
        Batch,
        related_name="package_items",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    serial_number = models.ForeignKey(
        SerialNumber,
        related_name="package_items",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    quantity = models.DecimalField(max_digits=20, decimal_places=6)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    objects = ProtectedOperationalQuerySet.as_manager()

    class Meta:
        ordering = ("package_id", "pk")
        constraints = [
            models.CheckConstraint(
                condition=Q(quantity__gt=0),
                name="fulfillment_package_item_positive",
            ),
            models.CheckConstraint(
                condition=Q(serial_number__isnull=True) | Q(quantity=1),
                name="fulfillment_package_serial_qty_one",
            ),
            models.UniqueConstraint(
                fields=("serial_number",),
                condition=Q(serial_number__isnull=False),
                name="fulfillment_package_serial_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=("picking_line", "package"), name="fulfill_item_line_package"),
        ]

    def __str__(self) -> str:
        return f"{self.package.package_code} · {self.product} · {self.quantity}"

    def clean(self) -> None:
        super().clean()
        errors = {}
        line = self.picking_line if self.picking_line_id else None
        package = self.package if self.package_id else None
        if self.quantity is not None and self.quantity <= 0:
            errors["quantity"] = "La cantidad debe ser positiva."
        if package and package.status != Package.Status.OPEN:
            errors["package"] = "Solo se puede modificar un paquete abierto."
        if line and package:
            if line.picking_list.status != PickingList.Status.VERIFIED:
                errors["picking_line"] = "La línea de picking debe estar verificada."
            if line.picking_list.fulfillment_order_id != package.fulfillment_order_id:
                errors["picking_line"] = "La línea pertenece a otro fulfillment."
            if line.warehouse_id != package.origin_warehouse_id:
                errors["package"] = "El paquete y la línea deben pertenecer al mismo almacén."
            dimensions = {
                "product": (self.product_id, line.product_id),
                "batch": (self.batch_id, line.batch_id),
                "serial_number": (self.serial_number_id, line.serial_number_id),
            }
            for field, (current, expected) in dimensions.items():
                if current != expected:
                    errors[field] = "La dimensión no coincide con la línea verificada."
            if self.serial_number_id and self.quantity != Decimal("1"):
                errors["quantity"] = "Una serie solo puede embalarse por cantidad uno."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:  # noqa: DJ012
        self._save_from_service(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if not getattr(self, self.service_flag, False):
            raise ValidationError("Los artículos de paquete solo se retiran mediante servicios.")
        if self.package.status != Package.Status.OPEN:
            raise ValidationError(
                "No se puede retirar contenido de un paquete sellado o despachado."
            )
        return super().delete(*args, **kwargs)
