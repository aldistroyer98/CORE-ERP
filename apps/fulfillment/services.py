from dataclasses import dataclass
from decimal import Decimal
from functools import wraps
from typing import Any

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Max, Sum
from django.utils import timezone

from apps.catalog.models import Product
from apps.inventory.models import StockBalance
from apps.orders.models import CommercialRequest
from apps.reservations.models import StockReservation, StockReservationAllocation
from apps.reservations.services import release_stock_reservation
from apps.traceability.models import Batch, QualityStatus, SerialNumber
from apps.users.models import User

from .models import FulfillmentOrder, Package, PackageItem, PickingLine, PickingList
from .policies import (
    ensure_fulfillment_visible,
    ensure_picking_visible,
    require_active_permission,
    require_warehouse_access,
)


class FulfillmentConcurrencyError(ValidationError):
    """Raised when an optimistic version no longer matches a locked record."""


class FulfillmentTransitionError(ValidationError):
    """Raised when a fulfillment transition is not valid from the current state."""


@dataclass(frozen=True)
class FulfillmentOperationResult:
    fulfillment_order: FulfillmentOrder
    already_applied: bool = False


@dataclass(frozen=True)
class PickingOperationResult:
    picking_list: PickingList
    already_applied: bool = False


@dataclass(frozen=True)
class PickingWaveResult:
    fulfillment_order: FulfillmentOrder
    picking_lists: tuple[PickingList, ...]
    created_line_count: int
    already_applied: bool = False


@dataclass(frozen=True)
class PackageOperationResult:
    package: Package
    already_applied: bool = False


