#!/usr/bin/env bash
# One command to stand up a client's Chatwoot (Community Edition, pinned) and
# the inbox-core service:   ./deploy/chatwoot/stack.sh up
#
# Every docker command is scoped to the compose project "inboxcore" (or
# STACK_PROJECT, with CHATWOOT_PORT, DEMO_PORT and SERVICE_PORT, for a second
# copy on one machine; the end-to-end suite reads them from .local/stack.env); nothing
# here touches any other container, volume or network.
#
#   up                 write local secrets if missing, start everything, seed, wait
#   seed               run the seed again (after connecting a Messenger, Instagram, WhatsApp or email inbox)
#   mode off|draft|auto [KIND=MODE ...] [inbox:ID=MODE ...]
#                      restart the service in that delivery mode, and in the
#                      modes given for a kind of channel (web_widget, messenger,
#                      instagram, whatsapp, email, zalo) or a Chatwoot inbox id; each mode command
#                      replaces the ones before it
#   sources on|off     restart the service with delivery.show_sources on or off
#   quick on|off       restart the service with the quick replies in quick_replies.toml on or off
#   stop-service       stop only the inbox-core service (to see Chatwoot's fallback)
#   start-service      start it again
#   retention DAYS [AUDIT_DAYS]
#                      delete Chatwoot transcripts and core content older than DAYS,
#                      and audit records older than AUDIT_DAYS (default 400)
#   erase CONTACT...   erase people on request, by Chatwoot contact id: each contact's
#                      conversations and the contact, and the core's copy of their
#                      messages (docs/erase-one-person.md)
#   logs               every container's logs
#   status             what is running
#   down               stop everything, keep the volumes
#   destroy            stop and delete this project's volumes (asks first)
set -euo pipefail
cd "$(dirname "$0")"
PROJECT=${STACK_PROJECT:-inboxcore}
case "$PROJECT" in *[!a-z0-9_-]*|'') echo "STACK_PROJECT must be lowercase letters, digits, - and _" >&2; exit 1 ;; esac
COMPOSE=(docker compose -p "$PROJECT" -f compose.yaml)
CHATWOOT_PORT=${CHATWOOT_PORT:-3910}
DEMO_PORT=${DEMO_PORT:-3911}
SERVICE_PORT=${SERVICE_PORT:-3912}
export CHATWOOT_PORT DEMO_PORT SERVICE_PORT
CHATWOOT_ORIGIN="http://127.0.0.1:${CHATWOOT_PORT}"
# The visitor's page uses another host name than Chatwoot's dashboard, because
# browsers share cookies across ports of one host.
WIDGET_ORIGIN="http://localhost:${DEMO_PORT}"
SERVICE_ORIGIN="http://127.0.0.1:${SERVICE_PORT}"

rand() { python3 -c "import secrets,sys; print(secrets.token_urlsafe(int(sys.argv[1])))" "$1"; }
hex() { python3 -c "import secrets,sys; print(secrets.token_hex(int(sys.argv[1])))" "$1"; }
require_up() {
  [ -f .local/tokens.env ] || { echo "stack.sh: the stack is not running: run ./deploy/chatwoot/stack.sh up first" >&2; exit 1; }
}

# Chatwoot's Active Record encryption keys (config/application.rb), which
# Instagram's Unified Login (docs/instagram.md) and email_tokens.rb need, and
# without which the seed stops. Each is added to the file once, when it is
# missing, and never replaced: once Chatwoot has encrypted a token with them,
# other keys cannot read it.
add_encryption_keys() {
  local file=$1 name
  for name in ACTIVE_RECORD_ENCRYPTION_PRIMARY_KEY ACTIVE_RECORD_ENCRYPTION_DETERMINISTIC_KEY \
    ACTIVE_RECORD_ENCRYPTION_KEY_DERIVATION_SALT; do
    grep -q "^${name}=" "$file" || printf '%s=%s\n' "$name" "$(hex 32)" >> "$file"
  done
}

