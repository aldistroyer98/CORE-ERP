from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib import admin
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import InventoryAuditEvent
from apps.audit.services import record_inventory_event
from apps.inventory.admin import (
    StockMovementAdmin,
    StockMovementLineAdmin,
    StockMovementLineInline,
)
from apps.inventory.forms import StockMovementLineFormSetFactory
from apps.inventory.models import (
    StockBalance,
    StockMovement,
    StockMovementLine,
)
from apps.inventory.services import (
    post_stock_movement,
    reverse_stock_movement,
    save_stock_movement_draft,
)

pytestmark = pytest.mark.django_db


def formset_payload(product, warehouse, *, total="1", quantity="1"):
    return {
        "lines-TOTAL_FORMS": total,
        "lines-INITIAL_FORMS": "0",
        "lines-MIN_NUM_FORMS": "0",
        "lines-MAX_NUM_FORMS": "1000",
        "lines-0-line_number": "1",
        "lines-0-product": str(product.pk),
        "lines-0-quantity": quantity,
        "lines-0-source_warehouse": "",
        "lines-0-source_location": "",
        "lines-0-destination_warehouse": str(warehouse.pk),
        "lines-0-destination_location": "",
        "lines-0-notes": "",
    }


def test_admin_only_allows_draft_changes_and_records_events(
    rf, inventory_actor, movement_factory, inventory_warehouse
):
    movement = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    line = movement.lines.get()
    request = rf.get("/admin/")
    request.user = inventory_actor
    inline = StockMovementLineInline(StockMovement, admin.site)
    movement_admin = StockMovementAdmin(StockMovement, admin.site)
    line_admin = StockMovementLineAdmin(StockMovementLine, admin.site)

    assert inline.has_add_permission(request, movement)
    assert inline.has_change_permission(request, movement)
    assert inline.has_delete_permission(request, movement)
    assert movement_admin.has_add_permission(request) is False
    assert movement_admin.has_change_permission(request) is True
    assert movement_admin.has_change_permission(request, movement)
    assert movement_admin.has_delete_permission(request, movement)
    assert line_admin.has_add_permission(request) is False
    assert line_admin.has_change_permission(request) is True
    assert line_admin.has_change_permission(request, line)
    assert line_admin.has_delete_permission(request, line)

    movement.notes = "Revisado desde Admin"
    movement_admin.save_model(request, movement, form=None, change=True)
    line.notes = "Línea revisada"
    line_admin.save_model(request, line, form=None, change=True)
    assert (
        InventoryAuditEvent.objects.filter(
            event_type=InventoryAuditEvent.EventType.MOVEMENT_UPDATED,
            movement=movement,
        ).count()
        == 2
    )

    StockMovement.objects.filter(pk=movement.pk).update(status=StockMovement.Status.POSTED)
    movement.refresh_from_db()
    assert inline.has_add_permission(request, movement) is False
    assert inline.has_change_permission(request, movement) is False
    assert inline.has_delete_permission(request, movement) is False
    assert movement_admin.has_change_permission(request, movement) is False
    assert movement_admin.has_delete_permission(request, movement) is False
    assert line_admin.has_change_permission(request, line) is False
    assert line_admin.has_delete_permission(request, line) is False


def test_line_formset_rejects_errors_duplicates_and_empty_rows(
    inventory_product, inventory_warehouse
):
    movement = StockMovement(movement_type=StockMovement.MovementType.RECEIPT)
    invalid_data = formset_payload(inventory_product, inventory_warehouse, quantity="0")
    invalid = StockMovementLineFormSetFactory(invalid_data, instance=movement, prefix="lines")
    assert invalid.is_valid() is False

    duplicate_data = formset_payload(inventory_product, inventory_warehouse, total="2")
    duplicate_data.update(
        {
            "lines-1-line_number": "2",
            "lines-1-product": str(inventory_product.pk),
            "lines-1-quantity": "2",
            "lines-1-source_warehouse": "",
            "lines-1-source_location": "",
            "lines-1-destination_warehouse": str(inventory_warehouse.pk),
            "lines-1-destination_location": "",
            "lines-1-notes": "",
        }
    )
    duplicate = StockMovementLineFormSetFactory(duplicate_data, instance=movement, prefix="lines")
    assert duplicate.is_valid() is False
    assert "duplicadas" in str(duplicate.non_form_errors())

    empty_data = {
        "lines-TOTAL_FORMS": "1",
        "lines-INITIAL_FORMS": "0",
        "lines-MIN_NUM_FORMS": "0",
        "lines-MAX_NUM_FORMS": "1000",
        "lines-0-line_number": "",
        "lines-0-product": "",
        "lines-0-quantity": "",
        "lines-0-source_warehouse": "",
        "lines-0-source_location": "",
        "lines-0-destination_warehouse": "",
        "lines-0-destination_location": "",
        "lines-0-notes": "",
    }
    empty = StockMovementLineFormSetFactory(empty_data, instance=movement, prefix="lines")
    assert empty.is_valid() is False
    assert "al menos una línea" in str(empty.non_form_errors())


