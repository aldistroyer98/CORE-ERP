$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath ".env")) {
    Copy-Item -LiteralPath ".env.example" -Destination ".env"
    Write-Host "Se creó .env desde .env.example. Revisa sus valores antes de producción."
} else {
    Write-Host "Se conservó el archivo .env existente."
}

docker compose build
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose up -d
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web python manage.py migrate
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web python manage.py sync_roles
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web python manage.py seed_reference_data
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "CORE ERP está disponible en http://localhost:8000"
Write-Host "Health check: http://localhost:8000/health/"
