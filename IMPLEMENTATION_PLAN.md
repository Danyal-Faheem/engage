# Engage implementation plan

Engage is an open-source (AGPL-3.0), self-hosted campus engagement service — clubs,
memberships, events and attendance — that integrates with learning platforms over LTI 1.3.
Open edX is the first platform; Moodle and Canvas follow. This document is the source of
truth for what gets built, in what order, and how each step is accepted. `HANDOFF.md`
records where work currently stands.

Status legend: **DONE** (merged on `main`, pushed, every acceptance criterion verified),
**PARTIAL** (code merged and pushed; listed acceptance criteria still open), **NEXT** (the next
stage to start), **PLANNED** (detailed, not started), **ROADMAP** (sequenced, re-plan first).
Acceptance criteria are never edited to match results; open items stay open until met.

| Stage | Title | Status |
|---|---|---|
| 0 | Repository housekeeping | DONE |
| 1 | Stabilise: security, correctness, CI | DONE |
| 2 | Identity, login and launch (backend) | PARTIAL — 2.8 real-LMS acceptance open |
| 3 | Frontend rebuild | PARTIAL — 3.9 acceptance open |
| 4 | Remove server-rendered product UI | DONE (code); Playwright/CI evidence below |
| 5 | Installable v0.1 | PARTIAL — 5.5 release gates open |
| R1 | Course-aware layer (Open edX connector) | ROADMAP — starts after v0.1 is tagged |
| R2 | Moodle | ROADMAP |
| R3 | Portable LTI Advantage (NRPS, AGS) | ROADMAP |

---

## Product decisions

These are settled. Changing one means updating this section first.

1. **Open source only.** No hosted SaaS. Each institution runs its own installation.
2. **One institution per installation.** No multi-tenancy. An installation may have several
   LMS registrations (for example Open edX and Moodle side by side).
3. **Audience.** Residential clubs *and* online/hybrid programs; **clubs first**, course-aware
   spaces next (R1). R1 is the differentiator and must not slip indefinitely.
4. **One product UI: React.** Django serves the API, the SPA shell and the Django admin
   (operators only). Server-rendered product pages are removed in stage 4.
5. **"Log in with your LMS."** Standalone login is OAuth2 against the LMS (Open edX first).
   Institutional SAML/OIDC is a later, optional provider type.
6. **Every LTI launch binds to the OAuth user.** The LTI identity `(registration, sub)` is
   attached to the user returned by the paired LMS login provider. No email-based linking.
7. **LTI-only fallback.** A registration with no login provider (for example Moodle until its
   companion plugin ships) creates launch-only users. When a provider is added later, those
   users are adopted, not duplicated.
8. **Launch opens a new top-level tab.** The full app is never run inside an LMS iframe. The
   LMS placement must be "new window". Session cookie is first-party, `SameSite=Lax`.
9. **Pre-1.0 installs are reset-only.** No data migrations or upgrade guarantees before v0.1.
   From v0.1, migrations must preserve data and install identifiers are frozen.
10. **Check-in.** Walk-in check-in is allowed for uncapped events (check-in auto-registers);
    capped events require an active RSVP.
11. **Staff authority is manual.** The Open edX `administrator` claim and LTI
    Instructor/Administrator roles never grant Engage staff or officer authority.
12. **Scope discipline.** Core = clubs, events, attendance, LMS-aware spaces. Out of scope:
    budgets, forms/waivers, room booking, payments, messaging.
13. **Hosting of artefacts.** Repository and images under GitHub account `Danyal-Faheem`
    (`ghcr.io/danyal-faheem/engage`), private until v0.1 is ready to share.

## Engineering rules for every stage

- Follow `AGENTS.md` (Ruff rulesets, mypy strict, Google docstrings, Biome, strict TS).
- Backend changes follow the ponytail skill (`.claude/skills/ponytail/`): smallest complete
  change, reuse existing services, a regression test for every fix, `shortcut:` comments for
  known limits. UI work follows the impeccable skill (`skills/impeccable/`) and the Apple
  Fluid Interface rules in `AGENTS.md`.
- Business rules live in `service/src/engage/*/services.py`. Views and serializers only
  translate HTTP to service calls.
- Lock order is fixed and must never be inverted: **Organization → Membership** and
  **Event → Registration → CheckInAttempt**. All row locks are taken inside
  `transaction.atomic()`.
- Every commit passes `make qa`. Anything touching locks or querysets also passes
  `DATABASE_URL=postgresql://… make test-postgres`.
- One logical change per commit, Conventional Commits without scope, no AI attribution.
- After each stage: an independent Sonnet 5.5 review of the stage diff plus test evidence.
  Findings are verified, fixed or explicitly recorded before the stage is marked DONE.

---

## Stage 0 — Repository housekeeping — DONE

| Step | Result | Commit(s) |
|---|---|---|
| 0.1 Ignore local tooling (`.DS_Store`, `graphify-out/`, `.agents/`, impeccable bin, Tutor venv/root, agent worktrees) | done | `chore: ignore local tooling output`, `chore: ignore agent worktrees` |
| 0.2 Repo-local agent skills (`.claude/skills/ponytail`, `ponytail-review`, `impeccable` symlink) and project Playwright MCP (`.mcp.json`, browsers in `frontend/node_modules`) | done | `chore: add repo-local agent skills and playwright mcp config` |
| 0.3 Secret scan of full history before first push | clean (placeholders only) | — |
| 0.4 Private repo `Danyal-Faheem/engage`, `main` pushed | done | — |
| 0.5 Remove Edly identifiers: image `ghcr.io/danyal-faheem/engage`; demo course `course-v1:Engage+ENG101+Demo` (code, README and the course tarball) | done | `chore: remove edly namespace` |
| 0.6 Per-install `ENGAGE_LTI_CLIENT_ID` (random) and `ENGAGE_LTI_PASSPORT_ID` (`{{ 4\|uuid }}`) in `CONFIG_UNIQUE` | done | `feat: generate lti client and passport ids per install` |
| 0.7 README: pre-1.0 reset-only note | done | `docs: note pre-1.0 installs are reset-only` |

