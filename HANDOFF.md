# Engage handoff

Last updated: 2026-11-04. Read `IMPLEMENTATION_PLAN.md` for decisions, the step-by-step plan
and per-stage open items; this file records where work stands and how to pick it up.

## Where things are

- Repository: `https://github.com/Danyal-Faheem/engage` (private), branch `main`, pushed.
- **Stages 0, 1, 4 and 6 are DONE. Stages 2, 3, 5 and 7 are PARTIAL**: the code is merged and
  the automated suites pass, but each stage's acceptance gates are still open (see the plan).
- **Not release-ready.** No `v0.1.0` tag, no published image, no PyPI packages, and the
  original 5.5 release gates (clean-VM Tutor install with a working launch, clean Compose
  install, backup/restore drill) have not been run.
- Product direction (settled): open-source, self-hosted, one institution per install;
  React-only product UI; "Log in with your LMS" (Open edX OAuth2 first) with every LTI launch
  bound to the OAuth user; LTI-only fallback; launches open a new top-level tab; pre-1.0
  installs are reset-only until v0.1 is tagged.

## Fixed in the 2026-11-02 audit

- **Account takeover:** `resolve_provider_user` matched existing accounts by username and
  email and rewrote their LMS user id. Now resolves only by `(provider, external_user_id)`.
- **Fake OAuth provider** is opt-in (`ENGAGE_TEST_FAKE_OAUTH=1`, still refused without
  `DEBUG`); it was previously on whenever `DEBUG=1`.
- **CSRF trusted origins** are https-only outside `DEBUG` again (a stage 2 commit had silently
  re-added `http://`).
- **Demo seed** refuses to run without `DEBUG`; destructive resets only with `--flush`;
  Playwright e2e uses a throwaway SQLite database instead of `service/db.sqlite3`.
- `make test` / `make test-postgres` and the CI test job collect static files first (a fresh
  checkout previously failed 21 tests).

## Verification evidence (2026-11-02)

- `make lint`, `make typecheck` (77 files) pass.
- SQLite `make test`: 261 passed, 3 skipped (PostgreSQL-only concurrency tests).
- PostgreSQL `make test-postgres`: 255 passed before the audit fixes; concurrency tests 30/30.
- `make frontend-e2e`: 13 passed in Chromium against a real Django server (no network mocks).
- Docker image builds, runs as non-root (`uid 999`), healthcheck healthy, `/healthz` 200,
  `engage_doctor --skip-network` clean apart from "no providers configured".
- Wheels contain the SPA; versions synchronized at `0.1.0`.
- GitHub CI: first run on stages 2–5 started with the audit push (see `gh run list`).

## Open items, in priority order

1. **Real Open edX run (plan 2.8)** on `tutor dev`: direct LMS login, new-tab launch, two
   contexts, user switch, no tokens in the DB. Watch for: the adapter never sends
   `token_type=jwt`; the `/api/user/v1/me` profile shape on Verawood is unverified. The LTI
   correlation cookie is `Secure; SameSite=None` only when DEBUG is off or the request is https.
   Plain-http DEBUG dev sets it non-Secure with `SameSite=Lax`, because Linux WebKit did not keep
   the Secure cookie on the e2e server's http://localhost launch.
2. **Plain-http Tutor local**: `DJANGO_DEBUG=0` makes session/CSRF cookies `Secure`, so login
   likely fails without `ENABLE_HTTPS`. Enforce HTTPS or support an explicit insecure-local mode.
3. **Frontend contract drift**: category, membership-policy and audience values differ from
   the backend; use the generated `api.gen.ts` types and add a CI drift check.
4. **Release pipeline**: gate publishing on tests, least-privilege job permissions, real
   source build for `tutor images build engage`, Node 24 actions.
5. **E2E coverage**: Firefox/WebKit, CI job, remove `isVisible()` guards, axe on officer screens.
6. **Docs**: PyPI install commands, restart-on-unhealthy and `compose pull` claims.
7. Then the 5.5 gates, tag `v0.1.0`, and only then R1.

## Pause point (2026-11-04) — start here

`main` is at the commit that adds this note (code head `dca240d`), pushed. `make qa` passes:
ruff, mypy strict (129 files), pytest 1187 passed / 19 skipped (SQLite), vitest 177, frontend
build. GitHub CI and the Moodle plugin workflow were green on every merged branch head.

Merged since the last pause:
- **UI revamp, phases 0-11** (`docs/UI_REVAMP_PLAN.md`): neutral tokens, new primitives and
  motion, header with Clubs / Events / My activity, list-based clubs and events, detail pages,
  check-in with a real code input, roster table, My activity, forms/login/errors, institution
  branding (Tutor settings + `GET /api/v1/theme/`), Open edX / Moodle / Canvas presets, cleanup
  and a screenshot audit (PNGs were in the session scratchpad, not the repo).
