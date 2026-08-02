from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import F
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from apps.audit.models import ReservationAuditEvent
from apps.audit.services import record_reservation_event
from apps.catalog.models import Product
from apps.inventory.availability import commercially_allocatable_balances
from apps.inventory.models import StockBalance
from apps.orders.models import CommercialRequest
from apps.warehouses.models import Warehouse, WarehouseUserAccess
from apps.warehouses.policies import require_warehouse_access, visible_warehouses

from .models import (
    ReservationLedgerEntry,
    StockReservation,
    StockReservationAllocation,
    StockReservationLine,
)
from .policies import ensure_reservation_visible, is_system_admin, require_active_permission


class ReservationConcurrencyError(ValidationError):
    """Raised when an optimistic version no longer matches the locked row."""


class ReservationShortageError(ValidationError):
    def __init__(self, shortages: tuple["ReservationShortage", ...]):
        self.shortages = shortages
        super().__init__("El stock no reservado es insuficiente para una reserva completa.")


@dataclass(frozen=True)
class ProposedAllocation:
    stock_balance_id: int
    warehouse_id: int
    warehouse_code: str
    location_id: int | None
    location_code: str
    batch_id: int | None
    batch_code: str
    serial_number_id: int | None
    serial_number: str
    expiry_date: date | None
    quantity: Decimal
    availability_used: Decimal


@dataclass(frozen=True)
class ProposedReservationLine:
    commercial_request_line_id: int
    line_number: int
    product_id: int
    product_code: str
    requested_quantity: Decimal
    proposed_quantity: Decimal
    shortage_quantity: Decimal
    allocations: tuple[ProposedAllocation, ...]


@dataclass(frozen=True)
class ReservationPreview:
    commercial_request_id: int
    request_version: int
    generated_at: datetime
    allow_partial: bool
    lines: tuple[ProposedReservationLine, ...]

    @property
    def has_shortage(self) -> bool:
        return any(line.shortage_quantity > 0 for line in self.lines)


@dataclass(frozen=True)
class ReservationShortage:
    commercial_request_line_id: int
    product_id: int
    requested_quantity: Decimal
    available_quantity: Decimal
    shortage_quantity: Decimal


@dataclass(frozen=True)
class ReservationOperationResult:
    reservation: StockReservation
    already_applied: bool = False
    added_quantity: Decimal = Decimal("0")


@dataclass(frozen=True)
class ReservationQuantitySummary:
    requested_quantity: Decimal
    active_quantity: Decimal
    consumed_quantity: Decimal
    shortage_quantity: Decimal


def _validate_request(request: CommercialRequest) -> None:
    if request.status != CommercialRequest.Status.APPROVED:
        raise ValidationError("Solo una solicitud aprobada puede reservarse.")
    if not request.lines.exists():
        raise ValidationError("La solicitud debe tener al menos una línea.")


def _validate_preferred_warehouse(
    preferred_warehouse: Warehouse | None, allow_cross_warehouse: bool
) -> None:
    if not allow_cross_warehouse and preferred_warehouse is None:
        raise ValidationError("Debes elegir un almacén cuando no se permite usar varios.")
    if preferred_warehouse and not preferred_warehouse.can_accept_reservations:
        raise ValidationError("El almacén preferido no admite reservas comerciales.")


def _balance_order_key(balance: StockBalance, preferred_id: int | None) -> tuple[Any, ...]:
    warehouse = balance.warehouse
    location_code = balance.location.code if balance.location_id else ""
    if balance.product.tracking_mode == Product.TrackingMode.BATCH:
        batch = balance.batch
        return (
            batch.expiry_date is None,
            batch.expiry_date or date.max,
            batch.manufacturing_date is None,
            batch.manufacturing_date or date.max,
            batch.received_at is None,
            batch.received_at or date.max,
            warehouse.reservation_priority,
            0 if warehouse.pk == preferred_id else 1,
            warehouse.code,
            location_code,
            batch.code,
            balance.pk,
        )
    identity = balance.serial_number.serial_number if balance.serial_number_id else ""
    return (
        0 if warehouse.pk == preferred_id else 1,
        warehouse.reservation_priority,
        warehouse.code,
        location_code,
        identity,
        balance.pk,
    )


