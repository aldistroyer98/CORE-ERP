#!/usr/bin/env bash
set -Eeuo pipefail

docker compose exec web python manage.py check
docker compose exec web python manage.py makemigrations --check --dry-run
docker compose exec web ruff check .
docker compose exec web ruff format --check .
docker compose exec -e DJANGO_SETTINGS_MODULE=config.settings.test web pytest
