# local_engage

Companion plugin for [Engage](../../README.md). Licence: **GPL-3.0-or-later** (the Engage service
itself is AGPL-3.0; the two programs only talk over HTTP and LTI and share no code).

Installation and operation are described in [INSTALL.md](INSTALL.md) and in the "Moodle" section
of the [repository README](../../README.md). This file holds the **Stage 7.0 spike findings**
that the design rests on. The browser setup wizard (*Server > Connect to Engage*, Stage 7.10) is
described in INSTALL.md section 3a: `classes/connect_wizard.php` holds its logic and
`classes/pusher.php` signs the credential push with `mod_lti`'s platform key
(`jwks_helper::get_private_key()`, audience = the Engage tool's `lti_types.clientid`).

## Operating notes

- **Connect and disconnect.** Finish setup and rotation push the credentials to Engage. Disconnect
  revokes the token and deletes the OAuth client locally, then sends a signed notice to
  `POST /lti/platform/disconnect/` on a best-effort basis. Engage turns off the paired Moodle
  sign-in provider and connector when it answers 2xx with `disconnected`; the registration stays
  enabled. If the notice fails, the page says so and Engage staff turn the sign-in provider and
  connector off there.
- **Change nudges.** Enrolment, group and cohort changes on a connected site queue a signed
  `POST /lti/platform/nudge/` to Engage, which then syncs the affected course (or refreshes the
  cohorts) about a minute later. The nudge names only the course id and the reason; it carries no
  user data. It runs from cron as an adhoc task, so a slow or unreachable Engage never delays the
  change. A refusal is printed to the cron output and not retried; Engage's scheduled sync covers
  it.
- **Sync timing.** A wizard-created connector syncs every 6 hours (`sync_interval`), and a user's
  sign-in queues a sync of that user's tracked courses (at most once per course every 5 minutes).
  **Sync now** on the Connector admin page and `engage_sync --once` run one immediately.
- **Students.** A student appears in a course space after the first sign-in to Engage, because a
  membership needs an Engage account.

## Spike findings (Stage 7.0)

Run 2026-11-03 against moodle-docker with Moodle 4.5.15+ (PHP 8.3) and 5.3+ (PHP 8.3) on
PostgreSQL. Evidence level per item: **verified** (observed on a running site) or
**UNVERIFIED** (source reading only, or not run). Scrubbed samples (no names, emails, tokens,
secrets, sesskeys or keys) are in `service/tests/fixtures/moodle/`.

### Q0. Environment facts for dev, CI and docs

- moodle-docker sets `wwwroot` to `http://localhost:<port>`. Moodle redirects any other host
  (`127.0.0.1`), which turns a POST into a GET and breaks web-service calls. Always use
  `localhost`. Verified.
- Inside the container `localhost` is the container; reach a host-side tool through
  `host.docker.internal`. Cookies ignore ports, so give each site its own `$CFG->sessioncookie`.
  Verified.
- **moodle-docker does not serve 5.1+'s `public/` docroot by default.** Set
  `APACHE_DOCUMENT_ROOT=/var/www/html/public`; the root `config.php` stays at the repo root.
  Verified (working override; the default is the image's `/var/www/html`).
- A 5.x checkout from git needs `composer install` (without it `/r.php/...` fatals). moodle-docker
  does not run composer. Matters for the 7.7 CI. Verified.
- Moodle's curl security blocks `localhost`, private ranges and non-80/443 ports by default
  (`curlsecurityblockedhosts`, `curlsecurityallowedport`). Registration and deep-link return
  fetch the tool's `jwks_uri` server-side, so a dev tool on `host.docker.internal:<port>` needs
  these relaxed on the dev site only. Production needs a public HTTPS Engage. Verified.

### Q1. Deep Linking "Select content": framed modal. 7.6 IS needed

- On both versions the button opens a Bootstrap modal with an `iframe`
  (`Sec-Fetch-Dest: iframe`); no window is opened. The tool's launch container setting (3 or 4)
  does not change this. Verified, screenshots kept in the spike area.
- The request carries `accept_presentation_document_targets = [frame, iframe, window]`,
  `accept_types = [ltiResourceLink]`, `accept_multiple = true`, and a
  `deep_link_return_url` with a sesskey. `launch_presentation` has only `locale`, no
  `document_target`. Verified.
- Moodle fetches Engage's `jwks_uri` server-side on return; it must be publicly reachable.
  Verified.
- A per-item `window: {targetName: "_blank"}` is ignored: the activity gets
  `launchcontainer = 1` (inherit the type). Verified on 4.5; same code path on 5.3
  (UNVERIFIED by run).
- **Decision:** implement 7.6. Detect the framed deep-linking launch by message type and
  `Sec-Fetch-Dest`, serve a token-scoped picker frameable only by the issuer origin, and post the
  signed response to `deep_link_return_url`. A deep-linked activity cannot ask for a new window.

### Q2. Dynamic Registration

Verified on 4.5 and 5.3 with a stub tool driven by Moodle's own Tool URL flow.

- Moodle loads the tool URL in a full-width **iframe** on the Manage tools page (request
  `Sec-Fetch-Dest: iframe`, `Referer` the Moodle root). The registration page must allow framing
  from the issuer origin (Engage's `frame-ancestors` is the validated config origin). Moodle
  closes the iframe on `postMessage({subject: 'org.imsglobal.lti.close'})`.
- `openid-configuration.php`: `issuer` = wwwroot, `registration_endpoint` =
  `{wwwroot}/mod/lti/openid-registration.php` (same origin as the issuer),
  `product_family_code = moodle`, `version = $CFG->release`, messages
  `LtiResourceLinkRequest` and `LtiDeepLinkingRequest`. Identical on 4.5 and 5.3.
- The registration token is an RS256 JWT, single use (second use gives HTTP 401
  `token_already_used`), valid one hour.
- The response is **HTTP 200** (not 201), echoes `client_id` and returns `deployment_id` as a
  string in the tool configuration (equal to the type id). **No `registration_client_uri` and no
  `registration_access_token`** are sent; Engage stores neither field. Only the
  `LtiDeepLinkingRequest` message is echoed back.
- **`domain` must equal host[:port] of `target_link_uri`**, otherwise HTTP 400 with the bare
  body `domain_targetlinkuri_mismatch` (not JSON). Moodle strips only `www.` and keeps the port.
  Engage derives `domain` from `ENGAGE_PUBLIC_BASE_URL` including any port. Moodle's errors are
  bare strings with 400 or 401, mapped to `registration_rejected`.
- **The new type lands `pending`** (`lti_types.state = 2`); an admin must press Activate (UI
  shows Active afterwards; the DB value after activation was not re-read, UNVERIFIED).
  `coursevisible = 1` after DR, so teachers do not see it in the activity chooser until it is
  2 (source `mod/lti/lib.php`, UNVERIFIED by run).
- **DR cannot request a window:** `registration_to_config` hard-sets `launchcontainer = 3`
  (embed), ignores per-message placements, and honours only the deep-linking message.
  After an admin sets the container to 4, launches carry `document_target = window`
  (`Sec-Fetch-Dest: document`), the activity page says it opened in a new window and a popup
  opens. Verified.
- **Decision:** `local_engage` sets the tool's `launchcontainer = 4` and `coursevisible = 2` after
  approval (and reminds the admin to activate it). Operators are still told to check "Launch
  container: New window".
- The requested `claims` drive what Moodle sends: `name`, `given_name` or `family_name` turn on
  name sending, `email` turns on email sending, and omitting them turns them off
  (`registration_helper.php`). **Engage requests `email` today; omitting `email` from the
  requested claims means Moodle sends no email**, which avoids receiving it (we never link by
  email). Whether `ext.user_username` disappears when names are off is UNVERIFIED.
- Real launch claims: `sub` = `$USER->id` as a string and equals the web-service user id (student
  4, teacher 3, admin 2); `context.id` = the course id; roles are Learner / Instructor
  (admin: Administrator plus Instructor); `deployment_id` = "1"; `return_url` carries a sesskey;
  the id_token verifies RS256 against `/mod/lti/certs.php`; OIDC login arrives as a POST to the
  tool; the auth endpoint is `/mod/lti/auth.php`. Verified.
- 4.5 and 5.3 behave the same for config, registration, pending state, deep-link modal and launch
  claims.

### Q3. `core_enrol_get_enrolled_users`

Verified (4.5 and 5.3 identical in shape).

- It does **not** return only the requested fields: `userfields=id,username,roles,groups`
  returns `id`, **`fullname` always**, `roles`, `groups`. `username` is dropped unless the role
  has `moodle/user:viewalldetails`. `groups` is omitted (not `[]`) for users with none. `roles`
  entries are `{roleid, name, shortname, sortorder}`. Empty `userfields` errors on 4.5
  (`invaliduserfield`) and is accepted on 5.3. Unknown option names are ignored. `fullname` is
  personal data that arrives unrequested.
- There is **no suspended/status field.** The default list includes suspended and time-expired
  enrolments. `onlyactive=1` returns active only; `onlysuspended=1` returns suspended plus
  expired. Both need `moodle/course:enrolreview`. **Decision:** mark suspended enrolments by
  diffing the all-users call against the `onlyactive` call.
- `limitfrom`/`limitnumber` is a row offset ordered by id.
- A site-suspended user with an active enrolment is still returned and counts as active.
  Deleted users are dropped.
- **Silent wrong rosters (HTTP 200, no error):** without `moodle/user:viewdetails` 4.5 returns
  only course contacts and 5.3 returns every user as a minimal `{id, fullname, profileimageurl}`
  with no roles or groups; in a separate-groups course without `moodle/site:accessallgroups` the
  result is `[]` (run on 4.5; 5.3 same code, UNVERIFIED by run).
- **Decision:** the adapter runs a **roster canary** at connect time and on each sync (a
  non-empty course must return rows that have `roles`; absent `roles` on every non-contact row
  is an error) and treats an empty or role-less roster as a failure. The 6.4 **mass-removal
  guard** stays on, because a silent empty roster looks like "everyone left".

### Q4. Capabilities and error shapes

Method: leave-one-out ablation on both versions, role assigned at system context. Verified.

| Function | Needs |
|---|---|
| all | `webservice/rest:use` (else `accessexception`) |
| `core_course_get_courses_by_field` | nothing more for visible courses; hidden courses are silently omitted without `moodle/course:viewhiddencourses`; includes the site course id 1 (filter it) |
| `core_course_get_courses` | `moodle/course:view` + `viewhiddencourses` (else `errorcoursecontextnotvalid`); includes id 1 |
| `core_enrol_get_enrolled_users` | `moodle/course:view`; one of `viewparticipants`/`enrolreview`; **`moodle/user:viewdetails`** (silent failure without it); `enrolreview` for `onlyactive`/`onlysuspended`; `site:accessallgroups` for `groupid` and separate-groups courses; `role:review` only for `withcapability` |
| `core_group_get_course_groups`, `core_group_get_group_members` | **`moodle/course:managegroups`** required (live `nopermissions`), plus `course:view` |
| `core_group_get_course_user_groups` | returns `[]` silently without `managegroups` |
| `core_cohort_get_cohorts`, `_search_cohorts`, `_get_cohort_members` | `moodle/cohort:view` (or `manage`) only |

- Cohort members come back as user ids only. Group functions return `enrolmentkey`; never
  persist it.
- Not needed: `moodle/role:review`, `moodle/user:viewalldetails` (the connector identifies users
  by `id`).
- **Decision (read-only role):** group names and memberships are **derived from the `groups`
  field of the enrolled-users rows**, so `moodle/course:managegroups` (a write capability) is
  **not** required. Empty groups are not mirrored (they have no members and no space), and ids
  come from `groups[].id` and `groups[].name`. `core_group_get_course_groups` is used only if the
  operator opts in by granting `managegroups`.
- Minimal capability list (4.5 and 5.3): `webservice/rest:use`, `moodle/course:view`,
  `moodle/course:enrolreview`, `moodle/user:viewdetails`, `moodle/cohort:view`,
  `moodle/site:accessallgroups`, optionally `moodle/course:viewhiddencourses`.
- **Error shapes.** Everything is HTTP 200 with `{exception, errorcode, message}`
  (`debuginfo` only under developer debug; never store it). A missing `moodlewsrestformat`
  returns XML. Observed `errorcode`s: `invalidtoken`, `accessexception` (expired token, missing
  `webservice/rest:use`, function not in the service, disabled service, unauthorised user: not
  distinguishable), `wsaccessusersuspended`, `wsaccessusernologin`, `nopermissions` (message
  names the capability), `errorcoursecontextnotvalid`, `invalidrecord`, `invalidparameter`,
  `invaliduserfield`. With web services or the REST protocol disabled: **HTTP 403 with an empty
  body**. An expired token is deleted by Moodle on use, so the connector must be re-provisioned.
- **No `nologin` connector user:** the web-service layer refuses it (`wsaccessusernologin`).
  **Decision (revised after review):** the provisioning user uses manual auth with a long random,
  unusable password, and the plugin marks the account with a user preference; a pre-existing
  unmarked account is refused unless `--adopt-existing` (password replaced, no other roles).
  The `webservice` auth plugin was evaluated as an alternative (it refuses interactive logins):
  tokens work with it on 4.5, but on 5.3 Moodle answers `wsaccessusernologin` unless the plugin
  is enabled in Manage authentication, so it is not used.
- A service restricted to named functions blocks everything else (`function_not_in_service`
  verified). Token IP restriction and expiry policy are UNVERIFIED.

### Q5. `local_oauth2` (Enovation)

- Releases: the 4.5 branch is `4.5.8` (`2025041408`), the 5.3 branch `5.3.0` (`2026100500`).
- Client storage: table `local_oauth2_client(id, client_id, client_secret char(100),
  redirect_uri char(1333), scope char(1333), require_pkce int)`. No grant-types column (grants are
  global settings). **Secrets are stored in plain text.** Verified.
- **No CLI or API creates clients**: `cli/generate_keys.php` only makes keys, the admin form does
  a raw `insert_record`, and `moodle_oauth_storage::setClientDetails` does not set
  `require_pkce`. **Decision:** `provision.php --oauth` inserts a client only when the table has
  exactly the columns above, and otherwise prints the exact admin-UI steps. It never touches
  other tables.
- Endpoints: authorize `/local/oauth2/login.php`, token `/local/oauth2/token.php`, userinfo
  `/local/oauth2/userinfo.php`, jwks `/local/oauth2/jwks.php`, refresh
  `/local/oauth2/refresh_token.php`, discovery `/local/oauth2/openid_configuration.php`
  (`code` only, `S256`, `client_secret_basic|post|none`). Verified.
- A real auth-code + PKCE flow works on 4.5 and 5.3. Token response keys: `access_token`,
  `expires_in`, **`id_token`**, `scope`, `token_type` (no `refresh_token` unless
  `offline_access`). The id_token is RS256, verifies against `jwks.php`, carries `iss`, `aud`,
  `sub`, `auth_time`, `iat`, `exp`, `nonce` and profile claims. **`sub` = Moodle user id**, the
  same id as the LTI `sub` and the web-service `id`. The access token is not a web-service
  token. Verified.
- **Decision:** the Engage Moodle login adapter verifies the `id_token` against `jwks.php`
  (issuer, audience, nonce, expiry) and takes `sub` from it, with the userinfo endpoint as the
  fallback for profile fields. `email_verified` is just `emailstop == 0` and is **not**
  verification: never trust it, never link by email.
- Every first login shows a consent screen; no skip option was found.
- PKCE: a `require_pkce=1` client without a challenge gets 400 `invalid_request`; a missing or
  wrong verifier gets 400 `code_verifier_missing` / `code_verifier_mismatch`. Verified on 4.5;
  on 5.3 only the happy path was run (UNVERIFIED for negatives). `refresh_token` behaviour and
  behaviour at scale are UNVERIFIED.
- **Licence:** no LICENSE or COPYING file and no SPDX identifier; every PHP file header says
  "GNU GPL v3 or later" and `gh` reports no repository licence. The bundled library is MIT.
  **Decision:** `local_oauth2` is **never bundled or vendored**; it is documented as an optional
  separate install, and the upstream should be asked for a LICENSE file.

### Q6. Moodle 5.3 core REST API / OAuth 2

- Admin entry: Site administration > Development > "Moodle REST API UI (SwaggerUI)"
  (`/r.php/admin/swagger`). The OpenAPI JSON is at `/r.php/api/rest/v2/openapi.json` (needs the
  composer install above). The Swagger UI did not render operations headless, so the evidence is
  the OpenAPI JSON and a route grep.
- Endpoints present: OAuth client administration, templates, question banks/categories/counts,
  and `/user/{user}/preferences`. **No identity endpoint, no enrolment, group or cohort reads and
  no course list**; scopes such as `core_enrol:enrolment:read` are declared but no routes use
  them. Only the authorization-code flow is advertised, and there is **no OIDC** (no id_token,
  userinfo, jwks or discovery). Verified on 5.3.
- **Re-checked for F4 (5.3.1 weekly, end to end on PostgreSQL):** core's authorization server
  (`core\oauth2\server`, League OAuth2 Server, PKCE required per confidential client) serves
  `/r.php/oauth2/authorize` and `/r.php/oauth2/token`. The access token is an RS256 JWT whose `sub`
  is the Moodle user id and whose `aud` is the client id. Engage confirms `sub` with the server:
  `GET /r.php/api/rest/v2/user/{sub}/preferences` with the token answers 200 only for the token's own
  user (`check_user`). The server checks the signature, expiry and revocation on that call, so no
  signing key has to be published. Engage's `moodle_core` provider kind does this
  (`service/src/engage/identity/adapters/moodle_core.py`).
- **Limits:** the client needs the scope `core_user:user:read:self`. Core exposes no name or email
  through it, so such a login has no profile claims. An administrator creates the client in Moodle
  (confidential, grant types `authorization_code` and `refresh_token`, PKCE required, redirect URI
  `https://<engage host>/auth/callback/<provider id>/`, where the provider id is the Engage login
  provider's UUID). Core has no id_token and no userinfo endpoint.
- **Decision:** `local_oauth2` stays the login path for Moodle 4.5 and for sites that keep it. On
  Moodle 5.3+, `moodle_core` is an alternative that needs no plugin. The roster sync is unchanged and
  still reads through the web services.

### Q7. Navigation: opening a new tab from `primary_extend`

- Server-side node attributes **do not survive rendering** on 4.5 or 5.3: an `action_link` with
  `target=_blank`, a plain URL node and `add_attribute('target', '_blank')` all render without
  `target` (the primary navigation is exported as arrays that drop it; mobile drawer likewise).
  Verified with a throwaway plugin.
- What works on both versions: a `core\hook\output\before_footer_html_generation` callback that
  injects, with `$PAGE->requires->js_amd_inline(...)`, a delegated capture-phase click handler
  calling `window.open(href, '_blank', 'noopener,noreferrer')`. Ctrl/meta/shift-click stay
  native; a click before the AMD loads falls back to a same-tab navigation. Retargeting links
  with `setAttribute('target', '_blank')` after load is unreliable (the more-menu JS rebuilds the
  DOM) and must not be used. Verified.
- **Decision:** the navigation node is added through `primary_extend`; new-tab behaviour comes
  from the `before_footer_html_generation` JS hook, scoped to the Engage node.

### Q8. Other checks

- `core_course_get_courses_by_field` has no pagination or field selection. About 1.2 KB per
  course minimum (1.7 KB average): 303 courses = 489 KB in about 2.3 s; fields include
  `summary`, `contacts` and `courseformatoptions`. Filters: `id`, `ids`, `shortname`,
  `idnumber`, `category`. `core_course_get_courses` is 212 KB for the same site. Verified.
  **Decision:** use the unfiltered call only for the admin picker; sync fetches by id.
- `core_cohort_get_cohorts`: no pagination (63 cohorts = 9 KB), returns hidden cohorts, no
  `contextid`. `core_cohort_search_cohorts` returns `{cohorts: [...]}` with no total, default
  page size 25, `limitnum=0` returns all, ordered by name, and **`limitfrom` is a page index**
  (offset = `limitfrom * limitnum`), unlike enrolled-users where it is a row offset. Stop when a
  page is shorter than `limitnum`. Verified.
- LTI `sub` = `$USER->id` = web-service user id, on both versions. Verified.

### Still UNVERIFIED (conservative choices apply)

5.3 PKCE negatives; 5.3 `window`-item placement; 5.3 separate-groups silent empty;
`offline_access`/refresh in `local_oauth2` and behaviour at scale; whether `ext.user_username` is
dropped when names are off; activity-chooser visibility at `coursevisible = 1` (source only);
production `curlsecurity*` interplay; web-service token IP restriction and expiry policy;
MySQL/MariaDB; `docker compose down` behaviour (moodledata lives in the container; use
`stop`/`start`).
