from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views import View
from django.views.generic import DetailView, ListView

from apps.common.mixins import BusinessPermissionRequiredMixin

from .forms import (
    AssignmentForm,
    CommercialRequestForm,
    CommercialRequestLineFormSetFactory,
    ExpectedVersionForm,
    TransitionNoteForm,
)
from .models import CommercialRequest
from .policies import is_sales_operator, is_system_admin, visible_commercial_requests
from .services import (
    approve_commercial_request,
    assign_commercial_request,
    cancel_commercial_request,
    create_commercial_request,
    get_commercial_request_availability,
    observe_commercial_request,
    reject_commercial_request,
    resubmit_commercial_request,
    start_commercial_request_review,
    submit_commercial_request,
    update_commercial_request_draft,
)


def _request_queryset(user):
    return visible_commercial_requests(user).select_related(
        "customer", "sales_advisor", "assigned_operator"
    )


def _form_lines(formset) -> list[dict]:
    return [
        {
            "product": form.cleaned_data["product"],
            "requested_quantity": form.cleaned_data["requested_quantity"],
            "notes": form.cleaned_data.get("notes", ""),
        }
        for form in formset.forms
        if getattr(form, "cleaned_data", None) and not form.cleaned_data.get("DELETE")
    ]


class CommercialRequestListView(BusinessPermissionRequiredMixin, ListView):
    permission_required = "orders.view_commercialrequest"
    template_name = "orders/request_list.html"
    context_object_name = "commercial_requests"
    paginate_by = 25
    list_mode = "all"

    def get_queryset(self):
        queryset = _request_queryset(self.request.user).annotate(line_count=Count("lines"))
        if self.list_mode == "mine":
            queryset = queryset.filter(sales_advisor=self.request.user)
        elif self.list_mode == "review":
            queryset = queryset.filter(
                status__in=(
                    CommercialRequest.Status.SUBMITTED,
                    CommercialRequest.Status.UNDER_REVIEW,
                    CommercialRequest.Status.OBSERVED,
                )
            )
        search = self.request.GET.get("q", "").strip()
        if search:
            numeric = search.upper().removeprefix("REQ-").lstrip("0") or "0"
            query = Q(customer__legal_name__icontains=search) | Q(
                customer__document_number__icontains=search
            )
            if numeric.isdigit():
                query |= Q(pk=int(numeric))
            queryset = queryset.filter(query)
        status = self.request.GET.get("status", "")
        priority = self.request.GET.get("priority", "")
        if status in CommercialRequest.Status.values:
            queryset = queryset.filter(status=status)
        if priority in CommercialRequest.Priority.values:
            queryset = queryset.filter(priority=priority)
        return queryset.order_by("-created_at", "-pk")

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        params = self.request.GET.copy()
        params.pop("page", None)
        context.update(
            {
                "list_mode": self.list_mode,
                "statuses": CommercialRequest.Status.choices,
                "priorities": CommercialRequest.Priority.choices,
                "filters": self.request.GET,
                "pagination_query": params.urlencode(),
            }
        )
        return context


class MyCommercialRequestListView(CommercialRequestListView):
    list_mode = "mine"


class ReviewCommercialRequestListView(CommercialRequestListView):
    list_mode = "review"