def _eligible_balances(
    *,
    product_ids: list[int],
    preferred_warehouse_id: int | None,
    allow_cross_warehouse: bool,
    actor,
    lock: bool,
    minimum_access_level: str | None = None,
) -> dict[int, list[StockBalance]]:
    accessible_warehouse_ids: list[int] | None = None
    if minimum_access_level is not None:
        if actor is None:
            raise PermissionDenied("El actor debe ser un usuario activo.")
        if not is_system_admin(actor):
            accessible_warehouse_ids = list(
                visible_warehouses(
                    actor,
                    minimum_level=minimum_access_level,
                    lock=lock,
                )
                .order_by("pk")
                .values_list("pk", flat=True)
            )
            if not accessible_warehouse_ids:
                raise PermissionDenied("No tienes acceso operativo a ningún almacén.")
            if (
                preferred_warehouse_id is not None
                and preferred_warehouse_id not in accessible_warehouse_ids
            ):
                raise PermissionDenied("No tienes acceso suficiente al almacén preferido.")
    if not allow_cross_warehouse and preferred_warehouse_id is not None:
        warehouse_ids = [preferred_warehouse_id]
    else:
        warehouse_ids = accessible_warehouse_ids
    queryset = commercially_allocatable_balances(
        product_ids=product_ids,
        warehouse_ids=warehouse_ids,
        actor=actor,
        lock=lock,
    ).select_related("product__stock_uom", "warehouse", "location", "batch", "serial_number")
    balances = list(queryset)
    grouped: dict[int, list[StockBalance]] = {}
    for balance in balances:
        grouped.setdefault(balance.product_id, []).append(balance)
    for values in grouped.values():
        values.sort(key=lambda item: _balance_order_key(item, preferred_warehouse_id))
    return grouped


def _build_line_proposal(line, candidates: list[StockBalance]) -> ProposedReservationLine:
    remaining = line.requested_quantity
    allocations: list[ProposedAllocation] = []
    for balance in candidates:
        available = balance.allocatable_quantity
        if available <= 0 or remaining <= 0:
            continue
        quantity = min(available, remaining)
        if balance.product.tracking_mode == Product.TrackingMode.SERIAL:
            quantity = Decimal("1")
        allocations.append(
            ProposedAllocation(
                stock_balance_id=balance.pk,
                warehouse_id=balance.warehouse_id,
                warehouse_code=balance.warehouse.code,
                location_id=balance.location_id,
                location_code=balance.location.code if balance.location_id else "",
                batch_id=balance.batch_id,
                batch_code=balance.batch.code if balance.batch_id else "",
                serial_number_id=balance.serial_number_id,
                serial_number=(
                    balance.serial_number.serial_number if balance.serial_number_id else ""
                ),
                expiry_date=balance.batch.expiry_date if balance.batch_id else None,
                quantity=quantity,
                availability_used=available,
            )
        )
        remaining -= quantity
    proposed = line.requested_quantity - max(remaining, Decimal("0"))
    return ProposedReservationLine(
        commercial_request_line_id=line.pk,
        line_number=line.line_number,
        product_id=line.product_id,
        product_code=line.product_code_snapshot or line.product.code,
        requested_quantity=line.requested_quantity,
        proposed_quantity=proposed,
        shortage_quantity=max(remaining, Decimal("0")),
        allocations=tuple(allocations),
    )


def _build_preview(
    *,
    commercial_request: CommercialRequest,
    preferred_warehouse: Warehouse | None,
    allow_cross_warehouse: bool,
    allow_partial: bool,
    actor,
    lock: bool,
    minimum_access_level: str | None = None,
) -> ReservationPreview:
    _validate_request(commercial_request)
    _validate_preferred_warehouse(preferred_warehouse, allow_cross_warehouse)
    lines = list(
        commercial_request.lines.select_related("product__stock_uom").order_by("line_number", "pk")
    )
    inactive_products = [line.product.code for line in lines if not line.product.is_active]
    if inactive_products:
        raise ValidationError("Todos los productos de la solicitud deben estar activos.")
    candidates = _eligible_balances(
        product_ids=[line.product_id for line in lines],
        preferred_warehouse_id=preferred_warehouse.pk if preferred_warehouse else None,
        allow_cross_warehouse=allow_cross_warehouse,
        actor=actor,
        lock=lock,
        minimum_access_level=minimum_access_level,
    )
    return ReservationPreview(
        commercial_request_id=commercial_request.pk,
        request_version=commercial_request.version,
        generated_at=timezone.now(),
        allow_partial=allow_partial,
        lines=tuple(
            _build_line_proposal(line, candidates.get(line.product_id, [])) for line in lines
        ),
    )