**Decision recorded:** `ENGAGE_LTI_DEPLOYMENT_ID` stays `"1"`. `lti_consumer` hard-codes
deployment `"1"` for passport-based tools, and Engage requires an exact `LTIDeployment` match,
so a random value would reject every launch. Uniqueness comes from the per-install client ID.

---

## Stage 1 — Stabilise — DONE

Goal: close every critical and high finding of the 2026-10-28 review with a regression test,
and make CI trustworthy (including PostgreSQL).

### 1A Security

| # | Change | Where | Test evidence |
|---|---|---|---|
| 1 | No `DELETE` on organizations or events (`http_method_names`); `archive` action for orgs → `archive_organization`; `ProtectedError` → 409 | `api/views.py`, `api/exceptions.py` | DELETE → 405; archive staff-only |
| 2 | LTI identities never linked by email; new identity → new user; email stored only if unused; no write-back | `lti/services.py::_get_or_create_identity` | second-registration launch with a staff email creates a separate non-staff user |
| 3 | `X_FRAME_OPTIONS = "DENY"`; middleware sets `frame-ancestors 'none'` unless the view set its own; only LTI login/launch responses carry LMS origins (`LTI_FRAME_ANCESTORS` + enabled issuers); no per-response DB query | `project/middleware.py`, `lti/views.py::_lms_frame_policy`, `settings.py` | `/admin/login/`, `/`, `/api/v1/` carry `'none'`; LTI login carries issuer |
| 4 | Only campus staff appoint or demote officers | `organizations/services.py` | officer → 403 |
| 5 | Course association never widens visibility. Unlisted orgs and their events are visible only to active members and staff; association is a stored link only | `organizations/services.py::visible_organizations_for`, `events/services.py::visible_events_for` | non-member with course context cannot list/detail unlisted org or its event |
| 6 | Check-in PIN: server-generated 6 digits (`secrets`), `rotate-pin` action, not writable, shown only to managers; authorise before compare; one generic refusal; window `starts_at − 30 min … ends_at`; ASCII-digit normalisation (JSON numbers, non-ASCII, bools); walk-in only for uncapped events; `CheckInAttempt` counter: 5 failures/user/10 min and 50 failures/event/10 min, under the event lock | `events/models.py`, `events/services.py::self_check_in`, migrations `0003`, `api/serializers.py` | one test per rule, incl. JSON numeric and non-ASCII PIN |
| 7 | `LaunchGrant.session_key` stored as SHA-256 digest, hidden in admin; migration `lti/0002` purges plaintext rows | `lti/services.py`, `lti/admin.py` | stored value ≠ raw key; lookup still works |
| 8 | `SECRET_KEY` literal fallback only with `DJANGO_DEBUG=1` **and** `ENGAGE_ALLOW_INSECURE_DEV=1`; `SECURE_PROXY_SSL_HEADER` only with `ENGAGE_TRUST_PROXY=1`; generated CSRF origins https-only unless debug | `settings.py`, `compose*.yml`, Tutor patches | `test_deployment.py` parametrised cases |

### 1B Correctness

| # | Change | Where |
|---|---|---|
| 9 | Member and registration counts via subqueries (no join fan-out); no per-row `count()` fallback; `select_related` on nested lists; constant query counts | `api/views.py`, `api/serializers.py`, services |
| 10 | Managers see their orgs' draft and cancelled events; `publish`/`cancel` actions; cancelling releases registrations and queues emails; registrants keep access to cancelled events; `status` read-only on writes | `events/services.py`, `api/views.py` |
| 11 | API parity: approve/decline/remove/restore membership; `members?status=` for managers only (public active roster otherwise); void/restore attendance | `api/views.py`, existing services |
| 12 | `ZoneInfo` errors → `ValidationError`; DB `CheckConstraint(ends_at > starts_at)` (`events/0004`); lock order Event → Registration and Organization → Membership everywhere (`_lock_membership`) | `events/models.py`, services |
| 13 | Admin edits routed through services; service refusals shown as form errors (`ServiceErrorAdminMixin`) | `admin_errors.py`, `*/admin.py`, `tests/test_admin.py` |
| 14 | Email test runs on-commit callbacks and asserts `mail.outbox`; JSON API tests use `APIClient` | tests |
| — | Per-viewer flags: orgs `is_member`, `is_officer`, `can_manage`, `membership_status`, `member_count`; events `is_registered`, `registration_status`, `can_manage`, `spots_left` (no N+1) | serializers |
| — | Manager check-in override not throttled; `CheckInAttempt` FKs cascade | `api/views.py`, `events/models.py` |

### 1C CI

- Every job: `uv sync --locked --all-packages --group dev`.
- Test job: `migrate`, `migrate --check`, `makemigrations --check --dry-run`, `collectstatic`, pytest.
- Jobs: test (SQLite), **postgres** (PostgreSQL 16 service, `make test-postgres`), mypy,
  frontend (`make frontend-qa`, Node 22), packages + all Tutor tests, pip-compatibility,
  docker (checks `staticfiles/staticfiles.json`), compose.

