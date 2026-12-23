#!/usr/bin/env bash
# The multi-client host's backups, checks and alerts, end to end on Docker
# (docs/hosted.md#backups-checks-and-alerts): real containers and a real Chatwoot
# with two made-up clients. The backup store is a folder, the webhooks are a local
# listener, and the spend readings and host readings are files: nothing leaves
# this machine and no model is called.
#
#   ./deploy/tests/hosted_ops_e2e.sh
#
# HOSTED_E2E_IMAGE names an inbox-core image built from this checkout (the report
# command is new). About
# 3 GB of memory and 10 minutes.
# The report command is new, so the demo image will not do: build one from this checkout first,
# for instance `docker build -f deploy/chatwoot/Dockerfile -t ic-e2e/base:ops .`.
HOSTED_E2E_IMAGE=${HOSTED_E2E_IMAGE:-ic-e2e/base:ops}
export HOSTED_E2E_IMAGE
# Charlie is added before the first backup and removed after it; delta is in the list from the
# start but given its model key (so it is added) only after the backup.
E2E_CLIENT_SPECS=("e2ealpha:Alpine Hiking Club:ALPHA-FACT" "e2ebravo:Bravo Bike Hire:BRAVO-FACT"
  "e2echarlie:Charlie Choir:CHARLIE-FACT" "e2edelta:Delta Dance School:DELTA-FACT")
# shellcheck source=deploy/tests/hosted_e2e_lib.sh
. "$(dirname "$0")/hosted_e2e_lib.sh"
export CHECK_AFTER_CHANGE=off

# --- stand-ins: the backup store, the webhooks, the readings ------------------------
hooks=$work/hooks
mkdir -p "$hooks" "$work/store"
export STORE_DIR=$work/store
cat > "$work/store.sh" <<'SH'
#!/usr/bin/env bash
# put NAME FILE | get NAME FILE | list: a folder as the backup bucket, with no delete command.
case "$1" in
  put) mkdir -p "$(dirname "$STORE_DIR/$2")"; cp -- "$3" "$STORE_DIR/$2" ;;
  get) cp -- "$STORE_DIR/$2" "$3" ;;
  list) (cd "$STORE_DIR" && find . -type f | sed 's|^\./||') ;;
  *) exit 2 ;;
esac
SH
chmod +x "$work/store.sh"
cat > "$work/listener.py" <<'PY'
import sys, json
from http.server import BaseHTTPRequestHandler, HTTPServer
port, folder = int(sys.argv[1]), sys.argv[2]
class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with open(f"{folder}/{self.path.strip('/').replace('/', '_')}.log", "a") as log:
            log.write(body["content"] + "\n")
        self.send_response(204)
        self.end_headers()
    def log_message(self, *args):
        pass
HTTPServer(("127.0.0.1", port), Handler).serve_forever()
PY
hookport=${HOSTED_E2E_HOOK_PORT:-18090}
python3 "$work/listener.py" "$hookport" "$hooks" &
listener=$!
# cleanup reads the script's own exit status, which the kill and its `|| true` would replace.
stop_listener_and_clean() {
  local exit_status=$?
  kill "$listener" 2>/dev/null || true
  (exit "$exit_status")
  cleanup
}
trap stop_listener_and_clean EXIT
hook() { cat "$hooks/$1.log" 2>/dev/null || true; }
hook_count() { hook "$1" | grep -c . || true; }
spend_count() { hook "$1" | grep -c "model spend" || true; }

echo 0.00 > "$work/spend-today"
cat > "$work/spend.sh" <<'SH'
#!/usr/bin/env bash
# SPEND_COMMAND NAME WINDOW: a fixed reading per window, and none for an unknown one.
case "$2" in
  today) cat "$WORK/spend-today" ;;
  2026-12-21) echo 1.25 ;;
  2026-12) echo 12.50 ;;
  *) exit 1 ;;
