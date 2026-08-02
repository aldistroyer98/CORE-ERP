from datetime import timedelta

import pytest
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from apps.audit.admin import TraceabilityAuditEventAdmin
from apps.audit.models import TraceabilityAuditEvent
from apps.audit.services import record_traceability_event
from apps.inventory.models import StockBalance, StockMovement
from apps.traceability.admin import BatchAdmin, QualityInspectionAdmin, SerialNumberAdmin
from apps.traceability.forms import (
    BatchForm,
    FefoSuggestionForm,
    QualityInspectionForm,
    SerialNumberForm,
)
from apps.traceability.models import Batch, QualityInspection, QualityStatus, SerialNumber
from apps.traceability.services import (
    save_quality_inspection_draft,
    save_traceable_identity,
    set_traceable_identity_active,
)

pytestmark = pytest.mark.django_db


def test_identity_and_inspection_update_services_and_forms(
    inventory_actor,
    active_batch,
    active_serial,
    batch_product,
    inventory_warehouse,
):
    batch_form = BatchForm(
        {
            "product": batch_product.pk,
            "code": active_batch.code,
            "manufacturing_date": active_batch.manufacturing_date,
            "expiry_date": active_batch.expiry_date,
            "received_at": "",
            "supplier_reference": "UPDATED",
            "certificate_reference": "",
            "notes": "Actualizado",
        },
        instance=active_batch,
    )
    assert batch_form.is_valid(), batch_form.errors
    updated = save_traceable_identity(form=batch_form, actor=inventory_actor)
    assert updated.notes == "Actualizado"
    assert TraceabilityAuditEvent.objects.filter(
        batch=active_batch,
        event_type=TraceabilityAuditEvent.EventType.BATCH_UPDATED,
    ).exists()
    set_traceable_identity_active(
        model=Batch,
        pk=active_batch.pk,
        active=False,
        actor=inventory_actor,
    )
    set_traceable_identity_active(
        model=Batch,
        pk=active_batch.pk,
        active=True,
        actor=inventory_actor,
    )

    StockBalance.objects.create(
        product=active_serial.product,
        warehouse=inventory_warehouse,
        serial_number=active_serial,
        quality_status=QualityStatus.QUARANTINE,
        physical_quantity=1,
        blocked_quantity=1,
    )
    assert SerialNumberForm(instance=active_serial).fields["serial_number"].disabled is True
    with pytest.raises(ValidationError, match="existencia física"):
        set_traceable_identity_active(
            model=SerialNumber,
            pk=active_serial.pk,
            active=False,
            actor=inventory_actor,
        )
    assert BatchForm(instance=active_batch).fields["product"].disabled is False

    inspection = QualityInspection.objects.create(
        batch=active_batch,
        warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.QUARANTINE,
        decision=QualityInspection.Decision.RELEASE,
        quantity=1,
        reason="Inicial",
    )
    inspection_form = QualityInspectionForm(
        {
            "batch": active_batch.pk,
            "serial_number": "",
            "warehouse": inventory_warehouse.pk,
            "location": "",
            "source_quality_status": QualityStatus.QUARANTINE,
            "decision": QualityInspection.Decision.RELEASE,
            "quantity": 1,
            "reason": "Actualizada",
            "notes": "Nota",
        },
        instance=inspection,
    )
    assert inspection_form.is_valid(), inspection_form.errors
    updated_inspection = save_quality_inspection_draft(form=inspection_form, actor=inventory_actor)
    assert updated_inspection.reason == "Actualizada"


def test_fefo_form_server_validation(
    batch_product,
    inventory_warehouse,
    inventory_location,
    second_inventory_location,
):
    valid = FefoSuggestionForm(
        {
            "product": batch_product.pk,
            "warehouse": inventory_warehouse.pk,
            "location": inventory_location.pk,
            "quantity": "1",
        }
    )
    assert valid.is_valid(), valid.errors
    zero = FefoSuggestionForm(
        {
            "product": batch_product.pk,
            "warehouse": inventory_warehouse.pk,
            "quantity": "0",
        }
    )
    assert zero.is_valid() is False
    wrong_location = FefoSuggestionForm(
        {
            "product": batch_product.pk,
            "warehouse": inventory_warehouse.pk,
            "location": second_inventory_location.pk,
            "quantity": "1",
        }
    )
    assert wrong_location.is_valid() is False
    assert "location" in wrong_location.errors


