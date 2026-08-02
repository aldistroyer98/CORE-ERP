from django.core.management.base import BaseCommand, CommandError

from apps.users.roles import sync_canonical_roles


class Command(BaseCommand):
    help = "Crea y sincroniza los roles canónicos de CORE ERP de forma idempotente."

    def handle(self, *args, **options) -> None:
        try:
            result = sync_canonical_roles()
        except RuntimeError as exc:
            raise CommandError(str(exc)) from exc
        created = ", ".join(result.created) or "ninguno"
        preserved = ", ".join(result.preserved) or "ninguno"
        self.stdout.write(f"Roles creados: {created}")
        self.stdout.write(f"Roles conservados: {preserved}")
        self.stdout.write(self.style.SUCCESS("Sincronización de roles completada."))
