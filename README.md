# Engage

Engage is an open-source ([AGPL-3.0](LICENSE)), self-hosted campus engagement platform designed for modern higher education institutions and learning communities. It unifies student organizations, clubs, audited memberships, event programming, capacity-locked RSVPs, and check-in attendance tracking.

Engage bridges traditional residential campus life and online learning ecosystems through deep **LTI 1.3** and **OAuth 2.0** integration with Learning Management Systems (starting with **Open edX**, with Moodle and Canvas sequenced next). Every LTI launch cryptographically binds to the user's LMS account, providing frictionless single sign-on while preserving top-level web security and mobile responsiveness.

Engage is built as a single-institution, API-first architecture featuring a high-performance **React 19 + TypeScript + Tailwind CSS** single-page application served over an authenticated **Python 3.11 / Django 5.2 REST Framework** backend.

---

## Architecture & Product Scope

Engage adheres to strict architectural boundaries designed for institution-grade reliability, compliance, and maintainability:

- **Single Institution per Installation**: Engage is not a multi-tenant SaaS. Each college or university hosts its own isolated instance and database, retaining total sovereignty over student records, FERPA directory compliance, and data residency.
- **Unified Identity Lifecycle**: Standalone web logins authenticate directly against the institution's LMS or upstream identity provider via OAuth 2.0. When an instructor or student launches Engage from an LMS course over LTI 1.3, the platform binds the launch subject `(registration, sub)` to their authenticated account.
- **Course-Aware Spaces & Residential Clubs**: Campus organizations can exist as independent student life clubs or bind dynamically to academic course contexts, cohorts, and learning spaces.
- **Audited Membership & Capacity Locking**: Membership rosters maintain granular officer roles (`owner`, `officer`, `member`), approval workflows, and audit histories. Event capacity changes use strict pessimistic row locks (`SELECT FOR UPDATE`) inside atomic database transactions to eliminate race conditions and overbooking.
- **Hardware-Free Attendance & Check-In**: Supports walk-in attendance, roster RSVPs, rotating event PINs with constant-time verification (`secrets.compare_digest`), rate-limited check-in attempts (10/min), and personalized iCalendar (`.ics`) subscription feeds.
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
# Install plugin from PyPI or local package
pip install tutor-contrib-engage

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

#### Importing the Showcase Demo Course

Engage includes an automated demo course (`course-v1:Engage+ENG101+Demo`) demonstrating courseware LTI integration, club widgets, and event discovery.

Run the import command targeting your environment:

```bash
# For development (engage.local.openedx.io:8010):
tutor engage import-demo-course --env dev

# For local production (configured ENGAGE_HOST with Caddy TLS):
tutor engage import-demo-course --env local
```

The import command dynamically unpacks the course archive in memory, templates the LTI launch and OIDC URLs using the active `ENGAGE_HOST` and scheme, streams the tar archive into the CMS modulestore without temporary files, publishes the LTI consumer blocks, and auto-enrolls default student and admin users.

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

#### Service Boot & Idempotent Initialization

Build the container image and execute the initialization container before launching the web service:

```bash
# 1. Build the production multi-stage image
docker compose build

# 2. Run the idempotent database bootstrap job
docker compose run --rm engage-init

# 3. Launch the web service daemon
docker compose up -d engage

# 4. Follow application logs
docker compose logs -f engage
```

The `engage-init` task runs idempotently on every deployment:
1. Executes `service/scripts/ensure_db_role.py` via `DATABASE_ADMIN_URL` to create the database and non-superuser role (`ENGAGE_DB_USER`) with least privilege.
2. Applies pending schema migrations (`manage.py migrate --noinput`).
3. Purges stale transient records (`manage.py engage_purge_expired`).
4. Executes the diagnostic doctor (`manage.py engage_doctor`) to verify configuration integrity before traffic is admitted.

#### Network & Security Isolation

- **Private Database Network**: PostgreSQL is attached exclusively to the internal Compose network. Port 5432 is **not** exposed to the host network.
- **Least-Privilege Database Role**: The runtime web service operates strictly as `ENGAGE_DB_USER` (`engage_app`), which lacks `SUPERUSER`, `CREATEDB`, or `CREATEROLE` permissions.
- **Non-Root Container**: The application runs as unprivileged user `engage` (UID 1000) inside the container.
- **Healthcheck Probes**: Built-in Docker `HEALTHCHECK` continually verifies `/healthz` HTTP 200 responses with automatic container restart upon prolonged failure.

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

# 2. Install the Engage service package (or wheel)
pip install --upgrade pip setuptools wheel
pip install ./service  # or: pip install engage-service

# 3. Provision database and application role
export DATABASE_ADMIN_URL="postgresql://postgres:admin_password@db.institution.edu:5432/postgres"
export DATABASE_URL="postgresql://engage_app:app_password@db.institution.edu:5432/engage"
python service/scripts/ensure_db_role.py

