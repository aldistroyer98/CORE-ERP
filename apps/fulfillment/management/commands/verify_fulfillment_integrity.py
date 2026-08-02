from collections import defaultdict
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, Q, Sum

from apps.inventory.models import StockLedgerEntry, StockMovement
from apps.orders.models import CommercialRequest
from apps.reservations.models import ReservationLedgerEntry
from apps.shipping.models import (
    DeliveryEvidence,
    ReservationConsumption,
    Shipment,
    ShipmentLine,
    ShipmentPackage,
)
from apps.traceability.models import QualityStatus
from apps.users.constants import SYSTEM_ADMIN_ROLE
from apps.warehouses.models import Warehouse, WarehouseUserAccess

from ...models import FulfillmentOrder, Package, PackageItem, PickingLine, PickingList


class Command(BaseCommand):
    help = "Verifica, sin modificar datos, la integridad de fulfillment, picking y packing."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--fulfillment", type=int)
        parser.add_argument("--picking", type=int)
        parser.add_argument("--shipment", type=int)
        parser.add_argument("--request", type=int)
        parser.add_argument("--reservation", type=int)
        parser.add_argument("--warehouse", help="Código de almacén.")

    @staticmethod
    def _require_identity(queryset, label: str):
        instance = queryset.first()
        if instance is None:
            raise CommandError(f"No existe {label} indicado.")
        return instance

    @staticmethod
    def _is_global_operator(user) -> bool:
        return bool(
            user
            and user.is_active
            and (user.is_superuser or user.groups.filter(name=SYSTEM_ADMIN_ROLE).exists())
        )

    def _has_warehouse_level(self, user, warehouse_id: int, minimum: str) -> bool:
        if self._is_global_operator(user):
            return True
        levels = {
            "VIEW": ("VIEW", "OPERATE", "MANAGE"),
            "OPERATE": ("OPERATE", "MANAGE"),
            "MANAGE": ("MANAGE",),
        }[minimum]
        return WarehouseUserAccess.objects.filter(
            user=user,
            warehouse_id=warehouse_id,
            is_active=True,
            access_level__in=levels,
        ).exists()

    def _scope(self, options):
        fulfillments = FulfillmentOrder.objects.all()
        warehouse = None

        if options["fulfillment"]:
            self._require_identity(fulfillments.filter(pk=options["fulfillment"]), "el fulfillment")
            fulfillments = fulfillments.filter(pk=options["fulfillment"])
        if options["picking"]:
            picking = self._require_identity(
                PickingList.objects.filter(pk=options["picking"]), "el picking"
            )
            fulfillments = fulfillments.filter(pk=picking.fulfillment_order_id)
        if options["shipment"]:
            shipment = self._require_identity(
                Shipment.objects.filter(pk=options["shipment"]), "el shipment"
            )
            fulfillments = fulfillments.filter(pk=shipment.fulfillment_order_id)
        if options["request"]:
            self._require_identity(
                CommercialRequest.objects.filter(pk=options["request"]), "la solicitud"
            )
            fulfillments = fulfillments.filter(commercial_request_id=options["request"])
        if options["reservation"]:
            from apps.reservations.models import StockReservation

            self._require_identity(
                StockReservation.objects.filter(pk=options["reservation"]), "la reserva"
            )
            fulfillments = fulfillments.filter(reservation_id=options["reservation"])
        if options["warehouse"]:
            warehouse = self._require_identity(
                Warehouse.objects.filter(code__iexact=options["warehouse"].strip()),
                "el almacén",
            )
            fulfillments = fulfillments.filter(
                Q(picking_lists__warehouse=warehouse)
                | Q(packages__origin_warehouse=warehouse)
                | Q(shipments__origin_warehouse=warehouse)
            ).distinct()
        return fulfillments, warehouse

    def handle(self, *args, **options) -> None:
        fulfillments, warehouse = self._scope(options)
        fulfillment_ids = list(fulfillments.values_list("pk", flat=True))
        picking_lists = PickingList.objects.filter(fulfillment_order_id__in=fulfillment_ids)
        lines = PickingLine.objects.filter(picking_list__fulfillment_order_id__in=fulfillment_ids)
        packages = Package.objects.filter(fulfillment_order_id__in=fulfillment_ids)
        items = PackageItem.objects.filter(package__fulfillment_order_id__in=fulfillment_ids)
        shipments = Shipment.objects.filter(fulfillment_order_id__in=fulfillment_ids)
        shipment_lines = ShipmentLine.objects.filter(
            shipment__fulfillment_order_id__in=fulfillment_ids
        )
        if warehouse:
            picking_lists = picking_lists.filter(warehouse=warehouse)
            lines = lines.filter(warehouse=warehouse)
            packages = packages.filter(origin_warehouse=warehouse)
            items = items.filter(package__origin_warehouse=warehouse)
            shipments = shipments.filter(origin_warehouse=warehouse)
            shipment_lines = shipment_lines.filter(warehouse=warehouse)

        errors: list[str] = []
        self._check_access(picking_lists, packages, shipments, errors)
        self._check_fulfillment(fulfillments, errors)
        self._check_picking(picking_lists, lines, errors)
        self._check_packing(packages, items, errors)
        self._check_shipping(shipments, shipment_lines, errors)
        self._check_files(shipments, errors)

        if errors:
            for error in errors:
                self.stderr.write(self.style.ERROR(error))
            raise CommandError(f"Se encontraron {len(errors)} inconsistencias de fulfillment.")

        self.stdout.write(
            self.style.SUCCESS(
                "Integridad de fulfillment correcta: "
                f"{len(fulfillment_ids)} órdenes, {picking_lists.count()} picking, "
                f"{packages.count()} paquetes y {shipments.count()} shipments."
            )
        )

    def _check_access(self, picking_lists, packages, shipments, errors: list[str]) -> None:
        invalid_accesses = WarehouseUserAccess.objects.filter(is_active=True).filter(
            Q(user__is_active=False) | Q(warehouse__is_active=False)
        )
        if invalid_accesses.exists():
            errors.append(
                f"Accesos activos con usuario o almacén inactivo: {invalid_accesses.count()}."
            )

        for picking in picking_lists.select_related("warehouse", "assigned_to"):
            is_operational = picking.status not in {
                PickingList.Status.VERIFIED,
                PickingList.Status.CANCELLED,
            }
            if is_operational and not picking.warehouse.is_active:
                errors.append(f"{picking.picking_number}: almacén inactivo.")
            if (
                is_operational
                and picking.assigned_to_id
                and not self._has_warehouse_level(
                    picking.assigned_to, picking.warehouse_id, "OPERATE"
                )
            ):
                errors.append(f"{picking.picking_number}: operador sin acceso OPERATE al almacén.")

        for package in packages.select_related("origin_warehouse"):
            if (
                package.status != Package.Status.DISPATCHED
                and not package.origin_warehouse.is_active
            ):
                errors.append(f"{package.package_code}: almacén inactivo.")

        for shipment in shipments.select_related("origin_warehouse"):
            if (
                shipment.status in {Shipment.Status.DRAFT, Shipment.Status.READY}
                and not shipment.origin_warehouse.is_active
            ):
                errors.append(f"{shipment.shipment_number}: almacén operativo inactivo.")

    def _check_fulfillment(self, fulfillments, errors: list[str]) -> None:
        duplicates = (
            fulfillments.exclude(status__in=FulfillmentOrder.TERMINAL_STATUSES)
            .values("commercial_request_id")
            .annotate(total=Count("pk"))
            .filter(total__gt=1)
        )
        if duplicates.exists():
            errors.append("Existen solicitudes con más de un fulfillment activo.")

        for fulfillment in fulfillments.select_related(
            "commercial_request", "reservation", "released_by", "closed_by", "cancelled_by"
        ).prefetch_related("picking_lists", "packages", "shipments"):
            prefix = fulfillment.fulfillment_number
            if fulfillment.commercial_request.status != CommercialRequest.Status.APPROVED:
                errors.append(f"{prefix}: solicitud comercial no aprobada.")
            if fulfillment.reservation.commercial_request_id != fulfillment.commercial_request_id:
                errors.append(f"{prefix}: reserva de otra solicitud.")
            if fulfillment.version < 1:
                errors.append(f"{prefix}: versión no positiva.")
            if fulfillment.allow_partial_fulfillment and not fulfillment.partial_fulfillment_reason:
                errors.append(f"{prefix}: autorización parcial sin motivo.")
            if not fulfillment.released_at or not fulfillment.released_by_id:
                errors.append(f"{prefix}: liberación sin timestamp o actor.")

            all_picking = list(fulfillment.picking_lists.all())
            all_packages = list(fulfillment.packages.all())
            all_shipments = list(fulfillment.shipments.all())
            if fulfillment.status in {
                FulfillmentOrder.Status.VERIFIED,
                FulfillmentOrder.Status.PACKING,
                FulfillmentOrder.Status.PACKED,
                FulfillmentOrder.Status.PARTIALLY_DISPATCHED,
                FulfillmentOrder.Status.DISPATCHED,
                FulfillmentOrder.Status.PARTIALLY_DELIVERED,
                FulfillmentOrder.Status.DELIVERED,
                FulfillmentOrder.Status.CLOSED,
            } and (
                not all_picking or any(p.status != PickingList.Status.VERIFIED for p in all_picking)
            ):
                errors.append(f"{prefix}: estado avanzado con picking no verificado.")
            if fulfillment.status in {
                FulfillmentOrder.Status.PACKED,
                FulfillmentOrder.Status.PARTIALLY_DISPATCHED,
                FulfillmentOrder.Status.DISPATCHED,
                FulfillmentOrder.Status.PARTIALLY_DELIVERED,
                FulfillmentOrder.Status.DELIVERED,
                FulfillmentOrder.Status.CLOSED,
            } and (not all_packages or any(p.status == Package.Status.OPEN for p in all_packages)):
                errors.append(f"{prefix}: estado avanzado con paquete abierto o inexistente.")
            if fulfillment.status == FulfillmentOrder.Status.CLOSED:
                if not fulfillment.closed_at or not fulfillment.closed_by_id:
                    errors.append(f"{prefix}: cierre sin timestamp o actor.")
                if not all_shipments or any(
                    s.status != Shipment.Status.DELIVERED for s in all_shipments
                ):
                    errors.append(f"{prefix}: cerrado sin entrega completa.")
            if fulfillment.status == FulfillmentOrder.Status.CANCELLED and (
                not fulfillment.cancelled_at
                or not fulfillment.cancelled_by_id
                or not fulfillment.cancellation_reason
            ):
                errors.append(f"{prefix}: cancelación incompleta.")

    def _check_picking(self, picking_lists, lines, errors: list[str]) -> None:
        for picking in picking_lists.select_related("fulfillment_order", "warehouse"):
            prefix = picking.picking_number
            if picking.wave_number < 1 or picking.version < 1:
                errors.append(f"{prefix}: ola o versión no positiva.")
            if (
                picking.status
                in {
                    PickingList.Status.ASSIGNED,
                    PickingList.Status.IN_PROGRESS,
                    PickingList.Status.DISCREPANCY,
                    PickingList.Status.PICKED,
                    PickingList.Status.VERIFIED,
                }
                and not picking.assigned_to_id
            ):
                errors.append(f"{prefix}: estado asignado sin operador.")
            if picking.status in {
                PickingList.Status.IN_PROGRESS,
                PickingList.Status.DISCREPANCY,
                PickingList.Status.PICKED,
                PickingList.Status.VERIFIED,
            } and (not picking.started_at or not picking.started_by_id):
                errors.append(f"{prefix}: inicio incompleto.")
            if picking.status in {PickingList.Status.PICKED, PickingList.Status.VERIFIED} and (
                not picking.completed_at or not picking.completed_by_id
            ):
                errors.append(f"{prefix}: finalización incompleta.")
            if picking.status == PickingList.Status.VERIFIED and (
                not picking.verified_at or not picking.verified_by_id
            ):
                errors.append(f"{prefix}: verificación incompleta.")

        for line in lines.select_related(
            "picking_list",
            "reservation_allocation__reservation_line",
            "product",
            "warehouse",
            "location",
            "batch",
            "serial_number",
        ):
            allocation = line.reservation_allocation
            prefix = f"Línea de picking {line.pk}"
            dimensions = (
                line.product_id,
                line.warehouse_id,
                line.location_id,
                line.batch_id,
                line.serial_number_id,
                line.quality_status,
            )
            expected = (
                allocation.product_id,
                allocation.warehouse_id,
                allocation.location_id,
                allocation.batch_id,
                allocation.serial_number_id,
                allocation.quality_status,
            )
            if dimensions != expected:
                errors.append(f"{prefix}: dimensiones diferentes de la asignación.")
            if line.picking_list.warehouse_id != line.warehouse_id:
                errors.append(f"{prefix}: almacén distinto de la lista.")
            if (
                allocation.reservation_line.reservation_id
                != line.picking_list.fulfillment_order.reservation_id
            ):
                errors.append(f"{prefix}: asignación de otra reserva.")
            if line.reserved_quantity_snapshot <= 0:
                errors.append(f"{prefix}: cantidad reservada no positiva.")
            if not Decimal("0") <= line.picked_quantity <= line.reserved_quantity_snapshot:
                errors.append(f"{prefix}: cantidad recogida fuera de rango.")
            if not Decimal("0") <= line.verified_quantity <= line.picked_quantity:
                errors.append(f"{prefix}: cantidad verificada fuera de rango.")
            if line.serial_number_id and (
                line.picked_quantity not in {Decimal("0"), Decimal("1")}
                or line.verified_quantity not in {Decimal("0"), Decimal("1")}
            ):
                errors.append(f"{prefix}: cantidad serial inválida.")
            if bool(line.discrepancy_type) != bool(line.discrepancy_reason):
                errors.append(f"{prefix}: discrepancia sin tipo o motivo.")
            if line.picking_list.status == PickingList.Status.VERIFIED:
                if line.verified_quantity != line.picked_quantity or not line.verified_by_id:
                    errors.append(f"{prefix}: verificación incoherente.")
                dispatched_quantity = line.shipment_lines.filter(
                    shipment__status__in=(
                        Shipment.Status.DISPATCHED,
                        Shipment.Status.DELIVERED,
                    )
                ).aggregate(total=Sum("quantity"))["total"] or Decimal("0")
                is_pending_dispatch = dispatched_quantity < line.verified_quantity
                if is_pending_dispatch and line.quality_status != QualityStatus.RELEASED:
                    errors.append(f"{prefix}: calidad no liberada pendiente de despacho.")
                if (
                    is_pending_dispatch
                    and line.batch_id
                    and (not line.batch.is_active or line.batch.is_expired)
                ):
                    errors.append(f"{prefix}: lote vencido o inactivo pendiente de despacho.")

    def _check_packing(self, packages, items, errors: list[str]) -> None:
        packed_by_line = defaultdict(lambda: Decimal("0"))
        for item in items.select_related(
            "package", "picking_line__picking_list", "product", "batch", "serial_number"
        ):
            line = item.picking_line
            package = item.package
            prefix = f"Contenido de paquete {item.pk}"
            packed_by_line[line.pk] += item.quantity
            if item.quantity <= 0:
                errors.append(f"{prefix}: cantidad no positiva.")
            if line.picking_list.status != PickingList.Status.VERIFIED:
                errors.append(f"{prefix}: picking no verificado.")
            if (
                line.picking_list.fulfillment_order_id != package.fulfillment_order_id
                or line.warehouse_id != package.origin_warehouse_id
            ):
                errors.append(f"{prefix}: fulfillment o almacén incoherente.")
            if (item.product_id, item.batch_id, item.serial_number_id) != (
                line.product_id,
                line.batch_id,
                line.serial_number_id,
            ):
                errors.append(f"{prefix}: dimensiones diferentes del picking.")
            if item.serial_number_id and item.quantity != Decimal("1"):
                errors.append(f"{prefix}: serie con cantidad diferente de uno.")

        line_quantities = dict(
            PickingLine.objects.filter(pk__in=packed_by_line).values_list("pk", "verified_quantity")
        )
        for line_id, total in packed_by_line.items():
            if total > line_quantities[line_id]:
                errors.append(
                    f"Línea de picking {line_id}: embalado {total} supera verificado "
                    f"{line_quantities[line_id]}."
                )

        duplicate_serials = (
            items.exclude(serial_number_id=None)
            .values("serial_number_id")
            .annotate(total=Count("pk"))
            .filter(total__gt=1)
        )
        if duplicate_serials.exists():
            errors.append("Existen series embaladas más de una vez.")
        duplicate_shipments = (
            ShipmentPackage.objects.filter(package__in=packages)
            .exclude(shipment__status=Shipment.Status.CANCELLED_BEFORE_DISPATCH)
            .values("package_id")
            .annotate(total=Count("pk"))
            .filter(total__gt=1)
        )
        if duplicate_shipments.exists():
            errors.append("Existen paquetes vinculados a más de un shipment.")

        for package in packages:
            if package.version < 1 or package.package_number < 1:
                errors.append(f"{package.package_code}: número o versión no positivo.")
            if package.status == Package.Status.SEALED and (
                not package.sealed_at or not package.sealed_by_id or not package.items.exists()
            ):
                errors.append(f"{package.package_code}: sellado incompleto o vacío.")
            if package.status == Package.Status.DISPATCHED and (
                not package.dispatched_at or not package.dispatched_by_id
            ):
                errors.append(f"{package.package_code}: despacho incompleto.")

    def _check_shipping(self, shipments, shipment_lines, errors: list[str]) -> None:
        for shipment in shipments.select_related("fulfillment_order", "origin_warehouse"):
            prefix = shipment.shipment_number
            if shipment.version < 1:
                errors.append(f"{prefix}: versión no positiva.")
            if shipment.allow_partial_dispatch and not shipment.partial_dispatch_reason:
                errors.append(f"{prefix}: despacho parcial sin motivo.")
            links = list(shipment.shipment_packages.select_related("package").all())
            for link in links:
                if (
                    link.package.fulfillment_order_id != shipment.fulfillment_order_id
                    or link.package.origin_warehouse_id != shipment.origin_warehouse_id
                ):
                    errors.append(f"{prefix}: paquete de otro fulfillment o almacén.")
            if shipment.status in {
                Shipment.Status.READY,
                Shipment.Status.DISPATCHED,
                Shipment.Status.DELIVERED,
            }:
                if not links or not shipment.lines.exists():
                    errors.append(f"{prefix}: preparado sin paquetes o líneas.")
            if shipment.status in {Shipment.Status.DISPATCHED, Shipment.Status.DELIVERED} and (
                not shipment.dispatched_at or not shipment.dispatched_by_id
            ):
                errors.append(f"{prefix}: despacho sin timestamp o actor.")
            if shipment.status == Shipment.Status.DELIVERED and (
                not shipment.delivered_at
                or not shipment.delivered_by_id
                or not shipment.received_by_name
            ):
                errors.append(f"{prefix}: entrega incompleta.")

        for line in shipment_lines.select_related(
            "shipment",
            "package_item__package",
            "picking_line",
            "reservation_allocation",
            "stock_movement_line__movement",
        ):
            prefix = f"Línea de shipment {line.pk}"
            allocation = line.reservation_allocation
            dimensions = (
                line.product_id,
                line.warehouse_id,
                line.location_id,
                line.batch_id,
                line.serial_number_id,
                line.quality_status,
            )
            expected = (
                allocation.product_id,
                allocation.warehouse_id,
                allocation.location_id,
                allocation.batch_id,
                allocation.serial_number_id,
                allocation.quality_status,
            )
            if dimensions != expected:
                errors.append(f"{prefix}: dimensiones diferentes de la reserva.")
            if (
                line.picking_line.reservation_allocation_id != allocation.pk
                or line.package_item.picking_line_id != line.picking_line_id
            ):
                errors.append(f"{prefix}: vínculos de picking o paquete incoherentes.")
            if line.quantity <= 0 or line.quantity > line.package_item.quantity:
                errors.append(f"{prefix}: cantidad fuera de lo embalado.")

            dispatched = line.shipment.status in {
                Shipment.Status.DISPATCHED,
                Shipment.Status.DELIVERED,
            }
            consumption = ReservationConsumption.objects.filter(shipment_line=line).first()
            if not dispatched:
                if line.stock_movement_line_id or consumption:
                    errors.append(f"{prefix}: inventario consumido antes del despacho.")
                continue
            if not line.stock_movement_line_id:
                errors.append(f"{prefix}: despacho sin movimiento físico.")
                continue
            movement_line = line.stock_movement_line
            movement = movement_line.movement
            linked_quantity = (
                ShipmentLine.objects.filter(stock_movement_line_id=movement_line.pk).aggregate(
                    total=Sum("quantity")
                )["total"]
                or Decimal("0")
            )
            if (
                movement.movement_type != StockMovement.MovementType.ISSUE
                or movement.status != StockMovement.Status.POSTED
                or movement_line.product_id != line.product_id
                or movement_line.batch_id != line.batch_id
                or movement_line.serial_number_id != line.serial_number_id
                or movement_line.source_warehouse_id != line.warehouse_id
                or movement_line.source_location_id != line.location_id
                or movement_line.source_quality_status != line.quality_status
                or movement_line.quantity != linked_quantity
            ):
                errors.append(f"{prefix}: movimiento físico incoherente.")
            ledger = StockLedgerEntry.objects.filter(
                movement_line=movement_line,
                entry_side=StockLedgerEntry.EntrySide.SOURCE,
            ).first()
            if not ledger or ledger.quantity_delta != -linked_quantity:
                errors.append(f"{prefix}: kardex físico ausente o incoherente.")
            if not consumption or consumption.quantity != line.quantity:
                errors.append(f"{prefix}: consumo de reserva ausente o incoherente.")
                continue
            reservation_ledger = consumption.reservation_ledger_entry
            if (
                reservation_ledger.event_type != ReservationLedgerEntry.EventType.CONSUMED
                or reservation_ledger.allocation_id != allocation.pk
                or reservation_ledger.quantity_delta != -line.quantity
            ):
                errors.append(f"{prefix}: ledger de reserva incoherente.")

    def _check_files(self, shipments, errors: list[str]) -> None:
        evidence = DeliveryEvidence.objects.filter(shipment__in=shipments).exclude(file="")
        for item in evidence:
            try:
                exists = bool(item.file.name and item.file.storage.exists(item.file.name))
            except OSError:
                exists = False
            if not exists:
                errors.append(f"Evidencia {item.pk}: archivo no encontrado en almacenamiento.")
