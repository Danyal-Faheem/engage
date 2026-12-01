#!/usr/bin/env bash
# One-command local Moodle + Engage stack for development and side-by-side comparison.
#
#   scripts/moodle-dev.sh up     [--branch MOODLE_405_STABLE|MOODLE_503_STABLE] [--wiring wizard|cli]
#   scripts/moodle-dev.sh down   stop Moodle and Engage (keeps data, `up` resumes quickly)
#   scripts/moodle-dev.sh reset  remove containers, volumes and .moodle-dev/<version>/
#   scripts/moodle-dev.sh status
#   scripts/moodle-dev.sh manage <args>  run Engage's manage.py against this stack's database
#   scripts/moodle-dev.sh creds  print where the generated passwords file is (not the passwords)
#
# Moodle runs in moodle-docker (PostgreSQL). Engage runs on the host as the Django DEBUG dev
# server with SQLite (a worker loop drains sync jobs), because the repository's edits are then
# live and the compose dev stack would add a second PostgreSQL and an image build for no gain.
# Everything generated lives under the gitignored .moodle-dev/<version>/ (secrets mode 600).
# The compose project is engage-moodle-dev-<branch>-<tag>, where <tag> is a short hash of this
# checkout's path, so two checkouts or worktrees on one Moodle branch keep separate containers,
# networks and volumes. MOODLE_DEV_PROJECT overrides the name, for example to take over a stack
# started before the tag existed: MOODLE_DEV_PROJECT=engage-moodle-dev-503 scripts/moodle-dev.sh down
#
# Why Engage is http://localhost:8140: Engage's LTI launch cookie is SameSite=Lax under DEBUG, so
# Engage must be same-site with Moodle (cookies ignore ports) or the browser drops it on Moodle's
# cross-site POST. The Moodle container fetches Engage's jwks_uri itself, and inside the container
# "localhost" is the container, so a socat sidecar in its network namespace forwards that port to
# the host-side Engage (via host.docker.internal). Side effect: Engage's sessionid/csrftoken
# cookies are shared with other Engage dev servers on localhost (tutor dev on :8010).
# On Linux the host-gateway address is not loopback, so Engage binds 0.0.0.0 there: set
# ENGAGE_BIND=<docker bridge ip> to narrow it.
set -euo pipefail

# ---- pinned third-party sources (bump deliberately) --------------------------------------------
MOODLE_DOCKER_REPO="https://github.com/moodlehq/moodle-docker"
MOODLE_DOCKER_COMMIT="f0583ec8b00ebdefef51c99f15cd37e19299a998"
OAUTH2_REPO="https://github.com/enovation/moodle-local_oauth2"
OAUTH2_TAG_405="4.5.8"
OAUTH2_COMMIT_405="be8e31bdb995cce2329879e48f3143f6a5d1804d"
OAUTH2_TAG_503="5.3.0"
OAUTH2_COMMIT_503="b532eb1211e2981e5dbb8798bfd01a4523ee4ce0"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
HELPERS="$HERE/moodle-dev"
E2E="$ROOT/.github/moodle-e2e"
ENGAGE_PORT="${ENGAGE_PORT:-8140}"
ENGAGE_HOST="localhost"
ENGAGE_URL="http://${ENGAGE_HOST}:${ENGAGE_PORT}"
if [ -z "${ENGAGE_BIND:-}" ]; then
  [ "$(uname -s)" = "Darwin" ] && ENGAGE_BIND="127.0.0.1" || ENGAGE_BIND="0.0.0.0"
fi
STAFF_EMAIL="engage-admin@example.com"

BRANCH="MOODLE_405_STABLE"
WIRING="wizard"   # wizard: the plugin's Connect to Engage page, driven headless; cli: the CLI path
CMD=""
MANAGE_ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --branch) BRANCH="${2:?--branch needs a value}"; shift 2 ;;
    --branch=*) BRANCH="${1#--branch=}"; shift ;;
    --wiring) WIRING="${2:?--wiring needs a value}"; shift 2 ;;
    --wiring=*) WIRING="${1#--wiring=}"; shift ;;
    up|down|reset|status|creds) CMD="$1"; shift ;;
    manage) CMD="manage"; shift; MANAGE_ARGS=("$@"); break ;;
    -h|--help) sed -n '2,20p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[ -n "$CMD" ] || { sed -n '2,8p' "${BASH_SOURCE[0]}" >&2; exit 2; }

