from django import forms

from .models import SecurityAuditEvent


class AuditFilterForm(forms.Form):
    event_type = forms.ChoiceField(
        label="Tipo de evento",
        required=False,
        choices=(("", "Todos"), *SecurityAuditEvent.EventType.choices),
    )
    actor = forms.CharField(label="Actor", required=False, max_length=150)
    target = forms.CharField(label="Usuario objetivo", required=False, max_length=150)
    date_from = forms.DateField(
        label="Desde",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    date_to = forms.DateField(
        label="Hasta",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )


class MasterDataAuditFilterForm(forms.Form):
    action = forms.ChoiceField(label="Acción", required=False, choices=())
    entity = forms.CharField(label="Entidad", required=False, max_length=100)
    actor = forms.CharField(label="Actor", required=False, max_length=150)
    date_from = forms.DateField(
        label="Desde", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    date_to = forms.DateField(
        label="Hasta", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )

    def __init__(self, *args, **kwargs) -> None:
        from .models import MasterDataAuditEvent

        super().__init__(*args, **kwargs)
        self.fields["action"].choices = (("", "Todas"), *MasterDataAuditEvent.Action.choices)
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )


class InventoryAuditFilterForm(forms.Form):
    event_type = forms.ChoiceField(label="Evento", required=False, choices=())
    actor = forms.CharField(label="Actor", required=False, max_length=150)
    movement = forms.CharField(label="Movimiento", required=False, max_length=30)
    date_from = forms.DateField(
        label="Desde", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    date_to = forms.DateField(
        label="Hasta", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )

    def __init__(self, *args, **kwargs) -> None:
        from .models import InventoryAuditEvent

        super().__init__(*args, **kwargs)
        self.fields["event_type"].choices = (("", "Todos"), *InventoryAuditEvent.EventType.choices)
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )


class TraceabilityAuditFilterForm(forms.Form):
    event_type = forms.ChoiceField(label="Evento", required=False, choices=())
    actor = forms.CharField(label="Actor", required=False, max_length=150)
    product = forms.CharField(label="Producto", required=False, max_length=100)
    batch = forms.CharField(label="Lote", required=False, max_length=100)
    serial_number = forms.CharField(label="Serie", required=False, max_length=150)
    inspection = forms.CharField(label="Inspección", required=False, max_length=30)
    date_from = forms.DateField(
        label="Desde", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    date_to = forms.DateField(
        label="Hasta", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )

    def __init__(self, *args, **kwargs) -> None:
        from .models import TraceabilityAuditEvent

        super().__init__(*args, **kwargs)
        self.fields["event_type"].choices = (
            ("", "Todos"),
            *TraceabilityAuditEvent.EventType.choices,
        )
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )


class CommercialRequestAuditFilterForm(forms.Form):
    event_type = forms.ChoiceField(label="Evento", required=False, choices=())
    actor = forms.CharField(label="Actor", required=False, max_length=150)
    request_number = forms.CharField(label="Solicitud", required=False, max_length=30)
    customer = forms.CharField(label="Cliente", required=False, max_length=200)
    status = forms.ChoiceField(label="Estado relacionado", required=False, choices=())
    date_from = forms.DateField(
        label="Desde", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    date_to = forms.DateField(
        label="Hasta", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )

    def __init__(self, *args, **kwargs) -> None:
        from apps.orders.models import CommercialRequest

        from .models import CommercialRequestAuditEvent

        super().__init__(*args, **kwargs)
        self.fields["event_type"].choices = (
            ("", "Todos"),
            *CommercialRequestAuditEvent.EventType.choices,
        )
        self.fields["status"].choices = (("", "Todos"), *CommercialRequest.Status.choices)
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )


class ReservationAuditFilterForm(forms.Form):
    event_type = forms.ChoiceField(label="Evento", required=False, choices=())
    actor = forms.CharField(label="Actor", required=False, max_length=150)
    reservation = forms.CharField(label="Reserva", required=False, max_length=30)
    request_number = forms.CharField(label="Solicitud", required=False, max_length=30)
    customer = forms.CharField(label="Cliente", required=False, max_length=200)
    status = forms.ChoiceField(label="Estado", required=False, choices=())
    date_from = forms.DateField(
        label="Desde", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    date_to = forms.DateField(
        label="Hasta", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )

    def __init__(self, *args, **kwargs) -> None:
        from apps.reservations.models import StockReservation

        from .models import ReservationAuditEvent

        super().__init__(*args, **kwargs)
        self.fields["event_type"].choices = (
            ("", "Todos"),
            *ReservationAuditEvent.EventType.choices,
        )
        self.fields["status"].choices = ("", "Todos"), *StockReservation.Status.choices
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )


class FulfillmentAuditFilterForm(forms.Form):
    event_type = forms.ChoiceField(label="Evento", required=False, choices=())
    actor = forms.CharField(label="Actor", required=False, max_length=150)
    fulfillment = forms.CharField(label="Fulfillment", required=False, max_length=30)
    shipment = forms.CharField(label="Shipment", required=False, max_length=30)
    warehouse = forms.CharField(label="Almacén", required=False, max_length=50)
    date_from = forms.DateField(
        label="Desde", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    date_to = forms.DateField(
        label="Hasta", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )

    def __init__(self, *args, **kwargs) -> None:
        from .models import FulfillmentAuditEvent

        super().__init__(*args, **kwargs)
        self.fields["event_type"].choices = (
            ("", "Todos"),
            *FulfillmentAuditEvent.EventType.choices,
        )
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )
