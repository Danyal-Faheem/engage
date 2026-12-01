# Install with Docker Compose

The reference container deployment uses `compose.yml` to run the OCI image with an isolated PostgreSQL database.

## Environment Setup & Secret Rotation

Clone the repository and generate your production configuration from `.env.example`:

```bash
cp .env.example .env
```

Edit `.env` and replace every placeholder (`CHANGE_ME`) with cryptographically secure random values:

```bash
# Generate high-entropy secrets using Python:
python3 -c "import secrets; print(secrets.token_hex(32))"
```

Crucial environment variables in `.env`:
- `DJANGO_SECRET_KEY`: Random 64-character hex string.
- `POSTGRES_ADMIN_PASSWORD`: Superuser password for initial DB setup.
- `ENGAGE_DB_PASSWORD`: Password for the restricted `engage_app` runtime role.
- `APP_PUBLIC_HOSTS`: Domain names hosting Engage (e.g., `engage.institution.edu`).
- `ENGAGE_PUBLIC_BASE_URL`: The public HTTPS address of Engage (e.g., `https://engage.institution.edu`). Deep Linking builds its launch URLs from it, and `engage-init` fails while it is empty.
- `ENGAGE_SECRETS_KEY`: A Fernet key, not a hex string. Generate one with `python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"`. Back it up separately from the database: without it, stored secrets cannot be read.

Compose refuses to run until `DJANGO_SECRET_KEY`, `ENGAGE_SECRETS_KEY`, `POSTGRES_ADMIN_PASSWORD` and `ENGAGE_DB_PASSWORD` are set.

## Service Boot & Idempotent Initialization

Build the container image and execute the initialization container before launching the web service:

```bash
# 1. Build the production multi-stage image
docker compose build

# 2. Run the idempotent database bootstrap job
docker compose run --rm engage-init

# 3. Launch the web service and background worker daemons
docker compose up -d engage engage-worker

# 4. Follow application logs
docker compose logs -f engage engage-worker
```

The `engage-init` task runs idempotently on every deployment:
1. Executes `service/scripts/ensure_db_role.py` via `DATABASE_ADMIN_URL` to create the database and non-superuser role (`ENGAGE_DB_USER`) with least privilege.
2. Applies pending schema migrations (`manage.py migrate --noinput`).
3. Creates the database cache table (`manage.py createcachetable`).
4. Purges stale transient records (`manage.py engage_purge_expired`).
5. Creates the LTI 1.3 tool signing key if none is active (`manage.py engage_rotate_tool_key --if-missing`). Without it, `/lti/jwks/` publishes no keys and Deep Linking cannot sign.
6. Executes the diagnostic doctor (`manage.py engage_doctor`) to verify configuration integrity before traffic is admitted.

## Network & Security Isolation

- **Private Database Network**: PostgreSQL is attached exclusively to the internal Compose network. Port 5432 is **not** exposed to the host network.
- **Least-Privilege Database Role**: The runtime web service operates strictly as `ENGAGE_DB_USER` (`engage_app`), which lacks `SUPERUSER`, `CREATEDB`, or `CREATEROLE` permissions.
- **Non-Root Container**: The application runs as the unprivileged system user `engage` created with `useradd --system` inside the container. Its UID and GID are 999.
- **Healthcheck Probes**: Built-in Docker `HEALTHCHECK` (and the Compose `healthcheck` on `engage`) continually probes `GET /healthz` and marks the container unhealthy if checks fail (`restart: unless-stopped` restarts exited containers, not unhealthy ones).

## Local Development Overlay

To mount local source code and run Django's development server with hot-reload:

```bash
docker compose -f compose.yml -f compose.dev.yml up
```