case "$WIRING" in wizard|cli) ;; *) echo "unsupported --wiring $WIRING (use wizard or cli)" >&2; exit 2 ;; esac
case "$BRANCH" in
  MOODLE_405_STABLE) SHORT=405; MOODLE_PORT=8120; MAILPIT_SMTP_PORT=8125; OAUTH2_TAG="$OAUTH2_TAG_405"; OAUTH2_COMMIT="$OAUTH2_COMMIT_405" ;;
  MOODLE_503_STABLE) SHORT=503; MOODLE_PORT=8121; MAILPIT_SMTP_PORT=8126; OAUTH2_TAG="$OAUTH2_TAG_503"; OAUTH2_COMMIT="$OAUTH2_COMMIT_503" ;;
  *) echo "unsupported --branch $BRANCH (use MOODLE_405_STABLE or MOODLE_503_STABLE)" >&2; exit 2 ;;
esac

MOODLE_URL="http://localhost:${MOODLE_PORT}"   # moodle-docker's wwwroot; never browse 127.0.0.1
BASE="$ROOT/.moodle-dev"
DIR="$BASE/$SHORT"
STATE="$DIR/state"
ENGAGE_DIR="$DIR/engage"
ENV_FILE="$ENGAGE_DIR/engage.env"     # mode 600: connector token, OAuth secret, secret key
CREDS="$DIR/credentials.env"          # mode 600: generated passwords
# Exported because the background server and worker run engage_manage in a fresh bash.
export ROOT ENGAGE_URL ENGAGE_HOST ENGAGE_DIR ENV_FILE MOODLE_URL STAFF_EMAIL
checkout_tag() {
  local digest
  if command -v shasum > /dev/null 2>&1; then
    digest="$(printf '%s' "$ROOT" | shasum -a 256)"
  else
    digest="$(printf '%s' "$ROOT" | sha256sum)"
  fi
  printf '%s' "${digest:0:8}"
}
export COMPOSE_PROJECT_NAME="${MOODLE_DEV_PROJECT:-engage-moodle-dev-${SHORT}-$(checkout_tag)}"

log() { printf '[moodle-dev %s] %s\n' "$SHORT" "$*" >&2; }
die() { log "error: $*"; exit 1; }
need() { command -v "$1" > /dev/null 2>&1 || die "$1 is required"; }

# ---- Moodle ------------------------------------------------------------------------------------
export MOODLE_DOCKER_WWWROOT="$DIR/moodle" MOODLE_DOCKER_WEB_PORT="127.0.0.1:${MOODLE_PORT}"
export MOODLE_DOCKER_DB=pgsql
dc() { "$DIR/moodle-docker/bin/moodle-docker-compose" "$@"; }
dcphp() { dc exec -T webserver php "$@"; }   # does not pass stdin through -e; see seed below

clone_sources() {
  if [ ! -e "$STATE/cloned" ]; then
    rm -rf "$DIR/moodle" "$DIR/moodle-docker"
    log "cloning Moodle $BRANCH, moodle-docker and local_oauth2 $OAUTH2_TAG"
    git clone --quiet --depth 1 --branch "$BRANCH" https://github.com/moodle/moodle "$DIR/moodle"
    git clone --quiet "$MOODLE_DOCKER_REPO" "$DIR/moodle-docker"
    git -C "$DIR/moodle-docker" checkout --quiet "$MOODLE_DOCKER_COMMIT"
    if [ -d "$DIR/moodle/public" ]; then
      PLUGIN_ROOT="public/local"
      # Moodle 5.1+ serves from public/; a git checkout needs composer (REST router fatals without).
      docker run --rm -v "$DIR/moodle:/app" -w /app composer:2 \
        install --no-dev --classmap-authoritative --ignore-platform-reqs --no-interaction --quiet
    else
      PLUGIN_ROOT="local"
    fi
    git clone --quiet --depth 1 --branch "$OAUTH2_TAG" "$OAUTH2_REPO" "$DIR/moodle/$PLUGIN_ROOT/oauth2"
    [ "$(git -C "$DIR/moodle/$PLUGIN_ROOT/oauth2" rev-parse HEAD)" = "$OAUTH2_COMMIT" ] \
      || die "local_oauth2 $OAUTH2_TAG is not the pinned commit $OAUTH2_COMMIT"
    echo "$PLUGIN_ROOT" > "$STATE/plugin_root"
    touch "$STATE/cloned"
  fi
  PLUGIN_ROOT="$(cat "$STATE/plugin_root")"
}