def preview_stock_reservation(
    *,
    commercial_request,
    preferred_warehouse=None,
    allow_cross_warehouse=True,
    allow_partial=False,
    actor=None,
) -> ReservationPreview:
    if actor is not None:
        require_active_permission(actor, "reservations.preview_stock_reservation")
    request = (
        commercial_request
        if isinstance(commercial_request, CommercialRequest)
        else CommercialRequest.objects.get(pk=commercial_request)
    )
    preferred = (
        preferred_warehouse
        if isinstance(preferred_warehouse, Warehouse) or preferred_warehouse is None
        else Warehouse.objects.get(pk=preferred_warehouse)
    )
    preview = _build_preview(
        commercial_request=request,
        preferred_warehouse=preferred,
        allow_cross_warehouse=allow_cross_warehouse,
        allow_partial=allow_partial,
        actor=actor,
        lock=False,
        minimum_access_level=None,
    )
    record_reservation_event(
        ReservationAuditEvent.EventType.RESERVATION_PREVIEWED,
        commercial_request=request,
        actor=actor,
        metadata={
            "request_version": request.version,
            "line_count": len(preview.lines),
            "shortage_count": sum(line.shortage_quantity > 0 for line in preview.lines),
        },
    )
    return preview


def _create_line(reservation, request_line) -> StockReservationLine:
    line = StockReservationLine(
        reservation=reservation,
        commercial_request_line=request_line,
        line_number=request_line.line_number,
        product=request_line.product,
        requested_quantity_snapshot=request_line.requested_quantity,
    )
    line._reservation_service_write = True
    line.full_clean()
    line.save(force_insert=True)
    return line


def _create_allocation(
    *, reservation_line, balance, quantity: Decimal, actor, now
) -> StockReservationAllocation:
    allocation = StockReservationAllocation(
        reservation_line=reservation_line,
        stock_balance=balance,
        product_id=balance.product_id,
        warehouse_id=balance.warehouse_id,
        location_id=balance.location_id,
        batch_id=balance.batch_id,
        serial_number_id=balance.serial_number_id,
        quality_status=balance.quality_status,
        quantity=quantity,
        status=StockReservationAllocation.Status.ACTIVE,
        reserved_at=now,
        reserved_by=actor,
    )
    allocation._reservation_service_write = True
    allocation.full_clean()
    allocation.save(force_insert=True)
    StockBalance.objects.filter(pk=balance.pk).update(
        reserved_quantity=F("reserved_quantity") + quantity, updated_at=now
    )
    balance.refresh_from_db()
    entry = ReservationLedgerEntry(
        effective_at=now,
        reservation=reservation_line.reservation,
        reservation_line=reservation_line,
        allocation=allocation,
        stock_balance=balance,
        event_type=ReservationLedgerEntry.EventType.RESERVED,
        quantity_delta=quantity,
        reserved_balance_after=balance.reserved_quantity,
        actor=actor,
    )
    entry._reservation_service_write = True
    entry.full_clean()
    entry.save(force_insert=True)
    return allocation


def _shortages(preview: ReservationPreview) -> tuple[ReservationShortage, ...]:
    return tuple(
        ReservationShortage(
            commercial_request_line_id=line.commercial_request_line_id,
            product_id=line.product_id,
            requested_quantity=line.requested_quantity,
            available_quantity=line.proposed_quantity,
            shortage_quantity=line.shortage_quantity,
        )
        for line in preview.lines
        if line.shortage_quantity > 0
    )


