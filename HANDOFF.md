# Engage handoff

Last updated: 2026-11-01. Read `IMPLEMENTATION_PLAN.md` for decisions and the step-by-step
plan; this file records where work stands and how to pick it up.

## Where things are

- Repository: `https://github.com/Danyal-Faheem/engage` (private), branch `main`.
- **Stages 0, 1, 2, and 3 are DONE.** Stage 4 (Remove server-rendered product UI) is next.
- Product direction (settled): open-source, self-hosted, one institution per install;
  React-only product UI; "Log in with your LMS" (Open edX OAuth2 first) with every LTI launch
  bound to the OAuth user; LTI-only fallback for platforms without a provider; launches open
  a new top-level tab; pre-1.0 installs are reset-only.

## What Stage 3 changed

- **Data Layer & Authentication (`frontend/src/lib/api.ts`, `useAuth`)**:
  - Deleted mock data (`mockData.ts`), fake personas, and dev JWTs from the frontend bundle.
  - Generated TypeScript OpenAPI client types (`src/types/api.gen.ts`) with `openapi-typescript`.
  - Implemented typed `request<T>()` with same-origin credentials, CSRF token extraction from cookies, and clean 401 handling to `/login?next=...`.
  - Added React Query hooks (`useAuth`, `useOrganizations`, `useEvents`, `useInvolvement`, `useCalendarToken`) with cache invalidation.
- **Routing & Navigation (`frontend/src/App.tsx`, `react-router-dom`)**:
  - Configured full client router (`/`, `/clubs/:slug`, `/events`, `/events/:id`, `/me`, `/c/:contextId/*`, `/login`, `*`).
  - Implemented sanitized next path redirection in `LoginPage.tsx` preventing open redirects.
  - SPA catchall regex route in Django excluding API, admin, auth, lti, static, and health checks.
- **Officer Management Views & Calendar Feeds**:
  - Club profile management: pending request approvals/rejections, member roster with remove/restore, metadata editing, and staff archiving.
  - Event management: publish/cancel, capacity, PIN display and rotation, registrations roster, manual check-in override, and attendance void/restore.
  - User calendar feeds: `CalendarFeedToken` model, `POST /api/v1/me/calendar-token/` rotation service, `GET /api/v1/me/calendar.ics?token=...`, and subscribe UI.
- **Impeccable & Apple Fluid Interface Polish**:
  - Accessible modals with focus traps, auto-focus, Esc dismiss, and focus restoration to triggers.
  - WCAG AA contrast compliance (>= 4.5:1) verified by automated Axe scans.
  - `MotionConfig reducedMotion="user"` and spring transitions.
- **Playwright E2E Suite & Fake OAuth Provider**:
  - Test-only fake OAuth app (`engage.fake_oauth`) enabled via `ENGAGE_TEST_FAKE_OAUTH=1` under `DEBUG=True`.
  - Seeding command `manage.py engage_seed_demo` creating users, clubs, events, and calendar feeds.
  - 12 comprehensive Playwright tests passing across fake OAuth SSO, clubs, events, officer workflows, PIN check-in, and Axe accessibility audits.

## Verification at handoff

- `make lint` and `make typecheck` pass with zero warnings or errors across 79 source files.
- SQLite `make test`: 213 passed, 3 skipped (PostgreSQL-only concurrency tests).
- Full stack `make qa`: backend Ruff lint + mypy strict typecheck + 213 pytest suite + Biome check (38 files) + tsc --noEmit + Vite production bundle passed.
- `make frontend-e2e`: 12 passed in 21.3s (100% green, including Axe accessibility audit on core pages).
- Production bundle leak check: `grep -rE "4829|persona|mock" frontend/dist` returns 0 matches.

## Known state to be aware of

- **Stage 4 (Remove server-rendered product UI) is next.** The Django server-rendered templates (`templates/home.html`, `organizations/templates/`, `events/templates/`), legacy server views (`organizations/views.py`, `events/views.py`), and old routes can now be safely removed.
- All capabilities previously server-rendered now have corresponding, verified React components.

## How to work on it

```bash
make sync                      # install workspace + dev tools
make qa                        # lint, typecheck, tests, frontend QA
make frontend-e2e              # run Playwright E2E suite
DATABASE_URL=postgresql://postgres:postgres@localhost:5433/engage make test-postgres
```

## Next steps

Begin Stage 4 in `IMPLEMENTATION_PLAN.md`: Remove server-rendered product UI.
