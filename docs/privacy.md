# Engage Privacy and Data Handling

This document is for operators: the people who run an Engage installation connected to an LMS (Open edX, Moodle, Canvas, or LTI Advantage). It explains what Engage stores, what the course connectors and LTI services copy from the LMS, how long records are kept, how personal data export and account erasure work, what people can see, and what you have to decide. It describes what the code does. It is not legal advice, and Engage gives no legal advice.

## 1. Who this is for and what it is not

- **For:** the operator of an Engage installation, and anyone who answers for that installation's privacy.
- **Not for:** learners and staff who use Engage. What they are told in the product is described in Section 7.
- **Not legal advice.** Which laws apply to your institution, and what they require, is a decision for you and your legal advisers.
- **Scope:** Engage's personal data stores (`User`, `ProviderAccount`, `LTIIdentity`, `Membership`, `Follow`, `Registration`, `EventInterest`, `Attendance`, `CalendarFeedToken`, `OutboundEmail`, `AuditEvent`, `ErasureRequest`, LTI launches/grants/AGS jobs) and the LMS course connectors.

## 2. What is copied from the LMS, per user

Each active enrolment the LMS returns for a tracked course is copied. That includes learners who have never signed in to Engage. Staff on the course's staff or instructor roster who are not enrolled are copied as `teaching_staff`. A username that does not resolve to a numeric account ID is skipped and only counted in the sync counters.

An LMS can also list people who left a course, as inactive. Open edX lists everyone who unenrolled, and Moodle lists suspended and expired enrolments. Engage stores nothing about a person it only sees as inactive. When it already holds an active enrolment for them, the sync ends that enrolment and takes the person out of the course's groups. It does not store their username again or change when they were last seen, so the rules in Section 5 apply.

Stored per LMS user:

| Field | Where it is stored | Notes |
|---|---|---|
| LMS account ID (numeric) | `ExternalUser.external_user_id` | Looked up through the LMS accounts API. Matched against the login provider's account ID to link an Engage account. |
| LMS username | `ExternalUser.username` | Roster join key. Cleared 30 days after last seen when the user has a linked Engage account and no enrolment. |
| Enrolment role | `Enrollment.role` | `learner` or `teaching_staff`. |
| Active flag and end time | `Enrollment.is_active`, `Enrollment.ended_at` | |
| First and last seen | `Enrollment.first_seen_at`, `Enrollment.last_seen_at`, `ExternalUser.last_seen_at` | `ExternalUser.last_seen_at` moves at most once a day. |
| Group memberships | `CourseGroupMembership` | Cohort and team memberships only. |
| Link to an Engage account | `ExternalUser.user` | Set when the person signs in through the connector's login provider. |

Derived data in Engage: a sync also creates memberships in the course's spaces (`Membership` with origin `sync`), which record the Engage account, the space role and the state. Only managers of a space can read its roster (section 7). Sync job rows store counters and error codes, not learner data.

Not stored, per LMS user:

| Field | What the connector does with it |
|---|---|
| Email address | Not read. The staff roster response includes emails, but the adapter reads only `username` from each row, and the parsed records have no field for an email. |
| Name | Not read. Same as email. Cohort and team responses are read for `username` only. |
| Enrolment mode (audit, verified, honor) | Not read. The enrolment row is read for `user` and `is_active` only. |
| Grades | Not requested. No endpoint on the adapter's allowlist returns grades. |
| Progress | Not requested. |
| Cohort assignment type | Not read. Cohort objects are read for `id` and `name` only. |
| Team descriptions | Not read. Team objects are read for `id` and `name` only. |

Where this happens: `service/src/engage/connectors/adapters/openedx.py`, `moodle.py`, `canvas.py`, and `lti_nrps.py`. Each adapter reads only the fields it needs, and the records it hands to the sync service (`RemoteMember`, `RemoteEnrollment`, `RemoteGroup` and `RemoteCourse` in `adapters/base.py`) hold only those fields. Response bodies are held in memory while they are parsed. They are not written to the database or to logs. Runtime LMS access tokens (Open edX client-credentials tokens and LTI Advantage access tokens) are not stored in persistent connector or model tables or written to logs; instead, they reside transiently until TTL expiry in Django's configured cache, which defaults in production (`DJANGO_DEBUG=0`) to `DatabaseCache` (`engage_cache` table), or uses Redis when `ENGAGE_CACHE_URL` (`redis://` / `rediss://`) is set, or an owner-only (`0700`) file cache directory when `ENGAGE_CACHE_DIR` is set (`LocMemCache` is used only when `DJANGO_DEBUG=1` without `ENGAGE_CACHE_URL`/`ENGAGE_CACHE_DIR`). Moodle connect-wizard credentials are stored encrypted in the database using `ENGAGE_SECRETS_KEY`.

### 2.1 LTI Advantage NRPS 2.0

For launched courses where no native connector applies, Engage can automatically create and sync a course space using LTI Advantage Names and Role Provisioning Services (NRPS 2.0, `Connector.Kind.LTI_NRPS` in `service/src/engage/connectors/adapters/lti_nrps.py`).

- **Opt-in control:** controlled per registration by `LTIRegistration.nrps_auto_mirror` (defaults to `True`; configurable when approving a Dynamic Registration and in the Django admin).
- **Minimal roster fields stored:** only `user_id` (stored in `ExternalUser.external_user_id` up to 512 characters, linked via `LTIIdentity` rather than a `LoginProvider`), context membership `roles` mapped to `learner` or `teaching_staff` (non-membership, `Observer`, and `Mentor` roles are ignored), and `status` (a member who is `Inactive` or `Deleted` counts as having left). `ExternalUser.username` is left blank (`""`); email addresses, names, grades, and progress are not stored.
- **Retention and deletion:** follows the same `ENGAGE_SYNC_RETENTION_DAYS` (30-day) / `ENGAGE_SPACE_ARCHIVE_AFTER_DAYS` (180-day) rules under `engage_purge_expired`, and `engage_connector_purge` / `engage_forget_lms_user`.

### 2.2 Canvas

The Canvas connector (`service/src/engage/connectors/adapters/canvas.py`) reads courses, enrolments, and sections using an account-wide staff API access token (`Connector` with `kind="canvas"`, optionally scoped to `external_account_id` or the root account).

- **Identifiers:** `ExternalUser.external_user_id` stores the immutable Canvas `user_id`; `ExternalUser.username` stores the user's `login_id` (matching the Canvas login adapter in `identity/adapters/canvas.py`).
- **Active enrolments only:** an invited, concluded or otherwise inactive Canvas enrolment is not stored, and it gives no role.
- **Observer exclusion:** `ObserverEnrollment` rows are explicitly skipped during sync so observers do not receive course enrolments or course-space memberships.

