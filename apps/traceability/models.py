from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone

from apps.catalog.models import Product
from apps.common.models import ActivatableModel, ActorTrackedModel, TimeStampedModel
from apps.common.normalization import normalize_code, normalize_spaces
from apps.warehouses.models import Warehouse, WarehouseLocation


class QualityStatus(models.TextChoices):
    PENDING_INSPECTION = "PENDING_INSPECTION", "Pendiente de inspección"
    QUARANTINE = "QUARANTINE", "Cuarentena"
    RELEASED = "RELEASED", "Liberado"
    OBSERVED = "OBSERVED", "Observado"
    BLOCKED = "BLOCKED", "Bloqueado"
    REJECTED = "REJECTED", "Rechazado"
    EXPIRED = "EXPIRED", "Vencido"


class BatchQuerySet(models.QuerySet):
    def active(self):
        return self.filter(is_active=True)

    def expired(self):
        return self.filter(expiry_date__lt=timezone.localdate())

    def expiring_within(self, days: int = 90):
        if days < 0:
            raise ValueError("El número de días debe ser no negativo.")
        today = timezone.localdate()
        return self.filter(expiry_date__gte=today, expiry_date__lte=today + timedelta(days=days))

    def fefo_ordered(self):
        return self.order_by(
            F("expiry_date").asc(nulls_last=True),
            F("manufacturing_date").asc(nulls_last=True),
            F("received_at").asc(nulls_last=True),
            "code",
            "pk",
        )


