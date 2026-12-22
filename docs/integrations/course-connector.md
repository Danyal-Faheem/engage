# Course connector (Open edX, Moodle, Canvas)


The connector mirrors courses, enrolments and course groups (cohorts and teams) from an Open edX LMS. Engage uses that mirror for course spaces, course-scoped attendance, peer recommendations and LTI Deep Linking. Nothing is mirrored until an operator creates an enabled connector and tracks a course. The data handling is described in [`docs/privacy.md`](../privacy.md).

## What It Does

- **Course mirror:** tracked courses, their enrolments (learners and teaching staff) and their cohort and team memberships are copied from the LMS.
- **People who leave:** a person the LMS lists as inactive counts as having left, even if it goes on listing them, as Open edX does. Their enrolment ends, with the space memberships that sync created for it and their place in the course's groups. Nothing about them is stored again unless they enrol again. A person who was already inactive when the course was first synced is never stored.
- **Course spaces:** a tracked course can get a course space, and each of its sections, cohorts, teams and groups can get a group space. Membership follows enrolment.
- **Attendance:** officers of a space can manage it, including the attendance export. Teaching staff are officers of their course space by default.
- **Peer recommendations:** clubs are suggested with a bucketed count of peers who joined them from the same courses or programs.
- **LTI Deep Linking:** an instructor or administrator can pick a club or event from a picker opened in the LMS and place a link to it in course content.

## Components

