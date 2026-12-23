#!/usr/bin/env bash
# The multi-client host, end to end on Docker: one shared Chatwoot with its proxy
# and, per client, an inbox-core service of its own, added and removed on a
# running stack (docs/hosted.md). Real containers, real routes, real Chatwoot
# accounts; the client list is a local git repository of made-up organisations,
# the parameters a folder of files, and the release an image tagged by hand.
# No cloud, no tunnel, no provider: nothing leaves this machine. The shared gateway
# runs, answering from its stand-in route (deploy/tests/hosted_gateway_test.sh covers it).
#
#   ./deploy/tests/hosted_e2e.sh
#
# Needs Docker with the chatwoot/chatwoot:v4.20.3-ce, pgvector/pgvector:pg16,
# redis:7-alpine, traefik:v3.6.2 and busybox:1.37 images (it pulls them if
# missing), the inbox-core image named by HOSTED_E2E_IMAGE (default
# inboxcore/inbox-core:demo, built by deploy/chatwoot/Dockerfile), git, curl,
# python3 and flock. Everything it starts is named ic-e2e* and removed at the
# end, whatever happens. About 3 GB of memory and 6 minutes.
set -euo pipefail

src=$(cd "$(dirname "$0")/../.." && pwd)
base_image=${HOSTED_E2E_IMAGE:-inboxcore/inbox-core:demo}
work=$(mktemp -d)
passed=0
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { passed=$((passed + 1)); echo "ok   $*"; }

export GIT_CONFIG_GLOBAL=$work/gitconfig GIT_CONFIG_NOSYSTEM=1
git config --global user.email "test@example.com"
git config --global user.name "test"
git config --global init.defaultBranch main
git config --global advice.detachedHead false
git config --global protocol.file.allow always

project=ic-e2e-shared
network=ic-e2e-hosted
image_repo=ic-e2e/inbox-core
port=${HOSTED_E2E_PORT:-18080}
chat=chat.example.test
domain=clients.example.test

