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

Pedido aprobado
→ sistema consulta disponibilidad
→ selecciona lotes válidos
→ aplica FEFO
→ crea reservas
→ disminuye disponibilidad

La reserva no disminuye el stock físico.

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

En CORE6 también puede cancelarse una aprobación mediante autorización y motivo
controlados. Como todavía no existen reservas, la cancelación no libera ni cambia
ninguna cantidad de inventario. CORE7 deberá liberar reservas antes de completar
esa transición cuando las incorpore.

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
