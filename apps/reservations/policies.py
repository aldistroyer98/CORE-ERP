from django.core.exceptions import PermissionDenied
from django.db.models import Q, QuerySet

from apps.users.constants import SYSTEM_ADMIN_ROLE

from .models import StockReservation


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


def visible_stock_reservations(user) -> QuerySet[StockReservation]:
    queryset = StockReservation.objects.all()
    if not user or not user.is_authenticated or not user.is_active:
        return queryset.none()
    if is_system_admin(user) or user.has_perm("reservations.view_all_stock_reservations"):
        return queryset
    visibility = Q(pk__in=[])
    if user.has_perm("reservations.view_own_stock_reservation"):
        visibility |= Q(commercial_request__sales_advisor=user)
    return queryset.filter(visibility).distinct()


def ensure_reservation_visible(*, actor, reservation: StockReservation) -> None:
    if not visible_stock_reservations(actor).filter(pk=reservation.pk).exists():
        raise PermissionDenied("No tienes acceso a esta reserva.")
