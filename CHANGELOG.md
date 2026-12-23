# Changelog

All notable changes to Engage are listed here, in [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) style. From v0.2.0 the versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.3.1] - 2026-12-23

This release contains security updates only. There are no feature changes.

### Upgrade notes

- **No new migrations.**
- **PostgreSQL 16.16.** `compose.yml`, `compose.demo.yml` and the Tutor plugin now use `postgres:16.16-bookworm` instead of `postgres:16.4-bookworm`. It reads the existing data directory, so no dump and restore is needed. Back up the database first, as for every upgrade.
- **Tutor:** follow the [Tutor upgrade procedure](docs/operations.md#standard-upgrade-procedure-tutor), which has the commands in order. It keeps Engage stopped while init runs, so do not use `tutor local launch`, which starts the new version first. Without `tutor config save`, `tutor local start` and `restart` keep using the old images. If you build Engage from source, build the image with `tutor images build engage` before you stop Engage.
- **If you set an image yourself,** your value overrides the new default, so change it: `ENGAGE_POSTGRES_IMAGE` and `ENGAGE_DOCKER_IMAGE` in Tutor, `ENGAGE_IMAGE` in Compose. For PostgreSQL use `postgres:16.16-bookworm`. The plain tags `postgres:16.16` and `postgres:16` are now built on a newer Debian that sorts text differently, which can damage the indexes of an existing database. If your data already ran on another Debian version, run `REINDEX DATABASE` and then `ALTER DATABASE ... REFRESH COLLATION VERSION` for each database.
- If you run your own PostgreSQL 16 server, update it to 16.16.
- **Standalone installs: update the operating system too.** Email over TLS uses the certificate authorities of the operating system, not certifi. Install its updates for `ca-certificates`, OpenSSL and Python.
- **Some certificate authorities are no longer trusted.** certifi removed Buypass Class 2 and Class 3, Certigna Root CA, QuoVadis Root CA 1 G3 and 3 G3, and three emSign roots. If your LMS or identity provider uses a certificate from one of them, Engage can no longer connect to it. Replace that certificate. Setting `REQUESTS_CA_BUNDLE` to a bundle that contains the authority is not a full substitute: it does not cover LTI grades and rosters of a platform registered by hand, such as the registration the Tutor plugin creates, or Open edX sign-in through an internal base URL. [Configuration](docs/configuration.md) lists what it covers.
- Installing the Tutor plugin keeps the certifi, oauthlib and urllib3 versions already in Tutor's Python environment. Upgrade them there with `pip install --upgrade certifi oauthlib urllib3`.
- The Moodle plugin changes only its version number.

### Security

- Pillow 13.0.0, from 11.3.0. Pillow decodes every image that people upload to Engage.
- Django 5.2.20, from 5.2.18.
- certifi 2026.11.20, from 2026.7.22. It removes a certificate authority whose keys were compromised (CVE-2026-144304). Engage now requires a fixed version, so `pip` upgrades it as well.
- urllib3 2.8.1, from 2.8.0. A very small compressed answer from an LMS or a login provider could use up the server's memory (CVE-2026-141413). The release fixes three more problems, CVE-2026-141412, CVE-2026-141414 and CVE-2026-141415. Engage now requires a fixed version, so `pip` upgrades it as well.
- lxml 6.2.1, from 6.1.3. Engage reads SAML answers with it before it can tell who sent them. The new version corrects memory errors in the XML library that it includes. Engage now requires it, so `pip` upgrades it as well.
- jwcrypto 1.6.4 (CVE-2026-142105) and PyYAML 6.0.5 (CVE-2026-142207). Both could be kept busy by crafted input. Engage gives them only data from an LMS that you registered and its own files.
- The container image uses Python 3.11.18, from 3.11.11, on a current Debian 12. This brings OpenSSL fixes, and removes the same certificate authority from the image, where email over TLS still trusted it.
- PostgreSQL 16.16, from 16.4, in Compose and the Tutor plugin.
- oauthlib 4.0.1, from 4.0.0. Only the Tutor plugin's environment installs it.
- Development and build tools, which the container image does not include: pytest 9.2.0, Vite 6.4.6 and semver 6.3.2.

## [0.3.0] - 2026-12-02

### Upgrade notes

- **Run `migrate` after upgrading.** The new migrations since v0.2.0 are `events/0015_event_covers`, `events/0016_event_details`, `organizations/0015_club_details`, `notifications/0013_interested_event_changed`, `notifications/0014_event_updated_label` and `feedback/0001_initial`.

### Added

- Event cover images, and colourful initials tiles for clubs and events without a picture.
- Editing events, and duplicating an event as a new draft.
- Online join links, accessibility notes and free food on events. A join link shows only to registered people and the event's managers.
- Club meeting time, up to three club links and a members-only group chat link on club pages.
- A setup checklist on the Overview tab of a club page, for its officers.
- "N spots left" on event list rows and event pages, once five or fewer spots are left.
- Optional link previews for public events and clubs, behind `ENGAGE_LINK_PREVIEWS`, which is off by default.
- A printable event poster with a QR code to the event page, for event managers.
- "Happening soon" on the Clubs home: up to six of this week's published events, soonest first.
- Post-event feedback: students who checked in can rate an event from 1 to 5 for 14 days after it ends. Officers see the results once five people have answered.
- Notices to people who marked an event Interested when it is cancelled or its time or place changes, for events that have not ended.

## [0.2.0] - 2026-12-01

Engage v0.2.0 is the first stable release. Changes are listed since the v0.1.0-rc.1 tag.

### Upgrade notes

- **`ENGAGE_SECRETS_KEY` is required.** Compose refuses to start without it, and `engage_doctor` fails while it is unset. Tutor generates it on `tutor config save` when the saved configuration has none. Back it up separately from the database: stored secrets cannot be read without it.
- **Set the key before `migrate` if any event has a check-in PIN.** Migration `events/0008` encrypts existing plaintext PINs. If a PIN needs encrypting and no usable key is set, the migration stops before changing anything.
- **Open-club join dates are backfilled.** Migration `organizations/0013` dates left open-club memberships that have no join date, using the audit log. Reversing it changes nothing.
- **Run the worker after upgrading.** Email, reminders, webhook deliveries, connector syncs and report rollups run from the job queue in `engage_worker`. Compose and Tutor run it as the `engage-worker` service.
- **Development databases may need a reset.** `organizations/0012` was edited in place before release, so a database that ran the earlier version needs a reset.

### Added

- A durable job queue and email outbox, run by the worker.
- An append-only audit log, Prometheus metrics at `/metrics` (served only when `ENGAGE_METRICS_TOKEN` is set), and rate limits on sign-in, check-in, exports, calendar feeds and API reads.
- Personal data export and account erasure, and an accessibility statement page.
- Waitlists: a full event takes a waitlist, offers expire, and officers see the list on the roster.
- Repeating events: rule-based series, with "this and following" edits, cancels, and "publish all dates".
- Check-in by room code and QR: a Present screen with a room code that changes every 30 seconds, and signed attendee passes.
- Club logos and covers, uploaded and stored on disk or in S3.
- Notifications: an inbox, email, reminders 24 hours and 1 hour before an event, notification preferences, and one-click unsubscribe.
- Club announcements for all members or for officers only.
- Calendar feeds: personal feed links that can be turned off, and public campus and club feeds behind `ENGAGE_PUBLIC_CALENDAR`.
- Following clubs, marking interest in events, and filtering and searching the events list.
- Club officer positions with terms and handover notes. Past officer seats stay on the involvement record.
- Club applications and renewals with staff review and a renewal grace period.
- Academic terms, managed in admin.
- RSVP questions and waiver agreements, shown on the roster. Answers are purged after `ENGAGE_EVENT_ANSWER_RETENTION_DAYS` (90 days by default).
- Event approval (`ENGAGE_EVENT_APPROVAL`) and event co-hosts.
- Staff and officer reports built from daily rollups, with CSV export.
- The involvement record at `/me/record`, with a print view and share links.
- Badges: staff define badge classes and rules, and a nightly job awards them.
- An installable web app, and web push on up to ten devices once VAPID keys are set.
- Read-only API tokens and signed webhooks for public campus events and listed clubs.
- Content reports: three reports from active members hide an update until staff review it.
- Sign-in with Moodle 5.3 core OAuth 2 on new sites (`moodle_core`), without `local_oauth2`.
- Moodle change nudges, and connector syncs queued when a platform reports a membership change.

### Changed

- The Moodle plugin is now marked stable (`MATURITY_STABLE`).
- Compose fails before any service starts when `ENGAGE_SECRETS_KEY` is unset.
- Check-in PINs are encrypted at rest.
- Rate limits are scoped by channel, with IPv6 /64 keys and a trusted proxy count setting (`ENGAGE_TRUSTED_PROXY_COUNT` in Tutor).
- Open-club joins are dated when they happen, so the involvement record keeps them after a student leaves.
- `engage_doctor` warns when production rate limits are approximate, and reports a missing database cache table.
- LTI launch tokens are validated with PyJWT.

### Security

- Bearer tokens and tokens in URL paths are kept out of Gunicorn and application request logs.
- API tokens carry public fields and listed clubs only. New tokens and webhook signing secrets are shown once.
- Erased and inactive accounts are refused at registration, joining and check-in.
- Webhook signatures use HMAC-SHA256, and webhook URLs refuse private and local addresses.
- Record share links and API tokens are stored as hashes. Record pages are `noindex` and `no-store`.
- Revoking a badge award needs change permission. Audit events are append-only.

### Known gaps

- Not yet verified: a remote HTTPS Open edX install, Canvas Dynamic Registration and a hosted (instructure.com) Canvas, an institutional SAML or OIDC provider in staging, HTTPS Moodle Deep Linking. Brightspace Dynamic Registration is untested.
- Canvas was checked against a self-hosted Canvas (September 2022 build) with a by-hand LTI 1.3 key: teacher and student launches, Sign in with Canvas, roster sync, RSVP and check-in.
- Course-space reports and officer appointments are available through the API only. There are no screens for them.
- Offline viewing of events and passes is off until a shared-device design exists.
- Search does not match accented and unaccented spellings of the same word.
- A required RSVP question added after people have RSVPed is not asked of existing registrants.
- Emails carry a `List-Unsubscribe` header but no unsubscribe link in the body.
- Manual screen-reader audits (VoiceOver, NVDA and JAWS) are still in progress.
