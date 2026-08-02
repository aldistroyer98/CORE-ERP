from dataclasses import dataclass
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from apps.audit.models import TraceabilityAuditEvent
from apps.audit.services import record_traceability_event
from apps.catalog.models import Product
from apps.inventory.models import StockBalance, StockMovement, StockMovementLine
from apps.inventory.services import post_quality_change_movement, reverse_quality_movement
from apps.warehouses.models import WarehouseUserAccess
from apps.warehouses.policies import require_warehouse_access

from .models import Batch, QualityInspection, SerialNumber


def _require_active_actor(actor, permission: str) -> None:
    if not actor or not actor.pk or not actor.is_active:
        raise PermissionDenied("El actor debe ser un usuario activo.")
    if not actor.has_perm(permission):
        raise PermissionDenied("No tienes permiso para realizar esta operación.")


def _identity_event(instance, *, created: bool) -> str:
    if isinstance(instance, Batch):
        return (
            TraceabilityAuditEvent.EventType.BATCH_CREATED
            if created
            else TraceabilityAuditEvent.EventType.BATCH_UPDATED
        )
    return (
        TraceabilityAuditEvent.EventType.SERIAL_CREATED
        if created
        else TraceabilityAuditEvent.EventType.SERIAL_UPDATED
    )


@transaction.atomic
def save_traceable_identity(*, form, actor):
    instance = form.instance
    permission = (
        "traceability.manage_batches"
        if isinstance(instance, Batch)
        else "traceability.manage_serial_numbers"
    )
    _require_active_actor(actor, permission)
    created = not instance.pk
    if not created:
        model = type(instance)
        locked = model.objects.select_for_update().get(pk=instance.pk)
        for field in form._meta.fields:
            setattr(locked, field, form.cleaned_data[field])
        instance = locked
    else:
        instance = form.save(commit=False)
        instance.created_by = actor
    instance.updated_by = actor
    instance.full_clean()
    instance.save()
    record_traceability_event(
        _identity_event(instance, created=created),
        actor=actor,
        batch=instance if isinstance(instance, Batch) else None,
        serial_number=instance if isinstance(instance, SerialNumber) else None,
        metadata={"result": "created" if created else "updated"},
    )
    return instance


@transaction.atomic
def set_traceable_identity_active(*, model, pk: int, active: bool, actor):
    permission = (
        "traceability.manage_batches" if model is Batch else "traceability.manage_serial_numbers"
    )
    _require_active_actor(actor, permission)
    instance = model.objects.select_for_update().get(pk=pk)
    instance.is_active = active
    instance.updated_by = actor
    instance.full_clean()
    instance.save()
    if not active:
        event_type = (
            TraceabilityAuditEvent.EventType.BATCH_DEACTIVATED
            if model is Batch
            else TraceabilityAuditEvent.EventType.SERIAL_DEACTIVATED
        )
        record_traceability_event(
            event_type,
            actor=actor,
            batch=instance if model is Batch else None,
            serial_number=instance if model is SerialNumber else None,
            metadata={"active": False},
        )
    else:
        record_traceability_event(
            _identity_event(instance, created=False),
            actor=actor,
            batch=instance if model is Batch else None,
            serial_number=instance if model is SerialNumber else None,
            metadata={"active": True},
        )
    return instance


@transaction.atomic
def save_quality_inspection_draft(*, form, actor) -> QualityInspection:
    _require_active_actor(actor, "traceability.create_quality_inspection")
    created = not form.instance.pk
    if created:
        inspection = form.save(commit=False)
        inspection.created_by = actor
    else:
        inspection = QualityInspection.objects.select_for_update().get(pk=form.instance.pk)
        if inspection.status != QualityInspection.Status.DRAFT:
            raise ValidationError("Las inspecciones publicadas no pueden editarse.")
        for field in form._meta.fields:
            setattr(inspection, field, form.cleaned_data[field])
    require_warehouse_access(
        actor,
        inspection.warehouse,
        WarehouseUserAccess.AccessLevel.OPERATE,
        lock=True,
    )
    inspection.updated_by = actor
    inspection.full_clean()
    inspection.save()
    record_traceability_event(
        (
            TraceabilityAuditEvent.EventType.INSPECTION_CREATED
            if created
            else TraceabilityAuditEvent.EventType.INSPECTION_UPDATED
        ),
        actor=actor,
        batch=inspection.batch,
        serial_number=inspection.serial_number,
        inspection=inspection,
        metadata={"decision": inspection.decision, "quantity": str(inspection.quantity)},
    )
    return inspection


