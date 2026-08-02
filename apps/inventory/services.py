from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit.models import InventoryAuditEvent
from apps.audit.services import record_inventory_event
from apps.catalog.models import Product
from apps.traceability.models import Batch, QualityStatus, SerialNumber
from apps.warehouses.policies import require_warehouse_access

from .models import StockBalance, StockLedgerEntry, StockMovement, StockMovementLine

BalanceKey = tuple[int, int, int | None, int | None, int | None, str]


@dataclass(frozen=True)
class PostingResult:
    movement: StockMovement
    already_posted: bool


@dataclass(frozen=True)
class LedgerSpec:
    line: StockMovementLine
    side: str
    key: BalanceKey
    delta: Decimal


def _require_active_actor(actor, permission: str) -> None:
    if not actor or not actor.pk or not actor.is_active:
        raise PermissionDenied("El actor debe ser un usuario activo.")
    if not actor.has_perm(permission):
        raise PermissionDenied("No tienes permiso para realizar esta operación.")


def _authorize_movement_type(movement: StockMovement, actor, *, allow_quality_change: bool) -> None:
    is_quality_reversal = bool(
        movement.movement_type == StockMovement.MovementType.REVERSAL
        and movement.reverses_id
        and movement.reverses.movement_type == StockMovement.MovementType.QUALITY_CHANGE
    )
    if movement.movement_type == StockMovement.MovementType.QUALITY_CHANGE:
        if not allow_quality_change:
            raise ValidationError(
                "Los cambios de calidad solo pueden publicarse mediante el servicio de calidad."
            )
        _require_active_actor(actor, "traceability.post_quality_inspection")
        return
    if is_quality_reversal:
        if not allow_quality_change:
            raise ValidationError(
                "Los cambios de calidad solo pueden revertirse mediante el servicio de calidad."
            )
        _require_active_actor(actor, "traceability.reverse_quality_inspection")
        return
    _require_active_actor(actor, "inventory.post_stock_movement")
    if movement.movement_type in {
        StockMovement.MovementType.ADJUSTMENT_IN,
        StockMovement.MovementType.ADJUSTMENT_OUT,
    } and not actor.has_perm("inventory.perform_stock_adjustment"):
        raise PermissionDenied("No tienes permiso para realizar ajustes de inventario.")


def _require_movement_warehouse_access(movement, lines, actor, *, lock: bool) -> None:
    is_quality_operation = movement.movement_type == StockMovement.MovementType.QUALITY_CHANGE or (
        movement.movement_type == StockMovement.MovementType.REVERSAL
        and movement.reverses_id
        and movement.reverses.movement_type == StockMovement.MovementType.QUALITY_CHANGE
    )
    minimum_level = (
        "MANAGE"
        if not is_quality_operation
        and movement.movement_type
        in {
            StockMovement.MovementType.ADJUSTMENT_IN,
            StockMovement.MovementType.ADJUSTMENT_OUT,
            StockMovement.MovementType.REVERSAL,
        }
        else "OPERATE"
    )
    warehouses = {
        warehouse.pk: warehouse
        for line in lines
        for warehouse in (line.source_warehouse, line.destination_warehouse)
        if warehouse is not None
    }
    for warehouse_id in sorted(warehouses):
        require_warehouse_access(
            actor,
            warehouses[warehouse_id],
            minimum_level,
            lock=lock,
        )


def _key(
    product_id: int,
    warehouse_id: int,
    location_id: int | None,
    batch_id: int | None,
    serial_number_id: int | None,
    quality_status: str,
) -> BalanceKey:
    return (
        product_id,
        warehouse_id,
        location_id,
        batch_id,
        serial_number_id,
        quality_status,
    )


def _sort_key(key: BalanceKey) -> tuple[int, int, int, int, int, str]:
    return key[0], key[1], key[2] or 0, key[3] or 0, key[4] or 0, key[5]