def _record_rejection(request_id: int, actor, exc: Exception) -> None:
    request = CommercialRequest.objects.filter(pk=request_id).first()
    if request:
        event_type = (
            ReservationAuditEvent.EventType.RESERVATION_STALE_VERSION_REJECTED
            if isinstance(exc, ReservationConcurrencyError)
            else ReservationAuditEvent.EventType.RESERVATION_REJECTED
        )
        record_reservation_event(
            event_type,
            commercial_request=request,
            actor=actor,
            metadata={"error_type": type(exc).__name__, "result": "rejected"},
        )


def create_stock_reservation(
    *,
    commercial_request_id,
    actor,
    expected_request_version,
    preferred_warehouse_id=None,
    allow_cross_warehouse=True,
    allow_partial=False,
    expires_at=None,
) -> ReservationOperationResult:
    try:
        with transaction.atomic():
            require_active_permission(actor, "reservations.create_stock_reservation")
            if allow_partial:
                require_active_permission(actor, "reservations.create_partial_stock_reservation")
            request = CommercialRequest.objects.select_for_update().get(pk=commercial_request_id)
            if request.version != expected_request_version:
                raise ReservationConcurrencyError(
                    f"La solicitud cambió: versión actual {request.version}."
                )
            _validate_request(request)
            existing = StockReservation.objects.filter(
                commercial_request=request,
                status__in=StockReservation.ACTIVE_STATUSES,
            ).first()
            if existing:
                return ReservationOperationResult(existing, already_applied=True)
            preferred = None
            if preferred_warehouse_id:
                preferred = Warehouse.objects.select_for_update().get(pk=preferred_warehouse_id)
            preview = _build_preview(
                commercial_request=request,
                preferred_warehouse=preferred,
                allow_cross_warehouse=allow_cross_warehouse,
                allow_partial=allow_partial,
                actor=actor,
                lock=True,
                minimum_access_level=WarehouseUserAccess.AccessLevel.OPERATE,
            )
            shortages = _shortages(preview)
            if shortages and not allow_partial:
                raise ReservationShortageError(shortages)
            total_proposed = sum((line.proposed_quantity for line in preview.lines), Decimal("0"))
            if total_proposed <= 0:
                raise ReservationShortageError(shortages)
            now = timezone.now()
            expiry = expires_at or now + timedelta(hours=settings.RESERVATION_DEFAULT_TTL_HOURS)
            if expiry <= now:
                raise ValidationError("El vencimiento debe estar en el futuro.")
            reservation = StockReservation(
                commercial_request=request,
                status=(
                    StockReservation.Status.PARTIALLY_RESERVED
                    if shortages
                    else StockReservation.Status.RESERVED
                ),
                reservation_mode=(
                    StockReservation.ReservationMode.ALLOW_PARTIAL
                    if allow_partial
                    else StockReservation.ReservationMode.FULL_ONLY
                ),
                preferred_warehouse=preferred,
                allow_cross_warehouse=allow_cross_warehouse,
                request_version=request.version,
                expires_at=expiry,
                reserved_at=now,
                reserved_by=actor,
                version=1,
                created_by=actor,
                updated_by=actor,
            )
            reservation._reservation_service_write = True
            reservation.full_clean()
            try:
                reservation.save(force_insert=True)
            except IntegrityError:
                existing = StockReservation.objects.filter(
                    commercial_request=request,
                    status__in=StockReservation.ACTIVE_STATUSES,
                ).first()
                if existing:
                    return ReservationOperationResult(existing, already_applied=True)
                raise
            request_lines = {line.pk: line for line in request.lines.select_related("product")}
            balance_map = {
                balance.pk: balance
                for values in _eligible_balances(
                    product_ids=list({line.product_id for line in preview.lines}),
                    preferred_warehouse_id=preferred.pk if preferred else None,
                    allow_cross_warehouse=allow_cross_warehouse,
                    actor=actor,
                    lock=True,
                    minimum_access_level=WarehouseUserAccess.AccessLevel.OPERATE,
                ).values()
                for balance in values
            }
            for proposal in preview.lines:
                reservation_line = _create_line(
                    reservation, request_lines[proposal.commercial_request_line_id]
                )
                for item in proposal.allocations:
                    _create_allocation(
                        reservation_line=reservation_line,
                        balance=balance_map[item.stock_balance_id],
                        quantity=item.quantity,
                        actor=actor,
                        now=now,
                    )
            event = (
                ReservationAuditEvent.EventType.RESERVATION_PARTIALLY_CREATED
                if shortages
                else ReservationAuditEvent.EventType.RESERVATION_CREATED
            )
            record_reservation_event(
                event,
                commercial_request=request,
                reservation=reservation,
                actor=actor,
                metadata={
                    "status": reservation.status,
                    "reserved_quantity": str(total_proposed),
                    "shortage_count": len(shortages),
                },
            )
            return ReservationOperationResult(
                reservation=reservation, added_quantity=total_proposed
            )
    except (PermissionDenied, ValidationError, IntegrityError) as exc:
        _record_rejection(commercial_request_id, actor, exc)
        raise


