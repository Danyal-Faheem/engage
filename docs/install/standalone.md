# Install with standalone Python

For managed virtual machines, Linux hosts or container platforms without Docker Compose:

## Prerequisites
- Python 3.11 (the service package requires `>=3.11,<3.12`)
- PostgreSQL 16 database cluster (the version in `compose.yml` and CI)
- Node.js 22+ with npm. The web app is not in the `pip install ./service` package, so the guide builds it from the checkout (step 2).

## Step-by-Step Installation

```bash
# 1. Create a dedicated virtual environment
python3.11 -m venv /opt/engage/.venv
source /opt/engage/.venv/bin/activate

# 2. Install the Engage service package from the local repository
#    (pre-release 0.1.0-rc.2; not yet published on PyPI — use a GitHub Release wheel once v0.1.0-rc.2 or v0.1.0 is published)
pip install --upgrade pip setuptools wheel
pip install ./service

# 2b. Build the web app. Run from the repository root. The package above does not include the build.
(cd frontend && npm ci && npm run build)

# 3. Provision database and application role. DATABASE_ADMIN_URL must name the same database as
#    DATABASE_URL. The script creates that database if it is missing.
export DATABASE_ADMIN_URL="postgresql://postgres:admin_password@db.institution.edu:5432/engage"
export DATABASE_URL="postgresql://engage_app:app_password@db.institution.edu:5432/engage"
python service/scripts/ensure_db_role.py

# 4. Set required environment variables. Run every command in this guide, the worker, Gunicorn and
#    cron with the same variables, for example by loading one file with `set -a; . file; set +a`.
export DJANGO_SECRET_KEY="generate-a-strong-random-production-secret"
export DJANGO_DEBUG="0"
export APP_PUBLIC_HOSTS="engage.institution.edu"
export CSRF_TRUSTED_ORIGINS="https://engage.institution.edu"
export ENGAGE_PUBLIC_BASE_URL="https://engage.institution.edu"
export ENGAGE_TRUST_PROXY="1"
# Generate once, keep it with the database backups, and never change it without re-encrypting:
#   python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
export ENGAGE_SECRETS_KEY="paste-the-generated-key"
# manage.py, the worker and Gunicorn must agree on these two paths. The SPA is read from ENGAGE_SPA_DIR,
# because a non-editable install does not find the checkout's frontend/dist.
export ENGAGE_BASE_DIR="$PWD/service"
export ENGAGE_SPA_DIR="$PWD/frontend/dist"

# 5. Apply database migrations
python service/manage.py migrate --noinput
# Creates the database cache table. Engage uses it unless ENGAGE_CACHE_URL or ENGAGE_CACHE_DIR is set.
python service/manage.py createcachetable

# 6. Collect static assets
python service/manage.py collectstatic --noinput

# 7. Create the LTI tool key if none is active, then run the diagnostic doctor.
#    An unconfigured LMS warning is expected until LMS integration is configured.
python service/manage.py engage_rotate_tool_key --if-missing
python service/manage.py engage_doctor

# 8. Launch Gunicorn WSGI server. The logger class redacts token paths from the access and error
#    logs, and the access format leaves out query strings. Keep both, as service/Dockerfile does.
#    The bind address keeps Gunicorn to this host. ENGAGE_TRUST_PROXY=1 trusts X-Forwarded-* headers,
#    so when the proxy runs on another host, bind to a private address and allow port 8000 only
#    from that proxy.
gunicorn \
  --bind 127.0.0.1:8000 \
  --workers 3 \
  --timeout 30 \
  --graceful-timeout 30 \
  --worker-tmp-dir /dev/shm \
  --logger-class engage.project.gunicorn_logging.RedactingGunicornLogger \
  --access-logfile - \
  --access-logformat '%(h)s %(l)s %(u)s %(t)s "%(m)s %(U)s %(H)s" %(s)s %(b)s "%(a)s" %(L)s' \
  --error-logfile - \
  engage.project.wsgi:application
```

## Run the worker

Start the worker as a second long-running process, with the same environment as the web service: `python service/manage.py engage_worker --loop`. It sends email and reminders, runs course syncs and the rollups, and purges expired rows. Without it, none of these run.
