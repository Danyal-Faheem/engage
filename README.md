# Engage

Self-hosted campus engagement for clubs, events, check-in and student involvement records.

Engage is a web app that one college or university runs for its own students. Students find clubs and events, RSVP, check in, and keep a record of what they took part in. Officers manage rosters, waitlists and announcements, and staff review new clubs, events and reports. Engage opens from Open edX, Moodle or Canvas over LTI 1.3, and it signs people in with the institution's own accounts.

Each installation serves one institution and keeps its data in a PostgreSQL database that the institution runs. Engage is free software under the AGPL-3.0-or-later license.

![Events list on a 1280-pixel screen in the light theme, showing upcoming campus events for a learner](docs/images/events-list-1280-light.png)

## Status

Engage v0.2.0 is the first stable release. Each `v*` tag runs the [release workflow](.github/workflows/release.yml). When its checks pass, the workflow publishes a GitHub Release for that version with:

- the `engage-service` and `tutor-contrib-engage` wheels and source distributions, built by `make build`;
- `local_engage-<version>.zip`, the Moodle plugin;
- a multi-architecture (amd64 and arm64) container image on GHCR, `ghcr.io/danyal-faheem/engage`, tagged `v0.2.0`, `0.2.0`, `0.2` and `latest`.

The packages are not on PyPI. The workflow does not set the GHCR package's visibility, so check it on GitHub before you expect anonymous pulls. The quick starts below build from a checkout and do not need the image. The [CHANGELOG](CHANGELOG.md) lists what changed and any upgrade steps. [Operations](docs/operations.md) has the upgrade procedure.

## Who it is for

