#!/usr/bin/env bash
# Behaviour tests for the backups around the bundle: the deploy agent's backup,
# backups and restore commands (deploy/gitops/inbox-core-deploy), the S3 backup
# command (deploy/aws/files/backup-s3.sh) and the script that sets backups up on
# a host (deploy/gitops/enable-backups.sh, also through bootstrap.sh).
#
# The agent runs against a local git remote whose deploy/demo/demo.sh is a
# stand-in that records each call; the backup command is a stand-in that keeps
# archives in a directory, and the AWS CLI is a stand-in that records its
# arguments. Nothing here touches Docker, a network or a cloud: CI runs it in a
# plain ubuntu:24.04 container, as agent_test.sh. deploy/tests/backup_e2e.sh
# runs the real bundle and the real AWS CLI.
#
#   ./deploy/tests/backup_agent_test.sh
#
# It needs bash, git, flock, timeout and python3, and runs as any user.
set -euo pipefail

src=$(cd "$(dirname "$0")/../.." && pwd)
agent=$src/deploy/gitops/inbox-core-deploy
s3=$src/deploy/aws/files/backup-s3.sh
enable=$src/deploy/gitops/enable-backups.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

passed=0
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { passed=$((passed + 1)); echo "ok   $*"; }
expect_eq() { [ "$1" = "$2" ] || fail "$3: expected '$2', got '$1'"; }

export GIT_CONFIG_GLOBAL=$work/gitconfig GIT_CONFIG_NOSYSTEM=1
git config --global user.email "test@example.com"
git config --global user.name "test"
git config --global init.defaultBranch main
git config --global advice.detachedHead false
# No background housekeeping in any repository here. From git 2.54 a commit,
# fetch or push starts a detached commit-graph write, and a local clone that
# hardlinks the objects folder meanwhile fails with "hardlink different from
# source". Ubuntu 24.04's git 2.43 runs gc --auto after a push, which only
# gc.auto 0 turns off.
git config --global maintenance.auto false
git config --global gc.auto 0

# --- a remote with one release whose demo.sh is a stand-in --------------------
git init --quiet --bare "$work/origin.git"
git clone --quiet "$work/origin.git" "$work/dev" 2>/dev/null
mkdir -p "$work/dev/deploy/demo"
cat > "$work/dev/deploy/demo/demo.sh" <<'STUB'
#!/usr/bin/env bash
# Stand-in for the bundle: records each call; backup writes the stack's data
# ($TEST_DATA) to FILE (exit 3 with no database running), restore keeps the
# stack's data in .local/before-restore.tar and makes FILE's content the
# stack's data.
set -eu
echo "$*" >> "$TEST_CALLS"
echo "demo.sh $*" >> "$TEST_ORDER"
[ -f "$DEMO_ENV_FILE" ] || exit 9
case "$1" in
  up) [ ! -f "$TEST_UP_FAILS" ] ;;
  smoke) [ ! -f "$TEST_SMOKE_FAILS" ] ;;
  backup)
    [ ! -f "$TEST_BACKUP_HANGS" ] || sleep 30
    [ ! -f "$TEST_BACKUP_FAILS" ] || exit 1
    [ ! -f "$TEST_DB_DOWN" ] || exit 3
    cp "$TEST_DATA" "$2" ;;
  restore)
    [ "$2" = --yes ] || exit 8
    if [ ! -f "$TEST_DB_DOWN" ]; then
      mkdir -p "$(dirname "$0")/.local"
      cp "$TEST_DATA" "$(dirname "$0")/.local/before-restore.tar"
    fi
    [ ! -f "$TEST_RESTORE_FAILS" ] || exit 1
    cp "$3" "$TEST_DATA" ;;
esac
STUB
chmod +x "$work/dev/deploy/demo/demo.sh"
(cd "$work/dev" && git add -A && git commit --quiet -m release && git tag demo-v0.1.0 \
  && git push --quiet origin HEAD:main demo-v0.1.0 2>/dev/null)
git clone --quiet "$work/origin.git" "$work/checkout" 2>/dev/null

