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
4. **Apple Fluid Interface & Impeccable UI Craft**:
   - Adhere to the Apple Fluid Interface principles (`apple-design` skill) and Impeccable UI standards:
     - **Zero Tap Latency**: Immediate tactile feedback on touch/pointerdown (`whileTap={{ scale: 0.97 }}`).
     - **Critically Damped Springs**: Use spring physics (`damping: 1.0`, response `0.35s - 0.4s`) via `motion`. Avoid bouncy or abrupt linear transitions.
     - **Interruptibility**: Modals, sheets, and menus must be interruptible mid-transition.
     - **Visual Craft**: SF Pro / Inter typography, high-contrast accessible states, frosted surfaces (`backdrop-blur-md`), subtle borders, loading skeletons, and empty states.

## Testing

Use four-space Python indentation and `snake_case` for backend tests. Place service tests in `service/tests/` and Tutor plugin tests in `tutor-plugin/tests/`. Add focused regression coverage for behavior changes and run `make qa` before opening commits.

## Commits and Pull Requests

Use imperative Conventional Commit subjects without scope, such as `feat: add student check-in modal` or `fix: resolve race condition in rsvp`. PRs should state the purpose, summarize affected areas, and list checks run. Do not commit credentials, `.env`, virtual environments, or generated static files.