@dataclass(frozen=True)
class QualityPostingResult:
    inspection: QualityInspection
    movement: StockMovement
    already_posted: bool


def _identity_product_id(inspection: QualityInspection) -> int:
    if inspection.batch_id:
        return Batch.objects.values_list("product_id", flat=True).get(pk=inspection.batch_id)
    return SerialNumber.objects.values_list("product_id", flat=True).get(
        pk=inspection.serial_number_id
    )


def _lock_identity(inspection: QualityInspection) -> Batch | SerialNumber:
    if inspection.batch_id:
        return Batch.objects.select_for_update().get(pk=inspection.batch_id)
    return SerialNumber.objects.select_for_update().get(pk=inspection.serial_number_id)


def post_quality_inspection(inspection: QualityInspection | int, actor) -> QualityPostingResult:
    inspection_id = inspection.pk if isinstance(inspection, QualityInspection) else inspection
    try:
        with transaction.atomic():
            _require_active_actor(actor, "traceability.post_quality_inspection")
            locked = QualityInspection.objects.select_for_update().get(pk=inspection_id)
            require_warehouse_access(
                actor,
                locked.warehouse,
                WarehouseUserAccess.AccessLevel.OPERATE,
                lock=True,
            )
            if locked.status == QualityInspection.Status.POSTED:
                return QualityPostingResult(locked, locked.generated_movement, True)
            if locked.status == QualityInspection.Status.REVERSED:
                raise ValidationError("Una inspección revertida no puede volver a publicarse.")
            Product.objects.select_for_update().get(pk=_identity_product_id(locked))
            identity = _lock_identity(locked)
            locked.full_clean()
            source_balance = (
                StockBalance.objects.select_for_update()
                .filter(
                    product=identity.product,
                    warehouse=locked.warehouse,
                    location=locked.location,
                    batch=locked.batch,
                    serial_number=locked.serial_number,
                    quality_status=locked.source_quality_status,
                )
                .order_by("pk")
                .first()
            )
            if not source_balance or source_balance.physical_quantity < locked.quantity:
                raise ValidationError("No existe stock suficiente en el estado de calidad origen.")
            if (
                locked.decision == QualityInspection.Decision.RELEASE
                and locked.batch_id
                and locked.batch.is_expired
            ):
                raise ValidationError("No se puede liberar un lote vencido.")
            movement = StockMovement(
                movement_type=StockMovement.MovementType.QUALITY_CHANGE,
                reason=locked.reason,
                notes=f"Generado por {locked.inspection_number}",
                created_by=actor,
                updated_by=actor,
            )
            movement._service_quality_change = True
            movement.full_clean()
            movement.save()
            line = StockMovementLine(
                movement=movement,
                line_number=1,
                product=identity.product,
                batch=locked.batch,
                serial_number=locked.serial_number,
                quantity=locked.quantity,
                source_warehouse=locked.warehouse,
                source_location=locked.location,
                source_quality_status=locked.source_quality_status,
                destination_warehouse=locked.warehouse,
                destination_location=locked.location,
                destination_quality_status=locked.target_quality_status,
                notes=f"Decisión {locked.get_decision_display()}",
            )
            line.full_clean()
            line.save()
            posting = post_quality_change_movement(movement, actor)
            now = timezone.now()
            QualityInspection.objects.filter(pk=locked.pk).update(
                status=QualityInspection.Status.POSTED,
                inspected_at=now,
                inspected_by=actor,
                posted_at=now,
                posted_by=actor,
                generated_movement=posting.movement,
                updated_by=actor,
                updated_at=now,
            )
            locked.refresh_from_db()
            record_traceability_event(
                TraceabilityAuditEvent.EventType.INSPECTION_POSTED,
                actor=actor,
                batch=locked.batch,
                serial_number=locked.serial_number,
                inspection=locked,
                metadata={"movement_id": posting.movement.pk, "decision": locked.decision},
            )
            return QualityPostingResult(locked, posting.movement, False)
    except Exception as exc:
        persisted = QualityInspection.objects.filter(pk=inspection_id).first()
        if persisted:
            record_traceability_event(
                TraceabilityAuditEvent.EventType.INSPECTION_REJECTED,
                actor=actor,
                batch=persisted.batch,
                serial_number=persisted.serial_number,
                inspection=persisted,
                metadata={"error_type": type(exc).__name__, "result": "rejected"},
            )
        raise


