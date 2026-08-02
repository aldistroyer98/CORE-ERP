# CORE ERP

Sistema web especializado en inventario, almacenes, solicitudes comerciales,
reservas, preparación y despacho para una empresa distribuidora de equipos
médicos, reactivos, repuestos y consumibles.

CORE ERP dispone de una base técnica con Django 5.2 y PostgreSQL 16,
autenticación, roles, datos maestros y un motor transaccional de inventario con
movimientos, lotes, series, calidad, vencimientos, saldos, FEFO, kardex,
solicitudes comerciales, reservas transaccionales, acceso por almacén,
fulfillment, picking, embalaje, despacho reservado, entrega y cierre. Los
procesos financieros permanecen fuera del alcance.

## Alcance funcional

- Usuarios, roles y permisos
- Productos, categorías, marcas y unidades de medida
- Clientes, contactos y direcciones de entrega
- Almacenes y ubicaciones
- Lotes, fechas de vencimiento y números de serie
- Ingresos, transferencias, salidas y ajustes
- Stock físico, reservado, bloqueado y disponible
- Solicitudes comerciales y reservas
- Picking, embalaje y despacho
- Auditoría de operaciones

La definición funcional se conserva en [docs/BRIEF.md](docs/BRIEF.md), los
flujos en [docs/FLOWS.md](docs/FLOWS.md), las decisiones técnicas en
[docs/DECISIONS.md](docs/DECISIONS.md) y la secuencia en
[docs/ROADMAP.md](docs/ROADMAP.md).

## Tecnología

- Python 3.12
- Django 5.2
- PostgreSQL 16 y psycopg 3
- Django Templates y Bootstrap 5
- Docker Compose
- pytest, coverage y Ruff

La arquitectura es un monolito modular. PostgreSQL es la única base de datos
configurada; no existe fallback a SQLite.

## Requisitos previos

Ruta recomendada para principiantes:

- Git
- Docker Desktop con Docker Compose
- En Windows, WSL2 habilitado para Docker Desktop
- PowerShell 5.1 o posterior, o una terminal Bash

Python local no es obligatorio porque los comandos se ejecutan dentro del
contenedor con Python 3.12.

## Primer inicio con Docker

### PowerShell

```powershell
.\scripts\bootstrap.ps1
```

### Bash

```bash
bash scripts/bootstrap.sh
```

Los scripts:

1. copian `.env.example` a `.env` solo cuando `.env` no existe;
2. construyen las imágenes;
3. inician PostgreSQL y Django;
4. aplican las migraciones;
5. sincronizan los roles canónicos;
6. crean los datos de referencia idempotentes;
7. muestran las URL disponibles.

Antes de usar otro entorno, sustituye todos los valores ficticios de `.env`.
El archivo `.env` es local y está excluido por Git.

## Operación manual

### Preparar el entorno

