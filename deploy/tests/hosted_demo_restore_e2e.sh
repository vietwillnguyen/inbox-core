#!/usr/bin/env bash
# A single-client demo moves onto the multi-client host, end to end on Docker
# (docs/hosted.md#moving-a-demo-onto-the-host): `demo.sh backup` of a real demo of a made-up
# organisation, with two visitors' conversations and a stored file, is restored on a host that
# was running that client and another one. The webhook is a local listener and the models are
# the stand-in route: nothing leaves this machine and no model is called.
#
#   ./deploy/tests/hosted_demo_restore_e2e.sh
#
# The demo is deleted before the host starts: the containers peak at 2.2 GB of memory, in about 12 minutes.
# HOSTED_E2E_IMAGE names an inbox-core image built from this checkout, for instance with
# `docker build -f deploy/chatwoot/Dockerfile --build-arg EXTRAS="--extra chatwoot --extra litellm --extra notify" -t ic-e2e/base:ops .`.
# Nothing it prints holds a message, a name or a secret: Chatwoot's data is compared by counts
# and digests.
HOSTED_E2E_IMAGE=${HOSTED_E2E_IMAGE:-ic-e2e/base:ops}
export HOSTED_E2E_IMAGE
# The moved client comes first, so it takes the account id its demo has.
E2E_CLIENT_SPECS=("e2emoved:Moved Mosaic Club:MOVED-FACT" "e2eother:Other Otter Club:OTHER-FACT")
# shellcheck source=deploy/tests/hosted_e2e_lib.sh
. "$(dirname "$0")/hosted_e2e_lib.sh"
export CHECK_AFTER_CHANGE=off
store=$work/store
mkdir -p "$store"
# Enough knowledge for the stand-in route to answer about opening hours, which one entry alone is not.
cat > "$list/clients/e2emoved/knowledge.md" <<'KNOWLEDGE'
## MMC-01 Opening hours
Keywords: open, opening, hours, when, times
MOVED-FACT: the workshop is open every day from 9am to 5pm.

## MMC-02 Where it is
Keywords: where, address, find
The workshop is beside the made-up canal bridge.

## MMC-03 Lessons
Keywords: lesson, class, learn
Beginners learn to cut and lay tiles in four evenings.

## MMC-04 Materials
Keywords: tiles, glass, glue
Tiles, glass and glue are on the shelves for members.

## MMC-05 Joining
Keywords: join, member, membership
Anyone may join after a first visit.
KNOWLEDGE
git -C "$list" commit --quiet -a -m "the moved client's knowledge"
git -C "$list" push --quiet "$work/list.git" HEAD:main

