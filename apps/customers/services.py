from django.db import transaction

from apps.audit.models import MasterDataAuditEvent
from apps.audit.services import record_master_data_event
from apps.common.master_data import audit_changes, save_master_form, set_master_active

from .models import Customer, CustomerAddress, CustomerContact

CUSTOMER_AUDIT_FIELDS = (
    "code",
    "document_type",
    "document_number",
    "legal_name",
    "trade_name",
    "customer_type",
    "phone",
    "email",
    "notes",
    "is_active",
)
CONTACT_AUDIT_FIELDS = (
    "customer",
    "first_name",
    "last_name",
    "job_title",
    "email",
    "phone",
    "mobile",
    "is_primary",
    "is_active",
)
ADDRESS_AUDIT_FIELDS = (
    "customer",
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
    "is_active",
)


def save_customer(*, form, actor, request=None):
    return save_master_form(
        form=form, actor=actor, audit_fields=CUSTOMER_AUDIT_FIELDS, request=request
    )


def set_customer_active(*, pk, active, actor, request=None):
    return set_master_active(
        model=Customer,
        pk=pk,
        active=active,
        actor=actor,
        audit_fields=("is_active",),
        request=request,
    )


@transaction.atomic
def save_contact(*, form, customer: Customer, actor, request=None):
    Customer.objects.select_for_update().get(pk=customer.pk)
    contacts = CustomerContact.objects.select_for_update().filter(customer=customer)
    old_primary_id = (
        contacts.filter(is_primary=True, is_active=True).values_list("pk", flat=True).first()
    )
    form.instance.customer = customer
    if form.cleaned_data["is_primary"] and form.instance.is_active:
        contacts.exclude(pk=form.instance.pk).filter(is_primary=True).update(is_primary=False)
    instance = save_master_form(
        form=form, actor=actor, audit_fields=CONTACT_AUDIT_FIELDS, request=request
    )
    new_primary_id = (
        contacts.filter(is_primary=True, is_active=True).values_list("pk", flat=True).first()
    )
    if old_primary_id != new_primary_id:
        record_master_data_event(
            MasterDataAuditEvent.Action.PRIMARY_CONTACT_CHANGED,
            actor=actor,
            instance=customer,
            changes={"previous_contact_id": old_primary_id, "new_contact_id": new_primary_id},
            request=request,
        )
    return instance


@transaction.atomic
def set_contact_active(*, pk, active, actor, request=None):
    contact = CustomerContact.objects.select_for_update().select_related("customer").get(pk=pk)
    Customer.objects.select_for_update().get(pk=contact.customer_id)
    was_primary = contact.is_primary and contact.is_active
    contact.is_active = active
    if not active:
        contact.is_primary = False
    contact.updated_by = actor
    contact.full_clean()
    contact.save(update_fields=("is_active", "is_primary", "updated_by", "updated_at"))
    record_master_data_event(
        MasterDataAuditEvent.Action.ACTIVATED
        if active
        else MasterDataAuditEvent.Action.DEACTIVATED,
        actor=actor,
        instance=contact,
        changes=audit_changes(contact, ("is_active", "is_primary")),
        request=request,
    )
    if was_primary and not active:
        record_master_data_event(
            MasterDataAuditEvent.Action.PRIMARY_CONTACT_CHANGED,
            actor=actor,
            instance=contact.customer,
            changes={"previous_contact_id": contact.pk, "new_contact_id": None},
            request=request,
        )
    return contact


@transaction.atomic
def save_address(*, form, customer: Customer, actor, request=None):
    Customer.objects.select_for_update().get(pk=customer.pk)
    addresses = CustomerAddress.objects.select_for_update().filter(customer=customer)
    old_primary_id = (
        addresses.filter(is_primary_delivery=True, is_active=True)
        .values_list("pk", flat=True)
        .first()
    )
    form.instance.customer = customer
    if form.cleaned_data["is_primary_delivery"] and form.instance.is_active:
        addresses.exclude(pk=form.instance.pk).filter(is_primary_delivery=True).update(
            is_primary_delivery=False
        )
    instance = save_master_form(
        form=form, actor=actor, audit_fields=ADDRESS_AUDIT_FIELDS, request=request
    )
    new_primary_id = (
        addresses.filter(is_primary_delivery=True, is_active=True)
        .values_list("pk", flat=True)
        .first()
    )
    if old_primary_id != new_primary_id:
        record_master_data_event(
            MasterDataAuditEvent.Action.PRIMARY_ADDRESS_CHANGED,
            actor=actor,
            instance=customer,
            changes={"previous_address_id": old_primary_id, "new_address_id": new_primary_id},
            request=request,
        )
    return instance


@transaction.atomic
def set_address_active(*, pk, active, actor, request=None):
    address = CustomerAddress.objects.select_for_update().select_related("customer").get(pk=pk)
    Customer.objects.select_for_update().get(pk=address.customer_id)
    was_primary = address.is_primary_delivery and address.is_active
    address.is_active = active
    if not active:
        address.is_primary_delivery = False
    address.updated_by = actor
    address.full_clean()
    address.save(update_fields=("is_active", "is_primary_delivery", "updated_by", "updated_at"))
    record_master_data_event(
        MasterDataAuditEvent.Action.ACTIVATED
        if active
        else MasterDataAuditEvent.Action.DEACTIVATED,
        actor=actor,
        instance=address,
        changes=audit_changes(address, ("is_active", "is_primary_delivery")),
        request=request,
    )
    if was_primary and not active:
        record_master_data_event(
            MasterDataAuditEvent.Action.PRIMARY_ADDRESS_CHANGED,
            actor=actor,
            instance=address.customer,
            changes={"previous_address_id": address.pk, "new_address_id": None},
            request=request,
        )
    return address
