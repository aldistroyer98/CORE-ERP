from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.reservations.models import StockReservation
from apps.reservations.services import expire_stock_reservation
from apps.users.models import User


class Command(BaseCommand):
    help = "Lista o libera de forma explícita las reservas activas vencidas."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--apply", action="store_true", help="Aplica la expiración.")
        parser.add_argument("--actor", help="Usuario activo que ejecuta la expiración.")
        parser.add_argument("--reservation", type=int, help="ID de reserva.")
        parser.add_argument("--request", type=int, help="ID de solicitud comercial.")

    def handle(self, *args, **options) -> None:
        queryset = StockReservation.objects.filter(
            status__in=StockReservation.ACTIVE_STATUSES,
            expires_at__isnull=False,
            expires_at__lte=timezone.now(),
        ).select_related("commercial_request")
        if options["reservation"]:
            queryset = queryset.filter(pk=options["reservation"])
        if options["request"]:
            queryset = queryset.filter(commercial_request_id=options["request"])
        actor = None
        if options["apply"]:
            if not options["actor"]:
                raise CommandError("--actor es obligatorio junto con --apply.")
            actor = User.objects.filter(username=options["actor"], is_active=True).first()
            if not actor:
                raise CommandError("El actor no existe o está inactivo.")
            if not actor.has_perm("reservations.process_expired_stock_reservations"):
                raise CommandError("El actor no tiene permiso para procesar vencimientos.")
        found = list(queryset.order_by("expires_at", "pk"))
        for reservation in found:
            label = (
                f"{reservation.reservation_number} · "
                f"{reservation.commercial_request.request_number} · {reservation.expires_at}"
            )
            if options["apply"]:
                result = expire_stock_reservation(reservation=reservation, actor=actor)
                suffix = "ya procesada" if result.already_applied else "expirada"
                self.stdout.write(f"{label} · {suffix}")
            else:
                self.stdout.write(f"{label} · pendiente (solo lectura)")
        mode = "aplicadas" if options["apply"] else "detectadas"
        self.stdout.write(self.style.SUCCESS(f"Reservas vencidas {mode}: {len(found)}."))