# --- the demo: used, backed up with its own command, then gone ------------------------------
echo "--- the demo"
demo_project=ic-e2e-demo
demo_port=${HOSTED_E2E_DEMO_PORT:-18180}
git clone --quiet "$checkout" "$work/demo"
cat > "$work/demo.env" <<SETTINGS
DEMO_PROJECT=$demo_project
DEMO_CLIENT_DIR=$list/clients/e2emoved
DEMO_DOMAIN=demo.localhost
DEMO_TLS=off
DEMO_ACME_EMAIL=owner@example.com
DEMO_ADMIN_EMAIL=admin@e2emoved.example.com
DEMO_HTTP_BIND=127.0.0.1:$demo_port
DEMO_HTTPS_BIND=127.0.0.1:$((demo_port + 1))
DEMO_MODEL=stand-in
DEMO_MODE=auto
DEMO_RESET_DAYS=off
DEMO_MAX_STACKS=0
SETTINGS
demo() { DEMO_ENV_FILE=$work/demo.env "$work/demo/deploy/demo/demo.sh" "$@"; }
local_file() { sed -n "s/^$2=//p" "$work/demo/deploy/demo/.local/$1"; }
# ask CHAT TOKEN [no-wait]: a visitor writes on the website chat, as the smoke test does, and waits
# for the answer.
ask() {
  python3 -I - "$src/deploy/demo" "$@" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import smoke
visitor = smoke.Visitor(sys.argv[2], sys.argv[3])
if visitor.ask("What are your opening hours?") is None:
    sys.exit(f"not taken: {visitor.refused}")
if sys.argv[4:] != ["no-wait"] and not smoke.until(visitor.replies, 90):
    sys.exit("no answer")
PY
}
in_rails() { docker exec -i "$1-rails-1" bundle exec rails runner - 2>/dev/null; }
# chatwoot_fingerprint PROJECT [IDS]: what Chatwoot holds, by counts and digests. With the
# conversation, contact, message and file ids an earlier one ended at, only the records up to those.
chatwoot_fingerprint() {
  { printf 'LIMITS = %%w[%s].map(&:to_i)\n' "${2:-}"; cat <<'RUBY'; } | in_rails "$1"
require "digest"
short = ->(value) { Digest::SHA256.hexdigest(value)[0, 16] }
upto = ->(model, index) { LIMITS.empty? ? model.all : model.where("id <= ?", LIMITS[index]) }
models = [Conversation, Contact, Message, ActiveStorage::Blob]
messages = upto.call(Message, 2).order(:id).pluck(:id, :account_id, :content)
files = upto.call(ActiveStorage::Blob, 3).order(:id)
puts "ids=#{models.map { |model| model.maximum(:id).to_i }.join(' ')}"
puts "conversations=#{upto.call(Conversation, 0).count} #{short.call(upto.call(Conversation, 0).order(:id).pluck(:id, :account_id, :uuid).join('|'))}"
puts "contacts=#{upto.call(Contact, 1).count}"
puts "messages=#{messages.size} #{short.call(messages.join('|'))}"
puts "stored_files=#{files.count} #{short.call(files.map(&:download).join)}"
puts "bot_secrets=#{AgentBot.count} #{short.call(AgentBot.order(:id).map(&:secret).join('|'))}"
puts "website=#{short.call(Channel::WebWidget.order(:id).pluck(:website_token).join('|'))}"
RUBY
}
without_ids() { grep -v '^ids=' <<<"$1"; }
# service_fingerprint CONTAINER [BYTES]: each table's row count, and the digest of the audit file's
# first BYTES (all of it without them).
service_fingerprint() {
  docker exec -i "$1" /app/.venv/bin/python - "${2:-}" <<'PY'
import hashlib, sqlite3, sys
db = sqlite3.connect("/data/inbox-core.db")
for (table,) in db.execute("select name from sqlite_master where type = 'table' order by name").fetchall():
    print(f"{table}={db.execute(f'select count(*) from "{table}"').fetchone()[0]}")
with open("/data/audit/audit.jsonl", "rb") as file:
    audit = file.read(int(sys.argv[1] or -1))
print(f"audit={len(audit)} {hashlib.sha256(audit).hexdigest()[:16]}")
PY
}
if ! demo up > "$work/demo.log" 2>&1; then tail -n 40 "$work/demo.log" >&2; fail "the demo did not come up"; fi
for _ in 1 2; do
  ask "http://chat.demo.localhost:$demo_port" "$(local_file tokens.env CHATWOOT_WEBSITE_TOKEN)" || fail "a visitor of the demo got no answer"
done
# And its bot is renamed in Chatwoot's settings, so the host cannot find it by the name in client.toml.
# Its administrator, a super admin there, is the client's administrator; the host's super admin is an agent there.
demo_inbox=$(cat "$src/deploy/chatwoot/seed_common.rb" - <<'RUBY' | in_rails "$demo_project" | sed -n 's/^inbox=//p'
ActiveStorage::Blob.create_and_upload!(io: StringIO.new("a made-up attachment"), filename: "made-up.txt")
AgentBot.sole.update!(name: "Renamed in the settings")
agent = person("owner@example.com", "#{SecureRandom.alphanumeric(40)}aA1!", "Made-up Agent")
AccountUser.create!(account: Account.sole, user: agent, role: :agent)
puts "inbox=#{Inbox.sole.id}"
RUBY
)
[ -n "$demo_inbox" ] || fail "could not store a file and an agent in the demo's Chatwoot"
demo_chatwoot=$(chatwoot_fingerprint "$demo_project")
demo_ids=$(sed -n 's/^ids=//p' <<<"$demo_chatwoot")
demo_service=$(service_fingerprint "$demo_project-inbox-core-1")
demo_audit_bytes=$(sed -n 's/^audit=\([0-9]*\) .*/\1/p' <<<"$demo_service")
demo_password=$(local_file people.env CHATWOOT_ADMIN_PASSWORD)
demo_account=$(local_file tokens.env CHATWOOT_ACCOUNT_ID)
demo_website=$(local_file tokens.env CHATWOOT_WEBSITE_TOKEN)
[[ "$demo_chatwoot" == *"conversations=2 "* && "$demo_chatwoot" == *"bot_secrets=1 "* ]] && [ "$demo_audit_bytes" -gt 0 ] \
  || fail "setup: the demo holds $demo_chatwoot and $demo_service"
