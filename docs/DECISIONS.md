# Decisiones técnicas — CORE ERP

## ADR-001 — Aplicación web

CORE ERP será una aplicación web responsive y posteriormente una PWA.

### Motivo

- Acceso desde diferentes equipos
- Actualizaciones centralizadas
- Uso desde escritorio y móvil
- Eliminación de instalaciones manuales por usuario

## ADR-002 — Backend con Django

Se utilizará Python y Django como base del backend.

### Motivo

- Autenticación incluida
- Usuarios, grupos y permisos
- ORM y migraciones
- Formularios y validaciones
- Panel administrativo
- Pruebas automatizadas
- Curva progresiva de aprendizaje

## ADR-003 — PostgreSQL desde el comienzo

La base de datos funcional será PostgreSQL.

### Motivo

- Transacciones
- Concurrencia
- Restricciones
- Bloqueos de filas
- Integridad referencial
- Consultas y reportes

## ADR-004 — Monolito modular

El sistema comenzará como un monolito modular.

### Motivo

- Menor complejidad
- Despliegue sencillo
- Una sola base de datos
- Transacciones consistentes
- Módulos separables por dominio

No se utilizarán microservicios en el MVP.

## ADR-005 — Frontend inicial integrado

La primera interfaz utilizará Django Templates, HTMX y Bootstrap.

### Motivo

- Un solo proyecto
- Menos configuración
- Validaciones centralizadas
- Interactividad sin SPA completa
- Menor curva de aprendizaje

## ADR-006 — Libro de movimientos

El inventario no se controlará modificando directamente una cantidad en el producto.

Todo cambio será generado por movimientos confirmados.

### Regla

Los movimientos confirmados no se eliminan ni se editan.

Una corrección genera un movimiento inverso y uno correcto.

## ADR-007 — Conexión obligatoria para movimientos

Ingresos, reservas, transferencias, ajustes y despachos requerirán conexión.

### Motivo

Evitar que dos dispositivos sin conexión utilicen simultáneamente el mismo stock.

## ADR-008 — Datos maestros separados del inventario

Productos, clientes y almacenes se implementan en los módulos `catalog`,
`customers` y `warehouses`. Ninguno almacena cantidades, saldos, costos o
reservas. Los cambios se trazan mediante eventos inmutables de datos maestros.

Una ubicación es una posición física dentro de un almacén. Las clasificaciones
de almacén `QUARANTINE`, `OBSERVED` y `EXPIRED` son operativas y no sustituyen
el estado de calidad de un lote. Ambos conceptos permanecerán independientes.

Las direcciones de cliente son datos maestros. La copia histórica de la
dirección utilizada por un pedido se implementará junto con ese dominio en la
Ejecución 06.

## ADR-009 — Ledger histórico y balance proyectado

`StockLedgerEntry` es la fuente histórica inmutable de todo impacto físico.
`StockBalance` es una proyección transaccional para consultas rápidas y nunca se
edita desde formularios o Admin.

La publicación valida el movimiento completo dentro de `transaction.atomic`,
bloquea productos y balances en orden determinista y rechaza cualquier resultado
con stock físico o disponible negativo. Una publicación repetida es idempotente.

Los movimientos publicados y sus líneas no se editan. Toda corrección se realiza
mediante una reversión enlazada que conserva el libro original. Las restricciones
de acceso por almacén se incorporarán en una ejecución posterior.

## ADR-010 — Trazabilidad y calidad como dimensiones independientes

`Product` conserva la identidad comercial; `Batch` o `SerialNumber` conservan la
identidad trazable; `Warehouse` y `WarehouseLocation` conservan la posición
física; `QualityStatus` conserva la condición operativa. Ninguna clasificación de
almacén sustituye el estado de calidad.

La clave de `StockBalance` es producto, almacén, ubicación, lote, serie y calidad,
con nulos no distintos. Esto permite que un lote esté parcialmente liberado,
observado o bloqueado. Una serie puede sumar como máximo una unidad y su ubicación
y calidad actuales se derivan de sus balances, no de campos editables duplicados.

`available_quantity` conserva la fórmula general. `allocatable_quantity` es cero
salvo para stock `RELEASED` con producto e identidad activos y lote no vencido.
Las futuras reservas usarán esta propiedad, pero CORE5 no implementa reservas.

Las transiciones de calidad crean movimientos `QUALITY_CHANGE` balanceados, con
salida del estado anterior y entrada al nuevo en la misma ubicación. El ledger
permanece inmutable. Su reversión solo se autoriza mediante la inspección de
calidad asociada.

