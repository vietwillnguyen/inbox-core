#!/usr/bin/env bash
# End to end: the deploy agent backs the real bundle up through the real AWS
# CLI, the host is lost, and the backup is restored onto a fresh one.
#
# Host A: the agent deploys this checkout as a release (local mode, the
# stand-in model, conversations kept) past the smoke test, which deletes the
# conversations it makes; two visitors each ask a question on the website chat,
# which makes their conversations and audit records, and a file is stored in
# Chatwoot. inbox-core-deploy backup
# hands the archive to deploy/aws/files/backup-s3.sh, which uploads it with the
# AWS CLI to a local S3 (moto, standing in for the backup bucket). Then host A
# is lost: its containers, volumes, checkout and state are deleted.
#
# Host B: a new checkout and state directory, with the same project name, as a
# replacement instance has. Its first deploy makes new secrets and a new
# dashboard password; inbox-core-deploy backups lists A's backup, and restore
# brings it back, gated on the smoke test. Then Chatwoot's conversations,
# messages, users and password hashes, the agent bot's secret (encrypted with
# A's Active Record keys: readable only if they came back too) and the stored
# file are A's; so are the service's database and audit records, and the
# dashboard sign-in, which Chatwoot accepts.
#
#   ./deploy/tests/backup_e2e.sh
#
# Needs Docker, git, curl, uv (it runs moto with uvx) and the AWS CLI v2. It
# touches only the compose project inboxcore-backupe2e, and removes it. Takes
# several minutes. Nothing it prints holds a message, a name or a secret:
# Chatwoot's data is compared by counts and digests.
set -euo pipefail

src=$(cd "$(dirname "$0")/../.." && pwd)
work=$(mktemp -d)
project=inboxcore-backupe2e
port=${BACKUP_E2E_PORT:-39340}
s3_port=${BACKUP_E2E_S3_PORT:-39345}
bucket=inbox-core-demo-backups-123456789012
export GIT_CONFIG_GLOBAL=$work/gitconfig GIT_CONFIG_NOSYSTEM=1
git config --global user.email "test@example.com"
git config --global user.name "test"
git config --global advice.detachedHead false
# No background housekeeping in any repository here. From git 2.54 a commit,
# fetch or push starts a detached commit-graph write, and a local clone that
# hardlinks the objects folder meanwhile fails with "hardlink different from
# source". Ubuntu 24.04's git 2.43 runs gc --auto after a push, which only
# gc.auto 0 turns off.
git config --global maintenance.auto false
git config --global gc.auto 0

host=""
compose() { docker compose -p "$project" -f "$work/$host/checkout/deploy/demo/compose.yaml" \
  --env-file "$work/$host/checkout/deploy/demo/.local/bundle.env" "$@"; }
cleanup() {
  local name
  for name in a b; do
    if [ -f "$work/$name/checkout/deploy/demo/.local/bundle.env" ]; then
      host=$name compose down -v --remove-orphans >/dev/null 2>&1 || true
    fi
  done
  if [ -n "${moto:-}" ]; then kill "$moto" 2>/dev/null || true; fi
  rm -rf "$work"
}
trap cleanup EXIT
fail() {
  echo "FAIL: $*" >&2
  tail -n 60 "$work/agent.log" >&2 2>/dev/null || true
  [ -z "$host" ] || compose logs --no-color --tail 30 rails inbox-core >&2 2>/dev/null || true
  exit 1
}
passed=0
ok() { passed=$((passed + 1)); echo "ok   $*"; }
expect_eq() { [ "$1" = "$2" ] || fail "$3: expected '$2', got '$1'"; }

# --- the backup bucket: a local S3 the real AWS CLI talks to -------------------
uvx --quiet --from 'moto[server]==5.1.18' moto_server -H 127.0.0.1 -p "$s3_port" > "$work/moto.log" 2>&1 &
moto=$!
export AWS_ENDPOINT_URL=http://127.0.0.1:${s3_port} AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test
for _ in $(seq 120); do curl -fs -o /dev/null "$AWS_ENDPOINT_URL" && break; sleep 1; done
aws --region ap-southeast-2 s3api create-bucket --bucket "$bucket" \
  --create-bucket-configuration LocationConstraint=ap-southeast-2 >/dev/null
aws --region ap-southeast-2 s3api put-bucket-versioning --bucket "$bucket" \
  --versioning-configuration Status=Enabled
cat > "$work/backup-s3.conf" <<CONF
AWS_REGION=ap-southeast-2
BACKUP_BUCKET=${bucket}
BACKUP_PREFIX=demo
CONF
export INBOX_CORE_BACKUP_S3_CONF=$work/backup-s3.conf

# --- one release: this checkout, as demo-v0.0.1 ------------------------------------
git clone --quiet --no-local --no-tags "$src" "$work/dev"
(cd "$work/dev" && git tag demo-v0.0.1)
git clone --quiet --bare "$work/dev" "$work/origin.git"