demo backup "$store/demo.tar" >/dev/null || fail "demo.sh backup failed"
demo destroy <<<yes >/dev/null 2>&1 || fail "the demo could not be deleted"
rm -rf "$work/demo"
[ -z "$(docker volume ls -q --filter "label=com.docker.compose.project=$demo_project")" ] || fail "the demo's volumes are still there"
ok "a demo with two visitors' conversations, their audit records and a stored file is backed up with its own command and deleted"

# --- the host, with the demo's client and another ---------------------------------------------
echo "--- the host"
hooks=$work/hooks
mkdir -p "$hooks"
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
export STORE_DIR=$store
cat > "$work/listener.py" <<'PY'
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
port, out = int(sys.argv[1]), sys.argv[2]
class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with open(out, "a") as log:
            log.write(body["content"] + "\n")
        self.send_response(204)
        self.end_headers()
    def log_message(self, *args):
        pass
HTTPServer(("127.0.0.1", port), Handler).serve_forever()
PY
hookport=${HOSTED_E2E_HOOK_PORT:-18090}
python3 "$work/listener.py" "$hookport" "$hooks/vnlabs.log" &
# The lib's cleanup, the only EXIT trap, kills it.
# shellcheck disable=SC2034 # read by the lib
listener=$!
heard() { grep -c "client e2emoved: $1\." "$hooks/vnlabs.log" || true; }
cat >> "$work/host.conf" <<CONF
BACKUP_COMMAND=$work/store.sh
CHECK_TIMEOUT=600
CONF
put inbox-core/hosted/host/ALERT_URL "http://127.0.0.1:$hookport/vnlabs"
for name in e2emoved e2eother; do
  put "inbox-core/hosted/clients/$name/INBOX_CORE_MODEL_API_KEY" "sk-e2e-gateway-key-${name}-0000000000"
done
hostcmd run || fail "the first run failed"
# The host's own delivery mode, which the demo's archive does not change.
hostcmd set-mode e2emoved auto || fail "set-mode failed"
token() { sed -n "s/^$2=//p" "$state/clients/$1/tokens.env"; }
origin=http://$chat
export SMOKE_CONNECT_TO=127.0.0.1:$port
ask "$origin" "$(token e2emoved CHATWOOT_WEBSITE_TOKEN)" || fail "a visitor of the host's client got no answer"
# One inbox of the host's is off, by the number another inbox has in the demo.
hostcmd set-mode e2emoved off --inbox "$demo_inbox" || fail "set-mode for one inbox failed"
hostcmd backup || fail "the host's backup failed"
host_chatwoot_archive=$store/$(cd "$store" && find chatwoot -name '*.tar')
host_client_archive=$store/$(cd "$store" && find clients/e2emoved -name '*.tar')

# --- refused, each before anything is stopped ---------------------------------------------------
echo "--- refusals"
running() { for c in ic-e2emoved "$project-postgres-1" "$project-rails-1"; do docker inspect -f '{{.State.StartedAt}}' "$c"; done; }
before_refusals=$(running)
secrets_digest() { sha256sum "$state/clients/e2emoved/secrets.env" "$state/clients/e2emoved/people.env" "$state/shared/chatwoot.env"; }
before_secrets=$(secrets_digest)
# refused REASON COMMAND...: the command fails, says why, restarts nothing, changes no secret and leaves no opened archive.
refused() {
  local reason=$1
  shift
  if hostcmd "$@" > "$work/refused.log" 2>&1 </dev/null; then fail "not refused: $*"; fi
  grep -qF -- "$reason" "$work/refused.log" || fail "refused for another reason than '$reason': $(tail -n 3 "$work/refused.log")"
  [ "$(running)" = "$before_refusals" ] || fail "a refused restore restarted something ($reason)"
  [ "$(secrets_digest)" = "$before_secrets" ] || fail "a refused restore changed a secret ($reason)"
  [ -z "$(find "$state" -maxdepth 1 -name 'restore.*')" ] || fail "a refused restore left its opened archive ($reason)"
}
refused "remove e2eother first" restore demo e2emoved "$store/demo.tar" --yes
ok "a demo is not restored while another client is on the host: its conversations would be replaced too"