def test_model_edge_guards_and_representations(
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    inventory_location,
):
    draft = StockMovement.objects.create(movement_type=StockMovement.MovementType.RECEIPT)
    assert "MOV-" in str(draft)
    line = StockMovementLine.objects.create(
        movement=draft,
        line_number=1,
        product=inventory_product,
        quantity=1,
        destination_warehouse=inventory_warehouse,
    )
    assert "línea 1" in str(line)
    line.delete()
    draft.delete()

    queryset_draft = StockMovement.objects.create(movement_type=StockMovement.MovementType.RECEIPT)
    deleted, _ = StockMovement.objects.filter(pk=queryset_draft.pk).delete()
    assert deleted == 1

    forced_posted = StockMovement.objects.create(movement_type=StockMovement.MovementType.RECEIPT)
    StockMovement.objects.filter(pk=forced_posted.pk).update(status=StockMovement.Status.POSTED)
    forced_posted.refresh_from_db()
    with pytest.raises(ValidationError, match="servicio"):
        forced_posted.full_clean()

    direct_transition = StockMovement(
        movement_type=StockMovement.MovementType.RECEIPT,
        status=StockMovement.Status.POSTED,
    )
    with pytest.raises(ValidationError, match="servicio"):
        direct_transition.full_clean()

    original = StockMovement.objects.create(movement_type=StockMovement.MovementType.RECEIPT)
    invalid_link = StockMovement(
        movement_type=StockMovement.MovementType.RECEIPT,
        reverses=original,
    )
    with pytest.raises(ValidationError, match="Solo un movimiento"):
        invalid_link.full_clean()

    negative_line = StockMovementLine(
        movement=original,
        line_number=1,
        product=inventory_product,
        quantity=Decimal("0"),
        destination_warehouse=inventory_warehouse,
    )
    with pytest.raises(ValidationError, match="mayor que cero"):
        negative_line.full_clean(exclude={"quantity"})

    inventory_product.category.is_active = False
    inventory_product.category.save()
    inactive_category_line = StockMovementLine(
        movement=original,
        line_number=2,
        product=inventory_product,
        quantity=1,
        destination_warehouse=inventory_warehouse,
    )
    with pytest.raises(ValidationError, match="categoría"):
        inactive_category_line.full_clean()
    inventory_product.category.is_active = True
    inventory_product.category.save()

    reversal = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.REVERSAL,
        reason="Corrección",
        reverses=original,
    )
    no_endpoint = StockMovementLine(
        movement=reversal,
        line_number=1,
        product=inventory_product,
        quantity=1,
    )
    with pytest.raises(ValidationError, match="origen o destino"):
        no_endpoint.full_clean()

    without_location = StockBalance.objects.create(
        product=inventory_product,
        warehouse=inventory_warehouse,
    )
    assert "sin ubicación" in str(without_location)
    with_location = StockBalance.objects.create(
        product=inventory_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
    )
    assert inventory_location.code in str(with_location)
    invalid_balance = StockBalance(
        product=inventory_product,
        warehouse=inventory_warehouse,
        physical_quantity=Decimal("-1"),
    )
    with pytest.raises(ValidationError, match="negativas"):
        invalid_balance.full_clean(exclude={"physical_quantity"})

    posted = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.RECEIPT,
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    posted_line = StockMovementLine.objects.create(
        movement=posted,
        line_number=1,
        product=inventory_product,
        quantity=1,
        destination_warehouse=inventory_warehouse,
    )
    post_stock_movement(posted, inventory_actor)
    entry = posted_line.ledger_entries.get()
    assert posted.display_id in str(entry)
    with pytest.raises(ValidationError, match="inmutable"):
        entry.delete()
    posted_line.refresh_from_db()
    with pytest.raises(ValidationError, match="inmutables"):
        posted_line.delete()


def test_service_rejects_invalid_actors_states_and_manual_reversals(
    django_user_model,
    inventory_actor,
    movement_factory,
    inventory_warehouse,
):
    no_lines = StockMovement.objects.create(movement_type=StockMovement.MovementType.RECEIPT)
    with pytest.raises(PermissionDenied, match="activo"):
        post_stock_movement(no_lines, None)

    inactive = django_user_model.objects.create_user(username="inactive-inventory", is_active=False)
    with pytest.raises(PermissionDenied, match="activo"):
        post_stock_movement(no_lines, inactive)

    without_permission = django_user_model.objects.create_user(username="inventory-no-permission")
    with pytest.raises(PermissionDenied, match="permiso"):
        post_stock_movement(no_lines, without_permission)

    with pytest.raises(ValidationError, match="al menos una línea"):
        post_stock_movement(no_lines, inventory_actor)

    receipt = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    post_stock_movement(receipt, inventory_actor)
    with pytest.raises(ValidationError, match="motivo"):
        reverse_stock_movement(receipt, inventory_actor, "   ")

    draft = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    with pytest.raises(ValidationError, match="publicado"):
        reverse_stock_movement(draft, inventory_actor, "Corrección")

    reversal = reverse_stock_movement(receipt, inventory_actor, "Corrección válida")
    with pytest.raises(ValidationError, match="reversión"):
        reverse_stock_movement(reversal, inventory_actor, "No permitido")
    receipt.refresh_from_db()
    with pytest.raises(ValidationError, match="revertido"):
        post_stock_movement(receipt, inventory_actor)

    another_receipt = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    post_stock_movement(another_receipt, inventory_actor)
    manual_reversal = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.REVERSAL,
        reason="Intento manual",
        reverses=another_receipt,
    )
    with pytest.raises(ValidationError, match="servicio"):
        post_stock_movement(manual_reversal, inventory_actor)

    fake_form = SimpleNamespace(
        instance=another_receipt,
        _meta=SimpleNamespace(fields=[]),
        cleaned_data={},
    )
    with pytest.raises(ValidationError, match="no pueden editarse"):
        save_stock_movement_draft(
            form=fake_form,
            formset=SimpleNamespace(),
            actor=inventory_actor,
        )