write_secrets() {
  mkdir -p .local/demo
  umask 077
  printf 'STACK_PROJECT=%s\nCHATWOOT_PORT=%s\nSERVICE_PORT=%s\n' "$PROJECT" "$CHATWOOT_PORT" "$SERVICE_PORT" > .local/stack.env
  if [ ! -f .local/chatwoot.env ]; then
    local pg rd
    pg=$(hex 16); rd=$(hex 16)
    cat > .local/chatwoot.env <<ENV
SECRET_KEY_BASE=$(hex 64)
FRONTEND_URL=${CHATWOOT_ORIGIN}
FORCE_SSL=false
ENABLE_ACCOUNT_SIGNUP=false
POSTGRES_HOST=postgres
POSTGRES_USERNAME=postgres
POSTGRES_PASSWORD=${pg}
REDIS_PASSWORD=${rd}
REDIS_URL=redis://:${rd}@redis:6379
RAILS_LOG_TO_STDOUT=true
# The quietest level that still reports failures; see docs/chatwoot.md for what it hides.
LOG_LEVEL=${CHATWOOT_LOG_LEVEL:-warn}
ACTIVE_STORAGE_SERVICE=local
# The bot service is on the compose network, a private address SafeFetch blocks by default.
SAFE_FETCH_ALLOW_PRIVATE_NETWORK=true
# No usage counts to Chatwoot's hub (lib/chatwoot_hub.rb).
DISABLE_TELEMETRY=true
ENV
  fi
  # Chatwoot's own address follows CHATWOOT_PORT, which may have changed since
  # the file was written: Chatwoot builds links and Instagram's sign-in return
  # address from it.
  sed "s|^FRONTEND_URL=.*|FRONTEND_URL=${CHATWOOT_ORIGIN}|" .local/chatwoot.env > .local/chatwoot.env.new
  mv .local/chatwoot.env.new .local/chatwoot.env
  add_encryption_keys .local/chatwoot.env
  if [ ! -f .local/people.env ]; then
    cat > .local/people.env <<ENV
CHATWOOT_ADMIN_EMAIL=admin@brambleford.example
CHATWOOT_ADMIN_PASSWORD=Local-$(hex 6)-Aa1!
CHATWOOT_AGENT_EMAIL=volunteer@brambleford.example
CHATWOOT_AGENT_PASSWORD=Local-$(hex 6)-Bb2!
ENV
  fi
  if [ ! -f .local/secrets.env ]; then
    cat > .local/secrets.env <<ENV
INBOX_CORE_WEBHOOK_PATH_TOKEN=$(rand 32)
INBOX_CORE_TAB_SECRET=$(rand 48)
INBOX_CORE_ENCRYPTION_KEYS=k1:$(python3 -c "import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())")
ENV
  fi
  [ -f .local/mode ] || echo "${INBOX_CORE_MODE:-auto}" > .local/mode
  [ -f .local/sources ] || echo off > .local/sources
  [ -f .local/quick ] || echo off > .local/quick
  write_client_config
}

write_client_config() {
  # The worked example's configuration, with its daily cap of 40 automatic
  # sends raised so the end-to-end suite can run many times in one day, and
  # delivery.show_sources set from .local/sources (off unless turned on).
  local show=false
  [ "$(cat .local/sources)" = on ] && show=true
  sed -e 's/^daily_send_cap = .*/daily_send_cap = 1000/' \
    -e "s/^\\[delivery\\]\$/[delivery]\\nshow_sources = ${show}/" \
    ../../src/inbox_core/examples/tool_library/client.toml > .local/client.toml
  if [ "$(cat .local/quick 2>/dev/null)" = on ]; then
    cat quick_replies.toml >> .local/client.toml
  fi
  # Not a secret, and the service runs as its own user: readable by all.
  chmod 644 .local/client.toml
}

wait_for() {
  local url=$1 what=$2 tries=${3:-120}
  printf 'waiting for %s' "$what"
  for _ in $(seq "$tries"); do
    if curl -fs -o /dev/null "$url"; then echo " - up"; return 0; fi
    printf '.'; sleep 2
  done
  echo; echo "$what did not come up at $url" >&2; return 1
}

