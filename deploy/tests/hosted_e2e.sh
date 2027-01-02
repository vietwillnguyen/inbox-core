#!/usr/bin/env bash
# The multi-client host, end to end on Docker: one shared Chatwoot with its proxy
# and, per client, an inbox-core service of its own, added and removed on a
# running stack (docs/hosted.md). Real containers, real routes, real Chatwoot
# accounts; the client list is a local git repository of made-up organisations,
# the parameters a folder of files, and the release an image tagged by hand.
# No cloud, no tunnel, no provider: nothing leaves this machine. The shared gateway
# runs, answering from its stand-in route (deploy/tests/hosted_gateway_test.sh covers it).
# The backups, checks and alerts have their own script, hosted_ops_e2e.sh.
#
#   ./deploy/tests/hosted_e2e.sh
#
# Needs Docker with the chatwoot/chatwoot:v4.20.3-ce, pgvector/pgvector:pg16,
# redis:7-alpine, traefik:v3.6.2 and busybox:1.37 images (it pulls them if
# missing), the inbox-core image named by HOSTED_E2E_IMAGE (default
# inboxcore/inbox-core:demo, built by deploy/chatwoot/Dockerfile), git, curl,
# python3 and flock. Everything it starts is named ic-e2e* and removed at the
# end, whatever happens. About 3 GB of memory and 6 minutes.
E2E_CLIENT_SPECS=("e2ealpha:Alpine Hiking Club:ALPHA-FACT" "e2ebravo:Bravo Bike Hire:BRAVO-FACT" "e2echarlie:Charlie Choir:CHARLIE-FACT")
# shellcheck source=deploy/tests/hosted_e2e_lib.sh
. "$(dirname "$0")/hosted_e2e_lib.sh"
# The agent's check after each change is exercised by hosted_ops_e2e.sh; it is off here so it
# does not run beside this script's own probes.
echo "CHECK_AFTER_CHANGE=off" >> "$work/host.conf"
# bravo reads the conversation so far, so it also holds a history reader's token, whose
# account separation is checked below.
cd "$list"
printf '\n[history]\nturns = 6\n' >> clients/e2ebravo/client.toml
git commit --quiet -am "bravo reads the conversation so far"
git push --quiet "$work/list.git" main
cd "$src"

# --- the stack, and the first client ---------------------------------------------
put inbox-core/hosted/clients/e2ealpha/INBOX_CORE_MODEL_API_KEY sk-e2e-gateway-key-a-00000000000000
put inbox-core/hosted/clients/e2ebravo/INBOX_CORE_MODEL_API_KEY sk-e2e-gateway-key-b-00000000000000
echo "--- run: installs the stack, adds the listed clients that have their key"
hostcmd run || fail "the first run failed"
[ -f "$state/installation.done" ] || fail "the installation is not recorded"
ok "the first run installs the shared Chatwoot and adds the two clients that have a model key"

hostcmd install || fail "a second install failed"
ok "installing again, to apply installation changes, succeeds"

[ "$(status "$chat" /api)" = 200 ] || fail "Chatwoot does not answer through the proxy"
ok "Chatwoot answers at its own host name"
for name in e2ealpha e2ebravo; do
  [ "$(status "$name.$domain" /tab)" = 200 ] || fail "$name's tab does not answer"
  [ "$(status "$name.$domain" /healthz)" = 404 ] || fail "$name's /healthz is public"
  [ "$(status "$name.$domain" /chatwoot/webhook/x)" = 404 ] || fail "$name's webhook is public"
done
ok "each client's tab is its own host name; health and webhook are not public"

# Each client's knowledge sync reads its console's sources with the client's own read key, at the
# address status prints; no key, or another client's, is refused. The key goes in a header file,
# never on a command line.
read_key() { sed -n 's/^INBOX_CORE_SYNC_READ_KEY=//p' "$state/clients/$1/secrets.env"; }
sync_read() {
  printf 'Authorization: Bearer %s\n' "$2" > "$work/sync-header"
  curl -s -o "$work/sync-body" -m 10 -w '%{http_code}' -H "Host: $1.$domain" -H @"$work/sync-header" \
    "http://127.0.0.1:$port/tab/sync/knowledge-sources"
}
for name in e2ealpha e2ebravo; do
  key=$(read_key "$name")
  [ "${#key}" -ge 32 ] || fail "$name has no read key of at least 32 characters"
  [ "$(grep -c '^INBOX_CORE_SYNC_READ_KEY=' "$state/clients/$name/secrets.env")" = 1 ] || fail "$name has more than one read key"
  grep -qxF "INBOX_CORE_SYNC_READ_KEY=$key" "$state/clients/$name/service.env" || fail "$name's service is not given its read key"
  [ "$(sync_read "$name" "$key")" = 200 ] || fail "$name's sync cannot read its sources with its key: $(cat "$work/sync-body")"
  python3 -I -c 'import json, sys; body = json.load(open(sys.argv[1])); assert isinstance(body["version"], int) and isinstance(body["sources"], list), body' \
    "$work/sync-body" || fail "$name's sources are not the running version's list"
  [ "$(sync_read "$name" not-the-read-key-of-this-client-at-all)" = 401 ] || fail "$name answers a wrong read key"
  [ "$(sync_read "$name" "")" = 401 ] || fail "$name answers no read key"
  listed=$(hostcmd status "$name")
  grep -qxF "  sync url: http://$name.$domain/tab/sync/knowledge-sources (the variable KNOWLEDGE_SYNC_SOURCES_URL of the repository that syncs its knowledge)" <<<"$listed" \
    || fail "status $name does not print the address to set: $listed"
  grep -qxF "  sync key: INBOX_CORE_SYNC_READ_KEY in $state/clients/$name/secrets.env (that repository's secret KNOWLEDGE_SYNC_READ_KEY)" <<<"$listed" \
    || fail "status $name does not say where the read key is: $listed"
  grep -qF "$key" <<<"$listed" && fail "status $name prints the read key"
done
[ "$(read_key e2ealpha)" != "$(read_key e2ebravo)" ] || fail "two clients share a read key"
[ "$(sync_read e2ebravo "$(read_key e2ealpha)")" = 401 ] || fail "alpha's read key reads bravo's sources"
ok "each client's sync reads its own console's sources with its own read key, which status names but never prints"

# The client whose commit has golden.toml has it mounted and named, and its service imported it at
# start; a client without one has neither and starts with no tests.
grep -qx 'INBOX_CORE_GOLDEN=/config/golden.toml' "$state/clients/e2ealpha/service.env" \
  || fail "alpha's service is not told of its test file"
