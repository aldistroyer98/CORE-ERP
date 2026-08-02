from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.db import close_old_connections
from django.test import TransactionTestCase

from apps.users.constants import SYSTEM_ADMIN_ROLE
from apps.users.models import User
from apps.users.roles import sync_canonical_roles
from apps.warehouses.models import Warehouse, WarehouseUserAccess
from apps.warehouses.services import (
    WarehouseAccessConcurrencyError,
    update_warehouse_user_access,
)


class WarehouseAccessConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        super().setUp()
        sync_canonical_roles()
        self.actor = User.objects.create_user(username="acl-concurrency-admin")
        self.actor.groups.add(Group.objects.get(name=SYSTEM_ADMIN_ROLE))
        self.user = User.objects.create_user(username="acl-concurrency-user")
        self.warehouse = Warehouse.objects.create(
            code="ACL-CONC",
            name="Almacén concurrente",
            warehouse_kind=Warehouse.WarehouseKind.GENERAL,
        )
        self.access = WarehouseUserAccess(
            user=self.user,
            warehouse=self.warehouse,
            access_level=WarehouseUserAccess.AccessLevel.VIEW,
            created_by=self.actor,
            updated_by=self.actor,
        )
        self.access.full_clean()
        self.access._warehouse_access_service_write = True
        self.access.save()

    @patch("apps.audit.services.record_fulfillment_event")
    def test_two_level_changes_with_same_version_apply_exactly_once(self, record_event):
        barrier = Barrier(3)

        def update(level):
            close_old_connections()
            try:
                actor = User.objects.get(pk=self.actor.pk)
                barrier.wait(timeout=10)
                result = update_warehouse_user_access(
                    actor=actor,
                    access_id=self.access.pk,
                    access_level=level,
                    expected_version=1,
                )
                return "updated", result.access_level
            except WarehouseAccessConcurrencyError:
                return "stale", None
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(update, WarehouseUserAccess.AccessLevel.OPERATE),
                executor.submit(update, WarehouseUserAccess.AccessLevel.MANAGE),
            ]
            barrier.wait(timeout=10)
            results = [future.result(timeout=20) for future in futures]

        self.access.refresh_from_db()
        self.assertEqual(sorted(status for status, _level in results), ["stale", "updated"])
        self.assertIn(
            self.access.access_level,
            (WarehouseUserAccess.AccessLevel.OPERATE, WarehouseUserAccess.AccessLevel.MANAGE),
        )
        self.assertEqual(self.access.version, 2)
        self.assertEqual(record_event.call_count, 1)