cat > "$work/demo.settings" <<SETTINGS
DEMO_PROJECT=${project}
DEMO_DOMAIN=demo.localhost
DEMO_TLS=off
DEMO_ACME_EMAIL=owner@example.com
DEMO_HTTP_BIND=127.0.0.1:${port}
DEMO_HTTPS_BIND=127.0.0.1:$((port + 1))
DEMO_MODEL=stand-in
DEMO_RESET_DAYS=off
DEMO_MAX_STACKS=0
SETTINGS
: > "$work/secrets.env"

# new_host NAME: a host with its own clone, state directory and agent, as a
# fresh instance's first boot leaves it.
new_host() {
  host=$1
  mkdir -p "$work/$host"
  git clone --quiet "$work/origin.git" "$work/$host/checkout"
  cat > "$work/$host/deploy.conf" <<CONF
CHECKOUT_DIR=$work/$host/checkout
TAG_PATTERN='demo-v*'
INITIAL_TAG=demo-v0.0.1
SETTINGS_FILE=$work/demo.settings
SECRETS_FILE=$work/secrets.env
ENV_FILE=$work/$host/demo.env
STATE_DIR=$work/$host/state
SMOKE_ATTEMPTS=3
SMOKE_RETRY_SECONDS=10
BACKUP_COMMAND=$work/$host/checkout/deploy/aws/files/backup-s3.sh
BACKUP_TIMEOUT=900
CONF
  export INBOX_CORE_DEPLOY_CONF=$work/$host/deploy.conf
}
agent() { "$work/$host/checkout/deploy/gitops/inbox-core-deploy" "$@" >> "$work/agent.log" 2>&1; }
demo() { DEMO_ENV_FILE="$work/$host/demo.env" "$work/$host/checkout/deploy/demo/demo.sh" "$@"; }
field() { grep "^$1=" "$work/$host/state/$2" | cut -d= -f2-; }

# What Chatwoot holds, by counts and digests only. With MAX_IDS (the
# conversation, contact and message ids an earlier fingerprint ended at), only
# the records up to those: the restore's smoke test adds its own.
chatwoot_fingerprint() {
  compose exec -T -e MAX_IDS="${1:-}" rails bundle exec rails runner - 2>/dev/null <<'RUBY'
require "digest"
short = ->(value) { Digest::SHA256.hexdigest(value)[0, 16] }
limits = ENV["MAX_IDS"].to_s.split.map(&:to_i)
upto = ->(model, index) { limits.empty? ? model.all : model.where("id <= ?", limits[index]) }
messages = upto.call(Message, 2).order(:id).pluck(:id, :content)
puts "ids=#{Conversation.maximum(:id).to_i} #{Contact.maximum(:id).to_i} #{Message.maximum(:id).to_i}"
puts "conversations=#{upto.call(Conversation, 0).count}"
puts "contacts=#{upto.call(Contact, 1).count}"
puts "messages=#{messages.size} #{short.call(messages.map { |id, content| "#{id}:#{content}" }.join("\n"))}"
puts "users=#{short.call(User.order(:id).pluck(:email, :encrypted_password).flatten.join('|'))}"
puts "bot_secrets=#{short.call(AgentBot.order(:id).map(&:secret).join('|'))}"
puts "stored_files=#{ActiveStorage::Blob.count} #{short.call(ActiveStorage::Blob.order(:id).map(&:download).join)}"
RUBY
}
# A fingerprint without its ids line, to compare.
without_ids() { grep -v '^ids=' <<<"$1"; }

# What the service holds: each table's row count, and the audit records' digest.
service_fingerprint() {
  compose exec -T inbox-core /app/.venv/bin/python - <<'PY'
import hashlib, sqlite3
db = sqlite3.connect("/data/inbox-core.db")
for (table,) in db.execute("select name from sqlite_master where type = 'table' order by name"):
    print(f"{table}={db.execute(f'select count(*) from \"{table}\"').fetchone()[0]}")
with open("/data/audit/audit.jsonl", "rb") as audit:
    print("audit=" + hashlib.sha256(audit.read()).hexdigest()[:16])
PY
}
people_digest() { sha256sum "$work/$host/checkout/deploy/demo/.local/people.env" | cut -c1-16; }

# --- host A: deploy, use, back up ----------------------------------------------
new_host a
agent run || fail "host A's first deploy"
expect_eq "$(field outcome status)" deployed "host A's first deploy"
demo smoke >/dev/null 2>&1 || fail "a second smoke test on host A"
# Two visitors, through the widget's own API as the smoke test asks, each
# answered by the bot; unlike the smoke test's, their conversations are kept.
for _ in 1 2; do
  (
    set -a
    # shellcheck source=/dev/null
    . "$work/a/checkout/deploy/demo/.local/bundle.env"
    # shellcheck source=/dev/null
    . "$work/a/checkout/deploy/demo/.local/tokens.env"
    python3 -I - "$work/a/checkout/deploy/demo" <<'VISITOR'
import os, sys
sys.path.insert(0, sys.argv[1])
import smoke
visitor = smoke.Visitor(os.environ["CHAT_ORIGIN"], os.environ["CHATWOOT_WEBSITE_TOKEN"])
if visitor.ask("What are your opening hours?") is None or not smoke.until(visitor.replies, 60):
    sys.exit(f"no answer: {visitor.refused}")
VISITOR
  ) >/dev/null 2>&1 || fail "a visitor's question on host A"