- **Students** browse clubs and events on a phone, RSVP or join a waitlist, check in, follow clubs, and get reminders. They can download their data and delete their account.
- **Club officers** approve members, run waitlists and event questions, run check-in on a shared screen, post updates and read their club's reports.
- **Staff and advisers** approve new clubs and renewals, review events when approval is on, work the content-report queue, and read campus-wide reports.
- **LMS and IT administrators** install Engage beside the LMS, connect the roster sync, set up sign-in providers, and issue API tokens and webhooks to other systems.
- **Product managers and developers** evaluating Engage can use the feature list below as the statement of what ships. The [documentation table](#documentation) lists the guides for setup and internals.

## Features

Each entry describes what the code does today. The linked guides have the details.

- **Clubs.** Students apply to start a club, founders confirm it, and staff review it. Clubs have officer positions with terms, and a renewal window opens each term with a grace period. Members request to join and officers approve or decline. Students can follow a club without joining.
  ![Club page on a 1280-pixel screen in the light theme, as a member sees it, with the Member badge, Leave club and club updates](docs/images/club-page-1280-light.png)
- **Events.** Events can repeat as a series. A full event takes a waitlist, and offers expire. Officers can ask RSVP questions and agreements, add co-hosts, and send events to staff review when `ENGAGE_EVENT_APPROVAL` asks for it. Capacity changes lock the event row, so seats are not oversold.
  ![Events list on a 375-pixel phone in the light theme, showing the next event and the upcoming list](docs/images/events-phone-375-light.png) ![Event detail on a 375-pixel phone in the light theme for a full event, with the Join waitlist button](docs/images/event-detail-phone-375-light.png)
- **Check-in.** Officers check people in by hand, or run a Present screen that shows a room code (a new code every 30 seconds) and a six-digit PIN. Learners can check themselves in with the code shown at the event. Each registered learner can show a signed attendee pass that officers scan. Check-in opens 30 minutes before the start and closes when the event ends. Repeated wrong codes are limited.
  ![Present check-in screen on a 1280-pixel screen in the light theme, with a QR code and a room code that changes every 30 seconds](docs/images/checkin-present-1280-light.png)
- **Announcements and notifications.** Club updates go to all members or to officers only. Learners get an inbox, email, reminders 24 hours and 1 hour before an event, and web push on up to ten devices once the VAPID keys are set. Optional emails carry a one-click unsubscribe header (`List-Unsubscribe`) when `ENGAGE_PUBLIC_BASE_URL` is set. Registration, cancellation, waitlist and event-review emails cannot be turned off.
- **Calendars.** Each learner has a personal `.ics` feed link that can be turned off. Every event has an `.ics` download. An operator can turn on public campus and club feeds with `ENGAGE_PUBLIC_CALENDAR`.
- **Involvement record and badges.** `/me/record` lists clubs, attended events and officer seats by term, with a print view. A learner can share a read-only link, up to five at a time. Staff define badge classes and rules in the admin. A daily job awards them and tells the learner.
  ![Involvement record on a 1280-pixel screen in the light theme, listing a badge and a learner's clubs and officer seats by term](docs/images/involvement-record-1280-light.png)
- **Reports and exports.** Campus and club reports are built from daily rollups. Campus breakdowns hide counts from 1 to 4. Attendance can be exported as CSV.
  ![Staff reports page on a 1280-pixel screen in the light theme, showing campus activity by day, with counts of 1 to 4 shown as fewer than 5](docs/images/reports-1280-light.png)
- **Content reports.** Anyone signed in who can see an update, an event or a club can report it. Three reports from active members hide an update until staff review it. Events and clubs are never hidden automatically.
- **API tokens and webhooks.** Staff issue read-only API tokens for published campus events and listed clubs. Webhooks send signed JSON when public campus events change, when people register for or check in to them, and when memberships of listed clubs change.
- **Installable app.** The web app installs to a home screen. Only the app shell (the page and its bundles) is kept offline. Event lists and check-in passes are never stored on the device.

## Platforms and sign-in

| Platform | What connects | Status |
| --- | --- | --- |
| Open edX | `tutor-contrib-engage` Tutor plugin: LTI 1.3 tool, Open edX sign-in, roster sync, demo course | Run with Tutor 22.0.2 in `tutor dev` and `tutor local`. A remote HTTPS install is not yet verified. |
| Moodle 4.5 LTS, 5.2 and 5.3 LTS | `local_engage` plugin (GPL-3.0-or-later): Dynamic Registration, Connect wizard, roster sync, Deep Linking picker | Tested on Moodle 4.5 and 5.3 in moodle-docker. Plugin CI runs on 4.5, 5.2 and 5.3. |
| Canvas | LTI 1.3 tool by Dynamic Registration or by hand; Canvas sign-in and roster connector set up by hand | Not yet run against a live Canvas instance. |

Sign-in can also use an institutional OIDC or SAML 2.0 identity provider, tested so far only against a built-in test IdP. Moodle sign-in uses the `local_oauth2` plugin, or, on a new Moodle 5.3+ site, Moodle's core OAuth 2 server. A direct core sign-in receives no name or email, so the new account is named "Campus Member". See [Moodle](docs/lms/moodle.md#sign-in-options).

![Moodle Connect to Engage page on a 1280-pixel screen in the light theme, where an administrator pastes an invite and connects Engage](docs/images/moodle-connect-1280-light.png)

## How it differs

- **One institution per installation.** Installs are not shared. Each one has its own database, secrets and sign-in settings.
- **LTI launches are tied to the LMS account.** A launch links to the LMS user that sent it. If the Engage account signed in is a different person, Engage shows an account-linking error instead of merging them.
- **Engage opens in its own tab.** A course link opens Engage in a new top-level window, not inside an LMS frame. The session cookie is `SameSite=Lax`, so the browser does not send it inside a cross-site frame. See [LMS placement](docs/lms-placement.md).
- **Storage is yours to choose.** Uploaded club images can be kept on disk or in an S3-compatible bucket (`ENGAGE_MEDIA_BACKEND`). The S3 backend is not covered by automated tests.

## What it does not do

- It is not a hosted service. Each institution runs its own copy.
- It does not mirror LMS changes instantly. Course rosters sync every six hours by default. Moodle change nudges, LTI launches and sign-ins by linked learners can queue earlier syncs.
- It sends no grades to an LMS except attendance scores for events that are linked to a gradebook column (LTI AGS).
- There is no native mobile app. The web app installs to a home screen.

## Known gaps

- Not yet verified: a remote HTTPS Open edX install, a live Canvas instance, an institutional SAML or OIDC identity provider in staging, and HTTPS Moodle Deep Linking.
- Brightspace Dynamic Registration is untested.
- Course-space reports are available through the API only. There is no screen for them.
- Manual screen-reader audits (VoiceOver, NVDA and JAWS) are still in progress. Automated accessibility checks run on every change.

## Quick start

Each path starts from a checkout of this repository. The guides cover the other options.

### Open edX with Tutor

Build Engage from your checkout, then launch a local platform over plain HTTP. The plugin pins Tutor 22.0.2, so installing it replaces any other Tutor version in that environment.

```bash
pip install -e ./tutor-plugin
tutor plugins enable engage
tutor config save --set ENGAGE_SOURCE_DIR="$PWD" --set ENGAGE_INSECURE_LOCAL=true
tutor images build engage
tutor local launch
export DJANGO_SUPERUSER_PASSWORD='<a strong password>'
tutor local exec -T -e DJANGO_SUPERUSER_PASSWORD engage python service/manage.py createsuperuser --noinput --email <address>
```

`tutor local launch` asks "Are you configuring a production platform?". Answer `n`, which sets plain HTTP. `ENGAGE_INSECURE_LOCAL=true` relaxes cookie settings for plain HTTP only and is for local testing, never production. Without it, the first admin sign-in fails with a 403.

Expected result: `tutor local launch` finishes its init tasks, the superuser command prints "Superuser created successfully.", and Engage answers at `http://engage.local.openedx.io`. Sign in at `/admin/login/` with the account you created; that session also signs you in to the app.

For `tutor dev` (the development stack on port 8010 with live source mounting), the demo course, and roster sync, see the full guide: [Open edX with Tutor](docs/install/open-edx-tutor.md).

![Engage course space opened from the Open edX demo course on a 1280-pixel screen in the light theme, showing the course card and the message "No clubs are linked to this course yet."](docs/images/openedx-launch-1280-light.png)

### Docker Compose

Put Engage behind a TLS reverse proxy. Compose binds Engage to `127.0.0.1` and trusts one proxy by default.

```bash
cp .env.example .env
python3 -c "import base64, os, secrets; print('DJANGO_SECRET_KEY=' + secrets.token_hex(32)); print('ENGAGE_SECRETS_KEY=' + base64.urlsafe_b64encode(os.urandom(32)).decode())"
docker compose build && docker compose run --rm engage-init
docker compose up -d engage engage-worker
docker compose exec engage python service/manage.py createsuperuser
```

Before the third command, paste the two generated values into `.env` and fill in `POSTGRES_ADMIN_PASSWORD`, `ENGAGE_DB_PASSWORD`, `APP_PUBLIC_HOSTS` (the host name users type) and `ENGAGE_PUBLIC_BASE_URL` (the public `https://` address). Compose refuses to run until `DJANGO_SECRET_KEY`, `ENGAGE_SECRETS_KEY`, `POSTGRES_ADMIN_PASSWORD` and `ENGAGE_DB_PASSWORD` are set, and `engage-init` fails until `ENGAGE_PUBLIC_BASE_URL` is set. The second line produces a Fernet key in the same format as `Fernet.generate_key()`.

Expected result: `docker compose ps` shows `engage` as healthy, and `curl http://127.0.0.1:8000/healthz` returns `{"status": "ok"}` (set `ENGAGE_PORT` to change the port). Sign in at `/admin/login/` with the account you created. Learners can sign in only after you add a login provider or connect an LMS. Users reach Engage through your HTTPS proxy. Full guide: [Docker Compose](docs/install/docker-compose.md).

### Standalone Python

Requires Python 3.11, Node.js 22 with npm, and a PostgreSQL server. Set the environment variables first, as listed in steps 3 and 4 of the [standalone guide](docs/install/standalone.md#step-by-step-installation).

```bash
python3.11 -m venv .venv && . .venv/bin/activate && pip install ./service
(cd frontend && npm ci && npm run build)
export ENGAGE_BASE_DIR="$PWD/service" ENGAGE_SPA_DIR="$PWD/frontend/dist"
python service/scripts/ensure_db_role.py
python service/manage.py migrate --noinput && python service/manage.py createcachetable && python service/manage.py collectstatic --noinput
python service/manage.py engage_rotate_tool_key --if-missing && python service/manage.py engage_doctor
gunicorn --bind 127.0.0.1:8000 --workers 3 --logger-class engage.project.gunicorn_logging.RedactingGunicornLogger engage.project.wsgi:application
```

Expected result: `engage_doctor` reports no failures (warnings are listed), and Gunicorn serves on `127.0.0.1:8000` for a reverse proxy on the same host. Start the worker as well, as described in the guide, and create the first staff account with `python service/manage.py createsuperuser`. Sign in at `/admin/login/` with that account. Learners can sign in only after you add a login provider or connect an LMS. Full guide: [Standalone Python](docs/install/standalone.md).

### Moodle (local development stack)

Needs Docker, git, `uv`, `npm`, Node.js, Python 3, `openssl`, `perl` and `curl`. This starts Moodle and Engage on localhost with a demo course:

```bash
make moodle-dev
scripts/moodle-dev.sh creds
```

Expected result: Moodle answers at `http://localhost:8120` and Engage at `http://localhost:8140`. Sign in to Moodle as `student1` and open the "Engage" activity, which opens in a new tab. `creds` prints where the random passwords are stored. For Moodle 5.3, run `MOODLE_BRANCH=MOODLE_503_STABLE make moodle-dev` and `scripts/moodle-dev.sh creds --branch MOODLE_503_STABLE`. Moodle 5.3 answers on port 8121. Full guide: [Moodle](docs/lms/moodle.md).

### Moodle on a real site, and Canvas

Set these up in each platform's admin pages. For Moodle, install the `local_engage` plugin and use the Connect wizard, which needs no shell: [Moodle](docs/lms/moodle.md). Install the `local_engage-<version>.zip` attached to the GitHub Release, or copy `moodle-plugin/local_engage` from a checkout into place. For Canvas, create the developer keys and the login provider by hand. Canvas also needs `manage.py` commands to list and sync courses: [Canvas](docs/lms/canvas.md).

## Architecture

- **Web app:** a React 19 and TypeScript single-page app styled with Tailwind CSS 4. Its production build is bundled into the container image and the wheels that `make build` creates. A plain `pip install ./service` does not include it.
- **API:** Django 5.2 and Django REST Framework on Python 3.11. The OpenAPI schema is at `/api/v1/schema/`. It is open to anyone when `DJANGO_DEBUG=1`, and to staff accounts otherwise.
- **Database:** PostgreSQL. CI and the PostgreSQL test target use PostgreSQL 16. Without `DATABASE_URL`, development falls back to SQLite.
- **Worker:** `engage_worker --loop` runs the durable job queue, course syncs, LTI score passback, outbound email, reminders, rollups and purges. Compose and Tutor run it as the `engage-worker` service.
- **Proxy:** Tutor's own Caddy proxy terminates TLS in an Open edX install. With Compose, a TLS reverse proxy sits in front of Engage.
- **Repository:** `service/` (the `engage-service` Django package), `frontend/` (the React app), `tutor-plugin/` (`tutor-contrib-engage`), `moodle-plugin/local_engage/`, `docs/`, `scripts/` (the local Moodle stack), and `compose.yml`.

More in [docs/architecture.md](docs/architecture.md).

## Configuration

Eight settings cover most installs. The full reference is [docs/configuration.md](docs/configuration.md).

| Variable | Purpose |
| --- | --- |
| `DJANGO_SECRET_KEY` | Signing secret. Required when `DJANGO_DEBUG=0`. |
| `DJANGO_DEBUG` | `0` in production. |
| `DATABASE_URL` | PostgreSQL URL for the runtime role. Required when `DJANGO_DEBUG=0`. |
| `APP_PUBLIC_HOSTS` | Host names Engage answers to. |
| `ENGAGE_PUBLIC_BASE_URL` | Public `https://` address. Launch and registration URLs are built from it. |
| `ENGAGE_SECRETS_KEY` | Fernet key that encrypts check-in PINs and room-code secrets, calendar feed links, webhook signing secrets, and stored connector and sign-in provider secrets. Back it up separately from the database. |
| `ENGAGE_TRUST_PROXY` | `1` when Engage runs behind a TLS reverse proxy. |
| `EMAIL_HOST` | SMTP server for outbound email. |

## Operations

- **Upgrades.** Back up the database, the media files and `ENGAGE_SECRETS_KEY`. Apply migrations with the init task, then run `python service/manage.py engage_doctor --strict`. Each release lists its upgrade steps in the [CHANGELOG](CHANGELOG.md). See [docs/operations.md](docs/operations.md).
- **Health and metrics.** `GET /healthz` reports service status. `GET /metrics` serves Prometheus text only when `ENGAGE_METRICS_TOKEN` is set.
- **Retention.** The worker runs `engage_purge_expired` hourly. It removes expired sign-in and check-in state, and rows past their retention periods such as `ENGAGE_AUDIT_RETENTION_DAYS`.
- **Backups.** Take a `pg_dump` and copy the media directory. Store `ENGAGE_SECRETS_KEY` separately from both.

## What Engage stores

- **Campus records.** Learner accounts, club memberships, event registrations and attendance. Erasing an account keeps these as institutional history under the name "Former member".
- **LMS roster copies.** For tracked courses only: the LMS account ID, username, enrolment role and dates, and group memberships. Nothing is copied for untracked courses. See [privacy](docs/privacy.md#2-what-is-copied-from-the-lms-per-user).
- **Event answers.** RSVP answers are kept until `ENGAGE_EVENT_ANSWER_RETENTION_DAYS` (90 days by default) after the event ends.
- **Notifications.** Inbox items are kept for 180 days. Email copies are kept for 30 days after they are sent or fail. Web push subscriptions are kept per device, up to ten per user.
- **Uploaded images.** Club logos and covers, kept on disk or in S3. Images that no club uses are deleted 30 days after they are replaced or, if never used, 30 days after upload.
- **Moodle cohorts.** Cohort memberships, for tracked cohorts only.
- **Audit events.** Append-only, kept for `ENGAGE_AUDIT_RETENTION_DAYS` (730 days by default).
- **Sync records.** Sync jobs store counters and error codes, not learner data.

## Security and privacy

- Check-in PINs and room-code secrets, calendar feed links, webhook signing secrets, and stored connector and sign-in provider secrets are encrypted with `ENGAGE_SECRETS_KEY`.
- PIN, feed-token and metrics-token checks use constant-time comparison (`secrets.compare_digest`).
- API tokens are stored as SHA-256 digests, and record-share links are stored as hashes.
- The web service connects with a non-superuser database role, which `engage_doctor` checks. The container runs as UID 999.
- Audit events are append-only. The model refuses updates, and the admin is read-only.
- Webhooks are signed with HMAC-SHA256 and refuse private and local addresses.
- Rate limits cover sign-in, check-in, exports, calendar feeds and API-token reads. In production with the default database cache, only these scoped limits apply. Set `ENGAGE_CACHE_URL` or `ENGAGE_CACHE_DIR` to turn on the general API limits.
- A learner can download their data and delete their account. Deletion keeps memberships and attendance under the name "Former member".

Operators: read [docs/privacy.md](docs/privacy.md) for what is copied from the LMS and how long it is kept. The accessibility statement, a self-assessment against WCAG 2.2 AA, is [docs/accessibility-vpat.md](docs/accessibility-vpat.md).

## Development

```bash
make sync          # install the locked workspace and development tools
make test          # backend and tutor-plugin tests (SQLite)
make qa            # lint, typecheck, tests, API drift check and frontend checks
make frontend-install && (cd frontend && npx playwright install)   # once, before the end-to-end tests
make frontend-e2e  # Playwright end-to-end tests in Chromium, Firefox and WebKit
```

The full command list and the fake LMS harness are in [docs/development.md](docs/development.md).

## Documentation

| Guide | Covers |
| --- | --- |
| [Open edX with Tutor](docs/install/open-edx-tutor.md) | Install with the Tutor plugin |
| [Docker Compose](docs/install/docker-compose.md) | Install with Compose and a reverse proxy |
| [Standalone Python](docs/install/standalone.md) | Install in a virtualenv on a VM |
| [Configuration](docs/configuration.md) | Environment settings |
| [Architecture](docs/architecture.md) | Scope, components and repository layout |
| [LMS placement](docs/lms-placement.md) | Why Engage opens in a new tab, and framing rules |
| [Course connector](docs/integrations/course-connector.md) | Roster mirror, course spaces, recommendations, Deep Linking and grade passback |
| [LTI Dynamic Registration](docs/integrations/lti-dynamic-registration.md) | Registering an LMS from an invite URL |
| [API tokens and webhooks](docs/integrations/api-tokens-and-webhooks.md) | Token scopes, webhook events and signature checks |
| [Moodle](docs/lms/moodle.md) | The `local_engage` plugin, the Connect wizard and sign-in options |
| [Canvas](docs/lms/canvas.md) | Canvas setup with developer keys |
| [Reports and exports](docs/features/reports-and-exports.md) | Reports and CSV exports |
| [Calendar feeds](docs/features/calendar-feeds.md) | Personal and public calendar feeds |
| [Changelog](CHANGELOG.md) | What changed in each release, and the upgrade steps |
| [Operations](docs/operations.md) | Health checks, upgrades, backups, retention and course data |
| [Development](docs/development.md) | Test commands, tooling and the fake LMS harness |
| [Privacy](docs/privacy.md) | Operator data handling and retention |
| [Accessibility](docs/accessibility-vpat.md) | Accessibility conformance self-assessment |

## License

Engage is free software under the GNU Affero General Public License, version 3 or later (AGPL-3.0-or-later). See [LICENSE](LICENSE).

The Moodle plugin in `moodle-plugin/local_engage/` is licensed GPL-3.0-or-later, as Moodle requires for plugins. It talks to Engage only over HTTP and LTI and shares no code with the service.
