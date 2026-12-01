# Development and testing

Development tooling is managed with `uv`:

```bash
# Synchronize Python dependencies
make sync

# Run Django system checks
make check

# Run full backend test suite (SQLite)
make test

# Run the full suite against PostgreSQL
DATABASE_URL="postgresql://postgres:postgres@localhost:5433/engage" make test-postgres

# Run backend Ruff linting and formatting
make lint
make format

# Run Mypy strict type checking
make typecheck

# Run frontend Biome lint and format check, TypeScript check, unit tests and production build
make frontend-qa

# Run the Playwright end-to-end suite in Chromium, Firefox and WebKit. First run only:
# make frontend-install, then (cd frontend && npx playwright install).
# (starts the backend with the four test flags ENGAGE_TEST_FAKE_OAUTH=1, ENGAGE_TEST_FAKE_LMS=1,
# ENGAGE_TEST_FAKE_CANVAS=1 and ENGAGE_TEST_FAKE_SSO=1, plus DJANGO_DEBUG=1, ENGAGE_DR_ALLOW_PRIVATE_HOSTS=1,
# a secrets key, VAPID keys and raised throttle limits)
# Ports 5173 (frontend) and 8002 (backend, ENGAGE_BACKEND_PORT) must be free; no server is reused.
make frontend-e2e

# Run one browser only
make frontend-e2e E2E_ARGS="--project=chromium"

# Run complete full-stack QA verification
make qa
```

## Fake LMS and fake Canvas for manual testing

The four `ENGAGE_TEST_FAKE_*` flags are test-only and need `DJANGO_DEBUG=1`: `_OAUTH` (a fake OAuth2
provider), `_LMS` (a test LTI 1.3 platform that launches Engage with signed id_tokens), `_CANVAS`
(fake Canvas OAuth and REST API) and `_SSO` (a fake OIDC and SAML identity provider). The
`engage_fake_canvas_*` commands exist only when `ENGAGE_TEST_FAKE_CANVAS=1` is set.

Shell 1 starts the backend on port 8002, with a throwaway base directory that holds the SQLite
database:

```bash
export ENGAGE_BASE_DIR="$(mktemp -d)" DJANGO_DEBUG=1 DJANGO_SECRET_KEY=local-development-only
export ENGAGE_TEST_FAKE_OAUTH=1 ENGAGE_TEST_FAKE_LMS=1 ENGAGE_TEST_FAKE_CANVAS=1 ENGAGE_TEST_FAKE_SSO=1
export FAKE_CANVAS_OAUTH_SECRET=fake-canvas-oauth-secret FAKE_CANVAS_API_TOKEN=fake-canvas-api-token
uv run --package engage-service python service/manage.py migrate
uv run --package engage-service python service/manage.py runserver 127.0.0.1:8002
```

Shell 2 must use the same `ENGAGE_BASE_DIR` (run `echo $ENGAGE_BASE_DIR` in shell 1) and the same
flags, because the commands write to the database that the server reads. Then configure the fake
Canvas connector and track course `101`:

```bash
export FAKE_CANVAS_OAUTH_SECRET=fake-canvas-oauth-secret FAKE_CANVAS_API_TOKEN=fake-canvas-api-token
uv run --package engage-service python service/manage.py engage_seed_fake_canvas
```

The seed checks the backend before it writes anything. If the server is not running, it exits with
`start the dev server first: ...` and leaves the database unchanged. Browser sign-in also needs the
frontend on port 5173 (`cd frontend && npm run dev`).

To test a membership change, enrol or remove a fixture user with `engage_fake_canvas_enrol`, then
run `engage_sync --course <course-uuid>` again (see [Running the Worker & Sync](operations.md#running-the-worker--sync)).
Course and user IDs are the fixture values in `service/src/engage/fake_canvas/views.py`:

```bash
uv run --package engage-service python service/manage.py engage_fake_canvas_enrol --course 102 --user 2006 --role ta --section 503
uv run --package engage-service python service/manage.py engage_fake_canvas_enrol --course 101 --user 2001 --remove
```
