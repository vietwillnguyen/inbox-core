#!/usr/bin/env bash
# The public demo bundle for the made-up Quillmoor Cycle Works. One command:
#
#   ./deploy/demo/demo.sh up
#
# With no deploy/demo/.env it runs locally: plain HTTP on 127.0.0.1:3930, host
# names under demo.localhost, and the stand-in model, so it needs no key and no
# network beyond pulling images. With a .env copied from .env.example (on the
# server) it serves DEMO_DOMAIN on ports 80 and 443 with certificates from
# Let's Encrypt, and the models DEMO_MODELS names, first one first, each next
# one taking over when one fails. With DEMO_TUNNEL=on in that .env it publishes
# no port at all: a Cloudflare Tunnel connects out to the proxy and Cloudflare
# serves the certificates. DEMO_ENV_FILE names a settings
# file other than deploy/demo/.env. DEMO_CLIENT_DIR names another client's
# directory (its client.toml, and knowledge.md unless DEMO_KNOWLEDGE names the
# knowledge file; DEMO_GOLDEN names its test file, imported by the service at
# start, when it has one) to run instead of the made-up shop in client/; such a client's
# inbox is open every day all day. The owner's dashboard carries the product's
# name and logo, DEMO_PRODUCT_NAME (inbox-core) and DEMO_PRODUCT_LOGO
# (brand/inbox-core.png; empty for Chatwoot's own), and the widget the client's
# name and logo, without Chatwoot's "Powered by" line. The logo is the one the
# client's page.toml names, or the one DEMO_LOGO names instead, also served
# beside the visitor's page (the bundled shop has none). The LiteLLM gateway
# records every model call, metadata only and never its text, in its own
# database: spend reads them. In a local run only, DEMO_LITELLM_UI=on adds the
# gateway's dashboard at llm.demo.localhost; it is refused with TLS, the tunnel
# or any address beyond loopback. DEMO_LITELLM_UI=private, anywhere, publishes
# the dashboard on this host's 127.0.0.1:DEMO_LITELLM_UI_PORT (4000) only, for
# a private tunnel such as AWS Session Manager's port forwarding, and never
# through the proxy. DEMO_MODE (off, draft or auto) replaces the client's
# delivery mode for every channel; DEMO_MODE_CHANNELS (such as
# web_widget=auto,email=draft) sets it for a kind of channel and
# DEMO_MODE_INBOXES (such as 3=auto) for one Chatwoot inbox, before anything
# the client's [delivery] says (docs/design.md, "Delivery"). DEMO_ALERT_URL (an Apprise URL such as a Discord webhook)
# is told of hand-offs, held drafts and a model that stops answering; as a
# Discord webhook, also of 50% and 80% of the daily model budget spent, and
# each day of the day before's model spend. The
# service keeps its audit records in a file on its data volume, which outlives
# every redeploy and restart. See docs/demo.md.
#
#   up              write secrets if missing, start everything, seed, wait
#                   (first waits while DEMO_MAX_STACKS other demo stacks run, default 2)
#   seed            run the seed again (after connecting a Messenger, Instagram or WhatsApp inbox)
#   settings        the mode and public origins this configuration gives
#   urls            every address and command to open the running demo (up prints it too)
#   signin [sync]   when the dashboard refuses the sign-in in .local/people.env: check
#                   it against the database and lift Chatwoot's sign-in lock (a few
#                   wrong tries lock every browser here out for up to 15 minutes);
#                   sync also sets the administrator's password, and its email
#                   when the file's changed since the seed, to the file's
#                   (run it before the next up or seed, which would make a
#                   second administrator with the new email)
#   modes           the delivery mode the running service gives each kind of channel
#                   and each inbox in Chatwoot, and where it was set
#   smoke [--strict] [--models]
#                   check every public route, and ask each of the client's [smoke]
#                   questions on the website chat and every Messenger, Instagram and
#                   WhatsApp inbox: the answer, its audit record and its conversation (then deleted);
#                   an inbox to reconnect or with no app secret warns, or fails with --strict;
#                   --models (a model change's gate) also fails a message no model
#                   route classified, which is otherwise handed to a person and passes
#   models          the routes behind the model name "assistant", first route first,
#                   and what the running gateway serves
#   reload-models   apply DEMO_MODELS (the routes and their order) and the model keys
#                   now, restarting the LiteLLM gateway and its spend watch alone: no
#                   rebuild, nothing else restarts
#   spend           the model spend in the daily cap's current window against
#                   DEMO_DAILY_BUDGET_USD, and calls, failures and cost by route, kind of
#                   channel and purpose, today and over the last 7 days (UTC), with the
#                   fallbacks to the next route (numbers only)
#   status          what is running
#   metrics         inbox-core's counters by reason (numbers only)
#   audit           the audit records, one JSON object a line (no message text)
#   memory          each container's memory use now, and the total
#   reset [DAYS]    delete conversations older than DAYS (default 1) right now,
#                   and audit records older than DEMO_AUDIT_DAYS
#                   (DAYS is required when DEMO_RESET_DAYS is off)
#   erase CONTACT...
#                   erase people on request, by Chatwoot contact id: each contact's
#                   conversations and the contact, and the service's copy of their
#                   messages (docs/erase-one-person.md)
#   backup FILE     write one archive of everything a restore needs to FILE, mode
#                   600: Chatwoot's database and stored files, the service's data
#                   (its database and audit records) and the generated secrets and
#                   sign-in; the stack keeps running (exit status 3: no generated
#                   secrets or no running database, so nothing to back up)
#   restore [--yes] FILE
#                   replace this project's conversations, settings and generated
#                   secrets with a backup of the same client (asks first; keeps
#                   what was there in .local/before-restore.tar), then run up
#   logs            every container's logs
#   down            stop everything, keep the data
#   destroy         stop and delete this project's containers and volumes (asks first)
#
# Every docker command is scoped to the compose project "inboxcore-demo"
# (DEMO_PROJECT in the settings names another, for a second copy on one machine);
# nothing here touches any other container, volume or network (up only counts
# the other demo projects' running containers, to keep to DEMO_MAX_STACKS).
set -euo pipefail
# DEMO_CLIENT_DIR, DEMO_KNOWLEDGE, DEMO_LOGO, DEMO_GOLDEN and DEMO_PRODUCT_LOGO may be relative to where demo.sh is run from.
CALLER_DIR=$PWD
# The settings the caller named in the environment that choose the stack (its
# settings file, project, ports, host names and client) or that the seed
# applies on every run (the client's logo, the product's name and logo), before
# the settings file is read: the commands urls prints carry them, so they reach
# this same stack and seed it the same. Never a key or a token. Paths are made
# absolute, as demo.sh reads them. An empty DEMO_PRODUCT_LOGO is carried too,
# since it asks for Chatwoot's own name and logo.
CALLER_SETTINGS=()
for name in DEMO_ENV_FILE DEMO_PROJECT DEMO_HTTP_BIND DEMO_HTTPS_BIND DEMO_DOMAIN \
  DEMO_CHAT_HOST DEMO_BOT_HOST DEMO_TLS DEMO_TUNNEL DEMO_LITELLM_UI DEMO_LITELLM_UI_PORT DEMO_CLIENT_DIR \
  DEMO_KNOWLEDGE DEMO_LOGO DEMO_GOLDEN DEMO_PRODUCT_NAME DEMO_PRODUCT_LOGO; do
  value=${!name:-}
  [ -n "$value" ] || { [ "$name" = DEMO_PRODUCT_LOGO ] && [ -n "${DEMO_PRODUCT_LOGO+set}" ]; } || continue
  case "$name" in
    DEMO_ENV_FILE) case "$value" in /*) ;; *) value="$(cd "$(dirname "$0")" && pwd)/${value}" ;; esac ;;
    DEMO_CLIENT_DIR|DEMO_KNOWLEDGE|DEMO_LOGO|DEMO_GOLDEN|DEMO_PRODUCT_LOGO)
      case "$value" in ""|/*) ;; *) value="${CALLER_DIR}/${value}" ;; esac ;;
  esac
  CALLER_SETTINGS+=("${name}=$(printf '%q' "$value")")
done
unset name value
cd "$(dirname "$0")"
ENV_FILE=${DEMO_ENV_FILE:-.env}

rand() { python3 -c "import secrets,sys; print(secrets.token_urlsafe(int(sys.argv[1])))" "$1"; }
hex() { python3 -c "import secrets,sys; print(secrets.token_hex(int(sys.argv[1])))" "$1"; }
die() { echo "demo.sh: $*" >&2; exit 1; }

# mode_list NAME VALUE KEY_PATTERN WHAT: VALUE, a list of key=mode separated by
# commas, with every key matching KEY_PATTERN (WHAT says what a key is) and
# named once, every mode off, draft or auto; printed without spaces. Anything
# else stops here, as the service would refuse it.
mode_list() {
  local name=$1 value=$2 pattern=$3 what=$4 entry key mode seen=" " out=() items=()
  local IFS=,
  read -r -a items <<< "$value"
  for entry in "${items[@]}"; do
    entry=${entry//[[:space:]]/}
    [ -n "$entry" ] || continue
    key=${entry%%=*} mode=${entry#*=}
    [[ "$entry" == *=* ]] || die "${name}: ${entry} is not key=mode"
    [[ "$key" =~ $pattern ]] || die "${name}: ${key} is not ${what}"
    case "$mode" in off|draft|auto) ;; *) die "${name}: the mode for ${key} must be off, draft or auto" ;; esac
    case "$seen" in *" ${key} "*) die "${name}: ${key} is named twice" ;; esac
    seen+="${key} "
    out+=("${key}=${mode}")
  done
  printf '%s' "${out[*]}"
}
absolute() { case "$1" in /*) printf '%s' "$1" ;; *) printf '%s/%s' "$CALLER_DIR" "$1" ;; esac; }

# The routes behind the one model name inbox-core asks for, "assistant", in the
# order DEMO_MODELS names them (comma separated, such as gemini,openrouter): the
# gateway tries each in turn on the same call (litellm/config.yaml). Without
# DEMO_MODELS, DEMO_MODEL names one route, as before it existed; with neither,
# the stand-in. A route whose key is not set is skipped with a warning, so a
# missing optional key never stops the rest; with no route left, it stops.
# Sets MODEL_ROUTES.
model_routes() {
  local named=DEMO_MODELS list route missing=() item items=()
  if [ -n "${DEMO_MODELS:-}" ]; then
    list=$DEMO_MODELS
  else
    named=DEMO_MODEL list=${DEMO_MODEL:-stand-in}
  fi
  MODEL_ROUTES=()
  IFS=, read -r -a items <<< "${list// /}"
  for item in "${items[@]}"; do
    [ -n "$item" ] || continue
    route=$item
    case " ${MODEL_ROUTES[*]} ${missing[*]} " in *" ${route} "*) die "${named} names ${route} twice" ;; esac
    case "$route" in
      stand-in) ;;
      gemini)
        if [ -z "${GEMINI_API_KEY:-}" ]; then
          missing+=("$route")
          echo "demo.sh: skipping the gemini route: it needs GEMINI_API_KEY, in ${ENV_FILE} or in this command's environment" >&2
          continue
        fi ;;
      openrouter)
        if [ -z "${OPENROUTER_API_KEY:-}" ]; then
          missing+=("$route")
          echo "demo.sh: skipping the openrouter route: it needs OPENROUTER_API_KEY, in ${ENV_FILE} or in this command's environment" >&2
          continue
        fi
        # Any free model, or a paid one named here: a slug without :free costs
        # money, so a paid model is added to this list on purpose, after it has
        # been scored and its price checked against the gateway's (litellm/routes.py).
        case "$DEMO_OPENROUTER_MODEL" in
          openrouter/*:free) ;;
          openrouter/google/gemini-3.5-flash-lite) ;;
          *) die "DEMO_OPENROUTER_MODEL must be a free OpenRouter model (openrouter/<slug>:free) or openrouter/google/gemini-3.5-flash-lite" ;;
        esac ;;
      *)
        if [ "$named" = DEMO_MODEL ]; then die "DEMO_MODEL must be stand-in, gemini or openrouter"; fi
        die "DEMO_MODELS: ${route} is not a route: name stand-in, gemini or openrouter, comma separated" ;;
    esac
    MODEL_ROUTES+=("$route")
  done
  if [ "${#MODEL_ROUTES[@]}" -eq 0 ]; then
    [ "${#missing[@]}" -eq 0 ] || die "no model route can run: ${missing[*]} needs its key (GEMINI_API_KEY for gemini, OPENROUTER_API_KEY for openrouter)"
    die "${named} names no route: name stand-in, gemini or openrouter, comma separated"
  fi
}
# The routes for people: "gemini, then openrouter".
routes_text() { local IFS=,; printf '%s' "${MODEL_ROUTES[*]}" | sed 's/,/, then /g'; }

# --- settings: the owner's .env on a server, local defaults otherwise -------
load_settings() {
  DEMO_TUNNEL=${DEMO_TUNNEL:-off}
  if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck source=/dev/null
    . "$ENV_FILE"
    set +a
    DEMO_TUNNEL=${DEMO_TUNNEL:-off}
    : "${DEMO_DOMAIN:?set DEMO_DOMAIN in ${ENV_FILE}}"
    if [ "$DEMO_TUNNEL" = on ]; then
      # Cloudflare ends TLS and connects out to the proxy: no certificates
      # here, and nothing published beyond this machine's loopback.
      [ -n "${DEMO_TUNNEL_TOKEN:-}" ] || die "DEMO_TUNNEL=on needs DEMO_TUNNEL_TOKEN in ${ENV_FILE}"
      [ "${DEMO_TLS:-off}" = off ] || die "DEMO_TUNNEL=on and DEMO_TLS=on are exclusive: Cloudflare serves the certificates"
      DEMO_TLS=off
      DEMO_ACME_EMAIL=${DEMO_ACME_EMAIL:-owner@example.com}
      DEMO_HTTP_BIND=${DEMO_HTTP_BIND:-127.0.0.1:3930}
      DEMO_HTTPS_BIND=${DEMO_HTTPS_BIND:-127.0.0.1:3931}
    else
      : "${DEMO_ACME_EMAIL:?set DEMO_ACME_EMAIL in ${ENV_FILE}}"
      DEMO_TLS=${DEMO_TLS:-on}
      DEMO_HTTP_BIND=${DEMO_HTTP_BIND:-80}
      DEMO_HTTPS_BIND=${DEMO_HTTPS_BIND:-443}
    fi
  else
    DEMO_DOMAIN=${DEMO_DOMAIN:-demo.localhost}
    DEMO_ACME_EMAIL=${DEMO_ACME_EMAIL:-owner@example.com}
    DEMO_TLS=${DEMO_TLS:-off}
    DEMO_HTTP_BIND=${DEMO_HTTP_BIND:-127.0.0.1:3930}
    DEMO_HTTPS_BIND=${DEMO_HTTPS_BIND:-127.0.0.1:3931}
  fi
  DEMO_GEMINI_MODEL=${DEMO_GEMINI_MODEL:-gemini/gemini-3.5-flash-lite}
  DEMO_OPENROUTER_MODEL=${DEMO_OPENROUTER_MODEL:-openrouter/google/gemini-3.5-flash-lite}
  DEMO_GEMINI_EMBEDDING_MODEL=${DEMO_GEMINI_EMBEDDING_MODEL:-gemini/gemini-embedding-2}
  DEMO_DAILY_BUDGET_USD=${DEMO_DAILY_BUDGET_USD:-1.00}
  DEMO_ADMIN_EMAIL=${DEMO_ADMIN_EMAIL:-owner@quillmoor.example}
  DEMO_RATE_MESSAGES_PER_MINUTE=${DEMO_RATE_MESSAGES_PER_MINUTE:-6}
  DEMO_RATE_MESSAGES_BURST=${DEMO_RATE_MESSAGES_BURST:-5}
  DEMO_RATE_CONTACTS_PER_HOUR=${DEMO_RATE_CONTACTS_PER_HOUR:-30}
  DEMO_RATE_CONTACTS_BURST=${DEMO_RATE_CONTACTS_BURST:-10}
  DEMO_RESET_DAYS=${DEMO_RESET_DAYS:-1}
  DEMO_RESET_EVERY_SECONDS=${DEMO_RESET_EVERY_SECONDS:-3600}
  # The audit records' own period, whatever DEMO_RESET_DAYS says: the reports
  # count from them, so they outlive the conversations (inbox_core.retention's
  # AUDIT_DAYS and MIN_AUDIT_DAYS).
  DEMO_AUDIT_DAYS=${DEMO_AUDIT_DAYS:-400}
  case "$DEMO_AUDIT_DAYS" in
    *[!0-9]*|'') die "DEMO_AUDIT_DAYS must be a whole number of days, 62 to 3650" ;;
  esac
  [ "${#DEMO_AUDIT_DAYS}" -le 5 ] && [ "$((10#$DEMO_AUDIT_DAYS))" -ge 62 ] && [ "$((10#$DEMO_AUDIT_DAYS))" -le 3650 ] \
    || die "DEMO_AUDIT_DAYS must be a whole number of days, 62 to 3650"
  DEMO_AUDIT_DAYS=$((10#$DEMO_AUDIT_DAYS))
  # What the visitor's page and the widget say about keeping conversations,
  # from the reset period: off keeps them until someone deletes them.
  case "$DEMO_RESET_DAYS" in
    off) RETENTION_NOTICE="Conversations are kept until deleted on request" ;;
    *[!0-9]*|'') die "DEMO_RESET_DAYS must be a whole number of days, at least 1, or off" ;;
    *)
      [ "$((10#$DEMO_RESET_DAYS))" -ge 1 ] || die "DEMO_RESET_DAYS must be a whole number of days, at least 1, or off"
      DEMO_RESET_DAYS=$((10#$DEMO_RESET_DAYS))
      if [ "$DEMO_RESET_DAYS" -eq 1 ]; then
        RETENTION_NOTICE="Conversations are deleted within a day"
      else
        RETENTION_NOTICE="Conversations are deleted within ${DEMO_RESET_DAYS} days"
      fi ;;
  esac
  # Empty: the client's own [delivery] mode.
  DEMO_MODE=${DEMO_MODE:-}
  case "$DEMO_MODE" in ''|off|draft|auto) ;; *) die "DEMO_MODE must be off, draft or auto (or empty for the client's own)" ;; esac
  # Empty: the client's own [delivery.channels] and [delivery.inboxes].
  DEMO_MODE_CHANNELS=$(mode_list DEMO_MODE_CHANNELS "${DEMO_MODE_CHANNELS:-}" '^(web_widget|messenger|instagram|whatsapp|email|zalo)$' \
    "a kind of channel: web_widget, messenger, instagram, whatsapp, email or zalo")
  DEMO_MODE_INBOXES=$(mode_list DEMO_MODE_INBOXES "${DEMO_MODE_INBOXES:-}" '^[1-9][0-9]{0,17}$' \
    "a Chatwoot inbox id, the number in its settings page's address")
  # When the knowledge last changed, as the deploy agent sets it (a UTC time such as
  # 2026-12-23T23:45:00Z); anything else is left out rather than shown wrong.
  DEMO_KNOWLEDGE_CHANGED=${DEMO_KNOWLEDGE_CHANGED:-}
  if ! [[ "$DEMO_KNOWLEDGE_CHANGED" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then
    DEMO_KNOWLEDGE_CHANGED=
  fi
  DEMO_ALERT_URL=${DEMO_ALERT_URL:-}
  DEMO_SENTRY_DSN=${DEMO_SENTRY_DSN:-}
  if [ -n "$DEMO_SENTRY_DSN" ] && ! [[ "$DEMO_SENTRY_DSN" =~ ^https://[A-Za-z0-9@._:/-]+$ ]]; then
    echo "demo.sh: DEMO_SENTRY_DSN is not a Sentry address, such as https://<key>@<host>/<project>; error tracking is off" >&2
    DEMO_SENTRY_DSN=
  fi
  # One plain URL: it is written into the service's settings file as it is.
  local plain_url='^[a-z][a-z0-9+.-]*://[^[:space:]"'"'"'$]+$'
  if [ -n "$DEMO_ALERT_URL" ] && ! [[ "$DEMO_ALERT_URL" =~ $plain_url ]]; then
    echo "demo.sh: DEMO_ALERT_URL is not one Apprise URL, such as https://discord.com/api/webhooks/<id>/<token>; alerts are off" >&2
    DEMO_ALERT_URL=
  fi
  mail_settings
  model_routes
  # Another client's configuration and knowledge, instead of the bundled shop's.
  # The stand-in's rules stay the shop's.
  CLIENT_TOML="" CLIENT_KNOWLEDGE=""
  if [ -n "${DEMO_CLIENT_DIR:-}" ]; then
    local dir
    dir=$(absolute "${DEMO_CLIENT_DIR%/}")
    CLIENT_TOML="${dir}/client.toml"
    CLIENT_KNOWLEDGE=$(absolute "${DEMO_KNOWLEDGE:-${dir}/knowledge.md}")
  elif [ -n "${DEMO_KNOWLEDGE:-}" ]; then
    die "DEMO_KNOWLEDGE needs DEMO_CLIENT_DIR: the bundled shop uses its own knowledge.md"
  fi
  # The client's logo, instead of the one its page.toml names: the deploy agent
  # names the one it fetched.
  LOGO_SETTING=""
  [ -z "${DEMO_LOGO:-}" ] || LOGO_SETTING=$(absolute "$DEMO_LOGO")
  # The client's test set, which the service imports as the tests kept with each
  # settings version: the file DEMO_GOLDEN names, when it is there. The deploy
  # agent names it for every client and leaves it out when the commit has none.
  GOLDEN_FILE=""
  if [ -n "${DEMO_GOLDEN:-}" ]; then
    [ -n "$CLIENT_TOML" ] || die "DEMO_GOLDEN needs DEMO_CLIENT_DIR: the bundled shop has no test file to replace"
    [ ! -f "$(absolute "$DEMO_GOLDEN")" ] || GOLDEN_FILE=$(absolute "$DEMO_GOLDEN")
  fi
  # The product's name and logo, which the owner's dashboard shows; an empty
  # DEMO_PRODUCT_LOGO shows Chatwoot's own (docs/demo.md, "The dashboard's brand").
  DEMO_PRODUCT_NAME=${DEMO_PRODUCT_NAME:-inbox-core}
  PRODUCT_LOGO_FILE=${DEMO_PRODUCT_LOGO-${PWD}/brand/inbox-core.png}
  [ -z "$PRODUCT_LOGO_FILE" ] || PRODUCT_LOGO_FILE=$(absolute "$PRODUCT_LOGO_FILE")
  case "$DEMO_TLS" in on|off) ;; *) die "DEMO_TLS must be on or off" ;; esac
  case "$DEMO_TUNNEL" in on|off) ;; *) die "DEMO_TUNNEL must be on or off" ;; esac
  # The chat and bot hosts default to subdomains of the page's host. Name them
  # explicitly when the certificate cannot cover a second level (Cloudflare's
  # free certificate covers *.example.com, not *.demo.example.com).
  DEMO_CHAT_HOST=${DEMO_CHAT_HOST:-chat.${DEMO_DOMAIN}}
  DEMO_BOT_HOST=${DEMO_BOT_HOST:-bot.${DEMO_DOMAIN}}
  local scheme=http suffix=""
  if [ "$DEMO_TLS" = on ] || [ "$DEMO_TUNNEL" = on ]; then scheme=https; fi
  # A local run publishes on a high port; the origins browsers use carry it.
  if [ "$scheme" = http ] && [ "${DEMO_HTTP_BIND##*:}" != 80 ]; then suffix=":${DEMO_HTTP_BIND##*:}"; fi
  PAGE_HOST="${DEMO_DOMAIN}${suffix}"
  PAGE_ORIGIN="${scheme}://${PAGE_HOST}"
  CHAT_ORIGIN="${scheme}://${DEMO_CHAT_HOST}${suffix}"
  BOT_ORIGIN="${scheme}://${DEMO_BOT_HOST}${suffix}"
  # Behind the tunnel every request reaches the proxy from cloudflared, so the
  # visitor's address is the header Cloudflare sets, and the forwarded scheme
  # (https) is trusted. Nothing else can reach the proxy: no port is published
  # beyond loopback.
  if [ "$DEMO_TUNNEL" = on ]; then
    DEMO_CLIENT_IP_HEADER=Cf-Connecting-Ip
    DEMO_TRUST_FORWARDED=true
  else
    DEMO_CLIENT_IP_HEADER=""
    DEMO_TRUST_FORWARDED=false
  fi
  DEMO_PUBLIC_HTTPS=off
  [ "$scheme" = https ] && DEMO_PUBLIC_HTTPS=on
  # The gateway's dashboard. on: a route to it through the proxy, for a local
  # run only; anything that serves the demo beyond this machine (TLS, the
  # tunnel the AWS demo runs with, a public address or name) refuses it, so the
  # master key's sign-in page is never published. private: its port on this
  # host's loopback only, for a private tunnel to the host, never the proxy.
  DEMO_LITELLM_UI=${DEMO_LITELLM_UI:-off}
  DEMO_LITELLM_UI_PORT=${DEMO_LITELLM_UI_PORT:-4000}
  DEMO_LITELLM_UI_HOST="" LLM_ORIGIN=""
  case "$DEMO_LITELLM_UI_PORT" in
    *[!0-9]*|''|0*) die "DEMO_LITELLM_UI_PORT must be a port number, 1024 to 65535" ;;
  esac
  { [ "${#DEMO_LITELLM_UI_PORT}" -le 5 ] && [ "$DEMO_LITELLM_UI_PORT" -ge 1024 ] && [ "$DEMO_LITELLM_UI_PORT" -le 65535 ]; } \
    || die "DEMO_LITELLM_UI_PORT must be a port number, 1024 to 65535"
  case "$DEMO_LITELLM_UI" in
    off) ;;
    private) LLM_ORIGIN="http://127.0.0.1:${DEMO_LITELLM_UI_PORT}" ;;
    on)
      local local_only="DEMO_LITELLM_UI=on is for a local run on this machine only, never on a server or the AWS demo"
      [ "$DEMO_TUNNEL" = off ] || die "${local_only}: it cannot be used with DEMO_TUNNEL=on"
      [ "$DEMO_TLS" = off ] || die "${local_only}: it cannot be used with DEMO_TLS=on"
      case "$DEMO_HTTP_BIND" in 127.0.0.1:*) ;; *) die "${local_only}: DEMO_HTTP_BIND must be 127.0.0.1:<port>" ;; esac
      case "$DEMO_HTTPS_BIND" in 127.0.0.1:*) ;; *) die "${local_only}: DEMO_HTTPS_BIND must be 127.0.0.1:<port>" ;; esac
      case "$DEMO_DOMAIN" in localhost|*.localhost) ;; *) die "${local_only}: DEMO_DOMAIN must be under localhost" ;; esac
      DEMO_LITELLM_UI_HOST=llm.${DEMO_DOMAIN}
      LLM_ORIGIN="${scheme}://${DEMO_LITELLM_UI_HOST}${suffix}"
      ;;
    *) die "DEMO_LITELLM_UI must be off, on (a local run) or private (this host's loopback only)" ;;
  esac
  PROJECT=${DEMO_PROJECT:-inboxcore-demo}
  case "$PROJECT" in *[!a-z0-9_-]*|'') die "DEMO_PROJECT must be lowercase letters, digits, - and _" ;; esac
  COMPOSE=(docker compose -p "$PROJECT" -f compose.yaml --env-file .local/bundle.env)
  [ "$DEMO_TUNNEL" = on ] && COMPOSE+=(--profile tunnel)
  case "$DEMO_LITELLM_UI" in
    on) COMPOSE+=(-f compose.litellm-ui.yaml) ;;
    private) COMPOSE+=(-f compose.litellm-ui.yaml -f compose.litellm-private.yaml) ;;
  esac
  return 0
}

write_bundle_env() {
  mkdir -p .local/page
  umask 077
  cat > .local/bundle.env <<ENV
DEMO_DOMAIN=${DEMO_DOMAIN}
DEMO_CHAT_HOST=${DEMO_CHAT_HOST}
DEMO_BOT_HOST=${DEMO_BOT_HOST}
DEMO_TLS=${DEMO_TLS}
DEMO_PUBLIC_HTTPS=${DEMO_PUBLIC_HTTPS}
DEMO_CLIENT_IP_HEADER=${DEMO_CLIENT_IP_HEADER}
DEMO_TRUST_FORWARDED=${DEMO_TRUST_FORWARDED}
DEMO_ACME_EMAIL=${DEMO_ACME_EMAIL}
DEMO_HTTP_BIND=${DEMO_HTTP_BIND}
DEMO_HTTPS_BIND=${DEMO_HTTPS_BIND}
DEMO_RATE_MESSAGES_PER_MINUTE=${DEMO_RATE_MESSAGES_PER_MINUTE}
DEMO_RATE_MESSAGES_BURST=${DEMO_RATE_MESSAGES_BURST}
DEMO_RATE_CONTACTS_PER_HOUR=${DEMO_RATE_CONTACTS_PER_HOUR}
DEMO_RATE_CONTACTS_BURST=${DEMO_RATE_CONTACTS_BURST}
PAGE_ORIGIN=${PAGE_ORIGIN}
CHAT_ORIGIN=${CHAT_ORIGIN}
BOT_ORIGIN=${BOT_ORIGIN}
DEMO_PROJECT=${PROJECT}
DEMO_CLIENT_TOML_PATH=${CLIENT_TOML:+./.local/client/client.toml}
DEMO_KNOWLEDGE_PATH=${CLIENT_TOML:+./.local/client/knowledge.md}
DEMO_GOLDEN_PATH=${GOLDEN_FILE:+./.local/client/golden.toml}
DEMO_LITELLM_UI_HOST=${DEMO_LITELLM_UI_HOST}
DEMO_LITELLM_UI_PORT=${DEMO_LITELLM_UI_PORT}
DEMO_SETTINGS_SOCKET_DIR=${DEMO_SETTINGS_SOCKET_DIR:-./.local/settings}
ENV
  # Written in every mode, empty without the tunnel, so the file compose reads exists.
  printf 'TUNNEL_TOKEN=%s\n' "${DEMO_TUNNEL_TOKEN:-}" > .local/tunnel.env
}

# compose.yaml names env files that up writes only part way through (service.env
# after Chatwoot is seeded). After a partial first up, empty ones are enough for
# the commands that only stop, inspect or delete what was started.
complete_local() {
  [ -f .local/bundle.env ] || write_bundle_env
  local name
  for name in chatwoot litellm spend service reset tunnel; do
    [ -f ".local/${name}.env" ] || (umask 077 && : > ".local/${name}.env")
  done
}

# Before anything is written or started: the other client's files are there,
# and its configuration has what the seed and the page show.
check_client() {
  [ -n "$CLIENT_TOML" ] || return 0
  [ -d "$(dirname "$CLIENT_TOML")" ] || die "DEMO_CLIENT_DIR: no directory at $(dirname "$CLIENT_TOML")"
  [ -f "$CLIENT_TOML" ] || die "DEMO_CLIENT_DIR: no client.toml in $(dirname "$CLIENT_TOML")"
  local out
  out=$(python3 client_info.py check "$CLIENT_TOML" "$CLIENT_KNOWLEDGE" 2>&1) || die "DEMO_CLIENT_DIR: ${out}"
}

# The service reads copies taken now, so a knowledge file rebuilt later takes
# effect at the next up. Its user (uid 10001) is not the files' owner, and the
# knowledge sync writes its file readable by the owner alone: the copies are
# readable by all, in a directory only this user can open. Each is mounted on
# its own, read-only, so nothing else in the client's directory reaches it.
copy_client() {
  rm -rf .local/client
  [ -n "$CLIENT_TOML" ] || return 0
  (umask 077 && mkdir -p .local/client)
  install -m 644 "$CLIENT_TOML" .local/client/client.toml
  install -m 644 "$CLIENT_KNOWLEDGE" .local/client/knowledge.md
  [ -z "$GOLDEN_FILE" ] || install -m 644 "$GOLDEN_FILE" .local/client/golden.toml
}

write_secrets() {
  umask 077
  if [ ! -f .local/secrets.env ]; then
    cat > .local/secrets.env <<ENV
POSTGRES_PASSWORD=$(hex 16)
REDIS_PASSWORD=$(hex 16)
SECRET_KEY_BASE=$(hex 64)
LITELLM_MASTER_KEY=sk-$(rand 32)
INBOX_CORE_WEBHOOK_PATH_TOKEN=$(rand 32)
INBOX_CORE_TAB_SECRET=$(rand 48)
INBOX_CORE_ENCRYPTION_KEYS=k1:$(python3 -c "import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())")
ENV
  fi
  # Chatwoot's Active Record encryption keys (config/application.rb), which
  # Instagram's Unified Login (docs/instagram.md) and email_tokens.rb need, and
  # without which the seed stops. Each is added once, also to a secrets file
  # made before they existed, and never replaced: once Chatwoot has encrypted a
  # token with them, other keys cannot read it.
  local name
  for name in ACTIVE_RECORD_ENCRYPTION_PRIMARY_KEY ACTIVE_RECORD_ENCRYPTION_DETERMINISTIC_KEY \
    ACTIVE_RECORD_ENCRYPTION_KEY_DERIVATION_SALT; do
    grep -q "^${name}=" .local/secrets.env || printf '%s=%s\n' "$name" "$(hex 32)" >> .local/secrets.env
  done
  # The key the nightly knowledge sync reads the console's sources with
  # (docs/knowledge-sync.md#how-the-sync-gets-the-list). Added once, also to a
  # secrets file made before it existed, and never replaced: the client's
  # repository keeps a copy as its secret KNOWLEDGE_SYNC_READ_KEY, which a new
  # key would lock out.
  grep -q '^INBOX_CORE_SYNC_READ_KEY=' .local/secrets.env \
    || printf 'INBOX_CORE_SYNC_READ_KEY=%s\n' "$(rand 48)" >> .local/secrets.env
  if [ ! -f .local/people.env ]; then
    cat > .local/people.env <<ENV
CHATWOOT_ADMIN_EMAIL=${DEMO_ADMIN_EMAIL}
CHATWOOT_ADMIN_PASSWORD=Demo-$(hex 8)-Aa1!
ENV
  fi
  set -a; . .local/secrets.env; set +a
  cat > .local/chatwoot.env <<ENV
SECRET_KEY_BASE=${SECRET_KEY_BASE}
ACTIVE_RECORD_ENCRYPTION_PRIMARY_KEY=${ACTIVE_RECORD_ENCRYPTION_PRIMARY_KEY}
ACTIVE_RECORD_ENCRYPTION_DETERMINISTIC_KEY=${ACTIVE_RECORD_ENCRYPTION_DETERMINISTIC_KEY}
ACTIVE_RECORD_ENCRYPTION_KEY_DERIVATION_SALT=${ACTIVE_RECORD_ENCRYPTION_KEY_DERIVATION_SALT}
FRONTEND_URL=${CHAT_ORIGIN}
# TLS ends at the proxy; inbox-core calls rails over plain HTTP inside the network.
FORCE_SSL=false
ENABLE_ACCOUNT_SIGNUP=false
POSTGRES_HOST=postgres
POSTGRES_USERNAME=postgres
POSTGRES_PASSWORD=${POSTGRES_PASSWORD}
REDIS_PASSWORD=${REDIS_PASSWORD}
REDIS_URL=redis://:${REDIS_PASSWORD}@redis:6379
RAILS_LOG_TO_STDOUT=true
# The quietest level that still reports failures; at info Chatwoot logs visitor text.
LOG_LEVEL=warn
ACTIVE_STORAGE_SERVICE=local
SAFE_FETCH_ALLOW_PRIVATE_NETWORK=true
DISABLE_TELEMETRY=true
# Sized for a small server: one puma process and a smaller sidekiq pool.
WEB_CONCURRENCY=0
RAILS_MAX_THREADS=5
SIDEKIQ_CONCURRENCY=5
ENV
  write_mail
  write_gateway
}

# Chatwoot's email (its password resets, invitations and notifications), from
# DEMO_SMTP_PASSWORD, a Resend API key: Resend's SMTP server on port 587 with
# STARTTLS, from DEMO_MAIL_SENDER. Without the password, or with a value that
# cannot be written as it is, Chatwoot gets no SMTP settings and sends no
# email; MAIL_OFF says why.
mail_settings() {
  DEMO_SMTP_PASSWORD=${DEMO_SMTP_PASSWORD:-}
  DEMO_MAIL_SENDER=${DEMO_MAIL_SENDER:-inbox-core <no-reply@vnlabs.dev>}
  MAIL_OFF=""
  local name value
  if [ -z "$DEMO_SMTP_PASSWORD" ]; then
    MAIL_OFF="no DEMO_SMTP_PASSWORD"
    return
  fi
  # Each value goes into Chatwoot's env file in single quotes, which compose
  # takes literally: no quote and no line break can be in one.
  for name in DEMO_SMTP_PASSWORD DEMO_MAIL_SENDER; do
    value=${!name}
    case "$value" in
      *"'"*|*$'\n'*|*$'\r'*) MAIL_OFF="${name} holds a quote or a line break"; return ;;
    esac
  done
}

# Chatwoot's SMTP settings, in a file only rails and sidekiq read (not postgres
# or redis, which read chatwoot.env); empty when email is off, so taking the
# password away turns email off at the next up. Never printed.
write_mail() {
  umask 077
  if [ -n "$MAIL_OFF" ]; then
    : > .local/mail.env
    echo "demo.sh: email from Chatwoot is off (${MAIL_OFF}): no password resets, invitations or notification emails" >&2
    return
  fi
  cat > .local/mail.env <<ENV
SMTP_ADDRESS='smtp.resend.com'
SMTP_PORT='587'
SMTP_USERNAME='resend'
SMTP_PASSWORD='${DEMO_SMTP_PASSWORD}'
MAILER_SENDER_EMAIL='${DEMO_MAIL_SENDER}'
ENV
  echo "demo.sh: email from Chatwoot through smtp.resend.com:587 as ${DEMO_MAIL_SENDER}"
}

# The gateway's settings and its "assistant" routes, and the spend watch's
# settings, from the settings now and .local/secrets.env (already read). What
# up and reload-models write.
write_gateway() {
  umask 077
  # The gateway's database password, added to a secrets file made before the
  # gateway kept records (or before its dashboard existed); kept from then on.
  if ! grep -q '^LITELLM_DB_PASSWORD=' .local/secrets.env; then
    printf 'LITELLM_DB_PASSWORD=%s\n' "$(hex 16)" >> .local/secrets.env
    set -a; . .local/secrets.env; set +a
  fi
  local database_url="postgresql://litellm:${LITELLM_DB_PASSWORD}@postgres:5432/litellm"
  cat > .local/litellm.env <<ENV
LITELLM_MASTER_KEY=${LITELLM_MASTER_KEY}
REDIS_PASSWORD=${REDIS_PASSWORD}
DATABASE_URL=${database_url}
DEMO_DAILY_BUDGET_USD=${DEMO_DAILY_BUDGET_USD}
DEMO_GEMINI_MODEL=${DEMO_GEMINI_MODEL}
DEMO_OPENROUTER_MODEL=${DEMO_OPENROUTER_MODEL}
DEMO_GEMINI_EMBEDDING_MODEL=${DEMO_GEMINI_EMBEDDING_MODEL}
ENV
  # The spend watch (litellm/spend_report.py): the records, the cap's count,
  # the budget and where to alert; never the master key.
  cat > .local/spend.env <<ENV
DATABASE_URL=${database_url}
REDIS_PASSWORD=${REDIS_PASSWORD}
DEMO_DAILY_BUDGET_USD=${DEMO_DAILY_BUDGET_USD}
DEMO_ALERT_URL=${DEMO_ALERT_URL}
SPEND_ORGANISATION=${ORG_NAME:-}
ENV
  # A directory the gateway mounts whole, so it sees a new file when it alone
  # restarts. The file names each key, never its value.
  mkdir -p .local/litellm
  python3 -I litellm/routes.py "${MODEL_ROUTES[@]}" > .local/litellm/assistant.yaml.new
  mv .local/litellm/assistant.yaml.new .local/litellm/assistant.yaml
  python3 -I litellm/routes.py embedding "${MODEL_ROUTES[@]}" > .local/litellm/embedding.yaml.new
  mv .local/litellm/embedding.yaml.new .local/litellm/embedding.yaml
  # The model keys are never written here: compose hands them from this
  # command's environment (the settings file, or the caller's) to the gateway.
  export GEMINI_API_KEY=${GEMINI_API_KEY:-}
  export OPENROUTER_API_KEY=${OPENROUTER_API_KEY:-}
}

# What the gateway serves now for "assistant", first route first: from its own
# model list, read inside its container with the master key it already has.
gateway_routes() {
  # shellcheck disable=SC2016 # expanded by the container's shell
  "${COMPOSE[@]}" exec -T litellm sh -c 'exec python -c "$0"' '
import json, os, urllib.request
request = urllib.request.Request("http://127.0.0.1:4000/v1/model/info",
    headers={"Authorization": "Bearer " + os.environ["LITELLM_MASTER_KEY"]})
models = json.load(urllib.request.urlopen(request, timeout=10))["data"]
rows = sorted((m["litellm_params"].get("order") or 0, (m.get("model_info") or {}).get("id") or "", m["litellm_params"].get("model") or "")
    for m in models if m.get("model_name") == "assistant")
for order, ident, model in rows:
    route = ident[len("assistant-"):] if ident.startswith("assistant-") else "added in the dashboard (" + ident + ")"
    print(f"  order {order:<4} {route:<12} {model}")
if not rows:
    print("  none: the gateway serves no assistant route")
'
}

write_service_env() {
  set -a; . .local/secrets.env; . .local/tokens.env; set +a
  # From the file, never the environment: with history off the seed prints no
  # token, and a CHATWOOT_HISTORY_TOKEN the caller set must not reach the service.
  local history_token
  history_token=$(sed -n 's/^CHATWOOT_HISTORY_TOKEN=//p' .local/tokens.env)
  umask 077
  cat > .local/service.env <<ENV
CHATWOOT_URL=http://rails:3000
CHATWOOT_ORIGIN=${CHAT_ORIGIN}
INBOX_CORE_PUBLIC_ORIGIN=${BOT_ORIGIN}
CHATWOOT_ACCOUNT_ID=${CHATWOOT_ACCOUNT_ID}
CHATWOOT_BOT_TOKEN=${CHATWOOT_BOT_TOKEN}
CHATWOOT_BOT_SECRET=${CHATWOOT_BOT_SECRET}
INBOX_CORE_WEBHOOK_PATH_TOKEN=${INBOX_CORE_WEBHOOK_PATH_TOKEN}
INBOX_CORE_TAB_SECRET=${INBOX_CORE_TAB_SECRET}
INBOX_CORE_SYNC_READ_KEY=${INBOX_CORE_SYNC_READ_KEY}
INBOX_CORE_ENCRYPTION_KEYS=${INBOX_CORE_ENCRYPTION_KEYS}
INBOX_CORE_DATABASE_URL=sqlite:////data/inbox-core.db
INBOX_CORE_CLASSIFIER=litellm
# Always the one name; the gateway maps it to the routes (litellm/config.yaml).
INBOX_CORE_MODEL=litellm_proxy/assistant
INBOX_CORE_MODEL_API_BASE=http://litellm:4000
INBOX_CORE_MODEL_API_KEY=${LITELLM_MASTER_KEY}
# Room for the gateway to try both provider routes (10 s each, routes.py).
INBOX_CORE_MODEL_TIMEOUT=25
INBOX_CORE_CONFIG=/config/client.toml
INBOX_CORE_KNOWLEDGE=/config/knowledge.md
INBOX_CORE_MODE=${DEMO_MODE}
INBOX_CORE_MODE_CHANNELS=${DEMO_MODE_CHANNELS}
INBOX_CORE_MODE_INBOXES=${DEMO_MODE_INBOXES}
INBOX_CORE_ALERT_URL=${DEMO_ALERT_URL}
INBOX_CORE_SENTRY_DSN=${DEMO_SENTRY_DSN}
INBOX_CORE_KNOWLEDGE_CHANGED=${DEMO_KNOWLEDGE_CHANGED}
INBOX_CORE_AUDIT_PATH=${AUDIT_PATH}
INBOX_CORE_SPEND_SNAPSHOT=/spend/spend.json
LITELLM_LOCAL_MODEL_COST_MAP=True
ENV
  # The console changes the model only where a host settings broker listens
  # (deploy/aws/files/ssm-settings.py): the agent names its directory. Without
  # one the Models page reads and changes nothing.
  if [ -n "${DEMO_SETTINGS_SOCKET_DIR:-}" ]; then
    echo "INBOX_CORE_MODEL_STORE_SOCKET=/settings/settings.sock" >> .local/service.env
  fi
  # The client's test set, imported at start; none without a file, as before.
  # Hybrid search embeds through the gateway's billed Gemini route; without that route a
  # retrieval answer is keyword search alone.
  case " ${MODEL_ROUTES[*]} " in
    *" gemini "*) echo "INBOX_CORE_EMBEDDING_MODEL=litellm_proxy/embedding" >> .local/service.env ;;
  esac
  [ -z "$GOLDEN_FILE" ] || echo "INBOX_CORE_GOLDEN=/config/golden.toml" >> .local/service.env
  [ -z "$history_token" ] || echo "CHATWOOT_HISTORY_TOKEN=${history_token}" >> .local/service.env
  cat > .local/reset.env <<ENV
CHATWOOT_ADMIN_TOKEN=${CHATWOOT_ADMIN_TOKEN}
DEMO_RESET_DAYS=${DEMO_RESET_DAYS}
DEMO_RESET_EVERY_SECONDS=${DEMO_RESET_EVERY_SECONDS}
DEMO_AUDIT_DAYS=${DEMO_AUDIT_DAYS}
ENV
}

wait_for() {
  local what=$1 tries=$2; shift 2
  printf 'waiting for %s' "$what"
  for _ in $(seq "$tries"); do
    if "$@" >/dev/null 2>&1; then echo " - up"; return 0; fi
    printf '.'; sleep 3
  done
  echo; die "$what did not come up"
}

inside() { "${COMPOSE[@]}" exec -T "$1" sh -c "$2"; }
db_ready() { inside postgres 'pg_isready -q -h postgres -U postgres'; }

# The database keeps the password it was created with, in the project's volume,
# while .local/secrets.env belongs to this copy of the repository. A volume left
# by an earlier bring-up (from another copy, or before .local/ was deleted) does
# not take the password just generated, and Chatwoot would fail to connect.
check_database() {
  wait_for "the database" 60 db_ready
  local out
  # Over the network, not the local socket, which needs no password.
  # shellcheck disable=SC2016 # expanded by the container's shell
  if out=$(inside postgres 'PGPASSWORD="$POSTGRES_PASSWORD" psql -h postgres -U postgres -d postgres -tAc "select 1"' 2>&1); then
    return 0
  fi
  case "$out" in
    *"password authentication failed"*)
      die "the ${PROJECT} project's database volume (${PROJECT}_postgres_data) was made with another password than deploy/demo/.local/secrets.env:
it is left from an earlier bring-up, by another copy of the repository or before .local/ was deleted.
To delete that data and start afresh, run: ./deploy/demo/demo.sh destroy
To keep it and run a separate copy, set DEMO_PROJECT to another name for every demo.sh command." ;;
    *) die "could not sign in to the database: ${out}" ;;
  esac
}
# The gateway's database, for its records and its dashboard: a litellm role and
# database in the demo's Postgres, apart from Chatwoot's. Safe to run on every
# up: each is created only when missing, and the role takes the password in
# .local/secrets.env.
litellm_database() {
  # shellcheck disable=SC2016 # expanded by the container's shell
  "${COMPOSE[@]}" exec -T -e LITELLM_DB_PASSWORD postgres \
    sh -c 'psql -q -v ON_ERROR_STOP=1 -U postgres -d postgres' <<'SQL' >/dev/null
\getenv litellm_password LITELLM_DB_PASSWORD
SELECT 'CREATE ROLE litellm LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'litellm')\gexec
ALTER ROLE litellm WITH LOGIN PASSWORD :'litellm_password';
SELECT 'CREATE DATABASE litellm OWNER litellm' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'litellm')\gexec
SQL
}
rails_up() { inside rails 'wget -q -O /dev/null http://127.0.0.1:3000/api'; }
service_up() {
  inside inbox-core "/app/.venv/bin/python -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)\""
}
gateway_up() {
  inside inbox-core "/app/.venv/bin/python -c \"import urllib.request; urllib.request.urlopen('http://litellm:4000/health/liveliness', timeout=3)\""
}
# From inside the gateway's own container, before inbox-core runs: up, with its
# database connected (so its tables are made).
gateway_ready() {
  inside litellm "python -c \"import json, urllib.request; assert json.load(urllib.request.urlopen('http://127.0.0.1:4000/health/readiness', timeout=3))['db'] == 'connected'\""
}
# The trigger that keeps the gateway's records metadata only, before any model
# call can be recorded, and the rows from before it scrubbed (spend_report.py).
records_metadata_only() {
  "${COMPOSE[@]}" exec -T litellm python /etc/litellm/spend_report.py ensure \
    || die "could not make sure the gateway's records keep no text"
}

SHOP_NAME="Quillmoor Cycle Works"
# On the service's data volume (service_data), so the records outlive every
# up, redeploy and restart. The reset job deletes conversations, never this.
AUDIT_PATH=/data/audit/audit.jsonl

# The names Chatwoot shows for the client: the other client's, from its
# configuration, or the bundled shop's. LOGO_FILE is the client's logo, which
# the widget's header shows (DEMO_LOGO, else the one page.toml names), BRAND_URL
# where Chatwoot's emails lead (the client's website); either may be empty.
# HISTORY_READER is true when the client's [history] reads the conversation so
# far or its [suggestions] writes suggested answers: the seed then makes the dedicated agent whose token the service reads it
# with (docs/chatwoot.md, "Reading the conversation so far"), and removes it
# when the client stops reading it.
client_values() {
  BUSINESS_HOURS="" OUT_OF_OFFICE_TEXT="" LOGO_FILE="" BRAND_URL="" BOT_ICON=""
  HISTORY_READER=$(python3 client_info.py history "${CLIENT_TOML:-client/client.toml}") \
    || die "could not read ${CLIENT_TOML:-client/client.toml}"
  if [ -n "$CLIENT_TOML" ]; then
    # The other client's names, categories, holding message and timezone.
    local values
    values=$(python3 client_info.py seed-env "$CLIENT_TOML" "$RETENTION_NOTICE") || die "DEMO_CLIENT_DIR: could not read ${CLIENT_TOML}"
    eval "$values"
    # Open every day all day: outside an inbox's hours, with nobody signed in,
    # Chatwoot's widget says "We will be back as soon as possible", which is
    # not true of an assistant that answers at any hour.
    BUSINESS_HOURS="sun-sat all-day"
  else
    ORG_NAME=$SHOP_NAME
    # The bot's name and icon come from the bundled client's [agent].
    eval "$(python3 client_info.py seed-env client/client.toml "$RETENTION_NOTICE" | grep '^BOT_')" \
      || die "could not read the bundled client's [agent]"
    WIDGET_TAGLINE="A demo of a made-up bike shop. ${RETENTION_NOTICE}."
    WIDGET_COLOR="#1f93ff"
    CATEGORY_LABELS="faq repair_advice booking repair_status refund complaint safety press other"
    FALLBACK_TEXT="Thanks for writing to Quillmoor Cycle Works. Our assistant is unavailable right now; a person from the shop will read your message. (This is a demo of a made-up shop.)"
    BUSINESS_HOURS="tue-fri 08:00-18:00, sat 09:00-16:00"
    BUSINESS_TIMEZONE="Europe/London"
    # Out of hours, Chatwoot itself tells the visitor when a person will be back.
    OUT_OF_OFFICE_TEXT="The Quillmoor Cycle Works team is away right now: we are open Tuesday to Friday from 8am to 6pm and on Saturdays from 9am to 4pm (UK time). The assistant can still answer questions about the shop, and a person will pick up anything else when we open. (This is a demo of a made-up shop.)"
  fi
  [ -z "$LOGO_SETTING" ] || LOGO_FILE=$LOGO_SETTING
}

# The seed makes one Chatwoot account per organisation name, and each account
# numbers its conversations from 1, while the service keeps what it knows about
# a conversation by that number: a second client in the same project would
# inherit the first one's conversations. Takes the project's account names.
same_client() {
  local name
  while IFS= read -r name; do
    [ -z "$name" ] || [ "$name" = "$ORG_NAME" ] || die "the ${PROJECT} project was brought up for ${name}, not ${ORG_NAME}.
Set DEMO_PROJECT to another name for every demo.sh command, or delete this project's data with: ./deploy/demo/demo.sh destroy"
  done <<< "$1"
}
ACCOUNT_NAMES='psql -U postgres -d chatwoot_production -tAc "select name from accounts"'

# Before up rewrites .local/ or starts anything: the client the last up of
# this project recorded in .local/bundle.env (and its copied client.toml), so
# a stopped project is refused as early as a running one.
recorded_same_client() {
  [ -f .local/bundle.env ] || return 0
  [ "$(sed -n 's/^DEMO_PROJECT=//p' .local/bundle.env)" = "$PROJECT" ] || return 0
  local name=$SHOP_NAME
  if grep -qE '^DEMO_CLIENT_TOML_PATH=.' .local/bundle.env; then
    # No readable copy: seed still checks the accounts once the database is up.
    name=$(eval "$(python3 client_info.py seed-env .local/client/client.toml "$RETENTION_NOTICE" 2>/dev/null)" \
      && printf '%s' "$ORG_NAME") || return 0
  fi
  same_client "$name"
}

# Before up rewrites .local/ and recreates the containers: a project still
# running for another client keeps running as it was. A stopped one is
# checked by seed, once its database is up.
running_same_client() {
  local id names
  id=$(docker ps -q --filter "label=com.docker.compose.project=${PROJECT}" \
    --filter "label=com.docker.compose.service=postgres") \
    || die "could not list the running containers: is Docker running?"
  [ -n "$id" ] || return 0
  # No Chatwoot database yet: no account to keep.
  names=$(docker exec "$id" sh -c "$ACCOUNT_NAMES" 2>/dev/null) || return 0
  same_client "$names"
}

# The other demo stacks running on this machine's Docker, one project name a
# line. Compose labels every container with the compose file it was started
# from, so a demo project is one started from a deploy/demo/compose.yaml, in any
# copy of the repository; every other container is left out, and so is this
# project, which up may be restarting.
other_demo_projects() {
  local out project files file
  out=$(docker ps --filter label=com.docker.compose.project \
    --format '{{.Label "com.docker.compose.project"}}'$'\t''{{.Label "com.docker.compose.project.config_files"}}') \
    || die "could not list the running containers: is Docker running?"
  while IFS=$'\t' read -r project files; do
    [ -n "$project" ] && [ "$project" != "$PROJECT" ] || continue
    IFS=, read -ra files <<<"$files"
    for file in "${files[@]}"; do
      case "$file" in */deploy/demo/compose.yaml) echo "$project"; break ;; esac
    done
  done <<<"$out" | sort -u
}

