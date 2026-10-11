.PHONY: sync check test lint format build docker-build compose-config tutor-plugin typecheck qa

sync:
	uv sync --locked --all-packages --group dev

check:
	DJANGO_DEBUG=1 DJANGO_SECRET_KEY=local-development-only uv run --package engage-service python service/manage.py check

typecheck:
	DJANGO_DEBUG=1 DJANGO_SECRET_KEY=local-development-only uv run mypy service/src

test:
	DJANGO_DEBUG=1 DJANGO_SECRET_KEY=test-only-secret-key uv run pytest service/tests tutor-plugin/tests

lint:
	uv run ruff check .

format:
	uv run ruff format .

qa: lint typecheck test

build:
	uv build --package engage-service --out-dir dist/service
	uv build --package tutor-contrib-engage --out-dir dist/tutor-plugin

docker-build:
	docker build --file service/Dockerfile --tag engage:local .

compose-config:
	DJANGO_SECRET_KEY=local-development-only POSTGRES_ADMIN_PASSWORD=local-admin-password ENGAGE_DB_PASSWORD=local-app-password docker compose -f compose.yml config

tutor-plugin:
	uv run --package tutor-contrib-engage python -c 'import tutorengage.plugin'
