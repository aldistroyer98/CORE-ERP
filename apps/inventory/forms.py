from django import forms
from django.core.exceptions import ValidationError
from django.forms import BaseInlineFormSet, inlineformset_factory

from apps.catalog.models import Product
from apps.common.forms import BootstrapFormMixin
from apps.traceability.models import Batch, QualityStatus, SerialNumber
from apps.warehouses.models import Warehouse, WarehouseLocation

from .models import StockMovement, StockMovementLine


class StockMovementForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = StockMovement
        fields = ("movement_type", "reference_number", "external_reference", "reason", "notes")
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, actor=None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        choices = [
            choice
            for choice in StockMovement.MovementType.choices
            if choice[0]
            not in {
                StockMovement.MovementType.REVERSAL,
                StockMovement.MovementType.QUALITY_CHANGE,
            }
        ]
        if actor and not actor.has_perm("inventory.perform_stock_adjustment"):
            choices = [
                choice
                for choice in choices
                if choice[0]
                not in {
                    StockMovement.MovementType.ADJUSTMENT_IN,
                    StockMovement.MovementType.ADJUSTMENT_OUT,
                }
            ]
        self.fields["movement_type"].choices = choices
        self.apply_bootstrap()


class StockMovementLineForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = StockMovementLine
        fields = (
            "line_number",
            "product",
            "batch",
            "serial_number",
            "quantity",
            "source_warehouse",
            "source_location",
            "source_quality_status",
            "destination_warehouse",
            "destination_location",
            "destination_quality_status",
            "notes",
        )

    def __init__(self, *args, actor=None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        from apps.warehouses.policies import visible_warehouses

        self.fields["product"].queryset = Product.objects.filter(is_active=True).select_related(
            "stock_uom"
        )
        self.fields["batch"].queryset = (
            Batch.objects.active().select_related("product").fefo_ordered()
        )
        self.fields["serial_number"].queryset = SerialNumber.objects.active().select_related(
            "product"
        )
        warehouses = Warehouse.objects.filter(is_active=True)
        if actor is not None:
            warehouses = warehouses.filter(
                pk__in=visible_warehouses(actor, minimum_level="OPERATE")
            )
        self.fields["source_warehouse"].queryset = warehouses
        self.fields["destination_warehouse"].queryset = warehouses
        self.fields["source_location"].queryset = WarehouseLocation.objects.filter(
            is_active=True, warehouse__in=warehouses
        ).select_related("warehouse")
        self.fields["destination_location"].queryset = WarehouseLocation.objects.filter(
            is_active=True, warehouse__in=warehouses
        ).select_related("warehouse")
        self.fields["source_quality_status"].choices = (
            ("", "---------"),
            *QualityStatus.choices,
        )
        self.fields["destination_quality_status"].choices = (
            ("", "---------"),
            *QualityStatus.choices,
        )
        self.apply_bootstrap()


class StockMovementLineFormSet(BaseInlineFormSet):
    def clean(self) -> None:
        super().clean()
        if any(self.errors):
            return
        keys: set[tuple] = set()
        active_forms = 0
        for form in self.forms:
            data = getattr(form, "cleaned_data", {})
            if not data or data.get("DELETE"):
                continue
            active_forms += 1
            key = (
                data.get("product"),
                data.get("batch"),
                data.get("serial_number"),
                data.get("source_warehouse"),
                data.get("source_location"),
                data.get("source_quality_status"),
                data.get("destination_warehouse"),
                data.get("destination_location"),
                data.get("destination_quality_status"),
            )
            if key in keys:
                raise ValidationError("No se permiten líneas equivalentes duplicadas.")
            keys.add(key)
        if not active_forms:
            raise ValidationError("El movimiento debe contener al menos una línea.")


StockMovementLineFormSetFactory = inlineformset_factory(
    StockMovement,
    StockMovementLine,
    form=StockMovementLineForm,
    formset=StockMovementLineFormSet,
    extra=1,
    can_delete=True,
)


class ReverseMovementForm(BootstrapFormMixin, forms.Form):
    reason = forms.CharField(
        label="Motivo de reversión",
        max_length=255,
        widget=forms.Textarea(attrs={"rows": 3}),
    )

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.apply_bootstrap()
