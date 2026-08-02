# Roadmap — CORE ERP

## Fase 0 — Definición funcional

### Objetivo

Documentar el proceso antes de programar.

### Entregables

- Brief funcional
- Estados del pedido
- Tipos de movimiento
- Roles y permisos
- Mapa de almacenes
- Reglas de inventario
- Flujos operativos
- Glosario del negocio

### Criterio de finalización

Todos los participantes entienden cuándo se reserva stock, cuándo se mueve
físicamente y quién puede confirmar cada operación.

---

## Fase 1 — Base técnica

### Funcionalidades

- Proyecto Django
- PostgreSQL
- Docker Compose
- Variables de entorno
- Aplicaciones modulares
- Autenticación
- Diseño general
- Registro de auditoría
- Pruebas iniciales

### Módulos

- users
- organizations
- audit

### Criterio de finalización

Un usuario puede iniciar sesión y acceder únicamente a las secciones permitidas.

---

## Fase 2 — Catálogos

**Estado:** implementada como Ejecución 03 para datos maestros. El motor de
inventario continúa pendiente.

### Funcionalidades

- Productos
- Categorías
- Marcas
- Unidades de medida
- Clientes
- Contactos
- Direcciones
- Almacenes
- Ubicaciones

### Módulos

- catalog
- customers
- warehouses

### Criterio de finalización

Se puede registrar un producto, un cliente con varias direcciones y una
estructura de almacenes y ubicaciones.

---

## Fase 3 — Motor de inventario

**Estado histórico:** motor básico implementado como Ejecución 04 y trazabilidad,
calidad, vencimientos y FEFO como Ejecución 05. CORE6–CORE8 añadieron solicitudes,
reservas y despacho sin reemplazar este motor.

### Funcionalidades

- Ingresos
- Transferencias
- Salidas
- Ajustes
- Lotes
- Vencimientos
- Números de serie
- Estados de calidad
- Balances
- Kardex
- Auditoría

### Módulos

- inventory

### Criterio de finalización

El sistema puede ejecutar:

Ingreso de 100
→ transferencia de 20
→ salida de 10
→ saldo final de 90

Cada movimiento conserva usuario, fecha, producto, almacén y documento.

---

## Fase 4 — Solicitudes comerciales

**Estado:** implementada como Ejecución 06. La aprobación no reserva stock.

### Funcionalidades

- Crear solicitud
- Seleccionar cliente
- Copiar dirección al pedido
- Agregar productos
- Enviar
- Observar
- Corregir
- Aprobar
- Rechazar
- Historial de estados

### Módulos

- orders

### Criterio de finalización

Un asesor crea una solicitud y un operador comercial puede aprobarla,
observarla o rechazarla, con snapshots, historial y auditoría inmutables.

---

## Fase 5 — Reservas

**Estado implementado:** CORE7 completa la fase con reservas completas y
parciales, top-up, FEFO, series, varios almacenes, liberación, cancelación,
expiración, auditoría e integridad concurrente.

### Funcionalidades

- Validación de disponibilidad
- Reserva transaccional
- Liberación de reservas
- Reserva por lote
- Selección FEFO
- Protección contra concurrencia
- Prevención de stock negativo
- Libro inmutable de reservas
- Expiración explícita y cancelación atómica

### Módulos

- reservations

### Criterio de finalización

Dos solicitudes simultáneas no pueden reservar las mismas últimas unidades.

---

## Fase 6 — Picking y despacho

**Estado implementado:** CORE8 completa esta fase con control por almacén,
fulfillment, olas, picking, verificación, packing, despacho reservado, entrega,
evidencia e integridad concurrente.

### Funcionalidades

- Bandeja de almacén
- Lista de picking
- Selección de lote o serie
- Verificación
- Embalaje
- Bultos
- Transportista
- Vehículo
- Documentos
- Despacho
- Evidencia de entrega

### Módulos

- fulfillment
- shipping

### Criterio de finalización

El despacho confirmado disminuye stock físico y reservado por la misma cantidad,
registra ambos ledgers y el consumo, y genera trazabilidad completa sin alterar
artificialmente la disponibilidad.

---

## Fase 7 — Calidad y vencimientos

**Estado parcial:** CORE5 implementa estados de calidad, inspecciones,
vencimientos, FEFO y trazabilidad. Devoluciones y alertas automáticas permanecen
pendientes y no se anticipan con modelos vacíos.

### Funcionalidades

- Cuarentena
- Liberación
- Observados
- Bloqueos
- Vencidos
- Devoluciones
- Alertas de vencimiento
- Trazabilidad por lote

### Módulos

- quality

### Criterio de finalización

Un lote bloqueado o vencido no puede reservarse ni despacharse.

---

## Fase 8 — Reportes

### Funcionalidades

- Stock físico
- Stock disponible
- Stock reservado
- Stock bloqueado
- Kardex
- Vencimientos
- Pedidos pendientes
- Picking
- Despachos
- Tiempos por etapa

### Módulos

- reports

### Criterio de finalización

Los responsables pueden consultar el estado operativo sin acceder directamente
a la base de datos.

---

## Fase 9 — PWA y piloto

### Funcionalidades

- Diseño responsive
- Manifest
- Instalación en escritorio
- Instalación móvil
- Caché de recursos estáticos
- Notificaciones
- Pruebas de usuarios
- Capacitación
- Piloto controlado

### Restricción

Los movimientos de inventario requieren conexión en la primera versión.

### Criterio de finalización

El sistema puede utilizarse desde navegador y como aplicación instalada,
sin duplicar la lógica del backend.