### Stage 1 verification (recorded)

- `make lint`, `make typecheck` (55 files) pass. SQLite: 118 passed, 3 skipped (Postgres-only).
  PostgreSQL: 121 passed. Concurrency tests 10/10 each: last-seat registration,
  self-check-in vs cancellation, join vs officer leave.
- First GitHub CI run: all 8 jobs green.
- Sonnet 5.5 review: no critical findings; dispositions below.

### Known gaps carried forward from stage 1

| Item | Disposition |
|---|---|
| Server-rendered org/event pages and `/` no longer render inside an LMS iframe (CSP `'none'`) | Intended. Stage 2 moves launches to a top-level tab; stage 4 deletes those pages. |
| Event-wide PIN cap can be used to lock out honest attendees for 10 minutes | Accepted. Mitigation: officers use the unthrottled manager check-in override, which the cap does not affect. Revisit with per-IP limits if abused. |
| `frame-ancestors` derived from `LTIRegistration.issuer` is wrong for platforms whose issuer ≠ frame origin (Canvas) | Moot after stage 2 (no app framing). If framing is ever reintroduced, add a per-registration frame-origin field. |
| First-launch email check-then-insert race can raise `IntegrityError` | Accepted (shortcut comment in code). Stage 2 replaces identity creation entirely. |
| `ENGAGE_TRUST_PROXY` defaults off; non-Compose/Tutor deployments behind TLS proxies must set it | Stage 5 `engage_doctor` warns when `X-Forwarded-Proto` is present but untrusted. |
| `ScopedRateThrottle` uses per-process LocMem cache | Acceptable: the DB attempt counters are the real control. |
| drf-spectacular schema/docs endpoints are `AllowAny`; API mounted at both `/api/` and `/api/v1/` | Stage 3: schema/docs require staff (or `DEBUG`); drop the `/api/` alias. |

---

## Stage 2 — Identity, login and launch (backend) — PARTIAL

**Goal:** a user can (a) log in directly with their Open edX account, and (b) launch from an
Open edX course into a new tab, ending up as the *same* Engage user, with the course context
in the URL — without bearer tokens, without iframes, without email linking.

| Step | Result | Commit(s) |
|---|---|---|
| 2.1 | Data models, migrations, and admin for `engage.identity` and `lti.PendingLaunch` | `5c1a1db` |
| 2.2 | Authlib Open edX OAuth2 client adapter & account resolution services | `e1ab772` |
| 2.3 | Authentication endpoints (`/auth/`), cookie hardening, error template | `a517c14` |
| 2.4 | Multi-tab session cycling & grant coexistence remediation | `24bb188` |
| 2.5 | Launch flow rewrite (stateless POST -> continue token -> grant), bearer retirement | `24bb188` |
| 2.6 | Multi-course context session grants (`grant_for_context`) | `24bb188` |
| 2.7 | Tutor plugin integration (DOT OAuth app, Engage init, compose patches, render tests) | `2358e1b` |
| 2.8 | PostgreSQL outer join locking fix & Stage 2 adversarial review remediation | `c089e41`, `383f91d` |

**Out of scope:** frontend changes beyond what is needed to keep the build green (stage 3),
deleting server-rendered pages (stage 4), Moodle/Canvas providers (R2).

### 2.1 Data model — new `engage.identity` app

Create `service/src/engage/identity/` (apps.py, models.py, services.py, adapters/, admin.py,
urls.py, views.py, migrations). Pre-1.0 reset-only applies: plain new migrations.

```
LoginProvider
  id                UUID pk
  kind              CharField(choices=["openedx"])           # adapter selector
  name              CharField(120)                           # shown on login page
  base_url          URLField                                  # e.g. https://lms.example.edu
  client_id         CharField(255)
  client_secret_env CharField(120)                           # name of env var holding the secret
  enabled           BooleanField(default=True)
  created_at / updated_at
  unique: (kind, base_url, client_id)

ProviderAccount
  id                UUID pk
  provider          FK LoginProvider (PROTECT)
  external_user_id  CharField(255)                           # Open edX numeric user_id as str
  user              FK accounts.User (PROTECT)
  username          CharField(255, blank)                    # display only, never for linking
  last_login_at     DateTimeField
  unique: (provider, external_user_id); unique: (provider, user)

OAuthAttempt                                                 # one per authorize redirect
  id                UUID pk
  provider          FK LoginProvider (CASCADE)
  state_hash        CharField(64, unique)                    # sha256(state)
  code_verifier     CharField(128)                           # PKCE verifier (server-side only)
  session_binding   CharField(64)                            # sha256(session key at start)
  pending_launch    FK lti.PendingLaunch (null, CASCADE)
  next_path         CharField(512)                           # same-origin path only
  expires_at        DateTimeField                            # now + 5 min
  consumed_at       DateTimeField(null)
```

LTI app additions (`service/src/engage/lti/models.py`):

```
LTIRegistration.login_provider  FK identity.LoginProvider (null, PROTECT)   # null = LTI-only fallback

PendingLaunch
  id                UUID pk
  token_hash        CharField(64, unique)                    # sha256 of 256-bit token
  correlation_hash  CharField(64)                            # binds to the existing correlation cookie
  registration      FK LTIRegistration (CASCADE)
  deployment        FK LTIDeployment (CASCADE)
  subject           CharField(512)
  context           FK LTIContext (null, CASCADE)
  resource_link_id  CharField(255)
  recognized_roles  JSONField
  name / email      CharField (claims needed for profile only; email never used for linking)
  expires_at        DateTimeField                            # now + 5 min
  consumed_at       DateTimeField(null)
```