def test_traceability_admin_protects_history_and_records_changes(
    rf,
    inventory_actor,
    batch_product,
    serial_product,
    active_batch,
    inventory_warehouse,
):
    request = rf.post("/admin/")
    request.user = inventory_actor
    batch_admin = BatchAdmin(Batch, admin.site)
    serial_admin = SerialNumberAdmin(SerialNumber, admin.site)
    inspection_admin = QualityInspectionAdmin(QualityInspection, admin.site)
    audit_admin = TraceabilityAuditEventAdmin(TraceabilityAuditEvent, admin.site)

    created_batch = Batch(
        product=batch_product,
        code="ADMIN-LOT",
        expiry_date=timezone.localdate() + timedelta(days=90),
    )
    batch_admin.save_model(request, created_batch, None, False)
    assert created_batch.created_by == inventory_actor
    created_serial = SerialNumber(product=serial_product, serial_number="ADMIN-SN")
    serial_admin.save_model(request, created_serial, None, False)
    assert created_serial.updated_by == inventory_actor
    assert batch_admin.has_delete_permission(request, created_batch) is True
    assert serial_admin.has_delete_permission(request, None) is False

    StockBalance.objects.create(
        product=batch_product,
        warehouse=inventory_warehouse,
        batch=active_batch,
        quality_status=QualityStatus.RELEASED,
    )
    readonly = batch_admin.get_readonly_fields(request, active_batch)
    assert {"product", "code", "created_at"}.issubset(readonly)
    assert batch_admin.has_delete_permission(request, active_batch) is False

    inspection = QualityInspection(
        batch=created_batch,
        warehouse=inventory_warehouse,
        source_quality_status=QualityStatus.QUARANTINE,
        decision=QualityInspection.Decision.RELEASE,
        quantity=1,
        reason="Admin",
    )
    inspection_admin.save_model(request, inspection, None, False)
    assert inspection.created_by == inventory_actor
    assert inspection_admin.has_change_permission(request, inspection) is True
    assert inspection_admin.has_delete_permission(request, inspection) is True
    QualityInspection.objects.filter(pk=inspection.pk).update(
        status=QualityInspection.Status.POSTED
    )
    inspection.refresh_from_db()
    assert inspection_admin.has_change_permission(request, inspection) is False
    assert inspection_admin.has_delete_permission(request, inspection) is False
    assert audit_admin.has_add_permission(request) is False
    assert audit_admin.has_change_permission(request) is False
    assert audit_admin.has_delete_permission(request) is False


