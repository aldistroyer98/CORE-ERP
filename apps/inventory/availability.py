from collections.abc import Iterable

from django.db import connection
from django.db.models import F, Q, QuerySet, Subquery
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from apps.catalog.models import Product
from apps.traceability.models import Batch, QualityStatus, SerialNumber
from apps.warehouses.models import Warehouse

from .models import StockBalance

INELIGIBLE_COMMERCIAL_WAREHOUSE_KINDS = {
    Warehouse.WarehouseKind.QUARANTINE,
    Warehouse.WarehouseKind.OBSERVED,
    Warehouse.WarehouseKind.EXPIRED,
    Warehouse.WarehouseKind.RETURNS,
    Warehouse.WarehouseKind.IN_TRANSIT,
}


def _apply_actor_warehouse_scope(queryset: QuerySet[StockBalance], actor) -> QuerySet[StockBalance]:
    """Apply warehouse visibility when the warehouse access policy is installed.

    CORE8 introduces the access model in ``apps.warehouses``. Keeping this import
    lazy avoids coupling historical inventory/reservation migrations to that
    model while still making the shared query enforce the policy at runtime.
    """

    if actor is None:
        return queryset
    try:
        from apps.warehouses.policies import visible_warehouses
    except ImportError:
        return queryset
    warehouses = visible_warehouses(actor).order_by().values("pk")
    return queryset.filter(warehouse_id__in=Subquery(warehouses))


def _commercially_eligible_queryset(
    *,
    product_ids: Iterable[int] | None = None,
    warehouse_ids: Iterable[int] | None = None,
    actor=None,
) -> QuerySet[StockBalance]:
    today = timezone.localdate()
    queryset = (
        StockBalance.objects.with_allocatable()
        .filter(
            product__is_active=True,
            quality_status=QualityStatus.RELEASED,
            warehouse__is_active=True,
            warehouse__allows_commercial_reservations=True,
        )
        .exclude(warehouse__warehouse_kind__in=INELIGIBLE_COMMERCIAL_WAREHOUSE_KINDS)
        .filter(
            Q(location__isnull=True)
            | Q(location__is_active=True, location__warehouse_id=F("warehouse_id")),
            Q(batch__isnull=True)
            | Q(
                batch__is_active=True,
                batch__product_id=F("product_id"),
            )
            & (Q(batch__expiry_date__isnull=True) | Q(batch__expiry_date__gte=today)),
            Q(serial_number__isnull=True)
            | Q(
                serial_number__is_active=True,
                serial_number__product_id=F("product_id"),
            ),
        )
        .filter(
            Q(
                product__tracking_mode=Product.TrackingMode.NONE,
                batch__isnull=True,
                serial_number__isnull=True,
            )
            | Q(
                product__tracking_mode=Product.TrackingMode.BATCH,
                batch__isnull=False,
                serial_number__isnull=True,
            )
            | Q(
                product__tracking_mode=Product.TrackingMode.SERIAL,
                batch__isnull=True,
                serial_number__isnull=False,
            )
        )
    )
    if product_ids is not None:
        queryset = queryset.filter(product_id__in=product_ids)
    if warehouse_ids is not None:
        queryset = queryset.filter(warehouse_id__in=warehouse_ids)
    return _apply_actor_warehouse_scope(queryset, actor).order_by("pk")


def _apply_commercial_locks(queryset: QuerySet[StockBalance]) -> QuerySet[StockBalance]:
    if not connection.in_atomic_block:
        raise TransactionManagementError(
            "El bloqueo de disponibilidad comercial requiere una transacción activa."
        )
    product_lock_ids = list(queryset.order_by().values_list("product_id", flat=True).distinct())
    list(Product.objects.select_for_update().filter(pk__in=sorted(product_lock_ids)).order_by("pk"))
    identity_rows = list(queryset.order_by().values_list("batch_id", "serial_number_id"))
    batch_ids = sorted({batch_id for batch_id, _ in identity_rows if batch_id})
    serial_ids = sorted({serial_id for _, serial_id in identity_rows if serial_id})
    list(Batch.objects.select_for_update().filter(pk__in=batch_ids).order_by("pk"))
    list(SerialNumber.objects.select_for_update().filter(pk__in=serial_ids).order_by("pk"))
    return queryset.select_for_update(of=("self",))


def commercially_eligible_balances(
    *,
    product_ids: Iterable[int] | None = None,
    warehouse_ids: Iterable[int] | None = None,
    actor=None,
    lock: bool = False,
) -> QuerySet[StockBalance]:
    """Return balances whose commercial and traceability dimensions remain eligible.

    This base policy deliberately does not require positive *unreserved*
    availability: an existing valid reservation may cover the complete physical
    balance. Allocation uses :func:`commercially_allocatable_balances` below.
    """

    queryset = _commercially_eligible_queryset(
        product_ids=product_ids,
        warehouse_ids=warehouse_ids,
        actor=actor,
    )
    return _apply_commercial_locks(queryset) if lock else queryset


def commercially_allocatable_balances(
    *,
    product_ids: Iterable[int] | None = None,
    warehouse_ids: Iterable[int] | None = None,
    actor=None,
    lock: bool = False,
) -> QuerySet[StockBalance]:
    """Return the authoritative projection of positive unreserved commercial stock."""

    queryset = _commercially_eligible_queryset(
        product_ids=product_ids,
        warehouse_ids=warehouse_ids,
        actor=actor,
    ).filter(_allocatable_quantity__gt=0)
    return _apply_commercial_locks(queryset) if lock else queryset