write_compose_override() {
  local docroot="/var/www/html"
  [ "$PLUGIN_ROOT" = "public/local" ] && docroot="/var/www/html/public"
  # The plugin is bind-mounted read-only so edits in moodle-plugin/local_engage show up live.
  cat > "$DIR/moodle-docker/local.yml" <<YAML
services:
  webserver:
    environment:
      APACHE_DOCUMENT_ROOT: "$docroot"
    extra_hosts:
      - "host.docker.internal:host-gateway"
    volumes:
      - "$ROOT/moodle-plugin/local_engage:/var/www/html/$PLUGIN_ROOT/engage:ro"
  # Inside the Moodle container "localhost" is the container. This sidecar shares the
  # webserver's network namespace and forwards that loopback port to the host-side Engage.
  engage-bridge:
    image: alpine/socat:1.8.0.3
    network_mode: "service:webserver"
    restart: unless-stopped
    command: ["TCP-LISTEN:${ENGAGE_PORT},fork,reuseaddr", "TCP:host.docker.internal:${ENGAGE_PORT}"]
  # Engage runs on the host, so it reaches Mailpit's SMTP port (1025 in the network) via loopback.
  mailpit:
    ports:
      - "127.0.0.1:${MAILPIT_SMTP_PORT}:1025"
YAML
}

write_config() {
  if [ ! -e "$STATE/config" ]; then
    cp "$DIR/moodle-docker/config.docker-template.php" "$DIR/moodle/config.php"
    # A distinct session cookie keeps this site apart from other Moodles on localhost:<port>.
    perl -0pi -e "s|(require_once\\(__DIR__ \\. '/lib/setup.php'\\);)|\\\$CFG->sessioncookie = 'MoodleDev${SHORT}';\\n\\1|" \
      "$DIR/moodle/config.php"
    grep -q "sessioncookie" "$DIR/moodle/config.php" || die "could not set the session cookie"
    touch "$STATE/config"
  fi
}

moodle_up() {
  clone_sources
  write_compose_override
  write_config
  log "starting Moodle containers (PostgreSQL)"
  dc up -d --quiet-pull webserver db engage-bridge > /dev/null 2>&1 || die "docker compose up failed"
  "$DIR/moodle-docker/bin/moodle-docker-wait-for-db" > /dev/null || die "the Moodle database did not start"
  if ! dcphp admin/cli/cfg.php --name=version > /dev/null 2>&1; then
    log "installing Moodle (first run takes a few minutes)"
    # shellcheck disable=SC1090
    . "$CREDS"
    dcphp admin/cli/install_database.php --agree-license --fullname="Engage dev $SHORT" \
      --shortname="dev$SHORT" --summary="Local Engage development" \
      --adminpass="$MOODLE_ADMIN_PASSWORD" --adminemail=admin@example.com > /dev/null
  fi
  # Development site only: let Moodle fetch the host-side Engage (private address, port 8140).
  # The cloud metadata address stays blocked.
  dcphp admin/cli/cfg.php --name=curlsecurityblockedhosts --set=169.254.169.254 > /dev/null
  dcphp admin/cli/cfg.php --name=curlsecurityallowedport --set="$(printf '80\n443\n%s' "$ENGAGE_PORT")" > /dev/null
  dcphp admin/cli/purge_caches.php > /dev/null
}

seed_moodle() {
  # shellcheck disable=SC1090
  . "$CREDS"
  dc exec -T -e MOODLE_DEV_USER_PASSWORD="$MOODLE_USER_PASSWORD" webserver php \
    < "$HELPERS/seed.php" | grep '^{' > "$STATE/seed.json"
  DEV_COURSE_ID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["course_id"])' "$STATE/seed.json")"
  DEV_COHORT_ID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["cohort_id"])' "$STATE/seed.json")"
  export DEV_COURSE_ID DEV_COHORT_ID
}

