from datetime import timedelta
from decimal import Decimal
from queue import Queue
from threading import Barrier, Thread

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TransactionTestCase
from django.utils import timezone

from apps.catalog.models import Product, ProductCategory, UnitOfMeasure
from apps.inventory.models import StockBalance, StockLedgerEntry, StockMovement, StockMovementLine
from apps.inventory.services import post_stock_movement
from apps.traceability.models import Batch, QualityInspection, QualityStatus, SerialNumber
from apps.traceability.services import post_quality_inspection
from apps.warehouses.models import Warehouse


class TraceabilityConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.actor = get_user_model().objects.create_superuser(
            username="trace-concurrency",
            email="trace-concurrency@example.invalid",
            password="Test!2468",
        )
        category = ProductCategory.objects.create(code="TRC", name="Trazabilidad concurrente")
        unit = UnitOfMeasure.objects.create(
            code="UND-TRC", name="Unidad", symbol="und", allows_decimal=False
        )
        self.batch_product = Product.objects.create(
            code="TRC-B",
            name="Producto por lote concurrente",
            product_type=Product.ProductType.CONSUMABLE,
            category=category,
            stock_uom=unit,
            tracking_mode=Product.TrackingMode.BATCH,
        )
        self.serial_product = Product.objects.create(
            code="TRC-S",
            name="Producto serial concurrente",
            product_type=Product.ProductType.MEDICAL_EQUIPMENT,
            category=category,
            stock_uom=unit,
            tracking_mode=Product.TrackingMode.SERIAL,
        )
        self.batch = Batch.objects.create(
            product=self.batch_product,
            code="TRC-LOT",
            expiry_date=timezone.localdate() + timedelta(days=100),
        )
        self.serial = SerialNumber.objects.create(
            product=self.serial_product, serial_number="TRC-SN"
        )
        self.warehouse_a = Warehouse.objects.create(
            code="TRC-A", name="Almacén A", warehouse_kind=Warehouse.WarehouseKind.GENERAL
        )
        self.warehouse_b = Warehouse.objects.create(
            code="TRC-B", name="Almacén B", warehouse_kind=Warehouse.WarehouseKind.GENERAL
        )

    def movement(
        self,
        movement_type,
        quantity,
        *,
        identity,
        source=None,
        source_quality="",
        destination=None,
        destination_quality="",
    ):
        product = identity.product
        movement = StockMovement.objects.create(
            movement_type=movement_type,
            reason=(
                "Preparación concurrente"
                if movement_type
                in {
                    StockMovement.MovementType.ADJUSTMENT_IN,
                    StockMovement.MovementType.ADJUSTMENT_OUT,
                }
                else ""
            ),
            created_by=self.actor,
            updated_by=self.actor,
        )
        StockMovementLine.objects.create(
            movement=movement,
            line_number=1,
            product=product,
            batch=identity if isinstance(identity, Batch) else None,
            serial_number=identity if isinstance(identity, SerialNumber) else None,
            quantity=Decimal(quantity),
            source_warehouse=source,
            source_quality_status=source_quality,
            destination_warehouse=destination,
            destination_quality_status=destination_quality,
        )
        return movement

    def run_concurrently(self, work_items):
        barrier = Barrier(len(work_items))
        results = Queue()

        def worker(function, object_id):
            connections.close_all()
            actor = get_user_model().objects.get(pk=self.actor.pk)
            try:
                barrier.wait(timeout=5)
                result = function(object_id, actor)
                results.put(("ok", getattr(result, "already_posted", False)))
            except Exception as exc:
                results.put(("error", type(exc).__name__))
            finally:
                connections.close_all()

        threads = [Thread(target=worker, args=item, daemon=True) for item in work_items]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
            self.assertFalse(thread.is_alive(), "La operación concurrente excedió el timeout.")
        return [results.get_nowait() for _ in threads]

    def seed(self, identity, quantity, warehouse, quality=QualityStatus.RELEASED):
        movement = self.movement(
            StockMovement.MovementType.ADJUSTMENT_IN,
            quantity,
            identity=identity,
            destination=warehouse,
            destination_quality=quality,
        )
        post_stock_movement(movement, self.actor)

    def test_two_simultaneous_receipts_of_same_serial_leave_one_unit(self):
        first = self.movement(
            StockMovement.MovementType.RECEIPT,
            1,
            identity=self.serial,
            destination=self.warehouse_a,
            destination_quality=QualityStatus.RELEASED,
        )
        second = self.movement(
            StockMovement.MovementType.RECEIPT,
            1,
            identity=self.serial,
            destination=self.warehouse_b,
            destination_quality=QualityStatus.RELEASED,
        )
        results = self.run_concurrently(
            [(post_stock_movement, first.pk), (post_stock_movement, second.pk)]
        )
        self.assertEqual(sum(item[0] == "ok" for item in results), 1)
        self.assertEqual(
            sum(
                StockBalance.objects.filter(serial_number=self.serial).values_list(
                    "physical_quantity", flat=True
                ),
                Decimal("0"),
            ),
            1,
        )

    def test_two_simultaneous_serial_issues_only_one_completes(self):
        self.seed(self.serial, 1, self.warehouse_a)
        movements = [
            self.movement(
                StockMovement.MovementType.ISSUE,
                1,
                identity=self.serial,
                source=self.warehouse_a,
                source_quality=QualityStatus.RELEASED,
            )
            for _ in range(2)
        ]
        results = self.run_concurrently(
            [(post_stock_movement, movement.pk) for movement in movements]
        )
        self.assertEqual(sum(item[0] == "ok" for item in results), 1)
        self.assertEqual(
            StockBalance.objects.get(
                serial_number=self.serial,
                warehouse=self.warehouse_a,
                quality_status=QualityStatus.RELEASED,
            ).physical_quantity,
            0,
        )

    def test_simultaneous_batch_issues_cannot_exceed_allocatable(self):
        self.seed(self.batch, 10, self.warehouse_a)
        movements = [
            self.movement(
                StockMovement.MovementType.ISSUE,
                8,
                identity=self.batch,
                source=self.warehouse_a,
                source_quality=QualityStatus.RELEASED,
            )
            for _ in range(2)
        ]
        results = self.run_concurrently(
            [(post_stock_movement, movement.pk) for movement in movements]
        )
        self.assertEqual(sum(item[0] == "ok" for item in results), 1)
        self.assertEqual(
            StockBalance.objects.get(
                batch=self.batch,
                warehouse=self.warehouse_a,
                quality_status=QualityStatus.RELEASED,
            ).physical_quantity,
            2,
        )

    def test_two_quality_releases_cannot_exceed_quarantine(self):
        self.seed(self.batch, 10, self.warehouse_a, QualityStatus.QUARANTINE)
        inspections = [
            QualityInspection.objects.create(
                batch=self.batch,
                warehouse=self.warehouse_a,
                source_quality_status=QualityStatus.QUARANTINE,
                decision=QualityInspection.Decision.RELEASE,
                quantity=8,
                reason="Liberación concurrente",
            )
            for _ in range(2)
        ]
        results = self.run_concurrently(
            [(post_quality_inspection, inspection.pk) for inspection in inspections]
        )
        self.assertEqual(sum(item[0] == "ok" for item in results), 1)
        self.assertEqual(
            StockBalance.objects.get(
                batch=self.batch, quality_status=QualityStatus.RELEASED
            ).physical_quantity,
            8,
        )

    def test_quality_change_and_issue_on_same_batch_serialize(self):
        self.seed(self.batch, 10, self.warehouse_a)
        inspection = QualityInspection.objects.create(
            batch=self.batch,
            warehouse=self.warehouse_a,
            source_quality_status=QualityStatus.RELEASED,
            decision=QualityInspection.Decision.BLOCK,
            quantity=6,
            reason="Bloqueo concurrente",
        )
        issue = self.movement(
            StockMovement.MovementType.ISSUE,
            6,
            identity=self.batch,
            source=self.warehouse_a,
            source_quality=QualityStatus.RELEASED,
        )
        results = self.run_concurrently(
            [(post_quality_inspection, inspection.pk), (post_stock_movement, issue.pk)]
        )
        self.assertEqual(sum(item[0] == "ok" for item in results), 1)
        released = StockBalance.objects.get(
            batch=self.batch, quality_status=QualityStatus.RELEASED
        ).physical_quantity
        self.assertEqual(released, 4)

    def test_concurrent_traceable_balance_creation_keeps_one_row(self):
        movements = [
            self.movement(
                StockMovement.MovementType.ADJUSTMENT_IN,
                quantity,
                identity=self.batch,
                destination=self.warehouse_a,
                destination_quality=QualityStatus.RELEASED,
            )
            for quantity in (4, 6)
        ]
        results = self.run_concurrently(
            [(post_stock_movement, movement.pk) for movement in movements]
        )
        self.assertTrue(all(item[0] == "ok" for item in results))
        balances = StockBalance.objects.filter(
            batch=self.batch,
            warehouse=self.warehouse_a,
            quality_status=QualityStatus.RELEASED,
        )
        self.assertEqual(balances.count(), 1)
        self.assertEqual(balances.get().physical_quantity, 10)

    def test_cross_batch_transfers_do_not_deadlock(self):
        self.seed(self.batch, 10, self.warehouse_a)
        self.seed(self.batch, 10, self.warehouse_b)
        first = self.movement(
            StockMovement.MovementType.TRANSFER,
            4,
            identity=self.batch,
            source=self.warehouse_a,
            source_quality=QualityStatus.RELEASED,
            destination=self.warehouse_b,
            destination_quality=QualityStatus.RELEASED,
        )
        second = self.movement(
            StockMovement.MovementType.TRANSFER,
            7,
            identity=self.batch,
            source=self.warehouse_b,
            source_quality=QualityStatus.RELEASED,
            destination=self.warehouse_a,
            destination_quality=QualityStatus.RELEASED,
        )
        results = self.run_concurrently(
            [(post_stock_movement, first.pk), (post_stock_movement, second.pk)]
        )
        self.assertTrue(all(item[0] == "ok" for item in results))
        balances = StockBalance.objects.filter(
            batch=self.batch, quality_status=QualityStatus.RELEASED
        )
        self.assertEqual(sum(item.physical_quantity for item in balances), 20)

    def test_repeated_concurrent_traceable_post_is_idempotent(self):
        movement = self.movement(
            StockMovement.MovementType.ADJUSTMENT_IN,
            3,
            identity=self.batch,
            destination=self.warehouse_a,
            destination_quality=QualityStatus.RELEASED,
        )
        results = self.run_concurrently(
            [(post_stock_movement, movement.pk), (post_stock_movement, movement.pk)]
        )
        self.assertEqual(sorted(results), [("ok", False), ("ok", True)])
        self.assertEqual(StockLedgerEntry.objects.filter(movement=movement).count(), 1)
