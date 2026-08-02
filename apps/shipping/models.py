from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

from apps.common.models import ActorTrackedModel, TimeStampedModel

from .validators import delivery_evidence_upload_to, validate_delivery_evidence_file


class ProtectedShippingQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError(
            "Los registros operativos de despacho solo cambian mediante servicios."
        )

    def delete(self):
        raise ValidationError("Los registros operativos de despacho no pueden eliminarse.")


class Shipment(ActorTrackedModel, TimeStampedModel):
    class ShipmentType(models.TextChoices):
        COMPANY_VEHICLE = "COMPANY_VEHICLE", "Vehículo de la empresa"
        THIRD_PARTY_CARRIER = "THIRD_PARTY_CARRIER", "Transportista tercero"
        CUSTOMER_PICKUP = "CUSTOMER_PICKUP", "Recojo por cliente"
        COURIER = "COURIER", "Courier"
        OTHER = "OTHER", "Otro"

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Borrador"
        READY = "READY", "Listo para despacho"
        DISPATCHED = "DISPATCHED", "Despachado"
        DELIVERED = "DELIVERED", "Entregado"
        CANCELLED_BEFORE_DISPATCH = "CANCELLED_BEFORE_DISPATCH", "Cancelado antes del despacho"

    TERMINAL_STATUSES = {Status.DELIVERED, Status.CANCELLED_BEFORE_DISPATCH}

    fulfillment_order = models.ForeignKey(
        "fulfillment.FulfillmentOrder", related_name="shipments", on_delete=models.PROTECT
    )
    origin_warehouse = models.ForeignKey(
        "warehouses.Warehouse", related_name="shipments", on_delete=models.PROTECT
    )
    shipment_type = models.CharField(max_length=24, choices=ShipmentType.choices)
    status = models.CharField(
        max_length=32, choices=Status.choices, default=Status.DRAFT, db_index=True
    )
    allow_partial_dispatch = models.BooleanField(default=False)
    partial_dispatch_reason = models.CharField(max_length=500, blank=True)
    carrier_name = models.CharField(max_length=200, blank=True)
    carrier_document = models.CharField(max_length=100, blank=True)
    driver_name = models.CharField(max_length=200, blank=True)
    driver_document = models.CharField(max_length=100, blank=True)
    vehicle_plate = models.CharField(max_length=30, blank=True)
    tracking_reference = models.CharField(max_length=150, blank=True)
    invoice_reference = models.CharField(max_length=150, blank=True)
    dispatch_guide_reference = models.CharField(max_length=150, blank=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)
    dispatched_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="shipments_dispatched",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    delivered_at = models.DateTimeField(null=True, blank=True)
    delivered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="shipments_delivered",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    received_by_name = models.CharField(max_length=200, blank=True)
    delivery_notes = models.TextField(blank=True)
    version = models.PositiveIntegerField(default=1)
    objects = ProtectedShippingQuerySet.as_manager()

    class Meta:
        ordering = ("-created_at", "-pk")
        permissions = [
            ("create_shipment", "Puede crear despachos"),
            ("prepare_shipment", "Puede preparar despachos"),
            ("dispatch_shipment", "Puede confirmar despachos"),
            ("allow_partial_dispatch", "Puede autorizar despachos parciales"),
            ("confirm_delivery", "Puede confirmar entregas"),
            ("upload_delivery_evidence", "Puede cargar evidencia de entrega"),
            ("close_fulfillment_order", "Puede cerrar órdenes de fulfillment"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(version__gte=1), name="shipping_ship_version_positive"
            ),
            models.CheckConstraint(
                condition=Q(allow_partial_dispatch=False) | ~Q(partial_dispatch_reason=""),
                name="shipping_ship_partial_reason",
            ),
        ]
        indexes = [
            models.Index(fields=("fulfillment_order", "status"), name="shipping_ship_ful_status"),
            models.Index(fields=("origin_warehouse", "status"), name="shipping_ship_wh_status"),
        ]

    @property
    def shipment_number(self) -> str:
        return f"SHP-{self.pk:08d}" if self.pk else "SHP-NUEVO"

    def __str__(self) -> str:
        return self.shipment_number

    def clean(self) -> None:
        super().clean()
        errors = {}
        if self.origin_warehouse_id and not self.origin_warehouse.is_active:
            errors["origin_warehouse"] = "El almacén de origen debe estar activo."
        if self.allow_partial_dispatch and not self.partial_dispatch_reason.strip():
            errors["partial_dispatch_reason"] = "Debe explicar el despacho parcial."
        if self.status == self.Status.DELIVERED and not self.received_by_name.strip():
            errors["received_by_name"] = "Debe registrar quién recibió el despacho."
        if self.version < 1:
            errors["version"] = "La versión debe ser positiva."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:  # noqa: DJ012
        if self.pk:
            persisted = type(self).objects.filter(pk=self.pk).values("status", "version").first()
            if persisted:
                if persisted["status"] != self.Status.DRAFT and not getattr(
                    self, "_shipping_service_write", False
                ):
                    raise ValidationError("El Shipment preparado o confirmado es inmutable.")
                if (persisted["status"], persisted["version"]) != (
                    self.status,
                    self.version,
                ) and not getattr(self, "_shipping_service_write", False):
                    raise ValidationError("Estado y versión solo cambian mediante servicios.")
        super().save(*args, **kwargs)
        if hasattr(self, "_shipping_service_write"):
            del self._shipping_service_write

    def delete(self, *args, **kwargs):
        raise ValidationError("Los despachos no pueden eliminarse.")


