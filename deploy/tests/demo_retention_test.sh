#!/usr/bin/env bash
# demo.sh's DEMO_RESET_DAYS: the periods it accepts, what the visitor is told
# about keeping conversations for each, and the reset container's loop, which
# deletes nothing with DEMO_RESET_DAYS=off. Runs `demo.sh settings` (no Docker,
# no network) and the reset service's own command from compose.yaml with a
# stand-in sleep.
#
#   ./deploy/tests/demo_retention_test.sh
set -euo pipefail

passed=0
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { passed=$((passed + 1)); echo "ok   $*"; }

# A copy of deploy/demo without .local or .env, and a docker that only records
# its arguments, so no check touches the checkout or a running demo.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
demo_dir=$work/copy/deploy/demo
mkdir -p "$demo_dir" "$work/fake"
cp -R "$(cd "$(dirname "$0")/../demo" && pwd)/." "$demo_dir" && rm -rf "$demo_dir/.local" "$demo_dir/.env"
demo=$demo_dir/demo.sh
cat > "$work/fake/docker" <<'SH'
#!/bin/sh
echo "docker $*" >> "$(dirname "$0")/docker.log"
exit 1
SH
chmod +x "$work/fake/docker"
PATH="$work/fake:$PATH"

run() { env -i PATH="$PATH" HOME="$HOME" DEMO_ENV_FILE=/nonexistent/demo.env "$@" "$demo" settings 2>&1; }

says() {
  local what=$1 expected=$2; shift 2
  local out
  out=$(run "$@") || fail "$what: refused: $out"
  grep -qx "retention: *${expected}" <<<"$out" || fail "$what: said: $out"
  ok "$what"
}
refuses() {
  local what=$1; shift
  local out
  if out=$(run "$@"); then fail "$what: started: $out"; fi
  [[ "$out" == *"DEMO_RESET_DAYS must be a whole number of days, at least 1, or off"* ]] || fail "$what: said: $out"
  ok "$what"
}

says "a day by default" "Conversations are deleted within a day"
says "a day when named" "Conversations are deleted within a day" DEMO_RESET_DAYS=1
says "a longer period, in days" "Conversations are deleted within 30 days" DEMO_RESET_DAYS=30
says "a leading zero read as decimal" "Conversations are deleted within 8 days" DEMO_RESET_DAYS=08
says "off keeps them" "Conversations are kept until deleted on request" DEMO_RESET_DAYS=off
refuses "zero days" DEMO_RESET_DAYS=0
refuses "a word other than off" DEMO_RESET_DAYS=never
refuses "a negative period" DEMO_RESET_DAYS=-1
refuses "a fraction" DEMO_RESET_DAYS=1.5

# `reset` with no DAYS would delete everything untouched for a day: with
# automatic deletion off it is refused before it writes or runs anything.
out=$(env -i PATH="$PATH" HOME="$HOME" DEMO_ENV_FILE=/nonexistent/demo.env DEMO_RESET_DAYS=off \
  "$demo" reset 2>&1) && fail "reset with no DAYS ran: $out"
[[ "$out" == *"DEMO_RESET_DAYS is off, so conversations are kept: name DAYS"* ]] || fail "reset with no DAYS said: $out"
[ ! -e "$demo_dir/.local" ] || fail "reset with no DAYS wrote $(ls "$demo_dir/.local")"
[ ! -e "$work/fake/docker.log" ] || fail "reset with no DAYS ran: $(cat "$work/fake/docker.log")"
ok "reset with automatic deletion off needs DAYS"

# The reset service's command, as compose runs it ($$ is compose's escape for
# $), with a sleep that records its argument and stops the loop: the exec'd
# sleep of the off case is the shell itself, and the period's sleep ends the
# loop by stopping the shell that called it.
python3 - "$demo_dir/compose.yaml" > "$work/reset.sh" <<'PY'
import sys, yaml
print(yaml.safe_load(open(sys.argv[1]))["services"]["reset"]["command"][0].replace("$$", "$"))
PY
mkdir "$work/bin"
cat > "$work/bin/sleep" <<'SH'
#!/bin/sh
echo "sleep $1"
[ "$1" = infinity ] || kill "$PPID"
SH
chmod +x "$work/bin/sleep"
reset_loop() { env -i PATH="$work/bin:$PATH" "$@" sh "$work/reset.sh" 2>&1 || true; }

out=$(reset_loop DEMO_RESET_DAYS=off)
[[ "$out" == *"automatic deletion is off"* && "$out" == *"sleep infinity"* ]] || fail "off: $out"
[[ "$out" != *"reset failed"* ]] || fail "off ran the retention job: $out"
ok "the reset container deletes nothing with DEMO_RESET_DAYS=off"
out=$(reset_loop DEMO_RESET_DAYS=1 DEMO_RESET_EVERY_SECONDS=5)
# No /app/.venv here: the job is tried, fails, and the loop sleeps the period.
[[ "$out" == *"reset failed"* && "$out" == *"sleep 5"* ]] || fail "1: $out"
ok "the reset container runs the job with a period"

echo "passed: $passed"
