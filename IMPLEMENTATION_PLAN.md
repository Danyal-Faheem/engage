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
| 2 | Identity, login and launch (backend) | DONE (2026-11-24) — 2.8 live `tutor dev` + `tutor local` Open edX drill & Stage 2.8 multi-context E2E verified; cookie isolation fix `a667641` |
| 3 | Frontend rebuild | PARTIAL — 3.9 Chromium & WebKit Playwright suites pass locally (Firefox sandbox-blocked locally; runs in CI) |
| 4 | Remove server-rendered product UI | DONE (code); Playwright/CI evidence below |
| 5 | Installable v0.1 | PARTIAL — `tutor local` Open edX drill passed (`a667641`); `0.1.0-rc.2` pre-release & clean remote VM gate next |
| 6 | Course-aware layer (Open edX connector) | DONE (2026-11-03) — exceptions in the stage status; LTI `"Back to course"` added 2026-11-22 |
| 7 | Moodle (Dynamic Registration, companion plugin, connector) | PARTIAL (updated 2026-11-22) |
| 8 | Portable LTI Advantage (NRPS 2.0, AGS 2.0) | DONE (2026-11-22) |
| 9 | Canvas integration (connector, OAuth2, framing, E2E) | DONE (2026-11-23) — Canvas REST/OAuth2, split-issuer isolation, `fake_canvas`, Chromium E2E & PostgreSQL 16 verified |
| 10 | Institutional SAML 2.0 & generic OIDC login providers | DONE (2026-11-24) — OIDC/PyJWT, 2-hop SignXML SAML 2.0, `fake_sso`, Chromium E2E & PostgreSQL 16 verified |

---

## Product decisions

These are settled. Changing one means updating this section first.

1. **Open source only.** No hosted SaaS. Each institution runs its own installation.
2. **One institution per installation.** No multi-tenancy. An installation may have several
   LMS registrations (for example Open edX and Moodle side by side).
3. **Audience.** Residential clubs *and* online/hybrid programs; **clubs first**, course-aware
   spaces next (Stage 6). Stage 6 is the differentiator and must not slip indefinitely.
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
    **Exception (owner-approved 2026-11-02):** from Stage 6, a course's teaching team, as
    synced by the connector roster (never from LTI claims), is made officer of that course's
    own course space. On by default; `Connector.course_staff_manage_spaces` turns it off.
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
  **Event → Registration → CheckInAttempt** (extended in Stage 8 to
  **Event → Registration → Attendance → EventLineItem → AgsScoreJob**). All row locks are
  taken inside `transaction.atomic()`.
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

**Out of scope (at Stage 2):** frontend changes beyond what is needed to keep the build green (stage 3),
deleting server-rendered pages (stage 4), Moodle/Canvas providers *(subsequently implemented in Stages 7 and 9)*.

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

**Status (audit 2026-11-02, historical):** automated tests pass on SQLite and PostgreSQL. The manual
`tutor dev` checks 1–5 and the Playwright `tutor dev` script had **not** been run at audit time. Open
issues found by the audit:
- Account takeover via username/email fallback in `resolve_provider_user` — **fixed**
  (`fix: resolve oauth accounts only by provider user id`).
- The Open edX adapter never sends `token_type=jwt`, so the JWT profile path is likely unused;
  the `/api/user/v1/me` fallback shape is unverified on Verawood. Verify during the manual run.
- The LTI correlation cookie is always `Secure`, so a plain-http `tutor dev` launch likely loses
  it (browser-unverified).

**Verification (2026-11-21 live `tutor dev` run):** Playwright against `tutor dev` (Open edX Verawood)
passed in Chromium (Flows 1–4) and WebKit (Flows 1–2): direct `"Sign in with Open edX"` OAuth
login, new-tab LTI 1.3 launch (`launch_landing.html`) with plain-HTTP correlation cookie (`DEBUG=1`),
LMS user switch revoking the prior user's `LaunchGrant`, live worker syncing `"Engage Demo Course"`
with course-space membership, `engage_doctor` (`15 passed, 0 warnings, 0 failures`), and DB hygiene
(single `User`/`ProviderAccount` per learner, SHA-256 digests on grants/attempts/pending launches,
no env secrets stored in DB). Still open: launching a second distinct Open edX course in the same
browser for multi-context `/api/v1/auth/me/`, adding the live `tutor dev` script to CI/nightly, and
the stage 2 review.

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

**Status (audit 2026-11-02, historical):** `make qa` and the Chromium Playwright suite (13 tests, real
Django backend, no network mocks) passed. Open at that time:
- Playwright ran in Chromium only with no e2e CI job; several flows used `isVisible()` guards; axe
  did not scan logged-in or officer screens.
- Choice values in `frontend/src` drifted from backend choices; `api.gen.ts` was not imported and
  had no CI drift check.
- Parity gaps: no course-association UI, no per-event `.ics` download, no capacity control.
- Event times not shown in the event timezone; fonts not self-hosted; calendar subscribe
  rotates existing feeds; silent clipboard failures.

**Current codebase status (2026-11-22):**
- **Resolved:** CI `e2e` matrix runs Playwright across Chromium, Firefox and WebKit
  (`.github/workflows/ci.yml`); zero `isVisible()` guards remain in `frontend/e2e/`; `AxeBuilder`
  scans directory, event, course, officer manage, and theme screens (`clubs-list`, `events-list`,
  `my-courses`, `course-spaces`, `course-context`, `deep-link`, `recommendations`, `manage`,
  `shell`, `ui-flows`, `visual`); `frontend/src/types/index.ts` imports generated types from
  `api.gen.ts` with `make frontend-api-check` enforced in CI; fonts are self-hosted via
  `@fontsource-variable/inter` (plus preset fonts); event times render in `event.timezone`; event
  `capacity` control is implemented in creation/management and status badges; per-event `.ics`
  endpoint (`GET /api/v1/events/<id>/calendar.ics` with strict UUID routing and `CalendarRenderer`
  supporting `Accept: text/calendar`) and `"Add to calendar"` link on `EventDetailView` shipped;
  `copyToClipboard` (`frontend/src/lib/clipboard.ts`) surfaces an accessible `role="alert"`
  (`"Could not copy to clipboard."`) across all five copy controls (`EventCard`, `EventDetailView`,
  `EventOfficerTools`, `OfficerRosterModal`, `MyInvolvementView`) with `clearTimeout` / unmount
  timer cleanup; and LTI `launch_presentation.return_url` is validated by
  `_validate_issuer_return_url` (reusing `engage.http_guard` to reject control chars, whitespace,
  backslashes, userinfo/`@`, invalid IDNA, zero ports, HTTPS->HTTP downgrades, and subdirectory
  issuer escapes), stored on `PendingLaunch`/`LaunchGrant` (`lti/0009_launch_return_url.py`),
  exposed on `/api/v1/auth/me/` `contexts[].return_url`, and rendered via `safeHttpUrl` in
  `CourseBar` (`"Back to course"`, `min-w-11 min-h-11` mobile touch target).
- **Local browser runs:** Chromium and WebKit Playwright suites (`194` specs in `17` files;
  WebKit skips the `52` Chromium-only visual snapshot baselines) pass locally (2026-11-22),
  covering `"Add to calendar"`, clipboard failure `role="alert"`, and `CourseBar` `"Back to course"`
  touch target / protocol checks (`shell.spec.ts` enriches `return_url` on a real LTI session
  since `fake_lms` omits `launch_presentation.return_url`); Firefox cannot launch its macOS Nightly
  binary inside the agent Seatbelt sandbox (`Could not find profile folder`) and remains verified
  by CI Ubuntu runners.
- **Open (minor):** no standalone course-association UI widget, and `POST /api/v1/me/calendar-token/` rotates any existing token.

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

### 5.1 Release pipeline — PARTIAL (hardened; never run)
- Workflow on tag `v*` (`.github/workflows/release.yml`): builds multi-arch (`linux/amd64`, `linux/arm64`) Docker images pushed to `ghcr.io/danyal-faheem/engage:<version>` and `:latest` for production releases via QEMU and buildx; builds packages (`make build`), packages `local_engage-<version>.zip`, and attaches artifacts to GitHub Releases with auto-generated release notes.
- Tag SemVer validation script `service/scripts/verify_version_sync.py`: verifies that `pyproject.toml`, `service/pyproject.toml`, `tutor-plugin/pyproject.toml`, `frontend/package.json`, `tutor-plugin/tutorengage/__init__.py`, and `moodle-plugin/local_engage/version.php` declare synchronized SemVer versions matching `--tag`. Full unit test coverage in `service/tests/test_deployment.py`.
- `ENGAGE_DOCKER_IMAGE` in Tutor plugin defaults to versioned tag `ghcr.io/danyal-faheem/engage:{{ ENGAGE_VERSION }}` rather than mutable `latest`.
- **Hardened (2026-11-20):** `.github/workflows/release.yml` sets top-level `permissions: {}` with least-privilege per-job permissions (`validate-tag` and `verify`: `contents: read`; `docker-release`: `contents: read`, `packages: write`; `packages-release`: `contents: write`); added a `verify` job (`needs: [validate-tag, verify]` on both release jobs) running `uv lock --check`, `make check`, migration checks, `make lint`, `make typecheck`, `make test-postgres`, `make frontend-api-check`, `make frontend-qa`, and isolated `tutor-plugin/tests`. All four workflows (`ci.yml`, `release.yml`, `moodle-plugin.yml`, `moodle-e2e.yml`) upgraded to Node 24-native action majors.
- **Open:** workflow has not run on a pushed `v*` tag yet; release notes remain GitHub-generated (`generate_release_notes: true`); `verify_version_sync.py --tag` compares strings only (never reads git).

### 5.2 Tutor plugin — PARTIAL
- Pull, push, and conditional build hooks registered in `tutor-plugin/tutorengage/plugin.py`: `_engage_build_from_source` builds from `service/Dockerfile` when `ENGAGE_SOURCE_DIR` is set, and otherwise uses `ENGAGE_DOCKER_IMAGE` (`ghcr.io/danyal-faheem/engage:{{ ENGAGE_VERSION }}`, not yet published).
- `ENGAGE_INSECURE_LOCAL` (default `False`) added to `CONFIG_DEFAULTS`, compose patches, and `commands.py::import_demo_course` (`ENABLE_HTTPS=False` can now drop `Secure` on session, CSRF, and LTI correlation cookies for local plain-HTTP testing; refused at startup if `ENGAGE_PUBLIC_BASE_URL` uses `https://`; warned by `engage_doctor`).
- **Resolved & verified (2026-11-24, `a667641`):**
  - Renamed Engage session and CSRF cookies to `engage_sessionid` and `engage_csrftoken` (`service/src/engage/project/settings.py`, `frontend/src/lib/api.ts`) to prevent parent-domain Open edX cookie collisions under `engage.local.openedx.io`.
  - Live `tutor local` (`ENGAGE_INSECURE_LOCAL=true`) Open edX production-mode drill passed all 6 browser checks (`prod_smoke@example.com`): direct Open edX OAuth2 login, synced `Engage Demo Course` space, event RSVP + 6-digit PIN self check-in, `.ics` download (`200`), `"My activity"`, and new-tab LTI 1.3 launch (`CourseBar` + `/api/v1/auth/me/` contexts), with DB verification confirming `1` `User`, `1` `ProviderAccount`, and `1` `LTIIdentity`. Verified container `UID 999`, non-superuser `engage_app` PostgreSQL role, env-only provider/connector secrets, and `engage_doctor` (`13 passed, 3 warnings, 0 failures` — only expected local plain-HTTP / `ENGAGE_INSECURE_LOCAL` / DR-HTTPS warnings).
- **Open:** `import-demo-course` supports Docker Compose contexts only (no k8s); the `ENABLE_HTTPS` requirement remains a warning rather than hard-enforced.
- Dynamic demo course templating: `tutor engage import-demo-course [--env dev|local]` in `commands.py` dynamically unpacks the course archive in memory, replaces hardcoded LTI URLs with the active scheme and `ENGAGE_HOST`, sanitizes PAX headers, and streams the tar archive via standard input pipe (`_stream_tar_to_docker_compose`) directly to CMS modulestore without base64 shell argument overflow. Modulestore blocks are updated and published; default `admin` and `student` users are enrolled.
- Idempotent platform init tasks (`tasks/engage/init` and `tasks/lms/init`): queries existing OAuth2 applications and LTI 1.3 registrations, preserving operator-disabled states (`enabled=False`) while configuring required credentials and internal/external endpoints.
- Removed dead `engage/apps` template target.
- Dev source mounting supported via `ENGAGE_SOURCE_DIR`.

### 5.3 Operations — DONE (minor gaps)
- Dockerfile production runtime: unprivileged `engage` system user (UID 999, assigned by `useradd --system`), Gunicorn concurrency configuration (`GUNICORN_WORKERS:-3`, `GUNICORN_TIMEOUT:-30`, `--graceful-timeout 30`, `STOPSIGNAL SIGQUIT`, `--worker-tmp-dir /dev/shm`), and container `HEALTHCHECK` continually verifying `/healthz` via `urllib.request`.
- `manage.py engage_doctor`: operational diagnostics command verifying secret key entropy, database connectivity and least-privilege role (`rolsuper = False`), applied migrations, production staticfiles directory and `staticfiles.json` manifest, enabled `LoginProvider` secret env vars, LMS JWKS and OAuth reachability probes, and proxy SSL header configuration. Supports `--strict` and `--skip-network`.
- `manage.py engage_purge_expired`: chunked (batch size 500) atomic purge command for expired transient database rows across `PendingLaunch`, `OIDCLoginAttempt`, `OAuthAttempt`, `CheckInAttempt` and expired `LaunchGrant`s. Supports `--dry-run`.
- Least-privilege DB role provisioning via `service/scripts/ensure_db_role.py`, separating bootstrap admin credentials from runtime application credentials.

### 5.4 Docs — DONE
- Completely rewritten `README.md` as an authoritative, publication-grade production guide:
  - System architecture and scope overview (AGPL-3.0, clubs first, single-institution, React SPA + Django REST API).
  - 3 installation paths: Tutor plugin (`tutor-contrib-engage`), Docker Compose (`compose.yml`), and standalone pip/virtualenv.
  - Complete configuration reference covering core security, web server concurrency, email/SMTP, login providers/OAuth, and static asset/S3 storage.
  - LMS placement & security architecture explaining why LTI components must be configured to open in a new window/tab (cross-site cookie partitioning, IdP frame-busting, first-party session isolation) and how framing detection safely degrades to a correlation-protected landing card.
  - Comprehensive operations runbook (`engage_doctor`, `engage_purge_expired`, SemVer upgrade policy, backup & disaster recovery drills).
- **Aligned (2026-11-20):** clarified pre-release `0.1.0` PyPI status and local repo/GitHub Release install commands for Tutor and standalone installs; fixed non-root container (`useradd --system`) and `HEALTHCHECK` descriptions (`restart: unless-stopped` does not restart unhealthy containers); documented `ENGAGE_INSECURE_LOCAL` and `ENGAGE_CACHE_DIR`; aligned `engage_doctor` bullets (`check_proxy_ssl`, `ENGAGE_INSECURE_LOCAL`, `ENGAGE_SECRETS_KEY`) with code; clarified `docker compose build` vs `docker compose pull` for `ENGAGE_IMAGE:-engage:local`; updated `make frontend-e2e` CI note to Chromium, Firefox and WebKit.

### 5.5 Acceptance and release — OPEN

Original gates (restored; these must pass before tagging):
- Clean VM: `pip install tutor-contrib-engage && tutor plugins enable engage && tutor local launch && tutor engage import-demo-course --env local`
  → new-tab launch and silent LMS login work, no manual steps. **Preparing `v0.1.0-rc.2` pre-release tag** (local `tutor local` Open edX drill passed on `a667641`; clean HTTPS remote VM install pending published `v0.1.0-rc.2` / `v0.1.0` artifacts).
- Clean Compose install from `.env.example` (`docker compose build`, `engage-init`, `/healthz` healthy, non-root `uid=999`, `engage_app` non-superuser, `engage_doctor --skip-network` clean apart from no providers configured): **Verified locally (2026-11-20); clean remote VM still unverified.**
- Backup/restore drill (`pg_dump` / `pg_restore` + `engage-init`) on the Compose install: **Verified locally (2026-11-20); fixed `README.md` `pg_restore` invocation (omitting spurious `-`).**
- Freeze identifiers and schema; tag `v0.1.0`; decide on making the repo and package public.
  **In progress:** workspace packages and `local_engage` bumped to `0.1.0-rc.2` (`v0.1.0-rc.2` pre-release ahead of final `v0.1.0`).

Evidence (2026-11-24): GitHub Actions green on `b6dc039` (`CI` `45282979895` `12/12`, `Moodle plugin` `45282979935` `6/6`, `Moodle e2e` `45282981913` `2/2`); `make qa` green on `a667641`; live `tutor local` Open edX production-mode drill passed; version sync bumped to `0.1.0-rc.1`.

---

## Stage 6 — Course-aware layer (Open edX connector) — DONE

**Status (2026-11-03):** code merged; CI green on all jobs including e2e on Chromium, Firefox and
WebKit; live `tutor dev` acceptance passed (see the 6.15 notes: rerun and officer recheck). A Sonnet
stage review's findings were fixed with regression tests. Exceptions, accepted for now:
- The "v0.1.0 tagged before the first 6.x commit" gate was not met; stage 6 was built on the
  untagged pre-1.0 tree. `verify_upgrade.py` pins the pre-stage-6 commit `238bfa6b` instead.
- Deep Linking was not run live (needs HTTPS Tutor); covered by the fake-LMS e2e only.
- Teams were not exercised live (no teamset in the demo course).
- After the plain-http correlation-cookie change (DEBUG + http only), a live `tutor dev` launch
  was not re-run; LMS and Engage hosts share the `openedx.io` site, so Lax applies.
- Known residuals: no worker heartbeat on slow applies (a >30 min apply is requeued); an
  all-inactive roster response for a course under 20 still applies; the Event model records no
  creator.


**Goal:** Engage knows which courses, groups and course teams a user belongs to, from the LMS
itself rather than from LTI launch claims. This drives four features: system-owned
course, group and program spaces; instructor events with attendance; privacy-safe
"people in your courses joined…" recommendations; and LTI Deep Linking, so instructors can
place clubs and events into course content. Open edX (Tutor 22 / Verawood) is the first
platform. The connector interface and mirror models are LMS-neutral, so Moodle (stage 7)
adds an adapter and no new core tables.

**Out of scope (at Stage 6):** Moodle and Canvas adapters *(subsequently shipped in Stages 7 and 9)*; NRPS/AGS *(subsequently shipped in R3, with AGS limited to 0.0/1.0 attendance passback)*; full LMS course grades, progress, completion or any learning data; writing anything back to the LMS beyond AGS attendance scores (enrolments, cohorts); course-discovery "programs" (see 6.7); recurring event series; messaging or notifications to whole course spaces (scope decision 12); Celery/Redis.

**Prerequisites and gates (all must hold before the first 6.x commit):**
- Stage 2.8, 3.9 and 5.5 acceptance gates are closed (real `tutor dev` launch/login run,
  three-browser e2e in CI, clean-VM Tutor and Compose installs, backup/restore drill).
- `v0.1.0` is tagged and published. From here on, product decision 9 applies in full:
  **every migration preserves data**, install identifiers are frozen, and 6.0 enforces it in CI.
- The stage 5 Sonnet 5.5 review is dispositioned.

**How this stage keeps the settled decisions:**

| Decision / rule | How stage 6 respects it |
|---|---|
| 2. One institution per install | One `Connector` per LMS. Several connectors may coexist (Open edX + Moodle). No tenant column. |
| 6. LTI launches bind to the OAuth user; no email linking | Mirror rows key users by the LMS's own user id. They link to an Engage `User` **only** through `ProviderAccount(login_provider, external_user_id)`. They never link by username or email. LMS users who have never logged in to Engage stay unlinked rows with minimal data. |
| 8. New-tab launch, `SameSite=Lax` session | Deep-link picking runs top-level. Studio opens the deep-linking launch with `target="_blank"` (verified, see 6.11), so no framing is involved. |
| 9. Data-preserving migrations from v0.1 | 6.0 adds an upgrade-from-`v0.1.0` CI job. Every new column on an existing table has a default. |
| 11. Staff authority is manual; LTI roles grant nothing | **Unchanged.** LTI role claims still grant no Engage authority, and campus staff stays manual. The only new authority is officer of a *system-owned course space*. It comes from the connector's authenticated server-to-server course-team roster (6.7), is confined to that one space, and an operator can turn it off per connector. |
| Stage 1 rule: course association never widens visibility | Unchanged. Course spaces are `UNLISTED` organisations, so the existing `visible_organizations_for` / `visible_events_for` rules apply as they are. Visibility comes from synced `Membership` rows, never from `ContextOrganization`/`ContextEvent` or from a deep link. |
| Lock order Organization → Membership, Event → Registration → CheckInAttempt | Sync writes take the Organization lock before bulk membership changes (6.4). It never locks events. |
| Business logic in `services.py` | New `connectors/services.py`. Adapters do I/O only and never open a transaction. Views call services. |

### Verified platform facts (Open edX Verawood)

