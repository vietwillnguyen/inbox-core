#!/usr/bin/env bash
# The multi-client host's Zalo relay, end to end on Docker (docs/hosted.md#the-zalo-relay):
# the relay runs as a compose project of its own beside the shared Chatwoot, Zalo's three
# routes reach it through the proxy, and two made-up clients join it at run time, one by a
# Zalo Bot and one by an Official Account, with nothing else restarted. A customer's Zalo
# message reaches the client's Chatwoot inbox, and the assistant's answer and a person's
# reply reach Zalo. A settings change, the host name and a release change only the relay;
# a client removed from the host is paused in it, and a Chatwoot restore holds it stopped
# until it is reset.
# A stand-in Zalo (zalo_standin.py: the relay's unit-test fakes, served over TLS) answers
# for Zalo's three API hosts on the test network, and only the image under test trusts its
# certificate. No key, no model and no network beyond the images.
#
#   ./deploy/tests/hosted_zalo_e2e.sh
#
# HOSTED_E2E_IMAGE names an inbox-core image built from this checkout, as CI's
# inboxcore/inbox-core:demo is (the relay's internal Chatwoot hook is new):
#   docker build -f deploy/chatwoot/Dockerfile \
#     --build-arg EXTRAS="--extra chatwoot --extra litellm --extra notify" -t inboxcore/inbox-core:demo .
# Needs what hosted_e2e.sh needs, and openssl. About 3 GB of memory and 10 minutes.
E2E_CLIENT_SPECS=("e2ealpha:Alpine Hiking Club:ALPHA-FACT" "e2ebravo:Bravo Bike Hire:BRAVO-FACT")
# shellcheck source=deploy/tests/hosted_e2e_lib.sh
. "$(dirname "$0")/hosted_e2e_lib.sh"
mkdir -p "$work/store"
export STORE_DIR=$work/store
cat > "$work/store.sh" <<'SH'
#!/usr/bin/env bash
# put NAME FILE | get NAME FILE | list: a folder as the backup bucket.
case "$1" in
  put) mkdir -p "$(dirname "$STORE_DIR/$2")"; cp -- "$3" "$STORE_DIR/$2" ;;
  get) cp -- "$STORE_DIR/$2" "$3" ;;
  list) (cd "$STORE_DIR" && find . -type f | sed 's|^\./||') ;;
  *) exit 2 ;;
esac
SH
chmod +x "$work/store.sh"
cat >> "$work/host.conf" <<CONF
CHECK_AFTER_CHANGE=off
BACKUP_COMMAND=$work/store.sh
CONF
# Every word of a one-entry knowledge file is in every entry, so no question scores enough to be
# answered; a question answers only by naming the entry's title. The lib's "## Opening hours" is
# the entry "Opening" titled "hours", which no question the stand-in model calls a FAQ names.
# An answer is sent in auto mode only in a language the client signed off, and the lib's sign none.
cd "$list"
for pair in "${E2E_CLIENT_SPECS[@]}"; do
  IFS=: read -r name _ fact <<<"$pair"
  printf '## hours Opening hours\n%s: always open.\n' "$fact" > "clients/$name/knowledge.md"
  printf '\n[delivery]\nauto_languages = ["en"]\n' >> "clients/$name/client.toml"
done
git commit --quiet -am "answers the customers' question names, sent in English"
git push --quiet "$work/list.git" main
cd "$src"

relay=$zalo_project
zalo_host=zalo.$domain
# The lib's cleanup removes the stand-in Zalo by this name.
provider=ic-e2e-zalo-standin
runtime_ca=/usr/local/share/standin-zalo-ca.pem