class ShipmentPackage(models.Model):
    shipment = models.ForeignKey(
        Shipment, related_name="shipment_packages", on_delete=models.PROTECT
    )
    package = models.ForeignKey(
        "fulfillment.Package", related_name="shipment_memberships", on_delete=models.PROTECT
    )
    created_at = models.DateTimeField(auto_now_add=True)
    objects = ProtectedShippingQuerySet.as_manager()

    class Meta:
        ordering = ("created_at", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("shipment", "package"), name="shipping_shipment_package_uniq"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.shipment.shipment_number} · {self.package.package_number}"

    def clean(self) -> None:
        super().clean()
        if self.package_id and self.shipment_id:
            errors = {}
            if self.package.fulfillment_order_id != self.shipment.fulfillment_order_id:
                errors["package"] = "El paquete no pertenece al fulfillment del despacho."
            if self.package.origin_warehouse_id != self.shipment.origin_warehouse_id:
                errors["package"] = "El paquete pertenece a otro almacén."
            if self.package.status != self.package.Status.SEALED:
                errors["package"] = "Solo se puede preparar un paquete sellado."
            if errors:
                raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:  # noqa: DJ012
        if self.pk or not getattr(self, "_shipping_service_write", False):
            raise ValidationError("La relación de paquete solo se crea mediante el servicio.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("La relación de paquete no puede eliminarse.")


class ShipmentLine(models.Model):
    shipment = models.ForeignKey(Shipment, related_name="lines", on_delete=models.PROTECT)
    package_item = models.ForeignKey(
        "fulfillment.PackageItem", related_name="shipment_lines", on_delete=models.PROTECT
    )
    reservation_allocation = models.ForeignKey(
        "reservations.StockReservationAllocation",
        related_name="shipment_lines",
        on_delete=models.PROTECT,
    )
    picking_line = models.ForeignKey(
        "fulfillment.PickingLine", related_name="shipment_lines", on_delete=models.PROTECT
    )
    product = models.ForeignKey("catalog.Product", on_delete=models.PROTECT)
    warehouse = models.ForeignKey("warehouses.Warehouse", on_delete=models.PROTECT)
    location = models.ForeignKey(
        "warehouses.WarehouseLocation", null=True, blank=True, on_delete=models.PROTECT
    )
    batch = models.ForeignKey("traceability.Batch", null=True, blank=True, on_delete=models.PROTECT)
    serial_number = models.ForeignKey(
        "traceability.SerialNumber", null=True, blank=True, on_delete=models.PROTECT
    )
    quality_status = models.CharField(max_length=24)
    quantity = models.DecimalField(max_digits=20, decimal_places=6)
    stock_movement_line = models.ForeignKey(
        "inventory.StockMovementLine",
        related_name="shipment_lines",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    objects = ProtectedShippingQuerySet.as_manager()

    class Meta:
        ordering = ("pk",)
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gt=0), name="shipping_line_qty_positive"),
            models.UniqueConstraint(
                fields=("shipment", "package_item"), name="shipping_line_ship_item_uniq"
            ),
        ]
        indexes = [
            models.Index(
                fields=("shipment", "reservation_allocation"), name="shipping_line_ship_alloc"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.shipment.shipment_number} · {self.product} · {self.quantity}"

    def clean(self) -> None:
        super().clean()
        if not all((self.package_item_id, self.reservation_allocation_id, self.picking_line_id)):
            return
        allocation = self.reservation_allocation
        dimensions = (
            self.product_id,
            self.warehouse_id,
            self.location_id,
            self.batch_id,
            self.serial_number_id,
            self.quality_status,
        )
        expected = (
            allocation.product_id,
            allocation.warehouse_id,
            allocation.location_id,
            allocation.batch_id,
            allocation.serial_number_id,
            allocation.quality_status,
        )
        errors = {}
        if dimensions != expected:
            errors["reservation_allocation"] = "Las dimensiones no coinciden con la asignación."
        if self.picking_line.reservation_allocation_id != allocation.pk:
            errors["picking_line"] = "La línea de picking no corresponde a la asignación."
        if self.package_item.picking_line_id != self.picking_line_id:
            errors["package_item"] = "El contenido no corresponde a la línea de picking."
        if self.shipment.origin_warehouse_id != self.warehouse_id:
            errors["warehouse"] = "La línea pertenece a otro almacén."
        if self.quantity is not None and self.quantity <= 0:
            errors["quantity"] = "La cantidad debe ser positiva."
        if self.serial_number_id and self.quantity != Decimal("1"):
            errors["quantity"] = "Una serie se despacha completa y en cantidad uno."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:  # noqa: DJ012
        if self.pk:
            if not getattr(self, "_shipping_service_write", False):
                raise ValidationError("Las líneas preparadas solo cambian mediante despacho.")
        elif not getattr(self, "_shipping_service_write", False):
            raise ValidationError("Las líneas se generan exclusivamente mediante el servicio.")
        super().save(*args, **kwargs)
        if hasattr(self, "_shipping_service_write"):
            del self._shipping_service_write

    def delete(self, *args, **kwargs):
        raise ValidationError("Las líneas de despacho no pueden eliminarse.")


class ReservationConsumption(models.Model):
    allocation = models.ForeignKey(
        "reservations.StockReservationAllocation",
        related_name="consumptions",
        on_delete=models.PROTECT,
    )
    shipment_line = models.OneToOneField(
        ShipmentLine, related_name="reservation_consumption", on_delete=models.PROTECT
    )
    quantity = models.DecimalField(max_digits=20, decimal_places=6)
    consumed_at = models.DateTimeField()
    consumed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, related_name="reservation_consumptions", on_delete=models.PROTECT
    )
    reservation_ledger_entry = models.OneToOneField(
        "reservations.ReservationLedgerEntry",
        related_name="consumption",
        on_delete=models.PROTECT,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    objects = ProtectedShippingQuerySet.as_manager()

    class Meta:
        ordering = ("consumed_at", "pk")
        constraints = [
            models.CheckConstraint(
                condition=Q(quantity__gt=0), name="shipping_consumption_qty_positive"
            ),
        ]
        indexes = [
            models.Index(fields=("allocation", "consumed_at"), name="shipping_cons_alloc_date"),
        ]

    def __str__(self) -> str:
        return f"{self.shipment_line.shipment.shipment_number} · {self.quantity}"

    def clean(self) -> None:
        super().clean()
        errors = {}
        if self.quantity is not None and self.quantity <= 0:
            errors["quantity"] = "La cantidad consumida debe ser positiva."
        if self.shipment_line_id and self.allocation_id:
            if self.shipment_line.reservation_allocation_id != self.allocation_id:
                errors["allocation"] = "El consumo no corresponde a la línea de despacho."
            if self.quantity != self.shipment_line.quantity:
                errors["quantity"] = "El consumo debe coincidir con la línea de despacho."
            if self.allocation.serial_number_id and self.quantity != Decimal("1"):
                errors["quantity"] = "Una serie solo admite consumo total de una unidad."
        if self.reservation_ledger_entry_id:
            ledger = self.reservation_ledger_entry
            if (
                ledger.allocation_id != self.allocation_id
                or ledger.quantity_delta != -self.quantity
            ):
                errors["reservation_ledger_entry"] = "El ledger no coincide con el consumo."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:  # noqa: DJ012
        if self.pk or not getattr(self, "_dispatch_service_write", False):
            raise ValidationError("Los consumos son inmutables y exclusivos del despacho.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Los consumos de reserva son inmutables.")


class DeliveryEvidence(models.Model):
    class EvidenceType(models.TextChoices):
        RECEIPT = "RECEIPT", "Constancia"
        PHOTO = "PHOTO", "Fotografía"
        SIGNED_DOCUMENT = "SIGNED_DOCUMENT", "Documento firmado"
        OTHER = "OTHER", "Otro"

    shipment = models.ForeignKey(
        Shipment, related_name="delivery_evidence", on_delete=models.PROTECT
    )
    evidence_type = models.CharField(max_length=24, choices=EvidenceType.choices)
    file = models.FileField(
        upload_to=delivery_evidence_upload_to,
        validators=[validate_delivery_evidence_file],
        null=True,
        blank=True,
    )
    reference_text = models.CharField(max_length=500, blank=True)
    notes = models.TextField(blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="delivery_evidence_uploaded",
        on_delete=models.PROTECT,
    )
    objects = ProtectedShippingQuerySet.as_manager()

    class Meta:
        ordering = ("-uploaded_at", "-pk")

    def __str__(self) -> str:
        return f"{self.shipment.shipment_number} · {self.get_evidence_type_display()}"

    def clean(self) -> None:
        super().clean()
        if not self.file and not self.reference_text.strip():
            raise ValidationError("Debe adjuntar un archivo o registrar una referencia.")
        if self.file:
            validate_delivery_evidence_file(self.file)

    def save(self, *args, **kwargs) -> None:  # noqa: DJ012
        if self.pk or not getattr(self, "_shipping_service_write", False):
            raise ValidationError("La evidencia es inmutable y se carga mediante el servicio.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("La evidencia de entrega no puede eliminarse.")
