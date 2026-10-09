# Engage handoff

## Goal and decisions

Engage is a Django campus community tool launched from learning platforms over
LTI 1.3. Docker/Compose is the reference deployment; the same service is a
pip-installable Python package. The Tutor integration is a separate package in
`tutor-plugin/`. The workspace uses Python 3.11 and uv. A cookiecutter was
skipped because the scaffold is small.

V1 scope is Open edX Resource Link launches, organizations and memberships,
events and attendance, and iCalendar exports. Deep Linking, NRPS, AGS, Moodle,
and Canvas support are intentionally not claimed.

## What is implemented

- `service/` contains the Django project, UUID custom user model, initial
  migrations, server-rendered pages, and installable `engage-service` package.
- `engage.lti` contains platform registration/deployment and identity models,
  browser-bound OIDC attempts, PyLTI1p3 launch validation, session-bound launch
  grants, and Resource Link login/launch endpoints.
- `engage.organizations` and `engage.events` contain the campus domain,
  membership workflows, event capacity/registration services, attendance,
  context associations, and calendar exports.
- `service/Dockerfile`, `compose.yml`, and `compose.dev.yml` provide a
  non-root OCI runtime, PostgreSQL, a separate non-superuser app role, and a
  migration/init job. Production settings require a real secret and PostgreSQL
  `DATABASE_URL`.
- `tutor-plugin/` targets Tutor 22.0.2 and provides local/dev/jobs templates,
  Caddy routing, image hooks, and an init task.
- CI covers tests, package builds, pip installation, Docker image checks,
  Compose config, and Tutor template rendering.

## Security and behavior to preserve

- Never link LTI identities by email. Do not store raw launch JWTs or full
  launch claims.
- OIDC state, nonce, and browser binding are stored as hashes and consumed
  once. LTI launch endpoints are the only CSRF exemptions.
- A course association requires a valid, elevated launch grant tied to the
  current user, session, context, deployment, and registration. Associations
  affect discovery only; membership and event audience rules still apply.
- LTI instructor/admin roles do not grant campus staff or organization officer
  permissions.
- Seat changes and capacity checks go through event services under a row lock.
  Preserve historical records using archive/status changes and `PROTECT`.
- Keep default framing denied; only the intended LMS product views opt into
  embedding.

## Current checkout and verification

The branch is `main` with no commits yet. Project files are currently
untracked; review and commit them incrementally with Conventional Commit
subjects after completing the initial validation.

`uv.lock` is absent. The previous session tried `uv lock`, but PyPI DNS lookup
failed in the sandbox. It therefore could not run the Django suite, package
builds, or Docker image build. The last reported checks that did pass were
Ruff lint/format, Python compilation, standalone and dev Compose rendering,
and four Tutor 22.0.2 Compose template tests (`4 passed`). Treat those results
as prior-session evidence, not a current run.

## Next steps

When package-index access is available, run from the repository root:

```bash
uv lock
uv sync --locked --group dev
uv run --package engage-service python service/manage.py check
uv run --package engage-service python service/manage.py migrate --check
uv run pytest
uv run ruff check .
uv run --locked --package tutor-contrib-engage --with pytest python -m pytest tutor-plugin/tests/test_rendering.py
uv build --package engage-service --out-dir dist/service
uv build --package tutor-contrib-engage --out-dir dist/tutor-plugin
```

Then validate the Docker build and pip-only install lane. Before calling the
platform ready for deployment, still run PostgreSQL concurrency tests, a real
HTTPS launch in supported browsers, Tutor local/dev acceptance, secret/log
scans, and a clean-host backup/restore drill.

See `README.md` for local development, deployment, upgrade, and recovery
commands. The phased delivery and acceptance checklist is in
`IMPLEMENTATION_PLAN.md`. Repository-specific contributor instructions are in
`AGENTS.md`.
