from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import DetailView, FormView, ListView

from .mixins import BusinessPermissionRequiredMixin


class MasterListView(BusinessPermissionRequiredMixin, ListView):
    paginate_by = 20

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        pagination_params = self.request.GET.copy()
        pagination_params.pop("page", None)
        context["pagination_query"] = pagination_params.urlencode()
        return context


class MasterCreateView(BusinessPermissionRequiredMixin, FormView):
    def save_form(self, form):
        raise NotImplementedError

    def form_valid(self, form) -> HttpResponse:
        try:
            self.object = self.save_form(form)
        except (ValidationError, IntegrityError) as exc:
            message = (
                "; ".join(exc.messages)
                if isinstance(exc, ValidationError)
                else "El registro entra en conflicto con información existente."
            )
            form.add_error(None, message)
            return self.form_invalid(form)
        messages.success(self.request, self.success_message)
        return super().form_valid(form)


class MasterUpdateView(MasterCreateView):
    model = None

    def _load_object(self) -> None:
        self.object = get_object_or_404(self.model, pk=self.kwargs["pk"])

    def get(self, request, *args, **kwargs):
        self._load_object()
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        self._load_object()
        return super().post(request, *args, **kwargs)

    def get_form_kwargs(self) -> dict:
        kwargs = super().get_form_kwargs()
        kwargs["instance"] = self.object
        return kwargs


class MasterDetailView(BusinessPermissionRequiredMixin, DetailView):
    pass


class MasterActiveView(BusinessPermissionRequiredMixin, View):
    model = None
    active = True
    redirect_name = ""
    set_active_service = None

    def get_redirect_response(self, instance) -> HttpResponse:
        return redirect(self.redirect_name)

    def post(self, request, pk: int) -> HttpResponse:
        target = get_object_or_404(self.model, pk=pk)
        try:
            instance = self.set_active_service(
                pk=pk,
                active=self.active,
                actor=request.user,
                request=request,
            )
        except (ValidationError, IntegrityError) as exc:
            message = (
                "; ".join(exc.messages)
                if isinstance(exc, ValidationError)
                else "El cambio entra en conflicto con información existente."
            )
            messages.error(request, message)
        else:
            action = "activado" if self.active else "desactivado"
            messages.success(request, f"{instance} se ha {action}.")
        return self.get_redirect_response(target)
