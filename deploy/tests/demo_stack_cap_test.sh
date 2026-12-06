#!/usr/bin/env bash
# demo.sh up's limit on demo stacks running at once (DEMO_MAX_STACKS and
# DEMO_STACK_WAIT): which running containers count, when up waits, when it gives
# up, and that only up is held. A copy of deploy/demo runs against a stand-in
# docker that lists the containers a test names and records anything else, and
# a stand-in sleep that returns at once: no Docker, no network, no waiting.
#
#   ./deploy/tests/demo_stack_cap_test.sh
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
passed=0
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { passed=$((passed + 1)); echo "ok   $*"; }

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
copy="$work/copy/deploy/demo"
mkdir -p "$copy" "$work/bin"
cp -R "$root/deploy/demo/." "$copy" && rm -rf "$copy/.local" "$copy/.env"

# `docker ps --format` prints $work/ps (project, a tab, the compose files: what
# the real one prints for demo.sh's format), and `docker ps -q` (is this
# project's postgres running) prints nothing; any other command is recorded,
# and a compose up fails, so up stops at its first container.
cat > "$work/bin/docker" <<'SH'
#!/usr/bin/env bash
case "$1" in
  ps)
    [ -z "${FAKE_PS_FAILS:-}" ] || exit 1
    [ "$2" = -q ] || cat "$FAKE_DIR/ps" ;;
  *)
    echo "docker $*" >> "$FAKE_DIR/calls"
    for arg in "$@"; do [ "$arg" != up ] || exit 1; done ;;
esac
SH
# Each sleep is counted; the first one makes $work/ps.after, when there is
# one, what docker ps prints from then on: a stack stopped while up waited.
cat > "$work/bin/sleep" <<'SH'
#!/usr/bin/env bash
echo "$*" >> "$FAKE_DIR/sleeps"
[ ! -f "$FAKE_DIR/ps.after" ] || mv "$FAKE_DIR/ps.after" "$FAKE_DIR/ps"
SH
chmod +x "$work/bin/docker" "$work/bin/sleep"

demo_file=/srv/other-copy/deploy/demo/compose.yaml
# One running container's line: its project and its compose files.
container() { printf '%s\t%s\n' "$1" "${2-$demo_file}"; }
running() { : > "$work/ps"; for line in "$@"; do printf '%s\n' "$line" >> "$work/ps"; done; }

# demo.sh with a clean environment and no settings file, as a person runs it.
run() {
  local command=$1; shift
  rm -rf "$copy/.local"; rm -f "$work/calls" "$work/sleeps"
  touch "$work/calls" "$work/sleeps"
  (cd "$work" && env -i PATH="$work/bin:$PATH" HOME="$HOME" DEMO_ENV_FILE=/nonexistent/demo.env \
    FAKE_DIR="$work" "$@" "$copy/demo.sh" "$command" 2>&1)
}
sleeps() { grep -c . "$work/sleeps" || true; }

# up got past the limit: it went on to start the project's containers.
goes_on() {
  local what=$1; shift
  local out
  out=$(run up "$@") || true
  grep -q '^docker compose -p .* up -d postgres redis' "$work/calls" || fail "$what: did not start: $out"
  [[ "$out" != *"waiting for one to stop"* ]] || fail "$what: waited: $out"
  ok "$what"
}
# up gave up: non-zero, named the running stacks and how to stop one, and
# wrote and started nothing.
refused() {
  local what=$1 names=$2 waits=$3; shift 3
  local out
  if out=$(run up "$@"); then fail "$what: started: $out"; fi
  [[ "$out" == *"other demo stacks running: "*" (${names}), and DEMO_MAX_STACKS"* ]] || fail "$what: said: $out"
  [[ "$out" == *"docker compose -p <project> stop"* && "$out" == *"DEMO_MAX_STACKS=0"* ]] \
    || fail "$what: no way out: $out"
  [ ! -e "$copy/.local" ] || fail "$what: wrote $(ls "$copy/.local")"
  [ ! -s "$work/calls" ] || fail "$what: went on: $(cat "$work/calls")"
  [ "$(sleeps)" = "$waits" ] || fail "$what: waited $(sleeps) times, not ${waits}"
  ok "$what"
}

