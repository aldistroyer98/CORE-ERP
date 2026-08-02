from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone


class Core4TraceabilityMigrationTests(TransactionTestCase):
    reset_sequences = True

    migrate_from = [
        ("traceability", None),
        ("catalog", "0001_initial"),
        ("inventory", "0001_initial"),
        ("warehouses", "0001_initial"),
        ("audit", "0004_inventoryauditevent_movement_and_more"),
    ]
    state_from = [
        ("catalog", "0001_initial"),
        ("inventory", "0001_initial"),
        ("warehouses", "0001_initial"),
        ("audit", "0004_inventoryauditevent_movement_and_more"),
    ]

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        old_apps = executor.loader.project_state(self.state_from).apps

        category = old_apps.get_model("catalog", "ProductCategory").objects.create(
            code="MIG", name="Migración"
        )
        uom = old_apps.get_model("catalog", "UnitOfMeasure").objects.create(
            code="UND-M", name="Unidad", symbol="und", allows_decimal=False
        )
        product = old_apps.get_model("catalog", "Product").objects.create(
            code="MIG-001",
            name="Producto CORE4",
            product_type="CONSUMABLE",
            category=category,
            stock_uom=uom,
            tracking_mode="NONE",
        )
        warehouse = old_apps.get_model("warehouses", "Warehouse").objects.create(
            code="MIG-WH", name="Almacén", warehouse_kind="GENERAL"
        )
        movement = old_apps.get_model("inventory", "StockMovement").objects.create(
            movement_type="RECEIPT",
            status="POSTED",
            effective_at=timezone.now(),
            posted_at=timezone.now(),
        )
        line = old_apps.get_model("inventory", "StockMovementLine").objects.create(
            movement=movement,
            line_number=1,
            product=product,
            quantity=7,
            destination_warehouse=warehouse,
        )
        balance = old_apps.get_model("inventory", "StockBalance").objects.create(
            product=product,
            warehouse=warehouse,
            physical_quantity=7,
        )
        ledger = old_apps.get_model("inventory", "StockLedgerEntry").objects.create(
            effective_at=timezone.now(),
            movement=movement,
            movement_line=line,
            entry_side="DESTINATION",
            product=product,
            warehouse=warehouse,
            quantity_delta=7,
            balance_after=7,
        )
        audit = old_apps.get_model("audit", "InventoryAuditEvent").objects.create(
            event_type="MOVEMENT_POSTED",
            movement=movement,
            metadata={"source": "CORE4"},
        )
        self.ids = {
            "movement": movement.pk,
            "line": line.pk,
            "balance": balance.pk,
            "ledger": ledger.pk,
            "audit": audit.pk,
        }

        executor = MigrationExecutor(connection)
        self.migrate_to = executor.loader.graph.leaf_nodes()
        executor.migrate(self.migrate_to)
        self.apps = executor.loader.project_state(self.migrate_to).apps

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_core4_rows_are_preserved_and_released_without_fake_identities(self):
        line = self.apps.get_model("inventory", "StockMovementLine").objects.get(
            pk=self.ids["line"]
        )
        balance = self.apps.get_model("inventory", "StockBalance").objects.get(
            pk=self.ids["balance"]
        )
        ledger = self.apps.get_model("inventory", "StockLedgerEntry").objects.get(
            pk=self.ids["ledger"]
        )
        assert line.batch_id is None
        assert line.serial_number_id is None
        assert line.source_quality_status == ""
        assert line.destination_quality_status == "RELEASED"
        assert balance.batch_id is None
        assert balance.serial_number_id is None
        assert balance.quality_status == "RELEASED"
        assert ledger.batch_id is None
        assert ledger.serial_number_id is None
        assert ledger.quality_status == "RELEASED"
        assert (
            self.apps.get_model("inventory", "StockMovement")
            .objects.filter(pk=self.ids["movement"], status="POSTED")
            .exists()
        )
        assert (
            self.apps.get_model("audit", "InventoryAuditEvent")
            .objects.filter(pk=self.ids["audit"], metadata={"source": "CORE4"})
            .exists()
        )
        assert self.apps.get_model("traceability", "Batch").objects.count() == 0
        assert self.apps.get_model("traceability", "SerialNumber").objects.count() == 0
