<div align="center">

# Engage

**An open-source alternative to commercial campus engagement platforms, run on your own servers.**

[Watch the demo](https://youtu.be/wlpfIZYqsyI) · [Try the demo](docs/install/demo.md) · [Docs](#documentation) · [Install](#install) · [Changelog](CHANGELOG.md)

[![License: AGPL-3.0-or-later](https://img.shields.io/badge/license-AGPL--3.0--or--later-blue)](LICENSE) [![Release](https://img.shields.io/github/v/release/Danyal-Faheem/engage)](https://github.com/Danyal-Faheem/engage/releases) [![CI](https://github.com/Danyal-Faheem/engage/actions/workflows/ci.yml/badge.svg)](https://github.com/Danyal-Faheem/engage/actions/workflows/ci.yml)

[![Engage on a 1280-pixel desktop, showing the student events list with event pictures and a "3 spots left" label, beside a 375-pixel phone showing a full event with a picture, free food and the learner's place on its waitlist, in the light theme](docs/images/hero-light.png)](https://youtu.be/wlpfIZYqsyI)

[Watch the 2-minute overview on YouTube](https://youtu.be/wlpfIZYqsyI)

</div>

Many campus engagement tools ask students to install another app and sign in to it before they can find a club or sign up for an event. Commercial platforms such as CampusGroups are sold by quote, and vendors in this market have changed hands several times since 2020. When a campus switches vendor, club member history has to move too, and users have reported losing it in the move. Engage takes a different approach: a web app that one campus runs on its own database and opens from the learning system its students already use.

## Try it in one command

You need Docker with Compose v2 and `make`. From a checkout of this repository, run:

```bash
make demo
```

Open http://localhost:8000 and choose **Try as a student**, **Try as an officer** or **Try as staff**. The demo uses fictional people and data and needs no password. The first run builds the image and takes a few minutes. In one test on a Mac with the image already built, a rerun took 35 seconds. `make demo-down` deletes the demo data and resets it.

> **Demo only.** The demo signs people in without a password and runs with `DJANGO_DEBUG=1`. Run it on your own machine, never on a server that other people can reach. The full guide is [Try it in one command](docs/install/demo.md).

## Why Engage

- **Your data stays on your servers.** Each installation serves one institution, with its own PostgreSQL database, secrets and sign-in settings. Students can download their data and delete their account. Attendance can be exported as CSV. Staff can issue read-only API tokens and signed webhooks for public campus events and listed clubs. See [Operations](docs/operations.md), [Privacy](docs/privacy.md) and [API tokens and webhooks](docs/integrations/api-tokens-and-webhooks.md).
- **No per-student software fee.** Engage is free software under AGPL-3.0-or-later, so its licence does not charge per student. You still pay for the servers or cloud it runs on, the database, the staff time to run and upgrade it, and any LMS setup. See [What you run](#what-you-run).
- **Built into the LMS students already use.** A course can launch Engage over LTI 1.3, and Engage opens in its own tab. Open edX (with the Tutor plugin), Moodle (with the `local_engage` plugin, marked stable, whose Connect page takes an invite pasted from Engage) and Canvas (with an LTI 1.3 developer key) are tested end to end: course launch, sign-in and roster sync. See [Open edX with Tutor](docs/install/open-edx-tutor.md), [Moodle](docs/lms/moodle.md), [Canvas](docs/lms/canvas.md) and [LMS placement](docs/lms-placement.md).
- **Not just the club president.** Any active officer of a club can run its events, check people in and see the roster. Officers of a co-hosting club can do the same for a shared event. Staff review new clubs and renewals and, when `ENGAGE_EVENT_APPROVAL` asks for it, events too. See [Architecture](docs/architecture.md) and [Configuration](docs/configuration.md).
- **Records built from real check-ins.** Students check in with the code on the event screen, and officers check people in by hand or from a Present screen. When a seat opens, the next person on the waitlist is seated, or offered the seat for a limited time, depending on the event. The involvement record and badge rules draw on these records. See [Architecture](docs/architecture.md) and [Reports and exports](docs/features/reports-and-exports.md).

## Feature tour

### For students

- **Find and join events.** Browse and search upcoming events, filter by free food, RSVP, and follow clubs. Events show their picture, or a coloured tile when they have none. After you RSVP to an online event, its page shows a join link, and every event can show accessibility notes. A full event takes a waitlist, and each person sees their place in line. Every event has an `.ics` download, and each learner can have a personal calendar feed that can be turned off.

  ![Events list on a 375-pixel phone in the light theme, scrolled to the first events, with a picture on each row and "3 spots left" on one of them](docs/images/events-phone-375-light.png) ![Event detail on a 375-pixel phone in the light theme for a full event with a picture and free food, showing the learner's place on the waitlist](docs/images/event-detail-phone-375-light.png)

- **Join clubs and follow them.** A student can follow a club without joining, or request to join and wait for an officer to approve. A club page shows when the club meets and up to three links. Members, officers and staff also see the group chat link there, and everyone else does not.

  ![Club page on a 1280-pixel screen in the light theme, full page, as a member sees it: the meeting time, the Member badge, club updates, and the About section with a build log link and the group chat link](docs/images/club-page-1280-light.png)

- **Keep an involvement record.** `/me/record` lists clubs, attended events and officer seats by term, with a print view. A learner can share a read-only link, up to five at a time. It leaves out unlisted clubs and members-only events unless the learner includes them. Badges appear there once a daily job awards them.

  ![Involvement record on a 1280-pixel screen in the light theme, listing a badge and a learner's clubs and officer seats by term](docs/images/involvement-record-1280-light.png)

- **Get reminders and updates.** Learners get an inbox, email, reminders 24 hours and 1 hour before an event, a notice when an event they marked Interested is cancelled or moved, and web push on up to ten devices once the VAPID keys are set. Emails about registrations, cancellations, waitlists and event reviews cannot be turned off.
- **What's on this week.** The Clubs home has a Happening soon row with up to six of this week's events, soonest first, each with its picture. Event lists and event pages say how many spots are left once an event is nearly full.
- **Rate an event you attended.** For 14 days after it ends, a student who checked in can rate it from 1 to 5 and leave an optional comment. Club officers see ratings without names. Campus staff can see who sent each one.
- **Use it like an app.** The web app installs to a home screen. Only the app shell is kept offline. Event lists and check-in passes are never stored on the device.

### For club officers

- **Run check-in on a shared screen.** The Present screen shows a QR code and a room code that changes every 30 seconds, with a countdown to the next code. The six-digit PIN stays hidden until the officer chooses to show it. Check-in opens 30 minutes before the start and closes when the event ends, and repeated wrong codes are limited.

  ![Animated: the officer's Present screen shows a room code and a countdown, then a student's phone opens the check-in page, taps Check in and sees "You're checked in." 640 by 520 pixels, light theme](docs/images/checkin.gif)

- **Print a poster for an event.** The poster shows the event's picture, date and place. Its QR code opens the event page, never the check-in code.

  ![Event poster page on a 1280-pixel screen in the light theme, full page, for Intro to ROS 2 Build Night: a printable poster with the event's picture, date, place and a QR code, below a Print poster button](docs/images/event-poster-1280-light.png)

- **Manage members and the roster.** Members request to join, and officers approve or decline. Officers see the roster and the waitlist, check people in by hand, and can ask RSVP questions and waiver agreements.
- **Edit and duplicate events.** Change an event's title, time, place, capacity or details after it is created, or copy it onto its next date as a new draft. People who RSVP'd or marked Interested get a notice when the time or place changes.
- **Post updates to members.** Club announcements go to all members or to officers only.
- **Finish the club page.** A checklist on the club page shows what is left to fill in.
- **See feedback without names.** As soon as an event has ended, its page shows how many people answered. From five answers on it also shows the average, the ratings and the comments. Officers can still [work out what one person sent](docs/privacy.md#82-event-feedback).
- **Hand over the role.** Officer positions have terms and handover notes. Past officer seats stay on the involvement record.

### For staff and IT

- **Approve clubs, renewals and events.** Staff review club applications and renewals, with a renewal grace period, and review events when approval is on. Three reports from active members hide an update until staff review it. Events and clubs are never hidden automatically.
- **Bring history from another system.** Staff import clubs, people, memberships, officers, past events and attendance from CSV or XLSX files, and review every row before anything is written. People are in their clubs before they ever sign in, and get no message until they do. See [Imports](docs/features/imports.md).
- **Read campus reports.** Reports are built from daily rollups, and the campus breakdown by club hides counts from 1 to 4. Attendance can be exported as CSV.

  ![Staff reports page on a 1280-pixel screen in the light theme, full page, showing campus activity by day, events by category and clubs by check-ins](docs/images/reports-1280-light.png)

- **Connect the LMS.** For Moodle, an administrator pastes an invite into the Connect page and presses Connect, with no shell needed. For Open edX, the Tutor plugin sets up the tool, sign-in and the demo course. Rosters sync every six hours by default, and a platform's membership change can queue an earlier sync.

  ![Moodle Connect to Engage page on a 1280-pixel screen in the light theme, where an administrator pastes an invite and connects Engage](docs/images/moodle-connect-1280-light.png)

  ![Engage course space opened from the Open edX demo course on a 1280-pixel screen in the light theme, showing the course card and the message "No clubs are linked to this course yet."](docs/images/openedx-launch-1280-light.png)

- **Link previews.** Optional link previews for public events and clubs (`ENGAGE_LINK_PREVIEWS`), off by default. See [privacy](docs/privacy.md), section 7.2.
- **Issue API tokens and webhooks.** Read-only tokens and signed webhooks cover public campus events and listed clubs. Webhook signatures use HMAC-SHA256.
- **Sign in with the institution's accounts.** Learners can sign in with an institutional OIDC or SAML 2.0 identity provider. That is tested so far only against a built-in test IdP. Moodle sign-in uses the `local_oauth2` plugin, or Moodle's core OAuth 2 server on a new Moodle 5.3+ site. See [Moodle](docs/lms/moodle.md#sign-in-options).

## What Engage does and doesn't do (yet)

| Need | Engage today | Notes |
| --- | --- | --- |
| Native iOS or Android app | No | An installable web app, with web push on up to ten devices. |
| Student information system (SIS) sync | No | Rosters come from LMS courses, not from the SIS. |
| Payments, tickets or budgets | No | Not built. |
| Elections | No | Not built. |
| Official co-curricular transcript | No | The involvement record lists what Engage recorded: check-ins, memberships, officer seats and badges. It is not an official transcript. |
| Offline check-in | No | Only the app shell is kept offline. Event lists and check-in passes are never stored on the device. |
| LMS launch over LTI 1.3 | Yes, for Open edX, Moodle and Canvas | Canvas was checked with a by-hand LTI key (teacher and student launches) on a self-hosted Canvas. Canvas Dynamic Registration is not checked yet. |
| Waitlists | Yes | Set per event: seat the next person automatically, or offer the seat for a limited time. |
| Club applications, renewals and event approval | Yes | Staff review, with a renewal grace period and `ENGAGE_EVENT_APPROVAL`. |
| API and webhooks | Yes, public data only | Read-only tokens and signed webhooks for public campus events and listed clubs. |
| Institutional sign-in with OIDC or SAML 2.0 | Yes, tested against a built-in test IdP only | Not yet tested against a staging institutional provider. |
| Accessibility | Self-assessed | A WCAG 2.2 AA self-assessment. Manual screen-reader audits are still in progress. |

## Install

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

Expected result: `engage_doctor` reports no failures (warnings are listed), and Gunicorn serves on `127.0.0.1:8000` for a reverse proxy on the same host. Start the worker as well, as described in the guide, and create the first staff account with `python service/manage.py createsuperuser`. Sign in at `/admin/login/` with that account. Full guide: [Standalone Python](docs/install/standalone.md).

### Moodle (local development stack)

Needs Docker, git, `uv`, `npm`, Node.js, Python 3, `openssl`, `perl` and `curl`. This starts Moodle and Engage on localhost with a demo course:

```bash
make moodle-dev
scripts/moodle-dev.sh creds
```

Expected result: Moodle answers at `http://localhost:8120` and Engage at `http://localhost:8140`. Sign in to Moodle as `student1` and open the "Engage" activity, which opens in a new tab. `creds` prints where the random passwords are stored. For Moodle 5.3, run `MOODLE_BRANCH=MOODLE_503_STABLE make moodle-dev` and `scripts/moodle-dev.sh creds --branch MOODLE_503_STABLE`. Moodle 5.3 answers on port 8121. Full guide: [Moodle](docs/lms/moodle.md).

### Moodle on a real site, and Canvas

Set these up in each platform's admin pages. For Moodle, install the `local_engage` plugin and use the Connect wizard, which needs no shell: [Moodle](docs/lms/moodle.md). Install the `local_engage-<version>.zip` attached to the GitHub Release, or copy `moodle-plugin/local_engage` from a checkout into place. For Canvas, create the developer keys and the login provider by hand. Canvas also needs `manage.py` commands to list and sync courses: [Canvas](docs/lms/canvas.md).

### What you run

Engage is not a hosted service, and each institution runs its own copy. You provide a server or VM (or a Compose host), a PostgreSQL database, a TLS reverse proxy (Tutor's proxy does this for an Open edX install), an SMTP server if email should be sent (`EMAIL_HOST`), backups, and the staff time to upgrade and support it. The LMS side needs its own admin work: developer keys and a login provider for Canvas, and the plugin and Connect step for Moodle.

## Platforms and sign-in

| Platform | What connects | Status |
| --- | --- | --- |
| Open edX | `tutor-contrib-engage` Tutor plugin: LTI 1.3 tool, Open edX sign-in, roster sync, demo course | Run with Tutor 22.0.2 in `tutor dev` and `tutor local`. A remote HTTPS install is not yet verified. |
| Moodle 4.5 LTS, 5.2 and 5.3 LTS | `local_engage` plugin (GPL-3.0-or-later): Dynamic Registration, Connect wizard, roster sync, Deep Linking picker | Stable (`MATURITY_STABLE`) since v0.2.0. Tested end to end on Moodle 4.5 and 5.3 in moodle-docker; plugin CI runs on 4.5, 5.2 and 5.3. |
| Canvas | LTI 1.3 tool by Dynamic Registration or by hand; Canvas sign-in and roster connector set up by hand | Tested end to end on a self-hosted Canvas (September 2022 build): course launch as teacher and student, Canvas sign-in, roster sync, RSVP and check-in. Not checked yet: Dynamic Registration, Deep Linking, a hosted instructure.com Canvas. |

Moodle sign-in uses the `local_oauth2` plugin, or, on a new Moodle 5.3+ site, Moodle's core OAuth 2 server. A direct core sign-in receives no name or email, so the new account is named "Campus Member". See [Moodle](docs/lms/moodle.md#sign-in-options).

How it behaves:

- **One institution per installation.** Installs are not shared. Each one has its own database, secrets and sign-in settings.
- **LTI launches are tied to the LMS account.** A launch links to the LMS user that sent it. If the Engage account signed in is a different person, Engage shows an account-linking error instead of merging them.
- **Engage opens in its own tab.** A course link opens Engage in a new top-level window, not inside an LMS frame. The session cookie is `SameSite=Lax`. See [LMS placement](docs/lms-placement.md).
- **Storage is yours to choose.** Uploaded club images can be kept on disk or in an S3-compatible bucket (`ENGAGE_MEDIA_BACKEND`). The S3 backend is not covered by automated tests.
- **Grades are limited.** Engage sends no grades to an LMS except attendance scores for events linked to a gradebook column (LTI AGS).

## Architecture

- **Web app:** a React 19 and TypeScript single-page app styled with Tailwind CSS 4. Its production build is bundled into the container image and the wheels that `make build` creates. A plain `pip install ./service` does not include it.
- **API:** Django 5.2 and Django REST Framework on Python 3.11. The OpenAPI schema is at `/api/v1/schema/`. It is open to anyone when `DJANGO_DEBUG=1`, and to staff accounts otherwise.
- **Database:** PostgreSQL. CI and the PostgreSQL test target use PostgreSQL 16. Without `DATABASE_URL`, development falls back to SQLite.
- **Worker:** `engage_worker --loop` runs the durable job queue, course syncs, LTI score passback, outbound email, reminders, rollups, badge evaluation and purges. Compose and Tutor run it as the `engage-worker` service.
- **Repository:** `service/` (the `engage-service` Django package), `frontend/` (the React app), `tutor-plugin/` (`tutor-contrib-engage`), `moodle-plugin/local_engage/`, `docs/`, `scripts/` (the local Moodle stack), and `compose.yml`. The one-command demo is `compose.demo.yml`.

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
| `ENGAGE_SECRETS_KEY` | Fernet key that encrypts the LTI signing key, check-in PINs and room-code secrets, calendar feed links, webhook signing secrets, and stored connector and sign-in provider secrets. Back it up separately from the database. |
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
- **Event feedback.** One rating and an optional comment per student and event, kept while the event exists. Officers see results without names, once the event has ended and five people have answered. Campus staff can see who sent each answer.
- **Event answers.** RSVP answers are kept until `ENGAGE_EVENT_ANSWER_RETENTION_DAYS` (90 days by default) after the event ends.
- **Notifications.** Inbox items are kept for 180 days. Email copies are kept for 30 days after they are sent or fail. Web push subscriptions are kept per device, up to ten per user.
- **Uploaded images.** Club logos and covers, kept on disk or in S3. Images that no club uses are deleted 30 days after they are replaced or, if never used, 30 days after upload.
- **Moodle cohorts.** Cohort memberships, for tracked cohorts only.
- **Audit events.** Append-only, kept for `ENGAGE_AUDIT_RETENTION_DAYS` (730 days by default).
- **Sync records.** Sync jobs store counters and error codes, not learner data.

## Security and privacy

- The LTI signing key, check-in PINs and room-code secrets, calendar feed links, webhook signing secrets, and stored connector and sign-in provider secrets are encrypted with `ENGAGE_SECRETS_KEY`.
- PIN, feed-token and metrics-token checks use constant-time comparison (`secrets.compare_digest`).
- API tokens are stored as SHA-256 digests, and record-share links are stored as hashes.
- The web service connects with a non-superuser database role, which `engage_doctor` checks. The container runs as UID 999.
- Audit events are append-only. The model refuses updates, and the admin is read-only.
- Webhooks are signed with HMAC-SHA256 and refuse private and local addresses.
- Rate limits cover sign-in, check-in, exports, calendar feeds and links, API-token reads, feedback, push subscriptions, attendance corrections and co-host changes. In production with the default database cache, only these scoped limits apply. Set `ENGAGE_CACHE_URL` or `ENGAGE_CACHE_DIR` to turn on the general API limits.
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
| [Try it in one command](docs/install/demo.md) | The `make demo` demo with fictional data (not for production) |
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
| [Clubs and officers](docs/features/clubs-and-officers.md) | Officer positions, appointments and who may make them |
| [Imports](docs/features/imports.md) | Bringing clubs, people and history from another system |
| [Import files](docs/import/README.md) | The columns of each file, sign-in IDs and templates |
| [Changelog](CHANGELOG.md) | What changed in each release, and the upgrade steps |
| [Operations](docs/operations.md) | Health checks, upgrades, backups, retention and course data |
| [Development](docs/development.md) | Test commands, tooling and the fake LMS harness |
| [Privacy](docs/privacy.md) | Operator data handling and retention |
| [Accessibility](docs/accessibility-vpat.md) | Accessibility conformance self-assessment |

## Status and known gaps

Engage v0.4.0 is the latest stable release. The [CHANGELOG](CHANGELOG.md) lists what changed and any upgrade steps. Each `v*` tag runs the [release workflow](.github/workflows/release.yml). When its checks pass, the workflow publishes a GitHub Release with the `engage-service` and `tutor-contrib-engage` wheels and source distributions, the `local_engage-<version>.zip` Moodle plugin, and a multi-architecture container image on GHCR at `ghcr.io/danyal-faheem/engage`. The packages are not on PyPI. The workflow does not set the GHCR package's visibility, so check it on GitHub before you expect anonymous pulls. The quick starts above build from a checkout and do not need the image.

- Not yet verified: a remote HTTPS Open edX install, Canvas Dynamic Registration and Deep Linking, an institutional SAML or OIDC identity provider in staging, and HTTPS Moodle Deep Linking.
- Brightspace Dynamic Registration is untested.
- Manual screen-reader audits (VoiceOver, NVDA and JAWS) are still in progress. Automated accessibility checks run on every change.

## License

Engage is free software under the GNU Affero General Public License, version 3 or later (AGPL-3.0-or-later). See [LICENSE](LICENSE). The Moodle plugin in `moodle-plugin/local_engage/` is licensed GPL-3.0-or-later, as Moodle requires for plugins. It talks to Engage only over HTTP and LTI and shares no code with the service.

Engage is an independent open-source project and is not affiliated with Encoura (formerly Anthology / Campus Labs) or its Engage product.
