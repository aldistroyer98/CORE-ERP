import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.contrib.auth.models import Group
from django.db import connections
from django.test import TransactionTestCase
from django.utils import timezone

from apps.audit.models import CommercialRequestAuditEvent
from apps.catalog.models import Product, ProductCategory, UnitOfMeasure
from apps.customers.models import Customer, CustomerAddress, CustomerContact
from apps.orders.models import CommercialRequest
from apps.orders.services import (
    approve_commercial_request,
    assign_commercial_request,
    cancel_commercial_request,
    create_commercial_request,
    observe_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
    update_commercial_request_draft,
)
from apps.users.constants import SALES_ADVISOR_ROLE, SALES_OPERATOR_ROLE
from apps.users.models import User
from apps.users.roles import sync_canonical_roles


class CommercialRequestConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self) -> None:
        sync_canonical_roles()
        self.advisor = User.objects.create_user(username="concurrent-advisor")
        self.operator_one = User.objects.create_user(username="concurrent-operator-one")
        self.operator_two = User.objects.create_user(username="concurrent-operator-two")
        self.advisor.groups.add(Group.objects.get(name=SALES_ADVISOR_ROLE))
        operator_group = Group.objects.get(name=SALES_OPERATOR_ROLE)
        self.operator_one.groups.add(operator_group)
        self.operator_two.groups.add(operator_group)
        category = ProductCategory.objects.create(code="CONC", name="Concurrencia")
        uom = UnitOfMeasure.objects.create(
            code="UC", name="Unidad concurrencia", symbol="uc", allows_decimal=False
        )
        self.product = Product.objects.create(
            code="CONC-001",
            name="Producto de concurrencia",
            product_type=Product.ProductType.CONSUMABLE,
            category=category,
            stock_uom=uom,
            tracking_mode=Product.TrackingMode.NONE,
        )
        self.customer = Customer.objects.create(
            code="CONC-CUST",
            document_type=Customer.DocumentType.OTHER,
            document_number="CONC-0001",
            legal_name="Cliente de Concurrencia",
            customer_type=Customer.CustomerType.PRIVATE,
        )
        self.address = CustomerAddress.objects.create(
            customer=self.customer,
            label="Sede concurrente",
            address_type=CustomerAddress.AddressType.DELIVERY,
            address_line_1="Dirección de Concurrencia 100",
            district="Distrito Concurrente",
            province="Provincia Concurrente",
            department="Departamento Concurrente",
        )
        self.contact = CustomerContact.objects.create(
            customer=self.customer,
            first_name="Contacto",
            last_name="Concurrente",
            email="concurrente@example.invalid",
        )

    def make_request(self):
        return create_commercial_request(
            actor=self.advisor,
            cleaned_data={
                "customer": self.customer,
                "delivery_address": self.address,
                "customer_contact": self.contact,
                "sales_advisor": self.advisor,
                "requested_delivery_date": timezone.localdate() + timedelta(days=5),
            },
            line_data=[{"product": self.product, "requested_quantity": 5}],
        )

    def submit(self, request):
        return submit_commercial_request(
            request_id=request.pk, actor=self.advisor, expected_version=request.version
        ).request

    def review(self, request):
        request.refresh_from_db()
        return start_commercial_request_review(
            request_id=request.pk,
            actor=self.operator_one,
            expected_version=request.version,
        ).request

    def race(self, first, second, *, delay_second=False):
        barrier = Barrier(2, timeout=5)

        def run(operation, delayed):
            connections.close_all()
            try:
                barrier.wait(timeout=5)
                if delayed:
                    time.sleep(0.05)
                result = operation()
                return "ok", result
            except Exception as exc:
                return "error", exc
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(run, first, False),
                executor.submit(run, second, delay_second),
            ]
            return [future.result(timeout=10) for future in futures]

    def test_two_operators_start_review_only_one_is_assigned(self):
        request = self.submit(self.make_request())
        results = self.race(
            lambda: start_commercial_request_review(
                request_id=request.pk, actor=self.operator_one, expected_version=2
            ),
            lambda: start_commercial_request_review(
                request_id=request.pk, actor=self.operator_two, expected_version=2
            ),
        )
        request.refresh_from_db()
        self.assertEqual(request.status, CommercialRequest.Status.UNDER_REVIEW)
        self.assertIn(request.assigned_operator_id, {self.operator_one.pk, self.operator_two.pk})
        self.assertEqual(request.status_history.filter(to_status=request.status).count(), 1)
        self.assertEqual(sum(status == "ok" for status, _ in results), 2)

    def test_approve_and_observe_only_one_transition_completes(self):
        request = self.review(self.submit(self.make_request()))
        results = self.race(
            lambda: approve_commercial_request(
                request_id=request.pk, actor=self.operator_one, expected_version=3
            ),
            lambda: observe_commercial_request(
                request_id=request.pk,
                actor=self.operator_one,
                expected_version=3,
                note="Observación concurrente",
            ),
        )
        request.refresh_from_db()
        self.assertIn(
            request.status,
            {CommercialRequest.Status.APPROVED, CommercialRequest.Status.OBSERVED},
        )
        self.assertEqual(sum(status == "ok" for status, _ in results), 1)

    def test_two_approvals_create_one_history_and_one_audit_event(self):
        request = self.review(self.submit(self.make_request()))
        results = self.race(
            lambda: approve_commercial_request(
                request_id=request.pk, actor=self.operator_one, expected_version=3
            ),
            lambda: approve_commercial_request(
                request_id=request.pk, actor=self.operator_one, expected_version=3
            ),
        )
        request.refresh_from_db()
        self.assertEqual(request.status, CommercialRequest.Status.APPROVED)
        self.assertEqual(
            request.status_history.filter(to_status=CommercialRequest.Status.APPROVED).count(), 1
        )
        self.assertEqual(
            CommercialRequestAuditEvent.objects.filter(
                commercial_request=request,
                event_type=CommercialRequestAuditEvent.EventType.REQUEST_APPROVED,
            ).count(),
            1,
        )
        self.assertEqual(sum(status == "ok" for status, _ in results), 2)

    def test_edit_racing_review_is_rejected_with_obsolete_version(self):
        request = self.submit(self.make_request())
        results = self.race(
            lambda: start_commercial_request_review(
                request_id=request.pk, actor=self.operator_one, expected_version=2
            ),
            lambda: update_commercial_request_draft(
                request_id=request.pk,
                actor=self.advisor,
                expected_version=2,
                cleaned_data={"internal_notes": "Edición concurrente"},
                line_data=[{"product": self.product, "requested_quantity": 4}],
            ),
            delay_second=True,
        )
        request.refresh_from_db()
        self.assertEqual(request.status, CommercialRequest.Status.UNDER_REVIEW)
        self.assertEqual(sum(status == "error" for status, _ in results), 1)
        self.assertTrue(
            CommercialRequestAuditEvent.objects.filter(
                commercial_request=request,
                event_type=CommercialRequestAuditEvent.EventType.STALE_UPDATE_REJECTED,
            ).exists()
        )

    def test_two_submissions_do_not_duplicate_snapshot_history_or_audit(self):
        request = self.make_request()
        results = self.race(
            lambda: submit_commercial_request(
                request_id=request.pk, actor=self.advisor, expected_version=1
            ),
            lambda: submit_commercial_request(
                request_id=request.pk, actor=self.advisor, expected_version=1
            ),
        )
        request.refresh_from_db()
        self.assertEqual(request.status, CommercialRequest.Status.SUBMITTED)
        self.assertTrue(request.customer_legal_name_snapshot)
        self.assertEqual(request.status_history.filter(to_status=request.status).count(), 1)
        self.assertEqual(
            CommercialRequestAuditEvent.objects.filter(
                commercial_request=request,
                event_type=CommercialRequestAuditEvent.EventType.REQUEST_SUBMITTED,
            ).count(),
            1,
        )
        self.assertEqual(sum(status == "ok" for status, _ in results), 2)

    def test_cancel_and_approve_serialize_to_one_terminal_transition(self):
        request = self.review(self.submit(self.make_request()))
        results = self.race(
            lambda: cancel_commercial_request(
                request_id=request.pk,
                actor=self.operator_one,
                expected_version=3,
                note="Cancelación concurrente",
            ),
            lambda: approve_commercial_request(
                request_id=request.pk, actor=self.operator_one, expected_version=3
            ),
        )
        request.refresh_from_db()
        self.assertIn(
            request.status,
            {CommercialRequest.Status.CANCELLED, CommercialRequest.Status.APPROVED},
        )
        self.assertEqual(sum(status == "ok" for status, _ in results), 1)

    def test_reassignment_and_approval_serialize_by_version(self):
        request = self.submit(self.make_request())
        assigned = assign_commercial_request(
            request_id=request.pk,
            actor=self.operator_one,
            operator=self.operator_one,
            expected_version=2,
        ).request
        reviewed = start_commercial_request_review(
            request_id=request.pk,
            actor=self.operator_one,
            expected_version=assigned.version,
        ).request
        results = self.race(
            lambda: assign_commercial_request(
                request_id=request.pk,
                actor=self.operator_one,
                operator=self.operator_two,
                expected_version=reviewed.version,
            ),
            lambda: approve_commercial_request(
                request_id=request.pk,
                actor=self.operator_one,
                expected_version=reviewed.version,
            ),
        )
        request.refresh_from_db()
        self.assertEqual(sum(status == "ok" for status, _ in results), 1)
        self.assertIn(
            request.status,
            {CommercialRequest.Status.UNDER_REVIEW, CommercialRequest.Status.APPROVED},
        )
