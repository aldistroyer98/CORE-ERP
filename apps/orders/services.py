from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from apps.audit.models import CommercialRequestAuditEvent
from apps.audit.services import record_commercial_request_event, sanitize_metadata
from apps.inventory.models import StockBalance
from apps.users.constants import SALES_ADVISOR_ROLE, SALES_OPERATOR_ROLE, SYSTEM_ADMIN_ROLE
from apps.users.models import User

from .models import CommercialRequest, CommercialRequestLine, CommercialRequestStatusHistory
from .policies import (
    ensure_commercial_request_visible,
    is_sales_operator,
    is_system_admin,
    require_active_permission,
)

MAX_LINES = 100
EDITABLE_HEADER_FIELDS = {
    "customer",
    "delivery_address",
    "customer_contact",
    "sales_advisor",
    "priority",
    "requested_delivery_date",
    "internal_notes",
    "delivery_instructions",
}


class CommercialRequestConcurrencyError(ValidationError):
    """Raised when expected_version no longer matches the locked request."""


class CommercialRequestTransitionError(ValidationError):
    """Raised when the requested workflow transition is not allowed."""


@dataclass(frozen=True)
class TransitionResult:
    request: CommercialRequest
    already_applied: bool = False
    warning: str = ""


@dataclass(frozen=True)
class BatchAvailability:
    batch_id: int
    batch_code: str
    expiry_date: date | None
    quantity: Decimal


@dataclass(frozen=True)
class WarehouseAvailability:
    warehouse_id: int
    warehouse_code: str
    warehouse_name: str
    quantity: Decimal
    fefo_batches: tuple[BatchAvailability, ...]


@dataclass(frozen=True)
class LineAvailability:
    line_id: int
    line_number: int
    product_id: int
    product_code: str
    product_name: str
    requested_quantity: Decimal
    allocatable_quantity: Decimal
    shortage_quantity: Decimal
    warehouses: tuple[WarehouseAvailability, ...]


@dataclass(frozen=True)
class AvailabilityReport:
    request_id: int
    request_version: int
    generated_at: Any
    lines: tuple[LineAvailability, ...]


def _actor_is_advisor(actor) -> bool:
    return actor.groups.filter(name=SALES_ADVISOR_ROLE).exists()


def _locked_request(request_id: int) -> CommercialRequest:
    return CommercialRequest.objects.select_for_update().get(pk=request_id)


def _validate_expected_version(request: CommercialRequest, expected_version: int) -> None:
    if request.version != expected_version:
        raise CommercialRequestConcurrencyError(
            f"La solicitud cambió: versión actual {request.version}, esperada {expected_version}."
        )


def _require_owned_edit(actor, request: CommercialRequest) -> None:
    if is_system_admin(actor):
        return
    if request.sales_advisor_id != actor.pk or not actor.has_perm(
        "orders.edit_own_commercial_request"
    ):
        raise PermissionDenied("Solo el asesor propietario puede editar esta solicitud.")


def _validate_line_payload(line_data: list[dict[str, Any]]) -> None:
    if not 1 <= len(line_data) <= MAX_LINES:
        raise ValidationError(f"La solicitud debe contener entre 1 y {MAX_LINES} líneas.")
    product_ids = [item["product"].pk for item in line_data]
    if len(product_ids) != len(set(product_ids)):
        raise ValidationError("No se puede repetir un producto en la solicitud.")


def _replace_lines(request: CommercialRequest, line_data: list[dict[str, Any]]) -> None:
    _validate_line_payload(line_data)
    request.lines.all().delete()
    for line_number, values in enumerate(line_data, start=1):
        line = CommercialRequestLine(
            request=request,
            line_number=line_number,
            product=values["product"],
            requested_quantity=values["requested_quantity"],
            notes=values.get("notes", ""),
        )
        line.full_clean()
        line.save()


