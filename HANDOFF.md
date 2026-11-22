# Engage handoff

Last updated: 2026-11-22. Read `IMPLEMENTATION_PLAN.md` for decisions, the step-by-step plan
and per-stage open items; this file records where work currently stands and how to pick it up.

## Where things are

- Repository: `https://github.com/Danyal-Faheem/engage` (private), branch `main` (local commits
  ahead of `origin/main`, not pushed yet). All Stage 5/7 hardenings, `local_engage` PHPMD
  refactoring, Stage 3.9/6 polish (`d4b072f..74dda5d`), and Stage 8 Portable LTI Advantage
  (`d40b35b..9a47a73`) are committed on `main`.
- **Stages 0, 1, 4, 6 and 8 are DONE. Stages 2, 3, 5 and 7 remain PARTIAL** until their remaining
  remote/release/CI/external-platform gates close (see open items below).
- **Not release-ready yet:** no `v0.1.0` tag, no published GHCR image or PyPI packages, and clean
  remote-VM Tutor install + live external NRPS/AGS smoke + CI release/plugin/nightly Moodle runs
  remain open.
- Product direction (settled): open-source, self-hosted, one institution per install;
  React-only product UI; "Log in with your LMS" (Open edX / Moodle OAuth2 first) with every LTI
  launch bound to the OAuth user; LTI-only fallback; launches open a new top-level tab; pre-1.0
  installs are reset-only until `v0.1.0` is tagged.

## Pause point (2026-11-22)

### Completed & verified (2026-11-21 – 2026-11-22)
- **Stage 8 — Portable LTI Advantage (NRPS 2.0 & AGS 2.0) DONE (`d40b35b`, `0660d0b`, `c50f3f7`, `5de6144`, `9a47a73`):**
  - **OAuth 2.0 client & Dynamic Registration scopes (`0660d0b`):** added `engage.lti.advantage`
    OAuth 2.0 client-credentials assertion token client (RS256 `ToolKey`, short-lived token cache),
    `LTIRegistration.allowed_service_origins` (`lti` migration `0010`), DR scope negotiation
    (`LTI_ADVANTAGE_DESIRED_SCOPES`, omitting `result.readonly`), and duplicate `Link` header
    folding in `http_guard`.
  - **NRPS 2.0 roster & course-space sync (`c50f3f7`):** added `LTIContext.nrps_memberships_url` /
    `nrps_versions` (`lti` migration `0011`), `Connector.Kind.LTI_NRPS`, `ExternalUser.external_user_id`
    `max_length=512` (`connectors` migration `0008`), `NrpsConnectorAdapter`, auto-provisioned NRPS sync
    from `note_launch` with native-connector course handover (`Course.lti_context`),
    `link_lti_external_users_for` after `atomic()`, and `engage_doctor` active `ToolKey` checks.
  - **AGS 2.0 attendance gradebook passback (`5de6144`):** added `LTIContext` AGS endpoints/scopes,
    `PendingLaunch.ags_lineitem_url`, `DeepLinkSession.accept_lineitem`, `EventLineItem`, and
    `AgsScoreJob` (`lti` migration `0012`), `engage.lti.ags` score/line-item client + queued passback
    pipeline wired into check-in / void / restore (`Event -> Registration -> Attendance ->
    EventLineItem -> AgsScoreJob`), Deep Linking picker `"Create gradebook column for attendance"`
    toggle across backend + `DeepLinkPicker.tsx`, regenerated `api.gen.ts`, and `engage_sync` /
    `engage_purge_expired` lifecycle wiring.
  - **Adversarial review & PostgreSQL/Playwright hardening (`9a47a73`):** `gemini-4-hydrogen-xhigh`
    reviewed Stage 8 (`0` Critical, `6` Major, `6` Minor); fixed all `12` findings including
    `claimed_at` stale-worker fencing, `AgsScoreJob.observed_at` (`lti` migration `0013`) for
    `LaunchGrant` expiry checks, strict `Source.DYNAMIC` SSRF boundary (`trust_env = False`, 30s
    deadline), coupled line-item lock ordering, identity-merge collision locking,
    `connectors_connector_nrps_no_login_provider` constraint (`connectors` migration `0009`),
    `of=("self",)` on `Course` `FOR UPDATE` outer join, PostgreSQL concurrency tests, and
    `e2e/deep-link.spec.ts` gradebook toggle specs (`12 passed`).
- **Part 1 baseline commits (`d4b072f..74dda5d`):**
  - `d4b072f`: `ENGAGE_INSECURE_LOCAL`, release workflow permissions/verify gate, Node 24 actions.
  - `c357af6`, `d6573c8`, `92b98fd`, `74dda5d`: Platform Connect & Moodle security fixes,
    `local_engage` PHPMD refactoring across 34 PHP files, per-event `.ics` calendar export, LTI
    `return_url` `"Back to course"` bar, clipboard error alerts, and verification doc refresh.
