# Engage handoff

Last updated: 2026-10-28. Read `IMPLEMENTATION_PLAN.md` for decisions and the step-by-step
plan; this file records where work stands and how to pick it up.

## Where things are

- Repository: `https://github.com/Danyal-Faheem/engage` (private), branch `main`.
- **Stages 0 and 1 are DONE.** Stage 2 (identity, LMS login, top-level launch) is next.
- Product direction (settled): open-source, self-hosted, one institution per install;
  React-only product UI; "Log in with your LMS" (Open edX OAuth2 first) with every LTI launch
  bound to the OAuth user; LTI-only fallback for platforms without a provider; launches open
  a new top-level tab; pre-1.0 installs are reset-only.

## What stages 0–1 changed

- Edly identifiers removed (`ghcr.io/danyal-faheem/engage`, demo course
  `course-v1:Engage+ENG101+Demo`); LTI client and passport IDs are random per install;
  deployment ID stays `"1"` (lti_consumer requirement).
- Security: no DELETE on orgs/events; no email-based identity linking; framing denied
  everywhere except LTI login/launch; staff-only officer appointment; course association never
  widens visibility; server-generated check-in PINs with authorise-first, time window,
  per-user and per-event failure caps; hashed launch-grant session keys; explicit opt-ins for
  insecure dev secrets (`ENGAGE_ALLOW_INSECURE_DEV=1`) and proxy trust
  (`ENGAGE_TRUST_PROXY=1`).
- Correctness: subquery-based counts with constant query counts; draft/publish/cancel
  lifecycle; officer membership and attendance actions in the API; per-viewer flags on org
  and event payloads; DB constraint `ends_at > starts_at`; fixed lock order everywhere;
  admin routed through services.
- CI: workspace install fixed; jobs for SQLite tests, PostgreSQL 16, mypy, frontend QA,
  packages + Tutor tests, pip compatibility, Docker build, Compose config.

## Verification at handoff

- `make lint` and `make typecheck` pass.
- SQLite `make test`: 118+ passed, 3 skipped (PostgreSQL-only concurrency tests).
- PostgreSQL `make test-postgres`: 121+ passed; concurrency tests 10/10 each.
- GitHub CI: all 8 jobs green on the first stage 1 push.
- Independent Sonnet 5.5 review of stages 0–1: no critical findings; the two code findings
  (manager check-in throttled, check-in attempts blocking user deletion) are fixed; the rest
  are recorded under "Known gaps carried forward" in `IMPLEMENTATION_PLAN.md`.

## Known state to be aware of

- **The frontend still uses mock data and bearer tokens.** It is rebuilt in stage 3. Until
  then the UI is not a reliable signal of backend behaviour; test through the API.
- Server-rendered org/event pages no longer render inside an LMS iframe (intended; deleted in
  stage 4).
- The image `ghcr.io/danyal-faheem/engage` is not published yet (stage 5), so
  `tutor local launch` cannot pull it; use `tutor dev` with `ENGAGE_SOURCE_DIR`.
- Not yet run: a real signed Open edX launch with the new per-install identifiers, Tutor
  clean-host install, backup/restore drill.

## How to work on it

```bash
make sync                      # install workspace + dev tools
make qa                        # lint, typecheck, tests, frontend QA
docker run --rm -d --name engage-pg-test -p 55432:5432 \
  -e POSTGRES_PASSWORD=pg -e POSTGRES_DB=engage postgres:16
DATABASE_URL=postgresql://postgres:pg@localhost:55432/engage make test-postgres
```

- Tests need `collectstatic` first (the Makefile `test` target does it).
- Local dev needs `DJANGO_DEBUG=1 DJANGO_SECRET_KEY=… ENGAGE_ALLOW_INSECURE_DEV=1`.
- Repo-local agent tooling: `.claude/skills/` (ponytail, ponytail-review, impeccable) and
  `.mcp.json` (Playwright MCP; browsers live in `frontend/node_modules`).

## Next steps

Start stage 2 in `IMPLEMENTATION_PLAN.md`, in order 2.1 → 2.8. Before coding 2.2 and 2.7,
confirm the Open edX Verawood JWT claims, JWKS URL, `manage_user` and
`create_dot_application` flags against the running Tutor dev LMS.