def _snapshot_request(request: CommercialRequest) -> None:
    customer = request.customer
    address = request.delivery_address
    contact = request.customer_contact
    request.customer_code_snapshot = customer.code
    request.customer_legal_name_snapshot = customer.legal_name
    request.customer_document_type_snapshot = customer.document_type
    request.customer_document_number_snapshot = customer.document_number
    request.address_label_snapshot = address.label
    request.address_type_snapshot = address.address_type
    request.address_line_1_snapshot = address.address_line_1
    request.address_line_2_snapshot = address.address_line_2
    request.district_snapshot = address.district
    request.province_snapshot = address.province
    request.department_snapshot = address.department
    request.postal_code_snapshot = address.postal_code
    request.country_snapshot = address.country
    request.reference_snapshot = address.reference
    request.delivery_contact_name_snapshot = address.contact_name
    request.delivery_contact_phone_snapshot = address.contact_phone
    request.contact_name_snapshot = str(contact) if contact else ""
    request.contact_email_snapshot = contact.email if contact else ""
    request.contact_phone_snapshot = (contact.phone or contact.mobile) if contact else ""

    for line in request.lines.select_related("product__stock_uom").all():
        line.product_code_snapshot = line.product.code
        line.product_name_snapshot = line.product.name
        line.uom_code_snapshot = line.product.stock_uom.code
        line.uom_name_snapshot = line.product.stock_uom.name
        line._snapshot_write = True
        line.save(
            update_fields=(
                "product_code_snapshot",
                "product_name_snapshot",
                "uom_code_snapshot",
                "uom_name_snapshot",
                "updated_at",
            )
        )


def _validate_for_submission(request: CommercialRequest) -> None:
    request.full_clean()
    lines = list(request.lines.select_related("product__stock_uom", "product__category"))
    if not 1 <= len(lines) <= MAX_LINES:
        raise ValidationError(f"La solicitud debe contener entre 1 y {MAX_LINES} líneas.")
    for line in lines:
        line.full_clean()
        if not line.product.category.is_active or not line.product.stock_uom.is_active:
            raise ValidationError("Los productos deben tener categoría y unidad activas.")


def _history(
    request: CommercialRequest,
    *,
    from_status: str,
    actor,
    note: str = "",
    metadata: dict[str, Any] | None = None,
) -> CommercialRequestStatusHistory:
    history = CommercialRequestStatusHistory(
        request=request,
        from_status=from_status,
        to_status=request.status,
        actor=actor,
        note=note.strip(),
        request_version=request.version,
        metadata=sanitize_metadata(metadata),
    )
    history.full_clean()
    history.save()
    return history


def _save_service(request: CommercialRequest, *, workflow: bool = False) -> None:
    request._service_write = True
    request._workflow_write = workflow
    request.full_clean()
    request.save()


def _record_rejection(
    *,
    request_id: int,
    actor,
    event_type: str,
    action: str,
    error: Exception,
) -> None:
    current = CommercialRequest.objects.filter(pk=request_id).first()
    if current:
        record_commercial_request_event(
            event_type,
            commercial_request=current,
            actor=actor,
            metadata={"action": action, "reason": str(error)},
        )


def _run_audited(request_id: int, actor, action: str, operation):
    try:
        return operation()
    except CommercialRequestConcurrencyError as exc:
        _record_rejection(
            request_id=request_id,
            actor=actor,
            event_type=CommercialRequestAuditEvent.EventType.STALE_UPDATE_REJECTED,
            action=action,
            error=exc,
        )
        raise
    except (PermissionDenied, ValidationError) as exc:
        _record_rejection(
            request_id=request_id,
            actor=actor,
            event_type=CommercialRequestAuditEvent.EventType.TRANSITION_REJECTED,
            action=action,
            error=exc,
        )
        raise


@transaction.atomic
def create_commercial_request(
    *, actor, cleaned_data: dict[str, Any], line_data: list[dict[str, Any]]
) -> CommercialRequest:
    require_active_permission(actor, "orders.create_commercial_request")
    values = {
        field: value for field, value in cleaned_data.items() if field in EDITABLE_HEADER_FIELDS
    }
    if _actor_is_advisor(actor) and not is_system_admin(actor):
        values["sales_advisor"] = actor
    request = CommercialRequest(**values, created_by=actor, updated_by=actor)
    request.full_clean()
    request.save()
    _replace_lines(request, line_data)
    _history(request, from_status="", actor=actor, metadata={"initial": True})
    record_commercial_request_event(
        CommercialRequestAuditEvent.EventType.REQUEST_CREATED,
        commercial_request=request,
        actor=actor,
        metadata={"line_count": len(line_data)},
    )
    return request