# 4. Set required environment variables
export DJANGO_SECRET_KEY="generate-a-strong-random-production-secret"
export DJANGO_DEBUG="0"
export APP_PUBLIC_HOSTS="engage.institution.edu"
export CSRF_TRUSTED_ORIGINS="https://engage.institution.edu"
export ENGAGE_TRUST_PROXY="1"

# 5. Apply database migrations
python service/manage.py migrate --noinput

# 6. Collect static assets
python service/manage.py collectstatic --noinput

# 7. Run diagnostic doctor
python service/manage.py engage_doctor --strict

# 8. Launch Gunicorn WSGI server
gunicorn \
  --bind 0.0.0.0:8000 \
  --workers 3 \
  --timeout 30 \
  --graceful-timeout 30 \
  --worker-tmp-dir /dev/shm \
  --access-logfile - \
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
| `ENGAGE_TRUST_PROXY`| Boolean | `0` | Set to `1` when deployed behind a TLS-terminating reverse proxy (Caddy, Nginx, ALB). Configures `SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')`. |
| `ENGAGE_ALLOW_INSECURE_DEV` | Boolean | `0` | Dev-only safety latch. Allows built-in placeholder secrets only when paired with `DJANGO_DEBUG=1`. Strictly blocked in production. |
| `ENGAGE_BASE_DIR` | Path | Auto-detected | Base directory path for filesystem paths and static assets. |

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

Login providers configured via the Django admin or initialization scripts read their client secrets dynamically from environment variables matching `LoginProvider.client_secret_env`.

| Variable | Type | Description |
|---|---|---|
| `ENGAGE_OAUTH_OPENEDX_SECRET` | String | OAuth 2.0 client secret for Open edX LMS single sign-on. |
| `ENGAGE_GOOGLE_CLIENT_ID` | String | Google OAuth 2.0 Client ID for campus Google Workspace login. |
| `ENGAGE_GOOGLE_CLIENT_SECRET` | String | Google OAuth 2.0 Client Secret. |
| `ENGAGE_MICROSOFT_CLIENT_ID` | String | Microsoft Entra ID (Azure AD) Application Client ID. |
| `ENGAGE_MICROSOFT_CLIENT_SECRET` | String | Microsoft Entra ID Application Client Secret. |
| `ENGAGE_GITHUB_CLIENT_ID` | String | GitHub OAuth Application Client ID. |
| `ENGAGE_GITHUB_CLIENT_SECRET` | String | GitHub OAuth Application Client Secret. |

### Storage & Static Assets

| Variable | Type | Default | Description |
|---|---|---|---|
| `STATIC_STORAGE_BACKEND` | String | `whitenoise` | Storage engine for static files: `whitenoise` (compressed manifest), `s3` (AWS S3 storage), or `reverse_proxy`. |
| `AWS_ACCESS_KEY_ID` | String | `""` | AWS IAM access key ID (when `STATIC_STORAGE_BACKEND=s3`). |
| `AWS_SECRET_ACCESS_KEY` | String | `""` | AWS IAM secret access key. |
| `AWS_STORAGE_BUCKET_NAME`| String | `""` | Target AWS S3 bucket name. |
| `AWS_S3_REGION_NAME` | String | `""` | AWS region name (e.g. `us-east-1`). |
| `AWS_S3_ENDPOINT_URL` | String | `""` | Custom S3 endpoint URL for S3-compatible object stores (MinIO, Cloudflare R2, Ceph). |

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
│ Engage authenticates users via OAuth2 against Open edX, Google, Microsoft,  │
│ or GitHub. All compliant Identity Providers emit `X-Frame-Options: DENY`    │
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
   When an unauthenticated user accesses Engage, the platform redirects them to the paired OAuth 2.0 identity provider (e.g., the Open edX LMS `/oauth2/authorize/` endpoint, Google, or Microsoft Entra ID). Every modern Identity Provider emits `X-Frame-Options: DENY` (or `SAMEORIGIN`) and CSP `frame-ancestors 'none'` to protect user credentials against clickjacking. Browsers will refuse to load the login page inside an iframe, producing an unusable blank frame.

3. **Responsive UI & Mobile Usability**:
   Engage features rich, full-screen campus dashboards, interactive modals, gesture-driven drawer navigation, and accessible data tables. Confining the interface to an embedded courseware iframe produces severe letterboxing, double scrollbars, broken viewport units (`100vh`), and unusable mobile experiences.

### Framing Detection & Safe Degradation

While Engage strictly sets `X-Frame-Options: DENY` on all standard application views and restricts LTI endpoints to verified LMS origins (`Content-Security-Policy: frame-ancestors <lms-hosts>`), course authors occasionally misconfigure LTI blocks to render inline.