def reservation_quantity_summary(reservation: StockReservation) -> ReservationQuantitySummary:
    lines = list(reservation.lines.all())
    allocations = list(
        StockReservationAllocation.objects.filter(reservation_line__reservation=reservation)
        .with_consumed_quantity()
        .order_by("pk")
    )
    active = sum((allocation.active_quantity for allocation in allocations), Decimal("0"))
    consumed = sum((allocation.consumed_quantity for allocation in allocations), Decimal("0"))
    requested = sum((line.requested_quantity_snapshot for line in lines), Decimal("0"))
    return ReservationQuantitySummary(
        requested_quantity=requested,
        active_quantity=active,
        consumed_quantity=consumed,
        shortage_quantity=max(requested - active - consumed, Decimal("0")),
    )


def recalculate_stock_reservation_allocation_status(
    allocation: StockReservationAllocation,
) -> StockReservationAllocation:
    """Update an already locked allocation after ReservationConsumption insertion."""

    if not connection.in_atomic_block:
        raise TransactionManagementError(
            "El recálculo de asignación requiere una transacción activa."
        )
    if allocation.status in {
        StockReservationAllocation.Status.RELEASED,
        StockReservationAllocation.Status.CANCELLED,
        StockReservationAllocation.Status.EXPIRED,
    }:
        raise ValidationError("Una asignación terminal no puede consumirse.")
    if hasattr(allocation, "_consumed_quantity"):
        del allocation._consumed_quantity
    consumed = allocation.consumed_quantity
    if consumed < 0 or consumed > allocation.quantity:
        raise ValidationError("La cantidad consumida de la asignación es inconsistente.")
    status = (
        StockReservationAllocation.Status.CONSUMED
        if consumed == allocation.quantity
        else (
            StockReservationAllocation.Status.PARTIALLY_CONSUMED
            if consumed > 0
            else StockReservationAllocation.Status.ACTIVE
        )
    )
    if allocation.status != status:
        StockReservationAllocation.objects.filter(pk=allocation.pk).service_update(status=status)
        allocation.refresh_from_db()
    return allocation


def recalculate_stock_reservation_status(
    *,
    reservation: StockReservation,
    actor,
    has_pending_operations: bool = False,
) -> StockReservation:
    """Recalculate lifecycle state after a transactional reservation consumption.

    The caller must already hold the reservation row lock. Fulfillment/shipping
    supplies ``has_pending_operations`` when physical work still references a
    completely consumed projection.
    """

    if not connection.in_atomic_block:
        raise TransactionManagementError("El recálculo de reserva requiere una transacción activa.")
    if reservation.status in {
        StockReservation.Status.RELEASED,
        StockReservation.Status.CANCELLED,
        StockReservation.Status.EXPIRED,
    }:
        raise ValidationError("Una reserva liberada, cancelada o vencida es inmutable.")
    summary = reservation_quantity_summary(reservation)
    if summary.consumed_quantity > 0:
        if (
            summary.active_quantity == 0
            and summary.shortage_quantity == 0
            and not has_pending_operations
        ):
            status = StockReservation.Status.CONSUMED
        else:
            status = StockReservation.Status.PARTIALLY_CONSUMED
    elif summary.shortage_quantity > 0:
        status = StockReservation.Status.PARTIALLY_RESERVED
    else:
        status = StockReservation.Status.RESERVED
    if reservation.status != status:
        now = timezone.now()
        StockReservation.objects.filter(pk=reservation.pk).service_update(
            status=status,
            version=F("version") + 1,
            updated_by=actor,
            updated_at=now,
        )
        reservation.refresh_from_db()
    return reservation


