#!/usr/bin/env bash
set -Eeuo pipefail

docker compose exec web python manage.py check
docker compose exec web python manage.py makemigrations --check --dry-run
docker compose exec web python manage.py migrate --noinput
docker compose exec web python manage.py sync_roles
docker compose exec web python manage.py sync_roles
docker compose exec web python manage.py seed_reference_data
docker compose exec web python manage.py seed_reference_data
docker compose exec web python manage.py verify_inventory_integrity
docker compose exec web python manage.py process_expired_batches
docker compose exec web python manage.py verify_commercial_requests
docker compose exec web python manage.py verify_reservation_integrity
docker compose exec web python manage.py verify_fulfillment_integrity
docker compose exec web python manage.py process_expired_reservations
docker compose exec web ruff check .
docker compose exec web ruff format --check .
docker compose exec -e DJANGO_SETTINGS_MODULE=config.settings.test web pytest tests/test_orders_concurrency.py --no-cov
docker compose exec -e DJANGO_SETTINGS_MODULE=config.settings.test web pytest tests/test_reservations_concurrency.py --no-cov
docker compose exec -e DJANGO_SETTINGS_MODULE=config.settings.test web pytest tests/test_fulfillment_concurrency.py --no-cov
docker compose exec -e DJANGO_SETTINGS_MODULE=config.settings.test web pytest
