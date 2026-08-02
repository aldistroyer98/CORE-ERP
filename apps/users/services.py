from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from apps.audit.models import SecurityAuditEvent
from apps.audit.services import record_security_event

from .constants import CANONICAL_ROLES, SYSTEM_ADMIN_ROLE
from .models import User


def _lock_business_admin_role() -> Group:
    try:
        return Group.objects.select_for_update().get(name=SYSTEM_ADMIN_ROLE)
    except Group.DoesNotExist as exc:
        raise ValidationError("Ejecuta sync_roles antes de gestionar administradores.") from exc


def _locked_user(user_id: int) -> User:
    user = User.objects.select_for_update().get(pk=user_id)
    if user.is_superuser:
        raise PermissionDenied("Los superusuarios solo se administran por canales técnicos.")
    return user


def _ensure_another_active_business_admin(user: User) -> None:
    is_business_admin = user.groups.filter(name=SYSTEM_ADMIN_ROLE).exists()
    if not is_business_admin or not user.is_active:
        return
    active_admins = User.objects.filter(is_active=True, groups__name=SYSTEM_ADMIN_ROLE)
    if active_admins.exclude(pk=user.pk).exists():
        return
    raise ValidationError("La operación dejaría al sistema sin administradores activos.")


@transaction.atomic
def create_user(*, actor: User, cleaned_data: dict, request=None) -> User:
    password = cleaned_data.pop("password1")
    cleaned_data.pop("password2", None)
    user = User(**cleaned_data, must_change_password=True, is_staff=False, is_superuser=False)
    user.set_password(password)
    user.full_clean(exclude=("password",))
    user.save()
    record_security_event(
        SecurityAuditEvent.EventType.USER_CREATED,
        request=request,
        actor=actor,
        target_user=user,
        metadata={"username": user.username},
    )
    return user


@transaction.atomic
def update_user(*, actor: User, user_id: int, cleaned_data: dict, request=None) -> User:
    user = _locked_user(user_id)
    changed_fields: list[str] = []
    for field, value in cleaned_data.items():
        if getattr(user, field) != value:
            setattr(user, field, value)
            changed_fields.append(field)
    user.full_clean(exclude=("password",))
    user.save()
    record_security_event(
        SecurityAuditEvent.EventType.USER_UPDATED,
        request=request,
        actor=actor,
        target_user=user,
        metadata={"changed_fields": changed_fields},
    )
    return user


@transaction.atomic
def set_user_active(*, actor: User, user_id: int, active: bool, request=None) -> User:
    _lock_business_admin_role()
    user = _locked_user(user_id)
    if not active:
        _ensure_another_active_business_admin(user)
        from apps.warehouses.services import deactivate_user_warehouse_accesses

        deactivate_user_warehouse_accesses(user=user, actor=actor)
    user.is_active = active
    user.save(update_fields=("is_active", "updated_at"))
    event_type = (
        SecurityAuditEvent.EventType.USER_ACTIVATED
        if active
        else SecurityAuditEvent.EventType.USER_DEACTIVATED
    )
    record_security_event(event_type, request=request, actor=actor, target_user=user)
    return user


@transaction.atomic
def assign_roles(*, actor: User, user_id: int, roles, request=None) -> User:
    _lock_business_admin_role()
    user = _locked_user(user_id)
    role_names = {group.name for group in roles}
    if not role_names.issubset(CANONICAL_ROLES):
        raise ValidationError("Solo se pueden asignar roles canónicos de CORE ERP.")
    if user.groups.filter(name=SYSTEM_ADMIN_ROLE).exists() and SYSTEM_ADMIN_ROLE not in role_names:
        _ensure_another_active_business_admin(user)

    previous_roles = list(
        user.groups.filter(name__in=CANONICAL_ROLES).values_list("name", flat=True)
    )
    unknown_groups = list(user.groups.exclude(name__in=CANONICAL_ROLES))
    user.groups.set([*unknown_groups, *roles])
    record_security_event(
        SecurityAuditEvent.EventType.ROLES_CHANGED,
        request=request,
        actor=actor,
        target_user=user,
        metadata={"previous_roles": previous_roles, "new_roles": sorted(role_names)},
    )
    return user
