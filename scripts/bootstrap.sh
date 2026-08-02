#!/usr/bin/env bash
set -Eeuo pipefail

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "Se creó .env desde .env.example. Revisa sus valores antes de producción."
else
  echo "Se conservó el archivo .env existente."
fi

docker compose build
docker compose up -d
docker compose exec web python manage.py migrate
docker compose exec web python manage.py sync_roles
docker compose exec web python manage.py seed_reference_data

echo "CORE ERP está disponible en http://localhost:8000"
echo "Health check: http://localhost:8000/health/"
