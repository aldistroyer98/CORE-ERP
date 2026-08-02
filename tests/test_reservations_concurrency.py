from datetime import timedelta
from decimal import Decimal
from queue import Queue
from threading import Barrier, Thread

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TransactionTestCase
from django.utils import timezone

from apps.catalog.models import Product, ProductCategory, UnitOfMeasure
from apps.customers.models import Customer, CustomerAddress
from apps.inventory.models import StockBalance, StockMovement, StockMovementLine
from apps.inventory.services import post_quality_change_movement, post_stock_movement
from apps.orders.models import CommercialRequest
from apps.orders.services import (
    approve_commercial_request,
    cancel_commercial_request,
    create_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
)
from apps.reservations.models import ReservationLedgerEntry, StockReservation
from apps.reservations.services import (
    create_stock_reservation,
    expire_stock_reservation,
    release_stock_reservation,
    top_up_stock_reservation,
)
from apps.traceability.models import Batch, QualityStatus, SerialNumber
from apps.warehouses.models import Warehouse


class StockReservationConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.actor = get_user_model().objects.create_superuser(
            username="reservation-concurrency",
            email="reservation-concurrency@example.invalid",
            password="TestPass!2468",
        )
        category = ProductCategory.objects.create(code="RSV-C", name="Reserva concurrente")
        unit = UnitOfMeasure.objects.create(
            code="RSV-U", name="Unidad", symbol="und", allows_decimal=False
        )
        self.none_product = Product.objects.create(
            code="RSV-NONE",
            name="Producto sin trazabilidad",
            product_type=Product.ProductType.CONSUMABLE,
            category=category,
            stock_uom=unit,
            tracking_mode=Product.TrackingMode.NONE,
        )
        self.batch_product = Product.objects.create(
            code="RSV-BATCH",
            name="Producto por lote",
            product_type=Product.ProductType.CONSUMABLE,
            category=category,
            stock_uom=unit,
            tracking_mode=Product.TrackingMode.BATCH,
        )
        self.serial_product = Product.objects.create(
            code="RSV-SERIAL",
            name="Producto serial",
            product_type=Product.ProductType.MEDICAL_EQUIPMENT,
            category=category,
            stock_uom=unit,
            tracking_mode=Product.TrackingMode.SERIAL,
        )
        self.batch = Batch.objects.create(
            product=self.batch_product,
            code="RSV-LOT",
            expiry_date=timezone.localdate() + timedelta(days=100),
        )
        self.serial = SerialNumber.objects.create(
            product=self.serial_product, serial_number="RSV-SN"
        )
        self.warehouse_a = Warehouse.objects.create(
            code="RSV-WA",
            name="Almacén A",
            warehouse_kind=Warehouse.WarehouseKind.GENERAL,
            allows_commercial_reservations=True,
            reservation_priority=10,
        )
        self.warehouse_b = Warehouse.objects.create(
            code="RSV-WB",
            name="Almacén B",
            warehouse_kind=Warehouse.WarehouseKind.GENERAL,
            allows_commercial_reservations=True,
            reservation_priority=20,
        )
        self.customer = Customer.objects.create(
            code="RSV-CUSTOMER",
            document_type=Customer.DocumentType.OTHER,
            document_number="RSV-TEST",
            legal_name="Cliente sintético de concurrencia",
            customer_type=Customer.CustomerType.PRIVATE,
        )
        self.address = CustomerAddress.objects.create(
            customer=self.customer,
            label="Sede sintética",
            address_type=CustomerAddress.AddressType.DELIVERY,
            address_line_1="Dirección sintética",
            district="Distrito sintético",
            province="Provincia sintética",
            department="Departamento sintético",
            is_primary_delivery=True,
        )

    def request(self, product, quantity) -> CommercialRequest:
        request = create_commercial_request(
            actor=self.actor,
            cleaned_data={
                "customer": self.customer,
                "delivery_address": self.address,
                "customer_contact": None,
                "sales_advisor": self.actor,
                "priority": CommercialRequest.Priority.NORMAL,
                "requested_delivery_date": timezone.localdate() + timedelta(days=2),
                "internal_notes": "",
                "delivery_instructions": "",
            },
            line_data=[{"product": product, "requested_quantity": Decimal(quantity), "notes": ""}],
        )
        submit_commercial_request(
            request_id=request.pk, actor=self.actor, expected_version=request.version
        )
        start_commercial_request_review(request_id=request.pk, actor=self.actor, expected_version=2)
        return approve_commercial_request(
            request_id=request.pk, actor=self.actor, expected_version=3
        ).request

    def stock(self, product, quantity, *, warehouse=None, batch=None, serial=None):
        return StockBalance.objects.create(
            product=product,
            warehouse=warehouse or self.warehouse_a,
            batch=batch,
            serial_number=serial,
            quality_status=QualityStatus.RELEASED,
            physical_quantity=Decimal(quantity),
        )

    def reserve(self, request_id, actor):
        request = CommercialRequest.objects.get(pk=request_id)
        return create_stock_reservation(
            commercial_request_id=request_id,
            actor=actor,
            expected_request_version=request.version,
        )

    def run_concurrently(self, functions):
        barrier = Barrier(len(functions))
        results = Queue()

        def worker(function):
            connections.close_all()
            actor = get_user_model().objects.get(pk=self.actor.pk)
            try:
                barrier.wait(timeout=5)
                result = function(actor)
                results.put(("ok", result))
            except Exception as exc:
                results.put(("error", type(exc).__name__))
            finally:
                connections.close_all()

        threads = [Thread(target=worker, args=(function,), daemon=True) for function in functions]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        self.assertTrue(all(not thread.is_alive() for thread in threads), "Posible deadlock")
        return [results.get_nowait() for _ in functions]

    def test_two_requests_cannot_reserve_the_same_last_units(self):
        balance = self.stock(self.none_product, "5")
        first = self.request(self.none_product, "4")
        second = self.request(self.none_product, "4")
        outcomes = self.run_concurrently(
            [
                lambda actor: self.reserve(first.pk, actor),
                lambda actor: self.reserve(second.pk, actor),
            ]
        )
        balance.refresh_from_db()
        self.assertEqual(sum(item[0] == "ok" for item in outcomes), 1)
        self.assertEqual(balance.reserved_quantity, 4)

    def test_two_calls_for_same_request_create_one_active_reservation(self):
        balance = self.stock(self.none_product, "5")
        request = self.request(self.none_product, "3")
        outcomes = self.run_concurrently(
            [
                lambda actor: self.reserve(request.pk, actor),
                lambda actor: self.reserve(request.pk, actor),
            ]
        )
        balance.refresh_from_db()
        self.assertEqual(sum(item[0] == "ok" for item in outcomes), 2)
        self.assertEqual(StockReservation.objects.filter(commercial_request=request).count(), 1)
        self.assertEqual(balance.reserved_quantity, 3)

    def test_two_requests_cannot_reserve_the_same_serial(self):
        balance = self.stock(self.serial_product, "1", serial=self.serial)
        first = self.request(self.serial_product, "1")
        second = self.request(self.serial_product, "1")
        outcomes = self.run_concurrently(
            [
                lambda actor: self.reserve(first.pk, actor),
                lambda actor: self.reserve(second.pk, actor),
            ]
        )
        balance.refresh_from_db()
        self.assertEqual(sum(item[0] == "ok" for item in outcomes), 1)
        self.assertEqual(balance.reserved_quantity, 1)

    def test_two_requests_on_same_batch_never_exceed_allocatable(self):
        balance = self.stock(self.batch_product, "5", batch=self.batch)
        first = self.request(self.batch_product, "4")
        second = self.request(self.batch_product, "4")
        self.run_concurrently(
            [
                lambda actor: self.reserve(first.pk, actor),
                lambda actor: self.reserve(second.pk, actor),
            ]
        )
        balance.refresh_from_db()
        self.assertLessEqual(balance.reserved_quantity, balance.physical_quantity)
        self.assertEqual(balance.reserved_quantity, 4)

    def test_reservation_and_issue_do_not_consume_same_availability(self):
        balance = self.stock(self.none_product, "5")
        request = self.request(self.none_product, "4")
        movement = StockMovement.objects.create(
            movement_type=StockMovement.MovementType.ISSUE,
            created_by=self.actor,
            updated_by=self.actor,
        )
        StockMovementLine.objects.create(
            movement=movement,
            line_number=1,
            product=self.none_product,
            quantity=Decimal("2"),
            source_warehouse=self.warehouse_a,
            source_quality_status=QualityStatus.RELEASED,
        )
        self.run_concurrently(
            [
                lambda actor: self.reserve(request.pk, actor),
                lambda actor: post_stock_movement(movement.pk, actor),
            ]
        )
        balance.refresh_from_db()
        self.assertGreaterEqual(
            balance.physical_quantity,
            balance.reserved_quantity + balance.blocked_quantity,
        )

    def test_reservation_and_quality_change_remain_coherent(self):
        balance = self.stock(self.batch_product, "5", batch=self.batch)
        request = self.request(self.batch_product, "4")
        movement = StockMovement.objects.create(
            movement_type=StockMovement.MovementType.QUALITY_CHANGE,
            reason="Control concurrente",
            created_by=self.actor,
            updated_by=self.actor,
        )
        StockMovementLine.objects.create(
            movement=movement,
            line_number=1,
            product=self.batch_product,
            batch=self.batch,
            quantity=Decimal("2"),
            source_warehouse=self.warehouse_a,
            destination_warehouse=self.warehouse_a,
            source_quality_status=QualityStatus.RELEASED,
            destination_quality_status=QualityStatus.QUARANTINE,
        )
        self.run_concurrently(
            [
                lambda actor: self.reserve(request.pk, actor),
                lambda actor: post_quality_change_movement(movement.pk, actor),
            ]
        )
        balance.refresh_from_db()
        self.assertGreaterEqual(balance.physical_quantity, balance.reserved_quantity)

    def test_top_up_and_cancellation_are_serialized(self):
        balance = self.stock(self.none_product, "2")
        request = self.request(self.none_product, "5")
        reservation = create_stock_reservation(
            commercial_request_id=request.pk,
            actor=self.actor,
            expected_request_version=request.version,
            allow_partial=True,
        ).reservation
        StockBalance.objects.filter(pk=balance.pk).update(physical_quantity=Decimal("5"))
        self.run_concurrently(
            [
                lambda actor: top_up_stock_reservation(
                    reservation_id=reservation.pk, actor=actor, expected_version=1
                ),
                lambda actor: cancel_commercial_request(
                    request_id=request.pk,
                    actor=actor,
                    expected_version=request.version,
                    note="Cancelación concurrente",
                ),
            ]
        )
        request.refresh_from_db()
        balance.refresh_from_db()
        self.assertEqual(request.status, CommercialRequest.Status.CANCELLED)
        self.assertEqual(balance.reserved_quantity, 0)

    def test_release_and_expiration_do_not_decrement_twice(self):
        balance = self.stock(self.none_product, "5")
        request = self.request(self.none_product, "3")
        reservation = self.reserve(request.pk, self.actor).reservation
        StockReservation.objects.filter(pk=reservation.pk).service_update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )
        self.run_concurrently(
            [
                lambda actor: release_stock_reservation(
                    reservation_id=reservation.pk,
                    actor=actor,
                    expected_version=1,
                    reason="Liberación concurrente",
                ),
                lambda actor: expire_stock_reservation(
                    reservation=StockReservation.objects.get(pk=reservation.pk), actor=actor
                ),
            ]
        )
        balance.refresh_from_db()
        self.assertEqual(balance.reserved_quantity, 0)
        self.assertEqual(
            ReservationLedgerEntry.objects.filter(
                allocation__reservation_line__reservation=reservation,
                quantity_delta__lt=0,
            ).count(),
            1,
        )

    def test_two_top_ups_cannot_overallocate(self):
        balance = self.stock(self.none_product, "2")
        request = self.request(self.none_product, "5")
        reservation = create_stock_reservation(
            commercial_request_id=request.pk,
            actor=self.actor,
            expected_request_version=request.version,
            allow_partial=True,
        ).reservation
        StockBalance.objects.filter(pk=balance.pk).update(physical_quantity=Decimal("5"))
        self.run_concurrently(
            [
                lambda actor: top_up_stock_reservation(
                    reservation_id=reservation.pk, actor=actor, expected_version=1
                ),
                lambda actor: top_up_stock_reservation(
                    reservation_id=reservation.pk, actor=actor, expected_version=1
                ),
            ]
        )
        balance.refresh_from_db()
        self.assertEqual(balance.reserved_quantity, 5)

    def test_cross_warehouse_reservations_use_deterministic_locks(self):
        first_balance = self.stock(self.none_product, "3", warehouse=self.warehouse_a)
        second_balance = self.stock(self.none_product, "3", warehouse=self.warehouse_b)
        first = self.request(self.none_product, "5")
        second = self.request(self.none_product, "5")
        outcomes = self.run_concurrently(
            [
                lambda actor: self.reserve(first.pk, actor),
                lambda actor: self.reserve(second.pk, actor),
            ]
        )
        first_balance.refresh_from_db()
        second_balance.refresh_from_db()
        self.assertEqual(sum(item[0] == "ok" for item in outcomes), 1)
        self.assertEqual(first_balance.reserved_quantity + second_balance.reserved_quantity, 5)