def update_commercial_request_draft(
    *,
    request_id: int,
    actor,
    expected_version: int,
    cleaned_data: dict[str, Any],
    line_data: list[dict[str, Any]],
) -> CommercialRequest:
    def operation():
        with transaction.atomic():
            request = _locked_request(request_id)
            ensure_commercial_request_visible(actor=actor, request=request)
            _require_owned_edit(actor, request)
            _validate_expected_version(request, expected_version)
            if request.status not in CommercialRequest.EDITABLE_STATUSES:
                raise CommercialRequestTransitionError("El estado actual no admite edición.")
            changed_fields = []
            for field, value in cleaned_data.items():
                if field not in EDITABLE_HEADER_FIELDS:
                    continue
                if getattr(request, field) != value:
                    setattr(request, field, value)
                    changed_fields.append(field)
            request.updated_by = actor
            _replace_lines(request, line_data)
            request.version += 1
            _save_service(request)
            record_commercial_request_event(
                CommercialRequestAuditEvent.EventType.REQUEST_UPDATED,
                commercial_request=request,
                actor=actor,
                metadata={"changed_fields": changed_fields, "line_count": len(line_data)},
            )
            return request

    return _run_audited(request_id, actor, "update", operation)


def _transition(
    *,
    request_id: int,
    actor,
    expected_version: int,
    action: str,
    permission: str,
    allowed_from: set[str],
    target_status: str,
    event_type: str,
    note: str = "",
    require_note: bool = False,
    authorization=None,
    before_transition=None,
) -> TransitionResult:
    def operation():
        with transaction.atomic():
            require_active_permission(actor, permission)
            request = _locked_request(request_id)
            ensure_commercial_request_visible(actor=actor, request=request)
            if request.status == target_status:
                return TransitionResult(request=request, already_applied=True)
            _validate_expected_version(request, expected_version)
            if request.status not in allowed_from:
                raise CommercialRequestTransitionError(
                    f"No se admite {action} desde {request.get_status_display()}."
                )
            if require_note and not note.strip():
                raise ValidationError("Debes registrar un motivo.")
            previous_operator_id = request.assigned_operator_id
            if authorization:
                authorization(request)
            warning = before_transition(request) if before_transition else ""
            previous = request.status
            request.status = target_status
            request.version += 1
            request.updated_by = actor
            now = timezone.now()
            marker = {
                CommercialRequest.Status.SUBMITTED: ("submitted_at", "submitted_by"),
                CommercialRequest.Status.UNDER_REVIEW: ("review_started_at", "review_started_by"),
                CommercialRequest.Status.APPROVED: ("approved_at", "approved_by"),
                CommercialRequest.Status.REJECTED: ("rejected_at", "rejected_by"),
                CommercialRequest.Status.CANCELLED: ("cancelled_at", "cancelled_by"),
            }.get(target_status)
            if marker:
                setattr(request, marker[0], now)
                setattr(request, marker[1], actor)
            _save_service(request, workflow=True)
            _history(
                request,
                from_status=previous,
                actor=actor,
                note=note,
                metadata={"action": action, "warning": warning},
            )
            if previous_operator_id != request.assigned_operator_id:
                record_commercial_request_event(
                    CommercialRequestAuditEvent.EventType.REQUEST_ASSIGNED,
                    commercial_request=request,
                    actor=actor,
                    metadata={
                        "previous_operator_id": previous_operator_id,
                        "operator_id": request.assigned_operator_id,
                        "automatic": True,
                    },
                )
            record_commercial_request_event(
                event_type,
                commercial_request=request,
                actor=actor,
                metadata={"from_status": previous, "to_status": target_status, "note": note},
            )
            return TransitionResult(request=request, warning=warning)

    return _run_audited(request_id, actor, action, operation)


def _authorize_owner_or_admin(request: CommercialRequest, actor) -> None:
    if not is_system_admin(actor) and request.sales_advisor_id != actor.pk:
        raise PermissionDenied("Solo el asesor propietario o un administrador puede continuar.")