# --- the stand-in Zalo's certificate, and a release image that trusts it ------------------
certs=$work/zalo-certs
mkdir -p "$certs"
(
  cd "$certs"
  openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=Example stand-in authority" \
    -addext basicConstraints=critical,CA:TRUE -addext keyUsage=critical,keyCertSign,cRLSign \
    -keyout ca.key -out ca.pem
  openssl req -newkey rsa:2048 -nodes -subj "/CN=bot-api.zaloplatforms.com" -keyout zalo.key -out zalo.csr
  printf '%s\n' "subjectAltName=DNS:bot-api.zaloplatforms.com,DNS:openapi.zalo.me,DNS:oauth.zaloapp.com" \
    "basicConstraints=critical,CA:FALSE" "keyUsage=critical,digitalSignature,keyEncipherment" \
    "extendedKeyUsage=serverAuth" "subjectKeyIdentifier=hash" "authorityKeyIdentifier=keyid" > zalo.ext
  openssl x509 -req -in zalo.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 2 -extfile zalo.ext -out zalo.pem
  # The stand-in runs as its image's own user; this key was made for this run alone.
  chmod 644 zalo.key
) >/dev/null 2>&1 || fail "setup: the stand-in Zalo's certificate could not be made"
# with_standin_ca TAG: the release's image is the base image with the stand-in's authority at a path
# that only the relay's settings name (SSL_CERT_FILE), so nothing else in it trusts the stand-in.
with_standin_ca() {
  local box rc=0
  box=$(docker create "$base_image") || return 1
  docker cp "$certs/ca.pem" "$box:$runtime_ca" >/dev/null && docker commit "$box" "${image_repo}:$1" >/dev/null || rc=1
  docker rm -f "$box" >/dev/null 2>&1 || true
  return "$rc"
}
with_standin_ca hosted-v0.0.1 || fail "setup: the release image could not be made"