# Each stack takes about 2.5 to 3 GB, so more than a few at once can fill the
# machine's memory and stop Docker. Before up writes or starts anything: while
# DEMO_MAX_STACKS (default 2; 0 turns the limit off) other demo stacks are
# running, wait up to DEMO_STACK_WAIT seconds (default 1800) for one to stop,
# then give up.
STACK_POLL_SECONDS=30
wait_for_stack_room() {
  local max=${DEMO_MAX_STACKS:-2} wait=${DEMO_STACK_WAIT:-1800} waited=0 running count
  case "$max" in *[!0-9]*|'') die "DEMO_MAX_STACKS must be a whole number (0 turns the limit off)" ;; esac
  case "$wait" in *[!0-9]*|'') die "DEMO_STACK_WAIT must be a whole number of seconds" ;; esac
  max=$((10#$max)) wait=$((10#$wait))
  [ "$max" -gt 0 ] || return 0
  while :; do
    running=$(other_demo_projects)
    count=$(grep -c . <<<"$running" || true)
    [ "$count" -ge "$max" ] || return 0
    running=$(paste -sd ' ' <<<"$running")
    if [ "$waited" -ge "$wait" ]; then
      die "other demo stacks running: ${count} (${running}), and DEMO_MAX_STACKS is ${max}; gave up after ${wait}s.
Stop one with: docker compose -p <project> stop   (or ./deploy/demo/demo.sh down, with DEMO_PROJECT=<project>, in the copy that started it)
Or raise the limit, or set DEMO_MAX_STACKS=0 to turn it off, if this machine has the memory."
    fi
    echo "demo.sh: other demo stacks running: ${count} (${running}), and DEMO_MAX_STACKS is ${max}; waiting for one to stop ($((wait - waited))s left)" >&2
    sleep "$STACK_POLL_SECONDS"
    waited=$((waited + STACK_POLL_SECONDS))
  done
}

seed() {
  set -a; . .local/people.env; . .local/secrets.env; set +a
  local names out client product icon
  names=$(inside postgres "$ACCOUNT_NAMES") || die "could not read the ${PROJECT} project's Chatwoot accounts"
  same_client "$names"
  # The client's logo and the product's, served beside the visitor's page; one
  # that is missing or cannot be used is left out, with the reason. Without the
  # product's, the dashboard shows Chatwoot's own. The seed reads the client's
  # from a file in its container, which need not resolve the page's host name.
  client=$(python3 client_info.py logo .local/page "$LOGO_FILE") || die "could not serve the logo ${LOGO_FILE}"
  [ -z "$client" ] || "${COMPOSE[@]}" cp ".local/page/${client}" "rails:/tmp/${client}" >/dev/null \
    || die "could not copy the logo ${LOGO_FILE} to Chatwoot"
  # The assistant's icon, when the client's [agent] names one: the bot's avatar,
  # read from a file in the container for the same reason as the logo. Without
  # one the seed removes any avatar an earlier run attached.
  icon=""
  if [ -n "${BOT_ICON:-}" ]; then
    icon=/tmp/bot-avatar.png
    "${COMPOSE[@]}" cp "../chatwoot/agent_icons/${BOT_ICON}.png" "rails:${icon}" >/dev/null \
      || die "could not copy the icon ${BOT_ICON} to Chatwoot"
  fi
  product=$(python3 client_info.py product-logo .local/page "$PRODUCT_LOGO_FILE") \
    || die "could not serve the product's logo ${PRODUCT_LOGO_FILE}"
  # Messenger's, Instagram's and Gmail's settings (docs/messenger.md,
  # docs/instagram.md, docs/chatwoot.md), when the settings file or the caller's
  # environment has them, go to the seed by name only: compose reads the values
  # from this environment, so they never appear on a command line.
  export FB_APP_ID=${FB_APP_ID:-} FB_APP_SECRET=${FB_APP_SECRET:-}
  export FB_VERIFY_TOKEN=${FB_VERIFY_TOKEN:-} FACEBOOK_API_VERSION=${FACEBOOK_API_VERSION:-}
  export INSTAGRAM_APP_ID=${INSTAGRAM_APP_ID:-} INSTAGRAM_APP_SECRET=${INSTAGRAM_APP_SECRET:-}
  export INSTAGRAM_VERIFY_TOKEN=${INSTAGRAM_VERIFY_TOKEN:-} INSTAGRAM_API_VERSION=${INSTAGRAM_API_VERSION:-}
  export INSTAGRAM_CONFIGURATION_ID=${INSTAGRAM_CONFIGURATION_ID:-}
  export INSTAGRAM_UNIFIED_APP_ID=${INSTAGRAM_UNIFIED_APP_ID:-} INSTAGRAM_UNIFIED_APP_SECRET=${INSTAGRAM_UNIFIED_APP_SECRET:-}
  export GOOGLE_OAUTH_CLIENT_ID=${GOOGLE_OAUTH_CLIENT_ID:-} GOOGLE_OAUTH_CLIENT_SECRET=${GOOGLE_OAUTH_CLIENT_SECRET:-}
  out=$("${COMPOSE[@]}" exec -T \
    -e CHATWOOT_ADMIN_EMAIL -e CHATWOOT_ADMIN_PASSWORD -e TEST_FIXTURES=false \
    -e ORG_NAME="${ORG_NAME}" -e BOT_NAME="${BOT_NAME}" -e BOT_AVATAR_PATH="${icon}" \
    -e WIDGET_TAGLINE="${WIDGET_TAGLINE}" -e WIDGET_COLOR="${WIDGET_COLOR}" \
    -e CATEGORY_LABELS="${CATEGORY_LABELS}" \
    -e WIDGET_ATTACHMENTS=false -e WIDGET_ALLOWED_DOMAINS="${PAGE_HOST}" \
    -e BOT_OUTGOING_URL="http://inbox-core:8000/chatwoot/webhook/${INBOX_CORE_WEBHOOK_PATH_TOKEN}" \
    -e DASHBOARD_APP_URL="${BOT_ORIGIN}/tab" \
    -e WIDGET_ORIGIN="${PAGE_ORIGIN}" -e FALLBACK_TEXT="${FALLBACK_TEXT}" \
    -e HANDOFF_ASSIGNEE_EMAIL="${CHATWOOT_ADMIN_EMAIL}" -e HISTORY_READER="${HISTORY_READER}" \
    -e BUSINESS_HOURS="${BUSINESS_HOURS}" -e BUSINESS_TIMEZONE="${BUSINESS_TIMEZONE}" \
    -e OUT_OF_OFFICE_TEXT="${OUT_OF_OFFICE_TEXT}" \
    -e PRODUCT_NAME="${DEMO_PRODUCT_NAME}" -e PRODUCT_LOGO_URL="${product:+${PAGE_ORIGIN}/${product}}" \
    -e BRAND_URL="${BRAND_URL:-${PAGE_ORIGIN}}" -e CLIENT_LOGO_PATH="${client:+/tmp/${client}}" \
    -e FB_APP_ID -e FB_APP_SECRET -e FB_VERIFY_TOKEN -e FACEBOOK_API_VERSION \
    -e INSTAGRAM_APP_ID -e INSTAGRAM_APP_SECRET -e INSTAGRAM_VERIFY_TOKEN -e INSTAGRAM_API_VERSION \
    -e INSTAGRAM_CONFIGURATION_ID -e INSTAGRAM_UNIFIED_APP_ID -e INSTAGRAM_UNIFIED_APP_SECRET \
    -e GOOGLE_OAUTH_CLIENT_ID -e GOOGLE_OAUTH_CLIENT_SECRET \
    rails bundle exec rails runner - < <(cd ../chatwoot && cat seed_common.rb seed_installation.rb seed_account.rb))
  (umask 077 && grep -E '^CHATWOOT_[A-Z_]+=' <<<"$out" > .local/tokens.env.new)
  mv .local/tokens.env.new .local/tokens.env
  chmod 600 .local/tokens.env
  # The seed makes the administrator once and never changes its password.
  if grep -qx 'SEED_ADMIN_PASSWORD=kept' <<<"$out"; then admin_password_differs; fi
  set -a; . .local/tokens.env; set +a
  # Not a secret, and the page server runs as another user: readable by all.
  if [ -n "$CLIENT_TOML" ]; then
    python3 client_info.py page "$CLIENT_TOML" page/client.html.tmpl "$CHAT_ORIGIN" "$CHATWOOT_WEBSITE_TOKEN" \
      "$RETENTION_NOTICE" > .local/page/index.html
  else
    python3 client_info.py page client/client.toml page/index.html.tmpl "$CHAT_ORIGIN" "$CHATWOOT_WEBSITE_TOKEN" \
      "$RETENTION_NOTICE" > .local/page/index.html
  fi
  chmod 755 .local/page
  chmod 644 .local/page/index.html
  echo "seeded account ${CHATWOOT_ACCOUNT_ID}, inbox ${CHATWOOT_INBOX_ID}"
}

# What runs a demo.sh command again, from the repository's root, for this same
# stack: the settings the caller named, then the script.
rerun() {
  local setting run=""
  for setting in "${CALLER_SETTINGS[@]}"; do run+="${setting} "; done
  printf '%s./deploy/demo/demo.sh' "$run"
}

admin_password_differs() {
  echo "demo.sh: the ${PROJECT} project's dashboard administrator (${CHATWOOT_ADMIN_EMAIL}) has another password than deploy/demo/.local/people.env:
it was changed in Profile settings, or people.env was made after the database. Sign in with the password it was given,
or set it to the file's, keeping every conversation and setting: $(rerun) signin sync" >&2
}

# The dashboard's sign-in (signin.rb): whether people.env's administrator and
# password are the database's, and whether Chatwoot's throttle refuses
# sign-ins, which it lifts. With sync, the password becomes the file's, and so
# does the email of the administrator the seed made (tokens.env names it) when
# no user has the file's email.
signin() {
  local sync=false out state
  case "${1:-}" in
    '') ;;
    sync) sync=true ;;
    *) die "signin takes no argument, or sync" ;;
  esac
  set -a; . .local/people.env; set +a
  CHATWOOT_ADMIN_USER_ID=
  [ ! -f .local/tokens.env ] || CHATWOOT_ADMIN_USER_ID=$(sed -n 's/^CHATWOOT_ADMIN_USER_ID=//p' .local/tokens.env)
  export CHATWOOT_ADMIN_USER_ID
  out=$("${COMPOSE[@]}" exec -T -e CHATWOOT_ADMIN_EMAIL -e CHATWOOT_ADMIN_PASSWORD -e CHATWOOT_ADMIN_USER_ID \
    -e SYNC="$sync" rails bundle exec rails runner - < signin.rb) || die "could not reach the ${PROJECT} project's Chatwoot: is it up?"
  state=$(sed -n 's/^ADMIN=//p' <<<"$out")
  echo "Dashboard sign-in  ${CHAT_ORIGIN}, with ${PWD}/.local/people.env"
  case "$state" in
    matches) echo "  Password         the file's password is the administrator's" ;;
    synced) echo "  Password         set to the file's (open dashboard sessions are signed out)" ;;
    moved)
      echo "  Email            set to the file's, ${CHATWOOT_ADMIN_EMAIL}"
      echo "  Password         set to the file's (open dashboard sessions are signed out)" ;;
    differs) admin_password_differs ;;
    renamed)
      echo "  Email            no user has the email ${CHATWOOT_ADMIN_EMAIL}" >&2
      echo "demo.sh: the ${PROJECT} project's dashboard administrator signs in as $(sed -n 's/^SEEDED_EMAIL=//p' <<<"$out"), not with deploy/demo/.local/people.env's email.