esac
SH
cat > "$work/readings.sh" <<'SH'
#!/usr/bin/env bash
printf 'memory %s\ndisk %s\n' "$(cat "$WORK/memory")" "$(cat "$WORK/disk")"
SH
chmod +x "$work/spend.sh" "$work/readings.sh"
export WORK=$work
echo 40 > "$work/memory"; echo 40 > "$work/disk"
cat >> "$work/host.conf" <<CONF
BACKUP_COMMAND=$work/store.sh
SPEND_COMMAND=$work/spend.sh
HOST_READINGS_COMMAND=$work/readings.sh
CHECK_TIMEOUT=600
CONF
put inbox-core/hosted/host/ALERT_URL "http://127.0.0.1:$hookport/vnlabs"
for name in e2ealpha e2ebravo e2echarlie e2edelta; do
  [ "$name" = e2edelta ] || put "inbox-core/hosted/clients/$name/INBOX_CORE_MODEL_API_KEY" "sk-e2e-gateway-key-${name}-0000000000"
  put "inbox-core/hosted/clients/$name/INBOX_CORE_ALERT_URL" "http://127.0.0.1:$hookport/client-$name"
done
# Alpha has a daily cap, which the spend alerts are measured against.
(
  cd "$work" && rm -rf list-edit && git clone --quiet "$work/list.git" list-edit && cd list-edit
  printf '\n[limits]\ndaily_cap_usd = 8\n' >> clients/e2ealpha/hosting.toml
  git add -A && git commit --quiet -m "alpha has a daily cap" && git push --quiet origin HEAD:main
)

# --- two clients up -----------------------------------------------------------------
echo "--- run: installs the stack and adds the two clients"
hostcmd run || fail "the first run failed"
state=$work/state
started() { docker inspect -f '{{.State.StartedAt}}' "ic-$1"; }
status() { curl -s -o /dev/null -m 10 -w '%{http_code}' -H "Host: $1" "http://127.0.0.1:$port$2"; }
rails() { docker compose -p "$project" exec -T rails bundle exec rails runner "$1" 2>/dev/null | tail -n 1; }
token() { sed -n "s/^$2=//p" "$state/clients/$1/tokens.env"; }
in_client() { local name=$1; shift; docker exec "ic-$name" sh -c "$*"; }
[ "$(status "e2ealpha.$domain" /tab)" = 200 ] && [ "$(status "e2ebravo.$domain" /tab)" = 200 ] || fail "a client is not up"
grep -q "^INBOX_CORE_ALERT_URL=http://127.0.0.1:$hookport/client-e2ealpha\$" "$state/clients/e2ealpha/service.env" \
  || fail "alpha's own webhook is not in its service's settings"
! grep -q "client-e2ebravo" "$state/clients/e2ealpha/service.env" || fail "alpha's service has bravo's webhook"
ok "each client's service is given its own webhook from Parameter Store, for hand-off and held-draft alerts"
[ "$(hook vnlabs | grep -c 'client e2ealpha: added\.')" = 1 ] && [ "$(hook vnlabs | grep -c 'client e2ebravo: added\.')" = 1 ] \
  || fail "VN Labs did not hear each client was added: $(hook vnlabs)"
ok "VN Labs' webhook hears each client's deploy outcome, by client"

# --- backups: Chatwoot whole, each client alone --------------------------------------
in_client e2ealpha 'echo ALPHA-DATA-1 > /data/marker'
in_client e2ealpha 'mkdir -p /data/audit && echo "{\"at\": \"2026-01-01T00:00:00\", \"decision\": \"answered\"}" > /data/audit/audit.jsonl'
in_client e2ebravo 'echo BRAVO-DATA-1 > /data/marker'
hostcmd set-mode e2ealpha auto || fail "set-mode failed"
hostcmd follow-client e2ealpha main || fail "follow-client failed"
cp "$state/clients/e2ealpha/secrets.env" "$work/alpha-secrets.before"
for name in e2ealpha e2ebravo; do
  rails "Contact.create!(account: Account.find($(token $name CHATWOOT_ACCOUNT_ID)), name: 'Before-backup contact')" >/dev/null
