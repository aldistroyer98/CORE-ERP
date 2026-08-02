from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from functools import wraps

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from apps.audit.models import FulfillmentAuditEvent
from apps.audit.services import record_fulfillment_event
from apps.catalog.models import Product
from apps.fulfillment.models import FulfillmentOrder, Package, PackageItem, PickingLine, PickingList
from apps.inventory.dispatch import post_reserved_dispatch
from apps.inventory.models import StockBalance
from apps.orders.models import CommercialRequest
from apps.reservations.models import (
    ReservationLedgerEntry,
    StockReservation,
    StockReservationAllocation,
)
from apps.reservations.services import (
    recalculate_stock_reservation_allocation_status,
    recalculate_stock_reservation_status,
)
from apps.traceability.models import Batch, QualityStatus, SerialNumber
from apps.warehouses.policies import require_warehouse_access, visible_warehouses

from .models import (
    DeliveryEvidence,
    ReservationConsumption,
    Shipment,
    ShipmentLine,
    ShipmentPackage,
)


@dataclass(frozen=True)
class ShipmentOperationResult:
    shipment: Shipment
    already_applied: bool = False


@dataclass(frozen=True)
class DispatchResult:
    shipment: Shipment
    movement_id: int | None
    already_dispatched: bool = False


class ShippingConcurrencyError(ValidationError):
    """Raised when a Shipment expected version is stale."""


def _require_active_permission(actor, permission: str) -> None:
    if not actor or not actor.is_authenticated or not actor.is_active:
        raise PermissionDenied("Se requiere un usuario activo.")
    if not actor.has_perm(permission):
        raise PermissionDenied("No tiene permiso para esta operación.")


def _check_version(instance, expected_version: int) -> None:
    if instance.version != expected_version:
        raise ShippingConcurrencyError(
            "La versión cambió; recargue la página e inténtelo nuevamente."
        )


def _save_shipping(instance, *, update_fields=None) -> None:
    instance._shipping_service_write = True
    instance.full_clean()
    instance.save(update_fields=update_fields)


def _save_fulfillment(instance, *, update_fields=None) -> None:
    instance._fulfillment_service_write = True
    instance.full_clean()
    instance.save(update_fields=update_fields)


def _audit(
    event_type, *, actor, shipment=None, fulfillment_order=None, warehouse=None, metadata=None
):
    return record_fulfillment_event(
        event_type=event_type,
        actor=actor,
        shipment=shipment,
        fulfillment_order=fulfillment_order or (shipment.fulfillment_order if shipment else None),
        warehouse=warehouse or (shipment.origin_warehouse if shipment else None),
        metadata=metadata,
    )


def _audit_stale_version(service):
    """Persist stale-version evidence after the business transaction rolls back."""

    @wraps(service)
    def wrapped(*args, **kwargs):
        try:
            return service(*args, **kwargs)
        except ShippingConcurrencyError:
            shipment_id = kwargs.get("shipment_id")
            shipment = (
                Shipment.objects.select_related("fulfillment_order", "origin_warehouse")
                .filter(pk=shipment_id)
                .first()
            )
            if shipment is not None:
                _audit(
                    FulfillmentAuditEvent.EventType.STALE_VERSION_REJECTED,
                    actor=kwargs.get("actor"),
                    shipment=shipment,
                    metadata={"operation": service.__name__, "shipment_id": shipment.pk},
                )
            raise

    return wrapped