mkdir -p "$work/etc" "$work/kept"
printf 'DEMO_DOMAIN=demo.example.com\n' > "$work/etc/demo.settings"
cat > "$work/secrets.sh" <<'SECRETS'
#!/usr/bin/env bash
echo "DEMO_TUNNEL_TOKEN='test-token'"
[ ! -s "$TEST_ALERT_URL" ] || echo "DEMO_ALERT_URL='$(cat "$TEST_ALERT_URL")'"
SECRETS
# Stand-in BACKUP_COMMAND: keeps each archive as a file under $TEST_KEPT.
cat > "$work/keep.sh" <<'KEEP'
#!/usr/bin/env bash
set -eu
echo "$*" >> "$TEST_KEEP_CALLS"
echo "keep $*" >> "$TEST_ORDER"
case "$1" in
  put) [ ! -f "$TEST_PUT_FAILS" ] || exit 1; cp "$3" "$TEST_KEPT/$2" ;;
  get) cp "$TEST_KEPT/$2" "$3" ;;
  list) ls "$TEST_KEPT" ;;
esac
KEEP
chmod +x "$work/secrets.sh" "$work/keep.sh"

export TEST_CALLS=$work/calls TEST_DATA=$work/data TEST_KEPT=$work/kept TEST_KEEP_CALLS=$work/keep-calls TEST_ORDER=$work/order
for name in UP_FAILS SMOKE_FAILS BACKUP_FAILS BACKUP_HANGS RESTORE_FAILS PUT_FAILS DB_DOWN; do
  export "TEST_${name}=$work/flag-${name,,}"
done
export TEST_ALERT_URL=$work/alert-url TEST_ALERTS=$work/alerts TEST_ALERTS_FAIL=$work/alerts-fail
: > "$TEST_ALERT_URL"
: > "$TEST_ALERTS"
echo "the stack's data, version 1" > "$TEST_DATA"

# A stand-in curl, first on PATH: records where each alert went and what it said.
mkdir -p "$work/bin"
cat > "$work/bin/curl" <<'CURL'
#!/usr/bin/env bash
config=$(cat)
url=$(sed -n 's/^url = "\(.*\)"$/\1/p' <<<"$config")
data=""
while [ $# -gt 0 ]; do
  case "$1" in --data-binary|-d) data=$2; shift 2 ;; *) shift ;; esac
done
printf '%s\t%s\n' "$url" "$data" >> "$TEST_ALERTS"
[ ! -f "$TEST_ALERTS_FAIL" ]
CURL
chmod +x "$work/bin/curl"
export PATH="$work/bin:$PATH"

STATE=$work/state
cat > "$work/deploy.conf" <<CONF
CHECKOUT_DIR=$work/checkout
TAG_PATTERN='demo-v*'
INITIAL_TAG=demo-v0.1.0
SETTINGS_FILE=$work/etc/demo.settings
SECRETS_COMMAND=$work/secrets.sh
ENV_FILE=$work/etc/demo.env
STATE_DIR=$STATE
SMOKE_ATTEMPTS=1
SMOKE_RETRY_SECONDS=0
BACKUP_COMMAND=$work/keep.sh
BACKUP_TIMEOUT=5
BACKUP_LOCK_WAIT=2
CONF
export INBOX_CORE_DEPLOY_CONF=$work/deploy.conf

run_agent() {
  : > "$TEST_CALLS"
  : > "$TEST_KEEP_CALLS"
  : > "$TEST_ORDER"
  set +e
  out=$("$agent" "$@" 2>&1 </dev/null)
  status=$?
  set -e
  calls=$(paste -sd ',' "$TEST_CALLS")
  keep_calls=$(paste -sd ',' "$TEST_KEEP_CALLS")
  order=$(cut -d' ' -f1,2 "$TEST_ORDER" | paste -sd ',' -)
}
before_restore=$work/checkout/deploy/demo/.local/before-restore.tar
backup_field() { grep "^$1=" "$STATE/backup-status" | cut -d= -f2-; }
kept() { find "$TEST_KEPT" -mindepth 1 -printf '%f\n' | sort | paste -sd ' ' -; }
leftovers() { find "$STATE" -maxdepth 1 \( -name 'backup.*' -o -name 'restore.*' \) | paste -sd ' ' -; }
alerts() { grep -c . "$TEST_ALERTS" || true; }