# Chatwoot deletes a removed client's conversations in the background: with its worker stopped,
# the other client's stay, and the restore waits and then refuses.
ask "$origin" "$(token e2eother CHATWOOT_WEBSITE_TOKEN)" no-wait || fail "a visitor of the other client could not write"
docker stop "$project-sidekiq-1" >/dev/null
hostcmd remove e2eother --yes || fail "the other client's removal failed"
refused "has not finished deleting" restore demo e2emoved "$store/demo.tar" --yes
docker start "$project-sidekiq-1" >/dev/null
ok "a demo is not restored while Chatwoot still deletes a removed client's conversations"

# With no attempt at its gate the add fails after the account was made, whose id the client keeps.
sed 's/^GATE_ATTEMPTS=.*/GATE_ATTEMPTS=0/' "$work/host.conf" > "$work/no-gate.conf"
if INBOX_CORE_HOST_CONF=$work/no-gate.conf hostcmd add e2eother; then fail "setup: the add passed a gate never tried"; fi
[ -n "$(token e2eother CHATWOOT_ACCOUNT_ID)" ] && [ ! -e "$state/clients/e2eother/enrolled" ] || fail "setup: the other client is not half added"
refused "remove e2eother first" restore demo e2emoved "$store/demo.tar" --yes
hostcmd remove e2eother --yes || fail "the half-added client's removal failed"
ok "a demo is not restored beside a client whose add did not finish: added again, it would take the demo's account"

# variant OUT KEY=VALUE...: the demo's archive sealed again with another organisation, schema version
# or database.
variant() {
  local out=$1 dir organisation="Moved Mosaic Club" version=20200101000000 pair
  shift
  dir=$(mktemp -d "$work/variant.XXXXXX")
  python3 -I "$src/deploy/demo/backup_archive.py" open "$store/demo.tar" "$dir" >/dev/null
  for pair in "$@"; do
    case "$pair" in
      organisation=*) organisation=${pair#*=} ;;
      version=*) version=${pair#*=} ;;
      database=*) tar -xOf "${pair#*=}" chatwoot.dump > "$dir/chatwoot.dump" ;;
    esac
  done
  python3 -I "$src/deploy/demo/backup_archive.py" seal "$dir" "$out" --project ic-e2e-demo --organisation "$organisation" --schema-version "$version" \
    || fail "setup: could not seal $*"
  rm -rf "$dir"
}
variant "$work/organisation.tar" organisation="Another Club"
variant "$work/newer.tar" version=99999999999999
variant "$work/two.tar" database="$host_chatwoot_archive"
cp "$store/demo.tar" "$work/damaged.tar"
python3 - "$work/damaged.tar" <<'PY'
import sys
with open(sys.argv[1], "r+b") as file:
    file.seek(0, 2)
    file.seek(file.tell() // 2)
    byte = file.read(1)
    file.seek(-1, 1)
    file.write(bytes([byte[0] ^ 1]))
PY
refused "is a backup of Another Club" restore demo e2emoved "$work/organisation.tar" --yes
refused "taken with a newer Chatwoot" restore demo e2emoved "$work/newer.tar" --yes
refused "does not hold exactly one account" restore demo e2emoved "$work/two.tar" --yes
refused "cannot be restored for e2emoved" restore demo e2emoved "$work/damaged.tar" --yes
refused "add --yes" restore demo e2emoved "$store/demo.tar"
ok "another organisation's archive, one from a newer Chatwoot, one with two accounts, a damaged one and a missing yes are refused before anything is stopped"
refused "is a demo backup" restore client e2emoved "$store/demo.tar" --yes
refused "is a demo backup" restore chatwoot "$store/demo.tar" --yes
refused "cannot be restored for e2emoved" restore demo e2emoved "$host_client_archive" --yes
ok "a demo's archive is refused by the two other restores, and a client's archive by this one"

# --- a restore that fails after the stop is put back ----------------------------------------------
echo "--- a restore that fails"
host_chatwoot=$(chatwoot_fingerprint "$project")
host_service=$(service_fingerprint ic-e2emoved)
mkdir -p "$work/shim"
cat > "$work/shim/docker" <<SH
#!/usr/bin/env bash
# The installation's seed fails, with the demo's Chatwoot and service data already in place.
case "\$*" in *SUPER_ADMIN_PASSWORD*) touch "$work/shim/failed"; exit 1 ;; esac
exec $(command -v docker) "\$@"
SH
chmod +x "$work/shim/docker"
if PATH=$work/shim:$PATH hostcmd restore demo e2emoved "$store/demo.tar" --yes; then fail "a restore whose seed failed succeeded"; fi
[ -e "$work/shim/failed" ] || fail "setup: the restore failed before the seed"
[ "$(chatwoot_fingerprint "$project")" = "$host_chatwoot" ] || fail "Chatwoot is not as it was after a failed restore"
[ "$(service_fingerprint ic-e2emoved)" = "$host_service" ] || fail "the service's data is not as it was after a failed restore"
[ "$(secrets_digest)" = "$before_secrets" ] || fail "the secrets are not as they were after a failed restore"
[ "$(cat "$state/clients/e2emoved/mode-inboxes")" = "$demo_inbox=off" ] || fail "the inbox's own mode is not as it was after a failed restore"
[ "$(status "e2emoved.$domain" /tab)" = 200 ] || fail "the client does not answer after a failed restore"
grep -q 'client e2emoved: restore-failed\..*are as they were' "$hooks/vnlabs.log" || fail "the webhook did not hear that what was here came back: $(tail -n 2 "$hooks/vnlabs.log")"
[ -z "$(find "$state" -maxdepth 1 -name 'restore.*')" ] || fail "a failed restore left its opened archive"
ok "a demo restore that fails after the stop puts Chatwoot and the client back as they were, and the webhook hears it"