def top_up_stock_reservation(
    *, reservation_id, actor, expected_version
) -> ReservationOperationResult:
    request_id = StockReservation.objects.values_list("commercial_request_id", flat=True).get(
        pk=reservation_id
    )
    try:
        with transaction.atomic():
            require_active_permission(actor, "reservations.top_up_stock_reservation")
            request = CommercialRequest.objects.select_for_update().get(pk=request_id)
            reservation = (
                StockReservation.objects.select_for_update(of=("self",))
                .select_related("preferred_warehouse")
                .get(pk=reservation_id)
            )
            ensure_reservation_visible(actor=actor, reservation=reservation)
            if reservation.version != expected_version:
                raise ReservationConcurrencyError(
                    f"La reserva cambió: versión actual {reservation.version}."
                )
            if reservation.status == StockReservation.Status.RESERVED:
                return ReservationOperationResult(reservation, already_applied=True)
            if reservation.status not in {
                StockReservation.Status.PARTIALLY_RESERVED,
                StockReservation.Status.PARTIALLY_CONSUMED,
            }:
                raise ValidationError("Solo una reserva parcial activa puede completarse.")
            _validate_request(request)
            preview = _build_preview(
                commercial_request=request,
                preferred_warehouse=reservation.preferred_warehouse,
                allow_cross_warehouse=reservation.allow_cross_warehouse,
                allow_partial=True,
                actor=actor,
                lock=True,
                minimum_access_level=WarehouseUserAccess.AccessLevel.OPERATE,
            )
            balance_map = {
                balance.pk: balance
                for values in _eligible_balances(
                    product_ids=[line.product_id for line in preview.lines],
                    preferred_warehouse_id=reservation.preferred_warehouse_id,
                    allow_cross_warehouse=reservation.allow_cross_warehouse,
                    actor=actor,
                    lock=True,
                    minimum_access_level=WarehouseUserAccess.AccessLevel.OPERATE,
                ).values()
                for balance in values
            }
            lines = {
                line.commercial_request_line_id: line
                for line in reservation.lines.select_for_update().order_by("pk")
            }
            locked_allocations = list(
                StockReservationAllocation.objects.select_for_update()
                .filter(reservation_line__reservation=reservation)
                .with_consumed_quantity()
                .order_by("pk")
            )
            allocations_by_line: dict[int, list[StockReservationAllocation]] = {}
            for allocation in locked_allocations:
                allocations_by_line.setdefault(allocation.reservation_line_id, []).append(
                    allocation
                )
            for reservation_line in lines.values():
                reservation_line._prefetched_objects_cache = {
                    "allocations": allocations_by_line.get(reservation_line.pk, [])
                }
            now = timezone.now()
            added = Decimal("0")
            for proposal in preview.lines:
                reservation_line = lines[proposal.commercial_request_line_id]
                needed = reservation_line.shortage_quantity
                for item in proposal.allocations:
                    if needed <= 0:
                        break
                    quantity = min(needed, item.quantity)
                    if quantity <= 0:
                        continue
                    _create_allocation(
                        reservation_line=reservation_line,
                        balance=balance_map[item.stock_balance_id],
                        quantity=quantity,
                        actor=actor,
                        now=now,
                    )
                    needed -= quantity
                    added += quantity
            if added == 0:
                return ReservationOperationResult(reservation, already_applied=True)
            summary = reservation_quantity_summary(reservation)
            all_complete = summary.shortage_quantity == 0
            new_status = (
                StockReservation.Status.PARTIALLY_CONSUMED
                if summary.consumed_quantity > 0
                else (
                    StockReservation.Status.RESERVED
                    if all_complete
                    else StockReservation.Status.PARTIALLY_RESERVED
                )
            )
            StockReservation.objects.filter(pk=reservation.pk).service_update(
                status=new_status,
                version=F("version") + 1,
                updated_by=actor,
                updated_at=now,
            )
            reservation.refresh_from_db()
            record_reservation_event(
                ReservationAuditEvent.EventType.RESERVATION_TOPPED_UP,
                commercial_request=request,
                reservation=reservation,
                actor=actor,
                metadata={"added_quantity": str(added), "status": new_status},
            )
            if all_complete:
                record_reservation_event(
                    ReservationAuditEvent.EventType.RESERVATION_COMPLETED,
                    commercial_request=request,
                    reservation=reservation,
                    actor=actor,
                    metadata={"status": new_status},
                )
            return ReservationOperationResult(reservation, added_quantity=added)
    except (PermissionDenied, ValidationError, IntegrityError) as exc:
        _record_rejection(request_id, actor, exc)
        raise


