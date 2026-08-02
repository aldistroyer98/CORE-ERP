from django.core.exceptions import ValidationError
from django.db import transaction

from apps.common.master_data import save_master_form, set_master_active

from .models import Warehouse, WarehouseLocation

WAREHOUSE_AUDIT_FIELDS = (
    "code",
    "name",
    "warehouse_kind",
    "description",
    "address",
    "responsible_user",
    "allows_commercial_reservations",
    "reservation_priority",
    "is_active",
)
LOCATION_AUDIT_FIELDS = (
    "warehouse",
    "code",
    "name",
    "aisle",
    "rack",
    "shelf",
    "bin",
    "description",
    "is_active",
)


def save_warehouse(*, form, actor, request=None):
    return save_master_form(
        form=form, actor=actor, audit_fields=WAREHOUSE_AUDIT_FIELDS, request=request
    )


@transaction.atomic
def set_warehouse_active(*, pk, active, actor, request=None):
    warehouse = Warehouse.objects.select_for_update().get(pk=pk)
    if (
        not active
        and WarehouseLocation.objects.select_for_update()
        .filter(warehouse=warehouse, is_active=True)
        .exists()
    ):
        raise ValidationError(
            "Desactiva primero las ubicaciones activas para conservar la integridad del almacén."
        )
    return set_master_active(
        model=Warehouse,
        pk=pk,
        active=active,
        actor=actor,
        audit_fields=("is_active",),
        request=request,
    )


def save_location(*, form, warehouse: Warehouse, actor, request=None):
    form.instance.warehouse = warehouse
    return save_master_form(
        form=form, actor=actor, audit_fields=LOCATION_AUDIT_FIELDS, request=request
    )


def set_location_active(*, pk, active, actor, request=None):
    return set_master_active(
        model=WarehouseLocation,
        pk=pk,
        active=active,
        actor=actor,
        audit_fields=("is_active",),
        request=request,
    )