Rules: no raw JWT, no full claim set, no access tokens are ever stored. `client_secret` is read
from `os.environ[client_secret_env]` at use time; a missing variable disables the provider and
is reported by `engage_doctor` (stage 5).

Tests: model constraints; secret never appears in admin or `repr`.

### 2.2 OAuth2 client (Authlib)

- Add `authlib` to `service/pyproject.toml`; `uv lock`.
- `identity/adapters/base.py`: a `Protocol` with `authorize_url(state, code_challenge,
  redirect_uri) -> str`, `exchange(code, code_verifier, redirect_uri) -> Profile` and a frozen
  `Profile(external_user_id, username, email, name)` dataclass. Keep it this small.
- `identity/adapters/openedx.py` using `authlib.integrations.requests_client.OAuth2Session`
  directly (providers come from the DB, so the Django registry is not used):
  - authorize: `{base_url}/oauth2/authorize` with `response_type=code`,
    `scope="user_id profile email"`, `code_challenge_method=S256`.
  - token: `POST {base_url}/oauth2/access_token` with `grant_type=authorization_code`,
    `code_verifier`, `token_type=jwt`.
  - profile: decode the JWT access token, verifying the signature against
    `{base_url}/oauth2/jwks.json` (cache JWKS 10 min), `iss` = `{base_url}/oauth2`, `aud` per
    Open edX config, `exp`. Read `user_id`, `preferred_username`, `email`, `name`. **Ignore
    `administrator`.** If JWT verification is unavailable on the target release, fall back to
    `GET {base_url}/api/user/v1/me` + `/api/user/v1/accounts/{username}` with the bearer token
    (record which path is used in the adapter docstring).
  - The access token is discarded after `exchange` returns.
- **Verify against the Tutor 22 (Verawood) Open edX release before coding the parser:** JWT
  claim names, issuer string, JWKS URL. Record findings in the adapter docstring.

Tests: adapter against a stub HTTP server (`responses` or `requests-mock`, whichever is
already installed; otherwise a tiny fixture using `unittest.mock`): happy path, bad signature,
wrong issuer, expired token, missing `user_id`.

### 2.3 Login endpoints

`identity/urls.py` mounted at `/auth/`:

| Method | Path | Behaviour |
|---|---|---|
| GET | `/auth/providers/` | JSON list of enabled providers `{id, name, kind}` (public, for the SPA login page) |
| GET | `/auth/login/<provider_id>/?next=/path` | Create `OAuthAttempt` (state 256-bit, PKCE verifier, `next` validated same-origin path), redirect to provider |
| GET | `/auth/callback/<provider_id>/` | Validate `state` (hash lookup, unconsumed, unexpired, `session_binding` matches), consume atomically, `exchange`, resolve user (2.4), `login()`, `cycle_key()`, redirect to `next` or the pending launch target |
| POST | `/auth/logout/` | CSRF-protected; `logout()`; revoke this session's `LaunchGrant`s; 204. Optional `?lms=1` returns the provider's logout URL for the SPA to visit |

Errors render a minimal JSON or template page with a stable error code
(`state_invalid`, `provider_error`, `identity_conflict`, `provider_disabled`), never a stack
trace. All callback paths are `X-Frame-Options: DENY`.

Session settings change in `settings.py`: `SESSION_COOKIE_SAMESITE = "Lax"`,
`CSRF_COOKIE_SAMESITE = "Lax"`, `SESSION_COOKIE_SECURE`/`CSRF_COOKIE_SECURE = not DEBUG`,
`LOGIN_URL = "/login"` (SPA route). The LTI correlation cookie keeps `SameSite=None; Secure`
because the OIDC `form_post` is cross-site.

Tests: state replay rejected; state from another session rejected; `next=https://evil`
rejected; provider disabled; logout revokes grants; cookies have the expected attributes.

### 2.4 Account resolution rules (`identity/services.py`)

`resolve_provider_user(provider, profile) -> User`:

1. `ProviderAccount(provider, external_user_id)` exists → that user (update `username`,
   `last_login_at`; never change linkage). Inactive user → refuse.
2. Otherwise create `User(display_name=profile.name, email=profile.email if unused else None)`
   and a `ProviderAccount`. **Never** match an existing user by email.

`attach_lti_identity(pending, oauth_user) -> User` (called from the launch flow):

1. `LTIIdentity(registration, subject)` exists and `identity.user == oauth_user` → ok.
2. Exists and `identity.user` has **no** `ProviderAccount` on this provider (an LTI-only user
   from before the provider was configured) → **adopt**: merge into `oauth_user`. Pre-1.0 the
   merge is "repoint the identity and move memberships/registrations/attendance if the target
   has none for the same object; otherwise refuse with `identity_conflict`". Write the merge in
   one transaction and test it.
3. Exists and points at a *different* user who has a `ProviderAccount` → refuse
   (`identity_conflict`), log at WARNING with registration id and hashed subject. No rebinding.
4. Does not exist → create `LTIIdentity(registration, subject, user=oauth_user)`.

`resolve_lti_only_user(pending) -> User` (registration has no provider): existing identity's
user, or a new user per identity (no email linking).

Tests: one per branch, including adoption with and without overlapping memberships.

### 2.5 Launch flow rewrite