def _ledger_specs(lines: list[StockMovementLine]) -> list[LedgerSpec]:
    specs: list[LedgerSpec] = []
    for line in lines:
        if line.source_warehouse_id:
            specs.append(
                LedgerSpec(
                    line=line,
                    side=StockLedgerEntry.EntrySide.SOURCE,
                    key=_key(
                        line.product_id,
                        line.source_warehouse_id,
                        line.source_location_id,
                        line.batch_id,
                        line.serial_number_id,
                        line.source_quality_status,
                    ),
                    delta=-line.quantity,
                )
            )
        if line.destination_warehouse_id:
            specs.append(
                LedgerSpec(
                    line=line,
                    side=StockLedgerEntry.EntrySide.DESTINATION,
                    key=_key(
                        line.product_id,
                        line.destination_warehouse_id,
                        line.destination_location_id,
                        line.batch_id,
                        line.serial_number_id,
                        line.destination_quality_status,
                    ),
                    delta=line.quantity,
                )
            )
    return specs


def _validate_reversal_lines(movement: StockMovement, lines: list[StockMovementLine]) -> None:
    original_lines = {
        line.line_number: line
        for line in movement.reverses.lines.select_related(
            "product",
            "batch",
            "serial_number",
            "source_warehouse",
            "source_location",
            "destination_warehouse",
            "destination_location",
        )
    }
    if len(original_lines) != len(lines):
        raise ValidationError("La reversión no coincide con las líneas del movimiento original.")
    for line in lines:
        original = original_lines.get(line.line_number)
        if not original or (
            line.product_id,
            line.batch_id,
            line.serial_number_id,
            line.quantity,
            line.source_warehouse_id,
            line.source_location_id,
            line.source_quality_status,
            line.destination_warehouse_id,
            line.destination_location_id,
            line.destination_quality_status,
        ) != (
            original.product_id,
            original.batch_id,
            original.serial_number_id,
            original.quantity,
            original.destination_warehouse_id,
            original.destination_location_id,
            original.destination_quality_status,
            original.source_warehouse_id,
            original.source_location_id,
            original.source_quality_status,
        ):
            raise ValidationError("Las líneas de reversión deben invertir exactamente el original.")


def _validate_lines(
    movement: StockMovement,
    lines: list[StockMovementLine],
    *,
    allow_reversal: bool,
    allow_quality_change: bool,
) -> list[LedgerSpec]:
    if not lines:
        raise ValidationError("El movimiento debe contener al menos una línea.")
    if movement.movement_type == StockMovement.MovementType.REVERSAL:
        if not allow_reversal:
            raise ValidationError("Las reversiones solo pueden generarse mediante el servicio.")
        _validate_reversal_lines(movement, lines)
    if (
        movement.movement_type == StockMovement.MovementType.QUALITY_CHANGE
        and not allow_quality_change
    ):
        raise ValidationError(
            "Los cambios de calidad solo pueden generarse mediante el servicio de calidad."
        )
    for line in lines:
        original_quality = (
            line.source_quality_status,
            line.destination_quality_status,
        )
        line.full_clean()
        if original_quality != (
            line.source_quality_status,
            line.destination_quality_status,
        ):
            line.save(
                update_fields=(
                    "source_quality_status",
                    "destination_quality_status",
                )
            )
    return _ledger_specs(lines)


def _ensure_and_lock_balances(keys: list[BalanceKey]) -> dict[BalanceKey, StockBalance]:
    product_ids = sorted({key[0] for key in keys})
    batch_ids = sorted({key[3] for key in keys if key[3]})
    serial_ids = sorted({key[4] for key in keys if key[4]})
    list(
        Product.objects.select_for_update(no_key=True).filter(pk__in=product_ids).order_by("pk")
    )
    list(Batch.objects.select_for_update(no_key=True).filter(pk__in=batch_ids).order_by("pk"))
    list(
        SerialNumber.objects.select_for_update(no_key=True)
        .filter(pk__in=serial_ids)
        .order_by("pk")
    )

    for key in keys:
        lookup = {
            "product_id": key[0],
            "warehouse_id": key[1],
            "location_id": key[2],
            "batch_id": key[3],
            "serial_number_id": key[4],
            "quality_status": key[5],
        }
        try:
            with transaction.atomic():
                StockBalance.objects.get_or_create(**lookup)
        except IntegrityError:
            if not StockBalance.objects.filter(**lookup).exists():
                raise

    if serial_ids:
        list(
            StockBalance.objects.select_for_update()
            .filter(serial_number_id__in=serial_ids)
            .order_by(
                "serial_number_id",
                "product_id",
                "warehouse_id",
                "location_id",
                "quality_status",
                "pk",
            )
        )

    locked: dict[BalanceKey, StockBalance] = {}
    for key in keys:
        balance = StockBalance.objects.select_for_update().get(
            product_id=key[0],
            warehouse_id=key[1],
            location_id=key[2],
            batch_id=key[3],
            serial_number_id=key[4],
            quality_status=key[5],
        )
        locked[key] = balance
    return locked