Sign in with that one, or give it the file's email and password, keeping every conversation and setting: $(rerun) signin sync" >&2 ;;
    missing)
      echo "  Password         no user has the email ${CHATWOOT_ADMIN_EMAIL}" >&2
      die "the email in people.env is not the one the database was seeded with; sign in with that one, or make its administrator from people.env, keeping every conversation and setting: $(rerun) seed" ;;
    *) die "unexpected answer from Chatwoot: ${out}" ;;
  esac
  if grep -qx 'LOCKED=true' <<<"$out"; then
    echo "  Lock             lifted: Chatwoot was refusing every sign-in after $(sed -n 's/^ATTEMPTS=//p' <<<"$out") tries"
  else
    echo "  Lock             none: Chatwoot is not refusing sign-ins"
  fi
  case "$state" in differs|renamed) exit 1 ;; esac
  echo "Type or paste the password from the file: a browser may fill in one it saved from an earlier bring-up."
}

# Everything the person running the demo can open, from this configuration:
# printed at the end of up, and by urls. Never a secret itself: where the
# dashboard's sign-in is kept, not the password.
print_urls() {
  local here run account="" knowledge
  here=$PWD
  # The commands below run from the repository's root, for this same stack.
  run=$(rerun)
  # The account the seed made, recorded by the last up of this project.
  if [ -f .local/tokens.env ] && [ -f .local/bundle.env ] \
    && [ "$(sed -n 's/^DEMO_PROJECT=//p' .local/bundle.env)" = "$PROJECT" ]; then
    account=$(sed -n 's/^CHATWOOT_ACCOUNT_ID=//p' .local/tokens.env)
  fi
  knowledge=${CLIENT_KNOWLEDGE:-${here}/client/knowledge.md}
  echo "The ${PROJECT} demo:"
  echo "  Visitor page       ${PAGE_ORIGIN}"
  echo "  Owner dashboard    ${CHAT_ORIGIN}"
  echo "  Dashboard sign-in  ${here}/.local/people.env (CHATWOOT_ADMIN_EMAIL and CHATWOOT_ADMIN_PASSWORD)"
  echo "  Sign-in refused    ${run} signin"
  if [ -n "$account" ]; then
    echo "  Reports            ${CHAT_ORIGIN}/app/accounts/${account}/reports/overview (signed in)"
    echo "  Bot reports        ${CHAT_ORIGIN}/app/accounts/${account}/reports/bot (signed in)"
  else
    echo "  Reports            in the owner dashboard, once up has seeded it"
  fi
  echo "  Draft tab          ${BOT_ORIGIN}/tab (opens inside a conversation in the dashboard)"
  # The sync sends its read key to an https address only (inbox_core.knowledge.remote).
  case "$BOT_ORIGIN" in
    https://*)
      echo "  Knowledge sync     in the client's repository, the variable KNOWLEDGE_SYNC_SOURCES_URL=${BOT_ORIGIN}/tab/sync/knowledge-sources"
      echo "                     and the secret KNOWLEDGE_SYNC_READ_KEY, the value of INBOX_CORE_SYNC_READ_KEY in ${here}/.local/secrets.env" ;;
    *) echo "  Knowledge sync     reads the client file's sources: the console's list is offered to a sync only at an https address" ;;
  esac
  if [ "$DEMO_LITELLM_UI" = private ]; then
    echo "  LiteLLM dashboard  ${LLM_ORIGIN}/ui on this host only, through a private tunnel (user admin, password LITELLM_MASTER_KEY in ${here}/.local/secrets.env)"
  elif [ -n "$LLM_ORIGIN" ]; then
    echo "  LiteLLM dashboard  ${LLM_ORIGIN}/ui (user admin, password LITELLM_MASTER_KEY in ${here}/.local/secrets.env)"
  fi
  echo "  Model              $(routes_text), at most ${DEMO_DAILY_BUDGET_USD} US dollars a day ($(rerun) models)"
  if [ -n "$CLIENT_TOML" ]; then echo "  Client             ${CLIENT_TOML}"; fi
  echo "From $(cd ../.. && pwd):"
  echo "  Model spend        ${run} spend"
  echo "  Counters           ${run} metrics"
  echo "  Audit records      ${run} audit"
  # The trace viewer, in a checkout that has it.
  if [ -f ../../src/inbox_core/evals/trace.py ]; then
    echo "  Live trace page    ${run} audit > audit.jsonl"
    echo "                     uv run python -m inbox_core.evals view audit.jsonl --knowledge $(printf '%q' "$knowledge") --out live.html"
    echo "  Eval trace page    uv run python -m inbox_core.evals view triage.jsonl grounded.jsonl --out traces.html (files from evals --records)"
  fi
  echo "  Smoke test         ${run} smoke"
  echo "  Memory             ${run} memory"
  echo "  Containers         ${run} status"
}

