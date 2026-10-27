# Engage

Engage is a Django-based campus community platform. The reference deployment is
an OCI image managed with Docker Compose; the same `engage-service` package also
supports a normal Python virtual environment.

## Development

Install uv, then run:

```bash
uv sync --locked --group dev
DJANGO_DEBUG=1 DJANGO_SECRET_KEY=local-development-only uv run --package engage-service python service/manage.py migrate
uv run pytest
uv run ruff check .
```

For a local production-shaped stack:

```bash
cp .env.example .env
# edit .env and replace every CHANGE_ME value with a unique secret
docker compose build
docker compose run --rm engage-init
docker compose up -d
docker compose logs -f engage
```

Development source mounting is available with:

```bash
docker compose -f compose.yml -f compose.dev.yml up
```

The service is bound to `127.0.0.1:${ENGAGE_PORT:-8000}`. PostgreSQL is kept on
the private Compose network and persists in the `postgres-data` volume. The
PostgreSQL container bootstraps `POSTGRES_ADMIN_USER`, while Engage migrations
run as the separate non-superuser `ENGAGE_DB_USER` role.

## Packages

The workspace has two independently installable packages:

- `service/` — the Django application (`engage-service`).
- `tutor-plugin/` — the Tutor 22.0.2 integration (`tutor-contrib-engage`).

The Tutor plugin uses the same Engage image. Install it into the environment
that owns Tutor, enable it, and render the Tutor environment:

```bash
python -m pip install ./tutor-plugin
tutor plugins enable engage
tutor config save
tutor dev launch
```

Platform initialization automatically configures LTI 1.3 between Open edX and Engage.
To import the ready-to-use Engage showcase demo course into Open edX:

```bash
tutor engage import-demo-course --env dev
```

For `tutor dev`, set `ENGAGE_SOURCE_DIR` to this checkout root in Tutor config
to enable live source mounting into `/app/service`:

```bash
tutor config save --set ENGAGE_SOURCE_DIR=/absolute/path/to/engage
```

The dev service is exposed at `http://engage.local.openedx.io:8010` and local
production uses Tutor Caddy at the configured `ENGAGE_HOST`. Real deployments
must use a trusted HTTPS hostname and certificate.

**Pre-1.0 installs are reset-only.** There is no upgrade path until v0.1: to move
to a new version, reset the Tutor environment and reinstall. LTI client and
passport IDs are generated per install on the first `tutor config save`.

## Plain virtualenv deployment

```bash
python3.11 -m venv .venv
.venv/bin/python -m pip install ./service
export DJANGO_SECRET_KEY='replace-with-a-unique-production-secret'
export DATABASE_URL='postgresql://engage_app:replace-with-a-password@db.example.edu:5432/engage'
.venv/bin/python service/manage.py migrate
.venv/bin/python service/manage.py collectstatic --noinput
.venv/bin/gunicorn engage.project.wsgi:application --chdir service
```

Production requires `DATABASE_URL` with a `postgresql://` or `postgres://` URL;
SQLite is available only when `DJANGO_DEBUG=1` for local development and tests.
Set `ENGAGE_TRUST_PROXY=1` only when a proxy you run terminates TLS and overwrites
`X-Forwarded-Proto`. A built-in dev secret is used only with both `DJANGO_DEBUG=1` and
`ENGAGE_ALLOW_INSECURE_DEV=1`; the dev Compose and Tutor patches set the latter.
The institution supplies PostgreSQL, TLS termination, process supervision,
backups, SMTP, and log rotation. Do not commit `.env`, `.venv`, credentials, or
generated static files.

## Operations

Before upgrading, back up PostgreSQL and record the deployed image tag. Apply
schema changes with the idempotent init job, then replace the web container:

```bash
docker compose exec -T postgres pg_dump -U engage_admin -Fc engage > engage.dump
docker compose pull engage engage-init
docker compose run --rm engage-init
docker compose up -d engage
docker compose logs -f engage
```

Restore onto a clean database before accepting traffic:

```bash
docker compose up -d postgres
docker compose exec -T postgres pg_restore -U engage_admin -d engage --clean --if-exists < engage.dump
docker compose run --rm engage-init
```

Test restores regularly and retain the database backup, image tag, `.env`
configuration, and LTI registration/deployment inventory together. Institution
operations remain responsible for TLS, SMTP, monitoring, retention, and secret
rotation.

## Product scope

V1 implements LTI 1.3 Resource Link launches, exact platform identities,
organizations and audited memberships, events with locked capacity changes,
attendance, and iCalendar exports. Deep Linking, NRPS, AGS, Moodle, and Canvas
remain unsupported until their real-platform acceptance suites exist.