def _post_locked(
    movement_id: int,
    actor,
    *,
    allow_reversal: bool = False,
    allow_quality_change: bool = False,
) -> PostingResult:
    movement = StockMovement.objects.select_for_update().get(pk=movement_id)
    if movement.status == StockMovement.Status.POSTED:
        return PostingResult(movement=movement, already_posted=True)
    if movement.status == StockMovement.Status.REVERSED:
        raise ValidationError("Un movimiento revertido no puede volver a publicarse.")
    _authorize_movement_type(movement, actor, allow_quality_change=allow_quality_change)
    if movement.movement_type == StockMovement.MovementType.REVERSAL and not allow_reversal:
        raise ValidationError("Las reversiones solo pueden generarse mediante el servicio.")
    movement.full_clean()
    lines = list(
        movement.lines.select_related(
            "product__category",
            "product__stock_uom",
            "batch",
            "serial_number",
            "source_warehouse",
            "source_location",
            "destination_warehouse",
            "destination_location",
        ).order_by("line_number", "pk")
    )
    _require_movement_warehouse_access(movement, lines, actor, lock=True)
    specs = _validate_lines(
        movement,
        lines,
        allow_reversal=allow_reversal,
        allow_quality_change=allow_quality_change,
    )
    keys = sorted({spec.key for spec in specs}, key=_sort_key)
    balances = _ensure_and_lock_balances(keys)
    deltas: dict[BalanceKey, Decimal] = defaultdict(lambda: Decimal("0"))
    for spec in specs:
        deltas[spec.key] += spec.delta

    final_quantities: dict[BalanceKey, Decimal] = {}
    for key in keys:
        balance = balances[key]
        final = balance.physical_quantity + deltas[key]
        if final < 0:
            raise ValidationError("Stock insuficiente para completar la salida.")
        final_blocked = Decimal("0") if key[5] == QualityStatus.RELEASED else final
        if final < balance.reserved_quantity + final_blocked:
            raise ValidationError(
                "La operación afectaría stock reservado. Libera o consume la reserva antes de "
                "mover estas unidades. El stock no reservado es insuficiente."
            )
        final_quantities[key] = final

    serial_deltas: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    for key, delta in deltas.items():
        if key[4]:
            serial_deltas[key[4]] += delta
    for serial_id, delta in serial_deltas.items():
        current = sum(
            StockBalance.objects.filter(serial_number_id=serial_id).values_list(
                "physical_quantity", flat=True
            ),
            Decimal("0"),
        )
        final_total = current + delta
        if final_total < 0 or final_total > 1:
            raise ValidationError(
                "Una serie puede tener como máximo una unidad física en una sola ubicación."
            )

    now = timezone.now()
    running = {key: balances[key].physical_quantity for key in keys}
    for spec in specs:
        running[spec.key] += spec.delta
        entry = StockLedgerEntry(
            effective_at=now,
            movement=movement,
            movement_line=spec.line,
            entry_side=spec.side,
            product_id=spec.key[0],
            warehouse_id=spec.key[1],
            location_id=spec.key[2],
            batch_id=spec.key[3],
            serial_number_id=spec.key[4],
            quality_status=spec.key[5],
            quantity_delta=spec.delta,
            balance_after=running[spec.key],
            actor=actor,
        )
        entry._inventory_service_write = True
        entry.full_clean()
        entry.save(force_insert=True)
    for key in keys:
        final = final_quantities[key]
        blocked = Decimal("0") if key[5] == QualityStatus.RELEASED else final
        StockBalance.objects.filter(pk=balances[key].pk).update(
            physical_quantity=final,
            blocked_quantity=blocked,
            updated_at=now,
        )
    StockMovement.objects.filter(pk=movement.pk).update(
        status=StockMovement.Status.POSTED,
        effective_at=now,
        posted_at=now,
        posted_by=actor,
        updated_by=actor,
        updated_at=now,
    )
    movement.refresh_from_db()
    record_inventory_event(
        InventoryAuditEvent.EventType.MOVEMENT_POSTED,
        movement=movement,
        actor=actor,
        metadata={"movement_type": movement.movement_type, "line_count": len(lines)},
    )
    return PostingResult(movement=movement, already_posted=False)