@transaction.atomic
def create_shipment(
    *,
    fulfillment_order_id: int,
    actor,
    origin_warehouse,
    shipment_type: str,
    allow_partial_dispatch: bool = False,
    partial_dispatch_reason: str = "",
    **details,
) -> Shipment:
    _require_active_permission(actor, "shipping.create_shipment")
    fulfillment = (
        FulfillmentOrder.objects.select_for_update(of=("self",))
        .select_related("commercial_request", "reservation")
        .get(pk=fulfillment_order_id)
    )
    if fulfillment.status in {FulfillmentOrder.Status.CLOSED, FulfillmentOrder.Status.CANCELLED}:
        raise ValidationError("El fulfillment está cerrado o cancelado.")
    if origin_warehouse.pk not in visible_warehouses(actor).values_list("pk", flat=True):
        raise PermissionDenied("No puede crear un despacho en este almacén.")
    require_warehouse_access(actor, origin_warehouse, "OPERATE", lock=True)
    if allow_partial_dispatch:
        _require_active_permission(actor, "shipping.allow_partial_dispatch")
        if not partial_dispatch_reason.strip():
            raise ValidationError("Debe indicar el motivo del despacho parcial.")
    allowed_details = {
        "carrier_name",
        "carrier_document",
        "driver_name",
        "driver_document",
        "vehicle_plate",
        "tracking_reference",
        "invoice_reference",
        "dispatch_guide_reference",
    }
    shipment = Shipment(
        fulfillment_order=fulfillment,
        origin_warehouse=origin_warehouse,
        shipment_type=shipment_type,
        allow_partial_dispatch=allow_partial_dispatch,
        partial_dispatch_reason=partial_dispatch_reason.strip(),
        created_by=actor,
        updated_by=actor,
        **{key: value for key, value in details.items() if key in allowed_details},
    )
    shipment.full_clean()
    shipment.save(force_insert=True)
    _audit(FulfillmentAuditEvent.EventType.SHIPMENT_CREATED, actor=actor, shipment=shipment)
    return shipment


@_audit_stale_version
@transaction.atomic
def prepare_shipment_from_packages(
    *, shipment_id: int, package_ids, actor, expected_version: int
) -> ShipmentOperationResult:
    _require_active_permission(actor, "shipping.prepare_shipment")
    shipment = (
        Shipment.objects.select_for_update(of=("self",))
        .select_related("fulfillment_order", "origin_warehouse")
        .get(pk=shipment_id)
    )
    require_warehouse_access(actor, shipment.origin_warehouse, "OPERATE", lock=True)
    selected_ids = tuple(sorted({int(item) for item in package_ids}))
    if not selected_ids:
        raise ValidationError("Seleccione al menos un paquete sellado.")
    if shipment.status == Shipment.Status.READY:
        existing_ids = tuple(
            shipment.shipment_packages.order_by("package_id").values_list("package_id", flat=True)
        )
        if existing_ids == selected_ids:
            return ShipmentOperationResult(shipment=shipment, already_applied=True)
        raise ValidationError("El despacho READY está congelado con otros paquetes.")
    if shipment.status != Shipment.Status.DRAFT:
        raise ValidationError("Solo un despacho en borrador puede prepararse.")
    _check_version(shipment, expected_version)

    packages = list(
        Package.objects.select_for_update(of=("self",))
        .select_related("fulfillment_order", "origin_warehouse")
        .filter(pk__in=selected_ids)
        .order_by("pk")
    )
    if len(packages) != len(selected_ids):
        raise ValidationError("Uno o más paquetes no existen.")
    package_items = list(
        PackageItem.objects.select_for_update(of=("self",))
        .select_related(
            "package",
            "picking_line__reservation_allocation",
            "product",
            "batch",
            "serial_number",
        )
        .filter(package_id__in=selected_ids)
        .order_by("package_id", "pk")
    )
    if not package_items:
        raise ValidationError("Los paquetes seleccionados no contienen productos.")

    for package in packages:
        if package.fulfillment_order_id != shipment.fulfillment_order_id:
            raise ValidationError("Todos los paquetes deben pertenecer al mismo fulfillment.")
        if package.origin_warehouse_id != shipment.origin_warehouse_id:
            raise ValidationError("Todos los paquetes deben pertenecer al almacén de origen.")
        if package.status != Package.Status.SEALED:
            raise ValidationError("Todos los paquetes deben estar sellados.")
        if (
            ShipmentPackage.objects.filter(package=package)
            .exclude(shipment__status=Shipment.Status.CANCELLED_BEFORE_DISPATCH)
            .exists()
        ):
            raise ValidationError("Un paquete ya pertenece a otro despacho.")
        relation = ShipmentPackage(shipment=shipment, package=package)
        relation._shipping_service_write = True
        relation.full_clean()
        relation.save(force_insert=True)

    for item in package_items:
        if (
            ShipmentLine.objects.filter(package_item=item)
            .exclude(shipment__status=Shipment.Status.CANCELLED_BEFORE_DISPATCH)
            .exists()
        ):
            raise ValidationError("Un producto embalado ya pertenece a otro despacho activo.")
        picking_line = item.picking_line
        allocation = picking_line.reservation_allocation
        line = ShipmentLine(
            shipment=shipment,
            package_item=item,
            reservation_allocation=allocation,
            picking_line=picking_line,
            product=item.product,
            warehouse_id=allocation.warehouse_id,
            location_id=allocation.location_id,
            batch=item.batch,
            serial_number=item.serial_number,
            quality_status=allocation.quality_status,
            quantity=item.quantity,
        )
        line._shipping_service_write = True
        line.full_clean()
        line.save(force_insert=True)

    shipment.status = Shipment.Status.READY
    shipment.version += 1
    shipment.updated_by = actor
    _save_shipping(shipment)
    _audit(
        FulfillmentAuditEvent.EventType.SHIPMENT_READY,
        actor=actor,
        shipment=shipment,
        metadata={"package_count": len(packages), "line_count": len(package_items)},
    )
    return ShipmentOperationResult(shipment=shipment)


