#!/usr/bin/env bash
# The external uptime check (deploy/uptime/check.sh), against local HTTP
# servers: which answers count as up, and when it alerts. The webhook is a
# stand-in curl that records what would have been posted, so nothing leaves
# this machine.
#
#   ./deploy/tests/uptime_test.sh
set -euo pipefail

src=$(cd "$(dirname "$0")/../.." && pwd)
check=$src/deploy/uptime/check.sh
work=$(mktemp -d)
pids=()
cleanup() { if [ ${#pids[@]} -gt 0 ]; then kill "${pids[@]}" 2>/dev/null || true; fi; rm -rf "$work"; }
trap cleanup EXIT
passed=0
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { passed=$((passed + 1)); echo "ok   $*"; }
expect_eq() { [ "$1" = "$2" ] || fail "$3: expected '$2', got '$1'"; }

# A server answering every GET with STATUS, on a free port written to
# $work/port-STATUS. Started from this shell, so the cleanup can stop it.
serve() {
  python3 -I -c '
import http.server, sys
status = int(sys.argv[1])
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(status)
        self.end_headers()
    def log_message(self, *args):
        pass
server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
print(server.server_address[1], flush=True)
server.serve_forever()
' "$1" > "$work/port-$1" &
  pids+=($!)
  for _ in $(seq 50); do [ -s "$work/port-$1" ] && return 0; sleep 0.1; done
  fail "the test server for $1 did not start"
}
serve 200
serve 302
serve 530
up=http://127.0.0.1:$(cat "$work/port-200")/
moved=http://127.0.0.1:$(cat "$work/port-302")/
broken=http://127.0.0.1:$(cat "$work/port-530")/
closed=http://127.0.0.1:9/

# The real curl for the checks; a stand-in for the webhook post only.
real_curl=$(command -v curl)
mkdir -p "$work/bin"
cat > "$work/bin/curl" <<CURL
#!/usr/bin/env bash
if [[ " \$* " == *" -K - "* ]]; then
  config=\$(cat)
  printf '%s\t%s\n' "\$(sed -n 's/^url = "\\(.*\\)"\$/\\1/p' <<<"\$config")" "\${@: -1}" >> "$work/posts"
  [ ! -f "$work/post-fails" ] || exit 22
  [ ! -f "$work/post-fails-once" ] || { rm "$work/post-fails-once"; exit 22; }
else
  exec "$real_curl" "\$@"
fi
CURL
chmod +x "$work/bin/curl"
: > "$work/posts"
hook=https://discord.com/api/webhooks/42/hook-token

# run PREVIOUS URL...: the check's exit status in $status, its output in $out.
run() {
  local previous=$1; shift
  set +e
  out=$(PATH="$work/bin:$PATH" UPTIME_WEBHOOK_URL=$hook UPTIME_RETRY_DELAY=1 UPTIME_TIMEOUT=5 \
    "$check" --previous "$previous" "$@" 2>&1)
  status=$?
  set -e
}
posts() { grep -c . "$work/posts" || true; }

run success "$up" "$moved"
expect_eq "$status" 0 "all up"
[[ "$out" == *"up   $up (200)"* && "$out" == *"up   $moved (302)"* ]] || fail "all up said: $out"
expect_eq "$(posts)" 0 "posts while all is up"
ok "a 2xx or 3xx answer is up, and nothing is posted while it stays up"

run success "$up" "$broken" "$closed"
expect_eq "$status" 1 "one down"
[[ "$out" == *"down $broken (530)"* && "$out" == *"down $closed (no answer)"* ]] || fail "down said: $out"
expect_eq "$(posts)" 1 "posts when it goes down"
IFS=$'\t' read -r sent_to sent_body < "$work/posts"
expect_eq "$sent_to" "$hook" "where the alert went"
[[ "$sent_body" == *'"content"'* && "$sent_body" == *"530"* && "$sent_body" == *"$closed"* ]] || fail "the alert: $sent_body"
[[ "$sent_body" == *"$up"* ]] && fail "the alert names an address that is up: $sent_body"
[[ "$sent_body" == *'"allowed_mentions": {"parse": []}'* ]] || fail "the alert may mention people: $sent_body"
[[ "$out" == *hook-token* ]] && fail "the webhook's token is in the output"
ok "an error answer or no answer is down; the alert names what is down, and the token is never printed"

run failure "$broken"
expect_eq "$status" 1 "still down"
expect_eq "$(posts)" 1 "posts while it stays down"
ok "nothing more is posted while it stays down"

run failure "$up"
expect_eq "$status" 0 "back up"
expect_eq "$(posts)" 2 "posts when it is back"
[[ "$(tail -n 1 "$work/posts")" == *"back up"* ]] || fail "the recovery: $(tail -n 1 "$work/posts")"
run unknown "$broken"
expect_eq "$(posts)" 3 "posts when down with no earlier run"
ok "the recovery is posted once, and a first run that finds it down alerts"

touch "$work/post-fails-once"
run success "$broken"
expect_eq "$status" 1 "down with a webhook that fails once"
[[ "$out" == *"could not post the alert"* ]] && fail "a post that worked on a retry is reported failed: $out"
expect_eq "$(posts)" 5 "a failed post is tried again"
ok "a post that fails once is tried again, so the outage still reaches Discord"

touch "$work/post-fails"
run success "$broken"
expect_eq "$status" 1 "down with a failing webhook"
[[ "$out" == *"could not post the alert to the webhook after 3 attempts"* ]] || fail "a failed post is not reported: $out"
rm "$work/post-fails"
expect_eq "$(posts)" 8 "the failed post was tried three times"
set +e
out=$(PATH="$work/bin:$PATH" UPTIME_RETRY_DELAY=1 UPTIME_TIMEOUT=5 "$check" --previous success "$broken" 2>&1)
status=$?
set -e
expect_eq "$status" 1 "down without a webhook"
expect_eq "$(posts)" 8 "posts without a webhook"
ok "a failed post is reported, and without a webhook the check still fails the run"

set +e
out=$("$check" --previous sometimes "$up" 2>&1); status=$?
set -e
expect_eq "$status" 2 "an unknown previous state"
set +e
out=$("$check" --previous success 2>&1); status=$?
set -e
expect_eq "$status" 2 "no URL"
ok "it refuses an unknown previous state, or no address to check"

echo "all ${passed} uptime checks passed"