Current: `lti/views.py::launch_view` → `lti/services.py::complete_launch` logs the user in on
the cross-site POST, mints a bearer JWT, renders the SPA with bootstrap JSON.

New flow:

1. **`POST /lti/launch/`** (cross-site `form_post`, CSRF-exempt, frameable only by LMS
   origins as today): keep `validate_signed_launch` and `validate_launch_claims` unchanged.
   Then, **without reading or writing the Django session**: consume the OIDC attempt, upsert
   `LTIContext`, create `PendingLaunch` (random 32-byte token, store hash), respond with a tiny
   page that navigates the **top-level** window:
   - not framed → `303 See Other` to `/lti/continue/<token>`;
   - framed (placement misconfigured) → a page with an "Open Engage in a new tab" link to
     `/lti/continue/<token>` (`target=_blank`, `rel=noopener`). A pending launch is not bound
     to the iframe's cookies, so the new tab can complete it.
2. **`GET /lti/continue/<token>`** (top-level, receives `Lax` cookies):
   - look up by hash; must be unconsumed and unexpired; verify `correlation_hash` against the
     correlation cookie when the cookie is present (it is absent when the user opens the new
     tab from a framed launch in Safari — then rely on the single-use 5-minute token);
   - consume atomically (`select_for_update`);
   - if the registration has a `login_provider`:
     - existing identity bound to the current session user → step 3;
     - otherwise → create an `OAuthAttempt` linked to the pending launch and redirect to the
       provider (silent when the LMS session is live). The callback (2.3) calls
       `attach_lti_identity` and then continues with step 3;
   - if no provider → `resolve_lti_only_user` → step 3.
3. **Finish:** if the session user differs from the resolved user, `logout()` first;
   `login()`; `cycle_key()`; create `LaunchGrant` (context, roles, 8 h, elevated 30 min) keyed
   by the session digest; redirect to `/c/<context-uuid>/` (or `/` without context).

Bearer removal (same stage, separate commits):
- Delete `lti/auth.py` (`LTIBearerAuthentication`, `generate_lti_jwt`, `decode_lti_jwt`) and
  remove it from `REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"]`; API = `SessionAuthentication`.
- Delete `templates/lti/launch_bootstrap.html` and the `bootstrap_json` placeholder in
  `frontend/index.html`; delete `PyJWT` dependency if nothing else imports it.
- Update `api/views.py` helpers that read `request.launch_grant`/`lti_context` to load grants
  from the session (2.6).
- Rewrite bearer-based tests (`test_api.py::auth_header_for_user` and callers,
  `test_lti_security.py`, `test_launch_context.py`) to use `client.force_login` plus a
  session-bound `LaunchGrant` fixture.

Tests (all through the real views, with `validate_signed_launch` stubbed as today, plus one
test that runs the real PyLTI signature path with a locally generated key pair and JWKS):
first bind via OAuth; matching session skips OAuth; mismatched session user → OAuth → session
replaced; rebinding refused; adoption; LTI-only fallback; replayed token; expired token;
missing/mismatched correlation cookie; framed response contains the new-tab link and no
redirect; `/lti/continue` response sets `SameSite=Lax` session cookie.

### 2.6 Multiple course contexts per session

- Stop revoking the session's other grants on each launch (current revocation in
  `complete_launch`); revoke only when the session user changes and on logout.
- Context travels in the URL: SPA routes `/c/<context-uuid>/…`; API takes `?context=<uuid>`
  (list endpoints) and the association actions take `context` in the body.
- `lti/services.py`: `grant_for_context(request, context_id) -> LaunchGrant | None` returns
  the live (unrevoked, unexpired) grant for this session digest and context; replaces
  `_optional_launch_grant` in views and the `getattr(request, "launch_grant")` reads in
  `api/views.py` (`AuthMeView`, `associate_context` on both viewsets).
- `launch_grant_is_valid_for_context` is kept; its `current_session_key` argument is the
  session digest. Remove the bearer-era `or grant.session_key` fallback in `api/views.py`
  (the reviewed self-comparison bug).
- `/auth/me` returns `contexts: [{id, title, label, elevated_until}]` for the session.

Tests: two launches from different courses in one session → both contexts usable; association
with a non-elevated or expired grant → 403; context id of another user's grant → 403.

### 2.7 Tutor integration for login

LMS init (`tutor-plugin/tutorengage/templates/engage/tasks/lms/init`):
1. Ensure a service user exists: `./manage.py lms manage_user engage_service engage-service@<LMS_HOST> --unusable-password`
   (verify command and flags on Verawood; idempotent).
2. `./manage.py lms create_dot_application "Engage" engage_service --grant-type authorization-code --redirect-uris "<scheme>://{{ ENGAGE_HOST }}/auth/callback/<provider-id>/" --scopes user_id,profile,email --skip-authorization --client-id {{ ENGAGE_OAUTH_CLIENT_ID }} --client-secret {{ ENGAGE_OAUTH_CLIENT_SECRET }} --update`
   (`<scheme>` = `https` if `ENABLE_HTTPS` else `http`).

Plugin config (`plugin.py`): `ENGAGE_OAUTH_CLIENT_ID`, `ENGAGE_OAUTH_CLIENT_SECRET` in
`CONFIG_UNIQUE`; `ENGAGE_OAUTH_PROVIDER_ID` (`{{ 4|uuid }}`) so the redirect URI is known
before Engage init runs. Pass the secret to the Engage container as `ENGAGE_OAUTH_OPENEDX_SECRET`.