class Batch(ActivatableModel, ActorTrackedModel, TimeStampedModel):
    product = models.ForeignKey(
        Product, verbose_name="producto", related_name="batches", on_delete=models.PROTECT
    )
    code = models.CharField("código de lote", max_length=100)
    manufacturing_date = models.DateField("fecha de fabricación", null=True, blank=True)
    expiry_date = models.DateField("fecha de vencimiento", null=True, blank=True, db_index=True)
    received_at = models.DateField("fecha de recepción", null=True, blank=True)
    supplier_reference = models.CharField("referencia del proveedor", max_length=150, blank=True)
    certificate_reference = models.CharField(
        "referencia del certificado", max_length=150, blank=True
    )
    notes = models.TextField("notas", blank=True)
    objects = BatchQuerySet.as_manager()

    class Meta:
        ordering = ("product__code", "code")
        verbose_name = "lote"
        verbose_name_plural = "lotes"
        constraints = [
            models.UniqueConstraint(
                F("product"), Lower("code"), name="traceability_batch_product_code_ci_uniq"
            )
        ]
        indexes = [
            models.Index(fields=("product", "expiry_date"), name="trace_batch_prod_expiry_idx"),
            models.Index(fields=("manufacturing_date",), name="trace_batch_mfg_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.product.code} · {self.code}"

    @property
    def display_id(self) -> str:
        return f"LOT-{self.pk:08d}" if self.pk else "LOT-NUEVO"

    @property
    def is_expired(self) -> bool:
        return bool(self.expiry_date and self.expiry_date < timezone.localdate())

    @property
    def days_until_expiry(self) -> int | None:
        return (self.expiry_date - timezone.localdate()).days if self.expiry_date else None

    @property
    def is_expiring_soon(self) -> bool:
        days = self.days_until_expiry
        return days is not None and 0 <= days <= 90

    def _has_history(self) -> bool:
        return bool(
            self.stock_movement_lines.exists()
            or self.stock_balances.exists()
            or self.quality_inspections.exists()
        )

    def clean(self) -> None:
        self.code = normalize_code(self.code)
        self.supplier_reference = normalize_spaces(self.supplier_reference)
        self.certificate_reference = normalize_spaces(self.certificate_reference)
        super().clean()
        errors: dict[str, str] = {}
        today = timezone.localdate()
        if self.product_id and self.product.tracking_mode != Product.TrackingMode.BATCH:
            errors["product"] = "El producto debe utilizar trazabilidad por lote."
        if self.manufacturing_date and self.manufacturing_date > today:
            errors["manufacturing_date"] = "La fecha de fabricación no puede estar en el futuro."
        if (
            not self.expiry_date
            and self.manufacturing_date
            and self.product_id
            and self.product.shelf_life_days
        ):
            self.expiry_date = self.manufacturing_date + timedelta(
                days=self.product.shelf_life_days
            )
        if self.expiry_date and self.manufacturing_date:
            if self.expiry_date < self.manufacturing_date:
                errors["expiry_date"] = "El vencimiento no puede preceder a la fabricación."
        if self.product_id and self.product.requires_expiry_control and not self.expiry_date:
            errors["expiry_date"] = "El producto requiere una fecha de vencimiento."
        if self.pk:
            persisted = type(self).objects.filter(pk=self.pk).values("product_id", "code").first()
            if persisted and self._has_history():
                if persisted["product_id"] != self.product_id:
                    errors["product"] = "El producto no puede cambiar después de tener historial."
                if persisted["code"].casefold() != self.code.casefold():
                    errors["code"] = "El código no puede cambiar después de tener historial."
            if not self.is_active and self.stock_balances.filter(physical_quantity__gt=0).exists():
                errors["is_active"] = "No se puede desactivar un lote con existencia física."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:
        self.code = normalize_code(self.code)
        self.supplier_reference = normalize_spaces(self.supplier_reference)
        self.certificate_reference = normalize_spaces(self.certificate_reference)
        if self.pk:
            self.full_clean()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self._has_history() or self.traceability_audit_events.exists():
            raise ValidationError("Un lote con historial no puede eliminarse.")
        return super().delete(*args, **kwargs)


class SerialNumberQuerySet(models.QuerySet):
    def active(self):
        return self.filter(is_active=True)

    def with_stock(self):
        return self.filter(stock_balances__physical_quantity__gt=0).distinct()


class SerialNumber(ActivatableModel, ActorTrackedModel, TimeStampedModel):
    product = models.ForeignKey(
        Product,
        verbose_name="producto",
        related_name="serial_numbers",
        on_delete=models.PROTECT,
    )
    serial_number = models.CharField("número de serie", max_length=150)
    manufacturer_serial = models.CharField("serie del fabricante", max_length=150, blank=True)
    manufacturing_date = models.DateField("fecha de fabricación", null=True, blank=True)
    notes = models.TextField("notas", blank=True)
    objects = SerialNumberQuerySet.as_manager()

    class Meta:
        ordering = ("product__code", "serial_number")
        verbose_name = "número de serie"
        verbose_name_plural = "números de serie"
        constraints = [
            models.UniqueConstraint(
                F("product"),
                Lower("serial_number"),
                name="traceability_serial_product_number_ci_uniq",
            )
        ]
        indexes = [
            models.Index(fields=("product", "serial_number"), name="trace_serial_prod_num_idx")
        ]

    def __str__(self) -> str:
        return f"{self.product.code} · {self.serial_number}"

    @property
    def display_id(self) -> str:
        return f"SER-{self.pk:08d}" if self.pk else "SER-NUEVA"

    @property
    def has_stock(self) -> bool:
        return self.stock_balances.filter(physical_quantity__gt=0).exists()

    @property
    def current_balance(self):
        return (
            self.stock_balances.filter(physical_quantity__gt=0)
            .select_related("warehouse", "location")
            .first()
        )

    @property
    def current_location(self):
        balance = self.current_balance
        return balance.location if balance else None

    @property
    def current_warehouse(self):
        balance = self.current_balance
        return balance.warehouse if balance else None

    @property
    def current_quality_status(self):
        balance = self.current_balance
        return balance.quality_status if balance else None

    @property
    def last_movement(self):
        entry = (
            self.stock_ledger_entries.select_related("movement")
            .order_by("-effective_at", "-pk")
            .first()
        )
        return entry.movement if entry else None

    @property
    def history(self):
        return self.stock_ledger_entries.select_related(
            "movement", "warehouse", "location"
        ).order_by("-effective_at", "-pk")

    def _has_history(self) -> bool:
        return bool(
            self.stock_movement_lines.exists()
            or self.stock_balances.exists()
            or self.quality_inspections.exists()
        )

    def clean(self) -> None:
        self.serial_number = normalize_spaces(self.serial_number).upper()
        self.manufacturer_serial = normalize_spaces(self.manufacturer_serial).upper()
        super().clean()
        errors: dict[str, str] = {}
        if self.product_id and self.product.tracking_mode != Product.TrackingMode.SERIAL:
            errors["product"] = "El producto debe utilizar trazabilidad por número de serie."
        if self.manufacturing_date and self.manufacturing_date > timezone.localdate():
            errors["manufacturing_date"] = "La fecha de fabricación no puede estar en el futuro."
        if self.pk:
            persisted = (
                type(self).objects.filter(pk=self.pk).values("product_id", "serial_number").first()
            )
            if persisted and self._has_history():
                if persisted["product_id"] != self.product_id:
                    errors["product"] = "El producto no puede cambiar después de tener historial."
                if persisted["serial_number"].casefold() != self.serial_number.casefold():
                    errors["serial_number"] = (
                        "El número de serie no puede cambiar después de tener historial."
                    )
            if not self.is_active and self.has_stock:
                errors["is_active"] = "No se puede desactivar una serie con existencia física."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:
        self.serial_number = normalize_spaces(self.serial_number).upper()
        self.manufacturer_serial = normalize_spaces(self.manufacturer_serial).upper()
        if self.pk:
            self.full_clean()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self._has_history() or self.traceability_audit_events.exists():
            raise ValidationError("Una serie con historial no puede eliminarse.")
        return super().delete(*args, **kwargs)


class QualityInspectionQuerySet(models.QuerySet):
    def delete(self):
        if self.exclude(status=QualityInspection.Status.DRAFT).exists():
            raise ValidationError("Las inspecciones publicadas no pueden eliminarse.")
        return super().delete()


class QualityInspection(ActorTrackedModel, TimeStampedModel):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Borrador"
        POSTED = "POSTED", "Publicada"
        REVERSED = "REVERSED", "Revertida"

    class Decision(models.TextChoices):
        RELEASE = "RELEASE", "Liberar"
        MOVE_TO_QUARANTINE = "MOVE_TO_QUARANTINE", "Mover a cuarentena"
        OBSERVE = "OBSERVE", "Observar"
        BLOCK = "BLOCK", "Bloquear"
        REJECT = "REJECT", "Rechazar"
        MARK_EXPIRED = "MARK_EXPIRED", "Marcar vencido"

    DECISION_STATUS = {
        Decision.RELEASE: QualityStatus.RELEASED,
        Decision.MOVE_TO_QUARANTINE: QualityStatus.QUARANTINE,
        Decision.OBSERVE: QualityStatus.OBSERVED,
        Decision.BLOCK: QualityStatus.BLOCKED,
        Decision.REJECT: QualityStatus.REJECTED,
        Decision.MARK_EXPIRED: QualityStatus.EXPIRED,
    }

    status = models.CharField(
        "estado", max_length=12, choices=Status.choices, default=Status.DRAFT, db_index=True
    )
    batch = models.ForeignKey(
        Batch,
        verbose_name="lote",
        related_name="quality_inspections",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    serial_number = models.ForeignKey(
        SerialNumber,
        verbose_name="número de serie",
        related_name="quality_inspections",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    warehouse = models.ForeignKey(
        Warehouse,
        verbose_name="almacén",
        related_name="quality_inspections",
        on_delete=models.PROTECT,
    )
    location = models.ForeignKey(
        WarehouseLocation,
        verbose_name="ubicación",
        related_name="quality_inspections",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    source_quality_status = models.CharField(
        "estado de calidad origen", max_length=24, choices=QualityStatus.choices
    )
    decision = models.CharField("decisión", max_length=24, choices=Decision.choices)
    quantity = models.DecimalField("cantidad", max_digits=20, decimal_places=6)
    reason = models.CharField("motivo", max_length=255)
    notes = models.TextField("notas", blank=True)
    inspected_at = models.DateTimeField("inspeccionado el", null=True, blank=True)
    inspected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="inspeccionado por",
        related_name="quality_inspections_performed",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    posted_at = models.DateTimeField("publicado el", null=True, blank=True)
    posted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="publicado por",
        related_name="quality_inspections_posted",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    generated_movement = models.OneToOneField(
        "inventory.StockMovement",
        verbose_name="movimiento generado",
        related_name="quality_inspection",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    objects = QualityInspectionQuerySet.as_manager()

    class Meta:
        ordering = ("-created_at", "-pk")
        verbose_name = "inspección de calidad"
        verbose_name_plural = "inspecciones de calidad"
        permissions = [
            ("view_batch_traceability", "Puede consultar trazabilidad por lote"),
            ("manage_batches", "Puede gestionar lotes"),
            ("view_serial_traceability", "Puede consultar trazabilidad por serie"),
            ("manage_serial_numbers", "Puede gestionar números de serie"),
            ("view_fefo", "Puede consultar sugerencias FEFO"),
            ("create_quality_inspection", "Puede crear inspecciones de calidad"),
            ("post_quality_inspection", "Puede publicar inspecciones de calidad"),
            ("reverse_quality_inspection", "Puede revertir inspecciones de calidad"),
            ("process_expired_batches", "Puede procesar lotes vencidos"),
            ("view_traceability_audit", "Puede consultar auditoría de trazabilidad"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(Q(batch__isnull=False, serial_number__isnull=True))
                | (Q(batch__isnull=True, serial_number__isnull=False)),
                name="trace_inspection_one_identity",
            ),
            models.CheckConstraint(
                condition=Q(quantity__gt=0), name="trace_inspection_quantity_positive"
            ),
        ]
        indexes = [
            models.Index(fields=("status", "decision"), name="trace_insp_status_dec_idx"),
            models.Index(fields=("posted_at",), name="trace_inspection_posted_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.inspection_number} · {self.get_decision_display()}"

    @property
    def inspection_number(self) -> str:
        return f"QI-{self.pk:08d}" if self.pk else "QI-NUEVA"

    @property
    def product(self):
        identity = self.batch or self.serial_number
        return identity.product if identity else None

    @property
    def target_quality_status(self) -> str:
        return self.DECISION_STATUS[self.decision]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if bool(self.batch_id) == bool(self.serial_number_id):
            errors["batch"] = "Debe indicarse exactamente un lote o una serie."
        if self.quantity is not None and self.quantity <= 0:
            errors["quantity"] = "La cantidad debe ser mayor que cero."
        if self.serial_number_id and self.quantity != Decimal("1"):
            errors["quantity"] = "Una inspección serial debe procesar exactamente una unidad."
        if self.location_id and self.location.warehouse_id != self.warehouse_id:
            errors["location"] = "La ubicación no pertenece al almacén indicado."
        if self.decision and self.source_quality_status == self.target_quality_status:
            errors["decision"] = "La decisión debe cambiar el estado de calidad."
        if not self.reason.strip():
            errors["reason"] = "La inspección requiere un motivo."
        identity = self.batch or self.serial_number
        if identity and not identity.is_active and self.decision == self.Decision.RELEASE:
            errors["decision"] = "No se puede liberar una identidad inactiva."
        if self.batch_id and self.batch.is_expired and self.decision == self.Decision.RELEASE:
            errors["decision"] = "No se puede liberar un lote vencido."
        if self.pk:
            persisted_status = (
                type(self).objects.filter(pk=self.pk).values_list("status", flat=True).first()
            )
            if persisted_status and persisted_status != self.Status.DRAFT:
                errors["status"] = "Las inspecciones publicadas son inmutables."
        if self.status != self.Status.DRAFT and not getattr(self, "_quality_service_write", False):
            errors["status"] = "El estado solo puede cambiar mediante el servicio de calidad."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:
        if self.pk:
            persisted_status = (
                type(self).objects.filter(pk=self.pk).values_list("status", flat=True).first()
            )
            if persisted_status and persisted_status != self.Status.DRAFT:
                raise ValidationError("Las inspecciones publicadas son inmutables.")
        if self.status != self.Status.DRAFT and not getattr(self, "_quality_service_write", False):
            raise ValidationError("El estado solo puede cambiar mediante el servicio de calidad.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.status != self.Status.DRAFT or self.generated_movement_id:
            raise ValidationError("Las inspecciones publicadas no pueden eliminarse.")
        return super().delete(*args, **kwargs)