def _allocation_active_quantity(allocation, consumed_before: dict[int, Decimal]) -> Decimal:
    if allocation.status not in {
        StockReservationAllocation.Status.ACTIVE,
        StockReservationAllocation.Status.PARTIALLY_CONSUMED,
    }:
        return Decimal("0")
    return max(allocation.quantity - consumed_before.get(allocation.pk, Decimal("0")), Decimal("0"))


def _dispatch_locked(*, shipment_id: int, actor, expected_version: int) -> DispatchResult:
    _require_active_permission(actor, "shipping.dispatch_shipment")
    snapshot = Shipment.objects.select_related(
        "fulfillment_order__commercial_request", "fulfillment_order__reservation"
    ).get(pk=shipment_id)
    request = CommercialRequest.objects.select_for_update().get(
        pk=snapshot.fulfillment_order.commercial_request_id
    )
    reservation = StockReservation.objects.select_for_update().get(
        pk=snapshot.fulfillment_order.reservation_id
    )
    fulfillment = FulfillmentOrder.objects.select_for_update().get(pk=snapshot.fulfillment_order_id)
    shipment = (
        Shipment.objects.select_for_update(of=("self",))
        .select_related("origin_warehouse")
        .get(pk=shipment_id)
    )
    shipment.fulfillment_order = fulfillment
    fulfillment.commercial_request = request
    fulfillment.reservation = reservation
    require_warehouse_access(actor, shipment.origin_warehouse, "MANAGE", lock=True)

    if shipment.status == Shipment.Status.DISPATCHED:
        movement_id = (
            shipment.lines.exclude(stock_movement_line=None)
            .values_list("stock_movement_line__movement_id", flat=True)
            .first()
        )
        return DispatchResult(shipment=shipment, movement_id=movement_id, already_dispatched=True)
    if shipment.status != Shipment.Status.READY:
        raise ValidationError("Solo un Shipment READY puede despacharse.")
    _check_version(shipment, expected_version)

    picking_lists = list(
        PickingList.objects.select_for_update()
        .filter(fulfillment_order=fulfillment, warehouse=shipment.origin_warehouse)
        .order_by("pk")
    )
    picking_lines = list(
        PickingLine.objects.select_for_update(of=("self",))
        .select_related("reservation_allocation", "batch", "serial_number")
        .filter(picking_list__in=picking_lists)
        .order_by("pk")
    )
    packages = list(
        Package.objects.select_for_update()
        .filter(shipment_memberships__shipment=shipment)
        .order_by("pk")
    )
    package_items = list(
        PackageItem.objects.select_for_update(of=("self",))
        .select_related("picking_line")
        .filter(package__in=packages)
        .order_by("pk")
    )
    shipment_lines = list(
        ShipmentLine.objects.select_for_update(of=("self",))
        .select_related("package_item", "picking_line", "reservation_allocation__reservation_line")
        .filter(shipment=shipment)
        .order_by("pk")
    )
    if not shipment_lines or not packages:
        raise ValidationError("El despacho no está preparado con paquetes y líneas.")
    if any(package.status != Package.Status.SEALED for package in packages):
        raise ValidationError("Todos los paquetes deben permanecer sellados.")

    product_ids = sorted({line.product_id for line in shipment_lines})
    batch_ids = sorted({line.batch_id for line in shipment_lines if line.batch_id})
    serial_ids = sorted({line.serial_number_id for line in shipment_lines if line.serial_number_id})
    list(
        Product.objects.select_for_update(no_key=True).filter(pk__in=product_ids).order_by("pk")
    )
    batches = {
        item.pk: item
        for item in Batch.objects.select_for_update(no_key=True)
        .filter(pk__in=batch_ids)
        .order_by("pk")
    }
    serials = {
        item.pk: item
        for item in SerialNumber.objects.select_for_update(no_key=True)
        .filter(pk__in=serial_ids)
        .order_by("pk")
    }

    relevant_allocation_ids = sorted({line.reservation_allocation_id for line in shipment_lines})
    allocation_snapshot = list(
        StockReservationAllocation.objects.filter(
            pk__in=relevant_allocation_ids,
            reservation_line__reservation=reservation,
        )
        .order_by("pk")
        .values("pk", "stock_balance_id")
    )
    if len(allocation_snapshot) != len(relevant_allocation_ids):
        raise ValidationError("El despacho contiene una asignación ajena a la reserva.")
    relevant_balance_ids = sorted({item["stock_balance_id"] for item in allocation_snapshot})
    balances = list(
        StockBalance.objects.select_for_update(of=("self",))
        .select_related("product", "warehouse", "location", "batch", "serial_number")
        .filter(pk__in=relevant_balance_ids)
        .order_by(
            "product_id",
            "warehouse_id",
            "location_id",
            "batch_id",
            "serial_number_id",
            "quality_status",
            "pk",
        )
    )
    balances_by_id = {balance.pk: balance for balance in balances}
    if len(balances_by_id) != len(relevant_balance_ids):
        raise ValidationError("Uno o más saldos reservados ya no existen.")
    all_allocations = list(
        StockReservationAllocation.objects.select_for_update(of=("self",))
        .select_related("reservation_line", "stock_balance")
        .filter(reservation_line__reservation=reservation)
        .order_by("pk")
    )
    allocations_by_id = {allocation.pk: allocation for allocation in all_allocations}
    existing_consumptions = list(
        ReservationConsumption.objects.select_for_update()
        .filter(allocation__in=all_allocations)
        .order_by("allocation_id", "pk")
    )
    consumed_before: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    for consumption in existing_consumptions:
        consumed_before[consumption.allocation_id] += consumption.quantity

    dispatch_by_allocation: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    picking_by_id = {line.pk: line for line in picking_lines}
    items_by_id = {item.pk: item for item in package_items}
    for line in shipment_lines:
        allocation = allocations_by_id.get(line.reservation_allocation_id)
        picking = picking_by_id.get(line.picking_line_id)
        item = items_by_id.get(line.package_item_id)
        if allocation is None or picking is None or item is None:
            raise ValidationError("La preparación contiene relaciones fuera del fulfillment.")
        if allocation.reservation_line.reservation_id != reservation.pk:
            raise ValidationError("No puede consumirse una reserva ajena.")
        if picking.verified_quantity < item.quantity or picking.verified_quantity <= 0:
            raise ValidationError("No puede despacharse más de lo verificado.")
        if line.quantity != item.quantity:
            raise ValidationError("La cantidad preparada cambió después de READY.")
        if line.quality_status != QualityStatus.RELEASED:
            raise ValidationError("Solo calidad RELEASED puede despacharse.")
        if line.batch_id and (
            not batches[line.batch_id].is_active or batches[line.batch_id].is_expired
        ):
            raise ValidationError("Un lote inactivo o vencido no puede despacharse.")
        if line.serial_number_id and not serials[line.serial_number_id].is_active:
            raise ValidationError("Una serie inactiva no puede despacharse.")
        dispatch_by_allocation[allocation.pk] += line.quantity

    for allocation_id, quantity in dispatch_by_allocation.items():
        allocation = allocations_by_id[allocation_id]
        if quantity > _allocation_active_quantity(allocation, consumed_before):
            raise ValidationError("El despacho supera la cantidad reservada activa.")

    requested_total = sum(
        reservation.lines.values_list("requested_quantity_snapshot", flat=True), Decimal("0")
    )
    previously_consumed = sum(consumed_before.values(), Decimal("0"))
    dispatch_total = sum(dispatch_by_allocation.values(), Decimal("0"))
    is_partial = previously_consumed + dispatch_total < requested_total
    if is_partial:
        if not shipment.allow_partial_dispatch or not shipment.partial_dispatch_reason.strip():
            raise ValidationError("Este despacho parcial no está autorizado ni justificado.")
        _require_active_permission(actor, "shipping.allow_partial_dispatch")

    physical_result = post_reserved_dispatch(
        shipment=shipment,
        shipment_lines=shipment_lines,
        balances_by_id=balances_by_id,
        allocations_by_id=allocations_by_id,
        actor=actor,
    )

    running_reserved = {pk: balance.reserved_quantity for pk, balance in balances_by_id.items()}
    now = timezone.now()
    for line in shipment_lines:
        allocation = allocations_by_id[line.reservation_allocation_id]
        balance_id = allocation.stock_balance_id
        running_reserved[balance_id] -= line.quantity
        ledger = ReservationLedgerEntry(
            effective_at=now,
            reservation=reservation,
            reservation_line=allocation.reservation_line,
            allocation=allocation,
            stock_balance_id=balance_id,
            event_type=ReservationLedgerEntry.EventType.CONSUMED,
            quantity_delta=-line.quantity,
            reserved_balance_after=running_reserved[balance_id],
            actor=actor,
            reason=f"Consumo por {shipment.shipment_number}",
        )
        ledger._reservation_service_write = True
        ledger.full_clean()
        ledger.save(force_insert=True)
        consumption = ReservationConsumption(
            allocation=allocation,
            shipment_line=line,
            quantity=line.quantity,
            consumed_at=now,
            consumed_by=actor,
            reservation_ledger_entry=ledger,
        )
        consumption._dispatch_service_write = True
        consumption.full_clean()
        consumption.save(force_insert=True)
        line.stock_movement_line = physical_result.movement_lines_by_shipment_line[line.pk]
        line._shipping_service_write = True
        line.save(update_fields=["stock_movement_line"])

    for allocation in all_allocations:
        if allocation.pk in dispatch_by_allocation:
            recalculate_stock_reservation_allocation_status(allocation)
    reservation = recalculate_stock_reservation_status(reservation=reservation, actor=actor)
    for package in packages:
        package.status = Package.Status.DISPATCHED
        package.dispatched_at = now
        package.dispatched_by = actor
        package.version += 1
        package.updated_by = actor
        _save_fulfillment(package)

    shipment.status = Shipment.Status.DISPATCHED
    shipment.dispatched_at = now
    shipment.dispatched_by = actor
    shipment.version += 1
    shipment.updated_by = actor
    _save_shipping(shipment)

    fulfillment.status = (
        FulfillmentOrder.Status.DISPATCHED
        if reservation.status == StockReservation.Status.CONSUMED
        else FulfillmentOrder.Status.PARTIALLY_DISPATCHED
    )
    fulfillment.version += 1
    fulfillment.updated_by = actor
    _save_fulfillment(fulfillment)
    event_type = (
        FulfillmentAuditEvent.EventType.SHIPMENT_PARTIALLY_DISPATCHED
        if fulfillment.status == FulfillmentOrder.Status.PARTIALLY_DISPATCHED
        else FulfillmentAuditEvent.EventType.SHIPMENT_DISPATCHED
    )
    _audit(
        event_type,
        actor=actor,
        shipment=shipment,
        metadata={"movement_id": physical_result.movement.pk, "line_count": len(shipment_lines)},
    )
    _audit(
        FulfillmentAuditEvent.EventType.RESERVATION_CONSUMED,
        actor=actor,
        shipment=shipment,
        metadata={"reservation_id": reservation.pk, "consumption_count": len(shipment_lines)},
    )
    return DispatchResult(shipment=shipment, movement_id=physical_result.movement.pk)


