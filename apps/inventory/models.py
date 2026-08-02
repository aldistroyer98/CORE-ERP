from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import DecimalField, ExpressionWrapper, F, Q
from django.utils import timezone

from apps.catalog.models import Product
from apps.common.models import ActorTrackedModel, TimeStampedModel
from apps.warehouses.models import Warehouse, WarehouseLocation


class StockMovementQuerySet(models.QuerySet):
    def delete(self):
        if self.exclude(status=StockMovement.Status.DRAFT).exists():
            raise ValidationError("Los movimientos publicados o revertidos no pueden eliminarse.")
        return super().delete()


class StockMovement(ActorTrackedModel, TimeStampedModel):
    class MovementType(models.TextChoices):
        RECEIPT = "RECEIPT", "Ingreso"
        TRANSFER = "TRANSFER", "Transferencia"
        ISSUE = "ISSUE", "Salida"
        ADJUSTMENT_IN = "ADJUSTMENT_IN", "Ajuste positivo"
        ADJUSTMENT_OUT = "ADJUSTMENT_OUT", "Ajuste negativo"
        REVERSAL = "REVERSAL", "Reversión"

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Borrador"
        POSTED = "POSTED", "Publicado"
        REVERSED = "REVERSED", "Revertido"

    movement_type = models.CharField(
        "tipo", max_length=20, choices=MovementType.choices, db_index=True
    )
    status = models.CharField(
        "estado", max_length=12, choices=Status.choices, default=Status.DRAFT, db_index=True
    )
    reference_number = models.CharField(
        "número de referencia", max_length=100, blank=True, db_index=True
    )
    external_reference = models.CharField("referencia externa", max_length=150, blank=True)
    reason = models.CharField("motivo", max_length=255, blank=True)
    notes = models.TextField("notas", blank=True)
    effective_at = models.DateTimeField("fecha efectiva", null=True, blank=True, db_index=True)
    posted_at = models.DateTimeField("publicado el", null=True, blank=True)
    posted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="publicado por",
        related_name="stock_movements_posted",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    reversed_at = models.DateTimeField("revertido el", null=True, blank=True)
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="revertido por",
        related_name="stock_movements_reversed",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    reverses = models.OneToOneField(
        "self",
        verbose_name="revierte a",
        related_name="reversal",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    objects = StockMovementQuerySet.as_manager()

    class Meta:
        ordering = ("-created_at", "-pk")
        verbose_name = "movimiento de inventario"
        verbose_name_plural = "movimientos de inventario"
        permissions = [
            ("view_stock", "Puede consultar existencias"),
            ("create_stock_movement", "Puede crear movimientos de inventario"),
            ("post_stock_movement", "Puede publicar movimientos de inventario"),
            ("reverse_stock_movement", "Puede revertir movimientos de inventario"),
            ("perform_stock_adjustment", "Puede realizar ajustes de inventario"),
            ("view_stock_ledger", "Puede consultar el kardex"),
            ("view_inventory_audit", "Puede consultar la auditoría de inventario"),
        ]
        indexes = [
            models.Index(fields=("status", "movement_type"), name="inventory_mov_status_type_idx"),
            models.Index(fields=("effective_at", "status"), name="inventory_mov_effective_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.display_id} · {self.get_movement_type_display()}"

    @property
    def display_id(self) -> str:
        return f"MOV-{self.pk:08d}" if self.pk else "MOV-NUEVO"

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        persisted_status = None
        if self.pk:
            persisted_status = (
                type(self).objects.filter(pk=self.pk).values_list("status", flat=True).first()
            )
        if persisted_status and persisted_status != self.Status.DRAFT:
            errors["status"] = "Los movimientos publicados o revertidos son inmutables."
        if self.status != self.Status.DRAFT and not getattr(self, "_service_transition", False):
            errors["status"] = "El estado solo puede cambiar mediante el servicio de inventario."
        if self.movement_type == self.MovementType.REVERSAL:
            if not self.reverses_id:
                errors["reverses"] = "Una reversión debe indicar el movimiento original."
            if not getattr(self, "_service_reversal", False) and not self.pk:
                errors["movement_type"] = "Las reversiones solo pueden generarse automáticamente."
        elif self.reverses_id:
            errors["reverses"] = "Solo un movimiento de reversión puede enlazar otro movimiento."
        if (
            self.movement_type
            in {
                self.MovementType.ADJUSTMENT_IN,
                self.MovementType.ADJUSTMENT_OUT,
                self.MovementType.REVERSAL,
            }
            and not self.reason.strip()
        ):
            errors["reason"] = "Este tipo de movimiento requiere un motivo."
        if self.effective_at and self.effective_at > timezone.now():
            errors["effective_at"] = "La fecha efectiva no puede estar en el futuro."
        if self.status == self.Status.DRAFT and any(
            (
                self.effective_at,
                self.posted_at,
                self.posted_by_id,
                self.reversed_at,
                self.reversed_by_id,
            )
        ):
            errors["status"] = "Un borrador no puede contener datos de publicación o reversión."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:  # noqa: DJ012
        if self.pk:
            persisted = (
                type(self).objects.filter(pk=self.pk).values_list("status", flat=True).first()
            )
            if persisted and persisted != self.Status.DRAFT:
                raise ValidationError("Los movimientos publicados o revertidos son inmutables.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.status != self.Status.DRAFT:
            raise ValidationError("Los movimientos publicados o revertidos no pueden eliminarse.")
        return super().delete(*args, **kwargs)


class StockMovementLine(models.Model):
    movement = models.ForeignKey(
        StockMovement, verbose_name="movimiento", related_name="lines", on_delete=models.CASCADE
    )
    line_number = models.PositiveIntegerField("línea")
    product = models.ForeignKey(
        Product,
        verbose_name="producto",
        related_name="stock_movement_lines",
        on_delete=models.PROTECT,
    )
    quantity = models.DecimalField("cantidad", max_digits=20, decimal_places=6)
    source_warehouse = models.ForeignKey(
        Warehouse,
        verbose_name="almacén origen",
        related_name="stock_lines_out",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    source_location = models.ForeignKey(
        WarehouseLocation,
        verbose_name="ubicación origen",
        related_name="stock_lines_out",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    destination_warehouse = models.ForeignKey(
        Warehouse,
        verbose_name="almacén destino",
        related_name="stock_lines_in",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    destination_location = models.ForeignKey(
        WarehouseLocation,
        verbose_name="ubicación destino",
        related_name="stock_lines_in",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    notes = models.CharField("notas", max_length=255, blank=True)

    class Meta:
        ordering = ("line_number", "pk")
        verbose_name = "línea de movimiento"
        verbose_name_plural = "líneas de movimiento"
        constraints = [
            models.UniqueConstraint(
                fields=("movement", "line_number"), name="inventory_line_number_uniq"
            ),
            models.UniqueConstraint(
                fields=(
                    "movement",
                    "product",
                    "source_warehouse",
                    "source_location",
                    "destination_warehouse",
                    "destination_location",
                ),
                name="inventory_line_equivalent_uniq",
                nulls_distinct=False,
            ),
            models.CheckConstraint(
                condition=Q(quantity__gt=0), name="inventory_line_quantity_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.movement.display_id} · línea {self.line_number}"

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        movement_type = self.movement.movement_type
        source = self.source_warehouse_id is not None
        destination = self.destination_warehouse_id is not None
        if self.quantity is not None and self.quantity <= 0:
            errors["quantity"] = "La cantidad debe ser mayor que cero."
        if (
            self.quantity is not None
            and self.product_id
            and not self.product.stock_uom.allows_decimal
            and self.quantity != self.quantity.to_integral_value()
        ):
            errors["quantity"] = "La unidad de medida no permite cantidades fraccionarias."
        if self.product_id:
            if not self.product.is_active:
                errors["product"] = "El producto debe estar activo."
            elif self.product.tracking_mode != Product.TrackingMode.NONE:
                errors["product"] = "El producto requiere control por lote o serie."
            elif not self.product.category.is_active or not self.product.stock_uom.is_active:
                errors["product"] = "La categoría y unidad del producto deben estar activas."
        pairs = (
            ("source", self.source_warehouse, self.source_location),
            ("destination", self.destination_warehouse, self.destination_location),
        )
        for prefix, warehouse, location in pairs:
            if warehouse and not warehouse.is_active:
                errors[f"{prefix}_warehouse"] = "El almacén debe estar activo."
            if location:
                if not location.is_active:
                    errors[f"{prefix}_location"] = "La ubicación debe estar activa."
                elif not warehouse or location.warehouse_id != warehouse.pk:
                    errors[f"{prefix}_location"] = "La ubicación no pertenece al almacén indicado."
        if movement_type in {
            StockMovement.MovementType.RECEIPT,
            StockMovement.MovementType.ADJUSTMENT_IN,
        }:
            if source or not destination:
                errors["destination_warehouse"] = "El movimiento exige únicamente un destino."
        elif movement_type in {
            StockMovement.MovementType.ISSUE,
            StockMovement.MovementType.ADJUSTMENT_OUT,
        }:
            if not source or destination:
                errors["source_warehouse"] = "El movimiento exige únicamente un origen."
        elif movement_type in {
            StockMovement.MovementType.TRANSFER,
            StockMovement.MovementType.REVERSAL,
        }:
            if not source and not destination:
                errors["movement"] = "La línea debe indicar origen o destino."
            if movement_type == StockMovement.MovementType.TRANSFER and (
                not source or not destination
            ):
                errors["movement"] = "La transferencia exige origen y destino."
            if (
                source
                and destination
                and (
                    self.source_warehouse_id,
                    self.source_location_id,
                )
                == (self.destination_warehouse_id, self.destination_location_id)
            ):
                errors["movement"] = "El origen y destino no pueden ser iguales."
        if self.movement_id:
            status = (
                StockMovement.objects.filter(pk=self.movement_id)
                .values_list("status", flat=True)
                .first()
            )
            if status and status != StockMovement.Status.DRAFT:
                errors["movement"] = "Las líneas publicadas son inmutables."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:  # noqa: DJ012
        if self.movement_id:
            status = (
                StockMovement.objects.filter(pk=self.movement_id)
                .values_list("status", flat=True)
                .first()
            )
            if status and status != StockMovement.Status.DRAFT:
                raise ValidationError("Las líneas publicadas son inmutables.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.movement.status != StockMovement.Status.DRAFT:
            raise ValidationError("Las líneas publicadas son inmutables.")
        return super().delete(*args, **kwargs)


class StockBalanceQuerySet(models.QuerySet):
    def with_available(self):
        return self.annotate(
            _available_quantity=ExpressionWrapper(
                F("physical_quantity") - F("reserved_quantity") - F("blocked_quantity"),
                output_field=DecimalField(max_digits=20, decimal_places=6),
            )
        )

    def available(self):
        return self.with_available().filter(_available_quantity__gt=0)

    def for_product(self, product):
        return self.filter(product=product)

    def for_warehouse(self, warehouse):
        return self.filter(warehouse=warehouse)

    def for_location(self, location):
        return self.filter(location=location)

    def with_stock(self):
        return self.filter(physical_quantity__gt=0)


class StockBalance(models.Model):
    product = models.ForeignKey(
        Product, verbose_name="producto", related_name="stock_balances", on_delete=models.PROTECT
    )
    warehouse = models.ForeignKey(
        Warehouse, verbose_name="almacén", related_name="stock_balances", on_delete=models.PROTECT
    )
    location = models.ForeignKey(
        WarehouseLocation,
        verbose_name="ubicación",
        related_name="stock_balances",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    physical_quantity = models.DecimalField(
        "cantidad física", max_digits=20, decimal_places=6, default=Decimal("0")
    )
    reserved_quantity = models.DecimalField(
        "cantidad reservada", max_digits=20, decimal_places=6, default=Decimal("0")
    )
    blocked_quantity = models.DecimalField(
        "cantidad bloqueada", max_digits=20, decimal_places=6, default=Decimal("0")
    )
    updated_at = models.DateTimeField("actualizado el", auto_now=True)
    objects = StockBalanceQuerySet.as_manager()

    class Meta:
        ordering = ("product__code", "warehouse__code", "location__code")
        verbose_name = "saldo de inventario"
        verbose_name_plural = "saldos de inventario"
        constraints = [
            models.UniqueConstraint(
                fields=("product", "warehouse", "location"),
                name="inventory_balance_key_uniq",
                nulls_distinct=False,
            ),
            models.CheckConstraint(
                condition=Q(physical_quantity__gte=0), name="inventory_balance_physical_nonnegative"
            ),
            models.CheckConstraint(
                condition=Q(reserved_quantity__gte=0), name="inventory_balance_reserved_nonnegative"
            ),
            models.CheckConstraint(
                condition=Q(blocked_quantity__gte=0), name="inventory_balance_blocked_nonnegative"
            ),
            models.CheckConstraint(
                condition=Q(reserved_quantity__lte=F("physical_quantity") - F("blocked_quantity")),
                name="inventory_balance_allocations_valid",
            ),
        ]
        indexes = [
            models.Index(fields=("warehouse", "product"), name="inventory_balance_wh_prod_idx"),
            models.Index(fields=("location", "product"), name="inventory_balance_loc_prod_idx"),
        ]

    def __str__(self) -> str:
        place = self.location.code if self.location_id else "sin ubicación"
        return f"{self.product.code} · {self.warehouse.code} · {place}"

    @property
    def available_quantity(self) -> Decimal:
        return getattr(
            self,
            "_available_quantity",
            self.physical_quantity - self.reserved_quantity - self.blocked_quantity,
        )

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.location_id and self.location.warehouse_id != self.warehouse_id:
            errors["location"] = "La ubicación no pertenece al almacén indicado."
        if min(self.physical_quantity, self.reserved_quantity, self.blocked_quantity) < 0:
            errors["physical_quantity"] = "Las cantidades del saldo no pueden ser negativas."
        if self.reserved_quantity + self.blocked_quantity > self.physical_quantity:
            errors["reserved_quantity"] = "Las cantidades reservada y bloqueada superan el físico."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:  # noqa: DJ012
        if self.pk and not getattr(self, "_inventory_service_write", False):
            raise ValidationError(
                "Los saldos solo pueden modificarse mediante el motor de inventario."
            )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Los saldos de inventario no pueden eliminarse.")


class ImmutableLedgerQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("El libro de inventario es inmutable.")

    def delete(self):
        raise ValidationError("El libro de inventario es inmutable.")


class StockLedgerEntry(models.Model):
    class EntrySide(models.TextChoices):
        SOURCE = "SOURCE", "Origen"
        DESTINATION = "DESTINATION", "Destino"

    created_at = models.DateTimeField("creado el", auto_now_add=True, db_index=True)
    effective_at = models.DateTimeField("fecha efectiva", db_index=True)
    movement = models.ForeignKey(
        StockMovement,
        verbose_name="movimiento",
        related_name="ledger_entries",
        on_delete=models.PROTECT,
    )
    movement_line = models.ForeignKey(
        StockMovementLine,
        verbose_name="línea",
        related_name="ledger_entries",
        on_delete=models.PROTECT,
    )
    entry_side = models.CharField("lado", max_length=12, choices=EntrySide.choices)
    product = models.ForeignKey(
        Product,
        verbose_name="producto",
        related_name="stock_ledger_entries",
        on_delete=models.PROTECT,
    )
    warehouse = models.ForeignKey(
        Warehouse,
        verbose_name="almacén",
        related_name="stock_ledger_entries",
        on_delete=models.PROTECT,
    )
    location = models.ForeignKey(
        WarehouseLocation,
        verbose_name="ubicación",
        related_name="stock_ledger_entries",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    quantity_delta = models.DecimalField("variación", max_digits=20, decimal_places=6)
    balance_after = models.DecimalField("saldo posterior", max_digits=20, decimal_places=6)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="actor",
        related_name="stock_ledger_entries",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    objects = ImmutableLedgerQuerySet.as_manager()

    class Meta:
        ordering = ("effective_at", "pk")
        verbose_name = "entrada de kardex"
        verbose_name_plural = "entradas de kardex"
        constraints = [
            models.UniqueConstraint(
                fields=("movement_line", "entry_side"), name="inventory_ledger_line_side_uniq"
            ),
            models.CheckConstraint(
                condition=~Q(quantity_delta=0), name="inventory_ledger_delta_nonzero"
            ),
            models.CheckConstraint(
                condition=Q(balance_after__gte=0), name="inventory_ledger_balance_nonnegative"
            ),
        ]
        indexes = [
            models.Index(
                fields=("product", "warehouse", "location", "effective_at"),
                name="inventory_ledger_stock_idx",
            )
        ]

    def __str__(self) -> str:
        return f"{self.movement.display_id} · {self.quantity_delta}"

    def save(self, *args, **kwargs) -> None:  # noqa: DJ012
        if self.pk:
            raise ValidationError("El libro de inventario es inmutable.")
        if not getattr(self, "_inventory_service_write", False):
            raise ValidationError("El libro solo puede escribirse mediante el motor de inventario.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("El libro de inventario es inmutable.")