grep -q INBOX_CORE_GOLDEN "$state/clients/e2ebravo/service.env" && fail "bravo, with no test file, is told of one"
golden_cases() {
  docker exec "ic-$1" /app/.venv/bin/python -c '
import json, sqlite3
rows = sqlite3.connect("/data/inbox-core.db").execute("select cases from inbox_settings_golden").fetchall()
print(sum(len(json.loads(row[0])) for row in rows if row[0]))'
}
[ "$(golden_cases e2ealpha)" = 1 ] || fail "alpha's service did not import its test file: $(golden_cases e2ealpha)"
[ "$(golden_cases e2ebravo)" = 0 ] || fail "bravo's service holds tests it was never given"
ok "a client whose commit has golden.toml has it imported by its service; a client without one has no tests"
[ ! -e "$state/clients/e2echarlie/enrolled" ] || fail "a client without its model key was added"
grep -q waiting "$state/clients/e2echarlie/outcome" || fail "the waiting client has no outcome"
ok "a client whose model key is not set yet waits, and nothing is made for it"

# Each client's own model group and gateway key, on the one shared gateway.
for name in e2ealpha e2ebravo; do
  models=$(hostcmd reload-models "$name") || fail "reload-models $name failed"
  [[ "$models" == *"assistant-$name: stand-in"* && "$models" == *"the gateway serves, first route first:"* ]] \
    || fail "reload-models $name: $models"
  [ "$(docker exec "ic-$name" /app/.venv/bin/python -c 'import os; print(os.environ["INBOX_CORE_MODEL"])')" = "litellm_proxy/assistant-$name" ] \
    || fail "$name's service does not ask for its own model group"
done
[ -n "$(docker compose -p "$project" ps -q --status running spend-watch)" ] || fail "the spend watch is not running"
grep -q 'Model spend' <<<"$(hostcmd spend e2ealpha)" || fail "spend e2ealpha prints no report"
ok "each client asks for its own model group on the shared gateway, reload-models lists it, and the spend report reads"

# A key change is applied at run time: only that client's service restarts, never the
# gateway; the old key stops working, the new one answers, and another client's key
# cannot reach this client's group.
gw_status() {
  docker compose -p "$project" exec -T -e K="$1" -e G="$2" litellm python -c '
import json, os, urllib.error, urllib.request
body = {"model": os.environ["G"], "messages": [{"role": "user", "content": "ping"}], "max_tokens": 4}
req = urllib.request.Request("http://127.0.0.1:4000/v1/chat/completions", json.dumps(body).encode(),
    {"Authorization": "Bearer " + os.environ["K"], "Content-Type": "application/json"})
try:
    print(urllib.request.urlopen(req, timeout=60).status)
except urllib.error.HTTPError as error:
    print(error.code)
'
}
gateway_started=$(docker inspect -f '{{.State.StartedAt}}' "$project-litellm-1")
alpha_started=$(started e2ealpha)
bravo_started=$(started e2ebravo)
[ "$(gw_status sk-e2e-gateway-key-b-00000000000000 assistant-e2ebravo)" = 200 ] || fail "bravo's key does not answer on its group"
[ "$(gw_status sk-e2e-gateway-key-b-00000000000000 assistant-e2ealpha)" != 200 ] || fail "bravo's key reached alpha's group"
put inbox-core/hosted/clients/e2ebravo/INBOX_CORE_MODEL_API_KEY sk-e2e-gateway-key-b-11111111111111
hostcmd reload-models e2ebravo >/dev/null || fail "reload-models with a new key failed"
[ "$(gw_status sk-e2e-gateway-key-b-11111111111111 assistant-e2ebravo)" = 200 ] || fail "bravo's new key does not answer"
[ "$(gw_status sk-e2e-gateway-key-b-00000000000000 assistant-e2ebravo)" != 200 ] || fail "bravo's old key still answers"
[ "$(docker inspect -f '{{.State.StartedAt}}' "$project-litellm-1")" = "$gateway_started" ] || fail "the gateway restarted for a key change"
[ "$(started e2ealpha)" = "$alpha_started" ] || fail "alpha's service restarted for bravo's key change"
[ "$(started e2ebravo)" != "$bravo_started" ] || fail "bravo's service did not take its new key"
ok "a client's key change is applied at run time: the gateway and the other clients never restart, the old key stops working"

# A change the host refuses (a route live bots may not use) leaves the gateway as it was.
put inbox-core/hosted/host/STAND_IN_ROUTES off
hostcmd reload-models e2ebravo >/dev/null 2>&1 && fail "reload-models accepted a route live bots may not use"
[ "$(gw_status sk-e2e-gateway-key-b-11111111111111 assistant-e2ebravo)" = 200 ] || fail "a refused change broke bravo's routes"
put inbox-core/hosted/host/STAND_IN_ROUTES on
ok "a refused change leaves the client's routes and key as they were"

