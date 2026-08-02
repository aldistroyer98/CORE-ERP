from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.audit.models import TraceabilityAuditEvent
from apps.audit.services import record_traceability_event
from apps.catalog.models import Product
from apps.inventory.models import StockBalance
from apps.traceability.models import QualityInspection, QualityStatus
from apps.traceability.services import post_quality_inspection


class Command(BaseCommand):
    help = "Detecta lotes vencidos y, con --apply, los mueve a calidad VENCIDO."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--apply", action="store_true", help="Aplica cambios mediante inspecciones."
        )
        parser.add_argument("--actor", help="Usuario activo que autoriza la operación.")
        parser.add_argument("--product", help="Código de producto que limita el proceso.")

    def handle(self, *args, **options) -> None:
        product = None
        if options["product"]:
            product = Product.objects.filter(code__iexact=options["product"].strip()).first()
            if not product:
                raise CommandError("No existe el producto indicado.")

        actor = None
        if options["apply"]:
            if not options["actor"]:
                raise CommandError("--actor es obligatorio cuando se utiliza --apply.")
            actor = (
                get_user_model()
                .objects.filter(username__iexact=options["actor"].strip(), is_active=True)
                .first()
            )
            if not actor:
                raise CommandError("No existe un actor activo con ese nombre de usuario.")
            if not actor.has_perm("traceability.process_expired_batches"):
                raise CommandError("El actor no tiene permiso para procesar vencimientos.")

        balances = (
            StockBalance.objects.filter(
                batch__expiry_date__lt=timezone.localdate(),
                physical_quantity__gt=0,
            )
            .exclude(quality_status=QualityStatus.EXPIRED)
            .select_related("batch__product", "warehouse", "location")
            .order_by("batch__product__code", "batch__code", "warehouse__code", "location__code")
        )
        if product:
            balances = balances.filter(product=product)

        rows = list(balances)
        if not options["apply"]:
            for balance in rows:
                self.stdout.write(
                    f"{balance.batch.code}: {balance.physical_quantity} en "
                    f"{balance.warehouse.code} / {balance.get_quality_status_display()}"
                )
            self.stdout.write(
                self.style.SUCCESS(
                    f"Escaneo completado en modo lectura: {len(rows)} saldo(s) por procesar."
                )
            )
            return

        record_traceability_event(
            TraceabilityAuditEvent.EventType.EXPIRY_SCAN_COMPLETED,
            actor=actor,
            metadata={"result_count": len(rows), "product": product.code if product else ""},
        )

        processed = 0
        failures: list[str] = []
        for balance in rows:
            try:
                inspection = QualityInspection.objects.create(
                    batch=balance.batch,
                    warehouse=balance.warehouse,
                    location=balance.location,
                    source_quality_status=balance.quality_status,
                    decision=QualityInspection.Decision.MARK_EXPIRED,
                    quantity=balance.physical_quantity,
                    reason="Procesamiento de vencimiento por fecha",
                    created_by=actor,
                    updated_by=actor,
                )
                post_quality_inspection(inspection, actor)
                processed += 1
            except Exception as exc:
                failures.append(f"{balance.batch.code}: {exc}")
                self.stderr.write(self.style.ERROR(failures[-1]))
        record_traceability_event(
            TraceabilityAuditEvent.EventType.EXPIRY_PROCESS_COMPLETED,
            actor=actor,
            metadata={"processed": processed, "failed": len(failures)},
        )
        if failures:
            raise CommandError(
                f"Se procesaron {processed} saldos y fallaron {len(failures)}; revisa el detalle."
            )
        self.stdout.write(
            self.style.SUCCESS(f"Procesamiento aplicado correctamente: {processed} saldo(s).")
        )
