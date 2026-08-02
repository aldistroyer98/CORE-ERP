from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.functions import Lower

from apps.common.models import ActivatableModel, ActorTrackedModel, TimeStampedModel
from apps.common.normalization import normalize_code, normalize_spaces


class ProductCategory(ActivatableModel, ActorTrackedModel, TimeStampedModel):
    code = models.CharField("código", max_length=50)
    name = models.CharField("nombre", max_length=150, db_index=True)
    description = models.TextField("descripción", blank=True)
    parent = models.ForeignKey(
        "self",
        verbose_name="categoría padre",
        related_name="children",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )

    class Meta:
        ordering = ("code",)
        verbose_name = "categoría de producto"
        verbose_name_plural = "categorías de productos"
        constraints = [
            models.UniqueConstraint(Lower("code"), name="catalog_category_code_ci_uniq"),
            models.CheckConstraint(
                condition=models.Q(parent__isnull=True) | ~models.Q(parent=models.F("id")),
                name="catalog_category_not_self_parent",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.code} · {self.name}"

    def clean(self) -> None:
        self.code = normalize_code(self.code)
        self.name = normalize_spaces(self.name)
        super().clean()
        if self.parent_id and self.pk and self.parent_id == self.pk:
            raise ValidationError({"parent": "Una categoría no puede ser su propio padre."})
        ancestor = self.parent
        visited: set[int] = set()
        while ancestor is not None:
            if ancestor.pk == self.pk or (ancestor.pk and ancestor.pk in visited):
                raise ValidationError(
                    {"parent": "La jerarquía de categorías no puede ser circular."}
                )
            if ancestor.pk:
                visited.add(ancestor.pk)
            ancestor = ancestor.parent

    def save(self, *args, **kwargs) -> None:
        self.code = normalize_code(self.code)
        self.name = normalize_spaces(self.name)
        super().save(*args, **kwargs)


class Brand(ActivatableModel, ActorTrackedModel, TimeStampedModel):
    code = models.CharField("código", max_length=50)
    name = models.CharField("nombre", max_length=150, db_index=True)
    description = models.TextField("descripción", blank=True)

    class Meta:
        ordering = ("name", "code")
        verbose_name = "marca"
        verbose_name_plural = "marcas"
        constraints = [models.UniqueConstraint(Lower("code"), name="catalog_brand_code_ci_uniq")]

    def __str__(self) -> str:
        return f"{self.code} · {self.name}"

    def clean(self) -> None:
        self.code = normalize_code(self.code)
        self.name = normalize_spaces(self.name)
        super().clean()

    def save(self, *args, **kwargs) -> None:
        self.code = normalize_code(self.code)
        self.name = normalize_spaces(self.name)
        super().save(*args, **kwargs)


class UnitOfMeasure(ActivatableModel, ActorTrackedModel, TimeStampedModel):
    code = models.CharField("código", max_length=20)
    name = models.CharField("nombre", max_length=100, db_index=True)
    symbol = models.CharField("símbolo", max_length=20)
    allows_decimal = models.BooleanField("permite decimales", default=False)
    description = models.TextField("descripción", blank=True)

    class Meta:
        ordering = ("name", "code")
        verbose_name = "unidad de medida"
        verbose_name_plural = "unidades de medida"
        constraints = [models.UniqueConstraint(Lower("code"), name="catalog_uom_code_ci_uniq")]

    def __str__(self) -> str:
        return f"{self.code} · {self.name} ({self.symbol})"

    def clean(self) -> None:
        self.code = normalize_code(self.code)
        self.name = normalize_spaces(self.name)
        self.symbol = self.symbol.strip()
        super().clean()

    def save(self, *args, **kwargs) -> None:
        self.code = normalize_code(self.code)
        self.name = normalize_spaces(self.name)
        self.symbol = self.symbol.strip()
        super().save(*args, **kwargs)


class Product(ActivatableModel, ActorTrackedModel, TimeStampedModel):
    class ProductType(models.TextChoices):
        REAGENT = "REAGENT", "Reactivo"
        MEDICAL_EQUIPMENT = "MEDICAL_EQUIPMENT", "Equipo médico"
        SPARE_PART = "SPARE_PART", "Repuesto"
        CONSUMABLE = "CONSUMABLE", "Consumible"
        CALIBRATOR = "CALIBRATOR", "Calibrador"
        CONTROL = "CONTROL", "Control"
        ACCESSORY = "ACCESSORY", "Accesorio"
        OTHER = "OTHER", "Otro"

    class TrackingMode(models.TextChoices):
        NONE = "NONE", "Sin trazabilidad"
        BATCH = "BATCH", "Por lote"
        SERIAL = "SERIAL", "Por número de serie"

    code = models.CharField("código interno", max_length=50)
    manufacturer_code = models.CharField("código de fabricante", max_length=100, blank=True)
    name = models.CharField("nombre", max_length=200, db_index=True)
    description = models.TextField("descripción", blank=True)
    product_type = models.CharField(
        "tipo de producto", max_length=30, choices=ProductType.choices, db_index=True
    )
    category = models.ForeignKey(
        ProductCategory,
        verbose_name="categoría",
        related_name="products",
        on_delete=models.PROTECT,
    )
    brand = models.ForeignKey(
        Brand,
        verbose_name="marca",
        related_name="products",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    stock_uom = models.ForeignKey(
        UnitOfMeasure,
        verbose_name="unidad de inventario",
        related_name="products",
        on_delete=models.PROTECT,
    )
    tracking_mode = models.CharField(
        "modo de trazabilidad", max_length=10, choices=TrackingMode.choices, db_index=True
    )
    requires_expiry_control = models.BooleanField("requiere control de vencimiento", default=False)
    requires_quality_inspection = models.BooleanField(
        "requiere inspección de calidad", default=False
    )
    requires_cold_chain = models.BooleanField("requiere cadena de frío", default=False)
    minimum_storage_temperature_c = models.DecimalField(
        "temperatura mínima (°C)", max_digits=6, decimal_places=2, null=True, blank=True
    )
    maximum_storage_temperature_c = models.DecimalField(
        "temperatura máxima (°C)", max_digits=6, decimal_places=2, null=True, blank=True
    )
    shelf_life_days = models.PositiveIntegerField("vida útil (días)", null=True, blank=True)
    regulatory_registration = models.CharField("registro regulatorio", max_length=100, blank=True)

    class Meta:
        ordering = ("code",)
        verbose_name = "producto"
        verbose_name_plural = "productos"
        constraints = [
            models.UniqueConstraint(Lower("code"), name="catalog_product_code_ci_uniq"),
            models.CheckConstraint(
                condition=models.Q(requires_expiry_control=False) | models.Q(tracking_mode="BATCH"),
                name="catalog_product_expiry_requires_batch",
            ),
            models.CheckConstraint(
                condition=models.Q(shelf_life_days__isnull=True) | models.Q(shelf_life_days__gt=0),
                name="catalog_product_shelf_life_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(minimum_storage_temperature_c__isnull=True)
                | models.Q(maximum_storage_temperature_c__isnull=True)
                | models.Q(
                    minimum_storage_temperature_c__lte=models.F("maximum_storage_temperature_c")
                ),
                name="catalog_product_temperature_order",
            ),
            models.CheckConstraint(
                condition=models.Q(requires_cold_chain=False)
                | (
                    models.Q(minimum_storage_temperature_c__isnull=False)
                    & models.Q(maximum_storage_temperature_c__isnull=False)
                ),
                name="catalog_product_cold_chain_temperatures",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.code} · {self.name}"

    def clean(self) -> None:
        self.code = normalize_code(self.code)
        self.manufacturer_code = self.manufacturer_code.strip()
        self.name = normalize_spaces(self.name)
        self.regulatory_registration = self.regulatory_registration.strip()
        super().clean()
        errors: dict[str, str] = {}
        if self.category_id and not self.category.is_active:
            errors["category"] = "La categoría seleccionada debe estar activa."
        if self.brand_id and not self.brand.is_active:
            errors["brand"] = "La marca seleccionada debe estar activa."
        if self.stock_uom_id and not self.stock_uom.is_active:
            errors["stock_uom"] = "La unidad de medida seleccionada debe estar activa."
        if self.requires_expiry_control and self.tracking_mode != self.TrackingMode.BATCH:
            errors["requires_expiry_control"] = (
                "El control de vencimiento requiere trazabilidad por lote."
            )
        if (
            self.tracking_mode == self.TrackingMode.SERIAL
            and self.stock_uom_id
            and self.stock_uom.allows_decimal
        ):
            errors["stock_uom"] = "Un producto serializado requiere una unidad no fraccionaria."
        if self.pk:
            persisted = (
                type(self)
                .objects.filter(pk=self.pk)
                .values("tracking_mode", "requires_expiry_control")
                .first()
            )
            inventory_line = apps.get_model("inventory", "StockMovementLine")
            stock_balance = apps.get_model("inventory", "StockBalance")
            stock_ledger = apps.get_model("inventory", "StockLedgerEntry")
            batch_model = apps.get_model("traceability", "Batch")
            serial_model = apps.get_model("traceability", "SerialNumber")
            has_history = bool(
                inventory_line.objects.filter(product=self).exists()
                or stock_balance.objects.filter(product=self).exists()
                or stock_ledger.objects.filter(product=self).exists()
                or batch_model.objects.filter(product=self).exists()
                or serial_model.objects.filter(product=self).exists()
            )
            if persisted and persisted["tracking_mode"] != self.tracking_mode and has_history:
                errors["tracking_mode"] = (
                    "La trazabilidad no puede cambiar cuando el producto tiene historial."
                )
            if (
                persisted
                and persisted["requires_expiry_control"]
                and not self.requires_expiry_control
                and batch_model.objects.filter(product=self, expiry_date__isnull=False).exists()
            ):
                errors["requires_expiry_control"] = (
                    "No se puede desactivar el vencimiento cuando existen lotes controlados."
                )
        if self.shelf_life_days is not None and self.shelf_life_days <= 0:
            errors["shelf_life_days"] = "La vida útil debe ser positiva."
        minimum = self.minimum_storage_temperature_c
        maximum = self.maximum_storage_temperature_c
        if minimum is not None and maximum is not None and minimum > maximum:
            errors["maximum_storage_temperature_c"] = (
                "La temperatura máxima no puede ser menor que la mínima."
            )
        if self.requires_cold_chain and (minimum is None or maximum is None):
            errors["requires_cold_chain"] = (
                "La cadena de frío requiere temperaturas mínima y máxima."
            )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs) -> None:
        self.code = normalize_code(self.code)
        self.manufacturer_code = self.manufacturer_code.strip()
        self.name = normalize_spaces(self.name)
        self.regulatory_registration = self.regulatory_registration.strip()
        if self.pk:
            self.full_clean()
        super().save(*args, **kwargs)
