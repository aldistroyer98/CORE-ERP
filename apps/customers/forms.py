from django import forms

from apps.common.forms import BootstrapFormMixin

from .models import Customer, CustomerAddress, CustomerContact


class CustomerForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Customer
        fields = (
            "code",
            "document_type",
            "document_number",
            "legal_name",
            "trade_name",
            "customer_type",
            "phone",
            "email",
            "notes",
        )

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.apply_bootstrap()


class CustomerContactForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = CustomerContact
        fields = (
            "first_name",
            "last_name",
            "job_title",
            "email",
            "phone",
            "mobile",
            "is_primary",
        )

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.instance._defer_primary_constraint = True
        self.apply_bootstrap()


class CustomerAddressForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = CustomerAddress
        fields = (
            "label",
            "address_type",
            "address_line_1",
            "address_line_2",
            "district",
            "province",
            "department",
            "postal_code",
            "country",
            "reference",
            "contact_name",
            "contact_phone",
            "latitude",
            "longitude",
            "is_primary_delivery",
        )

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.instance._defer_primary_constraint = True
        self.apply_bootstrap()
