# Engage handoff

Last updated: 2026-10-28. Read `IMPLEMENTATION_PLAN.md` for decisions and the step-by-step
plan; this file records where work stands and how to pick it up.

## Where things are

- Repository: `https://github.com/Danyal-Faheem/engage` (private), branch `main`.
- **Stages 0, 1, and 2 are DONE.** Stage 3 (Frontend rebuild) is next.
- Product direction (settled): open-source, self-hosted, one institution per install;
  React-only product UI; "Log in with your LMS" (Open edX OAuth2 first) with every LTI launch
  bound to the OAuth user; LTI-only fallback for platforms without a provider; launches open
  a new top-level tab; pre-1.0 installs are reset-only.

## What Stage 2 changed

- **Identity Data Models (`engage.identity`)**:
  - `LoginProvider`: Open edX OAuth2 configuration with `client_secret_env` and `internal_base_url` for internal container networking.
  - `ProviderAccount`: Links LMS numeric user IDs to internal `User` accounts without email-based matching.
  - `OAuthAttempt`: PKCE `code_verifier`, `state_hash`, session binding, and expiration tracking.
  - `PendingLaunch`: Ephemeral 5-minute launch handshake tracking with `token_hash` and `correlation_hash`.
- **OAuth2 & Account Resolution (`engage.identity.services`)**:
  - `OpenEdxOAuthAdapter`: Authlib PKCE client supporting public browser authorization and internal token/JWKS/user API endpoints (`http://lms:8000`).
  - Strict account resolution (`resolve_provider_user`, `attach_lti_identity`, `resolve_lti_only_user`) preventing email hijacking, orphan adoption without conflicts, and handling concurrent email collisions cleanly.
- **Authentication Endpoints & Session Hardening**:
  - `/auth/providers/`, `/auth/login/<provider_id>/`, `/auth/callback/<provider_id>/`, `/auth/logout/`.
  - Cookie security: `SESSION_COOKIE_SAMESITE = "Lax"`, `CSRF_COOKIE_SAMESITE = "Lax"`, `LOGIN_URL = "/login"`.
- **LTI Launch Flow Rewrite & Bearer Token Retirement**:
  - Stateless `POST /lti/launch/` produces `PendingLaunch` without touch to Django session; returns `303 See Other` (window) or framed landing page with signed continuation link.
  - Top-level `GET /lti/continue/<token>/` consumes token atomically, validates correlation token (cookie or fallback query param), establishes session, and issues `LaunchGrant`.
  - Fully retired `LTIBearerAuthentication`, `launch_bootstrap.html`, and `__ENGAGE_BOOTSTRAP__`.
- **Multi-Context Session Grants**:
  - `grant_for_context(request, context_id)` allows instructors and learners to navigate multiple course tabs in a single browser session without clobbering grants.
  - `AuthMeView` returns active session contexts (`contexts: [{id, title, label, elevated_until}]`).
- **Tutor Plugin Integration**:
  - LMS init task configures `engage_service` user and DOT application "Engage" with authorization-code grant and registered redirect URIs for both prod and dev.
  - Engage init task upserts `LoginProvider` (`internal_base_url="http://lms:8000"`) and connects default `LTIRegistration.login_provider`.
  - Demo course tarball LTI block sets `launch_target="new_window"`.
- **PostgreSQL Concurrency Hardening**:
  - Restricted outer join row locks using `select_for_update(of=('self',))` on `OAuthAttempt` and `PendingLaunch`.

## Verification at handoff

- `make lint` and `make typecheck` pass with zero warnings or errors across 70 source files.
- SQLite `make test`: 201 passed, 3 skipped (PostgreSQL-only concurrency tests).
- PostgreSQL `make test-postgres`: 204 passed, 0 skipped, 0 failed (concurrency, savepoint collision recovery, and row locking 100% green against PostgreSQL 16.4).
- Full stack `make qa`: backend Ruff lint + mypy strict typecheck + 201 pytest suite + Biome check (31 files) + tsc --noEmit + Vite production bundle passed.
- Stage 2 adversarial review and DeepCoder hardening completed across Phase 1 (P0) and Phase 2 (P1) remediations (ACT-01 through ACT-09):
  - `44b7bd4`: `fix: resolve tutor init task arguments, sequential lookups, and dev port origins`
  - `599fc1b`: `fix: resolve identity savepoints, inactive user checks, correlation, and csrf`
  - `dbf7b75`: `fix: harden non-dict api payloads, concurrency savepoints, and init syntax checks`

## Known state to be aware of

- **The frontend rebuild is next (Stage 3).** The mock data layer (`mockData.ts`, personas) and old bearer tokens in the frontend will be removed and replaced with the typed API client and real session authentication.
- Server-rendered org/event pages are slated for removal in Stage 4 once frontend officer views are complete.

## How to work on it

```bash
make sync                      # install workspace + dev tools
make qa                        # lint, typecheck, tests, frontend QA
DATABASE_URL=postgresql://postgres:postgres@localhost:5433/engage make test-postgres
```

## Next steps

Begin Stage 3 in `IMPLEMENTATION_PLAN.md`: Frontend rebuild.