done
hostcmd backup || fail "the backup failed"
store_keys=$(cd "$STORE_DIR" && find . -type f | sed 's|^\./||' | sort)
[[ "$(grep -c '^chatwoot/[0-9TZ]*\.tar$' <<<"$store_keys")" = 1 ]] || fail "no Chatwoot archive under chatwoot/: $store_keys"
for name in e2ealpha e2ebravo e2echarlie; do
  [[ "$(grep -c "^clients/$name/[0-9TZ]*\.tar\$" <<<"$store_keys")" = 1 ]] || fail "no archive under clients/$name/: $store_keys"
done
[ "$(wc -l <<<"$store_keys")" = 4 ] || fail "something else was written to the store: $store_keys"
ok "one backup writes the shared Chatwoot under chatwoot/ and each client under clients/<name>/"
for key in $store_keys; do
  members=$(tar -tf "$STORE_DIR/$key" | sort | paste -sd ' ')
  case "$key" in
    chatwoot/*) [ "$members" = "chatwoot.dump chatwoot.env manifest.json people.env storage.tar" ] || fail "the Chatwoot archive holds: $members" ;;
    *) [ "$members" = "manifest.json people.env secrets.env service.tar state.tar tokens.env" ] || fail "a client archive holds: $members" ;;
  esac
done
[ "$(tar -xOf "$STORE_DIR"/clients/e2ealpha/*.tar state.tar | tar -t | sort | paste -sd ' ')" = 'branch mode' ] || fail "alpha's modes and followed branch are not in its archive"
ok "a client's archive holds its service data, secrets, tokens, modes and followed branch; Chatwoot's holds its database and files"
[ "$(hook vnlabs | grep -c 'client e2ealpha: backed-up\.')" = 1 ] && [ "$(hook vnlabs | grep -c 'client chatwoot: backed-up\.')" = 1 ] \
  || fail "VN Labs did not hear each backup once: $(hook vnlabs)"
sleep 1; hostcmd backup || fail "the second backup failed"
[ "$(hook vnlabs | grep -c 'backed-up\.')" = 4 ] || fail "a repeated backup spoke again: $(hook vnlabs | grep -c 'backed-up\.')"
[ "$(find "$STORE_DIR" -type f | wc -l)" = 8 ] || fail "the second backup did not add its archives"
ok "VN Labs hears a backup outcome when it changes, not every six hours"

# --- restoring one client alone ---------------------------------------------------------
bravo_started=$(started e2ebravo)
in_client e2ealpha 'echo ALPHA-DATA-2 > /data/marker'
in_client e2ealpha 'echo "{\"at\": \"2026-01-02T00:00:00\", \"decision\": \"answered\"}" >> /data/audit/audit.jsonl'
first_commit=$(git -C "$work/list-edit" rev-parse HEAD~1)
hostcmd set-client e2ealpha "$first_commit" || fail "set-client failed"
[ -f "$state/clients/e2ealpha/commit" ] || fail "setup: alpha is not pinned to a commit"
hostcmd set-mode e2ealpha off || fail "set-mode failed"
hostcmd follow-client e2ealpha default || fail "follow-client failed"
sed -i 's/^INBOX_CORE_TAB_SECRET=.*/INBOX_CORE_TAB_SECRET=changed/' "$state/clients/e2ealpha/secrets.env"
in_client e2ebravo 'echo BRAVO-DATA-2 > /data/marker'
newest_alpha=$(cd "$STORE_DIR" && find clients/e2ealpha -name '*.tar' | sort | tail -n 1)
# Refused before anything is stopped: another client's archive, a damaged one.
alpha_started=$(started e2ealpha)
if hostcmd restore client e2ealpha "$(cd "$STORE_DIR" && find clients/e2ebravo -name '*.tar' | sort | tail -n 1)" --yes 2>/dev/null; then fail "alpha was restored from bravo's backup"; fi
cp "$STORE_DIR/$newest_alpha" "$work/damaged.tar"
python3 - "$work/damaged.tar" <<'PY'
import sys
data = bytearray(open(sys.argv[1], "rb").read())
data[data.index(b"ALPHA") if b"ALPHA" in data else 2000] ^= 1
data[len(data) // 2] ^= 1
open(sys.argv[1], "wb").write(data)
PY
if hostcmd restore client e2ealpha "$work/damaged.tar" --yes 2>/dev/null; then fail "a damaged backup was restored"; fi
[ "$(started e2ealpha)" = "$alpha_started" ] && [ "$(in_client e2ealpha 'cat /data/marker')" = ALPHA-DATA-2 ] || fail "a refused restore changed alpha"
# Declined (no --yes, no terminal): nothing changes and no opened archive is left behind.
if hostcmd restore client e2ealpha latest </dev/null 2>/dev/null; then fail "a restore went on without a yes"; fi
[ -z "$(find "$state" -maxdepth 1 -name 'restore.*')" ] || fail "a declined restore left its opened archive in the state folder"
[ "$(in_client e2ealpha 'cat /data/marker')" = ALPHA-DATA-2 ] || fail "a declined restore changed alpha"
ok "another client's backup and a damaged one are refused before anything is stopped"
hostcmd restore client e2ealpha latest --yes || fail "the restore failed"
[ "$(in_client e2ealpha 'cat /data/marker')" = ALPHA-DATA-1 ] || fail "alpha's data is not as it was backed up"
[ "$(cat "$state/clients/e2ealpha/mode")" = auto ] && [ "$(cat "$state/clients/e2ealpha/branch")" = main ] || fail "alpha's modes and followed branch are not as backed up"
cmp -s "$work/alpha-secrets.before" "$state/clients/e2ealpha/secrets.env" || fail "alpha's generated secrets are not as backed up"
[ "$(status "e2ealpha.$domain" /tab)" = 200 ] || fail "alpha does not answer after its restore"
[ "$(in_client e2ealpha 'wc -l < /data/audit/audit.jsonl')" = 1 ] || fail "alpha's audit records are not as backed up"
[ ! -f "$state/clients/e2ealpha/commit" ] || fail "alpha is still pinned to the commit it was moved to"
[ "$(find "$state/clients/e2ealpha" -name 'before-restore-*.tar' -size +0 | wc -l)" = 1 ] || fail "what alpha held before the restore was not kept in a file of its own"
[ "$(started e2ebravo)" = "$bravo_started" ] || fail "restoring alpha restarted bravo"
[ "$(in_client e2ebravo 'cat /data/marker')" = BRAVO-DATA-2 ] || fail "restoring alpha changed bravo's data"
[ "$(hook vnlabs | grep -c 'client e2ealpha: restored\.')" = 1 ] || fail "VN Labs did not hear the restore"
ok "one client restores alone: its data, audit records, secrets, modes, commit and followed branch are as backed up, and the other client is not restarted or changed"

# --- restoring Chatwoot rolls back every client -------------------------------------------
# Charlie is removed and delta added after the backup: the restore brings charlie's account back
# (it is deleted again) and delta's account is gone (delta is paused, never writing into another's).
for name in e2ealpha e2ebravo; do
  rails "Contact.create!(account: Account.find($(token $name CHATWOOT_ACCOUNT_ID)), name: 'After-backup contact')" >/dev/null
done
charlie_account=$(token e2echarlie CHATWOOT_ACCOUNT_ID)
hostcmd remove e2echarlie --yes || fail "the removal of charlie failed"
put inbox-core/hosted/clients/e2edelta/INBOX_CORE_MODEL_API_KEY "sk-e2e-gateway-key-e2edelta-0000000000"
hostcmd add e2edelta || fail "adding delta failed"
delta_account=$(token e2edelta CHATWOOT_ACCOUNT_ID)
[ -n "$delta_account" ] && [ "$delta_account" -gt "$charlie_account" ] || fail "setup: delta's account $delta_account, charlie's $charlie_account"
newest_chatwoot=$(cd "$STORE_DIR" && find chatwoot -name '*.tar' | sort | tail -n 1)
# A backup from a newer Chatwoot than this release's is refused with nothing stopped.
python3 - "$STORE_DIR/$newest_chatwoot" "$work/newer.tar" <<'PY'
import io, json, sys, tarfile
src, out = sys.argv[1:]
with tarfile.open(src) as tin, tarfile.open(out, "w") as tout:
    for info in tin:
        data = tin.extractfile(info).read()
        if info.name == "manifest.json":
            manifest = json.loads(data)
            manifest["schema_version"] = "99999999999999"
            data = json.dumps(manifest).encode()
            info.size = len(data)
        tout.addfile(info, io.BytesIO(data))
PY
bravo_started=$(started e2ebravo)
if hostcmd restore chatwoot "$work/newer.tar" --yes 2>/dev/null; then fail "a backup from a newer Chatwoot was restored"; fi
[ "$(started e2ebravo)" = "$bravo_started" ] || fail "a refused Chatwoot restore stopped a client"
ok "a Chatwoot backup from a newer Chatwoot is refused before anything is stopped"
contacts() { rails "puts Contact.where(account_id: $(token "$1" CHATWOOT_ACCOUNT_ID)).pluck(:name).sort.join('|')"; }
accounts() { rails "puts Account.order(:id).pluck(:id, :name).map { |a| a.join(':') }.join('|')"; }
[ "$(contacts e2ealpha)" = "After-backup contact|Before-backup contact" ] || fail "setup: $(contacts e2ealpha)"
hostcmd restore chatwoot latest --yes || fail "the Chatwoot restore failed"
for name in e2ealpha e2ebravo; do
  [ "$(contacts $name)" = "Before-backup contact" ] || fail "$name's Chatwoot data is not as backed up: $(contacts $name)"
  [ "$(status "$name.$domain" /tab)" = 200 ] || fail "$name does not answer after Chatwoot was restored"
done
[ "$(started e2ebravo)" != "$bravo_started" ] || fail "a Chatwoot restore left a client running through it"
[ "$(find "$state" -maxdepth 1 -name 'before-restore-chatwoot-*.tar' -size +0 | wc -l)" = 1 ] || fail "what Chatwoot held before the restore was not kept in a file of its own"
[ "$(hook vnlabs | grep -c 'client chatwoot: restored\.')" = 1 ] || fail "VN Labs did not hear the Chatwoot restore"
ok "restoring Chatwoot puts every client's conversations and contacts back to the backup, and each client passes its gate again"
grep -q 'Charlie Choir' <<<"$(accounts)" && fail "charlie's account came back and stayed: $(accounts)"
ok "a client removed after the backup does not come back with the restore"
[ -f "$state/clients/e2edelta/paused" ] && [ -z "$(token e2edelta CHATWOOT_ACCOUNT_ID)" ] || fail "delta, added after the backup, is not paused with its account forgotten"
[ "$(status "e2edelta.$domain" /tab)" != 200 ] || fail "delta is still routed"
grep -q 'client e2edelta: failed\.' <<<"$(hook vnlabs)" || fail "VN Labs did not hear delta needs attention"
probe=$(rails "puts Account.create!(name: 'Probe account').id")
[ "$probe" -gt "$delta_account" ] || fail "a new account took id $probe, not past delta's $delta_account"
rails "Account.find($probe).destroy!" >/dev/null
hostcmd remove e2edelta --yes || fail "the removal of delta failed"
[ "$(contacts e2ealpha)" = "Before-backup contact" ] || fail "removing delta changed alpha's data"
ok "a client added after the backup is paused and cannot reach another account, and the next new account does not take its id"
# With the database down nothing can be kept first: the restore goes on once told to, and an earlier copy stays.
docker stop "${project}-postgres-1" >/dev/null
hostcmd restore chatwoot latest --yes || fail "the Chatwoot restore with its database down failed"
for name in e2ealpha e2ebravo; do
  [ "$(contacts $name)" = "Before-backup contact" ] || fail "$name's data after the second restore: $(contacts $name)"
  [ "$(status "$name.$domain" /tab)" = 200 ] || fail "$name does not answer after the second restore"
done
[ "$(find "$state" -maxdepth 1 -name 'before-restore-chatwoot-*.tar' -size +0 | wc -l)" = 1 ] || fail "the earlier copy was overwritten or a copy was invented"
ok "a restore with Chatwoot's database down goes on, and never overwrites an earlier copy"
# When the restored accounts cannot be read nothing is started on unchecked ids: a docker shim
# fails that one query.
mkdir -p "$work/shim"
cat > "$work/shim/docker" <<SH
#!/usr/bin/env bash
case "\$*" in *'select id, name from accounts'*) exit 1 ;; esac
exec $(command -v docker) "\$@"
SH
chmod +x "$work/shim/docker"
if PATH=$work/shim:$PATH hostcmd restore chatwoot latest --yes 2>/dev/null; then fail "a restore went on although its accounts could not be read"; fi
for name in e2ealpha e2ebravo; do
  [ "$(status "$name.$domain" /tab)" != 200 ] || fail "$name was started although the restored accounts could not be read"
