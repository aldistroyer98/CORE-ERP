from django.db.models import Q, QuerySet

from apps.users.constants import AUDITOR_ROLE, SALES_ADVISOR_ROLE, SYSTEM_ADMIN_ROLE
from apps.warehouses.policies import visible_warehouses

from .models import Shipment


def is_global_shipping_viewer(user) -> bool:
    return bool(
        user
        and user.is_authenticated
        and user.is_active
        and (
            user.is_superuser
            or user.groups.filter(name__in=(SYSTEM_ADMIN_ROLE, AUDITOR_ROLE)).exists()
        )
    )


def visible_shipments(user) -> QuerySet[Shipment]:
    queryset = Shipment.objects.select_related(
        "fulfillment_order__commercial_request", "origin_warehouse"
    )
    if not user or not user.is_authenticated or not user.is_active:
        return queryset.none()
    if is_global_shipping_viewer(user):
        return queryset
    if user.groups.filter(name=SALES_ADVISOR_ROLE).exists():
        return queryset.filter(fulfillment_order__commercial_request__sales_advisor=user)
    warehouse_ids = visible_warehouses(user).values_list("pk", flat=True)
    return queryset.filter(
        Q(origin_warehouse_id__in=warehouse_ids)
        | Q(fulfillment_order__commercial_request__sales_advisor=user)
    ).distinct()
