from django import forms

from apps.common.forms import BootstrapFormMixin
from apps.fulfillment.models import Package

from .models import DeliveryEvidence, Shipment


class ShipmentForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Shipment
        fields = (
            "origin_warehouse",
            "shipment_type",
            "allow_partial_dispatch",
            "partial_dispatch_reason",
            "carrier_name",
            "carrier_document",
            "driver_name",
            "driver_document",
            "vehicle_plate",
            "tracking_reference",
            "invoice_reference",
            "dispatch_guide_reference",
        )

    def __init__(self, *args, warehouse_queryset=None, **kwargs):
        super().__init__(*args, **kwargs)
        if warehouse_queryset is not None:
            self.fields["origin_warehouse"].queryset = warehouse_queryset


class ExpectedShipmentVersionForm(BootstrapFormMixin, forms.Form):
    expected_version = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


class PrepareShipmentForm(ExpectedShipmentVersionForm):
    packages = forms.ModelMultipleChoiceField(queryset=Package.objects.none())

    def __init__(self, *args, shipment=None, **kwargs):
        super().__init__(*args, **kwargs)
        if shipment is not None:
            self.fields["packages"].queryset = Package.objects.filter(
                fulfillment_order=shipment.fulfillment_order,
                origin_warehouse=shipment.origin_warehouse,
                status=Package.Status.SEALED,
            ).order_by("package_number", "pk")


class DeliveryConfirmationForm(ExpectedShipmentVersionForm):
    received_by_name = forms.CharField(max_length=200)
    delivery_notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 3}))


class DeliveryEvidenceForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = DeliveryEvidence
        fields = ("evidence_type", "file", "reference_text", "notes")