# --- backups (docs/demo.md#backups) -----------------------------------------
CHATWOOT_DB=chatwoot_production
# The newest migration Chatwoot's database has run: a backup is only restored
# by a release whose Chatwoot is at least as new. Empty without a database.
SCHEMA_VERSION='psql -U postgres -d chatwoot_production -tAc "select max(version) from schema_migrations" 2>/dev/null'
schema_version() { inside postgres "$SCHEMA_VERSION" 2>/dev/null | tr -d '[:space:]' || true; }

# backup FILE: one archive (backup_archive.py) of Chatwoot's database, its
# stored files, the service's data volume, and the secrets and sign-in they go
# with. The database is dumped in one transaction and the service's SQLite
# database through SQLite's backup API, so the stack keeps running. FILE is
# written mode 600 and renamed into place: it is the whole archive or untouched.
backup() {
  local out=${1:-} staging
  [ -n "$out" ] && [ $# -eq 1 ] || die "usage: demo.sh backup FILE"
  out=$(absolute "$out")
  [ -f .local/secrets.env ] && [ -f .local/people.env ] \
    || { echo "demo.sh: the ${PROJECT} project has no generated secrets here: nothing to back up (run up first)" >&2; exit 3; }
  db_ready || { echo "demo.sh: the ${PROJECT} project's database is not running: bring it up first" >&2; exit 3; }
  client_values
  staging=$(mktemp -d "${PWD}/.local/backup.XXXXXX")
  # shellcheck disable=SC2064 # the path is fixed now
  trap "rm -rf '${staging}'" EXIT
  "${COMPOSE[@]}" exec -T postgres pg_dump -U postgres -Fc "$CHATWOOT_DB" > "${staging}/chatwoot.dump" \
    || die "could not dump the ${PROJECT} project's Chatwoot database"
  "${COMPOSE[@]}" run --rm --no-deps -T --entrypoint tar rails -cf - -C /app/storage . \
    > "${staging}/storage.tar" || die "could not copy Chatwoot's stored files"
  service_archive pack-volume > "${staging}/service.tar" || die "could not copy the service's data"
  install -m 600 .local/secrets.env .local/people.env "${staging}/"
  python3 backup_archive.py seal "$staging" "$out" --project "$PROJECT" --organisation "$ORG_NAME" \
    --schema-version "$(schema_version)" || die "could not write ${out}"
  rm -rf "$staging"
  trap - EXIT
  echo "backed up the ${PROJECT} project to ${out} ($(stat -c %s "$out") bytes)"
}

# backup_archive.py pack-volume or unpack-volume, on the service's data volume,
# in a container of the service's image as the service's own user.
service_archive() {
  "${COMPOSE[@]}" run --rm --no-deps -T -v "${PWD}/backup_archive.py:/tmp/backup_archive.py:ro" \
    --entrypoint /app/.venv/bin/python inbox-core /tmp/backup_archive.py "$1" /data
}

# restore [--yes] FILE: the archive's database, stored files, service data,
# secrets and sign-in replace this project's, for a backup of the same client
# whose Chatwoot is not newer than this release's. Checked before anything is
# stopped; what was there is first kept in .local/before-restore.tar. Leaves
# the database running; up brings the rest back (and migrates an older backup).
restore() {
  local yes=no file="" staging answer current
  while [ $# -gt 0 ]; do
    case "$1" in
      --yes) yes=yes; shift ;;
      -*) die "usage: demo.sh restore [--yes] FILE" ;;
      *) [ -z "$file" ] || die "usage: demo.sh restore [--yes] FILE"; file=$1; shift ;;
    esac
  done
  [ -n "$file" ] || die "usage: demo.sh restore [--yes] FILE"
  file=$(absolute "$file")
  [ -f "$file" ] || die "no backup at ${file}"
  check_client
  client_values
  mkdir -p .local
  staging=$(mktemp -d "${PWD}/.local/restore.XXXXXX")
  # shellcheck disable=SC2064 # the path is fixed now
  trap "rm -rf '${staging}'" EXIT
  local BACKUP_CREATED="" BACKUP_PROJECT="" BACKUP_ORGANISATION="" BACKUP_SCHEMA_VERSION="" values
  values=$(python3 backup_archive.py open "$file" "$staging") || die "${file} cannot be restored"
  eval "$values"
  [ "$BACKUP_ORGANISATION" = "$ORG_NAME" ] || die "${file} is a backup of ${BACKUP_ORGANISATION:-another client}, and the ${PROJECT} project runs ${ORG_NAME}: nothing was changed"
  current=""
  if db_ready; then current=$(schema_version); fi
  if [ -n "$current" ] && [ -n "$BACKUP_SCHEMA_VERSION" ] && [ "$BACKUP_SCHEMA_VERSION" -gt "$current" ]; then
    die "${file} was taken with a newer Chatwoot (migration ${BACKUP_SCHEMA_VERSION}) than this release's (${current}): restore it with a release at least as new; nothing was changed"
  fi
  if [ "$yes" != yes ]; then
    read -r -p "Replace the ${PROJECT} project's conversations, settings and generated secrets with the backup taken ${BACKUP_CREATED}? [y/N] " answer || true
    case "$answer" in
      [Yy] | [Yy][Ee][Ss]) ;;
      *) echo "Nothing was restored: answer y or yes to restore."; return 0 ;;
    esac
  fi
  if [ -n "$current" ]; then
    echo "keeping what is there now in ${PWD}/.local/before-restore.tar"
    ( backup "${PWD}/.local/before-restore.tar" ) || die "could not back up what is there now; nothing was restored"
  fi
  echo "restoring the backup of ${BACKUP_ORGANISATION} taken ${BACKUP_CREATED} (project ${BACKUP_PROJECT})"
  complete_local
  "${COMPOSE[@]}" stop
  install -m 600 "${staging}/secrets.env" .local/secrets.env
  install -m 600 "${staging}/people.env" .local/people.env
  # Chatwoot's and the gateway's settings from the restored secrets.
  write_bundle_env
  copy_client
  write_secrets
  "${COMPOSE[@]}" up -d --force-recreate postgres
  wait_for "the database" 60 db_ready
  # A database volume made on this host has the password generated here; the
  # restored secrets have the backup's. Over the local socket, which needs none.
  # shellcheck disable=SC2016 # expanded by psql
  "${COMPOSE[@]}" exec -T -e POSTGRES_PASSWORD postgres psql -q -v ON_ERROR_STOP=1 -U postgres -d postgres <<'SQL' >/dev/null