# ---- Engage ------------------------------------------------------------------------------------
# Runs manage.py with the dev environment. The secret env file (when present) is sourced inside
# the subshell only, so nothing secret reaches this script's own environment or any log.
engage_manage() {
  (
    cd "$ROOT"
    unset DATABASE_URL
    if [ -f "$ENV_FILE" ]; then set -a; . "$ENV_FILE"; set +a; fi
    export DJANGO_DEBUG=1 ENGAGE_ALLOW_INSECURE_DEV=1 ENGAGE_DR_ALLOW_PRIVATE_HOSTS=1
    export ENGAGE_PUBLIC_BASE_URL="$ENGAGE_URL" ENGAGE_BASE_DIR="$ENGAGE_DIR"
    export APP_PUBLIC_HOSTS="localhost,127.0.0.1,${ENGAGE_HOST}"
    export CSRF_TRUSTED_ORIGINS="$ENGAGE_URL"
    export MOODLE_BASE_URL="$MOODLE_URL" ENGAGE_DEV_STAFF_EMAIL="$STAFF_EMAIL"
    uv run --locked --package engage-service python service/manage.py "$@"
  )
}

pid_alive() { [ -f "$1" ] && kill -0 "$(cat "$1")" 2> /dev/null; }

kill_tree() {
  local child
  for child in $(pgrep -P "$1" 2> /dev/null || true); do kill_tree "$child"; done
  kill "$1" 2> /dev/null || true
}

stop_pidfile() {
  if pid_alive "$1"; then
    local pid; pid="$(cat "$1")"
    kill_tree "$pid"
    for _ in $(seq 1 20); do kill -0 "$pid" 2> /dev/null || break; sleep 0.25; done
  fi
  rm -f "$1"
}

engage_healthy() { curl -fsS --max-time 3 --resolve "${ENGAGE_HOST}:${ENGAGE_PORT}:127.0.0.1" "$ENGAGE_URL/healthz" > /dev/null 2>&1; }

prepare_engage() {
  mkdir -p "$ENGAGE_DIR"
  if [ ! -f "$ENV_FILE" ]; then
    ( umask 077; printf 'DJANGO_SECRET_KEY=%s\n' "$(openssl rand -hex 32)" > "$ENV_FILE" )
  fi
  # Key for the secrets Engage stores encrypted (the wizard's pushed token and OAuth secret): a
  # Fernet key is 32 random bytes, url-safe base64. Written once, never printed.
  if ! grep -q '^ENGAGE_SECRETS_KEY=' "$ENV_FILE"; then
    ( umask 077; printf 'ENGAGE_SECRETS_KEY=%s\n' "$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '\n')" >> "$ENV_FILE" )
  fi
  # Outbox mail goes to Mailpit's SMTP port published on loopback by write_compose_override.
  if ! grep -q '^EMAIL_HOST=' "$ENV_FILE"; then
    ( umask 077; printf 'EMAIL_HOST=127.0.0.1\nEMAIL_PORT=%s\n' "$MAILPIT_SMTP_PORT" >> "$ENV_FILE" )
    stop_engage   # a running server and worker read the env only at start; up restarts them
  fi
  if [ ! -f "$ROOT/frontend/dist/index.html" ] && [ ! -f "$ROOT/service/src/engage/spa/index.html" ]; then
    log "building the Engage frontend (npm ci + build)"
    (cd "$ROOT/frontend" && npm ci --no-audit --no-fund > /dev/null && npm run build > /dev/null)
  fi
  log "migrating the Engage database"
  engage_manage migrate --noinput > /dev/null
  engage_manage engage_rotate_tool_key --if-missing > /dev/null
}

# Fail before any install work when another process holds the Engage port. A server this stack
# started is left alone: start_engage restarts it when it is not healthy.
check_engage_port() {
  pid_alive "$ENGAGE_DIR/server.pid" && return 0
  if (exec 3<> "/dev/tcp/127.0.0.1/${ENGAGE_PORT}") 2> /dev/null; then
    die "port ${ENGAGE_PORT} is already in use (another Engage dev stack? run its 'down' first)"
  fi
}

start_engage() {
  if pid_alive "$ENGAGE_DIR/server.pid" && engage_healthy; then return; fi
  stop_pidfile "$ENGAGE_DIR/server.pid"
  check_engage_port
  log "starting Engage on ${ENGAGE_URL}"
  nohup bash -c "$(declare -f engage_manage); engage_manage runserver ${ENGAGE_BIND}:${ENGAGE_PORT} --noreload" \
    > "$ENGAGE_DIR/server.log" 2>&1 < /dev/null &
  echo $! > "$ENGAGE_DIR/server.pid"
  for _ in $(seq 1 90); do engage_healthy && return; sleep 1; done
  die "Engage did not become healthy; see $ENGAGE_DIR/server.log"
}