### 2.3 LTI Advantage AGS 2.0

When an event is linked to an LTI context via Deep Linking (`accept_lineitem`) or a coupled launch (`ags_lineitem_url`), Engage queues attendance passback jobs (`AgsScoreJob`) to deliver scores to the platform's Assignment and Grade Services (AGS 2.0) line item (`1.0` for a checked-in attendee, `0.0` when voided), keyed by the user's LTI `sub` (`LTIIdentity.subject`).

- **Retention:** finished `AgsScoreJob` rows (`succeeded`, `failed`, `skipped`) are deleted by `engage_purge_expired` `ENGAGE_SYNC_RETENTION_DAYS` (30 days) after `finished_at`.
- **Erasure:** `engage_forget_lms_user` also deletes `AgsScoreJob` rows belonging to the forgotten user's linked Engage account on line items tied to that connector or its paired LTI registration.

## 3. What is copied per course and per group

Per course (`Course`):

- the LMS course key (`external_id`), title, short code (course number), start date and end date;
- a status of `active`, `missing` or `archived`, and `missing_since` when the LMS stopped returning the course;
- `tracked`, which says whether syncing is on, and `synced_at`, the last successful sync;
- a link to the LTI course context when the course was launched from the LMS. A course created by a launch takes its title and short code from the launch claims.

Catalogue discovery (`engage_sync --discover`) stores the title, short code and dates of every course in the LMS catalogue, with `tracked` off. This is course metadata, not learner data, but it covers courses that nobody has tracked.

Per group (`CourseGroup`):

- the kind (the Open edX adapter produces only `cohort` and `team`), the LMS group ID and the group name;
- memberships, stored per enrolment as described in Section 2.

Groups that disappear from the LMS are deleted at the next sync. Group names come from the LMS as they are, so a name that contains personal information stays personal information.

`Program` is a set of courses defined by staff in Engage. It holds no LMS data.

## 4. LMS APIs called and the credential used

Every request uses one credential: a client-credentials OAuth application owned by the `engage_connector` LMS user. That user is a global staff account created with `--staff` and an unusable password. The Tutor LMS init task creates both (`tutor-plugin/tutorengage/templates/engage/tasks/lms/init`). The token request is `POST /oauth2/access_token`, with HTTP Basic authentication using the client ID and secret. Later requests carry the returned token as a Bearer token.

These are the endpoints the adapter calls (`OPENEDX_ALLOWLIST` and the adapter methods in `openedx.py`):

| Purpose | Request | Adapter method |
|---|---|---|
| Token | `POST /oauth2/access_token` | `get_token` |
| Course metadata | `GET /api/courses/v1/courses/{course_key}` | `get_course` |
| Catalogue | `GET /api/courses/v1/courses/?page_size=100` | `iter_courses` (discovery). The health check in `check()` sends a one-row request to the same path. |
| Learners | `GET /api/enrollment/v1/enrollments?course_id=...&page_size=100` | `iter_enrollments` |
| Staff and instructors | `POST /courses/{course_key}/instructor/api/list_course_role_members`, with roles `staff` and `instructor` | `iter_enrollments` |
| Cohorts | `GET /api/cohorts/v1/courses/{course_key}/cohorts/` and `.../cohorts/{id}/users/` | `iter_groups` |
| Teams | `GET /api/team/v0/teams/?course_id=...` and `GET /api/team/v0/team_membership/?team_id=...` | `iter_groups` |
| Account IDs | `GET /api/user/v1/accounts?username=...`, in batches of 50 | `resolve_user_ids` |

The HTTP client (`service/src/engage/connectors/http.py`) refuses any request whose method and path are not on the allowlist, does not follow redirects, and sends the bearer token only to the connector's own origin. It refuses a private address unless staff set an internal URL on the connector.

Why this credential, and the risk in plain terms:

- The adapter's notes say the learner enrolment endpoint requires global staff, and that the staff roster needs course instructor or global staff rights. The LMS code behind those notes is not in this repository, so they could not be checked here.
- The risk is that this account can read the rosters of any course on the LMS, including courses Engage does not track. The responses include emails and names. Engage keeps only what Section 2 lists, but the exposure on the LMS side is wider than what is copied.
- Controls in Engage: the account has an unusable password, the secret is held only in the environment, the allowlist limits requests to the list above, and `engage_doctor` warns when the connector shares a client ID with the login application.
- If your LMS provides a narrower read role later, the adapter would need a change to use it.

## 5. Retention

Retention is enforced by `engage_purge_expired` (`service/src/engage/accounts/management/commands/engage_purge_expired.py`). The window is `ENGAGE_SYNC_RETENTION_DAYS`, which defaults to 30.

