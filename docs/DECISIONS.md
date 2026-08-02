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