PowerShell:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose build
docker compose up -d
docker compose exec web python manage.py migrate
```

Bash:

```bash
test -f .env || cp .env.example .env
docker compose build
docker compose up -d
docker compose exec web python manage.py migrate
```

No vuelvas a copiar el ejemplo si ya personalizaste `.env`.

### Crear un superusuario

```powershell
docker compose exec web python manage.py createsuperuser
```

El mismo comando funciona en Bash.

### Detener y reiniciar

```powershell
docker compose stop
docker compose start
```

Para retirar los contenedores conservando el volumen de PostgreSQL:

```powershell
docker compose down
```

> **Advertencia:** no ejecutes `docker compose down -v` salvo que quieras
> eliminar permanentemente el volumen y todos los datos locales de PostgreSQL.

## URLs

- Aplicación: <http://localhost:8000>
- Health check: <http://localhost:8000/health/>
- Administración: <http://localhost:8000/admin/>

El health check devuelve `200` cuando Django puede conectarse a PostgreSQL y
`503` cuando la base no está disponible. Nunca incluye credenciales ni trazas.

## Pruebas, linting y formato

Ejecutar toda la verificación:

PowerShell:

```powershell
.\scripts\test.ps1
```

Bash:

```bash
bash scripts/test.sh
```

Comandos individuales:

```powershell
docker compose exec web python manage.py check
docker compose exec web python manage.py makemigrations --check --dry-run
docker compose exec web ruff check .
docker compose exec web ruff format --check .
docker compose exec -e DJANGO_SETTINGS_MODULE=config.settings.test web pytest
```

pytest genera cobertura de `apps` y `config` y exige inicialmente 75 %. Este
umbral debe aumentar gradualmente cuando se incorporen módulos empresariales y
pruebas relevantes, no mediante pruebas artificiales.

Para aplicar formato deliberadamente:

```powershell
docker compose exec web ruff format .
docker compose exec web ruff check --fix .
```

Revisa siempre el diff después de una corrección automática.

## Logs y diagnóstico

Ver todos los servicios:

```powershell
docker compose logs -f
```

Ver solo Django o PostgreSQL:

```powershell
docker compose logs -f web
docker compose logs -f db
```

Comprobar estado:

```powershell
docker compose ps
docker compose exec db pg_isready -U core_erp -d core_erp
```

Los logs se conservan en la salida de Docker; no se versionan archivos de log.

## Variables de entorno

| Variable | Propósito |
|---|---|
| `DJANGO_SETTINGS_MODULE` | Selecciona `development`, `test` o `production`. |
| `DJANGO_SECRET_KEY` | Clave secreta; debe ser larga, única y privada en producción. |
| `DJANGO_DEBUG` | Activa depuración solo en desarrollo. |
| `DJANGO_ALLOWED_HOSTS` | Hosts separados por comas. |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Orígenes confiables separados por comas. |
| `DATABASE_NAME` | Nombre de la base PostgreSQL. |
| `DATABASE_USER` | Usuario PostgreSQL. |
| `DATABASE_PASSWORD` | Contraseña PostgreSQL. |
| `DATABASE_HOST` | Host PostgreSQL; en Compose es `db`. |
| `DATABASE_PORT` | Puerto PostgreSQL, normalmente `5432`. |

Producción rechaza el inicio cuando `DEBUG` está activo, la clave es insegura
o faltan hosts y orígenes confiables. No reutilices los valores del ejemplo.

## Estructura del proyecto

```text
apps/
  common/              Página inicial y health check
  users/               Modelo de usuario personalizado
  audit/               Auditoría de seguridad y datos maestros
  catalog/             Categorías, marcas, unidades y productos
  customers/           Clientes, contactos y direcciones
  warehouses/          Almacenes y ubicaciones
  inventory/           Movimientos, saldos y kardex
  traceability/        Lotes, series, inspecciones, vencimientos y FEFO
  orders/              Solicitudes comerciales y workflow de aprobación
  reservations/        Reservas, asignaciones exactas, consumo y libro lógico
  fulfillment/         Liberación, olas, picking, verificación y packing
  shipping/            Shipments, despacho reservado, entrega y evidencia
config/
  settings/            Configuración base y por ambiente