done
grep -q 'accounts could not be read, so every client is left stopped' <<<"$(hook vnlabs)" || fail "VN Labs was not told the clients were left stopped"
hostcmd restore chatwoot latest --yes || fail "the restore that follows failed"
for name in e2ealpha e2ebravo; do
  [ "$(status "$name.$domain" /tab)" = 200 ] || fail "$name does not answer after the restore that followed"
done
ok "restored accounts that cannot be read leave every client stopped and VN Labs told, and a restore after it brings them back"

# --- checks: daily, after a change, and a failing client alone ------------------------------
echo "--- check: the daily channel check of every client"
hostcmd check || fail "the daily check failed"
for name in e2ealpha e2ebravo; do
  grep -q ' check-passed ' "$state/clients/$name/check-status" || fail "$name has no passed check: $(cat "$state/clients/$name/check-status")"
done
[ "$(hook vnlabs | grep -c 'check-passed\.')" = 2 ] || fail "VN Labs did not hear each client's check once"
ok "the daily check asks each client's question on its channels, and VN Labs hears each outcome by client"
CHECK_AFTER_CHANGE=on hostcmd set-mode e2ebravo off || fail "set-mode failed"
grep -q 'e2ebravo check-passed' <<<"$(tail -n 2 "$state/history.log")" || fail "no check followed the change: $(tail -n 3 "$state/history.log")"
ok "a change to a client is followed by a check of that client"
docker stop ic-e2ebravo >/dev/null
if hostcmd check 2>/dev/null; then fail "a check of a stopped client passed"; fi
grep -q ' check-failed ' "$state/clients/e2ebravo/check-status" || fail "no failed check for bravo"
grep -q ' check-passed ' "$state/clients/e2ealpha/check-status" || fail "alpha's check was not made beside bravo's failure"
[ "$(hook vnlabs | grep -c 'client e2ebravo: check-failed\.')" = 1 ] || fail "VN Labs did not hear bravo's failed check once"
if hostcmd check e2ebravo 2>/dev/null; then fail "the second check passed"; fi
[ "$(hook vnlabs | grep -c 'client e2ebravo: check-failed\.')" = 1 ] || fail "a repeated failure spoke again"
docker start ic-e2ebravo >/dev/null
for _ in $(seq 30); do [ "$(status "e2ebravo.$domain" /tab)" = 200 ] && break; sleep 1; done
hostcmd check e2ebravo || fail "bravo's check did not pass once it was back"
[ "$(hook vnlabs | grep -c 'client e2ebravo: check-passed\.')" = 2 ] || fail "VN Labs did not hear bravo recover"
ok "a failing client is alerted once while it fails and again when it recovers, and the other client is still checked"