- **Connector:** one row per LMS, managed in the Django admin under Connectors. It holds the public and internal base URLs, the OAuth client ID, the *name* of the environment variable that holds the client secret, the login provider used to link accounts, an optional LTI registration, and the sync switches.
- **Network rules:** requests go only to public addresses, unless the connector has an internal URL. LTI Advantage (NRPS) connectors have no such field: an LTI registration that staff entered by hand may use a private address, and one from Dynamic Registration may not. See [LMS Addresses](../operations.md#lms-addresses) when the LMS is on a private network.
- **Mirror models:** `Course`, `CourseGroup`, `ExternalUser`, `Enrollment`, `CourseGroupMembership` and `Program` (a staff-defined set of courses with its own space). Courses and external users cannot be added or deleted by hand in the admin.
- **Sync jobs:** `SyncJob` is a database queue. A course has at most one queued job, and a course is never synced by two workers at once.
- **Worker:** `engage_worker --loop` polls all durable queues (course sync jobs, LTI AGS score passbacks, background jobs, and outbound emails) in fair round-robin order and triggers `engage_purge_expired` hourly. Both Docker Compose (`compose.yml` / `compose.dev.yml`) and Tutor (`tutor dev` / `tutor local`) run it as the `engage-worker` service (`engage_sync --loop` remains supported as an alias). Standalone installs should run `engage_worker --loop` themselves (see [Course data operations](../operations.md#course-data-operations)).
- **Scheduled enqueue:** on each worker pass, a tracked course that has never synced, or whose last sync is older than the connector's `sync_interval` (6 hours by default), is queued. A course whose last job failed within that interval is skipped.
- **Launch-time refresh:** an LTI launch of a course tracks it when the connector is attached to the launch's registration and `auto_track_launched_courses` is on. It queues a launch sync if the course has not synced in the last 15 minutes. The launch itself makes no LMS request. When a linked learner signs in, a launch sync is queued for their tracked courses that were last synced more than 5 minutes ago.
- **First launch of a new student:** a student who is on the mirrored roster gets in at the first sign-in through a login provider, as long as the course was synced within the last two sync intervals (12 hours by default). An older roster may list people who left, so it gives no access before the next sync. A course with more than 1,000 people also waits for the sync, because rebuilding it would hold up the sign-in. A student who enrolled after the last sync, or who launches without a login provider, sees "Adding you to this course" until the launch sync has run, and the page then opens by itself. When the worker does not take the sync within two minutes, or the sync fails or does not list the student, the page says what to do. The launch never gives access by itself. A course that missed two scheduled syncs counts as having no worker, so nobody is asked to wait there. Nobody waits either when the sync has no account to recognise them by, such as an LTI-only launch with an Open edX or Canvas connector.

## Course Spaces

Course spaces are created when `create_course_spaces` is on, and named after the course title. Group spaces are created for sections, cohorts, teams and groups when `create_group_spaces` is on, named `<short code or title> · <group name>`. Groups of kind `grouping` never get a space.

- **Unlisted and closed:** a course or group space is visible only to its active members and cannot be joined by request. Recommendations only offer clubs, so spaces are never recommended.
- **Who is a member:** an enrolled learner is a member once their LMS account is linked to an Engage account through the connector's login provider. A learner who has never signed in to Engage is mirrored but has no membership.
- **Teaching staff:** when `course_staff_manage_spaces` is on, a teaching-staff enrolment is an officer of the course space, and of any group space it belongs to. Otherwise it is a plain member. Program spaces have members only.
- **Manual memberships:** sync changes only the memberships it created (origin `sync`). Memberships added by hand are never changed or removed by sync.
- **Switches:** `create_course_spaces` and `create_group_spaces` only control whether new spaces are created. Turning one off does not archive existing spaces, and they keep syncing membership. `course_staff_manage_spaces` takes effect on the next sync: staff become members, and officer roles created by sync are demoted.
- **Archiving:** a course is archived when its end date is more than `ENGAGE_SPACE_ARCHIVE_AFTER_DAYS` (180 by default) in the past, or when it has stayed missing from the LMS for 7 days. Its spaces are archived, and they return to active when the course is active again.

## Recommendations and Opt-Out

`GET /api/v1/me/recommendations/` returns up to six clubs, each with `peer_bucket` and `reason`. It never names a peer.

- **Peers:** a peer has an active enrolment in a tracked course that the viewer is actively enrolled in, or in any course of a program the viewer is actively enrolled in. The peer's account must be linked and `share_course_signals` must be on. The viewer is never their own peer.
- **Threshold:** a club is recommended only when at least `ENGAGE_RECOMMENDATION_MIN_PEERS` peers (3 by default) hold an active membership in it.
- **Buckets:** `10+` for 10 or more peers, `5+` for 5 to 9, and `3+` for anything below 5. The `3+` label is fixed, so a threshold below 3 still shows "3+" for a single peer.
- **Reason:** `course` when peers from the viewer's own tracked courses meet the threshold, otherwise `program`.
- **Candidates:** active, listed clubs that are not closed to new members and that the viewer is not already an active member of.

The opt-out is the switch "Include me in course recommendations" on My Involvement, or `PATCH /api/v1/me/preferences/` with `{"share_course_signals": false}`. Both change the same field.

- The field defaults to `true`.
- When it is `false`, the user is left out of other users' peer counts. The change applies on the next request.
- It does not hide the user's own recommendations. The API does not check the flag for the viewer, and the club directory's rail appears whenever the API returns clubs, so the switch does not hide it either. It also does not change course-space membership.

## Deep Linking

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

On Open edX, Deep Linking and grades also need the tool keyset URL on each LTI component. See [Set the tool keyset URL](../install/open-edx-tutor.md#set-the-tool-keyset-url).

The endpoints are `GET /api/v1/deep-links/<id>/`, `GET /api/v1/deep-links/<id>/candidates/` and `POST /api/v1/deep-links/<id>/respond/`. They require a signed-in user who owns the session, and for a course-context session, an active elevated launch.

### Framed picker (Moodle)

Moodle opens "Select content" in a modal iframe, and the LMS may only accept the signed response from inside that frame. When a Deep Linking launch arrives with `Sec-Fetch-Dest: iframe` (or `document_target` of `iframe`/`frame`), Engage does not start a browser session and does not open a new tab. This is a narrow, deliberate exception to "no app framing":

- `continue` resolves the user only from an existing `LTIIdentity` (never by email or username). An unknown subject gets a session with no user.
- It mints a single-use 256-bit token (only its SHA-256 is stored, 30 minutes) and sends the frame to `/lti/deep-link/<token>/picker`. That page may be framed only by the registration's issuer origin, may submit forms only to itself and the LMS return URL, sends no Referer, and sets no cookie.
- The picker API accepts the token as `X-Engage-Deep-Link` on the three `/api/v1/deep-links/` endpoints only. It gives no access to any other API. Candidates are what that user may see, or listed clubs and campus events for a new identity.
- Submitting the selection consumes the session. A replayed or expired token is refused. Moodle must be able to fetch Engage's `/lti/jwks/` over public HTTPS to accept the response.
- Course associations ("discovery hints") are written only when the subject already has an Engage user.

### AGS Gradebook Passback

When an event is linked to an LTI context via Deep Linking (`accept_lineitem`) or a coupled launch (`ags_lineitem_url`), Engage syncs attendance changes asynchronously to the platform's Assignment and Grade Services (AGS 2.0) line item on a `0.0` to `1.0` scale (`scoreMaximum: 1.0`):

- **Check-in (`present`)**: submits `scoreGiven: 1.0`.
- **Void (`voided`)**: submits `scoreGiven: 0.0` (`void = 0`) rather than deleting the LMS gradebook column or score cell, so the LMS keeps a monotonic timestamped record of the change.
