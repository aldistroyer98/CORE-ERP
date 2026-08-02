from django.core.exceptions import PermissionDenied
from django.db.models import Q, QuerySet

from apps.users.constants import SALES_OPERATOR_ROLE, SYSTEM_ADMIN_ROLE

from .models import CommercialRequest


def is_system_admin(user) -> bool:
    return bool(
        user.is_authenticated
        and (user.is_superuser or user.groups.filter(name=SYSTEM_ADMIN_ROLE).exists())
    )


def is_sales_operator(user) -> bool:
    return bool(user.is_authenticated and user.groups.filter(name=SALES_OPERATOR_ROLE).exists())


def visible_commercial_requests(user) -> QuerySet[CommercialRequest]:
    """Return the object-level visibility boundary for commercial requests."""
    queryset = CommercialRequest.objects.all()
    if not user.is_authenticated or not user.is_active:
        return queryset.none()
    if is_system_admin(user) or user.has_perm("orders.view_all_commercial_requests"):
        return queryset

    visibility = Q(pk__in=[])
    if user.has_perm("orders.view_own_commercial_request"):
        visibility |= Q(sales_advisor=user)
    if user.has_perm("orders.view_approved_commercial_requests"):
        visibility |= Q(status=CommercialRequest.Status.APPROVED)
    return queryset.filter(visibility).distinct()


def ensure_commercial_request_visible(*, actor, request: CommercialRequest) -> None:
    if not visible_commercial_requests(actor).filter(pk=request.pk).exists():
        raise PermissionDenied("No tienes acceso a esta solicitud comercial.")


def require_active_permission(actor, permission: str) -> None:
    if not actor or not actor.is_authenticated or not actor.is_active:
        raise PermissionDenied("El actor debe ser un usuario activo.")
    if not actor.has_perm(permission):
        raise PermissionDenied("No tienes permiso para realizar esta operación.")