def test_all_traceability_pages_filters_and_error_paths(
    client,
    inventory_actor,
    batch_product,
    serial_product,
    active_batch,
    active_serial,
    inventory_warehouse,
    inventory_location,
):
    client.force_login(inventory_actor)
    StockBalance.objects.create(
        product=batch_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
        batch=active_batch,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=3,
    )
    StockBalance.objects.create(
        product=serial_product,
        warehouse=inventory_warehouse,
        location=inventory_location,
        serial_number=active_serial,
        quality_status=QualityStatus.RELEASED,
        physical_quantity=1,
    )
    assert client.get(reverse("traceability:dashboard")).status_code == 200
    for params in (
        {"product": batch_product.pk, "category": batch_product.category_id},
        {"active": "true", "expiry": "soon"},
        {"expiry": "expired"},
        {
            "expiry_from": timezone.localdate().isoformat(),
            "expiry_to": (timezone.localdate() + timedelta(days=500)).isoformat(),
        },
    ):
        assert client.get(reverse("traceability:batch-list"), params).status_code == 200
    assert (
        client.get(reverse("traceability:batch-edit", args=(active_batch.pk,))).status_code == 200
    )
    invalid_batch = client.post(reverse("traceability:batch-create"), {})
    assert invalid_batch.status_code == 400
    active_batch.code = "SHOULD-FAIL"
    active_batch.refresh_from_db()
    assert (
        client.post(reverse("traceability:batch-deactivate", args=(active_batch.pk,))).status_code
        == 302
    )

    for params in (
        {"q": active_serial.serial_number},
        {"active": "true", "stock": "true"},
        {"stock": "false"},
    ):
        assert client.get(reverse("traceability:serial-list"), params).status_code == 200
    assert (
        client.get(reverse("traceability:serial-detail", args=(active_serial.pk,))).status_code
        == 200
    )
    assert (
        client.get(reverse("traceability:serial-history", args=(active_serial.pk,))).status_code
        == 200
    )
    assert (
        client.get(reverse("traceability:serial-edit", args=(active_serial.pk,))).status_code == 200
    )

    inspection = QualityInspection.objects.create(
        batch=active_batch,
        warehouse=inventory_warehouse,
        location=inventory_location,
        source_quality_status=QualityStatus.QUARANTINE,
        decision=QualityInspection.Decision.RELEASE,
        quantity=1,
        reason="Sin saldo de origen",
    )
    for params in (
        {"status": "DRAFT", "decision": "RELEASE", "source_quality_status": "QUARANTINE"},
        {"q": inspection.inspection_number},
        {"q": "texto"},
    ):
        assert client.get(reverse("traceability:inspection-list"), params).status_code == 200
    assert client.get(reverse("traceability:inspection-create")).status_code == 200
    assert (
        client.get(reverse("traceability:inspection-edit", args=(inspection.pk,))).status_code
        == 200
    )
    assert client.post(reverse("traceability:inspection-create"), {}).status_code == 400
    assert (
        client.get(reverse("traceability:inspection-detail", args=(inspection.pk,))).status_code
        == 200
    )
    assert (
        client.post(reverse("traceability:inspection-post", args=(inspection.pk,))).status_code
        == 302
    )
    assert (
        client.post(
            reverse("traceability:inspection-reverse", args=(inspection.pk,)), {}
        ).status_code
        == 302
    )
    assert (
        client.post(
            reverse("traceability:inspection-reverse", args=(inspection.pk,)),
            {"reason": "No publicada"},
        ).status_code
        == 302
    )

    movement_count = StockMovement.objects.count()
    fefo = client.get(
        reverse("traceability:fefo"),
        {
            "product": batch_product.pk,
            "warehouse": inventory_warehouse.pk,
            "location": inventory_location.pk,
            "quantity": "2",
        },
    )
    assert fefo.status_code == 200
    assert fefo.context["suggestion"].allocated_quantity == 2
    assert StockMovement.objects.count() == movement_count


def test_traceability_audit_filters_and_immutability(
    client, inventory_actor, active_batch, active_serial
):
    event = record_traceability_event(
        TraceabilityAuditEvent.EventType.FEFO_PREVIEWED,
        actor=inventory_actor,
        batch=active_batch,
        metadata={"password": "secret", "safe": "visible"},
    )
    serial_event = record_traceability_event(
        TraceabilityAuditEvent.EventType.SERIAL_UPDATED,
        actor=inventory_actor,
        serial_number=active_serial,
    )
    client.force_login(inventory_actor)
    response = client.get(
        reverse("audit:traceability-list"),
        {
            "event_type": event.event_type,
            "actor": inventory_actor.username,
            "product": active_batch.product.code,
            "batch": active_batch.code,
            "date_from": timezone.localdate(),
            "date_to": timezone.localdate(),
        },
    )
    assert list(response.context["events"]) == [event]
    response = client.get(
        reverse("audit:traceability-list"),
        {"serial_number": active_serial.serial_number},
    )
    assert list(response.context["events"]) == [serial_event]
    assert "password" not in event.metadata
    event.metadata = {"changed": True}
    with pytest.raises(ValidationError, match="inmutables"):
        event.save()
    with pytest.raises(ValidationError, match="inmutables"):
        event.delete()
    with pytest.raises(ValidationError, match="inmutables"):
        TraceabilityAuditEvent.objects.all().delete()