def post_stock_movement(movement: StockMovement | int, actor) -> PostingResult:
    movement_id = movement.pk if isinstance(movement, StockMovement) else movement
    try:
        with transaction.atomic():
            return _post_locked(movement_id, actor)
    except Exception as exc:
        persisted = StockMovement.objects.filter(pk=movement_id).first()
        if persisted:
            record_inventory_event(
                InventoryAuditEvent.EventType.POSTING_REJECTED,
                movement=persisted,
                actor=actor,
                metadata={"error_type": type(exc).__name__, "result": "rejected"},
            )
        raise


def post_quality_change_movement(movement: StockMovement | int, actor) -> PostingResult:
    movement_id = movement.pk if isinstance(movement, StockMovement) else movement
    try:
        with transaction.atomic():
            return _post_locked(movement_id, actor, allow_quality_change=True)
    except Exception as exc:
        persisted = StockMovement.objects.filter(pk=movement_id).first()
        if persisted:
            record_inventory_event(
                InventoryAuditEvent.EventType.POSTING_REJECTED,
                movement=persisted,
                actor=actor,
                metadata={"error_type": type(exc).__name__, "result": "rejected"},
            )
        raise


def save_stock_movement_draft(*, form, formset, actor) -> StockMovement:
    _require_active_actor(actor, "inventory.create_stock_movement")
    with transaction.atomic():
        if form.instance.pk:
            movement = StockMovement.objects.select_for_update().get(pk=form.instance.pk)
            if movement.status != StockMovement.Status.DRAFT:
                raise ValidationError("Los movimientos publicados no pueden editarse.")
            for field in form._meta.fields:
                setattr(movement, field, form.cleaned_data[field])
            event_type = InventoryAuditEvent.EventType.MOVEMENT_UPDATED
        else:
            movement = form.save(commit=False)
            movement.created_by = actor
            event_type = InventoryAuditEvent.EventType.MOVEMENT_CREATED
        if movement.movement_type in {
            StockMovement.MovementType.ADJUSTMENT_IN,
            StockMovement.MovementType.ADJUSTMENT_OUT,
        } and not actor.has_perm("inventory.perform_stock_adjustment"):
            raise PermissionDenied("No tienes permiso para crear ajustes de inventario.")
        if movement.movement_type == StockMovement.MovementType.QUALITY_CHANGE:
            raise ValidationError("El cambio de calidad no puede crearse manualmente.")
        movement.updated_by = actor
        movement.full_clean()
        movement.save()
        formset.instance = movement
        lines = formset.save(commit=False)
        for deleted in formset.deleted_objects:
            deleted.delete()
        for line in lines:
            line.movement = movement
            line.full_clean()
            line.save()
        persisted_lines = list(
            movement.lines.select_related("source_warehouse", "destination_warehouse").order_by(
                "pk"
            )
        )
        _require_movement_warehouse_access(movement, persisted_lines, actor, lock=True)
        record_inventory_event(
            event_type,
            movement=movement,
            actor=actor,
            metadata={
                "movement_type": movement.movement_type,
                "line_count": movement.lines.count(),
            },
        )
        return movement