Verified 2026-11-02 by reading the source shipped in the Tutor 22.0.2 image (`openedx-dev:22.0.2`,
`OPENEDX_COMMON_VERSION: "release/verawood.1"` in Tutor's `config/defaults.yml`). The links point
at the same paths on the `release/verawood.1` ref.

| Fact | Source |
|---|---|
| `GET /api/enrollment/v1/enrollments?course_id=<key>&page_size≤100` lists every enrolment of a course. Cursor pagination (`next`), max 100 per page. Auth: JWT, Bearer or session. Permission `IsAdminUser` (**global staff only**). Each row has `created`, `mode`, `is_active`, `user` (**username, not numeric id**) and `course_id`. | [enrollments/urls.py](https://github.com/openedx/edx-platform/blob/release/verawood.1/openedx/core/djangoapps/enrollments/urls.py), [views.py `CourseEnrollmentsApiListView`](https://github.com/openedx/edx-platform/blob/release/verawood.1/openedx/core/djangoapps/enrollments/views.py), [paginators.py](https://github.com/openedx/edx-platform/blob/release/verawood.1/openedx/core/djangoapps/enrollments/paginators.py), [serializers.py](https://github.com/openedx/edx-platform/blob/release/verawood.1/openedx/core/djangoapps/enrollments/serializers.py) |
| `GET /api/user/v1/accounts?username=a,b,c` returns account objects that include numeric `id` (comma-separated list, staff for other users). | [accounts/views.py](https://github.com/openedx/edx-platform/blob/release/verawood.1/openedx/core/djangoapps/user_api/accounts/views.py), [accounts/serializers.py](https://github.com/openedx/edx-platform/blob/release/verawood.1/openedx/core/djangoapps/user_api/accounts/serializers.py) (`"id": user.id`) |
| Cohorts: `GET /api/cohorts/v1/courses/{course_key}/cohorts/` returns `{name, id, user_count, assignment_type, user_partition_id, group_id}`. `GET /api/cohorts/v1/courses/{course_key}/cohorts/{id}/users` is paginated (`page`, `page_size` ≤ 100) and returns `username`, `email`, `name`. Auth: JWT, Bearer or session. Permission `IsAuthenticated` plus `IsStaffOrAdmin` (global staff passes). | [course_groups/urls.py](https://github.com/openedx/edx-platform/blob/release/verawood.1/openedx/core/djangoapps/course_groups/urls.py), [views.py](https://github.com/openedx/edx-platform/blob/release/verawood.1/openedx/core/djangoapps/course_groups/views.py), [permissions.py](https://github.com/openedx/edx-platform/blob/release/verawood.1/openedx/core/djangoapps/course_groups/permissions.py) |
| Teams: `GET /api/team/v0/teams/?course_id=`, `GET /api/team/v0/team_membership/?team_id=` (or `teamset_id` / `course_id` / `username`), `GET /api/team/v0/topics/`. Private-managed teamsets require course staff. | [teams/api_urls.py](https://github.com/openedx/edx-platform/blob/release/verawood.1/lms/djangoapps/teams/api_urls.py), [teams/views.py `MembershipListView`](https://github.com/openedx/edx-platform/blob/release/verawood.1/lms/djangoapps/teams/views.py) |
| Course team roster: `POST /courses/{course_id}/instructor/api/list_course_role_members` with `{"rolename": "instructor"\|"staff", "page", "page_size"≤100}`. Returns usernames plus email and names. Requires instructor access. Default DRF auth is JWT and session. | [instructor/urls.py](https://github.com/openedx/edx-platform/blob/release/verawood.1/lms/djangoapps/instructor/urls.py), [instructor/views/api.py `ListCourseRoleMembersView`](https://github.com/openedx/edx-platform/blob/release/verawood.1/lms/djangoapps/instructor/views/api.py) |
| OAuth: DOT grant types include `client-credentials`. `create_dot_application` takes `--grant-type`, `--redirect-uris`, `--public`, `--skip-authorization`, `--client-id`, `--client-secret`, `--scopes`, `--update`. The only scopes are `read`, `write`, `email`, `profile`, `certificates:read`, `grades:read`, `tpa:read` and `user_id`. **There is no read-only enrolment or roster scope**, so the APIs above are gated by the user's staff status. | [create_dot_application.py](https://github.com/openedx/edx-platform/blob/release/verawood.1/openedx/core/djangoapps/oauth_dispatch/management/commands/create_dot_application.py), [lms/envs/common.py `OAUTH2_PROVIDER`](https://github.com/openedx/edx-platform/blob/release/verawood.1/lms/envs/common.py) |
| `manage_user` supports `--staff`, `--superuser`, `--unusable-password`, `--groups` and `--remove`. | [edx-django-utils manage_user.py](https://github.com/openedx/edx-django-utils/blob/master/edx_django_utils/user/management/commands/manage_user.py) |
| openedx-events 11.2.0 ships `COURSE_ENROLLMENT_CREATED` (`org.openedx.learning.course.enrollment.created.v1`), `COURSE_ENROLLMENT_CHANGED`, `COURSE_UNENROLLMENT_COMPLETED` and `COHORT_MEMBERSHIP_CHANGED` (`org.openedx.learning.cohort_membership.changed.v1`). Tutor 22 configures the Redis-streams event bus (`EVENT_BUS_PRODUCER = 'edx_event_bus_redis.create_producer'`). In `EVENT_BUS_PRODUCER_CONFIG`, only unenrolment is listed, and it is `'enabled': False` by default. | [openedx_events/learning/signals.py](https://github.com/openedx/openedx-events/blob/main/openedx_events/learning/signals.py), [lms/envs/common.py "Event bus producing"](https://github.com/openedx/edx-platform/blob/release/verawood.1/lms/envs/common.py) |
| `xblock-lti-consumer` 11.3.1: the `Lti1p3Passport` model has `lti_1p3_tool_keyset_url` / `lti_1p3_tool_public_key`. The block has `lti_advantage_deep_linking_enabled` and `lti_advantage_deep_linking_launch_url`. Studio renders the deep-link launch as `<a … target="_blank">`. Accepted content types are `ltiResourceLink`, `link`, `html` and `image`. Each response **replaces** the block's earlier selection. The response endpoint "needs the LMS session cookies to be Secure and SameSite=None". Content-item launches call `set_dl_content_launch_parameters(url=…, custom=…)`. The LTI `context_id` is the course key. | [lti_consumer/models.py](https://github.com/openedx/xblock-lti-consumer/blob/master/lti_consumer/models.py), [lti_xblock.py](https://github.com/openedx/xblock-lti-consumer/blob/master/lti_consumer/lti_xblock.py), [plugin/views.py](https://github.com/openedx/xblock-lti-consumer/blob/master/lti_consumer/plugin/views.py), [lti_1p3/constants.py](https://github.com/openedx/xblock-lti-consumer/blob/master/lti_consumer/lti_1p3/constants.py), [templates/html/lti_1p3_studio.html](https://github.com/openedx/xblock-lti-consumer/blob/master/lti_consumer/templates/html/lti_1p3_studio.html) (read from the installed 11.3.1 package; `master` may differ) |

**Token-type constraint (measured 2026-11-03 on the Verawood LMS, HTTP status):**

| Endpoint | Opaque DOT token, `Authorization: Bearer` | JWT (`token_type=jwt`), `Authorization: JWT` |
|---|---|---|
| enrollments, accounts, cohorts, courses | 200 | 200 |
| `list_course_role_members` (instructor roster) | **401** | 200 |
| teams (`/api/team/v0/`) | 200 | **401** |

No single token type works for every endpoint, so the connector sends a per-endpoint scheme.
Teams takes `Bearer`. Every other endpoint takes `JWT`, and that is the default for any new
path. The reason is `DEFAULT_AUTHENTICATION_CLASSES`: the instructor roster view does not
override it, so it uses `JwtAuthentication` and session. The Teams views are the exception.
They authenticate only with `BearerAuthenticationAllowInactiveUser` and session, and they do
**not** use `JwtAuthentication`. Open edX sets `JWT_AUTH_HEADER_PREFIX = 'JWT'`.
(Teams `TeamsListView` / `MembershipListView` `authentication_classes`, read in the image;
`openedx/envs/common.py`.)

Each token type has its own cache entry, its own refresh on 401, and is never written to the
database. The token endpoint refuses to return a token whose type differs from the one
requested.

**Other API facts:**
- `team_membership/` with only `course_id` returns 400 ("username or (team_id or teamset_id)
  must be specified").
- The cohort *list* returns a bare JSON array, 10 per page by default (`page_size` ≤ 100), with
  no `next`. Clients page until they get a short page.
- `create_dot_application` logs the client secret at INFO, so treat init logs as sensitive.

The research pass reported, from code reading:
- the client-credentials token's user is the app owner (`dot_overrides/validators.py`);
- `accounts?usernames=` (plural) is ignored and returns the *caller's* own account. The
  adapter must use `username=` and check the returned usernames match the ones requested;
- cohort `/users/` lists members who have since unenrolled, so the adapter intersects cohort
  members with active enrolments;
- the enrolment list paginates with a `cursor` parameter, not `page`;
- the enrolment API throttle for staff is 120/min.

Unverified, so confirm in the 6.3 spike before coding:
- Whether `create_dot_application` needs `--scopes` for a client-credentials app. Scopes are
  not enforced by these endpoints, according to the research pass.
- That global staff passes `list_course_role_members`'s `InstructorPermission` without a course role.
- The batch limit for `accounts?username=`.
- The exact `GET /api/courses/v1/courses/` parameters for listing all courses as staff.

### Step overview

| Step | Title | Size | Planned commits |
|---|---|---|---|
| 6.0 | Upgrade safety from v0.1 | S | `ci: verify migrations upgrade from v0.1.0` |
| 6.1 | `engage.connectors` app and mirror models | M | `feat: add connectors app and course mirror models` |
| 6.2 | Connector interface and HTTP client | S | `feat: add connector adapter interface` |
| 6.3 | Open edX adapter (spike + implementation) | L | `docs: record open edx connector api findings`, `feat: add open edx connector adapter` |
| 6.4 | Sync services | L | `feat: sync courses enrollments and groups`, `feat: guard sync against suspicious shrinkage` |
| 6.5 | Scheduling: job table and worker | M | `feat: add sync job queue and worker command`, `feat: enqueue course refresh on launch` |
| 6.6 | Credentials and Tutor wiring | M | `feat: provision open edx connector credentials in tutor`, `feat: add engage worker service to tutor` |
| 6.7 | Course, group and program spaces | L | `feat: add course space organizations`, `feat: reconcile space memberships from enrollments`, `feat: add staff defined programs` |
| 6.8 | Instructor events and attendance export | M | `feat: export event attendance as csv` |
| 6.9 | Recommendations | M | `feat: recommend clubs from course peers`, `feat: let users opt out of course signals` |
| 6.10 | Tool keys and JWKS | S | `feat: add lti tool keys and jwks endpoint` |
| 6.11 | LTI Deep Linking 2.0 | L | `refactor: split launch claim validation by message type`, `feat: accept deep linking requests`, `feat: sign deep linking responses`, `feat: launch deep-linked clubs and events` |
| 6.12 | Data minimisation, retention, deletion | M | `feat: purge stale course mirror data`, `docs: add course data privacy notes` |
| 6.13 | Frontend | L | one commit per screen (see 6.13) |
| 6.14 | Optional: LMS change nudges | M | `feat: accept signed connector nudges` (+ separate LMS plugin repo) |
| 6.15 | E2E and `tutor dev` acceptance | M | `test: add course-aware e2e flows` |
| 6.16 | Stage 6 acceptance and review | — | — |

### 6.0 Upgrade safety from v0.1 (S)

- New CI job `upgrade` (PostgreSQL 16). It checks out `v0.1.0`, runs `migrate`, then runs
  `engage_seed_demo --flush` with `DEBUG=1`. Next it checks out `HEAD`, runs `migrate`, and runs
  `pytest service/tests/test_upgrade.py`, which asserts that the seeded orgs, memberships,
  events, registrations, attendance, identities and launch grants survived unchanged.
- Rules added to the engineering section of this stage: every new column on an existing table
  is nullable or has a default. No `RemoveField`/`RenameField` in the same release that stops
  using the field (two-step: stop reading → next minor removes). Data migrations are
  reversible or explicitly marked `elidable=False` with a documented reason.
- Tests: the job itself. Mutation check: a deliberately non-defaulted field must fail the job,
  verified once locally.

### 6.1 Data model — new `engage.connectors` app (M)

Create `service/src/engage/connectors/` (`apps.py`, `models.py`, `services.py`,
`adapters/__init__.py`, `adapters/base.py`, `adapters/openedx.py`, `admin.py`, `management/commands/`,
migrations). No Open edX vocabulary appears in models, choices or field names. Platform terms
live only in `adapters/openedx.py`.

Refactor first: move the `client_secret_env` validation out of `LoginProvider.clean`
(`identity/models.py`) into `identity/models.py::validate_secret_env_name(value) -> str`. Use it
in both models. Behaviour is unchanged and the existing tests cover it.

```
Connector                                                   # one per LMS instance
  id                     UUID pk
  kind                   CharField(choices=["openedx"])     # adapter selector; "moodle" in stage 7
  name                   CharField(120)
  login_provider         FK identity.LoginProvider (PROTECT)  # external user id namespace; required
  registration           FK lti.LTIRegistration (null, PROTECT)  # to link Course ↔ LTIContext
  base_url               URLField(500)                      # public LMS URL
  internal_base_url      URLField(500, blank)               # e.g. http://lms:8000 inside Tutor
  client_id              CharField(255)
  client_secret_env      CharField(120)                     # validate_secret_env_name
  enabled                BooleanField(default=True)
  sync_interval          DurationField(default=6 h)
  auto_track_launched_courses BooleanField(default=True)    # courses seen in launches get synced
  create_course_spaces   BooleanField(default=True)
  create_group_spaces    BooleanField(default=True)
  course_staff_manage_spaces BooleanField(default=True)     # see 6.7 / decision 11
  created_at / updated_at
  unique: (kind, base_url)

Course
  id                     UUID pk
  connector              FK Connector (PROTECT)
  external_id            CharField(255)                     # LMS course identifier (opaque)
  title                  CharField(500, blank)
  short_code             CharField(255, blank)
  starts_at / ends_at    DateTimeField(null)
  tracked                BooleanField(default=False)        # sync on/off for this course
  status                 CharField(choices=["active","missing","archived"], default "active")
  missing_since          DateTimeField(null)                # first sync that could not find it
  lti_context            OneToOne lti.LTIContext (null, SET_NULL)
  space                  OneToOne organizations.Organization (null, PROTECT)
  synced_at              DateTimeField(null)
  created_at / updated_at
  unique: (connector, external_id)
  index: (tracked, synced_at)

CourseGroup                                                 # replaces the roadmap's Section
  id                     UUID pk
  course                 FK Course (CASCADE)
  kind                   CharField(choices=["section","cohort","team","group","grouping"])
  external_id            CharField(255)
  name                   CharField(255)
  space                  OneToOne organizations.Organization (null, PROTECT)
  synced_at              DateTimeField
  unique: (course, kind, external_id)

ExternalUser                                                # one per LMS account seen in a roster
  id                     UUID pk
  connector              FK Connector (PROTECT)
  external_user_id       CharField(255)                     # LMS numeric/opaque user id, as string
  username               CharField(255, blank)              # roster join key only; never displayed,
                                                            # never used to link Engage accounts
  user                   FK accounts.User (null, PROTECT)   # set only via ProviderAccount
  last_seen_at           DateTimeField
  unique: (connector, external_user_id)
  index: (connector, username)

Enrollment
  id                     UUID pk
  course                 FK Course (CASCADE)
  external_user          FK ExternalUser (CASCADE)
  role                   CharField(choices=["learner","teaching_staff"])
  is_active              BooleanField
  first_seen_at / last_seen_at  DateTimeField
  ended_at               DateTimeField(null)                # set when it disappears or turns inactive
  unique: (course, external_user)
  index: (external_user, is_active), (course, is_active)

CourseGroupMembership
  id                     UUID pk
  group                  FK CourseGroup (CASCADE)
  enrollment             FK Enrollment (CASCADE)
  unique: (group, enrollment)

Program                                                     # staff-defined set of courses (6.7)
  id                     UUID pk
  name                   CharField(255)
  courses                M2M Course
  space                  OneToOne organizations.Organization (null, PROTECT)
  created_by             FK accounts.User (null, PROTECT)
  created_at / updated_at

SyncJob                                                     # PostgreSQL job queue (6.5)
  id                     UUID pk
  connector              FK Connector (CASCADE)
  course                 FK Course (null, CASCADE)          # null = catalogue/discovery job
  program                FK Program (null, CASCADE)         # program-space reconcile job (6.4)
  reason                 CharField(choices=["schedule","launch","manual","nudge"])
  status                 CharField(choices=["queued","running","succeeded","failed","skipped"])
  not_before             DateTimeField
  attempts               PositiveSmallIntegerField(default=0)
  claimed_at / finished_at  DateTimeField(null)
  error_code             CharField(64, blank)               # stable code; never raw response bodies
  counters               JSONField(default=dict)            # {"enrollments_added": n, …}
  created_at
  unique (partial): (connector, course, program) WHERE status = 'queued'   # dedupe pending work
  # course/program are nullable: declare UniqueConstraint(..., nulls_distinct=False)
  # (Django ≥ 5.0, PostgreSQL ≥ 15). Where unsupported (SQLite), enqueue dedupes in the
  # service with a select-then-insert inside the claim transaction. Test both.
  index: (status, not_before)
```

Additions to existing models (each additive, with a default, data-preserving):
- `organizations.Organization.kind = CharField(choices=["club","course_space"], default="club")`.
- `organizations.Membership.origin = CharField(choices=["manual","sync"], default="manual")`.
- `accounts.User.share_course_signals = BooleanField(default=True)` (6.9).

Design notes:
- **No `Section` table.** Open edX has no sections. Moodle has groups and groupings, and
  Canvas/OneRoster sections are enrolment subsets. One `CourseGroup.kind` covers all of them
  without an empty table.
- `ExternalUser` exists because Open edX rosters return usernames while identity linking uses
  numeric ids. The username is kept as a lookup key so each sync does not re-resolve every
  learner. It is never shown in product UI (except the instructor attendance export, 6.8) and
  never matched against Engage accounts.
- Linking rule (decision 6): `ExternalUser.user` is set only when
  `ProviderAccount(provider=connector.login_provider, external_user_id=…)` exists. This happens
  at sync time (one `UPDATE … FROM` per course) and at login time (6.4,
  `link_external_users_for(account)`).

Admin (`connectors/admin.py`, operator-only per decision 4): Connector (secret env name only,
never the value; "Sync now" action enqueues jobs), Course (tracked toggle, read-only mirror
fields), Program (course picker), SyncJob (read-only, filter by status). ExternalUser and
Enrollment are read-only and searchable by external id only. Every write goes through
`connectors/services.py` via the existing `ServiceErrorAdminMixin`.

Tests (`service/tests/test_connectors_models.py`): uniqueness constraints; partial unique
constraint on queued jobs (PostgreSQL and SQLite); secret value never in admin, `repr` or
`str`; migration defaults for the three added fields (upgrade job, 6.0).

### 6.2 Connector interface and HTTP client (S)

`connectors/adapters/base.py` holds only frozen dataclasses and a `Protocol`. Adapters fetch;
services write.

```python
class Capability(StrEnum):
    COURSE_CATALOGUE = "course_catalogue"  # can list courses for the admin picker
    ENROLLMENTS = "enrollments"
    COURSE_STAFF = "course_staff"
    GROUPS = "groups"  # any CourseGroup kind
    USER_IDS_IN_ROSTER = "user_ids_in_roster"  # roster rows carry ids; no username resolution


@dataclass(frozen=True)
class RemoteCourse:
    external_id: str
    title: str
    short_code: str
    starts_at: datetime | None
    ends_at: datetime | None


@dataclass(frozen=True)
class RemoteMember:
    username: str
    external_user_id: str | None


@dataclass(frozen=True)
class RemoteEnrollment:
    member: RemoteMember
    role: Literal["learner", "teaching_staff"]
    is_active: bool


@dataclass(frozen=True)
class RemoteGroup:
    kind: str
    external_id: str
    name: str
    members: tuple[RemoteMember, ...]


class ConnectorAdapter(Protocol):
    def capabilities(self) -> frozenset[Capability]: ...
    def get_course(self, external_id: str) -> RemoteCourse | None: ...  # None = gone upstream
    def iter_courses(self) -> Iterator[RemoteCourse]: ...  # COURSE_CATALOGUE only
    def iter_enrollments(self, course_external_id: str) -> Iterator[RemoteEnrollment]: ...
    def iter_groups(self, course_external_id: str) -> Iterator[RemoteGroup]: ...
    def resolve_user_ids(self, usernames: Sequence[str]) -> dict[str, str]: ...
    def check(self) -> list[str]: ...  # doctor findings
```

The roadmap's `sync_courses()` / `sync_enrollments(course)` / `sync_groups(course)` become
service functions (6.4). The adapter only yields remote records, which keeps transactions and
locks out of adapter code.

`connectors/http.py` holds one `requests.Session` wrapper, reused by all adapters:
- connect timeout 3 s, read timeout 20 s;
- retries on 429/502/503/504 with exponential backoff, honouring `Retry-After`, at most 4 tries;
- `max_pages` guard (default 2,000) and a byte cap per response (5 MB);
- an **allowlist** of `(method, path-regex)` per adapter. Any other request raises before
  sending, so a code change cannot silently widen what the staff credential is used for;
- token cache in the Django cache, keyed `connector:{id}:token` until `exp - 60 s`. Tokens are
  never written to the database or logs. A 401 clears the cache once and retries once.
- Errors map to stable codes (`auth_failed`, `forbidden`, `not_found`, `rate_limited`,
  `upstream_error`, `invalid_payload`, `too_large`) stored on `SyncJob.error_code`.

Tests: `requests-mock`/`responses` (whichever is already in the lockfile, as in 2.2): retry
and `Retry-After`, page cap, byte cap, allowlist refusal, token cache reuse and a single 401
refresh, no token in captured log output.

### 6.3 Open edX adapter (L)

**Spike first (½ day, no product code):** against `tutor dev`, confirm each "unverified" item
above with `curl`, using the opaque and the JWT client-credentials tokens (see the token-type table
above). Record the findings, with response samples
stripped of personal data, in the `connectors/adapters/openedx.py` module docstring, in the
same way 2.2 records the OAuth findings. Commit: `docs: record open edx connector api findings`.

`connectors/adapters/openedx.py::OpenEdxConnectorAdapter` (all requests go to
`internal_base_url or base_url`):

| Interface method | Open edX call | Notes |
|---|---|---|
| token | `POST /oauth2/access_token` `grant_type=client_credentials`, plus `token_type=jwt` for a JWT | Basic auth with client id/secret. Two token types, each cached and refreshed on its own (6.2). Teams paths send `Authorization: Bearer <opaque>`. Every other path sends `Authorization: JWT <jwt>`. The roster view needs the JWT, and Teams rejects it. |
| `get_course` | `GET /api/courses/v1/courses/{course_key}` | 404 → `None`. Exact path unverified; confirm in the spike. |
| `iter_courses` | `GET /api/courses/v1/courses/?page_size=100` | Admin picker only. Parameters confirmed in the spike. |
| `iter_enrollments` | `GET /api/enrollment/v1/enrollments?course_id={key}&page_size=100`, following `next` | `user` is a username. `is_active` comes from the row. `mode` is **discarded** (minimisation). |
| `iter_enrollments` (staff) | `POST /courses/{key}/instructor/api/list_course_role_members` for `rolename` ∈ {`instructor`, `staff`} | Both map to `teaching_staff`. `beta` and `ccx_coach` are ignored. Email and names in the response are discarded on parse. |
| `iter_groups` (cohorts) | `GET /api/cohorts/v1/courses/{key}/cohorts/?page_size=100&page=N` until a short page (bare array), then `GET …/cohorts/{id}/users/?page_size=100` per cohort | Only `username` is kept. Members without an active enrolment are dropped. |
| `iter_groups` (teams) | `GET /api/team/v0/teams/?course_id={key}&page_size=100`, then `GET /api/team/v0/team_membership/?team_id={id}&page_size=100` | One call per team. `course_id` alone is rejected (400). |
| `resolve_user_ids` | `GET /api/user/v1/accounts?username=a,b,…` (singular `username`) in batches (default 50) | Only `username` and `id` are kept, and every other field is dropped before the function returns. Results are accepted only for requested usernames: a misspelt parameter silently returns the caller's own account. |

Capabilities: `{ENROLLMENTS, COURSE_STAFF, GROUPS, COURSE_CATALOGUE}`. `USER_IDS_IN_ROSTER` is
absent, because rosters carry usernames.

Allowlist: exactly the paths above. `GET` everywhere except the one `POST` to
`list_course_role_members`.

Course keys contain `+` and `:`, so they are URL-encoded in query strings and path segments.
Tests cover `course-v1:Engage+ENG101+Demo`.

Tests (`test_connectors_openedx.py`, HTTP stubbed from the recorded spike samples):
pagination across 3 pages; inactive enrolments; staff merged with learners (a staff member who
is also enrolled ends up `teaching_staff`); cohort and team members; username resolution
batches and missing usernames (a retired user means the row is skipped and counted); a 403 on
enrolments gives `forbidden` (the service user lost staff); an allowlist violation.

### 6.4 Sync services (`connectors/services.py`) (L)

```
track_course(connector, external_id, *, actor) -> Course           # staff/admin or launch hook
sync_course(job: SyncJob) -> SyncResult                            # the only writer of mirror rows
link_external_users_for(account: ProviderAccount) -> int            # login-time linking
reconcile_spaces(course: Course) -> SpaceChanges                    # 6.7
```

`sync_course` has three phases, and **no HTTP happens inside a transaction**:

1. **Fetch (no DB writes):** `get_course` → `None` sets `status=missing` (first time
   `missing_since=now`). After two consecutive misses and 7 days, the course becomes
   `archived` and its spaces are archived (6.7). Otherwise it fetches the full enrolment and
   group snapshot into memory. A per-course ceiling `ENGAGE_SYNC_MAX_ENROLLMENTS` (default
   50,000) aborts with `too_large` before writing anything. It resolves unknown usernames, i.e.
   usernames not already in `ExternalUser` for this connector, with `resolve_user_ids`.
2. **Shrink guard:** if the snapshot has fewer than 50 % of the currently active enrolments
   and the course had ≥ 20, the job fails with `suspicious_shrink` and changes nothing. This
   catches an upstream permission or pagination fault that would otherwise mass-unenrol. Staff
   can override with `engage_sync --course <id> --allow-shrink`.
3. **Apply (`transaction.atomic()`, one course):** bulk upserts with
   `bulk_create(update_conflicts=True, unique_fields=…, update_fields=…)` on `ExternalUser`,
   `Enrollment`, `CourseGroup` and `CourseGroupMembership`. Rows absent from the snapshot get
   `is_active=False` and `ended_at=now`; missing groups and memberships are deleted. One
   `UPDATE` links `ExternalUser.user` from `ProviderAccount`. Then `reconcile_spaces(course)`
   (6.7) runs in the same transaction. It sets `course.synced_at` and writes counters.

Rules:
- **Several organisations in one transaction.** A course reconcile can touch the course space
  and every group space. It locks all of them **in ascending `pk` order** with a single
  `select_for_update().order_by("pk")` query, before taking any `Membership` lock. Organization →
  Membership still holds, and Organization → Organization is always ascending `pk`. That is
  added as an engineering rule. **Program spaces are never reconciled inside a course sync.** A
  course sync that changes enrolments enqueues a `SyncJob` keyed by program, with
  `SyncJob.program FK (null)` added to the 6.1 model and the partial unique constraint extended
  to `(connector, course, program)`. Two course syncs therefore never contend on a shared
  program space.
- Running the same snapshot twice writes nothing (idempotent). The test asserts zero changed
  rows.
- **Constant query count** per course, independent of roster size. The test asserts the same
  number of queries for 10 and 2,000 enrolments (`django_assert_num_queries`).
- Retired or deactivated LMS users (no id resolved) are skipped and counted, never guessed.
- `resolve_provider_user` (`identity/services.py`) calls `link_external_users_for(account)` after
  it creates a `ProviderAccount`. That is one `UPDATE`, inside the existing transaction, with no
  HTTP. It then enqueues a `reason=launch` job for the user's linked tracked courses, so a
  first-time user sees their spaces after the next worker tick.
- Logging: connector id, course id (Engage UUID), counters and error codes. Never usernames,
  emails or external user ids. A hashed external id is used where correlation is needed, as in
  2.4.

Tests (`test_connectors_sync.py`): add, update, deactivate and reactivate enrolment; role
change learner ↔ staff; group add/remove/rename; shrink guard trips and the override works;
`too_large`; idempotency; constant queries; linking at sync and at login; no HTTP inside
`atomic` (patch the adapter to assert `connection.in_atomic_block is False`); PostgreSQL
concurrency test: two workers syncing the same course serialise on the job claim, never on
mirror rows.

### 6.5 Scheduling without Celery (M)

PostgreSQL-only, per the product preference. Tutor has no cron, so Engage ships its own worker.

- `connectors/services.py::enqueue_due(now)`: for each enabled connector, a `queued` job with
  `reason=schedule` for every tracked course whose `synced_at` is older than
  `connector.sync_interval`. The partial unique constraint deduplicates
  (`bulk_create(ignore_conflicts=True)`).
- `claim_next_job(worker_id)`: `SyncJob.objects.select_for_update(skip_locked=True)
  .filter(status="queued", not_before__lte=now).order_by("not_before")[:1]` inside `atomic`.
  It sets `running` and `claimed_at` and commits before any HTTP. On SQLite, `select_for_update`
  does nothing, so the worker is documented as single-process there.
- Failure: `attempts += 1`, `not_before = now + 2^attempts min` (capped at 6 h). After 5 attempts
  the job ends `failed`. A `running` job whose `claimed_at` is older than 30 min is requeued
  (crash recovery).
- Management command `engage_sync`:
  - `--once` runs `enqueue_due` and drains due jobs, then exits (for cron or a k8s `CronJob`);
  - `--loop [--interval 30]` is the long-running worker. It handles SIGTERM gracefully: it
    finishes the current course, then exits;
  - `--course <uuid> [--allow-shrink]` is a manual one-off;
  - `--connector <uuid> --discover` refreshes the catalogue for the admin picker.
- **Launch-time refresh:** `lti/views.py::continue_view` (finish path, after
  `issue_launch_grant`) calls `connectors.services.note_launch(context)`. When
  `connector.auto_track_launched_courses` is on and a connector matches
  `context.deployment.registration`, it `track_course`s the context's course and enqueues a
  `reason=launch` job if `synced_at` is older than 15 min. **No I/O, at most 3 queries.** The
  launch never waits for sync.
- `engage_purge_expired` also deletes `SyncJob` rows finished more than 30 days ago.
- `engage_doctor` gains checks: a connector secret env var is present; the oldest queued job is
  younger than 2 × `sync_interval` ("worker not running"); and with network checks on, each
  adapter's `check()` (token obtainable; one enrolment page fetch for a tracked course).

Why no Celery/Redis: sync volume is a few jobs per course per day. A `SKIP LOCKED` table queue
gives at-least-once delivery, retries and deduplication with the database Engage already has.
The worker is just the same image running a different command.

Tests: claim with `SKIP LOCKED` under two concurrent workers (PostgreSQL); backoff; crash
requeue; dedupe; `note_launch` query count, and that it does no HTTP; `--once` exit code.

### 6.6 Credentials and Tutor wiring (M)

**How the connector authenticates.** It uses a dedicated Open edX user and a
client-credentials DOT application. These are separate from the user-facing authorisation-code
app from 2.7, so rotating or revoking one never breaks the other.

`tutor-plugin/tutorengage/templates/engage/tasks/lms/init` gains:

```
./manage.py lms manage_user engage_connector engage-connector@{{ LMS_HOST }} --staff --unusable-password
./manage.py lms create_dot_application "Engage connector" engage_connector --grant-type client-credentials --client-id {{ ENGAGE_CONNECTOR_CLIENT_ID }} --client-secret {{ ENGAGE_CONNECTOR_CLIENT_SECRET }} --update
```

It also sets the passport's tool keyset URL for Deep Linking (6.10/6.11), inside the existing
`Lti1p3Passport` shell block:
`passport.lti_1p3_tool_keyset_url = "http://engage:8000/lti/jwks/"`. This is the internal
service name, because the LMS container cannot reach the public `ENGAGE_HOST` in `tutor dev`.
That is the same reason the existing `trusted_internal_jwks_url` exists.

**Least privilege, stated honestly.** Verawood has no roster-read scope (see the facts table),
and the enrolment list endpoint is `IsAdminUser`. So the connector user **must be global
staff**. Mitigations:
- a dedicated account with an unusable password (it cannot log in interactively);
- the client secret is only in Engage's env (`ENGAGE_CONNECTOR_OPENEDX_SECRET`), never in the DB;
- the adapter's method/path allowlist (6.2);
- no `--superuser`;
- the doctor warns if the same DOT client id is used for both login and connector;
- rotation is `tutor config save --set ENGAGE_CONNECTOR_CLIENT_SECRET=$(…)` followed by
  `tutor local do init --limit engage`.

This is recorded under risks, along with a possible upstream request for a course-scoped
read-only role.

`plugin.py`:
- `CONFIG_UNIQUE` gains `ENGAGE_CONNECTOR_ID` (`{{ 4|uuid }}`), `ENGAGE_CONNECTOR_CLIENT_ID`
  (`{{ 32|random_string }}`) and `ENGAGE_CONNECTOR_CLIENT_SECRET` (`{{ 64|random_string }}`);
- `CONFIG_DEFAULTS` gains `ENGAGE_SYNC_ENABLED: true` and `ENGAGE_WORKER_INTERVAL: 30`.

Compose patches (`local-docker-compose-services`, `local-docker-compose-dev-services`):
- add `ENGAGE_CONNECTOR_OPENEDX_SECRET` to the `engage` service;
- add a new `engage-worker` service: same image and environment, command
  `["python", "service/manage.py", "engage_sync", "--loop", "--interval", "{{ ENGAGE_WORKER_INTERVAL }}"]`,
  `restart: unless-stopped`, no ports, `depends_on: engage-postgres`;
- render the service only when `ENGAGE_SYNC_ENABLED`.

Kubernetes: add the equivalent `Deployment` through Tutor's k8s deployment patch. The patch
name and the existing Engage k8s templates are unverified, so confirm them against Tutor 22
before coding. 5.2 notes that k8s is not supported yet; if that is still true, record k8s as
unsupported here too, rather than half-supporting it.

Engage init (`templates/engage/tasks/engage/init`): `update_or_create` the `Connector` with id
`ENGAGE_CONNECTOR_ID`: `kind="openedx"`, `login_provider` = the 2.7 provider, `registration` =
the passport registration, `internal_base_url="http://lms:8000"`,
`client_secret_env="ENGAGE_CONNECTOR_OPENEDX_SECRET"`. It **preserves operator-edited flags**
(`enabled`, the space toggles, `sync_interval`), as 5.2 already does for providers. Then it
runs `engage_rotate_tool_key --if-missing` (6.10).

Tests (`tutor-plugin/tests`): rendering asserts both init commands, the keyset URL, the worker
service present and absent depending on `ENGAGE_SYNC_ENABLED`, the secret env passed to both
`engage` and `engage-worker`, and new `CONFIG_UNIQUE` keys. Re-running init keeps
operator-disabled connectors disabled.

### 6.7 Course, group and program spaces (L)

A **space** is an `Organization` with `kind="course_space"`, `visibility=UNLISTED` and
`membership_policy=CLOSED`, owned by the system. Reusing `Organization` means events, RSVPs,
check-in, attendance, officer screens and the calendar feed all work unchanged.

`organizations/services.py` additions:

```
ensure_space(owner: Course | CourseGroup | Program) -> Organization       # create or reactivate
reconcile_space_memberships(space, desired: Mapping[user_id, Role]) -> SpaceChanges
```

- **Creation:** a tracked course gets a space when `connector.create_course_spaces`. Each
  `CourseGroup` of kind `cohort`, `team`, `group` or `section` gets one when
  `connector.create_group_spaces` (`grouping` never does). A `Program` always gets one. Slug
  `space-<8 hex>`, name from the owner (course title / `"<course short code> · <group name>"` /
  program name), category `academic`.
- **Desired membership:** the linked users with an active enrolment in the course, or in the
  group's enrolments, or across any of the program's courses. A user's role is `OFFICER` when
  their enrolment role is `teaching_staff` and `connector.course_staff_manage_spaces` is on.
  Program spaces never derive officers. Unlinked `ExternalUser`s cannot be members; they join
  automatically on their first login (6.4 linking → job → reconcile).
- **Reconcile algorithm:** lock the space `Organization` (`select_for_update`), then bulk-load
  its memberships (lock order Organization → Membership). Only `origin="sync"` rows are
  touched:
  - missing → create `ACTIVE`, `origin=sync`;
  - `REMOVED` by sync and desired again → `ACTIVE` (`restored_at=now`, `restored_by=None`);
  - no longer desired → `REMOVED` (`removed_by=None`, `removed_at=now`);
  - role differs → set role and `role_changed_at`. The `organizations_officer_membership_active`
    check constraint is satisfied because officers are always `ACTIVE`.
  Bulk `update()` per transition keeps the query count constant. No membership emails are
  queued for sync changes (`_notify_membership` is skipped). A sync is not a decision anyone
  made, and mass email is out of scope.
- **User agency:** a member may leave a course space (`leave_membership`, which already exists).
  `LEFT` is **sticky**: sync never re-adds a member who left, until their enrolment ends and
  starts again. `request_membership` already refuses `CLOSED` orgs, so joining by hand is
  impossible.
- **Manual override:** when staff act on a sync row (`remove_member`, `appoint_officer`,
  `remove_officer_role`, `restore_membership`), the row flips to `origin="manual"`, and sync no
  longer owns it. Staff decisions always win. This is documented in the admin help text.
- **Guards:** `update_organization` refuses changes to `name`, `slug`, `visibility`,
  `membership_policy` and `kind` on course spaces (sync owns them). Officers may edit
  `description`, `tagline` and images. Archiving a space is staff-only (unchanged) and also
  stops reconciliation.
- **Lifecycle:** course `archived` → space archived. The course `ends_at` + 180 days
  (`ENGAGE_SPACE_ARCHIVE_AFTER_DAYS`) → space archived. Archived spaces keep their events and
  attendance (PROTECT FKs). Group removed upstream → its space is archived.
- **Programs:** Open edX programs live in course-discovery, which is not part of a default
  Tutor install (unverified, so confirm in the spike whether `tutor-discovery` is needed).
  Programs are therefore **staff-defined in Engage** (admin: name + courses). This is
  LMS-neutral, and a connector may later fill them.
- **Course ↔ context link:** when an `LTIContext` and a `Course` share the connector's
  registration and `context_id == external_id` (the Open edX LTI `context_id` is the course key,
  see facts), `Course.lti_context` is set. `/c/<ctx>/` then shows that course's space first
  (6.13). Association rows (`ContextOrganization`) are still only hints.
- **Decision 11 restated:** the officer role in a course space comes from the connector roster,
  never from LTI claims, and only for that space. It never makes anyone campus staff or an
  officer of a club. Operators can turn it off per connector, in which case course spaces are
  managed by campus staff only.

Tests (`test_course_spaces.py`): create on first sync; membership add/remove/restore; sticky
`LEFT`; staff override flips origin; officer from course staff and off when the flag is off;
learner promoted to staff upstream becomes officer; visibility (non-member cannot list or
detail the space or its `MEMBER` events, and an association does not change that); guards on
`update_organization`; archive on course archive; constant queries for 10 vs 2,000 members;
PostgreSQL concurrency between reconcile and a user leaving (lock order holds, no deadlock,
10/10); two course syncs whose courses share a program, plus the program job, running
concurrently (no deadlock, final program membership correct, 10/10).

### 6.8 Instructor events and attendance (M)

- Course-space officers create events through the existing `create_event` flow, with default
  `audience=MEMBER`, so only enrolled, linked learners see them. Check-in (PIN, manager
  override, walk-in rules) is unchanged.
- `GET /api/v1/events/{id}/attendance.csv`: managers only (`can_manage_organization`),
  streaming. Columns: `display_name`, `lms_username` (only for course spaces, from
  `ExternalUser.username`, because instructors identify learners by LMS username),
  `registration_status`, `checked_in_at` (event timezone, ISO 8601), `voided`. Formula
  injection guard: prefix `'` to cells starting with `= + - @`. One query, using
  `select_related` and a subquery for the username.
- `GET /api/v1/courses/{id}/attendance-summary/`: course-space officers only. Per event in
  the space, it gives registered / attended counts (aggregates only).

Tests: CSV permissions (member 403, officer 200, staff 200); the CSV injection guard;
timezone formatting; constant queries; the username column only on course spaces.

### 6.9 Recommendations: "people in your courses joined…" (M)

`organizations/services.py::recommended_organizations_for(user, *, limit=6)`:

- Peers = linked users with an active enrolment in a tracked course or program shared with the
  viewer. The viewer is excluded, and so are users with `share_course_signals=False`.
- Candidates = `ACTIVE`, `LISTED`, `kind="club"` organisations whose policy is not `closed` and
  where the viewer is not an active member. Course spaces and unlisted clubs are **never**
  recommended.
- Score = number of distinct peers who are active members. Results show only clubs with
  score ≥ `ENGAGE_RECOMMENDATION_MIN_PEERS` (default 3, k-anonymity). The API returns a count
  bucket (`"3+"`, `"5+"`, `"10+"`), never names or exact small counts.
- It is a single SQL query (subqueries, `GROUP BY organization`) with a constant query count,
  backed by `Enrollment(external_user, is_active)` and membership indexes.
- `GET /api/v1/me/recommendations/` → `[{organization: OrganizationSummary, peer_bucket,
  reason: "course" | "program"}]`.
- `PATCH /api/v1/me/preferences/` `{share_course_signals: bool}`, shown in `/me` (6.13).
  Opting out removes the user from other people's counts from the next request.

Tests: threshold (2 peers → nothing, 3 → shown); opt-out excluded; unlisted/course-space never
shown; the viewer's own clubs excluded; constant queries; a peer in another course does not
count.

### 6.10 Tool keys and JWKS (S)

Engage signs nothing today. `_tool_config` builds `ToolConfDict` with no private key, so Deep
Linking (6.11) and later Dynamic Registration (7.1) and AGS (R3) need tool keys.

```
lti.ToolKey
  id                UUID pk
  kid               CharField(64, unique)                  # random, url-safe
  private_key_pem   TextField                              # RSA 2048; never in admin, repr or logs
  public_jwk        JSONField                              # {kty, n, e, kid, alg: "RS256", use: "sig"}
  created_at        DateTimeField
  activated_at      DateTimeField(null)
  retired_at        DateTimeField(null)
  constraint: at most one row with activated_at not null and retired_at null (partial unique)
```

- `GET /lti/jwks/` (public, no session, `Cache-Control: public, max-age=300`) →
  `{"keys": [active + keys retired < 7 days ago]}`.
- `manage.py engage_rotate_tool_key [--if-missing]` creates a key, activates it and retires the
  previous one. Signing always uses the active key and sets `kid` in the JWT header.
- The private key sits in the database like the LMS's own passport key. The README backup
  section marks the DB dump as sensitive for this reason. Encryption at rest is out of scope;
  record it in the risks.
- `_tool_config` is unchanged. Inbound launches need only platform keys. Signing happens in
  `lti/deep_linking.py` (6.11) with PyJWT and the active `ToolKey`.

Tests: JWKS shape; a retired key is still served for 7 days, then dropped; rotation is
atomic; the private key is absent from admin, `repr` and `dumpdata`-style serialisers used by
Engage; a JWT signed with the active key verifies against `/lti/jwks/`.

### 6.11 LTI Deep Linking 2.0 (L)

Spec facts verified 2026-11-02 against the 1EdTech texts
([LTI-DL 2.0](https://www.imsglobal.org/spec/lti-dl/v2p0),
[Security Framework 1.0](https://www.imsglobal.org/spec/security/v1p0),
[LTI Core 1.3 §5.4.6](https://www.imsglobal.org/spec/lti/v1p3)):
- message types `LtiDeepLinkingRequest` / `LtiDeepLinkingResponse`;
- the settings claim requires `deep_link_return_url`, `accept_types` and
  `accept_presentation_document_targets`;
- `data` "must be returned by the tool in its response if it was passed in on the request",
  and the claim is required only if it was present;
- `content_items` is optional, so an empty list means "cancelled";
- the response goes back as "an auto-submitted form as an HTTP POST request using the JWT
  parameter";
- `iss` is the tool's `client_id`, `aud` is the platform issuer, and `iat`/`exp`/`nonce` are
  required;
- RS256 is the minimum signing algorithm (Security §6.1);
- key sets must carry a `kid` on every key, and rotation should keep the previous key for
  overlap (Security §6.3–6.4);
- an `ltiResourceLink` `url`, if present, "MUST [be used] as the target_link_uri";
- `custom` values must be strings and come back in the
  `https://purl.imsglobal.org/spec/lti/claim/custom` claim.

**Request handling.** Split `lti/services.py::validate_launch_claims` into
`_validate_common_claims` (iss, aud/azp, exp/iat/nbf, version, nonce, target, deployment, roles,
context, subject — unchanged logic) and two message validators:
- `LtiResourceLinkRequest` → existing checks (resource link required) plus the optional
  `https://purl.imsglobal.org/spec/lti/claim/custom` claim. Only the key `engage_target`
  (`org:<uuid>` | `event:<uuid>`, max 64 chars) is read; every other custom key is ignored.
- `LtiDeepLinkingRequest` → requires the
  `https://purl.imsglobal.org/spec/lti-dl/claim/deep_linking_settings` claim with
  `deep_link_return_url` (absolute; `https` unless `DEBUG`), `accept_types` containing
  `ltiResourceLink`, and `accept_presentation_document_targets` containing `window`.
  `data` is kept opaque (≤ 4 KB) and `accept_multiple` defaults to false. **Roles must
  include an elevated role** (`has_elevated_role`). The role gates only the picker and grants
  no Engage authority (decision 11). Open edX enforces the same thing on its side
  (`'Deep Linking can only be performed by instructors and staff.'`, plugin/views.py).
- Any other message type → `LTIValidationError` (unchanged behaviour).

`lti.PendingLaunch` gains `message_type` (default `"LtiResourceLinkRequest"`),
`engage_target` (blank) and `deep_linking` (`JSONField(null)`: `{return_url, data,
accept_multiple}`). All are additive with defaults.

**Flow.** The launch → continue → OAuth binding path from 2.5 is unchanged. At the finish step:
- resource link with `engage_target` → redirect to `/c/<ctx>/clubs/<slug>` or
  `/c/<ctx>/events/<id>`. Visibility is checked there by the normal API, and an invisible
  target renders the normal not-found screen;
- deep linking → create `lti.DeepLinkSession(id, user, registration, deployment, context,
  return_url, data, accept_multiple, expires_at = now + 30 min, consumed_at)` and an elevated
  `LaunchGrant` for the context (as for an instructor resource launch), then redirect to the
  SPA route `/deep-link/<session-id>`.

**Picker API:**

| Method | Path | Behaviour |
|---|---|---|
| GET | `/api/v1/deep-links/{id}/` | Session owner only. Returns `{context, accept_multiple, expires_at}`. 404 when expired, consumed or another user's. |
| GET | `/api/v1/deep-links/{id}/candidates/?type=org\|event&search=` | Organisations and events the user can see (`visible_*_for`). Course-space and club rows are labelled. Paginated. |
| POST | `/api/v1/deep-links/{id}/respond/` | `{items: [{type, id}]}` (1 item unless `accept_multiple`). Revalidates visibility, consumes the session atomically (`select_for_update`), creates `ContextOrganization`/`ContextEvent` rows through the existing `associate_organization` / `associate_event` services (hints only), signs the response and returns `{form_action, jwt}`. |
| POST | `/lti/deep-link/{id}/return/` | Server-rendered minimal page (protocol page, like the existing LTI views): an auto-submitting `<form method="post" action="{return_url}">` with field `JWT`, plus a visible "Return to course" button for no-JS. CSP: `form-action` set to the return URL's origin, script nonce. |

**Response JWT** (signed RS256 with the active `ToolKey`, `kid` header): `iss` = registration
`client_id`, `aud` = registration `issuer`, `iat`, `exp` = `iat + 300`, random `nonce`,
`https://purl.imsglobal.org/spec/lti/claim/deployment_id`, `…/message_type =
"LtiDeepLinkingResponse"`, `…/version = "1.3.0"`, `…/lti-dl/claim/data` echoed unchanged when
present, and `…/lti-dl/claim/content_items`:

```json
[{"type": "ltiResourceLink",
  "title": "<club or event name>",
  "text": "<tagline or event date line>",
  "url": "https://<ENGAGE_HOST>/lti/launch/",
  "custom": {"engage_target": "org:<uuid>"},
  "window": {"targetName": "_blank"}}]
```

`url` stays the registered launch URL, so OIDC `target_link_uri` matching (`normalize_target`)
is unchanged. The target travels in `custom`.

Build and sign the response in Engage's own `lti/deep_linking.py`, using `jwt.encode`
(`PyJWT`, already a direct dependency) with the active `ToolKey` and its `kid`. Do **not** use
PyLTI1p3's `DeepLink` helpers. Reading the locked 2.0.0 source shows four gaps:
- it always emits `data`, even as `null` when the request had none, which the spec does not
  allow;
- `DeepLinkResource.to_dict()` drops `text`, `window` and `iframe`, and emits `null`
  `title`/`url`;
- `get_response_form_html` interpolates the URL and JWT into HTML unescaped and uses an inline
  script, which breaks Engage's CSP;
- PyLTI1p3's last release is 2.0.0 (2022-11-20, [PyPI](https://pypi.org/pypi/pylti1p3/json)).

The project is effectively unmaintained, so new LTI code should not depend on it further.
Inbound launch validation stays on PyLTI1p3 for now; record it as a risk.

**Open edX specifics (verified, see facts):**
- Studio's deep-link button opens a **new tab**. The picker is top-level, and the `Lax` session
  works.
- Each deep-link response **replaces** the block's earlier selection, so the picker defaults to
  one item and says "Replaces anything previously chosen for this component".
- The LMS response endpoint authorises by the LMS session cookie on a cross-site top-level
  POST. This needs `Secure; SameSite=None` LMS cookies, so **Deep Linking works only when the
  LMS runs over HTTPS**. Plain-http `tutor dev` will reject the return POST. Acceptance (6.15)
  runs Deep Linking on an HTTPS Tutor (local with `ENABLE_HTTPS`, or dev behind a TLS proxy).
  Document this in the README.
- The block must have `lti_advantage_deep_linking_enabled` set, with the DL launch URL set to
  `https://<ENGAGE_HOST>/lti/launch/`. The demo course tarball gets one extra unit with deep
  linking on (`tutor engage import-demo-course` already rewrites URLs).
- Launch placement stays "new window" (decision 8). Whether lti_consumer honours the item's
  `window` presentation is unverified, so the block-level `launch_target=new_window` remains
  the control.

Tests (`test_deep_linking.py`):
- Claims: valid DL request; missing settings; no `ltiResourceLink` in `accept_types`; learner
  role refused; return URL `http` refused outside DEBUG; oversize `data`.
- Session ownership and expiry; single-use respond.
- Visibility revalidated at respond time (an item hidden after picking → 403).
- Associations created.
- JWT verifies against `/lti/jwks/`, with the exact claims, `data` echoed and `exp` 5 min.
- Return page CSP and form.
- A resource launch with `engage_target` redirects correctly, and an unknown or invisible
  target lands on not-found without leaking existence.
- One real-signature test: platform keys generated locally, as in 2.5. The tool response is
  verified with the published JWKS by `lti_consumer`'s own `ToolKeyHandler`/`validate_and_decode`
  logic replicated in the test, or by PyJWT with the JWKS.

### 6.12 Data minimisation, retention and deletion (M)

**Stored** per LMS user: external user id, username (join key), enrolment role, active flag,
first/last seen, group memberships. **Not stored:** email, names, enrolment mode, grades,
progress, cohort assignment type, team descriptions. These are dropped in the adapter before
they reach services (tested). Engage display names still come only from the user's own login
(2.4).

**Retention** (new settings, defaults shown; enforced by `engage_purge_expired`, which already
runs in Engage init and is documented for daily cron):

| Data | Rule |
|---|---|
| `Enrollment` with `is_active=False` | deleted `ENGAGE_SYNC_RETENTION_DAYS` (30) after `ended_at`; its `CourseGroupMembership` rows cascade |
| `ExternalUser` with no enrolments and no linked user | deleted 30 days after `last_seen_at` |
| `ExternalUser` with a linked user and no enrolments | `username` cleared after 30 days; the row stays until the user is deleted |
| `Course` `archived` | mirror rows deleted after 30 days; the space and its events/attendance stay (institutional record), archived |
| `SyncJob` | deleted 30 days after `finished_at` |
| `DeepLinkSession` | deleted 1 day after expiry |

**Unenrolment:** on the next sync, sync memberships in that course's spaces become `REMOVED`
immediately, so the user loses access to `MEMBER`-audience events at once. Their own
registrations and attendance stay (their activity record) until user deletion. The mirror row
is purged after retention.

**Operator deletion tools:**
- `manage.py engage_connector_purge <connector-id> [--dry-run]` deletes all mirror rows of a
  connector and archives its spaces (for decommissioning an LMS);
- `manage.py engage_forget_lms_user <connector-id> <external-user-id>` deletes the
  `ExternalUser`, its enrolments and group memberships, and removes sync memberships (for an LMS
  account retirement or erasure request).

Full Engage account deletion was out of scope in Stage 6 *(subsequently implemented as self-service export/tombstone erasure and `engage_erase_user` in Phase B6)*.

**Transparency:** `GET /api/v1/me/course-data/` returns the courses and groups Engage mirrors
for the viewer, with the last sync time, and is shown in `/me` (6.13).

**Privacy notes** (README "Course data" section, and `docs/privacy.md`, renamed from `docs/privacy-course-data.md`). It covers:
- what is copied and why, and which LMS APIs are called with a global-staff credential;
- retention defaults and how to change them;
- that recommendations show only bucketed counts at ≥ 3 peers, with the opt-out;
- that the operator is the data controller and should record the lawful basis (for example
  legitimate interest or public task) and run a DPIA under their own law. Engage gives no legal
  advice;
- how to run the two deletion commands.

Tests: the adapter drops fields (assert the parsed dataclasses have no email or name); each
retention rule; both commands, including `--dry-run`; the transparency endpoint shows only the
viewer's data.

### 6.13 Frontend (L)

Follow the impeccable skill (`skills/impeccable/`): run `shape` for the picker and the course
space before coding, then `critique` and `audit` after, and fix the findings. Also follow the
Apple Fluid rules in `AGENTS.md`:
- `whileTap={{ scale: 0.97 }}`;
- critically damped springs (`damping` ratio 1.0, response 0.35–0.4 s) from `lib/motion.ts`;
- interruptible sheets;
- `backdrop-blur-md` surfaces, skeletons, empty and error states;
- `MotionConfig reducedMotion="user"`.

All types come from `src/types/api.gen.ts` (the CI drift check already exists). Every new
exported hook and component has TSDoc.

| Screen / change | Where | Notes | Commit |
|---|---|---|---|
| Course space profile | `ClubProfileView.tsx` (branch on `kind`) | "Course space" badge; "Members come from *<course>*" line instead of Join; a Leave control explained ("You won't be re-added while enrolled"); upcoming events first; officers see "Create event" and "Attendance" | `feat: show course spaces in club profile` |
| Your courses | `MyInvolvementView.tsx` | Section listing the viewer's course, group and program spaces, plus the privacy toggle and the "Course data Engage holds" disclosure (6.12) | `feat: list course spaces on my involvement` |
| Course context home | `/c/:contextId` index | When the context has a linked course with a space: a hero card for the space with its next event, then associated clubs, then recommendations. Otherwise today's directory | `feat: lead course context with its space` |
| Recommendations rail | `ClubDirectory.tsx` | "Popular with people in your courses" horizontal list of `ClubCard`s with the peer bucket ("5+ people in your courses"). Hidden when empty, with no empty-state noise | `feat: add course peer recommendations` |
| Deep-link picker | new route `/deep-link/:sessionId`, `components/deeplink/DeepLinkPicker.tsx` | Single-task Operate screen: course title in the header; segmented control Clubs / Events; debounced search; selectable rows with checkmark and spring scale; sticky footer "Add to course" with selection count; "Replaces anything previously chosen" note; expired/consumed state with a "Start again from your course" explanation; on success, navigates the top-level window to `/lti/deep-link/{id}/return/` | `feat: add deep link picker` |
| Attendance export | `OfficerRosterModal.tsx` / event manage view | "Download attendance (CSV)" with awaited download state and failure toast | `feat: download event attendance` |
| Event create in a course space | existing event form | Audience defaults to "Course members". Copy explains who can see it | `feat: default course events to members` |

Accessibility: the picker list is a `listbox` with `aria-multiselectable` only when
`accept_multiple`, and it is keyboard operable (arrows, space, enter). Focus moves to the
footer button after selection. Contrast ≥ 4.5:1. Screenshots at 375 px and 1280 px, light and
dark, through the Playwright MCP. axe reports no serious violations on the picker, course space
and `/me`.

### 6.14 Optional: LMS change nudges (M, only if 6-hour freshness proves insufficient)

Consuming the Open edX event bus would make Engage depend on the LMS's Redis, so it is
rejected. The third-party `openedx-webhooks` plugin (aulasneo, AGPL-3.0, targets Verawood) was
also considered and rejected. According to the research pass it posts synchronously inside the
signal handler (10 s timeout, no retry), it does not sign requests, and its payloads include
learner email. The alternative is a tiny **separate** Open edX plugin, `openedx-engage-nudge`
(Apache-2.0 or AGPL, its own repo, installed through `OPENEDX_EXTRA_PIP_REQUIREMENTS` by the
Tutor plugin when `ENGAGE_NUDGES_ENABLED`):
- it subscribes in-process to `COURSE_ENROLLMENT_CREATED`, `COURSE_ENROLLMENT_CHANGED`,
  `COURSE_UNENROLLMENT_COMPLETED` and `COHORT_MEMBERSHIP_CHANGED` (Django signals; no event bus
  needed);
- on commit it posts `{"course": "<course key>"}` (no user data) to
  `POST /api/v1/connectors/{id}/nudge/` with an HMAC-SHA256 header over the body and a
  timestamp (±5 min, shared secret from Tutor config);
- Engage verifies the signature with `hmac.compare_digest`, rate-limits it per course (one
  queued job dedupes), and enqueues a `reason=nudge` job. REST sync stays authoritative, and a
  lost nudge only delays freshness.

Tests: signature valid/invalid/stale, untracked course ignored, dedupe. The plugin has its own
tests in its repo.

### 6.15 E2E and `tutor dev` acceptance runs (M)

**Playwright (CI, all three browsers, like 3.9):** add a test-only Django app `fake_lms`
(enabled by `ENGAGE_TEST_FAKE_LMS=1`, refused unless `DEBUG`, like `fake_oauth`). It serves
recorded Open edX JSON for enrolments, roles, cohorts, teams and accounts, plus a fake
deep-link return endpoint that verifies the JWT against `/lti/jwks/` and shows the content
items. Flows:
1. Staff tracks the demo course → `engage_sync --once` → learner logs in → the course space and
   its cohort space appear under "Your courses".
2. Officer (course staff) creates a members-only event → learner RSVPs and self-checks-in →
   officer downloads CSV.
3. A non-enrolled user cannot see the space or the event (direct URL → not found).
4. Recommendations rail shows a club after 3 peers join, and disappears after opt-out.
5. Deep-link picker: choose a club → return endpoint shows a verified `ltiResourceLink` with
   the right `custom` → a resource launch with that target lands on the club inside `/c/<ctx>/`.
6. Learner removed from the fake roster → next sync → space gone, event hidden.

No `if (await …isVisible())` guards (3.9 lesson).

**Real `tutor dev` run (manual, recorded in this file):**
1. `tutor dev do init --limit engage` provisions the connector user, the client-credentials app
   and the keyset URL. `engage_doctor` (with network checks) is clean.
2. In the demo course, enrol 3 learners plus the staff user, create a cohort with 2 learners and
   a team with 1. `tutor dev run engage python service/manage.py engage_sync --once` →
   counters match. The DB holds no emails or names from rosters (`psql` grep for the learners'
   emails returns nothing in connector tables).
3. Launch as a learner (new tab) → the `/c/<ctx>/` hero shows the course space. The learner is
   a member of exactly their cohort space.
4. Launch as course staff → officer in the course space only. Creating an event and checking in
   a learner works end to end.
5. Unenrol a learner in the LMS → `engage-worker` (running) picks up the scheduled or launch
   job → membership `REMOVED`.
6. Stop the worker for an hour (`docker stop` is fine *in the acceptance environment only*) →
   `engage_doctor` warns that the worker is not running.
7. Deep Linking on an **HTTPS** Tutor (local `ENABLE_HTTPS=true`, or dev behind a TLS proxy):
   Studio → enable deep linking on the Engage block → the picker opens in a new tab → choose an
   event → Studio shows the selection → the learner launch lands on that event.

**Evidence (Playwright, 2026-11-03, worktree branch `worktree-agent-a85d35a56c33a4b12`):**
- The test-only LTI platform (`engage.fake_lms`, gated by `ENGAGE_TEST_FAKE_LMS` and DEBUG)
  signs real id_tokens and verifies Deep Linking responses against `/lti/jwks/`. Commits
  `7e31bda`, `93e6151`, `5a2809e`, `7e91775`.
- Course context, course spaces, My Involvement, recommendations, the deep-link picker and the
  Manage menu run from real seeded data and real launches. The remaining route mocks are the
  attendance-export 403 and the manage-page club-list 500, both error states the seed cannot
  produce.
- Flows 1, 5 and 6 of this section are covered by e2e:
  - Flow 1 (staff track, real sync, learner sees both spaces): `frontend/e2e/roster-sync.spec.ts`.
    The Open edX roster is served by `engage.fake_lms.openedx` (`/fake_lms/openedx/...`) and read
    by `engage_sync --once`. Staff track the course in the Django admin. The learner signs in
    first to see "0 spaces", then reloads after the sync.
  - Flow 5 (deep-link picker, verified `ltiResourceLink` with `engage_target=org:<id>`, then a
    resource launch that lands on the club under `/c/<ctx>/`): `frontend/e2e/deep-link.spec.ts`
    ("deep-linked resource launch"). This test found a bug, now fixed in `728bfe7`: the
    `engage_target` redirect used the LMS course key as the context segment instead of the
    context primary key.
  - Flow 6 (learner removed from the fake roster, then Sync now and `engage_sync --once`, then
    both spaces and the course event are gone): `frontend/e2e/roster-sync.spec.ts`.
  - Flows 2, 3 and 4 were not part of this change. Their existing e2e coverage is unchanged, and
    flow 3 is only partly covered there (a non-officer's direct space URL in
    `course-spaces.spec.ts`).
- Counts: Chromium 75/75 and WebKit 75/75, run locally with `make frontend-e2e`. Firefox is
  verified in CI only. The `e2e` job runs one matrix leg per project, and Firefox has not been
  observed passing in CI yet. The bundled Firefox does not launch on the owner's macOS (`Could not
  find profile folder`), so it was not run locally and no Firefox count is claimed.
- Not covered by e2e: the real Open edX sync (the roster is the fake's recorded JSON), the
  opt-out causing a rail to disappear (the switch only changes what peers see; covered by the
  backend test), and the `tutor dev` runs 1 to 7, which need a live Tutor stack.

**Live tutor dev acceptance (2026-11-03).** Engage `f988103` (main, clean tree), Tutor 22.0.2
(`openedx-dev:22.0.2`, Verawood), `xblock-lti-consumer` 11.3.1 in the LMS image, demo course
`course-v1:Engage+ENG101+Demo`, Engage at `engage.local.openedx.io:8010`, LMS at
`local.openedx.io:8000` over plain http (`ENABLE_HTTPS=false`). Run 11:48–11:58 UTC.

Summary: the live sync fails (bug B1), so no course mirror, course space, officer, event,
recommendation or unenrol flow could run on real data. Launch, the new-tab `/c/<ctx>/` route,
user switching and the recommendations opt-out work live.

| Plan step | Result | Evidence |
|---|---|---|
| 1. `tutor dev do init --limit engage`; doctor clean | PARTIAL | Init applied `connectors.0002`, re-registered the LTI registration and connector. Doctor: 0 FAIL, 1 WARN (false positive, B3). |
| 2. Sync counters match; no roster PII in connector tables | FAIL | `engage_sync --once` drained 0 (job in backoff). Worker: `failed [auth_failed]` on every attempt (3 so far). Root cause B1. LMS fixture set up (below). PII grep returns 0 matches, but vacuously: 0 `ExternalUser` and 0 `Enrollment` rows. |
| 3a. Learner launch from demo course opens new tab at `/c/<ctx>/` | PASS | From the courseware unit's iframe, as learner3: PII consent OK inside the iframe, `window.open` to `/lti/launch/`, new tab at `/c/1349a5df-…/`, `/api/v1/auth/me/` 200 as learner3. The same launch from the xblock page as learner1 also worked. The first iframe attempt (11:49) stalled at the consent prompt, which was never answered. The Secure-cookie concern in HANDOFF did not block the http launch. |
| 3b. Course space hero shown; learner in exactly their cohort space | BLOCKED | Blocked by step 2: no course space exists. `/c/…` shows "No clubs found" and no hero. |
| 4. Teaching team as officers; event, RSVP, check-in, attendance CSV | BLOCKED | Blocked by step 2: learner3 is LMS course staff but no roster mirror exists, so no officer rights and no course space. |
| 5. Unenrol learner; worker sets membership `REMOVED` | BLOCKED | Blocked by step 2: no memberships were created. |
| 6. Worker down: `engage_doctor` warns "sync worker not running" | PASS (observed) | Before the fix the worker had been exited 18 h. Doctor WARN: oldest due SyncJob waited longer than 2 * sync_interval. Not the planned 1 h stop. |
| 7. Deep linking on an HTTPS Tutor | BLOCKED | `ENABLE_HTTPS=false`. Not attempted. |
| Extra: "Open space" link from course context | BLOCKED | Blocked by step 2. The 404 fix (16b9a91) is covered by e2e (80be22d) only. |
| Extra: in-course recommendations open | BLOCKED | Blocked by step 2. `/api/v1/me/recommendations/` returns `[]` for learner1 and learner3. |
| Extra: `/api/v1/me/course-data/` | PASS (endpoint) | 200 `[]` for learner1 and learner3. Response shape not checked, since there are no rows. |
| Extra: opt-out of recommendations | PASS | Switch off, then `PATCH /api/v1/me/preferences/` 200, then GET `share_course_signals:false`. DB: learner3 False, learner1 unchanged True. Rail disappearance BLOCKED by step 2. |
| Extra: context-narrowed org list (16b9a91) | PASS (list only) | `/api/v1/organizations/?context=<ctx>` 200, count 0 (no clubs linked to this context). |

Bugs (details and repro in the run log, not committed):
- **B1 (critical):** the roster call (`list_course_role_members`) rejects the opaque DOT token
  (401). The worker's own `python-requests` calls get 401 at 11:44:42, 11:46:43 and 11:50:45, two
  per attempt (token refresh and retry). Plan 6.3 says every listed endpoint accepts the opaque token;
  that is wrong for this one. JWT works for the roster but teams rejects JWT, so the adapter needs both token types.
- **B2 (major):** `SyncJob` stores only `error_code`, with no message or status. The worker's failure
  line prints `counters`, so the underlying error is not visible in logs or the DB.
- **B3 (minor):** `engage_doctor` probes `http://lms:8000/` and follows the LMS 301 to
  `apps.local.openedx.io`, which resolves to loopback in the engage container. It reports
  "unreachable". It also reports "job queue healthy" while the only course job loops on `auth_failed`.
- **B4 (operational):** the rendered Tutor env predated the worker patch, so the worker ran the
  prod-style block (`DJANGO_DEBUG=0`, image code without `engage_sync`) and crashed. `tutor config save` fixed it.
- **B5 (build hygiene):** `.dockerignore` omits `.tutor-root` (about 595 MB, including DB data and
  env secrets) and `.venv-tutor`, so they are sent as build context.
- **B6 (environment drift):** the dev engage image `ghcr.io/danyal-faheem/engage:0.1.0` predates
  Stage 6. Runtime code comes from bind mounts that match HEAD; all 102 modules import. Not rebuilt.

Environment changes (no data deleted, no LMS reset): `tutor config save`; `tutor dev do init
--limit=engage`; `tutor dev restart engage`; `tutor dev start -d engage-worker`; one
`engage_sync --once`. LMS: created learner3; enrolled learner3 and admin (audit) in the demo
course; cohort "Acceptance Cohort" (learner1, learner2); learner3 made course staff. Teams not
configured, so team flows were not run. Engage: learner3 user row created on first launch; learner3
opted out of course signals.

**Live tutor dev acceptance, rerun (2026-11-03).** Engage code `783145c` (main; `f9eca59` is docs
only), same stack and demo course as above, plain http (`ENABLE_HTTPS=false`). Run 12:29–13:10 UTC.
Init applied `connectors.0003`; the worker was restarted at 12:33 as process `worker-loop-c2250c18`.

Headline: the auth fix works live (B1 closed). The first sync was manual. Launch jobs, the removal and
the restore ran on the worker. The officer path does not: the staff roster is read from the wrong response key
(B8), so no teaching-team member gets officer rights on a real Open edX. CI cannot see it, because the
fake LMS returns the same wrong shape.

| Flow | Result | Evidence |
|---|---|---|
| 1. Init, restart, worker runs new code | PASS | `connectors.0003` applied. Worker restarted 12:33 on the bind-mounted tree (`worker-loop-c2250c18`). It completed jobs for the course that the old process had failed with `auth_failed` (`ba442f03` 12:45:13, `89d94151` 13:03:49). `error_detail` and the repeated-failure warning come from the new code. No success-path log line is unique to it. |
| 2. `engage_doctor` | PASS | After the sync: 11 pass, 0 warn, 0 fail. The init-job run showed one WARN for the proxy header (F-4). |
| 3. Demo course sync | PASS | `engage_sync --course 1d9bd815…` 12:35:02: `enrollments_total 4`, `added 4`, `groups_synced 1`, `unresolved 0`. The restarted worker never reclaimed the terminal `failed` job. Per `enqueue_due` (not run), `--once` skips the course inside the failure window (F-2). |
| 4a. Counters, no roster PII | PASS, counters partial | Connector rows: ExternalUser 4, Enrollment 4, CourseGroup 1, CourseGroupMembership 2. No `@` in any connector text column. Staff count is 0 against 1 LMS staff role (B8). Usernames are stored by design (6.12). |
| 4b. Course space, cohort space | PASS | learner3: hero shows "Open space", which opens `/c/<ctx>/clubs/space-0c428e9d`. learner1: course and cohort only. learner2 (after sync): cohort and course only. learner3 on the cohort URL: "Club not found". |
| 4c. learner2 first launch | OBSERVED (F-3) | No course or cohort space at first launch (12:48). Spaces appeared after my manual `engage_sync --course` at 12:49:49, not after a launch job. The launch debounce explains the missing job (code and DB). |
| 4d. Teaching team officer rights (learner3) | FAIL | `Enrollment.role` is `learner` for learner3. "Leadership & Officers: 0 active". No officer controls. Root cause B8. |
| 4e. Course event created | PASS, labelled admin | Admin (global staff, `_is_staff` bypass) created "Acceptance Demo Session" as a draft, then published. DB: `published`, `audience=member`, hosted by Engage Demo Course. Not the teaching team. |
| 4f. Learner RSVP | PASS | learner1 `POST …/rsvp/` 200, "1 registered". |
| 4g. Self check-in with PIN | PASS | learner1 `POST …/self-check-in/` 200. DB: Attendance row by learner1, `failed_count 0`. The first event's window was not open yet, and the API returned 400 with the window message. Wrong-PIN path not tested. |
| 4h. Attendance CSV | PASS, endpoint | Admin `GET /api/v1/events/<id>/attendance.csv`: 200 `text/csv` attachment. Columns `display_name,lms_username,registration_status,checked_in_at,voided`, 1 data row. The UI button was not clicked. |
| 5. "Open space" and in-course recommendations | PASS | Rail "Popular with people in your courses" shows Robotics Club, `3+ people`. Click opens `/clubs/robotics` (3 members), no 404. |
| 6. `/api/v1/me/course-data/` with real rows | PASS shape, role wrong | learner3: 200, `[{course_id, title, role:"learner", is_active, synced_at, groups:[]}]`. The role is the B8 symptom. |
| 7. Unenrol in LMS → REMOVED | PASS | Admin unenrolled learner2 in instructor dashboard → Enrollments (no notify option offered). Launch job `89d94151` (queued by OAuth login 13:03:28) succeeded 13:03:49: `enrollments_deactivated 1`. Course and cohort memberships `removed`. The Robotics membership was not touched, as designed. |
| 7b. Re-enrol → restored | PASS | learner2 re-enrolled (Notify Users by Email unchecked). Job `0f128bb9` (OAuth login 13:09:22) succeeded 13:09:51: `enrollments_reactivated 1`. Memberships back to `active`. |
| 8. Deep linking | BLOCKED | Needs HTTPS (`ENABLE_HTTPS=false`). |
| Teams, worker-down warning | NOT RUN | Teams not configured in the LMS. The worker-down check is outside this rerun list. |

Bugs:
- **B8 (major, blocks officer rights on real Open edX):** `OpenEdxConnectorAdapter.iter_enrollments` reads
  `users` or `results` from `POST …/instructor/api/list_course_role_members`. The live response is keyed by
  role name: `{"course_id", "staff": [{"username","email",…}], "count", "num_pages", "current_page"}`,
  with `"instructor": []` for instructors. The staff set is always empty. Repro: `engage_sync --course`
  on the demo course. learner3 is `learner` and the staff roster is 0, while the LMS has
  `CourseAccessRole(learner3, staff)`. `service/src/engage/fake_lms/openedx.py:433` returns `{"users": …}`
  and defaults `staff` to empty, so CI never sees a staff member. Fix: read `data[rolename]`, keep
  `users` and `results` as fallbacks, make the fake return the real shape with a staff member, and add a
  regression test.
- **B7 (minor):** the worker container stays `unhealthy`. The engage image `HEALTHCHECK` probes
  `127.0.0.1:8000/healthz`, but the worker runs `engage_sync --loop` and serves no HTTP. Fix: set the
  worker's healthcheck in the plugin patch.
- **F-2 (ops, per `enqueue_due`, not run):** after a terminal failure, `--once` skips the course until
  `sync_interval` passes. `--course` is the only manual trigger. Document it or change `--once`.
- **F-3 (UX):** the launch path only enqueues when the course has not synced in 15 minutes (`note_launch`),
  and the account-link path (5 minutes) runs only on OAuth login. A first launch inside the window shows no
  spaces. In this run they appeared only after a manual sync (12:49:49).
- **F-4 (minor):** the init-job doctor warns that `SECURE_PROXY_SSL_HEADER` is unset. `ENGAGE_TRUST_PROXY`
  is set only in the local compose layer, which the dev init job does not use. Runtime containers have it.
- **F-5 (observability):** `unresolved_users` stays 0 for an LMS enrollment whose user has no local Engage
  account yet (learner2 before its first login). The member is skipped silently.
- Confirmed fixed: B1 (`auth_failed`) and B3 (the doctor reports the 301 as reachable).
  `error_detail` is written on failure. The old demo job is empty because it predates migration 0003.

Environment changes (no data deleted, no flush, no LMS reset):
- `tutor dev do init --limit=engage` at about 12:30. `tutor dev restart engage engage-worker` at 12:33.
- Manual `engage_sync --course` at 12:35:02 and 12:49:49 (operator triggers, separate from worker runs).
- Engage data: two members-only events created by admin in Engage Demo Course, "Acceptance Demo
  Session" (2026-11-04 18:00–20:00 GMT+4, published) and "Acceptance Check-in Session" (2026-11-03
  17:00–19:00 GMT+4, published). learner1 RSVP'd to both and checked in to the second. learner2 joined
  Robotics Club. Event PINs were redacted from the browser snapshot files.
- LMS: learner2 unenrolled at about 12:57 (no notify option offered) and re-enrolled at about 13:04 (notify unchecked). Final state: all four
  enrolled and active. The cohort row stays in the LMS, which is normal Open edX behaviour.

Open: the teaching-team officer flows (4d and the teaching-team event checks) are blocked by B8. The
18:00 event opens check-in at 2026-11-04 17:30 GMT+4, and that check-in was not run. Deep linking needs HTTPS.

**Live tutor dev acceptance, officer recheck (2026-11-03).** Engage `664431d` (main, clean tree at start), same stack and demo course as the runs above: Tutor 22.0.2 (Verawood), plain http (`ENABLE_HTTPS=false`), `course-v1:Engage+ENG101+Demo`, Engage at `engage.local.openedx.io:8010`, LMS at `local.openedx.io:8000`. Run 13:57–14:17 UTC. Test accounts: learner1, learner3 (LMS course staff) and learner4 (new, enrolled in the demo course). Raw evidence (doctor output, DB dumps, worker health log, screenshots) is in the run scratchpad, not committed.

Headline: the B8 officer fix works on real Open edX data. Teaching staff become `teaching_staff` enrolments and officers, and the roster reads under the role key. The worker is `healthy` with a live heartbeat (B7). A learner with no membership gets their space from the launch-triggered sync, with no manual sync (F-3). The officer flow, PIN check-in, attendance CSV and roster visibility all pass on real data. The sync counters still have no staff figure (O1). Not run: teams, HTTPS deep linking, worker-stop warning, program and discovery failure paths.

| Check | Result | Evidence |
|---|---|---|
| 1. Worker healthy, heartbeat updates | PASS | `tutor_dev-engage-worker-1` is `healthy` from about 14:00. Its healthcheck is the heartbeat probe (`/tmp/engage-worker-heartbeat`, threshold 2130 s), not `:8000`. 24 samples 14:01–14:07 UTC, all `healthy`. The heartbeat mtime advanced about every 30 s. |
| 2. `engage_doctor`, no proxy WARN | PASS | Runtime (`docker exec tutor_dev-engage-1 python service/manage.py engage_doctor`): 13 pass, 0 warn, 0 fail, including `SECURE_PROXY_SSL_HEADER is configured.` Init job (`tutor dev do init`, 14:00:21–14:00:45, exit 0): 13/0/0. |
| 3. `engage_sync --course` succeeds, counters | PASS (no staff counter) | 14:03:19 UTC, `course-v1:Engage+ENG101+Demo` synced: `enrollments_total 5, enrollments_added 1, enrollments_updated 1, groups_synced 1, unresolved_users 0, pending_accounts 1`. The counters have no staff key. Staff was read from the DB: 1 `teaching_staff` enrolment. |
| 4. learner3 role and officer | PASS | `Enrollment.role` = `teaching_staff` (was `learner` in the rerun). Course-space `Membership` = `officer`. `/api/v1/me/course-data/` as learner3: 200, `role: "teaching_staff"`. UI: "Officer Access" badge and "Leadership & Officers: learner3, Officer". |
| 5. Officer flow as learner3 | PASS | Officer controls in the course space: Create event, Attendance table, Member Roster (Active 4, Removed 0, Remove controls). Event `3e9c99bc-…` "Acceptance Officer Recheck Session" created as a draft 14:09:26 and published 14:09:40 (200). Members only, 18:20–20:00 GST. The `Event` row stores no creator, so the DB cannot name its author. The create POST came from the session signed in as learner3, which was the only session showing the Create event control (learner1's course space did not). learner1 RSVP 200 (14:10:19, "1 registered"). Check-in with a wrong PIN: UI "Invalid check-in PIN.", API 400 (14:11:33). Correct PIN: API 200 (14:11:45). DB: registration active and checked in, `CheckInAttempt.failed_count` 1. Attendance CSV: "View Full Roster", then "Download attendance (CSV)": API 200, 137 bytes, header `display_name,lms_username,registration_status,checked_in_at,voided`, 1 data row. The PIN is redacted in the snapshots. |
| 6. learner1 cannot see the roster; learner3 can | PASS | learner1: `GET /api/v1/organizations/<space>/members/` returns 403 with "Only managers can see this course space's roster." The course-space UI shows no Member Roster, Leadership, Officer Access, Create event or Attendance section. learner3: 200 and the roster is shown. |
| 7. F-3, sync on launch without a manual sync | PASS | See the F-3 detail below. |

F-3 detail:
- learner4 was created with `tutor dev do createuser` and enrolled in the demo course with the LMS `enroll_user_in_course` command (audit mode) at 14:02 UTC.
- The sync at 14:03:21 UTC mirrored learner4 with no Engage account: `pending_accounts 1`.
- learner4 signed in to Engage through the LMS at 14:04:05. The ExternalUser was linked and no job was queued. The only SyncJob since the manual run was that run.
- The LTI launch of the course at 14:06:42 (`POST /lti/launch/` 200) queued `launch` SyncJob `51926930` at 14:06:42.666. The sync had finished at 14:03:21.175, so the job came 3 min 21 s after it. The 15-minute staleness rule cannot fire. The OAuth callbacks at 14:04:04 and 14:06:42 are inside the 5-minute login debounce too: the 14:04:04 login was 43 s after the sync, so the login path could not queue a job either. Only the no-membership check (664431d) could have fired.
- The worker claimed the job at 14:07:08 and succeeded at 14:07:09 (`pending_accounts 0`). learner4's course-space `Membership` was created at 14:07:09.288 as `member`. No manual sync ran after 14:03:21.

Bug status:

| Item | Status | Notes |
|---|---|---|
| B7 worker healthcheck | CLOSED | Live, check 1. |
| B8 staff read as officers | CLOSED | Live, checks 3 to 6. |
| F-3 launch sync without membership | CLOSED | Live, check 7. |
| F-4 proxy WARN in dev | CLOSED for "no WARN" | Init and runtime are both configured. The init job now gets `ENGAGE_TRUST_PROXY=1` from `local-docker-compose-jobs-services`, which changed in this range. That is why the warning is gone. The unset-header suppression (6d3c4b8, DEBUG on plain http) was not exercised, because the header is set. |
| F-5 pending_accounts | CLOSED | learner4 was counted as pending (1) at the sync and dropped to 0 after login and launch. `unresolved_users` stayed 0. |

Observations, not blocking and not fixed:
- O1. The sync counters have no staff count, so "counters include staff >= 1" cannot be checked from them. Adding a `teaching_staff` count would make a live check possible.
- O2. In dev, each RSVP notification fails with `ConnectionRefusedError` (`EMAIL_HOST` defaults to localhost:25, and the stack has no SMTP reachable). The full traceback is logged, and the log includes the recipient address (learner1's address). The RSVP still returns 200. This is an environment gap and a minor PII-in-logs point (6.12). *(Note: subsequently addressed in Phase B3/B5 via the durable `OutboundEmail` outbox drained by `engage_worker` and `SensitiveDataFilter` log scrubbing.)*
- O3. A bare Engage login with no LTI launch, opened at `/c/<ctx>/clubs/<space>`, shows "Club not found". The same URL works after a launch, which suggests the context grant is by design. I did not check the design doc.
- O4. The roster shows Active (4) while 5 are enrolled. learner3, the officer, appears under Leadership and not in the roster list. This looks consistent.
- O5. `Event` has no creator or host user field, and the only `created_by` in the events app is on `ContextEvent`, which is a discovery link. The DB therefore cannot say who authored an event, including officer-created ones. Authorship is not recorded. *(Historical Stage 6 note: `Event.creator` was subsequently added.)*

Environment changes (no data deleted, no LMS reset):
- `tutor config save` at 13:57 UTC. `tutor dev start -d engage engage-worker` recreated `tutor_dev-engage-1` and `tutor_dev-engage-worker-1` at about 13:58 UTC.
- `tutor dev do init --limit=engage` at 14:00. No migrations. Expired rows were purged (27: PendingLaunch 8, OIDCLoginAttempt 8, OAuthAttempt 2, LaunchGrant 9).
- LMS: learner4 created (`learner4@example.com`, the shared test password as for learner1 to learner3) and enrolled in the demo course in audit mode at 14:02 UTC.
- Engage: manual `engage_sync --course` at 14:03:19 UTC. Event "Acceptance Officer Recheck Session" created and published. learner1 RSVP and check-in. Launch and login SyncJobs, including `51926930`.
- Repo: no code changes. `.playwright-mcp/` is git-ignored. One snapshot held the PIN and is redacted. This session's artifacts were moved to the scratchpad.
- Secrets: one early `config.yml` dump printed the local JWT RSA private key body and other values into this session's output. Nothing was written to a file. Rotate the JWT key and the Engage and connector secrets if that transcript is shared.

Not run: the wrong-PIN lockout (only one failure), the worker-stop doctor WARN, teams, HTTPS deep linking, program and discovery failure handling (25eb2b5, f620230), and the check-in of the 18:00 event.

### 6.16 Stage 6 acceptance

- All 6.x tests pass on SQLite and PostgreSQL. `make qa` and CI are green, including the
  `upgrade` job (6.0) and the three-browser e2e.
- Query-count tests prove constant queries for sync, reconcile, recommendations and CSV
  export. Concurrency tests (job claim, reconcile vs leave) pass 10/10 on PostgreSQL.
- The `tutor dev` run 1–6 and the HTTPS Deep Linking run 7 pass and are recorded here with
  dates and versions (Tutor, Open edX release, lti_consumer, Engage commit).
- The DB inspection shows no LMS tokens, roster emails or names, raw JWTs or private keys
  outside `ToolKey`.
- README updated: connector setup, worker, HTTPS requirement for Deep Linking, privacy notes,
  deletion commands, and the global-staff credential warning.
- impeccable `critique` and `audit` findings for the new screens are fixed or dispositioned.
  axe clean on the new screens.
- Sonnet 5.5 review of the stage diff plus test evidence. Findings verified, fixed or
  recorded before the stage is marked DONE.

**Risks (stage 6):**
- **The connector needs global staff on Open edX.** The credential is powerful. It is
  mitigated, not eliminated (6.6). An upstream course-scoped read role would fix it.
- **Username-keyed rosters.** Open edX rosters return usernames. Renames and retirement are
  handled by re-resolving ids and skipping unresolved users, but a username reused after
  retirement could briefly map wrongly until the next resolve. Mitigation: re-resolve
  usernames whose `ExternalUser` has not been seen for > `sync_interval`.
- **Deep Linking requires an HTTPS LMS** (`SameSite=None` cookies on Open edX's response
  endpoint). Plain-http installs cannot use it.
- **Freshness** is minutes to hours without 6.14. Launch-time refresh hides most of it for
  active users.
- **Large courses** (MOOC scale) can exceed `ENGAGE_SYNC_MAX_ENROLLMENTS`. Such courses fail
  loudly rather than syncing partially. Operators can raise the cap.
- **Instructor authority** in course spaces is new authority. It is scoped, can be turned off,
  and is documented. Reviewers should check that no path lets it reach clubs.
- **Tool private key in the DB** makes database backups sensitive.
- **`create_dot_application` logs the client secret at INFO.** Tutor init logs therefore contain
  the connector secret. Document this and rotate the secret if the logs are shared.
- **PyLTI1p3 is unmaintained** (last release 2.0.0, 2022-11-20). Engage still uses it for inbound
  launch validation. New code (Deep Linking, Dynamic Registration) avoids it. Replacing it with
  PyJWT-based validation is a candidate follow-up, not part of this stage.

---

## Stage 7 — Moodle — PARTIAL (updated 2026-11-22)

**Stage 7 status (2026-11-22): PARTIAL.** Code, full `local_engage` PHPMD refactoring (all 34 PHP files below complexity/boolean-flag limits), and live Moodle 4.5 + Moodle 5.3 acceptance flows (including out-of-course invisibility, `"Back to course"`, per-event `.ics`, and direct SSO no-duplicate binding) verified; CI / HTTPS Deep Linking / v0.1.0 gates remain open.
- **Done:** steps 7.0–7.4, 7.6–7.8, and 7.10 connect wizard.
- **Not implemented:** 7.5 (optional Moodle change nudges).
- **7.9 & 7.10 Live Moodle 4.5 & Moodle 5.3 verification (`make moodle-dev`, PHP 8.3.36, 2026-11-22):**
  - Refactored remaining PHPMD items in `pusher.php` (split `interpret` into `connected_result` / `error_result`), `connect_page.php` (extracted `actions_for_state`, replaced `bool $primary` with `string $buttonclass`), and `provisioner.php` (`adopt_existing_user` delegates missing/marked users to `ensure_user`); verified `php -l` (`php:8.3-cli`) and PHPMD metric checks pass with `0` flagged files across all 34 PHP files (`WMC < 50`, `CC < 10`, `<= 10` public methods, zero boolean params).
  - Ran PHP 8.3 CLI smoke tests (`error_reporting=32767`) across `connect_wizard`, `connect_page`, `pusher`, `push_result`, `provisioner`, `engage_config`, `lti_tool_manager`, `oauth_client_manager`, and `hook_callbacks` inside both `engage-moodle-dev-405-webserver-1` and `engage-moodle-dev-503-webserver-1` (`exit 0`, zero errors/warnings).
  - **Moodle 4.5 (`MOODLE_405_STABLE`, `http://localhost:8120`):** live wizard **Rotate credentials** replaced token `14 -> 15` with post-rotation `engage_sync --once` succeeding; `student1` LTI 1.3 launch populated `contexts[0].return_url` and rendered the visible `"Back to course"` link in `CourseBar`; `SiteGroupAdmin` cohort toggle (`Ops Test Cohort`) verified in prior live run (`2026-11-21`); `teacher1` created & published a `member`-only course-space event -> `student1` downloaded `/api/v1/events/<id>/calendar.ics` (`200`, `text/calendar`), RSVPed, and self-checked in with 6-digit PIN (`"You're checked in."`); out-of-course learner `outsider1` (enrolled only in `OTHER101`) signed in via Moodle OAuth2 and received `listStatus=200` (`ids=[]`), `detailStatus=404`, `icsStatus=404` (`7.9` step 4 complete); Apache logs clean (`0` `local_engage` PHP errors) and `0` 5xx in `server.log`.
  - **Moodle 5.3 (`MOODLE_503_STABLE`, `http://localhost:8121`, `local_oauth2 5.3.0`):** full wizard Connect -> `"waiting for approval"` -> Check again -> `"Connected."` and **Rotate credentials** (`4 -> 5` + post-rotation `engage_sync --once`); `student1` LTI 1.3 launch + `return_url` `"Back to course"` link + direct `"Sign in with Moodle"` after logout kept `accounts_user=2` and `identity_provideraccount=1` with zero duplicates; `teacher1` LTI sync promoted officer -> created & published `member`-only event -> `student1` `.ics` (`200`), RSVP, and 6-digit PIN self-check-in, while `outsider1` received `404` on `/api/v1/events/<id>/` and `/calendar.ics`; verified Fernet `gAAAAA...` ciphertexts in `.moodle-dev/503/engage/db.sqlite3`, zero plaintext secrets in logs, and clean Apache PHP logs.
- **7.9 still open:** Step 6 (Deep Linking on an HTTPS Moodle); CI `moodle-plugin-ci` (`phpmd`, `phpcs`, `phpdoc`, `phpunit`, `behat`); nightly `.github/workflows/moodle-e2e.yml` two-in-a-row pass; Firefox E2E outside macOS Seatbelt sandbox / in CI; Stage 5.5 clean-VM / `v0.1.0` gates.
- **Opus review of `5bc63c7..dca240d` (2026-11-04) — Findings 1–8 FIXED (2026-11-20), 9–10 deferred:**
  - **Fixed (1–8, plus follow-up review hardening):**
    1. `_apply_provider` refuses cross-site or conflicting provider overwrites (`connector_conflict`), invite-bound providers are checked against `issuer` pre-POST and under row lock, and `approve_confirmation.html` displays `login_provider.base_url` plus mismatch warnings.
    2. `SiteGroupAdmin.save_model` (and `CourseAdmin`) pass the pre-save database copy to the service layer so cohort tracking saves cleanly.
    3. `approve_registration(..., supersede_same_issuer=True)` disables older same-issuer registrations (prioritizing active/recent registrations over UUID order) and migrates compatible `login_provider`, `Connector`, and non-conflicting `LTIIdentity` rows; admin confirmation renders same-issuer previews and a supersede checkbox.
    4. Pushed and dynamic Moodle `ConnectorHttpClient` and `MoodleOAuthAdapter` requests route through `http_guard.guarded_request`, while staff-configured `trusted_internal_jwks_url` bypasses SSRF blocking with bounded `allow_redirects=False` fetches.
    5. Exact normalized site URL matching (`normalize_site_url` / `url_is_under_site`, rejecting `..` and `%2f` traversal) enforced across `platform_connect`, `registration`, and `Connector.clean()`.
    6. Fixed time-bucketed rate limiting in `platform_connect` using hashed trusted-proxy client IP (`_client_address` rightmost `X-Forwarded-For` when `SECURE_PROXY_SSL_HEADER` is set), `FileBasedCache` (`<tempdir>/engage-cache-<uid>` or `ENGAGE_CACHE_DIR`) outside `DEBUG`, and 300 s platform JWKS caching.
    7. `local_engage` `connect_wizard` promotes and revokes tokens safely around push success.
    8. `@sensitive_variables` applied to `platform_connect_view`, `handle_push`, and `_parse_credentials`.
  - **Intentionally deferred (9–10):**
    9. Invite and framed-picker tokens remain in URL paths (mitigated by `README.md` reverse-proxy access-log exclusion/redaction guidance).
    10. Unverified Moodle email on newly created Engage users (accepted; no account takeover).
- **Targeted 2026-11-04 PHPMD items in `local_engage` — REFACTORED (2026-11-21):**
  - `engage_config.php`: split `normalise_origin` and `validate_invite_url` into private helpers preserving exact validation order and error returns; expanded `engage_config_test.php`.
  - `hook_callbacks.php`: dropped unused `$hook` parameter from `before_footer(): void`; updated `hook_callbacks_test.php`.
  - Split `provisioner.php` into `provisioner.php`, `lti_tool_manager.php`, and `oauth_client_manager.php` (`WMC <= 50`, per-method `CC < 10`, `<= 10` public methods, zero boolean-flag arguments); updated `connect_wizard.php` (`WMC <= 50`, `CC < 10`) and `cli/finalize_registration.php`.
  - Split `provisioner_test.php` and `connect_wizard_test.php` (added `lti_tool_manager_test.php`, `oauth_client_manager_test.php`, `connect_wizard_rotation_test.php`; each `<= 10` public methods).
  - **Checks & remaining CI items:** `php -l` (`php:8.3-cli`) and static PHPMD metric checks pass across all 34 PHP files (`0` flagged; `WMC < 50`, `CC < 10`, `<= 10` public methods, zero boolean parameters) on the completed refactor (with `pusher_test.php` formatting tightened for clean diff/phpcs). Running `moodle-plugin-ci` (`phpmd`, `phpcs`, `phpdoc`, `phpunit`, where `local_oauth2` is not installed in CI and `vendor/bin/phpunit` is absent in the `moodle-dev` shallow clone) remains open in CI.

**Goal:** a Moodle site can be connected to Engage with no hand-copied keys or URLs. A Moodle
user can log in to Engage with their Moodle account and launch from a Moodle course into a new
tab as the same Engage user. Moodle courses, enrolments, groups and selected site cohorts feed
the stage 6 course-aware features. Three deliverables make this possible:
1. **LTI Advantage Dynamic Registration** on the tool side. It is generic, so it also gives
   Canvas and Brightspace one-URL setup.
2. **`local_engage`**, a GPL-3.0-or-later Moodle companion plugin. It provides the
   registration helper, a navigation link, connector provisioning, and the pairing with an
   OAuth2/OIDC provider, so Moodle users leave the LTI-only fallback (decision 7).
3. **A Moodle connector adapter** behind the stage 6 interface.

**Out of scope:**
- Canvas and Brightspace connectors. Dynamic Registration with them is a free side effect,
  not an acceptance gate.
- Moodle as an LTI *tool*.
- AGS/NRPS (R3).
- Moodle Workplace programs.
- Publishing `local_engage` to the Moodle Marketplace (optional, after acceptance).
- Building our own OAuth server in PHP (see 7.3, decision recorded).

**Prerequisites and gates:**
- Stage 6 is DONE. Stage 7 reuses its connector interface, mirror models, sync worker,
  `ToolKey` and `/lti/jwks/` (6.10). Dynamic Registration cannot advertise a `jwks_uri`
  without them.
- The stage 5 gates and `v0.1.0` are still closed and tagged. All migrations preserve data,
  and the 6.0 upgrade job stays green.
- Read-only spike (7.0) is complete, with the "unverified" items below resolved.

**How this stage keeps the settled decisions:**

| Decision | How stage 7 respects it |
|---|---|
| 2. One institution per install | Dynamic Registration is **invite-only**: each registration needs a single-use, staff-minted invite. Every new registration starts `enabled=False` until staff approve it. An open self-registration endpoint would let anyone attach an LMS to the institution's install. |
| 5/6. "Log in with your LMS"; launches bind to the OAuth user | New `LoginProvider.kind="moodle"` against the `local_oauth2` OIDC endpoints. The Moodle LTI `sub` is `$USER->id`. The OIDC `sub` from `local_oauth2` is also the Moodle user id, and web-service rosters carry the same `id`. So one id namespace covers login, launch and roster. Linking still goes only through `ProviderAccount` or `LTIIdentity`. There is no email linking. |
| 7. LTI-only fallback | Moodle sites without `local_oauth2` keep working as today, with launch-only users. Once a provider is paired, 2.4 adoption applies unchanged. Connector rows can link to LTI-only users through `LTIIdentity(registration, subject = external_user_id)` (7.4), because the subject *is* the Moodle user id on that registration. |
| 8. New-tab launch | The tool configuration sent at registration asks for window placement where the platform supports it. Operators are still told to set "Launch container: New window". The framed deep-linking case is handled in 7.6. |
| 11. Staff authority is manual | Unchanged. The Moodle role → `teaching_staff` mapping drives course-space officer status only, as in 6.7. |

### Verified platform facts (Moodle, 1EdTech, Canvas)

Verified 2026-11-02 from source on `github.com/moodle/moodle` (stable branches
`MOODLE_405_STABLE` … `MOODLE_503_STABLE`; `main` is `6.0dev`) and from the specs.

| Fact | Source |
|---|---|
| Current branches: 4.5.15+ (`MOODLE_405_STABLE`, LTS, security support to 4 Oct 2027), 5.0.11 (end of life 5 Oct 2026), 5.1.8+ (security only, to 19 Apr 2027), 5.2.4+ (general support to 19 Apr 2027), and **5.3 LTS** (released 5 Oct 2026; security support to 1 Oct 2029). PHP: 4.5 needs 8.1–8.3; 5.2 and 5.3 need 8.3–8.4. Since 5.1 the code root moved to `public/` (`MOODLE_500_STABLE/mod/lti/version.php` exists, while 5.1 has `public/mod/lti/version.php`). | `version.php` on each branch, e.g. [5.3](https://github.com/moodle/moodle/blob/MOODLE_503_STABLE/public/version.php), [4.5](https://github.com/moodle/moodle/blob/MOODLE_405_STABLE/version.php); [release calendar](https://moodledev.io/general/releases); [5.3 PHP](https://docs.moodle.org/503/en/PHP); [5.1 upgrade notes](https://docs.moodle.org/501/en/Upgrade) |
| Moodle (`mod_lti`) supports LTI 1.3 Dynamic Registration **since 3.10**. `startltiadvregistration.php` appends `openid_configuration` and `registration_token` and requires `moodle/site:config`. `openid-configuration.php` sets `issuer = $CFG->wwwroot` and `product_family_code = 'moodle'`. The registration response includes `deployment_id = strval($typeid)` inside `lti-tool-configuration`. | [MDL-67301](https://moodle.atlassian.net/browse/MDL-67301) (fixVersion 3.10), [startltiadvregistration.php](https://github.com/moodle/moodle/blob/MOODLE_405_STABLE/mod/lti/startltiadvregistration.php), [openid-configuration.php](https://github.com/moodle/moodle/blob/MOODLE_405_STABLE/mod/lti/openid-configuration.php), [registration_helper.php](https://github.com/moodle/moodle/blob/MOODLE_405_STABLE/mod/lti/classes/local/ltiopenid/registration_helper.php) |
| Moodle LTI 1.3 claims: `user_id` → `sub` from `$USER->id`; `context_id` = `$course->id`; `ContentItemSelectionRequest` maps to `LtiDeepLinkingRequest`. | [mod/lti/locallib.php](https://github.com/moodle/moodle/blob/MOODLE_405_STABLE/mod/lti/locallib.php) |
| These web-service functions exist in `lib/db/services.php` on 4.5 and `main`: `core_course_get_courses`, `core_course_get_courses_by_field`, `core_enrol_get_enrolled_users`, `core_enrol_get_users_courses`, `core_group_get_course_groups`, `core_group_get_course_groupings`, `core_group_get_group_members`, `core_group_get_groupings`, `core_cohort_get_cohorts`, `core_cohort_search_cohorts`, `core_cohort_get_cohort_members`, `core_user_get_users_by_field`. `core_enrol_get_enrolled_users` accepts options `withcapability`, `groupid`, `onlyactive`, `userfields`, `limitfrom`, `limitnumber`, and returns `id`, `username`, `groups`, `roles`, …. Its code checks `moodle/site:accessallgroups`, `moodle/course:enrolreview` and `moodle/role:review` at course context, depending on options. | [lib/db/services.php (main)](https://github.com/moodle/moodle/blob/main/public/lib/db/services.php), [(4.5)](https://github.com/moodle/moodle/blob/MOODLE_405_STABLE/lib/db/services.php), [enrol/externallib.php](https://github.com/moodle/moodle/blob/main/public/enrol/externallib.php) |
| Declared capabilities in `services.php`: `core_group_get_course_groups` / `core_group_get_group_members` → `moodle/course:managegroups`; `core_cohort_*` → `moodle/cohort:view`; `core_course_get_courses` → `moodle/course:view, moodle/course:update, moodle/course:viewhiddencourses`. | same `services.php` |
| Token API: `\core_external\util::generate_token(int $tokentype, stdClass $service, int $userid, context $context, int $validuntil = 0, string $iprestriction = '', string $name = '')`. | [lib/external/classes/util.php](https://github.com/moodle/moodle/blob/MOODLE_405_STABLE/lib/external/classes/util.php) |
| Hooks API: `\core\hook\navigation\primary_extend` exists on 4.5. Events exist: `\core\event\user_enrolment_created`, `user_enrolment_deleted`, `group_member_added`, `group_member_removed`, `cohort_member_added`, `cohort_member_removed`, `role_assigned`. | [primary_extend.php](https://github.com/moodle/moodle/blob/MOODLE_405_STABLE/lib/classes/hook/navigation/primary_extend.php), [lib/classes/event/](https://github.com/moodle/moodle/tree/MOODLE_405_STABLE/lib/classes/event) |
| Plugin licensing: "All files that implement the interface between the Moodle core and the plugin must be licensed under GNU GPL v3 (or later)." The Privacy API is required for plugins that integrate with an external system. | [Plugin contribution checklist](https://moodledev.io/general/community/plugincontribution/checklist) |
| **Moodle 5.3 core** adds OAuth 2 clients for its *new REST API*: Authorization Code (PKCE optional for confidential clients, required for public ones) and Client credentials (the client "acts as the main site administrator, limited only by the client's scopes"). Its docs mention **no OpenID Connect, `id_token` or userinfo**, and "only a few parts of Moodle are available through the REST API". Moodle 4.5 core has no OAuth provider. | [OAuth 2 clients (5.3)](https://docs.moodle.org/503/en/OAuth_2_clients), [REST API tokens (5.3)](https://docs.moodle.org/503/en/REST_API_tokens), [5.3 new features](https://docs.moodle.org/503/en/New_Features) |
| The third-party **`local_oauth2`** ("OAuth2 Server"): maintained by Enovation; last release 20 Oct 2026 (the 5.3 branch is `release = '5.3.0'`, the 4.5 branch is `4.5.8`); branches `MOODLE_405_STABLE` … `MOODLE_503_STABLE`; supports Moodle 4.5–5.3; Authorization Code with **PKCE S256**; `openid` scope with `/local/oauth2/userinfo.php` returning `sub` = Moodle user id, plus `preferred_username`, `name`, `email` by scope; ships `openid_configuration.php` and `jwks.php`; built on `bshaffer/oauth2-server-php` (last upstream push 2025-03-28). | [Marketplace page](https://marketplace.moodle.com/plugins/local_oauth2), [enovation/moodle-local_oauth2](https://github.com/enovation/moodle-local_oauth2) (README, `version.php`, branches), [bshaffer/oauth2-server-php](https://github.com/bshaffer/oauth2-server-php) |
| Dynamic Registration spec: initiation parameters `openid_configuration` (required) and `registration_token` (optional, short-lived, single use). The tool POSTs JSON to `registration_endpoint` with `Authorization: Bearer <registration_token>`. Required tool fields: `application_type: "web"`, `grant_types` ⊇ {`client_credentials`, `implicit`}, `response_types` ⊇ {`id_token`}, `redirect_uris`, `initiate_login_uri`, `client_name`, `jwks_uri`, `token_endpoint_auth_method: "private_key_jwt"`, `scope`, and `https://purl.imsglobal.org/spec/lti-tool-configuration` {`domain`, `target_link_uri`, `claims`, `messages`}. The platform returns `client_id`; `deployment_id` is optional. The tool closes with `(window.opener \|\| window.parent).postMessage({subject: 'org.imsglobal.lti.close'}, '*')`. The tool "must validate the OpenId Configuration URL … and reject the registration request if the validation fails" (§3.5.1). The §3.4 wording is garbled; the examples imply that scheme, host and port must equal the issuer's. | [LTI DR 1.0](https://www.imsglobal.org/spec/lti-dr/v1p0) §2.1–3.7 |
| Other platforms: Canvas supports Dynamic Registration ("with two parameters added, openid_configuration, and registration_token"). Brightspace supports it and disables the new registration by default ([D2L KB 23662](https://community.d2l.com/brightspace/kb/articles/23662), reported by the research pass, URL slug unverified). Sakai support is unverified — confirm before relying on it. **Open edX `xblock-lti-consumer` does not** (no DR code in master), so Open edX keeps the Tutor-provisioned registration. | [Canvas registration](https://developerdocs.instructure.com/services/canvas/external-tools/lti/file.registration), [D2L KB 23730](https://community.d2l.com/brightspace/kb/articles/23730-about-lti-1-3-launch-and-authentication), [xblock-lti-consumer README](https://github.com/openedx/xblock-lti-consumer/blob/master/README.rst) |
| PyLTI1p3 has no Dynamic Registration support (no DR code in 2.0.0, its last release, 2022-11-20). | [pylti1.3](https://github.com/dmitry-viskov/pylti1.3), [PyPI JSON](https://pypi.org/pypi/pylti1p3/json) |
| Dev/CI tooling: moodle-docker (`MOODLE_DOCKER_WWWROOT`, `MOODLE_DOCKER_DB=pgsql`, `bin/moodle-docker-compose up -d`, `admin/cli/install_database.php --agree-license …`); `moodle-plugin-ci` latest release 4.5.11 (2026-08-07). | [moodle-docker README](https://github.com/moodlehq/moodle-docker), [moodle-plugin-ci releases](https://github.com/moodlehq/moodle-plugin-ci/releases) |

**Unverified items: resolved by the 7.0 spike (2026-11-03, Moodle 4.5.15+ and 5.3+ on
moodle-docker, PostgreSQL).** Every answer, with its evidence level and the design decision taken,
is recorded in `moodle-plugin/local_engage/README.md`; scrubbed samples are in
`service/tests/fixtures/moodle/`. Headlines that change the plan below:
- "Select content" runs in a **framed modal** on both versions, so 7.6 is needed.
- A dynamically registered tool lands **pending** and must be activated, with launch container 3
  (embed) and `coursevisible=1`; `local_engage` sets container 4 and `coursevisible=2`.
- `core_enrol_get_enrolled_users` returns more than `userfields` (always `fullname`) and drops
  `username` without `moodle/user:viewalldetails`; missing capabilities fail silently.
- `core_group_get_course_groups`/`_members` require `moodle/course:managegroups`; Engage derives
  groups from the `groups` field of roster rows instead, keeping the role read-only.
- `local_oauth2` returns an `id_token`, has no client-creation API and no LICENSE file.
- Moodle 5.3 core REST cannot replace `local_oauth2` or the web services.

### Step overview

| Step | Title | Size | Planned commits |
|---|---|---|---|
| 7.0 | Spike against moodle-docker 4.5 and 5.3 | S | `docs: record moodle integration findings` |
| 7.1 | Dynamic Registration, tool side | L | `feat: add lti registration invites`, `feat: implement lti dynamic registration`, `feat: approve dynamic registrations in admin` |
| 7.2 | Moodle login provider adapter | M | `feat: add moodle oidc login adapter` |
| 7.3 | `local_engage` companion plugin | L | `feat: scaffold local_engage moodle plugin`, `feat: provision engage connector from moodle cli`, `feat: add engage navigation link`, `feat: add moodle privacy provider` |
| 7.4 | Moodle connector adapter | L | `feat: add moodle connector adapter`, `feat: add site groups mirror for moodle cohorts`, `feat: link moodle roster rows to lti identities` |
| 7.5 | Optional: Moodle change nudges | S | `feat: send sync nudges from moodle events` |
| 7.6 | Deep Linking on Moodle (framed case) | M | `feat: support framed deep link picker` (only if 7.0 confirms framing) |
| 7.7 | Packaging, CI and install docs | M | `ci: test local_engage with moodle-plugin-ci`, `ci: run moodle e2e nightly`, `docs: add moodle install guide` |
| 7.8 | Frontend | S | `feat: show moodle provider on login`, `feat: show cohort spaces` |
| 7.9 | Real Moodle acceptance and review | M | — |
| 7.10 | Moodle connect wizard (owner decision 2026-11-04: encrypted secrets in the database) | L | see 7.10 |

### 7.0 Spike (S)

Start moodle-docker with Moodle 4.5 (LTS) and 5.3 on PostgreSQL. Install `local_oauth2` from
its matching branch, manually register Engage through Moodle's own LTI Advantage URL flow, and
answer every "unverified" item above with recorded evidence. Store response samples with
personal data stripped, the deep-linking framing behaviour (screenshot), and the pending/active
state. Put the results in the `connectors/adapters/moodle.py` and `identity/adapters/moodle.py`
module docstrings, and in `moodle-plugin/local_engage/README.md`. No product code.

### 7.1 LTI Advantage Dynamic Registration — tool side (L)

Generic. Nothing in it is Moodle-specific except the tests.

**Models** (all additive, with defaults):

```
lti.RegistrationInvite
  id                UUID pk
  token_hash        CharField(64, unique)            # sha256 of a 256-bit token
  created_by        FK accounts.User (PROTECT)       # campus staff only
  note              CharField(200, blank)            # "Moodle production"
  login_provider    FK identity.LoginProvider (null, PROTECT)   # pair on approval (optional)
  expires_at        DateTimeField                    # now + 24 h
  consumed_at       DateTimeField(null)
  registration      FK lti.LTIRegistration (null, SET_NULL)    # result

lti.LTIRegistration (new fields)
  source            CharField(choices=["manual","dynamic"], default "manual")
  platform_family   CharField(64, blank)             # product_family_code, e.g. "moodle"
  platform_version  CharField(64, blank)
  registration_client_uri  URLField(1000, blank)     # if the platform returned one
  # enabled already exists; dynamic registrations are created enabled=False
```

`registration_access_token` is **not** stored. Engage never updates a registration through
RFC 7592; a re-registration creates a new one.

**Endpoint:** `GET /lti/register/<invite-token>/?openid_configuration=…&registration_token=…`.
This is a protocol page, server-rendered and minimal, like the LTI views. It may be framed by
the platform, so its frame policy is `frame-ancestors` set to the openid configuration's origin
once validated, and `'none'` before that.

`lti/registration.py::register_platform(invite_token, openid_configuration_url,
registration_token) -> LTIRegistration`, in order:
1. Look up the invite by hash: unconsumed and unexpired. It is **not** consumed yet, so a
   transient platform error can be retried.
2. Validate `openid_configuration_url`:
   - `https` (or `http` only with `DEBUG`);
   - no fragment, no userinfo;
   - resolve the host and refuse loopback, private, link-local and multicast addresses unless
     `ENGAGE_DR_ALLOW_PRIVATE_HOSTS=1` (for moodle-docker CI only; refused unless `DEBUG`).
     This is the SSRF guard.
3. `GET` it with timeouts of 3 s connect and 10 s read, a 256 KB cap and **no redirects**.
   Validate the JSON:
   - `issuer`, `authorization_endpoint`, `token_endpoint`, `jwks_uri` and
     `registration_endpoint` are absolute URLs;
   - `token_endpoint_auth_methods_supported` ∋ `private_key_jwt`;
   - `id_token_signing_alg_values_supported` ∋ `RS256`;
   - the `https://purl.imsglobal.org/spec/lti-platform-configuration` object has
     `product_family_code`, `version` and `messages_supported`.
   - **Issuer match:** the scheme, host and port of `openid_configuration_url` must equal
     those of `issuer`. Compare parsed components, never string prefixes:
     `https://lms.example.edu.attacker.io` must fail.
   - `registration_endpoint` must be on the issuer's origin. This is an Engage rule beyond
     the spec, to keep the registration token on the same host.
4. `POST` the client registration JSON to `registration_endpoint`, with
   `Authorization: Bearer <registration_token>` when one was given, and the same network
   guards:
   ```json
   {"application_type": "web",
    "response_types": ["id_token"],
    "grant_types": ["implicit", "client_credentials"],
    "initiate_login_uri": "https://<host>/lti/login/",
    "redirect_uris": ["https://<host>/lti/launch/"],
    "client_name": "Engage",
    "jwks_uri": "https://<host>/lti/jwks/",
    "logo_uri": "https://<host>/static/engage-icon.png",
    "token_endpoint_auth_method": "private_key_jwt",
    "scope": "",
    "https://purl.imsglobal.org/spec/lti-tool-configuration": {
      "domain": "<host>",
      "target_link_uri": "https://<host>/lti/launch/",
      "claims": ["iss", "sub", "name", "given_name", "family_name", "email"],
      "messages": [
        {"type": "LtiResourceLinkRequest", "target_link_uri": "https://<host>/lti/launch/",
         "label": "Engage"},
        {"type": "LtiDeepLinkingRequest", "target_link_uri": "https://<host>/lti/launch/",
         "label": "Add a club or event"}
      ]}}
   ```
   `scope` stays empty until R3 adds NRPS/AGS. `<host>` comes from a new
   `ENGAGE_PUBLIC_BASE_URL` setting, never from the request `Host` header. Placement names and
   any platform-specific extras are added only where the 7.0 spike shows they are needed.
5. Response: require `client_id`. In one transaction:
   - create `LTIRegistration(issuer, client_id, auth_login_url=authorization_endpoint,
     auth_token_url=token_endpoint, platform_jwks_url=jwks_uri, source="dynamic",
     platform_family, platform_version, enabled=False, login_provider=invite.login_provider)`;
   - create `LTIDeployment` if `deployment_id` was returned (Moodle returns it);
   - consume the invite.

   `(issuer, client_id)` is already unique, so a duplicate means a re-registration: refuse it
   with a clear message.
6. Render "Registered — waiting for approval by Engage staff". The page posts
   `{subject: "org.imsglobal.lti.close"}` to `window.opener || window.parent` (script with a
   CSP nonce) and has a close button.

**Approval:** Django admin action "Approve and enable" (staff only, through
`lti/services.py::approve_registration`). It shows the platform family and the issuer. Admin
also gets an action "Create registration invite" that shows the URL **once**
(`https://<host>/lti/register/<token>/`).

**Missing deployment ids:** platforms that omit `deployment_id` need it added in admin, the
same as manual registrations today. Engage does not auto-trust new deployment ids.

**Errors:** stable codes (`invite_invalid`, `config_unreachable`, `config_invalid`,
`issuer_mismatch`, `registration_rejected`, `duplicate_registration`) with a human message.
Responses never include stack traces or upstream bodies.

Tests (`test_dynamic_registration.py`, platform stubbed): the happy path with
Moodle-shaped config from the spike samples, plus a Canvas-shaped config taken from its public
docs; issuer mismatch (subdomain, different port, prefix attack); redirects refused; private-IP
refusal and the dev override; oversize config; missing `private_key_jwt`; a `registration_token`
forwarded as a Bearer header; no token → no `Authorization` header; invite expiry, reuse and
single consumption; the platform returning 400; `deployment_id` present or absent; the
registration starts disabled and the admin approval enables it; the close message is in the
page; the request `Host` header is ignored.

### 7.2 Moodle login provider (M)

- Add `("moodle", "Moodle")` to `LoginProvider.PROVIDER_KINDS`. This is a data-preserving
  migration (choices only).
- `identity/adapters/moodle.py::MoodleOAuthAdapter` implements the 2.2 `OAuthAdapter`
  protocol against `local_oauth2`:
  - authorize: `{base}/local/oauth2/login.php` with `client_id`, `response_type=code`,
    `redirect_uri`, `state`, `scope="openid profile email"`, `code_challenge`,
    `code_challenge_method=S256`;
  - token: `POST {base}/local/oauth2/token.php` (`grant_type=authorization_code`, `code`,
    `client_id`, `client_secret`, `code_verifier`);
  - profile: `GET {base}/local/oauth2/userinfo.php` with the Bearer token → `Profile(
    external_user_id=sub, username=preferred_username, email, name)`. If the spike shows an
    `id_token` is returned, verify it against `{base}/local/oauth2/jwks.php` instead, and
    record which path is used, as 2.2 does.
  - The token is discarded after `exchange`, and the `.php` paths are recorded in the module
    docstring.
- `identity/adapters/__init__.py::get_adapter` dispatches on `kind`.
- Pairing: the `LoginProvider` is created by `local_engage`'s provisioning output (7.3) or by
  hand in admin, then attached to the dynamically created `LTIRegistration`. Existing LTI-only
  Moodle users are **adopted** on their next launch (2.4 rule 2), with no new code.

Tests: adapter against stubbed endpoints (happy path, PKCE parameters present, state
mismatch, `sub` missing, a non-numeric `sub` accepted as an opaque string); adoption of an
LTI-only Moodle user through the full continue → OAuth → callback path.

### 7.3 `local_engage` companion plugin (L)

**Location and licence:** `moodle-plugin/local_engage/` in this repository, with its own
`LICENSE` (GPL-3.0-or-later) and SPDX headers on every PHP file.

The Engage service stays AGPL-3.0. The two programs communicate only over HTTP/LTI and share no
code, so the plugin's licence is independent. The repo `README.md` explains the split. Released
as `local_engage-<version>.zip` (top folder `engage/`, installed to `local/engage` on 4.5–5.0
and `public/local/engage` on 5.1+), attached to the GitHub release.

**Supported Moodle versions:** 4.5 LTS, 5.2 and 5.3 LTS. 5.0 is end-of-life, and 5.1 is in
security-only support until April 2027. `version.php`: `$plugin->component = 'local_engage'`,
`requires` = the 4.5 version number, `supported = [405, 503]`, `maturity`, `release`.

**OAuth2/OIDC provider: depend on `local_oauth2`, do not build one.**

| Option | For | Against |
|---|---|---|
| Depend on Enovation `local_oauth2` | Maintained (Oct 2026 release, branches for 4.5–5.3); already does auth code + PKCE S256, `openid` scope, userinfo, JWKS; a security-sensitive OAuth server stays someone else's maintained code; institutions may already run it | A third-party dependency; built on `bshaffer/oauth2-server-php`, whose upstream is quiet (last push 2025-03); no scripted client creation (spike) |
| Build our own in `local_engage` | Full control, single plugin | Writing and maintaining an OAuth/OIDC server in PHP for one maintainer; much larger review and security surface; duplicates a maintained plugin |
| Moodle 5.3 core OAuth 2 | First-party; scopes; client credentials | 5.3+ only (not 4.5 LTS); no documented OIDC or userinfo; the new REST API covers "only a few parts of Moodle" |

**Decision:** depend on `local_oauth2` as an **optional** dependency. It is the only option
that works on 4.5 LTS. If the 7.0 spike shows Moodle 5.3 core exposes a current-user endpoint,
add a `moodle_core` login adapter for 5.3+ as a follow-up. It would plug into the same
`OAuthAdapter` protocol, and `local_oauth2` remains the 4.5 path. It is not listed in
`$plugin->dependencies`, so sites without it still get registration, navigation and the
connector, with LTI-only users. Revisit only if `local_oauth2` becomes unmaintained. The fallback
then is a minimal provider (auth code + PKCE + userinfo) in `local_engage`, planned separately.

**Features:**
1. **Admin settings** (`settings.php`, `moodle/site:config`): Engage base URL, the Engage
   registration invite URL (pasted once), and a "show Engage in navigation" toggle.
2. **Registration helper:** a page `local/engage/register.php` (`moodle/site:config` +
   `sesskey`). It links the admin to Moodle's own LTI Advantage "Tool URL" registration
   (`mod/lti/startltiadvregistration.php`), pre-filled with the invite URL. **Moodle's core
   flow does the protocol work**; the plugin never re-implements Dynamic Registration. After
   registration it reminds the admin to set "Launch container: New window" and to activate the
   tool if Moodle leaves it pending (spike).
3. **Provisioning CLI** `local/engage/cli/provision.php --engage-url=… [--oauth]
   [--ip-restriction=…]`. It is idempotent and prints a JSON block for the Engage operator:
   - creates a system role `engage_connector` with only the capabilities 7.0 proved necessary.
     Starting set to confirm: `webservice/rest:use`, `moodle/course:view`,
     `moodle/course:viewhiddencourses`, `moodle/course:viewparticipants`,
     `moodle/course:enrolreview`, `moodle/role:review`, `moodle/site:accessallgroups`,
     `moodle/cohort:view`, `moodle/user:viewdetails`, and `moodle/course:managegroups` only if
     the group functions cannot work without it;
   - creates user `engage_connector` (auth `nologin`), assigns the role at system context and
     authorises it on the plugin's external service;
   - the external service `local_engage_connector` is declared in `db/services.php` (`$services`
     with exactly the functions in 7.4, `restrictedusers => 1`, `enabled => 1`);
   - generates a permanent token through `\core_external\util::generate_token(...)` with
     optional `$iprestriction` (Engage's egress IP). Rerunning rotates it;
   - with `--oauth` and `local_oauth2` installed, creates the OAuth client (redirect URI
     `https://<engage>/auth/callback/<provider-id>/`, PKCE required, scopes
     `openid profile email`) through `local_oauth2`'s API if 7.0 finds one; otherwise it prints
     the exact admin-UI steps;
   - output: `{"connector": {"base_url", "token"}, "login_provider": {"client_id",
     "client_secret"}}`. The secrets go into Engage env vars named in admin (`client_secret_env`),
     never into Engage's DB.
4. **Navigation link:** a `db/hooks.php` callback for `\core\hook\navigation\primary_extend`
   adds "Engage" for logged-in users (when the toggle is on). It points to
   `https://<engage>/auth/login/<provider-id>/?next=/` when OAuth is configured, otherwise to
   Engage's home. It opens in a new tab if the hook node supports it (spike), otherwise as a
   same-tab link (Engage is a separate site, which is acceptable).
5. **Privacy API:** `classes/privacy/provider.php`. It declares an external location
   (`link_external_location('engage', [userid, username, roles, groups, cohorts], …)`) because
   the connector exports these to Engage. The plugin stores no personal data itself
   (token/user rows belong to core).
6. **Optional event observers** (7.5).

**Plugin tests:** PHPUnit for provisioning idempotency (role caps exact, the token rotates, the
service function list exact), the hook output and the privacy provider (`provider_testcase`).
Behat for the settings page and the registration helper link. Run through `moodle-plugin-ci`
(7.7).

### 7.4 Moodle connector adapter (L)

`Connector.kind` gains `"moodle"`. For Moodle connectors, `client_id` may be blank and
`client_secret_env` names the env var holding the WS token (for example
`ENGAGE_CONNECTOR_MOODLE_TOKEN`). `connectors/adapters/moodle.py::MoodleConnectorAdapter`:
- Transport: `POST {base}/webservice/rest/server.php` (form fields `wstoken`, `wsfunction`,
  `moodlewsrestformat=json`). Moodle reports errors as HTTP 200 with
  `{"exception", "errorcode"}`, so these map to the 6.2 stable codes (`invalidtoken` →
  `auth_failed`, `nopermissions`/`required_capability_exception` → `forbidden`). The
  allowlist is the exact `wsfunction` set below, and the token goes in the body, never in a
  logged URL.

| Interface method | Moodle function | Notes |
|---|---|---|
| `get_course` | `core_course_get_courses_by_field(field=id, value=…)` | empty → `None` |
| `iter_courses` | `core_course_get_courses_by_field()` (no filter) | admin picker; confirm the payload size on large sites in the spike |
| `iter_enrollments` | `core_enrol_get_enrolled_users(courseid, options: userfields=id,username,roles,groups; limitfrom/limitnumber=500)` | role shortname mapping: `editingteacher`, `teacher` → `teaching_staff`; `student` → `learner`; others ignored; override via `ENGAGE_MOODLE_STAFF_ROLES` / `ENGAGE_MOODLE_LEARNER_ROLES`. Active and inactive handling via `onlyactive` (two passes or `onlysuspended`; decide in the spike). |
| `iter_groups` | groups and members come from the same `core_enrol_get_enrolled_users` rows (`groups`), plus `core_group_get_course_groups(courseid)` for names | avoids N calls; `core_group_get_group_members` only as a fallback |
| site groups | `core_cohort_get_cohorts` / `core_cohort_search_cohorts`, `core_cohort_get_cohort_members(cohortids)` | only cohorts staff mark as tracked (below) |
| `resolve_user_ids` | not needed | `USER_IDS_IN_ROSTER` capability; the roster `id` is the external user id |

Groupings are not mirrored (no spaces are ever made for them, see 6.7). Re-add them only on
demand.

**New LMS-neutral mirror for site-level groups** (Moodle cohorts are site-wide, not
per-course):

```
connectors.SiteGroup
  id, connector FK (PROTECT), external_id CharField(255), name CharField(255),
  tracked BooleanField(default=False),          # staff opt-in per cohort (data minimisation)
  space OneToOne organizations.Organization (null, PROTECT), synced_at
  unique: (connector, external_id)
connectors.SiteGroupMembership
  id, site_group FK (CASCADE), external_user FK ExternalUser (CASCADE)
  unique: (site_group, external_user)
```

Site groups get spaces through the same `ensure_space` / `reconcile_space_memberships` path as
6.7 (never officers). Retention and deletion rules from 6.12 extend to them.

**LTI-only linking (decision 7):** a new capability `LTI_SUBJECT_IS_USER_ID`, which Moodle
declares because the Moodle LTI `sub` is `$USER->id`. When the connector has it, sync links
`ExternalUser.user` either through `ProviderAccount(login_provider, external_user_id)` or,
when there is none, through `LTIIdentity(registration=connector.registration,
subject=external_user_id)`. This requires `connector.registration` to be set. It is the same
issuer and the same id namespace, so it is not email or username linking. When a provider
appears later, 2.4 adoption moves the identity and the link follows the user. With this
change, `Connector.login_provider` becomes nullable: a migration preserving data, with a
model `clean()` that requires a provider unless the adapter declares
`LTI_SUBJECT_IS_USER_ID`.

Tests: transport error mapping (200 with an exception body); pagination via
`limitfrom`/`limitnumber`; role mapping and overrides; group membership from roster rows;
cohort sync for tracked cohorts only; LTI-identity linking and ProviderAccount precedence; the
allowlist; constant queries (reusing the 6.4 harness with Moodle-shaped fixtures).

### 7.5 Optional: Moodle change nudges (S)

Only if freshness proves insufficient, as with 6.14. `local_engage` adds `db/events.php`
observers for `\core\event\user_enrolment_created`, `user_enrolment_deleted`,
`group_member_added`, `group_member_removed`, `cohort_member_added`, `cohort_member_removed`
and `role_assigned`. Each queues an **ad-hoc task**, so no HTTP runs in the user's request. The
task posts `{"course": "<id>"}` or `{"site_group": "<id>"}` to the 6.14
`/api/v1/connectors/{id}/nudge/` with the same HMAC scheme. There is no user data in the
payload.

### 7.6 Deep Linking on Moodle (M, only if 7.0 shows framing)

If Moodle runs "Select content" inside a framed modal, the 6.11 top-level picker breaks the
return path: Moodle's return page expects to run in that frame. Two reasons:
- a new tab cannot hand the result back to the editing form;
- a `SameSite=Lax` Engage session is not sent inside the iframe (decision 8).

Plan for this case:
- a deep-linking launch whose `launch_presentation.document_target` is `iframe` (or that the
  framed detector from 2.5 catches) skips the session/OAuth step entirely;
- `continue_view` resolves the user **only from an existing `LTIIdentity`** (no session is
  written) and creates the `DeepLinkSession` with a single-use 256-bit token (hashed, 30 min);
- it navigates the frame to `/lti/deep-link/<token>/picker`. That LTI view is frameable only by
  the registration's issuer origin (the existing `_lms_frame_policy` mechanism) and serves the
  SPA shell with the picker route;
- the picker API accepts `X-Engage-Deep-Link: <token>` *only* on the three
  `/api/v1/deep-links/…` endpoints from 6.11. The token gives no other API access.
  Candidates are limited to what that identity's user may see, or to listed clubs and campus
  events when the identity is new.

This is a deliberate, narrow exception to "no app framing": one single-purpose screen,
token-scoped, with no session. It is recorded here and in the README. If 7.0 shows that
Moodle uses a new window, skip this step.

Tests: token scoping (any other API → 401); frame-ancestors equal to the issuer origin; no
session cookie set; single use; expiry.

### 7.7 Packaging, CI and install docs (M)

- **Plugin CI** (`.github/workflows/moodle-plugin.yml`, path-filtered to `moodle-plugin/**`):
  `moodle-plugin-ci` 4.x matrix `MOODLE_405_STABLE` (PHP 8.1, 8.3), `MOODLE_502_STABLE` and
  `MOODLE_503_STABLE` (PHP 8.3, 8.4) × PostgreSQL. It runs `phplint`, `phpcs` (moodle standard), `phpdoc`, `validate`, `savepoints`,
  `mustache`, `phpunit` and `behat`. Re-check the PHP ranges against docs.moodle.org when a
  branch is added.
- **Nightly e2e** (`.github/workflows/moodle-e2e.yml`, scheduled plus manual, not on every
  PR):
  - start moodle-docker (`MOODLE_DOCKER_DB=pgsql`, 4.5 and 5.3), the Engage container and
    PostgreSQL;
  - `install_database.php`;
  - install `local_oauth2` and `local_engage`, run `provision.php --oauth`, and create a
    course with a teacher, 3 students, 2 groups and a cohort;
  - create an invite in Engage, then drive Moodle's Tool URL registration with Playwright;
  - approve in Engage and run `engage_sync --once`;
  - run the Playwright flows from 7.9.
  - `ENGAGE_DR_ALLOW_PRIVATE_HOSTS=1` and `DEBUG` are set only in this job.
- **Release:** the release workflow (5.1) also zips `moodle-plugin/local_engage` and attaches
  `local_engage-<version>.zip`. `verify_version_sync.py` learns the plugin's `$plugin->release`.
- **Docs:** a README "Moodle" section covering:
  - prerequisites (Moodle 4.5+, HTTPS, optional `local_oauth2`);
  - install `local_engage`, then create an invite in Engage, register in Moodle, approve in
    Engage;
  - run `provision.php` and set the env vars;
  - "Launch container: New window";
  - the capability list and the token IP restriction;
  - the privacy notes, extending 6.12.

### 7.8 Frontend (S)

- `/login`: providers already list from `/auth/providers/`. Add a Moodle icon and name, with
  no layout change.
- Cohort (site-group) spaces use the course-space presentation from 6.13, with the badge
  "Cohort" and the line "Members come from your Moodle cohort *<name>*".
- Run impeccable `critique` on the login page with two providers, at 375 px and 1280 px, light
  and dark.

### 7.9 Stage 7 acceptance

**Automated:** all 7.x tests pass on SQLite and PostgreSQL. `make qa`, CI, the 6.0 upgrade job
and the plugin CI matrix are green. The nightly Moodle e2e passes twice in a row on 4.5 and 5.3.

**Real Moodle runs (manual, recorded here with versions and dates).** These use moodle-docker
4.5 LTS and 5.3, plus one HTTPS Moodle (any real or staging host) for Deep Linking.
1. Engage staff creates an invite. The Moodle admin pastes the URL into Moodle's LTI Advantage
   registration. The registration appears in Engage disabled, staff approves it, and the tool
   is active in Moodle. No keys or URLs were copied by hand.
2. Without `local_oauth2`: a student launches from a course → new tab → an LTI-only Engage user
   is created, and the course space shows them as a member after sync (LTI-identity linking).
3. Install `local_oauth2` and run `provision.php --oauth`, set the env vars, pair the provider.
   The same student launches again → OAuth with Moodle (silent if logged in) → **the same
   Engage user is adopted**, memberships kept. Direct "Log in with Moodle" from `/login` works.
4. The teacher (`editingteacher`) is an officer of the course space only. They create a
   members-only event and a student checks in. A student in another course cannot see it.
5. Group and tracked-cohort spaces have exactly the right members. Removing a student from a
   group in Moodle removes them from the group space after the next sync (or a nudge, if 7.5
   shipped).
6. Deep Linking from the Moodle activity chooser places an Engage club. The resulting
   activity launches to that club, in a new tab, on the HTTPS Moodle.
7. The Engage DB has no Moodle WS token, OAuth secret or access token (`psql` grep). The WS
   token and OAuth secret exist only in env.
8. Optional: register the same Engage install with a Canvas test instance through Dynamic
   Registration (smoke test only; not a gate).

Sonnet 5.5 review of the stage diff (Engage and `local_engage`) plus test evidence. Findings
verified, fixed or recorded before the stage is marked DONE.

**Risks (stage 7):**
- **Moodle's own OAuth 2 in 5.3** may make `local_oauth2` unnecessary on newer sites. Watch
  the core REST API and revisit after the spike.
- **Third-party OAuth dependency.** Moodle login relies on `local_oauth2`, which sits on a
  quiet upstream library. Mitigation: it is optional (LTI-only fallback), version-pinned in the
  docs, and has a planned fallback.
- **Self-registration abuse.** Mitigated by single-use invites, disabled-until-approved
  registrations, the SSRF guard and the issuer-origin match.
- **WS role breadth.** `core_group_get_course_groups` may require `moodle/course:managegroups`,
  a write capability, on a read-only integration user. The 7.0 spike decides. If it is needed,
  it is documented and the token is IP-restricted.
- **Framed content selection** (7.6) is a narrow framing exception. If 7.0 confirms framing,
  it needs specific review attention.
- **Moodle path layout change in 5.1** (`public/`). Install docs and CI must handle both
  layouts.
- **Dynamic Registration spec ambiguity** (§3.4 issuer rule). Engage chooses the strict
  origin match, which may reject unusual platform setups. The error message says why.

---

### 7.10 Moodle connect wizard (L)

**Owner decision (2026-11-04):** connector and login-provider secrets may be stored in Engage's
database, encrypted. The "env only" rule is dropped for the wizard path. Env-named secrets
(`client_secret_env`) stay supported and win when set.

**Goal:** a Moodle admin connects a site without a shell. Install the plugin, open
*Site administration > Server > Engage > Connect to Engage*, paste the invite URL, press
**Connect**, wait for Engage staff to approve once, press **Finish setup**. No CLI, no copying of
tokens.

**Design:**
1. **Encrypted secrets in Engage.** `ENGAGE_SECRETS_KEY` (env) holds one Fernet key, or a
   comma-separated list for rotation: the first encrypts, all decrypt (`MultiFernet` from
   `cryptography`, declared explicitly in `service/pyproject.toml`). `Connector` and
   `LoginProvider` get `client_secret_encrypted` (text, blank, not editable, so it never reaches
   an admin or DRF form) and `client_secret_env` becomes optional. `client_secret` resolves the
   env var named by `client_secret_env` when set and non-empty, else the decrypted column. A
   missing or invalid key makes the push endpoint refuse (503 `secrets_key_missing`) and
   `engage_doctor` fail. `manage.py engage_reencrypt_secrets` re-encrypts all rows under the first
   key. Migrations are additive.
2. **Push endpoint** `POST /lti/platform/connect/`, CSRF-exempt, JSON, bound to a Dynamic
   Registration. Auth is a short-lived RS256 JWT in `Authorization: Bearer`, signed by Moodle's own
   LTI platform private key (the one behind its JWKS):
   - header `kid`; claims `iss` = the platform issuer, `aud` = Engage's `client_id` for that
     registration (string), `iat`, `exp` (at most 300 s after `iat`), `jti` (16+ chars), `bsh` =
     lowercase hex SHA-256 of the raw request body. Engage looks the registration up by
     (`iss`, `aud`), unverified, only to find the JWKS URL, then verifies the signature against the
     registration's `platform_jwks_url`, fetched through `http_guard.guarded_request`.
   - the registration must be `source=dynamic`. Otherwise 409 `not_dynamic`. If it is not yet
     enabled: 409 `pending_approval` (the plugin shows "waiting for approval"). Disabled after
     approval, it also returns `pending_approval`; the plugin text says "not approved or
     disabled".
   - `jti` is stored (`lti.ConnectAssertion`, unique per registration) and a replay is refused
     with 401 `replayed`. Rows are purged by `engage_purge_expired`.
   - body (max 16 KiB, else 413): `{"base_url": "...", "ws_token": "...", "oauth": {"client_id":
     "...", "client_secret": "..."}}`. `oauth` is optional. `base_url` must have the same origin
     as `iss` (compared by parsed components). OIDC endpoints are derived from `base_url` by the
     existing Moodle adapter, so they are not sent.
   - effects, in one transaction holding a row lock on the registration: create or update the
     Moodle `Connector` (linked to the registration) and, when `oauth` is present, the Moodle
     `LoginProvider` (linked to the registration), both with encrypted secrets; queue the first
     sync. A repeat push updates in place (rotation). Response: `{"status": "connected",
     "connector_id": ..., "login_provider_id": ... or null}`. Never echo secrets.
   - errors are JSON `{"error": "<code>", "detail": "<text>"}`; codes: `invalid_json`,
     `too_large`, `missing_assertion`, `invalid_assertion`, `unknown_registration`,
     `bad_signature`, `expired`, `replayed`, `not_dynamic`, `pending_approval`,
     `base_url_mismatch`, `invalid_payload`, `secrets_key_missing`, `rate_limited`,
     `connector_conflict`, `jwks_unavailable`.
   - rate limit: 10 attempts per registration per minute (cache counter).
3. **Moodle plugin.** Admin external page "Connect to Engage" (`moodle/site:config`, sesskey on
   every POST). States: not configured, registration started, waiting for approval, ready to
   finish, connected, error. Buttons: **Connect** (validate the invite with `engage_config`, then
   Moodle's own Dynamic Registration flow), **Finish setup** (activate the tool, container New
   window, `coursevisible`, then the existing `provisioner` for the connector user, role, service,
   token and the `local_oauth2` client if installed, then push), **Rotate credentials** (new token
   and push), **Disconnect** (revoke the token; tells the admin to disable the registration in
   Engage). A `pusher` class does the signed POST through Moodle's `curl` class and returns a
   result code; an optional scheduled task retries a failed push. The CLIs keep working.

**Security rules:**
- A secret is never logged, never in an admin form field, never in an API response, never in an
  exception message or a `repr`.
- The JWT must verify against the registration's own JWKS; the push endpoint trusts nothing in the
  body for identity. Constant-time comparisons for hashes; the replay check is a unique index.
- The Moodle page only accepts POST with a valid sesskey and `moodle/site:config`. The token lives
  in Moodle's `external_tokens` table only; the plugin stores no copy.
- The wizard path accepts plain `http` only when `DEBUG` is on, as the rest of Dynamic Registration.

**Acceptance:** a unit test per rejection path (bad signature, wrong `aud`/`iss`, expired,
over-long lifetime, replayed `jti`, pending, disabled, manual registration, `base_url` mismatch,
oversize body, no key configured, rate limit), the happy path, rotation, and a PostgreSQL run of
the push tests. Live: on Moodle 4.5, invite, Connect, approve in Engage admin, Finish setup, a
student launch and a sync run, with no CLI. Reduced pass on Moodle 5.3.

**Planned commits:** `docs: plan the moodle connect wizard`, `build: declare cryptography`,
`feat: store connector secrets encrypted`, `feat: accept moodle credentials from a signed push`,
`feat: report secret key health in doctor`, `feat: add connect to engage settings page`,
`feat: push credentials from moodle`, `docs: document the moodle connect wizard`.

---

## Stage 8 — Portable LTI Advantage (NRPS 2.0 & AGS 2.0) — DONE (2026-11-22)

**Goal:** Enable any LTI 1.3 platform (Canvas, Brightspace, Sakai, Moodle without `local_engage`)
to use course-space roster sync via **NRPS 2.0** and event attendance gradebook passback via
**AGS 2.0**, using Engage's existing `ToolKey` (`private_key_jwt`) and `http_guard` transport
without platform-specific plugins or secrets.

**Out of scope:**
- Platform-specific REST connectors for Canvas or Brightspace (remain under **Later**).
- NRPS group/section provisioning (`Capability.GROUPS` stays absent for NRPS; only course-level
  memberships are synced).
- AGS Results read-back UI or multi-point partial attendance rubrics (`scoreMaximum` defaults to
  `1.0`: `1.0` present, `0.0` voided).
- Replacing PyLTI1p3 for inbound launch validation.

**How this stage keeps the settled decisions:**
- **1/2. Self-hosted, multi-registration:** All service calls and tokens are scoped per
  `LTIRegistration` and `LTIContext`. Access tokens live only in Django's cache.
- **6/7. Identity & LTI-only fallback:** NRPS links `ExternalUser` solely via
  `LTIIdentity(registration, subject = user_id)` — never by email, name, or username — and
  `attach_lti_identity` links NRPS rows on OAuth binding/adoption after its adoption transaction.
- **11. Staff authority:** Only `vocab/lis/v2/membership` context roles (`Instructor`,
  `TeachingAssistant`, `Administrator`, including sub-roles such as
  `membership/Instructor#PrimaryInstructor`) map to course-space `teaching_staff`; platform and
  institution roles (`system/person#`, `institution/person#`) never grant course membership or
  escalate privileges, and global Engage staff flags are never touched.

### 8.1 LTI Advantage OAuth 2.0 Client & Dynamic Registration Scopes (M)

1. **OAuth 2.0 client credentials & service HTTP client** (`service/src/engage/lti/advantage.py`,
   `service/src/engage/http_guard.py`, `service/src/engage/lti/models.py`):
   - **Exceptions:** `LTIAdvantageError` (base exception for service/configuration failures) and
     `LTIAdvantageTokenError` (subclass for token-endpoint refusal, disabled registration,
     invalid token responses, or missing active `ToolKey`; never includes raw assertions or access
     tokens).
   - **Registration enabled check:** `fetch_service_token` and `advantage_request` must reject
     `registration.enabled is False` before reading the token cache or issuing any outbound call.
   - **`build_client_assertion(registration, *, tool_key=None)`:** constructs and signs an RS256
     JWT client assertion using the active `ToolKey` (`engage.lti.tool_keys.get_active_tool_key()`),
     headers `{"kid": key.kid, "alg": "RS256", "typ": "JWT"}`, and claims:
     - `iss`: `registration.client_id`
     - `sub`: `registration.client_id`
     - `aud`: `registration.auth_token_url`
     - `iat`: current integer UTC timestamp
     - `exp`: `iat + 300`
     - `jti`: `secrets.token_urlsafe(16)`
     - Explicitly **omits `nbf`** so minor platform clock skew does not reject assertions.
   - **`LTIRegistration.allowed_service_origins` & `is_allowed_service_url(url, registration)`:**
     - Add `allowed_service_origins = JSONField(default=list, blank=True)` on `lti.LTIRegistration`
       (exposed in `LTIRegistrationAdmin`) for split-tenant cloud platforms where NRPS/AGS URLs sit
       on a tenant origin (e.g. `https://<tenant>.instructure.com`) different from
       `iss = https://canvas.instructure.com` and `auth_token_url = https://sso.canvaslms.com/...`.
     - `is_allowed_service_url` validates NRPS and AGS service URLs before persistence or outbound
       requests: enforces `len(url) <= 1000` (matching `URLField(max_length=1000)` so `launch_view`
       never hits `DataError`), rejects empty strings, control characters, userinfo, and fragments;
       enforces `https` unless `allow_http = bool(settings.DEBUG or getattr(settings, "ENGAGE_INSECURE_LOCAL", False))`
       is true and the matched origin uses `http`; and requires the URL's origin/path to match
       `registration.issuer` (via `url_is_under_site` / `origin_of`), the exact origin of
       `{registration.auth_login_url, registration.auth_token_url, registration.platform_jwks_url, registration.login_provider.base_url}`
       (when set), or an entry in `registration.allowed_service_origins`.
   - **Duplicate `Link` header folding in `http_guard.py`:** fix `_read_guarded` in
     `service/src/engage/http_guard.py` (line 603) so repeated HTTP response headers (e.g.
     multiple `Link` headers for `rel="next"` and `rel="prev"` returned by Canvas/Brightspace/Sakai)
     are folded with `", "` instead of overwritten when building the lowercased header dict, and
     match `"next" in str(link.get("rel", "")).split()` when parsing `parse_header_links` output.
   - **`fetch_service_token(registration, scopes, *, force_refresh=False)`:** requests an OAuth
     2.0 access token via `POST registration.auth_token_url` (`grant_type=client_credentials`,
     `client_assertion_type=urn:ietf:params:oauth:client-assertion-type:jwt-bearer`,
     `client_assertion=<jwt>`, `scope=<space-joined sorted scopes>`):
     - **Transport:** routes `LTIRegistration.Source.DYNAMIC` (without
       `trusted_internal_jwks_url`) through `http_guard.guarded_request` with aligned
       `allow_http = bool(settings.DEBUG or getattr(settings, "ENGAGE_INSECURE_LOCAL", False))`
       (and `DEBUG` + `ENGAGE_DR_ALLOW_PRIVATE_HOSTS` for `allow_private`) so local Tutor/dev HTTP
       platforms work end-to-end; routes `LTIRegistration.Source.MANUAL` (or
       `trusted_internal_jwks_url`) through a manual bounded `requests.Session` (explicit
       connect/read timeouts, `allow_redirects=False`, `check_declared_length` and
       `read_capped_body`), mirroring `_jwks_session` in `service/src/engage/lti/services.py`.
     - **Cache key & TTL clamp:** caches tokens only in Django's cache (never DB) under a key
       scoped to `(registration.id, sha256(" ".join(sorted(scopes))))`. Computes
       `ttl = min(max(0, int(expires_in) - 30), 3300)` and stores the token **only when
       `ttl >= 5`** (short-lived or zero-TTL tokens are not cached).
   - **`advantage_request(registration, method, url, *, scopes, ...)`:** checks
     `registration.enabled`, verifies `url` with `is_allowed_service_url`, attaches
     `Authorization: Bearer <token>` from `fetch_service_token`, uses the same dynamic-vs-manual
     bounded transport (`allow_redirects=False`, `allow_http` aligned with `is_allowed_service_url`,
     size/time caps), and implements **single-401 cache eviction + retry** (on HTTP `401`, evicts
     the cached token for `(registration, scopes)`, calls `fetch_service_token(..., force_refresh=True)`,
     and retries once).

2. **Dynamic Registration scopes** (`service/src/engage/lti/registration.py`,
   `service/tests/test_dynamic_registration.py`):
   - Add `scopes_supported: tuple[str, ...] | None = None` to `PlatformConfiguration`, parsed from
     the platform's OpenID configuration `scopes_supported` array when present.
   - Define `LTI_ADVANTAGE_DESIRED_SCOPES` (omitting unused `result.readonly`):
     - `https://purl.imsglobal.org/spec/lti-nrps/scope/contextmembership.readonly`
     - `https://purl.imsglobal.org/spec/lti-ags/scope/lineitem`
     - `https://purl.imsglobal.org/spec/lti-ags/scope/lineitem.readonly`
     - `https://purl.imsglobal.org/spec/lti-ags/scope/score`
   - Update `build_registration_request(base_url, *, scopes_supported=None)` in a
     backward-compatible way: existing single-argument calls keep `"scope": ""`, while
     `_post_registration` passes `configuration.scopes_supported` so `"scope"` requests the
     ordered intersection of `LTI_ADVANTAGE_DESIRED_SCOPES` and `scopes_supported`. Update
     `service/tests/test_dynamic_registration.py` (lines 301, 310, 379) where `_post_registration`
     formerly expected `"scope": ""` / `build_registration_request(PUBLIC)` on fixtures that
     advertise `scopes_supported`.

### 8.2 NRPS 2.0 Roster & Course-Space Sync (L)

1. **`LTIContext` NRPS extraction** (`service/src/engage/lti/models.py`, `lti/services.py`,
   `lti/views.py`, `lti/admin.py`):
   - Additive migration on `lti.LTIContext`:
     - `nrps_memberships_url = URLField(max_length=1000, blank=True, default="")`
     - `nrps_versions = JSONField(default=list, blank=True)`
   - Expose NRPS/AGS fields read-only in `LTIContextAdmin`.
   - In `validate_launch_claims` (`ValidatedLaunch`), read
     `https://purl.imsglobal.org/spec/lti-nrps/claim/namesroleservice` (`context_memberships_url`
     and `service_versions`). Validate `context_memberships_url` with `is_allowed_service_url`;
     discard invalid, over-1000-char, or off-origin URLs without failing the launch. Persist changed
     values on `LTIContext` in `launch_view`.

2. **`Connector.Kind.LTI_NRPS`, `ExternalUser` length, & constraints**
   (`service/src/engage/connectors/models.py`):
   - Add `LTI_NRPS = "lti_nrps", "LTI Advantage (NRPS)"` to `Connector.Kind`.
   - Alter `Connector.base_url` via migration to `blank=True` (`URLField(max_length=500, blank=True, ...)`)
     so `full_clean()` does not fail `clean_fields()` before `Connector.clean()` runs.
   - Alter `ExternalUser.external_user_id` from `max_length=255` to `max_length=512` (matching
     `LTIIdentity.subject` so long LTI subjects never trigger PostgreSQL `DataError`).
   - Replace unconditional `connectors_connector_kind_base_url_uniq` with:
     - `connectors_connector_kind_base_url_uniq`: `UniqueConstraint(fields=("kind", "base_url"), condition=~Q(kind="lti_nrps"), name=...)`
     - `connectors_connector_nrps_reg_uniq`: `UniqueConstraint(fields=("kind", "registration"), condition=Q(kind="lti_nrps"), name=...)`
     - `connectors_connector_nrps_requires_reg`: `CheckConstraint(condition=~Q(kind="lti_nrps") | Q(registration__isnull=False), name=...)`
   - In `Connector.clean()`:
     - For `kind != Connector.Kind.LTI_NRPS` (or when `registration` is missing), enforce non-blank
       `base_url`.
     - For `kind == Connector.Kind.LTI_NRPS`:
       - Require `registration` to be set.
       - Reject non-null `login_provider` (`ValidationError({"login_provider": ...})`) so
         `note_launch` always takes the `LTIIdentity` (`connector__login_provider__isnull=True`)
         branch.
       - Allow empty `client_secret_env` and `client_secret_encrypted` (no client secret needed).
       - Skip `_require_lti_linking()` and `_require_lti_registration_on_same_site()`, and default
         blank `base_url` from `registration.issuer` when present.
   - **`engage_doctor`** (`service/src/engage/accounts/management/commands/engage_doctor.py`):
     skip `_check_stored_secret` for `Connector.Kind.LTI_NRPS` and verify active `ToolKey` health
     (alongside `NrpsConnectorAdapter.check()`).

3. **`NrpsConnectorAdapter`** (`service/src/engage/connectors/adapters/lti_nrps.py`,
   `connectors/adapters/base.py`, `connectors/adapters/__init__.py`):
   - Reuse existing `Capability.ENROLLMENTS` (do NOT add a duplicate `Capability.ROSTER`); register
     `Connector.Kind.LTI_NRPS` in `get_adapter`.
   - Capabilities: `frozenset({Capability.ENROLLMENTS, Capability.USER_IDS_IN_ROSTER})` (no
     `COURSE_CATALOGUE`, no `GROUPS`, no `SITE_GROUPS`, no `LTI_SUBJECT_IS_USER_ID`).
   - `iter_enrollments(course_external_id)`: fetches the linked `LTIContext.nrps_memberships_url`
     via `advantage_request` (`Accept: application/vnd.ims.lti-nrps.v2.membershipcontainer+json`,
     scope `contextmembership.readonly`), translating `LTIAdvantageError` / `LTIAdvantageTokenError`
     into `ConnectorHttpError` (preserving auth, rate-limit, transient, and size-limit error
     classifications for `sync_course`).
   - **Pagination & safety guards:** parses folded `Link` headers via
     `requests.utils.parse_header_links` matching `"next" in str(link.get("rel", "")).split()`;
     enforces an **exact-origin pagination guard** (every `next` URL must match the initial
     `nrps_memberships_url` `(scheme, host, port)` origin and `is_allowed_service_url` before
     sending the Bearer token), a **cycle guard** (`seen_urls`), and page/row cap guards
     (`max_pages`, `ENGAGE_SYNC_MAX_ENROLLMENTS`).
   - **Zero-PII member mapping:** constructs `RemoteMember(username="", external_user_id=user_id)`
     from `member["user_id"]`, discarding `name`, `given_name`, `family_name`, `email`, `picture`,
     and `lis_person_sourcedid`.
   - **Context-membership-only role mapping:** requires at least one
     `http(s)://purl.imsglobal.org/vocab/lis/v2/membership` context role (supporting both
     `membership#<Role>` and sub-roles `membership/<Role>#...`, such as
     `membership/Instructor#PrimaryInstructor` and `membership/TeachingAssistant#TeachingAssistant`).
     Maps `Instructor`, `TeachingAssistant`, and `Administrator` context roles to
     `"teaching_staff"`, maps other `vocab/lis/v2/membership` context roles (e.g. `Learner`,
     `Member`) to `"learner"`, and **skips** members holding only `system/person#`,
     `institution/person#`, or empty roles (`[]`) so platform-only accounts are neither enrolled nor
     escalated.
   - **Active status:** `is_active = member.get("status") in (None, "Active")` (inactive/deleted
     members map to `is_active=False`).

4. **Sync orchestration, precedence & identity linking** (`service/src/engage/connectors/services.py`,
   `service/src/engage/identity/services.py`):
   - **`sync_course` capability gating:**
     - Gate `discover_courses` and `adapter.get_course` behind `Capability.COURSE_CATALOGUE` so
       NRPS connectors do not fail catalogue jobs or archive courses on `get_course`; metadata
       comes from the linked `LTIContext` (`title`, `label`).
     - Gate `adapter.iter_groups`, `_group_memberships_drained`, `CourseGroupMembership` sync, and
       stale-group deletion behind `Capability.GROUPS` so NRPS syncs skip all group operations
       without failing or deleting existing groups/spaces.
     - Re-check `course.tracked` and `course.lti_context` inside `sync_course`'s apply transaction
       (abandoning cleanly if a concurrent native takeover cleared `lti_context` / `tracked`).
     - Update `link_external_users` to link `LTI_NRPS` `ExternalUser` rows through
       `LTIIdentity(registration=connector.registration, subject=external_user_id)`.
   - **`note_launch` precedence & auto-provisioning:**
     - Prefer native connectors (`OPENEDX`, `MOODLE`) ahead of `LTI_NRPS` when resolving existing
       courses or connectors for `registration`.
     - Skip `LTI_NRPS` auto-provisioning if **any** connector (`OPENEDX`, `MOODLE`, or `LTI_NRPS`,
       enabled or disabled) already exists on `registration`, or when `context.nrps_memberships_url`
       is blank. Only when no other connector exists on `registration` and
       `context.nrps_memberships_url` is set, auto-provision inside a savepoint
       (`with transaction.atomic():`) the `Connector` (`kind=LTI_NRPS`) and tracked `Course`
       (`lti_context=context`), then enqueue a `LAUNCH` `SyncJob` under the existing
       staleness/debounce rules.
   - **Native connector handover/takeover without `Course.lti_context` collision:**
     - When a native connector (`OPENEDX` or `MOODLE`) tracks, launches, or runs `reconcile_spaces`
       for a course whose `LTIContext` is currently linked to an `LTI_NRPS` `Course`, atomically
       clear `lti_context=None` and `tracked=False` on the `LTI_NRPS` `Course` before binding
       `native_course.lti_context = ctx`. If `nrps_course.space` exists and `native_course.space is None`,
       clear `nrps_course.space = None` (saving first) before attaching that space to
       `native_course` (preserving `OneToOneField` uniqueness); if `native_course.space` already
       exists, keep `native_course.space` and archive/detach `nrps_course.space` safely.
   - **Deadlock-safe `attach_lti_identity` external user linking & `AgsScoreJob` transfer**
     (`service/src/engage/identity/services.py`):
     - Inside `attach_lti_identity`'s adoption `transaction.atomic()`, transfer `AgsScoreJob` rows
       from `old_user` to `locked_oauth_user` (resolving any `(line_item, user)` unique conflict by
       retaining/coalescing the newer `event_timestamp` row and deleting the stale duplicate before
       updating `user`).
     - Run `LTI_NRPS` `ExternalUser` linking (`external_user_id=pending.subject`, `user=oauth_user`)
       and due `SyncJob` enqueueing **after** the adoption `transaction.atomic()` block across all
       three return paths (newly created `LTIIdentity`, already-bound `existing_identity.user_id == oauth_user.pk`,
       and orphan adoption) so `Membership <-> ExternalUser` row locks never invert.

### 8.3 AGS 2.0 Attendance Gradebook Passback (L)

1. **Models, admin, & migrations** (`service/src/engage/lti/models.py`, `lti/admin.py`):
   - Add to `lti.LTIContext` (context-wide AGS capability only — never store per-resource
     `ags_lineitem_url` on `LTIContext`):
     - `ags_lineitems_url = URLField(max_length=1000, blank=True, default="")`
     - `ags_scopes = JSONField(default=list, blank=True)`
     Extracted from `https://purl.imsglobal.org/spec/lti-ags/claim/endpoint` (`lineitems`,
     `scope`) in `validate_launch_claims` after `is_allowed_service_url` checks, and persisted on
     `LTIContext` in `launch_view`.
   - Add to `lti.PendingLaunch`:
     - `ags_lineitem_url = URLField(max_length=1000, blank=True, default="")`
     Extracted from `https://purl.imsglobal.org/spec/lti-ags/claim/endpoint` (`lineitem`) in
     `validate_launch_claims` after `is_allowed_service_url` checks, and stored per-launch on
     `PendingLaunch` (never on `LTIContext`) so concurrent launches of two events in the same course
     never cross-bind gradebook columns.
   - Add to `lti.DeepLinkSession`:
     - `accept_lineitem = BooleanField(default=False)` (populated from
       `deep_linking_settings.get("accept_lineitem", False)` via `PendingLaunch.deep_linking`).
   - New model `lti.EventLineItem` (register read-only `EventLineItemAdmin`):
     - `id` (`UUIDField` PK), `event` (`FK events.Event, PROTECT`), `context`
       (`FK LTIContext, PROTECT`), `resource_link_id` (`CharField(512, blank=True, default="")`),
       `lineitem_url` (`URLField(1000, blank=True, default="")`), `label`
       (`CharField(255, blank=True, default="")`), `score_maximum` (`FloatField(default=1.0)`),
       `resource_id` (`CharField(255, blank=True, default="")`), `tag`
       (`CharField(255, default="attendance")`), `status` (`TextChoices`: `PENDING_LINK`, `ACTIVE`,
       `DISABLED`), `created_by` (`FK User, null=True, blank=True, PROTECT`), `created_at`,
       `updated_at`. Unique constraint on `(event, context)`.
   - New model `lti.AgsScoreJob` (register read-only `AgsScoreJobAdmin`):
     - Coalesced, 1-second monotonic gradebook delivery queue row per `(line_item, user)`:
       `id` (`UUIDField` PK), `line_item` (`FK EventLineItem, CASCADE`), `user`
       (`FK User, CASCADE`), `revision` (`PositiveIntegerField(default=1)`), `target_state`
       (`TextChoices`: `PRESENT`, `VOIDED`), `event_timestamp` (`DateTimeField`),
       `last_sent_timestamp` (`DateTimeField(null=True, blank=True)`), `status`
       (`TextChoices`: `QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED`, `SKIPPED`), `not_before`
       (`DateTimeField`), `attempts` (`PositiveSmallIntegerField(default=0)`), `claimed_at`,
       `finished_at`, `error_code`, `error_detail`, `created_at`, `updated_at`.
     - Unique constraint on `(line_item, user)` and index on `(status, not_before)`.

2. **Deep Linking & frontend picker** (`service/src/engage/lti/deep_linking.py`,
   `service/src/engage/lti/services.py`, `api/serializers.py`, `api/views.py`,
   `frontend/src/components/deeplink/DeepLinkPicker.tsx`, `frontend/src/types/api.gen.ts`):
   - Copy `accept_lineitem` from `PendingLaunch.deep_linking` in **both**
     `resolve_post_launch_destination` (`lti/services.py:1461`) and `create_framed_deep_link_session`
     (`lti/services.py:1800`).
   - `DeepLinkSessionSerializer` & `DeepLinkViewSet.retrieve` (`api/views.py:2041`) expose
     `can_create_lineitem: bool`, computed on `session.context` as
     `bool(session.accept_lineitem and session.context and session.context.ags_lineitems_url and "https://purl.imsglobal.org/spec/lti-ags/scope/score" in (session.context.ags_scopes or []))`
     (declarative Deep Linking may grant `score` without `lineitem` write scope).
   - `DeepLinkRespondRequestSerializer` adds `create_line_item: bool = False`. `DeepLinkViewSet.respond`
     rejects `create_line_item=True` unless `can_create_lineitem` is true and `items` is a single
     `"event"` selection.
   - `sign_deep_linking_response` includes the declarative `"lineItem"` object
     (`{"scoreMaximum": 1.0, "label": event.title, "resourceId": f"engage:event:{event.id}", "tag": "attendance"}`)
     on the `ltiResourceLink` content item when `create_line_item=True`.
   - **Framed picker intent creation:** `DeepLinkViewSet.respond` creates or updates the
     `EventLineItem` intent (`status=PENDING_LINK`, `resource_id=f"engage:event:{event.id}"`,
     `tag="attendance"`) whenever `session.context is not None` and `create_line_item=True`,
     including framed Deep Linking sessions where `session.user` is `None` (never touching
     `DISABLED` rows unless re-enabled explicitly by staff).
   - **`DeepLinkPicker.tsx` & generated API types:** when `session.data.can_create_lineitem` is true
     and a single event is picked, renders a `"Create gradebook column for attendance"` toggle using
     semantic neutral tokens (`bg-surface`, `border-border`, `text-text`, `text-muted`,
     `bg-primary`, `rounded-control`) and a `>= 44px` touch target (`min-h-11`); automatically
     resets `create_line_item=false` whenever selection changes away from a single event. Regenerate
     `frontend/src/types/api.gen.ts` via `make frontend-api-types`.

3. **Coupled launch binding & AGS score service** (`service/src/engage/lti/views.py`,
   `service/src/engage/lti/services.py`, `service/src/engage/lti/ags.py`):
   - **Coupled launch binding:** on `LtiResourceLinkRequest` with `engage_target="event:<uuid>"`,
     `context`, and `resource_link_id`, bind inside `launch_view` from `launch.ags_lineitem_url`
     (and `PendingLaunch.ags_lineitem_url` during continue/callback if needed — never reading
     `LTIContext.ags_lineitem_url`): lock any matching `EventLineItem(event_id, context)` with
     `status != DISABLED`, set `resource_link_id` (and `lineitem_url` if provided and currently
     blank), promote `PENDING_LINK` to `ACTIVE` (never promoting `DISABLED`), and when
     `lineitem_url` is supplied, requeue any `AgsScoreJob` on that `EventLineItem` currently marked
     `SKIPPED` with `error_code="missing_lineitem"` (`status=QUEUED`, `attempts=0`,
     `finished_at=None`, `error_code=""`, `error_detail=""`).
   - **`build_scores_url(lineitem_url)`:** uses `urllib.parse.urlsplit` / `urlunsplit` to append
     `/scores` to `path.rstrip("/")` while preserving query parameters.
   - **AGS 2.0 media types:** send `Accept: application/vnd.ims.lis.v2.lineitemcontainer+json` on
     lineitems `GET`, `Content-Type` / `Accept: application/vnd.ims.lis.v2.lineitem+json` on
     lineitem `POST`, and `Content-Type: application/vnd.ims.lis.v1.score+json` on scores `POST`.
   - **Lineitem discovery & creation fallback:** if `EventLineItem.lineitem_url` is blank when a
     job runs, query `context.ags_lineitems_url` via `GET` (omitting blank `resource_link_id` /
     `resource_id` / `tag` params, using `lineitem.readonly` or `lineitem` scope). Only if the
     lookup misses and `lineitem` write scope is held — and avoiding `POST` duplicate creation on
     `PENDING_LINK` unless lookup misses — create the lineitem via `POST context.ags_lineitems_url`.
     Persist the resolved `EventLineItem.lineitem_url` and promote `PENDING_LINK -> ACTIVE` (never
     promoting `DISABLED`) **before** acquiring the `AgsScoreJob` row lock (maintaining strict
     `EventLineItem -> AgsScoreJob` lock order); if no lineitem URL is available, mark the job
     `SKIPPED` (`error_code="missing_lineitem"`).
   - **Multi-context privacy filter & user mapping:** before sending any score to
     `line_item.context`, verify `user` either has an active `Enrollment` (or active space
     membership) on the `Course` linked to `line_item.context` or holds a `LaunchGrant` for
     `(user, context=line_item.context)` valid at the job's timestamp
     `(issued_at <= job.event_timestamp <= expires_at)` (so logging out during the 1-second
     coalesce window does not skip a valid check-in), and resolve `userId` from
     `LTIIdentity(registration=context.deployment.registration, user=user).subject`. Otherwise mark
     `AgsScoreJob` `SKIPPED` (`not_in_context` / `no_lti_identity`) without calling the platform.
   - **Payloads:** `PRESENT` sends `scoreGiven: 1.0`; `VOIDED` sends `scoreGiven: 0.0`, both with
     `scoreMaximum: line_item.score_maximum`, `activityProgress: "Completed"`,
     `gradingProgress: "FullyGraded"`, `timestamp` (UTC ISO 8601 from monotonic `event_timestamp`),
     and `userId`.
   - **Race-free job claiming, hung recovery, & post-HTTP revision check:**
     - Claim due jobs (`status=QUEUED`, `not_before <= now`, `line_item__status=ACTIVE`,
       `registration.enabled=True`) using `select_for_update(skip_locked=True, of=("self",))`,
       setting `status=RUNNING`, `claimed_at=now`, and recording `claimed_revision = job.revision`
       before releasing the transaction for HTTP I/O. Recover hung `RUNNING` jobs whose
       `claimed_at <= now - 30 min` back to `QUEUED` (matching `SyncJob` stale-claim recovery).
     - In **both** 2xx success and 4xx/5xx/skip post-HTTP transactions, lock the `AgsScoreJob` row
       and check `locked.revision != claimed_revision`: if superseded while HTTP was in flight,
       transition `status = QUEUED, claimed_at = None, attempts = 0, finished_at = None, error_code = "", error_detail = ""`
       so the newer state is sent next without out-of-order overwrites. Otherwise on 2xx set
       `status = SUCCEEDED`, `last_sent_timestamp = job.event_timestamp`, `finished_at = now`.
   - **Retry & terminal 4xx/5xx classification:**
     - Transient failures (`408`, `409`, `429`, `5xx`, transport/timeout errors) increment
       `attempts` and requeue with exponential backoff up to max attempts (`FAILED` once exhausted).
     - Persistent `401` after the single forced token-refresh retry marks `status = FAILED`
       (`error_code = "auth_failed"`) with bounded `error_detail`.
     - Non-retryable client/schema errors (`400`, `403`, `404`, `415`, `422`) mark
       `status = SKIPPED` with bounded `error_code` / `error_detail` (never including PII or tokens).

4. **Strict lock order & worker/purge integration** (`service/src/engage/events/services.py`,
   `connectors/management/commands/engage_sync.py`,
   `accounts/management/commands/engage_purge_expired.py`):
   - **Strict lock order:** refactor `void_attendance` and `restore_attendance` to read
     `(event_id, registration_id)` unlocked first, and update `_attempt_self_check_in`,
     `check_in_registration`, `void_attendance`, and `restore_attendance` in
     `service/src/engage/events/services.py` so every function acquires row locks strictly in order
     **`Event → Registration → Attendance → EventLineItem → AgsScoreJob`** inside
     `transaction.atomic()`, using `of=("self",)` on `select_related` queries.
   - **Coalescing & monotonic timestamps:** for every `EventLineItem` on the event with
     `status in (PENDING_LINK, ACTIVE)`, lock/coalesce `AgsScoreJob`:
     - On `restore_attendance`, compute `event_timestamp` using current monotonic `now`
       (`max(now, prev + 1s)` 1-second resolution against `last_sent_timestamp` / previous
       `event_timestamp`, never `checked_in_at`).
     - If the locked `AgsScoreJob` is currently `status == RUNNING`, **keep `status = RUNNING`**
       (never flip `RUNNING` back to `QUEUED`), increment `revision = F("revision") + 1`, and
       update `target_state`, `event_timestamp`, and `not_before = now + 1s`.
     - If the locked `AgsScoreJob` is not `RUNNING` (`QUEUED`, `SUCCEEDED`, `FAILED`, `SKIPPED`),
       set `status = QUEUED`, increment `revision = F("revision") + 1`, update `target_state`,
       `event_timestamp`, `not_before = now + 1s`, and reset `attempts = 0`, `claimed_at = None`,
       `finished_at = None`, `error_code = ""`, `error_detail = ""`.
   - **`engage_sync` (`--once` / `--loop`):** drains due `AgsScoreJob` rows (`not_before <= now`,
     `status=QUEUED`, `registration.enabled=True`, plus 30-min hung `RUNNING` recovery) alongside
     `SyncJob` rows, touching the worker heartbeat file after each job.
   - **`engage_purge_expired`:** purges terminal `AgsScoreJob` rows (`SUCCEEDED`, `FAILED`,
     `SKIPPED`) whose `finished_at <= retention_cutoff` in `BATCH_SIZE` batches.

### 8.4 Acceptance & Verification

- **Automated:** verified on SQLite (`make qa` -> `1474 passed, 23 skipped` PostgreSQL-only tests)
  and PostgreSQL 16 (`make test-postgres` -> `1497 passed`, `0` skipped), covering NRPS/AGS flows
  and PostgreSQL concurrency tests for 1-second coalescing, mid-flight `RUNNING` revision
  supersession (success and failure paths), 30-minute hung job recovery, strict lock order,
  `attach_lti_identity` adoption + `AgsScoreJob` transfer, and native-vs-NRPS
  `Course.lti_context` handover.
- **Full QA & migrations:** `make qa` passed (`ruff check .`, `mypy` across `139` source files,
  `frontend-api-check`, Biome `check src` on `95` files, `tsc --noEmit`, Vitest `7 files / 183 tests`,
  Vite production build), `uv lock --check` passed, isolated `tutor-plugin/tests` passed
  (`98 passed`), and `uv run --package engage-service python service/manage.py makemigrations
  --check --dry-run` reported `No changes detected`.
- **Playwright E2E:** Biome check on `frontend/e2e` (`22 files`) passed and the full Chromium
  suite passed (`198 passed`, including `e2e/deep-link.spec.ts` `12 passed` verifying the Deep
  Linking picker `"Create gradebook column for attendance"` toggle at `375 px` and `1280 px` in
  light and dark modes with Axe audits). Stubbed NRPS sync and AGS check-in / void / restore
  passback are verified by backend integration suites (`service/tests/test_nrps_adapter.py`,
  `service/tests/test_connectors_sync.py`, `service/tests/test_ags_passback.py`).
- **Independent review:** `stage8-reviewer` (`gemini-4-hydrogen-xhigh`) reviewed the Stage 8 diff
  and test evidence (`0` Critical, `6` Major, `6` Minor); all `12` verified findings were fixed and
  tested before Stage 8 completion (`9a47a73`).

**Completed commits (2026-11-22):** `d40b35b` (`docs: plan portable lti advantage nrps and ags`),
`0660d0b` (`feat: add lti advantage oauth2 client and dynamic registration scopes`),
`c50f3f7` (`feat: add portable lti advantage nrps 2.0 roster and space sync`),
`5de6144` (`feat: add lti advantage ags 2.0 attendance gradebook passback`), and
`9a47a73` (`fix: harden ags concurrency, advantage ssrf scope, and nrps validation`), followed by
Stage 8 completion doc updates.

---

## Stage 9 — Canvas Integration — DONE (2026-11-23)

**Goal:** Add full Canvas support alongside Open edX and Moodle — native Canvas REST v1
catalogue/roster/section sync, Canvas OAuth2 login provider (`data-theme="canvas"` automatic
preset), split-origin LTI launch fallback framing, Stage 2.8 multi-context browser test closure,
fake Canvas harness, and Chromium Playwright E2E coverage.

### 9.1 Pre-Stage 9 Closures (Stage 2.8 & Scoped LTI CSP)

- **Multi-context Playwright coverage (`frontend/e2e/course-context.spec.ts`, `support/lti.ts`,
  `service/src/engage/fake_lms/`):** Ensure `fake_lms` exposes a second mirrorable course, add a
  signed-in second-course launch helper in `lti.ts` (skipping `"Sign In as Learner"`), and verify
  launching two distinct courses sequentially preserves both active contexts in `/api/v1/auth/me/`.
- **Scoped LTI launch & login CSP (`service/src/engage/lti/views.py`, `test_lti_security.py`):**
  Replace `_lms_frame_policy()` (all-registrations query) so `login_view` and `launch_view` scope
  `frame-ancestors` to `settings.LTI_FRAME_ANCESTORS` + `_registration_frame_origins(registration)`
  plus `_safe_origin(launch.return_url)` in `launch_view`, verified with split-origin tests.

### 9.2 Canvas Connector & OAuth2 Login Provider

- **Connector schema (`service/src/engage/connectors/models.py`, migration `0010`, `connectors/services.py`):**
  - Add `Connector.Kind.CANVAS = "canvas"` (`"Canvas"`), enabling `engage.branding.PRESETS["canvas"]`
    auto-selection in `preset_from_connectors()` when Canvas is the sole enabled connector.
  - Add optional `Connector.external_account_id = CharField(max_length=64, blank=True, default="")`
    (blank uses `"self"` root account; explicit IDs validated against
    `^[A-Za-z0-9][A-Za-z0-9:_-]*$`). Validate `course_external_id` with the same single-segment
    pattern before REST path interpolation.
  - Restrict `Connector.clean()` so native LMS connectors (`openedx`, `moodle`, `canvas`) accept
    only LMS-native `LoginProvider` kinds (`oidc`/`saml` attach through `LTIRegistration`, never a
    native REST `Connector`).
  - Generalize `_require_https_for_moodle` to `_require_https_for_token_connectors` enforcing HTTPS
    on both `MOODLE` and `CANVAS` URLs outside `DEBUG`.
  - Keep `Capability.LTI_SUBJECT_IS_USER_ID` excluded from `CanvasConnectorAdapter`; request
    `"custom": {"canvas_course_id": "$Canvas.course.id"}` in `lti/registration.py` and avoid
    creating 404ing opaque `context.id` `Course` rows on `CANVAS` connectors when unmapped.
- **Canvas REST v1 adapter (`service/src/engage/connectors/adapters/canvas.py`, `connectors/http.py`):**
  - Capabilities: `{COURSE_CATALOGUE, ENROLLMENTS, COURSE_STAFF, GROUPS, USER_IDS_IN_ROSTER}`.
  - Uses institutional scoped Bearer access token (`Authorization: Bearer <secret>`) via
    `ConnectorHttpClient(..., authenticate=False)` (never persisting static Bearer tokens into
    `FileBasedCache`) with exact `fullmatch` regex allowlists for Canvas course, enrollment, and
    section paths only.
  - `iter_courses()`: paginated `GET /api/v1/accounts/{account_id}/courses?include[]=term&per_page=100`,
    mapping `str(id)` -> `external_id`, `name` -> `title`, `course_code` -> `short_code`,
    course dates falling back to `term.start_at`/`term.end_at`, skipping deleted courses.
  - `get_course(external_id)`: `GET /api/v1/courses/{id}?include[]=term` returning `None` only on
    `404` or `workflow_state == "deleted"`, raising `ConnectorHttpError` on `401`/`403`.
  - `iter_enrollments(course_external_id)`: paginated
    `GET /api/v1/courses/{id}/enrollments?per_page=100`, caching up to `max_enrollments + 1` rows
    on the adapter instance for `iter_groups()`, mapping `StudentEnrollment` -> `"learner"`,
    `TeacherEnrollment` / `TaEnrollment` / `DesignerEnrollment` -> `"teaching_staff"`, and
    excluding `ObserverEnrollment`. Uses `str(enrollment["user_id"])` as `external_user_id`.
  - `iter_groups(course_external_id)`: fetches `/api/v1/courses/{id}/sections?per_page=100` for
    section metadata (`CourseGroup(kind="section")`) and groups cached enrollments by
    `course_section_id`.
  - Move shared RFC 8288 `_extract_next_link` helper from `lti_nrps.py` into `connectors/http.py`;
    pass `params=None` on `next` URLs with same-origin checks, cycle detection, and page caps
    aligned to `ENGAGE_SYNC_MAX_ENROLLMENTS`.
- **Canvas OAuth2 login & shared LTI seams (`identity/`, `lti/`, `engage_doctor.py`):**
  - Add `("canvas", "Canvas")` to `LoginProvider.PROVIDER_KINDS`; add `uses_pkce` and optional
    `nonce` support to `OAuthAdapter` (`CanvasOAuthAdapter.uses_pkce = False`,
    `OAuthAttempt.code_verifier` blankable).
  - `/login/oauth2/auth` -> guarded `/login/oauth2/token` (`scope=/auth/userinfo`), making
    `/api/v1/users/self/profile` best-effort enrichment (failing closed if returned `id` conflicts)
    and discarding user access/refresh tokens immediately.
  - Extract a single shared kind-aware `login_provider` / `issuer` helper for `lti/admin.py`,
    `lti/registration.py:_check_invite_provider_matches_issuer`, `lti/services.py:approve_registration`,
    and `approve_confirmation.html` (strict same-site for `openedx`/`moodle`; explicit
    `https://canvas.instructure.com` split-issuer allowance for `canvas`; institutional `oidc`/`saml`
    never matched to LMS origin and excluded from frame-origin / `return_url` / service-origin trusts).
  - Update `engage_doctor.py` and `test_branding.py` (`"canvas"` preset).

### 9.3 Canvas Fake Harness, E2E & Review

- Update `service/tests/dr_support.py` Canvas DR config to support `sso.canvaslms.com` and
  split-origin tests.
- Add `service/src/engage/fake_canvas/` strictly gated behind `ENGAGE_TEST_FAKE_CANVAS=1` + `DEBUG=1`
  (with `test_deployment.py` refusal checks, `project/urls.py` SPA catchall exclusion, and
  `vite.config.ts` proxy) serving Canvas OAuth2 and REST v1 (`Link` pagination, sections,
  `ObserverEnrollment` filtering).
- Add Playwright Chromium E2E spec (`frontend/e2e/canvas-flow.spec.ts`, calling `reseedDemoData()`
  afterwards) verifying `"canvas"` preset at `375 px` & `1280 px`, Axe accessibility, Canvas OAuth
  login, and course sync visibility.
- **Independent review:** `gemini-4-hydrogen-xhigh` reviewed each milestone (9.1, 9.2, 9.3) and returned `PASS` after all findings were fixed (`1b9549f`, `3fc9517`, `8693426`), verified with PostgreSQL 16 (`1589 passed`), `make qa`, and Playwright Chromium.

---

## Stage 10 — Institutional SAML 2.0 & Generic OIDC Login Providers — DONE (2026-11-24)

**Goal:** Support campus-wide institutional authentication (`OIDC` and `SAML 2.0`) alongside
LMS-native login providers, binding safely via browser-session `PendingLaunch` adoption without
equating upstream IDs or breaking multi-context `SameSite=Lax` sessions.

### 10.1 Dependencies, Schema Refactor, Unified Login Initiation & Generic OIDC

- **Dependencies (`service/pyproject.toml`, `pyproject.toml`, `uv.lock`):**
  - Bump `"authlib>=1.6.9,<2"` (fixes GHSA-m344-f55w-2m6j) and `"cryptography>=45"`.
  - Add `"signxml>=5.3,<6"` and `"lxml>=6.1,<7"` (binary wheels; no apt `xmlsec` packages in
    `service/Dockerfile`).
- **Schema & constraints (`service/src/engage/identity/models.py`, migration `0006`):**
  - Add `("oidc", "OIDC (Institutional)")` and `("saml", "SAML 2.0 (Institutional)")` to
    `LoginProvider.PROVIDER_KINDS`.
  - Add `issuer` (`URLField`), `discovery_url` (`URLField`), and `scopes` (`CharField(default="")`,
    defaulting `"openid profile email"` in `clean()`/`OidcIdentityAdapter` only for `oidc`). Allow
    blank `base_url` / `client_id` for `oidc`/`saml` with scoped uniqueness constraints (`lms`
    `(kind, base_url, client_id)` and `oidc` `(issuer, client_id)`), and enforce kind-aware
    `https://` and `client_secret` rules (never required/allowed for `saml`).
  - Parameterize `validate_secret_env_name(..., field_name=...)`; add `OAuthAttempt.nonce` and make
    `OAuthAttempt.code_verifier` blankable.
- **Shared initiation/completion seams (`identity/views.py`, `lti/views.py`):**
  - Extract shared `initiate_provider_login` used by BOTH `login_initiate_view` and
    `lti/views.py:continue_view` so LTI-launched `oidc` (`nonce`), `canvas` (`uses_pkce=False`),
    and `saml` logins all flow through one code path.
  - Extract shared `complete_provider_login` checking `pending_launch.expires_at > now` (not
    `.is_valid`, because `continue_view` sets `consumed_at` pre-redirect) and `registration`'s
    `login_provider_id == provider.pk`, capping/validating profile string lengths cleanly before
    PostgreSQL writes while rejecting overlong immutable `external_user_id` (`> 255`) without
    truncation.
- **Generic OIDC adapter (`identity/adapters/oidc.py`):**
  - Fetch Discovery and JWKS strictly through `http_guard.guarded_request` with bounded caching;
    compare `metadata["issuer"] == provider.issuer` verbatim (preserving valid trailing-slash
    issuers); vet discovered endpoints with `parse_target(..., allow_http=...)`.
  - Verify ID token via `PyJWT` (`RS256..PS512` asymmetric allowlist, JWK `kty`/`use` check, single
    JWKS refetch on unknown `kid`, `iss`/`aud`/`azp` whenever present/`exp`/`nbf`/`iat`/`nonce`,
    non-empty `sub` `<= 255`), with guarded UserInfo `sub` cross-check. Extend `LoginProviderAdmin`
    and `engage_doctor`.

### 10.2 Institutional SAML 2.0 Service Provider

- **Models (`service/src/engage/identity/models.py`, migration `0007`, `engage_reencrypt_secrets.py`,
  `engage_doctor.py`, `engage_purge_expired.py`):**
  - `SAMLProviderConfig` (`OneToOneField` to `LoginProvider`): `idp_entity_id`, `idp_sso_url`,
    `idp_x509_cert_pem`, `idp_x509_cert_rollover_pem`, optional `sp_entity_id`, `sp_x509_cert_pem`,
    `sp_private_key_env` / `sp_private_key_encrypted`, `authn_requests_signed`,
    `want_assertions_signed` (`True`), `want_response_signed` (`False`), `nameid_format`,
    `subject_attribute`, `username_attribute`, `email_attribute`, `display_name_attribute`,
    `clock_skew_seconds` (`0..300`, default `120`). Enforce DB
    `CheckConstraint(Q(want_assertions_signed=True) | Q(want_response_signed=True))` plus `clean()`
    validation for PEM certs, non-transient `NameID` without `subject_attribute`, and SP key/cert
    pairing. Include `sp_private_key_encrypted` in `engage_reencrypt_secrets` and `engage_doctor`.
  - `SAMLAttempt`: `provider`, `request_id` (unique per provider), `relay_state_hash` (`unique`),
    `browser_binding_hash`, `pending_launch` (`related_name="saml_attempts"`), `next_path`,
    `expires_at`, `consumed_at`, plus short-lived completion handoff fields for same-site 303.
  - `SAMLReplay`: `(provider, token_id_hash)` unique constraint hashing `"assert:"` / `"resp:"`
    prefixed IDs through `NotOnOrAfter + clock_skew_seconds`. Wire cleanup into
    `engage_purge_expired.py` (including excluding active `saml_attempts` on `PendingLaunch` purge).
- **2-Hop Hardened SAML SP (`service/src/engage/identity/saml.py`, `views.py`, `urls.py`):**
  - `GET /auth/saml/metadata/<provider_id>/`: emits SP metadata XML under `ENGAGE_PUBLIC_BASE_URL`
    (catching `PublicUrlNotConfiguredError` cleanly).
  - `GET /auth/login/<provider_id>/` (via `initiate_provider_login`): emits HTTP-Redirect
    `AuthnRequest` using raw DEFLATE (`wbits=-15`), optional RSA-SHA256 signature over exact encoded
    query bytes, and flow-binding cookie (`allow_insecure = settings.DEBUG or ENGAGE_INSECURE_LOCAL`,
    no `__Host-` prefix when insecure, `append_correlation_binding`).
  - `POST /auth/saml/acs/<provider_id>/` (`@csrf_exempt`, `@xframe_options_deny`, `@never_cache`,
    `@sensitive_post_parameters`, `@sensitive_variables`): rejects oversized payloads (`> 512 KiB`),
    parses with `lxml` (`resolve_entities=False`, `no_network=True`, `load_dtd=False`), rejects
    `docinfo.doctype` and any `Comment`/`ProcessingInstruction` nodes, validates `SAMLAttempt` + flow
    cookie + `StatusCode` + `Destination`, enforces document-wide unique `ID`/`Id`/`id`/`xml:id`,
    rejects `EncryptedAssertion`/`EncryptedID` and `!= 1` `Assertion`, allows `<ds:Signature>` only
    at `/samlp:Response/ds:Signature` and/or `/samlp:Response/saml:Assertion/ds:Signature` (`1..2`
    total), verifies **every** signature with `signxml.XMLVerifier` (`SignatureConfiguration`
    pinning BOTH asymmetric `signature_methods` and SHA-256+ `digest_methods`, `expect_references=1`,
    `URI == f"#{target_id}"`, pinned IdP certs only), reads claims solely from `signed_xml` (with
    no-child-element `"".join(itertext())`), records `SAMLReplay`, and returns `303 See Other` to
    **`GET /auth/saml/complete/<token>/`** where `SameSite=Lax` `sessionid` completes login via
    `complete_provider_login` without losing multi-context grants.

### 10.3 Fake SSO Harness, Security/E2E Tests & Stage 10 Review

- Security unit tests (`service/tests/test_identity_oidc.py`, `service/tests/test_identity_saml.py`):
  OIDC SSRF/alg/trailing-slash/`nonce`/`azp`/`kid` rotation; SAML XSW, comment-truncation,
  dual-signature, `ID`/`Id`/`id`/`xml:id` collision, `DOCTYPE`/XXE, SHA-1 rejection, untrusted
  `KeyInfo`, wrong `Audience`/`Recipient`/`InResponseTo`, expired conditions, replay, rollover cert
  rotation, 2-hop `SameSite=Lax` multi-context preservation, `engage_purge_expired`,
  `engage_reencrypt_secrets`, and `engage_doctor`.
- Update `frontend/src/components/auth/LoginPage.tsx` fallback copy (`"Use your institution or LMS
  account."`); add `ENGAGE_TEST_FAKE_SSO=1` + `DEBUG=1` fake OIDC & SAML IdP endpoints (`urls.py`,
  `vite.config.ts`, `playwright.config.ts` with `ENGAGE_DR_ALLOW_PRIVATE_HOSTS=1`,
  `test_deployment.py`) and `frontend/e2e/sso-providers.spec.ts` (with `reseedDemoData()`).
- **Independent review & verification receipts (2026-11-24):** `gemini-4-hydrogen-xhigh` reviewed 10.1 (`7842058`), 10.2 (`1451c57`), and 10.3 (working tree + cross-cutting Stage 9–10 + CI fixes), returning `PASS` across all milestones. Final verification after all edits: `make test-postgres` on PostgreSQL 16 (`1645 passed`), `make qa` (`ruff check .`, `mypy` `166` files, SQLite `pytest` `1622 passed, 23 skipped`, `make frontend-api-check`, Biome `95` files, `tsc --noEmit`, Vitest `7 files / 183 tests`, `vite build`), `uv lock --check`, `makemigrations --check --dry-run`, isolated `tutor-plugin/tests` (`98 passed`), `make compose-config`, and full Playwright Chromium (`205 passed`, including `canvas-flow.spec.ts` and `sso-providers.spec.ts`).

---

## Phase C (post-implementation) — BUILT on local branch `phase-c` (2026-12-01)

**Goal:** Ship the post-Stage-10 student and officer features on a local branch. Not pushed; no CI
run and no tags. Code at `44f523c`.

### Features

- **C1 Waitlists:** full events take a waitlist with offers; a student sees their place and can
  leave it; officers see waitlisted students on the roster's Waitlist tab.
- **C2 Recurring events:** rule-based series; "this and following" split; series dates start as
  drafts and "Publish all dates" publishes the upcoming ones.
- **C3 QR check-in:** officer "Present" screen with a room code; the check-in PIN is hidden until
  "Show PIN" is tapped.
- **C4 Media upload:** club logo and cover images, re-encoded to WebP; `filesystem` or `s3` storage.
- **C5 Notifications and reminders:** inbox and email notices for event changes, 24-hour and 1-hour
  reminders (fixed windows, not settings), one-click unsubscribe, and notification preferences.
- **C6 Announcements:** club announcements for all active members or for officers only, with inbox
  and email fan-out.
- **C7 Calendar feed polish:** feed links kept encrypted so My activity can show them again; public
  campus and club feeds behind `ENGAGE_PUBLIC_CALENDAR`.
- **C8 Follow, interest, filters and search:** follow clubs, mark interest in events, list filters,
  and PostgreSQL full-text plus contains search.

### Decisions (owner can veto)

- Series split ("this and following") pairs dates by their position in the rule; registrants on a
  moved date move with it and get the update notice.
- Series dates are created as drafts; "Publish all dates" publishes upcoming drafts.
- Check-in PIN hidden on the Present screen until the officer taps "Show PIN".
- Room codes up to about 5 minutes old answer "expired" and do not count toward the event lockout.
- Search: PostgreSQL full-text computed on the fly plus contains match; no `unaccent`, no GIN index,
  no stored vector (no extension migrations). Accented and unaccented spellings do not match.
- S3 media keeps the default `file_overwrite` (content-hash names); the purge skips files another
  row uses.
- Compose now requires `ENGAGE_SECRETS_KEY` (fails before start).
- Follow is clubs only; followers hear about campus-audience events of listed active clubs.
- Public calendar feeds are off unless `ENGAGE_PUBLIC_CALENDAR=1`.

### Verification receipts (2026-12-01, at `44f523c`)

- `make lint`, `make typecheck` (235 files), `make test` (SQLite) `2376 passed,
  44 skipped`; `make test-postgres` (PostgreSQL 16) `2420 passed`; `make frontend-qa` (Biome 143 files,
  Vitest `332` tests, `tsc -b` and `vite build`); `make frontend-api-check`; `uv lock --check`;
  `migrate --check`; `makemigrations --check --dry-run` (`No changes detected`); `make tutor-plugin`.
  All exited 0.
- Upgrade from release candidate `2b6efcb` to HEAD on a fresh PostgreSQL 16 database: every seeded
  row count unchanged and `migrate --check` passed. Run through a wrapper because the script's
  default baseline guard rejects any baseline with connectors migrations (see follow-ups).
- Playwright Chromium (`--project=chromium`, three shards): `232 passed`, no retries needed.
  WebKit (three shards): `173 passed`, `59 skipped` by design (Chromium-only specs and visual
  baselines).

### Follow-ups (medium and low, not fixed)

Platform:
- Announcement fan-out holds the Announcement row lock in one transaction; removal and edit wait
  behind a very large fan-out (batch it later).
- Unattached uploads are publicly served for up to 30 days; the upload size check runs after body
  parse; deleting a `MediaAsset` in admin leaves its file; the notification purge has no
  `created_at` index, and `ReminderDispatch` rows are never purged.
- Emails have no visible unsubscribe or manage link in the body (header only).
- Narrow races: an email already RUNNING when an announcement is removed can still send;
  `_send_reminder` is unlocked (cancel or reschedule racing the worker can send one stale reminder);
  truly concurrent new-event fan-outs can duplicate inbox rows (emails dedupe).
Events:
- Editing a single series date through the plain event edit or admin does not mark it detached.
- Capacity can be lowered below REGISTERED + OFFERED seats.
- Waitlisted or offered people get a CANCELLED entry in their personal feed when the event is
  cancelled.
- No notice when an officer removes someone from the waitlist or an offer expires; no notice when
  an offer deadline is clamped to a moved start.
- Split edge cases: a kept registered leftover can share an instant with a moved date; a deleted
  draft slot can be re-created by a later split; cancelled dates outside a shortened rule can be
  re-created by a later, longer split; "cancel this event" still works on a started date.
- Unregistered published dates are deleted on split or cancel (they vanish from subscribed
  calendars).
- Draft series dates cannot be cancelled from the UI; no edit-event screen exists in the frontend
  (scope choice only on cancel).
- Deactivated (not erased) users keep their waitlist place.
- Migration `events/0008` stops an upgrade when plaintext PINs exist and no `ENGAGE_SECRETS_KEY` is
  set (deliberate, documented).
C7 and C8:
- Tutor's bundled Caddy logs full feed URLs (README has a filter snippet; not automated).
- Feed tokens created before C7 need "create a new link" to be shown again.
- No date-range picker UI (the API supports `from` and `to`).
Tests and tooling:
- Club-profile visual baselines load external Unsplash images.
- Intermittent 5-second heading timeouts in visual accessibility checks were seen during fix runs
  (none in the 2026-12-01 gate run).
- `service/scripts/verify_upgrade.py` defaults to baseline `238bfa6`, which predates Stage 6. Its
  guard requires the baseline to have no connectors migrations, so a post-Stage-6 baseline such as
  `2b6efcb` is rejected. The 2026-12-01 run used a scratchpad wrapper that relaxed only that guard.

---

## Phase D (post-implementation) — BUILT on local branch `phase-d` (2026-12-01)

**Goal:** Ship the post-Phase-C club governance and event approval features on a local branch. Not
pushed; no CI run and no tags. Code at `da7e278` (75 commits on top of phase C `44f523c`).

### Features

- **D1 Terms:** academic terms with inclusive dates, managed in admin.
- **D2 Club registration and renewal:** students apply to start a club, founders confirm, staff review; renewal windows and a grace period, after which a club goes inactive with its data kept.
- **D3 Officer positions and terms:** positions with unique titles; officers appointed to terms through the appoint-officer API; term end demotes officers and digests clubs with no officers to staff.
- **D4 Event questions and waivers:** RSVP questions (text, choices, agreements with waiver text) answered at RSVP and shown on the roster; answers purged after `ENGAGE_EVENT_ANSWER_RETENTION_DAYS`.
- **D5 Event approval and co-hosting:** `ENGAGE_EVENT_APPROVAL` sends officer-published events to a staff review queue; an active listed club can co-host an event.

### Decisions (owner can veto)

- Approval mode is `none`, `campus_audience` or `all`. Staff publishing always skips review, and a mode change applies to later publishes only. Series dates are reviewed per date, with one notice per series.
- A review carries the reviewer's `expected_updated_at`. Co-host and question edits count as event edits, so an older queue stamp is refused.
- Co-host officers can edit, publish, check in, see the roster and export. Only the hosting club's officers cancel, change co-hosts or run series operations. There is no accept step for co-hosts (cut).
- Renewal grace counts from the later of the term start and the window opening. A club created during a term counts as registered for it.
- Founders are added by exact email, so the lookup reveals whether an account exists. Adds are limited to 30 per hour per user (`club_founder` scope, `service/src/engage/project/settings.py`).
- Term overlap is checked in `Term.clean` (admin only, no database exclusion constraint). Positions are for clubs only, and titles are unique case-insensitively.
- After anyone answers a question, only `sort` and `required` can change, and deletes are refused.
- Staff can seat officers and members in an inactive club and reactivate it, which writes an approved renewal for the current term.

### Review fixes (club lane, before the gate)

- Late renewal no longer re-lapses. The founder minimum is rechecked at approval. Erasure declines pending applications. Club term rules skip course spaces.

### Upgrade caveat

- `organizations/0010` adds partial unique constraints on open application names and slugs (statuses `draft`, `submitted`, `changes_requested`). It fails if duplicates already exist. The feature is unreleased, so none are expected, but check before upgrading any install that ran this branch.

### Verification receipts (2026-12-01, at `da7e278`)

- Fix `da7e278` (`fix: count co-host and question changes as event edits for review`): the two new regression tests in `test_event_review.py` failed before the fix (the stale approval returned 200) and pass after it.
- `make lint` exit 0; `make typecheck` exit 0 (244 files); `make test` (SQLite) exit 0: `2605 passed, 51 skipped`.
- `make test-postgres` on a fresh PostgreSQL 16 container: first run failed (`make` Error 1), `1 failed, 2655 passed`. The failure was `test_authenticated_pushes_are_rate_limited` (see follow-ups). Identical rerun exit 0: `2656 passed`.
- `make frontend-qa` exit 0 (Biome, `tsc`, Vitest `414` tests in 28 files, `vite build`); `make frontend-api-check` exit 0; `uv lock --check` exit 0; `makemigrations --check --dry-run` exit 0 (`No changes detected`); `make tutor-plugin` exit 0.
- Upgrade from release candidate `2b6efcb` to HEAD on a fresh PostgreSQL 16 database, through the wrapper pointed at the phase D worktree: every seeded count unchanged (users 8, organizations 4, memberships 17, events 7, registrations 2, attendance 1) and `migrate --check` passed.
- Playwright Chromium, four shards: `236 passed`, `2 skipped` (the two approval-only tests, which run only with approval on), no failures. Approval spec with `ENGAGE_E2E_EVENT_APPROVAL=all`: `3 passed`. No snapshot was regenerated.
- WebKit, four shards (report only): `175 passed`, `63 skipped` by design (visual baselines 56, approval 3, waitlist 2, questions 1, series 1), no failures.

### Follow-ups (not fixed)

Events and questions:
- A required question added after RSVPs is not asked of existing registrants. Owner decision pending.
- Question validation errors on event create come back as flat keys without the question index. `EventQuestion.options` is typed `unknown` in the OpenAPI schema. The roster endpoint is annotated with `EventDetail`, and the frontend hand-types the answers.
- No browser test covers waitlist-with-questions or per-question server errors. The visual and axe runs never render the question editor, the RSVP sheet or roster answers.
- Co-host officers of members-only events can RSVP and self check in, a side effect of manager visibility. Decide whether that is intended.
- Cut: re-review of time or place after approval; staff are not notified of new submissions.
- A worker crash between demotion and the digest loses the staff notice. The privacy export omits seat fields.
- `test_course_space_constant_queries` seeds 40 rows for course 2, not 50, to stay within SQLite's 999-parameter cap. A per-row query would still show as 30 extra queries.

Clubs:
- No browser appointment UI. Positions and terms are set only through the appoint-officer API.
- No guard against staff approving their own application. No founder removal. No staff notice on new submissions. The founder lookup still reveals account existence, within its 30-per-hour limit.
- No constitution upload, no pre-grace reminders, and "officers confirmed" appears only in the audit log. There is no successor or handover flow. Inactive clubs are not told when the next window opens.
- Club visual baselines include a "1 new" bell badge from the seed `new_event` notice (seed drift).

Tests and tooling:
- `test_authenticated_pushes_are_rate_limited` (LTI connect, not phase D code) failed once in the first PostgreSQL run, at `service/tests/test_platform_connect.py:364`, with `assert 401 == 200` on the third authenticated push. It passed on an identical rerun and in 30 of 30 isolated runs. The cause is not found. The test patches the process-wide `time.time`; the next step is to log the `ConnectError` code when it fails.
- `npm install` reports one moderate npm audit finding. It is not triaged in this gate.
- `service/scripts/verify_upgrade.py` still defaults to a pre-Stage-6 baseline (phase C follow-up).

---

## Phase E (post-implementation) — BUILT on local branch `phase-e` (2026-12-01)

**Goal:** Ship the staff and officer reports, the involvement record with share links, and badges
phase 1 on a local branch on top of phase D. Not pushed; no CI run and no tags. Code at `b113ca3`
(49 feature and review commits on top of the phase D docs `5e96b74`, then 3 gate commits).

### Features

- **E1 Reports:** new `reports` app. Daily campus and organization rollups (`CampusDailyStats`,
  `OrgDailyStats`) are built by the worker: 30 new days per pass, and the last 7 days are recomputed
  hourly. `engage_rollup_stats` backfills. Staff use `/manage/reports` (`GET /api/v1/reports/campus/`);
  officers use `/clubs/<slug>/reports`. Course-space reports are API only.
- **E2 Involvement record:** `/me/record` shows clubs, attended events and officer seats by term, with
  a print view. Learners share a read-only link (`/record/<token>`, data from
  `GET /api/v1/record/<token>/`), up to five live at a time. Only a hash of the token is stored; the
  public page is `noindex` and `no-store`. Past officer seats are kept in `OfficerTermRecord`.
- **E3 Badges, phase 1:** new `badges` app. Staff manage badge classes and their rules in the admin. A
  nightly pass awards badges and notifies each award (at most 500 per pass, resumed the next night).
  Awards show on the record and in `GET /api/v1/me/badges/`, are included in personal exports and are
  erased with the account. Revoking an award is a separate action.

### Decisions (owner can veto)

- `share_course_signals` is applied as a data filter in course-space rollups, so those counts differ
  from the attendance summary for opted-out learners.
- A co-hosted event counts for the host club only (the plan said both).
- Breakdowns hide counts of 1 to 4, with no complementary suppression. Organization reports are not
  suppressed, since managers already see the roster; campus breakdowns are.
- `active_members` for past days is approximate, because there is no membership history.
- Leaving a club records no date, and rejoining collapses to one row. The record excludes course
  spaces, staff-removed memberships, and pending or declined requests. Open-club joins count only once
  `decision_at` is set.
- Badge evaluation stops once a club is archived or inactive.

### Review fixes (before the gate)

- E1/E2: open joins set `decision_at` (`organizations/0013` backfills it from the audit log); past
  officer seats are snapshotted on re-appointment, leave and demotion; public records drop club slugs
  and cancelled events; report CSV downloads have their own throttle scope (`report_export`); revoked
  and expired record links are purged after 30 days.
- E3: revoke needs change permission; future-term seats do not count; a member term counts only when
  it covers the term midpoint; a voided check-in deletes its award; each badge is evaluated in
  isolation; the nightly pass is capped and resumes; attendance evidence is given only when the full
  count is read.
- Visual baselines: the header bell is masked, and admin screens wait for the Manage menu
  (`c1476e1`, `644c44c`).

### Upgrade caveat

- `organizations/0012` was amended in place while unreleased, so a dev database that ran the earlier
  0012 needs a reset. The release candidate `2b6efcb` stops at `organizations/0003`, so its upgrade
  applies 0004 to 0013 and `badges/0001` and `0002`.

### Verification receipts (2026-12-01, at `b113ca3`)

- Visual: 22 baselines at 375 px regenerated (`b113ca3`) and each reviewed. The 1280 baselines are
  within the 1% tolerance and are unchanged. Clean Chromium visual runs: `59 passed` with one 5 s load
  timeout (not a pixel diff), then `60 passed`. In the full shard run every screenshot passed; its one
  axe failure is listed below. A later visual run that recorded the dev server's working directory
  (`60 passed`) ran from this worktree. The earlier runs have no such record.
- `make lint` exit 0. `make typecheck` exit 0 (270 files).
- `make test` (SQLite) exit 0: `2758 passed, 54 skipped`.
- `make test-postgres` on a fresh PostgreSQL 16 container exit 0: `2812 passed`.
- `make frontend-qa` exit 0 (Biome, `tsc`, Vitest `452` tests in 32 files, `vite build`).
  `make frontend-api-check` exit 0. `uv lock --check` exit 0. `makemigrations --check --dry-run` exit 0
  (`No changes detected`). `make tutor-plugin` exit 0.
- Upgrade from `2b6efcb` to HEAD on a fresh PostgreSQL 16 database, through the wrapper pointed at the
  phase E worktree: every seeded count unchanged (users 8, organizations 4, memberships 17, events 7,
  registrations 2, attendance 1) and `migrate --check` passed. `organizations/0013`, `badges/0001` and
  `badges/0002` are recorded as applied.
- Playwright Chromium, full run in three shards: `246 passed`, `2 skipped` (approval-only tests), and
  one axe failure (check-in modal, light) that passed on both reruns. Approval spec with
  `ENGAGE_E2E_EVENT_APPROVAL=all`: `3 passed`.
- WebKit, full run in three shards (report only): `182 passed`, `0 failed`, `67 skipped` by design
  (visual baselines 60, approval 3, waitlist 2, questions 1, series 1).

### Follow-ups (not fixed)

- Owner decisions still open: the `share_course_signals` filter, co-host counting, and the 1 to 4
  suppression rule (see Decisions).
- No course-space reports UI. `active_members` is approximate for past days.
- Badges: the shared record shows the award id (a random UUID). Evidence still scans officer and
  membership rows in Python, and can cite a voided check-in when the award still qualifies.
- Flakes seen in this gate, not fixed:
  - The `check-in-modal` axe check (light) once read the dialog mid-fade (foreground `#636568` on
    `#cfd0d1`, contrast 3.78). It passed on both reruns. Fix: wait for the dialog's opacity to reach 1
    before scanning.
  - Two first-load timeouts on a 5 s heading wait: `my-record` (dark, 375) and `clubs` (canvas preset,
    375). Both passed on rerun, and later runs passed them too.
  - Event detail presets: the pre-mask visual run passed these screens against the old baseline, which
    has no "Interested" button, while the current code renders that button for this seed. The
    refreshed baselines include it, and later runs agree, including one monitored run whose dev server
    on port 5173 ran from this worktree. The cause of the pre-mask result is not found, and that run's
    dev-server port was not recorded. Playwright discards Vite's output, so the logs cannot show the
    port.
- `test_authenticated_pushes_are_rate_limited` did not fail in this gate (SQLite and PostgreSQL passed).

---

## Phase F (post-implementation) — BUILT on local branch `phase-f` (2026-12-01)

**Goal:** Ship the platform-reach slice of `POST_IMPLEMENTATION_PLAN.md` section 7 on a local branch,
on top of phase E. Not pushed; no CI run and no tags. Code at `6366641` (the phase F base `890b0be`
plus one gate fix). Built: F1, F3, F4, F6. Not built, by owner decision: F2 (i18n and RTL), F5
(Brightspace and Blackboard), F7 (Kubernetes), F8 (LMS calendar sync).

### Features

- **F1 Installable app and web push:** the manifest comes from branding. The service worker caches the
  app shell only. Web push uses VAPID with a `PushSubscription` model (10 devices per user; the oldest
  is removed) and a `push` preference channel. Each device is checked for ownership. On iOS, push works
  only for an installed app (16.4+), and settings says so.
- **F3 API tokens and webhooks:** staff create `ApiToken`s with read-only public scopes; only the hash
  is stored. `WebhookEndpoint` deliveries run as jobs with HMAC-SHA256 signatures. The job queue
  retries them with exponential backoff, and an endpoint is auto-disabled after 10 failed deliveries.
  Their URLs go through `http_guard`, with a hard wall-clock deadline.
- **F4 Moodle follow-ups:** Moodle observers send signed change nudges to `POST /lti/platform/nudge/`,
  which queue deduplicated, rate-limited NUDGE sync jobs. A `moodle_core` login provider kind uses
  Moodle 5.3+ core OAuth 2 on new sites, so `local_oauth2` is not needed there. The plugin's privacy
  surface is unchanged: it stores no personal data.
- **F6 Content reports and moderation:** members report updates, events, and clubs or course spaces.
  An update with 3 open reports from current active members is hidden pending review. Its queued
  emails are held, though emails already sent cannot be recalled. Staff work a queue, the reporter is
  notified of the outcome, and each action is audited. Staff notes stay out of the club audit log.

### Decisions (owner can veto)

- API tokens and webhooks carry public data only. `read:attendance` and the write scopes are cut.
- Offline caching of events and passes is dropped, because it would show them on shared devices. The
  offline cache is the app shell only.
- `moodle_core` applies to new Moodle 5.3+ sites only. There is no account migration tool.
- Disconnecting leaves the `moodle_core` provider enabled, because the Moodle admin owns the OAuth client.

### Review fixes and gate fix

- Pushes for hidden or removed updates are skipped. A `moodle_core` OAuth block is ignored on connect.
  Disconnect leaves `moodle_core` on. Catalogue nudges are rate-limited. A far-future queued sync is
  pulled forward on a nudge.
- Gate fix `6366641`: a cohort nudge that arrived during a catalogue run, or within 10 minutes of one
  finishing, was dropped until the next scheduled sync. It now defers the catalogue job to the rerun
  window, and a running catalogue job still blocks a second concurrent run.

### Follow-ups (not fixed)

- Push: an edited update does not rewrite its queued push titles; a restored update does not resend
  its push; a push misconfiguration (keys that pass the check but are rejected by the push service)
  removes subscriptions.
- `http_guard` bounds the request but not DNS resolution.
- Iframe anonymous cleanup can clear a same-profile shell.
- `moodle_core` gives no name or email. `user_enrolment_updated` and role changes are not nudged.
- `Connector.clean` has no same-site check.
- Offline event and pass viewing needs a shared-device design before it returns.
- `scripts/moodle-dev.sh` installs Moodle 5.x with `composer install --no-dev` and Moodle 4.5 with no
  composer step, so PHPUnit is absent until dev dependencies are installed by hand. A `phpunit` path
  in the tooling is a follow-up.
- `scripts/moodle-dev.sh up --branch MOODLE_503_STABLE` failed once at the headless Dynamic
  Registration step (60 s `waitForFunction` timeout). The cause was not found. The same command passed
  on rerun (212 s), so it is classed as a flake. The failed stack was reset without reading its
  artifacts, so there is no screenshot.
- A queued catalogue job that was already due is not pushed back by a nudge. It can therefore start
  right after a running catalogue ends, inside the rerun window. That keeps the data fresh but is not
  rate-limited. This is consistent with the dedupe rule, so it is recorded here, not changed.
- Not covered by the phase notes and not verified in this gate: the F4 PHPMD TODO, HTTPS Deep Linking
  acceptance, and two consecutive nightly Moodle e2e runs.

### Verification receipts (2026-12-01, at `6366641`)

- Moodle plugin PHPUnit, `vendor/bin/phpunit --fail-on-warning --testsuite local_engage_testsuite`
  in the moodle-dev containers: Moodle 4.5.16 (PHPUnit 9.6.34) `OK (100 tests, 455 assertions)`;
  Moodle 5.3.1 (PHPUnit 11.5.56) `OK (100 tests, 455 assertions)`. Both runs exit 0. Both stacks were
  removed with their volumes.
- `make lint`: exit 0. `make typecheck`: exit 0 (296 files). `make test` (SQLite): exit 0,
  `3006 passed, 56 skipped`.
- `make frontend-qa`: exit 0 (Biome on 192 files, `tsc`, Vitest `498` tests in 37 files, build).
  `make frontend-api-check`: exit 0. `uv lock --check`: exit 0. `makemigrations --check --dry-run`: exit
  0 (`No changes detected`). `make tutor-plugin`: exit 0. Tutor plugin tests: exit 0, `161 passed`.
  Each component of `make qa` ran and exited 0; the single `make qa` target was not run.
- `make test-postgres` on a fresh `postgres:16-alpine` (PostgreSQL 16.15): exit 0, `3062 passed`, none
  skipped.
- Upgrade from `2b6efcb` to HEAD on a fresh PostgreSQL 16 database, through the wrapper pointed at the
  phase F worktree: every seeded count unchanged (users 8, organizations 4, memberships 17, events 7,
  registrations 2, attendance 1), and `migrate --check` passed. The check exits 0.
- Playwright Chromium, 8 shards (shards 6 and 7 hold no tests): exit 0 on every non-empty shard,
  `252 passed`, `2 skipped` (approval-only), 0 failed. `event-approval.spec.ts` with
  `ENGAGE_E2E_EVENT_APPROVAL=all`: exit 0, `3 passed`.
- WebKit, 8 shards (report only): exit 0 on every non-empty shard, `184 passed`, 0 failed, `70 skipped`
  by design (visual baselines 60, Chromium-only specs 10).
- Harness incidents, not test failures: Chromium shard 5's first attempt was stopped by its own 190 s
  `timeout` (exit 124), and its rerun with a longer timeout passed (`121 passed`). Shard 6's first
  attempt did not start, because the stopped backend still held port 8002 (`already used`). Its rerun
  ran no tests, because that shard holds none. The reruns overwrote the first attempts' logs, so these
  incidents are recorded only here.
- Moodle `moodle-dev up` on 5.3: one failure at the registration step, then a passing rerun (see
  follow-ups).
- Visual baselines: no snapshot changed, so none was regenerated.

---

## Roadmap (re-plan in detail before starting)

**R1 — Course-aware layer.** DONE as **Stage 6** above.

**R2 — Moodle.** Planned as **Stage 7** (`PARTIAL`: remote CI & HTTPS Deep Linking remain open).

**R3 — Portable LTI Advantage.** DONE as **Stage 8** above.

**R4 — Canvas integration.** DONE as **Stage 9** above (2026-11-23).

**R5 — Institutional SAML 2.0 & generic OIDC login providers.** DONE as **Stage 10** above (2026-11-24).

**Later.** Additional LMS REST adapters (e.g. Brightspace).

## Risks

- No demand validation yet; clubs-first competes with incumbents on their strongest features.
- First binding costs one OAuth redirect; it is silent only while the LMS session is live.
- Open edX JWT claim names and management-command flags must be confirmed on Verawood (2.2, 2.7).
- Moodle 4.5 has no built-in OIDC provider; Stage 7 depends on the third-party `local_oauth2` plugin (core OAuth 2 in 5.3+ is a follow-up).
- LTI-only fallback users have no standalone login until their platform gets a provider.
- Single maintainer: hold the scope line in the product decisions.