Engage init (`templates/engage/tasks/engage/init`): `update_or_create` the `LoginProvider`
with that id, `client_secret_env="ENGAGE_OAUTH_OPENEDX_SECRET"`, and set
`LTIRegistration.login_provider`.

Demo course: set the LTI block `launch_target` to `new_window` in the course tarball.

Tests: rendering tests assert the new config keys, the init commands and the redirect URI
scheme for both `ENABLE_HTTPS` values.

### 2.8 Stage 2 acceptance

- All 2.x tests pass on SQLite and PostgreSQL; `make qa` green; CI green.
- Manual, on `tutor dev` with `ENABLE_HTTPS` off and the insecure-dev opt-in:
  1. Direct visit → "Log in with Open edX" → silent consent → Engage session as the LMS user.
  2. From the demo course (new-window placement) → new tab → `/c/<ctx>/` as the same user.
  3. Second course launch in the same browser → both contexts listed in `/auth/me`.
  4. Log in to the LMS as a different user, launch again → Engage session switches users.
  5. DB contains no access tokens, raw JWTs or raw session keys (`psql` grep).
- Playwright (WebKit + Chromium) script for steps 1–2 against `tutor dev`, kept as a
  manual/nightly job, not in default CI.
- Sonnet 5.5 review of the stage diff; findings dispositioned.

**Status (audit 2026-11-02):** automated tests pass on SQLite and PostgreSQL. The manual
`tutor dev` checks 1–5 and the Playwright `tutor dev` script have **not** been run. Open
issues found by the audit:
- Account takeover via username/email fallback in `resolve_provider_user` — **fixed**
  (`fix: resolve oauth accounts only by provider user id`).
- The Open edX adapter never sends `token_type=jwt`, so the JWT profile path is likely unused;
  the `/api/user/v1/me` fallback shape is unverified on Verawood. Verify during the manual run.
- The LTI correlation cookie is always `Secure`, so a plain-http `tutor dev` launch likely loses
  it (browser-unverified).

---

## Stage 3 — Frontend rebuild — PARTIAL

**Goal:** the React app works against the real API with real identities, has routes, has the
officer screens needed to retire the server pages, and meets the impeccable and Apple Fluid
Interface bars. Components are kept and refactored; the data layer is replaced.

### 3.1 Remove fakes
- Delete `frontend/src/lib/mockData.ts`, `DEV_PERSONAS`, `generateMockDevJwt`,
  `getSavedPersonaId`, the persona switcher in `components/shell/UserMenu.tsx`,
  `fetchWithFallback` and the mutable mock arrays in `lib/api.ts`.
- Build check: `grep -rE "4829|persona|mock" frontend/dist` returns nothing.

### 3.2 Typed API client
- `npm i -D openapi-typescript`; script `npm run api:types` generates
  `src/types/api.gen.ts` from `/api/v1/schema/` (committed; CI regenerates and diffs).
- Backend: schema/docs views require staff unless `DEBUG`; drop the duplicate `/api/` mount.
- `lib/api.ts`: `request<T>(path, init)` with `credentials: "same-origin"`, `X-CSRFToken`
  from the `csrftoken` cookie on unsafe methods, JSON errors parsed into
  `ApiError {status, code, message, fields}`; 401 → `window.location = "/login?next=…"`.
  No fallbacks.
- Pagination: list hooks use `useInfiniteQuery` over `{count, next, results}`.

### 3.3 Hooks and state
- `useAuth` → `/auth/me` (user, `is_staff`, officer orgs, contexts). No persona.
- Organizations: list (search debounced 250 ms, `placeholderData: keepPreviousData`), detail
  by slug (add a slug lookup to the API if needed), members (public vs manager), join, leave,
  update, archive, approve/decline/remove/restore.
- Events: list with server-side tabs (`upcoming`, `mine`, `past` — add a `tab` filter to
  `EventViewSet`), detail, RSVP, cancel RSVP, self check-in, publish, cancel, rotate PIN,
  registrations, manager check-in, void/restore attendance.
- Every mutation invalidates the affected list and detail keys.

### 3.4 Routing and shell
- Add `react-router` (data router). Routes: `/` (clubs), `/clubs/:slug`, `/events`,
  `/events/:id`, `/me`, `/c/:contextId/*` (same screens filtered by `?context=`), `/login`,
  `*` (not found). Django SPA catch-all serves `index.html` for these paths (exclude `/api`,
  `/admin`, `/lti`, `/auth`, `/static`, `/healthz`).
- Root error boundary with a recoverable error screen.
- `/login`: list providers from `/auth/providers/`; one button per provider.

### 3.5 Officer screens (required before stage 4)
- Club manage view: pending queue (approve/decline), roster with remove/restore, edit details,
  archive (staff only).
- Event manage view: publish/cancel, capacity, PIN display + rotate, registrations, manual
  check-in, attendance with void/restore.
- Permission flags come from serializers (`can_manage`, `is_officer`, `is_member`, …);
  `is_officer` no longer means "can manage".

### 3.6 Calendar feed
- Backend: `CalendarFeedToken(user, token_hash, created_at, revoked_at)`; `GET
  /api/v1/me/calendar.ics?token=…` (no session needed, token hashed, constant-time compare);
  `POST /api/v1/me/calendar-token/` rotates. Reuse `events/calendar.py` and its
  cancelled-event rules from `events/views.py`.
- UI: "Subscribe to calendar" with copy (awaited, with failure state) and reset.