# The database keeps the password it was created with, in the project's volume,
# while .local/chatwoot.env belongs to this copy of the repository. A volume left
# by an earlier bring-up (from another copy, or before .local/ was deleted) does
# not take the password just generated, and Chatwoot would fail to connect.
check_database() {
  local out
  printf 'waiting for the database'
  for _ in $(seq 60); do
    if "${COMPOSE[@]}" exec -T postgres pg_isready -q -h postgres -U postgres >/dev/null 2>&1; then break; fi
    printf '.'; sleep 2
  done
  echo
  # Over the network, not the local socket, which needs no password.
  # shellcheck disable=SC2016 # expanded by the container's shell
  if out=$("${COMPOSE[@]}" exec -T postgres sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" psql -h postgres -U postgres -d postgres -tAc "select 1"' 2>&1); then
    return 0
  fi
  case "$out" in
    *"password authentication failed"*)
      echo "stack.sh: the ${PROJECT} project's database volume (${PROJECT}_postgres_data) was made with another password than deploy/chatwoot/.local/chatwoot.env:
it is left from an earlier bring-up, by another copy of the repository or before .local/ was deleted.
To delete that data and start afresh, run: ./deploy/chatwoot/stack.sh destroy
To keep it and run a separate copy, set STACK_PROJECT and the three ports for every stack.sh command (docs/chatwoot.md)." >&2 ;;
    *) echo "stack.sh: could not sign in to the database: ${out}" >&2 ;;
  esac
  return 1
}

seed() {
  set -a; . .local/people.env; . .local/secrets.env; set +a
  # Messenger's, Instagram's and Gmail's settings (docs/messenger.md,
  # docs/instagram.md, docs/chatwoot.md), from this command's environment when
  # set, passed by name so their values stay off the command line.
  export FB_APP_ID=${FB_APP_ID:-} FB_APP_SECRET=${FB_APP_SECRET:-}
  export FB_VERIFY_TOKEN=${FB_VERIFY_TOKEN:-} FACEBOOK_API_VERSION=${FACEBOOK_API_VERSION:-}
  export INSTAGRAM_APP_ID=${INSTAGRAM_APP_ID:-} INSTAGRAM_APP_SECRET=${INSTAGRAM_APP_SECRET:-}
  export INSTAGRAM_VERIFY_TOKEN=${INSTAGRAM_VERIFY_TOKEN:-} INSTAGRAM_API_VERSION=${INSTAGRAM_API_VERSION:-}
  export INSTAGRAM_CONFIGURATION_ID=${INSTAGRAM_CONFIGURATION_ID:-}
  export INSTAGRAM_UNIFIED_APP_ID=${INSTAGRAM_UNIFIED_APP_ID:-} INSTAGRAM_UNIFIED_APP_SECRET=${INSTAGRAM_UNIFIED_APP_SECRET:-}
  export GOOGLE_OAUTH_CLIENT_ID=${GOOGLE_OAUTH_CLIENT_ID:-} GOOGLE_OAUTH_CLIENT_SECRET=${GOOGLE_OAUTH_CLIENT_SECRET:-}
  local fallback="Thanks for writing to the Brambleford Tool Library. Our assistant is unavailable right now; a volunteer will read your message and reply here."
  "${COMPOSE[@]}" exec -T \
    -e CHATWOOT_ADMIN_EMAIL -e CHATWOOT_ADMIN_PASSWORD -e CHATWOOT_AGENT_EMAIL -e CHATWOOT_AGENT_PASSWORD \
    -e BOT_OUTGOING_URL="http://inbox-core:8000/chatwoot/webhook/${INBOX_CORE_WEBHOOK_PATH_TOKEN}" \
    -e BOT_STEP_BROKER=true \
    -e DASHBOARD_APP_URL="${SERVICE_ORIGIN}/tab" \
    -e WIDGET_ORIGIN="${WIDGET_ORIGIN}" -e FALLBACK_TEXT="${fallback}" \
    -e HANDOFF_ASSIGNEE_EMAIL="${CHATWOOT_ADMIN_EMAIL}" \
    -e FB_APP_ID -e FB_APP_SECRET -e FB_VERIFY_TOKEN -e FACEBOOK_API_VERSION \
    -e INSTAGRAM_APP_ID -e INSTAGRAM_APP_SECRET -e INSTAGRAM_VERIFY_TOKEN -e INSTAGRAM_API_VERSION \
    -e INSTAGRAM_CONFIGURATION_ID -e INSTAGRAM_UNIFIED_APP_ID -e INSTAGRAM_UNIFIED_APP_SECRET \
    -e GOOGLE_OAUTH_CLIENT_ID -e GOOGLE_OAUTH_CLIENT_SECRET \
    rails bundle exec rails runner - < <(cat seed_common.rb seed_installation.rb seed_account.rb) | grep -E '^CHATWOOT_[A-Z_]+=' > .local/tokens.env.new
  mv .local/tokens.env.new .local/tokens.env
  write_service_env
  set -a; . .local/tokens.env; set +a
  sed -e "s|{{CHATWOOT_ORIGIN}}|${CHATWOOT_ORIGIN}|" -e "s|{{WEBSITE_TOKEN}}|${CHATWOOT_WEBSITE_TOKEN}|" \
    demo.html.tmpl > .local/demo/index.html
  echo "seeded account ${CHATWOOT_ACCOUNT_ID}, inbox ${CHATWOOT_INBOX_ID}"
}