def _authorize_submit(request: CommercialRequest, actor) -> None:
    if is_system_admin(actor) or is_sales_operator(actor):
        return
    _authorize_owner_or_admin(request, actor)


def _authorize_assigned_operator(request: CommercialRequest, actor) -> None:
    if is_system_admin(actor):
        return
    if not is_sales_operator(actor) or request.assigned_operator_id != actor.pk:
        raise PermissionDenied("La acción corresponde al operador asignado.")


def _prepare_submission(request: CommercialRequest) -> str:
    _validate_for_submission(request)
    _snapshot_request(request)
    return ""


def submit_commercial_request(*, request_id: int, actor, expected_version: int) -> TransitionResult:
    return _transition(
        request_id=request_id,
        actor=actor,
        expected_version=expected_version,
        action="enviar",
        permission="orders.submit_commercial_request",
        allowed_from={CommercialRequest.Status.DRAFT},
        target_status=CommercialRequest.Status.SUBMITTED,
        event_type=CommercialRequestAuditEvent.EventType.REQUEST_SUBMITTED,
        authorization=lambda request: _authorize_submit(request, actor),
        before_transition=_prepare_submission,
    )


def resubmit_commercial_request(
    *, request_id: int, actor, expected_version: int
) -> TransitionResult:
    return _transition(
        request_id=request_id,
        actor=actor,
        expected_version=expected_version,
        action="reenviar",
        permission="orders.submit_commercial_request",
        allowed_from={CommercialRequest.Status.OBSERVED},
        target_status=CommercialRequest.Status.SUBMITTED,
        event_type=CommercialRequestAuditEvent.EventType.REQUEST_RESUBMITTED,
        authorization=lambda request: _authorize_owner_or_admin(request, actor),
        before_transition=_prepare_submission,
    )


def assign_commercial_request(
    *, request_id: int, actor, operator: User, expected_version: int
) -> TransitionResult:
    def operation():
        with transaction.atomic():
            require_active_permission(actor, "orders.assign_commercial_request")
            request = _locked_request(request_id)
            ensure_commercial_request_visible(actor=actor, request=request)
            if request.assigned_operator_id == operator.pk:
                return TransitionResult(request=request, already_applied=True)
            _validate_expected_version(request, expected_version)
            if request.status not in {
                CommercialRequest.Status.SUBMITTED,
                CommercialRequest.Status.UNDER_REVIEW,
            }:
                raise CommercialRequestTransitionError("El estado actual no admite asignación.")
            valid_role = (
                operator.is_superuser
                or operator.groups.filter(
                    name__in=(SALES_OPERATOR_ROLE, SYSTEM_ADMIN_ROLE)
                ).exists()
            )
            if not operator.is_active or not valid_role:
                raise ValidationError("El operador debe estar activo y autorizado.")
            previous_operator_id = request.assigned_operator_id
            request.assigned_operator = operator
            request.updated_by = actor
            request.version += 1
            _save_service(request)
            record_commercial_request_event(
                CommercialRequestAuditEvent.EventType.REQUEST_ASSIGNED,
                commercial_request=request,
                actor=actor,
                metadata={
                    "previous_operator_id": previous_operator_id,
                    "operator_id": operator.pk,
                },
            )
            return TransitionResult(request=request)

    return _run_audited(request_id, actor, "assign", operation)


def _prepare_review(request: CommercialRequest, actor) -> str:
    if request.assigned_operator_id is None:
        if not (is_system_admin(actor) or is_sales_operator(actor)):
            raise PermissionDenied("Solo un operador comercial puede asumir la solicitud.")
        request.assigned_operator = actor
    _authorize_assigned_operator(request, actor)
    return ""


def start_commercial_request_review(
    *, request_id: int, actor, expected_version: int
) -> TransitionResult:
    return _transition(
        request_id=request_id,
        actor=actor,
        expected_version=expected_version,
        action="iniciar revisión",
        permission="orders.review_commercial_request",
        allowed_from={CommercialRequest.Status.SUBMITTED},
        target_status=CommercialRequest.Status.UNDER_REVIEW,
        event_type=CommercialRequestAuditEvent.EventType.REVIEW_STARTED,
        authorization=lambda request: _prepare_review(request, actor),
    )


