# Engage implementation plan

This plan follows the agreed V1 scope and records implementation separately
from deployment acceptance. The code for the phases below is present in the
current checkout; several build and real-environment gates remain open.

## 1. Workspace and service foundation — implemented

- Keep one Django service with two installation paths: OCI image and ordinary
  Python environment.
- Use a Python 3.11 uv workspace with independently installable `service/` and
  `tutor-plugin/` packages, Hatchling builds, `src/` layout, shared dev tools,
  and one committed cross-platform `uv.lock`.
- Use Django 5.2, PostgreSQL 16, Gunicorn, WhiteNoise, PyLTI1p3 2.0.0,
  `icalendar`, pytest-django, and Ruff. Keep the custom UUID user model in the
  first migration.
- Provide a non-root multi-stage service image, standalone and development
  Compose files, PostgreSQL app role with limited privileges, init/migration
  job, pip compatibility CI, and minimal accessible server-rendered pages.

**Open gate:** generate `uv.lock`, then verify locked sync, package builds, pip
wheel installation, and the production image. The previous sandbox could not
reach PyPI.

## 2. LTI 1.3 launch foundation — implemented

- Configure exact issuer/client registrations and deployments. Map each
  `(registration, subject)` to a local user; never link by email.
- Use hashed state, nonce, and browser binding in five-minute OIDC attempts.
  Validate configured-platform keys only, signature, issuer/audience/`azp`,
  deployment, nonce, time claims, message type, resource link, and target.
- Consume attempts atomically, rotate the Django session, issue an
  eight-hour session-bound launch grant, expire instructor/admin elevation
  after 30 minutes, and revoke prior grants when the browser changes identity.
- Persist no raw JWT or full launch claims. Exempt only OIDC login/launch from
  CSRF; keep product mutations protected.
- Support Resource Link launches only. Defer Deep Linking, NRPS, AGS, and tool
  signing keys.

**Open gate:** exercise real PyLTI/JWKS verification and the replay, browser,
account-switch, and multi-tab cases through actual signed launches.

## 3. Tutor deployment — implemented

- Keep Tutor 22.0.2 integration in its own package and reuse the Engage image.
- Provide image hooks, public-host configuration, local/dev/jobs Compose
  patches, a separate PostgreSQL service and persistent volume, Caddy routing,
  and an idempotent init task.
- `tutor dev` uses the local source mount and loopback port 8010. `tutor local`
  uses the production image and Caddy; production requires trusted HTTPS.

**Open gate:** test plugin installation and lifecycle on a clean Tutor host,
including `tutor dev`, `tutor local`, init, restart, and image build/pull/push.
The checked-in rendering test covers template structure only.

## 4. Organizations and memberships — implemented

- Add listed/unlisted active/archived organizations and open/approval/closed
  membership policies.
- Track pending, active, declined, left, and removed memberships with actor
  and timestamp audit fields. Staff appoint officers; active officers handle
  ordinary membership decisions. Rejoining or restoration returns a person to
  member role.
- Keep course associations explicit and discovery-only. A course launch grant
  does not grant campus or organization authority.
- Preserve history with archive/status changes and protected references.

**Open gate:** run the permission, archival, membership lifecycle, and deletion
tests against Django/PostgreSQL.

## 5. Events and attendance — implemented

- Every event belongs to an organization and moves from draft to published to
  cancelled. Store aware UTC start/end times and an IANA timezone.
- Use unique per-event/user registrations. Serialize registration, retry,
  cancellation/reactivation, capacity changes, and event cancellation on the
  event row. Reject capacity reductions below active registrations.
- Preserve attendance through registration cancellation; require explicit
  restoration for voided attendance. Export stable-UID iCalendar entries with
  UTC timestamps, sequence, and cancellation state.
- Send bounded best-effort email after commit; persisted state is authoritative.

**Open gate:** run PostgreSQL capacity concurrency tests and verify attendance,
calendar, deletion, and email-failure behavior.

## 6. Operations and documentation — implemented

- Document uv and pip workflows, Compose and Tutor deployment, plain
  virtualenv deployment, upgrades, backup, and restore in `README.md`.
- Keep `.env.example`; do not commit credentials, local virtualenvs, or
  generated static files. Require a production secret and PostgreSQL URL.
- Record the current state and open validation work in `HANDOFF.md`.

## Acceptance sequence

Complete these in order when dependencies and target environments are
available:

1. Run `uv lock`, `uv sync --locked --group dev`, Django checks/migration
   checks, service tests, Ruff, and Tutor rendering tests.
2. Build both wheels and source distributions; install wheels in a clean
   Python 3.11 environment without uv and run Django checks, migrations, and
   import smoke tests.
3. Build and run the OCI image. Confirm the runtime contains no uv or dev
   dependencies. Bring up standalone Compose and verify the init job is
   repeatable and the database app role is not a superuser.
4. Run the complete suite against PostgreSQL, including concurrent capacity
   changes and multi-worker startup/restart.
5. Install the plugin into Tutor 22.0.2 and validate dev/local/jobs rendering,
   initialization, restart, Caddy routing, and logs on a clean environment.
6. Perform signed HTTPS LTI launches in Chrome, Firefox, and Safari. Check
   replay rejection, browser binding, account switching, parallel tabs, and
   that logs/database contain no raw tokens, claims, state, nonce, or browser
   secrets.
7. Restore a production-format database backup on a clean host before
   considering deployment readiness.

Do not claim Moodle, Canvas, Deep Linking, NRPS, or AGS support until their
real-platform acceptance suites pass. The broader LMS roadmap remains:
Open edX Resource Link, Deep Linking and key lifecycle, Moodle acceptance,
Canvas acceptance, NRPS for a defined roster use case, then AGS only for an
intentional grade-return feature.