write_service_env() {
  set -a; . .local/tokens.env; . .local/secrets.env; set +a
  cat > .local/service.env <<ENV
CHATWOOT_URL=http://rails:3000
CHATWOOT_ORIGIN=${CHATWOOT_ORIGIN}
INBOX_CORE_PUBLIC_ORIGIN=${SERVICE_ORIGIN}
CHATWOOT_ACCOUNT_ID=${CHATWOOT_ACCOUNT_ID}
CHATWOOT_BOT_TOKEN=${CHATWOOT_BOT_TOKEN}
CHATWOOT_BOT_SECRET=${CHATWOOT_BOT_SECRET}
INBOX_CORE_WEBHOOK_PATH_TOKEN=${INBOX_CORE_WEBHOOK_PATH_TOKEN}
INBOX_CORE_TAB_SECRET=${INBOX_CORE_TAB_SECRET}
INBOX_CORE_ENCRYPTION_KEYS=${INBOX_CORE_ENCRYPTION_KEYS}
INBOX_CORE_DATABASE_URL=sqlite:////data/inbox-core.db
INBOX_CORE_AUDIT_PATH=/data/audit.jsonl
# Both ways of assigning a hand-off are configured, to different people: the
# service assigns the volunteer, and the seed's rule (which would assign the
# administrator) stands down for a conversation the service assigns. The
# end-to-end suite checks that exactly one of them is notified.
INBOX_CORE_ASSIGNEE_ID=${CHATWOOT_AGENT_USER_ID}
INBOX_CORE_HOST_STEP_SOCKET=/run/steps/steps.sock
INBOX_CORE_CLASSIFIER=${INBOX_CORE_CLASSIFIER:-example-keywords}
INBOX_CORE_CONFIG=/config/client.toml
INBOX_CORE_MODE=$(cat .local/mode)
INBOX_CORE_MODE_CHANNELS=$(cat .local/mode-channels 2>/dev/null || true)
INBOX_CORE_MODE_INBOXES=$(cat .local/mode-inboxes 2>/dev/null || true)
ENV
  # The step broker's own file: the administrator's token is its alone, never the service's.
  (umask 077 && cat > .local/steps.env <<ENV
CHATWOOT_URL=http://rails:3000
CHATWOOT_ACCOUNT_ID=${CHATWOOT_ACCOUNT_ID}
CHATWOOT_ADMIN_TOKEN=${CHATWOOT_ADMIN_TOKEN}
BOT_URL=http://inbox-core:8000/chatwoot/webhook/${INBOX_CORE_WEBHOOK_PATH_TOKEN}
SOCKET=/run/steps/steps.sock
SOCKET_UID=10001
STATE_DIR=/var/lib/steps
ICONS_DIR=/steps/agent_icons
ENV
  )
}

# compose.yaml names env files that up writes only part way through (service.env
# after Chatwoot is seeded). After a partial first up, empty ones are enough for
# the commands that only stop, inspect or delete what was started.
case "${1:-help}" in
  logs|status|down|destroy)
    mkdir -p .local
    for name in chatwoot service steps; do
      [ -f ".local/${name}.env" ] || (umask 077 && : > ".local/${name}.env")
    done ;;
esac

