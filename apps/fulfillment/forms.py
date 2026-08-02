from django import forms

from apps.common.forms import BootstrapFormMixin
from apps.users.models import User
from apps.warehouses.models import Warehouse

from .models import Package, PickingLine


class ExpectedVersionForm(BootstrapFormMixin, forms.Form):
    expected_version = forms.IntegerField(min_value=1, widget=forms.HiddenInput())

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.apply_bootstrap()


class ReleaseToWarehouseForm(BootstrapFormMixin, forms.Form):
    expected_request_version = forms.IntegerField(min_value=1, widget=forms.HiddenInput())
    allow_partial_reservation = forms.BooleanField(
        label="Autorizar reserva parcial",
        required=False,
    )
    partial_reason = forms.CharField(
        label="Motivo de la atención parcial",
        required=False,
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
    )

    def clean(self):
        cleaned = super().clean()
        if (
            cleaned.get("allow_partial_reservation")
            and not cleaned.get("partial_reason", "").strip()
        ):
            self.add_error("partial_reason", "Debes registrar un motivo.")
        return cleaned

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.apply_bootstrap()


class AssignmentForm(ExpectedVersionForm):
    assigned_to = forms.ModelChoiceField(
        label="Operador",
        queryset=User.objects.none(),
    )

    def __init__(self, *args, warehouse=None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        queryset = User.objects.filter(
            is_active=True,
            warehouse_accesses__warehouse=warehouse,
            warehouse_accesses__is_active=True,
            warehouse_accesses__access_level__in=("OPERATE", "MANAGE"),
        ).distinct()
        self.fields["assigned_to"].queryset = queryset
        self.apply_bootstrap()


class RecordPickingForm(ExpectedVersionForm):
    picking_line = forms.ModelChoiceField(label="Línea", queryset=PickingLine.objects.none())
    quantity = forms.DecimalField(label="Cantidad recogida", min_value=0, decimal_places=6)

    def __init__(self, *args, picking_list=None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        if picking_list is not None:
            self.fields["picking_line"].queryset = picking_list.lines.select_related(
                "product", "batch", "serial_number"
            )
        self.apply_bootstrap()


class DiscrepancyForm(ExpectedVersionForm):
    picking_line = forms.ModelChoiceField(label="Línea", queryset=PickingLine.objects.none())
    discrepancy_type = forms.ChoiceField(
        label="Tipo de discrepancia",
        choices=PickingLine.DiscrepancyType.choices,
    )
    reason = forms.CharField(
        label="Motivo",
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
    )

    def __init__(self, *args, picking_list=None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        if picking_list is not None:
            self.fields["picking_line"].queryset = picking_list.lines.select_related("product")
        self.apply_bootstrap()


class VerificationForm(ExpectedVersionForm):
    verification_notes = forms.CharField(
        label="Notas de verificación",
        required=False,
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class ReasonForm(ExpectedVersionForm):
    reason = forms.CharField(
        label="Motivo",
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class CreatePackageForm(BootstrapFormMixin, forms.Form):
    expected_version = forms.IntegerField(min_value=1, widget=forms.HiddenInput())
    origin_warehouse = forms.ModelChoiceField(
        label="Almacén de origen",
        queryset=Warehouse.objects.none(),
    )
    package_type = forms.ChoiceField(label="Tipo", choices=Package.PackageType.choices)
    weight_kg = forms.DecimalField(label="Peso (kg)", required=False, min_value=0.001)
    length_cm = forms.DecimalField(label="Largo (cm)", required=False, min_value=0.01)
    width_cm = forms.DecimalField(label="Ancho (cm)", required=False, min_value=0.01)
    height_cm = forms.DecimalField(label="Alto (cm)", required=False, min_value=0.01)
    seal_number = forms.CharField(label="Número de sello", required=False, max_length=100)
    notes = forms.CharField(
        label="Notas",
        required=False,
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, fulfillment_order=None, actor=None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        if fulfillment_order is not None:
            warehouse_ids = fulfillment_order.picking_lists.filter(status="VERIFIED").values_list(
                "warehouse_id", flat=True
            )
            queryset = Warehouse.objects.filter(pk__in=warehouse_ids, is_active=True)
            if actor is not None:
                from apps.warehouses.policies import visible_warehouses

                queryset = queryset.filter(
                    pk__in=visible_warehouses(actor, minimum_level="OPERATE")
                )
            self.fields["origin_warehouse"].queryset = queryset.distinct()
        self.apply_bootstrap()


class AddPackageItemForm(BootstrapFormMixin, forms.Form):
    expected_version = forms.IntegerField(min_value=1, widget=forms.HiddenInput())
    picking_line = forms.ModelChoiceField(
        label="Línea verificada", queryset=PickingLine.objects.none()
    )
    quantity = forms.DecimalField(label="Cantidad", min_value=0.000001, decimal_places=6)

    def __init__(self, *args, package=None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        if package is not None:
            self.fields["picking_line"].queryset = PickingLine.objects.filter(
                picking_list__fulfillment_order=package.fulfillment_order,
                picking_list__warehouse=package.origin_warehouse,
                picking_list__status="VERIFIED",
            ).select_related("product", "batch", "serial_number")
        self.apply_bootstrap()


class SealPackageForm(ExpectedVersionForm):
    seal_number = forms.CharField(label="Número de sello", required=False, max_length=100)