requirements/          Dependencias de ejecución y desarrollo
scripts/               Inicio y validación para PowerShell y Bash
static/css/             Estilos propios
templates/              Plantillas Django
tests/                  Pruebas automatizadas
.github/workflows/      Integración continua
compose.yaml            Servicios web y PostgreSQL
Dockerfile              Imagen Python 3.12 sin privilegios
```

## Errores frecuentes

### El servicio web no inicia

```powershell
docker compose ps
docker compose logs web
docker compose logs db
```

Confirma que PostgreSQL esté saludable y que las variables de `.env` coincidan
entre ambos servicios.

### El puerto 8000 está ocupado

Detén el proceso que usa el puerto o cambia temporalmente el puerto publicado
en `compose.yaml`. No cambies el puerto interno `8000` sin actualizar los health
checks.

### Hay migraciones pendientes

```powershell
docker compose exec web python manage.py makemigrations --check --dry-run
docker compose exec web python manage.py migrate
```

No generes migraciones vacías para silenciar la verificación.

### Se cambiaron dependencias

```powershell
docker compose build web
docker compose up -d web
```

## Flujo Git recomendado

1. Parte de una rama limpia y actualizada.
2. Crea una rama descriptiva por ejecución o cambio.
3. Implementa y ejecuta las validaciones completas.
4. Revisa `git status`, `git diff --check` y el diff completo.
5. Solicita revisión antes de integrar.

Codex no debe hacer `push` ni `merge` automáticamente. Esta ejecución deja los
cambios sin commit para revisión humana.

## Funcionalidades fuera de esta versión

- Contabilidad, finanzas y facturación electrónica
- Integración con SUNAT
- Recursos humanos y aplicaciones móviles nativas

## Usuarios, roles y auditoría de seguridad

La Ejecución 02 incorpora autenticación interna con nombre de usuario, perfil,
cambio de contraseña, gestión empresarial de usuarios, siete roles canónicos y
auditoría básica de seguridad. La portada exige sesión; `/health/` continúa
siendo público para los health checks.

Después de cada migración, sincroniza el catálogo de roles:

```powershell
docker compose exec web python manage.py sync_roles
```

El comando es idempotente: crea roles faltantes, sincroniza únicamente los
permisos administrados por CORE ERP y conserva grupos y permisos externos. Los
roles son:

- Administrador del sistema
- Asesor comercial
- Operador comercial
- Operador de almacén
- Jefe de almacén
- Calidad
- Auditor

`Administrador del sistema` recibe `manage_users`, `assign_roles` y la gestión
completa de datos maestros. `Auditor` recibe consulta de auditoría de seguridad,
auditoría de datos maestros y de todos los maestros, sin permisos de mutación.
Los permisos de inventario y solicitudes se sincronizan con esos módulos.

### Preparar el primer administrador empresarial

Primero crea un superusuario técnico y ejecuta `sync_roles`:

```powershell
docker compose exec web python manage.py createsuperuser
docker compose exec web python manage.py sync_roles
```

Ingresa en `/admin/` con ese superusuario, crea o selecciona un usuario interno
y asígnale el grupo `Administrador del sistema`. El superusuario es una cuenta
técnica con todos los privilegios; `is_staff` solo habilita Django Admin; un
usuario común recibe capacidades mediante grupos, y cada grupo reúne permisos.
La interfaz empresarial nunca concede `is_staff`, `is_superuser` ni permisos
individuales.

### Rutas disponibles

- Login: `/accounts/login/`
- Logout por POST: `/accounts/logout/`
- Cambio de contraseña: `/accounts/password/change/`
- Perfil: `/profile/`
- Gestión de usuarios: `/users/`
- Auditoría de seguridad: `/security/audit/`

Los usuarios creados desde `/users/new/` reciben una contraseña temporal segura
y deben cambiarla antes de acceder al resto de la aplicación. El cambio conserva
la sesión. No existe registro público, recuperación de contraseña, OAuth, 2FA ni
autenticación por API en esta fase.

Los eventos de login, logout, cambio de contraseña y administración de usuarios
se registran sin contraseñas, hashes, cookies, tokens ni secretos. La auditoría
es de solo lectura. El rate limiting de intentos de login queda pendiente y debe
resolverse antes de exponer el sistema directamente a Internet.

En el alcance histórico de CORE2 todavía no existían restricciones por almacén,
inventario, solicitudes ni reservas. El estado actual incorpora esos controles
hasta CORE8; las operaciones financieras continúan excluidas.

Si un usuario con contraseña temporal queda en un bucle, verifica que
`MustChangePasswordMiddleware` esté activo y accede directamente a
`/accounts/password/change/`. Si faltan roles o permisos, aplica migraciones y
ejecuta nuevamente `sync_roles`.

## Datos maestros — Ejecución 03

La Ejecución 03 incorpora tres módulos independientes:

- `catalog`: categorías jerárquicas, marcas, unidades de medida y productos;
- `customers`: clientes, contactos y múltiples direcciones;
- `warehouses`: almacenes y ubicaciones físicas internas.

Todos los registros se conservan y se activan o desactivan; la interfaz
operativa no ofrece borrado. Los códigos son únicos sin distinguir mayúsculas y
se normalizan en mayúsculas. Los cambios principales quedan registrados en una
auditoría inmutable y sanitizada.

### Datos de referencia

Después de las migraciones y de `sync_roles`, ejecuta:

```powershell
docker compose exec web python manage.py seed_reference_data
```

El comando es idempotente y crea solamente seis unidades y siete categorías
genéricas. No crea clientes, personas, productos ficticios, marcas comerciales
ni almacenes específicos. Conserva las modificaciones válidas existentes.

### Operación

- Productos y catálogos: `/catalog/products/`, `/catalog/categories/`,
  `/catalog/brands/` y `/catalog/units/`.
- Clientes: `/customers/`; desde el detalle se agregan contactos y direcciones.
- Almacenes: `/warehouses/`; desde el detalle se agregan ubicaciones internas.
- Auditoría: `/audit/master-data/`.

Para registrar un producto primero debe existir una categoría activa y una
unidad de inventario activa. El producto puede controlar trazabilidad futura
por lote o serie, pero esta ejecución no crea lotes, series ni existencias.

Para registrar un cliente se requiere un documento válido. Cada cliente puede
tener varios contactos y direcciones, pero solo un contacto principal activo y
una dirección principal de entrega activa. La dirección seleccionada se copia
históricamente a la solicitud cuando se envía o reenvía.

Un almacén representa un espacio operativo y una ubicación identifica una
posición física dentro de él. Las clasificaciones `QUARANTINE`, `OBSERVED` y
`EXPIRED` no sustituyen el estado de calidad de un lote. La ubicación física y
el estado de calidad son conceptos independientes; los estados de lote se
implementarán en la Ejecución 05.

Los permisos se sincronizan por rol con `sync_roles`. Administradores gestionan
todos los datos maestros; asesores y operadores de almacén consultan según su
función; operadores comerciales administran clientes; jefes de almacén
administran catálogo y almacenes; Calidad consulta; Auditor solo consulta y
accede a la auditoría.

El stock físico y disponible se deriva ahora de movimientos publicados. Todavía
no existen lotes, series, reservas, costos, precios, pedidos ni restricciones de
acceso por almacén.

## Motor básico de inventario — Ejecución 04

La Ejecución 04 incorpora `apps.inventory`. Todo cambio físico se origina en un
`StockMovement` publicado. Los borradores son editables y no alteran existencias;
los movimientos publicados, sus líneas y el kardex son inmutables.

### Tipos y estados

Los tipos soportados son ingreso (`RECEIPT`), transferencia (`TRANSFER`), salida
(`ISSUE`), ajuste positivo y negativo (`ADJUSTMENT_IN`, `ADJUSTMENT_OUT`) y la
reversión automática (`REVERSAL`). Un movimiento pasa de `DRAFT` a `POSTED`. El
original pasa a `REVERSED` cuando una reversión se publica correctamente.

Una publicación repetida es idempotente: no vuelve a afectar saldos ni duplica
entradas. Las correcciones se realizan revirtiendo el movimiento o publicando uno
nuevo; nunca editando el historial.

### Existencias y kardex

La fórmula vigente es:

```text
disponible = físico - reservado - bloqueado
```

`StockBalance` es la proyección actual y rápida por producto, almacén y ubicación.
`StockLedgerEntry` es el libro histórico y la fuente verificable de verdad. En
CORE4, reservado permanecía en cero y todos los campos eran internos no
editables. CORE5 incorporó bloqueos derivados de calidad y CORE7 habilitó las
reservas lógicas sin mezclar sus eventos con este kardex físico.

### Operación

1. Abre `/inventory/movements/new/` y selecciona el tipo.
2. Registra una o más líneas con cantidad positiva.
3. En ingresos indica destino; en salidas, origen; en transferencias, ambos.
4. Guarda el borrador y revisa su detalle.
5. Publica mediante el botón POST. Toda la operación se confirma o revierte como
   una sola transacción.

Los ajustes requieren motivo y permiso de Jefe de almacén o Administrador. Para
corregir un publicado, registra el motivo en su detalle y crea una reversión. La
reversión puede rechazarse si sus deltas dejarían stock negativo.

Los productos activos `NONE`, `BATCH` y `SERIAL` pueden publicarse cuando sus
líneas cumplen las reglas de trazabilidad de CORE5. La configuración nunca cambia
automáticamente según el tipo de producto.

### Permisos

- Administrador: todas las acciones.
- Operador de almacén: consulta, borradores, ingresos, transferencias, salidas y
  kardex; sin ajustes ni reversiones.
- Jefe de almacén: todas las operaciones y auditoría.
- Asesor y Operador comercial: consulta de stock disponible.
- Calidad: consulta de stock y kardex.
- Auditor: consulta de stock, kardex y auditoría, sin mutación.

Esta descripción conserva el alcance histórico de CORE4. Desde CORE8, la
consulta y la operación física se limitan mediante `WarehouseUserAccess`.

### Rutas y verificación

- Resumen: `/inventory/`
- Existencias: `/inventory/stock/`
- Movimientos: `/inventory/movements/`
- Kardex: `/inventory/ledger/`
- Auditoría: `/audit/inventory/`

Verifica la coherencia sin modificar datos:

```powershell
docker compose exec web python manage.py verify_inventory_integrity
docker compose exec web python manage.py verify_inventory_integrity --product CODIGO
```

La publicación utiliza `transaction.atomic`, locks de producto y balance en orden
determinista y `select_for_update`. Dos operaciones concurrentes no pueden
consumir las mismas últimas unidades ni crear balances duplicados.

Si una publicación informa stock insuficiente, consulta existencias y kardex; no
modifiques `StockBalance`. Si el comando de integridad detecta diferencias,
detén la operación y revisa movimientos y ledger. Esta fase no incluye costos,
valoración, compras, facturación ni contabilidad.

## Trazabilidad y calidad — Ejecución 05

CORE5 incorpora `apps.traceability` y amplía el motor de inventario existente;
no crea un segundo motor. Un `Product` define qué se controla, un `Batch` o
`SerialNumber` identifica la unidad trazable, `Warehouse` y `WarehouseLocation`
indican su posición física, y `QualityStatus` expresa su condición. La ubicación
física nunca sustituye a calidad y un lote puede repartirse entre varios estados.

Los estados son `PENDING_INSPECTION`, `QUARANTINE`, `RELEASED`, `OBSERVED`,
`BLOCKED`, `REJECTED` y `EXPIRED`. Solo `RELEASED` puede tener cantidad
asignable. `available_quantity` conserva la fórmula físico menos reservado menos
bloqueado; `allocatable_quantity` además exige producto e identidad activos y,
para lotes, que no estén vencidos. En el alcance histórico de CORE5 las reservas
todavía no existían y `reserved_quantity` permanecía en cero; CORE7 hace operativo
ese campo conservando las mismas reglas de calidad.

### Operación por lote o serie

1. Configura el producto con trazabilidad `BATCH` o `SERIAL` y, si corresponde,
   control de vencimiento e inspección obligatoria.
2. Crea el lote en `/traceability/batches/new/` o la serie en
   `/traceability/serials/new/`. Las identidades no contienen cantidades ni una
   ubicación editable.
3. Registra un ingreso. Si el producto requiere inspección, recibe en
   `PENDING_INSPECTION` o `QUARANTINE`; de otro modo puede ingresar `RELEASED`.
4. Crea una inspección en `/quality/inspections/new/`. Las decisiones permiten
   liberar, poner en cuarentena, observar, bloquear, rechazar o marcar vencido.
5. Publica la inspección. El servicio genera un movimiento `QUALITY_CHANGE` que
   traslada total o parcialmente la cantidad entre estados sin cambiar el total
   físico. Para corregirlo usa la reversión de la inspección; la reversión genérica
   de inventario no acepta cambios de calidad.
6. Consulta el lote o la serie para ver saldos, ubicación derivada, movimientos,
   inspecciones e historial. Los publicados y el kardex permanecen inmutables.

Una serie solo puede sumar una unidad física y no puede estar simultáneamente en
dos saldos positivos. Un lote puede ocupar varias ubicaciones y estados. Las
salidas exigen `RELEASED`; un lote vencido tampoco puede salir ni transferirse
como liberado.

### FEFO y vencimientos

`/traceability/fefo/` simula First Expired, First Out. Ordena stock asignable por
vencimiento, fabricación, recepción, código y PK, distribuye la sugerencia entre
lotes e informa faltantes. Es una consulta: no reserva, no publica movimientos y
no modifica stock.

El escaneo de vencimientos es de solo lectura por defecto:

```powershell
docker compose exec web python manage.py process_expired_batches
docker compose exec web python manage.py process_expired_batches --product CODIGO
```

Para aplicar el cambio a `EXPIRED`, se requiere un usuario activo con permiso:

```powershell
docker compose exec web python manage.py process_expired_batches --apply --actor USUARIO
```

La aplicación crea inspecciones `MARK_EXPIRED`, utiliza el mismo motor y es
idempotente. Puede programarse en infraestructura posteriormente; CORE5 no añade
Celery ni tareas externas.

La integridad puede limitarse por identidad:

```powershell
docker compose exec web python manage.py verify_inventory_integrity --product CODIGO --batch LOTE
docker compose exec web python manage.py verify_inventory_integrity --product CODIGO --serial SERIE
```

### Permisos y rutas

- Administrador: todas las capacidades.
- Operador de almacén: gestiona lotes y series, consulta FEFO y crea borradores
  de inspección; no publica, revierte ni procesa vencimientos.
- Jefe de almacén y Calidad: gestionan identidades, publican y revierten
  decisiones, procesan vencimientos y consultan auditoría.
- Asesor y Operador comercial: consulta de stock y lotes liberados; el Asesor
  también consulta FEFO.
- Auditor: consulta lotes, series, inspecciones, stock, kardex y auditoría, sin
  mutación.

Rutas principales: `/traceability/`, `/traceability/batches/`,
`/traceability/serials/`, `/traceability/fefo/`, `/quality/inspections/` y
`/audit/traceability/`.

CORE5 no incluye solicitudes —incorporadas por CORE6— ni reservas comerciales
—previstas para CORE7—. Tampoco incluye compras, costos, valoración, precios,
impuestos, facturación, contabilidad, finanzas ni SUNAT.

## Solicitudes comerciales — Ejecución 06

CORE6 incorpora `apps.orders`. Una `CommercialRequest` expresa una necesidad
comercial revisable; no es una venta, una reserva, un movimiento de inventario ni
un despacho. No contiene precios, costos, descuentos, impuestos, monedas o datos
de facturación.

### Flujo y snapshots

Los estados son `DRAFT`, `SUBMITTED`, `UNDER_REVIEW`, `OBSERVED`, `APPROVED`,
`REJECTED` y `CANCELLED`. Las transiciones permitidas son:

```text
DRAFT -> SUBMITTED -> UNDER_REVIEW -> APPROVED
                              |-----> REJECTED
                              |-----> OBSERVED -> SUBMITTED