# --- backups --------------------------------------------------------------------
run_agent backup
expect_eq "$status" 0 "a backup before the first deploy"
expect_eq "$calls" "" "demo.sh calls before the first deploy"
expect_eq "$(kept)" "" "backups kept before the first deploy"
[[ "$out" == *"nothing is deployed yet"* ]] || fail "it does not say why nothing was backed up: $out"
ok "before the first deploy there is nothing to back up, and that is not a failure"

run_agent run
expect_eq "$status" 0 "the first deploy"
run_agent backup
expect_eq "$status" 0 "a backup's exit status"
[[ "$calls" =~ ^backup\ ${STATE}/backup\.[A-Za-z0-9]+$ ]] || fail "demo.sh backup was called as: $calls"
name=$(kept)
[[ "$name" =~ ^[0-9]{8}T[0-9]{6}Z-[A-Za-z0-9.-]+\.tar$ ]] || fail "the backup's name: $name"
expect_eq "$keep_calls" "put ${name} ${calls#backup }" "the backup command's call"
cmp -s "$TEST_KEPT/$name" "$TEST_DATA" || fail "what was kept is not what demo.sh backup wrote"
expect_eq "$(leftovers)" "" "files the backup left in the state directory"
expect_eq "$(backup_field outcome)" backed-up "the backup's outcome"
expect_eq "$(backup_field backup)" "$name" "the backup the status names"
grep -q "outcome=backed-up backup=${name} tag=demo-v0.1.0" "$STATE/history.log" || fail "no history line for the backup"
run_agent status
[[ "$out" == *"backup_outcome=backed-up"* && "$out" == *"backup_backup=${name}"* ]] || fail "status does not show the backup: $out"
ok "a backup hands demo.sh backup's archive to the backup command under a dated name, and leaves nothing behind"

hook=https://discord.com/api/webhooks/123456/secret-token-abc
echo "$hook" > "$TEST_ALERT_URL"
run_agent redeploy
: > "$TEST_ALERTS"
touch "$TEST_BACKUP_FAILS"
run_agent backup
expect_eq "$status" 1 "a failed backup's exit status"
expect_eq "$(backup_field outcome)" backup-failed "a failed backup's outcome"
expect_eq "$keep_calls" "" "an archive demo.sh could not write was handed on"
expect_eq "$(leftovers)" "" "files a failed backup left in the state directory"
expect_eq "$(alerts)" 1 "alerts after a failed backup"
IFS=$'\t' read -r sent_to sent_data < "$TEST_ALERTS"
expect_eq "$sent_to" "$hook" "where the alert went"
[[ "$sent_data" == *"inbox-core backup on"*"backup-failed"* ]] || fail "the alert says: $sent_data"
run_agent backup
expect_eq "$(alerts)" 1 "alerts after the same failure again"
for place in "$STATE/history.log" "$STATE/backup-status" "$STATE/status"; do
  grep -q secret-token-abc "$place" && fail "the webhook's token is in $place"
done
[[ "$out" == *secret-token-abc* ]] && fail "the webhook's token is in the agent's output"
rm "$TEST_BACKUP_FAILS"
ok "a failed backup keeps nothing, says so, and is announced once while it repeats; the webhook's token is never logged"

touch "$TEST_PUT_FAILS"
run_agent backup
expect_eq "$status" 1 "a failed upload's exit status"
expect_eq "$(backup_field outcome)" backup-failed "a failed upload's outcome"
[[ "$(backup_field detail)" == *"could not keep the archive"* ]] || fail "a failed upload's detail: $(backup_field detail)"
expect_eq "$(leftovers)" "" "files a failed upload left in the state directory"
rm "$TEST_PUT_FAILS"
sleep 1
run_agent backup
expect_eq "$status" 0 "the backup after the failures"
expect_eq "$(alerts)" 3 "alerts once backups work again"
[[ "$(tail -n 1 "$TEST_ALERTS")" == *"backed-up"* ]] || fail "the recovery alert: $(tail -n 1 "$TEST_ALERTS")"
sleep 1
run_agent backup
expect_eq "$(alerts)" 3 "alerts for an ordinary backup"
ok "a failed upload is a failed backup; the next one that works is announced, once"

