# Engage handoff

Last updated: 2026-11-01. Read `IMPLEMENTATION_PLAN.md` for decisions and the step-by-step
plan; this file records where work stands and how to pick it up.

## Where things are

- Repository: `https://github.com/Danyal-Faheem/engage` (private), branch `main`.
- **Stages 0, 1, 2, 3, and 4 are DONE.** Stage 5 (Installable v0.1) is next.
- Product direction (settled): open-source, self-hosted, one institution per install;
  React-only product UI; "Log in with your LMS" (Open edX OAuth2 first) with every LTI launch
  bound to the OAuth user; LTI-only fallback for platforms without a provider; launches open
  a new top-level tab; pre-1.0 installs are reset-only.

## What Stage 4 changed

- **Purged Server-Rendered Product UI**:
  - Deleted legacy Django server views (`organizations/views.py`, `events/views.py`), URLs (`organizations/urls.py`, `events/urls.py`), templates (`organizations/templates/`, `events/templates/`, `templates/home.html`), and static stylesheet (`static/css/app.css`).
  - Confirmed `git grep -n "templates/organizations\|events/list.html"` is completely empty outside documentation.
- **SPA Catchall Routing & Security Hardening**:
  - `service/src/engage/project/urls.py`: Updated `SPAIndexView` to serve `index.html` with `@ensure_csrf_cookie` on dispatch.
  - Excluded asset files (`.*\.[a-zA-Z0-9]+(/|$)`) from SPA catchall regex, returning genuine 404s for missing assets instead of 200 HTML.
  - Allowed both `/healthz` and `/healthz/` without trailing slash redirects.
  - Confirmed framing is strictly restricted to LTI 1.3 launch handshakes via `ContentSecurityPolicyMiddleware` and `X_FRAME_OPTIONS = "DENY"`.
- **Legacy URL Compatibility & Redirects**:
  - Added `LegacyOrgRedirect` in `frontend/src/App.tsx` routing `/organizations` -> `/` and `/organizations/:slug` -> `/clubs/:slug` (including `/c/:contextId/organizations/:slug`), preserving existing course bookmarks.
- **Packaging, Docker, and Test Optimization**:
  - `Makefile`: `make build` bundles compiled frontend assets into `service/src/engage/static/assets/` and `service/src/engage/templates/index.html` before creating installable wheels.
  - Removed `collectstatic` prerequisite from `make test`, `make test-postgres`, and CI workflow `test` job.
  - Ported `test_launch_context.py` organization context association test to `POST /api/v1/organizations/{slug}/associate-context/`.

## Verification at handoff

- `make lint` and `make typecheck` pass with zero warnings or errors across 75 source files.
- SQLite `make test`: 213 passed, 3 skipped (PostgreSQL-only concurrency tests).
- Full stack `make qa`: backend Ruff lint + mypy strict typecheck + 213 pytest suite + Biome check (38 files) + tsc --noEmit + Vite production bundle passed.
- `make frontend-e2e`: 13 passed in 23.0s (100% green, including Axe accessibility audit on core pages and legacy URL compatibility).
- Production bundle leak check: `grep -rE "4829|persona|mock" frontend/dist` returns 0 matches.

## Known state to be aware of

- **Stage 5 (Installable v0.1) is next.** Focuses on release pipeline, multi-arch Docker image publication (`ghcr.io/danyal-faheem/engage`), Tutor plugin packaging, and `manage.py engage_doctor`.
- Product UI is 100% React, with Django acting as the authenticated API, LTI 1.3 handshake gateway, and SPA host.

## How to work on it

```bash
make sync                      # install workspace + dev tools
make qa                        # lint, typecheck, tests, frontend QA
make frontend-e2e              # run Playwright E2E suite
make build                     # build installable python wheels with bundled frontend
DATABASE_URL=postgresql://postgres:postgres@localhost:5433/engage make test-postgres
```

## Next steps

Begin Stage 5 in `IMPLEMENTATION_PLAN.md`: Installable v0.1.