start_worker() {
  pid_alive "$ENGAGE_DIR/worker.pid" && return
  nohup bash -c "$(declare -f engage_manage); engage_manage engage_sync --loop --interval 30" \
    > "$ENGAGE_DIR/worker.log" 2>&1 < /dev/null &
  echo $! > "$ENGAGE_DIR/worker.pid"
}

stop_engage() {
  stop_pidfile "$ENGAGE_DIR/worker.pid"
  stop_pidfile "$ENGAGE_DIR/server.pid"
}

# Both the server and the worker read the env file at start, so restart them together.
restart_engage() { stop_engage; start_engage; start_worker; }

# ---- wiring ------------------------------------------------------------------------------------
register_and_approve() {
  [ -e "$STATE/registered" ] && return
  # shellcheck disable=SC1090
  . "$CREDS"
  local invite="$STATE/invite_url"
  ( umask 077; ENGAGE_DEV_STAFF_PASSWORD="$ENGAGE_STAFF_PASSWORD" \
      engage_manage shell < "$HELPERS/engage_prepare.py" | tail -n 1 > "$invite" )
  if [ "$(cat "$invite")" != "REGISTERED" ]; then
    log "running Moodle's Dynamic Registration against Engage (headless Chromium)"
    mkdir -p "$DIR/artifacts"
    FRONTEND_DIR="$ROOT/frontend" MOODLE_URL="$MOODLE_URL" MOODLE_ADMIN_USER=admin \
      MOODLE_ADMIN_PASSWORD="$MOODLE_ADMIN_PASSWORD" INVITE_URL_FILE="$invite" \
      ARTIFACT_DIR="$DIR/artifacts" node "$E2E/register_tool.mjs"
  fi
  rm -f "$invite"
  engage_manage shell < "$HELPERS/engage_approve.py" > /dev/null
  dcphp "$PLUGIN_ROOT/engage/cli/finalize_registration.php" --engage-url="$ENGAGE_URL" --activate > /dev/null
  touch "$STATE/registered"
}

provision_and_connect() {
  [ -e "$STATE/provisioned" ] && return
  [ -f "$STATE/provider_id" ] || python3 -c 'import uuid; print(uuid.uuid4())' > "$STATE/provider_id"
  local provider_id; provider_id="$(cat "$STATE/provider_id")"
  log "provisioning the Moodle web service and OAuth client (secrets go to a mode-600 file)"
  local out="$STATE/provision.json"
  ( umask 077
    dcphp "$PLUGIN_ROOT/engage/cli/provision.php" --engage-url="$ENGAGE_URL" --oauth \
      --provider-id="$provider_id" 2> /dev/null | sed -n '/^{/,$p' > "$out" )
  # Merge the secrets into the Engage env file, replacing earlier values. Never printed.
  ENV_FILE="$ENV_FILE" PROVISION_JSON="$out" python3 - <<'PY'
import json, os, stat
env_path, src = os.environ["ENV_FILE"], os.environ["PROVISION_JSON"]
data = json.load(open(src))
provider = data.get("login_provider")
if not provider:
    raise SystemExit("provision.php returned no OAuth client; is local_oauth2 installed?")
updates = {
    "ENGAGE_CONNECTOR_MOODLE_TOKEN": data["connector"]["token"],
    "ENGAGE_MOODLE_OAUTH_SECRET": provider["client_secret"],
}
keep = [l for l in open(env_path).read().splitlines()
        if l and l.split("=", 1)[0] not in updates]
keep += [f"{k}={v}" for k, v in updates.items()]
fd = os.open(env_path, os.O_WRONLY | os.O_TRUNC | os.O_CREAT, 0o600)
with os.fdopen(fd, "w") as fh:
    fh.write("\n".join(keep) + "\n")
os.chmod(env_path, stat.S_IRUSR | stat.S_IWUSR)
open(os.environ["PROVISION_JSON"] + ".client_id", "w").write(provider["client_id"])
PY
  rm -f "$out"
  local client_id; client_id="$(cat "$out.client_id")"; rm -f "$out.client_id"
  ENGAGE_DEV_PROVIDER_ID="$provider_id" ENGAGE_DEV_OAUTH_CLIENT_ID="$client_id" \
    engage_manage shell < "$HELPERS/engage_connect.py" > /dev/null
  restart_engage   # the token and OAuth secret are only read at process start
  touch "$STATE/provisioned"
}