def dispatch_shipment(*, shipment_id: int, actor, expected_version: int) -> DispatchResult:
    try:
        with transaction.atomic():
            return _dispatch_locked(
                shipment_id=shipment_id, actor=actor, expected_version=expected_version
            )
    except Exception as exc:
        shipment = (
            Shipment.objects.select_related("fulfillment_order", "origin_warehouse")
            .filter(pk=shipment_id)
            .first()
        )
        if shipment:
            _audit(
                FulfillmentAuditEvent.EventType.SHIPMENT_DISPATCH_REJECTED,
                actor=actor,
                shipment=shipment,
                metadata={"error_type": type(exc).__name__, "result": "rejected"},
            )
            if isinstance(exc, ShippingConcurrencyError):
                _audit(
                    FulfillmentAuditEvent.EventType.STALE_VERSION_REJECTED,
                    actor=actor,
                    shipment=shipment,
                    metadata={"operation": "dispatch_shipment", "shipment_id": shipment.pk},
                )
        raise


@_audit_stale_version
@transaction.atomic
def confirm_shipment_delivery(
    *,
    shipment_id: int,
    actor,
    expected_version: int,
    received_by_name: str,
    delivery_notes: str | None = None,
) -> ShipmentOperationResult:
    _require_active_permission(actor, "shipping.confirm_delivery")
    snapshot = Shipment.objects.select_related("fulfillment_order__reservation").get(pk=shipment_id)
    reservation = StockReservation.objects.select_for_update().get(
        pk=snapshot.fulfillment_order.reservation_id
    )
    fulfillment = FulfillmentOrder.objects.select_for_update().get(pk=snapshot.fulfillment_order_id)
    shipment = (
        Shipment.objects.select_for_update(of=("self",))
        .select_related("origin_warehouse")
        .get(pk=shipment_id)
    )
    require_warehouse_access(actor, shipment.origin_warehouse, "MANAGE", lock=True)
    if shipment.status == Shipment.Status.DELIVERED:
        return ShipmentOperationResult(shipment=shipment, already_applied=True)
    if shipment.status != Shipment.Status.DISPATCHED:
        raise ValidationError("Solo un despacho confirmado puede marcarse como entregado.")
    _check_version(shipment, expected_version)
    if not received_by_name.strip():
        raise ValidationError("Debe registrar el nombre de quien recibió.")
    now = timezone.now()
    shipment.status = Shipment.Status.DELIVERED
    shipment.delivered_at = now
    shipment.delivered_by = actor
    shipment.received_by_name = received_by_name.strip()
    shipment.delivery_notes = (delivery_notes or "").strip()
    shipment.version += 1
    shipment.updated_by = actor
    _save_shipping(shipment)

    remaining = Shipment.objects.filter(fulfillment_order=fulfillment).exclude(
        status__in=(Shipment.Status.DELIVERED, Shipment.Status.CANCELLED_BEFORE_DISPATCH)
    )
    fully_delivered = not remaining.exists() and reservation.status in {
        StockReservation.Status.CONSUMED,
        StockReservation.Status.RELEASED,
        StockReservation.Status.CANCELLED,
        StockReservation.Status.EXPIRED,
    }
    fulfillment.status = (
        FulfillmentOrder.Status.DELIVERED
        if fully_delivered
        else FulfillmentOrder.Status.PARTIALLY_DELIVERED
    )
    fulfillment.version += 1
    fulfillment.updated_by = actor
    _save_fulfillment(fulfillment)
    _audit(FulfillmentAuditEvent.EventType.DELIVERY_CONFIRMED, actor=actor, shipment=shipment)
    return ShipmentOperationResult(shipment=shipment)


