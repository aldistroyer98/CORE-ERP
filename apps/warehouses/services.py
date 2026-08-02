from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from apps.common.master_data import save_master_form, set_master_active

from .models import Warehouse, WarehouseLocation, WarehouseUserAccess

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


class WarehouseAccessConcurrencyError(ValidationError):
    pass


def _require_access_administrator(actor) -> None:
    if not actor or not actor.pk or not actor.is_active:
        raise PermissionDenied("El actor debe ser un usuario activo.")
    if not actor.has_perm("warehouses.manage_warehouse_access"):
        raise PermissionDenied("No tienes permiso para gestionar accesos por almacén.")


def _validate_access_level(access_level: str) -> None:
    if access_level not in WarehouseUserAccess.AccessLevel.values:
        raise ValidationError({"access_level": "Selecciona un nivel de acceso válido."})


def _save_access(access: WarehouseUserAccess, *, update_fields=None) -> None:
    access._warehouse_access_service_write = True
    access.save(update_fields=update_fields)


def _record_access_event(event_type: str, *, actor, access, old_level, new_level) -> None:
    from apps.audit.services import record_fulfillment_event

    record_fulfillment_event(
        event_type=event_type,
        actor=actor,
        warehouse=access.warehouse,
        metadata={
            "access_id": access.pk,
            "target_user_id": access.user_id,
            "old_level": old_level,
            "new_level": new_level,
            "version": access.version,
        },
    )


def _validate_expected_version(access: WarehouseUserAccess, expected_version: int) -> None:
    if access.version != expected_version:
        raise WarehouseAccessConcurrencyError(
            "El acceso fue modificado por otro usuario. Actualiza la página e inténtalo nuevamente."
        )


def _locked_access(access_id: int) -> WarehouseUserAccess:
    snapshot = WarehouseUserAccess.objects.only("user_id", "warehouse_id").get(pk=access_id)
    user_model = get_user_model()
    user_model.objects.select_for_update().get(pk=snapshot.user_id)
    Warehouse.objects.select_for_update().get(pk=snapshot.warehouse_id)
    return (
        WarehouseUserAccess.objects.select_for_update(of=("self",))
        .select_related("user", "warehouse")
        .get(pk=access_id)
    )


@transaction.atomic
def create_warehouse_user_access(
    *,
    actor,
    user_id: int,
    warehouse_id: int,
    access_level: str,
) -> WarehouseUserAccess:
    _require_access_administrator(actor)
    _validate_access_level(access_level)
    user_model = get_user_model()
    user = user_model.objects.select_for_update().get(pk=user_id)
    warehouse = Warehouse.objects.select_for_update().get(pk=warehouse_id)
    if WarehouseUserAccess.objects.filter(user=user, warehouse=warehouse).exists():
        raise ValidationError("El usuario ya tiene un acceso registrado para este almacén.")
    access = WarehouseUserAccess(
        user=user,
        warehouse=warehouse,
        access_level=access_level,
        is_active=True,
        version=1,
        created_by=actor,
        updated_by=actor,
    )
    access.full_clean()
    _save_access(access)
    _record_access_event(
        "WAREHOUSE_ACCESS_GRANTED",
        actor=actor,
        access=access,
        old_level=None,
        new_level=access.access_level,
    )
    return access


@transaction.atomic
def update_warehouse_user_access(
    *,
    actor,
    access_id: int,
    access_level: str,
    expected_version: int,
) -> WarehouseUserAccess:
    _require_access_administrator(actor)
    _validate_access_level(access_level)
    access = _locked_access(access_id)
    _validate_expected_version(access, expected_version)
    if not access.is_active:
        raise ValidationError("Reactiva el acceso antes de cambiar su nivel.")
    if access.access_level == access_level:
        return access
    old_level = access.access_level
    access.access_level = access_level
    access.updated_by = actor
    access.version += 1
    access.full_clean()
    _save_access(
        access,
        update_fields=("access_level", "updated_by", "version", "updated_at"),
    )
    _record_access_event(
        "WAREHOUSE_ACCESS_CHANGED",
        actor=actor,
        access=access,
        old_level=old_level,
        new_level=access.access_level,
    )
    return access


@transaction.atomic
def set_warehouse_user_access_active(
    *,
    actor,
    access_id: int,
    active: bool,
    expected_version: int,
) -> WarehouseUserAccess:
    _require_access_administrator(actor)
    access = _locked_access(access_id)
    _validate_expected_version(access, expected_version)
    if access.is_active == active:
        return access
    access.is_active = active
    access.updated_by = actor
    access.version += 1
    access.full_clean()
    _save_access(
        access,
        update_fields=("is_active", "updated_by", "version", "updated_at"),
    )
    _record_access_event(
        "WAREHOUSE_ACCESS_GRANTED" if active else "WAREHOUSE_ACCESS_REVOKED",
        actor=actor,
        access=access,
        old_level=access.access_level,
        new_level=access.access_level,
    )
    return access


def _deactivate_accesses(*, accesses, actor) -> tuple[int, ...]:
    deactivated = []
    for access in accesses:
        access.is_active = False
        access.updated_by = actor
        access.version += 1
        access.full_clean()
        _save_access(
            access,
            update_fields=("is_active", "updated_by", "version", "updated_at"),
        )
        _record_access_event(
            "WAREHOUSE_ACCESS_REVOKED",
            actor=actor,
            access=access,
            old_level=access.access_level,
            new_level=access.access_level,
        )
        deactivated.append(access.pk)
    return tuple(deactivated)


def deactivate_warehouse_accesses(*, warehouse: Warehouse, actor) -> tuple[int, ...]:
    accesses = (
        WarehouseUserAccess.objects.select_for_update(of=("self",))
        .select_related("user", "warehouse")
        .filter(warehouse=warehouse, is_active=True)
        .order_by("user_id", "pk")
    )
    return _deactivate_accesses(accesses=accesses, actor=actor)


def deactivate_user_warehouse_accesses(*, user, actor) -> tuple[int, ...]:
    accesses = (
        WarehouseUserAccess.objects.select_for_update(of=("self",))
        .select_related("user", "warehouse")
        .filter(user=user, is_active=True)
        .order_by("warehouse_id", "pk")
    )
    return _deactivate_accesses(accesses=accesses, actor=actor)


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
    if not active:
        deactivate_warehouse_accesses(warehouse=warehouse, actor=actor)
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