DRAFT | SUBMITTED | UNDER_REVIEW | OBSERVED | APPROVED -> CANCELLED
```

Al enviar se copian a campos históricos los datos identificadores del cliente,
la dirección, el contacto, el producto y la unidad. Una observación vuelve a
habilitar la corrección; el reenvío refresca los snapshots. Los cambios
posteriores en datos maestros no reescriben la solicitud revisada.

Cada operación usa una transacción, bloqueo `select_for_update` y un número de
versión esperado. El historial conserva cambios de estado; la auditoría separada
conserva acciones, rechazos por concurrencia y consultas de disponibilidad. Los
dos registros son inmutables.

### Roles y operación

- Asesor comercial: crea, consulta y edita sus borradores u observadas, envía,
  reenvía y cancela cuando corresponde.
- Operador comercial: consulta todas, asigna responsables, revisa, observa,
  aprueba, rechaza y cancela dentro del workflow.
- Operador y Jefe de almacén: consultan solicitudes aprobadas; el Jefe también
  consulta disponibilidad informativa.
- Auditor: consulta solicitudes, historial y auditoría sin modificar.
- Administrador: opera todas las acciones autorizadas por el workflow.
- Calidad: no recibe permisos comerciales en esta fase.

Rutas principales:

- Solicitudes visibles: `/orders/`
- Solicitudes propias: `/orders/mine/`
- Bandeja comercial: `/orders/review/`
- Nueva solicitud: `/orders/new/`
- Auditoría comercial: `/audit/commercial-requests/`

La disponibilidad usa únicamente saldos `allocatable`, agrupa por almacén y
muestra lotes en orden FEFO. Es informativa: no reserva, no bloquea, no selecciona
lotes o series y no crea movimientos. Por ello una aprobación puede conservar
una advertencia de faltante sin quedar bloqueada.

Verifica la integridad sin corregir datos:

```powershell
docker compose exec web python manage.py verify_commercial_requests
docker compose exec web python manage.py verify_commercial_requests --request 1
docker compose exec web python manage.py verify_commercial_requests --customer CODIGO
docker compose exec web python manage.py verify_commercial_requests --status APPROVED
```

## Reservas transaccionales — Ejecución 07

CORE7 incorpora `apps.reservations`. Una reserva es un compromiso lógico de
stock asociado a una `CommercialRequest` aprobada; no es una aprobación, un
movimiento físico, picking ni despacho. Reservar incrementa
`reserved_quantity`, reduce `available_quantity` y `allocatable_quantity`, pero
no cambia `physical_quantity` ni crea `StockMovement` o `StockLedgerEntry`.

La asignación automática admite productos sin trazabilidad, lotes y series. Los
lotes usan FEFO real —vencimiento, fabricación y recepción antes de la
preferencia de almacén— y las series se comprometen individualmente. Solo se
consideran saldos `RELEASED`, activos, vigentes y ubicados en almacenes
habilitados. `reservation_priority` ordena los almacenes; un almacén preferido
puede restringir o desempatar la selección, y una reserva puede distribuirse
entre varios almacenes.

`FULL_ONLY` confirma todo o no modifica nada. `ALLOW_PARTIAL` conserva el faltante
exacto y `top_up_stock_reservation` agrega nuevas asignaciones sin sustituir las
existentes. Liberar, cancelar o expirar disminuye únicamente la cantidad
reservada. Cancelar la solicitud libera su reserva dentro de la misma transacción.
Las reservas vencen según `RESERVATION_DEFAULT_TTL_HOURS` (1 a 720; 24 por
defecto); el comando de vencimiento solo informa salvo uso explícito de
`--apply --actor`.

`ReservationLedgerEntry` es el historial inmutable de compromisos lógicos y se
mantiene separado del kardex físico. Los locks PostgreSQL de solicitud,
identidades y balances usan orden determinista; constraints condicionales
impiden una segunda reserva activa por solicitud y una segunda asignación activa
de la misma serie. Los movimientos ordinarios preservan `reserved_quantity` y
rechazan cualquier resultado donde `physical < reserved + blocked`.

Rutas principales:

- reservas: `/reservations/`;
- bandeja: `/reservations/pending/`;
- propuesta: `/orders/<id>/reservation-preview/`;
- creación: `/orders/<id>/reserve/`;
- detalle, top-up y liberación: `/reservations/<id>/`;
- auditoría: `/audit/reservations/`.

Comandos operativos:

```powershell
docker compose exec web python manage.py verify_reservation_integrity
docker compose exec web python manage.py process_expired_reservations
docker compose exec web python manage.py process_expired_reservations --apply --actor USUARIO
```

Los asesores consultan reservas propias; Operador comercial consulta propuestas;
Operador de almacén crea reservas completas o parciales y las completa; Jefe de
almacén además libera, procesa vencimientos y consulta auditoría; Calidad y
Auditor consultan sin modificar; Administrador dispone de todas las capacidades.
La autorización se aplica también en servicios y QuerySets, no solo en botones.

CORE7 no contenía picking ni consumo. CORE8 los incorpora sin cambiar la regla
histórica: reservar no mueve stock y solo el despacho especializado consume a la
vez físico y reservado. Costos, precios, facturación, contabilidad, finanzas y
SUNAT permanecen fuera de alcance.

## Fulfillment, picking y despacho — Ejecución 08

CORE8 incorpora `apps.fulfillment` y `apps.shipping`. `WarehouseUserAccess`
limita cada consulta y operación a almacenes con nivel `VIEW`, `OPERATE` o
`MANAGE`; Administrador y Auditor conservan únicamente las excepciones globales
definidas por rol. Las ventas consultan información agregada, pero no obtienen
capacidad física por esa excepción.

La disponibilidad comercial y la asignación de reservas usan una sola política:
producto, almacén, ubicación e identidad activos; calidad `RELEASED`; lote
vigente; almacén reservable y no clasificado como cuarentena, observados,
vencidos, devoluciones o tránsito. Esto evita que la pantalla comercial y el
motor de reservas discrepen.

El flujo operativo es:

```text
solicitud APPROVED + reserva activa
→ liberación a almacén
→ una PickingList por almacén y olas posteriores para top-up
→ picking y verificación separada
→ Package y PackageItem
→ Shipment READY
→ despacho atómico
→ entrega
→ cierre
```

Liberar, recoger, verificar, embalar y preparar no modifican inventario ni
reserva. `dispatch_shipment` es la única API que publica una salida reservada:
reduce `physical_quantity` y `reserved_quantity` por la misma cantidad, crea
`StockMovement ISSUE`, kardex físico, `ReservationConsumption` y
`ReservationLedgerEntry CONSUMED` dentro de una sola transacción. Los parciales
conservan el remanente activo; top-up calcula cobertura como consumido más
reservado activo y no vuelve a reservar lo ya despachado.

Rutas principales:

- fulfillment y pendientes: `/fulfillment/`, `/fulfillment/pending/`;
- picking y tareas propias: `/picking/`, `/picking/mine/`;
- packing y paquetes: `/packing/<id>/`, `/packages/<id>/`;
- shipments: `/shipping/`, `/shipping/<id>/`;
- acceso por almacén: `/warehouses/<id>/access/`, `/users/<id>/warehouses/`;
- auditoría inmutable: `/audit/fulfillment/`.

La evidencia admite PDF, JPEG o PNG con límite configurable, validación de
extensión, MIME, firma binaria y nombre seguro. El antivirus externo y el
almacenamiento cloud son requisitos de producción pendientes, no implementaciones
parciales de CORE8.

Verificación operativa:

```powershell
docker compose exec web python manage.py verify_fulfillment_integrity
docker compose exec web python manage.py verify_fulfillment_integrity --warehouse CODIGO
docker compose exec web python manage.py verify_fulfillment_integrity --shipment 1
```
