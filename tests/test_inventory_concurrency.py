from decimal import Decimal
from queue import Queue
from threading import Barrier, Thread

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TransactionTestCase

from apps.catalog.models import Product, ProductCategory, UnitOfMeasure
from apps.inventory.models import StockBalance, StockLedgerEntry, StockMovement, StockMovementLine
from apps.inventory.services import post_stock_movement
from apps.warehouses.models import Warehouse


class InventoryConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.actor = get_user_model().objects.create_superuser(
            username="concurrency-admin", email="concurrency@example.invalid", password="Test!2468"
        )
        category = ProductCategory.objects.create(code="CON", name="Concurrencia")
        unit = UnitOfMeasure.objects.create(
            code="UND-C", name="Unidad concurrencia", symbol="und", allows_decimal=False
        )
        self.product = Product.objects.create(
            code="CON-001",
            name="Producto concurrente",
            product_type=Product.ProductType.CONSUMABLE,
            category=category,
            stock_uom=unit,
            tracking_mode=Product.TrackingMode.NONE,
        )
        self.second_product = Product.objects.create(
            code="CON-002",
            name="Segundo producto",
            product_type=Product.ProductType.CONSUMABLE,
            category=category,
            stock_uom=unit,
            tracking_mode=Product.TrackingMode.NONE,
        )
        self.warehouse_a = Warehouse.objects.create(
            code="CON-A", name="Almacén A", warehouse_kind=Warehouse.WarehouseKind.GENERAL
        )
        self.warehouse_b = Warehouse.objects.create(
            code="CON-B", name="Almacén B", warehouse_kind=Warehouse.WarehouseKind.GENERAL
        )

    def movement(self, movement_type, quantity, *, product=None, source=None, destination=None):
        movement = StockMovement.objects.create(
            movement_type=movement_type,
            created_by=self.actor,
            updated_by=self.actor,
        )
        StockMovementLine.objects.create(
            movement=movement,
            line_number=1,
            product=product or self.product,
            quantity=Decimal(quantity),
            source_warehouse=source,
            destination_warehouse=destination,
        )
        return movement

    def post_in_threads(self, movement_ids):
        barrier = Barrier(len(movement_ids))
        results = Queue()

        def worker(movement_id):
            connections.close_all()
            actor = get_user_model().objects.get(pk=self.actor.pk)
            try:
                barrier.wait(timeout=5)
                result = post_stock_movement(movement_id, actor)
                results.put(("ok", result.already_posted))
            except Exception as exc:
                results.put(("error", type(exc).__name__))
            finally:
                connections.close_all()

        threads = [
            Thread(target=worker, args=(movement_id,), daemon=True) for movement_id in movement_ids
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
            self.assertFalse(thread.is_alive(), "La operación concurrente excedió el timeout.")
        return [results.get_nowait() for _ in threads]

    def seed(self, quantity=10, *, product=None, warehouse=None):
        movement = self.movement(
            StockMovement.MovementType.RECEIPT,
            quantity,
            product=product,
            destination=warehouse or self.warehouse_a,
        )
        post_stock_movement(movement, self.actor)

    def test_two_issues_cannot_consume_the_same_last_units(self):
        self.seed(10)
        first = self.movement(StockMovement.MovementType.ISSUE, 8, source=self.warehouse_a)
        second = self.movement(StockMovement.MovementType.ISSUE, 8, source=self.warehouse_a)

        results = self.post_in_threads([first.pk, second.pk])

        self.assertEqual(sum(result[0] == "ok" for result in results), 1)
        self.assertEqual(
            StockBalance.objects.get(
                product=self.product, warehouse=self.warehouse_a
            ).physical_quantity,
            2,
        )

    def test_same_movement_concurrent_post_is_idempotent(self):
        movement = self.movement(
            StockMovement.MovementType.RECEIPT, 10, destination=self.warehouse_a
        )

        results = self.post_in_threads([movement.pk, movement.pk])

        self.assertEqual(sorted(results), [("ok", False), ("ok", True)])
        self.assertEqual(StockLedgerEntry.objects.filter(movement=movement).count(), 1)
        self.assertEqual(
            StockBalance.objects.get(
                product=self.product, warehouse=self.warehouse_a
            ).physical_quantity,
            10,
        )

    def test_concurrent_receipts_create_one_missing_balance(self):
        first = self.movement(StockMovement.MovementType.RECEIPT, 4, destination=self.warehouse_a)
        second = self.movement(StockMovement.MovementType.RECEIPT, 6, destination=self.warehouse_a)

        results = self.post_in_threads([first.pk, second.pk])

        self.assertTrue(all(result[0] == "ok" for result in results))
        self.assertEqual(
            StockBalance.objects.filter(product=self.product, warehouse=self.warehouse_a).count(), 1
        )
        self.assertEqual(
            StockBalance.objects.get(
                product=self.product, warehouse=self.warehouse_a
            ).physical_quantity,
            10,
        )

    def test_shared_cross_transfers_use_deterministic_locks_without_deadlock(self):
        self.seed(10, warehouse=self.warehouse_a)
        self.seed(10, warehouse=self.warehouse_b)
        first = self.movement(
            StockMovement.MovementType.TRANSFER,
            5,
            source=self.warehouse_a,
            destination=self.warehouse_b,
        )
        second = self.movement(
            StockMovement.MovementType.TRANSFER,
            7,
            source=self.warehouse_b,
            destination=self.warehouse_a,
        )

        results = self.post_in_threads([first.pk, second.pk])

        self.assertTrue(all(result[0] == "ok" for result in results))
        balances = StockBalance.objects.filter(product=self.product)
        self.assertEqual(sum(item.physical_quantity for item in balances), 20)
        self.assertEqual(
            balances.get(warehouse=self.warehouse_a).physical_quantity,
            12,
        )
        self.assertEqual(
            balances.get(warehouse=self.warehouse_b).physical_quantity,
            8,
        )

    def test_multi_product_transfers_lock_products_in_stable_order(self):
        for product in (self.product, self.second_product):
            self.seed(10, product=product, warehouse=self.warehouse_a)
            self.seed(10, product=product, warehouse=self.warehouse_b)
        first = self.movement(
            StockMovement.MovementType.TRANSFER,
            2,
            product=self.second_product,
            source=self.warehouse_a,
            destination=self.warehouse_b,
        )
        StockMovementLine.objects.create(
            movement=first,
            line_number=2,
            product=self.product,
            quantity=2,
            source_warehouse=self.warehouse_a,
            destination_warehouse=self.warehouse_b,
        )
        second = self.movement(
            StockMovement.MovementType.TRANSFER,
            3,
            product=self.product,
            source=self.warehouse_b,
            destination=self.warehouse_a,
        )
        StockMovementLine.objects.create(
            movement=second,
            line_number=2,
            product=self.second_product,
            quantity=3,
            source_warehouse=self.warehouse_b,
            destination_warehouse=self.warehouse_a,
        )

        results = self.post_in_threads([first.pk, second.pk])

        self.assertTrue(all(result[0] == "ok" for result in results))
        for product in (self.product, self.second_product):
            self.assertEqual(
                sum(
                    item.physical_quantity for item in StockBalance.objects.filter(product=product)
                ),
                20,
            )