touch "$TEST_BACKUP_HANGS"
started=$SECONDS
run_agent backup
expect_eq "$status" 1 "a backup that hangs"
[ $((SECONDS - started)) -lt 20 ] || fail "a hung backup was not stopped at BACKUP_TIMEOUT"
[[ "$(backup_field detail)" == *"longer than 5s"* ]] || fail "a hung backup's detail: $(backup_field detail)"
rm "$TEST_BACKUP_HANGS"
ok "a backup that hangs is stopped after BACKUP_TIMEOUT and reported"

(
  exec 9>"$STATE/lock"
  flock -n 9
  run_agent backup
  expect_eq "$status" 1 "a backup while a deploy holds the lock"
  expect_eq "$calls" "" "demo.sh calls while a deploy holds the lock"
  expect_eq "$(backup_field outcome)" backup-failed "the outcome while a deploy holds the lock"
)
(
  exec 9>"$STATE/lock"
  flock -n 9
  sleep 1
) &
sleep 0.2
run_agent backup
wait
expect_eq "$status" 0 "a backup once a short deploy is done"
expect_eq "$calls" "backup ${calls#backup }" "the backup after waiting"
ok "a backup waits for a deploy in progress, up to BACKUP_LOCK_WAIT, and never runs beside it"

run_agent backups
expect_eq "$status" 0 "listing the backups"
expect_eq "$out" "$(find "$TEST_KEPT" -mindepth 1 -printf '%f\n' | sort -r)" "the list"
[ "$(head -n 1 <<<"$out")" \> "$(tail -n 1 <<<"$out")" ] || fail "the newest backup is not first: $out"
ok "backups lists the backups kept, newest first"

# --- restore --------------------------------------------------------------------
first=$name
echo "the stack's data, version 2" > "$TEST_DATA"
run_agent restore "$first"
expect_eq "$status" 1 "a restore without --yes and without a terminal"
expect_eq "$calls" "" "demo.sh calls by a restore that was not confirmed"
[[ "$out" == *"add --yes"* ]] || fail "it does not say how to confirm: $out"
ok "a restore without a terminal needs --yes"