| Data | Rule | Setting |
|---|---|---|
| Enrolment that is no longer active | Deleted 30 days after `ended_at`. Its group memberships are deleted by the sync that ends it, or with it at the latest. | `ENGAGE_SYNC_RETENTION_DAYS` |
| External user with no enrolment and no linked Engage account | Deleted 30 days after `last_seen_at`. | `ENGAGE_SYNC_RETENTION_DAYS` |
| External user with no enrolment and a linked Engage account | `username` is cleared 30 days after `last_seen_at`. The row keeps its numeric ID and its link. | `ENGAGE_SYNC_RETENTION_DAYS` |
| Archived course | Mirror row deleted 30 days after its last update, with its enrolments, groups and sync jobs. The course space and its events and attendance stay, archived. | Archiving: `ENGAGE_SPACE_ARCHIVE_AFTER_DAYS` (180), or 7 days missing from the LMS. Deletion: `ENGAGE_SYNC_RETENTION_DAYS`. |
| Finished sync job | Deleted 30 days after `finished_at`. | `ENGAGE_SYNC_RETENTION_DAYS` |
| Finished AGS score job (`AgsScoreJob`) | `succeeded`, `failed`, and `skipped` rows deleted 30 days after `finished_at`. | `ENGAGE_SYNC_RETENTION_DAYS` |
| Finished background job (`Job`) | `succeeded` and `failed` rows deleted 30 days after `finished_at`. A push job repeats the notice's title and link, so erasing its recipient deletes it at once. A webhook job names people only by their Engage user ID. | `ENGAGE_SYNC_RETENTION_DAYS` |
| Finished outbound email (`OutboundEmail`) | `sent` and `failed` rows (which hold recipient address, subject, and message body) deleted 30 days after `updated_at`. | `ENGAGE_SYNC_RETENTION_DAYS` |
| Inbox notice (`Notification`) | The title, text and link of a notice to one person, deleted 180 days after it was created. Erasing that person deletes it at once. | Fixed in code (180 days) |
| RSVP answers (`RegistrationAnswer`) | Answers to an event's RSVP questions, deleted 90 days after the event ends. Erasure deletes them at once. | `ENGAGE_EVENT_ANSWER_RETENTION_DAYS` (default `90`) |
| Event review decisions (`EventReview`) | The staff decision (approved or changes requested) and its comment on an event that waited for review, with the reviewer. Erasure keeps the decision, and the reviewer shows as a former member. | Kept with the event. Removed with it when an unpublished draft is deleted. |
| Content report (`ContentReport`) | The reporter's reason, optional details text, and status, plus the staff note and who handled it, kept as the record of each decision. Nothing purges reports automatically yet. Erasing the reporter clears the link and the details text. | None |
| Import file (`ImportUpload`) | The file that staff uploaded, kept in the database and never in media storage. Deleted when the import is applied or cancelled, and 7 days after the upload at the latest. | Fixed in code (7 days), or `ENGAGE_IMPORT_RETENTION_DAYS` when that is shorter |
| Import rows (`ImportRow`) | What the chosen columns of a file say, one row each, for staff to review. The rows, the column names and the chosen columns are deleted 30 days after the import was applied, failed or was cancelled. Who imported which kind of file, when, and how many rows it had is kept. | `ENGAGE_IMPORT_RETENTION_DAYS` (default `30`) |
| Imported account nobody used (`User`) | An account from an import file, until its person signs in. It is erased 400 days after the last file that had the person, like any other erasure, but a later file can bring the person back. An account that staff closed stays until someone erases it. | `ENGAGE_IMPORT_UNCLAIMED_DAYS` (default `400`) |
| Joined account (`User.joined_into`) | The older of two accounts of one person ([6.5](#65-personal-data-export-and-engage-account-erasure-tombstone)). It is closed and stays until the person is erased. When that happened before v0.4.0, `engage_purge_expired` erases it now, at most 500 accounts in each run. | Kept with the account |
| Imported person (`ImportedPerson`) | Which sign-in belongs to a person's id in the other system, so a later file of memberships or attendance finds the account. Deleted 400 days after the last file that had the person, and at once by an erasure. `engage_purge_expired` also deletes any that has no sign-in left. | `ENGAGE_IMPORT_UNCLAIMED_DAYS` (default `400`) |
| Audit log (`AuditEvent`) | Append-only action records (with keyed HMAC-SHA256 `ip_hash` instead of raw IP, and sensitive keys redacted in `changes`) deleted after `at`. | `ENGAGE_AUDIT_RETENTION_DAYS` (default `730`) |
| Django admin log (`LogEntry`) | Which staff account added, changed or deleted which record in Django admin, when, and the names of the changed fields. A record about a person is logged by its type and id, never by name, email or LMS username. Erasure keeps the entries. | None |
| Uploaded club image (`MediaAsset`) | Logo or cover file, its dimensions, size, hash, alt text and the uploader. The image is kept while a club uses it. Once no club uses it, it is deleted 30 days after the club replaced it (or 30 days after upload, if it was never used), with its file. The uploader link is cleared when the uploader's account is erased, and the image itself is kept. | Fixed in code (30 days) |
| Badge award (`BadgeAward`) | The badge a student earned, when, the ids of the check-ins, terms or memberships the rule counted (`evidence`), and the revocation time if staff revoked it. Kept until the student's account is erased, which deletes it; revoked awards are kept as rows so they are never given again. Badge classes keep their creator as a former member after erasure. | Kept with the account |
| Erasure request (`ErasureRequest`) | Audit/tracking rows recording user anonymization requests (`status`, `reason`, `requested_at`, `completed_at`). Kept with the tombstoned `User` (`PROTECT`). | None |
| Setup page (`SetupAcknowledgement`, `HealthCheckRun`) | Which staff member marked a setup step as done, when, and their optional note. Also who asked for a connection check, when, and its findings, which name no student. A mark is kept until staff take it back. A finished connection check deletes the older ones. Erasing the staff member keeps both, shows a former member, and empties the note. Engage does not search a note for the name of somebody else: take the mark back to delete it. | Fixed in code |
| Deep Linking session | Deleted one day after it expires. | Fixed in code |
| Record link (`RecordShare`) | A live link is kept until it expires or the student revokes it. A revoked or expired link is deleted 30 days after that, by `engage_purge_expired`. | Fixed in code (30 days) |
| Django session (`django.contrib.sessions`) | Expired rows deleted by `engage_purge_expired`. An erased user's sessions stop authenticating at once, before any purge. | `SESSION_COOKIE_AGE` (8 hours) |
| Active enrolments of an untracked course, or under a disabled connector | No rule. No sync deactivates them, so they stay active until a purge command removes them. | None |
| Catalogue rows that were never tracked | No rule. | None |
| Analytics rollups (`CampusDailyStats`, `OrgDailyStats`) | Daily counts per campus and per organization. They hold no user reference, and no rule deletes them. Operators who need a purge must add one. | None |

Notes on these rules:

- **People who left a course before v0.4.0.** Earlier releases renewed the rows of a person at each sync for as long as the LMS listed them, even as inactive. The rules for external users then never took effect, and a username that had been cleared or deleted came back. This stops with v0.4.0. The purge deletes those rows, or clears the username of a linked account, within 30 days after the last sync by the older release. To remove a person at once, follow [6.4](#64-lms-user-erasure-path). A person who is still enrolled in another tracked course keeps their row.
- An external user with a linked account is kept until 30 days after `last_seen_at` once the link is gone. `ExternalUser.user` is set to null when a user is deleted, so the row is not removed with the account.
- No retention rule covers untracked courses, disabled connectors or catalogue rows. These rows stay until a purge command removes them (see [Deleting Mirror Data](operations.md#deleting-mirror-data)).
- `engage_purge_expired` runs hourly under the worker, and the cron example in [operations](operations.md#periodic-maintenance-engage_purge_expired) is also hourly. Either an hourly or a daily run meets these rules, which are measured in days.

Other facts: deletions run in batches of 500 rows, each in its own transaction. `ExternalUser.last_seen_at` is refreshed at most once a day, which is harmless against a 30-day window.

## 6. Deletion

### 6.1 Decommissioning a connector: `engage_connector_purge`

`python service/manage.py engage_connector_purge <connector-id> [--dry-run]`

- Refuses to run while any job of the connector is running.
- Sets the connector to disabled. The connector row is kept.
- Deletes the connector's courses, course groups, group memberships, enrolments, external user rows and sync jobs.
- Archives the connector's course and group spaces. A program space is archived when its program has no courses left. If the program still has courses from another connector, its space is reconciled instead, so this connector's members drop out.
- Keeps the connector row, all spaces (archived), memberships, events, registrations, attendance and Engage accounts.

### 6.2 Erasing one LMS account: `engage_forget_lms_user`

`python service/manage.py engage_forget_lms_user <connector-id> <external-user-id> [--dry-run]`

- `<external-user-id>` is the numeric LMS account ID, which the External users admin shows as "External user id". The username does not work.
- Deletes that external user row, its enrolments and its group memberships.
- When the external user has a linked Engage account, deletes `AgsScoreJob` rows for that user on line items tied to the connector (via its courses or paired LTI registration).
- Sets sync-created memberships in the connector's spaces to `REMOVED`. Manual memberships are not touched.
- Keeps the Engage account, its login link, its registrations and its attendance.
- **This does not last while the person is enrolled.** If they still have an active enrolment in a tracked course, the next sync recreates the rows and moves the `REMOVED` memberships back to active. End the enrolment in the LMS before you run this command ([6.4](#64-lms-user-erasure-path)).

### 6.3 Connector decommission path

1. Stop the sync worker, or confirm no job is running.
2. Run `engage_connector_purge <connector-id> --dry-run`, then run it without the flag.
3. Check that the connector shows as disabled.
4. Optionally delete the connector row in the Connectors admin. After the purge, its courses and external users, which hold `PROTECT` references to it, no longer exist.
5. Remove the LMS application and user by your LMS procedure. This repository provides no command for that, and the connector secret can be removed from the environment.

### 6.4 LMS user erasure path

1. Note the person's LMS account ID. The External users admin shows it next to the linked Engage account. Do this before you erase the Engage account, because erasure removes that link. The admin list can be searched only by that ID, so for a person you cannot find there, look the ID up in the LMS.
2. End the person's enrolment in every tracked course, in the LMS. Unenrolling is enough, although Open edX goes on listing the person as inactive. In Moodle, suspending the enrolment is enough too, but also take the person out of any site cohort that Engage tracks. On Open edX, also remove the person from the course team, because Engage copies course staff whether or not they are enrolled.
3. Run `engage_forget_lms_user <connector-id> <external-user-id> --dry-run`, then run it without the flag.
4. Look for the LMS account ID in the External users admin after the next sync. If the row is back, the person is still enrolled in a tracked course, on its course team, or in a tracked Moodle cohort.

### 6.5 Personal data export and Engage account erasure (tombstone)

Engage supports both self-service personal data export/deletion and operator erasure:

- **Self-service export (`GET /api/v1/me/export/` and `/me/settings` → "Download my data"):** Returns a JSON archive of the caller's profile, `ProviderAccount` metadata (no secrets), `LTIIdentity` links, `Membership`s, `Registration`s, `Attendance` records, `OutboundEmail` metadata, push notices (title, link, status and time), mirrored `course_data` (`ExternalUser`, `Enrollment`, `CourseGroupMembership`, `SiteGroupMembership`), `CalendarFeedToken` metadata (never `token_hash`), involvement record links (their dates and whether they include unlisted clubs, never the token), club follows and "Interested" event bookmarks (the club or event name and the date saved), badges the user earned (with their evidence ids, revoked ones included), club applications the user started (proposed name, purpose, advisor, status and any review comment), the founder rows the user holds (application name and confirmation time), and renewals the user submitted, `LaunchGrant` / `PendingLaunch` / `DeepLinkSession` / `OAuthAttempt` / `SAMLAttempt` / `AgsScoreJob` / `CheckInAttempt` metadata (never raw tokens or session keys), `AuditEvent`s where `actor` is the user (never `ip_hash`), `ErasureRequest`s, club updates the user wrote (title, text and times; see [6.5](#65-personal-data-export-and-engage-account-erasure-tombstone)), uploaded club images as metadata only (never the file path), reports the user filed on updates, events and clubs (the reason, their details text, status and times, never staff notes or who handled them), and authored object references. Rate-limited (`ENGAGE_THROTTLE_EXPORT`, `5/hour` by default) and audited (`user.exported`).
- **Self-service account deletion (`POST /api/v1/me/delete/` and `/me/settings` → "Delete my account"):** Requires typed `"DELETE"` confirmation. Refuses with a 400 while the caller is the only active officer of a club that is not archived, and the message names those clubs: appoint another officer, or ask campus staff, first. Otherwise runs `erase_user(user)` atomically with that check, logs out the caller, and redirects to `/login`.
- **Operator CLI (`manage.py engage_erase_user`):** `python service/manage.py engage_erase_user (--email <addr> | --user-id <uuid>) [--reason <text>] --yes`. Staff erasure has no officer check, so erasing the only officer of a club leaves that club without an active officer until staff appoint one. The Django Admin action behaves the same way.
- **Django Admin:** Staff can run the `"Erase selected users (anonymize)"` action on `UserAdmin` (self and superusers are skipped) and inspect `ErasureRequestAdmin` (read-only). Raw `User` deletion in Django admin is disabled.
- **Two accounts that became one:** someone who first came through an LTI launch and later signs in through a login provider can have two accounts. Engage then joins them: memberships, registrations, event feedback, club applications, notification choices and course data move to the account they sign in to, and the older one is closed. `User.joined_into` says which account it was joined to. What does not move stays there under the person's name, such as posts, follows, "Interested" marks and past officer roles. Calendar links and shared record links of the older account stop working.
  - The export has the older account under `joined_accounts`, with the same sections.
  - Erasing the account that the person uses erases both. Erasing only the older one leaves the other, and Django admin and `engage_erase_user` then say which account that is.
  - An account that staff open again in Django admin is a separate account from then on, also when they close it later. It is not erased or exported with the other one. Erase it separately.
  - When the accounts of two different people were joined, for example on a shared computer, open the older account again after you unlink the LTI identity. Until then, the other person's export has that account's data, and their erasure erases it.
  - Accounts that were joined before v0.4.0 are linked by the upgrade, from the audit log. When the audit entry was already deleted (Section 5), Engage does not know that the two belong together. Such an account is closed, with a name, without an email address and without a sign-in. Look for the person's name in Django admin and erase it separately.
- **Tombstone behavior (`erase_user`):**
  - Anonymizes `User` in place: `email=None`, `display_name="Former member"`, `is_active=False`, `is_staff=False`, `is_superuser=False`, `share_course_signals=False`, `deleted_at=<timestamp>`, unusable password, and cleared groups/permissions.
  - Deletes `ProviderAccount`, `LTIIdentity`, `CalendarFeedToken`, `Follow`, `EventInterest`, `EventFeedback`, `RegistrationAnswer`, `RecordShare`, `OfficerTermRecord`, `BadgeAward`, `LaunchGrant`, `DeepLinkSession`, `AgsScoreJob`, `CheckInAttempt`, `OutboundEmail`, `Notification`, `NotificationPreference`, `PushSubscription`, `ReminderDispatch`, the jobs that hold the user's push notices, and matched `PendingLaunch` / `OAuthAttempt` / `SAMLAttempt` rows. Because `ProviderAccount` and `LTIIdentity` are deleted, any future SSO or LTI login creates a brand-new `User` instead of reviving the tombstone.
  - Unlinks `ExternalUser` (`user=None`, `username=""`). The row keeps the LMS account ID, and the person's enrolment rows stay. **The next course sync stores the LMS username again**, without a link to an account, if the person is still enrolled in a tracked course. If they are not, `engage_purge_expired` deletes the row 30 days after they were last seen (Section 5). Only Open edX and Canvas usernames are stored, and a Canvas one can be an email address. The Moodle and LTI NRPS connectors store none. To stop the username coming back, follow [6.4](#64-lms-user-erasure-path), and note the LMS account ID first. After a self-service deletion the link is already gone, so look the ID up in the LMS when the person asks.
  - Deletes the user's draft club applications with their founder rows, and the user's founder rows on other people's applications. Other applications and renewals stay as club records with `submitted_by` cleared. An application that is still waiting for staff, or for changes, is declined with the comment "The applicant closed their account, so this application was closed." Decisions the user made as staff keep their comment with `reviewer` cleared.
  - Clears the account's email address from contact fields, ignoring case: a club's contact email (`Organization.contact_email`), whether or not the person belongs to the club, and an application's advisor email (`OrganizationApplication.advisor_email`) with the advisor name beside it. Only an exact match is cleared. A different address of the same person stays, and so does an address inside other text, such as a club description, meeting details or an event location. An advisor with no Engage account has no account to erase, and club applications are read-only in Django admin. When such an advisor asks, clear them with this command, which prints the number of applications it changed:

    ```bash
    python service/manage.py shell -c 'from engage.organizations.models import OrganizationApplication; print(OrganizationApplication.objects.filter(advisor_email__iexact="advisor@example.edu").update(advisor_name="", advisor_email=""))'
    ```

  - **Imported clubs:** a club's contact address can come from an import file. An erasure clears it on the club and in the stored import data, so the same source ID never gets it again. The file itself is out of reach. Before staff import a file again, they must remove the address of an erased person from it, or a new club in the file gets that address.
  - **Accounts erased before v0.4.0** have no address left to compare with, so an address they left in these fields is still there. This lists the contact emails of all clubs. Clear the ones that belonged to an erased person, on the club's page in Django admin. For advisors, look through the club applications there, which show the advisor's name and address, and clear one with the command above.

    ```bash
    python service/manage.py shell -c 'from engage.organizations.models import Organization; print(*Organization.objects.exclude(contact_email="").values_list("slug", "contact_email"), sep="\n")'
    ```

  - Leaves other people's notices as they are. The notice and email that ask someone to confirm as a founder do not say who added them. The application page lists the founders, and an erased founder is no longer on it.
  - Clears the author of club updates the user wrote (`Announcement.author=None`). The update stays visible to members, without a name. Inbox items and emails already sent are not changed.
  - Empties the notes on setup steps that the user marked as done. The mark stays.
  - Clears the reporter on content reports the user filed (`ContentReport.reporter=None`) and empties their details text. The report stays for staff, so an open report still reaches the queue. Clears who handled reports the user resolved as staff, and keeps their notes.
  - Ends the account's club memberships: every `active` or `pending` membership becomes `left`, and any officer role is demoted to `member` with the officer title cleared. `removed`, `declined` and already `left` memberships are unchanged. Sync-created memberships also become `left`, which later syncs keep out. The person gets no email about it.
  - Cancels the account's future registrations: each registered, waitlisted or offered place at an event that has not started becomes `cancelled`. A freed seat goes to the next person on the waitlist, who is told in the usual way. A registration that already has a live check-in is kept, because check-in opens 30 minutes before the start. Past registrations and every `Attendance` row are unchanged. The erased person gets no email about it.
  - Writes one `membership.left` audit event per changed membership and one `registration.cancelled` audit event per cancelled registration, each with `reason: user_erased`, and one `club_application.reviewed` audit event per declined application, with `reason: submitter_erased`.
  - Leaves the account's existing Django sessions in place, but they stop authenticating at once: `is_active` is false and the unusable password changes the session auth hash. Erasure does not scan or delete session rows. `engage_purge_expired` removes them after they expire.
  - Officer quorum checks, including the last-officer rule for leaving a club, ignore accounts that are inactive or erased, even if an officer row is still `active`.
  - Keeps `Membership`, `Registration`, `Attendance`, `AuditEvent`, `Organization.created_by`, `Event.creator`, and club images (`MediaAsset`) for institutional integrity, linked to the tombstone. Club images have `uploaded_by` cleared, so the file stays on the club without naming the erased uploader. All API and CSV displays resolve tombstoned users to `"Former member"` with no email or LMS username.
  - Records a completed `ErasureRequest` and an append-only `AuditEvent` (`user.erased`).

### 6.6 What is retained after erasure

- **Institutional history:** `Membership`, `Registration`, `Attendance`, and authored `Organization`/`Event` foreign keys remain linked to the anonymized `"Former member"` tombstone so club counts, attendance logs, and audit trails stay consistent. Memberships and registrations are kept in the states that section 6.5 gives them, so past club history and attendance remain.
- **Audit events (`AuditEvent`)**: Append-only operational records retain `actor` (resolving to `"Former member"` for erased users, or `NULL` if deleted), `actor_kind`, `action`, `object_type`, `object_id`, `organization`, `request_id`, sanitized `changes` (secrets/tokens/PINs redacted), and an HMAC-SHA256 `ip_hash` keyed with `DJANGO_SECRET_KEY` (never the raw client IP) until `ENGAGE_AUDIT_RETENTION_DAYS` (730 days) elapses and `engage_purge_expired` removes them. Officer API responses (`GET /api/v1/organizations/{id}/audit-events/`) omit `ip_hash` and user email addresses.
- **Django admin log (`LogEntry`)**: Entries about the person's records stay, with the record's type and id only. Entries for changes the person made as staff show `"Former member"`.
- **A keyed hash of each sign-in ID** (`ErasedImportKey`), so that a later import file cannot bring the person back ([8.3](#83-imports)). It has no end date and is used for nothing else.
- Database backups. Deleted or anonymized rows stay in backups until those backups expire under your backup policy. Restoring one brings erased accounts back, so [repeat the later erasures](operations.md#after-a-restore-repeat-erasures-and-turned-off-links).
- The connector row, until you delete it.
- Logs. The HTTP client logs URLs without their query strings, so usernames sent as query parameters are not logged by it. The sync logs use job IDs and course keys, and `SensitiveDataFilter` scrubs bearer tokens, cookies, secrets, and PINs.

## 7. Transparency to the user

- **`GET /api/v1/me/course-data/`** returns one entry per enrolment linked to the signed-in user's account. Each entry has `course_id` (the Engage course UUID, not the LMS key), `title`, `role`, `is_active`, `synced_at` and `groups` (kind and name). It has no LMS username and no LMS identifier. Only the signed-in user can call it, and it returns only that user's own enrolments, including for staff.
- **Who sees what.** A person who never signed in has no linked account, so this endpoint shows them nothing. Other people cannot read their rows through it.
- **Who sees a club's group chat link.** The organization detail endpoint returns a club's group chat link (`member_chat_url`) only to its active members, officers and campus staff. Everyone else gets `null`, including pending, declined and former members. The link is not in the public API, the list payload or webhooks.
- **Who sees a course space's roster.** `GET /api/v1/organizations/{id}/members/` lists a course, group or program space's members only for managers: campus staff, and active officers of that space. Teaching staff are officers when `course_staff_manage_spaces` is on, so the course's teaching team sees the roster. Every other caller gets 403, including enrolled learners and members of the space. The space page hides the roster from them, and only the member count is shown. Managers see each member's display name, Engage user ID, role and officer title, and the full membership record, which includes the member's email address.
- **Who sees a club's roster.** Every signed-in user who can open the club can read its list of active members, not only the club's members. For a listed club that is everyone who can sign in. For an unlisted club it is its active members and campus staff. The list shows each member's display name, Engage user ID, role, officer title, term end date and the date they joined. The club's officers and campus staff also see each member's email address. A member cannot hide from this list, so say so in your user notice.
- **Who sees officer seats, and who can search by email.** `GET /api/v1/organizations/{id}/positions/` names who holds each officer position and until when. Only that club's officers and campus staff can read it. Everyone else is refused, including API tokens. This does not hide who the officers are: the members list already gives each officer's name, title and last day to everyone who can read it. `?search=` on the members list matches display names for everyone who can read the list. It matches email addresses only for that club's officers and campus staff, so nobody else can use it to test whether an address belongs to the club.
- **Who sees a club's contact email.** The club page shows `contact_email` to every signed-in user who can open the club. The club list and the public API do not include it. Engage does not check whose address it is, so an officer can enter their own. Ask clubs to use a shared address. Section 6.5 says what erasure does with it.
- **What the club application form gives away.** The form refuses a name or web address that is already in use by any club or course space, whatever its status or visibility, or by another person's open application, drafts included. An applicant can therefore learn that an unlisted, inactive or archived club with that exact name exists. The message is the same in every case, and it does not say which one it is or who is in it.
- **My Involvement** has a "Your courses" section. Its "What Engage stores" disclosure says Engage keeps the LMS username, the enrolment role and the group memberships, and does not keep email, name, grades or progress. It shows the last sync date. It does not mention the numeric LMS account ID or the link to the Engage account, which Engage also stores. Put both in your own user notice.
- **The recommendation opt-out** is the switch "Include me in course recommendations" in the same section. It sets `share_course_signals`, which defaults to on. Turning it off removes the user from other people's peer counts from the next request. It does not hide the user's own recommendations. The API does not check the flag for the viewer, and the club directory's recommendation rail is shown whenever the API returns clubs, so the switch does not hide it either. It does not change course-space membership or the course data the user sees. The code does not hide the rail after opt-out, and the e2e suite does not test that.

### 7.1 Event online links

An event can have a join link for an online or hybrid part (`Event.online_url`, https only). Only people registered for the event (RSVP) and the event's managers receive the link itself, on the event page. Anyone else who can see the event is told only that a link exists, and that it is shared after an RSVP. Waitlisted and offered people get no link until they are registered. The link never appears in event lists, the public API or its API tokens, `.ics` files and calendar feeds, webhook deliveries, notifications or emails. A change to the link notifies registrants, as a time or place change does, and that notice does not include the link. The link belongs to the event rather than to a person, so it is not part of the personal data export or erasure in sections 5 and 6.

### 7.2 Link previews

With `ENGAGE_LINK_PREVIEWS` on, an event page and a club page carry Open Graph tags, so a chat app or a search engine can show a card when someone pastes the link. The setting is off by default, and the demo turns it on.

- **Public events and clubs.** The card shows the event's title, its date and time in the event's own time zone, the club's name and a picture. A club card shows the club's tagline, or "A club on {brand}" when the club has none. The picture is the event's cover, else the club's cover, else the club's logo. Only what an anonymous visitor can already see gets a card: a published campus event of a listed, active club, or a listed, active club.
- **Everything else gets no tags,** and the page is served as it is: members-only events, drafts, events waiting for review, cancelled events, events and clubs that are unlisted, inactive or archived, and unknown links.
- **Never shown:** the location, the description, the attendee or RSVP counts, the online link, the check-in code, and the names of officers or attendees.

A course-context link, such as `/c/<context>/events/<id>`, gets the same card, and its `og:url` carries the context identifier. The picture and the link need `ENGAGE_PUBLIC_BASE_URL`; without it the card has a title but no picture or link. Anyone who opens a public event or club page can read these tags, so turn the setting on only where public listings are acceptable, as with `ENGAGE_PUBLIC_CALENDAR`.

### 7.3 Shared involvement records

A learner can make a link that shows their involvement record to anyone who has it, without a sign-in. The link lasts 30, 90 or 365 days, and the learner can turn it off sooner.

- **Left out unless the learner includes them:** unlisted clubs, with the learner's officer roles in them and their events; members-only events of any club; and every badge that the items left on the page would not have earned by themselves. The learner chooses for each link, and the choice is off by default. It cannot be changed on a link that exists, so the learner makes a new one. Links made before this choice existed leave these items out.
- **Checked each time the link is opened,** not when it was made. A club that becomes unlisted later drops off the links that leave unlisted clubs out, and it returns if it is listed again.
- **The club that owns an event decides.** A campus event of a listed club stays when an unlisted club co-hosts it, because the record never names co-hosts. An event that an unlisted club owns is left out, whoever co-hosts it.
- **A badge must be earned by what is shown.** The badge's own rule runs again on only the clubs, officer roles and events the link shows, as of the day the badge was given. This covers campus-wide badges and club badges alike. For example, a badge for two terms as an officer is left out when one of those terms was in an unlisted club. A badge can also go when nothing on the link is hidden, because its check-in was at an event that was later cancelled, or because the learner left a club and joined it again.
- **Always shown:** the learner's display name, and listed clubs (archived and inactive ones too) with their campus events.
- **Never shown:** course spaces, the learner's email address and the addresses of club pages.

The page does not say that anything was left out. Some hints remain. Badge names and descriptions are free text, so staff should not name an unlisted club in a badge that others can earn. A person who opened the link earlier can notice that something has gone. A person who knows the campus's badge rules can notice that a badge is missing. The learner's own page, its print view and the personal data export are not reduced.

## 8. Recommendations and minimum group size

- **Threshold:** a club is recommended only when at least `ENGAGE_RECOMMENDATION_MIN_PEERS` peers (3 by default) are active members of it.
- **Buckets:** `10+` for 10 or more peers, `5+` for 5 to 9, and `3+` for fewer than 5. The `3+` label is fixed, so a threshold below 3 still shows "3+" for a single peer.
- **What is shown:** the club, its bucket and a reason (`course` or `program`). No peer is named or identified.
- **Who counts as a peer:** a learner with an active enrolment in a course that the viewer is actively enrolled in, or in any course of a program the viewer is actively enrolled in. The peer's account must be linked and must have sharing on. The My Involvement copy says "people in your courses". For program peers, that is not accurate, so record it as a gap in your notice.
- **Limits of the threshold:** it is a minimum count, not an anonymity guarantee. A bucket still tells the viewer that at least that many people in their courses or programs joined the club. Decide whether that suits your institution, and raise the threshold if it does not.

### 8.1 Analytics reports

- **What is stored:** one row per campus-local day for the whole campus, and one per day for each organization (clubs and course spaces). Each row holds counts only: events held, RSVPs, check-ins, unique students, first-time students, new and active memberships, and no-shows. No row holds a user, and no export or erasure step is needed for it.
- **Who reads them:** campus staff read the campus report. Officers, and course-space managers, read their own organization's report. Students and ordinary members get 403. Course spaces follow the same manager rule as the roster and the attendance summary.
- **Small numbers:** in the campus report's clubs by check-ins, a count from 1 to 4 is returned as null with `suppressed: true`, and the page and CSV file show it as `Hidden`. Campus totals and daily figures are exact. So are events by category, because they count published events and not people. If the total minus the visible rows would give the hidden counts away, the next smallest club's count is hidden as well, and nothing says which one it is.
- **What hiding does not prevent:** it stops casual reading, not someone determined. A staff member can compare two date ranges, or read the daily figures. When every row is already hidden, the total can still give a count away. Campus staff can open every roster anyway.
- **Exact counts:** club and course-space reports show exact counts, including per-event RSVPs and check-ins and repeat attendees. Only campus staff and that organization's managers read them, and those managers can already see each attendee in the event's attendance export, so the rule is not applied there.
- **Opt-out in course spaces:** learners who have turned off course signals (`share_course_signals`) are left out of course-space counts, both in the rollups and in the live queries. A day older than a week keeps the figures from when it was last computed, so it can still count someone who opted out later. The course attendance summary and rosters do not apply this switch. Someone who compares them with the report can work out who opted out. Decide whether they should.
- **Membership figures:** Engage keeps no membership history. Membership counts use the current active memberships and their join dates. A past day's figure can therefore differ from the figure at the time, and a membership that ended before the rollup is not counted on earlier days.
- **Recent days move:** rollups for the last seven complete days are recomputed hourly, so a late check-in or a voided attendance reaches the reports. Older days are not recomputed except by `engage_rollup_stats`.
- **CSV downloads** have a budget of five per hour per user of their own, separate from the personal data export's budget, and the JSON report does not use it.

### 8.2 Event feedback

- **What is stored:** one row per student and event, with the rating (1 to 5), an optional comment of up to 500 characters, and when it was first and last saved. The row is kept while the event exists.
- **Who can give it:** a student who checked in to the event, while the event is published and within 14 days after it ends. A check-in voided before the event ended does not count. One voided after the end still does. A student who attended can also rate an event that is no longer open to them, for example after it was limited to members or they left the club. Its address then shows only the event's name, date and club with the form. Officers of the hosting club, and of a co-host added before the event ended, cannot rate it.
- **Who sees what:** the student sees their own rating and comment. Officers and staff of the event see the results without names as soon as the event has ended, and each new or changed answer shows at once. The results are the number of responses and, once five people have answered, the average, the count for each rating and the comments. The comments are sorted alphabetically, so their order does not show who sent them or when. No name, user ID or time appears with a rating.
- **Staff access:** feedback is not anonymous to campus staff. In the Django admin they can read each rating and comment with the name of the student who sent it. They can also delete an abusive or fraudulent answer. The audit log records each delete as `feedback.deleted`, with the event and the staff member, and without the student, the rating or the comment. Officers do not see that entry.
- **Threshold:** results are hidden until five people have answered (`SMALL_COUNT_THRESHOLD`). Below that, officers see the number of responses and nothing else. This is a minimum count, not an anonymity guarantee. A higher threshold needs a code change, because it is a constant and not a setting.
- **Every answer stays in the results:** voiding or restoring a check-in, adding or removing a co-host or an officer, and moving the event do not take an answer out. It leaves only when the student's account is erased or campus staff delete it.
- **Moving the end of an event:** officers can change an event's time whenever they want, also after it has ended. The results are hidden while the end is in the future, and return when it has passed. The 14 days always count from the current end. An earlier end can close feedback at once, and a later one gives students more time to answer or to change an answer.
- **Cancelled events:** cancelling an event stops new answers at once, and the event page no longer shows the results. The API still returns them to the event's officers and staff.
- **What officers can learn about one person's answer:** officers see no names, but they can often work out what one person sent, and Engage does not prevent it.
  - **By looking twice.** The results are live. An officer who knows when someone answers can look before and after. The count for one rating goes up by one, and any new comment is that person's. This works for every answer after the fifth, however many people have answered, and for a changed answer.
  - **By choosing who can answer.** Officers run check-in, also after the event. If only four people whose answers they know and one other student are checked in, the results give away that student's answer. An officer can also stop someone who has not answered yet, by voiding their check-in and then moving the end of the event past that moment. Adding a co-host and then moving the end does the same to that club's officers.
  - **By noticing what is gone.** Erasing an account or deleting an answer takes one answer out of the results. Officers can do neither, but the club's activity log shows when a member's account was erased.
  - **With few answers.** Someone who knows who attended can work out ratings from the average and the count for each rating.
- **What students are told:** the form says "Club officers don't see your name, but they may be able to work out which answer is yours. Campus staff can see who sent it." It does not say that officers can also compare the results over time. Decide whether all this suits your institution, and add what your students should know to your own user notice.
- **What the audit log keeps:** changes to an event's time (`event.schedule_changed`), to who it is for (`event.audience_changed`) and to its co-hosts, and each voided or restored check-in. The club's activity log shows them all. The audit log does not record who looked at the results.
- **Export and erasure:** the student's own rows are in their personal data export, under `event_feedback`, with the event title, rating, comment and times. Erasing the account deletes them.
- **Not in reports:** feedback does not appear in the campus or club reports or in their CSV files.

### 8.3 Imports

Campus staff can import clubs, people, memberships, officers, past events and attendance from the files of another system. [Imports](features/imports.md) says what an import does.

- **People get an account before they know about Engage.** They appear in the member lists of their clubs at once, with the name from the file. Section 7 says who sees those lists. The club's officers and campus staff also see that someone has not signed in yet. Engage sends them nothing before their first sign-in, so tell them yourself before you import them.
- **What an account from a file holds:** the name and the sign-in ID. It has no email address, no password and no rights. The first sign-in with exactly that ID opens it, and replaces the name and adds the address with those of the sign-in.
- **Email addresses in a file** never match anyone to an account and are never stored on one. Staff see them while they review the rows, with a warning when someone already has an account with that address. They are deleted with the rows. A club's contact address is imported as it is.
- **How long it is kept:** Section 5 lists the file, the rows, the sign-in links and the accounts that nobody used. The other records stay like any other club record.
- **Who can see a file or its rows:** campus staff only. The file is in the database and never in media storage. The audit log says who imported what kind of file and when, with counts and without anyone's name.
- **Export:** a person's data export has the rows about them that are still kept, their ID in the other system, their officer seats from a file and, when they came back after an erasure, the date of that erasure.
- **Erasure works before a first sign-in too,** because the person has an account. It also deletes the rows about them and the link to the other system. Then no later file can bring them back: Engage keeps a hash of each of their sign-in IDs, keyed with `DJANGO_SECRET_KEY`, and refuses a row with the same ID. The row says "This person can't be imported", without a reason, and its values are emptied. Someone who signs in again has an account again, and later files work for it.
- **What the hash cannot do:**
  - Accounts that were erased before v0.4.0 left no hash, so a file can bring those people back. Take them out of the file first.
  - It is a hash of each sign-in ID that the account had. A file that names the person by another sign-in creates a new account.
  - Another `DJANGO_SECRET_KEY` makes every stored hash useless, and nothing warns about it. If you change the key, take erased people out of your files yourself.
- **What an erasure cannot reach:** the uploaded file, for up to 7 days when its import is never applied, a row of a membership or attendance file when Engage cannot tell whose it is, and backups, which can hold a whole file. Such a row names the person only by their ID in the other system. Engage cannot tell when no people file gave that ID to anyone, or when two rows give it to different people. The person's data export leaves these rows out too. They have no name and are deleted with the other rows (Section 5).

## 9. Your obligations as the operator

- You are the data controller for your installation. You decide the purposes and means of processing the LMS data.
- Record the lawful basis for copying LMS data and for the recommendations, for example legitimate interest or public task. Which basis applies, if any, is your decision.
- Decide whether a data protection impact assessment is needed under the law that applies to you. The sync copies data about people who have never used Engage, and recommendations are built from other people's enrolments. Both facts may bear on that decision.
- Keep the retention settings, the deletion procedure and your decisions in your own records.
- Tell learners and staff what is copied, as your law requires. Section 7 describes the in-product disclosure, which does not cover everything the connector keeps.
- The LMS credential is a global staff account on a system you may not run. Agree its use with whoever runs the LMS.

## 10. Checklist for an operator

1. Record the lawful basis, and decide whether an impact assessment is needed.
2. Decide which courses will be tracked, and who may track them.
3. Set `ENGAGE_PUBLIC_BASE_URL` to the public HTTPS address of Engage before you enable Deep Linking.
4. Review `ENGAGE_SYNC_RETENTION_DAYS`, `ENGAGE_SPACE_ARCHIVE_AFTER_DAYS` and `ENGAGE_RECOMMENDATION_MIN_PEERS`.
5. Decide whether `create_course_spaces`, `create_group_spaces` and `course_staff_manage_spaces` suit your policy, and set them before the first sync.
6. Keep the connector secret out of shared configuration and shared logs. Rotate it if it has been shared.
7. Run `engage_doctor` with network checks after setup and after each upgrade.
8. Confirm a sync worker is running: `engage-worker` under Tutor, or your own process elsewhere.
9. Run `engage_purge_expired` regularly. The hourly cron entry in [operations](operations.md#periodic-maintenance-engage_purge_expired) does this.
10. Before you import a file of people, tell them, and take people who asked to be erased out of it ([8.3](#83-imports)).
11. When someone asks for erasure, follow [6.4](#64-lms-user-erasure-path) for the copied LMS data and [6.5](#65-personal-data-export-and-engage-account-erasure-tombstone) for the Engage account. Do 6.4 first, because it needs the link that 6.5 removes.
12. When you decommission an LMS, run `engage_connector_purge` with `--dry-run`, then without it, then remove the LMS application and user.
13. Review untracked courses and disabled connectors yourself. No retention rule removes their rows.
13. Limit who can download attendance. Course-space exports include LMS usernames.
14. Put the gaps from Sections 5 to 8 into your own user notice and privacy records.
