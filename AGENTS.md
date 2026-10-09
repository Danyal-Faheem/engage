# Repository Guidelines

## Project Structure

This repository is a Python 3.11 `uv` workspace. Root `pyproject.toml` configures the workspace, shared development tools, pytest, and Ruff. `service/` contains the `engage-service` Django package; application code is under `service/src/engage/`, with tests in `service/tests/`. `tutor-plugin/` contains the independently installable `tutor-contrib-engage` package and its tests. `skills/impeccable/` holds the repository-local skill, references, scripts, and agent configs. Docker Compose files and the service Dockerfile support local and deployment workflows; `.github/workflows/ci.yml` defines CI checks.

## Development Commands

Run from the repository root:

- `make sync` — install the locked workspace and development tools.
- `make check` — run Django system checks with local development settings.
- `make test` — run the service tests with pytest.
- `make lint` — run Ruff checks; `make format` applies Ruff formatting.
- `make build` — build both installable packages.
- `make tutor-plugin` — verify the Tutor plugin imports.
- `uv run --locked --package tutor-contrib-engage --with pytest python -m pytest tutor-plugin/tests/test_rendering.py` — run the Tutor plugin test.

CI also checks the lockfile with `uv lock --check`, validates migrations with `uv run --package engage-service python service/manage.py migrate --check`, and runs `uv run ruff check .`.

## Style and Testing

Use four-space Python indentation and `snake_case` for modules, functions, and variables. Keep code compatible with Python 3.11 and the configured 100-character Ruff line length; Ruff enforces `E`, `F`, `I`, and `UP` rules. Name tests `test_*.py` and place service tests in `service/tests/`; keep Tutor plugin tests in `tutor-plugin/tests/`. Add focused regression coverage for behavior changes and run the relevant package checks above.

## Commits and Pull Requests

This branch has no commits yet. Use imperative Conventional Commit subjects, such as `fix: preserve event capacity`. PRs should state the purpose, summarize affected areas, and list checks run; include screenshots for UI changes. Do not commit credentials, `.env`, virtual environments, or generated static files.