- **Stage 7 Moodle** (7.0-7.4, 7.6-7.8): Dynamic Registration with staff invites, Moodle OIDC
  login, Moodle connector with cohort site groups, framed deep-link picker, `local_engage`
  plugin. **7.10 Connect wizard**: plugin settings page pushes credentials to
  `POST /lti/platform/connect/`; secrets encrypted with `ENGAGE_SECRETS_KEY`.
- **`make moodle-dev`** (`scripts/moodle-dev.sh up|down|reset|status|creds|manage`): local
  Moodle 4.5 (or `MOODLE_BRANCH=MOODLE_503_STABLE`) + Engage at http://localhost:8120 /
  http://localhost:8140, wired through the wizard. Random passwords in
  `.moodle-dev/<ver>/credentials.env` (mode 600, gitignored).

**Do first next time: fix the Opus review findings** listed in `IMPLEMENTATION_PLAN.md`
Stage 7 status, in this order: 1 (critical: a push can re-point an existing login provider at
another site → account takeover), 2 (cohort tracking in admin is a silent no-op), 3
(re-registration leaves the wizard stuck), 4 (pushed Moodle traffic bypasses the SSRF guard), 5
(exact issuer match). Then run `make test-postgres` on the merged head.

Owner decisions pending:
- "Back to course" link: needs the LTI return URL stored on the launch (small backend change).
- Whether a cohort space should disappear with the course space when a learner leaves the roster
  (`roster-sync` e2e currently asserts only the course space).
- Create-event "Capacity" heading/label duplication (copy or form change).
- When a teacher launches, should Engage queue a sync immediately (officer status currently waits
  for the next sync)?

Other open items: Stage 3.9 status note is stale (re-check against the code); Stage 5 release
gates and the `v0.1.0` tag; Deep Linking and Teams live on HTTPS Tutor; Moodle nightly e2e has
never run on GitHub; PHPMD TODO in `local_engage`; visual regression runs on macOS only; a few
Chromium visual/axe tests flake once per run; Moodle/Canvas preset values and fonts unverified.

Local state: Tutor dev is stopped (`TUTOR_ROOT=$PWD/.tutor-root .venv-tutor/bin/tutor dev
start -d`). The moodle-dev stack is stopped (`make moodle-dev` brings it back). The old spike
Moodle containers (`moodle405`, `moodle503`) are stopped but not removed; remove with
`docker compose -p moodle405 down -v && docker compose -p moodle503 down -v`.

## Pause point (2026-11-03)

Work paused here at the owner's request. Merged on `main` since the audit:
- Login required for all product data (only the token calendar feed, auth, LTI and health are public).
- Staff/officer **Manage** menu with React create-club and create-event screens.
- Stage 6 chunks A–D: source-built Tutor image and dev worker, upgrade CI job, backend hardening
  (connectors, sync, spaces, tool keys, deep linking, course data endpoint), Stage 6 frontend screens,
  seeded course data, a test-only LTI platform (`ENGAGE_TEST_FAKE_LMS=1`) for real signed launches,
  e2e on Chromium and WebKit, an e2e CI job, README course-aware section, `docs/privacy-course-data.md`.
- UI audit and revamp plan: `docs/UI_REVAMP_PLAN.md` (LMS-native look, Apple Fluid feel).

Checks at pause: lint and mypy clean, 520 passed / 10 skipped (SQLite), frontend QA and API drift
check pass; e2e 69/69 Chromium and WebKit. Firefox could not launch inside the agent sandbox.

Open before Stage 6 is DONE:
- Suspected bug: course-context links (hero "Open space", in-course recommendations) may 404 because
  detail requests are filtered by course context — verify with a Playwright test first.
- Run Firefox e2e outside the sandbox; live `tutor dev` Stage 6 acceptance; Sonnet stage review.
- `engage_seed_demo --flush` fails when a demo user created a club (`Organization.created_by` PROTECT).
- 6.15 flows 1, 5, 6 not covered by e2e.
- UI revamp: owner decisions O1–O7 in `docs/UI_REVAMP_PLAN.md`, then phases 0–10.
- Stage 5 release gates and the `v0.1.0` tag remain open.

## How to work on it

```bash
make sync                      # install workspace + dev tools
make qa                        # lint, typecheck, tests, frontend QA
make frontend-e2e              # Playwright (Chromium) against a throwaway DB
docker run --rm -d --name engage-pg -p 55432:5432 \
  -e POSTGRES_PASSWORD=pg -e POSTGRES_DB=engage postgres:16
DATABASE_URL=postgresql://postgres:pg@localhost:55432/engage make test-postgres
```

- Local dev needs `DJANGO_DEBUG=1 DJANGO_SECRET_KEY=… ENGAGE_ALLOW_INSECURE_DEV=1`.
- Tutor 22 for local acceptance runs lives in the gitignored `.venv-tutor/`.
- Repo-local agent tooling: `.claude/skills/` (ponytail, ponytail-review, impeccable) and
  `.mcp.json` (Playwright MCP; browsers in `frontend/node_modules`).
- `make build` rewrites the tracked `service/src/engage/templates/index.html` and creates an
  untracked `service/src/engage/static/`; do not commit either.