\getenv password POSTGRES_PASSWORD
ALTER ROLE postgres WITH PASSWORD :'password';
SQL
  check_database
  inside postgres "dropdb -U postgres --if-exists --force ${CHATWOOT_DB}"
  "${COMPOSE[@]}" exec -T postgres pg_restore -U postgres --create --exit-on-error -d postgres \
    < "${staging}/chatwoot.dump" || die "could not restore Chatwoot's database; what was there is in .local/before-restore.tar"
  "${COMPOSE[@]}" run --rm --no-deps -T --entrypoint sh rails \
    -c 'find /app/storage -mindepth 1 -delete && tar -xf - -C /app/storage' < "${staging}/storage.tar" \
    || die "could not restore Chatwoot's stored files"
  service_archive unpack-volume < "${staging}/service.tar" || die "could not restore the service's data"
  rm -rf "$staging"
  trap - EXIT
  echo "restored the ${PROJECT} project from the backup taken ${BACKUP_CREATED}"
  echo "bring it up with: $(rerun) up"
}

load_settings
# With automatic deletion off, reset deletes nothing unless DAYS is named.
if [ "${1:-help}" = reset ] && [ "$DEMO_RESET_DAYS" = off ] && [ -z "${2:-}" ]; then
  die "DEMO_RESET_DAYS is off, so conversations are kept: name DAYS to delete those untouched for that long"