def _reverse_stock_movement(
    movement: StockMovement | int,
    actor,
    reason: str,
    *,
    allow_quality_change: bool,
) -> StockMovement:
    movement_id = movement.pk if isinstance(movement, StockMovement) else movement
    reason = reason.strip()
    try:
        with transaction.atomic():
            permission = (
                "traceability.reverse_quality_inspection"
                if allow_quality_change
                else "inventory.reverse_stock_movement"
            )
            _require_active_actor(actor, permission)
            original = StockMovement.objects.select_for_update().get(pk=movement_id)
            if original.lines.filter(shipment_lines__isnull=False).exists():
                raise ValidationError(
                    "Los movimientos de despacho reservado no admiten reversión ordinaria; "
                    "una devolución debe ingresar mediante un flujo explícito posterior."
                )
            if original.movement_type == StockMovement.MovementType.REVERSAL:
                raise ValidationError("No se puede revertir una reversión.")
            if (
                original.movement_type == StockMovement.MovementType.QUALITY_CHANGE
                and not allow_quality_change
            ):
                raise ValidationError(
                    "Los cambios de calidad solo pueden revertirse desde su inspección."
                )
            if original.status != StockMovement.Status.POSTED:
                raise ValidationError("Solo un movimiento publicado puede revertirse.")
            if not reason:
                raise ValidationError("La reversión requiere un motivo.")
            if StockMovement.objects.filter(reverses=original).exists():
                raise ValidationError("El movimiento ya tiene una reversión.")
            reversal = StockMovement(
                movement_type=StockMovement.MovementType.REVERSAL,
                reason=reason,
                notes=f"Reversión automática de {original.display_id}",
                reverses=original,
                created_by=actor,
                updated_by=actor,
            )
            reversal._service_reversal = True
            reversal.full_clean()
            reversal.save()
            original_lines = original.lines.select_related(
                "product",
                "batch",
                "serial_number",
                "source_warehouse",
                "source_location",
                "destination_warehouse",
                "destination_location",
            ).order_by("line_number")
            for source in original_lines:
                line = StockMovementLine(
                    movement=reversal,
                    line_number=source.line_number,
                    product=source.product,
                    batch=source.batch,
                    serial_number=source.serial_number,
                    quantity=source.quantity,
                    source_warehouse=source.destination_warehouse,
                    source_location=source.destination_location,
                    source_quality_status=source.destination_quality_status,
                    destination_warehouse=source.source_warehouse,
                    destination_location=source.source_location,
                    destination_quality_status=source.source_quality_status,
                    notes=f"Inversión de línea {source.line_number}",
                )
                line.full_clean()
                line.save()
            result = _post_locked(
                reversal.pk,
                actor,
                allow_reversal=True,
                allow_quality_change=allow_quality_change,
            )
            now = timezone.now()
            StockMovement.objects.filter(pk=original.pk).update(
                status=StockMovement.Status.REVERSED,
                reversed_at=now,
                reversed_by=actor,
                updated_by=actor,
                updated_at=now,
            )
            original.refresh_from_db()
            record_inventory_event(
                InventoryAuditEvent.EventType.MOVEMENT_REVERSED,
                movement=original,
                actor=actor,
                metadata={"reversal_id": result.movement.pk, "reason": reason[:200]},
            )
            return result.movement
    except Exception as exc:
        persisted = StockMovement.objects.filter(pk=movement_id).first()
        if persisted:
            record_inventory_event(
                InventoryAuditEvent.EventType.REVERSAL_REJECTED,
                movement=persisted,
                actor=actor,
                metadata={"error_type": type(exc).__name__, "result": "rejected"},
            )
        raise


def reverse_stock_movement(movement: StockMovement | int, actor, reason: str) -> StockMovement:
    return _reverse_stock_movement(movement, actor, reason, allow_quality_change=False)


def reverse_quality_movement(movement: StockMovement | int, actor, reason: str) -> StockMovement:
    return _reverse_stock_movement(movement, actor, reason, allow_quality_change=True)
