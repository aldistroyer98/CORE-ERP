# CORE ERP

Sistema web especializado en inventario, almacenes, solicitudes comerciales,
reservas, preparación y despacho para una empresa distribuidora de equipos
médicos, reactivos, repuestos y consumibles.

CORE ERP dispone de una base técnica con Django 5.2 y PostgreSQL 16,
autenticación, roles, auditoría de seguridad y los datos maestros de productos,
clientes y almacenes. Todavía no implementa inventario, lotes, series,
solicitudes, reservas, picking, despacho ni procesos financieros.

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

- Inventario y movimientos de stock
- Stock, movimientos, lotes y números de serie
- Solicitudes, reservas, picking y despacho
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
Los permisos de inventario y pedidos se crearán cuando existan esos módulos.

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

Todavía no existen restricciones de visibilidad por almacén. Tampoco se han
implementado inventario, solicitudes, reservas ni operaciones financieras.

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
una dirección principal de entrega activa. La dirección seleccionada se copiará
históricamente al pedido en la Ejecución 06; esa copia aún no existe.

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

No existen todavía stock físico, disponible, reservado o bloqueado; tampoco
movimientos, lotes, series, costos, precios, pedidos ni restricciones de acceso
por almacén.
