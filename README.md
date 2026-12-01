# Engage

Engage is an open-source ([AGPL-3.0](LICENSE)), self-hosted campus engagement platform designed for modern higher education institutions and learning communities. It unifies student organizations, clubs, audited memberships, event programming, capacity-locked RSVPs, and check-in attendance tracking.

Engage bridges traditional residential campus life and online learning ecosystems through **LTI 1.3**, **OAuth 2.0**, **OpenID Connect (OIDC)**, and **SAML 2.0** integration with Learning Management Systems and campus identity providers (**Open edX**, **Moodle**, and **Canvas**). Every LTI launch cryptographically binds to the user's LMS or SSO account, providing frictionless single sign-on while preserving top-level web security and mobile responsiveness.

Engage is built as a single-institution, API-first architecture featuring a high-performance **React 19 + TypeScript + Tailwind CSS** single-page application served over an authenticated **Python 3.11 / Django 5.2 REST Framework** backend.

---

## Architecture & Product Scope

Engage adheres to strict architectural boundaries designed for institution-grade reliability, compliance, and maintainability:

- **Single Institution per Installation**: Engage is not a multi-tenant SaaS. Each college or university hosts its own isolated instance and database, retaining total sovereignty over student records, FERPA directory compliance, and data residency.
- **Unified Identity Lifecycle**: Standalone web logins authenticate directly against the institution's LMS or upstream identity provider via OAuth 2.0. When an instructor or student launches Engage from an LMS course over LTI 1.3, the platform binds the launch subject `(registration, sub)` to their authenticated account.
- **Course-Aware Spaces & Residential Clubs**: Campus organizations can exist as independent student life clubs or bind dynamically to academic course contexts, cohorts, and learning spaces.
- **Audited Membership & Capacity Locking**: Membership rosters maintain clear roles (`officer`, `member`), approval workflows, and append-only audit histories. Event capacity changes use strict pessimistic row locks (`SELECT FOR UPDATE`) inside atomic database transactions to eliminate race conditions and overbooking.
- **Hardware-Free Attendance & Check-In**: Supports walk-in attendance, roster RSVPs, rotating event PINs with constant-time verification (`secrets.compare_digest`), QR check-in with a room code that rotates every 30 seconds and signed attendee passes scanned by officers, rate-limited check-in attempts (10/min), and personalized iCalendar (`.ics`) subscription feeds.
- **Involvement Record & Sharing**: Students see their clubs, attended events and officer seats by term at `/me/record`, with a print view. A learner can share a read-only link (up to five live at a time). Only a hash of the link token is stored, and the public page is not indexed or cached.
- **Staff & Officer Reports**: Daily campus and organization rollups, built by the background worker, feed `/manage/reports` for staff and `/clubs/<slug>/reports` for officers. Campus breakdowns hide counts of 1 to 4.
- **Badges (Phase 1)**: Staff define badge classes and rules in the Django admin. A nightly job evaluates them, awards badges and notifies each learner who receives one. Awards appear on the involvement record and in `GET /api/v1/me/badges/`.
- **Installable, Offline App Shell Only**: The web app installs to a home screen and opens with no network, but only its app shell (the page and its bundles) is kept offline. Event lists and check-in passes are never stored on the device, so a shared computer shows nothing from the previous learner. Web push alerts need the VAPID settings below.
- **Top-Level Window Execution**: Engage deliberately executes in top-level browser tabs rather than embedded LMS iframes, safeguarding user sessions against modern browser third-party cookie restrictions (Chrome Privacy Sandbox, Apple Safari ITP, Firefox ETP).

---

## Installation & Deployment Options

Engage provides three production-grade deployment paths tailored to different infrastructure architectures:

1. [Open edX via Tutor (`tutor-contrib-engage`)](#1-open-edx-via-tutor) (Recommended for Open edX sites)
2. [Docker Compose](#2-docker-compose) (Recommended for standalone containers and reverse-proxy deployments)
3. [Standalone Python / Virtualenv](#3-standalone-python-virtualenv) (For bare-metal and traditional VM environments)

---

### 1. Open edX via Tutor

The `tutor-contrib-engage` plugin seamlessly deploys Engage alongside Open edX (Verawood / Tutor 22+). It automates container orchestration, Caddy ingress TLS routing, LMS OAuth2 client registration, LTI 1.3 passport generation, and demo courseware provisioning.

#### Installation & Activation

Install the plugin into the Python environment where Tutor is installed:

```bash
# Pre-release (0.1.0-rc.2): not yet published on PyPI.
# Install from a local repository checkout (or from the GitHub Release wheel once v0.1.0 is published):
pip install -e ./tutor-plugin

# Enable the plugin
tutor plugins enable engage

# Save the configuration (generates high-entropy secrets and LTI IDs)
tutor config save
```

#### Platform Initialization

Bootstrap the services and execute automated cross-system provisioning:

```bash
# For local production / staging:
tutor local do init

# For local development:
tutor dev launch
```

During initialization, Tutor automatically:
1. Provisions the PostgreSQL database (`engage`) and a dedicated non-superuser role (`engage_app`).
2. Applies all Django schema migrations and runs the operational doctor (`manage.py engage_doctor`).
3. Provisions an OAuth2 Application in the Open edX LMS for silent user single sign-on.
4. Generates an LTI 1.3 Tool Registration and Deployment (`deployment_id = "1"`) linking Open edX with Engage.

#### Pre-release Install Notes

- **Build from source until the release image exists.** Until a release image is published to ghcr.io for your version, `tutor local launch` will not build Engage. Set `ENGAGE_SOURCE_DIR` to a checkout, run `tutor images build engage`, then `tutor local launch`:

  ```bash
  tutor config save --set ENGAGE_SOURCE_DIR=/path/to/engage/checkout
  tutor images build engage
  tutor local launch
  ```

- **Missing `engage` database on Docker Desktop.** On a fresh install the `engage-postgres` container can report wrong ownership on its bind-mounted data directory (`data/engage-postgres`) and skip creating the `engage` database. The healthcheck does not detect it. If `launch` fails or `engage_doctor` reports a missing database, run `tutor local launch` again: the Engage init task creates the database.
- **LTI passport JWKS warning.** Open edX's LTI passport JWKS endpoint returns HTTP 500 until an LTI block using the passport has been rendered once, so `engage_doctor` may warn about it on a new install. View the demo course unit once to clear it. The init task does not fail on this warning.

#### First Engage Staff Account

The install does not create an Engage user. Once `tutor dev launch` or `tutor local launch` has finished, create the first account:

```bash
# For development:
tutor dev exec engage python service/manage.py createsuperuser

# For local production:
tutor local exec engage python service/manage.py createsuperuser
```

Enter an email address and a password when prompted. Engage uses the email as the login name. The account is a superuser and campus staff, so it can sign in at `/admin/login/` on the Engage host, and that session also signs the browser in to the Engage app. To make a learner who has already launched Engage campus staff, sign in to `/admin/` as this account, open **Users**, select the learner, tick **Staff status** and save.

#### Account Linking on First Open edX Launch

Open edX sends the learner's username in the launch only when the LTI block shares it, which is off by default. Without it, the first sign-in through Open edX shows an account link confirmation page. The learner confirms once and the Open edX identity is linked to their Engage account. When the username is shared, Engage checks it against the signed-in account instead, and a different account gets an "Account Linking Conflict" error.

#### Importing the Showcase Demo Course

Engage includes an automated demo course (`course-v1:Engage+ENG101+Demo`) demonstrating courseware LTI integration, club widgets, and event discovery.

Run the import command targeting your environment:

```bash
# For development (engage.local.openedx.io:8010):
tutor engage import-demo-course --env dev

# For local production (configured ENGAGE_HOST with Caddy TLS):
tutor engage import-demo-course --env local
```

The import command dynamically unpacks the course archive in memory, templates the LTI launch and OIDC URLs using the active `ENGAGE_HOST` and scheme, streams the tar archive into the CMS modulestore without temporary files, publishes the LTI consumer blocks, and auto-enrolls default student and admin users. For plain-HTTP `tutor local` testing (`ENABLE_HTTPS=false`), run `tutor config save --set ENGAGE_INSECURE_LOCAL=true` before launching (local testing only, never production).

A user that does not exist yet is reported by name in the import output, with the command that creates it. The import fails only when neither `admin` nor `student` exists. Create the missing users and run the import again.

#### Live Source Mounting (Development)

For developers actively modifying Engage source code while running Tutor, configure source directory mounting:

```bash
tutor config save --set ENGAGE_SOURCE_DIR=/path/to/engage/checkout
tutor dev start -d engage
```

This mounts `/path/to/engage/service` directly into the container's `/app/service` workspace with live code reloading.

---

### 2. Docker Compose

The reference container deployment uses `compose.yml` to run a production-hardened OCI image with an isolated PostgreSQL database.

#### Environment Setup & Secret Rotation

Clone the repository and generate your production configuration from `.env.example`:

```bash
cp .env.example .env
```

Edit `.env` and replace every placeholder (`CHANGE_ME`) with cryptographically secure random values:

```bash
# Generate high-entropy secrets using Python:
python3 -c "import secrets; print(secrets.token_hex(32))"
```

Crucial environment variables in `.env`:
- `DJANGO_SECRET_KEY`: Random 64-character hex string.
- `POSTGRES_ADMIN_PASSWORD`: Superuser password for initial DB setup.
- `ENGAGE_DB_PASSWORD`: Password for the restricted `engage_app` runtime role.
- `APP_PUBLIC_HOSTS`: Domain names hosting Engage (e.g., `engage.institution.edu`).
- `ENGAGE_PUBLIC_BASE_URL`: The public HTTPS address of Engage (e.g., `https://engage.institution.edu`). Deep Linking builds its launch URLs from it, and `engage-init` fails while it is empty.

#### Service Boot & Idempotent Initialization

Build the container image and execute the initialization container before launching the web service:

```bash
# 1. Build the production multi-stage image
docker compose build

# 2. Run the idempotent database bootstrap job
docker compose run --rm engage-init

# 3. Launch the web service and background worker daemons
docker compose up -d engage engage-worker

# 4. Follow application logs
docker compose logs -f engage engage-worker
```

The `engage-init` task runs idempotently on every deployment:
1. Executes `service/scripts/ensure_db_role.py` via `DATABASE_ADMIN_URL` to create the database and non-superuser role (`ENGAGE_DB_USER`) with least privilege.
2. Applies pending schema migrations (`manage.py migrate --noinput`).
3. Creates the database cache table (`manage.py createcachetable`).
4. Purges stale transient records (`manage.py engage_purge_expired`).
5. Creates the LTI 1.3 tool signing key if none is active (`manage.py engage_rotate_tool_key --if-missing`). Without it, `/lti/jwks/` publishes no keys and Deep Linking cannot sign.
6. Executes the diagnostic doctor (`manage.py engage_doctor`) to verify configuration integrity before traffic is admitted.

#### Network & Security Isolation

- **Private Database Network**: PostgreSQL is attached exclusively to the internal Compose network. Port 5432 is **not** exposed to the host network.
- **Least-Privilege Database Role**: The runtime web service operates strictly as `ENGAGE_DB_USER` (`engage_app`), which lacks `SUPERUSER`, `CREATEDB`, or `CREATEROLE` permissions.
- **Non-Root Container**: The application runs as the unprivileged system user `engage` created via `useradd --system` inside the container (no hardcoded UID).
- **Healthcheck Probes**: Built-in Docker `HEALTHCHECK` (and the Compose `healthcheck` on `engage`) continually probes `GET /healthz` and marks the container unhealthy if checks fail (`restart: unless-stopped` restarts exited containers, not unhealthy ones).

#### Local Development Overlay

To mount local source code and run Django's development server with hot-reload:

```bash
docker compose -f compose.yml -f compose.dev.yml up
```

---

### 3. Standalone Python / Virtualenv

For deployment on managed virtual machines, enterprise Linux hosts, or container platforms without Docker Compose:

#### Prerequisites
- Python 3.11+
- PostgreSQL 14+ database cluster
- Node.js 22+ (only required if building frontend assets from source)

#### Step-by-Step Installation

```bash
# 1. Create a dedicated virtual environment
python3.11 -m venv /opt/engage/.venv
source /opt/engage/.venv/bin/activate

# 2. Install the Engage service package from the local repository
#    (pre-release 0.1.0-rc.2; not yet published on PyPI — use a GitHub Release wheel once v0.1.0-rc.2 or v0.1.0 is published)
pip install --upgrade pip setuptools wheel
pip install ./service

# 3. Provision database and application role
export DATABASE_ADMIN_URL="postgresql://postgres:admin_password@db.institution.edu:5432/postgres"
export DATABASE_URL="postgresql://engage_app:app_password@db.institution.edu:5432/engage"
python service/scripts/ensure_db_role.py

# 4. Set required environment variables
export DJANGO_SECRET_KEY="generate-a-strong-random-production-secret"
export DJANGO_DEBUG="0"
export APP_PUBLIC_HOSTS="engage.institution.edu"
export CSRF_TRUSTED_ORIGINS="https://engage.institution.edu"
export ENGAGE_PUBLIC_BASE_URL="https://engage.institution.edu"
export ENGAGE_TRUST_PROXY="1"

# 5. Apply database migrations
python service/manage.py migrate --noinput

# 6. Collect static assets
python service/manage.py collectstatic --noinput

# 7. Create the LTI tool key if none is active, then run the diagnostic doctor.
#    An unconfigured LMS warning is expected until LMS integration is configured.
python service/manage.py engage_rotate_tool_key --if-missing
python service/manage.py engage_doctor

# 8. Launch Gunicorn WSGI server. The logger class redacts token paths from the access and error
#    logs, and the access format leaves out query strings. Keep both, as service/Dockerfile does.
gunicorn \
  --bind 0.0.0.0:8000 \
  --workers 3 \
  --timeout 30 \
  --graceful-timeout 30 \
  --worker-tmp-dir /dev/shm \
  --logger-class engage.project.gunicorn_logging.RedactingGunicornLogger \
  --access-logfile - \
  --access-logformat '%(h)s %(l)s %(u)s %(t)s "%(m)s %(U)s %(H)s" %(s)s %(b)s "%(a)s" %(L)s' \
  --error-logfile - \
  engage.project.wsgi:application
```

---

## Configuration Reference

All settings are driven via environment variables.

### Core & Security

| Variable | Type | Default | Description |
|---|---|---|---|
| `DJANGO_SECRET_KEY` | String | *Required in Prod* | High-entropy cryptographic secret for signing cookies, CSRF tokens, and session data. Rejects default/insecure values when `DJANGO_DEBUG=0`. |
| `DJANGO_DEBUG` | Boolean | `0` | Debug mode. Must be `0` or `False` in production. Enables detailed error traces and dev secret fallbacks when `1`. |
| `DATABASE_URL` | String | *Required in Prod* | PostgreSQL connection string (`postgresql://user:pass@host:port/dbname`). Required when `DJANGO_DEBUG=0`. |
| `DATABASE_ADMIN_URL`| String | `""` | Superuser connection string used by `ensure_db_role.py` during initialization to create the application database and role. |
| `APP_PUBLIC_HOSTS` | Comma-list | `localhost,127.0.0.1` | Allowed HTTP Host headers (`ALLOWED_HOSTS`). Validates request authority against host poisoning. |
| `CSRF_TRUSTED_ORIGINS` | Comma-list | Auto-derived | Origins permitted to perform POST/PUT requests (e.g. `https://engage.institution.edu`). Automatically derived from `APP_PUBLIC_HOSTS` if omitted. |
| `ENGAGE_TRUST_PROXY`| Boolean | `0` | Set to `1` when deployed behind a TLS-terminating reverse proxy (Caddy, Nginx, ALB). Configures `SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')`. `compose.yml` defaults this to `${ENGAGE_TRUST_PROXY:-1}`; set `ENGAGE_TRUST_PROXY=0` when exposing Compose directly on plain HTTP without a reverse proxy. |
| `ENGAGE_TRUSTED_PROXY_COUNT` | Integer | `1` | Number of reverse proxies that append to `X-Forwarded-For`; must be at least `1`, validated at startup. Used only when `ENGAGE_TRUST_PROXY=1`: the client address is the entry this many places from the right. If the header has fewer entries than this count, the connection address (`REMOTE_ADDR`) is used instead. API throttles and auth rate limits use the same client resolution, so both identify a client the same way. DRF `NUM_PROXIES` is not used for this. |
| `ENGAGE_ALLOW_INSECURE_DEV` | Boolean | `0` | Dev-only safety latch. Allows built-in placeholder secrets only when paired with `DJANGO_DEBUG=1`. Strictly blocked in production. |
| `ENGAGE_INSECURE_LOCAL` | Boolean | `0` | Development/local-only flag letting session, CSRF, and LTI correlation cookies omit `Secure` over plain `http://` when `DJANGO_DEBUG=0` (for example, plain-HTTP local Tutor). Also adds `http://` entries to auto-generated `CSRF_TRUSTED_ORIGINS` and drops LTI correlation cookies from `SameSite=None` to `SameSite=Lax` (requiring LMS and Engage to be same-site). Refused at startup if `ENGAGE_PUBLIC_BASE_URL` uses `https://`; warned by `engage_doctor`. |
| `ENGAGE_SECRETS_KEY` | Fernet key(s) | none; **required** | Encrypts event check-in PINs and room-code secrets, and the connector and login-provider secrets kept in the database (the Moodle connect wizard stores its web-service token and OAuth client secret this way). Personal calendar feed links are kept encrypted too, so My activity can show them again; without the key, a new link is shown once only. `engage_doctor` fails while it is unset or invalid, and check-in refuses until it is set. Generate one with `python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`. Tutor generates it on `tutor config save`. A comma-separated list rotates keys: the first encrypts, all decrypt. Upgrading to a release that encrypts check-in PINs needs the key set before `migrate` when any event has a PIN. **Back it up with the database**: without it the stored secrets cannot be read. |
| `ENGAGE_PUBLIC_CALENDAR` | Boolean | `0` | Serves campus-wide and per-club calendar feeds with no sign-in: `GET /api/v1/calendar/campus.ics` and `GET /api/v1/calendar/clubs/<slug or id>.ics`. They list only published, campus-audience events of listed clubs that have not ended, and cache for five minutes. Off returns `404`. Anyone with a URL can read these events, so enable it only when the institution wants them public. |
| `ENGAGE_CLUB_APPLICATIONS` | String | `open` | Who may start a club application. `open` lets any active user start one; `staff_only` lets only campus staff apply, and the `Start a club` entry then shows only to staff. Any other value stops the app from starting. |
| `ENGAGE_CLUB_APPLICATION_MIN_FOUNDERS` | Integer | `3` | Confirmed founders a club application needs before it can be sent for review. The submitter counts as one, and each other founder confirms on their own account. |
| `ENGAGE_CLUB_RENEWAL_GRACE_DAYS` | Integer | `30` | Days a club has to renew after its term's renewal window opens. The window opens once per term, and the grace period runs from the later of the term's first day and that opening. A club with no approved or submitted renewal after the grace period becomes inactive: hidden from the directory, with its data kept, and it can still renew late. Read by the worker, so set it on the worker as well. |
| `ENGAGE_CACHE_URL` | String | `""` | Optional `redis://` or `rediss://` cache URL. When set, configures Django's `RedisCache` backend (takes precedence over `ENGAGE_CACHE_DIR`). |
| `ENGAGE_CACHE_DIR` | Path | `""` | Optional directory path for Django's `FileBasedCache` (`MAX_ENTRIES=10000`). Must be an absolute path without `..` segments, not a symlink, owned by the running UID, and restricted to mode `0700` (no group/world permissions). When neither `ENGAGE_CACHE_URL` nor `ENGAGE_CACHE_DIR` is set and `DJANGO_DEBUG=0`, Engage defaults to `DatabaseCache` (`engage_cache`, created by `manage.py createcachetable`); under `DJANGO_DEBUG=1`, it uses `LocMemCache`. |
| `ENGAGE_BASE_DIR` | Path | Auto-detected | Base directory path for filesystem paths and static assets. |
| `ENGAGE_MEDIA_BACKEND` | String | `filesystem` | Where uploaded club images are stored: `filesystem` (files under `ENGAGE_MEDIA_ROOT`, served at `/media/` by the app) or `s3` (django-storages, bucket from `AWS_STORAGE_BUCKET_NAME`, `AWS_S3_REGION_NAME` and `AWS_S3_ENDPOINT_URL`, objects under `media/`). The `s3` backend is not covered by the automated tests. |
| `ENGAGE_MEDIA_ROOT` | Path | `<ENGAGE_BASE_DIR>/media` | Directory for uploaded images when `ENGAGE_MEDIA_BACKEND=filesystem`. The image sets `/app/media`, and Compose and Tutor mount a volume there. Must be writable by the app user, which is UID 999 in the image (the same UID as before the image pinned it). |
| `ENGAGE_SPA_DIR` | Path | `""` | Optional path to a pre-built SPA directory (`index.html` + `assets/`) used as a fallback when `frontend/dist` is absent (for example, `/app/spa` inside the Docker image). |
| `ENGAGE_THEME_PRESET` | String | `neutral` | Optional UI theme preset override (`neutral`, `openedx`, `moodle`, `canvas`). Defaults to auto-detection from enabled connectors or `neutral`. |
| `ENGAGE_BRAND_NAME` | String | `Engage` | Institution brand name displayed in the header, login page, and accessibility statement. |
| `ENGAGE_VAPID_PUBLIC_KEY` | String | `""` | Web Push public key (P-256, base64url). Set together with the private key and subject, or push stays off. Generate a pair with `manage.py engage_generate_vapid_keys`. Browsers subscribe with it; it is not secret. |
| `ENGAGE_VAPID_PRIVATE_KEY` | String | `""` | Web Push private key (base64url scalar). **Secret.** Changing the pair makes every device allow push again on its next visit. |
| `ENGAGE_VAPID_SUBJECT` | String | `""` | Contact for the push services, `mailto:` or `https:` URL, sent in each push. Required with the keys. |
| `ENGAGE_BRAND_PRIMARY_COLOR` | Hex color | `""` | Optional `#RRGGBB` primary brand color override (checked for contrast at startup/resolve). |
| `ENGAGE_BRAND_LOGO_URL` | URL/Path | `""` | Optional `https://` URL or `/static/...` path to an institution logo displayed in the header. |
| `ENGAGE_LTI_VALIDATOR` | String | `pyjwt` | Inbound LTI 1.3 `id_token` validator mode: `pyjwt` (native PyJWT validator, default), `dual` (validates with PyJWT and shadow-logs any PyLTI1p3 discrepancies), or `pylti1p3` (legacy rollback). |

### Web Server & Concurrency

| Variable | Type | Default | Description |
|---|---|---|---|
| `GUNICORN_WORKERS` | Integer | `3` | Number of Gunicorn worker processes. Standard recommendation: `(2 * CPU_CORES) + 1`. |
| `GUNICORN_TIMEOUT` | Integer | `30` | Worker request timeout in seconds. Requests exceeding this duration are gracefully terminated. |

### Email & Notifications

| Variable | Type | Default | Description |
|---|---|---|---|
| `ENGAGE_EMAIL_BACKEND` | String | `django.core.mail.backends.smtp.EmailBackend` | Django email backend class path. |
| `EMAIL_HOST` | String | `localhost` | Outbound SMTP server hostname. |
| `EMAIL_PORT` | Integer | `25` | Outbound SMTP port (e.g., 25, 587, 465). |
| `EMAIL_HOST_USER` | String | `""` | SMTP authentication username. |
| `EMAIL_HOST_PASSWORD` | String | `""` | SMTP authentication password. |
| `EMAIL_USE_TLS` | Boolean | `0` | Enable explicit STARTTLS encryption. |
| `EMAIL_USE_SSL` | Boolean | `0` | Enable implicit SSL/TLS encryption. |
| `DEFAULT_FROM_EMAIL` | String | `engage@localhost` | Sender email address for system emails and notifications. |
| `EMAIL_TIMEOUT` | Integer | `5` | Socket timeout in seconds for SMTP server communication. |

### Authentication & Login Providers

Login providers configured via Django admin, `engage_seed`, or the Moodle Connect wizard support **Open edX OAuth2**, **Moodle OAuth2**, **Canvas OAuth2**, generic **OIDC**, and **SAML 2.0** (`LoginProvider`). OAuth2/OIDC providers read their client secrets from environment variables matching `LoginProvider.client_secret_env` (or encrypted secrets persisted by the Moodle Connect wizard); SAML providers use certificate-based XML signature validation with no client secret.

| Variable | Type | Description |
|---|---|---|
| `ENGAGE_OAUTH_OPENEDX_SECRET` | String | Example env var referenced by `LoginProvider.client_secret_env` for Open edX OAuth2 sign-on (and analogous secrets for Moodle, Canvas, or OIDC). |

### Storage & Static Assets

| Variable | Type | Default | Description |
|---|---|---|---|
| `STATIC_STORAGE_BACKEND` | String | `whitenoise` | Storage engine for static files: `whitenoise` (compressed manifest), `s3` (AWS S3 storage), or `reverse_proxy`. |
| `AWS_ACCESS_KEY_ID` | String | `""` | AWS IAM access key ID (when `STATIC_STORAGE_BACKEND=s3`). |
| `AWS_SECRET_ACCESS_KEY` | String | `""` | AWS IAM secret access key. |
| `AWS_STORAGE_BUCKET_NAME`| String | `""` | Target AWS S3 bucket name. |
| `AWS_S3_REGION_NAME` | String | `""` | AWS region name (e.g. `us-east-1`). |
| `AWS_S3_ENDPOINT_URL` | String | `""` | Custom S3 endpoint URL for S3-compatible object stores (MinIO, Cloudflare R2, Ceph). |

### Course Data & Recommendations

| Variable | Type | Default | Description |
|---|---|---|---|
| `ENGAGE_SYNC_RETENTION_DAYS` | Integer | `30` | Days kept after an enrolment ends, a sync job finishes, an unlinked roster user is last seen, or an archived course is last updated, before `engage_purge_expired` deletes the row. |
| `ENGAGE_SYNC_MAX_ENROLLMENTS` | Integer | `50000` | Largest roster one course sync reads. A larger course fails with `too_large` and is not fetched in full. |
| `ENGAGE_RECOMMENDATION_MIN_PEERS` | Integer | `3` | Fewest peers a club needs before it is recommended. |
| `ENGAGE_SPACE_ARCHIVE_AFTER_DAYS` | Integer | `180` | Days after a course's end date before its course and group spaces are archived. |
| `ENGAGE_PUBLIC_BASE_URL` | String | empty (`http://testserver` under `DJANGO_DEBUG=1`) | Public base URL of this install, used to build the launch URL in Deep Linking responses and every URL sent during Dynamic Registration. Set it to the public HTTPS address of Engage. It must be an origin: no path, query, fragment or credentials, or the process refuses to start. Outside `DJANGO_DEBUG`, an empty value is a clean 503 for Deep Linking and a `not_configured` error for registration, and `engage_doctor` fails. |
| `ENGAGE_DR_ALLOW_PRIVATE_HOSTS` | Boolean | `0` | Development only. Lets Dynamic Registration contact `http://` and loopback or private hosts, for a moodle-docker stack. Refused at startup unless `DJANGO_DEBUG=1`. |

### Audit, Observability & Rate Limiting

| Variable | Type | Default | Description |
|---|---|---|---|
| `ENGAGE_AUDIT_RETENTION_DAYS` | Integer | `730` | Days to keep append-only `AuditEvent` records before `engage_purge_expired` purges them. |
| `ENGAGE_EVENT_ANSWER_RETENTION_DAYS` | Integer | `90` | Days after an event ends before `engage_purge_expired` deletes its RSVP answers. |
| `ENGAGE_EVENT_APPROVAL` | String | `none` | Which events an officer publishes go to staff review first. `none`: publish goes live at once. `campus_audience`: campus events wait for review; members-only events do not. `all`: every officer-published event waits. Staff publishing always skips review. Changing the value affects publishes made after the change, not events already waiting. |
| `ENGAGE_LOG_FORMAT` | String | `text` | Console log format: `text` or `json` (structured single-line JSON with `request_id` and sensitive-data scrubbing). |
| `ENGAGE_LOG_LEVEL` | String | `INFO` | Root and application log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`). |
| `ENGAGE_SENTRY_DSN` | String | `""` | Optional Sentry DSN. Initializes Sentry with `send_default_pii=False` and `before_send` scrubbing of cookies, `Authorization`, `X-CSRFToken`, tokens, and PINs when `sentry-sdk` is installed. |
| `ENGAGE_METRICS_TOKEN` | String | `""` | Static bearer token protecting `GET /metrics` (Prometheus `text/plain; version=0.0.4`). Empty disables `/metrics` (`404`). |
| `ENGAGE_THROTTLE_USER` | String | `300/min` | Default DRF rate limit for authenticated API users (`UserRateThrottle`). Enabled only when the cache is not `DatabaseCache` (see Rate limiting below). |
| `ENGAGE_THROTTLE_ANON` | String | `60/min` | Default DRF rate limit for anonymous API callers (`AnonRateThrottle`). Enabled only when the cache is not `DatabaseCache`. |
| `ENGAGE_THROTTLE_AUTH_LOGIN` | String | `300/min` | Per-client limit on every `GET /auth/login/<provider_id>/` request. The client is the IPv4 address or the IPv6 /64 prefix (see `ENGAGE_TRUSTED_PROXY_COUNT`). |
| `ENGAGE_THROTTLE_AUTH_CALLBACK` | String | `60/min` | Per-client budget of **failed** `GET /auth/callback/<provider_id>/` attempts. A sign-in that completes does not count. A 4xx response or an unhandled exception counts; a 5xx does not. Once the budget is spent, callbacks from that client get `429` with `Retry-After` until the window resets, except a callback whose `state` belongs to a live sign-in attempt that this browser started. Such a callback is admitted at most twice per attempt, and its failures still count. An IdP cancellation (`?error=`) on that attempt does not count and consumes the attempt. |
| `ENGAGE_THROTTLE_SAML_ACS` | String | `60/min` | Per-client budget of **failed** `POST /auth/saml/acs/<provider_id>/` attempts, counted the same way as `ENGAGE_THROTTLE_AUTH_CALLBACK`, including the exception for a live sign-in attempt bound to this browser's flow cookie. |
| `ENGAGE_THROTTLE_CALENDAR_FEED` | String | `60/min` | Per-token (SHA-256 of `?token=`, or IP fallback) rate limit on `GET /api/v1/me/calendar.ics`. The public feeds (`ENGAGE_PUBLIC_CALENDAR`) use the same budget per client IP. Public involvement record links (`/api/v1/record/<token>/`) use the same rate in a bucket of their own. |
| `ENGAGE_THROTTLE_EXPORT` | String | `5/hour` | Rate limit for attendance CSV exports (`GET /api/v1/events/<id>/attendance.csv`) and personal data exports (`GET /api/v1/me/export/`). Report CSV downloads use the same rate, with a budget of their own. |

Image uploads (`POST /api/v1/media/`) use a fixed scope, `media_upload`, of `20/hour` per client, set in `REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]`.

- **Audit log:** `engage.audit.AuditEvent` is append-only (updates are refused, admin is read-only) and records membership decisions/role changes, event status transitions, check-in PIN rotations (never the PIN itself), attendance void/restore/CSV export, LTI identity link/unlink, login provider/registration/connector admin changes, and Moodle platform connect pushes. Officers and staff can read an organization's scoped activity via `GET /api/v1/organizations/<id>/audit-events/`.
- **Observability:** `RequestObservabilityMiddleware` binds a correlation `X-Request-ID` (accepting incoming `X-Request-ID` only when `ENGAGE_TRUST_PROXY=1`), echoes `X-Request-ID` on responses, scrubs bearer tokens, cookies, OAuth codes/tokens, SAML responses, secrets, and PINs from logs, and exposes `/metrics` with queue depth/oldest-age gauges, sync failure counts, login failure counters, and HTTP request latency histograms. Note that DB-backed metrics (`engage_queue_depth`, `engage_queue_oldest_age_seconds`, `engage_sync_failures_total`) are cluster-wide across Gunicorn workers, whereas `engage_login_failures_total` and `engage_http_request_duration_seconds` are per-worker in-process counters/histograms unless running `GUNICORN_WORKERS=1`.
- **Rate limiting:** Backed by Django's configured `CACHES` (`DatabaseCache` or Redis in production) and returns HTTP `429` with `Retry-After` when exceeded.
  - **Fail open:** if the cache raises, the request is allowed and a warning with only the exception class name is logged. This applies to the auth limits and the API throttles. A cache outage therefore disables these limits; it does not lock users out. Configuration and programming errors, such as an unknown throttle scope, still raise.
  - **API throttles on `DatabaseCache`:** the global user and anonymous API throttles add several database queries to every API request, so they are disabled when `DatabaseCache` is the default cache. The scoped throttles (attendance and personal data exports, self check-in PIN, calendar feed) stay on. Set `ENGAGE_CACHE_URL` or `ENGAGE_CACHE_DIR` to enable the global throttles.
  - **Soft limits on `DatabaseCache` and `FileBasedCache`:** these backends have no atomic increment, so counters are read, incremented and written back. Concurrent requests can overshoot a limit by a small margin. Redis and locmem increment atomically.

---

## LMS Placement & Security Architecture

### Why Engage MUST Open in a New Window (`target="_blank"`)

When configuring LTI 1.3 components or external tool links in an LMS (such as Open edX's `lti_consumer` XBlock, Canvas, or Moodle), operators **must** configure the component with **"Open in a new window/tab"** (`target="_blank"`) and **never inside an LMS iframe**.

This is an architectural requirement enforced by browser security standards, not an implementation limitation:

```
┌─────────────────────────────────────────────────────────────────────────────┐
│ 1. CROSS-SITE COOKIE PARTITIONING (CHIPS / ITP / ETP)                       │
│ Modern browsers (Chrome, Safari, Firefox) classify iframe content as        │
│ third-party. SameSite=Lax and SameSite=None cookies are partitioned or      │
│ blocked entirely. Django session cookies inside an iframe are discarded on  │
│ navigation, resulting in immediate session termination.                     │
└─────────────────────────────────────────────────────────────────────────────┘
                                      ▲
                                      │
┌─────────────────────────────────────────────────────────────────────────────┐
│ 2. IDENTITY PROVIDER FRAME-BUSTING (X-Frame-Options: DENY)                  │
│ Engage authenticates users via OAuth2 against Open edX. All compliant       │
│ Identity Providers emit `X-Frame-Options: DENY`                             │
│ and `Content-Security-Policy: frame-ancestors 'none'`. Browsers refuse to   │
│ render IdP login prompts inside iframes, rendering a blank or broken screen.│
└─────────────────────────────────────────────────────────────────────────────┘
                                      ▲
                                      │
┌─────────────────────────────────────────────────────────────────────────────┐
│ 3. FIRST-PARTY SESSION ISOLATION & DESKTOP/MOBILE RESPONSIVENESS            │
│ Top-level launches preserve first-party cookie context, allow full spring   │
│ physics and fluid navigation without iframe letterboxing, and support       │
│ seamless OAuth redirect loops back to Engage.                               │
└─────────────────────────────────────────────────────────────────────────────┘
```

#### Detailed Rationale:

1. **Third-Party Cookie Deprecation & Partitioning**:
   Modern browser privacy safeguards—including **Chrome Privacy Sandbox (CHIPS)**, **Apple Safari Intelligent Tracking Prevention (ITP)**, and **Firefox Enhanced Tracking Protection (ETP)**—treat third-party iframes as potential tracking vectors. Cookies set inside an iframe without complex partitioning headers are stripped on subsequent requests. Because Engage relies on secure, HTTP-only session cookies (`SameSite=Lax`), embedding the application in an LMS iframe causes intermittent or total session loss.

2. **IdP Anti-Clickjacking Protections (Frame-Busting)**:
   When an unauthenticated user accesses Engage, the platform redirects them to the paired OAuth 2.0 identity provider (e.g., the Open edX LMS `/oauth2/authorize/` endpoint). Every modern Identity Provider emits `X-Frame-Options: DENY` (or `SAMEORIGIN`) and CSP `frame-ancestors 'none'` to protect user credentials against clickjacking. Browsers will refuse to load the login page inside an iframe, producing an unusable blank frame.

3. **Responsive UI & Mobile Usability**:
   Engage features rich, full-screen campus dashboards, interactive modals, gesture-driven drawer navigation, and accessible data tables. Confining the interface to an embedded courseware iframe produces severe letterboxing, double scrollbars, broken viewport units (`100vh`), and unusable mobile experiences.

### Framing Detection & Safe Degradation

While Engage strictly sets `X-Frame-Options: DENY` on all standard application views and restricts LTI endpoints to verified LMS origins (`Content-Security-Policy: frame-ancestors <lms-hosts>`), course authors occasionally misconfigure LTI blocks to render inline.

To protect user experience and prevent silent authentication failure, Engage implements automated framing detection in `engage.lti.views.launch_view`:

1. **Presentation Target Inspection**: During the LTI 1.3 launch handshake, Engage parses the `https://purl.imsglobal.org/spec/lti/claim/launch_presentation` claim for `document_target`.
2. **Direct Redirect for Top-Level Launches**: If `document_target == "window"`, the backend immediately issues an HTTP 303 See Other redirect to the destination URL.
3. **Graceful Landing Card for Inline Iframes**: If the LMS forces inline presentation (`document_target != "window"`), Engage renders an accessible, high-contrast intermediate launch card (`lti/launch_landing.html`) with an explicit **"Open Engage in a new tab"** button. The page opens that tab itself when the browser allows it, and then shows "Engage opened in a new tab" instead of the button, so the single-use link is never requested twice.
4. **Cryptographic Correlation Binding**: The button link incorporates a single-use cryptographically random correlation token (`?c={correlation}`). When opened in a new tab, Engage validates this token against the browser's correlation cookie before consuming the pending launch, preventing token replay, CSRF, and launch hijacking.
5. **Back to Course**: when a launch sends no `launch_presentation.return_url` (Open edX new-window launches do not), an Open edX registration gets a courseware link built from its issuer and the course key, `<issuer>/courses/<course key>/courseware/`. Other platforms show **Back to course** only when they send a return URL.

---

## Course-aware layer (Open edX connector)

The connector mirrors courses, enrolments and course groups (cohorts and teams) from an Open edX LMS. Engage uses that mirror for course spaces, course-scoped attendance, peer recommendations and LTI Deep Linking. Nothing is mirrored until an operator creates an enabled connector and tracks a course. The data handling is described in [`docs/privacy.md`](docs/privacy.md).

### What It Does

- **Course mirror:** tracked courses, their enrolments (learners and teaching staff) and their cohort and team memberships are copied from the LMS.
- **Course spaces:** a tracked course can get a course space, and each of its sections, cohorts, teams and groups can get a group space. Membership follows enrolment.
- **Attendance:** officers of a space can manage it, including the attendance export. Teaching staff are officers of their course space by default.
- **Peer recommendations:** clubs are suggested with a bucketed count of peers who joined them from the same courses or programs.
- **LTI Deep Linking:** an instructor or administrator can pick a club or event from a picker opened in the LMS and place a link to it in course content.

### Components

- **Connector:** one row per LMS, managed in the Django admin under Connectors. It holds the public and internal base URLs, the OAuth client ID, the *name* of the environment variable that holds the client secret, the login provider used to link accounts, an optional LTI registration, and the sync switches.
- **Mirror models:** `Course`, `CourseGroup`, `ExternalUser`, `Enrollment`, `CourseGroupMembership` and `Program` (a staff-defined set of courses with its own space). Courses and external users cannot be added or deleted by hand in the admin.
- **Sync jobs:** `SyncJob` is a database queue. A course has at most one queued job, and a course is never synced by two workers at once.
- **Worker:** `engage_worker --loop` polls all durable queues (course sync jobs, LTI AGS score passbacks, background jobs, and outbound emails) in fair round-robin order and triggers `engage_purge_expired` hourly. Both Docker Compose (`compose.yml` / `compose.dev.yml`) and Tutor (`tutor dev` / `tutor local`) run it as the `engage-worker` service (`engage_sync --loop` remains supported as an alias). Standalone installs should run `engage_worker --loop` themselves (see [Course data operations](#course-data-operations)).
- **Scheduled enqueue:** on each worker pass, a tracked course that has never synced, or whose last sync is older than the connector's `sync_interval` (6 hours by default), is queued. A course whose last job failed within that interval is skipped.
- **Launch-time refresh:** an LTI launch of a course tracks it when the connector is attached to the launch's registration and `auto_track_launched_courses` is on. It queues a launch sync if the course has not synced in the last 15 minutes. The launch itself makes no LMS request. When a linked learner signs in, a launch sync is queued for their tracked courses that were last synced more than 5 minutes ago.

### Course Spaces

Course spaces are created when `create_course_spaces` is on, and named after the course title. Group spaces are created for sections, cohorts, teams and groups when `create_group_spaces` is on, named `<short code or title> · <group name>`. Groups of kind `grouping` never get a space.

- **Unlisted and closed:** a course or group space is visible only to its active members and cannot be joined by request. Recommendations only offer clubs, so spaces are never recommended.
- **Who is a member:** an enrolled learner is a member once their LMS account is linked to an Engage account through the connector's login provider. A learner who has never signed in to Engage is mirrored but has no membership.
- **Teaching staff:** when `course_staff_manage_spaces` is on, a teaching-staff enrolment is an officer of the course space, and of any group space it belongs to. Otherwise it is a plain member. Program spaces have members only.
- **Manual memberships:** sync changes only the memberships it created (origin `sync`). Memberships added by hand are never changed or removed by sync.
- **Switches:** `create_course_spaces` and `create_group_spaces` only control whether new spaces are created. Turning one off does not archive existing spaces, and they keep syncing membership. `course_staff_manage_spaces` takes effect on the next sync: staff become members, and officer roles created by sync are demoted.
- **Archiving:** a course is archived when its end date is more than `ENGAGE_SPACE_ARCHIVE_AFTER_DAYS` (180 by default) in the past, or when it has stayed missing from the LMS for 7 days. Its spaces are archived, and they return to active when the course is active again.

### Recommendations and Opt-Out

`GET /api/v1/me/recommendations/` returns up to six clubs, each with `peer_bucket` and `reason`. It never names a peer.

- **Peers:** a peer has an active enrolment in a tracked course that the viewer is actively enrolled in, or in any course of a program the viewer is actively enrolled in. The peer's account must be linked and `share_course_signals` must be on. The viewer is never their own peer.
- **Threshold:** a club is recommended only when at least `ENGAGE_RECOMMENDATION_MIN_PEERS` peers (3 by default) hold an active membership in it.
- **Buckets:** `10+` for 10 or more peers, `5+` for 5 to 9, and `3+` for anything below 5. The `3+` label is fixed, so a threshold below 3 still shows "3+" for a single peer.
- **Reason:** `course` when peers from the viewer's own tracked courses meet the threshold, otherwise `program`.
- **Candidates:** active, listed clubs that are not closed to new members and that the viewer is not already an active member of.

The opt-out is the switch "Count me in course recommendations" on My Involvement, or `PATCH /api/v1/me/preferences/` with `{"share_course_signals": false}`. Both change the same field.

- The field defaults to `true`.
- When it is `false`, the user is left out of other users' peer counts. The change applies on the next request.
- It does not hide the user's own recommendations. The API does not check the flag for the viewer, and the club directory's rail appears whenever the API returns clubs, so the switch does not hide it either. It also does not change course-space membership.

### Deep Linking

The launch rules are in `validate_launch_claims` (`engage.lti.services`). They are checked on each Deep Linking request:

- The message type must be `LtiDeepLinkingRequest`, and the user needs an instructor, teaching assistant or administrator role.
- `deep_link_return_url` must be an absolute URL.
- **HTTPS:** in production (`DJANGO_DEBUG=0`), the return URL must use `https://`. This check is skipped only when `DJANGO_DEBUG=1`.
- **Origin:** the return URL's host, including any port, must equal the LMS issuer's host or be a subdomain of it. This check is never skipped.
- `accept_types` must include `ltiResourceLink`, and `accept_presentation_document_targets` must include `window`.
- The `data` value may be at most 4 KB.

The picker session expires 30 minutes after it is created, and only the user who opened it can use it.

The response is signed as an RS256 JWT with the active tool key, and the key ID is in the JWT header. The public keys are at `/lti/jwks/`: the active key and any key retired in the last 7 days. Each selected item is an `ltiResourceLink` whose URL is `ENGAGE_PUBLIC_BASE_URL` plus `/lti/launch/`, and it opens in a new window. The return page posts the JWT to the return URL, and its Content Security Policy allows the form to post only to that URL's origin.

For production, the LMS must send an `https://` return URL, and `ENGAGE_PUBLIC_BASE_URL` must be the public HTTPS address of Engage. It has no usable default outside `DJANGO_DEBUG`: with it empty, Deep Linking returns 503 and does not build a relative launch URL. `http://testserver`, the development default, is refused by `engage_doctor`, which fails on both an empty value and the placeholder and warns on `http://` outside `DJANGO_DEBUG`. Tutor sets it from `ENGAGE_HOST` and `ENABLE_HTTPS`, and Docker Compose reads it from `.env`.

The endpoints are `GET /api/v1/deep-links/<id>/`, `GET /api/v1/deep-links/<id>/candidates/` and `POST /api/v1/deep-links/<id>/respond/`. They require a signed-in user who owns the session, and for a course-context session, an active elevated launch.

#### Framed picker (Moodle)

Moodle opens "Select content" in a modal iframe, and the LMS may only accept the signed response from inside that frame. When a Deep Linking launch arrives with `Sec-Fetch-Dest: iframe` (or `document_target` of `iframe`/`frame`), Engage does not start a browser session and does not open a new tab. This is a narrow, deliberate exception to "no app framing":

- `continue` resolves the user only from an existing `LTIIdentity` (never by email or username). An unknown subject gets a session with no user.
- It mints a single-use 256-bit token (only its SHA-256 is stored, 30 minutes) and sends the frame to `/lti/deep-link/<token>/picker`. That page may be framed only by the registration's issuer origin, may submit forms only to itself and the LMS return URL, sends no Referer, and sets no cookie.
- The picker API accepts the token as `X-Engage-Deep-Link` on the three `/api/v1/deep-links/` endpoints only. It gives no access to any other API. Candidates are what that user may see, or listed clubs and campus events for a new identity.
- Submitting the selection consumes the session. A replayed or expired token is refused. Moodle must be able to fetch Engage's `/lti/jwks/` over public HTTPS to accept the response.
- Course associations ("discovery hints") are written only when the subject already has an Engage user.

#### AGS Gradebook Passback

When an event is linked to an LTI context via Deep Linking (`accept_lineitem`) or a coupled launch (`ags_lineitem_url`), Engage syncs attendance changes asynchronously to the platform's Assignment and Grade Services (AGS 2.0) line item on a `0.0` to `1.0` scale (`scoreMaximum: 1.0`):

- **Check-in (`present`)**: submits `scoreGiven: 1.0`.
- **Void (`voided`)**: submits `scoreGiven: 0.0` (`void = 0`) rather than deleting the LMS gradebook column or score cell, so the LMS keeps a monotonic timestamped record of the change.

### LTI Advantage Dynamic Registration

An LMS that supports LTI Advantage Dynamic Registration (Moodle 3.10+, Canvas, and Brightspace — Brightspace Dynamic Registration is untested) can register with Engage from one URL, with no hand-copied keys. Open edX does not support it, so it keeps the Tutor-provisioned registration.

1. In Django admin, open **LTI › Registration invites › Add**, add an optional note and an optional login provider, and create the invite. The registration URL (`<ENGAGE_PUBLIC_BASE_URL>/lti/register/<token>/`) is shown once. Only a digest is stored, so a lost URL means a new invite. An invite works once and expires after 24 hours. **Registration URLs contain a live secret:** paste it straight into the LMS.
2. Paste the URL into the LMS as the LTI Advantage tool URL (in Moodle: Site administration › Plugins › External tool › Manage tools). The LMS adds `openid_configuration` and, usually, `registration_token`; Engage reads the platform's configuration, posts its own registration, and shows "Registered — waiting for approval by Engage staff".
3. In admin, select the new registration under **LTI registrations** and run **Approve and enable**. The confirmation page shows the platform, issuer and endpoints. Registrations created this way are disabled until then, so no launch is accepted before staff approve it.
4. If the LMS returned no deployment ID (Canvas does not), add the deployment under **LTI deployments**. Engage never trusts a new deployment ID automatically.

Engage only talks to the platform's `openid_configuration` and registration endpoint when the invite is valid, and it treats everything the platform sends as untrusted:

- The configuration URL must be `https` with no credentials or fragment, and must resolve only to public addresses. Loopback, private, link-local, carrier-grade NAT, multicast and reserved ranges (including IPv6 and IPv4-mapped forms) are refused. The host is resolved once and Engage connects to that address with the original host name in `Host` and TLS SNI, so a second DNS answer cannot redirect the request. The registration POST gets the same treatment.
- Redirects are never followed. Timeouts are 3 s to connect and 10 s to read. The configuration is capped at 256 KB and the registration response at 64 KB. Compressed responses are refused. Proxy variables are ignored. TLS uses the `REQUESTS_CA_BUNDLE` or `CURL_CA_BUNDLE` bundle if set, otherwise the bundled CA list, so an institution with a private CA configures it once for connectors and registration.
- The configuration's `issuer` must have the same scheme, host and port as the configuration URL, and `registration_endpoint` must be on the issuer's origin. The platform must offer `private_key_jwt` and `RS256`.
- Every URL Engage sends comes from `ENGAGE_PUBLIC_BASE_URL`, never from the request `Host` header. The tool `domain` is the host and port of that URL, because Moodle rejects a registration whose `domain` differs from its `target_link_uri`.
- Moodle shows the registration page inside an iframe on its Manage tools page, so the page's `frame-ancestors` is the validated issuer origin (and `'none'` before a configuration has been accepted). The page tells Moodle to close the frame with the `org.imsglobal.lti.close` message.
- Moodle creates the new tool as pending and with an embedded launch container. An admin must activate it and set "Launch container: New window"; the `local_engage` plugin automates this (see [Moodle](#moodle)).
- The requested `email` claim makes Moodle send email addresses. Engage never links accounts by email, so a deployment that does not want addresses can drop `email` from the claims.
- The platform's `registration_token` is sent only as a Bearer header to its own registration endpoint. It, the `registration_access_token` and the invite token are never stored or written to Engage's logs.

A failed attempt, including a platform outage or a refusal, does not use up the invite, so you can retry. Failures show a stable code: `invite_invalid`, `config_unreachable`, `config_invalid`, `issuer_mismatch`, `registration_rejected`, `duplicate_registration`, `not_configured` (no usable `ENGAGE_PUBLIC_BASE_URL`), `method_not_allowed` or `internal_error`. Pages and logs never include upstream response text.

The registration URL and its `registration_token` travel in the request line. Engage's gunicorn logger already redacts the `/lti/register/` token from its own access and error logs, and the access format drops query strings. A reverse proxy in front of Engage still logs the full request URL unless you configure it, so have it redact or skip `/lti/register/` (path and query) and keep access logs private. Tutor's Caddy proxy snippet keeps the request `uri` field unchanged, so a Tutor install records the full URL until that log is filtered.

For a local moodle-docker stack on the same machine, set `DJANGO_DEBUG=1` and `ENGAGE_DR_ALLOW_PRIVATE_HOSTS=1`. Together they allow `http://` and loopback or private addresses for Dynamic Registration only. The override is refused at startup without `DJANGO_DEBUG=1`, and `engage_doctor` warns whenever it is on.

### Moodle

Engage connects to Moodle 4.5 LTS, 5.2 and 5.3 LTS (HTTPS in production) through the GPL-3.0-or-later `local_engage` plugin in [`moodle-plugin/local_engage/`](moodle-plugin/local_engage/). The plugin and the Engage service only talk over HTTP and LTI and share no code, so the service stays AGPL-3.0 and the plugin is GPL-3.0-or-later (Moodle requires that for plugins). Release zips are attached to each release as `local_engage-<version>.zip` with the top folder `engage/`: unzip it to `local/engage` (Moodle 4.5 to 5.0) or `public/local/engage` (Moodle 5.1 and later). The full operator guide, including the provisioning options and the spike findings, is in [`INSTALL.md`](moodle-plugin/local_engage/INSTALL.md) and [`README.md`](moodle-plugin/local_engage/README.md) next to the plugin.

**Prerequisites:** Moodle 4.5+ with HTTPS; `ENGAGE_PUBLIC_BASE_URL` set on Engage; optionally the third-party [`local_oauth2`](https://github.com/enovation/moodle-local_oauth2) plugin (the branch matching your Moodle version, for example release 4.5.8 on `MOODLE_405_STABLE` and 5.3.0 on `MOODLE_503_STABLE`) so Moodle users can log in to Engage with their Moodle account. Without it, Moodle users launch from a course as launch-only users and are adopted later when a provider is paired. `local_oauth2` ships no licence file (only GPL file headers), so Engage never bundles it, and its first login per user shows a consent screen that cannot be skipped.

**Connect wizard (recommended).** No shell is needed on either side.

1. Install `local_engage` and run the Moodle upgrade.
2. In Engage, set `ENGAGE_SECRETS_KEY` (see the configuration reference; `engage_doctor` checks it), then in admin create a registration invite (see [Dynamic Registration](#lti-advantage-dynamic-registration)).
3. In Moodle, open *Site administration > Server > Engage > Connect to Engage*, paste the invite URL and press **Connect**. Moodle's own Dynamic Registration flow registers Engage.
4. In Engage admin, approve the registration. The Moodle page shows "waiting for approval" until then.
5. Back on the Moodle page, press **Finish setup**. It activates the tool (launch container "New window", visible in the activity chooser), creates the `engage_connector` user, role, web service and token (and the `local_oauth2` client when that plugin is installed), and pushes them to Engage. Engage authenticates the push with a short-lived JWT signed by Moodle's own LTI platform key, checked against the JWKS Moodle published at registration, and stores the secrets encrypted. It creates the Moodle Connector and, with OAuth, the Moodle login provider.
6. Mark the courses and cohorts you want mirrored as tracked. Cohort membership is mirrored for tracked cohorts only.

**Sync timing and students.** A wizard-created connector syncs every 6 hours (its `sync_interval`, editable in admin). A user's sign-in to Engage also queues a sync of that user's tracked courses, at most once per course every 5 minutes. For an update now, press **Sync now** on the Connector admin page, which queues each tracked course, or run `python service/manage.py engage_sync --once`. The worker runs queued syncs. A student appears in a course space the first time they sign in to Engage, because a membership needs an Engage account; a student enrolled in Moodle who has not signed in yet is not shown there.

The same page offers **Rotate credentials** (a new token and OAuth secret, pushed again; Engage updates in place) and **Disconnect**. Disconnect revokes the token and tells Engage, which turns off this site's Moodle sign-in provider and connector. The registration stays enabled in Engage, so reconnecting needs no new approval. If Engage cannot be reached, the page says so and Engage staff must turn off the sign-in provider and connector there. After a successful notice, pressing **Finish setup** again turns them back on; after a failed one, staff turn them on in Engage. Secrets set by the wizard live in Engage's database, encrypted; a Connector or login provider can still name an environment variable instead, and the variable wins when it is set. A push is accepted only for a Dynamic Registration that staff approved.

**Automation (CLI).** The wizard's steps are also available as scripts, for CI or unattended installs. After approval run `php local/engage/cli/finalize_registration.php --engage-url=https://<engage> --activate`, then `umask 077; php local/engage/cli/provision.php --engage-url=https://<engage> --ip-restriction=<egress ip> [--oauth --provider-id=<id>] > connector.json` (the file holds secrets: `chmod 600` it and delete it once the values are in place; an existing `engage_connector` user the plugin did not create is refused unless you pass `--adopt-existing`). Put the printed web service token in an Engage environment variable (for example `ENGAGE_CONNECTOR_MOODLE_TOKEN`) and create a Connector of kind Moodle in admin that names it in `client_secret_env` and points at the LTI registration. Re-running `provision.php` rotates the secrets, so Engage stops syncing until its environment holds the new values.

**What the connector may read.** The `engage_connector` role holds exactly `webservice/rest:use`, `moodle/course:view`, `moodle/course:enrolreview`, `moodle/user:viewdetails`, `moodle/cohort:view` and `moodle/site:accessallgroups` (plus `moodle/course:viewhiddencourses` with `--hidden-courses`), and the token can call only four functions: `core_course_get_courses_by_field`, `core_enrol_get_enrolled_users`, `core_cohort_search_cohorts` and `core_cohort_get_cohort_members`. It does not hold `moodle/course:managegroups`: group membership and names come from the enrolled-user rows. Restrict the token to Engage's egress address with `--ip-restriction`. A missing capability can make Moodle return an empty or role-less roster without an error, so Engage refuses suspicious rosters instead of removing members; check the connector health after provisioning. Teaching staff are `editingteacher` and `teacher`, learners are `student`; override with `ENGAGE_MOODLE_STAFF_ROLES` and `ENGAGE_MOODLE_LEARNER_ROLES` (comma-separated role shortnames).

**Deep Linking.** Moodle runs "Select content" in a modal iframe, so Engage serves a narrow, token-scoped picker for that case (see Deep Linking above). Moodle ignores per-item window placement, so an activity created this way cannot ask for a new window; set the tool's launch container to "New window" (step 5). Moodle must be able to fetch Engage's `/lti/jwks/` over public HTTPS to accept the picker's response.

**Privacy.** The connector exports Moodle user ids, full names, role shortnames, group names and, for tracked cohorts, cohort membership to Engage. Moodle always returns the full name with enrolled users. Retention and erasure follow the course data operations below and cover cohort memberships. The plugin stores no personal data itself and declares the external transfer in its Moodle privacy provider.

**Local and private-network notes.** moodle-docker serves `http://localhost:<port>`, and Moodle redirects any other host name, so browse and configure `localhost`, not `127.0.0.1`. Moodle blocks requests to private hosts by default (`curlsecurityblockedhosts`, `curlsecurityallowedport`); relax them on a development site only if Moodle must reach a host-side Engage. Moodle 5.1+ serves from `public/`, and a source checkout of 5.x needs `composer install`. Redact or skip `/lti/register/` in reverse-proxy access logs, because the invite and registration token are in the URL. The nightly `.github/workflows/moodle-e2e.yml` shows a working end-to-end setup (`.github/moodle-e2e/`).

### Local Moodle for development

`make moodle-dev` (or `scripts/moodle-dev.sh up`) is the Moodle counterpart of `tutor dev launch` plus the demo course import. It needs only Docker, `uv` and `npm`. It starts Moodle 4.5 in moodle-docker (PostgreSQL) on `http://localhost:8120`, installs `local_oauth2` (pinned) and `local_engage` (bind-mounted read-only, so edits in `moodle-plugin/local_engage/` are live), runs Engage as the Django DEBUG dev server on `http://localhost:8140` (SQLite, plus a sync worker), connects the two through the plugin's "Connect to Engage" wizard (see below), seeds a demo course (`teacher1`, `student1`, `student2`, a group, a cohort) with an "Engage" LTI activity, and syncs it. Log in to Moodle as `student1`, open the course and click "Engage": it opens in a new tab.

```bash
scripts/moodle-dev.sh up [--branch MOODLE_503_STABLE] [--wiring wizard|cli]   # 5.3 uses Moodle port 8121
scripts/moodle-dev.sh status | creds | down | reset      # make moodle-dev-down / moodle-dev-reset
```

- `up` is idempotent: finished steps are skipped, and the first run takes several minutes (clones, install, `npm ci` and a frontend build if `frontend/dist` is missing, Chromium for Playwright). `down` stops the containers and Engage but keeps data. `reset` deletes the containers, volumes and `.moodle-dev/<version>/`.
- Everything generated lives in the gitignored `.moodle-dev/<version>/`. Passwords are random per install in `credentials.env` (mode 600) and the Engage secrets (the secrets key, and in `cli` mode the connector token and OAuth secret) in `engage/engage.env` (mode 600); `scripts/moodle-dev.sh creds` prints the path, never the values.
- Engage must be same-site with Moodle (its launch cookie is `SameSite=Lax` under DEBUG), so both use `localhost`. The Moodle container fetches Engage's `jwks_uri` itself, so a small `socat` sidecar in its network namespace forwards `localhost:8140` to the host. Moodle's curl block list is relaxed on this site only, and Engage's `engage_sessionid` cookie is shared with other Engage dev servers on `localhost`. Only one Engage can use port 8140, so stop one version before starting the other. On Linux Engage binds `0.0.0.0` (override with `ENGAGE_BIND`).
- Wiring (`--wiring wizard`, the default): the script creates a registration invite in Engage and generates `ENGAGE_SECRETS_KEY` (in the mode-600 `engage.env`, never printed), then drives the plugin's Connect page as the Moodle admin in headless Chromium (`scripts/moodle-dev/wizard_connect.mjs`): paste the invite, Connect (Moodle's own Dynamic Registration), Finish setup (which must report "waiting for approval"), approve in Engage, Check again until it shows Connected. The Connector and the "Log in with Moodle" provider come from Moodle's signed push, with their secrets stored encrypted in Engage's database; no CLI provisioning runs. The script also sets the plugin's Engage address to `http://localhost:8140`, because the page accepts a plain-http invite only for an address configured as http. Screenshots of each step go to `.moodle-dev/<version>/artifacts/` (or `WIZARD_SHOT_DIR`).
- `--wiring cli` keeps the old path: Tool URL registration driven headless (`.github/moodle-e2e/register_tool.mjs`), `finalize_registration.php`, `provision.php`, and the connector created from `ENGAGE_CONNECTOR_MOODLE_TOKEN` / `ENGAGE_MOODLE_OAUTH_SECRET` in `engage.env`. Pinned versions are variables at the top of the script.
- The first launch of each Moodle user shows Moodle's OAuth consent screen (Engage binds the LTI user to the Moodle account); the same screen appears the first time "Log in with Moodle" is used.

### Canvas

Canvas has three independent parts. Set up only the ones you need: an LTI 1.3 tool for course launches, a developer key for *Log in with Canvas*, and a connector for roster sync. The parts share only the Canvas site. Engage has not yet been run against a live Canvas instance (see [What is verified](#what-is-verified)).

**1. LTI 1.3 tool.** Use [Dynamic Registration](#lti-advantage-dynamic-registration) where you can. Canvas-specific steps:

- In Engage admin, create the invite. Optionally select the Canvas login provider on it: the registration takes that provider, and Engage uses its kind to recognise the registration as Canvas.
- In Canvas, add an **LTI Key** through its dynamic registration option and paste the registration URL. Menu labels differ between Canvas releases.
- Canvas returns no deployment ID, so add the deployment under **LTI deployments** with the deployment ID that Canvas shows for the tool.
- Set the placement to open in a **new window** (`target="_blank"`), never in a frame. See [Why Engage MUST Open in a New Window](#why-engage-must-open-in-a-new-window-target_blank).

Without Dynamic Registration, create the LTI key by hand in Canvas with the launch URL `<ENGAGE_PUBLIC_BASE_URL>/lti/launch/`, the OIDC login URL `<ENGAGE_PUBLIC_BASE_URL>/lti/login/` and the JWKS URL `<ENGAGE_PUBLIC_BASE_URL>/lti/jwks/`. Then, in Engage admin, create an **LTI registration** with the issuer, client ID, and the authorization, token and JWKS endpoints that Canvas shows for the key, and add its deployment. `platform_family` is read-only and only Dynamic Registration sets it. Engage treats a registration as Canvas when its login provider is Canvas or its issuer is `https://canvas.instructure.com`, so set the login provider on a manual registration.

Both paths need these two custom fields on the tool. `canvas_course_id=$Canvas.course.id` links a launch to its Canvas course; without it the launch works but is not linked to a course. `canvas_user_id=$Canvas.user.id` names the learner who launched, so a Canvas sign-in by anyone else is refused. Without it, the first Canvas sign-in after a launch asks the learner to confirm the link.

**2. Log in with Canvas.**

1. In Engage admin, create a **Login provider** of kind `canvas`. Its *Base URL* is your institution's Canvas URL, not `canvas.instructure.com`, because Engage uses that URL to tell institutions apart. *Client ID* is the developer key's ID, and *Client secret env* names the variable that holds its secret. The provider's UUID is in its admin URL.
2. In Canvas, add a **Developer Key** of type **API Key** with the redirect URI `<ENGAGE_PUBLIC_BASE_URL>/auth/callback/<provider-uuid>/`. Engage builds the callback URL from the host a request arrives on, so reach Engage at the origin in `ENGAGE_PUBLIC_BASE_URL`.
3. Engage requests only the `/auth/userinfo` scope and does not use PKCE. If Canvas enforces scopes on the key, allow that scope. The profile call that fills in name and email is best effort: if it fails, sign-in uses the user ID in the token response.
4. Put the secret in the variable named in step 1 and restart the web service, which reads its environment only at startup.

**3. Canvas connector (roster sync).**

1. Create an access token for a staff user who can read the courses, enrolments and sections of the accounts you sync. Put it in an environment variable and name that variable in *Client secret env*. Engage sends it as a Bearer token.
2. In Engage admin, add a connector of kind **Canvas**. Its *Login provider* is the Canvas provider above, since learners map through it. *Base URL* is the Canvas site and must be `https://` outside `DJANGO_DEBUG`; the same applies to *Internal base URL*, which is optional. *External account ID* is `self` (the default when blank) or your Canvas account ID. Leave *Client ID* blank, because the Canvas connector uses only the token.
3. Run `python service/manage.py engage_sync --discover --connector <connector-uuid>` to list the catalogue, then track courses in the Course admin. A launch also tracks a course when the connector has launch tracking on and an LTI registration.
4. Start the worker and run `engage_doctor` with network checks, as for other connectors.

The connector only reads courses, enrolments and sections. Observer enrolments are skipped, so observers get no course memberships (see [`docs/privacy.md`](docs/privacy.md) §2.2).

**Theme.** The Canvas look applies automatically only when every enabled connector is a Canvas connector. Otherwise it stays neutral unless you set `ENGAGE_THEME_PRESET=canvas`.

#### What is verified

- Automated tests cover Canvas OAuth sign-in and REST sync against `engage.fake_canvas` (service tests and `frontend/e2e/canvas-flow.spec.ts`), Dynamic Registration against a Canvas-shaped fake platform, and the `canvas_course_id` launch claim.
- Not verified: live Canvas. The menu labels, scope behaviour and endpoint values above come from the code and Canvas's documentation. Check them against your Canvas release before you rely on them.

### Attendance Export

`GET /api/v1/events/<event-id>/attendance.csv` (trailing slash optional) streams one row per registration, including cancelled ones. Only global staff, or an active officer of the event's organization, can download it. Anyone else is refused.

For an event in a course space, group space or program space, the header is:

```csv
display_name,lms_username,registration_status,checked_in_at,voided
```

For any other event, the `lms_username` column is omitted:

```csv
display_name,registration_status,checked_in_at,voided
```

- `lms_username` is the LMS username from the connector mirror. Course staff can see it, so treat the file as personal data.
- `checked_in_at` is an ISO 8601 timestamp in the event's time zone, blank when not checked in. `voided` is `true` or `false`.
- Cells that start with `=`, `+`, `-`, `@`, a tab or a carriage return are prefixed with an apostrophe.

`GET /api/v1/courses/<course-id>/attendance-summary/` returns registered and attended counts for each event in the course space. It is open to global staff and officers of the course space. Group and program space events are not included.

---

### Calendar feeds and access logs

Students subscribe with a personal link, `GET /api/v1/me/calendar.ics?token=...`. The token is a bearer credential. My activity shows the link to its owner, resets it, and turns it off with `POST /api/v1/me/calendar-token/revoke/`; the old URL then returns `401`. Google Calendar and Outlook fetch subscribed feeds from their own servers, so they see the token too, and turning the link off stops them.

With `ENGAGE_PUBLIC_CALENDAR=1`, `GET /api/v1/calendar/campus.ics` and `GET /api/v1/calendar/clubs/<slug or id>.ics` serve public events without a sign-in. Drafts, cancelled events, members-only events and events of unlisted clubs never appear there.

Reverse proxies log the full request URL by default, which writes the token into access logs. Redact the query string for Engage. With Caddy, filter `token` out of the log:

```caddyfile
engage.example.edu {
    log {
        output file /var/log/caddy/engage-access.log
        format filter {
            request>uri query {
                replace token REDACTED
            }
            wrap json
        }
    }
    reverse_proxy engage:8000
}
```

With nginx, log the path (`$uri`) instead of the request line, which has no query string:

```nginx
log_format engage_redacted '$remote_addr - [$time_local] "$request_method $uri $server_protocol" '
                           '$status $body_bytes_sent "$http_referer" "$http_user_agent"';
access_log /var/log/nginx/engage-access.log engage_redacted;
```

The nginx format drops query strings from every request, not only the feed. The error log can still show a request line for some errors, so review it too. The Tutor plugin does not change Tutor's Caddy proxy, so a Tutor install needs the same filter added to its Caddy configuration.

## API tokens and webhooks

Staff can let other systems read published campus events and listed clubs, and be told when things change. Both are managed in Django admin under **Integrations**. Neither has a screen in the app.

### API tokens

- **Create:** Integrations → API tokens → Add. The token is shown once, on the page after saving. Engage stores only its SHA-256 digest. A token looks like `eng_` followed by 43 URL-safe characters.
- **Scopes:** `read:events` returns the events an anonymous visitor sees: published, campus-audience events of listed, active clubs. Drafts, events waiting for review, members-only events and cancelled events are not returned. `read:organizations` returns listed, active clubs. There are no write scopes and no attendance export in v1.
- **Fields:** an event carries `id`, `title`, `description`, `category`, `starts_at`, `ends_at`, `timezone`, `location`, `url` (the event's page on the site, empty when the public site address is not set) and `organization` as `{id, name, slug}`. An organization carries `id`, `name`, `slug`, `tagline`, `description`, `category`, `logo_url` and `cover_image_url`. Contact details, member counts, creation and update dates, capacities, RSVP questions, waitlists and check-in codes are never returned to a token. Course spaces are never returned, by either endpoint.
- **Use:** send `Authorization: Bearer eng_…` to `GET /api/v1/events/`, `GET /api/v1/events/<id>/`, `GET /api/v1/organizations/` or `GET /api/v1/organizations/<id>/`. Other routes do not accept the token: they treat the request as anonymous, so a signed-in route answers `403`. A revoked, expired or unknown token gets `401`, and a method or action outside the list above is refused with `403`.
- **Limits:** each token has its own budget, `120/minute` (`api_token`), so one client cannot use up another's. `last_used_at` is updated at most once a minute.
- **Revoke:** select the token and run "Revoke selected tokens". It stops working at once and the revocation is audited. Tokens cannot be deleted, so their history stays.

### Webhooks

- **Create:** Integrations → Webhook endpoints → Add. Enter an `https` URL that resolves only to public addresses. Plain `http`, loopback, private and link-local addresses, and URLs with credentials are refused. The signing secret is shown once, on the page after saving.
- **Delivery:** each event is a `POST` with a JSON body to every active endpoint subscribed to its type. The body is signed, as described below. A `2xx` response is success. Any other response, a timeout, or a redirect is retried with backoff, 30 s, 60 s, 120 s and then 240 s, for five attempts in all. Redirects are not followed, and a request times out after 10 seconds.
- **What is sent:** webhooks cover public clubs and campus events only, the same things an API token can read. An event is sent only when an anonymous visitor can see it: published, for campus, hosted by a listed, active club. Members-only events, unlisted clubs and course spaces are never sent, and neither are the registrations, check-ins and memberships that belong to them. A cancellation is sent for an event that was public before it was cancelled.
- **Auto-disable:** after 10 consecutive deliveries fail for their last time, the endpoint is disabled and the change is audited. Staff re-enable it in admin, which clears the count. A delivery that succeeds resets the count.
- **Headers:**
  - `Engage-Event`: the event type, for example `registration.created`.
  - `Engage-Delivery`: an id that stays the same across retries of one delivery. It is a convenience, and it is not signed. To discard duplicates, deduplicate on the `id` in the signed body: every retry of a delivery sends the same body, so the same `id`.
  - `Engage-Signature`: `t=<unix seconds>,v1=<hex>`, where `v1` is the HMAC-SHA256 of `<t>.<raw body>` keyed with the endpoint's secret. It is made fresh for each attempt.

| Event type | Sent when |
| --- | --- |
| `event.published` | A draft, or an event approved from review, becomes published. |
| `event.updated` | A published event changes its schedule, place or other calendar details. |
| `event.cancelled` | A published event is cancelled. |
| `registration.created` | Someone registers, or joins the waitlist (`data.status` is `registered` or `waitlisted`). |
| `registration.cancelled` | A registration is cancelled by the attendee or by staff. |
| `attendance.recorded` | Someone is checked in, by staff, a pass, or a self check-in, or a voided check-in is restored. |
| `attendance.voided` | A check-in is voided. |
| `membership.changed` | A membership is requested, approved, declined, left, removed or restored, or an officer role changes. |

Payload:

```json
{
  "id": "5f0c2d7e-6b1a-4a57-9d2e-3c1f0a8b9e10",
  "type": "registration.created",
  "created_at": "2026-12-01T10:16:49.123456+00:00",
  "data": {
    "id": "8a1e…",
    "event_id": "3b9d…",
    "user_id": "c4f2…",
    "status": "registered"
  }
}
```

Event deliveries carry `id`, `organization_id`, `title`, `status`, `audience`, `starts_at` and `ends_at`. Registration, attendance and membership deliveries carry ids and status fields only, and never a name or an email. Look up a person through the signed-in API if you need their details.

Not announced in v1: waitlist promotions and seat offers, bulk publishing or cancelling of repeating-event dates, registrations cancelled as a side effect of an event's cancellation or an account erasure (the `event.cancelled` delivery covers the event), memberships created by a bulk space sync, and memberships that account erasure ends (set to "left", or an officer seat cleared).

### Verifying a signature

Verify against the raw request body, before any JSON parsing, using the secret shown when the endpoint was created. The check below also rejects a timestamp more than five minutes from the server's clock.

```python
import hashlib
import hmac
import time

TOLERANCE_SECONDS = 300


def verify_engage_signature(secret: str, header: str, raw_body: bytes) -> bool:
    """Return True when an Engage-Signature header matches the body and is recent."""
    parts = dict(item.split("=", 1) for item in header.split(",") if "=" in item)
    timestamp = parts.get("t", "")
    received = parts.get("v1", "")
    if not timestamp.isdigit() or abs(time.time() - int(timestamp)) > TOLERANCE_SECONDS:
        return False
    expected = hmac.new(
        secret.encode("utf-8"), f"{timestamp}.".encode("utf-8") + raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, received)
```

Reject the request when it returns `False`. Respond with any `2xx` status once the delivery is stored, and do the slow work afterwards, because a slow response is retried.

## Operations & Maintenance Runbook

### Operational Health Diagnostics (`engage_doctor`)

Engage includes an automated diagnostics tool that validates system configuration, secret entropy, database privileges, migrations, and upstream network reachability.

Run the doctor command inside your environment:

```bash
# Docker Compose:
docker compose exec engage python service/manage.py engage_doctor

# Standalone / Tutor:
python service/manage.py engage_doctor
```

#### Diagnostic Checks Performed:
- **Secret Entropy**: Validates `DJANGO_SECRET_KEY` length and ensures default/placeholder secrets are not deployed in production (`DJANGO_DEBUG=0`).
- **Database Least-Privilege**: Verifies database connectivity and queries `pg_roles` to ensure the runtime application role is **not** a PostgreSQL superuser (`rolsuper = False`).
- **Applied Migrations**: Checks Django's migration graph to confirm all database migrations are applied without unmigrated schema drift.
- **Secrets Encryption Key**: Fails unless `ENGAGE_SECRETS_KEY` holds a valid Fernet key. Event check-in and the Moodle connect wizard both need it, and the check reads no database.
- **Public Address**: `ENGAGE_PUBLIC_BASE_URL` must be set and must not be the `http://testserver` placeholder, because Deep Linking launch URLs are built from it. Plain `http://` is a warning outside `DJANGO_DEBUG`.
- **Insecure Local Mode**: Warns when `ENGAGE_INSECURE_LOCAL` is enabled, noting that session, CSRF, and LTI cookies omit `Secure` over plain `http://` and must only be used for local testing.
- **Dynamic Registration**: Warns when `ENGAGE_PUBLIC_BASE_URL` is plain `http://` outside `DJANGO_DEBUG` (registration needs `https`), and whenever `ENGAGE_DR_ALLOW_PRIVATE_HOSTS` is on.
- **LTI Tool Key**: Checks that an active LTI tool signing key exists. Without one, `/lti/jwks/` publishes no keys and Deep Linking returns 503. Fix it with `engage_rotate_tool_key --if-missing`.
- **Static Assets Manifest**: In production, checks that `STATIC_ROOT` exists and contains a valid `staticfiles.json` manifest generated by `collectstatic`.
- **Identity Provider Secrets**: Iterates over all enabled `LoginProvider` instances and validates that their corresponding client secret environment variables are non-empty.
- **LMS Endpoint Reachability**: Probes upstream LMS OpenID Connect JWKS endpoints and OAuth2 token endpoints with a 3-second network timeout.
- **Reverse Proxy SSL Headers**: Checks whether `SECURE_PROXY_SSL_HEADER` is configured when `ENGAGE_TRUST_PROXY=1`; warns when unset, except under `DJANGO_DEBUG=1` with a plain `http://` `ENGAGE_PUBLIC_BASE_URL` where no TLS proxy sits in front of `runserver`.
- **Database cache table**: When `CACHES` is `DatabaseCache`, checks that the cache table exists and fails with a `manage.py createcachetable` hint when it does not. The same check runs in `GET /healthz?detail=1` for staff, which reports `"status": "degraded"` with HTTP 200 and a `cache` block when the table is missing. Plain `GET /healthz` is unchanged.

#### Command Options:
- `--strict`: Exits with return code 1 if any warning is encountered (ideal for CI/CD gates and deployment pipelines). `[INFO]` lines are notes, such as the approximate rate limits on `DatabaseCache`, and never count toward `--strict`.
- `--skip-network`: Bypasses external HTTP reachability probes (useful in air-gapped environments or local container setup).

---

### Periodic Maintenance (`engage_purge_expired`)

Over time, transient records from LTI handshakes, OAuth flows, and event check-ins accumulate. Engage provides a high-throughput, chunked purge command that removes expired records without database table locking.

```bash
# Docker Compose:
docker compose exec engage python service/manage.py engage_purge_expired

# Dry-run mode (audit count without deleting):
docker compose exec engage python service/manage.py engage_purge_expired --dry-run
```

#### Retention & Purge Rules:
- `PendingLaunch`: Purged if expired or consumed > 1 hour ago (excluding active OAuth attempts).
- `OIDCLoginAttempt`: Purged if expired or consumed > 1 hour ago.
- `OAuthAttempt`: Purged if expired or consumed > 1 hour ago.
- `CheckInAttempt`: Purged if the 24-hour rate-limiting window has passed or the associated event has ended.
- `Job` & `OutboundEmail`: Terminal rows (`succeeded`/`failed` jobs after `finished_at`, `sent`/`failed` emails after `updated_at`) are purged after `ENGAGE_SYNC_RETENTION_DAYS` (30 days by default).
- `AuditEvent`: Append-only audit log rows are purged `ENGAGE_AUDIT_RETENTION_DAYS` (730 days by default) after `at`.

All deletions execute in chunked batches (500 records per transaction) to prevent database deadlocks and maintain snappy query performance under load.

#### Automatic & Cron Purge:

When running `engage-worker` (`engage_worker --loop` or `engage_sync --loop`), `engage_purge_expired` runs automatically once every `--purge-interval` seconds (default `3600`, hourly; set `0` to disable). For standalone deployments without the worker loop, schedule the purge command as an hourly cron job:

```cron
0 * * * * cd /opt/engage && docker compose exec -T engage python service/manage.py engage_purge_expired > /var/log/engage_purge.log 2>&1
```

---

### Course Data Operations

These steps set up one LMS connection and keep its sync worker running. The data handling is described in [`docs/privacy.md`](docs/privacy.md). Use `docker compose exec engage` in front of the commands on Docker Compose, as in the rest of this runbook.

#### Connector Setup

1. **Confirm the login provider.** Account links are made through the connector's *Login provider*, which must be the provider that signs learners in to that LMS: the Open edX provider for Open edX, the Moodle provider that the Connect wizard creates for Moodle, or the Canvas provider in [Canvas](#canvas). A connector without a login provider links learners through the LTI identity of its registration.
2. **Choose the secret's environment variable.** Set *Client secret env* to an uppercase name such as `ENGAGE_CONNECTOR_OPENEDX_SECRET`, the name Tutor uses, or `ENGAGE_CONNECTOR_CANVAS_TOKEN`. Names may contain only uppercase letters, digits and underscores. Names starting with `DJANGO_`, `DATABASE_`, `POSTGRES_`, `AWS_` or `SECRET_KEY` are refused. Put the secret in the environment of the web service and of the worker.
3. **Create the LMS account and credential.** For Open edX, the Tutor LMS init task creates the user with `manage_user engage_connector ... --staff --unusable-password`, then a client-credentials application owned by that user. Run init again after any change to the connector secret. For Moodle, the Connect wizard creates the `engage_connector` user, role and web service token. For Canvas, create an access token for a staff user who can read the courses, enrolments and sections you sync, and put it in the variable from step 2 (see [Canvas](#canvas)).
4. **Add the connector.** In the Connectors admin, add a connector with: kind Open edX, Moodle, Canvas or LTI Advantage (NRPS), the login provider from step 1, the LTI registration if the LMS launches Engage (launch tracking needs it), the public LMS base URL, an internal base URL if Engage reaches the LMS at a different address (every request then uses it), the client ID, the client secret environment variable, and the sync settings. A new connector is enabled, syncs every 6 hours, and has all four switches on. The connector UUID is in the URL of its admin page. The Moodle Connect wizard creates its connector itself, so skip this step for Moodle.
5. **Discover the catalogue (optional).** Run `python service/manage.py engage_sync --discover --connector <connector-uuid>`. This lists every course in the LMS catalogue in the Course admin, with its title, short code and start and end dates, all untracked. It reads no enrolments.
6. **Track courses.** Set *Tracked* on a course in the Course admin, which queues a manual sync. Alternatively, an LTI launch of the course tracks it when the connector has launch tracking on and an LTI registration.
7. **Start the worker**, then run `python service/manage.py engage_doctor` with network checks. Each connector line should report a secret found, an upstream probe passed and a healthy queue.

#### Running the Worker & Sync

```bash
# Enqueue due course syncs, drain Sync, AGS, Job, and Email queues once, then exit
python service/manage.py engage_worker --once

# Unified worker: poll all queues every 30s and purge expired rows every 3600s
python service/manage.py engage_worker --loop --interval 30 --purge-interval 3600

# Legacy alias (supports --course, --discover, --allow-shrink, plus unified --once / --loop)
python service/manage.py engage_sync --once

# Sync one course now, in the foreground (exits non-zero on failure)
python service/manage.py engage_sync --course <course-uuid>

# Accept a roster that shrank sharply (valid only with --course)
python service/manage.py engage_sync --course <course-uuid> --allow-shrink

# Refresh the catalogue of one connector
python service/manage.py engage_sync --discover --connector <connector-uuid>
```

- `--interval` (seconds) and `--purge-interval` (seconds, `0` disables) apply only to `--loop`.
- `--allow-shrink` is read only with `--course`. `--once` and `--loop` never bypass the guard.
- **Shrink guard:** a sync fails with `suspicious_shrink` when a course has at least 20 active enrolments and the new roster has fewer than half of them. Check the LMS first. A shrink failure is not retried. Re-run with `--course <uuid> --allow-shrink` only when the change is real.
- **Empty-roster guard:** a sync fails with `suspicious_empty` when the roster response is empty while the course has active enrolments, or when a group that had members resolves to none. Check the LMS first. It is not retried either, and `--allow-shrink` bypasses it.
- **Size cap:** a roster larger than `ENGAGE_SYNC_MAX_ENROLLMENTS` (50000 by default) fails with `too_large` and is not retried. Raising the cap is the only way to sync such a course.
- **Other errors** are retried after a delay of 2 to the power of the attempt number, in minutes, capped at 360. The job fails after five attempts.
- **Worker placement:** Docker Compose (`compose.yml` / `compose.dev.yml`) runs `engage-worker` (`engage_worker --loop --interval ${ENGAGE_WORKER_INTERVAL:-30}`), and Tutor runs `engage-worker` controlled by `ENGAGE_SYNC_ENABLED` (true by default) and `ENGAGE_WORKER_INTERVAL` (30 by default). Standalone installs should run `engage_worker --loop` as a managed long-running process or container.

#### Deleting Mirror Data

```bash
# Preview a decommission: count the rows that would be removed
python service/manage.py engage_connector_purge <connector-id> --dry-run

# Preview the erasure of one LMS account (numeric LMS account ID, not username)
python service/manage.py engage_forget_lms_user <connector-id> <external-user-id> --dry-run
```

Drop `--dry-run` to run either command.

**`engage_connector_purge <connector-id>`** is for decommissioning an LMS.

- It refuses to run while any job of the connector is running.
- It sets the connector to disabled. The connector row is kept.
- It deletes the connector's courses, course groups, group memberships, enrolments, external user rows and sync jobs.
- It archives the connector's course and group spaces. A program space is archived when the program has no courses left. If the program still has courses from another connector, its space is reconciled instead.
- It keeps the connector row, every space (archived), memberships, events, registrations, attendance and Engage accounts.

**`engage_forget_lms_user <connector-id> <external-user-id>`** is for an erasure request or a retired LMS account.

- `external-user-id` is the numeric LMS account ID, shown as *External user id* in the External users admin. The username does not work here.
- It deletes that external user row, its enrolments and its group memberships.
- It sets sync-created memberships in the connector's spaces to `REMOVED`. Manual memberships are not touched.
- It keeps the Engage account, its login link, registrations and attendance.
- **It does not last.** If the person is still enrolled on the LMS, the next sync recreates the rows and restores the `REMOVED` memberships to active. Remove the enrolment or retire the LMS account before you run this command.

External user rows cannot be deleted in the admin, so `engage_forget_lms_user` is the path for erasing mirror rows. To erase an Engage user account, users can download their data (`GET /api/v1/me/export/`) and delete their account (`POST /api/v1/me/delete/`) under `/me/settings`, or staff can run `python service/manage.py engage_erase_user (--email <addr> | --user-id <uuid>) --yes` (or the "Erase selected users (anonymize)" action in Django admin). Erasure tombstones the `User` as `"Former member"`, removes auth links/sessions/tokens/outbound emails, unlinks `ExternalUser`, and keeps memberships, registrations, attendance, and audit entries intact for institutional history.

#### Retention

The connector rules run inside `engage_purge_expired`, which `engage-worker` invokes automatically every hour (or via the cron entry in [Periodic Maintenance](#periodic-maintenance-engage_purge_expired) for standalone installs):

```cron
0 * * * * cd /opt/engage && docker compose exec -T engage python service/manage.py engage_purge_expired > /var/log/engage_purge.log 2>&1
```

The rules for connector data are:

- Inactive enrolments are deleted `ENGAGE_SYNC_RETENTION_DAYS` (30) days after `ended_at`. Their group memberships go with them.
- External users with no enrolment and no linked account are deleted 30 days after `last_seen_at`.
- External users with no enrolment and a linked account have their `username` cleared after 30 days. The row keeps its numeric ID and link.
- An archived course's mirror row, with its enrolments, groups and sync jobs, is deleted 30 days after the course was last updated. Its course space stays, archived.
- Finished sync jobs are deleted 30 days after `finished_at`.
- Deep Linking sessions are deleted one day after they expire.

Not covered by any rule:

- Enrolments in a course that is no longer tracked, or under a disabled connector. No sync runs for them, so they stay active.
- Catalogue rows that were never tracked, and any course that is not archived but no longer tracked.
- The connector row itself.

Use `engage_connector_purge` or `engage_forget_lms_user` to remove this data. There is no per-course purge command.

#### Connector Credential

The bullets describe the Open edX credential. For Moodle and Canvas, see [Moodle](#moodle) and [Canvas](#canvas).

- The connector authenticates to the LMS as a **global staff** user (`engage_connector`, created with `--staff` and an unusable password). The adapter's notes say the learner enrolment endpoint requires global staff status. The implementation plan adds that Open edX has no course-scoped roster permission. That LMS code is not in this repository, so the claim could not be checked here. Either way, the credential can read the roster of any course on the LMS, not only the courses you track.
- The client secret is held only in the environment variable named by *Client secret env*. The database stores that name, not the secret.
- Tutor keeps the secret in its configuration as `ENGAGE_CONNECTOR_CLIENT_SECRET` and renders it into the LMS init script. Treat the Tutor configuration and the rendered scripts as sensitive, and rotate the secret if either is shared.
- To rotate, run `tutor config save --set ENGAGE_CONNECTOR_CLIENT_SECRET=<new-secret>`, then `tutor local do init`. The LMS application is created with `update=True`, so init updates its secret. Then restart the web service and the worker, because each reads its environment only at startup.
- `engage_doctor` warns when the connector's client ID is the same as the login provider's client ID. Use separate credentials.

---

### Upgrade Policy from v0.1

From version `0.1.0` onward, Engage enforces strict upgrade stability guarantees:

- **Semantic Versioning (SemVer 2.0.0)**:
  - **Patch releases (0.1.x)**: Backwards-compatible bug fixes, security patches, and performance optimizations.
  - **Minor releases (0.x.0)**: New features, schema migrations, and additive capabilities. No breaking schema changes.
- **Non-Destructive Migrations**: All schema modifications are backwards-compatible and non-destructive. Installs do **not** require resetting data.
- **Immutable Install Identifiers**: Core platform identifiers—including `ENGAGE_LTI_CLIENT_ID`, `ENGAGE_LTI_PASSPORT_ID`, and OAuth2 credentials—are frozen upon initial creation and preserved across upgrades.
- **Session & CSRF Cookie Names**: Engage sets `SESSION_COOKIE_NAME = "engage_sessionid"` and `CSRF_COOKIE_NAME = "engage_csrftoken"` (instead of Django's default `sessionid` and `csrftoken`) so an LMS on a parent domain (such as Open edX Tutor) never collides with Engage cookies. Upgrading from an installation that previously used Django defaults invalidates active browser sessions once; users simply sign in again.
- **Post-Upgrade Verification**: Every upgrade procedure should conclude with running `python service/manage.py engage_doctor --strict`.

#### Standard Upgrade Procedure (Docker Compose)

```bash
# 1. Back up database before upgrading
docker compose exec -T postgres pg_dump -U engage_admin -Fc engage > engage_pre_upgrade.dump

# 2. Rebuild local image (default compose.yml uses ENGAGE_IMAGE:-engage:local)
docker compose build engage engage-init
# Or, when using published registry images (for example ENGAGE_IMAGE=ghcr.io/danyal-faheem/engage:<version>):
# docker compose pull engage engage-init

# 3. Apply schema migrations via the idempotent init runner
#    Before this step, set ENGAGE_PUBLIC_BASE_URL and ENGAGE_SECRETS_KEY in .env (see Environment
#    Setup). engage-init fails in engage_doctor until both are set.
docker compose run --rm engage-init

# 4. Restart web service with zero-downtime recreation
docker compose up -d engage

# 5. Verify system health
docker compose exec engage python service/manage.py engage_doctor --strict
```

---

### Backup & Disaster Recovery

> **Also back up `ENGAGE_SECRETS_KEY`** (all keys in the list) with your other secrets, separately from the database dump. Stored connector secrets and event check-in PINs are unreadable without it. To rotate: put the new key first, keep the old one in the list, run `manage.py engage_reencrypt_secrets` (add `--dry-run` to check first), then drop the old key.

#### Database Backup (`pg_dump`)

Execute a consistent PostgreSQL binary backup using the admin credentials:

```bash
docker compose exec -T postgres pg_dump -U engage_admin -Fc engage > "engage_backup_$(date +%Y%m%d_%H%M%S).dump"
```

#### Database Restoration (`pg_restore`)

To restore from a backup onto an existing database (where `engage_app` already exists):

```bash
# 1. Ensure postgres is running
docker compose up -d postgres

# 2. Restore schema and data cleanly
docker compose exec -T postgres pg_restore \
  -U engage_admin \
  -d engage \
  --clean \
  --if-exists < engage_backup.dump

# 3. Re-run init to ensure roles and migrations are aligned
docker compose run --rm engage-init
```

If restoring onto a brand-new empty Postgres volume (before `engage-init` has created `engage_app`), either create `engage_app` first (for example via `docker compose run --rm engage-init` or `service/scripts/ensure_db_role.py`) or pass `--no-owner --no-acl` to `pg_restore` before running `engage-init`.

#### Media & File Assets

Officers can upload a club logo and cover image. The uploads are re-encoded to WebP (PNG if the Pillow build cannot write WebP), so the files are not the originals and carry no EXIF or other metadata. They are referenced from the database, so **back them up with the database dump**; a restored database without its media files shows broken images.

- **Compose:** the `engage-media` named volume, mounted at `/app/media`. Back it up with `docker run --rm -v engage_engage-media:/media -v "$PWD":/backup alpine tar -czf /backup/engage-media.tgz -C /media .`, or with whatever volume backup tool you use. The volume name has the Compose project prefix (`engage_` by default).
- **Tutor:** the `data/engage-media` directory under the Tutor data root (`tutor config printroot`, then `data/`). Copy it with the `data/engage-postgres` directory.
- **S3 (`ENGAGE_MEDIA_BACKEND=s3`):** back up the bucket's `media/` prefix. Files are public-read by URL, so the bucket policy must allow `s3:GetObject` on that prefix.

Files are written by the web service and deleted by the purge job (`engage_purge_expired`, which runs in the worker). Both need write access to the directory. Images that no club uses are deleted 30 days after they were replaced or, if never used, 30 days after upload.

---

## Development & Testing

Engage uses modern development tooling managed via `uv`:

```bash
# Synchronize Python dependencies
make sync

# Run Django system checks
make check

# Run full backend test suite (SQLite)
make test

# Run PostgreSQL-specific concurrency and row-lock tests
DATABASE_URL="postgresql://postgres:postgres@localhost:5433/engage" make test-postgres

# Run backend Ruff linting and formatting
make lint
make format

# Run Mypy strict type checking
make typecheck

# Run frontend Biome linting, formatting, and TypeScript check
make frontend-qa

# Run the Playwright end-to-end suite in Chromium, Firefox and WebKit (CI runs Chromium, Firefox and WebKit)
# (starts the backend with the four test flags ENGAGE_TEST_FAKE_OAUTH=1, ENGAGE_TEST_FAKE_LMS=1,
# ENGAGE_TEST_FAKE_CANVAS=1 and ENGAGE_TEST_FAKE_SSO=1, plus DJANGO_DEBUG=1 only)
# Ports 5173 (frontend) and 8002 (backend, ENGAGE_BACKEND_PORT) must be free; no server is reused.
make frontend-e2e

# Run one browser only
make frontend-e2e E2E_ARGS="--project=chromium"

# Run complete full-stack QA verification
make qa
```

### Fake LMS and fake Canvas for manual testing

The four `ENGAGE_TEST_FAKE_*` flags are test-only and need `DJANGO_DEBUG=1`: `_OAUTH` (a fake OAuth2
provider), `_LMS` (a test LTI 1.3 platform that launches Engage with signed id_tokens), `_CANVAS`
(fake Canvas OAuth and REST API) and `_SSO` (a fake OIDC and SAML identity provider). The
`engage_fake_canvas_*` commands exist only when `ENGAGE_TEST_FAKE_CANVAS=1` is set.

Shell 1 starts the backend on port 8002, with a throwaway base directory that holds the SQLite
database:

```bash
export ENGAGE_BASE_DIR="$(mktemp -d)" DJANGO_DEBUG=1 DJANGO_SECRET_KEY=local-development-only
export ENGAGE_TEST_FAKE_OAUTH=1 ENGAGE_TEST_FAKE_LMS=1 ENGAGE_TEST_FAKE_CANVAS=1 ENGAGE_TEST_FAKE_SSO=1
uv run --package engage-service python service/manage.py migrate
uv run --package engage-service python service/manage.py runserver 127.0.0.1:8002
```

Shell 2 must use the same `ENGAGE_BASE_DIR` (run `echo $ENGAGE_BASE_DIR` in shell 1) and the same
flags, because the commands write to the database that the server reads. Then configure the fake
Canvas connector and track course `101`:

```bash
uv run --package engage-service python service/manage.py engage_seed_fake_canvas
```

The seed checks the backend before it writes anything. If the server is not running, it exits with
`start the dev server first: ...` and leaves the database unchanged. Browser sign-in also needs the
frontend on port 5173 (`cd frontend && npm run dev`).

To test a membership change, enrol or remove a fixture user with `engage_fake_canvas_enrol`, then
run `engage_sync --course <course-uuid>` again (see [Running the Worker & Sync](#running-the-worker--sync)).
Course and user IDs are the fixture values in `service/src/engage/fake_canvas/views.py`:

```bash
uv run --package engage-service python service/manage.py engage_fake_canvas_enrol --course 102 --user 2006 --role ta --section 503
uv run --package engage-service python service/manage.py engage_fake_canvas_enrol --course 101 --user 2001 --remove
```

---

## License

Engage is open-source software licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0)**. See [LICENSE](LICENSE) for the full license text.

The Moodle companion plugin in `moodle-plugin/local_engage/` is a separate program licensed under the **GNU General Public License v3.0 or later** (see its own `LICENSE`), because Moodle requires GPL for plugins that implement its interfaces. It communicates with Engage only over HTTP and LTI and shares no code with the service.
