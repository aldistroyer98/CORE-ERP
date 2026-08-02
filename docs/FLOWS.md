# Flujos operativos — CORE ERP

La Ejecución 05 amplía los ingresos, transferencias, salidas, ajustes y
reversiones de CORE4 para productos sin trazabilidad, por lote o por serie. Toda
cantidad continúa originándose en movimientos publicados del mismo motor.

## 1. Ingreso de reactivos

Producto esperado
→ recepción física
→ registro de lote
→ registro de vencimiento
→ ingreso a cuarentena
→ inspección
→ liberación
→ transferencia a disponible

El ingreso a cuarentena aumenta el stock físico, pero no el disponible.
La inspección genera un movimiento `QUALITY_CHANGE`; no edita el saldo. Puede
liberar u observar solo una parte del lote y conserva ubicación e identidad.

## 2. Solicitud comercial

Asesor crea borrador
→ selecciona cliente
→ selecciona dirección
→ agrega productos
→ envía solicitud
→ se congelan snapshots
→ operador comercial se asigna o es asignado
→ inicia revisión
→ aprueba, observa o rechaza

Una solicitud observada vuelve al asesor para corregir y reenviar. El reenvío
refresca los snapshots. Cada transición bloquea la cabecera, valida la versión
esperada y agrega historial y auditoría. Una aprobación con stock insuficiente
puede mostrar advertencia, pero no reserva, bloquea ni mueve inventario.

Hasta este punto no existe movimiento físico.

## 3. Reserva

Solicitud aprobada
→ usuario consulta una propuesta no vinculante
→ confirma reserva completa o autoriza parcial
→ servicio bloquea solicitud, identidades y balances
→ recalcula disponibilidad
→ selecciona stock liberado; lotes por FEFO o series concretas
→ crea asignaciones y libro lógico
→ incrementa reservado y disminuye disponibilidad

La reserva no disminuye el stock físico ni crea kardex. Una parcial conserva el
faltante y puede completarse después sin reemplazar asignaciones existentes.

## 4. Fulfillment y picking

Solicitud aprobada con reserva activa
→ Jefe de almacén libera a fulfillment
→ se crea una lista por almacén
→ se asigna operador con acceso `OPERATE`
→ operador inicia y registra cantidades
→ informa discrepancias cuando corresponda
→ completa la lista
→ otro usuario con `MANAGE` verifica
→ un top-up posterior puede generar otra ola

Liberar, recoger y verificar no disminuyen stock físico ni reservado y no crean
movimientos o ledgers. Cada servicio bloquea sus filas, exige versión esperada y
respeta `WarehouseUserAccess`.

## 5. Despacho

Picking verificado
→ se distribuye en uno o varios paquetes
→ se sellan paquetes
→ se crea Shipment de un solo almacén
→ se preparan sus líneas y queda READY
→ Jefe de almacén confirma despacho
→ disminuyen físico y reservado por igual
→ se crean movimiento, kardex, consumo y ledger de reserva
→ Shipment queda DISPATCHED

Packing y preparación no mueven cantidades. Un despacho parcial justificado
consume solo sus paquetes; el resto continúa reservado. La doble confirmación es
idempotente y todo el despacho se confirma o revierte como una transacción.

## 6. Entrega y cierre

Shipment despachado
→ se confirma receptor y entrega
→ se adjunta evidencia o referencia validada
→ todos los Shipments quedan entregados
→ no quedan picking, discrepancias, paquetes ni reserva activa
→ Jefe de almacén cierra FulfillmentOrder

Entrega y cierre no modifican inventario ni reserva. Un remanente debe liberarse
explícitamente antes del cierre; nunca se libera de forma silenciosa.

## 7. Cancelación

### Antes de reservar

La solicitud cambia a CANCELADO sin movimientos.

Una solicitud aprobada sin reserva se cancela normalmente. Si tiene reserva
activa, CORE7 libera todas sus asignaciones y cambia ambos estados dentro de una
sola transacción; cualquier fallo revierte la cancelación completa.

### Después de reservar

Las reservas se liberan y el stock disponible aumenta.

### Después de despachar

No se cancela directamente. Se registra una devolución.

## 8. Devolución

Cliente devuelve producto
→ recepción de devolución
→ ingreso a devoluciones o cuarentena
→ evaluación
→ liberación, observación o baja

Una devolución no debe quedar disponible hasta ser evaluada.

## 9. Transferencia

Almacén origen
→ validación de existencia
→ selección de lote o serie
→ confirmación de transferencia
→ salida del origen
→ ingreso al destino

El stock total de la empresa no cambia.

Cada confirmación se publica de forma atómica, actualiza la proyección de saldo
y agrega entradas inmutables al kardex. Una corrección genera una reversión; no
edita el movimiento original.

## 10. Vencimiento y FEFO

La fecha vencida vuelve `allocatable_quantity` igual a cero de inmediato. El
comando `process_expired_batches` solo informa por defecto; con `--apply` y actor
autorizado crea inspecciones `MARK_EXPIRED` y movimientos de calidad idempotentes.

FEFO consulta únicamente stock `RELEASED`, activo y no vencido. Sugiere lotes en
orden de vencimiento y puede repartir una cantidad entre varios, pero no reserva,
no despacha y no modifica inventario.

## 11. Expiración de reservas

`process_expired_reservations` lista reservas activas vencidas sin modificar
datos. Con `--apply --actor` usa el servicio transaccional de expiración, libera
solo el `reserved_quantity` remanente, conserva asignaciones, consumos y libro, y
no crea movimientos físicos.
Su programación futura corresponde a infraestructura; CORE7 no añade Celery.
