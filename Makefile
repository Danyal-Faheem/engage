.PHONY: moodle-dev moodle-dev-down moodle-dev-reset sync check test test-postgres collectstatic lint format build docker-build compose-config demo demo-down tutor-plugin typecheck qa frontend-install frontend-lint frontend-format frontend-typecheck frontend-api-types frontend-api-check frontend-build frontend-qa frontend-test frontend-e2e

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

# Writes frontend API types rendered from the live Django schema (no server) to $(API_TYPES_OUT).
API_TYPES_OUT ?= frontend/src/types/api.gen.ts
frontend-api-types:
	tmp=$$(mktemp -d) && trap 'rm -rf "$$tmp"' EXIT && \
	DJANGO_DEBUG=1 DJANGO_SECRET_KEY=local-development-only uv run --package engage-service python service/manage.py spectacular --file "$$tmp/schema.yaml" && \
	frontend/node_modules/.bin/openapi-typescript "$$tmp/schema.yaml" -o "$$tmp/raw.ts" && \
	(cd frontend && node_modules/.bin/biome format --stdin-file-path=src/types/api.gen.ts < "$$tmp/raw.ts") > "$$tmp/api.gen.ts" && \
	cp "$$tmp/api.gen.ts" "$(API_TYPES_OUT)"

# Fails when the committed API types differ from a fresh render of the live schema.
frontend-api-check:
	out=$$(mktemp -d) && trap 'rm -rf "$$out"' EXIT && \
	$(MAKE) --no-print-directory frontend-api-types API_TYPES_OUT="$$out/api.gen.ts" && \
	{ diff -u frontend/src/types/api.gen.ts "$$out/api.gen.ts" || { echo "frontend/src/types/api.gen.ts is stale: run 'make frontend-api-types' and commit the result." >&2; exit 1; }; }

frontend-build:
	cd frontend && npm run build

frontend-test:
	cd frontend && npm test

frontend-qa: frontend-lint frontend-typecheck frontend-test frontend-build

# E2E_ARGS passes Playwright options, e.g. make frontend-e2e E2E_ARGS="--project=chromium".
frontend-e2e:
	cd frontend && npx playwright test $(E2E_ARGS)

qa: lint typecheck test frontend-api-check frontend-qa

build: frontend-build
	rm -rf service/src/engage/spa
	mkdir -p service/src/engage/spa
	cp -R frontend/dist/. service/src/engage/spa/
	uv build --package engage-service --out-dir dist/service
	uv build --package tutor-contrib-engage --out-dir dist/tutor-plugin

docker-build:
	docker build --file service/Dockerfile --tag engage:local .

compose-config:
	DJANGO_SECRET_KEY=local-development-only POSTGRES_ADMIN_PASSWORD=local-admin-password ENGAGE_DB_PASSWORD=local-app-password ENGAGE_SECRETS_KEY=local-development-only docker compose -f compose.yml config

# One-command local demo with fictional data, for trying Engage. Not for production; see
# docs/install/demo.md. Reset with `make demo-down`.
demo:
	docker compose -f compose.demo.yml up --build --wait
	@echo "Engage demo is running. Open http://localhost:$${ENGAGE_PORT:-8000} and choose a demo person."

demo-down:
	docker compose -f compose.demo.yml down -v

tutor-plugin:
	uv run --package tutor-contrib-engage python -c 'import tutorengage.plugin'

# Local Moodle + Engage stack (see docs/lms/moodle.md, "Local Moodle for development"). MOODLE_BRANCH picks 4.5 or 5.3.
MOODLE_BRANCH ?= MOODLE_405_STABLE
moodle-dev:
	scripts/moodle-dev.sh up --branch $(MOODLE_BRANCH)

moodle-dev-down:
	scripts/moodle-dev.sh down --branch $(MOODLE_BRANCH)

moodle-dev-reset:
	scripts/moodle-dev.sh reset --branch $(MOODLE_BRANCH)