# Wizard wiring: the plugin's "Connect to Engage" page, driven as the Moodle admin in a headless
# browser. Engage supplies the invite and the approval; there is no CLI provisioning and no
# connector creation here, because the Connector and LoginProvider come from Moodle's signed push.
wizard_wire() {
  [ -e "$STATE/provisioned" ] && return
  # shellcheck disable=SC1090
  . "$CREDS"
  local invite="$STATE/invite_url"
  ( umask 077; ENGAGE_DEV_STAFF_PASSWORD="$ENGAGE_STAFF_PASSWORD" \
      engage_manage shell < "$HELPERS/engage_prepare.py" | tail -n 1 > "$invite" )
  if [ "$(cat "$invite")" = "REGISTERED" ]; then
    rm -f "$invite"; die "Engage already has an approved Moodle registration; run 'reset' first"
  fi
  mkdir -p "$DIR/artifacts"
  # The page accepts a plain-http invite only when Engage's address is configured as http (the
  # secure default is https), so say so for this development site.
  dcphp admin/cli/cfg.php --component=local_engage --name=baseurl --set="$ENGAGE_URL" > /dev/null
  local shots="${WIZARD_SHOT_DIR:-$DIR/artifacts}"
  wizard_step() {
    FRONTEND_DIR="$ROOT/frontend" MOODLE_URL="$MOODLE_URL" MOODLE_ADMIN_USER=admin \
      MOODLE_ADMIN_PASSWORD="$MOODLE_ADMIN_PASSWORD" ARTIFACT_DIR="$shots" \
      INVITE_URL_FILE="$invite" WIZARD_STEP="$1" node "$HELPERS/wizard_connect.mjs"
  }
  log "Connect to Engage page: paste the invite, Connect (Moodle's Dynamic Registration)"
  wizard_step connect
  rm -f "$invite"
  log "Finish setup before approval (expecting 'waiting for approval')"
  wizard_step finish_pending
  engage_manage shell < "$HELPERS/engage_approve.py" > /dev/null
  log "approved in Engage; Check again"
  wizard_step finish
  touch "$STATE/provisioned"
}

# The single wiring entry point: the plugin's wizard by default, the CLI path with --wiring cli.
wire_engage() {
  if [ "$WIRING" = "cli" ]; then
    register_and_approve
    provision_and_connect
  else
    wizard_wire
  fi
}

add_activity() {
  dc exec -T -e ENGAGE_URL="$ENGAGE_URL" webserver php < "$HELPERS/add_activity.php" | tail -n 1 > /dev/null
}

initial_sync() {
  log "syncing the demo course and cohort into Engage"
  # The worker shares the SQLite file, so pause it to avoid "database is locked" during the sync.
  stop_pidfile "$ENGAGE_DIR/worker.pid"
  local rc=0
  engage_manage shell < "$HELPERS/engage_sync.py" | tail -n 1 >&2 || rc=$?
  start_worker
  return "$rc"
}

# ---- commands ----------------------------------------------------------------------------------
gen_password() { printf 'Dev1-%s!' "$(openssl rand -hex 12)"; }

ensure_credentials() {
  if [ ! -f "$CREDS" ]; then
    ( umask 077
      {
        echo "MOODLE_ADMIN_PASSWORD=$(gen_password)"
        echo "MOODLE_USER_PASSWORD=$(gen_password)"
        echo "ENGAGE_STAFF_PASSWORD=$(gen_password)"
      } > "$CREDS" )
  fi
  chmod 600 "$CREDS"
}

print_summary() {
  cat >&2 <<EOF

Moodle ${BRANCH}:  ${MOODLE_URL}
  admin / teacher1 / student1 / student2   (course "Engage Demo Course", activity "Engage")
Engage:            ${ENGAGE_URL}   (admin: ${ENGAGE_URL}/admin/, user ${STAFF_EMAIL})
Passwords:         generated per install, in ${CREDS} (mode 600).
                   Moodle users share MOODLE_USER_PASSWORD; run '$0 creds' for the path.
Log in to Moodle as student1, open the course and click "Engage": it opens in a new tab.
EOF
}