# --- spend alerts, the daily summary, the monthly report, the host --------------------------
echo "--- watch"
export HOST_NOW=2026-12-21T08:00:00Z
hostcmd watch || fail "watch failed"
echo 4.00 > "$work/spend-today"
hostcmd watch || fail "watch failed"
[ "$(spend_count client-e2ealpha)" = 1 ] || fail "alpha did not hear the 50 percent alert once: $(hook client-e2ealpha)"
grep -qx 'inbox-core e2ealpha: model spend has reached 50 percent of the daily cap (4.00 of 8.00 US dollars)' <<<"$(hook client-e2ealpha)" \
  || fail "the 50 percent alert's words: $(hook client-e2ealpha)"
hostcmd watch || fail "watch failed"
[ "$(spend_count client-e2ealpha)" = 1 ] || fail "the 50 percent alert was sent again"
echo 6.50 > "$work/spend-today"
hostcmd watch || fail "watch failed"
grep -qx 'inbox-core e2ealpha: model spend has reached 80 percent of the daily cap (6.50 of 8.00 US dollars)' <<<"$(hook client-e2ealpha)" \
  || fail "the 80 percent alert's words: $(hook client-e2ealpha)"
[ "$(spend_count client-e2ealpha)" = 2 ] || fail "the 80 percent alert was not sent once"
# Bravo sets no cap, so the gateway's default of 1 US dollar is the cap its alerts are measured against.
[ "$(spend_count client-e2ebravo)" = 2 ] || fail "bravo did not hear 50 and 80 percent of the default cap once each: $(hook client-e2ebravo)"
grep -qx 'inbox-core e2ebravo: model spend has reached 80 percent of the daily cap (4.00 of 1.00 US dollars)' <<<"$(hook client-e2ebravo)" \
  || fail "the alert for a client with the default cap: $(hook client-e2ebravo)"
