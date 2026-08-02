from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import QuerySet

from apps.users.constants import (
    AUDITOR_ROLE,
    SALES_ADVISOR_ROLE,
    SALES_OPERATOR_ROLE,
    SYSTEM_ADMIN_ROLE,
)

from .models import Warehouse, WarehouseUserAccess

ACCESS_LEVEL_RANK = {
    WarehouseUserAccess.AccessLevel.VIEW: 1,
    WarehouseUserAccess.AccessLevel.OPERATE: 2,
    WarehouseUserAccess.AccessLevel.MANAGE: 3,
}


def _is_active_authenticated(user) -> bool:
    return bool(
        user
        and getattr(user, "is_authenticated", False)
        and getattr(user, "is_active", False)
        and getattr(user, "pk", None)
    )


def _has_role(user, role: str) -> bool:
    return bool(_is_active_authenticated(user) and user.groups.filter(name=role).exists())


def _is_global_admin(user) -> bool:
    return bool(
        _is_active_authenticated(user) and (user.is_superuser or _has_role(user, SYSTEM_ADMIN_ROLE))
    )


def _has_global_view(user) -> bool:
    return bool(
        _is_global_admin(user)
        or _has_role(user, AUDITOR_ROLE)
        or _has_role(user, SALES_ADVISOR_ROLE)
        or _has_role(user, SALES_OPERATOR_ROLE)
    )


def _levels_at_least(minimum_level: str) -> tuple[str, ...]:
    try:
        minimum_rank = ACCESS_LEVEL_RANK[minimum_level]
    except KeyError as exc:
        raise ValueError(f"Nivel de acceso por almacén no reconocido: {minimum_level}") from exc
    return tuple(level for level, rank in ACCESS_LEVEL_RANK.items() if rank >= minimum_rank)


def visible_warehouses(
    user,
    *,
    minimum_level: str = WarehouseUserAccess.AccessLevel.VIEW,
    lock: bool = False,
) -> QuerySet[Warehouse]:
    """Return the warehouse scope without granting any functional permission."""
    queryset = Warehouse.objects.all()
    if not _is_active_authenticated(user):
        return queryset.none()
    levels = _levels_at_least(minimum_level)
    if _is_global_admin(user):
        return queryset.select_for_update() if lock else queryset
    if minimum_level == WarehouseUserAccess.AccessLevel.VIEW and _has_global_view(user):
        return queryset

    accesses = WarehouseUserAccess.objects.filter(
        user=user,
        user__is_active=True,
        warehouse__is_active=True,
        is_active=True,
        access_level__in=levels,
    ).order_by("warehouse_id", "pk")
    if lock:
        if not transaction.get_connection().in_atomic_block:
            raise RuntimeError("Los accesos solo pueden bloquearse dentro de una transacción.")
        accesses = accesses.select_for_update(of=("self",))
    warehouse_ids = list(accesses.values_list("warehouse_id", flat=True))
    return queryset.filter(pk__in=warehouse_ids)


def _user_has_access(user, warehouse, minimum_level: str, *, lock: bool = False) -> bool:
    if not _is_active_authenticated(user):
        return False
    levels = _levels_at_least(minimum_level)
    if _is_global_admin(user):
        return True
    if minimum_level == WarehouseUserAccess.AccessLevel.VIEW and _has_global_view(user):
        return True
    warehouse_id = getattr(warehouse, "pk", warehouse)
    accesses = WarehouseUserAccess.objects.filter(
        user=user,
        user__is_active=True,
        warehouse_id=warehouse_id,
        warehouse__is_active=True,
        is_active=True,
        access_level__in=levels,
    )
    if lock:
        if not transaction.get_connection().in_atomic_block:
            raise RuntimeError("Los accesos solo pueden bloquearse dentro de una transacción.")
        accesses = accesses.select_for_update(of=("self",))
    return accesses.exists()


def user_can_view_warehouse(user, warehouse) -> bool:
    return _user_has_access(user, warehouse, WarehouseUserAccess.AccessLevel.VIEW)


def user_can_operate_warehouse(user, warehouse) -> bool:
    return _user_has_access(user, warehouse, WarehouseUserAccess.AccessLevel.OPERATE)


def user_can_manage_warehouse(user, warehouse) -> bool:
    return _user_has_access(user, warehouse, WarehouseUserAccess.AccessLevel.MANAGE)


def require_warehouse_access(
    user,
    warehouse,
    minimum_level: str,
    *,
    lock: bool = False,
) -> None:
    if not _is_active_authenticated(user):
        raise PermissionDenied("El actor debe ser un usuario activo.")
    if not _user_has_access(user, warehouse, minimum_level, lock=lock):
        raise PermissionDenied("No tienes acceso suficiente a este almacén.")