# The fakes' made-up app and bot credentials, read from the fakes themselves.
mapfile -t fake < <(docker run --rm --entrypoint /app/.venv/bin/python \
  -v "$src/tests/zalo/fakes.py:/standin/fakes.py:ro" "$base_image" -c '
import sys
sys.path.insert(0, "/standin")
import fakes
print(fakes.APP_ID, fakes.APP_SECRET, fakes.OA_SECRET, fakes.BOT_TOKEN, sep="\n")
')
[ "${#fake[@]}" = 4 ] || fail "setup: the fakes' credentials could not be read"
bot_token=${fake[3]}

put inbox-core/hosted/clients/e2ealpha/INBOX_CORE_MODEL_API_KEY sk-e2e-gateway-key-a-00000000000000
put inbox-core/hosted/clients/e2ebravo/INBOX_CORE_MODEL_API_KEY sk-e2e-gateway-key-b-00000000000000
put inbox-core/hosted/host/ZALO_HOST "$zalo_host"
put inbox-core/hosted/zalo/ZALO_APP_ID "${fake[0]}"
put inbox-core/hosted/zalo/ZALO_APP_SECRET "${fake[1]}"
put inbox-core/hosted/zalo/ZALO_OA_SECRET "${fake[2]}"
put inbox-core/hosted/zalo/SSL_CERT_FILE "$runtime_ca"
put inbox-core/hosted/clients/e2ealpha/ZALO_BOT_TOKEN "$bot_token"

# --- helpers ------------------------------------------------------------------------------
token() { sed -n "s/^$2=//p" "$state/clients/$1/tokens.env"; }
# cw NAME PATH [JSON]: the client's own Chatwoot account, as its administrator, through the proxy.
cw() {
  local args=(-s -m 20 -H "Host: $chat" -H "api_access_token: $(token "$1" CHATWOOT_ADMIN_TOKEN)")
  [ -z "${3:-}" ] || args+=(-X POST -H 'Content-Type: application/json' --data "$3")
  curl "${args[@]}" "http://127.0.0.1:$port/api/v1/accounts/$(token "$1" CHATWOOT_ACCOUNT_ID)$2"
}
post() { curl -s -o /dev/null -m 10 -w '%{http_code}' -X POST -H "Host: $1" -H 'Content-Type: application/json' --data '{}' "http://127.0.0.1:$port$2"; }
# json EXPR: a Python expression over the JSON on stdin (as j), printed as text.
json() { python3 -I -c 'import json, sys; j = json.load(sys.stdin); v = eval(sys.argv[1]); print(v if isinstance(v, str) else json.dumps(v))' "$1"; }
# control PATH [JSON]: the stand-in Zalo's control port, inside its container.
control() {
  printf '%s' "${2:-}" | docker exec -i "$provider" /app/.venv/bin/python -c '
import sys, urllib.request
body = sys.stdin.buffer.read() or None
request = urllib.request.Request("http://127.0.0.1:8080" + sys.argv[1], body, {"Content-Type": "application/json"})
print(urllib.request.urlopen(request, timeout=10).read().decode())
' "$1"
}
# zalo_sent bot|oa USER: what Zalo was asked to send that user, one message a line.
zalo_sent() { control / | json "'\n'.join(m[-1] for m in j['$1_sent'] if m[-2] == '$2')"; }
# until_sent bot|oa USER TEXT: waits for a message holding TEXT to reach that user on Zalo.
until_sent() {
  local _
  for _ in $(seq 60); do grep -qF -- "$3" <<<"$(zalo_sent "$1" "$2")" && return 0; sleep 2; done
  return 1
}
running() { [ "$(docker inspect -f '{{.State.Running}}' "$relay" 2>/dev/null)" = true ]; }
started_at() { docker inspect -f '{{.State.StartedAt}}' "$1"; }
others=("${project}-rails-1" "${project}-litellm-1" ic-e2ealpha ic-e2ebravo)
others_started() { local c; for c in "${others[@]}"; do started_at "$c"; done; }
outcome() { cut -d' ' -f2 "$state/zalo/outcome"; }
# says PATTERN: zalo status holds a line matching PATTERN (read whole first: grep -q closing a
# pipe early would fail the pipeline under pipefail).
says() { hostcmd zalo status > "$work/status.out" 2>&1 || true; grep -q -- "$1" "$work/status.out"; }
# bot_says USER MID TEXT: a customer's message to the client's Zalo Bot, posted as Zalo posts it.
bot_says() {
  local body
  body=$(USER_ID=$1 MID=$2 TEXT=$3 python3 -I -c '
import json, os
user = os.environ["USER_ID"]
print(json.dumps({"event_name": "message.text.received", "message": {
    "message_id": os.environ["MID"], "date": 1,
    "from": {"id": user, "display_name": "Example Customer", "is_bot": False},
    "chat": {"id": user, "chat_type": "PRIVATE"}, "text": os.environ["TEXT"]}}))
')
  curl -s -o /dev/null -m 10 -w '%{http_code}' -X POST -H "Host: $zalo_host" -H 'Content-Type: application/json' \
    -H @"$work/bot-headers" --data-binary "$body" "http://127.0.0.1:$port/zalo/bot/e2ealpha"
}
# oa_says USER MID TEXT: a customer's message to the Official Account, signed as Zalo signs it.
oa_says() {
  local event
  event=$(control /oa-event "$(USER_ID=$1 MID=$2 TEXT=$3 python3 -I -c 'import json, os; print(json.dumps({"user": os.environ["USER_ID"], "mid": os.environ["MID"], "text": os.environ["TEXT"]}))')")
  printf 'X-ZEvent-Signature: %s\n' "$(json "j['signature']" <<<"$event")" > "$work/oa-headers"
  curl -s -o /dev/null -m 10 -w '%{http_code}' -X POST -H "Host: $zalo_host" -H 'Content-Type: application/json' \
    -H @"$work/oa-headers" --data-binary "$(json "j['body']" <<<"$event")" "http://127.0.0.1:$port/zalo/oa/webhook"
}
# conversation_of NAME IDENTIFIER: the client's Chatwoot conversation with that contact.
conversation_of() {
  local _ id
  for _ in $(seq 30); do
    id=$(cw "$1" '/conversations?status=all' | json "next((str(c['id']) for c in j['data']['payload'] if c['meta']['sender'].get('identifier') == '$2'), '')")
    [ -z "$id" ] || { echo "$id"; return 0; }
    sleep 2
  done
  return 1
}

# --- the relay comes up with the stack -----------------------------------------------------
echo "--- run: installs the stack, the relay and both clients"
hostcmd run || fail "the first run failed"
running || fail "the relay is not running"
[[ "$(docker inspect -f '{{.Config.Image}}' "$relay")" == *:hosted-v0.0.1 ]] || fail "the relay is not on the host's release"
[ "$(cat "$state/zalo/release")" = hosted-v0.0.1 ] && [ "$(outcome)" = updated ] || fail "the relay's outcome is $(cat "$state/zalo/outcome")"
[ -z "$(docker port "$relay")" ] || fail "the relay publishes a port on the host"
ok "run starts the relay on the host's release, on the shared network only"

[ "$(post "$zalo_host" /zalo/bot/e2ealpha)" = 403 ] || fail "a bot event without Zalo's secret was not refused by the relay"
[ "$(post "$zalo_host" /zalo/oa/webhook)" = 403 ] || fail "an unsigned Official Account event was not refused by the relay"
[ "$(status "$zalo_host" /zalo/oa/callback)" = 400 ] || fail "the approval callback does not reach the relay"
for path in /healthz /admin/clients /zalo/bot/e2ealpha; do
  [ "$(status "$zalo_host" "$path")" = 404 ] || fail "GET $path is answered publicly"
done
# The 404 page answers a POST with a refusal of its own, which a path no route names shows; the
# relay would refuse these without its token or a hook's with 403.
page_post=$(post "$zalo_host" /zalo/no-such-route)
[ "$page_post" != 403 ] || fail "setup: the 404 page answers a POST as the relay does"
for path in /admin/clients/bot /admin/retry /zalo/chatwoot/e2ealpha/anything; do
  [ "$(post "$zalo_host" "$path")" = "$page_post" ] || fail "POST $path is answered publicly"
done
ok "Zalo's three routes reach the relay through the proxy; its administration, health and Chatwoot hook are not public"

# --- clients join at run time ----------------------------------------------------------------
hostcmd set-mode e2ealpha auto --channel zalo >/dev/null || fail "set-mode failed for alpha"
hostcmd set-mode e2ebravo auto --channel zalo >/dev/null || fail "set-mode failed for bravo"
docker run -d --name "$provider" --network "$network" \
  --network-alias bot-api.zaloplatforms.com --network-alias openapi.zalo.me --network-alias oauth.zaloapp.com \
  -v "$src/deploy/tests/zalo_standin.py:/standin/standin.py:ro" -v "$src/tests/zalo/fakes.py:/standin/fakes.py:ro" \
  -v "$certs:/standin/certs:ro" --entrypoint /app/.venv/bin/python "$base_image" -u /standin/standin.py /standin/certs \
  >/dev/null || fail "the stand-in Zalo did not start"
for _ in $(seq 30); do control / >/dev/null 2>&1 && break; sleep 1; done
control / >/dev/null || fail "the stand-in Zalo does not answer"
before=$(others_started)

echo "--- zalo add: alpha by its Zalo Bot, bravo by its Official Account"
hostcmd zalo add e2ealpha bot > "$work/add-alpha.out" 2>&1 || fail "alpha could not join: $(tail -n 3 "$work/add-alpha.out")"
webhook=$(control /)
[ "$(json "j['webhook']['url']" <<<"$webhook")" = "https://$zalo_host/zalo/bot/e2ealpha" ] \
  || fail "Zalo was given the webhook $(json "j['webhook']" <<<"$webhook")"
printf 'X-Bot-Api-Secret-Token: %s\n' "$(json "j['webhook']['secret_token']" <<<"$webhook")" > "$work/bot-headers"
zalo_inbox=$(cw e2ealpha /inboxes | json "next(i for i in j['payload'] if i['name'] == 'Zalo')")
[ "$(json "j['channel_type']" <<<"$zalo_inbox")" = Channel::Api ] || fail "alpha's Zalo inbox is not an API inbox"
[[ "$(json "j['webhook_url']" <<<"$zalo_inbox")" == "http://zalo-relay:8091/zalo/chatwoot/e2ealpha/"* ]] \
  || fail "alpha's Zalo inbox posts to $(json "j['webhook_url'].split('/zalo/')[0]" <<<"$zalo_inbox"), not the relay's internal address"
zalo_inbox_id=$(json "str(j['id'])" <<<"$zalo_inbox")
website_bot=$(cw e2ealpha "/inboxes/$(token e2ealpha CHATWOOT_INBOX_ID)/agent_bot" | json "str(j['agent_bot']['id'])")
[ "$(cw e2ealpha "/inboxes/$zalo_inbox_id/agent_bot" | json "str(j['agent_bot']['id'])")" = "$website_bot" ] \
  || fail "alpha's assistant is not the bot of its Zalo inbox"
ok "a client joins by its Zalo Bot: Zalo gets the public webhook, its Chatwoot account an API inbox with its assistant"

hostcmd zalo add e2ebravo oa > "$work/add-bravo.out" 2>&1 || fail "bravo could not join: $(tail -n 3 "$work/add-bravo.out")"
approval=$(grep -o 'https://oauth\.zaloapp\.com/[^ ]*' "$work/add-bravo.out" | tail -n 1)
[ -n "$approval" ] || fail "no approval link was printed for bravo"
says 'needs attention (2 clients, 1 waiting' || fail "the relay's health does not show bravo waiting for its approval"
callback=$(control /approve "{\"url\": \"$approval\"}" | json "j['callback']")
[ "${callback%%\?*}" = "https://$zalo_host/zalo/oa/callback" ] || fail "the approval sends the administrator to ${callback%%\?*}"
[ "$(status "$zalo_host" "/zalo/oa/callback?${callback#*\?}")" = 200 ] || fail "the approval did not complete through the proxy"
{ says '^  health:   ok (2 clients' && says '  e2ebravo: oa, active'; } || fail "after the approval: $(cat "$work/status.out")"
ok "a client joins by its Official Account: the printed link's approval comes back through the proxy and the relay is healthy"
[ "$(others_started)" = "$before" ] || fail "a client joining restarted Chatwoot, the gateway or a client"
ok "joining restarts nothing: Chatwoot, the gateway and the clients run on"

# --- messages both ways --------------------------------------------------------------------------
echo "--- a customer writes on Zalo"
[ "$(bot_says e2e-zalo-user-1 bm-e2e-1 'What are your opening hours?')" = 200 ] || fail "Zalo's bot event was refused"
until_sent bot e2e-zalo-user-1 ALPHA-FACT || fail "alpha's assistant's answer did not reach Zalo: $(zalo_sent bot e2e-zalo-user-1)"
conversation=$(conversation_of e2ealpha zalo:e2ealpha:e2e-zalo-user-1) || fail "the customer's conversation is not in alpha's Chatwoot"
[ "$(cw e2ealpha "/conversations/$conversation" | json "str(j['inbox_id'])")" = "$zalo_inbox_id" ] || fail "the conversation is not in alpha's Zalo inbox"
ok "a Zalo Bot customer's question reaches the client's Chatwoot, and the assistant's answer reaches Zalo"
cw e2ealpha "/conversations/$conversation/messages" '{"content": "A person at Alpine Hiking Club, writing back.", "message_type": "outgoing"}' >/dev/null
until_sent bot e2e-zalo-user-1 "A person at Alpine Hiking Club" || fail "a person's reply in Chatwoot did not reach Zalo"
ok "a person's reply in the client's Chatwoot reaches the customer on Zalo"
[ "$(oa_says e2e-oa-user-1 om-e2e-1 'What are your opening hours?')" = 200 ] || fail "Zalo's signed Official Account event was refused"
until_sent oa e2e-oa-user-1 BRAVO-FACT || fail "bravo's assistant's answer did not reach Zalo: $(zalo_sent oa e2e-oa-user-1)"
ok "an Official Account customer's question is answered by that client's assistant on Zalo"
docker logs "$relay" > "$work/relay.log" 2>&1
# The relay's own line for bravo's approval: without it, an empty log would pass the checks below.
grep -qF "zalo oa approved client=e2ebravo" "$work/relay.log" || fail "the relay's own log lines do not reach its container's log"
for words in "opening hours" ALPHA-FACT BRAVO-FACT "Alpine Hiking Club" "$bot_token" "${fake[1]}"; do
  ! grep -qF -- "$words" "$work/relay.log" || fail "the relay's log holds a message's text or a secret"
done
! grep -qF -- "$bot_token" "$work/add-alpha.out" || fail "zalo add printed the bot's token"
ok "the relay's log has its own lines and no message text, token or secret, nor does the agent's output"

# --- settings, the host name and releases change only the relay -------------------------------
echo "--- a settings change, a refused one, the host name off and on, a release"
put inbox-core/hosted/zalo/ZALO_MEDIA_HOSTS files.example.com
relay_before=$(started_at "$relay"); before=$(others_started)
hostcmd run || fail "the run with a new relay setting failed"
{ [ "$(started_at "$relay")" != "$relay_before" ] && grep -qx 'ZALO_MEDIA_HOSTS=files.example.com' "$state/zalo/relay.env"; } \
  || fail "the new setting did not reach the relay"
[ "$(others_started)" = "$before" ] || fail "a relay setting restarted Chatwoot, the gateway or a client"
says '  e2ealpha: bot, active' || fail "the relay lost its clients when it was recreated"
relay_before=$(started_at "$relay")
hostcmd run || fail "a run with nothing new failed"
[ "$(started_at "$relay")" = "$relay_before" ] || fail "a run with nothing new restarted the relay"
ok "a relay setting recreates only the relay, which keeps its clients; a run with nothing new leaves it running"

sed -i 's/^GATE_ATTEMPTS=.*/GATE_ATTEMPTS=5/' "$work/host.conf"
put inbox-core/hosted/zalo/INBOX_CORE_ZALO_ADMIN_TOKEN too-short
hostcmd run >/dev/null 2>&1 || true
[ "$(outcome)" = reverted ] || fail "a setting the relay refuses was not put back: $(cat "$state/zalo/outcome")"
running && [ "$(post "$zalo_host" /zalo/oa/webhook)" = 403 ] || fail "the relay is not serving as it was"
! grep -q too-short "$state/zalo/relay.env" || fail "the refused setting is still the relay's"
relay_before=$(started_at "$relay")
hostcmd run >/dev/null 2>&1 || true
[ "$(started_at "$relay")" = "$relay_before" ] || fail "a refused setting was tried again with nothing changed"
rm "$params/inbox-core/hosted/zalo/INBOX_CORE_ZALO_ADMIN_TOKEN"
hostcmd run || fail "the run after the setting was taken away failed"
[ "$(started_at "$relay")" = "$relay_before" ] || fail "the relay was restarted although it already runs as Parameter Store says"
sed -i 's/^GATE_ATTEMPTS=.*/GATE_ATTEMPTS=40/' "$work/host.conf"
ok "a setting the relay refuses is put back at once and not tried again until something changes"

rm "$params/inbox-core/hosted/host/ZALO_HOST"
hostcmd run || fail "the run with ZALO_HOST unset failed"
! running || fail "the relay runs with ZALO_HOST unset"
[ "$(status "$zalo_host" /zalo/oa/callback)" = 404 ] || fail "Zalo's routes are still served with ZALO_HOST unset"
says 'off (the host setting ZALO_HOST is not set)' || fail "status does not say the relay is off"
put inbox-core/hosted/host/ZALO_HOST "$zalo_host"
hostcmd run || fail "the run with ZALO_HOST set again failed"
{ running && says '  e2ebravo: oa, active'; } || fail "the relay did not come back with its clients"
ok "ZALO_HOST unset stops the relay and takes its routes away; set again, it comes back with its clients"

git -C "$checkout" commit --quiet --allow-empty -m "release hosted-v0.0.2"
git -C "$checkout" tag hosted-v0.0.2
git -C "$checkout" push --quiet origin HEAD:refs/heads/main hosted-v0.0.2
with_standin_ca hosted-v0.0.2 || fail "setup: the second release's image could not be made"
hostcmd release hosted-v0.0.2 || fail "releasing hosted-v0.0.2 failed"
[[ "$(docker inspect -f '{{.Config.Image}}' "$relay")" == *:hosted-v0.0.2 ]] && [ "$(cat "$state/zalo/release")" = hosted-v0.0.2 ] \
  || fail "the relay is not on hosted-v0.0.2"
# A customer of its own: a person has answered the first one, so the assistant leaves that conversation to them.
[ "$(bot_says e2e-zalo-user-2 bm-e2e-2 'Hello, what are your opening hours?')" = 200 ] || fail "Zalo's bot event was refused after the release"
until_sent bot e2e-zalo-user-2 ALPHA-FACT || fail "after the release, alpha's answer did not reach Zalo: $(zalo_sent bot e2e-zalo-user-2)"
ok "a release moves the relay to its image; its clients and their Zalo tokens are kept"

# --- removal, and a Chatwoot restore ---------------------------------------------------------------
echo "--- a client removed, then Chatwoot restored"
hostcmd remove e2ebravo --yes >/dev/null || fail "removing bravo failed"
says '  e2ebravo: oa, paused' || fail "bravo is not paused in the relay"
ok "a client removed from the host is paused in the relay"

hostcmd backup chatwoot >/dev/null || fail "the Chatwoot backup failed"
hostcmd restore chatwoot latest --yes >/dev/null || fail "the Chatwoot restore failed"
! running && [ -f "$state/zalo/held" ] && [ "$(outcome)" = held ] || fail "the relay was not held by the Chatwoot restore"
[ "$(status "$zalo_host" /zalo/oa/callback)" = 404 ] || fail "Zalo's routes are served while the relay is held"
hostcmd run || fail "the run after the restore failed"
! running || fail "a run started the held relay"
hostcmd zalo reset --yes >/dev/null || fail "zalo reset failed"
{ running && says '^  health:   ok (0 clients'; } || fail "the reset relay is not running empty"
hostcmd zalo add e2ealpha bot >/dev/null 2>&1 || fail "alpha could not join again after the reset"
says '  e2ealpha: bot, active' || fail "alpha did not join again"
ok "a Chatwoot restore holds the relay stopped until zalo reset; then each client joins again"

summary