fi
case "${1:-help}" in status|spend|metrics|audit|memory|reset|erase|logs|down|destroy|backup) complete_local ;; esac

case "${1:-help}" in
  up)
    check_client
    if [ -n "$CLIENT_TOML" ] && [ "${MODEL_ROUTES[0]}" = stand-in ]; then
      echo "demo.sh: the stand-in model's rules are the bundled shop's, so with another client it hands every message to a person; set DEMO_MODELS to gemini, openrouter or both" >&2
    fi
    client_values
    recorded_same_client
    running_same_client
    wait_for_stack_room
    write_bundle_env
    copy_client
    write_secrets
    "${COMPOSE[@]}" up -d postgres redis
    check_database
    litellm_database
    "${COMPOSE[@]}" build inbox-core
    "${COMPOSE[@]}" run --rm rails bundle exec rails db:chatwoot_prepare
    edge=(proxy)
    [ "$DEMO_TUNNEL" = on ] && edge+=(tunnel)
    "${COMPOSE[@]}" up -d rails sidekiq litellm page "${edge[@]}"
    wait_for "Chatwoot" 100 rails_up
    seed
    write_service_env
    # The gateway's records keep no text before the first call is made.
    wait_for "the LiteLLM gateway's database" 60 gateway_ready
    records_metadata_only
    "${COMPOSE[@]}" up -d --force-recreate inbox-core reset spend-watch
    wait_for "inbox-core" 40 service_up
    wait_for "the LiteLLM gateway" 60 gateway_up
    echo
    print_urls
    ;;
  urls)
    check_client
    print_urls
    ;;
  signin)
    [ -f .local/people.env ] && [ -f .local/bundle.env ] || die "the demo is not set up: run ./deploy/demo/demo.sh up first"
    signin "${2:-}"
    ;;
  seed)
    [ -f .local/tokens.env ] || die "the demo is not running: run ./deploy/demo/demo.sh up first"
    check_client
    client_values
    write_bundle_env
    seed
    ;;
  settings)
    check_client
    client_values
    mode=local
    [ "$DEMO_TLS" = on ] && mode=letsencrypt
    [ "$DEMO_TUNNEL" = on ] && mode=tunnel
    echo "mode:            ${mode}"
    echo "page:            ${PAGE_ORIGIN}"
    echo "chat:            ${CHAT_ORIGIN}"
    echo "bot:             ${BOT_ORIGIN}"
    echo "published ports: ${DEMO_HTTP_BIND} ${DEMO_HTTPS_BIND}"
    echo "models:          $(routes_text)"
    case " ${MODEL_ROUTES[*]} " in *" gemini "*) echo "gemini:          ${DEMO_GEMINI_MODEL}" ;; esac
    case " ${MODEL_ROUTES[*]} " in *" openrouter "*) echo "openrouter:      ${DEMO_OPENROUTER_MODEL}" ;; esac
    echo "client:          ${CLIENT_TOML:-the bundled shop, deploy/demo/client/client.toml}"
    echo "knowledge:       ${CLIENT_KNOWLEDGE:-the bundled shop, deploy/demo/client/knowledge.md}"
    echo "logo:            ${LOGO_FILE:-none}"
    echo "test file:       ${GOLDEN_FILE:-none}"
    if [ -n "$PRODUCT_LOGO_FILE" ]; then
      echo "dashboard:       ${DEMO_PRODUCT_NAME}, ${PRODUCT_LOGO_FILE}"
    else
      echo "dashboard:       Chatwoot's own name and logo"
    fi
    echo "hours:           ${BUSINESS_HOURS} (${BUSINESS_TIMEZONE})"
    if [ "$HISTORY_READER" = true ]; then
      echo "reader:          a dedicated agent's token, which the seed makes (history, suggested answers)"
    else
      echo "reader:          off"
    fi
    echo "retention:       ${RETENTION_NOTICE}"
    echo "audit period:    ${DEMO_AUDIT_DAYS} days"
    case "$DEMO_LITELLM_UI" in
      private) echo "litellm ui:      private: ${LLM_ORIGIN}/ui on this host's loopback only" ;;
      *) echo "litellm ui:      ${LLM_ORIGIN:-off}${LLM_ORIGIN:+/ui}" ;;
    esac
    mode_shown=${DEMO_MODE:-"the client's own"}
    echo "delivery mode:   ${mode_shown}"
    echo "by channel:      ${DEMO_MODE_CHANNELS:-"the client's own"}"
    echo "by inbox:        ${DEMO_MODE_INBOXES:-"the client's own"}"
    alerts=off
    [ -n "$DEMO_ALERT_URL" ] && alerts=on
    echo "alerts:          ${alerts}"
    echo "knowledge as of: ${DEMO_KNOWLEDGE_CHANGED:-unknown}"
    if [ -n "$MAIL_OFF" ]; then
      echo "email:           off (${MAIL_OFF})"
    else
      echo "email:           smtp.resend.com:587 as ${DEMO_MAIL_SENDER}"
    fi
    spend_alerts=off
    if python3 -I litellm/spend_report.py is-discord <<<"$DEMO_ALERT_URL" >/dev/null 2>&1; then spend_alerts=on; fi
    echo "spend alerts:    ${spend_alerts}"
    echo "audit records:   ${AUDIT_PATH} on the ${PROJECT}_service_data volume"
    ;;
  smoke)
    [ -f .local/tokens.env ] || die "the demo is not running: run ./deploy/demo/demo.sh up first"
    set -a; . .local/tokens.env; set +a
    # The client the bundle was brought up with, whatever this command was given:
    # its [smoke] questions, each asked on every channel.
    smoke_toml=$(sed -n 's/^DEMO_CLIENT_TOML_PATH=//p' .local/bundle.env | tail -n 1)
    smoke_toml=${smoke_toml:-client/client.toml}
    # And the delivery mode the service runs with: draft and off hold answers.
    smoke_mode=$(sed -n 's/^INBOX_CORE_MODE=//p' .local/service.env 2>/dev/null | tail -n 1 || true)
    smoke_flags=()
    for flag in "${@:2}"; do
      case "$flag" in
        --strict|--models) smoke_flags+=("$flag") ;;
        *) die "usage: demo.sh smoke [--strict] [--models]" ;;
      esac
    done
    # The administrator's token and Meta's app secrets (the Messenger and
    # Instagram checks sign their webhooks with them) go by environment only,
    # never on a command line other processes can read.
    CHATWOOT_ADMIN_TOKEN=$CHATWOOT_ADMIN_TOKEN FB_APP_SECRET=${FB_APP_SECRET:-} \
      INSTAGRAM_APP_SECRET=${INSTAGRAM_APP_SECRET:-} INSTAGRAM_UNIFIED_APP_SECRET=${INSTAGRAM_UNIFIED_APP_SECRET:-} \
      INSTAGRAM_CONFIGURATION_ID=${INSTAGRAM_CONFIGURATION_ID:-}\
      python3 smoke.py --page "$PAGE_ORIGIN" --chat "$CHAT_ORIGIN" --bot "$BOT_ORIGIN" \
      --website-token "$CHATWOOT_WEBSITE_TOKEN" --mode "$smoke_mode" --client-toml "$smoke_toml" \
      --account-id "$CHATWOOT_ACCOUNT_ID" --inbox-id "$CHATWOOT_INBOX_ID" \
      --compose-project "$PROJECT" --compose-env-file .local/bundle.env "${smoke_flags[@]}"
    ;;
  modes)
    [ -f .local/tokens.env ] || die "the demo is not running: run ./deploy/demo/demo.sh up first"
    set -a; . .local/tokens.env; set +a
    # The running service says each mode, from the same settings it delivers under.
    CHATWOOT_ADMIN_TOKEN=$CHATWOOT_ADMIN_TOKEN \
      python3 smoke.py --show-modes --page "$PAGE_ORIGIN" --chat "$CHAT_ORIGIN" --bot "$BOT_ORIGIN" \
      --website-token "$CHATWOOT_WEBSITE_TOKEN" --account-id "$CHATWOOT_ACCOUNT_ID" \
      --compose-project "$PROJECT" --compose-env-file .local/bundle.env
    ;;
  models)
    # The routes the settings name, and what the running gateway serves.
    across=""
    [ "${#MODEL_ROUTES[@]}" -lt 2 ] || across=" across them"
    echo "assistant: $(routes_text), at most ${DEMO_DAILY_BUDGET_USD} US dollars a day${across}"
    if [ -f .local/secrets.env ] && [ -f .local/bundle.env ]; then
      echo "the gateway serves, first route first:"
      gateway_routes || echo "  unknown: the gateway is not running (${PROJECT})"
    fi
    ;;
  reload-models)
    # The settings' routes, order and keys, with a restart of the gateway alone:
    # nothing is rebuilt and nothing else restarts.
    [ -f .local/secrets.env ] && [ -f .local/bundle.env ] || die "the demo is not set up: run ./deploy/demo/demo.sh up first"
    set -a; . .local/secrets.env; set +a
    # The organisation's name, for the spend watch's alerts.
    client_values
    write_gateway
    "${COMPOSE[@]}" up -d --force-recreate --no-deps litellm spend-watch
    wait_for "the LiteLLM gateway" 60 gateway_up
    records_metadata_only
    echo "assistant: $(routes_text)"
    echo "the gateway serves, first route first:"
    gateway_routes
    ;;
  status) "${COMPOSE[@]}" ps ;;
  spend)
    # Read inside the gateway's container, from its records and the cap's count.
    "${COMPOSE[@]}" exec -T litellm python /etc/litellm/spend_report.py show \
      || die "could not read the model spend: is the ${PROJECT} project up, on a release that keeps the gateway's records?"
    ;;
  metrics)
    inside inbox-core "/app/.venv/bin/python -c \"import sys, urllib.request; sys.stdout.write(urllib.request.urlopen('http://127.0.0.1:8000/metrics', timeout=5).read().decode() + chr(10))\""
    ;;
  audit)
    # shellcheck disable=SC2016 # expanded by the container's shell
    "${COMPOSE[@]}" exec -T -e AUDIT_PATH="$AUDIT_PATH" inbox-core \
      sh -c 'if [ -f "$AUDIT_PATH" ]; then cat "$AUDIT_PATH"; fi' \
      || die "could not read the audit records: is the ${PROJECT} project up?"
    ;;
  memory)
    mapfile -t containers < <("${COMPOSE[@]}" ps -q)
    docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' \
      "${containers[@]}" | python3 -c '
