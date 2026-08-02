from django import forms
from django.core.exceptions import ValidationError
from django.forms import BaseInlineFormSet, inlineformset_factory

from apps.catalog.models import Product
from apps.common.forms import BootstrapFormMixin
from apps.customers.models import Customer, CustomerAddress, CustomerContact
from apps.users.constants import SALES_ADVISOR_ROLE, SALES_OPERATOR_ROLE, SYSTEM_ADMIN_ROLE
from apps.users.models import User

from .models import CommercialRequest, CommercialRequestLine


class CommercialRequestForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = CommercialRequest
        fields = (
            "customer",
            "delivery_address",
            "customer_contact",
            "sales_advisor",
            "priority",
            "requested_delivery_date",
            "internal_notes",
            "delivery_instructions",
        )
        widgets = {
            "requested_delivery_date": forms.DateInput(attrs={"type": "date"}),
            "internal_notes": forms.Textarea(attrs={"rows": 3}),
            "delivery_instructions": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, actor=None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["customer"].queryset = Customer.objects.filter(is_active=True)
        self.fields["delivery_address"].queryset = CustomerAddress.objects.filter(
            is_active=True,
            address_type__in=(
                CustomerAddress.AddressType.DELIVERY,
                CustomerAddress.AddressType.BOTH,
            ),
        ).select_related("customer")
        self.fields["customer_contact"].queryset = CustomerContact.objects.filter(
            is_active=True
        ).select_related("customer")
        self.fields["sales_advisor"].queryset = User.objects.filter(
            is_active=True, groups__name=SALES_ADVISOR_ROLE
        ).distinct()
        if actor and actor.groups.filter(name=SALES_ADVISOR_ROLE).exists():
            self.fields["sales_advisor"].queryset = User.objects.filter(pk=actor.pk)
            self.fields["sales_advisor"].initial = actor
        self.apply_bootstrap()


class CommercialRequestLineForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = CommercialRequestLine
        fields = ("product", "requested_quantity", "notes")
        widgets = {"notes": forms.TextInput()}

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.filter(
            is_active=True,
            category__is_active=True,
            stock_uom__is_active=True,
        ).select_related("stock_uom")
        self.apply_bootstrap()


class CommercialRequestLineFormSet(BaseInlineFormSet):
    def clean(self) -> None:
        super().clean()
        if any(self.errors):
            return
        products = set()
        active_forms = 0
        for form in self.forms:
            data = getattr(form, "cleaned_data", {})
            if not data or data.get("DELETE"):
                continue
            active_forms += 1
            product = data.get("product")
            if product in products:
                raise ValidationError("No se puede repetir un producto en la solicitud.")
            products.add(product)
        if not 1 <= active_forms <= 100:
            raise ValidationError("La solicitud debe contener entre 1 y 100 líneas.")


CommercialRequestLineFormSetFactory = inlineformset_factory(
    CommercialRequest,
    CommercialRequestLine,
    form=CommercialRequestLineForm,
    formset=CommercialRequestLineFormSet,
    extra=1,
    can_delete=True,
)


class ExpectedVersionForm(BootstrapFormMixin, forms.Form):
    expected_version = forms.IntegerField(min_value=1, widget=forms.HiddenInput())

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.apply_bootstrap()


class TransitionNoteForm(ExpectedVersionForm):
    note = forms.CharField(
        label="Motivo",
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class AssignmentForm(ExpectedVersionForm):
    operator = forms.ModelChoiceField(label="Operador comercial", queryset=User.objects.none())

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["operator"].queryset = User.objects.filter(
            is_active=True,
            groups__name__in=(SALES_OPERATOR_ROLE, SYSTEM_ADMIN_ROLE),
        ).distinct()
        self.apply_bootstrap()
