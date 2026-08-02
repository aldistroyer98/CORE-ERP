from collections import defaultdict
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, F, Q, Sum
from django.utils import timezone

from apps.catalog.models import Product
from apps.inventory.models import StockBalance
from apps.orders.models import CommercialRequest
from apps.reservations.models import (
    ReservationLedgerEntry,
    StockReservation,
    StockReservationAllocation,
)
from apps.traceability.models import QualityStatus
from apps.warehouses.models import Warehouse


class Command(BaseCommand):
    help = "Verifica sin modificar datos la coherencia de reservas, asignaciones y saldos."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--reservation", type=int)
        parser.add_argument("--request", type=int)
        parser.add_argument("--product", help="Código de producto.")
        parser.add_argument("--warehouse", help="Código de almacén.")

    def handle(self, *args, **options) -> None:
        reservations = StockReservation.objects.all()
        allocations = StockReservationAllocation.objects.all()
        balances = StockBalance.objects.all()
        ledger = ReservationLedgerEntry.objects.all()
        if options["reservation"]:
            reservations = reservations.filter(pk=options["reservation"])
            allocations = allocations.filter(reservation_line__reservation=reservations.first())
            ledger = ledger.filter(reservation=reservations.first())
            balances = balances.filter(reservation_allocations__in=allocations).distinct()
        if options["request"]:
            reservations = reservations.filter(commercial_request_id=options["request"])
            allocations = allocations.filter(
                reservation_line__reservation__commercial_request_id=options["request"]
            )
            ledger = ledger.filter(reservation__commercial_request_id=options["request"])
            balances = balances.filter(reservation_allocations__in=allocations).distinct()
        if options["product"]:
            product = Product.objects.filter(code__iexact=options["product"]).first()
            if not product:
                raise CommandError("No existe el producto indicado.")
            allocations = allocations.filter(product=product)
            ledger = ledger.filter(reservation_line__product=product)
            balances = balances.filter(product=product)
            reservations = reservations.filter(lines__product=product).distinct()
        if options["warehouse"]:
            warehouse = Warehouse.objects.filter(code__iexact=options["warehouse"]).first()
            if not warehouse:
                raise CommandError("No existe el almacén indicado.")
            allocations = allocations.filter(warehouse=warehouse)
            ledger = ledger.filter(stock_balance__warehouse=warehouse)
            balances = balances.filter(warehouse=warehouse)
            reservations = reservations.filter(lines__allocations__warehouse=warehouse).distinct()

        errors: list[str] = []
        active_allocations = allocations.filter(status=StockReservationAllocation.Status.ACTIVE)
        allocated_by_balance = {
            row["stock_balance_id"]: row["total"]
            for row in active_allocations.values("stock_balance_id").annotate(total=Sum("quantity"))
        }
        ledger_by_balance = {
            row["stock_balance_id"]: row["total"]
            for row in ledger.values("stock_balance_id").annotate(total=Sum("quantity_delta"))
        }
        for balance in balances:
            allocated = allocated_by_balance.get(balance.pk, Decimal("0"))
            ledger_total = ledger_by_balance.get(balance.pk, Decimal("0"))
            if balance.reserved_quantity != allocated:
                errors.append(
                    f"Saldo {balance.pk}: reservado={balance.reserved_quantity}, "
                    f"asignado={allocated}."
                )
            if balance.reserved_quantity != ledger_total:
                errors.append(
                    f"Saldo {balance.pk}: reservado={balance.reserved_quantity}, "
                    f"libro={ledger_total}."
                )
            if balance.reserved_quantity < 0 or (
                balance.reserved_quantity + balance.blocked_quantity > balance.physical_quantity
            ):
                errors.append(f"Saldo {balance.pk}: cantidades reservadas inválidas.")

        duplicate_active_requests = (
            reservations.filter(status__in=StockReservation.ACTIVE_STATUSES)
            .values("commercial_request_id")
            .annotate(total=Count("pk"))
            .filter(total__gt=1)
        )
        if duplicate_active_requests.exists():
            errors.append("Existen solicitudes con más de una reserva activa.")
        duplicate_active_serials = (
            active_allocations.filter(serial_number__isnull=False)
            .values("serial_number_id")
            .annotate(total=Count("pk"))
            .filter(total__gt=1)
        )
        if duplicate_active_serials.exists():
            errors.append("Existen series con más de una asignación activa.")

        invalid_dimensions = 0
        for allocation in allocations.select_related("stock_balance"):
            balance = allocation.stock_balance
            if (
                allocation.product_id,
                allocation.warehouse_id,
                allocation.location_id,
                allocation.batch_id,
                allocation.serial_number_id,
                allocation.quality_status,
            ) != (
                balance.product_id,
                balance.warehouse_id,
                balance.location_id,
                balance.batch_id,
                balance.serial_number_id,
                balance.quality_status,
            ):
                invalid_dimensions += 1
        if invalid_dimensions:
            errors.append(f"Asignaciones con dimensiones incoherentes: {invalid_dimensions}.")
        invalid_line_relations = allocations.exclude(
            product_id=F("reservation_line__product_id")
        ).count()
        if invalid_line_relations:
            errors.append(f"Asignaciones con producto de línea inválido: {invalid_line_relations}.")
        invalid_quality = active_allocations.exclude(quality_status=QualityStatus.RELEASED).count()
        if invalid_quality:
            errors.append(f"Asignaciones activas no liberadas: {invalid_quality}.")
        invalid_warehouses = active_allocations.filter(
            Q(warehouse__is_active=False) | Q(warehouse__allows_commercial_reservations=False)
        ).count()
        if invalid_warehouses:
            errors.append(f"Asignaciones en almacenes no elegibles: {invalid_warehouses}.")
        invalid_batches = active_allocations.filter(
            Q(batch__is_active=False) | Q(batch__expiry_date__lt=timezone.localdate())
        ).count()
        if invalid_batches:
            errors.append(f"Asignaciones en lotes inactivos o vencidos: {invalid_batches}.")
        invalid_serials = (
            active_allocations.filter(serial_number__isnull=False)
            .filter(Q(serial_number__is_active=False) | ~Q(quantity=1))
            .count()
        )
        if invalid_serials:
            errors.append(f"Asignaciones seriales inválidas: {invalid_serials}.")

        ledger_totals = defaultdict(lambda: Decimal("0"))
        for entry in ledger:
            ledger_totals[entry.allocation_id] += entry.quantity_delta
            if entry.event_type == ReservationLedgerEntry.EventType.RESERVED:
                if entry.quantity_delta <= 0:
                    errors.append(f"Entrada {entry.pk}: delta de reserva no positivo.")
            elif entry.quantity_delta >= 0:
                errors.append(f"Entrada {entry.pk}: delta de liberación no negativo.")
        for allocation in allocations:
            expected = (
                allocation.quantity
                if allocation.status == allocation.Status.ACTIVE
                else Decimal("0")
            )
            if ledger_totals[allocation.pk] != expected:
                errors.append(f"Asignación {allocation.pk}: libro incoherente.")

        for reservation in reservations.prefetch_related("lines__allocations"):
            active = reservation.status in StockReservation.ACTIVE_STATUSES
            if (
                active
                and reservation.commercial_request.status != CommercialRequest.Status.APPROVED
            ):
                errors.append(f"{reservation.reservation_number}: solicitud no aprobada.")
            shortages = [line.shortage_quantity for line in reservation.lines.all()]
            has_shortage = any(value > 0 for value in shortages)
            if reservation.status == StockReservation.Status.RESERVED and has_shortage:
                errors.append(f"{reservation.reservation_number}: reservada con faltante.")
            if (
                reservation.status == StockReservation.Status.PARTIALLY_RESERVED
                and not has_shortage
            ):
                errors.append(f"{reservation.reservation_number}: parcial sin faltante.")
            if reservation.status in StockReservation.TERMINAL_STATUSES:
                if reservation.lines.filter(
                    allocations__status=StockReservationAllocation.Status.ACTIVE
                ).exists():
                    errors.append(
                        f"{reservation.reservation_number}: terminal con asignaciones activas."
                    )
            if active and reservation.expires_at and reservation.expires_at <= timezone.now():
                self.stderr.write(
                    self.style.WARNING(f"{reservation.reservation_number}: vencida y pendiente.")
                )

        cancelled_active = reservations.filter(
            commercial_request__status=CommercialRequest.Status.CANCELLED,
            status__in=StockReservation.ACTIVE_STATUSES,
        ).count()
        if cancelled_active:
            errors.append(f"Solicitudes canceladas con reserva activa: {cancelled_active}.")

        if errors:
            for error in errors:
                self.stderr.write(self.style.ERROR(error))
            raise CommandError(f"Se encontraron {len(errors)} inconsistencias de reservas.")
        self.stdout.write(
            self.style.SUCCESS(
                "Integridad de reservas correcta: "
                f"{reservations.count()} reservas, {allocations.count()} asignaciones, "
                f"{ledger.count()} entradas."
            )
        )
