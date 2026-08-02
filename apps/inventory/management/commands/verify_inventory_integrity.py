from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, F, Q, Sum
from django.utils import timezone

from apps.catalog.models import Product
from apps.inventory.models import (
    StockBalance,
    StockLedgerEntry,
    StockMovement,
    StockMovementLine,
)
from apps.reservations.models import StockReservationAllocation
from apps.traceability.models import Batch, QualityInspection, QualityStatus, SerialNumber


class Command(BaseCommand):
    help = "Verifica, sin modificar datos, balance, kardex, trazabilidad y calidad."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--product", help="Código de producto que limita la verificación.")
        parser.add_argument("--batch", help="Código de lote que limita la verificación.")
        parser.add_argument("--serial", help="Número de serie que limita la verificación.")

    @staticmethod
    def _single_identity(queryset, message: str):
        if queryset.count() != 1:
            raise CommandError(message)
        return queryset.get()

    def handle(self, *args, **options) -> None:
        if options["batch"] and options["serial"]:
            raise CommandError("--batch y --serial no pueden utilizarse simultáneamente.")
        product = None
        if options["product"]:
            product = Product.objects.filter(code__iexact=options["product"].strip()).first()
            if not product:
                raise CommandError("No existe el producto indicado.")

        batch = None
        if options["batch"]:
            query = Batch.objects.filter(code__iexact=options["batch"].strip())
            if product:
                query = query.filter(product=product)
            batch = self._single_identity(
                query,
                "El lote no existe o no es unívoco; indica también --product.",
            )

        serial = None
        if options["serial"]:
            query = SerialNumber.objects.filter(serial_number__iexact=options["serial"].strip())
            if product:
                query = query.filter(product=product)
            serial = self._single_identity(
                query,
                "La serie no existe o no es unívoca; indica también --product.",
            )

        balances = StockBalance.objects.all()
        ledger = StockLedgerEntry.objects.all()
        movements = StockMovement.objects.all()
        lines = StockMovementLine.objects.all()
        inspections = QualityInspection.objects.all()
        if product:
            balances = balances.filter(product=product)
            ledger = ledger.filter(product=product)
            movements = movements.filter(lines__product=product).distinct()
            lines = lines.filter(product=product)
            inspections = inspections.filter(
                Q(batch__product=product) | Q(serial_number__product=product)
            )
        if batch:
            balances = balances.filter(batch=batch)
            ledger = ledger.filter(batch=batch)
            movements = movements.filter(lines__batch=batch).distinct()
            lines = lines.filter(batch=batch)
            inspections = inspections.filter(batch=batch)
        if serial:
            balances = balances.filter(serial_number=serial)
            ledger = ledger.filter(serial_number=serial)
            movements = movements.filter(lines__serial_number=serial).distinct()
            lines = lines.filter(serial_number=serial)
            inspections = inspections.filter(serial_number=serial)

        errors: list[str] = []
        dimension_fields = (
            "product_id",
            "warehouse_id",
            "location_id",
            "batch_id",
            "serial_number_id",
            "quality_status",
        )
        ledger_totals = {
            tuple(row[field] for field in dimension_fields): row["total"]
            for row in ledger.values(*dimension_fields).annotate(total=Sum("quantity_delta"))
        }
        balance_values = {
            tuple(row[field] for field in dimension_fields): row["physical_quantity"]
            for row in balances.values(*dimension_fields, "physical_quantity")
        }
        for key in sorted(set(ledger_totals) | set(balance_values), key=str):
            ledger_total = ledger_totals.get(key)
            balance_total = balance_values.get(key)
            if ledger_total is None:
                errors.append(f"Saldo sin correspondencia en kardex: {key}.")
            elif balance_total is None:
                errors.append(f"Kardex sin saldo proyectado: {key}.")
            elif ledger_total != balance_total:
                errors.append(
                    f"Diferencia para {key}: kardex={ledger_total}, balance={balance_total}."
                )

        invalid_balance_identity = balances.filter(
            Q(product__tracking_mode=Product.TrackingMode.NONE)
            & (Q(batch__isnull=False) | Q(serial_number__isnull=False))
            | Q(product__tracking_mode=Product.TrackingMode.BATCH)
            & (Q(batch__isnull=True) | Q(serial_number__isnull=False))
            | Q(product__tracking_mode=Product.TrackingMode.SERIAL)
            & (Q(serial_number__isnull=True) | Q(batch__isnull=False))
            | Q(batch__isnull=False) & ~Q(batch__product_id=F("product_id"))
            | Q(serial_number__isnull=False) & ~Q(serial_number__product_id=F("product_id"))
        ).count()
        if invalid_balance_identity:
            errors.append(f"Balances con identidad trazable inválida: {invalid_balance_identity}.")

        invalid_ledger_identity = ledger.filter(
            Q(product__tracking_mode=Product.TrackingMode.NONE)
            & (Q(batch__isnull=False) | Q(serial_number__isnull=False))
            | Q(product__tracking_mode=Product.TrackingMode.BATCH)
            & (Q(batch__isnull=True) | Q(serial_number__isnull=False))
            | Q(product__tracking_mode=Product.TrackingMode.SERIAL)
            & (Q(serial_number__isnull=True) | Q(batch__isnull=False))
            | Q(batch__isnull=False) & ~Q(batch__product_id=F("product_id"))
            | Q(serial_number__isnull=False) & ~Q(serial_number__product_id=F("product_id"))
        ).count()
        if invalid_ledger_identity:
            errors.append(f"Kardex con identidad trazable inválida: {invalid_ledger_identity}.")

        invalid_line_identity = lines.filter(
            Q(product__tracking_mode=Product.TrackingMode.NONE)
            & (Q(batch__isnull=False) | Q(serial_number__isnull=False))
            | Q(product__tracking_mode=Product.TrackingMode.BATCH)
            & (Q(batch__isnull=True) | Q(serial_number__isnull=False))
            | Q(product__tracking_mode=Product.TrackingMode.SERIAL)
            & (Q(serial_number__isnull=True) | Q(batch__isnull=False))
            | Q(batch__isnull=False) & ~Q(batch__product_id=F("product_id"))
            | Q(serial_number__isnull=False) & ~Q(serial_number__product_id=F("product_id"))
        ).count()
        if invalid_line_identity:
            errors.append(f"Líneas con identidad trazable inválida: {invalid_line_identity}.")

        invalid_quality_values = balances.exclude(quality_status__in=QualityStatus.values).count()
        invalid_quality_values += ledger.exclude(quality_status__in=QualityStatus.values).count()
        if invalid_quality_values:
            errors.append(f"Registros con estado de calidad inválido: {invalid_quality_values}.")

        negative_available = balances.filter(
            physical_quantity__lt=F("reserved_quantity") + F("blocked_quantity")
        ).count()
        if negative_available:
            errors.append(f"Balances con disponible negativo: {negative_available}.")

        reserved_support: dict[int, Decimal] = {}
        for allocation in StockReservationAllocation.objects.filter(
            status__in=StockReservationAllocation.ACTIVE_STATUSES
        ).with_consumed_quantity():
            reserved_support[allocation.stock_balance_id] = (
                reserved_support.get(allocation.stock_balance_id, Decimal("0"))
                + allocation.active_quantity
            )
        for balance in balances:
            expected_reserved = reserved_support.get(balance.pk, Decimal("0"))
            if balance.reserved_quantity != expected_reserved:
                errors.append(
                    f"Saldo {balance.pk} sin soporte coherente de reservas: "
                    f"saldo={balance.reserved_quantity}, asignaciones={expected_reserved}."
                )

        invalid_quality_blocking = balances.exclude(
            Q(quality_status=QualityStatus.RELEASED, blocked_quantity=0)
            | (
                ~Q(quality_status=QualityStatus.RELEASED)
                & Q(blocked_quantity=F("physical_quantity"))
            )
        ).count()
        if invalid_quality_blocking:
            errors.append(
                f"Balances con bloqueo incoherente con calidad: {invalid_quality_blocking}."
            )

        serial_overstock = (
            balances.filter(serial_number__isnull=False)
            .values("serial_number_id")
            .annotate(total=Sum("physical_quantity"))
            .filter(total__gt=1)
            .count()
        )
        if serial_overstock:
            errors.append(f"Series con existencia total mayor que uno: {serial_overstock}.")
        serial_multiple_places = (
            balances.filter(serial_number__isnull=False, physical_quantity__gt=0)
            .values("serial_number_id")
            .annotate(total=Count("pk"))
            .filter(total__gt=1)
            .count()
        )
        if serial_multiple_places:
            errors.append(f"Series presentes en más de un saldo: {serial_multiple_places}.")
        invalid_serial_rows = (
            balances.filter(serial_number__isnull=False)
            .exclude(physical_quantity__in=(0, 1))
            .count()
        )
        if invalid_serial_rows:
            errors.append(f"Saldos seriales fuera del rango 0..1: {invalid_serial_rows}.")

        expired_allocatable = (
            balances.with_allocatable()
            .filter(batch__expiry_date__lt=timezone.localdate(), _allocatable_quantity__gt=0)
            .count()
        )
        if expired_allocatable:
            errors.append(f"Lotes vencidos con cantidad asignable: {expired_allocatable}.")

        duplicates = (
            ledger.values("movement_line_id", "entry_side")
            .annotate(total=Count("pk"))
            .filter(total__gt=1)
            .count()
        )
        if duplicates:
            errors.append(f"Entradas duplicadas: {duplicates}.")

        posted_without_ledger = movements.filter(
            status=StockMovement.Status.POSTED, ledger_entries__isnull=True
        ).count()
        if posted_without_ledger:
            errors.append(f"Movimientos publicados sin kardex: {posted_without_ledger}.")
        draft_with_ledger = (
            movements.filter(status=StockMovement.Status.DRAFT, ledger_entries__isnull=False)
            .distinct()
            .count()
        )
        if draft_with_ledger:
            errors.append(f"Borradores con entradas de kardex: {draft_with_ledger}.")
        reversed_without_valid_reversal = (
            movements.filter(status=StockMovement.Status.REVERSED)
            .exclude(reversal__status=StockMovement.Status.POSTED)
            .count()
        )
        if reversed_without_valid_reversal:
            errors.append(
                f"Movimientos revertidos sin reversión válida: {reversed_without_valid_reversal}."
            )

        quality_movements = movements.filter(
            movement_type=StockMovement.MovementType.QUALITY_CHANGE
        )
        unbalanced_quality = (
            quality_movements.annotate(net=Sum("ledger_entries__quantity_delta"))
            .exclude(net=0)
            .count()
        )
        if unbalanced_quality:
            errors.append(f"Cambios de calidad físicamente desequilibrados: {unbalanced_quality}.")
        quality_without_inspection = quality_movements.filter(
            quality_inspection__isnull=True
        ).count()
        if quality_without_inspection:
            errors.append(
                f"Cambios de calidad sin inspección asociada: {quality_without_inspection}."
            )
        posted_inspections_without_movement = (
            inspections.filter(
                status=QualityInspection.Status.POSTED,
            )
            .filter(
                Q(generated_movement__isnull=True)
                | ~Q(generated_movement__movement_type=StockMovement.MovementType.QUALITY_CHANGE)
                | ~Q(generated_movement__status=StockMovement.Status.POSTED)
            )
            .count()
        )
        if posted_inspections_without_movement:
            errors.append(
                "Inspecciones publicadas sin movimiento de calidad válido: "
                f"{posted_inspections_without_movement}."
            )

        if errors:
            for error in errors:
                self.stderr.write(self.style.ERROR(error))
            raise CommandError(f"Se encontraron {len(errors)} inconsistencias de inventario.")

        total = sum(ledger_totals.values(), Decimal("0"))
        scope_parts = [
            value
            for value in (
                product.code if product else "",
                f"lote {batch.code}" if batch else "",
                f"serie {serial.serial_number}" if serial else "",
            )
            if value
        ]
        scope = f" para {', '.join(scope_parts)}" if scope_parts else ""
        self.stdout.write(
            self.style.SUCCESS(
                f"Integridad de inventario correcta{scope}: "
                f"{balances.count()} saldos, {ledger.count()} entradas, suma neta {total}."
            )
        )