import re, sys
units = {"B": 1, "KiB": 2**10, "MiB": 2**20, "GiB": 2**30}
total = 0
for line in sys.stdin:
    name, used = line.split()[0], line.split()[1]
    number, unit = re.match(r"([\d.]+)(\w+)", used).groups()
    total += float(number) * units[unit]
    print(f"{name:40} {used}")
print("total".ljust(40), f"{total / 2**20:.0f}MiB")'
    ;;
  reset)
    days=${2:-1}
    # shellcheck disable=SC2016 # expanded by the container's shell
    "${COMPOSE[@]}" exec -T -e DEMO_RESET_DAYS="$days" -e DEMO_AUDIT_DAYS="$DEMO_AUDIT_DAYS" reset \
      sh -c '/app/.venv/bin/python -m inbox_core.chatwoot retention --days "$DEMO_RESET_DAYS" --audit-days "$DEMO_AUDIT_DAYS"'
    ;;
  erase)
    [ $# -ge 2 ] || die "usage: demo.sh erase CONTACT... (Chatwoot contact ids)"
    contacts=()
    for contact in "${@:2}"; do
      case "$contact" in *[!0-9]*|'') die "a contact id is a number, not ${contact}" ;; esac
      contacts+=(--contact "$contact")
    done
    # The reset container holds the administrator's token; the service never does.
    "${COMPOSE[@]}" exec -T reset /app/.venv/bin/python -m inbox_core.chatwoot erase "${contacts[@]}"
    ;;
  backup) shift; backup "$@" ;;
  restore) shift; restore "$@" ;;
  logs) "${COMPOSE[@]}" logs --no-color --timestamps ;;
  down) "${COMPOSE[@]}" stop ;;
  destroy)
    read -r -p "Delete the ${PROJECT} project's containers and volumes? [y/N] " answer || true
    case "$answer" in
      [Yy] | [Yy][Ee][Ss]) "${COMPOSE[@]}" down -v ;;
      *) echo "Nothing was deleted: answer y or yes to delete." ;;
    esac
    ;;
  # The header above, through the line before set -euo pipefail.
  *) sed -n '2,/^set -euo pipefail$/p' "$(basename "$0")" | sed '$d' ;;
esac
