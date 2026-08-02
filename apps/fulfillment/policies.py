from django.core.exceptions import PermissionDenied
from django.db.models import Q, QuerySet

from apps.users.constants import AUDITOR_ROLE, SYSTEM_ADMIN_ROLE

from .models import FulfillmentOrder, Package, PickingList


def _has_role(user, role: str) -> bool:
    return bool(user.is_authenticated and user.groups.filter(name=role).exists())


def is_global_fulfillment_reader(user) -> bool:
    return bool(
        user.is_authenticated
        and user.is_active
        and (
            user.is_superuser or _has_role(user, SYSTEM_ADMIN_ROLE) or _has_role(user, AUDITOR_ROLE)
        )
    )


def require_active_permission(actor, permission: str) -> None:
    if not actor or not actor.is_authenticated or not actor.is_active:
        raise PermissionDenied("El actor debe ser un usuario activo.")
    if not actor.has_perm(permission):
        raise PermissionDenied("No tienes permiso para realizar esta operación.")


def _visible_warehouse_queryset(user, minimum_level: str = "VIEW"):
    from apps.warehouses.policies import visible_warehouses

    return visible_warehouses(user, minimum_level=minimum_level)


def require_warehouse_access(actor, warehouse, minimum_level: str, *, lock: bool = False):
    from apps.warehouses.policies import require_warehouse_access as require_access

    return require_access(actor, warehouse, minimum_level, lock=lock)


def visible_fulfillment_orders(user) -> QuerySet[FulfillmentOrder]:
    queryset = FulfillmentOrder.objects.all()
    if not user.is_authenticated or not user.is_active:
        return queryset.none()
    if is_global_fulfillment_reader(user):
        return queryset
    if not user.has_perm("fulfillment.view_fulfillment_orders"):
        return queryset.none()
    if user.has_perm("orders.view_all_commercial_requests"):
        return queryset

    visibility = Q(pk__in=[])
    if user.has_perm("orders.view_own_commercial_request"):
        visibility |= Q(commercial_request__sales_advisor=user)
    warehouses = _visible_warehouse_queryset(user, "VIEW")
    visibility |= Q(picking_lists__warehouse__in=warehouses)
    return queryset.filter(visibility).distinct()


def ensure_fulfillment_visible(*, actor, fulfillment_order: FulfillmentOrder) -> None:
    if not visible_fulfillment_orders(actor).filter(pk=fulfillment_order.pk).exists():
        raise PermissionDenied("No tienes acceso a esta orden de fulfillment.")


def visible_picking_lists(user, *, minimum_level: str = "VIEW") -> QuerySet[PickingList]:
    queryset = PickingList.objects.all()
    if not user.is_authenticated or not user.is_active:
        return queryset.none()
    if is_global_fulfillment_reader(user):
        return queryset
    if not user.has_perm("fulfillment.view_fulfillment_orders"):
        return queryset.none()
    warehouses = _visible_warehouse_queryset(user, minimum_level)
    return queryset.filter(warehouse__in=warehouses).distinct()


def ensure_picking_visible(*, actor, picking_list: PickingList) -> None:
    if not visible_picking_lists(actor).filter(pk=picking_list.pk).exists():
        raise PermissionDenied("No tienes acceso a esta lista de picking.")


def visible_packages(user, *, minimum_level: str = "VIEW") -> QuerySet[Package]:
    queryset = Package.objects.all()
    if not user.is_authenticated or not user.is_active:
        return queryset.none()
    if is_global_fulfillment_reader(user):
        return queryset
    if not user.has_perm("fulfillment.view_fulfillment_orders"):
        return queryset.none()
    warehouses = _visible_warehouse_queryset(user, minimum_level)
    return queryset.filter(origin_warehouse__in=warehouses).distinct()
