from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q

from apps.inventory.models import StockMovement
from apps.orders.models import CommercialRequest
from apps.users.constants import SALES_OPERATOR_ROLE, SYSTEM_ADMIN_ROLE


class Command(BaseCommand):
    help = "Verifica la integridad de solicitudes comerciales sin modificar datos."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--request", type=int, dest="request_id")
        parser.add_argument("--customer", dest="customer_code")
        parser.add_argument("--status", choices=CommercialRequest.Status.values)

    def handle(self, *args, **options) -> None:
        queryset = CommercialRequest.objects.select_related(
            "customer",
            "delivery_address",
            "customer_contact",
            "sales_advisor",
            "assigned_operator",
        ).prefetch_related("lines__product__stock_uom", "status_history")
        if options["request_id"]:
            queryset = queryset.filter(pk=options["request_id"])
        if options["customer_code"]:
            queryset = queryset.filter(customer__code__iexact=options["customer_code"])
        if options["status"]:
            queryset = queryset.filter(status=options["status"])

        issues: list[str] = []
        checked = 0
        for request in queryset.iterator(chunk_size=200):
            checked += 1
            prefix = request.request_number
            lines = list(request.lines.all())
            history = list(request.status_history.all())
            if request.status != CommercialRequest.Status.DRAFT and not lines:
                issues.append(f"{prefix}: solicitud enviada o posterior sin líneas.")
            if len(lines) > 100:
                issues.append(f"{prefix}: cantidad inválida de líneas ({len(lines)}).")
            if [line.line_number for line in lines] != list(range(1, len(lines) + 1)):
                issues.append(f"{prefix}: numeración de líneas no consecutiva.")
            if len({line.product_id for line in lines}) != len(lines):
                issues.append(f"{prefix}: productos duplicados.")
            for line in lines:
                if line.requested_quantity <= 0:
                    issues.append(f"{prefix}: línea {line.line_number} sin cantidad positiva.")
                if (
                    not line.product.stock_uom.allows_decimal
                    and line.requested_quantity != line.requested_quantity.to_integral_value()
                ):
                    issues.append(f"{prefix}: línea {line.line_number} usa fracción no permitida.")
                if request.submitted_at is not None and not all(
                    (
                        line.product_code_snapshot,
                        line.product_name_snapshot,
                        line.uom_code_snapshot,
                        line.uom_name_snapshot,
                    )
                ):
                    issues.append(f"{prefix}: línea {line.line_number} sin snapshots completos.")
            if (
                request.status == CommercialRequest.Status.DRAFT
                and request.delivery_address.customer_id != request.customer_id
            ):
                issues.append(f"{prefix}: dirección ajena al cliente.")
            if (
                request.status == CommercialRequest.Status.DRAFT
                and request.customer_contact_id
                and request.customer_contact.customer_id != request.customer_id
            ):
                issues.append(f"{prefix}: contacto ajeno al cliente.")
            if request.version < 1:
                issues.append(f"{prefix}: versión inválida.")
            if not history:
                issues.append(f"{prefix}: sin historial de estado.")
            else:
                latest = history[-1]
                if latest.to_status != request.status:
                    issues.append(f"{prefix}: estado distinto del último historial.")
                if latest.request_version > request.version:
                    issues.append(f"{prefix}: historial con versión futura.")
                versions = [item.request_version for item in history]
                if versions != sorted(set(versions)):
                    issues.append(f"{prefix}: versiones de historial incoherentes.")
                if (
                    request.status
                    in {
                        CommercialRequest.Status.REJECTED,
                        CommercialRequest.Status.CANCELLED,
                    }
                    and not latest.note.strip()
                ):
                    issues.append(f"{prefix}: cierre sin motivo en historial.")
            if request.submitted_at is not None and not all(
                (
                    request.customer_code_snapshot,
                    request.customer_legal_name_snapshot,
                    request.customer_document_type_snapshot,
                    request.customer_document_number_snapshot,
                    request.address_label_snapshot,
                    request.address_line_1_snapshot,
                    request.district_snapshot,
                    request.province_snapshot,
                    request.department_snapshot,
                    request.country_snapshot,
                )
            ):
                issues.append(f"{prefix}: snapshots de cliente o entrega incompletos.")
            marker = {
                CommercialRequest.Status.SUBMITTED: (request.submitted_at, request.submitted_by_id),
                CommercialRequest.Status.UNDER_REVIEW: (
                    request.review_started_at,
                    request.review_started_by_id,
                ),
                CommercialRequest.Status.APPROVED: (request.approved_at, request.approved_by_id),
                CommercialRequest.Status.REJECTED: (request.rejected_at, request.rejected_by_id),
                CommercialRequest.Status.CANCELLED: (request.cancelled_at, request.cancelled_by_id),
            }.get(request.status)
            if marker and not all(marker):
                issues.append(f"{prefix}: estado sin fecha o actor correspondiente.")
            required_markers = []
            if request.status in {
                CommercialRequest.Status.SUBMITTED,
                CommercialRequest.Status.UNDER_REVIEW,
                CommercialRequest.Status.OBSERVED,
                CommercialRequest.Status.APPROVED,
                CommercialRequest.Status.REJECTED,
            }:
                required_markers.append((request.submitted_at, request.submitted_by_id))
            if request.status in {
                CommercialRequest.Status.UNDER_REVIEW,
                CommercialRequest.Status.OBSERVED,
                CommercialRequest.Status.APPROVED,
                CommercialRequest.Status.REJECTED,
            }:
                required_markers.append((request.review_started_at, request.review_started_by_id))
            if any(not all(required) for required in required_markers):
                issues.append(f"{prefix}: secuencia de timestamps o actores incompleta.")
            if (
                request.status == CommercialRequest.Status.UNDER_REVIEW
                and not request.assigned_operator_id
            ):
                issues.append(f"{prefix}: revisión sin operador asignado.")
            if request.assigned_operator_id:
                valid_operator = (
                    request.assigned_operator.is_superuser
                    or request.assigned_operator.groups.filter(
                        name__in=(SALES_OPERATOR_ROLE, SYSTEM_ADMIN_ROLE)
                    ).exists()
                )
                if not request.assigned_operator.is_active or not valid_operator:
                    issues.append(f"{prefix}: operador asignado inválido.")
            if request.status in {
                CommercialRequest.Status.DRAFT,
                CommercialRequest.Status.SUBMITTED,
                CommercialRequest.Status.UNDER_REVIEW,
                CommercialRequest.Status.OBSERVED,
            } and any(not line.product.is_active for line in lines):
                issues.append(f"{prefix}: producto inactivo antes de aprobación.")
            closed_at = {
                CommercialRequest.Status.APPROVED: request.approved_at,
                CommercialRequest.Status.REJECTED: request.rejected_at,
                CommercialRequest.Status.CANCELLED: request.cancelled_at,
            }.get(request.status)
            if closed_at and request.updated_at > closed_at + timedelta(seconds=1):
                issues.append(f"{prefix}: solicitud terminal modificada después del cierre.")
            if StockMovement.objects.filter(
                Q(reference_number=request.request_number)
                | Q(external_reference=request.request_number)
            ).exists():
                issues.append(
                    f"{prefix}: existe un movimiento de inventario asociado indebidamente."
                )

        self.stdout.write(f"Solicitudes verificadas: {checked}")
        if issues:
            for issue in issues:
                self.stderr.write(issue)
            raise CommandError(f"Se detectaron {len(issues)} inconsistencias.")
        self.stdout.write(self.style.SUCCESS("Integridad de solicitudes comerciales verificada."))