# --- the demo's archive, restored ------------------------------------------------------------------
echo "--- the restore"
# Work queued in the Chatwoot being replaced: deleting, for an account this database no longer has, the
# conversations whose ids are the demo's. And the record of a client of the same name and id removed earlier,
# whose account a Chatwoot restore would delete.
docker stop "$project-sidekiq-1" >/dev/null
in_rails "$project" >/dev/null <<'RUBY' || fail "setup: could not queue a deletion"
ActiveRecord::DestroyAssociationAsyncJob.perform_later(owner_model_name: "Account", owner_id: 999_999, association_class: "Conversation",
  association_ids: [1, 2], association_primary_key_column: :id, ensuring_owner_was_method: nil)
RUBY
queued() { docker exec "$project-redis-1" sh -c 'export REDISCLI_AUTH="$REDIS_PASSWORD"; for q in $(redis-cli --scan --pattern "queue:*"); do redis-cli lrange "$q" 0 -1; done' | grep -c DestroyAssociationAsyncJob || true; }
[ "$(queued)" -ge 1 ] || fail "setup: no deletion is queued"
mkdir -p "$state/clients/e2egone"
printf '%s\tMoved Mosaic Club\n' "$demo_account" > "$state/clients/e2egone/removed-account"
mkdir -p "$store/demo" && mv "$store/demo.tar" "$store/demo/20270101T000000Z.tar"
hostcmd restore demo e2emoved latest --yes || fail "the restore of the demo failed"
[ "$(heard restored)" = 1 ] || fail "the webhook did not hear the restore"
[ -n "$(find "$state" -maxdepth 1 -name 'before-restore-chatwoot-*.tar' -size +0)" ] && [ -n "$(find "$state/clients/e2emoved" -name 'before-restore-*.tar' -size +0)" ] \
  || fail "what was here before was not kept"
# Chatwoot's worker has had the time to run what it finds.
sleep 15
moved=$(chatwoot_fingerprint "$project" "$demo_ids")
[ "$(without_ids "$moved")" = "$(without_ids "$demo_chatwoot")" ] || fail "Chatwoot does not hold what the demo's did: $moved, and the demo had $demo_chatwoot"
ok "the host's Chatwoot holds the demo's conversations, contacts, messages and stored file, its one bot with a secret its keys protect, and runs no deletion queued before"
[ "$(token e2emoved CHATWOOT_ACCOUNT_ID)" = "$demo_account" ] && [ "$(token e2emoved CHATWOOT_WEBSITE_TOKEN)" = "$demo_website" ] \
  || fail "the client has another account or website chat than its demo"
moved_service=$(service_fingerprint ic-e2emoved "$demo_audit_bytes")
while IFS='=' read -r table rows; do
  have=$(sed -n "s/^${table}=//p" <<<"$moved_service")
  if [ "$table" = audit ]; then [ "$have" = "$rows" ] || fail "the service's audit records do not start with the demo's"
  else [ "${have:-0}" -ge "$rows" ] || fail "the service's $table has ${have:-0} rows, and the demo's had $rows"; fi
done <<<"$demo_service"
ok "the client keeps its demo's account, website chat code, service data and audit records"

