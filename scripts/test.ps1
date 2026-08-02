$ErrorActionPreference = "Stop"

docker compose exec web python manage.py check
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web python manage.py makemigrations --check --dry-run
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web python manage.py migrate --noinput
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web python manage.py sync_roles
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web python manage.py sync_roles
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web python manage.py seed_reference_data
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web python manage.py seed_reference_data
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web python manage.py verify_inventory_integrity
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web python manage.py process_expired_batches
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web python manage.py verify_commercial_requests
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web python manage.py verify_reservation_integrity
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web python manage.py verify_fulfillment_integrity
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web python manage.py process_expired_reservations
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web ruff check .
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec web ruff format --check .
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec -e DJANGO_SETTINGS_MODULE=config.settings.test web pytest tests/test_orders_concurrency.py --no-cov
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec -e DJANGO_SETTINGS_MODULE=config.settings.test web pytest tests/test_reservations_concurrency.py --no-cov
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec -e DJANGO_SETTINGS_MODULE=config.settings.test web pytest tests/test_fulfillment_concurrency.py --no-cov
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

docker compose exec -e DJANGO_SETTINGS_MODULE=config.settings.test web pytest
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
