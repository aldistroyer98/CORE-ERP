from datetime import datetime, time

from django.db.models import Q
from django.utils import timezone
from django.views.generic import DetailView, ListView

from apps.common.mixins import BusinessPermissionRequiredMixin

from .forms import AuditFilterForm, InventoryAuditFilterForm, MasterDataAuditFilterForm
from .models import InventoryAuditEvent, MasterDataAuditEvent, SecurityAuditEvent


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
