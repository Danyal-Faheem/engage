# syntax=docker/dockerfile:1.7

ARG PYTHON_VERSION=3.11.11
ARG UV_VERSION=0.12.3

FROM --platform=$BUILDPLATFORM node:22-bookworm-slim AS frontend-builder

WORKDIR /app/frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
RUN npm run build

FROM --platform=$BUILDPLATFORM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv
FROM python:${PYTHON_VERSION}-slim-bookworm AS builder

COPY --from=uv /uv /uvx /bin/

ENV UV_PYTHON_DOWNLOADS=0 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    ENGAGE_BASE_DIR=/app/service \
    ENGAGE_SPA_DIR=/app/spa \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Keep dependency metadata separate from source so ordinary source edits reuse this layer.
COPY pyproject.toml uv.lock .python-version ./
COPY service/pyproject.toml service/pyproject.toml
COPY tutor-plugin/pyproject.toml tutor-plugin/pyproject.toml
RUN uv sync --locked --package engage-service --no-dev --no-install-workspace

COPY service service
# Outside /app/service so a tutor dev source mount over that path cannot hide the SPA.
COPY --from=frontend-builder /app/frontend/dist/ /app/spa/

RUN uv sync --locked --package engage-service --no-dev --no-editable \
    && DJANGO_DEBUG=1 DJANGO_SECRET_KEY=build-only-static-secret \
       uv run --no-sync --package engage-service python /app/service/manage.py collectstatic --noinput

FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime

ENV PATH="/app/.venv/bin:$PATH" \
    ENGAGE_BASE_DIR="/app/service" \
    ENGAGE_SPA_DIR="/app/spa" \
    ENGAGE_MEDIA_ROOT="/app/media" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# UID 999 is what `useradd --system` assigned before the UID was pinned, so existing host
# directories and volumes keep their owner. Tutor's permissions service chowns the media directory
# to this UID; keep the two in step.
RUN groupadd --system --gid 999 engage \
    && useradd --system --uid 999 --gid engage --home-dir /app --no-create-home engage \
    && mkdir -p /app/media \
    && chown engage:engage /app/media

COPY --from=builder --chown=engage:engage /app/.venv /app/.venv
COPY --from=builder --chown=engage:engage /app/spa /app/spa
COPY --from=builder --chown=engage:engage /app/service/manage.py /app/service/manage.py
COPY --from=builder --chown=engage:engage /app/service/scripts/ensure_db_role.py /app/service/scripts/ensure_db_role.py
COPY --from=builder --chown=engage:engage /app/service/staticfiles /app/service/staticfiles

USER engage
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 CMD python -c "import urllib.request, sys; opener = urllib.request.build_opener(urllib.request.ProxyHandler({})); sys.exit(0 if (lambda r: r.getcode() if r else 1)(next((opener.open('http://127.0.0.1:8000/healthz', timeout=4) for _ in [1]), None)) == 200 else 1)"

STOPSIGNAL SIGQUIT

# RedactingGunicornLogger removes bearer tokens that the invite, SAML, LTI and picker routes carry in
# their paths, from both the access and the error log.
CMD ["sh", "-c", "exec gunicorn --bind 0.0.0.0:8000 --worker-tmp-dir /dev/shm --workers \"${GUNICORN_WORKERS:-3}\" --timeout \"${GUNICORN_TIMEOUT:-30}\" --graceful-timeout 30 --logger-class engage.project.gunicorn_logging.RedactingGunicornLogger --access-logfile - --access-logformat '%(h)s %(l)s %(u)s %(t)s \"%(m)s %(U)s %(H)s\" %(s)s %(b)s \"%(a)s\" %(L)s' --error-logfile - engage.project.wsgi:application"]