class CommercialRequestDetailView(BusinessPermissionRequiredMixin, DetailView):
    permission_required = "orders.view_commercialrequest"
    template_name = "orders/request_detail.html"
    context_object_name = "commercial_request"

    def get_queryset(self):
        return _request_queryset(self.request.user).prefetch_related(
            "lines__product__stock_uom",
            "status_history__actor",
            "stock_reservations__lines__allocations__warehouse",
            "fulfillment_orders",
        )

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        instance = self.object
        user = self.request.user
        initial = {"expected_version": instance.version}
        admin = is_system_admin(user)
        operator = is_sales_operator(user)
        owner = instance.sales_advisor_id == user.pk
        assigned = instance.assigned_operator_id == user.pk
        reservation_history = list(instance.stock_reservations.all())
        active_reservation = next(
            (item for item in reservation_history if item.status in item.ACTIVE_STATUSES), None
        )
        fulfillment_history = list(instance.fulfillment_orders.all())
        active_fulfillment = next(
            (item for item in fulfillment_history if item.status not in item.TERMINAL_STATUSES),
            None,
        )
        context.update(
            {
                "version_form": ExpectedVersionForm(initial=initial),
                "note_form": TransitionNoteForm(initial=initial),
                "assignment_form": AssignmentForm(initial=initial),
                "can_edit": (
                    instance.status in CommercialRequest.EDITABLE_STATUSES
                    and user.has_perm("orders.edit_own_commercial_request")
                    and (owner or admin)
                ),
                "can_submit": (
                    instance.status == CommercialRequest.Status.DRAFT
                    and user.has_perm("orders.submit_commercial_request")
                    and (owner or operator or admin)
                ),
                "can_resubmit": (
                    instance.status == CommercialRequest.Status.OBSERVED
                    and user.has_perm("orders.submit_commercial_request")
                    and (owner or admin)
                ),
                "can_assign": (
                    instance.status
                    in {
                        CommercialRequest.Status.SUBMITTED,
                        CommercialRequest.Status.UNDER_REVIEW,
                    }
                    and user.has_perm("orders.assign_commercial_request")
                ),
                "can_start_review": (
                    instance.status == CommercialRequest.Status.SUBMITTED
                    and user.has_perm("orders.review_commercial_request")
                    and (admin or (operator and (not instance.assigned_operator_id or assigned)))
                ),
                "can_observe": (
                    instance.status == CommercialRequest.Status.UNDER_REVIEW
                    and user.has_perm("orders.review_commercial_request")
                    and (assigned or admin)
                ),
                "can_approve": (
                    instance.status == CommercialRequest.Status.UNDER_REVIEW
                    and user.has_perm("orders.approve_commercial_request")
                    and (assigned or admin)
                ),
                "can_reject": (
                    instance.status == CommercialRequest.Status.UNDER_REVIEW
                    and user.has_perm("orders.reject_commercial_request")
                    and (assigned or admin)
                ),
                "can_cancel": (
                    user.has_perm("orders.cancel_commercial_request")
                    and (
                        admin
                        or (instance.status == CommercialRequest.Status.DRAFT and owner)
                        or (instance.status == CommercialRequest.Status.UNDER_REVIEW and assigned)
                        or (
                            instance.status
                            in {
                                CommercialRequest.Status.SUBMITTED,
                                CommercialRequest.Status.OBSERVED,
                            }
                            and (owner or operator)
                        )
                        or (instance.status == CommercialRequest.Status.APPROVED and operator)
                    )
                ),
                "reservation_history": reservation_history,
                "active_reservation": active_reservation,
                "fulfillment_history": fulfillment_history,
                "active_fulfillment": active_fulfillment,
            }
        )
        return context


class CommercialRequestFormView(BusinessPermissionRequiredMixin, View):
    permission_required = "orders.create_commercial_request"
    template_name = "orders/request_form.html"
    instance = None

    def get_instance(self):
        return None

    def _forms(self, data=None):
        instance = self.instance or CommercialRequest()
        form = CommercialRequestForm(data, instance=instance, actor=self.request.user)
        formset = CommercialRequestLineFormSetFactory(data, instance=instance, prefix="lines")
        return form, formset

    def get(self, request, *args, **kwargs) -> HttpResponse:
        self.instance = self.get_instance()
        form, formset = self._forms()
        return render(
            request,
            self.template_name,
            {"form": form, "formset": formset, "commercial_request": self.instance},
        )

    def post(self, request, *args, **kwargs) -> HttpResponse:
        self.instance = self.get_instance()
        form, formset = self._forms(request.POST)
        if form.is_valid() and formset.is_valid():
            try:
                if self.instance:
                    saved = update_commercial_request_draft(
                        request_id=self.instance.pk,
                        actor=request.user,
                        expected_version=int(request.POST.get("expected_version", 0)),
                        cleaned_data=form.cleaned_data,
                        line_data=_form_lines(formset),
                    )
                else:
                    saved = create_commercial_request(
                        actor=request.user,
                        cleaned_data=form.cleaned_data,
                        line_data=_form_lines(formset),
                    )
            except PermissionDenied:
                raise
            except (ValidationError, IntegrityError, ValueError) as exc:
                message = (
                    "; ".join(exc.messages)
                    if isinstance(exc, ValidationError)
                    else "La solicitud entra en conflicto con información existente."
                )
                form.add_error(None, message)
            else:
                messages.success(request, "Solicitud comercial guardada correctamente.")
                return redirect("orders:detail", pk=saved.pk)
        return render(
            request,
            self.template_name,
            {"form": form, "formset": formset, "commercial_request": self.instance},
            status=400,
        )


