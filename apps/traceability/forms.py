from django import forms
from django.db.models import Q

from apps.catalog.models import Product
from apps.common.forms import BootstrapFormMixin
from apps.warehouses.models import Warehouse, WarehouseLocation, WarehouseUserAccess
from apps.warehouses.policies import visible_warehouses

from .models import Batch, QualityInspection, SerialNumber


class BatchForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Batch
        fields = (
            "product",
            "code",
            "manufacturing_date",
            "expiry_date",
            "received_at",
            "supplier_reference",
            "certificate_reference",
            "notes",
        )
        widgets = {
            "manufacturing_date": forms.DateInput(attrs={"type": "date"}),
            "expiry_date": forms.DateInput(attrs={"type": "date"}),
            "received_at": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        current_id = self.instance.product_id
        products = Product.objects.filter(is_active=True, tracking_mode=Product.TrackingMode.BATCH)
        if current_id:
            products = Product.objects.filter(
                Q(is_active=True, tracking_mode=Product.TrackingMode.BATCH) | Q(pk=current_id)
            )
        self.fields["product"].queryset = products.order_by("code")
        if self.instance.pk and self.instance._has_history():
            self.fields["product"].disabled = True
            self.fields["code"].disabled = True
        self.apply_bootstrap()


class SerialNumberForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = SerialNumber
        fields = (
            "product",
            "serial_number",
            "manufacturer_serial",
            "manufacturing_date",
            "notes",
        )
        widgets = {
            "manufacturing_date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        current_id = self.instance.product_id
        products = Product.objects.filter(is_active=True, tracking_mode=Product.TrackingMode.SERIAL)
        if current_id:
            products = Product.objects.filter(
                Q(is_active=True, tracking_mode=Product.TrackingMode.SERIAL) | Q(pk=current_id)
            )
        self.fields["product"].queryset = products.order_by("code")
        if self.instance.pk and self.instance._has_history():
            self.fields["product"].disabled = True
            self.fields["serial_number"].disabled = True
        self.apply_bootstrap()


class QualityInspectionForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = QualityInspection
        fields = (
            "batch",
            "serial_number",
            "warehouse",
            "location",
            "source_quality_status",
            "decision",
            "quantity",
            "reason",
            "notes",
        )
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, actor=None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["batch"].queryset = (
            Batch.objects.active().select_related("product").fefo_ordered()
        )
        self.fields["serial_number"].queryset = SerialNumber.objects.active().select_related(
            "product"
        )
        warehouses = Warehouse.objects.filter(is_active=True)
        if actor is not None:
            warehouses = visible_warehouses(
                actor,
                minimum_level=WarehouseUserAccess.AccessLevel.OPERATE,
            ).filter(is_active=True)
        self.fields["warehouse"].queryset = warehouses.order_by("code")
        self.fields["location"].queryset = WarehouseLocation.objects.filter(
            is_active=True,
            warehouse__in=warehouses,
        ).select_related("warehouse")
        self.apply_bootstrap()


class ReverseQualityInspectionForm(BootstrapFormMixin, forms.Form):
    reason = forms.CharField(
        label="Motivo de reversión",
        max_length=255,
        widget=forms.Textarea(attrs={"rows": 3}),
    )

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.apply_bootstrap()


class FefoSuggestionForm(BootstrapFormMixin, forms.Form):
    product = forms.ModelChoiceField(
        label="Producto por lote",
        queryset=Product.objects.none(),
    )
    warehouse = forms.ModelChoiceField(label="Almacén", queryset=Warehouse.objects.none())
    location = forms.ModelChoiceField(
        label="Ubicación",
        queryset=WarehouseLocation.objects.none(),
        required=False,
    )
    quantity = forms.DecimalField(label="Cantidad", max_digits=20, decimal_places=6, min_value=0)

    def __init__(self, *args, actor=None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.filter(
            is_active=True, tracking_mode=Product.TrackingMode.BATCH
        ).order_by("code")
        warehouses = Warehouse.objects.filter(is_active=True)
        if actor is not None:
            warehouses = visible_warehouses(
                actor,
                minimum_level=WarehouseUserAccess.AccessLevel.VIEW,
            ).filter(is_active=True)
        self.fields["warehouse"].queryset = warehouses.order_by("code")
        self.fields["location"].queryset = WarehouseLocation.objects.filter(
            is_active=True,
            warehouse__in=warehouses,
        ).select_related("warehouse")
        self.apply_bootstrap()

    def clean_quantity(self):
        quantity = self.cleaned_data["quantity"]
        if quantity <= 0:
            raise forms.ValidationError("La cantidad debe ser mayor que cero.")
        return quantity

    def clean(self):
        cleaned = super().clean()
        warehouse = cleaned.get("warehouse")
        location = cleaned.get("location")
        if warehouse and location and location.warehouse_id != warehouse.pk:
            self.add_error("location", "La ubicación no pertenece al almacén indicado.")
        return cleaned