sleep 1
run_agent restore "$first" --yes
expect_eq "$status" 0 "a restore's exit status"
expect_eq "$order" "keep get,demo.sh backup,keep put,demo.sh restore,demo.sh up,demo.sh smoke" "the order of a restore's steps"
[[ "$calls" =~ ^backup\ ${STATE}/backup\.[A-Za-z0-9]+,restore\ --yes\ ${STATE}/restore\.[A-Za-z0-9]+,up,smoke$ ]] || fail "a restore's demo.sh calls: $calls"
fetched=${calls#*,restore --yes }
before=$(grep -o 'outcome=backed-up backup=[^ ]*' "$STATE/history.log" | tail -n 1 | cut -d= -f3)
[[ "$keep_calls" =~ ^get\ ${first}\ ${fetched%%,*},put\ ${before}\ ${STATE}/backup\.[A-Za-z0-9]+$ ]] || fail "the backup command's calls: $keep_calls"
[ "$before" != "$first" ] || fail "the backup before the restore replaced the one restored"
expect_eq "$(cat "$TEST_KEPT/$before")" "the stack's data, version 2" "what the backup before the restore holds"
expect_eq "$(cat "$TEST_DATA")" "the stack's data, version 1" "the stack's data after the restore"
expect_eq "$(backup_field outcome)" restored "a restore's outcome"
[[ "$(backup_field detail)" == *"inbox-core-deploy restore ${before}"* ]] || fail "the status does not name the way back: $(backup_field detail)"
[[ "$out" == *"inbox-core-deploy restore ${before}"* ]] || fail "the output does not name the way back: $out"
[ ! -e "$before_restore" ] || fail "before-restore.tar is kept after a restore that passed the smoke test"
expect_eq "$(leftovers)" "" "files a restore left in the state directory"
ok "restore backs the demo up first, hands the backup to demo.sh restore, brings the current tag up again gated on the smoke test, and names the way back"

: > "$TEST_ALERTS"
run_agent restore 20991231T000000Z-nothere.tar --yes
expect_eq "$status" 1 "a restore of a backup that is not there"
expect_eq "$calls" "" "demo.sh calls by a restore that could not fetch"
expect_eq "$(backup_field outcome)" restore-failed "the outcome of a restore that could not fetch"
[[ "$(backup_field detail)" == *"nothing was changed"* ]] || fail "its detail: $(backup_field detail)"
expect_eq "$(alerts)" 1 "alerts after a failed restore"
ok "a backup that cannot be fetched changes nothing, and is announced"

echo "the stack's data, version 3" > "$TEST_DATA"
for flag in "$TEST_BACKUP_FAILS" "$TEST_PUT_FAILS"; do
  touch "$flag"
  run_agent restore "$first" --yes
  rm "$flag"
  expect_eq "$status" 1 "a restore whose backup first fails"
  [[ "$calls" != *restore* ]] || fail "demo.sh restore was called after the backup before it failed: $calls"
  expect_eq "$(backup_field outcome)" restore-failed "the outcome of a restore whose backup first fails"
  [[ "$(backup_field detail)" == *"could not be backed up first; nothing was changed"* ]] || fail "its detail: $(backup_field detail)"
  expect_eq "$(cat "$TEST_DATA")" "the stack's data, version 3" "the stack's data after a refused restore"
  expect_eq "$(leftovers)" "" "files a refused restore left in the state directory"
done
ok "a restore whose backup of the demo as it is fails is refused, and changes nothing"

touch "$TEST_DB_DOWN"
sleep 1
run_agent restore "$first" --yes
rm "$TEST_DB_DOWN"
expect_eq "$status" 0 "a restore with no database running"
expect_eq "$order" "keep get,demo.sh backup,demo.sh restore,demo.sh up,demo.sh smoke" "the steps of a restore with no database running"
[[ "$out" == *"nothing to back up before the restore"* ]] || fail "it does not say why nothing was backed up first: $out"
expect_eq "$(cat "$TEST_DATA")" "the stack's data, version 1" "the stack's data after a restore with no database running"
ok "with no database running, a restore says there is nothing to back up first, and goes on"

echo "the stack's data, version 4" > "$TEST_DATA"
touch "$TEST_RESTORE_FAILS"
sleep 1
run_agent restore "$first" --yes
expect_eq "$status" 1 "a restore demo.sh refuses"
[[ "$calls" =~ ^backup\ [^,]+,restore\ --yes\ [^,]+$ ]] || fail "calls after demo.sh restore failed: $calls"
[[ "$(backup_field detail)" == *"inbox-core-deploy restore "* ]] \
  || fail "it does not say where the data before is: $(backup_field detail)"
[ ! -e "$before_restore" ] || fail "before-restore.tar is kept after a failed restore"
rm "$TEST_RESTORE_FAILS"
touch "$TEST_SMOKE_FAILS"
sleep 1
run_agent restore "$first" --yes
expect_eq "$status" 1 "a restore whose smoke test fails"
expect_eq "$(backup_field outcome)" restore-failed "the outcome of a restore whose smoke test fails"
[[ "$(backup_field detail)" == *"inbox-core-deploy restore "* ]] \
  || fail "it does not say where the data before is: $(backup_field detail)"
[ ! -e "$before_restore" ] || fail "before-restore.tar is kept after a restore that did not pass the smoke test"
rm "$TEST_SMOKE_FAILS"
expect_eq "$(leftovers)" "" "files failed restores left in the state directory"
ok "a restore that fails, or does not pass the smoke test, deletes before-restore.tar and is reported with the backup as the way back"

for bad in ../escape "" "-x" "a b"; do
  run_agent restore "$bad" --yes
  expect_eq "$status" 2 "restore '${bad}'"
  expect_eq "$keep_calls" "" "the backup command was called for '${bad}'"
done
ok "a backup name that is not a plain name is refused"

sed -i '/^BACKUP_COMMAND=/d' "$work/deploy.conf"
for command in backup backups "restore ${first} --yes"; do
  # shellcheck disable=SC2086 # the command's words
  run_agent $command
  expect_eq "$status" 2 "${command} without a backup command"
  [[ "$out" == *"no BACKUP_COMMAND"* ]] || fail "${command} does not say backups are not set up: $out"
done
run_agent status
[[ "$out" != *backup_* ]] || fail "status shows backups on a host without them: $out"
ok "without BACKUP_COMMAND the backup commands refuse and say why"

# --- the S3 backup command, with a stand-in aws ------------------------------------
cat > "$work/bin/aws" <<'AWS'
#!/usr/bin/env bash
printf '%s\n' "$*" > "$TEST_AWS_ARGS"
env | grep -E '^AWS_(RETRY_MODE|MAX_ATTEMPTS)=' | sort > "$TEST_AWS_ENV"
cat "$TEST_AWS_ANSWER"
AWS
chmod +x "$work/bin/aws"
export TEST_AWS_ARGS=$work/aws-args TEST_AWS_ENV=$work/aws-env TEST_AWS_ANSWER=$work/aws-answer
: > "$TEST_AWS_ANSWER"
cat > "$work/backup-s3.conf" <<'CONF'
AWS_REGION=ap-southeast-2
BACKUP_BUCKET=inbox-core-demo-backups-123456789012
BACKUP_PREFIX=demo
CONF
export INBOX_CORE_BACKUP_S3_CONF=$work/backup-s3.conf
echo archive > "$work/archive.tar"

"$s3" put 20261211T000000Z-host.tar "$work/archive.tar"
expect_eq "$(cat "$TEST_AWS_ARGS")" \
  "--region ap-southeast-2 --cli-connect-timeout 20 --cli-read-timeout 120 s3 cp --only-show-errors --no-progress ${work}/archive.tar s3://inbox-core-demo-backups-123456789012/demo/20261211T000000Z-host.tar" \
  "the upload"
expect_eq "$(paste -sd ' ' "$TEST_AWS_ENV")" "AWS_MAX_ATTEMPTS=5 AWS_RETRY_MODE=standard" "the retries"
"$s3" get 20261211T000000Z-host.tar "$work/fetched.tar"
expect_eq "$(cat "$TEST_AWS_ARGS")" \
  "--region ap-southeast-2 --cli-connect-timeout 20 --cli-read-timeout 120 s3 cp --only-show-errors --no-progress s3://inbox-core-demo-backups-123456789012/demo/20261211T000000Z-host.tar ${work}/fetched.tar" \
  "the download"
ok "backup-s3 uploads and downloads under the bucket's prefix, with timeouts and retries"

printf 'demo/b.tar\tdemo/a.tar\tdemo/sub/c.tar\tdemox/d.tar\n' > "$TEST_AWS_ANSWER"
expect_eq "$("$s3" list | paste -sd ' ')" "b.tar a.tar" "the names listed"
[[ "$(cat "$TEST_AWS_ARGS")" == *"s3api list-objects-v2 --bucket inbox-core-demo-backups-123456789012 --prefix demo/ "* ]] \
  || fail "the listing: $(cat "$TEST_AWS_ARGS")"
echo None > "$TEST_AWS_ANSWER"
expect_eq "$("$s3" list)" "" "an empty bucket's list"
ok "backup-s3 lists the backups directly under its prefix, and nothing for an empty bucket"

: > "$TEST_AWS_ARGS"
for args in "put ../x.tar ${work}/archive.tar" "put a.tar ${work}/nothere" "get" "delete a.tar" "list extra"; do
  # shellcheck disable=SC2086 # the arguments' words
  if "$s3" $args 2>/dev/null; then fail "backup-s3 ${args} passed"; fi
done
expect_eq "$(cat "$TEST_AWS_ARGS")" "" "aws was called for a refused command"
sed -i 's/^BACKUP_PREFIX=.*/BACKUP_PREFIX=demo\/other/' "$work/backup-s3.conf"
if "$s3" list 2>/dev/null; then fail "a prefix with a slash passed"; fi
if INBOX_CORE_BACKUP_S3_CONF=$work/nothere "$s3" list 2>/dev/null; then fail "a missing configuration passed"; fi
ok "backup-s3 refuses other commands, names that are not plain, a prefix with a slash and a missing configuration"

# --- setting backups up on a host ---------------------------------------------------
host=$work/host
mkdir -p "$host/etc/inbox-core"
printf 'CHECKOUT_DIR=/opt/inbox-core\nSTATE_DIR=/var/lib/inbox-core-deploy\n' > "$host/etc/inbox-core/deploy.conf"
"$enable" --root "$host" --backup-command /usr/local/libexec/inbox-core/backup-s3 >/dev/null
cmp -s "$host/usr/local/sbin/inbox-core-deploy" "$agent" || fail "the agent was not installed"
[ -x "$host/usr/local/sbin/inbox-core-deploy" ] || fail "the agent is not executable"
for unit in inbox-core-backup.service inbox-core-backup.timer; do
  cmp -s "$host/etc/systemd/system/$unit" "$src/deploy/gitops/systemd/$unit" || fail "$unit was not installed from this clone"
done
expect_eq "$(grep -c '^BACKUP_COMMAND=' "$host/etc/inbox-core/deploy.conf")" 1 "BACKUP_COMMAND lines"
grep -qx "BACKUP_COMMAND='/usr/local/libexec/inbox-core/backup-s3'" "$host/etc/inbox-core/deploy.conf" || fail "BACKUP_COMMAND"
grep -qx 'CHECKOUT_DIR=/opt/inbox-core' "$host/etc/inbox-core/deploy.conf" || fail "the rest of deploy.conf was changed"
"$enable" --root "$host" --backup-command '/usr/local/bin/other put-elsewhere' >/dev/null
expect_eq "$(grep -c '^BACKUP_COMMAND=' "$host/etc/inbox-core/deploy.conf")" 1 "BACKUP_COMMAND lines after a second run"
grep -qx "BACKUP_COMMAND='/usr/local/bin/other put-elsewhere'" "$host/etc/inbox-core/deploy.conf" || fail "the second run's command"
ok "enable-backups installs the agent and the backup timer, and sets BACKUP_COMMAND once, also when run again"

for args in "" "--backup-command x'y" "--backup-command x --schedule daily"; do
  # shellcheck disable=SC2086 # the arguments' words
  if "$enable" --root "$host" $args >/dev/null 2>&1; then fail "enable-backups ${args} passed"; fi
done
if "$enable" --root "$work/nohost" --backup-command x >/dev/null 2>&1; then fail "a host without deploy.conf passed"; fi
ok "enable-backups refuses a missing or quoted command, an unknown option and a host the bootstrap did not prepare"

boot=$work/boot
mkdir -p "$boot/opt"
git clone --quiet "$work/origin.git" "$boot/opt/inbox-core" 2>/dev/null
printf 'DEMO_DOMAIN=demo.example.com\n' > "$work/boot-settings"
mkdir -p "$boot/etc/inbox-core" && cp "$work/boot-settings" "$boot/etc/inbox-core/demo.settings"
"$src/deploy/gitops/bootstrap.sh" --root "$boot" --no-packages --checkout /opt/inbox-core \
  --settings /etc/inbox-core/demo.settings --backup-command /usr/local/libexec/inbox-core/backup-s3 >/dev/null
grep -qx "BACKUP_COMMAND='/usr/local/libexec/inbox-core/backup-s3'" "$boot/etc/inbox-core/deploy.conf" \
  || fail "the bootstrap did not set BACKUP_COMMAND"
[ -f "$boot/etc/systemd/system/inbox-core-backup.timer" ] || fail "the bootstrap did not install the backup timer"
nobackup=$work/nobackup
mkdir -p "$nobackup/opt" "$nobackup/etc/inbox-core"
git clone --quiet "$work/origin.git" "$nobackup/opt/inbox-core" 2>/dev/null
cp "$work/boot-settings" "$nobackup/etc/inbox-core/demo.settings"
"$src/deploy/gitops/bootstrap.sh" --root "$nobackup" --no-packages --checkout /opt/inbox-core \
  --settings /etc/inbox-core/demo.settings >/dev/null
grep -q '^BACKUP_COMMAND=' "$nobackup/etc/inbox-core/deploy.conf" && fail "a bootstrap without --backup-command set one"
[ -e "$nobackup/etc/systemd/system/inbox-core-backup.timer" ] && fail "a bootstrap without --backup-command installed the timer"
ok "the bootstrap sets backups up with --backup-command, and only then"

echo "all ${passed} backup checks passed"
