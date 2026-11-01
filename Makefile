.PHONY: sync check test test-postgres collectstatic lint format build docker-build compose-config tutor-plugin typecheck qa frontend-install frontend-lint frontend-format frontend-typecheck frontend-build frontend-qa frontend-e2e

sync:
	uv sync --locked --all-packages --group dev

check:
	DJANGO_DEBUG=1 DJANGO_SECRET_KEY=local-development-only uv run --package engage-service python service/manage.py check

typecheck:
	DJANGO_DEBUG=1 DJANGO_SECRET_KEY=local-development-only uv run mypy service/src

test: collectstatic
	DJANGO_DEBUG=1 DJANGO_SECRET_KEY=test-only-secret-key uv run pytest service/tests tutor-plugin/tests

test-postgres: collectstatic
	DATABASE_URL="$${DATABASE_URL:?set DATABASE_URL to a postgresql:// URL}" DJANGO_DEBUG=1 DJANGO_SECRET_KEY=test-only-secret-key uv run pytest service/tests tutor-plugin/tests

collectstatic:
	DJANGO_DEBUG=1 DJANGO_SECRET_KEY=test-only-secret-key uv run --package engage-service python service/manage.py collectstatic --noinput

lint:
	uv run ruff check .

format:
	uv run ruff format .

frontend-install:
	cd frontend && npm install

frontend-lint:
	cd frontend && npx @biomejs/biome check src

frontend-format:
	cd frontend && npx @biomejs/biome format --write src

frontend-typecheck:
	cd frontend && npx tsc --noEmit

frontend-build:
	cd frontend && npm run build

frontend-qa: frontend-lint frontend-typecheck frontend-build

frontend-e2e:
	cd frontend && npx playwright test

qa: lint typecheck test frontend-qa

build: frontend-build
	mkdir -p service/src/engage/static/assets service/src/engage/templates
	cp -r frontend/dist/assets/* service/src/engage/static/assets/ 2>/dev/null || true
	cp frontend/dist/index.html service/src/engage/templates/index.html
	uv build --package engage-service --out-dir dist/service
	uv build --package tutor-contrib-engage --out-dir dist/tutor-plugin

docker-build:
	docker build --file service/Dockerfile --tag engage:local .

compose-config:
	DJANGO_SECRET_KEY=local-development-only POSTGRES_ADMIN_PASSWORD=local-admin-password ENGAGE_DB_PASSWORD=local-app-password docker compose -f compose.yml config

tutor-plugin:
	uv run --package tutor-contrib-engage python -c 'import tutorengage.plugin'
