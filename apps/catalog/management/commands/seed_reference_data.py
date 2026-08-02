from django.core.management.base import BaseCommand
from django.db import transaction

from apps.catalog.models import ProductCategory, UnitOfMeasure

UNITS = (
    ("UND", "Unidad", "und", False),
    ("CAJ", "Caja", "caj", False),
    ("KIT", "Kit", "kit", False),
    ("FRA", "Frasco", "fra", False),
    ("PAQ", "Paquete", "paq", False),
    ("ML", "Mililitro", "mL", True),
)

CATEGORIES = (
    ("REACTIVOS", "Reactivos"),
    ("EQUIPOS_MEDICOS", "Equipos médicos"),
    ("REPUESTOS", "Repuestos"),
    ("CONSUMIBLES", "Consumibles"),
    ("CALIBRADORES", "Calibradores"),
    ("CONTROLES", "Controles"),
    ("ACCESORIOS", "Accesorios"),
)


class Command(BaseCommand):
    help = "Crea datos de referencia no sensibles de forma idempotente."

    @transaction.atomic
    def handle(self, *args, **options) -> None:
        created: list[str] = []
        preserved: list[str] = []

        for code, name, symbol, allows_decimal in UNITS:
            existing = UnitOfMeasure.objects.filter(code__iexact=code).first()
            if existing:
                preserved.append(f"unidad {existing.code}")
                continue
            UnitOfMeasure.objects.create(
                code=code,
                name=name,
                symbol=symbol,
                allows_decimal=allows_decimal,
            )
            created.append(f"unidad {code}")

        for code, name in CATEGORIES:
            existing = ProductCategory.objects.filter(code__iexact=code).first()
            if existing:
                preserved.append(f"categoría {existing.code}")
                continue
            ProductCategory.objects.create(code=code, name=name)
            created.append(f"categoría {code}")

        self.stdout.write(f"Datos creados: {', '.join(created) or 'ninguno'}")
        self.stdout.write(f"Datos conservados: {', '.join(preserved) or 'ninguno'}")
        self.stdout.write(self.style.SUCCESS("Datos de referencia sincronizados."))
