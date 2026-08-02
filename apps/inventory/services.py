from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit.models import InventoryAuditEvent
from apps.audit.services import record_inventory_event
from apps.catalog.models import Product

from .models import StockBalance, StockLedgerEntry, StockMovement, StockMovementLine

BalanceKey = tuple[int, int, int | None]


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


def _authorize_movement_type(movement: StockMovement, actor) -> None:
    _require_active_actor(actor, "inventory.post_stock_movement")
    if movement.movement_type in {
        StockMovement.MovementType.ADJUSTMENT_IN,
        StockMovement.MovementType.ADJUSTMENT_OUT,
    } and not actor.has_perm("inventory.perform_stock_adjustment"):
        raise PermissionDenied("No tienes permiso para realizar ajustes de inventario.")


def _key(product_id: int, warehouse_id: int, location_id: int | None) -> BalanceKey:
    return product_id, warehouse_id, location_id


def _sort_key(key: BalanceKey) -> tuple[int, int, int]:
    return key[0], key[1], key[2] or 0


def _ledger_specs(lines: list[StockMovementLine]) -> list[LedgerSpec]:
    specs: list[LedgerSpec] = []
    for line in lines:
        if line.source_warehouse_id:
            specs.append(
                LedgerSpec(
                    line=line,
                    side=StockLedgerEntry.EntrySide.SOURCE,
                    key=_key(line.product_id, line.source_warehouse_id, line.source_location_id),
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
            line.quantity,
            line.source_warehouse_id,
            line.source_location_id,
            line.destination_warehouse_id,
            line.destination_location_id,
        ) != (
            original.product_id,
            original.quantity,
            original.destination_warehouse_id,
            original.destination_location_id,
            original.source_warehouse_id,
            original.source_location_id,
        ):
            raise ValidationError("Las líneas de reversión deben invertir exactamente el original.")


def _validate_lines(
    movement: StockMovement, lines: list[StockMovementLine], *, allow_reversal: bool
) -> list[LedgerSpec]:
    if not lines:
        raise ValidationError("El movimiento debe contener al menos una línea.")
    if movement.movement_type == StockMovement.MovementType.REVERSAL:
        if not allow_reversal:
            raise ValidationError("Las reversiones solo pueden generarse mediante el servicio.")
        _validate_reversal_lines(movement, lines)
    for line in lines:
        line.full_clean()
    return _ledger_specs(lines)


def _ensure_and_lock_balances(keys: list[BalanceKey]) -> dict[BalanceKey, StockBalance]:
    product_ids = sorted({key[0] for key in keys})
    list(Product.objects.select_for_update().filter(pk__in=product_ids).order_by("pk"))
    for product_id, warehouse_id, location_id in keys:
        try:
            with transaction.atomic():
                StockBalance.objects.get_or_create(
                    product_id=product_id,
                    warehouse_id=warehouse_id,
                    location_id=location_id,
                )
        except IntegrityError:
            if not StockBalance.objects.filter(
                product_id=product_id,
                warehouse_id=warehouse_id,
                location_id=location_id,
            ).exists():
                raise
    locked: dict[BalanceKey, StockBalance] = {}
    for key in keys:
        balance = StockBalance.objects.select_for_update().get(
            product_id=key[0], warehouse_id=key[1], location_id=key[2]
        )
        locked[key] = balance
    return locked


def _post_locked(movement_id: int, actor, *, allow_reversal: bool = False) -> PostingResult:
    movement = StockMovement.objects.select_for_update().get(pk=movement_id)
    if movement.status == StockMovement.Status.POSTED:
        return PostingResult(movement=movement, already_posted=True)
    if movement.status == StockMovement.Status.REVERSED:
        raise ValidationError("Un movimiento revertido no puede volver a publicarse.")
    _authorize_movement_type(movement, actor)
    if movement.movement_type == StockMovement.MovementType.REVERSAL and not allow_reversal:
        raise ValidationError("Las reversiones solo pueden generarse mediante el servicio.")
    movement.full_clean()
    lines = list(
        movement.lines.select_related(
            "product__category",
            "product__stock_uom",
            "source_warehouse",
            "source_location",
            "destination_warehouse",
            "destination_location",
        ).order_by("line_number", "pk")
    )
    specs = _validate_lines(movement, lines, allow_reversal=allow_reversal)
    keys = sorted({spec.key for spec in specs}, key=_sort_key)
    balances = _ensure_and_lock_balances(keys)
    deltas: dict[BalanceKey, Decimal] = defaultdict(lambda: Decimal("0"))
    for spec in specs:
        deltas[spec.key] += spec.delta
    final_quantities: dict[BalanceKey, Decimal] = {}
    for key in keys:
        balance = balances[key]
        final = balance.physical_quantity + deltas[key]
        if final < 0 or final - balance.reserved_quantity - balance.blocked_quantity < 0:
            raise ValidationError("Stock insuficiente para completar la salida.")
        final_quantities[key] = final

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
            quantity_delta=spec.delta,
            balance_after=running[spec.key],
            actor=actor,
        )
        entry._inventory_service_write = True
        entry.full_clean()
        entry.save(force_insert=True)
    for key in keys:
        StockBalance.objects.filter(pk=balances[key].pk).update(
            physical_quantity=final_quantities[key], updated_at=now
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


def reverse_stock_movement(movement: StockMovement | int, actor, reason: str) -> StockMovement:
    movement_id = movement.pk if isinstance(movement, StockMovement) else movement
    reason = reason.strip()
    try:
        with transaction.atomic():
            _require_active_actor(actor, "inventory.reverse_stock_movement")
            original = StockMovement.objects.select_for_update().get(pk=movement_id)
            if original.movement_type == StockMovement.MovementType.REVERSAL:
                raise ValidationError("No se puede revertir una reversión.")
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
                    quantity=source.quantity,
                    source_warehouse=source.destination_warehouse,
                    source_location=source.destination_location,
                    destination_warehouse=source.source_warehouse,
                    destination_location=source.source_location,
                    notes=f"Inversión de línea {source.line_number}",
                )
                line.full_clean()
                line.save()
            result = _post_locked(reversal.pk, actor, allow_reversal=True)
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
