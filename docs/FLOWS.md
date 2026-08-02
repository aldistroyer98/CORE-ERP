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

## 4. Picking

Pedido reservado
→ almacén recibe tarea
→ operador localiza productos
→ confirma lote o serie
→ registra cantidades preparadas
→ otro usuario puede verificar

El picking no disminuye stock físico.

## 5. Despacho

Pedido preparado
→ se registra embalaje
→ se registran documentos
→ se registra transportista
→ operador confirma despacho
→ disminuye stock físico
→ se libera la reserva
→ pedido cambia a DESPACHADO

## 6. Cancelación

### Antes de reservar

La solicitud cambia a CANCELADO sin movimientos.

Una solicitud aprobada sin reserva se cancela normalmente. Si tiene reserva
activa, CORE7 libera todas sus asignaciones y cambia ambos estados dentro de una
sola transacción; cualquier fallo revierte la cancelación completa.

### Después de reservar

Las reservas se liberan y el stock disponible aumenta.

### Después de despachar

No se cancela directamente. Se registra una devolución.

## 7. Devolución

Cliente devuelve producto
→ recepción de devolución
→ ingreso a devoluciones o cuarentena
→ evaluación
→ liberación, observación o baja

Una devolución no debe quedar disponible hasta ser evaluada.

## 8. Transferencia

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

## 9. Vencimiento y FEFO

La fecha vencida vuelve `allocatable_quantity` igual a cero de inmediato. El
comando `process_expired_batches` solo informa por defecto; con `--apply` y actor
autorizado crea inspecciones `MARK_EXPIRED` y movimientos de calidad idempotentes.

FEFO consulta únicamente stock `RELEASED`, activo y no vencido. Sugiere lotes en
orden de vencimiento y puede repartir una cantidad entre varios, pero no reserva,
no despacha y no modifica inventario.

## 10. Expiración de reservas

`process_expired_reservations` lista reservas activas vencidas sin modificar
datos. Con `--apply --actor` usa el servicio transaccional de expiración, libera
`reserved_quantity`, conserva asignaciones y libro, y no crea movimientos físicos.
Su programación futura corresponde a infraestructura; CORE7 no añade Celery.