def observe_commercial_request(
    *, request_id: int, actor, expected_version: int, note: str
) -> TransitionResult:
    return _transition(
        request_id=request_id,
        actor=actor,
        expected_version=expected_version,
        action="observar",
        permission="orders.review_commercial_request",
        allowed_from={CommercialRequest.Status.UNDER_REVIEW},
        target_status=CommercialRequest.Status.OBSERVED,
        event_type=CommercialRequestAuditEvent.EventType.REQUEST_OBSERVED,
        note=note,
        require_note=True,
        authorization=lambda request: _authorize_assigned_operator(request, actor),
    )


def _approval_warning(request: CommercialRequest) -> str:
    request.full_clean()
    if not request.customer.is_active:
        raise ValidationError("No se puede aprobar una solicitud de un cliente inactivo.")
    lines = list(request.lines.select_related("product__category", "product__stock_uom"))
    if not 1 <= len(lines) <= MAX_LINES:
        raise ValidationError(f"La solicitud debe contener entre 1 y {MAX_LINES} líneas.")
    for line in lines:
        if not (
            line.product.is_active
            and line.product.category.is_active
            and line.product.stock_uom.is_active
        ):
            raise ValidationError("Los productos, categorías y unidades deben estar activos.")
    product_ids = [line.product_id for line in lines]
    quantities = {line.product_id: line.requested_quantity for line in lines}
    available: dict[int, Decimal] = {}
    for product_id, quantity in (
        StockBalance.objects.allocatable()
        .filter(product_id__in=product_ids, warehouse__is_active=True)
        .values_list("product_id", "_allocatable_quantity")
    ):
        available[product_id] = available.get(product_id, Decimal("0")) + quantity
    shortages = [
        product_id
        for product_id, requested in quantities.items()
        if available.get(product_id, Decimal("0")) < requested
    ]
    if shortages:
        return "Aprobada con disponibilidad informativa insuficiente para una o más líneas."
    return ""


def approve_commercial_request(
    *, request_id: int, actor, expected_version: int
) -> TransitionResult:
    return _transition(
        request_id=request_id,
        actor=actor,
        expected_version=expected_version,
        action="aprobar",
        permission="orders.approve_commercial_request",
        allowed_from={CommercialRequest.Status.UNDER_REVIEW},
        target_status=CommercialRequest.Status.APPROVED,
        event_type=CommercialRequestAuditEvent.EventType.REQUEST_APPROVED,
        authorization=lambda request: _authorize_assigned_operator(request, actor),
        before_transition=_approval_warning,
    )


def reject_commercial_request(
    *, request_id: int, actor, expected_version: int, note: str
) -> TransitionResult:
    return _transition(
        request_id=request_id,
        actor=actor,
        expected_version=expected_version,
        action="rechazar",
        permission="orders.reject_commercial_request",
        allowed_from={CommercialRequest.Status.UNDER_REVIEW},
        target_status=CommercialRequest.Status.REJECTED,
        event_type=CommercialRequestAuditEvent.EventType.REQUEST_REJECTED,
        note=note,
        require_note=True,
        authorization=lambda request: _authorize_assigned_operator(request, actor),
    )


def _authorize_cancel(request: CommercialRequest, actor) -> None:
    if is_system_admin(actor):
        return
    if request.status == CommercialRequest.Status.DRAFT:
        _authorize_owner_or_admin(request, actor)
        return
    if request.status == CommercialRequest.Status.UNDER_REVIEW:
        _authorize_assigned_operator(request, actor)
        return
    if request.status in {
        CommercialRequest.Status.SUBMITTED,
        CommercialRequest.Status.OBSERVED,
    } and (request.sales_advisor_id == actor.pk or is_sales_operator(actor)):
        return
    if request.status == CommercialRequest.Status.APPROVED and is_sales_operator(actor):
        return
    raise PermissionDenied("No puedes cancelar esta solicitud en su estado actual.")


