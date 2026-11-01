# Engage handoff

Last updated: 2026-11-02. Read `IMPLEMENTATION_PLAN.md` for decisions and the step-by-step
plan; this file records where work stands and how to pick it up.

## Where things are

- Repository: `https://github.com/Danyal-Faheem/engage` (private), branch `main`.
- **Stages 0, 1, 2, 3, 4, and 5 are DONE.** Milestone 5.4 is completed; v0.1.0 is packaged, fully tested, and ready for release tagging.
- Product direction (settled): open-source, self-hosted, one institution per install;
  React-only product UI; "Log in with your LMS" (Open edX OAuth2 first) with every LTI launch
  bound to the OAuth user; LTI-only fallback for platforms without a provider; launches open
  a new top-level tab; upgrade guarantees and frozen install identifiers from v0.1.

## What Stage 5 changed

- **Operations & Health Diagnostics (`manage.py engage_doctor`, `manage.py engage_purge_expired`)**:
  - Implemented comprehensive operational diagnostics command (`engage_doctor`) verifying secret entropy, database connection and least-privilege role (`rolsuper = False`), applied migrations, production staticfiles directory and `staticfiles.json` manifest, enabled `LoginProvider` secret env vars, LMS JWKS and OAuth reachability probes, and proxy SSL header configuration. Supports `--strict` and `--skip-network`.
  - Implemented batch-purging command (`engage_purge_expired`, `BATCH_SIZE = 500`) with atomic chunk transactions for expired transient rows (`PendingLaunch`, `OIDCLoginAttempt`, `OAuthAttempt`, `CheckInAttempt`) and `--dry-run` auditing.
  - Hardened Docker container runtime: unprivileged `engage` system user (UID 1000), Gunicorn concurrency controls (`GUNICORN_WORKERS`, `GUNICORN_TIMEOUT`, `--graceful-timeout 30`, `STOPSIGNAL SIGQUIT`, `--worker-tmp-dir /dev/shm`), and internal Docker `HEALTHCHECK` continually probing `/healthz`.
  - Added least-privilege DB provisioning via `service/scripts/ensure_db_role.py`.
- **Tutor Plugin Polish & Dynamic Provisioning**:
  - Dynamic demo course import (`tutor engage import-demo-course [--env dev|local]`): dynamically templates LTI launch and OIDC URLs using the active scheme and `ENGAGE_HOST`, unpacks/repacks tar in memory with clean PAX headers, and streams archive via OS standard input pipe to CMS modulestore without shell argument size limits. Modulestore blocks are updated, published, and default `admin` and `student` users are enrolled.
  - Idempotent platform init tasks (`tasks/engage/init` and `tasks/lms/init`) preserving operator-disabled registrations (`enabled=False`).
  - Image build and registry hooks registered in `tutor-plugin/tutorengage/plugin.py`, defaulting `ENGAGE_BASE_IMAGE` to the versioned image tag.
  - Removed dead `engage/apps` template target; enabled dev source mounting with `ENGAGE_SOURCE_DIR`.
- **Release Pipeline & CI**:
  - Added GitHub Release workflow (`.github/workflows/release.yml`) triggered on `v*` tags: multi-arch Docker image builds (`linux/amd64`, `linux/arm64`) pushed to `ghcr.io/danyal-faheem/engage`, and Python package builds attached to GitHub Releases.
  - Added version synchronization lever (`service/scripts/verify_version_sync.py`) verifying that `pyproject.toml`, `service/pyproject.toml`, `tutor-plugin/pyproject.toml`, `frontend/package.json`, and `tutor-plugin/tutorengage/__init__.py` declare matching SemVer versions synchronized with git tags.
  - Modernized GitHub Actions to Node 24-compatible major versions.
- **Production Documentation & LMS Security Architecture**:
  - Completely rewrote `README.md` into an authoritative, publication-grade production guide detailing all three installation paths (Tutor plugin, Docker Compose, standalone pip/virtualenv), complete configuration reference tables, and operational runbooks.
  - Authored comprehensive LMS Placement section explaining why LTI components must be configured to open in a new window/tab (cross-site cookie partitioning, IdP frame-busting, first-party session isolation) and how framing detection safely degrades to a correlation-protected landing card (`lti/launch_landing.html`).

## Verification at handoff

- `make lint` and `make typecheck` pass with zero warnings or errors across all Python backend and script files.
- SQLite `make test`: 248 passed, 3 skipped (PostgreSQL-only concurrency and row-lock tests).
- Full stack `make qa`: backend Ruff lint + mypy strict typecheck + 248 pytest suite + Biome check + tsc --noEmit + Vite production bundle passed.
- `make frontend-e2e`: 13 passed in 23.0s (100% green, including Axe accessibility audit on core pages and legacy URL compatibility).
- Production bundle leak check: `grep -rE "4829|persona|mock" frontend/dist` returns 0 matches.
- Version sync verification: `python service/scripts/verify_version_sync.py` confirms all 5 workspace manifests synchronized at `0.1.0`.

## Known state to be aware of

- All Stage 0–5 milestones are completed.
- Core platform identifiers (`ENGAGE_LTI_CLIENT_ID`, `ENGAGE_LTI_PASSPORT_ID`, and OAuth credentials) are frozen and persisted in Tutor / environment configurations across upgrades.
- Product UI is 100% React, with Django acting as the authenticated API, LTI 1.3 handshake gateway, and SPA host.

## How to work on it

```bash
make sync                      # install workspace + dev tools
make check                     # run Django system check
make qa                        # lint, typecheck, tests, frontend QA
make frontend-e2e              # run Playwright E2E suite
make build                     # build installable python wheels with bundled frontend
DATABASE_URL=postgresql://postgres:postgres@localhost:5433/engage make test-postgres
```

## Next steps

1. Tag `v0.1.0` release (`git tag v0.1.0 && git push origin v0.1.0`).
2. Begin planning and implementation of Stage R1 in `IMPLEMENTATION_PLAN.md`: Course-aware layer (Open edX connector).