def _require_allocation_warehouse_access(*, warehouse_ids, actor, minimum_level: str) -> None:
    for warehouse_id in sorted(set(warehouse_ids)):
        require_warehouse_access(
            actor,
            warehouse_id,
            minimum_level,
            lock=True,
        )


def _release_locked(
    *, reservation: StockReservation, actor, reason: str, terminal_status: str
) -> ReservationOperationResult:
    if reservation.status in StockReservation.TERMINAL_STATUSES:
        return ReservationOperationResult(reservation, already_applied=True)
    if reservation.status not in StockReservation.ACTIVE_STATUSES:
        raise ValidationError("La reserva no está activa.")
    now = timezone.now()
    allocation_snapshot = list(
        StockReservationAllocation.objects.filter(
            reservation_line__reservation=reservation,
            status__in=StockReservationAllocation.ACTIVE_STATUSES,
        )
        .order_by("pk")
        .values_list("pk", "stock_balance_id", "warehouse_id")
    )
    _require_allocation_warehouse_access(
        warehouse_ids=(item[2] for item in allocation_snapshot),
        actor=actor,
        minimum_level=WarehouseUserAccess.AccessLevel.MANAGE,
    )
    allocation_ids = [item[0] for item in allocation_snapshot]
    balance_ids = sorted({item[1] for item in allocation_snapshot})
    balances = {
        balance.pk: balance
        for balance in StockBalance.objects.select_for_update()
        .filter(pk__in=balance_ids)
        .order_by(
            "product_id",
            "warehouse_id",
            "location_id",
            "batch_id",
            "serial_number_id",
            "quality_status",
            "pk",
        )
    }
    allocations = list(
        StockReservationAllocation.objects.select_for_update()
        .filter(
            pk__in=allocation_ids,
            status__in=StockReservationAllocation.ACTIVE_STATUSES,
        )
        .with_consumed_quantity()
        .select_related("reservation_line")
        .order_by("pk")
    )
    event_type = {
        StockReservation.Status.RELEASED: ReservationLedgerEntry.EventType.RELEASED,
        StockReservation.Status.CANCELLED: ReservationLedgerEntry.EventType.CANCELLED,
        StockReservation.Status.EXPIRED: ReservationLedgerEntry.EventType.EXPIRED,
    }[terminal_status]
    released_quantity = Decimal("0")
    for allocation in allocations:
        remaining = allocation.active_quantity
        if remaining <= 0:
            StockReservationAllocation.objects.filter(pk=allocation.pk).service_update(
                status=StockReservationAllocation.Status.CONSUMED,
                released_at=None,
                released_by=None,
                release_reason="",
            )
            continue
        balance = balances[allocation.stock_balance_id]
        if balance.reserved_quantity < remaining:
            raise ValidationError("La cantidad reservada del saldo es inconsistente.")
        StockBalance.objects.filter(pk=balance.pk).update(
            reserved_quantity=F("reserved_quantity") - remaining,
            updated_at=now,
        )
        balance.refresh_from_db()
        entry = ReservationLedgerEntry(
            effective_at=now,
            reservation=reservation,
            reservation_line=allocation.reservation_line,
            allocation=allocation,
            stock_balance=balance,
            event_type=event_type,
            quantity_delta=-remaining,
            reserved_balance_after=balance.reserved_quantity,
            actor=actor,
            reason=reason,
        )
        entry._reservation_service_write = True
        entry.full_clean()
        entry.save(force_insert=True)
        StockReservationAllocation.objects.filter(pk=allocation.pk).service_update(
            status=terminal_status,
            released_at=now,
            released_by=actor,
            release_reason=reason,
        )
        released_quantity += remaining
    StockReservation.objects.filter(pk=reservation.pk).service_update(
        status=terminal_status,
        released_at=now,
        released_by=actor,
        release_reason=reason,
        version=F("version") + 1,
        updated_by=actor,
        updated_at=now,
    )
    reservation.refresh_from_db()
    audit_event = {
        StockReservation.Status.RELEASED: ReservationAuditEvent.EventType.RESERVATION_RELEASED,
        StockReservation.Status.CANCELLED: ReservationAuditEvent.EventType.RESERVATION_CANCELLED,
        StockReservation.Status.EXPIRED: ReservationAuditEvent.EventType.RESERVATION_EXPIRED,
    }[terminal_status]
    record_reservation_event(
        audit_event,
        commercial_request=reservation.commercial_request,
        reservation=reservation,
        actor=actor,
        metadata={
            "status": terminal_status,
            "allocation_count": len(allocations),
            "released_quantity": str(released_quantity),
        },
    )
    return ReservationOperationResult(reservation)