def _record_event(
    event_type: str,
    *,
    actor,
    fulfillment_order=None,
    picking_list=None,
    warehouse=None,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Call the shared immutable fulfillment audit service."""

    from apps.audit.models import FulfillmentAuditEvent
    from apps.audit.services import record_fulfillment_event

    event_value = getattr(FulfillmentAuditEvent.EventType, event_type, event_type)
    record_fulfillment_event(
        event_type=event_value,
        actor=actor,
        fulfillment_order=fulfillment_order,
        picking_list=picking_list,
        warehouse=warehouse,
        metadata=metadata or {},
    )


def _audit_rejections(rejection_event_type: str | None = None):
    """Persist required rejection events after the business transaction rolls back."""

    def decorator(service):
        @wraps(service)
        def wrapped(*args, **kwargs):
            try:
                return service(*args, **kwargs)
            except (PermissionDenied, ValidationError, IntegrityError) as exc:
                metadata = {
                    "operation": service.__name__,
                    "error": str(exc),
                }
                for key in (
                    "commercial_request_id",
                    "fulfillment_order_id",
                    "picking_list_id",
                    "picking_line_id",
                    "package_id",
                    "package_item_id",
                ):
                    if kwargs.get(key) is not None:
                        metadata[key] = kwargs[key]
                actor = kwargs.get("actor")
                if rejection_event_type:
                    _record_event(
                        rejection_event_type,
                        actor=actor,
                        metadata=metadata,
                    )
                if isinstance(exc, FulfillmentConcurrencyError):
                    _record_event(
                        "STALE_VERSION_REJECTED",
                        actor=actor,
                        metadata=metadata,
                    )
                raise

        return wrapped

    return decorator


def _active_allocation_statuses() -> tuple[str, ...]:
    values = []
    for name in ("ACTIVE", "PARTIALLY_CONSUMED"):
        value = getattr(StockReservationAllocation.Status, name, None)
        if value:
            values.append(value)
    return tuple(values)


def allocation_active_quantity(allocation: StockReservationAllocation) -> Decimal:
    value = getattr(allocation, "active_quantity", None)
    if callable(value):
        value = value()
    if value is not None:
        return max(Decimal(value), Decimal("0"))
    if allocation.status not in _active_allocation_statuses():
        return Decimal("0")
    return Decimal(allocation.quantity)


def _reservation_shortage(reservation: StockReservation) -> Decimal:
    total = Decimal("0")
    for line in reservation.lines.prefetch_related("allocations").all():
        value = getattr(line, "shortage_quantity", Decimal("0"))
        if callable(value):
            value = value()
        total += Decimal(value)
    return total


def _save_from_service(instance, *, update_fields=None, validate: bool = True) -> None:
    instance._fulfillment_service_write = True
    if validate:
        instance.full_clean()
    kwargs = {"update_fields": update_fields} if update_fields else {}
    instance.save(**kwargs)


def _delete_from_service(instance) -> None:
    instance._fulfillment_service_write = True
    instance.delete()


def _validate_version(instance, expected_version: int) -> None:
    if instance.version != expected_version:
        raise FulfillmentConcurrencyError(
            f"El registro cambió: versión actual {instance.version}, esperada {expected_version}."
        )


def _locked_fulfillment(fulfillment_order_id: int) -> FulfillmentOrder:
    return FulfillmentOrder.objects.select_for_update().get(pk=fulfillment_order_id)


def _lock_picking_context(picking_list_id: int) -> tuple[FulfillmentOrder, PickingList]:
    context = PickingList.objects.filter(pk=picking_list_id).values("fulfillment_order_id").first()
    if not context:
        raise PickingList.DoesNotExist
    fulfillment = _locked_fulfillment(context["fulfillment_order_id"])
    picking_list = PickingList.objects.select_for_update().get(pk=picking_list_id)
    return fulfillment, picking_list


def _lock_line_context(picking_line_id: int) -> tuple[FulfillmentOrder, PickingList, PickingLine]:
    context = (
        PickingLine.objects.filter(pk=picking_line_id)
        .values("picking_list_id", "picking_list__fulfillment_order_id")
        .first()
    )
    if not context:
        raise PickingLine.DoesNotExist
    fulfillment = _locked_fulfillment(context["picking_list__fulfillment_order_id"])
    picking_list = PickingList.objects.select_for_update().get(pk=context["picking_list_id"])
    line = PickingLine.objects.select_for_update().get(pk=picking_line_id)
    return fulfillment, picking_list, line


def _eligible_balance_ids_for_allocations(allocations, actor) -> set[int]:
    from apps.inventory.availability import commercially_eligible_balances

    balance_ids = {item.stock_balance_id for item in allocations}
    product_ids = {item.product_id for item in allocations}
    warehouse_ids = {item.warehouse_id for item in allocations}
    return set(
        commercially_eligible_balances(
            product_ids=product_ids,
            warehouse_ids=warehouse_ids,
            actor=actor,
            lock=True,
        )
        .filter(pk__in=balance_ids)
        .values_list("pk", flat=True)
    )


def _validate_allocation_for_release(
    allocation: StockReservationAllocation, actor, eligible_balance_ids: set[int]
) -> None:
    if allocation_active_quantity(allocation) <= 0:
        raise ValidationError("La asignación ya no tiene cantidad activa.")
    require_warehouse_access(actor, allocation.warehouse, "MANAGE", lock=True)
    if allocation.stock_balance_id not in eligible_balance_ids:
        raise ValidationError(
            "La asignación dejó de cumplir la política comercial compartida de elegibilidad."
        )


def _new_picking_line(
    picking_list: PickingList, allocation: StockReservationAllocation
) -> PickingLine:
    line = allocation.reservation_line
    picking_line = PickingLine(
        picking_list=picking_list,
        reservation_allocation=allocation,
        commercial_request_line=line.commercial_request_line,
        product=allocation.product,
        warehouse=allocation.warehouse,
        location=allocation.location,
        batch=allocation.batch,
        serial_number=allocation.serial_number,
        quality_status=allocation.quality_status,
        reserved_quantity_snapshot=allocation_active_quantity(allocation),
    )
    _save_from_service(picking_line)
    return picking_line


@_audit_rejections("FULFILLMENT_RELEASE_REJECTED")
@transaction.atomic
def release_request_to_warehouse(
    *,
    commercial_request_id: int,
    actor,
    expected_request_version: int,
    allow_partial_reservation: bool = False,
    partial_reason: str | None = None,
) -> FulfillmentOperationResult:
    require_active_permission(actor, "fulfillment.release_to_warehouse")
    request = CommercialRequest.objects.select_for_update().get(pk=commercial_request_id)
    if request.status != CommercialRequest.Status.APPROVED:
        raise FulfillmentTransitionError("La solicitud comercial debe estar aprobada.")

    existing = (
        FulfillmentOrder.objects.select_for_update()
        .filter(commercial_request=request)
        .exclude(status__in=FulfillmentOrder.TERMINAL_STATUSES)
        .first()
    )
    if existing:
        return FulfillmentOperationResult(existing, already_applied=True)
    if request.version != expected_request_version:
        raise FulfillmentConcurrencyError(
            f"La solicitud cambió: versión actual {request.version}, "
            f"esperada {expected_request_version}."
        )

    reservation = (
        StockReservation.objects.select_for_update()
        .filter(commercial_request=request, status__in=StockReservation.ACTIVE_STATUSES)
        .order_by("pk")
        .first()
    )
    if not reservation:
        raise FulfillmentTransitionError("La solicitud no tiene una reserva activa.")
    if reservation.expires_at and reservation.expires_at <= timezone.now():
        raise FulfillmentTransitionError(
            "La reserva está vencida y debe procesarse antes de liberar."
        )

    shortage = _reservation_shortage(reservation)
    partial_reason = (partial_reason or "").strip()
    if shortage > 0:
        if not allow_partial_reservation:
            raise FulfillmentTransitionError("La reserva parcial requiere autorización explícita.")
        require_active_permission(actor, "fulfillment.allow_partial_fulfillment")
        if not partial_reason:
            raise ValidationError("Debes registrar el motivo del fulfillment parcial.")

    allocations = list(
        StockReservationAllocation.objects.select_for_update(of=("self",))
        .filter(
            reservation_line__reservation=reservation,
            status__in=_active_allocation_statuses(),
        )
        .order_by("warehouse_id", "pk")
    )
    allocations = [item for item in allocations if allocation_active_quantity(item) > 0]
    if not allocations:
        raise FulfillmentTransitionError("La reserva no tiene asignaciones activas para picking.")
    eligible_balance_ids = _eligible_balance_ids_for_allocations(allocations, actor)
    for allocation in allocations:
        _validate_allocation_for_release(allocation, actor, eligible_balance_ids)

    fulfillment = FulfillmentOrder(
        commercial_request=request,
        reservation=reservation,
        status=FulfillmentOrder.Status.RELEASED_TO_WAREHOUSE,
        priority_snapshot=request.priority,
        requested_delivery_date_snapshot=request.requested_delivery_date,
        allow_partial_fulfillment=shortage > 0,
        partial_fulfillment_reason=partial_reason if shortage > 0 else "",
        released_at=timezone.now(),
        released_by=actor,
        created_by=actor,
        updated_by=actor,
    )
    try:
        # Keep the unique-race savepoint local.  Without the nested atomic block,
        # PostgreSQL leaves the outer transaction unusable after IntegrityError
        # and the idempotency lookup below cannot run.
        with transaction.atomic():
            _save_from_service(fulfillment)
    except IntegrityError as exc:
        existing = (
            FulfillmentOrder.objects.filter(commercial_request=request)
            .exclude(status__in=FulfillmentOrder.TERMINAL_STATUSES)
            .first()
        )
        if existing:
            return FulfillmentOperationResult(existing, already_applied=True)
        raise exc

    by_warehouse: dict[int, list[StockReservationAllocation]] = {}
    for allocation in allocations:
        by_warehouse.setdefault(allocation.warehouse_id, []).append(allocation)
    for warehouse_id in sorted(by_warehouse):
        warehouse_allocations = by_warehouse[warehouse_id]
        picking_list = PickingList(
            fulfillment_order=fulfillment,
            warehouse=warehouse_allocations[0].warehouse,
            wave_number=1,
            created_by=actor,
            updated_by=actor,
        )
        _save_from_service(picking_list)
        for allocation in warehouse_allocations:
            _new_picking_line(picking_list, allocation)
        _record_event(
            "PICKING_WAVE_CREATED",
            actor=actor,
            fulfillment_order=fulfillment,
            picking_list=picking_list,
            warehouse=picking_list.warehouse,
            metadata={"wave_number": 1, "line_count": len(warehouse_allocations)},
        )

    _record_event(
        "FULFILLMENT_RELEASED",
        actor=actor,
        fulfillment_order=fulfillment,
        metadata={
            "commercial_request_id": request.pk,
            "reservation_id": reservation.pk,
            "partial": shortage > 0,
            "picking_list_count": len(by_warehouse),
        },
    )
    return FulfillmentOperationResult(fulfillment)


@transaction.atomic
def create_picking_wave_for_unassigned_allocations(
    *, fulfillment_order: FulfillmentOrder | int, actor
) -> PickingWaveResult:
    require_active_permission(actor, "fulfillment.assign_picking")
    fulfillment_id = (
        fulfillment_order.pk
        if isinstance(fulfillment_order, FulfillmentOrder)
        else fulfillment_order
    )
    fulfillment = _locked_fulfillment(fulfillment_id)
    ensure_fulfillment_visible(actor=actor, fulfillment_order=fulfillment)
    if fulfillment.is_terminal:
        raise FulfillmentTransitionError("El fulfillment terminal no admite nuevas olas.")

    linked_ids = PickingLine.objects.filter(
        picking_list__fulfillment_order=fulfillment
    ).values_list("reservation_allocation_id", flat=True)
    allocations = list(
        StockReservationAllocation.objects.select_for_update(of=("self",))
        .filter(
            reservation_line__reservation=fulfillment.reservation,
            status__in=_active_allocation_statuses(),
        )
        .exclude(pk__in=linked_ids)
        .order_by("warehouse_id", "pk")
    )
    allocations = [item for item in allocations if allocation_active_quantity(item) > 0]
    if not allocations:
        return PickingWaveResult(fulfillment, (), 0, already_applied=True)

    eligible_balance_ids = _eligible_balance_ids_for_allocations(allocations, actor)
    by_warehouse: dict[int, list[StockReservationAllocation]] = {}
    for allocation in allocations:
        _validate_allocation_for_release(allocation, actor, eligible_balance_ids)
        by_warehouse.setdefault(allocation.warehouse_id, []).append(allocation)

    created: list[PickingList] = []
    for warehouse_id in sorted(by_warehouse):
        warehouse_allocations = by_warehouse[warehouse_id]
        last_wave = (
            PickingList.objects.filter(
                fulfillment_order=fulfillment,
                warehouse_id=warehouse_id,
            ).aggregate(maximum=Max("wave_number"))["maximum"]
            or 0
        )
        picking_list = PickingList(
            fulfillment_order=fulfillment,
            warehouse=warehouse_allocations[0].warehouse,
            wave_number=last_wave + 1,
            created_by=actor,
            updated_by=actor,
        )
        _save_from_service(picking_list)
        for allocation in warehouse_allocations:
            _new_picking_line(picking_list, allocation)
        created.append(picking_list)
        _record_event(
            "PICKING_WAVE_CREATED",
            actor=actor,
            fulfillment_order=fulfillment,
            picking_list=picking_list,
            warehouse=picking_list.warehouse,
            metadata={
                "wave_number": picking_list.wave_number,
                "line_count": len(warehouse_allocations),
            },
        )
    return PickingWaveResult(fulfillment, tuple(created), len(allocations))


def _set_fulfillment_status(fulfillment: FulfillmentOrder, status: str, actor) -> None:
    if fulfillment.status == status:
        return
    if fulfillment.is_terminal:
        raise FulfillmentTransitionError("El fulfillment terminal es inmutable.")
    fulfillment.status = status
    fulfillment.version += 1
    fulfillment.updated_by = actor
    _save_from_service(fulfillment)


def _recalculate_picking_status(fulfillment: FulfillmentOrder, actor) -> None:
    statuses = set(
        PickingList.objects.filter(fulfillment_order=fulfillment).values_list("status", flat=True)
    )
    if PickingList.Status.DISCREPANCY in statuses:
        target = FulfillmentOrder.Status.PICKING_DISCREPANCY
    elif statuses and statuses <= {PickingList.Status.VERIFIED}:
        target = FulfillmentOrder.Status.VERIFIED
    elif statuses and statuses <= {PickingList.Status.PICKED, PickingList.Status.VERIFIED}:
        target = FulfillmentOrder.Status.PICKED
    else:
        target = FulfillmentOrder.Status.IN_PICKING
    _set_fulfillment_status(fulfillment, target, actor)


def _require_assigned_picker(picking_list: PickingList, actor) -> None:
    if picking_list.assigned_to_id != actor.pk:
        raise PermissionDenied("La lista de picking corresponde al operador asignado.")


@_audit_rejections()
@transaction.atomic
def assign_picking_list(
    *,
    picking_list_id: int,
    assigned_to: User | int,
    actor,
    expected_version: int,
) -> PickingOperationResult:
    require_active_permission(actor, "fulfillment.assign_picking")
    fulfillment, picking_list = _lock_picking_context(picking_list_id)
    ensure_picking_visible(actor=actor, picking_list=picking_list)
    require_warehouse_access(actor, picking_list.warehouse, "MANAGE", lock=True)
    assignee = assigned_to if isinstance(assigned_to, User) else User.objects.get(pk=assigned_to)
    if picking_list.assigned_to_id == assignee.pk and picking_list.status in {
        PickingList.Status.ASSIGNED,
        PickingList.Status.IN_PROGRESS,
        PickingList.Status.DISCREPANCY,
        PickingList.Status.PICKED,
        PickingList.Status.VERIFIED,
    }:
        return PickingOperationResult(picking_list, already_applied=True)
    _validate_version(picking_list, expected_version)
    if picking_list.status not in {PickingList.Status.UNASSIGNED, PickingList.Status.ASSIGNED}:
        raise FulfillmentTransitionError("El estado actual no admite asignación.")
    require_active_permission(assignee, "fulfillment.perform_picking")
    require_warehouse_access(assignee, picking_list.warehouse, "OPERATE", lock=True)
    picking_list.assigned_to = assignee
    picking_list.status = PickingList.Status.ASSIGNED
    picking_list.version += 1
    picking_list.updated_by = actor
    _save_from_service(picking_list)
    _record_event(
        "PICKING_ASSIGNED",
        actor=actor,
        fulfillment_order=fulfillment,
        picking_list=picking_list,
        warehouse=picking_list.warehouse,
        metadata={"assigned_to_id": assignee.pk},
    )
    return PickingOperationResult(picking_list)


@_audit_rejections()
@transaction.atomic
def start_picking(*, picking_list_id: int, actor, expected_version: int) -> PickingOperationResult:
    require_active_permission(actor, "fulfillment.perform_picking")
    fulfillment, picking_list = _lock_picking_context(picking_list_id)
    ensure_picking_visible(actor=actor, picking_list=picking_list)
    require_warehouse_access(actor, picking_list.warehouse, "OPERATE", lock=True)
    if (
        picking_list.status == PickingList.Status.IN_PROGRESS
        and picking_list.assigned_to_id == actor.pk
    ):
        return PickingOperationResult(picking_list, already_applied=True)
    _validate_version(picking_list, expected_version)
    if picking_list.status not in {PickingList.Status.UNASSIGNED, PickingList.Status.ASSIGNED}:
        raise FulfillmentTransitionError("La lista no puede iniciarse desde su estado actual.")
    if picking_list.assigned_to_id and picking_list.assigned_to_id != actor.pk:
        raise PermissionDenied("La lista está asignada a otro operador.")
    now = timezone.now()
    picking_list.assigned_to = actor
    picking_list.started_at = now
    picking_list.started_by = actor
    picking_list.status = PickingList.Status.IN_PROGRESS
    picking_list.version += 1
    picking_list.updated_by = actor
    _save_from_service(picking_list)
    _set_fulfillment_status(fulfillment, FulfillmentOrder.Status.IN_PICKING, actor)
    _record_event(
        "PICKING_STARTED",
        actor=actor,
        fulfillment_order=fulfillment,
        picking_list=picking_list,
        warehouse=picking_list.warehouse,
    )
    return PickingOperationResult(picking_list)


@_audit_rejections()
@transaction.atomic
def record_picked_quantity(
    *,
    picking_line_id: int,
    quantity: Decimal,
    actor,
    expected_version: int,
) -> PickingOperationResult:
    require_active_permission(actor, "fulfillment.perform_picking")
    fulfillment, picking_list, line = _lock_line_context(picking_line_id)
    ensure_picking_visible(actor=actor, picking_list=picking_list)
    require_warehouse_access(actor, picking_list.warehouse, "OPERATE", lock=True)
    _require_assigned_picker(picking_list, actor)
    _validate_version(picking_list, expected_version)
    if picking_list.status != PickingList.Status.IN_PROGRESS:
        raise FulfillmentTransitionError("Solo se registra picking en una lista en curso.")
    quantity = Decimal(quantity)
    active_quantity = allocation_active_quantity(line.reservation_allocation)
    if quantity < 0 or quantity > active_quantity:
        raise ValidationError("La cantidad recogida debe estar entre cero y la reserva activa.")
    if line.serial_number_id and quantity not in {Decimal("0"), Decimal("1")}:
        raise ValidationError("Una serie solo admite cantidades cero o uno.")
    if line.picked_quantity == quantity and line.picked_by_id == actor.pk:
        return PickingOperationResult(picking_list, already_applied=True)
    line.picked_quantity = quantity
    line.picked_at = timezone.now()
    line.picked_by = actor
    line.verified_quantity = Decimal("0")
    line.verified_at = None
    line.verified_by = None
    _save_from_service(line)
    picking_list.version += 1
    picking_list.updated_by = actor
    _save_from_service(picking_list)
    _record_event(
        "ITEM_PICKED",
        actor=actor,
        fulfillment_order=fulfillment,
        picking_list=picking_list,
        warehouse=picking_list.warehouse,
        metadata={"picking_line_id": line.pk, "quantity": str(quantity)},
    )
    return PickingOperationResult(picking_list)


@_audit_rejections()
@transaction.atomic
def report_picking_discrepancy(
    *,
    picking_line_id: int,
    discrepancy_type: str,
    reason: str,
    actor,
    expected_version: int,
) -> PickingOperationResult:
    require_active_permission(actor, "fulfillment.perform_picking")
    fulfillment, picking_list, line = _lock_line_context(picking_line_id)
    ensure_picking_visible(actor=actor, picking_list=picking_list)
    require_warehouse_access(actor, picking_list.warehouse, "OPERATE", lock=True)
    _require_assigned_picker(picking_list, actor)
    if (
        picking_list.status == PickingList.Status.DISCREPANCY
        and line.discrepancy_type == discrepancy_type
        and line.discrepancy_reason == reason.strip()
    ):
        return PickingOperationResult(picking_list, already_applied=True)
    _validate_version(picking_list, expected_version)
    if picking_list.status != PickingList.Status.IN_PROGRESS:
        raise FulfillmentTransitionError("Solo una lista en curso admite discrepancias.")
    if discrepancy_type not in PickingLine.DiscrepancyType.values:
        raise ValidationError("El tipo de discrepancia no es válido.")
    if not reason.strip():
        raise ValidationError("La discrepancia requiere un motivo.")
    line.discrepancy_type = discrepancy_type
    line.discrepancy_reason = reason.strip()
    _save_from_service(line)
    picking_list.status = PickingList.Status.DISCREPANCY
    picking_list.version += 1
    picking_list.updated_by = actor
    _save_from_service(picking_list)
    _set_fulfillment_status(fulfillment, FulfillmentOrder.Status.PICKING_DISCREPANCY, actor)
    _record_event(
        "PICKING_DISCREPANCY_REPORTED",
        actor=actor,
        fulfillment_order=fulfillment,
        picking_list=picking_list,
        warehouse=picking_list.warehouse,
        metadata={"picking_line_id": line.pk, "discrepancy_type": discrepancy_type},
    )
    return PickingOperationResult(picking_list)


@_audit_rejections()
@transaction.atomic
def complete_picking(
    *, picking_list_id: int, actor, expected_version: int
) -> PickingOperationResult:
    require_active_permission(actor, "fulfillment.perform_picking")
    fulfillment, picking_list = _lock_picking_context(picking_list_id)
    ensure_picking_visible(actor=actor, picking_list=picking_list)
    require_warehouse_access(actor, picking_list.warehouse, "OPERATE", lock=True)
    _require_assigned_picker(picking_list, actor)
    if picking_list.status in {PickingList.Status.PICKED, PickingList.Status.VERIFIED}:
        return PickingOperationResult(picking_list, already_applied=True)
    _validate_version(picking_list, expected_version)
    if picking_list.status != PickingList.Status.IN_PROGRESS:
        raise FulfillmentTransitionError("La lista no puede completarse desde su estado actual.")
    lines = list(
        PickingLine.objects.select_for_update(of=("self",))
        .filter(picking_list=picking_list)
        .select_related("reservation_allocation")
        .order_by("pk")
    )
    if not lines:
        raise FulfillmentTransitionError("La lista de picking no contiene líneas.")
    for line in lines:
        if line.discrepancy_type:
            raise FulfillmentTransitionError("Existen discrepancias pendientes de resolver.")
        if line.picked_quantity != line.reserved_quantity_snapshot:
            raise FulfillmentTransitionError(
                "Cada línea debe recogerse completamente o registrar una discrepancia."
            )
        if line.picked_quantity > allocation_active_quantity(line.reservation_allocation):
            raise FulfillmentTransitionError("La reserva activa cambió durante el picking.")
    now = timezone.now()
    picking_list.status = PickingList.Status.PICKED
    picking_list.completed_at = now
    picking_list.completed_by = actor
    picking_list.version += 1
    picking_list.updated_by = actor
    _save_from_service(picking_list)
    _recalculate_picking_status(fulfillment, actor)
    _record_event(
        "PICKING_COMPLETED",
        actor=actor,
        fulfillment_order=fulfillment,
        picking_list=picking_list,
        warehouse=picking_list.warehouse,
    )
    return PickingOperationResult(picking_list)


@_audit_rejections()
@transaction.atomic
def reopen_picking_after_discrepancy(
    *, picking_list_id: int, actor, expected_version: int, reason: str
) -> PickingOperationResult:
    require_active_permission(actor, "fulfillment.resolve_picking_discrepancy")
    fulfillment, picking_list = _lock_picking_context(picking_list_id)
    ensure_picking_visible(actor=actor, picking_list=picking_list)
    require_warehouse_access(actor, picking_list.warehouse, "MANAGE", lock=True)
    _validate_version(picking_list, expected_version)
    if picking_list.status != PickingList.Status.DISCREPANCY:
        raise FulfillmentTransitionError("La lista no tiene una discrepancia abierta.")
    if not reason.strip():
        raise ValidationError("Debes registrar el motivo de reapertura.")
    lines = list(PickingLine.objects.select_for_update().filter(picking_list=picking_list))
    for line in lines:
        if line.discrepancy_type:
            line.discrepancy_type = ""
            line.discrepancy_reason = ""
            _save_from_service(line)
    picking_list.status = PickingList.Status.IN_PROGRESS
    picking_list.version += 1
    picking_list.updated_by = actor
    _save_from_service(picking_list)
    _set_fulfillment_status(fulfillment, FulfillmentOrder.Status.IN_PICKING, actor)
    _record_event(
        "PICKING_STARTED",
        actor=actor,
        fulfillment_order=fulfillment,
        picking_list=picking_list,
        warehouse=picking_list.warehouse,
        metadata={"reopened": True, "reason": reason.strip()},
    )
    return PickingOperationResult(picking_list)


@_audit_rejections()
@transaction.atomic
def verify_picking(
    *,
    picking_list_id: int,
    actor,
    expected_version: int,
    verification_notes: str = "",
    require_separate_verifier: bool | None = None,
) -> PickingOperationResult:
    require_active_permission(actor, "fulfillment.verify_picking")
    fulfillment, picking_list = _lock_picking_context(picking_list_id)
    ensure_picking_visible(actor=actor, picking_list=picking_list)
    require_warehouse_access(actor, picking_list.warehouse, "MANAGE", lock=True)
    if picking_list.status == PickingList.Status.VERIFIED:
        return PickingOperationResult(picking_list, already_applied=True)
    _validate_version(picking_list, expected_version)
    if picking_list.status != PickingList.Status.PICKED:
        raise FulfillmentTransitionError("Solo una lista recogida puede verificarse.")
    if require_separate_verifier is None:
        require_separate_verifier = getattr(settings, "PICKING_REQUIRES_SEPARATE_VERIFIER", True)
    lines = list(
        PickingLine.objects.select_for_update(of=("self",))
        .filter(picking_list=picking_list)
        .select_related(
            "reservation_allocation__stock_balance",
            "batch",
            "serial_number",
        )
        .order_by("pk")
    )
    list(
        Product.objects.select_for_update()
        .filter(pk__in={line.product_id for line in lines})
        .order_by("pk")
    )
    batches = {
        batch.pk: batch
        for batch in Batch.objects.select_for_update()
        .filter(pk__in={line.batch_id for line in lines if line.batch_id})
        .order_by("pk")
    }
    serials = {
        serial.pk: serial
        for serial in SerialNumber.objects.select_for_update()
        .filter(pk__in={line.serial_number_id for line in lines if line.serial_number_id})
        .order_by("pk")
    }
    balances = {
        balance.pk: balance
        for balance in StockBalance.objects.select_for_update()
        .filter(pk__in={line.reservation_allocation.stock_balance_id for line in lines})
        .order_by("pk")
    }
    if require_separate_verifier and any(line.picked_by_id == actor.pk for line in lines):
        raise PermissionDenied(
            "El verificador debe ser distinto del operador que realizó el picking."
        )
    now = timezone.now()
    for line in lines:
        balance = balances[line.reservation_allocation.stock_balance_id]
        if line.picked_quantity <= 0:
            raise FulfillmentTransitionError(
                "No se puede verificar una línea sin cantidad recogida."
            )
        if line.picked_quantity > allocation_active_quantity(line.reservation_allocation):
            raise FulfillmentTransitionError("La cantidad recogida supera la reserva activa.")
        if (
            line.quality_status != QualityStatus.RELEASED
            or balance.quality_status != QualityStatus.RELEASED
        ):
            raise FulfillmentTransitionError("La calidad dejó de estar liberada.")
        batch = batches.get(line.batch_id)
        if batch and (not batch.is_active or batch.is_expired):
            raise FulfillmentTransitionError("No se puede verificar un lote vencido o inactivo.")
        serial = serials.get(line.serial_number_id)
        if serial and not serial.is_active:
            raise FulfillmentTransitionError("No se puede verificar una serie inactiva.")
        line.verified_quantity = line.picked_quantity
        line.verified_at = now
        line.verified_by = actor
        _save_from_service(line)
    picking_list.status = PickingList.Status.VERIFIED
    picking_list.verified_at = now
    picking_list.verified_by = actor
    picking_list.verification_notes = verification_notes.strip()
    picking_list.version += 1
    picking_list.updated_by = actor
    _save_from_service(picking_list)
    _recalculate_picking_status(fulfillment, actor)
    _record_event(
        "PICKING_VERIFIED",
        actor=actor,
        fulfillment_order=fulfillment,
        picking_list=picking_list,
        warehouse=picking_list.warehouse,
        metadata={"line_count": len(lines)},
    )
    return PickingOperationResult(picking_list)


def _lock_package_context(package_id: int) -> tuple[FulfillmentOrder, Package]:
    context = Package.objects.filter(pk=package_id).values("fulfillment_order_id").first()
    if not context:
        raise Package.DoesNotExist
    fulfillment = _locked_fulfillment(context["fulfillment_order_id"])
    package = Package.objects.select_for_update().get(pk=package_id)
    return fulfillment, package


def _ensure_fulfillment_mutable(fulfillment: FulfillmentOrder) -> None:
    if fulfillment.is_terminal:
        raise FulfillmentTransitionError("El fulfillment terminal es inmutable.")


@_audit_rejections()
@transaction.atomic
def create_package(
    *,
    fulfillment_order_id: int,
    origin_warehouse_id: int,
    package_type: str,
    actor,
    expected_version: int,
    weight_kg: Decimal | None = None,
    length_cm: Decimal | None = None,
    width_cm: Decimal | None = None,
    height_cm: Decimal | None = None,
    seal_number: str = "",
    notes: str = "",
) -> PackageOperationResult:
    require_active_permission(actor, "fulfillment.manage_packages")
    fulfillment = _locked_fulfillment(fulfillment_order_id)
    ensure_fulfillment_visible(actor=actor, fulfillment_order=fulfillment)
    _validate_version(fulfillment, expected_version)
    if fulfillment.status not in {
        FulfillmentOrder.Status.VERIFIED,
        FulfillmentOrder.Status.PACKING,
        FulfillmentOrder.Status.PACKED,
    }:
        raise FulfillmentTransitionError("El fulfillment todavía no está listo para packing.")
    picking_list = PickingList.objects.filter(
        fulfillment_order=fulfillment,
        warehouse_id=origin_warehouse_id,
        status=PickingList.Status.VERIFIED,
    ).first()
    if not picking_list:
        raise FulfillmentTransitionError("No existe picking verificado para el almacén indicado.")
    require_warehouse_access(actor, picking_list.warehouse, "OPERATE", lock=True)
    if package_type not in Package.PackageType.values:
        raise ValidationError("El tipo de paquete no es válido.")
    number = (
        Package.objects.filter(fulfillment_order=fulfillment).aggregate(
            maximum=Max("package_number")
        )["maximum"]
        or 0
    ) + 1
    package = Package(
        fulfillment_order=fulfillment,
        origin_warehouse=picking_list.warehouse,
        package_number=number,
        package_type=package_type,
        weight_kg=weight_kg,
        length_cm=length_cm,
        width_cm=width_cm,
        height_cm=height_cm,
        seal_number=seal_number.strip(),
        notes=notes.strip(),
        created_by=actor,
        updated_by=actor,
    )
    _save_from_service(package)
    if fulfillment.status == FulfillmentOrder.Status.PACKED:
        fulfillment.completed_at = None
    _set_fulfillment_status(fulfillment, FulfillmentOrder.Status.PACKING, actor)
    _record_event(
        "PACKAGE_CREATED",
        actor=actor,
        fulfillment_order=fulfillment,
        warehouse=package.origin_warehouse,
        metadata={"package_id": package.pk, "package_number": number},
    )
    return PackageOperationResult(package)


@_audit_rejections()
@transaction.atomic
def add_picking_line_to_package(
    *,
    package_id: int,
    picking_line_id: int,
    quantity: Decimal,
    actor,
    expected_version: int,
) -> PackageOperationResult:
    require_active_permission(actor, "fulfillment.manage_packages")
    fulfillment, package = _lock_package_context(package_id)
    line = (
        PickingLine.objects.select_for_update(of=("self",))
        .select_related("picking_list", "product", "batch", "serial_number")
        .get(pk=picking_line_id)
    )
    require_warehouse_access(actor, package.origin_warehouse, "OPERATE", lock=True)
    _ensure_fulfillment_mutable(fulfillment)
    if package.status != Package.Status.OPEN:
        raise FulfillmentTransitionError("Solo se puede agregar contenido a un paquete abierto.")
    _validate_version(package, expected_version)
    if line.picking_list.fulfillment_order_id != fulfillment.pk:
        raise ValidationError("La línea pertenece a otro fulfillment.")
    if line.picking_list.status != PickingList.Status.VERIFIED:
        raise FulfillmentTransitionError("La línea de picking debe estar verificada.")
    if line.warehouse_id != package.origin_warehouse_id:
        raise ValidationError("La línea pertenece a otro almacén.")
    quantity = Decimal(quantity)
    if quantity <= 0:
        raise ValidationError("La cantidad a embalar debe ser positiva.")
    if line.serial_number_id and quantity != Decimal("1"):
        raise ValidationError("Una serie solo puede embalarse por cantidad uno.")
    already_packed = PackageItem.objects.filter(picking_line=line).aggregate(total=Sum("quantity"))[
        "total"
    ] or Decimal("0")
    if already_packed + quantity > line.verified_quantity:
        raise ValidationError("La cantidad embalada supera la cantidad verificada.")
    item = PackageItem(
        package=package,
        picking_line=line,
        product=line.product,
        batch=line.batch,
        serial_number=line.serial_number,
        quantity=quantity,
    )
    _save_from_service(item)
    package.version += 1
    package.updated_by = actor
    _save_from_service(package)
    _record_event(
        "PACKAGE_ITEM_ADDED",
        actor=actor,
        fulfillment_order=fulfillment,
        warehouse=package.origin_warehouse,
        metadata={
            "package_id": package.pk,
            "package_item_id": item.pk,
            "picking_line_id": line.pk,
            "quantity": str(quantity),
        },
    )
    return PackageOperationResult(package)


@_audit_rejections()
@transaction.atomic
def remove_package_item(
    *, package_item_id: int, actor, expected_version: int
) -> PackageOperationResult:
    require_active_permission(actor, "fulfillment.manage_packages")
    context = PackageItem.objects.filter(pk=package_item_id).values("package_id").first()
    if not context:
        raise PackageItem.DoesNotExist
    fulfillment, package = _lock_package_context(context["package_id"])
    item = PackageItem.objects.select_for_update().get(pk=package_item_id)
    require_warehouse_access(actor, package.origin_warehouse, "OPERATE", lock=True)
    _ensure_fulfillment_mutable(fulfillment)
    _validate_version(package, expected_version)
    if package.status != Package.Status.OPEN:
        raise FulfillmentTransitionError("Solo se puede retirar contenido de un paquete abierto.")
    item_id = item.pk
    picking_line_id = item.picking_line_id
    quantity = item.quantity
    _delete_from_service(item)
    package.version += 1
    package.updated_by = actor
    _save_from_service(package)
    _record_event(
        "PACKAGE_ITEM_REMOVED",
        actor=actor,
        fulfillment_order=fulfillment,
        warehouse=package.origin_warehouse,
        metadata={
            "package_id": package.pk,
            "package_item_id": item_id,
            "picking_line_id": picking_line_id,
            "quantity": str(quantity),
        },
    )
    return PackageOperationResult(package)


@_audit_rejections()
@transaction.atomic
def seal_package(
    *,
    package_id: int,
    actor,
    expected_version: int,
    seal_number: str = "",
) -> PackageOperationResult:
    require_active_permission(actor, "fulfillment.manage_packages")
    fulfillment, package = _lock_package_context(package_id)
    require_warehouse_access(actor, package.origin_warehouse, "OPERATE", lock=True)
    if package.status == Package.Status.SEALED:
        return PackageOperationResult(package, already_applied=True)
    _ensure_fulfillment_mutable(fulfillment)
    _validate_version(package, expected_version)
    if package.status != Package.Status.OPEN:
        raise FulfillmentTransitionError("El paquete no puede sellarse desde su estado actual.")
    if not package.items.exists():
        raise FulfillmentTransitionError("No se puede sellar un paquete vacío.")
    package.status = Package.Status.SEALED
    package.seal_number = seal_number.strip() or package.seal_number
    package.sealed_at = timezone.now()
    package.sealed_by = actor
    package.version += 1
    package.updated_by = actor
    _save_from_service(package)
    _record_event(
        "PACKAGE_SEALED",
        actor=actor,
        fulfillment_order=fulfillment,
        warehouse=package.origin_warehouse,
        metadata={"package_id": package.pk},
    )
    return PackageOperationResult(package)


@_audit_rejections()
@transaction.atomic
def reopen_package(
    *, package_id: int, actor, expected_version: int, reason: str
) -> PackageOperationResult:
    require_active_permission(actor, "fulfillment.manage_packages")
    fulfillment, package = _lock_package_context(package_id)
    require_warehouse_access(actor, package.origin_warehouse, "OPERATE", lock=True)
    _ensure_fulfillment_mutable(fulfillment)
    _validate_version(package, expected_version)
    if package.status != Package.Status.SEALED:
        raise FulfillmentTransitionError("Solo se puede reabrir un paquete sellado.")
    if not reason.strip():
        raise ValidationError("Debes registrar un motivo de reapertura.")
    from apps.shipping.models import Shipment, ShipmentPackage

    if (
        ShipmentPackage.objects.filter(package=package)
        .exclude(shipment__status=Shipment.Status.CANCELLED_BEFORE_DISPATCH)
        .exists()
    ):
        raise FulfillmentTransitionError(
            "No se puede reabrir un paquete vinculado a un shipment activo."
        )
    package.status = Package.Status.OPEN
    package.reopened_at = timezone.now()
    package.reopened_by = actor
    package.version += 1
    package.updated_by = actor
    _save_from_service(package)
    if fulfillment.status == FulfillmentOrder.Status.PACKED:
        fulfillment.completed_at = None
    _set_fulfillment_status(fulfillment, FulfillmentOrder.Status.PACKING, actor)
    _record_event(
        "PACKAGE_REOPENED",
        actor=actor,
        fulfillment_order=fulfillment,
        warehouse=package.origin_warehouse,
        metadata={"package_id": package.pk, "reason": reason.strip()},
    )
    return PackageOperationResult(package)


@_audit_rejections()
@transaction.atomic
def complete_packing(
    *, fulfillment_order_id: int, actor, expected_version: int
) -> FulfillmentOperationResult:
    require_active_permission(actor, "fulfillment.manage_packages")
    fulfillment = _locked_fulfillment(fulfillment_order_id)
    ensure_fulfillment_visible(actor=actor, fulfillment_order=fulfillment)
    if fulfillment.status == FulfillmentOrder.Status.PACKED:
        return FulfillmentOperationResult(fulfillment, already_applied=True)
    _validate_version(fulfillment, expected_version)
    if fulfillment.status not in {
        FulfillmentOrder.Status.VERIFIED,
        FulfillmentOrder.Status.PACKING,
    }:
        raise FulfillmentTransitionError("El fulfillment no está listo para completar packing.")
    picking_lists = list(
        PickingList.objects.select_for_update()
        .filter(fulfillment_order=fulfillment)
        .order_by("warehouse_id", "pk")
    )
    if not picking_lists or any(
        item.status != PickingList.Status.VERIFIED for item in picking_lists
    ):
        raise FulfillmentTransitionError("Todas las listas de picking deben estar verificadas.")
    for picking_list in picking_lists:
        require_warehouse_access(actor, picking_list.warehouse, "OPERATE", lock=True)
    packages = list(
        Package.objects.select_for_update().filter(fulfillment_order=fulfillment).order_by("pk")
    )
    if not packages or any(
        package.status not in {Package.Status.SEALED, Package.Status.DISPATCHED}
        for package in packages
    ):
        raise FulfillmentTransitionError("Todos los paquetes pendientes deben estar sellados.")
    lines = list(PickingLine.objects.filter(picking_list__fulfillment_order=fulfillment))
    packed_totals = {
        row["picking_line_id"]: row["total"]
        for row in PackageItem.objects.filter(package__fulfillment_order=fulfillment)
        .values("picking_line_id")
        .annotate(total=Sum("quantity"))
    }
    for line in lines:
        if packed_totals.get(line.pk, Decimal("0")) != line.verified_quantity:
            raise FulfillmentTransitionError("Toda cantidad verificada debe quedar embalada.")
    fulfillment.completed_at = timezone.now()
    _set_fulfillment_status(fulfillment, FulfillmentOrder.Status.PACKED, actor)
    _record_event(
        "PACKING_COMPLETED",
        actor=actor,
        fulfillment_order=fulfillment,
        metadata={"package_count": len(packages)},
    )
    return FulfillmentOperationResult(fulfillment)


@_audit_rejections()
@transaction.atomic
def cancel_fulfillment_before_dispatch(
    *, fulfillment_order_id: int, actor, expected_version: int, reason: str
) -> FulfillmentOperationResult:
    require_active_permission(actor, "fulfillment.release_to_warehouse")
    snapshot = (
        FulfillmentOrder.objects.filter(pk=fulfillment_order_id)
        .values("commercial_request_id", "reservation_id")
        .first()
    )
    if snapshot is None:
        raise FulfillmentOrder.DoesNotExist

    # Keep the same order used by dispatch so cancellation cannot deadlock with
    # a concurrent stock consumption or reservation operation.
    request = CommercialRequest.objects.select_for_update().get(
        pk=snapshot["commercial_request_id"]
    )
    reservation = StockReservation.objects.select_for_update().get(pk=snapshot["reservation_id"])
    fulfillment = _locked_fulfillment(fulfillment_order_id)
    fulfillment.commercial_request = request
    fulfillment.reservation = reservation
    ensure_fulfillment_visible(actor=actor, fulfillment_order=fulfillment)
    if fulfillment.status == FulfillmentOrder.Status.CANCELLED:
        return FulfillmentOperationResult(fulfillment, already_applied=True)
    _validate_version(fulfillment, expected_version)
    if fulfillment.status in {
        FulfillmentOrder.Status.PARTIALLY_DISPATCHED,
        FulfillmentOrder.Status.DISPATCHED,
        FulfillmentOrder.Status.PARTIALLY_DELIVERED,
        FulfillmentOrder.Status.DELIVERED,
        FulfillmentOrder.Status.CLOSED,
    }:
        raise FulfillmentTransitionError("No se puede cancelar un fulfillment con despacho.")
    if not reason.strip():
        raise ValidationError("Debes registrar un motivo de cancelación.")

    from apps.shipping.models import Shipment

    shipments = list(
        Shipment.objects.select_for_update().filter(fulfillment_order=fulfillment).order_by("pk")
    )
    if any(
        shipment.status in {Shipment.Status.DISPATCHED, Shipment.Status.DELIVERED}
        for shipment in shipments
    ):
        raise FulfillmentTransitionError("No se puede cancelar un fulfillment con despacho.")
    cancelled_shipment_ids = []
    for shipment in shipments:
        if shipment.status == Shipment.Status.CANCELLED_BEFORE_DISPATCH:
            continue
        shipment.status = Shipment.Status.CANCELLED_BEFORE_DISPATCH
        shipment.version += 1
        shipment.updated_by = actor
        shipment._shipping_service_write = True
        shipment.full_clean()
        shipment.save()
        cancelled_shipment_ids.append(shipment.pk)

    picking_lists = list(
        PickingList.objects.select_for_update()
        .filter(fulfillment_order=fulfillment)
        .order_by("warehouse_id", "pk")
    )
    for picking_list in picking_lists:
        require_warehouse_access(actor, picking_list.warehouse, "MANAGE", lock=True)
        if picking_list.status != PickingList.Status.CANCELLED:
            picking_list.status = PickingList.Status.CANCELLED
            picking_list.version += 1
            picking_list.updated_by = actor
            _save_from_service(picking_list)
    if reservation.status in reservation.ACTIVE_STATUSES:
        release_stock_reservation(
            reservation_id=reservation.pk,
            actor=actor,
            expected_version=reservation.version,
            reason=reason.strip(),
        )
    fulfillment.status = FulfillmentOrder.Status.CANCELLED
    fulfillment.cancelled_at = timezone.now()
    fulfillment.cancelled_by = actor
    fulfillment.cancellation_reason = reason.strip()
    fulfillment.version += 1
    fulfillment.updated_by = actor
    _save_from_service(fulfillment, validate=False)
    _record_event(
        "FULFILLMENT_CANCELLED",
        actor=actor,
        fulfillment_order=fulfillment,
        metadata={
            "reason": reason.strip(),
            "cancelled_shipment_ids": cancelled_shipment_ids,
        },
    )
    return FulfillmentOperationResult(fulfillment)


@_audit_rejections()
@transaction.atomic
def close_fulfillment_order(
    *, fulfillment_order_id: int, actor, expected_version: int
) -> FulfillmentOperationResult:
    """Close a fully delivered fulfillment without changing inventory again."""

    require_active_permission(actor, "shipping.close_fulfillment_order")
    snapshot = (
        FulfillmentOrder.objects.filter(pk=fulfillment_order_id)
        .values("commercial_request_id", "reservation_id")
        .first()
    )
    if snapshot is None:
        raise FulfillmentOrder.DoesNotExist

    request = CommercialRequest.objects.select_for_update().get(
        pk=snapshot["commercial_request_id"]
    )
    reservation = StockReservation.objects.select_for_update().get(pk=snapshot["reservation_id"])
    fulfillment = _locked_fulfillment(fulfillment_order_id)
    fulfillment.commercial_request = request
    fulfillment.reservation = reservation
    ensure_fulfillment_visible(actor=actor, fulfillment_order=fulfillment)
    if fulfillment.status == FulfillmentOrder.Status.CLOSED:
        return FulfillmentOperationResult(fulfillment, already_applied=True)
    _validate_version(fulfillment, expected_version)
    if fulfillment.status != FulfillmentOrder.Status.DELIVERED:
        raise FulfillmentTransitionError(
            "El fulfillment debe estar completamente entregado antes del cierre."
        )

    from apps.shipping.models import Shipment

    shipments = list(
        Shipment.objects.select_for_update().filter(fulfillment_order=fulfillment).order_by("pk")
    )
    picking_lists = list(
        PickingList.objects.select_for_update()
        .filter(fulfillment_order=fulfillment)
        .order_by("warehouse_id", "pk")
    )
    for picking_list in picking_lists:
        require_warehouse_access(actor, picking_list.warehouse, "MANAGE", lock=True)
    if not picking_lists or any(
        item.status != PickingList.Status.VERIFIED for item in picking_lists
    ):
        raise FulfillmentTransitionError("Existen listas de picking abiertas.")
    if PickingLine.objects.filter(
        picking_list__fulfillment_order=fulfillment,
        discrepancy_type__gt="",
    ).exists():
        raise FulfillmentTransitionError("Existen discrepancias abiertas.")
    packages = list(
        Package.objects.select_for_update().filter(fulfillment_order=fulfillment).order_by("pk")
    )
    if not packages or any(package.status != Package.Status.DISPATCHED for package in packages):
        raise FulfillmentTransitionError("Existen paquetes pendientes de despacho.")
    if not shipments:
        raise FulfillmentTransitionError("El fulfillment no contiene shipments.")
    if any(shipment.status != Shipment.Status.DELIVERED for shipment in shipments):
        raise FulfillmentTransitionError("Todos los shipments deben estar entregados.")
    allocations = list(
        StockReservationAllocation.objects.select_for_update()
        .filter(reservation_line__reservation=reservation)
        .with_consumed_quantity()
        .order_by("pk")
    )
    if reservation.status in StockReservation.ACTIVE_STATUSES or any(
        item.status in StockReservationAllocation.ACTIVE_STATUSES
        or allocation_active_quantity(item) > 0
        for item in allocations
    ):
        raise FulfillmentTransitionError("La reserva todavía conserva cantidad activa.")
    fulfillment.status = FulfillmentOrder.Status.CLOSED
    fulfillment.closed_at = timezone.now()
    fulfillment.closed_by = actor
    fulfillment.version += 1
    fulfillment.updated_by = actor
    _save_from_service(fulfillment, validate=False)
    _record_event("FULFILLMENT_CLOSED", actor=actor, fulfillment_order=fulfillment)
    return FulfillmentOperationResult(fulfillment)