def test_views_show_validation_errors_and_cover_filter_edges(
    client,
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    movement_factory,
):
    client.force_login(inventory_actor)
    assert client.get(reverse("inventory:dashboard")).status_code == 200

    today = timezone.localdate().isoformat()
    assert (
        client.get(
            reverse("inventory:movement-list"),
            {"q": "referencia-no-numerica", "date_from": today, "date_to": today},
        ).status_code
        == 200
    )
    assert (
        client.get(
            reverse("inventory:ledger-list"),
            {"date_from": today, "date_to": today, "location": "no-numérica"},
        ).status_code
        == 200
    )

    invalid_payload = {
        "movement_type": StockMovement.MovementType.RECEIPT,
        "reference_number": "SIN-LINEAS",
        "external_reference": "",
        "reason": "",
        "notes": "",
        "lines-TOTAL_FORMS": "1",
        "lines-INITIAL_FORMS": "0",
        "lines-MIN_NUM_FORMS": "0",
        "lines-MAX_NUM_FORMS": "1000",
    }
    assert client.post(reverse("inventory:movement-create"), invalid_payload).status_code == 400

    no_lines = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.RECEIPT,
        created_by=inventory_actor,
        updated_by=inventory_actor,
    )
    assert client.post(reverse("inventory:movement-post", args=(no_lines.pk,))).status_code == 302

    posted = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    post_stock_movement(posted, inventory_actor)
    assert client.post(reverse("inventory:movement-post", args=(posted.pk,))).status_code == 302
    assert (
        client.post(reverse("inventory:movement-reverse", args=(posted.pk,)), {}).status_code == 302
    )

    draft = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    assert (
        client.post(
            reverse("inventory:movement-reverse", args=(draft.pk,)),
            {"reason": "Todavía es borrador"},
        ).status_code
        == 302
    )

    assert (
        client.get(reverse("audit:inventory-list"), {"date_from": "fecha-inválida"}).status_code
        == 200
    )
    assert client.get(reverse("audit:inventory-list"), {"movement": "MOV-XYZ"}).status_code == 200


def test_integrity_command_reports_missing_correspondences_and_invalid_states(
    inventory_actor,
    inventory_product,
    inventory_warehouse,
    movement_factory,
):
    StockBalance.objects.create(
        product=inventory_product,
        warehouse=inventory_warehouse,
        physical_quantity=0,
    )

    ledger_only = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    post_stock_movement(ledger_only, inventory_actor)
    StockBalance.objects.filter(product=inventory_product).delete()

    posted_without_ledger = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.RECEIPT
    )
    StockMovement.objects.filter(pk=posted_without_ledger.pk).update(
        status=StockMovement.Status.POSTED
    )

    draft_with_ledger = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    post_stock_movement(draft_with_ledger, inventory_actor)
    StockMovement.objects.filter(pk=draft_with_ledger.pk).update(status=StockMovement.Status.DRAFT)

    invalid_reversed = StockMovement.objects.create(
        movement_type=StockMovement.MovementType.RECEIPT
    )
    StockMovement.objects.filter(pk=invalid_reversed.pk).update(
        status=StockMovement.Status.REVERSED
    )

    with pytest.raises(CommandError, match="inconsistencias"):
        call_command("verify_inventory_integrity")


def test_inventory_audit_representation_delete_guard_and_best_effort_failure(
    inventory_actor, movement_factory, inventory_warehouse
):
    movement = movement_factory(
        StockMovement.MovementType.RECEIPT,
        destination_warehouse=inventory_warehouse,
    )
    event = record_inventory_event(
        InventoryAuditEvent.EventType.MOVEMENT_CREATED,
        movement=movement,
        actor=inventory_actor,
        metadata={"result": "draft"},
    )
    assert movement.display_id in str(event)
    assert '"result": "draft"' in event.metadata_display
    with pytest.raises(ValidationError, match="inmutables"):
        event.delete()

    with patch(
        "apps.audit.models.InventoryAuditEvent.objects.create",
        side_effect=RuntimeError("storage unavailable"),
    ):
        assert (
            record_inventory_event(
                InventoryAuditEvent.EventType.MOVEMENT_UPDATED,
                movement=movement,
                actor=inventory_actor,
            )
            is None
        )
