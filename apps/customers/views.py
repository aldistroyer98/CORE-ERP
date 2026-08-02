from django.db.models import Prefetch, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy

from apps.common.crud import (
    MasterActiveView,
    MasterCreateView,
    MasterDetailView,
    MasterListView,
    MasterUpdateView,
)
from apps.users.constants import SALES_ADVISOR_ROLE

from .forms import CustomerAddressForm, CustomerContactForm, CustomerForm
from .models import Customer, CustomerAddress, CustomerContact
from .services import (
    save_address,
    save_contact,
    save_customer,
    set_address_active,
    set_contact_active,
    set_customer_active,
)


class CustomerListView(MasterListView):
    permission_required = "customers.view_customer"
    model = Customer
    template_name = "customers/customer_list.html"
    context_object_name = "customers"

    def get_queryset(self):
        queryset = Customer.objects.all()
        if self.request.user.groups.filter(name=SALES_ADVISOR_ROLE).exists() and not (
            self.request.user.has_perm("customers.change_customer")
        ):
            queryset = queryset.filter(is_active=True)
        search = self.request.GET.get("q", "").strip()
        if search:
            queryset = queryset.filter(
                Q(code__icontains=search)
                | Q(document_number__icontains=search)
                | Q(legal_name__icontains=search)
                | Q(trade_name__icontains=search)
            )
        customer_type = self.request.GET.get("customer_type", "")
        if customer_type:
            queryset = queryset.filter(customer_type=customer_type)
        active = self.request.GET.get("active", "")
        if active in {"true", "false"}:
            queryset = queryset.filter(is_active=active == "true")
        return queryset.order_by("legal_name", "code")

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        context["customer_types"] = Customer.CustomerType.choices
        context["filters"] = self.request.GET
        return context


class CustomerCreateView(MasterCreateView):
    permission_required = "customers.add_customer"
    form_class = CustomerForm
    template_name = "master_data/form.html"
    success_url = reverse_lazy("customers:list")
    success_message = "Cliente creado correctamente."
    extra_context = {
        "page_title": "Crear cliente",
        "submit_label": "Crear cliente",
        "back_url_name": "customers:list",
    }

    def save_form(self, form):
        return save_customer(form=form, actor=self.request.user, request=self.request)


class CustomerUpdateView(MasterUpdateView):
    permission_required = "customers.change_customer"
    model = Customer
    form_class = CustomerForm
    template_name = "master_data/form.html"
    success_url = reverse_lazy("customers:list")
    success_message = "Cliente actualizado correctamente."
    extra_context = {
        "page_title": "Editar cliente",
        "submit_label": "Guardar cambios",
        "back_url_name": "customers:list",
    }

    def save_form(self, form):
        return save_customer(form=form, actor=self.request.user, request=self.request)


class CustomerDetailView(MasterDetailView):
    permission_required = "customers.view_customer"
    model = Customer
    template_name = "customers/customer_detail.html"
    context_object_name = "customer"

    def get_queryset(self):
        addresses = CustomerAddress.objects.order_by("-is_primary_delivery", "label")
        advisor_limited = self.request.user.groups.filter(
            name=SALES_ADVISOR_ROLE
        ).exists() and not (self.request.user.has_perm("customers.change_customer"))
        if advisor_limited:
            addresses = addresses.filter(is_active=True)
        queryset = Customer.objects.prefetch_related(
            Prefetch(
                "contacts", queryset=CustomerContact.objects.order_by("-is_primary", "last_name")
            ),
            Prefetch(
                "addresses",
                queryset=addresses,
            ),
        ).select_related("created_by", "updated_by")
        if advisor_limited:
            queryset = queryset.filter(is_active=True)
        return queryset


class CustomerActiveView(MasterActiveView):
    permission_required = "customers.change_customer"
    model = Customer
    redirect_name = "customers:list"
    set_active_service = staticmethod(set_customer_active)


class CustomerDeactivateView(CustomerActiveView):
    active = False


class CustomerChildCreateView(MasterCreateView):
    child_label = ""

    def _load_customer(self) -> None:
        self.customer = get_object_or_404(Customer, pk=self.kwargs["customer_pk"])

    def get(self, request, *args, **kwargs):
        self._load_customer()
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        self._load_customer()
        return super().post(request, *args, **kwargs)

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        context["parent_object"] = self.customer
        context["back_url"] = reverse("customers:detail", args=(self.customer.pk,))
        return context

    def get_success_url(self) -> str:
        return reverse("customers:detail", args=(self.customer.pk,))


class ContactCreateView(CustomerChildCreateView):
    permission_required = "customers.add_customercontact"
    form_class = CustomerContactForm
    template_name = "master_data/form.html"
    success_message = "Contacto creado correctamente."
    extra_context = {"page_title": "Crear contacto", "submit_label": "Crear contacto"}

    def save_form(self, form):
        return save_contact(
            form=form,
            customer=self.customer,
            actor=self.request.user,
            request=self.request,
        )


class ContactUpdateView(ContactCreateView):
    permission_required = "customers.change_customercontact"
    success_message = "Contacto actualizado correctamente."
    extra_context = {"page_title": "Editar contacto", "submit_label": "Guardar cambios"}

    def _load_customer(self) -> None:
        super()._load_customer()
        self.object = get_object_or_404(
            CustomerContact,
            pk=self.kwargs["pk"],
            customer=self.customer,
        )

    def get_form_kwargs(self) -> dict:
        kwargs = super().get_form_kwargs()
        kwargs["instance"] = self.object
        return kwargs


class AddressCreateView(CustomerChildCreateView):
    permission_required = "customers.add_customeraddress"
    form_class = CustomerAddressForm
    template_name = "master_data/form.html"
    success_message = "Dirección creada correctamente."
    extra_context = {"page_title": "Crear dirección", "submit_label": "Crear dirección"}

    def save_form(self, form):
        return save_address(
            form=form,
            customer=self.customer,
            actor=self.request.user,
            request=self.request,
        )


class AddressUpdateView(AddressCreateView):
    permission_required = "customers.change_customeraddress"
    success_message = "Dirección actualizada correctamente."
    extra_context = {"page_title": "Editar dirección", "submit_label": "Guardar cambios"}

    def _load_customer(self) -> None:
        super()._load_customer()
        self.object = get_object_or_404(
            CustomerAddress,
            pk=self.kwargs["pk"],
            customer=self.customer,
        )

    def get_form_kwargs(self) -> dict:
        kwargs = super().get_form_kwargs()
        kwargs["instance"] = self.object
        return kwargs


class CustomerChildActiveView(MasterActiveView):
    def post(self, request, customer_pk: int, pk: int) -> HttpResponse:
        self.customer = get_object_or_404(Customer, pk=customer_pk)
        get_object_or_404(self.model, pk=pk, customer=self.customer)
        return super().post(request, pk)

    def get_redirect_response(self, instance) -> HttpResponse:
        return redirect("customers:detail", pk=self.customer.pk)


class ContactActiveView(CustomerChildActiveView):
    permission_required = "customers.change_customercontact"
    model = CustomerContact
    set_active_service = staticmethod(set_contact_active)


class ContactDeactivateView(ContactActiveView):
    active = False


class AddressActiveView(CustomerChildActiveView):
    permission_required = "customers.change_customeraddress"
    model = CustomerAddress
    set_active_service = staticmethod(set_address_active)


class AddressDeactivateView(AddressActiveView):
    active = False
