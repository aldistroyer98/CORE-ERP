from datetime import datetime, time

from django.db.models import Q
from django.utils import timezone
from django.views.generic import DetailView, ListView

from apps.common.mixins import BusinessPermissionRequiredMixin

from .forms import (
    AuditFilterForm,
    CommercialRequestAuditFilterForm,
    FulfillmentAuditFilterForm,
    InventoryAuditFilterForm,
    MasterDataAuditFilterForm,
    ReservationAuditFilterForm,
    TraceabilityAuditFilterForm,
)
from .models import (
    CommercialRequestAuditEvent,
    FulfillmentAuditEvent,
    InventoryAuditEvent,
    MasterDataAuditEvent,
    ReservationAuditEvent,
    SecurityAuditEvent,
    TraceabilityAuditEvent,
)


class FulfillmentAuditListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "fulfillment.view_fulfillment_audit"
    model = FulfillmentAuditEvent
    template_name = "audit/fulfillment_event_list.html"
    context_object_name = "events"
    paginate_by = 25

    def get_queryset(self):
        from apps.users.constants import AUDITOR_ROLE, SYSTEM_ADMIN_ROLE
        from apps.warehouses.models import WarehouseUserAccess

        queryset = FulfillmentAuditEvent.objects.select_related(
            "actor", "fulfillment_order", "picking_list", "shipment", "warehouse"
        )
        user = self.request.user
        if not (
            user.is_superuser
            or user.groups.filter(name__in=(SYSTEM_ADMIN_ROLE, AUDITOR_ROLE)).exists()
        ):
            managed_ids = WarehouseUserAccess.objects.filter(
                user=user,
                is_active=True,
                access_level=WarehouseUserAccess.AccessLevel.MANAGE,
            ).values_list("warehouse_id", flat=True)
            queryset = queryset.filter(warehouse_id__in=managed_ids)
        self.filter_form = FulfillmentAuditFilterForm(self.request.GET)
        if not self.filter_form.is_valid():
            return queryset.none()
        filters = self.filter_form.cleaned_data
        if filters["event_type"]:
            queryset = queryset.filter(event_type=filters["event_type"])
        if filters["actor"]:
            queryset = queryset.filter(
                Q(actor__username__icontains=filters["actor"])
                | Q(actor__first_name__icontains=filters["actor"])
                | Q(actor__last_name__icontains=filters["actor"])
            )
        for field, prefix, target in (
            ("fulfillment", "FUL-", "fulfillment_order_id"),
            ("shipment", "SHP-", "shipment_id"),
        ):
            if filters[field]:
                number = filters[field].upper().removeprefix(prefix).lstrip("0") or "0"
                queryset = (
                    queryset.filter(**{target: int(number)})
                    if number.isdigit()
                    else queryset.none()
                )
        if filters["warehouse"]:
            queryset = queryset.filter(warehouse__code__icontains=filters["warehouse"])
        if filters["date_from"]:
            queryset = queryset.filter(
                created_at__gte=timezone.make_aware(
                    datetime.combine(filters["date_from"], time.min)
                )
            )
        if filters["date_to"]:
            queryset = queryset.filter(
                created_at__lte=timezone.make_aware(datetime.combine(filters["date_to"], time.max))
            )
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        params = self.request.GET.copy()
        params.pop("page", None)
        context["filter_form"] = self.filter_form
        context["pagination_query"] = params.urlencode()
        return context


class ReservationAuditListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "reservations.view_reservation_audit"
    model = ReservationAuditEvent
    template_name = "audit/reservation_event_list.html"
    context_object_name = "events"
    paginate_by = 25

    def get_queryset(self):
        queryset = ReservationAuditEvent.objects.select_related(
            "actor", "reservation", "commercial_request__customer"
        )
        self.filter_form = ReservationAuditFilterForm(self.request.GET)
        if not self.filter_form.is_valid():
            return queryset.none()
        filters = self.filter_form.cleaned_data
        if filters["event_type"]:
            queryset = queryset.filter(event_type=filters["event_type"])
        if filters["actor"]:
            queryset = queryset.filter(
                Q(actor__username__icontains=filters["actor"])
                | Q(actor__first_name__icontains=filters["actor"])
                | Q(actor__last_name__icontains=filters["actor"])
            )
        for field, prefix in (("reservation", "RSV-"), ("request_number", "REQ-")):
            if filters[field]:
                number = filters[field].upper().removeprefix(prefix).lstrip("0") or "0"
                target = "reservation_id" if field == "reservation" else "commercial_request_id"
                queryset = (
                    queryset.filter(**{target: int(number)})
                    if number.isdigit()
                    else queryset.none()
                )
        if filters["customer"]:
            queryset = queryset.filter(
                Q(commercial_request__customer_legal_name_snapshot__icontains=filters["customer"])
                | Q(commercial_request__customer__legal_name__icontains=filters["customer"])
            )
        if filters["status"]:
            queryset = queryset.filter(
                Q(reservation__status=filters["status"]) | Q(metadata__status=filters["status"])
            )
        if filters["date_from"]:
            queryset = queryset.filter(
                created_at__gte=timezone.make_aware(
                    datetime.combine(filters["date_from"], time.min)
                )
            )
        if filters["date_to"]:
            queryset = queryset.filter(
                created_at__lte=timezone.make_aware(datetime.combine(filters["date_to"], time.max))
            )
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        params = self.request.GET.copy()
        params.pop("page", None)
        context["filter_form"] = self.filter_form
        context["pagination_query"] = params.urlencode()
        return context


class CommercialRequestAuditListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "orders.view_commercial_request_audit"
    model = CommercialRequestAuditEvent
    template_name = "audit/commercial_request_event_list.html"
    context_object_name = "events"
    paginate_by = 25

    def get_queryset(self):
        queryset = CommercialRequestAuditEvent.objects.select_related(
            "actor", "commercial_request__customer"
        )
        self.filter_form = CommercialRequestAuditFilterForm(self.request.GET)
        if not self.filter_form.is_valid():
            return queryset.none()
        filters = self.filter_form.cleaned_data
        if filters["event_type"]:
            queryset = queryset.filter(event_type=filters["event_type"])
        if filters["actor"]:
            queryset = queryset.filter(
                Q(actor__username__icontains=filters["actor"])
                | Q(actor__first_name__icontains=filters["actor"])
                | Q(actor__last_name__icontains=filters["actor"])
            )
        if filters["request_number"]:
            number = filters["request_number"].upper().removeprefix("REQ-").lstrip("0") or "0"
            queryset = (
                queryset.filter(commercial_request_id=int(number))
                if number.isdigit()
                else queryset.none()
            )
        if filters["customer"]:
            queryset = queryset.filter(
                Q(commercial_request__customer_legal_name_snapshot__icontains=filters["customer"])
                | Q(
                    commercial_request__customer_document_number_snapshot__icontains=filters[
                        "customer"
                    ]
                )
            )
        if filters["status"]:
            queryset = queryset.filter(
                Q(metadata__from_status=filters["status"])
                | Q(metadata__to_status=filters["status"])
            )
        if filters["date_from"]:
            queryset = queryset.filter(
                created_at__gte=timezone.make_aware(
                    datetime.combine(filters["date_from"], time.min)
                )
            )
        if filters["date_to"]:
            queryset = queryset.filter(
                created_at__lte=timezone.make_aware(datetime.combine(filters["date_to"], time.max))
            )
        return queryset

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        params = self.request.GET.copy()
        params.pop("page", None)
        context["filter_form"] = self.filter_form
        context["pagination_query"] = params.urlencode()
        return context


class SecurityAuditListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "users.view_security_audit"
    model = SecurityAuditEvent
    template_name = "audit/event_list.html"
    context_object_name = "events"
    paginate_by = 25

    def get_queryset(self):
        queryset = SecurityAuditEvent.objects.select_related("actor", "target_user")
        self.filter_form = AuditFilterForm(self.request.GET)
        if not self.filter_form.is_valid():
            return queryset.none()
        filters = self.filter_form.cleaned_data
        if filters["event_type"]:
            queryset = queryset.filter(event_type=filters["event_type"])
        if filters["actor"]:
            queryset = queryset.filter(
                Q(actor__username__icontains=filters["actor"])
                | Q(actor__first_name__icontains=filters["actor"])
                | Q(actor__last_name__icontains=filters["actor"])
            )
        if filters["target"]:
            queryset = queryset.filter(
                Q(target_user__username__icontains=filters["target"])
                | Q(target_user__first_name__icontains=filters["target"])
                | Q(target_user__last_name__icontains=filters["target"])
            )
        if filters["date_from"]:
            start = timezone.make_aware(datetime.combine(filters["date_from"], time.min))
            queryset = queryset.filter(created_at__gte=start)
        if filters["date_to"]:
            end = timezone.make_aware(datetime.combine(filters["date_to"], time.max))
            queryset = queryset.filter(created_at__lte=end)
        return queryset

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        pagination_params = self.request.GET.copy()
        pagination_params.pop("page", None)
        context["filter_form"] = self.filter_form
        context["pagination_query"] = pagination_params.urlencode()
        return context


class SecurityAuditDetailView(BusinessPermissionRequiredMixin, DetailView):
    permission_required = "users.view_security_audit"
    model = SecurityAuditEvent
    template_name = "audit/event_detail.html"
    context_object_name = "event"


class MasterDataAuditListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "audit.view_master_data_audit"
    model = MasterDataAuditEvent
    template_name = "audit/master_data_event_list.html"
    context_object_name = "events"
    paginate_by = 25

    def get_queryset(self):
        queryset = MasterDataAuditEvent.objects.select_related("actor")
        self.filter_form = MasterDataAuditFilterForm(self.request.GET)
        if not self.filter_form.is_valid():
            return queryset.none()
        filters = self.filter_form.cleaned_data
        if filters["action"]:
            queryset = queryset.filter(action=filters["action"])
        if filters["entity"]:
            queryset = queryset.filter(entity_type__icontains=filters["entity"])
        if filters["actor"]:
            queryset = queryset.filter(
                Q(actor__username__icontains=filters["actor"])
                | Q(actor__first_name__icontains=filters["actor"])
                | Q(actor__last_name__icontains=filters["actor"])
            )
        if filters["date_from"]:
            queryset = queryset.filter(
                created_at__gte=timezone.make_aware(
                    datetime.combine(filters["date_from"], time.min)
                )
            )
        if filters["date_to"]:
            queryset = queryset.filter(
                created_at__lte=timezone.make_aware(datetime.combine(filters["date_to"], time.max))
            )
        return queryset

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        pagination_params = self.request.GET.copy()
        pagination_params.pop("page", None)
        context["filter_form"] = self.filter_form
        context["pagination_query"] = pagination_params.urlencode()
        return context


class InventoryAuditListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "inventory.view_inventory_audit"
    model = InventoryAuditEvent
    template_name = "audit/inventory_event_list.html"
    context_object_name = "events"
    paginate_by = 25

    def get_queryset(self):
        queryset = InventoryAuditEvent.objects.select_related("actor", "movement")
        self.filter_form = InventoryAuditFilterForm(self.request.GET)
        if not self.filter_form.is_valid():
            return queryset.none()
        filters = self.filter_form.cleaned_data
        if filters["event_type"]:
            queryset = queryset.filter(event_type=filters["event_type"])
        if filters["actor"]:
            queryset = queryset.filter(
                Q(actor__username__icontains=filters["actor"])
                | Q(actor__first_name__icontains=filters["actor"])
                | Q(actor__last_name__icontains=filters["actor"])
            )
        if filters["movement"]:
            movement = filters["movement"].upper().removeprefix("MOV-").lstrip("0") or "0"
            if movement.isdigit():
                queryset = queryset.filter(movement_id=int(movement))
            else:
                queryset = queryset.none()
        if filters["date_from"]:
            queryset = queryset.filter(
                created_at__gte=timezone.make_aware(
                    datetime.combine(filters["date_from"], time.min)
                )
            )
        if filters["date_to"]:
            queryset = queryset.filter(
                created_at__lte=timezone.make_aware(datetime.combine(filters["date_to"], time.max))
            )
        return queryset

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        pagination_params = self.request.GET.copy()
        pagination_params.pop("page", None)
        context["filter_form"] = self.filter_form
        context["pagination_query"] = pagination_params.urlencode()
        return context


class TraceabilityAuditListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "traceability.view_traceability_audit"
    model = TraceabilityAuditEvent
    template_name = "audit/traceability_event_list.html"
    context_object_name = "events"
    paginate_by = 25

    def get_queryset(self):
        queryset = TraceabilityAuditEvent.objects.select_related(
            "actor",
            "batch__product",
            "serial_number__product",
            "inspection",
        )
        self.filter_form = TraceabilityAuditFilterForm(self.request.GET)
        if not self.filter_form.is_valid():
            return queryset.none()
        filters = self.filter_form.cleaned_data
        if filters["event_type"]:
            queryset = queryset.filter(event_type=filters["event_type"])
        if filters["actor"]:
            queryset = queryset.filter(
                Q(actor__username__icontains=filters["actor"])
                | Q(actor__first_name__icontains=filters["actor"])
                | Q(actor__last_name__icontains=filters["actor"])
            )
        if filters["product"]:
            queryset = queryset.filter(
                Q(batch__product__code__icontains=filters["product"])
                | Q(serial_number__product__code__icontains=filters["product"])
            )
        if filters["batch"]:
            queryset = queryset.filter(batch__code__icontains=filters["batch"])
        if filters["serial_number"]:
            queryset = queryset.filter(
                serial_number__serial_number__icontains=filters["serial_number"]
            )
        if filters["inspection"]:
            number = filters["inspection"].upper().removeprefix("QI-").lstrip("0") or "0"
            queryset = (
                queryset.filter(inspection_id=int(number)) if number.isdigit() else queryset.none()
            )
        if filters["date_from"]:
            queryset = queryset.filter(
                created_at__gte=timezone.make_aware(
                    datetime.combine(filters["date_from"], time.min)
                )
            )
        if filters["date_to"]:
            queryset = queryset.filter(
                created_at__lte=timezone.make_aware(datetime.combine(filters["date_to"], time.max))
            )
        return queryset

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        pagination_params = self.request.GET.copy()
        pagination_params.pop("page", None)
        context["filter_form"] = self.filter_form
        context["pagination_query"] = pagination_params.urlencode()
        return context
