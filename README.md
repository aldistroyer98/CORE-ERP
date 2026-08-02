# CORE ERP

Sistema web especializado en inventario, almacenes, solicitudes comerciales,
reservas, preparación y despacho para una empresa distribuidora de equipos
médicos, reactivos, repuestos y consumibles.

Esta ejecución proporciona exclusivamente la base técnica: Django 5.2,
PostgreSQL 16, Docker Compose, un usuario personalizado inicial, pruebas,
calidad de código, health check e interfaz de bienvenida. Todavía no implementa
inventario, almacenes funcionales, productos, clientes, pedidos ni procesos
financieros.

## Alcance funcional futuro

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
5. muestran las URL disponibles.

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
- Productos, lotes y números de serie
- Clientes y direcciones
- Almacenes y ubicaciones funcionales
- Solicitudes, reservas, picking y despacho
- Contabilidad, finanzas y facturación electrónica
- Integración con SUNAT
- Recursos humanos y aplicaciones móviles nativas
