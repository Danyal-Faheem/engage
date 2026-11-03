# Repository Guidelines

## Project Structure

This repository is a Python 3.11 `uv` workspace and React/TypeScript frontend. Root `pyproject.toml` configures the workspace, shared development tools, pytest, mypy, and Ruff. `service/` contains the `engage-service` Django package; application code is under `service/src/engage/`, with tests in `service/tests/`. `frontend/` contains the React 19 + TypeScript + Tailwind CSS application. `tutor-plugin/` contains the independently installable `tutor-contrib-engage` package and its tests. `skills/impeccable/` holds the repository-local skill, references, scripts, and agent configs. Docker Compose files and the service Dockerfile support local and deployment workflows; `.github/workflows/ci.yml` defines CI checks.

## Development Commands

Run from the repository root:

- `make sync` — install the locked workspace and development tools.
- `make check` — run Django system checks with local development settings.
- `make test` — run the service and Tutor plugin tests with pytest (SQLite unless `DATABASE_URL` is set).
- `make test-postgres` — the same suite against PostgreSQL; requires `DATABASE_URL=postgresql://...`.
- `make lint` — run backend Ruff checks (`E`, `W`, `F`, `I`, `UP`, `N`, `B`, `DJ`, `ANN`, `D`); `make format` applies formatting.
- `make typecheck` — run backend `mypy` strict type checking with Django & DRF stubs.
- `make build` — build both installable packages.
- `make tutor-plugin` — verify the Tutor plugin imports.
- `DJANGO_DEBUG=1 DJANGO_SECRET_KEY=ci ENGAGE_ALLOW_INSECURE_DEV=1 uv run --locked --package tutor-contrib-engage --with pytest python -m pytest tutor-plugin/tests` — run the Tutor plugin tests (same command as CI; the Django env is required because the root pytest config loads Engage's settings).
- `make frontend-install` — install frontend npm dependencies.
- `make frontend-lint` — run frontend Biome linter and formatter checks.
- `make frontend-typecheck` — run frontend `tsc --noEmit` strict type check.
- `make frontend-build` — compile production Vite bundle.
- `make frontend-qa` — run frontend lint, typecheck, and build.
- `make frontend-api-types` — regenerate `frontend/src/types/api.gen.ts` from the live Django schema (no server); `make frontend-api-check` fails when it is stale (also run by `make qa` and CI).
- `make qa` — full stack verification (`lint` + `typecheck` + `test` + `frontend-api-check` + `frontend-qa`).

CI also checks the lockfile with `uv lock --check`, validates migrations with `migrate`, `migrate --check` and `makemigrations --check --dry-run` (all via `uv run --package engage-service python service/manage.py`), and runs `uv run ruff check .`.

## Coding Standards

All code contributions must strictly adhere to the following standards:

### Backend Standards (Python / Django)

1. **PEP 8 & Ruff Rules**:
   - Strictly adhere to PEP 8 with a 100-character line length.
   - Enforce rulesets: `E`, `W`, `F`, `I`, `UP`, `N`, `B`, `DJ`, `ANN`, and `D`.
2. **Static Typing (`mypy`)**:
   - All modules, functions, methods, and class attributes must have explicit type annotations.
   - No untyped definitions (`disallow_untyped_defs = true`, `no_implicit_optional = true`).
   - Use `django-stubs` and `djangorestframework-stubs` for ORM querysets, models, views, and serializers.
3. **Google-Style Docstrings**:
   - Every module, class, public function, and method must contain a Google-style docstring (`convention = "google"`).
   - Document `Args:`, `Returns:`, and `Raises:` where applicable.
4. **Clean Domain Architecture**:
   - Keep business logic in `services.py` modules and transaction boundaries.
   - Maintain constant-time comparisons for secrets/PINs (`secrets.compare_digest`).
   - Prevent N+1 queries using `.select_related()` and `.prefetch_related()`.

### Frontend Standards (TypeScript / React)

1. **Biome Linting & Formatting**:
   - Use Biome (`biome check`) for fast, consistent formatting, linting, and import sorting.
   - 2-space indentation, 100-character print width.
2. **Strict TypeScript**:
   - Enforce `strict: true`, `noImplicitAny: true`, `strictNullChecks: true`, and `noUncheckedIndexedAccess: true`.
   - No loose `any` types; all API models, props, and hook return signatures must be explicitly typed.
3. **TSDoc / JSDoc Documentation**:
   - Provide TSDoc docstrings for all exported interfaces, models, custom hooks, and shared components.
4. **Neutral, student-first look + Apple Fluid feel** (two independent requirements; both are mandatory):
   - **Look (visual language)**: Engage is an LMS-agnostic companion launched from Open edX, Moodle
     and Canvas. The default look is a neutral token theme; each LMS is only a thin preset
     (`data-theme` = `neutral|openedx|moodle|canvas`: brand colour, font, radius, optional header).
     The institution's logo and colour override any preset.
     - Use only semantic design tokens (`bg-surface`, `text-muted`, `bg-primary`, `rounded-control`,
       ...); never raw palette classes (`stone-*`, `amber-*`), hex values, or LMS-named tokens
       (`--pgn-*`) in components. Presets may only change the whitelist in `docs/UI_REVAMP_PLAN.md`.
     - Students and learners are the primary users. Mobile first (375px), 16px body text, one obvious
       primary action per view, visible status text (not colour alone), plain language, a shallow
       three-tab navigation, scannable lists, 44px touch targets, helpful empty states and errors.
       Officer/staff tools are denser (`data-density="compact"`) but never displace the student UI.
     - Flat and calm: 4-8px radii, one elevation signal (border or shadow, not both), underline tabs,
       lists for student data and tables only for officer/dense data, Inter/system sans. No decorative
       glass/backdrop blur, gradients, hover-lift, uppercase tracked eyebrow labels, or
       icon-in-rounded-square branding.
     - Copy is plain and task-first (sentence case, verbs for actions, errors say what to do).
     - WCAG 2.2 AA: contrast (checked by the token test), visible focus, 24px minimum target
       (design to 44px), keyboard use.
   - **Feel (interaction, Apple Fluid Interface principles)**:
     - **Zero tap latency**: immediate press feedback on pointerdown (`whileTap={{ scale: 0.97 }}`).
     - **Critically damped springs**: damping ratio 1.0, response 0.35-0.40s via `motion`
       (`lib/motion.ts` exports the only allowed springs). No bouncy or linear transitions.
     - **Interruptible and gesture-driven**: modals, sheets and menus can be interrupted mid-transition;
       sheets support drag-to-dismiss with a non-drag alternative.
     - **Direct manipulation and spatial continuity**: transitions show where content came from/goes.
     - **Reduced motion**: honour `prefers-reduced-motion` (`MotionConfig reducedMotion="user"` plus a
       global CSS rule); no motion that plays without a user action except one first-load skeleton fade.
     - Feel is applied to the neutral look: do not use blur, lift or stagger effects to express it.
     - Dark mode follows the OS only (`prefers-color-scheme`); there is no theme toggle.
   - Impeccable: use Operate mode with the pinned `PRODUCT.md`/`DESIGN.md`; run `critique` and `audit`
     before merging UI changes; avoid `bolder`/`overdrive`.

## Testing

Use four-space Python indentation and `snake_case` for backend tests. Place service tests in `service/tests/` and Tutor plugin tests in `tutor-plugin/tests/`. Add focused regression coverage for behavior changes and run `make qa` before opening commits. UI PRs include Playwright screenshots at 375 and 1280, light and dark (and each preset once the preset phase lands).

## Commits and Pull Requests

Use imperative Conventional Commit subjects without scope, such as `feat: add student check-in modal` or `fix: resolve race condition in rsvp`. PRs should state the purpose, summarize affected areas, and list checks run. Do not commit credentials, `.env`, virtual environments, or generated static files.
