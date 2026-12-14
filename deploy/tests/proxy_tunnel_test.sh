#!/usr/bin/env bash
# The bundle's proxy in tunnel mode (DEMO_TUNNEL=on), with the real Traefik
# flags and routes from deploy/demo and stand-in upstreams. Checks what changes
# behind a Cloudflare Tunnel: the rate limits count each visitor by the
# Cf-Connecting-Ip header rather than by the one cloudflared address, the
# forwarded scheme (https) reaches Chatwoot, HSTS is sent, the named chat host
# is routed, and no certificate is requested. Also what every mode shares: the
# dashboard's own uploads reach Chatwoot and a visitor's are refused. Needs
# Docker; touches only the compose project inboxcore-proxytest, which it
# removes.
#
#   ./deploy/tests/proxy_tunnel_test.sh
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
port=${PROXYTEST_PORT:-39390}
compose=(docker compose -p inboxcore-proxytest -f "$here/proxy-tunnel/compose.yaml" --env-file "$work/bundle.env")
cleanup() { "${compose[@]}" down -v --remove-orphans >/dev/null 2>&1 || true; rm -rf "$work"; }
trap cleanup EXIT
fail() { echo "FAIL: $*" >&2; "${compose[@]}" logs --no-color proxy | tail -n 40 >&2; exit 1; }
passed=0
ok() { passed=$((passed + 1)); echo "ok   $*"; }

# What demo.sh writes for DEMO_TUNNEL=on, with the named hosts.
cat > "$work/bundle.env" <<ENV
PROXYTEST_PORT=${port}
DEMO_DOMAIN=demo.example.com
DEMO_CHAT_HOST=demo-chat.example.com
DEMO_BOT_HOST=demo-bot.example.com
DEMO_TLS=off
DEMO_PUBLIC_HTTPS=on
DEMO_CLIENT_IP_HEADER=Cf-Connecting-Ip
DEMO_TRUST_FORWARDED=true
DEMO_ACME_EMAIL=owner@example.com
DEMO_HTTP_BIND=127.0.0.1:${port}
DEMO_HTTPS_BIND=127.0.0.1:0
DEMO_RATE_MESSAGES_PER_MINUTE=6
DEMO_RATE_MESSAGES_BURST=3
DEMO_RATE_CONTACTS_PER_HOUR=30
DEMO_RATE_CONTACTS_BURST=10
ENV

"${compose[@]}" up -d --quiet-pull >/dev/null 2>&1 || { "${compose[@]}" up -d; fail "the proxy did not start"; }
url="http://127.0.0.1:${port}"
code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
for _ in $(seq 40); do
  [ "$(code -H 'Host: demo.example.com' "$url/")" = 200 ] && break
  sleep 0.5
done

[ "$(code -H 'Host: demo.example.com' "$url/")" = 200 ] || fail "the page host is not routed"
[ "$(code -H 'Host: demo-chat.example.com' "$url/")" = 200 ] || fail "the named chat host is not routed"
[ "$(code -H 'Host: chat.demo.example.com' "$url/index.html")" = 404 ] || fail "the default chat host is still routed"
[ "$(code -H 'Host: demo-bot.example.com' "$url/healthz")" = 404 ] || fail "the bot host serves more than the tab"
ok "the page, the named chat host and only the bot host's tab are routed"

headers=$(curl -s -D - -o /dev/null -H 'Host: demo.example.com' "$url/")
grep -qi '^strict-transport-security: max-age=31536000' <<< "$headers" || fail "no HSTS behind the tunnel"
ok "HSTS is sent, since visitors reach the demo over https"

echoed=$(curl -s -H 'Host: demo-chat.example.com' -H 'X-Forwarded-Proto: https' "$url/app" | tr -d '\r')
grep -qx 'Name: chatwoot' <<< "$echoed" || fail "the chat host did not reach Chatwoot: $echoed"
grep -qx 'X-Forwarded-Proto: https' <<< "$echoed" || fail "the forwarded scheme did not reach Chatwoot: $echoed"
grep -qx 'Host: demo-chat.example.com' <<< "$echoed" || fail "the host did not reach Chatwoot: $echoed"
ok "Chatwoot sees the visitor's https scheme and host, as cloudflared forwards them"

# Whether a request reached Chatwoot's stand-in, which names itself, or was
# refused by the page server, which answers anything but GET with 501.
photo=$work/photo.png
printf '\x89PNG\r\n\x1a\n' > "$photo"
upload() {
  local method=$1 path=$2 field=$3
  curl -s -X "$method" -H 'Host: demo-chat.example.com' -H 'Cf-Connecting-Ip: 192.0.2.10' \
    -F "${field}=@${photo};type=image/png" "$url$path"
}
reached() { grep -q '^Name: chatwoot' <<< "$1"; }
for spec in "PUT /api/v1/profile avatar" \
  "POST /api/v1/accounts/1/conversations/7/messages attachments[]" \
  "PATCH /api/v1/accounts/1/inboxes/3 avatar"; do
  read -r method path field <<< "$spec"
  reached "$(upload "$method" "$path" "$field")" || fail "the dashboard's upload ${method} ${path} did not reach Chatwoot"
done
ok "the dashboard's uploads reach Chatwoot: the owner's photo, a photo in a conversation, an inbox's picture"

for spec in "POST /api/v1/widget/messages message[attachments][]" \
  "POST /api/v1/accounts avatar" \
  "POST /public/api/v1/inboxes/x/contacts/y/conversations/1/messages attachments[]" \
  "POST /auth/sign_in avatar"; do
  read -r method path field <<< "$spec"
  if reached "$(upload "$method" "$path" "$field")"; then fail "a visitor's upload ${method} ${path} reached Chatwoot"; fi
done
for path in /api/v1/widget/direct_uploads /rails/active_storage/direct_uploads; do
  answer=$(curl -s -X POST -H 'Host: demo-chat.example.com' -H 'Cf-Connecting-Ip: 192.0.2.10' \
    -H 'Content-Type: application/json' -d '{"blob":{}}' "$url$path")
  if reached "$answer"; then fail "the direct upload ${path} reached Chatwoot"; fi
done
ok "a visitor's uploads are refused: the widget's, sign-up's, the public API's and both direct uploads"

post() { code -X POST -H 'Host: demo-chat.example.com' -H "Cf-Connecting-Ip: $1" "$url/api/v1/widget/messages"; }
statuses=""
for _ in 1 2 3 4 5 6; do statuses="$statuses $(post 198.51.100.7)"; done
[[ "$statuses" == *429* ]] || fail "one visitor was never limited: $statuses"
[ "$(post 203.0.113.9)" != 429 ] || fail "a second visitor was limited by the first one's count"
ok "the message limit counts each visitor by Cf-Connecting-Ip:$statuses, then a new visitor passes"

if grep -Eiq 'acme|certificate' < <("${compose[@]}" logs --no-color proxy); then fail "the proxy tried to get a certificate"; fi
ok "no certificate is requested"

echo "all ${passed} tunnel-mode proxy checks passed"
