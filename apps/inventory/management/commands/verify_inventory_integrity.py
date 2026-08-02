from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, F, Sum

from apps.catalog.models import Product
from apps.inventory.models import StockBalance, StockLedgerEntry, StockMovement


class Command(BaseCommand):
    help = "Verifica, sin modificar datos, que balance, kardex y movimientos sean coherentes."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--product", help="Código de producto que limita la verificación.")

    def handle(self, *args, **options) -> None:
        product = None
        if options["product"]:
            product = Product.objects.filter(code__iexact=options["product"].strip()).first()
            if not product:
                raise CommandError("No existe el producto indicado.")

        balances = StockBalance.objects.all()
        ledger = StockLedgerEntry.objects.all()
        movements = StockMovement.objects.all()
        if product:
            balances = balances.filter(product=product)
            ledger = ledger.filter(product=product)
            movements = movements.filter(lines__product=product).distinct()

        errors: list[str] = []
        ledger_totals = {
            (row["product_id"], row["warehouse_id"], row["location_id"]): row["total"]
            for row in ledger.values("product_id", "warehouse_id", "location_id").annotate(
                total=Sum("quantity_delta")
            )
        }
        balance_values = {
            (row["product_id"], row["warehouse_id"], row["location_id"]): row["physical_quantity"]
            for row in balances.values(
                "product_id", "warehouse_id", "location_id", "physical_quantity"
            )
        }
        for key in sorted(set(ledger_totals) | set(balance_values), key=lambda item: str(item)):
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

        negative_available = balances.filter(
            physical_quantity__lt=F("reserved_quantity") + F("blocked_quantity")
        ).count()
        if negative_available:
            errors.append(f"Balances con disponible negativo: {negative_available}.")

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

        if errors:
            for error in errors:
                self.stderr.write(self.style.ERROR(error))
            raise CommandError(f"Se encontraron {len(errors)} inconsistencias de inventario.")

        total = sum(ledger_totals.values(), Decimal("0"))
        scope = f" para {product.code}" if product else ""
        self.stdout.write(
            self.style.SUCCESS(
                f"Integridad de inventario correcta{scope}: "
                f"{balances.count()} saldos, {ledger.count()} entradas, suma neta {total}."
            )
        )
