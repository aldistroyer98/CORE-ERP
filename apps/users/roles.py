from dataclasses import dataclass

from django.contrib.auth.models import Group, Permission
from django.db import transaction
from django.db.models import Q

from .constants import CANONICAL_ROLES, ROLE_PERMISSIONS


@dataclass(frozen=True)
class RoleSyncResult:
    created: tuple[str, ...]
    preserved: tuple[str, ...]


@transaction.atomic
def sync_canonical_roles() -> RoleSyncResult:
    """Create canonical groups and synchronize only CORE ERP managed permissions."""
    expected_permission_names = {
        permission_name
        for permission_names in ROLE_PERMISSIONS.values()
        for permission_name in permission_names
    }
    permission_query = Q()
    for permission_name in expected_permission_names:
        app_label, codename = permission_name.split(".", maxsplit=1)
        permission_query |= Q(content_type__app_label=app_label, codename=codename)
    permissions = {
        f"{permission.content_type.app_label}.{permission.codename}": permission
        for permission in Permission.objects.select_related("content_type").filter(permission_query)
    }
    missing_permissions = expected_permission_names.difference(permissions)
    if missing_permissions:
        missing = ", ".join(sorted(missing_permissions))
        raise RuntimeError(
            f"Faltan permisos administrados por CORE ERP; aplica migraciones: {missing}"
        )
    created: list[str] = []
    preserved: list[str] = []

    for role_name in CANONICAL_ROLES:
        group, was_created = Group.objects.get_or_create(name=role_name)
        (created if was_created else preserved).append(role_name)
        expected_permissions = [
            permissions[permission_name] for permission_name in ROLE_PERMISSIONS.get(role_name, ())
        ]
        unexpected_execution_permissions = set(permissions.values()).difference(
            expected_permissions
        )
        group.permissions.remove(*unexpected_execution_permissions)
        group.permissions.add(*expected_permissions)

    return RoleSyncResult(tuple(created), tuple(preserved))
