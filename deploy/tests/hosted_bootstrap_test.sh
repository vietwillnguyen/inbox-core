#!/usr/bin/env bash
# deploy/hosted/bootstrap.sh in --root test mode: what it refuses, and the files it
# writes. The point of the multi-client host is that these files name only where to
# read settings, so nothing here may depend on a client. Needs bash, git and python3;
# CI runs it in a plain ubuntu:24.04 container:
#
#   docker run --rm -v "$PWD:/src:ro" ubuntu:24.04 \
#     sh -c 'apt-get update -q && apt-get install -y -q git python3 >/dev/null && /src/deploy/tests/hosted_bootstrap_test.sh'
set -euo pipefail

src=$(cd "$(dirname "$0")/../.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
passed=0
ok() { passed=$((passed + 1)); echo "ok   $*"; }
export GIT_CONFIG_GLOBAL=$work/gitconfig GIT_CONFIG_NOSYSTEM=1
git config --global user.email test@example.com
git config --global user.name test
git config --global advice.detachedHead false

# A checkout with two release tags, as the host's clone of the project.
root=$work/root
checkout=$root/srv/checkout # --root puts every path under the root, the checkout too
mkdir -p "$checkout/deploy/hosted/systemd"
cp "$src"/deploy/hosted/{inbox-core-host,read-params.sh,backup-s3.sh,bootstrap.sh} "$checkout/deploy/hosted/"
cp "$src"/deploy/hosted/systemd/* "$checkout/deploy/hosted/systemd/"
git -C "$checkout" init --quiet
git -C "$checkout" add -A
git -C "$checkout" commit --quiet -m one
git -C "$checkout" tag hosted-v1.0.0
git -C "$checkout" commit --quiet --allow-empty -m two
git -C "$checkout" tag hosted-v1.10.0
boot=$checkout/deploy/hosted/bootstrap.sh
args=(--root "$root" --no-packages --checkout /srv/checkout --region ap-southeast-2 --prefix /inbox-core/hosted
  --tag-pattern 'hosted-v*' --client-repository git@example.com:org/clients.git
  --client-key-parameter /inbox-core/hosted/client-repo-deploy-key)

refuses() { # WHAT, then the arguments to replace
  local what=$1; shift
  if "$boot" "$@" 2>/dev/null; then fail "accepted $what"; fi
  ok "refuses $what"
}
refuses "no region" --root "$root" --no-packages --checkout /srv/checkout --prefix /x --client-repository u
refuses "a prefix with a trailing slash" --root "$root" --no-packages --checkout /srv/checkout --region ap-southeast-2 --prefix /x/ --client-repository u
refuses "a client repository with a quote" --root "$root" --no-packages --checkout /srv/checkout --region ap-southeast-2 --prefix /x --client-repository "u' x"
refuses "a tag pattern that matches nothing" --root "$root" --no-packages --checkout /srv/checkout --region ap-southeast-2 --prefix /x --client-repository u --tag-pattern 'nope-*'
[ ! -e "$root/etc/inbox-core/host.conf" ] || fail "a refused run wrote host.conf"

"$boot" "${args[@]}" >/dev/null || fail "the run failed"
conf=$root/etc/inbox-core/host.conf
for line in "TAG_PATTERN='hosted-v*'" "PARAM_PREFIX='/inbox-core/hosted'" "LIST_REPOSITORY='git@example.com:org/clients.git'" \
  "LIST_KEY_PARAMETER='/inbox-core/hosted/client-repo-deploy-key'"; do
  grep -qxF -- "$line" "$conf" || fail "host.conf lacks $line: $(cat "$conf")"
done
ok "host.conf names the prefix, the tag pattern, the client repository and its key's parameter"
[ "$(git -C "$checkout" describe --tags --exact-match)" = hosted-v1.10.0 ] || fail "the newest release (by version, not by name) is not checked out"
ok "the newest release by version number is checked out"
[ -x "$root/usr/local/sbin/inbox-core-host" ] && [ -x "$root/usr/local/libexec/inbox-core/read-params" ] || fail "the agent is not installed"
[ "$(stat -c %a "$root/var/lib/inbox-core-host")" = 700 ] || fail "the state folder is not private"
grep -q '^OnUnitInactiveSec=5min' "$root/etc/systemd/system/inbox-core-host.timer" || fail "the timer is not every 5 minutes"
ok "the agent, its parameter reader and its timer are installed; the state folder is private"
# Backups every six hours and a check every day, by their own timers.
lib=$root/etc/systemd/system
[ -x "$root/usr/local/libexec/inbox-core/backup-s3" ] || fail "the backup command is not installed"
grep -q '^OnCalendar=\*-\*-\* 00,06,12,18:00:00 UTC' "$lib/inbox-core-host-backup.timer" || fail "the backup timer is not every six hours"
grep -q '^ExecStart=/usr/local/sbin/inbox-core-host backup$' "$lib/inbox-core-host-backup.service" || fail "the backup service does not run backup"
grep -q '^OnCalendar=\*-\*-\* 07:00:00 UTC' "$lib/inbox-core-host-check.timer" || fail "the check timer is not daily"
grep -q '^ExecStart=/usr/local/sbin/inbox-core-host check$' "$lib/inbox-core-host-check.service" || fail "the check service does not run check"
ok "the backup command, a six-hourly backup timer and a daily check timer are installed"
# Nothing in the files names a client, a model or a secret.
if grep -rqiE 'client-name|api_key|token' "$root/etc/inbox-core/host.conf"; then fail "host.conf holds a client or a secret"; fi
before=$(sha256sum "$conf")
"$boot" "${args[@]}" >/dev/null || fail "a second run failed"
[ "$(sha256sum "$conf")" = "$before" ] || fail "a second run changed host.conf"
ok "running it again changes nothing"
echo "$passed checks passed"