- **Stage 7 Opus findings 1–8 FIXED + reviewed:**
  - `service/src/engage/lti/{platform_connect.py,registration.py,admin.py,views.py}` &
    `templates/admin/lti/ltiregistration/approve_confirmation.html`: cross-site provider conflict
    rejection, pre-POST & locked invite/provider mismatch checks, same-issuer supersession
    migration on `approve_registration`, trusted internal JWKS fetch bypass, fixed time-bucketed
    rate limiting using trusted-proxy IP (`FileBasedCache` via `ENGAGE_CACHE_DIR` or tempdir
    outside `DEBUG`), JWKS caching, and `@sensitive_variables`.
  - `service/src/engage/connectors/{admin.py,http.py,models.py}` &
    `service/src/engage/identity/adapters/moodle.py`: pre-save `SiteGroupAdmin` / `CourseAdmin`
    copy forwarding, exact normalized site URL matching (`http_guard.normalize_site_url` /
    `url_is_under_site`), and `http_guard.guarded_request` routing.
  - `moodle-plugin/local_engage`: safe credential promotion and revocation around push success.
- **Stage 5 production readiness & Compose drill:**
  - Added `ENGAGE_INSECURE_LOCAL` (default off; refused with HTTPS public URL; warned by
    `engage_doctor`) in Django settings, LTI correlation cookies, and Tutor templates/commands.
  - Hardened `.github/workflows/release.yml` (top-level `permissions: {}`, per-job least privilege,
    `verify` gate before docker/packages publish) and upgraded all workflows to Node 24 actions.
  - Aligned `compose.yml`, `README.md` (fixed `pg_restore` stdin command, documented
    `ENGAGE_INSECURE_LOCAL` and `ENGAGE_CACHE_DIR`), and `tutor-plugin/README.md`.
  - Verified clean Docker Compose install (`engage:local`, `engage-init` with non-superuser
    `engage_app`, non-root `uid=999`, `engage_doctor --skip-network`: `9 passed, 1 warning`) and
    `pg_dump`/`pg_restore` drill (2026-11-20).
- **Live Open edX / Tutor acceptance (`tutor dev` Verawood):**
  - Chromium (Flows 1–4) and WebKit (Flows 1–2) verified direct OAuth login, new-tab LTI launch,
    LMS user switch revoking prior `LaunchGrant`, live worker course/space sync, DB secret/digest
    hygiene, and `engage_doctor` (`15 passed, 0 warnings, 0 failures`). `tutor dev` stopped cleanly.
- **Stage 3.9 & Stage 6 polish closed + post-review hardening:**
  - Added `GET /api/v1/events/<id>/calendar.ics` (`EventViewSet.calendar_ics` with strict UUID
    routing, `CalendarRenderer` + `JSONRenderer` supporting `Accept: text/calendar`,
    `event_calendar()`, `self.get_object()` visibility check, and `Cache-Control: private,
    no-cache, no-store, must-revalidate`) and `"Add to calendar"` download link on
    `EventDetailView`.
  - Extracted `copyToClipboard(text)` (`frontend/src/lib/clipboard.ts`, 3 unit tests) and wired
    visible `role="alert"` failure feedback (`"Could not copy to clipboard."`) across `EventCard`,
    `EventDetailView`, `EventOfficerTools`, `OfficerRosterModal`, and `MyInvolvementView` with
    timer cleanup refs (`clearTimeout` on repeat clicks/unmount and modal state reset).
  - Hardened and persisted LTI `launch_presentation.return_url` on `PendingLaunch` and
    `LaunchGrant` (`lti/0009_launch_return_url.py`) via shared `_validate_issuer_return_url`
    (reusing `engage.http_guard` to block control chars, backslashes, userinfo/`@`, scheme
    downgrade, and subdirectory issuer escape), exposed `contexts[].return_url` in
    `/api/v1/auth/me/` (with `"-pk"` tie-breaker), regenerated `frontend/src/types/api.gen.ts`,
    and wired `Header.tsx` -> `CourseBar` `backUrl` (`"Back to course"`) with frontend
    `safeHttpUrl` (`frontend/src/lib/url.ts`, 3 unit tests) and a 44×44px mobile touch target.
  - Added unit/API/security regression tests (`test_lti_security.py`, `test_api.py`, `url.test.ts`)
    and Playwright coverage in `shell.spec.ts` (`CourseBar` 375px tap target & `javascript:`
    guard) and `ui-flows.spec.ts` (`"Add to calendar"` & clipboard error `role="alert"`).