def reverse_quality_inspection(
    inspection: QualityInspection | int, actor, reason: str
) -> StockMovement:
    inspection_id = inspection.pk if isinstance(inspection, QualityInspection) else inspection
    reason = reason.strip()
    with transaction.atomic():
        _require_active_actor(actor, "traceability.reverse_quality_inspection")
        locked = QualityInspection.objects.select_for_update().get(pk=inspection_id)
        require_warehouse_access(
            actor,
            locked.warehouse,
            WarehouseUserAccess.AccessLevel.OPERATE,
            lock=True,
        )
        if locked.status == QualityInspection.Status.REVERSED:
            raise ValidationError("La inspección ya fue revertida.")
        if locked.status != QualityInspection.Status.POSTED or not locked.generated_movement_id:
            raise ValidationError("Solo una inspección publicada puede revertirse.")
        if not reason:
            raise ValidationError("La reversión requiere un motivo.")
        reversal = reverse_quality_movement(locked.generated_movement, actor, reason)
        now = timezone.now()
        QualityInspection.objects.filter(pk=locked.pk).update(
            status=QualityInspection.Status.REVERSED,
            updated_by=actor,
            updated_at=now,
        )
        locked.refresh_from_db()
        record_traceability_event(
            TraceabilityAuditEvent.EventType.INSPECTION_REVERSED,
            actor=actor,
            batch=locked.batch,
            serial_number=locked.serial_number,
            inspection=locked,
            metadata={"reversal_id": reversal.pk, "reason": reason[:200]},
        )
        return reversal


@dataclass(frozen=True)
class FefoAllocation:
    batch: Batch
    warehouse: object
    location: object | None
    available_quantity: Decimal
    suggested_quantity: Decimal
    expiry_date: object | None


@dataclass(frozen=True)
class FefoSuggestion:
    allocations: tuple[FefoAllocation, ...]
    requested_quantity: Decimal
    allocated_quantity: Decimal
    missing_quantity: Decimal


def suggest_fefo_allocation(
    *, product, quantity, warehouse, location=None, actor=None
) -> FefoSuggestion:
    if actor is not None:
        require_warehouse_access(
            actor,
            warehouse,
            WarehouseUserAccess.AccessLevel.VIEW,
        )
    if not product or product.tracking_mode != Product.TrackingMode.BATCH:
        raise ValidationError("FEFO requiere un producto controlado por lote.")
    quantity = Decimal(quantity)
    if quantity <= 0:
        raise ValidationError("La cantidad solicitada debe ser positiva.")
    if location and location.warehouse_id != warehouse.pk:
        raise ValidationError("La ubicación no pertenece al almacén indicado.")
    balances = (
        StockBalance.objects.allocatable()
        .filter(product=product, warehouse=warehouse, batch__isnull=False)
        .select_related("batch", "warehouse", "location")
        .fefo_ordered()
    )
    if location:
        balances = balances.filter(location=location)
    remaining = quantity
    allocations: list[FefoAllocation] = []
    for balance in balances:
        available = balance.allocatable_quantity
        suggested = min(available, remaining)
        if suggested <= 0:
            continue
        allocations.append(
            FefoAllocation(
                batch=balance.batch,
                warehouse=balance.warehouse,
                location=balance.location,
                available_quantity=available,
                suggested_quantity=suggested,
                expiry_date=balance.batch.expiry_date,
            )
        )
        remaining -= suggested
        if remaining <= 0:
            break
    allocated = quantity - remaining
    return FefoSuggestion(tuple(allocations), quantity, allocated, max(remaining, Decimal("0")))