# Each client has its own Chatwoot account and administrator; the token its jobs
# use is its administrator's, never the installation's.
token() { sed -n "s/^$2=//p" "$state/clients/$1/tokens.env"; }
account() { token "$1" CHATWOOT_ACCOUNT_ID; }
api() { curl -s -m 20 -H "Host: $chat" -H "api_access_token: $2" "http://127.0.0.1:$port$3"; }
rails() { docker compose -p "$project" exec -T rails bundle exec rails runner "$1" 2>/dev/null | tail -n 1; }
a_account=$(account e2ealpha); b_account=$(account e2ebravo)
[ -n "$a_account" ] && [ -n "$b_account" ] && [ "$a_account" != "$b_account" ] || fail "the clients do not have accounts of their own"
a_profile=$(api e2ealpha "$(token e2ealpha CHATWOOT_ADMIN_TOKEN)" /api/v1/profile)
grep -q '"email":"admin@e2ealpha.example.com"' <<<"$a_profile" || fail "alpha's admin token is not its administrator's: $a_profile"
! grep -q 'SuperAdmin' <<<"$a_profile" || fail "alpha's administrator is a super admin"
ok "each client has its own account, and its token belongs to its own administrator"
[ "$(rails "puts InstallationConfig.find_by(name: 'ENABLE_ACCOUNT_SIGNUP')&.value.to_s")" = false ] || fail "sign-up is not off"
[ "$(rails "puts AccountUser.where(user_id: SuperAdmin.find_by(email: 'owner@example.com').id).count")" = 0 ] || fail "the super admin is in an account"
[ "$(rails "puts Account.count")" = 2 ] || fail "the installation does not have exactly the two clients' accounts"
for pair in "e2ealpha:$a_account" "e2ebravo:$b_account"; do
  [[ "$(rails "puts AgentBot.where(account_id: ${pair#*:}).map(&:outgoing_url).join(',')")" == http://ic-${pair%%:*}:8000/chatwoot/webhook/* ]] \
    || fail "${pair%%:*}'s bot does not point at its own service"
done
ok "sign-up is off, the super admin is in no account, and each bot points at its own service"
# Account separation: every Chatwoot token a client holds is refused on the other client's
# account for each call it may make on its own: its administrator's, its bot's, bravo's history
# reader's, and a person's, an agent made up here in alpha. Each refusal is paired with the same
# call answered on the token's own account, so an outage cannot pass for a refusal.
visitor() {  # ACCOUNT INBOX: a made-up visitor's conversation there; prints "CONTACT DISPLAY_ID"
  rails "a = Account.find($1); i = a.inboxes.find($2); c = a.contacts.create!(name: 'Separation Visitor'); ci = ContactInbox.create!(contact: c, inbox: i, source_id: SecureRandom.uuid); v = a.conversations.create!(inbox: i, contact: c, contact_inbox: ci); puts [c.id, v.display_id].join(' ')"
}
# call TOKEN METHOD PATH: the status of one call to Chatwoot's API; a POST writes a private note.
call() {
  local data=()
  [ "$2" = GET ] || data=(-H 'Content-Type: application/json' --data '{"content": "e2e-separation", "private": true}')
  printf 'api_access_token: %s\n' "$1" > "$work/call-header"
  curl -s -o "$work/call-body" -m 20 -w '%{http_code}' -X "$2" -H "Host: $chat" -H @"$work/call-header" \
    "${data[@]}" "http://127.0.0.1:$port$3"
}
# The calls each kind of token may make on an account (ACCOUNT CONTACT DISPLAY_ID): a person's
# (user), and a bot's, which Chatwoot lets read a conversation and write in it only.
user_calls() {
  printf '%s\n' "GET /api/v1/accounts/$1/conversations" "GET /api/v1/accounts/$1/conversations/$3" \
    "GET /api/v1/accounts/$1/contacts" "GET /api/v1/accounts/$1/contacts/$2" \
    "GET /api/v1/accounts/$1/inboxes" "POST /api/v1/accounts/$1/conversations/$3/messages"
}
bot_calls() {
  printf '%s\n' "GET /api/v1/accounts/$1/conversations/$3" "POST /api/v1/accounts/$1/conversations/$3/messages"
}
# separate WHO TOKEN KIND OWN_ACCOUNT OWN_CONTACT OWN_DISPLAY_ID OTHER_ACCOUNT OTHER_CONTACT OTHER_DISPLAY_ID
separate() {
  local method path code
  while read -r method path; do
    code=$(call "$2" "$method" "$path")
    [ "$code" = 200 ] || fail "$1: $method $path on its own account answered $code: $(cat "$work/call-body")"
  done < <("$3_calls" "$4" "$5" "$6")
  while read -r method path; do
    code=$(call "$2" "$method" "$path")
    [ "$code" = 401 ] || [ "$code" = 403 ] || fail "$1 reached the other client's account: $method $path answered $code"
  done < <("$3_calls" "$7" "$8" "$9")
  if [ "$3" = user ]; then
    # Contact ids are the installation's, not the account's: the other's, asked through its own account.
    code=$(call "$2" GET "/api/v1/accounts/$4/contacts/$8")
    [ "$code" = 404 ] || fail "$1 read the other client's contact through its own account ($code)"
  fi
}
a_inbox=$(token e2ealpha CHATWOOT_INBOX_ID); b_inbox=$(token e2ebravo CHATWOOT_INBOX_ID)
read -r a_contact a_display <<<"$(visitor "$a_account" "$a_inbox")"
read -r b_contact b_display <<<"$(visitor "$b_account" "$b_inbox")"
[ -n "${a_display:-}" ] && [ -n "${b_display:-}" ] || fail "could not make the made-up visitors"
a_agent=$(rails "u = User.new(name: 'Alpha Agent', email: 'separation-agent@e2ealpha.example.com', password: 'Aa1!made-up-pass'); u.skip_confirmation!; u.save!; AccountUser.create!(account_id: $a_account, user_id: u.id, role: :agent); InboxMember.create!(user: u, inbox_id: $a_inbox); puts u.reload.access_token.token")
b_history=$(token e2ebravo CHATWOOT_HISTORY_TOKEN)
[ -n "$a_agent" ] && [ -n "$b_history" ] || fail "alpha's made-up agent or bravo's history reader has no token"
alpha=("$a_account" "$a_contact" "$a_display"); bravo=("$b_account" "$b_contact" "$b_display")
separate "alpha's administrator" "$(token e2ealpha CHATWOOT_ADMIN_TOKEN)" user "${alpha[@]}" "${bravo[@]}"
separate "alpha's bot" "$(token e2ealpha CHATWOOT_BOT_TOKEN)" bot "${alpha[@]}" "${bravo[@]}"
separate "alpha's agent" "$a_agent" user "${alpha[@]}" "${bravo[@]}"
separate "bravo's administrator" "$(token e2ebravo CHATWOOT_ADMIN_TOKEN)" user "${bravo[@]}" "${alpha[@]}"
separate "bravo's bot" "$(token e2ebravo CHATWOOT_BOT_TOKEN)" bot "${bravo[@]}" "${alpha[@]}"
separate "bravo's history reader" "$b_history" user "${bravo[@]}" "${alpha[@]}"
# Each token wrote one note in its own account's conversation, and none in the other's.
[ "$(rails "puts [Conversation.find_by(account_id: $a_account, display_id: $a_display), Conversation.find_by(account_id: $b_account, display_id: $b_display)].map { |v| v.messages.where(content: 'e2e-separation').count }.join(' ')")" = "3 3" ] \
  || fail "a refused call wrote into the other client's conversation"
rails "Contact.where(name: 'Separation Visitor').find_each { |c| c.conversations.destroy_all; c.destroy! }; u = User.find_by!(email: 'separation-agent@e2ealpha.example.com'); u.access_token&.destroy!; AccountUser.where(user: u).destroy_all; u.inbox_members.destroy_all; u.destroy!" > /dev/null
ok "every Chatwoot token a client holds is refused on another client's account, and answered on its own"

# Each client's retention job trims its own audit file, for its own period.
grep -qx 'AUDIT_DAYS=90' "$state/clients/e2ebravo/retention.env" || fail "bravo's retention job does not keep its audit period"
grep -qx 'AUDIT_DAYS=400' "$state/clients/e2ealpha/retention.env" || fail "alpha's retention job does not keep the default audit period"
# Two made-up records in bravo's audit file, one past its 90 days and one inside them.
old_at=$(date -u -d '120 days ago' +%Y-%m-%dT%H:%M:%S+00:00)
new_at=$(date -u -d '10 days ago' +%Y-%m-%dT%H:%M:%S+00:00)
docker exec -e OLD="$old_at" -e NEW="$new_at" ic-e2ebravo-retention sh -c \
  'mkdir -p /data/audit && printf "{\"at\": \"%s\", \"message_id\": \"e2e-audit-old\"}\n{\"at\": \"%s\", \"message_id\": \"e2e-audit-new\"}\n" "$OLD" "$NEW" >> /data/audit/audit.jsonl'
out=$(docker exec ic-e2ebravo-retention sh -c '/app/.venv/bin/python -m inbox_core.chatwoot trim-audit --days "$AUDIT_DAYS"') \
  || fail "bravo's retention job cannot trim its audit file: $out"
grep -q '"records_removed": 1' <<<"$out" || fail "bravo's retention job did not remove the one record past 90 days: $out"
audit_ids=$(docker exec ic-e2ebravo-retention sh -c 'grep -o "e2e-audit-[a-z]*" /data/audit/audit.jsonl || true')
[ "$audit_ids" = e2e-audit-new ] || fail "bravo's audit file keeps the wrong records: $audit_ids"
docker exec ic-e2ealpha-retention sh -c '[ ! -f /data/audit/audit.jsonl ] || ! grep -q e2e-audit- /data/audit/audit.jsonl' \
  || fail "bravo's made-up records are in alpha's audit file"
docker exec ic-e2ebravo-retention sh -c 'grep -v e2e-audit-new /data/audit/audit.jsonl > /tmp/audit.jsonl; cat /tmp/audit.jsonl > /data/audit/audit.jsonl; rm /tmp/audit.jsonl'
ok "each client's retention job trims its own audit records, for the client's own period"

# One command erases a made-up visitor from one client's account, and never from another's.
made=$(rails "a = Account.find($b_account); i = a.inboxes.first; c = a.contacts.create!(name: 'Erase Visitor'); ci = ContactInbox.create!(contact: c, inbox: i, source_id: SecureRandom.uuid); v = a.conversations.create!(inbox: i, contact: c, contact_inbox: ci); puts [c.id, v.display_id].join(' ')")
read -r erase_contact erase_conversation <<<"$made"
[ -n "${erase_conversation:-}" ] || fail "could not make bravo's made-up visitor: $made"
if out=$(hostcmd erase e2ealpha "$erase_contact" 2>&1); then fail "alpha's erase found bravo's contact: $out"; fi
grep -q 'nothing found in Chatwoot or in the store' <<<"$out" || fail "alpha's erase of bravo's contact said: $out"
[ "$(rails "puts Contact.where(id: $erase_contact).count")" = 1 ] || fail "alpha's erase removed bravo's contact"
out=$(hostcmd erase e2ebravo "$erase_contact") || fail "bravo's erase failed: $out"
grep -q '"conversations_deleted": 1' <<<"$out" || fail "bravo's erase did not delete the conversation: $out"
grep -q '"contact_deleted": true' <<<"$out" || fail "bravo's erase did not delete the contact: $out"
for _ in $(seq 30); do [ "$(rails "puts Contact.where(id: $erase_contact).count")" = 0 ] && break; sleep 2; done
[ "$(rails "puts Contact.where(id: $erase_contact).count")" = 0 ] || fail "bravo's visitor is still a contact"
[ "$(rails "puts Conversation.where(account_id: $b_account, display_id: $erase_conversation).count")" = 0 ] \
  || fail "bravo's visitor's conversation is still there"
ok "one command erases a person from its own client's account, and another client's command finds nothing"

# A Gmail inbox's sign-in tokens, made up, as Chatwoot's Google sign-in leaves them: the shared
# Chatwoot stores them encrypted (deploy/chatwoot/email_tokens.rb), and its jobs read them back.
gmail=$(rails "puts Channel::Email.create!(account_id: $b_account, email: 'tokens@e2ebravo.example.com', provider: 'google', provider_config: { access_token: 'made-up-access-e2e', refresh_token: 'made-up-refresh-e2e' }).id")
[[ "$gmail" =~ ^[0-9]+$ ]] || fail "could not make bravo's made-up Gmail inbox: $gmail"
# Read as text under another name, so Rails does not decrypt it as the model's column.
stored=$(rails "puts Channel::Email.where(id: $gmail).pick(Arel.sql('provider_config::text AS stored_text'))")
if grep -q 'made-up-' <<<"$stored"; then fail "the Gmail inbox's tokens are stored in plain text"; fi
grep -q '"p"' <<<"$stored" || fail "the Gmail inbox's tokens are not Active Record's encrypted message: $stored"
[ "$(docker compose -p "$project" exec -T sidekiq bundle exec rails runner "puts Channel::Email.find($gmail).provider_config['refresh_token']" 2>/dev/null | tail -n 1)" = made-up-refresh-e2e ] \
  || fail "Chatwoot's jobs cannot read the Gmail inbox's tokens"
rails "Channel::Email.find($gmail).destroy!" > /dev/null
ok "a Gmail inbox's sign-in tokens are stored encrypted, and Chatwoot's jobs read them"

# The Settings entry (seed_common.rb, DashboardEntry): one script holding each account's console address.
entries() {
  rails "puts JSON.parse(InstallationConfig.find_by(name: 'DASHBOARD_SCRIPTS').value[%r{/\*inbox-core-entries\*/(.*?)/\*end}m, 1]).sort.map { |k, v| k + '=' + v }.join(' ')"
}
[ "$(entries)" = "$a_account=http://e2ealpha.$domain/tab?console=1 $b_account=http://e2ebravo.$domain/tab?console=1" ] \
  || fail "Chatwoot's DASHBOARD_SCRIPTS does not hold each client's own console address: $(entries)"
ok "the installation's dashboard script holds each client's own console address, and no other"
# The sidebar is Chatwoot's, not ours: a real browser reads the entry and its frame, after each Chatwoot upgrade.
if python3 -c 'import playwright.sync_api' 2>/dev/null; then
  CHATWOOT_PASSWORD=$(sed -n "s/^ACCOUNT_ADMIN_PASSWORD=//p" "$state/clients/e2ealpha/people.env") \
    CHATWOOT_ADMIN_TOKEN=$(token e2ealpha CHATWOOT_ADMIN_TOKEN) CHATWOOT_AGENT_TOKEN=$(token e2ealpha CHATWOOT_AGENT_TOKEN) \
    python3 -m tests.browser_entry \
    --chatwoot "http://$chat" --email admin@e2ealpha.example.com --account "$a_account" \
    --console-origin "http://e2ealpha.$domain" --map "$chat=127.0.0.1:$port" --map "e2ealpha.$domain=127.0.0.1:$port" \
    || fail "the browser check of the Settings entry failed"
  ok "a browser finds the inbox-core entry after Agent bots, its frame and the way back"
else
  echo "skip: no Playwright for python3 (see tests/browser_entry.py): the Settings entry was not checked in a browser"
fi

cp "$state/clients/e2ebravo/tokens.env" "$work/bravo-tokens.before"
hostcmd seed e2ebravo || fail "seed failed"
cmp -s "$work/bravo-tokens.before" "$state/clients/e2ebravo/tokens.env" || fail "a second seed changed the client's tokens"
ok "the account seed run again keeps the client's tokens"
rails "Inbox.create!(account: Account.find($b_account), name: 'Later channel', channel: Channel::Api.create!(account: Account.find($b_account)))" >/dev/null
[ "$(rails "puts AgentBotInbox.joins(:inbox).where(inboxes: {name: 'Later channel'}).count")" = 0 ] || fail "the bot was in the new inbox before the seed"
hostcmd seed e2ebravo || fail "seed failed"
[ "$(rails "puts AgentBotInbox.joins(:inbox).where(inboxes: {name: 'Later channel'}).count")" = 1 ] || fail "an inbox connected after the add did not get the bot"
ok "an inbox connected after the client was added gets the bot when its seed is run again"

# --- a client added on the running stack, another removed, the rest keep answering
echo "--- bravo answers while charlie is added and alpha is removed"
put inbox-core/hosted/clients/e2echarlie/INBOX_CORE_MODEL_API_KEY sk-e2e-gateway-key-c-00000000000000
probe=$work/probe.log
( while :; do printf '%s ' "$(status "e2ebravo.$domain" /tab)" >> "$probe"; sleep 0.2; done ) &
prober=$!
hostcmd run || fail "the run adding charlie failed"
[ "$(status "e2echarlie.$domain" /tab)" = 200 ] || fail "charlie's tab does not answer"
ok "a client added on the running stack answers on its own host name"
hostcmd remove e2ealpha --yes || fail "removing alpha failed"
sleep 1
kill "$prober"; prober=
[ "$(status "e2ealpha.$domain" /tab)" != 200 ] || fail "alpha still answers after its removal"
[ -z "$(docker ps -aq --filter name=ic-e2ealpha)" ] || fail "alpha's containers are still there"
[ -z "$(docker volume ls -q --filter name=ic-e2ealpha)" ] || fail "alpha's volume is still there"
# Chatwoot deletes an account's records in background jobs: allow them a minute.
for _ in $(seq 30); do [ "$(rails "puts Account.exists?($a_account)")" = false ] && break; sleep 2; done
[ "$(rails "puts Account.exists?($a_account)")" = false ] || fail "alpha's Chatwoot account is still in the database"
[ "$(rails "puts User.exists?(email: 'admin@e2ealpha.example.com')")" = false ] || fail "alpha's administrator is still in the database"
[ "$(rails "puts Account.exists?($b_account)")" = true ] || fail "bravo's account went with alpha's"
[ "$(rails "puts SuperAdmin.exists?(email: 'owner@example.com')")" = true ] || fail "the installation's super admin went with alpha's account"
[ -f "$state/clients/e2ealpha/removed" ] || fail "no removed marker"
ok "a removed client's service, volume, route and Chatwoot account are gone"
c_account=$(account e2echarlie)
[ "$(entries)" = "$b_account=http://e2ebravo.$domain/tab?console=1 $c_account=http://e2echarlie.$domain/tab?console=1" ] \
  || fail "a removed client's console address is still in the dashboard script, or another's is gone: $(entries)"
ok "a removed client's entry is out of the dashboard script, and the clients that stayed keep theirs"
codes=$(tr ' ' '\n' < "$probe" | sort | uniq -c | tr '\n' ' ')
[ "$(tr ' ' '\n' < "$probe" | grep -v '^$' | grep -cv '^200$' || true)" = 0 ] || fail "bravo stopped answering during the change: $codes"
[ "$(tr ' ' '\n' < "$probe" | grep -c '^200$')" -ge 10 ] || fail "bravo was not probed often enough"
ok "the client that stayed answered every probe while another was added and one removed ($(grep -o 200 "$probe" | wc -l) probes)"
b_profile=$(api e2ebravo "$(token e2ebravo CHATWOOT_ADMIN_TOKEN)" /api/v1/profile)
grep -q '"email":"admin@e2ebravo.example.com"' <<<"$b_profile" || fail "bravo's administrator no longer works"
ok "the other clients' Chatwoot accounts are untouched by a removal"

# --- pause and resume --------------------------------------------------------------
# A parameter ahead of the gateway (a rotation not yet applied) never reaches the service.
put inbox-core/hosted/clients/e2ebravo/INBOX_CORE_MODEL_API_KEY sk-e2e-gateway-key-b-22222222222222
hostcmd pause e2ebravo || fail "pause failed"
[ "$(status "e2ebravo.$domain" /tab)" != 200 ] || fail "a paused client still answers"
[ "$(status "e2echarlie.$domain" /tab)" = 200 ] || fail "pausing one client stopped another"
# A secrets file made before the read key existed gets one when the service is next given its settings.
sed -i '/^INBOX_CORE_SYNC_READ_KEY=/d' "$state/clients/e2ebravo/secrets.env"
hostcmd resume e2ebravo || fail "resume failed"
[ "$(grep -c '^INBOX_CORE_SYNC_READ_KEY=' "$state/clients/e2ebravo/secrets.env")" = 1 ] || fail "resume did not add one read key"
[ "$(stat -c %a "$state/clients/e2ebravo/secrets.env")" = 600 ] || fail "bravo's secrets file is readable by others"
grep -q '^INBOX_CORE_MODEL_API_KEY=sk-e2e-gateway-key-b-11111111111111$' "$state/clients/e2ebravo/service.env" \
  || fail "a resume put a key the gateway does not hold on the service"
put inbox-core/hosted/clients/e2ebravo/INBOX_CORE_MODEL_API_KEY sk-e2e-gateway-key-b-11111111111111
[ "$(status "e2ebravo.$domain" /tab)" = 200 ] || fail "a resumed client does not answer"
ok "a client paused stops answering, the others do not notice, and resume brings it back through the gate"
[ "$(sync_read e2ebravo "$(read_key e2ebravo)")" = 200 ] || fail "bravo's added read key does not read its sources"
ok "a client whose secrets predate the read key gets one at its next start, and its sync reads with it"

# --- a change that fails its gate puts the client back, alone ----------------------
hostcmd set-mode e2ebravo auto --channel email || fail "set-mode failed"
docker exec ic-e2ebravo /app/.venv/bin/python -c 'import os,sys; sys.exit(0 if "email=auto" in os.environ.get("INBOX_CORE_MODE_CHANNELS","") else 1)' \
  || fail "the mode did not reach the service"
ok "a mode change reaches only that client's service"

# --- releases, client by client ----------------------------------------------------
# hosted-v0.0.2 is the same image, hosted-v0.0.3 an image that never serves.
tag_release() {
  git -C "$checkout" commit --quiet --allow-empty -m "release $1"
  git -C "$checkout" tag "$1"
  git -C "$checkout" push --quiet origin HEAD:refs/heads/main "$1"
}
tag_release hosted-v0.0.2
docker tag "$base_image" "${image_repo}:hosted-v0.0.2"
tag_release hosted-v0.0.3
docker tag busybox:1.37 "${image_repo}:hosted-v0.0.3"

hostcmd release hosted-v0.0.2 || fail "releasing hosted-v0.0.2 failed"
for name in e2ebravo e2echarlie; do
  [ "$(cat "$state/clients/$name/release")" = hosted-v0.0.2 ] || fail "$name is not on hosted-v0.0.2"
done
ok "a release rolls out to every client, one at a time"

hostcmd release hosted-v0.0.3 --client e2ebravo && fail "a release that never serves was kept"
[ "$(cat "$state/clients/e2ebravo/release")" = hosted-v0.0.2 ] || fail "bravo is not back on hosted-v0.0.2"
[ "$(status "e2ebravo.$domain" /tab)" = 200 ] || fail "bravo does not answer after its failed release"
grep -qx hosted-v0.0.3 "$state/clients/e2ebravo/release-failed" || fail "the failed release is not recorded for bravo"
[[ "$(docker inspect -f '{{.Config.Image}}' ic-e2ebravo)" == *hosted-v0.0.2 ]] || fail "bravo's service is not on the old image"
[ "$(cat "$state/clients/e2echarlie/release")" = hosted-v0.0.2 ] && [ "$(status "e2echarlie.$domain" /tab)" = 200 ] || fail "charlie was touched by bravo's failed release"
[ "$(cat "$state/release")" = hosted-v0.0.2 ] || fail "a failed canary became the host's release"
[ "$(git -C "$checkout" describe --tags --exact-match)" = hosted-v0.0.2 ] || fail "the failed tag is still checked out"
ok "a release that fails its gate puts that client back on its image; the others are not touched"

# A run after the failed canary leaves the tag alone: the other clients are neither released nor restarted.
[ "$(cat "$state/held-release")" = hosted-v0.0.3 ] || fail "the failed canary is not held"
charlie_started=$(started e2echarlie)
hostcmd run || fail "a run after the failed canary failed"
[ "$(cat "$state/clients/e2echarlie/release")" = hosted-v0.0.2 ] || fail "run rolled the held tag out to charlie"
[ "$(started e2echarlie)" = "$charlie_started" ] || fail "run restarted charlie's service for the held tag"
grep -q "hosted-v0.0.3" <<<"$(hostcmd status)" || fail "status does not name the held release"
ok "a release that failed its canary is held: a later run leaves the other clients as they are"

hostcmd rollback e2ebravo || fail "rollback failed"
[ "$(cat "$state/clients/e2ebravo/release")" = hosted-v0.0.1 ] || fail "bravo is not on hosted-v0.0.1"
[ "$(cat "$state/clients/e2echarlie/release")" = hosted-v0.0.2 ] || fail "charlie went back with bravo"
[ "$(status "e2ebravo.$domain" /tab)" = 200 ] || fail "bravo does not answer after its rollback"
ok "a client is rolled back alone, to the release before"

# --- a client's files: followed, pinned, and a bad commit refused --------------------
cd "$list"
git checkout --quiet -b next
printf '## Opening hours\nCHARLIE-NEW: open at dawn.\n' > clients/e2echarlie/knowledge.md
git commit --quiet -am "charlie's new knowledge"
next=$(git rev-parse HEAD)
git checkout --quiet -b broken main
printf '[organisation\n' > clients/e2echarlie/client.toml
git commit --quiet -am "a client.toml that is not TOML"
broken=$(git rev-parse HEAD)
git checkout --quiet -b unusable main
# Passes the file check (a name and a category) but not the service's own: only the gate catches it.
printf '[organisation]\nname = "Charlie Choir"\n[[triage.categories]]\nname = "faq"\nauto_answer = true\n' > clients/e2echarlie/client.toml
git commit --quiet -am "a config the service cannot start with"
unusable=$(git rev-parse HEAD)
git push --quiet "$work/list.git" next broken unusable
cd "$src"

hostcmd follow-client e2echarlie next || fail "follow-client failed"
grep -q CHARLIE-NEW "$state/clients/e2echarlie/files/knowledge.md" || fail "charlie does not run the followed branch's files"
[ "$(cat "$state/clients/e2echarlie/applied-commit")" = "$next" ] || fail "the applied commit is not the branch's head"
grep -q BRAVO-FACT "$state/clients/e2ebravo/files/knowledge.md" || fail "bravo's files changed with charlie's"
next_time=$(date -u -d "@$(git -C "$work/list.git" show -s --format=%ct "$next")" +%Y-%m-%dT%H:%M:%SZ)
grep -qx "INBOX_CORE_KNOWLEDGE_CHANGED=$next_time" "$state/clients/e2echarlie/service.env" \
  || fail "charlie's service does not carry the followed commit's time $next_time"
ok "a client that follows a branch runs that branch's newest files; another client's files are its own"

hostcmd set-client e2echarlie "$broken" && fail "a client.toml that is not TOML was applied"
[ "$(cat "$state/clients/e2echarlie/applied-commit")" = "$next" ] || fail "a refused commit changed the applied files"
hostcmd set-client e2echarlie "$unusable" > "$work/unusable.out" 2>&1 && fail "a config the service cannot start with was kept"
grep -q "putting the client back as it was" "$work/unusable.out" || fail "the commit was refused before the gate, not by it"
[ "$(cat "$state/clients/e2echarlie/applied-commit")" = "$next" ] || fail "the failed commit changed the applied files"
grep -q CHARLIE-NEW "$state/clients/e2echarlie/files/knowledge.md" || fail "the files were not put back"
[ "$(status "e2echarlie.$domain" /tab)" = 200 ] || fail "charlie does not answer after its refused commits"
ok "a commit that is not usable, or fails the gate, leaves the client on its files and answering"

hostcmd set-client e2echarlie "$(git -C "$list" rev-parse main)" || fail "pinning charlie to main's commit failed"
grep -q CHARLIE-FACT "$state/clients/e2echarlie/files/knowledge.md" || fail "charlie is not on the pinned commit's files"
shown=$(hostcmd status e2echarlie)
grep -q "$(git -C "$list" rev-parse main)" <<<"$shown" || fail "status does not name the pinned commit"
ok "a client is pinned to a full commit, and status says which"

# --- the list is the source of truth: a client dropped from it is paused, never deleted
cd "$list"
git checkout --quiet main
git rm -rq clients/e2ebravo
git commit --quiet -m "bravo leaves the list"
git push --quiet "$work/list.git" main
cd "$src"
hostcmd run || fail "a run after bravo left the list failed"
[ "$(status "e2ebravo.$domain" /tab)" != 200 ] || fail "a client dropped from the list still answers"
[ -f "$state/clients/e2ebravo/paused" ] && [ -f "$state/clients/e2ebravo/enrolled" ] || fail "it was not paused, or its record is gone"
[ "$(status "e2echarlie.$domain" /tab)" = 200 ] || fail "charlie stopped answering"
ok "a client dropped from the list is paused with its data kept; the others go on"
cd "$list"
git revert --no-edit HEAD >/dev/null
git push --quiet "$work/list.git" main
cd "$src"
hostcmd run || fail "a run after bravo came back failed"
[ "$(status "e2ebravo.$domain" /tab)" = 200 ] || fail "a client back in the list does not answer again"
ok "a client back in the list is resumed through the gate"

# --- a copied hosting.toml never takes another client's account ---------------------
cd "$list"
mkdir clients/e2edelta
cp clients/e2echarlie/client.toml clients/e2echarlie/knowledge.md clients/e2edelta/
sed -e 's/admin@e2echarlie/admin@e2edelta/' -e "s/e2echarlie\\./e2edelta./" clients/e2echarlie/hosting.toml > clients/e2edelta/hosting.toml
git add clients/e2edelta
git commit --quiet -m "delta, copied from charlie"
git push --quiet "$work/list.git" main
cd "$src"
put inbox-core/hosted/clients/e2edelta/INBOX_CORE_MODEL_API_KEY sk-e2e-gateway-key-d-00000000000000
charlie_started=$(started e2echarlie)
bravo_started=$(started e2ebravo)
hostcmd run || fail "a run with a copied client failed"
[ "$(started e2echarlie)" = "$charlie_started" ] && [ "$(started e2ebravo)" = "$bravo_started" ] \
  || fail "a list commit about another client restarted a client"
[ ! -e "$state/clients/e2edelta/enrolled" ] || fail "a client with another's account name was added"
[ "$(rails "puts Account.where(name: 'Charlie Choir').count")" = 1 ] || fail "the copy made or took an account"
[ "$(status "e2echarlie.$domain" /tab)" = 200 ] || fail "charlie stopped answering"
ok "a client whose hosting.toml repeats another's account name is refused; the other client is untouched"

# --- a client's account renamed and its administrator replaced, in place -----------------
charlie_account=$(account e2echarlie)
cd "$list"
sed -i -e 's/account_name = "Charlie Choir"/account_name = "Charlie Chorale"/' -e 's/admin@e2echarlie/lead@e2echarlie/' clients/e2echarlie/hosting.toml
# The refused copy leaves the list, or it would be added under the name charlie gives up.
git rm -rq clients/e2edelta
git commit --quiet -am "charlie renames its account and changes its administrator; the copy is dropped"
git push --quiet "$work/list.git" main
cd "$src"
hostcmd run || fail "a run with charlie's renamed account failed"
[ "$(account e2echarlie)" = "$charlie_account" ] || fail "the rename made a second account for charlie"
[ "$(rails "puts Account.find($charlie_account).name")" = "Charlie Chorale" ] || fail "the account was not renamed"
[ "$(rails "puts Account.where(name: 'Charlie Choir').count")" = 0 ] || fail "an account is still named as before"
[ "$(rails "puts User.where(email: 'admin@e2echarlie.example.com').count")" = 0 ] || fail "the earlier administrator still has a sign-in"
[ "$(rails "puts AccountUser.where(account_id: $charlie_account).joins(:user).where(users: {email: 'lead@e2echarlie.example.com'}).count")" = 1 ] \
  || fail "the new administrator is not in the account"
[ "$(rails "puts Inbox.where(account_id: $charlie_account).where(channel_type: 'Channel::WebWidget').count")" = 1 ] || fail "the rename made a second website inbox"
[ "$(status "e2echarlie.$domain" /tab)" = 200 ] || fail "charlie stopped answering"
ok "a changed account name renames the account and a changed administrator replaces the earlier one"

# --- a paused client stays down when its files are set ----------------------------------
hostcmd pause e2echarlie || fail "pausing charlie failed"
hostcmd set-client e2echarlie "$(git -C "$list" rev-parse main)" && fail "set-client on a paused client was accepted"
[ "$(status "e2echarlie.$domain" /tab)" != 200 ] || fail "a paused client answers after set-client"
hostcmd resume e2echarlie || fail "resuming charlie failed"
ok "set-client on a paused client is refused and the client stays down until resumed"

# --- the seed makes the bot once; the step broker changes it after that ----------------------
# Each client's step broker (compose.client.yaml) holds its administrator's token. The seed, told
# it runs (BOT_STEP_BROKER), sets the bot's name and icon when it makes the bot and attaches it to
# an inbox the first time it sees the inbox, and never again. A client file that changes the
# agent's name or icon reaches the bot through the broker when the service imports it. Run from
# bravo's service container, which mounts the broker's socket.
bravo_bot=$(rails "puts AgentBot.where(account_id: $b_account).map { |b| [b.id, b.access_token.token].join(':') }.join(',')")
bot_commit() { # message, agent name, icon
  cd "$list"
  sed -i '/^\[agent\]/,$d' clients/e2ebravo/client.toml
  printf '\n[agent]\nname = "%s"\nicon = "%s"\n' "$2" "$3" >> clients/e2ebravo/client.toml
  git commit --quiet -am "$1"
  git push --quiet "$work/list.git" main
  cd "$src"
  hostcmd run || fail "a run after: $1 failed"
}
bot_name() { rails "puts AgentBot.where(account_id: $b_account).first.name"; }
bot_avatar() { rails "puts AgentBot.where(account_id: $b_account).first.avatar.attached?"; }
bot_count() { rails "puts AgentBot.where(account_id: $b_account).count"; }
driver() { docker exec ic-e2ebravo /app/.venv/bin/python /tmp/step_broker_real.py "$@" 2>&1; }
# A file change to the agent's name and icon reaches the bot (the avatar was absent before).
[ "$(bot_avatar)" = false ] || fail "the bot had an avatar before the test"
bot_commit "bravo names its agent and an icon in its file" "Bramble helper" heart
[ "$(bot_count)" = 1 ] || fail "the change made a second bot"
[ "$(bot_name)" = "Bramble helper" ] || fail "the file's agent name did not reach the bot: $(bot_name)"
[ "$(bot_avatar)" = true ] || fail "the file's agent icon did not reach the bot"
docker cp "$src/deploy/tests/step_broker_real.py" ic-e2ebravo:/tmp/step_broker_real.py
broker_out=$(driver exercise) || fail "the step broker against real Chatwoot: $broker_out"
exit_inbox=$(sed -n 's/^INBOX //p' <<<"$broker_out")
[ -n "$exit_inbox" ] || fail "the exercise named no inbox: $broker_out"
[ "$(bot_count)" = 1 ] || fail "the broker made a second bot"
[ "$(bot_name)" = "Thistle broker" ] || fail "the broker's rename did not reach the bot"
[ "$(rails "puts AgentBotInbox.where(inbox_id: $exit_inbox).count")" = 0 ] || fail "the bot is still attached to the inbox the broker detached it from"
out=$(driver icon none) || fail "removing the icon: $out"
[ "$(bot_avatar)" = false ] || fail "the broker did not remove the avatar"
out=$(driver icon leaf) || fail "uploading an icon: $out"
[ "$(bot_avatar)" = true ] || fail "the broker did not upload the avatar"
out=$(driver icon none) || fail "removing the icon again: $out"
[ "$(bot_avatar)" = false ] || fail "the broker did not remove the uploaded avatar"
# A seed run and a restart with the same settings keep what the broker set.
cd "$list"
printf '# a comment: the digest covers parsed settings, so this adds no version\n' >> clients/e2ebravo/client.toml
git commit --quiet -am "bravo's file changes elsewhere"
git push --quiet "$work/list.git" main
cd "$src"
hostcmd run || fail "a run after an unrelated file change failed"
[ "$(bot_count)" = 1 ] || fail "the seed made a second bot after the console's changes"
[ "$(bot_name)" = "Thistle broker" ] || fail "the seed put back the name the console changed"
[ "$(bot_avatar)" = false ] || fail "the seed put back an icon the console removed"
[ "$(rails "puts AgentBotInbox.where(inbox_id: $exit_inbox).count")" = 0 ] || fail "the seed attached the bot to an inbox the console turned it off for"
# A file that renames the agent again reaches the bot.
bot_commit "bravo names its agent again" "Fern helper" sun
[ "$(bot_name)" = "Fern helper" ] || fail "the file's new agent name did not reach the bot: $(bot_name)"
[ "$(bot_avatar)" = true ] || fail "the file's new agent icon did not reach the bot"
# The seed runs recreated the container, which lost the copied file.
docker cp "$src/deploy/tests/step_broker_real.py" ic-e2ebravo:/tmp/step_broker_real.py
out=$(driver attach "$exit_inbox") || fail "attaching the bot again failed: $out"
[ "$(rails "puts AgentBotInbox.where(inbox_id: $exit_inbox).count")" = 1 ] || fail "the bot is not attached after the broker attached it"
[ "$(rails "puts AgentBot.where(account_id: $b_account).map { |b| [b.id, b.access_token.token].join(':') }.join(',')")" = "$bravo_bot" ] || fail "the bot or its token changed"
ok "a client file's agent name and icon reach the one bot, the step broker renames, uploads and removes the icon of, detaches and attaches it, and a seed run keeps what the console changed"

# --- a refused change of administrator costs nobody their sign-in -------------------------
admin_id=$(rails "puts User.find_by(email: 'admin@e2ebravo.example.com').id")
bravo_started=$(started e2ebravo)
cd "$list"
sed -i -e 's/admin@e2ebravo/refused@e2ebravo/' -e 's/days = 14/days = 30/' clients/e2ebravo/hosting.toml
# Passes the file check; only the service's own start-up refuses it.
printf '[organisation]\nname = "Bravo Bike Hire"\n[[triage.categories]]\nname = "faq"\nauto_answer = true\n' > clients/e2ebravo/client.toml
git commit --quiet -am "bravo changes its administrator and retention with a config the service cannot start with"
git push --quiet "$work/list.git" main
cd "$src"
hostcmd run > "$work/refused.out" 2>&1 || true
grep -q "putting the client back as it was" "$work/refused.out" || fail "the change was not refused by the gate"
[ "$(rails "puts User.find_by(email: 'admin@e2ebravo.example.com')&.id")" = "$admin_id" ] || fail "the earlier administrator was deleted or recreated"
[ "$(rails "puts AccountUser.where(account_id: $b_account).joins(:user).where(users: {email: 'admin@e2ebravo.example.com'}).first.role")" = administrator ] \
  || fail "the earlier administrator is not the account's administrator"
[ "$(rails "puts User.where(email: 'refused@e2ebravo.example.com').count")" = 0 ] || fail "the refused administrator was left behind"
grep -qx 'RETENTION_DAYS=14' "$state/clients/e2ebravo/retention.env" || fail "the retention job keeps the refused change's days"
[ "$(status "e2ebravo.$domain" /tab)" = 200 ] || fail "bravo does not answer after the refused change"
[ "$(started e2ebravo)" != "$bravo_started" ] || fail "the gate never ran on the refused change"
cd "$list"
git revert --no-edit HEAD >/dev/null
git push --quiet "$work/list.git" main
cd "$src"
hostcmd run || fail "a run after the refused change was taken back failed"
ok "a refused change of administrator and retention leaves the account, the sign-in and the retention job as they were"

# --- a member already in the account becomes its administrator; the earlier one stays as hand-off ---
rails "u = User.new(name: 'Bravo Agent', email: 'agent@e2ebravo.example.com', password: 'Aa1!made-up-pass'); u.skip_confirmation!; u.save!; AccountUser.create!(account_id: $b_account, user_id: u.id, role: :agent)" >/dev/null
cd "$list"
sed -i -e 's|admin_email = "admin@e2ebravo.example.com"|admin_email = "agent@e2ebravo.example.com"\nhandoff_email = "admin@e2ebravo.example.com"|' clients/e2ebravo/hosting.toml
git commit --quiet -am "bravo's agent becomes its administrator; the earlier administrator takes the hand-offs"
git push --quiet "$work/list.git" main
cd "$src"
hostcmd run || fail "a run with an agent named as administrator failed"
[ "$(rails "puts AccountUser.where(account_id: $b_account).joins(:user).where(users: {email: 'agent@e2ebravo.example.com'}).first.role")" = administrator ] \
  || fail "the agent named as administrator is still an agent"
[ "$(rails "puts AccountUser.where(account_id: $b_account).joins(:user).where(users: {email: 'admin@e2ebravo.example.com'}).first&.role")" = agent ] \
  || fail "the earlier administrator, now the hand-off person, is not an agent of the account"
ok "a member named as administrator becomes it; the earlier administrator stays as an agent while they take the hand-offs"

# --- an administrator change beside an unknown hand-off person is refused whole ----------
cd "$list"
sed -i -e 's|admin_email = "agent@e2ebravo.example.com"|admin_email = "fresh@e2ebravo.example.com"|' -e 's|handoff_email = "admin@e2ebravo.example.com"|handoff_email = "nobody@e2ebravo.example.com"|' clients/e2ebravo/hosting.toml
git commit --quiet -am "bravo names a new administrator and a hand-off person who has no sign-in"
git push --quiet "$work/list.git" main
cd "$src"
hostcmd run > "$work/handoff.out" 2>&1 || true
grep -q "putting the client back as it was" "$work/handoff.out" || fail "the change never reached the gate path"
[ "$(rails "puts User.where(email: 'fresh@e2ebravo.example.com').count")" = 0 ] || fail "the administrator of a failed seed was left in Chatwoot"
[ "$(rails "puts AccountUser.where(account_id: $b_account).joins(:user).where(users: {email: 'agent@e2ebravo.example.com'}).first.role")" = administrator ] \
  || fail "the administrator before the failed change lost their role"
[ "$(status "e2ebravo.$domain" /tab)" = 200 ] || fail "bravo does not answer after the failed seed"
ok "a seed that fails after it made the new administrator takes that person out again"
cd "$list"
git revert --no-edit HEAD >/dev/null
git push --quiet "$work/list.git" main
cd "$src"
hostcmd run || fail "a run after the failed seed was taken back failed"

# --- a removal that could not be done is kept and finished by a later run ---------------------
rails "u = User.new(name: 'Stale Person', email: 'stale@e2ebravo.example.com', password: 'Aa1!made-up-pass'); u.skip_confirmation!; u.save!; AccountUser.create!(account_id: $b_account, user_id: u.id, role: :administrator)" >/dev/null
# What removals that kept failing leave, one line per person: the first two name people hosting.toml now keeps, the stale one is last.
printf '%s\n' 'agent@e2ebravo.example.com none' 'admin@e2ebravo.example.com none' 'stale@e2ebravo.example.com none' > "$state/clients/e2ebravo/admin-swap-pending"
hostcmd run || fail "a run with a pending removal failed"
[ "$(rails "puts User.where(email: 'stale@e2ebravo.example.com').count")" = 0 ] || fail "the pending removal was not finished"
[ "$(rails "puts AccountUser.where(account_id: $b_account).joins(:user).where(users: {email: 'agent@e2ebravo.example.com'}).first.role")" = administrator ] \
  || fail "a pending line removed the person hosting.toml names as administrator"
[ "$(rails "puts AccountUser.where(account_id: $b_account).joins(:user).where(users: {email: 'admin@e2ebravo.example.com'}).first&.role")" = agent ] \
  || fail "a pending line removed the hand-off person instead of keeping them as an agent"
[ ! -s "$state/clients/e2ebravo/admin-swap-pending" ] || fail "the finished removals are still pending"
ok "a pending removal is finished by a later run, and never touches the administrator or the hand-off person"

summary