ok "a client with a daily cap hears 50 and 80 percent once each on its own webhook; one without a cap of its own is measured against the gateway's default"

# shellcheck disable=SC2016 # the shell inside the container expands $d and $RANDOM
in_client e2ealpha 'mkdir -p /data/audit && for d in answered answered answered answer_held handed_off; do printf "{\"at\": \"2026-12-21T10:00:00\", \"decision\": \"$d\", \"handoff_failures\": [], \"channel\": \"chatwoot\", \"thread_key\": \"1\", \"message_id\": \"m-$d-$RANDOM\", \"conversation_id\": 1}\n" >> /data/audit/audit.jsonl; done'
export HOST_NOW=2026-12-22T08:00:00Z
hostcmd watch || fail "watch failed"
grep -q '^inbox-core e2ealpha: summary for 2026-12-21: 5 messages, 3 answered, 1 held, 1 handed off, 0 drafts sent as written, cost 1.25 US dollars$' <<<"$(hook client-e2ealpha)" \
  || fail "the daily summary: $(hook client-e2ealpha)"
before=$(hook_count client-e2ealpha)
hostcmd watch || fail "watch failed"
[ "$(hook_count client-e2ealpha)" = "$before" ] || fail "the daily summary was sent twice"
ok "the day's summary of messages, answered, held, handed off, drafts sent as written and cost goes out once"
export HOST_NOW=2027-01-02T08:00:00Z
hostcmd watch || fail "watch failed"
grep -Eq '^inbox-core e2ealpha: monthly report for 2026-12: [0-9]+ messages, [0-9]+ answered, [0-9]+ held, [0-9]+ handed off, [0-9]+ drafts sent as written, cost 12.50 US dollars$' <<<"$(hook client-e2ealpha)" \
  || fail "the monthly report: $(hook client-e2ealpha)"