prober=
# The script's only EXIT trap, so it also stops what a section starts. A trap that runs
# a command before calling cleanup leaves $? holding that command's status, and a run
# that failed would exit 0.
cleanup() {
  local rc=$?
  if [ -n "$prober" ]; then kill "$prober" 2>/dev/null || true; fi
  if [ -n "${HOSTED_E2E_KEEP:-}" ]; then echo "kept: $work (HOSTED_E2E_KEEP)" >&2; exit "$rc"; fi
  if [ "$rc" -ne 0 ]; then
    # What the containers said, for whoever reads the failure (no message text is in these logs).
    for container in ic-e2ealpha ic-e2ebravo ic-e2echarlie "${project}-proxy-1"; do
      docker logs --tail 30 "$container" 2>&1 | sed "s/^/[$container] /" >&2 || true
    done
  fi
  for entry in "$work"/state/clients/*/; do
    [ -d "$entry" ] || continue
    docker compose -p "ic-$(basename "$entry")" down -v --remove-orphans >/dev/null 2>&1 || true
  done
  docker rm -f ic-e2ealpha ic-e2ealpha-retention ic-e2ebravo ic-e2ebravo-retention ic-e2echarlie ic-e2echarlie-retention >/dev/null 2>&1 || true
  docker compose -p "$project" down -v --remove-orphans >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
  docker rmi "${image_repo}:hosted-v0.0.1" "${image_repo}:hosted-v0.0.2" "${image_repo}:hosted-v0.0.3" >/dev/null 2>&1 || true
  rm -rf "$work"
  exit "$rc"
}
trap cleanup EXIT

# --- the made-up list: three clients ------------------------------------------
list=$work/list-src
mkdir -p "$list/clients"
cd "$list"
git init --quiet
for pair in "e2ealpha:Alpine Hiking Club:ALPHA-FACT" "e2ebravo:Bravo Bike Hire:BRAVO-FACT" "e2echarlie:Charlie Choir:CHARLIE-FACT"; do
  IFS=: read -r name org fact <<<"$pair"
  mkdir -p "clients/$name"
  cat > "clients/$name/client.toml" <<TOML
[organisation]
name = "$org"
summary = "a made-up organisation for a test"

[triage]
confidence_threshold = 0.7
fallback_category = "other"

[triage.languages]
en = "English"

[[triage.categories]]
name = "faq"
auto_answer = true
description = "a general question"

[[triage.categories]]
name = "other"
description = "anything else"
TOML
  printf '## Opening hours\n%s: always open.\n' "$fact" > "clients/$name/knowledge.md"
  cat > "clients/$name/hosting.toml" <<TOML
[chatwoot]
account_name = "$org"
admin_email = "admin@${name}.example.com"

[tab]
host = "${name}.${domain}"

[modes]
default = "draft"

[retention]
days = 14
TOML
done
git add -A
git commit --quiet -m "three clients"
git clone --quiet --bare "$list" "$work/list.git"
cd "$src"

# --- the release: this checkout, tagged; its image is the demo's ----------------
checkout=$work/checkout
git clone --quiet --no-hardlinks "$src" "$checkout" 2>/dev/null
# The working copy's files (committed or not) are the release under test.
rsync -a --delete --exclude .git --exclude node_modules --exclude .venv --exclude .terraform "$src/" "$checkout/" 2>/dev/null \
  || { (cd "$src" && tar --exclude=.git --exclude=.venv --exclude=.terraform -cf - .) | (cd "$checkout" && tar -xf -); }
git -C "$checkout" add -A >/dev/null
git -C "$checkout" commit --quiet --allow-empty -m "release under test"
git -C "$checkout" tag hosted-v0.0.1
# The host fetches release tags from its origin (the project's repository).
git init --quiet --bare "$work/release.git"
git -C "$checkout" remote set-url origin "$work/release.git"
git -C "$checkout" push --quiet origin HEAD:refs/heads/main hosted-v0.0.1
docker tag "$base_image" "${image_repo}:hosted-v0.0.1"

# --- parameters: a folder of files, read as Parameter Store would be ------------
params=$work/params
mkdir -p "$params/inbox-core/hosted/host" "$params/inbox-core/hosted/installation" "$params/inbox-core/hosted/clients"
put() { mkdir -p "$(dirname "$params/$1")"; printf '%s\n' "$2" > "$params/$1"; }
put inbox-core/hosted/host/CHAT_HOST "$chat"
put inbox-core/hosted/host/DOMAIN "$domain"
put inbox-core/hosted/host/TUNNEL off
put inbox-core/hosted/host/SUPER_ADMIN_EMAIL owner@example.com
put inbox-core/hosted/host/PRODUCT_NAME "Example Inbox"
put inbox-core/hosted/host/LIST_BRANCH main
# The gateway answers from its stand-in route: no provider key and no network. Live
# clients may not use it unless the host says so, as a test host does.
put inbox-core/hosted/host/STAND_IN_ROUTES on
put inbox-core/hosted/host/DEFAULT_ROUTES stand-in
cat > "$work/params.sh" <<'SH'
#!/usr/bin/env bash
# The test's stand-in for read-params.sh: get NAME (exit 3 when missing), list PATH.
case "$1" in
  get) [ -s "$PARAMS_DIR$2" ] || exit 3; cat "$PARAMS_DIR$2" ;;
  list) [ -d "$PARAMS_DIR$2" ] && find "$PARAMS_DIR$2" -mindepth 1 -maxdepth 1 -type f | sed "s|^$PARAMS_DIR||" | sort || true ;;
esac
SH
chmod +x "$work/params.sh"
export PARAMS_DIR=$params

cat > "$work/host.conf" <<CONF
CHECKOUT_DIR=$checkout
STATE_DIR=$work/state
PARAM_PREFIX=/inbox-core/hosted
PARAMS_COMMAND=$work/params.sh
REMOTE=origin
TAG_PATTERN=hosted-v*
LIST_REPOSITORY=$work/list.git
SHARED_PROJECT=$project
NETWORK=$network
HTTP_BIND=127.0.0.1:$port
PROXY_ADDR=127.0.0.1:$port
PUBLIC_SCHEME=http
IMAGE_REPOSITORY=$image_repo
GATE_ATTEMPTS=40
CHATWOOT_WAIT_ATTEMPTS=150
CONF
export INBOX_CORE_HOST_CONF=$work/host.conf
host=$src/deploy/hosted/inbox-core-host
hostcmd() { "$host" "$@"; }

started() { docker inspect -f '{{.State.StartedAt}}' "ic-$1"; }
status() { curl -s -o /dev/null -m 10 -w '%{http_code}' -H "Host: $1" "http://127.0.0.1:$port$2"; }
state=$work/state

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
# One administrator never reaches another client's account.
code=$(curl -s -o /dev/null -w '%{http_code}' -H "Host: $chat" -H "api_access_token: $(token e2ealpha CHATWOOT_ADMIN_TOKEN)" \
  "http://127.0.0.1:$port/api/v1/accounts/$b_account/inboxes")
[ "$code" = 401 ] || [ "$code" = 403 ] || fail "alpha's administrator reached bravo's account ($code)"
ok "one client's administrator is refused on another client's account"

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
hostcmd resume e2ebravo || fail "resume failed"
grep -q '^INBOX_CORE_MODEL_API_KEY=sk-e2e-gateway-key-b-11111111111111$' "$state/clients/e2ebravo/service.env" \
  || fail "a resume put a key the gateway does not hold on the service"
put inbox-core/hosted/clients/e2ebravo/INBOX_CORE_MODEL_API_KEY sk-e2e-gateway-key-b-11111111111111
[ "$(status "e2ebravo.$domain" /tab)" = 200 ] || fail "a resumed client does not answer"
ok "a client paused stops answering, the others do not notice, and resume brings it back through the gate"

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

# --- the agent's icon reaches the bot, and goes when the client.toml drops it --------------
cd "$list"
printf '\n[agent]\nicon = "heart"\n' >> clients/e2ebravo/client.toml
git commit --quiet -am "bravo names its agent and an icon"
git push --quiet "$work/list.git" main
cd "$src"
hostcmd run || fail "a run with bravo's agent icon failed"
[ "$(rails "puts AgentBot.where(account_id: $b_account).map { |b| b.avatar.attached? }.join(',')")" = true ] || fail "the bot has no avatar: $(rails "puts AgentBot.where(account_id: $b_account).map { |b| [b.name, b.avatar.attached?].join(\":\") }.join(\",\")")"
cd "$list"
git revert --no-edit HEAD >/dev/null
git push --quiet "$work/list.git" main
cd "$src"
hostcmd run || fail "a run without bravo's agent icon failed"
[ "$(rails "puts AgentBot.where(account_id: $b_account).map { |b| b.avatar.attached? }.join(',')")" = false ] || fail "the avatar stayed after the icon was dropped"
ok "a client's [agent] icon becomes its bot's avatar, and dropping the icon removes it"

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

echo "$passed checks passed"
