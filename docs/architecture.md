# Architecture & Product Scope

Engage keeps these boundaries:

- **Single Institution per Installation**: Engage is not a multi-tenant SaaS. Each college or university hosts its own isolated instance and database, so student records stay on infrastructure the institution runs.
- **Unified Identity Lifecycle**: Standalone web logins authenticate directly against the institution's LMS or upstream identity provider via OAuth 2.0. When an instructor or student launches Engage from an LMS course over LTI 1.3, the platform binds the launch subject `(registration, sub)` to their authenticated account.
- **Course-Aware Spaces & Residential Clubs**: Campus organizations can exist as independent student life clubs or bind dynamically to academic course contexts, cohorts, and learning spaces.
- **Audited Membership & Capacity Locking**: Membership rosters maintain clear roles (`officer`, `member`), approval workflows, and append-only audit histories. Event capacity changes use strict pessimistic row locks (`SELECT FOR UPDATE`) inside atomic database transactions to prevent race conditions and overbooking.
- **Hardware-Free Attendance & Check-In**: Supports walk-in attendance, roster RSVPs, a six-digit event PIN that officers can rotate and that is compared in constant time (`secrets.compare_digest`), QR check-in with a room code that rotates every 30 seconds, signed attendee passes scanned by officers, rate-limited check-in attempts (10/min), and personalized iCalendar (`.ics`) subscription feeds.
- **Involvement Record & Sharing**: Students see their clubs, attended events and officer seats by term at `/me/record`, with a print view. A learner can share a read-only link (up to five live at a time). It leaves out unlisted clubs and members-only events unless the learner includes them (see [Shared involvement records](privacy.md#73-shared-involvement-records)). Only a hash of the link token is stored, and the public page is not indexed or cached.
- **Staff & Officer Reports**: Daily campus and organization rollups, built by the background worker, feed `/manage/reports` for staff and `/clubs/<slug>/reports` for the officers of a club or course space. A course space's report also opens inside its course, at `/c/<context>/clubs/<slug>/reports`. The campus breakdown by club hides counts of 1 to 4.
- **Badges**: Staff define badge classes and rules in the Django admin. A daily job in the worker evaluates them (`service/src/engage/jobs/worker.py`), awards badges and notifies each learner who receives one. Awards appear on the involvement record and in `GET /api/v1/me/badges/`.
- **Installable, Offline App Shell Only**: The web app installs to a home screen and opens with no network, but only its app shell (the page and its bundles) is kept offline. Event lists and check-in passes are never stored on the device, so a shared computer shows nothing from the previous learner. Web push alerts need the [VAPID settings](configuration.md).
- **Top-Level Window Execution**: Engage runs in top-level browser tabs rather than embedded LMS iframes, safeguarding user sessions against modern browser third-party cookie restrictions (Chrome Privacy Sandbox, Apple Safari ITP, Firefox ETP).

## Components

- **Web app** (`frontend/`): a React 19 single-page app built with Vite. `make build` copies the bundle into the service package.
- **Service** (`service/`): Django 5.2 with Django REST Framework. The Django apps cover sign-in (`identity`), LTI launches and registration (`lti`), LMS roster mirrors (`connectors`), clubs (`organizations`), events and check-in (`events`), notifications, reports, badges, API tokens and webhooks (`integrations`), content reports (`moderation`), the installable app (`pwa`) and the audit log (`audit`).
- **Database:** PostgreSQL. Without `DATABASE_URL`, development and the default test target use SQLite.
- **Worker:** `engage_worker --loop` runs each pass in order: it recovers hung jobs, queues due course syncs, sends due reminders, expires waitlist offers, extends event series, ends officer terms, opens renewal windows, lapses clubs without renewal, rolls up recent days and evaluates badges once a day. It also runs `engage_purge_expired` every hour. Compose and Tutor set the poll interval to 30 seconds.
- **Reverse proxy:** Tutor's own Caddy proxy in an Open edX install. Compose expects a TLS reverse proxy in front of Engage.

## Repository layout

- `service/src/engage/`: the Django project (`project/`) and its apps. `service/tests/` holds the backend tests.
- `frontend/src/`: the React app. `frontend/e2e/` holds the Playwright specs.
- `tutor-plugin/`: the `tutor-contrib-engage` package and its tests in `tutor-plugin/tests/`.
- `moodle-plugin/local_engage/`: the Moodle plugin, with its own `INSTALL.md`.
- `compose.yml`, `compose.dev.yml` and `service/Dockerfile`: the container setup.
- `scripts/`: the local Moodle stack (`moodle-dev.sh`).
- `docs/`: the guides linked from the [README](../README.md).