FEFO es una consulta determinista que ordena por vencimiento, fabricación,
recepción, código y PK. Sugiere cantidades sin reservar ni modificar stock. Los
vencimientos se detectan por fecha local; su aplicación explícita usa inspecciones
`MARK_EXPIRED`, no actualizaciones directas de saldo.

## ADR-011 — Solicitud comercial separada de reserva y despacho

CORE6 usa `CommercialRequest`, no `SalesOrder`, porque registra una necesidad
comercial aún no reservada, facturada ni despachada. El modelo no contiene datos
de precios, costos, impuestos, monedas o facturación.

Al enviar y reenviar se crean snapshots explícitos del cliente, dirección,
contacto, producto y unidad. Los datos maestros siguen referenciados para validar
relaciones, pero un cambio posterior no reescribe la evidencia revisada.

Las transiciones se ejecutan en `transaction.atomic`, bloquean la cabecera con
`select_for_update` y comparan `expected_version`. Una operación ya aplicada es
idempotente; una versión obsoleta se rechaza y audita. El historial representa
exclusivamente cambios de estado, mientras la auditoría registra también
creación, edición, asignación, fallos y consultas. Ambos son inmutables.

La aprobación consulta `StockBalance.objects.allocatable()` solo para informar.
No crea reservas, no selecciona identidades trazables y no garantiza existencia.
CORE7 implementa la reserva en un módulo separado; CORE8 implementa picking y
despacho mediante dominios logísticos separados, sin ampliar los estados de la
solicitud.

## ADR-012 — Reserva como compromiso lógico separado del kardex físico

CORE7 representa cada compromiso mediante `StockReservation`, líneas que copian
la solicitud aprobada y asignaciones exactas a `StockBalance`. Solo puede existir
una reserva activa por solicitud, aunque se conserva cualquier historial
terminal. Una reserva puede ser completa o parcial; el top-up agrega asignaciones
sin reemplazar las existentes.

`StockBalance` continúa siendo una proyección. `reserved_quantity` se sincroniza
con asignaciones activas y nunca se recalcula desde movimientos físicos.
`ReservationLedgerEntry` conserva deltas lógicos inmutables y no se mezcla con
`StockLedgerEntry`, que conserva exclusivamente cambios físicos. Reservar o
liberar no crea movimiento ni kardex físico.

La asignación usa únicamente stock `RELEASED`, activo y vigente. Lotes siguen
FEFO antes de preferencias de almacén; series se seleccionan individualmente.
Locks PostgreSQL en orden determinista y constraints condicionales impiden
sobreasignación, doble reserva de solicitud y doble reserva de serie. Los
movimientos ordinarios preservan `reserved_quantity` y no pueden dejar
`physical_quantity < reserved_quantity + blocked_quantity`.

Cancelar una solicitud libera atómicamente su reserva. Las expiraciones se
aplican solo mediante comando explícito y actor autorizado; no se introducen
tareas externas. CORE8 consume reserva y físico con una operación especializada
durante despacho.

## ADR-013 — Fulfillment por almacén y despacho reservado especializado

CORE8 introduce `WarehouseUserAccess` como alcance adicional a los permisos de
rol. `VIEW`, `OPERATE` y `MANAGE` son acumulativos; las comprobaciones se aplican
en QuerySets, formularios y servicios para impedir el acceso mediante IDs o URLs
manuales. Ventas conserva consulta agregada, mientras las mutaciones físicas
siempre requieren asignación explícita. Administrador tiene alcance global y
Auditor solo lectura global.

`apps.fulfillment` conserva liberación, olas, picking, verificación y packing.
`apps.shipping` conserva Shipment, entrega, evidencia y
`ReservationConsumption`. Esta separación evita convertir la solicitud comercial
en un workflow de almacén y evita construir un segundo motor de inventario o de
reservas.

Las etapas previas a despacho solo registran intención y evidencia operativa.
`dispatch_shipment` bloquea el grafo en orden determinista y llama a una API
interna de inventario que exige Shipment, líneas, asignaciones y saldos ya
validados. En una sola transacción publica `ISSUE`, reduce físico y reservado por
la misma cantidad, escribe ambos ledgers y crea consumos inmutables. La API
ordinaria de movimientos sigue sin poder consumir reserva.

Los consumos parciales no sobrescriben la cantidad original de la asignación.
La cobertura es consumo histórico más reserva activa; liberar, cancelar o
expirar afecta únicamente el remanente. Entrega y cierre son estados logísticos y
no generan cambios de stock.
