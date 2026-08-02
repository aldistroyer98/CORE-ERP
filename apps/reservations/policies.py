from django.core.exceptions import PermissionDenied
from django.db.models import Q, QuerySet

from apps.users.constants import (
    AUDITOR_ROLE,
    QUALITY_ROLE,
    SYSTEM_ADMIN_ROLE,
    WAREHOUSE_MANAGER_ROLE,
    WAREHOUSE_OPERATOR_ROLE,
)
from apps.warehouses.policies import visible_warehouses

from .models import StockReservation, StockReservationAllocation

WAREHOUSE_SCOPED_RESERVATION_ROLES = (
    WAREHOUSE_OPERATOR_ROLE,
    WAREHOUSE_MANAGER_ROLE,
    QUALITY_ROLE,
)


def is_system_admin(user) -> bool:
    return bool(
        user
        and user.is_authenticated
        and (user.is_superuser or user.groups.filter(name=SYSTEM_ADMIN_ROLE).exists())
    )


def require_active_permission(actor, permission: str) -> None:
    if not actor or not actor.is_authenticated or not actor.is_active:
        raise PermissionDenied("El actor debe ser un usuario activo.")
    if not actor.has_perm(permission):
        raise PermissionDenied("No tienes permiso para realizar esta operación.")


def _has_role(user, role: str) -> bool:
    return bool(
        user and user.is_authenticated and user.is_active and user.groups.filter(name=role).exists()
    )


def reservation_visibility_is_warehouse_scoped(user) -> bool:
    if is_system_admin(user) or _has_role(user, AUDITOR_ROLE):
        return False
    return bool(
        user
        and user.is_authenticated
        and user.is_active
        and user.groups.filter(name__in=WAREHOUSE_SCOPED_RESERVATION_ROLES).exists()
    )


def visible_stock_reservations(user) -> QuerySet[StockReservation]:
    queryset = StockReservation.objects.all()
    if not user or not user.is_authenticated or not user.is_active:
        return queryset.none()
    if is_system_admin(user) or _has_role(user, AUDITOR_ROLE):
        return queryset
    if reservation_visibility_is_warehouse_scoped(user):
        warehouse_ids = visible_warehouses(user).order_by().values("pk")
        return queryset.filter(lines__allocations__warehouse_id__in=warehouse_ids).distinct()
    if user.has_perm("reservations.view_all_stock_reservations"):
        return queryset
    visibility = Q(pk__in=[])
    if user.has_perm("reservations.view_own_stock_reservation"):
        visibility |= Q(commercial_request__sales_advisor=user)
    return queryset.filter(visibility).distinct()


def visible_stock_reservation_allocations(
    user,
) -> QuerySet[StockReservationAllocation]:
    queryset = StockReservationAllocation.objects.filter(
        reservation_line__reservation__in=visible_stock_reservations(user)
    )
    if reservation_visibility_is_warehouse_scoped(user):
        warehouse_ids = visible_warehouses(user).order_by().values("pk")
        queryset = queryset.filter(warehouse_id__in=warehouse_ids)
    return queryset.distinct()


def ensure_reservation_visible(*, actor, reservation: StockReservation) -> None:
    if not visible_stock_reservations(actor).filter(pk=reservation.pk).exists():
        raise PermissionDenied("No tienes acceso a esta reserva.")
