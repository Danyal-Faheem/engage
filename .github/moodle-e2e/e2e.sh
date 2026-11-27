#!/usr/bin/env bash
# Engage side of the Moodle e2e: start Engage, mint an invite, drive Moodle's Tool URL
# registration with Playwright, approve it, run the sync and assert the mirror.
#
# Required environment: WORK, MOODLE_PORT, ENGAGE_PORT, MOODLE_ADMIN_PASSWORD,
# ENGAGE_E2E_STAFF_PASSWORD; optional DATABASE_URL (PostgreSQL in CI, SQLite when unset). Expects moodle_up.sh to have produced $WORK/connector.json.
# ENGAGE_DR_ALLOW_PRIVATE_HOSTS and DJANGO_DEBUG are set here on purpose: this is a throwaway
# job that talks to a localhost Moodle, and the registration guard refuses private hosts
# otherwise. Never copy these into a real deployment.
set -euo pipefail

DATABASE_URL="${DATABASE_URL:-}"  # unset means SQLite (local runs); CI passes PostgreSQL
: "${WORK:?}" "${MOODLE_PORT:?}" "${ENGAGE_PORT:?}"
: "${MOODLE_ADMIN_PASSWORD:?}" "${ENGAGE_E2E_STAFF_PASSWORD:?}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
ENGAGE_RUN="${ENGAGE_RUN:-uv run --locked --package engage-service python service/manage.py}"
ARTIFACTS="${ARTIFACT_DIR:-$WORK/artifacts}"
mkdir -p "$ARTIFACTS"
umask 077

if [ -z "${ENGAGE_BIND:-}" ]; then
  # On Linux Docker, engage-bridge reaches the host via host.docker.internal (bridge gateway, not
  # 127.0.0.1), so Engage must bind 0.0.0.0 there for the sidecar container to connect.
  if [ "$(uname -s)" = "Darwin" ]; then ENGAGE_BIND="127.0.0.1"; else ENGAGE_BIND="0.0.0.0"; fi
fi
ENGAGE_URL="${ENGAGE_URL:-http://localhost:${ENGAGE_PORT}}"

export DJANGO_DEBUG=1
export DJANGO_SECRET_KEY="e2e-only-secret-key-not-for-production"
ENGAGE_SECRETS_KEY="${ENGAGE_SECRETS_KEY:-$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '\n')}"
export ENGAGE_SECRETS_KEY
export ENGAGE_ALLOW_INSECURE_DEV=1
export ENGAGE_PUBLIC_BASE_URL="$ENGAGE_URL"
export ENGAGE_DR_ALLOW_PRIVATE_HOSTS=1
export MOODLE_BASE_URL="http://localhost:${MOODLE_PORT}"

cd "$REPO"
$ENGAGE_RUN migrate --noinput
$ENGAGE_RUN engage_rotate_tool_key --if-missing
$ENGAGE_RUN runserver "${ENGAGE_BIND}:${ENGAGE_PORT}" --noreload > "$ARTIFACTS/engage.log" 2>&1 &
ENGAGE_PID=$!
cleanup() {
  kill "$ENGAGE_PID" 2>/dev/null || true
  wait "$ENGAGE_PID" 2>/dev/null || true
  if [ -f "$ARTIFACTS/engage.log" ]; then
    local tmp_log=""
    if tmp_log="$(mktemp "${ARTIFACTS}/engage.log.XXXXXX")" \
      && sed -E 's#/lti/register/[^/[:space:]?]+/#/lti/register/[REDACTED]/#g' "$ARTIFACTS/engage.log" > "$tmp_log"; then
      mv "$tmp_log" "$ARTIFACTS/engage.log"
    else
      rm -f "${tmp_log:-}"
    fi
  fi
}
trap cleanup EXIT
for _ in $(seq 1 60); do
  curl -fsS "http://127.0.0.1:${ENGAGE_PORT}/healthz" > /dev/null 2>&1 && break
  sleep 1
done
curl -fsS "http://127.0.0.1:${ENGAGE_PORT}/healthz" > /dev/null

export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-moodle-e2e-${MOODLE_PORT}}"
export MOODLE_DOCKER_WWWROOT="$WORK/moodle"
export MOODLE_DOCKER_WEB_PORT="127.0.0.1:${MOODLE_PORT}"
export MOODLE_DOCKER_DB=pgsql
# Fail early if the Moodle container cannot reach Engage through the bridge sidecar.
"$WORK/moodle-docker/bin/moodle-docker-compose" exec -T webserver \
  curl -fsS --max-time 5 "$ENGAGE_PUBLIC_BASE_URL/healthz" > /dev/null \
  || { echo "the Moodle container cannot reach ${ENGAGE_PUBLIC_BASE_URL}" >&2; exit 1; }

# 1. Engage staff mint an invite. The URL is a secret: file only, masked in Actions logs.
rm -f "$WORK/invite_url"
( umask 077; $ENGAGE_RUN shell < "$HERE/engage_prepare.py" | tail -n 1 > "$WORK/invite_url" )
chmod 600 "$WORK/invite_url"
echo "::add-mask::$(cat "$WORK/invite_url")"

# 2. The Moodle admin pastes it into Moodle's own Tool URL flow.
FRONTEND_DIR="$REPO/frontend" MOODLE_URL="$MOODLE_BASE_URL" MOODLE_ADMIN_USER=admin \
  INVITE_URL_FILE="$WORK/invite_url" ARTIFACT_DIR="$ARTIFACTS" \
  node "$HERE/register_tool.mjs"

# 3. The registration is in Engage, disabled. Staff approve it and a connector is created.
IDS="$($ENGAGE_RUN shell < "$HERE/engage_finish.py" | tail -n 1)"
CONNECTOR_ID="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["connector"])' "$IDS")"

# 4. Finish the Moodle side of the tool (new window, chooser visibility, activate), then sync.
PLUGIN_ROOT="$(cat "$WORK/plugin_root")"
"$WORK/moodle-docker/bin/moodle-docker-compose" exec -T webserver \
  php "$PLUGIN_ROOT/engage/cli/finalize_registration.php" --engage-url="$ENGAGE_PUBLIC_BASE_URL" --activate

TOKEN="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["connector"]["token"])' "$WORK/connector.json")"
echo "::add-mask::$TOKEN"
EXPECTED_COURSE_ID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["course_id"])' "$WORK/seed.json")"
EXPECTED_COHORT_ID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["cohort_id"])' "$WORK/seed.json")"
ENGAGE_CONNECTOR_MOODLE_TOKEN="$TOKEN" CONNECTOR_ID="$CONNECTOR_ID" \
  EXPECTED_COURSE_ID="$EXPECTED_COURSE_ID" EXPECTED_COHORT_ID="$EXPECTED_COHORT_ID" \
  $ENGAGE_RUN shell < "$HERE/engage_sync_assert.py"

# 5. Secret hygiene: the web service token must not be in the Engage database.
if [ "${DATABASE_URL#postgres}" != "$DATABASE_URL" ] && command -v pg_dump > /dev/null; then
  if pg_dump "$DATABASE_URL" | grep -qF -- "$TOKEN"; then
    echo "the Moodle web service token was found in the Engage database" >&2
    exit 1
  fi
fi
echo "moodle e2e passed"
