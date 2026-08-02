# Registro de deuda técnica — CORE ERP

Este registro asigna cada deuda a una ejecución concreta y exige evidencia de
código, migraciones y pruebas antes de declararla cerrada.

## DEBT-WH-001 — Restricciones operativas por almacén

- **Origen:** ADR-009 y aplazamiento explícito de CORE4–CORE7.
- **Descripción:** los permisos funcionales de Django no delimitaban los almacenes que cada usuario podía consultar u operar.
- **Impacto:** riesgo de acceso horizontal indebido y de operaciones físicas fuera del almacén asignado.
- **Estado:** EN CURSO.
- **Ejecución asignada:** CORE8.
- **Criterio de cierre:** `WarehouseUserAccess` migrado, políticas VIEW/OPERATE/MANAGE aplicadas en servicios y querysets, revocación histórica y pruebas de autorización y concurrencia aprobadas.

## DEBT-AVAIL-001 — Política comercial de disponibilidad duplicada

- **Origen:** implementaciones independientes en solicitudes, reservas y consultas FEFO.
- **Descripción:** disponibilidad comercial y elegibilidad para reservar podían aplicar filtros diferentes.
- **Impacto:** una solicitud podía mostrar stock que el servicio de reserva no debía asignar.
- **Estado:** EN CURSO.
- **Ejecución asignada:** CORE8.
- **Criterio de cierre:** todos los consumidores usan `commercially_allocatable_balances`, con pruebas de calidad, almacén, ubicación, trazabilidad, lectura pura y bloqueo transaccional.

## DEBT-RES-001 — Consumo de reservas no representado

- **Origen:** CORE7 sólo distinguía asignaciones activas o liberadas.
- **Descripción:** no existían consumo parcial, consumo total ni vínculo inmutable con el despacho.
- **Impacto:** impedía reducir físico y reservado de forma coordinada y auditable.
- **Estado:** EN CURSO.
- **Ejecución asignada:** CORE8.
- **Criterio de cierre:** estados de consumo, `ReservationConsumption`, ledger `CONSUMED`, liberación sólo del remanente y pruebas parciales, totales, rollback e idempotencia aprobadas.

## DEBT-CI-001 — Acciones de CI basadas en Node.js 20

- **Origen:** workflow de CORE7 con `actions/checkout@v4` y `actions/setup-python@v5`.
- **Descripción:** las acciones del workflow no utilizaban sus versiones basadas en Node.js 24.
- **Impacto:** advertencias y futura incompatibilidad de CI.
- **Estado:** EN CURSO.
- **Ejecución asignada:** CORE8.
- **Criterio de cierre:** CI usa `actions/checkout@v5` y `actions/setup-python@v6` o posteriores, conserva Python 3.12 y todas las verificaciones previas, e incorpora integridad y concurrencia CORE8.

## DEBT-DOC-001 — Documentación histórica contradictoria

- **Origen:** secciones escritas al finalizar ejecuciones anteriores.
- **Descripción:** algunos textos históricos se leían como afirmaciones del estado presente.
- **Impacto:** decisiones operativas y técnicas basadas en un alcance desactualizado.
- **Estado:** EN CURSO.
- **Ejecución asignada:** CORE8.
- **Criterio de cierre:** README, brief, roadmap, flujos y decisiones distinguen historia, estado CORE8 y trabajo futuro sin borrar evidencia válida.

## DEBT-SEC-001 — Rate limiting de autenticación

- **Origen:** revisión de seguridad del acceso web.
- **Descripción:** no existe limitación de intentos de autenticación por identidad u origen.
- **Impacto:** mayor exposición a intentos automatizados de credenciales.
- **Estado:** PENDIENTE; no se implementa parcialmente en CORE8.
- **Ejecución asignada:** CORE9.
- **Criterio de cierre:** política, almacenamiento, observabilidad y pruebas de límites aprobadas sin bloquear tráfico legítimo.

## DEBT-QUALITY-001 — Alertas automáticas de vencimiento

- **Origen:** CORE5 incorporó detección y aplicación explícita, pero no programación automática.
- **Descripción:** el seguimiento depende de ejecutar comandos de lectura o aplicación.
- **Impacto:** una alerta operativa puede demorarse si no se ejecuta el procedimiento previsto.
- **Estado:** PENDIENTE.
- **Ejecución asignada:** CORE9.
- **Criterio de cierre:** mecanismo programado, idempotente, observable y probado, sin cambiar la regla de que un lote vencido deja de ser asignable inmediatamente.

## DEBT-RETURN-001 — Flujo completo de devoluciones comerciales

- **Origen:** alcance diferido del brief funcional.
- **Descripción:** existe la regla de ingreso a devoluciones o cuarentena, pero no el workflow comercial completo.
- **Impacto:** las devoluciones requieren un procedimiento controlado externo al MVP.
- **Estado:** PENDIENTE.
- **Ejecución asignada:** posterior al MVP.
- **Criterio de cierre:** recepción, evaluación, trazabilidad, resolución y permisos definidos y probados sobre el motor de movimientos existente.

## Requisitos de producción relacionados

El almacenamiento de evidencia de entrega en CORE8 aplica tamaño, extensión,
MIME, nombre y firma binaria básica. El análisis antivirus externo y el
almacenamiento cloud permanecen fuera de CORE8 y deberán evaluarse antes de una
puesta en producción con archivos reales.
