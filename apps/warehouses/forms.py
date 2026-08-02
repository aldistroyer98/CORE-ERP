from django import forms
from django.db.models import Q

from apps.common.forms import BootstrapFormMixin
from apps.users.models import User

from .models import Warehouse, WarehouseLocation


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