cmd_up() {
  need docker; need git; need uv; need node; need npm; need python3; need openssl; need perl; need curl
  docker info > /dev/null 2>&1 || die "the Docker daemon is not running"
  check_engage_port
  local t0 t1; t0=$(date +%s)
  mkdir -p "$STATE" "$ENGAGE_DIR"
  chmod 700 "$DIR"
  ensure_credentials
  moodle_up
  seed_moodle
  prepare_engage
  if [ ! -e "$STATE/browser" ]; then
    log "installing Playwright Chromium for the registration step"
    (cd "$ROOT/frontend" && { [ -d node_modules ] || npm ci --no-audit --no-fund > /dev/null; } \
      && npx --no-install playwright install chromium > /dev/null)
    touch "$STATE/browser"
  fi
  start_engage
  # Hard gate: Moodle (inside the container) must reach Engage by the exact public URL.
  dc exec -T webserver curl -fsS --max-time 5 "$ENGAGE_URL/healthz" > /dev/null \
    || die "the Moodle container cannot reach ${ENGAGE_URL} (on Linux bind Engage to the docker bridge or 0.0.0.0)"
  wire_engage
  start_worker
  add_activity
  initial_sync
  t1=$(date +%s)
  log "up in $((t1 - t0))s"
  print_summary
}

cmd_down() {
  [ -d "$DIR" ] || { log "nothing to stop"; return; }
  stop_engage
  if [ -d "$DIR/moodle-docker" ]; then dc stop > /dev/null 2>&1 || true; fi
  log "stopped (data kept; '$0 up' resumes, '$0 reset' deletes everything)"
}

cmd_reset() {
  if [ -d "$DIR/moodle-docker" ]; then
    dc down -v --remove-orphans > /dev/null 2>&1 || true
  else
    # No checkout here (a fresh clone or another worktree ran `up`): the containers and volumes
    # are still named by the project, so remove them by name or a stale database survives.
    docker compose -p "$COMPOSE_PROJECT_NAME" down -v --remove-orphans > /dev/null 2>&1 || true
  fi
  stop_engage 2> /dev/null || true
  # Docker may have created root-owned files inside the Moodle tree on Linux; try plainly first.
  rm -rf "$DIR" 2> /dev/null || { docker run --rm -v "$BASE:/b" alpine rm -rf "/b/$SHORT"; }
  rmdir "$BASE" 2> /dev/null || true
  log "reset: containers, volumes and ${DIR} removed"
}

cmd_manage() { engage_manage "${MANAGE_ARGS[@]}"; }

cmd_status() {
  [ -d "$DIR" ] || { echo "no stack in $DIR (run '$0 up')"; return; }
  echo "Moodle ${BRANCH}: ${MOODLE_URL}"
  [ -d "$DIR/moodle-docker" ] && dc ps 2> /dev/null | sed 's/^/  /' || true
  if pid_alive "$ENGAGE_DIR/server.pid" && engage_healthy; then
    echo "Engage: ${ENGAGE_URL} (healthy, pid $(cat "$ENGAGE_DIR/server.pid"))"
  else
    echo "Engage: ${ENGAGE_URL} (not running)"
  fi
  pid_alive "$ENGAGE_DIR/worker.pid" && echo "Engage sync worker: running" || echo "Engage sync worker: stopped"
  echo "Mailpit (mail UI, while Moodle runs): ${MOODLE_URL}/_/mail/"
  echo "Steps done: $(ls "$STATE" 2> /dev/null | tr '\n' ' ')"
  if [ -e "$STATE/provisioned" ]; then
    echo "Wiring: provisioned state file present, so 'up' skips wiring. If Moodle was disconnected since, run Finish setup on the Connect to Engage page, or '$0 reset' (deletes this stack's containers, volumes and data)."
  fi
}

cmd_creds() {
  [ -f "$CREDS" ] || die "no credentials yet (run '$0 up')"
  cat <<EOF
Passwords file (mode $(stat -f '%Lp' "$CREDS" 2> /dev/null || stat -c '%a' "$CREDS")): $CREDS
Keys: MOODLE_ADMIN_PASSWORD (user admin), MOODLE_USER_PASSWORD (teacher1, student1, student2),
      ENGAGE_STAFF_PASSWORD (${STAFF_EMAIL} at ${ENGAGE_URL}/admin/)
Read one with: grep ^MOODLE_USER_PASSWORD= "$CREDS"
EOF
}

"cmd_$CMD"