def release_stock_reservation(
    *, reservation_id, actor, expected_version, reason
) -> ReservationOperationResult:
    reason = reason.strip()
    if not reason:
        raise ValidationError("La liberación requiere un motivo.")
    request_id = StockReservation.objects.values_list("commercial_request_id", flat=True).get(
        pk=reservation_id
    )
    with transaction.atomic():
        require_active_permission(actor, "reservations.release_stock_reservation")
        CommercialRequest.objects.select_for_update().get(pk=request_id)
        reservation = StockReservation.objects.select_for_update().get(pk=reservation_id)
        ensure_reservation_visible(actor=actor, reservation=reservation)
        if reservation.version != expected_version:
            raise ReservationConcurrencyError(
                f"La reserva cambió: versión actual {reservation.version}."
            )
        return _release_locked(
            reservation=reservation,
            actor=actor,
            reason=reason,
            terminal_status=StockReservation.Status.RELEASED,
        )


def cancel_stock_reservation_for_request(
    *, commercial_request, actor, reason
) -> ReservationOperationResult | None:
    request = commercial_request
    reservation = (
        StockReservation.objects.select_for_update()
        .filter(
            commercial_request=request,
            status__in=StockReservation.ACTIVE_STATUSES,
        )
        .first()
    )
    if not reservation:
        return None
    ensure_reservation_visible(actor=actor, reservation=reservation)
    return _release_locked(
        reservation=reservation,
        actor=actor,
        reason=reason.strip() or "Cancelación de solicitud comercial",
        terminal_status=StockReservation.Status.CANCELLED,
    )


def expire_stock_reservation(*, reservation, actor) -> ReservationOperationResult:
    reservation_id = reservation.pk if isinstance(reservation, StockReservation) else reservation
    request_id = StockReservation.objects.values_list("commercial_request_id", flat=True).get(
        pk=reservation_id
    )
    with transaction.atomic():
        require_active_permission(actor, "reservations.process_expired_stock_reservations")
        CommercialRequest.objects.select_for_update().get(pk=request_id)
        locked = StockReservation.objects.select_for_update().get(pk=reservation_id)
        ensure_reservation_visible(actor=actor, reservation=locked)
        if locked.status in StockReservation.TERMINAL_STATUSES:
            return ReservationOperationResult(locked, already_applied=True)
        if not locked.expires_at or locked.expires_at > timezone.now():
            raise ValidationError("La reserva todavía no ha vencido.")
        return _release_locked(
            reservation=locked,
            actor=actor,
            reason="Vencimiento de reserva",
            terminal_status=StockReservation.Status.EXPIRED,
        )