grep -Eq ': [5-9] messages|: [1-9][0-9]+ messages' <<<"$(hook client-e2ealpha | grep -E 'monthly report')" || fail "the monthly report lacks the five messages of the 21st"
ok "a monthly report of the month before goes out once, with its cost"
# An alert address that is not Discord's is told to VN Labs once, however many alerts follow and
# whatever deploy outcome comes between.
slack=https://hooks.slack.com/services/T0/B0/XXXX
refuse() { sed -i "s|^INBOX_CORE_ALERT_URL=.*|INBOX_CORE_ALERT_URL=$slack|" "$state/clients/e2ealpha/service.env"; }
refusals() { grep -c 'client e2ealpha: alert-address-refused\.' <<<"$(hook vnlabs)" || true; }
export HOST_NOW=2027-01-03T08:00:00Z
refuse; hostcmd watch || fail "watch failed"
[ "$(refusals)" = 1 ] || fail "VN Labs did not hear the refused address once: $(refusals)"
hostcmd set-mode e2ealpha default || fail "set-mode failed"
refuse; hostcmd watch || fail "watch failed"
[ "$(refusals)" = 1 ] || fail "the refused address was told again after a deploy outcome: $(refusals)"
ok "an alert address that is not Discord's is told to VN Labs once and nothing is sent to it"
unset HOST_NOW

