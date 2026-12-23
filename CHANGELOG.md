# Changelog

All notable changes to Engage are listed here, in [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) style. From v0.2.0 the versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.4.0] - 2026-12-23

### Upgrade notes

**Before you upgrade**

- **Coming from v0.3.0?** You can upgrade directly. Read the upgrade notes of v0.3.1 as well, because they apply too: PostgreSQL changes from 16.4 to 16.16, and some certificate authorities are no longer trusted.
- **Back up the database, the uploaded files and `ENGAGE_SECRETS_KEY`.** Three migrations cannot be undone. Two remove personal names from old founder notices and from the Django admin log, for everyone, so export the admin log first if you need its old text. One moves the event ratings of accounts that were joined to another one, and deletes a second rating of the same person.
- **Stop the web service and the worker before `migrate`.** The site is down until the new version has started. The [Compose](docs/operations.md#standard-upgrade-procedure-docker-compose) and [Tutor](docs/operations.md#standard-upgrade-procedure-tutor) procedures have the commands in order.
- **`ENGAGE_SECRETS_KEY` must be set before `migrate`.** With Tutor, run `tutor config save` first. If `migrate` stops because the key is missing, set it and run `migrate` again. Do not start v0.3.1 on that database.
- **Compose: read your `.env` again before you upgrade.** v0.3.1 ignored these settings, and they take effect now:
  - `ENGAGE_AUDIT_RETENTION_DAYS`, `ENGAGE_EVENT_ANSWER_RETENTION_DAYS` and `ENGAGE_SYNC_RETENTION_DAYS`. **A lower value than the default deletes older rows as soon as `engage-init` runs.** A value below 1 stops the start.
  - `ENGAGE_EVENT_APPROVAL`, `ENGAGE_RECOMMENDATION_MIN_PEERS`, `ENGAGE_SPACE_ARCHIVE_AFTER_DAYS`, `ENGAGE_SYNC_MAX_ENROLLMENTS`, `ENGAGE_MOODLE_STAFF_ROLES`, `ENGAGE_MOODLE_LEARNER_ROLES`, `ENGAGE_LTI_VALIDATOR` and `LTI_FRAME_ANCESTORS`.
  - The theme and brand settings, `ENGAGE_LOG_FORMAT`, `ENGAGE_LOG_LEVEL` and `ENGAGE_METRICS_TOKEN`, which switches `/metrics` on.
  - An invalid value, such as `ENGAGE_LOG_LEVEL=warn`, stops the upgrade in `engage-init`.
- **New migrations:** `accounts/0005_user_unclaimed_since`, `accounts/0006_user_joined_into`, `accounts/0007_fill_joined_into`, `audit/0002_remove_names_from_admin_log`, `events/0017_import_provenance`, `feedback/0002_one_rating_per_person`, `health/0001_initial`, `imports/0001_initial`, `imports/0002_erased_import_key`, `lti/0018_encrypt_tool_keys`, `notifications/0015_remove_names_from_founder_notices`, `organizations/0016_record_share_include_unlisted`, `organizations/0017_membership_origin_imported`.

**After you upgrade**

- **Run `engage_doctor`,** or open the new setup health page as campus staff. `engage_doctor --strict` can now fail where it passed before: failed grades in the last 7 days, no campus time zone while most events use another one, a private LMS or sign-in address without an internal URL, or an `http://` Open edX address without one.
- **Rotate the LTI signing key once.** Old backups and disk snapshots still hold it unencrypted. Stop the worker, run `engage_rotate_tool_key`, wait until each LMS has the new key (paste it where you pasted the old one), then start the worker.
- **LMS on a private address:** if your LMS's name resolves to a private address, set *Internal base URL* on its connector, then press **Sync now**. It can be the same as the base URL. Tutor installs need nothing.
- **LMS behind a proxy:** course data sync no longer uses a proxy, and there is no setting to bring that back. Do not upgrade if your LMS can be reached only through one.
- Remove user names, passwords and trailing dots from connector URLs.
- **If a connector or a sign-in provider ever named one of Engage's own secrets** as its secret variable, above all `ENGAGE_SECRETS_KEY`, replace that secret. Engage now refuses this.
- `REQUESTS_CA_BUNDLE` now also applies to LTI platforms registered by hand. It replaces the public list, so the file must contain the public authorities too.
- **Set `ENGAGE_TIME_ZONE`** to your campus time zone, with the same value for the web service, the worker and init (Tutor does this). Without it everything stays in UTC. With it, officer seats and renewals change at campus midnight, and the Django admin shows and reads campus time. The worker recounts the last seven full days of reports. For older days run `engage_rollup_stats --from ... --to ...`.
- **Open edX demo course (Tutor):** grades and Deep Linking of the demo component did not work, because it had no keyset URL. Run `tutor engage import-demo-course` again, which overwrites your edits to that course, or set the two fields in Studio as [described](docs/install/open-edx-tutor.md), publish, and run init.
- **People erased before this version:** their address can still be in a club's contact field, and an import file can bring them back. Take them out of your files. See [privacy](docs/privacy.md), section 6.5.
- If `engage_reencrypt_secrets` stops and names a webhook, add the old key back or make the webhook again.

**What people will notice**

- **Links to a shared record that exist already show less at once:** they leave out unlisted clubs, members-only events and badges that needed them. A link cannot be changed. A student who wants to show everything makes a new link and ticks the box.
- **Feedback results of past events can change** or appear for the first time, because answers now count when the check-in was voided later or when the person became an officer. A person whose two accounts were joined counts once.
- Some Canvas course officers can become members, and course counts can go down, because people who left are no longer counted.

**For API clients**

- `feedback-summary` answers 400 until the event has ended.
- The event series API answers 404, not 403, for a series you cannot manage.
- The clubs report file says `Hidden` where it said `<5`, and the clubs and events files can have more than 20 rows. The course attendance summary lists published events only.
- Send an offset when you filter by a date without a time.

**Going back to v0.3.1 or v0.3.0**

- **Restore the backup you made before the upgrade,** as described in [Operations](docs/operations.md#database-restoration-pg_restore). Do not start the earlier version on the upgraded database: it cannot read the encrypted signing key, and it cannot save some new records. For v0.3.0, keep PostgreSQL 16.16, as the guide describes.
- Everything that people did after the upgrade is lost, and accounts erased since the backup come back. The guide says how to repeat the erasures. Shared records then show unlisted clubs and members-only events again.

### Added

- **Import data from another system.** Campus staff can bring in clubs, people, memberships, officers, past events and attendance from CSV or XLSX files, and review every row before it is written. [Imports](docs/features/imports.md) explains the steps, and [Import files](docs/import/README.md) has the templates.
  - People have an account and are in their clubs at once, before they ever sign in. Engage sends them nothing until then.
  - A file never makes anyone an officer. Campus staff approve each seat.
  - Imported history is labelled. The attendance file of a club event has a new column, `source`. It earns no badges unless you set `ENGAGE_IMPORT_COUNTS_FOR_BADGES`, and it is never sent to the LMS as a grade.
  - Accounts that nobody uses are erased after `ENGAGE_IMPORT_UNCLAIMED_DAYS` (400 days). Rows from the files are deleted after `ENGAGE_IMPORT_RETENTION_DAYS` (30 days).
- **Setup health page** for campus staff: the checks of `engage_doctor` in plain words, a first-run checklist, a test of the LMS and sign-in connections, and a test email. The home page shows staff a banner when something fails.
- **Officer appointments on the club page.** Staff see who holds each position, appoint someone and end a seat. `ENGAGE_OFFICER_APPOINTMENTS=primary_contact` also lets each club's primary contact do this. The list of members to appoint can be searched.
- **Campus time zone:** `ENGAGE_TIME_ZONE` sets the day that reports, badges, officer seats and renewals use.
- **Reports for course spaces:** course staff open the report of their space from inside the course.
- **A choice for shared records:** a student can include unlisted clubs and members-only events. Each link in the list says what it shows.
- Hourly limits for each account on feedback, calendar links, push devices, attendance corrections and co-host changes. Each has its own setting.
- `engage_doctor` warns about grades that failed in the last 7 days, private or unencrypted LMS addresses, proxies that are ignored, a missing time zone, and debug mode on a public address.
- Tutor settings for retention, logging and metrics. The Moodle plugin changes only its version number.
- The audit log records changes to an event's time and audience, and feedback that staff delete.

### Changed

- **Shared records leave out unlisted clubs, members-only events and the badges that needed them,** unless the student includes them.
- **Feedback:** a rating stays when the check-in is voided later. Someone who attended can rate an event that was hidden from them afterwards. The form says who can see an answer, and that officers may be able to work out whose it is.
- Course data requests to Open edX, Canvas and Moodle ignore proxies, and each has a limit of 33 seconds.
- `engage_reencrypt_secrets` also covers the LTI signing key and webhook secrets.
- `engage_doctor` fails when the signing key cannot be decrypted or is stored as plain text.
- Report presets use the campus day when a time zone is set.
- Rate limit messages say in minutes when to try again.

### Fixed

- **A new student's first launch from a course no longer shows "Page not found".** Engage says that it is adding them, and opens the event by itself. Students who are on a recent course list get in at once, except in courses with more than 1,000 people.
- A student who first opened Engage from a course and then signed in with the campus login could be refused. The two accounts are now joined, also when both are in the same course space. Event ratings, club applications and notification choices move along. Before, a rating stayed on the closed account, a club application was lost to its author, and notices that were turned off came back.
- Engage no longer sends people to the sign-in page when it is offline or the server is down. It says "Can't reach Engage", offers **Try again**, and reconnects by itself.
- A failed session check in the background no longer replaces an event form that someone is filling in.
- Erasing an account also erases the launch-only account that was joined into it, and a data export includes that account. When staff erase only the older one, Engage names the one that is left. An account that staff open again is separate from then on. The daily purge erases old accounts that belong to someone who was erased before this version. A join that is no longer in the audit log cannot be found: see [privacy](docs/privacy.md).
- **My activity** shows the day a person joined a club, not the day they asked to join.
- Erasing an account also clears its address from club contact and advisor fields, its name from the Django admin log, and its push notices. Course sync no longer stores or keeps people who left a course.
- The data export and account deletion cover SAML sign-ins that started outside a launch, and push notices.
- Founder notices no longer name the person who sent them.
- Opening a course link while the same account is erased or joined no longer ends in a server error in ordinary cases.
- Grades that failed because the signing key could not be read are sent again when the registration is turned off and on.
- Large member lists load without one query for each member.
- An officer seat that ended before its term began no longer counts toward badges.
- Campus reports show exact event counts by category, and report files include every row. Weekly rows in club reports are labelled as weeks.
- Made-up calendar links and record links from one address share one limit, so they no longer block working ones.
- `tutor engage import-demo-course` sets the keyset URL, so grades and Deep Linking work. It also no longer stops when someone added an Engage component to the demo course.
- Compose passes on retention, logging, metrics, branding and sync settings from `.env`.
- The attendance roster says why a void or a restore failed. The event form shows its Capacity label once. The course picker shows each event's time in the event's own time zone and names the zone.

### Security

- **The LTI signing key is encrypted with `ENGAGE_SECRETS_KEY`,** and old private keys are deleted.
- **Course data requests refuse private addresses** unless the connector has an internal URL. LTI platforms registered by hand use the same guard. Engage's own secrets can no longer be sent to an LMS.
- `engage_reencrypt_secrets` now covers webhook secrets. Before, removing the old key stopped webhook deliveries.
- Error reports sent to Sentry no longer contain local variables.
- The club report's total no longer gives away a count that is hidden because it is small.
- Authlib 1.9.12, psycopg 3.3.10 and sqlparse 0.6.1. New are openpyxl and defusedxml, which read the import files.

## [0.3.1] - 2026-12-22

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

### Known issues

- A student who first opens Engage from a course and later signs in with the campus login can be refused at the next launch, mostly with Moodle. v0.4.0 fixes this.

## [0.3.0] - 2026-12-02

### Upgrade notes

- **Run `migrate` after upgrading.** The new migrations since v0.2.0 are `media/0002_event_covers`, `events/0015_event_covers`, `events/0016_event_details`, `organizations/0015_club_details`, `notifications/0013_interested_event_changed`, `notifications/0014_event_updated_label` and `feedback/0001_initial`.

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
