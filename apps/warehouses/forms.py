from django import forms
from django.db.models import Q

from apps.common.forms import BootstrapFormMixin
from apps.users.models import User

from .models import Warehouse, WarehouseLocation, WarehouseUserAccess


class WarehouseForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Warehouse
        fields = (
            "code",
            "name",
            "warehouse_kind",
            "description",
            "address",
            "responsible_user",
            "allows_commercial_reservations",
            "reservation_priority",
        )

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        queryset = User.objects.filter(is_active=True)
        if self.instance.responsible_user_id:
            queryset = User.objects.filter(
                Q(is_active=True) | Q(pk=self.instance.responsible_user_id)
            )
        self.fields["responsible_user"].queryset = queryset.order_by("username")
        self.fields["reservation_priority"].required = False
        self.fields["reservation_priority"].initial = self.instance.reservation_priority or 100
        self.apply_bootstrap()

    def clean_reservation_priority(self):
        return self.cleaned_data.get("reservation_priority") or 100


class WarehouseLocationForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = WarehouseLocation
        fields = (
            "code",
            "name",
            "aisle",
            "rack",
            "shelf",
            "bin",
            "description",
        )

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.apply_bootstrap()


class WarehouseAccessCreateForm(BootstrapFormMixin, forms.Form):
    user = forms.ModelChoiceField(label="Usuario", queryset=User.objects.none())
    access_level = forms.ChoiceField(
        label="Nivel de acceso",
        choices=WarehouseUserAccess.AccessLevel.choices,
    )

    def __init__(self, *args, warehouse: Warehouse, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = (
            User.objects.filter(is_active=True)
            .exclude(warehouse_accesses__warehouse=warehouse)
            .order_by("username")
        )
        self.apply_bootstrap()


class UserWarehouseAccessCreateForm(BootstrapFormMixin, forms.Form):
    warehouse = forms.ModelChoiceField(label="Almacén", queryset=Warehouse.objects.none())
    access_level = forms.ChoiceField(
        label="Nivel de acceso",
        choices=WarehouseUserAccess.AccessLevel.choices,
    )

    def __init__(self, *args, user: User, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["warehouse"].queryset = (
            Warehouse.objects.filter(is_active=True)
            .exclude(user_accesses__user=user)
            .order_by("code")
        )
        self.apply_bootstrap()


class WarehouseAccessUpdateForm(BootstrapFormMixin, forms.Form):
    access_level = forms.ChoiceField(
        label="Nivel de acceso",
        choices=WarehouseUserAccess.AccessLevel.choices,
    )
    expected_version = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    return_to = forms.ChoiceField(
        choices=(("warehouse", "Almacén"), ("user", "Usuario")),
        widget=forms.HiddenInput,
    )

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.apply_bootstrap()


class WarehouseAccessActiveForm(BootstrapFormMixin, forms.Form):
    expected_version = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    return_to = forms.ChoiceField(
        choices=(("warehouse", "Almacén"), ("user", "Usuario")),
        widget=forms.HiddenInput,
    )

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.apply_bootstrap()
