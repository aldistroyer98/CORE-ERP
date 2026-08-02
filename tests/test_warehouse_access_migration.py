from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class WarehouseAccessMigrationTests(TransactionTestCase):
    reset_sequences = True

    migrate_from = [("warehouses", "0002_warehouse_allows_commercial_reservations_and_more")]

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        old_apps = executor.loader.project_state(
            [
                ("users", "0002_user_security_fields"),
                ("warehouses", "0002_warehouse_allows_commercial_reservations_and_more"),
            ]
        ).apps
        User = old_apps.get_model("users", "User")
        Warehouse = old_apps.get_model("warehouses", "Warehouse")
        active = User.objects.create(username="migration-active", is_active=True)
        inactive = User.objects.create(username="migration-inactive", is_active=False)
        unassigned = User.objects.create(username="migration-unassigned", is_active=True)
        active_warehouse = Warehouse.objects.create(
            code="ACL-MIG-A",
            name="Responsable activo",
            warehouse_kind="GENERAL",
            responsible_user=active,
        )
        inactive_user_warehouse = Warehouse.objects.create(
            code="ACL-MIG-I",
            name="Responsable inactivo",
            warehouse_kind="GENERAL",
            responsible_user=inactive,
        )
        inactive_warehouse = Warehouse.objects.create(
            code="ACL-MIG-W",
            name="Almacén inactivo",
            warehouse_kind="GENERAL",
            responsible_user=active,
            is_active=False,
        )
        self.ids = {
            "active_user": active.pk,
            "inactive_user": inactive.pk,
            "unassigned_user": unassigned.pk,
            "active_warehouse": active_warehouse.pk,
            "inactive_user_warehouse": inactive_user_warehouse.pk,
            "inactive_warehouse": inactive_warehouse.pk,
        }
        executor = MigrationExecutor(connection)
        self.migrate_to = executor.loader.graph.leaf_nodes()
        executor.migrate(self.migrate_to)
        self.apps = executor.loader.project_state(self.migrate_to).apps

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_responsible_users_receive_manage_without_unsafe_activation(self):
        Access = self.apps.get_model("warehouses", "WarehouseUserAccess")
        active = Access.objects.get(warehouse_id=self.ids["active_warehouse"])
        inactive = Access.objects.get(warehouse_id=self.ids["inactive_user_warehouse"])
        self.assertEqual(active.user_id, self.ids["active_user"])
        self.assertEqual(active.access_level, "MANAGE")
        self.assertTrue(active.is_active)
        self.assertEqual(inactive.user_id, self.ids["inactive_user"])
        self.assertEqual(inactive.access_level, "MANAGE")
        self.assertFalse(inactive.is_active)
        self.assertFalse(
            Access.objects.filter(warehouse_id=self.ids["inactive_warehouse"]).exists()
        )
        self.assertFalse(Access.objects.filter(user_id=self.ids["unassigned_user"]).exists())
