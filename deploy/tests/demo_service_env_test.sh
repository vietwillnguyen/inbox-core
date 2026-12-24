#!/usr/bin/env bash
# The service's settings file demo.sh writes (write_service_env): it carries when the
# knowledge last changed as INBOX_CORE_KNOWLEDGE_CHANGED, from the DEMO_KNOWLEDGE_CHANGED
# the deploy agent sets, so the console's Knowledge view can show it.
#
# Runs only that function, taken out of demo.sh, in a temporary directory with made-up
# secrets: no Docker, no network.
#
#   ./deploy/tests/demo_service_env_test.sh
set -euo pipefail

demo=$(cd "$(dirname "$0")/../demo" && pwd)/demo.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok   $*"; }

mkdir -p "$work/.local"
: > "$work/.local/secrets.env"
printf 'CHATWOOT_HISTORY_TOKEN=made-up-token\n' > "$work/.local/tokens.env"
sed -n '/^write_service_env() {/,/^}/p' "$demo" > "$work/function.sh"
[ -s "$work/function.sh" ] || fail "demo.sh has no write_service_env"

# service_env CHANGED: the settings file the function writes with DEMO_KNOWLEDGE_CHANGED=CHANGED.
service_env() {
  (cd "$work" && set +u && . ./function.sh && DEMO_KNOWLEDGE_CHANGED=$1 write_service_env >/dev/null)
  cat "$work/.local/service.env"
}

grep -qx 'INBOX_CORE_KNOWLEDGE_CHANGED=2026-12-23T23:45:00Z' <<<"$(service_env 2026-12-23T23:45:00Z)" \
  || fail "the service does not get the time the deploy set"
ok "the service gets the time the deploy set, as INBOX_CORE_KNOWLEDGE_CHANGED"
grep -qx 'INBOX_CORE_KNOWLEDGE_CHANGED=' <<<"$(service_env '')" \
  || fail "with no time set the line is not empty"
ok "with no time set the service's line is empty, which its console reads as unknown"