class CommercialRequestCreateView(CommercialRequestFormView):
    """Create a commercial request through the shared explicit form flow."""


class CommercialRequestUpdateView(CommercialRequestFormView):
    permission_required = "orders.edit_own_commercial_request"

    def get_instance(self):
        try:
            instance = _request_queryset(self.request.user).get(pk=self.kwargs["pk"])
        except CommercialRequest.DoesNotExist as exc:
            raise PermissionDenied("No tienes acceso a esta solicitud.") from exc
        if instance.status not in CommercialRequest.EDITABLE_STATUSES:
            raise PermissionDenied("El estado actual no admite edición.")
        if instance.sales_advisor_id != self.request.user.pk and not is_system_admin(
            self.request.user
        ):
            raise PermissionDenied("Solo el asesor propietario puede editar esta solicitud.")
        return instance


class CommercialTransitionView(BusinessPermissionRequiredMixin, View):
    service = None
    success_message = "Operación completada."
    form_class = ExpectedVersionForm

    def service_kwargs(self, form) -> dict:
        return {}

    def post(self, request, pk: int) -> HttpResponse:
        form = self.form_class(request.POST)
        if not form.is_valid():
            messages.error(request, "Los datos de la operación no son válidos.")
            return redirect("orders:detail", pk=pk)
        try:
            result = self.service(
                request_id=pk,
                actor=request.user,
                expected_version=form.cleaned_data["expected_version"],
                **self.service_kwargs(form),
            )
        except PermissionDenied:
            raise
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        else:
            message = (
                "La operación ya estaba aplicada."
                if result.already_applied
                else self.success_message
            )
            if result.warning:
                message = f"{message} {result.warning}"
            messages.success(request, message)
        return redirect("orders:detail", pk=pk)


class SubmitCommercialRequestView(CommercialTransitionView):
    permission_required = "orders.submit_commercial_request"
    service = staticmethod(submit_commercial_request)
    success_message = "Solicitud enviada correctamente."


class StartReviewCommercialRequestView(CommercialTransitionView):
    permission_required = "orders.review_commercial_request"
    service = staticmethod(start_commercial_request_review)
    success_message = "Revisión iniciada correctamente."


class ObserveCommercialRequestView(CommercialTransitionView):
    permission_required = "orders.review_commercial_request"
    service = staticmethod(observe_commercial_request)
    success_message = "Solicitud observada correctamente."
    form_class = TransitionNoteForm

    def service_kwargs(self, form) -> dict:
        return {"note": form.cleaned_data["note"]}


class ResubmitCommercialRequestView(CommercialTransitionView):
    permission_required = "orders.submit_commercial_request"
    service = staticmethod(resubmit_commercial_request)
    success_message = "Solicitud reenviada correctamente."


class ApproveCommercialRequestView(CommercialTransitionView):
    permission_required = "orders.approve_commercial_request"
    service = staticmethod(approve_commercial_request)
    success_message = "Solicitud aprobada correctamente."


class RejectCommercialRequestView(ObserveCommercialRequestView):
    permission_required = "orders.reject_commercial_request"
    service = staticmethod(reject_commercial_request)
    success_message = "Solicitud rechazada correctamente."


class CancelCommercialRequestView(ObserveCommercialRequestView):
    permission_required = "orders.cancel_commercial_request"
    service = staticmethod(cancel_commercial_request)
    success_message = "Solicitud cancelada correctamente."


class AssignCommercialRequestView(CommercialTransitionView):
    permission_required = "orders.assign_commercial_request"
    service = staticmethod(assign_commercial_request)
    success_message = "Solicitud asignada correctamente."
    form_class = AssignmentForm

    def service_kwargs(self, form) -> dict:
        return {"operator": form.cleaned_data["operator"]}


class CommercialRequestAvailabilityView(BusinessPermissionRequiredMixin, View):
    permission_required = "orders.view_commercial_request_availability"

    def get(self, request, pk: int) -> HttpResponse:
        report = get_commercial_request_availability(request_id=pk, actor=request.user)
        commercial_request = _request_queryset(request.user).get(pk=pk)
        return render(
            request,
            "orders/request_availability.html",
            {"report": report, "commercial_request": commercial_request},
        )