done
compose exec -T rails bundle exec rails runner - >/dev/null 2>&1 <<'RUBY' || fail "could not store a file in Chatwoot"
ActiveStorage::Blob.create_and_upload!(io: StringIO.new("a made-up attachment"), filename: "made-up.txt")
RUBY
a_chatwoot=$(chatwoot_fingerprint)
a_ids=$(sed -n 's/^ids=//p' <<<"$a_chatwoot")
a_service=$(service_fingerprint)
a_people=$(people_digest)
[[ "$a_chatwoot" == *"conversations=2"* && "$a_chatwoot" == *"stored_files=1 "* ]] || fail "host A's data: ${a_chatwoot}"
ok "host A runs the demo with two conversations, their audit records and a stored file"

agent backup || fail "host A's backup"
expect_eq "$(field outcome backup-status)" backed-up "host A's backup"
name=$(field backup backup-status)
listed=$(aws --region ap-southeast-2 s3api list-objects-v2 --bucket "$bucket" --prefix demo/ --query 'Contents[].Key' --output text)
expect_eq "$listed" "demo/${name}" "what the bucket holds"
[ -z "$(find "$work/a/state" -maxdepth 1 -name 'backup.*')" ] || fail "the backup left its archive on host A"
ok "inbox-core-deploy backup uploads one archive to the bucket with the AWS CLI, and keeps no copy on the host"

# --- host A is lost --------------------------------------------------------------
compose down -v --remove-orphans >/dev/null 2>&1
rm -rf "$work/a"
[ -z "$(docker volume ls -q --filter "label=com.docker.compose.project=${project}")" ] || fail "host A's volumes are still there"
ok "host A is gone: containers, volumes, checkout, generated secrets and state"

# --- host B: a fresh instance, restored ------------------------------------------
new_host b
agent run || fail "host B's first deploy"
expect_eq "$(field outcome status)" deployed "host B's first deploy"
[ "$(without_ids "$(chatwoot_fingerprint "$a_ids")")" != "$(without_ids "$a_chatwoot")" ] || fail "host B started with host A's data"
[ "$(people_digest)" != "$a_people" ] || fail "host B's dashboard sign-in is host A's before the restore"
ok "host B starts empty, with secrets and a dashboard password of its own"

agent backups || fail "listing the backups on host B"
[[ "$(tail -n 1 "$work/agent.log")" == "$name" ]] || fail "host B does not list host A's backup: $(tail -n 3 "$work/agent.log")"
agent restore "$name" --yes || fail "the restore on host B"
expect_eq "$(field outcome backup-status)" restored "the restore's outcome"
listed=$(aws --region ap-southeast-2 s3api list-objects-v2 --bucket "$bucket" --prefix demo/ --query 'Contents[].Key' --output text | wc -w)
expect_eq "$listed" 2 "backups in the bucket after the restore (host A's, and host B's from just before it)"
[ ! -e "$work/b/checkout/deploy/demo/.local/before-restore.tar" ] || fail "before-restore.tar is kept after a restore that passed"
ok "inbox-core-deploy restore backs host B up first, downloads host A's backup and brings host B up with it, past the smoke test"

expect_eq "$(without_ids "$(chatwoot_fingerprint "$a_ids")")" "$(without_ids "$a_chatwoot")" "Chatwoot's data on host B"
ok "host B has host A's conversations, messages, users, stored file and the bot secret A's encryption keys protect"
b_service=$(service_fingerprint)
# The restore's smoke test adds its own conversation: at least A's rows.
while IFS='=' read -r table a_count; do
  [ "$table" != audit ] || continue
  b_count=$(sed -n "s/^${table}=//p" <<<"$b_service")
  [ "${b_count:-0}" -ge "$a_count" ] || fail "the service's ${table} on host B has ${b_count:-0} rows, host A had ${a_count}"
done <<<"$a_service"
expect_eq "$(people_digest)" "$a_people" "the dashboard sign-in on host B"
signin=$(demo signin 2>&1) || fail "the dashboard sign-in on host B: ${signin}"
[[ "$signin" == *"the file's password is the administrator's"* ]] || fail "Chatwoot refuses host A's sign-in: ${signin}"
ok "host B keeps host A's service data and audit records, and Chatwoot takes host A's dashboard sign-in"

a_audit=$(sed -n 's/^audit=//p' <<<"$a_service")
b_prefix=$(compose exec -T inbox-core /app/.venv/bin/python -c "
import hashlib
data = open('/data/audit/audit.jsonl', 'rb').read()
lines = data.splitlines(keepends=True)
for n in range(len(lines) + 1):
    if hashlib.sha256(b''.join(lines[:n])).hexdigest()[:16] == '${a_audit}':
        print('found')
        break
")
expect_eq "$b_prefix" found "host A's audit records at the start of host B's"
ok "host A's audit records are the first records on host B"

echo "all ${passed} backup end-to-end checks passed"
