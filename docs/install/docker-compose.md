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
6. Executes the diagnostic doctor (`manage.py engage_doctor`) to verify configuration integrity before traffic is admitted. A new install shows the warning `No enabled login providers or LTI tools are configured.` until you add one. Only a `[FAIL]` line stops the start.

## Reach Engage and Sign In

1. **Put a TLS reverse proxy in front, on the same host.** Compose publishes Engage on `127.0.0.1` only, at port `8000`, or at `ENGAGE_PORT` if you set it in `.env`. The proxy must pass the original `Host` header, set `X-Forwarded-Proto` to `https`, and add the client address to `X-Forwarded-For`. Caddy does all three by default:

   ```caddyfile
   engage.institution.edu {
       reverse_proxy 127.0.0.1:8000
   }
   ```

   Image uploads can be 5 MB, so raise a lower request limit in the proxy. With more than one proxy, set [`ENGAGE_TRUSTED_PROXY_COUNT`](../configuration.md#core--security). To keep tokens out of the proxy's log, see [Access logs](../operations.md#access-logs).
2. **Create the first staff account and sign in**, as the [README](../../README.md#docker-compose) shows. Then add a [login provider](../configuration.md#authentication--login-providers) or connect [Moodle](../lms/moodle.md) or [Canvas](../lms/canvas.md), so that learners can sign in. A client secret that you name in *Client secret env* must also [reach the containers](../configuration.md#docker-compose-variables).
3. **Set up email**, as described next.

## Email

Set `EMAIL_HOST` and the other `EMAIL_*` values in `.env` (see [Email & Notifications](../configuration.md#email--notifications)), then run `docker compose up -d`. The default `EMAIL_HOST=localhost` means the container itself, which runs no mail server, so every email fails. `engage_doctor` does not check email. Send a test message to find out:

```bash
docker compose exec engage python service/manage.py sendtestemail you@institution.edu
```

Campus staff can also send one to themselves from [Setup health](../operations.md#setup-health-page), which tests the background worker too.

`ConnectionRefusedError` means that no mail server answers at that address. Failed messages also show in two other places:

- `docker compose logs engage-worker` has lines such as `Engage email delivery failed (ConnectionRefusedError)`.
- **Outbound emails** in the Django admin shows each message with its status and last error.

Engage tries a message five times in about eight minutes, then marks it `failed` and does not send it again. Set up email before you invite people.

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
