from dataclasses import dataclass

from django.contrib.auth.models import Group, Permission
from django.db import transaction

from .constants import CANONICAL_ROLES, ROLE_PERMISSION_CODENAMES


@dataclass(frozen=True)
class RoleSyncResult:
    created: tuple[str, ...]
    preserved: tuple[str, ...]


@transaction.atomic
def sync_canonical_roles() -> RoleSyncResult:
    """Create canonical groups and synchronize only Execution 02 permissions."""
    expected_codenames = {
        codename for values in ROLE_PERMISSION_CODENAMES.values() for codename in values
    }
    permissions = {
        permission.codename: permission
        for permission in Permission.objects.filter(
            content_type__app_label="users",
            codename__in=expected_codenames,
        )
    }
    missing_permissions = expected_codenames.difference(permissions)
    if missing_permissions:
        missing = ", ".join(sorted(missing_permissions))
        raise RuntimeError(f"Faltan permisos de Ejecución 02; aplica migraciones: {missing}")
    created: list[str] = []
    preserved: list[str] = []

    for role_name in CANONICAL_ROLES:
        group, was_created = Group.objects.get_or_create(name=role_name)
        (created if was_created else preserved).append(role_name)
        expected_permissions = [
            permissions[codename] for codename in ROLE_PERMISSION_CODENAMES.get(role_name, ())
        ]
        unexpected_execution_permissions = set(permissions.values()).difference(
            expected_permissions
        )
        group.permissions.remove(*unexpected_execution_permissions)
        group.permissions.add(*expected_permissions)

    return RoleSyncResult(tuple(created), tuple(preserved))