# Hook bodies never hold what a visitor wrote, nor a client's fact.
if grep -Eqi 'ALPHA-FACT|BRAVO-FACT|organisation do|open' <<<"$(cat "$hooks"/*.log)"; then fail "a webhook message holds conversation text: $(cat "$hooks"/*.log | grep -Ei 'FACT|organisation do|open')"; fi
ok "no webhook message holds message text or a client's knowledge"

echo 79 > "$work/memory"; hostcmd watch
before=$(hook vnlabs | grep -c 'percent' || true)
[ "$before" = 0 ] || fail "VN Labs heard of memory at 79 percent"
echo 81 > "$work/memory"; echo 95 > "$work/disk"
hostcmd watch
hostcmd watch
grep -qx "inbox-core hosted $(uname -n): memory is at 81 percent, above the 80 percent limit" <<<"$(hook vnlabs)" || fail "the memory alert: $(hook vnlabs | grep percent)"
grep -qx "inbox-core hosted $(uname -n): disk is at 95 percent, above the 80 percent limit" <<<"$(hook vnlabs)" || fail "the disk alert: $(hook vnlabs | grep percent)"
[ "$(hook vnlabs | grep -c 'percent')" = 2 ] || fail "a host alert repeated: $(hook vnlabs | grep percent)"
echo 50 > "$work/memory"; hostcmd watch
grep -qx "inbox-core hosted $(uname -n): memory is back to 50 percent" <<<"$(hook vnlabs)" || fail "no recovery: $(hook vnlabs | grep percent)"
ok "VN Labs hears host memory and disk above 80 percent once each, and the recovery"

# --- a run that does not hold the lock runs nothing; a failing run still watches the host -------
printf 'e2ealpha\n' >> "$state/check-pending"
( flock 9; sleep 15 ) 9>"$state/lock" &
holder=$!
sleep 2
hostcmd run >/dev/null 2>&1 || true
[ -s "$state/check-pending" ] || fail "a run that found another in progress ran the pending checks"
wait "$holder"
: > "$state/check-pending"
echo 50 > "$work/disk"; hostcmd watch
echo 97 > "$work/disk"
sed "s|^LIST_REPOSITORY=.*|LIST_REPOSITORY=$work/missing.git|" "$work/host.conf" > "$work/host-bad.conf"
if INBOX_CORE_HOST_CONF=$work/host-bad.conf hostcmd run >/dev/null 2>&1; then fail "a run with no readable list succeeded"; fi
grep -qx "inbox-core hosted $(uname -n): disk is at 97 percent, above the 80 percent limit" <<<"$(hook vnlabs)" || fail "a failing run skipped the host watch: $(hook vnlabs | grep percent | tail -n 2)"
ok "a run that finds another in progress runs nothing, and a failing run still raises the host's alerts"

# --- removal: no more backups, the earlier ones are left to expire -------------------------------
before=$(find "$STORE_DIR" -type f -path '*e2ebravo*' | wc -l)
hostcmd remove e2ebravo --yes || fail "the removal failed"
hostcmd backup || fail "the backup after a removal failed"
[ "$(find "$STORE_DIR" -type f -path '*e2ebravo*' | wc -l)" = "$before" ] || fail "a removed client was backed up again"
[ "$(find "$STORE_DIR" -type f -path '*e2ealpha*' | wc -l)" -ge 3 ] || fail "alpha was not backed up after bravo's removal"
grep -q 'client e2ebravo: removed\..*backups expire' <<<"$(hook vnlabs)" || fail "VN Labs did not hear the removal: $(hook vnlabs | tail -n 3)"
ok "a removed client is backed up no more; its earlier backups stay for the bucket's lifecycle rule to expire"

summary