- **`local_engage` PHPMD refactoring + live Moodle 4.5 & Moodle 5.3 acceptance:**
  - Completed PHPMD refactoring across the entire plugin (`engage_config.php`,
    `hook_callbacks.php`, `provisioner.php`, `lti_tool_manager.php`, `oauth_client_manager.php`,
    `connect_wizard.php`, `pusher.php`, `output/connect_page.php`, `cli/finalize_registration.php`,
    and split unit test suites): `0` flagged files across all 34 PHP files (`WMC < 50`, `CC < 10`,
    `<= 10` public methods, `0` boolean params; cleaned `pusher_test.php` blank-line spacing).
  - Verified PHP 8.3 CLI smoke tests (`error_reporting=32767`) across all refactored classes inside
    both Moodle 4.5 (`engage-moodle-dev-405-webserver-1`) and Moodle 5.3
    (`engage-moodle-dev-503-webserver-1`) with zero errors/warnings.
  - **Live Moodle 4.5 (`8120`) & Moodle 5.3 (`8121`):** verified full wizard Connect & approval
    flow (on 5.3), live **Rotate credentials** (`14 -> 15` on 4.5; `4 -> 5` on 5.3) + post-rotation
    `engage_sync --once`, `student1` LTI 1.3 launch + `contexts[0].return_url` `"Back to course"`
    link + direct `"Sign in with Moodle"` no-duplicate check on 5.3, `SiteGroupAdmin` cohort toggle
    (`Ops Test Cohort`, verified on 4.5), `teacher1` creating & publishing a `member`-only
    course-space event -> `student1` `.ics` download (`200`) + RSVP + 6-digit PIN self check-in,
    and out-of-course learner `outsider1` (`OTHER101` only) receiving `listStatus=200` (`ids=[]`),
    `detailStatus=404`, and `icsStatus=404` on both 4.5 and 5.3. Verified Fernet `gAAAAA...`
    encryption with zero plaintext secrets in DB/logs and clean Apache PHP logs. Both `moodle-dev`
    stacks stopped cleanly.

### Verification receipts (2026-11-22)
- **Current Stage 8 head (`9a47a73`):**
  - `make qa`: `ruff check .`, `mypy` (`139` source files), `collectstatic`, SQLite pytest (`1474 passed, 23 skipped` PostgreSQL-only tests), `make frontend-api-check`, `biome check src` (`95` files), `tsc --noEmit`, Vitest (`7` files / `183` tests), and `vite build`.
  - `uv lock --check`, isolated `tutor-plugin/tests` (`98 passed`), and `makemigrations --check --dry-run` (`No changes detected`).
  - PostgreSQL 16 (`make test-postgres` on identical code immediately prior to `9a47a73`): `1497 passed`, `0` skipped.
  - Playwright Chromium (`biome check e2e` `22` files; full Chromium run after `9a47a73`): `198 passed` in `5.0m` (including `e2e/deep-link.spec.ts` `12 passed`; an earlier full run hit one 5s dev-server stall in `visual.spec.ts`, after which both `visual.spec.ts` (`84 passed`) and the full `198`-test run passed cleanly).
- **Pre-Stage 8 baselines (unchanged PHP / runtime environments):** PHP `php -l` and static PHPMD metric check across all 34 `local_engage` PHP files (`d6573c8`); live `tutor dev` Verawood and Moodle 4.5 / 5.3 smoke runs; WebKit Playwright (predates Stage 8 `DeepLinkPicker` UI changes); Firefox remains sandbox-blocked inside macOS Seatbelt and runs on CI Ubuntu runners.

### Still open
- Push local `main` commits (`d4b072f..9a47a73` + Stage 8 docs) when ready and verify GitHub CI workflows.
- Live external LTI Advantage smoke (Canvas or Moodle NRPS/AGS against real external platform endpoints) + HTTPS Deep Linking (6.15 / 7.9 step 6).
- Run WebKit (covering Stage 8 Deep Linking picker changes) and Firefox Playwright E2E outside the macOS Seatbelt sandbox / in GitHub CI.
- Run `moodle-plugin-ci` (`phpmd`, `phpcs`, `phpdoc`, `phpunit`, `behat`) in CI on the refactored `local_engage` files.
- Run nightly `.github/workflows/moodle-e2e.yml` twice in a row on GitHub.
- Tag `v0.1.0`, publish GHCR image & PyPI wheels, and run the clean remote-VM Tutor install gate (5.5).

### Local state
- Both `tutor dev` and `make moodle-dev` (4.5 & 5.3) are stopped cleanly (`TUTOR_ROOT=$PWD/.tutor-root .venv-tutor/bin/tutor dev start -d` / `make moodle-dev` / `MOODLE_BRANCH=MOODLE_503_STABLE make moodle-dev` to resume; `.moodle-dev/405` and `.moodle-dev/503` retain test courses/users unless reset with `make moodle-dev-reset`).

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