def cancel_commercial_request(
    *, request_id: int, actor, expected_version: int, note: str
) -> TransitionResult:
    def release_active_reservation(request: CommercialRequest) -> str:
        from apps.reservations.services import cancel_stock_reservation_for_request

        cancel_stock_reservation_for_request(
            commercial_request=request,
            actor=actor,
            reason=note,
        )
        return ""

    return _transition(
        request_id=request_id,
        actor=actor,
        expected_version=expected_version,
        action="cancelar",
        permission="orders.cancel_commercial_request",
        allowed_from={
            CommercialRequest.Status.DRAFT,
            CommercialRequest.Status.SUBMITTED,
            CommercialRequest.Status.UNDER_REVIEW,
            CommercialRequest.Status.OBSERVED,
            CommercialRequest.Status.APPROVED,
        },
        target_status=CommercialRequest.Status.CANCELLED,
        event_type=CommercialRequestAuditEvent.EventType.REQUEST_CANCELLED,
        note=note,
        require_note=True,
        authorization=lambda request: _authorize_cancel(request, actor),
        before_transition=release_active_reservation,
    )


def get_commercial_request_availability(*, request_id: int, actor) -> AvailabilityReport:
    require_active_permission(actor, "orders.view_commercial_request_availability")
    request = CommercialRequest.objects.select_related("customer").get(pk=request_id)
    ensure_commercial_request_visible(actor=actor, request=request)
    lines = list(request.lines.select_related("product").order_by("line_number"))
    product_ids = [line.product_id for line in lines]
    balances = list(
        StockBalance.objects.allocatable()
        .filter(product_id__in=product_ids, warehouse__is_active=True)
        .select_related("warehouse", "location", "batch", "serial_number", "product")
    )
    by_product: dict[int, list[StockBalance]] = {}
    for balance in balances:
        by_product.setdefault(balance.product_id, []).append(balance)

    reports: list[LineAvailability] = []
    for line in lines:
        warehouse_groups: dict[int, dict[str, Any]] = {}
        for balance in by_product.get(line.product_id, []):
            group = warehouse_groups.setdefault(
                balance.warehouse_id,
                {"warehouse": balance.warehouse, "quantity": Decimal("0"), "batches": {}},
            )
            group["quantity"] += balance.allocatable_quantity
            if balance.batch_id:
                batch_entry = group["batches"].setdefault(
                    balance.batch_id,
                    {"batch": balance.batch, "quantity": Decimal("0")},
                )
                batch_entry["quantity"] += balance.allocatable_quantity

        warehouses = []
        total = Decimal("0")
        for group in sorted(warehouse_groups.values(), key=lambda value: value["warehouse"].code):
            total += group["quantity"]
            batch_values = sorted(
                group["batches"].values(),
                key=lambda value: (
                    value["batch"].expiry_date is None,
                    value["batch"].expiry_date or date.max,
                    value["batch"].code,
                ),
            )
            warehouses.append(
                WarehouseAvailability(
                    warehouse_id=group["warehouse"].pk,
                    warehouse_code=group["warehouse"].code,
                    warehouse_name=group["warehouse"].name,
                    quantity=group["quantity"],
                    fefo_batches=tuple(
                        BatchAvailability(
                            batch_id=value["batch"].pk,
                            batch_code=value["batch"].code,
                            expiry_date=value["batch"].expiry_date,
                            quantity=value["quantity"],
                        )
                        for value in batch_values
                    ),
                )
            )
        reports.append(
            LineAvailability(
                line_id=line.pk,
                line_number=line.line_number,
                product_id=line.product_id,
                product_code=line.product_code_snapshot or line.product.code,
                product_name=line.product_name_snapshot or line.product.name,
                requested_quantity=line.requested_quantity,
                allocatable_quantity=total,
                shortage_quantity=max(line.requested_quantity - total, Decimal("0")),
                warehouses=tuple(warehouses),
            )
        )
    report = AvailabilityReport(
        request_id=request.pk,
        request_version=request.version,
        generated_at=timezone.now(),
        lines=tuple(reports),
    )
    record_commercial_request_event(
        CommercialRequestAuditEvent.EventType.AVAILABILITY_VIEWED,
        commercial_request=request,
        actor=actor,
        metadata={"line_count": len(lines)},
    )
    return report
