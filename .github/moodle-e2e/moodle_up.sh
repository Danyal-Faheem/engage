#!/usr/bin/env bash
# Starts one moodle-docker site (PostgreSQL), installs local_oauth2 and local_engage, seeds fake
# data and runs the provisioning CLI. Secrets only ever go to files under $WORK (mode 600).
#
# Required environment:
#   MOODLE_BRANCH   MOODLE_405_STABLE | MOODLE_503_STABLE | ...
#   MOODLE_PORT     host port, bound to 127.0.0.1
#   WORK            scratch directory (outside the repository)
#   ENGAGE_URL      public base URL of Engage, e.g. http://localhost:8140
#   ENGAGE_PORT     Engage port forwarded from the Moodle container
#   ENGAGE_PROVIDER_ID   UUID used for the Engage login provider in the OAuth redirect URI
#   MOODLE_ADMIN_PASSWORD  MOODLE_E2E_USER_PASSWORD
# Output: $WORK/seed.json and $WORK/connector.json (contains the web service token).
set -euo pipefail

: "${MOODLE_BRANCH:?}" "${MOODLE_PORT:?}" "${WORK:?}" "${ENGAGE_URL:?}" "${ENGAGE_PORT:?}" "${ENGAGE_PROVIDER_ID:?}"
: "${MOODLE_ADMIN_PASSWORD:?}" "${MOODLE_E2E_USER_PASSWORD:?}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
mkdir -p "$WORK"

git clone --quiet --depth 1 --branch "$MOODLE_BRANCH" https://github.com/moodle/moodle "$WORK/moodle"
git clone --quiet --depth 1 https://github.com/moodlehq/moodle-docker "$WORK/moodle-docker"

# Moodle 5.1+ moves the web root to public/. moodle-docker does not know that, so the docroot is
# overridden, and the 5.x tree needs its composer dependencies (the REST router fatals without).
if [ -d "$WORK/moodle/public" ]; then
  PLUGIN_ROOT="public/local"
  DOCROOT="/var/www/html/public"
  docker run --rm -v "$WORK/moodle:/app" -w /app composer:2 \
    install --no-dev --classmap-authoritative --ignore-platform-reqs --no-interaction --quiet
else
  PLUGIN_ROOT="local"
  DOCROOT="/var/www/html"
fi

# local_oauth2 is optional upstream; install it from the matching branch so provision.php --oauth
# can be exercised. It has no licence file upstream, so it is fetched here and never vendored.
git clone --quiet --depth 1 --branch "$MOODLE_BRANCH" \
  https://github.com/enovation/moodle-local_oauth2 "$WORK/moodle/$PLUGIN_ROOT/oauth2"
mkdir -p "$WORK/moodle/$PLUGIN_ROOT/engage"
cp -R "$REPO/moodle-plugin/local_engage/." "$WORK/moodle/$PLUGIN_ROOT/engage/"

# moodle-docker automatically layers its own local.yml. The bridge shares webserver's network
# namespace so Moodle can use localhost for Engage while forwarding to the host-side server.
cat > "$WORK/moodle-docker/local.yml" <<YAML
services:
  webserver:
    environment:
      APACHE_DOCUMENT_ROOT: "$DOCROOT"
    extra_hosts:
      - "host.docker.internal:host-gateway"
  engage-bridge:
    image: alpine/socat:1.8.0.3
    network_mode: "service:webserver"
    restart: unless-stopped
    command: ["TCP-LISTEN:${ENGAGE_PORT},fork,reuseaddr", "TCP:host.docker.internal:${ENGAGE_PORT}"]
YAML

export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-moodle-e2e-${MOODLE_PORT}}"
export MOODLE_DOCKER_WWWROOT="$WORK/moodle"
export MOODLE_DOCKER_WEB_PORT="127.0.0.1:${MOODLE_PORT}"
export MOODLE_DOCKER_DB=pgsql
DC="$WORK/moodle-docker/bin/moodle-docker-compose"

cp "$WORK/moodle-docker/config.docker-template.php" "$WORK/moodle/config.php"
# moodle-docker sets wwwroot to http://localhost:<port>. Browse that host, not 127.0.0.1: Moodle
# redirects any other host, which turns web service POSTs into GETs.
"$DC" up -d
"$WORK/moodle-docker/bin/moodle-docker-wait-for-db"

"$DC" exec -T webserver php admin/cli/install_database.php --agree-license \
  --fullname="Engage e2e" --shortname=e2e --summary=e2e \
  --adminpass="$MOODLE_ADMIN_PASSWORD" --adminemail=admin@example.com

# Allow only the Engage port through Moodle's curl security; keep the cloud metadata host blocked.
"$DC" exec -T webserver php admin/cli/cfg.php --name=curlsecurityblockedhosts \
  --set=169.254.169.254 > /dev/null
"$DC" exec -T webserver php admin/cli/cfg.php --name=curlsecurityallowedport \
  --set="$(printf '80\n443\n%s' "$ENGAGE_PORT")" > /dev/null
"$DC" exec -T webserver php admin/cli/cfg.php --component=local_engage --name=baseurl \
  --set="$ENGAGE_URL" > /dev/null
"$DC" exec -T webserver php admin/cli/purge_caches.php > /dev/null

"$DC" exec -T -e MOODLE_E2E_USER_PASSWORD="$MOODLE_E2E_USER_PASSWORD" webserver php \
  < "$HERE/seed_moodle.php" | grep '^{' > "$WORK/seed.json"

PROVISION="$PLUGIN_ROOT/engage/cli/provision.php"
rm -f "$WORK/connector.json"
( umask 077
  "$DC" exec -T webserver php "$PROVISION" \
    --engage-url="$ENGAGE_URL" --oauth --provider-id="$ENGAGE_PROVIDER_ID" \
    | sed -n '/^{/,$p' > "$WORK/connector.json" )  # drops moodle-docker's banner line
chmod 600 "$WORK/connector.json"
echo "Moodle ${MOODLE_BRANCH} ready on http://localhost:${MOODLE_PORT}"
echo "$PLUGIN_ROOT" > "$WORK/plugin_root"