# Counting.
running
goes_on "nothing running"
running "$(container a)"
goes_on "one other demo stack, under the default limit of 2"
running "$(container a)" "$(container a)" "$(container a)" "$(container b)"
refused "two other demo stacks, however many containers each has" "a b" 0 DEMO_STACK_WAIT=0
running "$(container inboxcore-demo)" "$(container a)"
goes_on "this project itself does not count, so up can restart it"
running "$(container a)" "$(container web /srv/app/compose.yaml)" "$(container db /srv/app/deploy/compose.yaml)" \
  "$(container lone "")"
goes_on "other compose projects and lone containers do not count"
running "$(container a)" "$(container b "/srv/x/compose.yaml,/srv/y/deploy/demo/compose.yaml")"
refused "a demo started with more than one compose file counts" "a b" 0 DEMO_STACK_WAIT=0
running "$(container a)" "$(container b)"
goes_on "a higher limit" DEMO_MAX_STACKS=3
running "$(container a)" "$(container b)" "$(container c)" "$(container d)"
goes_on "DEMO_MAX_STACKS=0 turns the limit off" DEMO_MAX_STACKS=0
running "$(container a)"
refused "a limit of 1" "a" 0 DEMO_MAX_STACKS=1 DEMO_STACK_WAIT=0

# Waiting.
running "$(container a)" "$(container b)"
refused "waits up to DEMO_STACK_WAIT, then gives up" "a b" 3 DEMO_STACK_WAIT=90
out=$(run up DEMO_STACK_WAIT=60) || true
[ "$(grep -c 'waiting for one to stop' <<<"$out")" = 2 ] || fail "a message each time it waits: $out"
[[ "$out" == *"other demo stacks running: 2 (a b), and DEMO_MAX_STACKS is 2; waiting for one to stop (60s left)"* ]] \
  || fail "the waiting message: $out"
[[ "$out" == *"(30s left)"* ]] || fail "the time left: $out"
ok "says what it waits for, and how long is left, each time"
running "$(container a)" "$(container b)"
printf '%s\n' "$(container a)" > "$work/ps.after"
out=$(run up) || true
[ "$(sleeps)" = 1 ] || fail "a stack stopping while up waits: waited $(sleeps) times: $out"
grep -q 'up -d postgres redis' "$work/calls" || fail "a stack stopping while up waits: did not start: $out"
ok "goes on once a stack stops"
cat > "$work/settings.env" <<'ENV'
DEMO_DOMAIN=demo.example.com
DEMO_ACME_EMAIL=owner@example.com
DEMO_MAX_STACKS=1
DEMO_STACK_WAIT=0
ENV
running "$(container a)"
refused "the limit from the settings file" "a" 0 DEMO_ENV_FILE="$work/settings.env"

# Refused settings, and a Docker that cannot be asked.
for setting in DEMO_MAX_STACKS=two DEMO_MAX_STACKS=-1 DEMO_STACK_WAIT=soon; do
  if out=$(run up "$setting"); then fail "$setting: started: $out"; fi
  [[ "$out" == *"must be a whole number"* ]] || fail "$setting: said: $out"
  [ ! -s "$work/calls" ] || fail "$setting: went on: $(cat "$work/calls")"
done
ok "a limit or a wait that is not a whole number is refused"
if out=$(run up FAKE_PS_FAILS=1); then fail "docker ps failing: started: $out"; fi
[[ "$out" == *"could not list the running containers"* ]] || fail "docker ps failing: said: $out"
[ ! -e "$copy/.local" ] || fail "docker ps failing: wrote .local"
ok "a Docker that cannot list its containers stops up before anything is written"

# Only up is held: stopping, inspecting and deleting go on at once.
running "$(container a)" "$(container b)" "$(container c)"
for command in down status logs; do
  out=$(run "$command" DEMO_STACK_WAIT=0) || fail "$command: refused: $out"
  [[ "$out" != *"other demo stacks"* ]] || fail "$command: held: $out"
  [ -s "$work/calls" ] || fail "$command: did nothing: $out"
done
out=$(printf 'n\n' | run destroy DEMO_STACK_WAIT=0) || fail "destroy: refused: $out"
[[ "$out" != *"other demo stacks"* && "$out" == *"Nothing was deleted"* ]] || fail "destroy: $out"
out=$(run smoke DEMO_STACK_WAIT=0) || true
[[ "$out" != *"other demo stacks"* && "$out" == *"run ./deploy/demo/demo.sh up first"* ]] || fail "smoke: $out"
ok "down, status, logs, destroy and smoke are never held"

echo "all ${passed} checks passed"