ask "$origin" "$demo_website" || fail "a new visitor got no answer through the demo's website chat code"
[ ! -e "$state/clients/e2emoved/mode-inboxes" ] || fail "a mode set for an inbox of the Chatwoot before is kept for the demo's"
hostcmd check e2emoved || fail "the client's check failed after the restore"
ok "a new question on the demo's website chat is answered, and the client passes its gate and its channel check"
[[ "$(hostcmd sign-in e2emoved)" == *"admin@e2emoved.example.com, password in $state/clients/e2emoved/people.env" ]] || fail "sign-in names another person or file"
client_password=$(sed -n 's/^ACCOUNT_ADMIN_PASSWORD=//p' "$state/clients/e2emoved/people.env")
[ "$client_password" = "$demo_password" ] || fail "the file sign-in names does not hold the demo's password"
signed_in=$(OWNER_PASSWORD=$client_password python3 -I - "$port" "$chat" <<'PY'
import json, os, sys, urllib.error, urllib.request
body = json.dumps({"email": "admin@e2emoved.example.com", "password": os.environ["OWNER_PASSWORD"]}).encode()
request = urllib.request.Request(f"http://127.0.0.1:{sys.argv[1]}/auth/sign_in", body, {"Host": sys.argv[2], "Content-Type": "application/json"})
try:
    print(urllib.request.urlopen(request, timeout=30).status)
except urllib.error.HTTPError as refused:
    print(refused.code)
PY
)
[ "$signed_in" = 200 ] || fail "the demo's administrator cannot sign in with the demo's password: $signed_in"
people=$(in_rails "$project" <<'RUBY'
puts "super admins: #{SuperAdmin.order(:email).pluck(:email).join(' ')}"
puts "administrators: #{AccountUser.administrator.map { |member| member.user.email }.sort.join(' ')}"
RUBY
)
[ "$people" = $'super admins: owner@example.com\nadministrators: admin@e2emoved.example.com' ] || fail "the people of the restored Chatwoot: $people"
ok "the demo's administrator signs in with the demo's password, which is where sign-in says, administers the client's account and is no super admin: the host's own is the only one"
cap=$(docker exec -i "$project-litellm-1" python - <<'PY'
import json, os, urllib.request
request = urllib.request.Request("http://127.0.0.1:4000/key/list?return_full_object=true", headers={"Authorization": "Bearer " + os.environ["LITELLM_MASTER_KEY"]})
keys = [key for key in json.load(urllib.request.urlopen(request))["keys"] if (key.get("metadata") or {}).get("client") == "e2emoved"]
print(len(keys), *(key["metadata"].get("daily_cap_usd") for key in keys))
PY
)
[ "$cap" = "1 1" ] || [ "$cap" = "1 1.0" ] || fail "the gateway's key and cap of the client: $cap"
ok "the gateway still holds the client's one key with its daily cap"

# --- life goes on: a backup, a Chatwoot restore, and the other client again --------------------------
echo "--- after the move"
hostcmd backup || fail "the backup after the move failed"
hostcmd restore chatwoot latest --yes || fail "the Chatwoot restore after the move failed"
[ "$(without_ids "$(chatwoot_fingerprint "$project" "$demo_ids")")" = "$(without_ids "$demo_chatwoot")" ] || fail "a later Chatwoot restore lost the demo's conversations"
[ "$(status "e2emoved.$domain" /tab)" = 200 ] || fail "the client does not answer after a later Chatwoot restore"
ok "a later backup and Chatwoot restore keep the moved client's account and conversations"
# Its administrator has a sign-in here already, as a member a demo brought would.
cat "$src/deploy/chatwoot/seed_common.rb" - <<'RUBY' | in_rails "$project" >/dev/null || fail "setup: could not make the other client's administrator"
person("admin@e2eother.example.com", "#{SecureRandom.alphanumeric(40)}aA1!", "Made-up Person")
RUBY
hostcmd add e2eother || fail "the other client could not be added again"
[[ "$(hostcmd sign-in e2eother)" == *"with a password of their own, not the one in "* ]] || fail "sign-in names a password that does not work"
[ "$(token e2eother CHATWOOT_ACCOUNT_ID)" != "$demo_account" ] && [ "$(status "e2eother.$domain" /tab)" = 200 ] || fail "the other client is not up on an account of its own"
[ "$(status "e2emoved.$domain" /tab)" = 200 ] || fail "adding the other client stopped the moved one"
ok "a client removed for the move is added again beside the moved one, on an account of its own, and sign-in says when its administrator has a password of their own"

summary
