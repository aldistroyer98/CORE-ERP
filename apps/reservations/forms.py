from django import forms

from apps.common.forms import BootstrapFormMixin
from apps.warehouses.models import Warehouse, WarehouseUserAccess
from apps.warehouses.policies import visible_warehouses


class ReservationOptionsForm(BootstrapFormMixin, forms.Form):
    preferred_warehouse = forms.ModelChoiceField(
        label="Almacén preferido", required=False, queryset=Warehouse.objects.none()
    )
    allow_cross_warehouse = forms.BooleanField(
        label="Permitir varios almacenes", required=False, initial=True
    )
    allow_partial = forms.BooleanField(
        label="Permitir reserva parcial", required=False, initial=False
    )

    def __init__(self, *args, **kwargs) -> None:
        actor = kwargs.pop("actor", None)
        minimum_access_level = kwargs.pop(
            "minimum_access_level", WarehouseUserAccess.AccessLevel.VIEW
        )
        super().__init__(*args, **kwargs)
        queryset = Warehouse.objects.filter(
            is_active=True, allows_commercial_reservations=True
        ).exclude(
            warehouse_kind__in=(
                Warehouse.WarehouseKind.QUARANTINE,
                Warehouse.WarehouseKind.OBSERVED,
                Warehouse.WarehouseKind.EXPIRED,
                Warehouse.WarehouseKind.RETURNS,
                Warehouse.WarehouseKind.IN_TRANSIT,
            )
        )
        if actor is not None:
            queryset = queryset.filter(
                pk__in=visible_warehouses(actor, minimum_level=minimum_access_level).values("pk")
            )
        self.fields["preferred_warehouse"].queryset = queryset
        self.apply_bootstrap()

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("allow_cross_warehouse") and not cleaned.get("preferred_warehouse"):
            raise forms.ValidationError("Debes elegir un almacén cuando no se permite usar varios.")
        return cleaned


class CreateReservationForm(ReservationOptionsForm):
    expires_at = forms.DateTimeField(
        label="Vencimiento",
        required=False,
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
    )
    expected_request_version = forms.IntegerField(min_value=1, widget=forms.HiddenInput())


class ExpectedReservationVersionForm(BootstrapFormMixin, forms.Form):
    expected_version = forms.IntegerField(min_value=1, widget=forms.HiddenInput())

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.apply_bootstrap()


class ReleaseReservationForm(ExpectedReservationVersionForm):
    reason = forms.CharField(
        label="Motivo", max_length=500, widget=forms.Textarea(attrs={"rows": 3})
    )