case "${1:-help}" in
  up)
    write_secrets
    "${COMPOSE[@]}" up -d postgres redis
    check_database
    "${COMPOSE[@]}" run --rm rails bundle exec rails db:chatwoot_prepare
    "${COMPOSE[@]}" up -d rails sidekiq
    wait_for "${CHATWOOT_ORIGIN}/api" "Chatwoot on ${CHATWOOT_ORIGIN}"
    seed
    "${COMPOSE[@]}" up -d --build inbox-core widget-demo
    wait_for "${SERVICE_ORIGIN}/healthz" "inbox-core on ${SERVICE_ORIGIN}" 60
    echo
    echo "Agent dashboard: ${CHATWOOT_ORIGIN} (sign-ins in deploy/chatwoot/.local/people.env)"
    echo "Visitor page:    ${WIDGET_ORIGIN}"
    echo "Delivery mode:   $(cat .local/mode)"
    ;;
  mode)
    usage="usage: $0 mode off|draft|auto [KIND=MODE ...] [inbox:ID=MODE ...]"
    case "${2:-}" in off|draft|auto) ;; *) echo "$usage" >&2; exit 2;; esac
    require_up
    channels=() inboxes=()
    for entry in "${@:3}"; do
      case "$entry" in
        web_widget=*|messenger=*|instagram=*|whatsapp=*|email=*|zalo=*) channels+=("$entry") ;;
        inbox:[1-9]*=*) inboxes+=("${entry#inbox:}") ;;
        *) echo "$usage" >&2; exit 2 ;;
      esac
    done
    echo "$2" > .local/mode
    (IFS=,; echo "${channels[*]}") > .local/mode-channels
    (IFS=,; echo "${inboxes[*]}") > .local/mode-inboxes
    write_service_env
    "${COMPOSE[@]}" up -d --build --force-recreate inbox-core
    wait_for "${SERVICE_ORIGIN}/healthz" "inbox-core in $2 mode" 60
    ;;
  sources)
    case "${2:-}" in on|off) ;; *) echo "usage: $0 sources on|off" >&2; exit 2;; esac
    echo "$2" > .local/sources
    write_client_config
    "${COMPOSE[@]}" up -d --build --force-recreate inbox-core
    wait_for "${SERVICE_ORIGIN}/healthz" "inbox-core with sources $2" 60
    ;;
  quick)
    case "${2:-}" in on|off) ;; *) echo "usage: $0 quick on|off" >&2; exit 2;; esac
    echo "$2" > .local/quick
    write_client_config
    "${COMPOSE[@]}" up -d --build --force-recreate inbox-core
    wait_for "${SERVICE_ORIGIN}/healthz" "inbox-core with quick replies $2" 60
    ;;
  seed) require_up; seed ;;
  stop-service) "${COMPOSE[@]}" stop inbox-core ;;
  start-service)
    "${COMPOSE[@]}" start inbox-core
    wait_for "${SERVICE_ORIGIN}/healthz" "inbox-core" 60
    ;;
  retention)
    days=${2:?usage: $0 retention DAYS [AUDIT_DAYS]}
    audit_days=${3:-400}
    # The administrator's token is passed to this one run only; the service never holds it.
    require_up
    set -a; . .local/tokens.env; set +a
    "${COMPOSE[@]}" exec -T -e CHATWOOT_ADMIN_TOKEN="${CHATWOOT_ADMIN_TOKEN}" inbox-core \
      /app/.venv/bin/python -m inbox_core.chatwoot retention --days "$days" --audit-days "$audit_days"
    ;;
  erase)
    [ $# -ge 2 ] || { echo "usage: $0 erase CONTACT... (Chatwoot contact ids)" >&2; exit 2; }
    contacts=()
    for contact in "${@:2}"; do
      case "$contact" in *[!0-9]*|'') echo "a contact id is a number, not ${contact}" >&2; exit 2 ;; esac
      contacts+=(--contact "$contact")
    done
    # The administrator's token is passed to this one run only; the service never holds it.
    require_up
    set -a; . .local/tokens.env; set +a
    "${COMPOSE[@]}" exec -T -e CHATWOOT_ADMIN_TOKEN="${CHATWOOT_ADMIN_TOKEN}" inbox-core \
      /app/.venv/bin/python -m inbox_core.chatwoot erase "${contacts[@]}"
    ;;
  logs) "${COMPOSE[@]}" logs --no-color --timestamps ;;
  status) "${COMPOSE[@]}" ps ;;
  down) "${COMPOSE[@]}" stop ;;
  destroy)
    read -r -p "Delete the ${PROJECT} project's containers and volumes? [y/N] " answer || true
    case "$answer" in
      [Yy] | [Yy][Ee][Ss]) "${COMPOSE[@]}" down -v ;;
      *) echo "Nothing was deleted: answer y or yes to delete." ;;
    esac
    ;;
  *) sed -n '2,/^set -euo pipefail$/p' "$(basename "$0")" | sed '$d' ;;
esac