@transaction.atomic
def add_delivery_evidence(
    *, shipment_id: int, actor, evidence_type: str, file=None, reference_text="", notes=""
) -> DeliveryEvidence:
    _require_active_permission(actor, "shipping.upload_delivery_evidence")
    shipment = (
        Shipment.objects.select_for_update(of=("self",))
        .select_related("origin_warehouse")
        .get(pk=shipment_id)
    )
    require_warehouse_access(actor, shipment.origin_warehouse, "MANAGE", lock=True)
    if shipment.status not in {Shipment.Status.DISPATCHED, Shipment.Status.DELIVERED}:
        raise ValidationError("La evidencia corresponde a un despacho confirmado.")
    evidence = DeliveryEvidence(
        shipment=shipment,
        evidence_type=evidence_type,
        file=file,
        reference_text=reference_text.strip(),
        notes=notes.strip(),
        uploaded_by=actor,
    )
    evidence._shipping_service_write = True
    evidence.full_clean()
    evidence.save(force_insert=True)
    _audit(
        FulfillmentAuditEvent.EventType.DELIVERY_EVIDENCE_UPLOADED,
        actor=actor,
        shipment=shipment,
        metadata={"evidence_id": evidence.pk, "evidence_type": evidence.evidence_type},
    )
    return evidence
