from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class Core6ToCore7MigrationTests(TransactionTestCase):
    reset_sequences = True

    migrate_from = [
        ("reservations", None),
        ("warehouses", "0001_initial"),
        ("inventory", "0003_stockbalance_batch_stockbalance_quality_status_and_more"),
        ("audit", "0008_commercialrequestauditevent_commercial_request_and_more"),
    ]

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        old_apps = executor.loader.project_state(self.migrate_from[1:]).apps
        category = old_apps.get_model("catalog", "ProductCategory").objects.create(
            code="RSV-MIG", name="Migración de reservas"
        )
        uom = old_apps.get_model("catalog", "UnitOfMeasure").objects.create(
            code="RSV-MIG-U", name="Unidad", symbol="und", allows_decimal=False
        )
        product = old_apps.get_model("catalog", "Product").objects.create(
            code="RSV-MIG-P",
            name="Producto CORE6",
            product_type="CONSUMABLE",
            category=category,
            stock_uom=uom,
            tracking_mode="NONE",
        )
        valid = old_apps.get_model("warehouses", "Warehouse").objects.create(
            code="RSV-MIG-G", name="General", warehouse_kind="GENERAL"
        )
        invalid = old_apps.get_model("warehouses", "Warehouse").objects.create(
            code="RSV-MIG-Q", name="Cuarentena", warehouse_kind="QUARANTINE"
        )
        balance = old_apps.get_model("inventory", "StockBalance").objects.create(
            product=product,
            warehouse=valid,
            quality_status="RELEASED",
            physical_quantity=7,
            reserved_quantity=0,
            blocked_quantity=0,
        )
        self.ids = {"valid": valid.pk, "invalid": invalid.pk, "balance": balance.pk}
        executor = MigrationExecutor(connection)
        self.migrate_to = executor.loader.graph.leaf_nodes()
        executor.migrate(self.migrate_to)
        self.apps = executor.loader.project_state(self.migrate_to).apps

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_core6_ids_quantities_and_warehouse_policy_are_preserved(self):
        Warehouse = self.apps.get_model("warehouses", "Warehouse")
        StockBalance = self.apps.get_model("inventory", "StockBalance")
        valid = Warehouse.objects.get(pk=self.ids["valid"])
        invalid = Warehouse.objects.get(pk=self.ids["invalid"])
        balance = StockBalance.objects.get(pk=self.ids["balance"])
        self.assertTrue(valid.allows_commercial_reservations)
        self.assertFalse(invalid.allows_commercial_reservations)
        self.assertEqual(valid.reservation_priority, 100)
        self.assertEqual(invalid.reservation_priority, 100)
        self.assertEqual(balance.physical_quantity, 7)
        self.assertEqual(balance.reserved_quantity, 0)
        self.assertEqual(balance.blocked_quantity, 0)
        self.assertEqual(self.apps.get_model("reservations", "StockReservation").objects.count(), 0)
