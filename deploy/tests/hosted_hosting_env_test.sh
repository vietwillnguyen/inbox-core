#!/usr/bin/env bash
# A client's hosting.env, as the multi-client host reads it (load_hosting, audit_days): a file
# written by a release from before the audit period has no AUDIT_DAYS, and the host reads
# hosting.toml again only when that file changes. Such a client gets the 400-day default, never
# the period of the client read before it. Runs the host's own functions on files hosting.py
# wrote for made-up clients: no Docker, no network.
# Intent: a review found such a client's status failing and its period taken from another client.
#
#   ./deploy/tests/hosted_hosting_env_test.sh
set -euo pipefail

hosted=$(cd "$(dirname "$0")/../hosted" && pwd)
host=$hosted/inbox-core-host
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
passed=0
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { passed=$((passed + 1)); echo "ok   $*"; }

# The host's own text for each function, so a change to it is what is run.
function_text() { awk -v name="$1" '$0 ~ "^"name"\\(\\) \\{" {on=1} on {print} on && /^}/ {exit}' "$host"; }
for f in cdir load_hosting load_hosting_file unload_hosting audit_days; do eval "$(function_text "$f")"; done
[ "$(declare -F | grep -c -E ' (cdir|load_hosting|load_hosting_file|unload_hosting|audit_days)$')" -eq 5 ] \
  || fail "the host's functions were not found"
# shellcheck disable=SC2034 # cdir reads it
STATE_DIR=$work

# hosting_env NAME TOML: the client's hosting.env, as hosting.py writes it.
hosting_env() {
  mkdir -p "$(cdir "$1")"
  printf '%s' "$2" > "$work/$1.toml"
  python3 -I "$hosted/hosting.py" env "$work/$1.toml" "$1" > "$(cdir "$1")/hosting.env"
}
hosting_env alpha '[chatwoot]
account_name = "Alpha Hiking Club"
admin_email = "admin@alpha.example.com"

[tab]
host = "alpha.clients.example.com"

[retention]
days = 14
audit_days = 90
'
hosting_env bravo '[chatwoot]
account_name = "Bravo Kayak Rental"
admin_email = "admin@bravo.example.com"

[tab]
host = "bravo.clients.example.com"
'
# An older release wrote bravo's file: everything but the audit period.
grep -v '^AUDIT_DAYS=' "$(cdir bravo)/hosting.env" > "$work/old" && mv "$work/old" "$(cdir bravo)/hosting.env"

load_hosting alpha
[ "$(audit_days)" = 90 ] || fail "alpha's own period reads $(audit_days)"
ok "a client's own audit period is read from its hosting.env"

load_hosting bravo
[ "$(audit_days)" = 400 ] || fail "bravo's older hosting.env reads $(audit_days) days, not the default"
[ "$H_RETENTION_DAYS" = 30 ] || fail "bravo's retention reads $H_RETENTION_DAYS"
ok "a hosting.env from before the audit period gets 400 days, not the previous client's 90"

echo "all $passed checks passed"
