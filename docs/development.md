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

# Run frontend Biome lint and format check, TypeScript check, Vitest tests and production build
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

Frontend tests sit next to the code they cover: logic in `*.test.ts` (Node), and component behaviour in
`*.test.tsx` (jsdom), rendered with `renderWithProviders` from `frontend/src/test/render.tsx`. Whole
flows, and anything that needs real layout or dragging, go in `frontend/e2e/` (Playwright).

## Fake LMS and fake Canvas for manual testing

The four `ENGAGE_TEST_FAKE_*` flags are test-only and need `DJANGO_DEBUG=1`: `_OAUTH` (a fake OAuth2
provider), `_LMS` (a test LTI 1.3 platform that launches Engage with signed id_tokens), `_CANVAS`
(fake Canvas OAuth and REST API) and `_SSO` (a fake OIDC and SAML identity provider). The
`engage_fake_canvas_*` commands exist only when `ENGAGE_TEST_FAKE_CANVAS=1` is set.

Both shells read one settings file, so they share a database and a secrets key. Create the file
once with this block. It writes a new random `ENGAGE_SECRETS_KEY` each time it runs, so run it
only once. A second run makes secrets stored under the first key unreadable.

```bash
mkdir -p "$HOME/engage-dev/base" && (umask 077
  printf 'export ENGAGE_SECRETS_KEY=%s\n' "$(python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())')" > "$HOME/engage-dev/env.sh"
  cat >> "$HOME/engage-dev/env.sh" <<'EOF'
export ENGAGE_BASE_DIR="$HOME/engage-dev/base"
export DJANGO_DEBUG=1 DJANGO_SECRET_KEY=local-development-only ENGAGE_ALLOW_INSECURE_DEV=1
export ENGAGE_PUBLIC_BASE_URL=http://localhost:5173
export ENGAGE_TEST_FAKE_OAUTH=1 ENGAGE_TEST_FAKE_LMS=1 ENGAGE_TEST_FAKE_CANVAS=1 ENGAGE_TEST_FAKE_SSO=1
export FAKE_CANVAS_OAUTH_SECRET=fake-canvas-oauth-secret FAKE_CANVAS_API_TOKEN=fake-canvas-api-token
export ENGAGE_EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend
EOF
)
```

Shell 1 starts the backend on port 8002. The SQLite database is in `$HOME/engage-dev/base`:

```bash
. "$HOME/engage-dev/env.sh"
uv run --package engage-service python service/manage.py migrate
uv run --package engage-service python service/manage.py runserver 127.0.0.1:8002
```

Shell 2 sources the same file, then creates the LTI tool key, configures the fake Canvas connector,
tracks course `101` and creates the first staff account for the admin steps in
[Canvas](lms/canvas.md):

```bash
. "$HOME/engage-dev/env.sh"
uv run --package engage-service python service/manage.py engage_rotate_tool_key --if-missing
uv run --package engage-service python service/manage.py engage_seed_fake_canvas
uv run --package engage-service python service/manage.py createsuperuser
```

The seed checks the backend before it writes anything. If the server is not running, it exits with
`start the dev server first: ...` and leaves the database unchanged. It also disables every enabled
connector that is not a Canvas connector. Browser sign-in also needs the frontend on port 5173
(`cd frontend && npm run dev`).

Run the doctor in shell 2 to check the stack: `uv run --package engage-service python service/manage.py engage_doctor`.
Before `engage_rotate_tool_key` has run, it fails with "No active LTI tool key". After it has run,
expect one warning that `SECRET_KEY` is the development key. With network checks it also warns
that the "Campus Canvas" endpoint returned HTTP 404. The fake Canvas has no page at its root, so
that warning is expected. Any `[FAIL]` line is not expected on this stack.

The file also sets the console email backend. Django's default is SMTP to `localhost:25`, which
usually has no server, so outgoing mail would fail and retry.

To test a membership change, enrol or remove a fixture user with `engage_fake_canvas_enrol`, then
run `engage_sync --course <course-uuid>` again (see [Running the Worker & Sync](operations.md#running-the-worker--sync)).
The course UUID is in the URL of the course's page under **Connectors > Courses** in the Engage admin
(`http://127.0.0.1:8002/admin/`). Course and user IDs are the fixture values in
`service/src/engage/fake_canvas/views.py`:

```bash
uv run --package engage-service python service/manage.py engage_fake_canvas_enrol --course 102 --user 2006 --role ta --section 503
uv run --package engage-service python service/manage.py engage_fake_canvas_enrol --course 101 --user 2001 --remove
```
