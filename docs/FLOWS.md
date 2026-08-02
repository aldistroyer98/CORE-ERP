# Flujos operativos — CORE ERP

La Ejecución 04 habilita ingresos, transferencias, salidas, ajustes y reversiones
para productos sin trazabilidad (`tracking_mode=NONE`). Los productos por lote o
serie permanecen bloqueados hasta la Ejecución 05.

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

## 2. Solicitud comercial

Asesor crea borrador
→ selecciona cliente
→ selecciona dirección
→ agrega productos
→ envía solicitud
→ operador comercial valida
→ aprueba, observa o rechaza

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
