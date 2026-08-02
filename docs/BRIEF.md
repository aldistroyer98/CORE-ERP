# Brief funcional — CORE ERP

## 1. Visión

Construir una plataforma web moderna para centralizar la gestión de productos,
inventario, almacenes, solicitudes comerciales, reservas, preparación y despacho
de una empresa distribuidora de equipos médicos, reactivos, repuestos y consumibles.

La plataforma reemplazará progresivamente procesos fragmentados entre formularios,
sistemas de escritorio, flujos de aprobación y registros manuales.

## 2. Problema principal

Actualmente una solicitud puede recorrer diferentes herramientas y áreas:

1. El asesor comercial registra una solicitud.
2. Un operador comercial revisa y transcribe información.
3. Otra área valida disponibilidad y documentos.
4. Almacén recibe la orden para ubicar, preparar y despachar.
5. Los estados y evidencias quedan distribuidos en diferentes sistemas.

Esto provoca:

- Duplicación de información
- Errores de transcripción
- Estados inconsistentes
- Escasa trazabilidad
- Dificultad para encontrar responsables
- Dependencia de procesos manuales
- Demora para conocer la situación real de un pedido

## 3. Objetivo del MVP

Permitir que un pedido recorra un único flujo:

Solicitud comercial
→ validación
→ reserva
→ liberación a almacén
→ picking
→ embalaje
→ despacho
→ cierre

Todos los usuarios consultarán el mismo pedido, sus productos, documentos,
responsables, fechas y estados.

## 4. Usuarios iniciales

### Administrador

- Gestiona usuarios
- Gestiona roles y permisos
- Configura almacenes
- Consulta auditoría

### Asesor comercial

- Consulta disponibilidad
- Crea solicitudes
- Selecciona cliente y dirección
- Consulta el estado de sus solicitudes
- Corrige solicitudes observadas
- No modifica inventario

### Operador comercial

- Recibe solicitudes
- Valida datos
- Observa o aprueba solicitudes
- Coordina documentación
- No realiza movimientos físicos

### Operador de almacén

- Consulta pedidos liberados
- Realiza reservas
- Ejecuta picking
- Selecciona lotes o series
- Registra embalaje
- Confirma despacho

### Jefe de almacén

- Aprueba ajustes
- Libera reservas
- Autoriza excepciones
- Consulta todos los almacenes
- Supervisa inventarios físicos

### Calidad

- Libera lotes
- Coloca productos en cuarentena
- Bloquea productos observados
- Gestiona vencimientos y no conformidades

### Auditor

- Consulta documentos y movimientos
- Consulta historial
- No modifica información

## 5. Alcance funcional inicial

### Seguridad

- Inicio y cierre de sesión
- Usuarios
- Roles
- Permisos por acción
- Restricciones por almacén
- Historial de accesos

### Productos

- Código interno
- Código de fabricante
- Nombre
- Descripción
- Categoría
- Marca
- Unidad de medida
- Control por lote
- Control por vencimiento
- Control por número de serie
- Temperatura de almacenamiento
- Estado activo o inactivo

### Clientes

- Razón social
- Identificación tributaria
- Contactos
- Teléfonos
- Correos
- Varias direcciones de entrega
- Sedes
- Referencias de ubicación

### Almacenes

- Almacén principal
- Almacén de reactivos
- Almacén de equipos
- Almacén de repuestos
- Cadena de frío
- Cuarentena
- Observados
- No conformes
- Vencidos
- Devoluciones
- En tránsito

### Inventario

- Ingresos
- Transferencias
- Salidas
- Ajustes autorizados
- Lotes
- Vencimientos
- Series
- Reservas
- Bloqueos
- Kardex
- Trazabilidad

### Solicitudes

- Creación
- Validación
- Observación
- Corrección
- Aprobación
- Reserva
- Cancelación
- Asignación de responsables

### Preparación y despacho

- Lista de picking
- Selección de lotes FEFO
- Verificación de productos
- Embalaje
- Número de bultos
- Transportista
- Vehículo
- Guía o documento adjunto
- Confirmación de despacho
- Evidencia de entrega

## 6. Fuera del MVP

- Contabilidad
- Finanzas
- Cuentas por cobrar
- Cuentas por pagar
- Facturación electrónica
- Integración directa con SUNAT
- Nómina
- Recursos humanos
- Fabricación
- Comisiones
- Servicio técnico completo

## 7. Reglas fundamentales de inventario

Stock disponible = stock físico - stock reservado - stock bloqueado

Una solicitud en borrador no modifica inventario.

Una solicitud aprobada no disminuye stock físico.

Una reserva disminuye el stock disponible, pero no el stock físico.

El picking no disminuye el stock físico.

El despacho confirmado disminuye el stock físico y libera la reserva.

Una cancelación anterior al despacho libera la reserva.

Una devolución ingresa inicialmente a devoluciones o cuarentena.

Los movimientos confirmados no deben editarse ni eliminarse.

Toda corrección debe realizarse mediante un movimiento inverso.

Los artículos serializados no pueden tener una misma serie en dos ubicaciones.

Los lotes vencidos, bloqueados u observados no pueden reservarse.

## 8. Estados operativos separados

`CommercialRequest` conserva exclusivamente `DRAFT`, `SUBMITTED`,
`UNDER_REVIEW`, `OBSERVED`, `APPROVED`, `REJECTED` y `CANCELLED`.

`StockReservation` conserva `PARTIALLY_RESERVED`, `RESERVED`,
`PARTIALLY_CONSUMED`, `CONSUMED`, `RELEASED`, `CANCELLED` y `EXPIRED`. Una
solicitud aprobada puede no tener reserva, tener una activa o conservar solo
reservas históricas terminales. Los estados de picking y despacho pertenecen a
`FulfillmentOrder`, `PickingList`, `Package` y `Shipment`; no se agregan a la
solicitud comercial.

## 9. Indicadores iniciales

- Stock disponible por almacén
- Stock reservado
- Stock bloqueado
- Productos próximos a vencer
- Solicitudes pendientes
- Solicitudes observadas
- Pedidos en picking
- Pedidos listos para despacho
- Despachos realizados
- Tiempo promedio por etapa

## 10. Estado implementado hasta CORE8

Ya están disponibles los datos maestros, el motor de movimientos, lotes, series,
estados de calidad, inspecciones, vencimientos, trazabilidad y sugerencia FEFO.
Solo `RELEASED` es asignable; la ubicación física y la calidad son dimensiones
independientes. Las cantidades no se editan en Producto, Batch ni SerialNumber.

CORE6 implementa solicitudes comerciales con snapshots, asignación, revisión,
observación, corrección, aprobación, rechazo, cancelación y auditoría. Una
aprobación no reserva stock y la disponibilidad FEFO es solo informativa. Las
CORE7 implementó reservas completas y parciales, top-up, FEFO, asignación serial,
varios almacenes, liberación, cancelación y expiración con un libro lógico
inmutable. Reservar no crea movimientos físicos y los movimientos ordinarios no
consumen stock reservado.

CORE8 añade acceso operativo por almacén, disponibilidad compartida, liberación
a fulfillment, olas de picking, verificación, packing, varios Shipments,
despachos parciales, consumo inmutable de reservas, entrega, evidencia y cierre.
El despacho reduce físico y reservado por la misma cantidad y conserva estable
la disponibilidad. Compras, costos, valoración, facturación, contabilidad,
finanzas y SUNAT permanecen fuera de alcance.
