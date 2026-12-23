# tutor-contrib-engage

`tutor-contrib-engage` is a [Tutor](https://docs.tutor.edly.io/) plugin that integrates the **Engage** campus community platform with **Open edX** using LTI 1.3.

---

## Features

- **Automated Service Management**: Runs Engage and its dedicated PostgreSQL database within the Tutor environment (`dev` and `local`).
- **Background Worker**: Runs `engage_worker --loop` as an `engage-worker` service in `dev` and `local`, processing course sync jobs, LTI AGS score passbacks, durable background jobs, outbound emails, and periodic expired-row purging.
- **Automatic LTI 1.3 configuration**: Automatically generates Open edX RSA 2048 keys, configures `Lti1p3Passport` in LMS, and registers Open edX as a trusted platform in Engage during platform initialization.
- **Demo Course Import CLI**: Provides a single CLI command (`tutor engage import-demo-course`) to bundle, upload, and import an Engage showcase course directly into Open edX Studio and LMS.

---

## Installation & Setup

### 1. Install the Plugin

Install `tutor-contrib-engage` into your Tutor Python environment:

```bash
pip install ./tutor-plugin
```

Or in editable development mode:

```bash
pip install -e ./tutor-plugin
```

### 2. Enable the Plugin & Save Configuration

Enable the plugin and render your Tutor environment:

```bash
tutor plugins enable engage
tutor config save
```

To upgrade a `tutor local` install, follow the [Tutor upgrade procedure](../docs/operations.md#standard-upgrade-procedure-tutor). After upgrading the plugin, run `tutor config save` again: `tutor dev start` does not re-render `env/`, so a stale `env/` misses changes such as the `engage-worker` override.

The first `tutor config save` after upgrading to a release with check-in codes also generates `ENGAGE_SECRETS_KEY` and writes it to `config.yml`. Back up `config.yml` with the database: the key decrypts the check-in PINs, and a database dump without it cannot be used for check-in.

### 3. Choose the Engage Image

By default Tutor uses the published image, `ENGAGE_DOCKER_IMAGE`. To run your own checkout, set `ENGAGE_SOURCE_DIR` and build the image from it:

```bash
tutor config save --set ENGAGE_SOURCE_DIR=/path/to/engage
tutor images build engage
```

`tutor images build engage` builds `service/Dockerfile` with the checkout as the build context and tags the result as `ENGAGE_DOCKER_IMAGE`. Add `--no-registry-cache` when the registry cache cannot be reached.

- Each release publishes an image to ghcr.io for its plugin version (`ENGAGE_DOCKER_IMAGE`). If that image is not available to you (for example, a private package or an unreleased checkout), `tutor local launch` will not build Engage: set `ENGAGE_SOURCE_DIR` to a checkout, run `tutor images build engage`, then `tutor local launch`.
- Launch does not build Engage. Run `tutor images build engage` before `tutor dev launch` or `tutor local launch`, and again after changing Python dependencies.
- Without `ENGAGE_SOURCE_DIR`, Engage cannot be built. Use `tutor images pull engage` to fetch the published image.
- With `ENGAGE_SOURCE_DIR` set, `tutor dev` also mounts the checkout's `service/` and `frontend/` into the `engage` container. To serve frontend changes, run `make frontend-build` in the checkout; the container then serves `frontend/dist` instead of the SPA baked into the image. Restart the `engage` service if the page does not pick up the new build.

### 4. Launch Open edX

Launch the development or production stack:

```bash
# For development
tutor dev launch

# Or for local production
tutor local launch
```

During initialization tasks (`do init`), the plugin automatically:
1. Bootstraps the `engage_app` role on PostgreSQL and applies all Engage Django migrations.
2. Creates an `Lti1p3Passport` in Open edX with an RSA 2048 keypair.
3. Registers the Open edX platform and default deployment in Engage's database with container-internal network fallback (`http://lms:8000/...`).
4. Sets the passport's tool keyset URL to `http://engage:8000/lti/jwks/`, the internal service address, and resets it on every init. Each Engage component in a course needs the same URL for grades and Deep Linking. See [Adding Engage to Your Course](../docs/install/open-edx-tutor.md#adding-engage-to-your-course).

Known issues on a first install:
- **Missing `engage` database on Docker Desktop.** The `engage-postgres` container can report wrong ownership on its bind-mounted data directory (`data/engage-postgres`) and skip creating the `engage` database. The healthcheck does not detect it. If `tutor local launch` fails or `engage_doctor` reports a missing database, run `tutor local launch` again: the Engage init task creates the database.
- **LTI passport JWKS warning.** Open edX's LTI passport JWKS endpoint returns HTTP 500 until an LTI block using the passport has been rendered once, so `engage_doctor` may warn about it. View the demo course unit once to clear it. The init task does not fail on this warning.
- **Account link confirmation.** Open edX sends the learner's username in the launch only when the LTI block shares it, which is off by default. Without it, the first sign-in through Open edX shows an account link confirmation page. The learner confirms once and the Open edX identity is linked. When the block does share the username, Engage checks it against the signed-in account instead, and a different account gets an "Account Linking Conflict" error.

### 5. Create the First Staff Account

The install does not create an Engage user. Once `tutor dev launch` or `tutor local launch` has finished, create the first account:

```bash
# Development
tutor dev exec engage python service/manage.py createsuperuser

# Local production
tutor local exec engage python service/manage.py createsuperuser
```

Enter an email address and a password when prompted. Engage uses the email as the login name. The account is a superuser and campus staff, so it can sign in at `/admin/login/` on the Engage host, and that session also signs the browser in to the Engage app. To make a learner who has already launched Engage campus staff, sign in to `/admin/` as this account, open **Users**, select the learner, tick **Staff status** and save.

---

## Course Sync Worker

`tutor dev` and `tutor local` both run an `engage-worker` service. It executes `engage_worker --loop`, which polls all queues every `ENGAGE_WORKER_INTERVAL` seconds and periodically runs `engage_purge_expired`.

- **Startup order:** `do init` runs as a separate job that migrates the database, and Compose cannot wait for it. The worker starts after `engage-postgres` is healthy and restarts until `do init` has run. Restarts before that are expected.
- **Dev override:** the dev `engage-worker` mirrors the dev `engage` service, with the source mounts, `DJANGO_DEBUG=1` and `PYTHONPATH=/app/service/src`, so it runs the checkout's code.
- **Kubernetes is not supported.** The plugin adds no Kubernetes resources, so `tutor k8s` deploys neither Engage nor the worker. `tutor engage import-demo-course` also runs only with Docker Compose.

To drain all queues once by hand, run `tutor local exec engage python service/manage.py engage_worker --once` (use `tutor dev exec` in dev).

---

## Outbound Email

The outbox worker sends email over SMTP. In `dev` and `local`, the `engage` and `engage-worker` services get `EMAIL_*` and `DEFAULT_FROM_EMAIL` from the `ENGAGE_EMAIL_*` settings. Those default to Tutor's own mail settings: `SMTP_HOST` (`smtp`, the Exim relay that Tutor's local stack runs when `RUN_SMTP` is true), `SMTP_PORT` (`8025`), `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_USE_TLS`, `SMTP_USE_SSL` and `CONTACT_EMAIL`. To change mail for the whole Tutor install, set the `SMTP_*` values. To change it for Engage only, set `ENGAGE_EMAIL_*`.

- A real mail server needs its host, port and credentials. For example: `tutor config save --set SMTP_HOST=smtp.example.edu --set SMTP_PORT=587 --set SMTP_USE_TLS=true`. Set `SMTP_PASSWORD` the same way if the server needs login.
- Set at most one of TLS (STARTTLS, port 587) or SSL (implicit TLS, port 465). Django rejects both at once.
- Boolean values follow Tutor: `true`, `yes`, `on` or `1` turn a flag on, and anything else turns it off.
- `SMTP_PASSWORD` is a secret. Like the other Engage secrets, it is written into the rendered compose files.
- A failed send is retried with backoff, up to five attempts. After that the email is marked `FAILED` in the outbox.

---

## Web push

Web push is off until the three `ENGAGE_VAPID_*` values are set. Create a key pair on the running Engage container, then save the two keys:

```bash
tutor local exec engage python service/manage.py engage_generate_vapid_keys
tutor config save --set ENGAGE_VAPID_PUBLIC_KEY=<public key> --set ENGAGE_VAPID_PRIVATE_KEY=<private key>
tutor local launch
```

The plugin does not generate the pair itself, so the keys are an explicit operator step. The private key lands in `config.yml` and in the rendered compose files, the same as `SMTP_PASSWORD`; back `config.yml` up with the database. Browsers subscribe only over HTTPS, and on iPhone and iPad a learner must add Engage to the Home Screen first. Changing the key pair makes each device allow push again on its next visit.

## Showcase Demo Course

The plugin includes a ready-to-run demo course (`course-v1:Engage+ENG101+Demo`) pre-configured with:
- An **Engage Community Hub** unit embedded via LTI 1.3 (`lti_consumer` XBlock).
- Automatic parameter synchronization linking the course unit to Engage.
- Auto-enrollment for default users (`admin` and `student`). A user that does not exist yet is reported by name, with the command that creates it (`tutor local do createuser <username> <email>`, or `tutor dev do createuser` in development). The import fails only when neither user exists. Create the users and run the import again to enrol them.

To import the demo course:

```bash
# In development environment:
tutor engage import-demo-course --env dev

# In local production environment:
tutor engage import-demo-course --env local
```

When running `tutor local` over plain HTTP (`ENABLE_HTTPS=false`) for local testing only, set `tutor config save --set ENGAGE_INSECURE_LOCAL=true` (and re-run `tutor local launch` or restart `engage`). This relaxes `Secure` cookie flags (session, CSRF, LTI, and SAML cookies), `http://` `CSRF_TRUSTED_ORIGINS`, and plain-HTTP LTI `return_url`; it requires `ENGAGE_PUBLIC_BASE_URL` to be an `http://` local, private, `localhost`, `.local`, or `local.openedx.io` address, and does **not** permit plain-HTTP LTI Advantage service calls. Never enable this in production.

Once imported, learners can access the Engage community immediately:
- **Courseware Link**: `http://local.openedx.io:8000/courses/course-v1:Engage+ENG101+Demo/courseware/`
- **Studio Link**: `http://studio.local.openedx.io:8001/course/course-v1:Engage+ENG101+Demo`

---

## Configuration Variables

| Variable | Default Value | Description |
| :--- | :--- | :--- |
| `ENGAGE_HOST` | `engage.{{ LMS_HOST }}` | Hostname for the Engage web service. |
| `ENGAGE_DEV_PORT` | `8010` | Port for the Engage dev service on host (`http://engage.local.openedx.io:8010`). |
| `ENGAGE_PUBLIC_BASE_URL` | Derived, not a setting: `https://` or `http://` (per `ENABLE_HTTPS`) followed by `ENGAGE_HOST`; `dev` also adds `:ENGAGE_DEV_PORT` | The public address Deep Linking launch URLs are built from. The scheme rule matches the demo-course import. `engage_doctor` fails if it is missing or the placeholder. |
| `ENGAGE_INSECURE_LOCAL` | `false` | Local-only flag for plain-HTTP testing: sets `ENGAGE_INSECURE_LOCAL=1` on `local` services/jobs when `ENABLE_HTTPS` is `false`. Relaxes cookie `Secure` flags (session, CSRF, LTI, SAML), `http://` `CSRF_TRUSTED_ORIGINS`, and plain-HTTP LTI `return_url`; requires an `http://` local/private/`localhost`/`.local`/`local.openedx.io` `ENGAGE_PUBLIC_BASE_URL`; and does not permit plain-HTTP LTI Advantage service calls. Never enable in production. |
| `ENGAGE_TIME_ZONE` | `""` | Campus time zone, an IANA name such as `America/New_York`. Empty means UTC; set `UTC` if the campus is in UTC, so that `engage_doctor` does not ask about it. Reports, badges, officer seats and renewals change day at its midnight. Rendered on `engage`, `engage-worker` and `engage-job`. See [`docs/configuration.md`](../docs/configuration.md). |
| `ENGAGE_THEME_PRESET` | `""` | Look of the UI: `neutral`, `openedx`, `moodle` or `canvas`. Empty picks one from the connected LMS kind. |
| `ENGAGE_BRAND_PRIMARY_COLOR` | `""` | Institution colour as `#RRGGBB`; empty keeps the preset colour. Tip: Open edX operators can set this to their `INDIGO_PRIMARY_COLOR`. It is not defaulted to it, because Indigo may not be installed. Invalid values are ignored by the service with a logged warning. |
| `ENGAGE_BRAND_LOGO_URL` | `""` | Header logo: an `https://` URL or a same-origin path. Empty shows `ENGAGE_BRAND_NAME` as text. The service sends no `img-src` policy, so any https host works. |
| `ENGAGE_BRAND_NAME` | `Engage` | Header text and the logo's alt text. |
| `ENGAGE_VAPID_PUBLIC_KEY` | `""` | Web Push public key, rendered on `engage` and `engage-worker`. Empty keeps push off. See "Web push" below. |
| `ENGAGE_VAPID_PRIVATE_KEY` | `""` | Web Push private key, rendered on `engage` and `engage-worker`. Secret, written into the compose files like `SMTP_PASSWORD`. |
| `ENGAGE_VAPID_SUBJECT` | `mailto:{{ CONTACT_EMAIL }}` | Contact URL sent to the push services with each push. |
| `ENGAGE_PUBLIC_CALENDAR` | `false` | Serves the campus-wide and per-club calendar feeds without a sign-in when `true`. Rendered as `ENGAGE_PUBLIC_CALENDAR=1` on `engage` in `local`. Only published, listed, campus-audience events that have not ended appear. See [`docs/features/calendar-feeds.md`](../docs/features/calendar-feeds.md). |
| `ENGAGE_LINK_PREVIEWS` | `false` | Adds Open Graph tags to public event and club pages when `true`, so a pasted link shows the title, date, club and picture. Rendered as `ENGAGE_LINK_PREVIEWS=1` on `engage` in `local`. Members-only events get no tags. Needs `ENGAGE_PUBLIC_BASE_URL`. See [`docs/privacy.md`](../docs/privacy.md), section 7.2. |
| `ENGAGE_OFFICER_APPOINTMENTS` | `staff` | Who may appoint club officers and end their seats: `staff`, or `primary_contact` to also let the officer who holds a club's primary contact position. Any other value stops Engage from starting. See [`docs/features/clubs-and-officers.md`](../docs/features/clubs-and-officers.md). |
| `ENGAGE_CLUB_APPLICATIONS` | `open` | Who may start a club application: `open` for any active user, or `staff_only`. Any other value stops Engage from starting. |
| `ENGAGE_EVENT_APPROVAL` | `none` | Which events an officer publishes wait for staff review: `none`, `campus_audience` or `all`. Any other value stops Engage from starting. |
| `ENGAGE_TRUSTED_PROXY_COUNT` | `1` | `X-Forwarded-For` entries between clients and Engage, Tutor's Caddy included. Rendered on `engage` and `engage-worker` in `local`. `1` is right for the default Caddy edge; with `ENABLE_WEB_PROXY=false`, add one per proxy in front of Caddy. See [Reverse proxies](#reverse-proxies-and-engage_trusted_proxy_count). |
| `ENGAGE_LTI_CLIENT_ID` | Random per install (`{{ 32\|random_string }}`) | LTI 1.3 Client ID registered with Open edX. |
| `ENGAGE_LTI_PASSPORT_ID` | Random UUID per install (`{{ 4\|uuid }}`) | UUID of the Open edX `Lti1p3Passport`. |
| `ENGAGE_LTI_DEPLOYMENT_ID`| `1` | LTI 1.3 deployment ID. Fixed: Open edX sends `1` for passport-based tools. |
| `ENGAGE_SECRETS_KEY` | Random Fernet key per install (`{{ 32\|fernet_key }}`) | Encrypts the LTI signing key, event check-in PINs and room codes, and stored connector secrets. Rendered as `ENGAGE_SECRETS_KEY` on `engage`, `engage-worker` and `engage-job`. Engage refuses check-in without it. Keep it: stored values cannot be read without it. |
| `ENGAGE_DOCKER_IMAGE` | `ghcr.io/danyal-faheem/engage:{{ ENGAGE_VERSION }}` | Image name for the Engage service. `tutor images build engage` tags the source build with it. |
| `ENGAGE_POSTGRES_IMAGE` | `postgres:16.16-bookworm` | Docker image for Engage database. |
| `ENGAGE_SOURCE_DIR` | empty | Path to an Engage checkout. Enables source mounts in `dev` and source builds with `tutor images build engage`. |
| `ENGAGE_SYNC_ENABLED` | `true` | Renders the `engage-worker` service in `dev` and `local`. Set `false` for images that predate `engage_worker` / `engage_sync`. |
| `ENGAGE_WORKER_INTERVAL` | `30` | Seconds between the worker's polls for queued sync jobs. |
| `ENGAGE_EMAIL_HOST` | `{{ SMTP_HOST }}` | SMTP host for outbound email, rendered as `EMAIL_HOST` on `engage` and `engage-worker`. |
| `ENGAGE_EMAIL_PORT` | `{{ SMTP_PORT }}` | SMTP port, rendered as `EMAIL_PORT`. |
| `ENGAGE_EMAIL_HOST_USER` | `{{ SMTP_USERNAME }}` | SMTP login name, rendered as `EMAIL_HOST_USER`. Empty for no login. |
| `ENGAGE_EMAIL_HOST_PASSWORD` | `{{ SMTP_PASSWORD }}` | SMTP password, rendered as `EMAIL_HOST_PASSWORD`. Secret. |
| `ENGAGE_EMAIL_USE_TLS` | `{{ SMTP_USE_TLS }}` | STARTTLS, rendered as `EMAIL_USE_TLS`. Do not enable together with `ENGAGE_EMAIL_USE_SSL`. |
| `ENGAGE_EMAIL_USE_SSL` | `{{ SMTP_USE_SSL }}` | Implicit TLS (SMTPS), rendered as `EMAIL_USE_SSL`. |
| `ENGAGE_DEFAULT_FROM_EMAIL` | `{{ CONTACT_EMAIL }}` | Sender address for outbound email, rendered as `DEFAULT_FROM_EMAIL`. |
| `ENGAGE_AUDIT_RETENTION_DAYS` | `730` | Days to keep audit log rows. At least `1`. **A lower value deletes older rows** the next time the init job runs, or within an hour. The same goes for the next four. |
| `ENGAGE_EVENT_ANSWER_RETENTION_DAYS` | `90` | Days to keep RSVP answers after an event ends. |
| `ENGAGE_SYNC_RETENTION_DAYS` | `30` | Days to keep ended enrolments, finished jobs and other synced course data. See [`docs/configuration.md`](../docs/configuration.md#course-data--recommendations). |
| `ENGAGE_IMPORT_RETENTION_DAYS` | `30` | Days to keep the rows of a finished import, which hold personal data from the file. |
| `ENGAGE_IMPORT_UNCLAIMED_DAYS` | `400` | Days after the last import of a person before their account is erased, when nobody has signed in to it. |
| `ENGAGE_IMPORT_MAX_ROWS` | `20000` | The most rows one import file may have. At least `1`. |
| `ENGAGE_IMPORT_COUNTS_FOR_BADGES` | `false` | Lets imported attendance, officer seats and memberships earn badges when `true`. See [`docs/configuration.md`](../docs/configuration.md#audit-observability--rate-limiting). |
| `ENGAGE_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`. Any other value stops Engage from starting. |
| `ENGAGE_LOG_FORMAT` | `text` | `text` or `json`. Any other value stops Engage from starting. |
| `ENGAGE_METRICS_TOKEN` | `""` | Bearer token for `GET /metrics`, rendered on `engage` only. Empty keeps `/metrics` off. Secret, written into the compose files like `SMTP_PASSWORD`. |

### Reverse proxies and `ENGAGE_TRUSTED_PROXY_COUNT`

In `local`, Engage reads each client's address from `X-Forwarded-For`, counting `ENGAGE_TRUSTED_PROXY_COUNT` entries from the right. Each hop that adds an entry counts once, and Tutor's Caddy is one of them. The right value depends on `ENABLE_WEB_PROXY`:

- **Default (`ENABLE_WEB_PROXY=true`, Caddy faces the clients):** Caddy replaces any `X-Forwarded-For` the client sends with the client's own address, so there is one entry. Keep `1`.
- **`ENABLE_WEB_PROXY=false` (Tutor's Caddy sits behind your own TLS proxy or load balancer):** Caddy trusts the chain that proxy sends and adds its own entry. Set `1` plus the number of such proxies: `2` for one load balancer. Keep Caddy reachable only through that proxy. Caddy trusts every peer in this mode, so a client that reaches it directly can add entries that the count reads as its own address.
- **Do not raise the count while `ENABLE_WEB_PROXY=true` with a proxy in front.** Caddy then replaces the chain with the proxy's address, so no count can recover the client. Every client behind that proxy shares one rate-limit bucket.

`dev` publishes Engage's server directly, so the setting has no effect there.

---

## Running Plugin Tests

Run the test suite from the repository root. This is the same command CI uses, after `uv sync --locked --all-packages --group dev`:

```bash
DJANGO_DEBUG=1 DJANGO_SECRET_KEY=ci ENGAGE_ALLOW_INSECURE_DEV=1 uv run --locked --package tutor-contrib-engage --with pytest python -m pytest tutor-plugin/tests
```