To protect user experience and prevent silent authentication failure, Engage implements automated framing detection in `engage.lti.views.launch_view`:

1. **Presentation Target Inspection**: During the LTI 1.3 launch handshake, Engage parses the `https://purl.imsglobal.org/spec/lti/claim/launch_presentation` claim for `document_target`.
2. **Direct Redirect for Top-Level Launches**: If `document_target == "window"`, the backend immediately issues an HTTP 303 See Other redirect to the destination URL.
3. **Graceful Landing Card for Inline Iframes**: If the LMS forces inline presentation (`document_target != "window"`), Engage renders an accessible, high-contrast intermediate launch card (`lti/launch_landing.html`) with an explicit **"Open Engage in a new window"** button.
4. **Cryptographic Correlation Binding**: The button link incorporates a single-use cryptographically random correlation token (`?c={correlation}`). When opened in a new tab, Engage validates this token against the browser's correlation cookie before consuming the pending launch, preventing token replay, CSRF, and launch hijacking.

---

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
- **Static Assets Manifest**: In production, checks that `STATIC_ROOT` exists and contains a valid `staticfiles.json` manifest generated by `collectstatic`.
- **Identity Provider Secrets**: Iterates over all enabled `LoginProvider` instances and validates that their corresponding client secret environment variables are non-empty.
- **LMS Endpoint Reachability**: Probes upstream LMS OpenID Connect JWKS endpoints and OAuth2 token endpoints with a 3-second network timeout.
- **Reverse Proxy SSL Headers**: Checks that `SECURE_PROXY_SSL_HEADER` is active when `ENGAGE_TRUST_PROXY=1`.

#### Command Options:
- `--strict`: Exits with return code 1 if any warning is encountered (ideal for CI/CD gates and deployment pipelines).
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

All deletions execute in chunked batches (500 records per transaction) to prevent database deadlocks and maintain snappy query performance under load.

#### Recommended Cron Configuration:

Schedule the purge command as an hourly cron job on your host or container scheduler:

```cron
0 * * * * cd /opt/engage && docker compose exec -T engage python service/manage.py engage_purge_expired > /var/log/engage_purge.log 2>&1
```

---

### Upgrade Policy from v0.1

From version `0.1.0` onward, Engage enforces strict upgrade stability guarantees:

- **Semantic Versioning (SemVer 2.0.0)**:
  - **Patch releases (0.1.x)**: Backwards-compatible bug fixes, security patches, and performance optimizations.
  - **Minor releases (0.x.0)**: New features, schema migrations, and additive capabilities. No breaking schema changes.
- **Non-Destructive Migrations**: All schema modifications are backwards-compatible and non-destructive. Installs do **not** require resetting data.
- **Immutable Install Identifiers**: Core platform identifiers—including `ENGAGE_LTI_CLIENT_ID`, `ENGAGE_LTI_PASSPORT_ID`, and OAuth2 credentials—are frozen upon initial creation and preserved across upgrades.
- **Post-Upgrade Verification**: Every upgrade procedure should conclude with running `python service/manage.py engage_doctor --strict`.

#### Standard Upgrade Procedure (Docker Compose)

```bash
# 1. Back up database before upgrading
docker compose exec -T postgres pg_dump -U engage_admin -Fc engage > engage_pre_upgrade.dump

# 2. Pull new container images
docker compose pull engage engage-init

# 3. Apply schema migrations via the idempotent init runner
docker compose run --rm engage-init

# 4. Restart web service with zero-downtime recreation
docker compose up -d engage

# 5. Verify system health
docker compose exec engage python service/manage.py engage_doctor --strict
```

---

### Backup & Disaster Recovery

#### Database Backup (`pg_dump`)

Execute a consistent PostgreSQL binary backup using the admin credentials:

```bash
docker compose exec -T postgres pg_dump -U engage_admin -Fc engage > "engage_backup_$(date +%Y%m%d_%H%M%S).dump"
```

#### Database Restoration (`pg_restore`)

To restore from a backup onto a clean or existing database:

```bash
# 1. Ensure postgres is running
docker compose up -d postgres

# 2. Restore schema and data cleanly
docker compose exec -T postgres pg_restore \
  -U engage_admin \
  -d engage \
  --clean \
  --if-exists \
  < engage_backup.dump

# 3. Re-run init to ensure roles and migrations are aligned
docker compose run --rm engage-init
```

#### Media & File Assets

If using local file storage for uploaded club avatars or banners, back up the persistent media volume. If using S3 (`STATIC_STORAGE_BACKEND=s3`), configure AWS S3 versioning and cross-region replication for disaster resilience.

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

# Run Playwright end-to-end integration suite
make frontend-e2e

# Run complete full-stack QA verification
make qa
```

---

## License

Engage is open-source software licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0)**. See [LICENSE](LICENSE) for the full license text.
