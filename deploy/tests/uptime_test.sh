#!/usr/bin/env bash
# The external uptime check (deploy/uptime/check.sh), against local HTTP
# servers: which answers count as up, and when it alerts. The webhook is a
# stand-in curl that records what would have been posted, so nothing leaves
# this machine.
#
# Then the multi-client host's check, as its workflow runs it in a private client
# repository (deploy/uptime/hosted-uptime.yml, hosted.sh): the addresses a made-up
# client list gives, each alerted on its own. Real curl over TLS, every host name
# led to one local server with a certificate made here.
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

# --- the multi-client host's check, run as its workflow runs it ------------------
runner=$work/runner
mkdir -p "$runner/list/clients" "$work/tls"
ln -s "$src" "$runner/inbox-core"
client() { # NAME HOST: a made-up client in the private list
  mkdir -p "$runner/list/clients/$1"
  printf '[chatwoot]\naccount_name = "%s"\nadmin_email = "admin@%s.example.com"\n\n[tab]\nhost = "%s"\n' \
    "$1 club" "$1" "$2" > "$runner/list/clients/$1/hosting.toml"
}
client alpha alpha.example.com
client bravo bravo.example.com
client charlie charlie.example.com
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -keyout "$work/tls/key.pem" -out "$work/tls/cert.pem" \
  -subj "/CN=uptime test" -addext "subjectAltName=DNS:*.example.com,DNS:discord.com" 2>/dev/null
: > "$work/broken-hosts"; : > "$work/asked"; : > "$work/hosted-posts"
python3 -I - "$work" > "$work/port-tls" <<'PY' &
import http.server, pathlib, ssl, sys
work = pathlib.Path(sys.argv[1])
class Handler(http.server.BaseHTTPRequestHandler):
    def answer(self, status):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()
    def do_GET(self):
        host = self.headers["Host"].split(":")[0]
        with (work / "asked").open("a") as asked:
            asked.write(f"{host}{self.path}\n")
        self.answer(530 if host in (work / "broken-hosts").read_text().split() else 200)
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if (work / "webhook-fails").exists():
            return self.answer(500)
        with (work / "hosted-posts").open("a") as posts:
            posts.write(f"{self.headers['Host'].split(':')[0]}{self.path}\t{body}\n")
        self.answer(204)
    def log_message(self, *args):
        pass
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
tls.load_cert_chain(work / "tls/cert.pem", work / "tls/key.pem")
server.socket = tls.wrap_socket(server.socket, server_side=True)
print(server.server_address[1], flush=True)
server.serve_forever()
PY
pids+=($!)
for _ in $(seq 50); do [ -s "$work/port-tls" ] && break; sleep 0.1; done
[ -s "$work/port-tls" ] || fail "the TLS test server did not start"
# curl reads this for every request of the check: any host name leads to the local server.
mkdir -p "$work/curl"
printf 'connect-to = "::127.0.0.1:%s"\ncacert = "%s"\n' "$(cat "$work/port-tls")" "$work/tls/cert.pem" > "$work/curl/.curlrc"
# The step's own script, taken from the workflow file.
python3 -I - "$src/deploy/uptime/hosted-uptime.yml" > "$runner/step.sh" <<'PY'
import re, sys, textwrap
text = open(sys.argv[1]).read()
step = text[text.index("- name: Check every address"):]
print(textwrap.dedent(re.search(r"run: \|\n((?: {10}.*\n)+)", step)[1]))
PY
# hosted: one run of the workflow's step: its exit status in $status, its output in $out.
hosted() {
  set +e
  out=$(cd "$runner" && CURL_HOME=$work/curl CHAT_HOST=chat.example.com UPTIME_SKIP="charlie" UPTIME_WEBHOOK_URL=$hook \
    UPTIME_RETRY_DELAY=1 UPTIME_TIMEOUT=5 bash -e step.sh 2>&1)
  status=$?
  set -e
  [[ "$out" != *hook-token* ]] || fail "the webhook's token is in the output"
}
hosted_posts() { grep -c . "$work/hosted-posts" || true; }
last_post() { tail -n 1 "$work/hosted-posts"; }

hosted
expect_eq "$status" 0 "the hosted check with all up: $out"
expect_eq "$(sort "$work/asked" | paste -sd ' ')" "alpha.example.com/tab bravo.example.com/tab chat.example.com/api" "what the hosted check asked"
expect_eq "$(hosted_posts)" 0 "posts while every client is up"
ok "the hosted check asks the shared chat and each listed client's tab, and leaves out a client it is told to skip"

echo alpha.example.com > "$work/broken-hosts"
hosted
expect_eq "$status" 1 "the hosted check with one client down"
expect_eq "$(hosted_posts)" 1 "posts when one client goes down"
[[ "$(last_post)" == discord.com/api/webhooks/42/hook-token*'inbox-core hosted is down: https://alpha.example.com/tab (530). Check the host with: sudo inbox-core-host status'* ]] \
  || fail "the hosted alert: $(last_post)"
echo bravo.example.com >> "$work/broken-hosts"
hosted
expect_eq "$(hosted_posts)" 2 "posts when a second client goes down while the first still is"
[[ "$(last_post)" == *"is down: https://bravo.example.com/tab (530)."* && "$(last_post)" != *alpha* ]] || fail "the second outage: $(last_post)"
hosted
expect_eq "$(hosted_posts)" 2 "posts while both stay down"
echo bravo.example.com > "$work/broken-hosts"
hosted
expect_eq "$status" 1 "the hosted check with one of two back"
[[ "$(hosted_posts)" = 3 && "$(last_post)" == *"inbox-core hosted is back up: https://alpha.example.com/tab\""* ]] || fail "the first recovery: $(last_post)"
ok "each address is told once when it goes down and once when it is back, whatever the others do"

touch "$work/webhook-fails"
: > "$work/broken-hosts"
hosted
expect_eq "$status" 0 "the hosted check with all back"
expect_eq "$(hosted_posts)" 3 "posts while the webhook fails"
rm "$work/webhook-fails"
hosted
[[ "$(hosted_posts)" = 4 && "$(last_post)" == *"is back up: https://bravo.example.com/tab\""* ]] || fail "the recovery told late: $(last_post)"
ok "a message the webhook did not take is sent by the next check"

printf '[tab]\nhost = "Not A Host"\n' > "$runner/list/clients/alpha/hosting.toml"
: > "$work/asked"
hosted
expect_eq "$status" 1 "the hosted check with a hosting.toml it cannot read"
[[ "$out" == *"clients/alpha/hosting.toml"* ]] || fail "the unreadable file is not named: $out"
expect_eq "$(sort "$work/asked" | paste -sd ' ')" "bravo.example.com/tab chat.example.com/api" "what is asked beside an unreadable file"
ok "a hosting.toml that cannot be read fails the run and is named, and the other clients are still checked"

echo "all ${passed} uptime checks passed"