### 3.7 Accessibility and craft (impeccable + Apple rules)
- `components/common/Modal.tsx`: focus trap, initial focus, focus restore,
  `aria-labelledby`, Esc to close; keep `<Modal>` mounted so exit animations run.
- `ClubCard`: real `<a>`/`<button>`. Nav buttons keep accessible names at all widths.
- Remove `maximum-scale=1.0, user-scalable=no` from `index.html`.
- Contrast ≥ 4.5:1 for text (replace `text-stone-400` on white, `dark:text-stone-500`).
- `MotionConfig reducedMotion="user"`; springs per `AGENTS.md`; `whileTap` scale 0.97.
- Event times shown in the event's timezone with the zone abbreviation.
- Self-host fonts (no Google Fonts).
- Run the impeccable `audit` and `critique` passes and fix findings; Playwright MCP
  screenshots at 375 px and 1280 px, light and dark.

### 3.8 Tests
- Playwright suite against the real Django test server: seed command
  (`manage.py engage_seed_demo`), a fake OAuth provider (test-only Django app enabled by
  `ENGAGE_TEST_FAKE_OAUTH=1`, refused unless `DEBUG`), flows: login, join (open/approval),
  officer approve, RSVP, self check-in, manager check-in, calendar subscribe, 401 redirect,
  403 and 500 error screens.
- Biome and `tsc` include `e2e/`.

### 3.9 Stage 3 acceptance
- No mock/persona code in the bundle; Playwright green in Chromium, Firefox, WebKit;
  `make qa` and CI green; axe (via Playwright) reports no serious violations on main screens;
  every server-rendered capability has a React equivalent (checklist in the PR).
- Sonnet 5.5 review.

**Status (audit 2026-11-02):** `make qa` and the Chromium Playwright suite (13 tests, real
Django backend, no network mocks) pass. Open:
- Playwright runs in Chromium only; no e2e job in CI; several flows are wrapped in
  `if (await …isVisible())` and can pass without acting; axe never scans logged-in or officer
  screens.
- Category / membership-policy / audience values in `frontend/src` drifted from the backend
  choices (3 of 4 directory filters return 400). Generated `api.gen.ts` is not imported and
  has no CI drift check.
- Parity gaps: no course-association UI, no per-event `.ics` download, no capacity control.
- Event times not shown in the event timezone; fonts not self-hosted; calendar subscribe
  rotates (and breaks) existing feeds; silent clipboard failures.

---

## Stage 4 — Remove server-rendered product UI — DONE (code)

Gate: stage 3 parity checklist complete.

- Delete `organizations/views.py`, `organizations/urls.py`, `organizations/templates/`,
  `events/views.py`, `events/urls.py`, `events/templates/`, `templates/home.html`,
  `static/css/app.css`; remove their routes from `project/urls.py`.
- Port the three `test_launch_context.py` tests that use those URLs to API equivalents.
- Remove `xframe_options_exempt` imports left unused; confirm only LTI views set LMS
  `frame-ancestors`.
- Remove the `collectstatic`-before-tests requirement if nothing references the manifest in
  tests any more (keep it in the Docker build).
- Acceptance: `make qa`, CI, Playwright green; `git grep -n "templates/organizations\|events/list.html"` empty.

---

## Stage 5 — Installable v0.1 — PARTIAL

### 5.1 Release pipeline — PARTIAL (never run)
- Workflow on tag `v*` (`.github/workflows/release.yml`): builds multi-arch (`linux/amd64`, `linux/arm64`) Docker images pushed to `ghcr.io/danyal-faheem/engage:<version>` and `:latest` for production releases via QEMU and buildx; builds packages (`make build`) and attaches Python wheels/sdists to GitHub Releases with auto-generated release notes.
- Tag SemVer validation script `service/scripts/verify_version_sync.py`: verifies that `pyproject.toml`, `service/pyproject.toml`, `tutor-plugin/pyproject.toml`, `frontend/package.json`, and `tutor-plugin/tutorengage/__init__.py` declare synchronized SemVer versions matching `--tag`. Full unit test coverage in `service/tests/test_deployment.py`.
- `ENGAGE_BASE_IMAGE` in Tutor plugin defaults to versioned tag `ghcr.io/danyal-faheem/engage:{{ ENGAGE_VERSION }}` rather than mutable `latest`.
- Open: only `setup-uv@v7` is Node 24-native; the rest still target Node 20. The release
  jobs do not depend on tests passing, and every job gets `contents: write` and
  `packages: write`. Release notes are GitHub-generated, not from Conventional Commits.
  `verify_version_sync.py --tag` compares strings only (never reads git).

### 5.2 Tutor plugin — PARTIAL
- Pull/push hooks registered in `tutor-plugin/tutorengage/plugin.py`. **Open:** `tutor images
  build engage` does not build from source — the template is `FROM ${ENGAGE_BASE_IMAGE}`, a
  re-tag of an image that has never been published.
- Open: `import-demo-course` only supports Docker Compose contexts (no k8s); the
  `ENABLE_HTTPS` requirement is a warning, not enforced; `ENGAGE_INSECURE_LOCAL` undocumented;
  Tutor local over plain http sets `Secure` session/CSRF cookies (`DJANGO_DEBUG=0`), so login
  likely cannot stick (browser-unverified).
