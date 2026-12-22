# Configuration Reference

Settings are read from environment variables. Test-only switches (`ENGAGE_TEST_FAKE_*`) and the Tutor plugin's own variables are not listed here; see [development](development.md) and the [Tutor guide](install/open-edx-tutor.md).

## Core & Security

| Variable | Type | Default | Description |
|---|---|---|---|
| `DJANGO_SECRET_KEY` | String | *Required in Prod* | High-entropy cryptographic secret for signing cookies, CSRF tokens, and session data. Rejects default/insecure values when `DJANGO_DEBUG=0`. |
| `DJANGO_DEBUG` | Boolean | `0` | Debug mode. Must be `0` or `False` in production. Enables detailed error traces and dev secret fallbacks when `1`. |
| `DATABASE_URL` | String | *Required in Prod* | PostgreSQL connection string (`postgresql://user:pass@host:port/dbname`). Required when `DJANGO_DEBUG=0`. |
| `DATABASE_ADMIN_URL`| String | `""` | Superuser connection string used by `ensure_db_role.py` during initialization to create the application database and role. It must name the same database as `DATABASE_URL`; the script creates that database if it is missing. |
| `APP_PUBLIC_HOSTS` | Comma-list | `localhost,127.0.0.1` | Allowed HTTP Host headers (`ALLOWED_HOSTS`). Validates request authority against host poisoning. |
| `CSRF_TRUSTED_ORIGINS` | Comma-list | Auto-derived | Origins permitted to perform POST/PUT requests (e.g. `https://engage.institution.edu`). Automatically derived from `APP_PUBLIC_HOSTS` if omitted. |
| `ENGAGE_TRUST_PROXY`| Boolean | `0` | Set to `1` when deployed behind a TLS-terminating reverse proxy (Caddy, Nginx, ALB). Configures `SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')`. `compose.yml` defaults this to `${ENGAGE_TRUST_PROXY:-1}`; set `ENGAGE_TRUST_PROXY=0` when exposing Compose directly on plain HTTP without a reverse proxy. |
| `ENGAGE_TRUSTED_PROXY_COUNT` | Integer | `1` | Number of reverse proxies that append to `X-Forwarded-For`; must be at least `1`, validated at startup. Used only when `ENGAGE_TRUST_PROXY=1`: the client address is the entry this many places from the right. If the header has fewer entries than this count, the connection address (`REMOTE_ADDR`) is used instead. API throttles and auth rate limits use the same client resolution, so both identify a client the same way. DRF `NUM_PROXIES` is not used for this. |
| `ENGAGE_ALLOW_INSECURE_DEV` | Boolean | `0` | Dev-only safety latch. Allows built-in placeholder secrets only when paired with `DJANGO_DEBUG=1`. Strictly blocked in production. |
| `ENGAGE_DEMO_MODE` | Boolean | `0` | Local trial only. Adds one-click sign-in as the seeded demo people, without a password, and enables `engage_seed_showcase`. Refused at startup unless `DJANGO_DEBUG=1`. `compose.demo.yml` sets it; see [Try it in one command](install/demo.md). |
| `ENGAGE_INSECURE_LOCAL` | Boolean | `0` | Development/local-only flag letting session, CSRF, and LTI correlation cookies omit `Secure` over plain `http://` when `DJANGO_DEBUG=0` (for example, plain-HTTP local Tutor). Also adds `http://` entries to auto-generated `CSRF_TRUSTED_ORIGINS` and drops LTI correlation cookies from `SameSite=None` to `SameSite=Lax` (requiring LMS and Engage to be same-site). Refused at startup if `ENGAGE_PUBLIC_BASE_URL` uses `https://`, or if its host is not loopback, private or link-local, `localhost`, `*.localhost`, `*.local` or `local.openedx.io`. `engage_doctor` warns when it is enabled. |
| `ENGAGE_SECRETS_KEY` | Fernet key(s) | none; **required** | Encrypts the LTI signing key, check-in PINs and room-code secrets, calendar feed links, webhook signing secrets, and the connector and sign-in provider secrets kept in the database (the Moodle connect wizard stores its web-service token and OAuth client secret this way). Personal calendar feed links are kept encrypted too, so My activity can show them again; without the key, a new link is shown once only. Engage itself starts without it. Compose refuses to start while it is unset, and `engage_doctor`, which the Compose and Tutor init steps run, fails while it is unset or invalid. Until it is valid, check-in codes, new webhook endpoints and the Moodle connect wizard are refused, and Engage cannot create an LTI signing key or sign with one. Generate one with `python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`. Tutor generates it on `tutor config save`. A comma-separated list rotates keys: the first encrypts, all decrypt. Set the key before `migrate` when you upgrade: a release that starts encrypting something already stored (check-in PINs, the LTI signing key) stops the migration without it, and changes nothing. To change it, follow [Rotating `ENGAGE_SECRETS_KEY`](operations.md#rotating-engage_secrets_key). **Back it up separately from the database**: without it the stored secrets cannot be read. |
| `ENGAGE_PUBLIC_CALENDAR` | Boolean | `0` | Serves campus-wide and per-club calendar feeds with no sign-in: `GET /api/v1/calendar/campus.ics` and `GET /api/v1/calendar/clubs/<slug or id>.ics`. They list only published, campus-audience events of listed clubs that have not ended, and cache for five minutes. Off returns `404`. Anyone with a URL can read these events, so enable it only when the institution wants them public. |
| `ENGAGE_LINK_PREVIEWS` | Boolean | `0` | Adds Open Graph tags to public event and club pages, so a pasted link shows the title, date, club and picture. Only what the public API already shows is used. Members-only events, drafts, events waiting for review, cancelled events, unlisted, inactive or archived clubs and unknown ids get no tags. The picture and the link need `ENGAGE_PUBLIC_BASE_URL`. Off by default; the demo turns it on. See `docs/privacy.md`, section 7.2. |
| `ENGAGE_CLUB_APPLICATIONS` | String | `open` | Who may start a club application. `open` lets any active user start one; `staff_only` lets only campus staff apply, and the `Start a club` entry then shows only to staff. Any other value stops the app from starting. |
| `ENGAGE_OFFICER_APPOINTMENTS` | String | `staff` | Who may appoint club officers and end their seats. `staff` allows only campus staff. `primary_contact` also allows the officer who holds a club's primary contact position, in that club only, and never for their own seat or the primary contact position. Any other value stops the app from starting. See [Clubs and officers](features/clubs-and-officers.md). |
| `ENGAGE_CLUB_APPLICATION_MIN_FOUNDERS` | Integer | `3` | Confirmed founders a club application needs before it can be sent for review. The submitter counts as one, and each other founder confirms on their own account. |
| `ENGAGE_CLUB_RENEWAL_GRACE_DAYS` | Integer | `30` | Days a club has to renew after its term's renewal window opens. The window opens once per term, and the grace period runs from the later of the term's first day and that opening. A club with no approved or submitted renewal after the grace period becomes inactive: hidden from the directory, with its data kept, and it can still renew late. Read by the worker, so set it on the worker as well. |
| `ENGAGE_TIME_ZONE` | IANA name | empty (UTC) | The campus time zone, for example `America/New_York`. An unknown name stops the app from starting. Report days, badge and term days, officer seats and club renewals change at midnight in this zone, report date ranges start from its today, and the Django admin shows and reads times in it. A time sent to the API without an offset is read in it. The API, webhooks, report CSVs and Engage's own log lines keep writing times in UTC. An event keeps its own time zone, which the attendance CSV uses. Set the same value on the web service, the worker and the init job. Set `UTC` if the campus is in UTC, which also tells `engage_doctor` that it is not forgotten. Before you change it on a running site, see [Changing the campus time zone](operations.md#changing-the-campus-time-zone). |
| `ENGAGE_CACHE_URL` | String | `""` | Optional `redis://` or `rediss://` cache URL. When set, configures Django's `RedisCache` backend (takes precedence over `ENGAGE_CACHE_DIR`). |
| `ENGAGE_CACHE_DIR` | Path | `""` | Optional directory path for Django's `FileBasedCache` (`MAX_ENTRIES=10000`). Must be an absolute path without `..` segments, not a symlink, owned by the running UID, and restricted to mode `0700` (no group/world permissions). When neither `ENGAGE_CACHE_URL` nor `ENGAGE_CACHE_DIR` is set and `DJANGO_DEBUG=0`, Engage defaults to `DatabaseCache` (`engage_cache`, created by `manage.py createcachetable`); under `DJANGO_DEBUG=1`, it uses `LocMemCache`. |
| `ENGAGE_BASE_DIR` | Path | Auto-detected | Base directory path for filesystem paths and static assets. |
| `ENGAGE_MEDIA_BACKEND` | String | `filesystem` | Where uploaded club images are stored: `filesystem` (files under `ENGAGE_MEDIA_ROOT`, served at `/media/` by the app) or `s3` (django-storages, bucket from `AWS_STORAGE_BUCKET_NAME`, `AWS_S3_REGION_NAME` and `AWS_S3_ENDPOINT_URL`, objects under `media/`). Changing it does not move the images that are already stored. On Compose, set it in a [`compose.override.yml`](#docker-compose-variables). The `s3` backend is not covered by the automated tests. |
| `ENGAGE_MEDIA_ROOT` | Path | `<ENGAGE_BASE_DIR>/media` | Directory for uploaded images when `ENGAGE_MEDIA_BACKEND=filesystem`. The image sets `/app/media`, and Compose and Tutor mount a volume there. Must be writable by the app user, which is UID 999 in the image (the same UID as before the image pinned it). |
| `ENGAGE_SPA_DIR` | Path | `""` | Optional path to a pre-built SPA directory (`index.html` + `assets/`) used as a fallback when `frontend/dist` is absent (for example, `/app/spa` inside the Docker image). |
| `ENGAGE_THEME_PRESET` | String | empty | Optional UI theme preset override (`neutral`, `openedx`, `moodle`, `canvas`). When empty, the preset comes from the enabled connectors when they all share one known kind, and otherwise `neutral`. |
| `ENGAGE_BRAND_NAME` | String | `Engage` | Institution brand name displayed in the header, login page, and accessibility statement. |
| `ENGAGE_VAPID_PUBLIC_KEY` | String | `""` | Web Push public key (P-256, base64url). Set together with the private key and subject, or push stays off. Generate a pair with `manage.py engage_generate_vapid_keys`. Browsers subscribe with it; it is not secret. |
| `ENGAGE_VAPID_PRIVATE_KEY` | String | `""` | Web Push private key (base64url scalar). **Secret.** Changing the pair makes every device allow push again on its next visit. |
| `ENGAGE_VAPID_SUBJECT` | String | `""` | Contact for the push services, `mailto:` or `https:` URL, sent in each push. Required with the keys. |
| `ENGAGE_BRAND_PRIMARY_COLOR` | Hex color | `""` | Optional `#RRGGBB` primary brand color override (checked for contrast at startup/resolve). |
| `ENGAGE_BRAND_LOGO_URL` | URL/Path | `""` | Optional `https://` URL or `/static/...` path to an institution logo displayed in the header. |
| `ENGAGE_LTI_VALIDATOR` | String | `pyjwt` | Inbound LTI 1.3 `id_token` validator mode: `pyjwt` (native PyJWT validator, default), `dual` (validates with PyJWT and shadow-logs any PyLTI1p3 discrepancies), or `pylti1p3` (legacy rollback). |
| `LTI_FRAME_ANCESTORS` | Comma-list | empty | Extra origins allowed to frame LTI launch responses, added to the registered LMS origins. Empty by default. |

## Web Server & Concurrency

| Variable | Type | Default | Description |
|---|---|---|---|
| `GUNICORN_WORKERS` | Integer | `3` | Number of Gunicorn worker processes. Standard recommendation: `(2 * CPU_CORES) + 1`. |
| `GUNICORN_TIMEOUT` | Integer | `30` | Worker request timeout in seconds. Requests exceeding this duration are gracefully terminated. |

## Email & Notifications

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

## Authentication & Login Providers

Login providers, set up in Django admin or by the Moodle Connect wizard, have one of these kinds: **Open edX OAuth2** (`openedx`), **Moodle OAuth2** (`moodle`), **Moodle 5.3+ core OAuth 2** (`moodle_core`, new 5.3+ sites only; see [the Moodle guide](lms/moodle.md#sign-in-options)), **Canvas OAuth2** (`canvas`), generic **OIDC** (`oidc`), and **SAML 2.0** (`saml`). They are stored as `LoginProvider` rows. OAuth2/OIDC providers read their client secrets from environment variables matching `LoginProvider.client_secret_env` (or encrypted secrets persisted by the Moodle Connect wizard); SAML providers use certificate-based XML signature validation with no client secret.

| Variable | Type | Description |
|---|---|---|
| `ENGAGE_OAUTH_OPENEDX_SECRET` | String | Set by the Tutor plugin on the Engage services. It holds the Open edX OAuth2 client secret when a login provider's `client_secret_env` names it. |

## Storage & Static Assets

| Variable | Type | Default | Description |
|---|---|---|---|
| `STATIC_STORAGE_BACKEND` | String | `whitenoise` | Storage engine for static files: `whitenoise` (compressed manifest), `s3` (AWS S3 storage), or `reverse_proxy`. |
| `AWS_ACCESS_KEY_ID` | String | `""` | AWS IAM access key ID (when `STATIC_STORAGE_BACKEND=s3` or `ENGAGE_MEDIA_BACKEND=s3`). Read by boto3 from the environment; Engage settings do not read it. |
| `AWS_SECRET_ACCESS_KEY` | String | `""` | AWS IAM secret access key. Read by boto3 from the environment; Engage settings do not read it. |
| `AWS_STORAGE_BUCKET_NAME`| String | `""` | Target AWS S3 bucket name. |
| `AWS_S3_REGION_NAME` | String | `""` | AWS region name (e.g. `us-east-1`). Empty leaves the choice to boto3. |
| `AWS_S3_ENDPOINT_URL` | String | `""` | Custom S3 endpoint URL for S3-compatible object stores (MinIO, Cloudflare R2, Ceph). |

## Course Data & Recommendations

| Variable | Type | Default | Description |
|---|---|---|---|
| `ENGAGE_SYNC_RETENTION_DAYS` | Integer | `30` | Days kept after an enrolment ends, a sync job finishes, an unlinked roster user is last seen, or an archived course is last updated, before `engage_purge_expired` deletes the row. At least `1`; a lower value stops the app from starting. |
| `ENGAGE_SYNC_MAX_ENROLLMENTS` | Integer | `50000` | Largest roster one course sync reads. A larger course fails with `too_large` and is not fetched in full. |
| `ENGAGE_RECOMMENDATION_MIN_PEERS` | Integer | `3` | Fewest peers a club needs before it is recommended. |
| `ENGAGE_SPACE_ARCHIVE_AFTER_DAYS` | Integer | `180` | Days after a course's end date before its course and group spaces are archived. |
| `ENGAGE_PUBLIC_BASE_URL` | String | empty (`http://testserver` under `DJANGO_DEBUG=1`) | Public base URL of this install, used to build the launch URL in Deep Linking responses and every URL sent during Dynamic Registration. Set it to the public HTTPS address of Engage. It must be an origin: no path, query, fragment or credentials, or the process refuses to start. Outside `DJANGO_DEBUG`, an empty value is a clean 503 for Deep Linking and a `not_configured` error for registration, and `engage_doctor` fails. |
| `ENGAGE_DR_ALLOW_PRIVATE_HOSTS` | Boolean | `0` | Development only. Lets Dynamic Registration, connectors, LMS sign-in, LTI services and webhooks contact loopback and private hosts, for a moodle-docker stack. Plain `http://` needs only `DJANGO_DEBUG=1`. Refused at startup unless `DJANGO_DEBUG=1`. In production, set the connector's internal URL instead (see [LMS Addresses](operations.md#lms-addresses)). |
| `ENGAGE_DEMO_CONNECTOR_SECRET` | String | none | Development only. Client secret of the Open edX connector that `engage_seed_demo` creates, which names this variable as its secret source. To sync the seeded course from the fake LMS (`ENGAGE_TEST_FAKE_LMS=1`), set it to `fake-connector-secret`. |
| `ENGAGE_MOODLE_STAFF_ROLES` | Comma-list | `editingteacher,teacher` | Moodle role shortnames that count as staff in a roster. |
| `ENGAGE_MOODLE_LEARNER_ROLES` | Comma-list | `student` | Moodle role shortnames that count as learners in a roster. |
| `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE` | Path | certifi bundle | CA bundle file or directory for HTTPS calls to LMS servers. `REQUESTS_CA_BUNDLE` is read first. Set it for the web service and the worker. It covers connectors, sign-in, the key check of an LTI launch, Dynamic Registration, and LTI rosters and grade passback, also for LTI registrations that staff entered by hand. It does **not** cover Open edX sign-in when the login provider has an internal base URL, the network checks of `engage_doctor`, or email. It replaces the public authorities, so a bundle with only a private one breaks every LMS with a public certificate: see [LMS addresses](operations.md#lms-addresses). |
| `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY` | URL, list | none | Not used by connectors, Dynamic Registration or webhooks, which connect directly. `engage_doctor` warns when a proxy covers a connector's LMS address and `NO_PROXY` does not exclude it. |

## Audit, Observability & Rate Limiting

| Variable | Type | Default | Description |
|---|---|---|---|
| `ENGAGE_AUDIT_RETENTION_DAYS` | Integer | `730` | Days to keep append-only `AuditEvent` records before `engage_purge_expired` purges them. At least `1`; a lower value stops the app from starting. |
| `ENGAGE_EVENT_ANSWER_RETENTION_DAYS` | Integer | `90` | Days after an event ends before `engage_purge_expired` deletes its RSVP answers. At least `1`; a lower value stops the app from starting. |
| `ENGAGE_EVENT_APPROVAL` | String | `none` | Which events an officer publishes go to staff review first. `none`: publish goes live at once. `campus_audience`: campus events wait for review; members-only events do not. `all`: every officer-published event waits. Staff publishing always skips review. Changing the value affects publishes made after the change, not events already waiting. |
| `ENGAGE_IMPORT_MAX_ROWS` | Integer | `20000` | The most rows one import file may have. A longer file is refused, and staff split it. An XLSX file can also hold about 500,000 filled cells in all its sheets, whatever this is set to; a CSV file has no such limit. At least `1`; a lower value stops the app from starting. The worker keeps a whole file in memory while it checks it, so give it more memory before you raise this. |
| `ENGAGE_IMPORT_RETENTION_DAYS` | Integer | `30` | Days to keep the rows and chosen columns of a finished import before `engage_purge_expired` deletes them. The rows hold what the file says about people, so keep this short. The clubs and events that were imported stay. The file itself is deleted when the import is done, or after 7 days at the latest, and an import that is still waiting then is cancelled. At least `1`; a lower value stops the app from starting. |
| `ENGAGE_IMPORT_UNCLAIMED_DAYS` | Integer | `400` | Days after the last file that had a person before `engage_purge_expired` erases their account, when nobody has signed in to it. The default is a year and about a month. The person's clubs lose the member, and a club can lose its last officer; the log names the club. A later file can bring the person back. An account that somebody signed in to is never erased by this. At least `1`; a lower value stops the app from starting. |
| `ENGAGE_IMPORT_COUNTS_FOR_BADGES` | Boolean | `0` | Whether imported history earns badges. Off: imported check-ins never count, and an imported membership or officer seat counts only for terms that start after the import. On: earlier terms and imported check-ins count too, and students get a badge notice and email for them. Turning it off again takes those check-ins out of the count, so attendance badges that only imported check-ins earned are removed. This is intended. Set the same value on the web service and the worker. |
| `ENGAGE_LOG_FORMAT` | String | `text` | Console log format: `text` or `json` (structured single-line JSON with `request_id` and sensitive-data scrubbing). |
| `ENGAGE_LOG_LEVEL` | String | `INFO` | Root and application log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`). |
| `ENGAGE_SENTRY_DSN` | String | `""` | Optional Sentry DSN. Initializes Sentry with `send_default_pii=False` and `before_send` scrubbing of cookies, `Authorization`, `X-CSRFToken`, tokens, and PINs when `sentry-sdk` is installed. **The container image does not include `sentry-sdk`**, so Compose and the Tutor plugin do not pass this setting. It works in a standalone install, or in an image that you build with the package. Local variables are never sent, because one could hold a decrypted key. Install `sentry-sdk` 2.x (`sentry-sdk<3`): version 3 removed the options Engage passes, so Engage does not start with it. |
| `ENGAGE_METRICS_TOKEN` | String | `""` | Static bearer token protecting `GET /metrics` (Prometheus `text/plain; version=0.0.4`). Empty disables `/metrics` (`404`). |
| `ENGAGE_THROTTLE_USER` | String | `300/min` | Default DRF rate limit for authenticated API users (`UserRateThrottle`). Enabled only when the cache is not `DatabaseCache` (see Rate limiting below). |
| `ENGAGE_THROTTLE_ANON` | String | `60/min` | Default DRF rate limit for anonymous API callers (`AnonRateThrottle`). Enabled only when the cache is not `DatabaseCache`. |
| `ENGAGE_THROTTLE_AUTH_LOGIN` | String | `300/min` | Per-client limit on every `GET /auth/login/<provider_id>/` request. The client is the IPv4 address or the IPv6 /64 prefix (see `ENGAGE_TRUSTED_PROXY_COUNT`). |
| `ENGAGE_THROTTLE_AUTH_CALLBACK` | String | `60/min` | Per-client budget of **failed** `GET /auth/callback/<provider_id>/` attempts. A sign-in that completes does not count. A 4xx response or an unhandled exception counts; a 5xx does not. Once the budget is spent, callbacks from that client get `429` with `Retry-After` until the window resets, except a callback whose `state` belongs to a live sign-in attempt that this browser started. Such a callback is admitted at most twice per attempt, and its failures still count. An IdP cancellation (`?error=`) on that attempt does not count and consumes the attempt. |
| `ENGAGE_THROTTLE_SAML_ACS` | String | `60/min` | Per-client budget of **failed** `POST /auth/saml/acs/<provider_id>/` attempts, counted the same way as `ENGAGE_THROTTLE_AUTH_CALLBACK`, including the exception for a live sign-in attempt bound to this browser's flow cookie. |
| `ENGAGE_THROTTLE_CALENDAR_FEED` | String | `60/min` | Rate limit per working link (SHA-256 of `?token=`) on `GET /api/v1/me/calendar.ics`. The public feeds (`ENGAGE_PUBLIC_CALENDAR`) use the same budget per client IP. Each working involvement record link (`/api/v1/record/<token>/`) has the same rate, in a budget of its own, however many people open it. |
| `ENGAGE_THROTTLE_CALENDAR_FEED_ADDRESS` | String | `600/min` | Per-client budget of requests with a bad link: `GET /api/v1/me/calendar.ics` with a missing, unknown or revoked token, and `GET /api/v1/record/<token>/` with an unknown, expired or revoked one. Each of the two has a budget of its own at this rate. The client is the IPv4 address or the IPv6 /64 prefix (see `ENGAGE_TRUSTED_PROXY_COUNT`). Once it is spent, those requests get `429` instead of `401` or `404`. Working links are never counted and never refused for it, so calendars and shared records behind a shared campus address keep working. |
| `ENGAGE_THROTTLE_EXPORT` | String | `5/hour` | Rate limit for attendance CSV exports (`GET /api/v1/events/<id>/attendance.csv`) and personal data exports (`GET /api/v1/me/export/`). Report CSV downloads use the same rate, with a budget of their own. |
| `ENGAGE_THROTTLE_FEEDBACK` | String | `30/hour` | Per-account limit on sending or changing event feedback (`PUT /api/v1/events/<id>/feedback/`). |
| `ENGAGE_THROTTLE_CALENDAR_TOKEN` | String | `10/hour` | Per-account limit on creating and resetting the personal calendar link (`POST /api/v1/me/calendar-token/`). Turning the link off is not limited. |
| `ENGAGE_THROTTLE_PUSH_SUBSCRIBE` | String | `30/hour` | Per-account limit on `POST /api/v1/me/push-subscriptions/` and `/check/`, counted together. The settings page makes one check each time it opens on a subscribed device. Removing a device is not limited. |
| `ENGAGE_THROTTLE_ATTENDANCE_CORRECTION` | String | `120/hour` | Per-account limit on voiding and restoring attendance, counted together. Officers checking people in are not limited. |
| `ENGAGE_THROTTLE_COHOST` | String | `30/hour` | Per-account limit on adding and removing co-hosts, counted together. |

Image uploads (`POST /api/v1/media/`) use a fixed scope, `media_upload`, of `20/hour` per client, set in `REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]`.

- **Audit log:** `engage.audit.AuditEvent` is append-only (updates are refused, admin is read-only) and records membership decisions/role changes, event status transitions, changes to an event's time and audience, check-in PIN rotations (never the PIN itself), attendance void/restore/CSV export, staff deletes of event feedback, LTI identity link/unlink, login provider/registration/connector admin changes, and Moodle platform connect pushes. Officers and staff can read an organization's scoped activity via `GET /api/v1/organizations/<id>/audit-events/`.
- **Observability:** `RequestObservabilityMiddleware` binds a correlation `X-Request-ID` (accepting incoming `X-Request-ID` only when `ENGAGE_TRUST_PROXY=1`), echoes `X-Request-ID` on responses, scrubs bearer tokens, cookies, OAuth codes/tokens, SAML responses, secrets, and PINs from logs, and exposes `/metrics` with queue depth/oldest-age gauges, sync failure counts, login failure counters, and HTTP request latency histograms. Note that DB-backed metrics (`engage_queue_depth`, `engage_queue_oldest_age_seconds`, `engage_sync_failures_total`) are cluster-wide across Gunicorn workers, whereas `engage_login_failures_total` and `engage_http_request_duration_seconds` are per-worker in-process counters/histograms unless running `GUNICORN_WORKERS=1`.
- **Rate limiting:** Backed by Django's configured `CACHES` (`DatabaseCache` or Redis in production) and returns HTTP `429` with `Retry-After` when exceeded.
  - **Fail open:** if the cache raises, the request is allowed and a warning with only the exception class name is logged. This applies to the auth limits and the API throttles. A cache outage therefore disables these limits; it does not lock users out. Configuration and programming errors, such as an unknown throttle scope, still raise.
  - **API throttles on `DatabaseCache`:** the global user and anonymous API throttles add several database queries to every API request, so they are disabled when `DatabaseCache` is the default cache. The scoped throttles (such as exports, self check-in PIN, calendar feed and the per-account write limits above) stay on. Set `ENGAGE_CACHE_URL` or `ENGAGE_CACHE_DIR` to enable the global throttles.
  - **Soft limits on `DatabaseCache` and `FileBasedCache`:** these backends have no atomic increment, so counters are read, incremented and written back. Concurrent requests can overshoot a limit by a small margin. Redis and locmem increment atomically.

## Docker Compose Variables

Compose reads these from `.env` and uses them to build the service settings. `POSTGRES_ADMIN_PASSWORD` and `ENGAGE_DB_PASSWORD` are required, and Compose refuses to run without them.

| Variable | Default | Description |
|---|---|---|
| `ENGAGE_IMAGE` | `engage:local` | Image name that Compose builds and runs. |
| `ENGAGE_PORT` | `8000` | Host port for Engage, bound to `127.0.0.1`. |
| `ENGAGE_WORKER_INTERVAL` | `30` | Seconds between worker polls. |
| `POSTGRES_DB` | `engage` | Database name. |
| `POSTGRES_ADMIN_USER` | `engage_admin` | PostgreSQL superuser that `engage-init` uses. |
| `POSTGRES_ADMIN_PASSWORD` | required | Password for the superuser. |
| `ENGAGE_DB_USER` | `engage_app` | Runtime role that the web service and worker connect as. |
| `ENGAGE_DB_PASSWORD` | required | Password for the runtime role. |

A setting from the tables above reaches Engage only when `compose.yml` names it. For those, an empty value means the default.

`compose.yml` does not pass these:

- `ENGAGE_SENTRY_DSN`: the image has no `sentry-sdk`.
- `STATIC_STORAGE_BACKEND`: the image has the static files built in, and the web service serves them.
- `ENGAGE_EMAIL_BACKEND`: Compose always sends email by SMTP.
- `ENGAGE_BASE_DIR`, `ENGAGE_MEDIA_ROOT` and `ENGAGE_SPA_DIR`: the image sets them.
- `REQUESTS_CA_BUNDLE` and `CURL_CA_BUNDLE`: they need a file inside the container.
- The client secrets that a login provider or connector names in *Client secret env*, because you choose the names.
- `ENGAGE_MEDIA_BACKEND` and the `AWS_*` values: S3 storage is opt-in, so that AWS keys in your shell never reach the containers by accident.

Add the last three in a `compose.override.yml` next to `compose.yml`. Plain `docker compose` commands read it automatically. All three services need the values, because `engage-init` runs `engage_doctor`, which fails when a named secret is missing:

```yaml
x-engage-extra: &engage-extra
  environment:
    REQUESTS_CA_BUNDLE: /etc/ssl/engage-ca.pem
    ENGAGE_CONNECTOR_CANVAS_TOKEN: ${ENGAGE_CONNECTOR_CANVAS_TOKEN:?set it in .env}
  volumes:
    - ./engage-ca.pem:/etc/ssl/engage-ca.pem:ro

services:
  engage-init: *engage-extra
  engage: *engage-extra
  engage-worker: *engage-extra
```

The CA file replaces the built-in list of public authorities, so it must hold those as well as your own. On Debian or Ubuntu: `cat /etc/ssl/certs/ca-certificates.crt campus-ca.pem > engage-ca.pem`. The file must be readable by UID 999. Keep the secret itself in `.env`, and run `docker compose up -d` after a change.

To keep uploaded images in S3, add these lines to the same `environment` block. All three services need them, because the purge deletes unused images and runs in `engage-init` and `engage-worker`:

```yaml
    ENGAGE_MEDIA_BACKEND: s3
    AWS_STORAGE_BUCKET_NAME: campus-engage-media
    AWS_S3_REGION_NAME: us-east-1
    AWS_ACCESS_KEY_ID: ${AWS_ACCESS_KEY_ID:?set it in .env}
    AWS_SECRET_ACCESS_KEY: ${AWS_SECRET_ACCESS_KEY:?set it in .env}
```

A value exported in the shell that runs `docker compose` wins over `.env`, so unset AWS keys there that belong to something else. For another S3-compatible store, add `AWS_S3_ENDPOINT_URL`.