- Dynamic demo course templating: `tutor engage import-demo-course [--env dev|local]` in `commands.py` dynamically unpacks the course archive in memory, replaces hardcoded LTI URLs with the active scheme and `ENGAGE_HOST`, sanitizes PAX headers, and streams the tar archive via standard input pipe (`_stream_tar_to_docker_compose`) directly to CMS modulestore without base64 shell argument overflow. Modulestore blocks are updated and published; default `admin` and `student` users are enrolled.
- Idempotent platform init tasks (`tasks/engage/init` and `tasks/lms/init`): queries existing OAuth2 applications and LTI 1.3 registrations, preserving operator-disabled states (`enabled=False`) while configuring required credentials and internal/external endpoints.
- Removed dead `engage/apps` template target.
- Dev source mounting supported via `ENGAGE_SOURCE_DIR`.

### 5.3 Operations — DONE (minor gaps)
- Dockerfile production runtime: unprivileged `engage` system user (UID 999, assigned by `useradd --system`), Gunicorn concurrency configuration (`GUNICORN_WORKERS:-3`, `GUNICORN_TIMEOUT:-30`, `--graceful-timeout 30`, `STOPSIGNAL SIGQUIT`, `--worker-tmp-dir /dev/shm`), and container `HEALTHCHECK` continually verifying `/healthz` via `urllib.request`.
- `manage.py engage_doctor`: operational diagnostics command verifying secret key entropy, database connectivity and least-privilege role (`rolsuper = False`), applied migrations, production staticfiles directory and `staticfiles.json` manifest, enabled `LoginProvider` secret env vars, LMS JWKS and OAuth reachability probes, and proxy SSL header configuration. Supports `--strict` and `--skip-network`.
- `manage.py engage_purge_expired`: chunked (batch size 500) atomic purge command for expired transient database rows across `PendingLaunch`, `OIDCLoginAttempt`, `OAuthAttempt`, `CheckInAttempt` and expired `LaunchGrant`s. Supports `--dry-run`.
- Least-privilege DB role provisioning via `service/scripts/ensure_db_role.py`, separating bootstrap admin credentials from runtime application credentials.

### 5.4 Docs — PARTIAL
- Completely rewritten `README.md` as an authoritative, publication-grade production guide:
  - System architecture and scope overview (AGPL-3.0, clubs first, single-institution, React SPA + Django REST API).
  - 3 installation paths: Tutor plugin (`tutor-contrib-engage`), Docker Compose (`compose.yml`), and standalone pip/virtualenv.
  - Complete configuration reference covering core security, web server concurrency, email/SMTP, login providers/OAuth, and static asset/S3 storage.
  - LMS placement & security architecture explaining why LTI components must be configured to open in a new window/tab (cross-site cookie partitioning, IdP frame-busting, first-party session isolation) and how framing detection safely degrades to a correlation-protected landing card.
  - Comprehensive operations runbook (`engage_doctor`, `engage_purge_expired`, SemVer upgrade policy, backup & disaster recovery drills).
- Open: `pip install tutor-contrib-engage` and `pip install engage-service` are documented
  but neither package is on PyPI; README promises automatic restart on unhealthy (Compose
  `restart: unless-stopped` does not do that) and `docker compose pull` (the default compose
  file builds locally); the doctor's proxy check is described differently from its code.

### 5.5 Acceptance and release — OPEN

Original gates (restored; these must pass before tagging):
- Clean VM: `pip install tutor-contrib-engage && tutor plugins enable engage && tutor local launch && tutor engage import-demo-course --env local`
  → new-tab launch and silent LMS login work, no manual steps. **Not met** (no published
  image or package; never run).
- Clean VM: `docker compose` from `.env.example` → `engage_doctor` clean. **Unverified.**
- Backup/restore drill per README on the Compose install. **Unverified.**
- Freeze identifiers and schema; tag `v0.1.0`; decide on making the repo and package public.
  **Not met.**

Evidence so far (2026-11-02 audit): SQLite 261 passed / 3 skipped, PostgreSQL 255 passed,
concurrency tests 30/30, Chromium e2e 13 passed, Docker image builds and reports healthy,
`engage_doctor --skip-network` clean apart from "no providers configured", wheels contain the
SPA, version sync at `0.1.0`.

---

## Roadmap (re-plan in detail before starting)

**R1 — Course-aware layer.** Connector interface in `engage.connectors`:
`capabilities()`, `sync_courses()`, `sync_enrollments(course)`, `sync_groups(course)`.
LMS-neutral mirror models `Course`, `Section`, `CourseGroup`, `Enrollment` keyed by
`(provider, external_id)`; no Open edX vocabulary in core models. Open edX adapter:
enrollments, cohorts, teams over REST; event bus where available. Features: automatic
cohort/program spaces, "people in your program joined…", instructor events with attendance,
Deep Linking to place clubs/events in course content. Data minimisation and deletion on
unenrolment are part of the design.

**R2 — Moodle.** LTI Dynamic Registration (also used by Canvas); GPL-3.0 companion plugin:
dynamic registration, navigation link, and an OAuth2 provider endpoint so Moodle users leave
the LTI-only fallback; groups/cohorts connector.

**R3 — Portable LTI Advantage.** NRPS rosters for platforms without a connector; AGS for
attendance or co-curricular credit.

**Later.** Canvas connector; institutional SAML/OIDC login providers.

## Risks

- No demand validation yet; clubs-first competes with incumbents on their strongest features.
- First binding costs one OAuth redirect; it is silent only while the LMS session is live.
- Open edX JWT claim names and management-command flags must be confirmed on Verawood (2.2, 2.7).
- Moodle has no built-in OAuth2 provider; R2 must ship one in the companion plugin.
- LTI-only fallback users have no standalone login until their platform gets a provider.
- Single maintainer: hold the scope line in the product decisions.
