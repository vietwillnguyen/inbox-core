#!/usr/bin/env bash
# The multi-client host's gate on a model change, end to end on Docker
# (docs/hosted.md#the-model-gateway): a change to a client's routes or gateway key
# is applied while the gateway runs, then checked on the client's channels with
# the smoke test's --models, and put back when no model route classified a
# message. Real containers: the shared Chatwoot and proxy, the LiteLLM gateway
# with its Postgres and Redis, two made-up clients' services and the smoke test.
# A stand-in server answers for OpenRouter's API, either as a model (the stand-in
# model's rules) or with a sentence that is no classification, which the
# gateway's own check of a route takes as an answer: a route that answers but
# cannot classify. The operator's webhook is a local listener. No key, no model
# and no network beyond the images.
#
#   ./deploy/tests/hosted_models_e2e.sh
#
# Needs what hosted_e2e.sh needs, and the python:3.12-alpine image. About 3 GB of
# memory and 10 minutes.
E2E_CLIENT_SPECS=("e2ealpha:Alpine Hiking Club:ALPHA-FACT" "e2ebravo:Bravo Bike Hire:BRAVO-FACT")
# shellcheck source=deploy/tests/hosted_e2e_lib.sh
. "$(dirname "$0")/hosted_e2e_lib.sh"
# A model change's gate is its own check; the check after other changes is hosted_ops_e2e.sh's.
echo "CHECK_AFTER_CHANGE=off" >> "$work/host.conf"

provider=ic-e2e-provider
key_a=sk-e2e-gateway-key-a-00000000000000
key_a_next=sk-e2e-gateway-key-a-11111111111111
host_openrouter=sk-or-e2e-host-000000000000000000
alpha_openrouter=sk-or-e2e-alpha-11111111111111111

# --- the operator's webhook --------------------------------------------------------------
hooks=$work/hooks
mkdir -p "$hooks"
cat > "$work/listener.py" <<'PY'
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
port, folder = int(sys.argv[1]), sys.argv[2]
class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with open(f"{folder}/{self.path.strip('/')}.log", "a") as log:
            log.write(body["content"] + "\n")
        self.send_response(204)
        self.end_headers()
    def log_message(self, *args):
        pass
HTTPServer(("127.0.0.1", port), Handler).serve_forever()
PY
hookport=${HOSTED_E2E_HOOK_PORT:-18091}
python3 "$work/listener.py" "$hookport" "$hooks" &
listener=$!
# The stand-ins go first (the provider holds the network the lib removes); the lib's
# cleanup reads the script's exit status from $?, so it is put back before it runs, with
# errexit off: under it, putting back a failing status would end the script before cleanup.
stop_stand_ins() {
  local rc=$?
  set +e
  kill "$listener" 2>/dev/null
  docker rm -f "$provider" >/dev/null 2>&1
  (exit "$rc")
  cleanup
}
trap stop_stand_ins EXIT
operator() { cat "$hooks/operator.log" 2>/dev/null || true; }

put inbox-core/hosted/host/ALERT_URL "http://127.0.0.1:$hookport/operator"
put inbox-core/hosted/host/OPENROUTER_API_KEY "$host_openrouter"
put inbox-core/hosted/clients/e2ealpha/INBOX_CORE_MODEL_API_KEY "$key_a"
put inbox-core/hosted/clients/e2ebravo/INBOX_CORE_MODEL_API_KEY sk-e2e-gateway-key-b-00000000000000

echo "--- run: installs the stack and adds both clients on the stand-in route"
hostcmd run || fail "the first run failed"
[ -f "$state/clients/e2ealpha/enrolled" ] && [ -f "$state/clients/e2ebravo/enrolled" ] || fail "the clients were not added"

# --- the stand-in OpenRouter --------------------------------------------------------------
# It answers OpenAI's chat completions: "model" answers with the stand-in model's rules (a
# classification, or an answer from the knowledge), "text" with a sentence for every call.
docker run -d --name "$provider" --network "$network" --network-alias provider \
  -v "$src/src/inbox_core/testing/standin_model.py:/srv/standin_model.py:ro" \
  -v "$src/deploy/demo/client/standin.toml:/srv/standin.toml:ro" \
  python:3.12-alpine python -u -c '
import json, sys, threading, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, "/srv")
from standin_model import StandInModel
model = StandInModel.from_file("/srv/standin.toml")
state = {"answers": "text", "calls": 0, "last_key": ""}
lock = threading.Lock()
class H(BaseHTTPRequestHandler):
    def reply(self, body):
        out = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)
    def do_GET(self):
        self.reply(state)
    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}"
        if self.path == "/control":
            state.update(json.loads(raw))
            return self.reply(state)
        messages = json.loads(raw).get("messages") or []
        with lock:
            state["calls"] += 1
            state["last_key"] = self.headers.get("Authorization", "")[-6:]
        text = model.complete(messages) if state["answers"] == "model" else "Hello, how can I help you today?"
        tokens = max(1, len(json.dumps(messages)) // 4)
        self.reply({"id": uuid.uuid4().hex, "object": "chat.completion", "created": 0, "model": "stand-in",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": tokens, "completion_tokens": 20, "total_tokens": tokens + 20}})
    def log_message(self, *a):
        pass
ThreadingHTTPServer(("", 8080), H).serve_forever()
' >/dev/null || fail "the stand-in OpenRouter did not start"
control() {
  docker exec -e BODY="${1:-}" "$provider" python -c '
import json, os, urllib.request
body = os.environ["BODY"]
req = urllib.request.Request("http://127.0.0.1:8080/control", body.encode() if body else None, {"Content-Type": "application/json"})
print(json.dumps(json.load(urllib.request.urlopen(req, timeout=10))))
'
}
answers() { control "{\"answers\": \"$1\"}" >/dev/null; }
provider_calls() { control | python3 -c 'import json, sys; print(json.load(sys.stdin)["calls"])'; }
provider_key() { control | python3 -c 'import json, sys; print(json.load(sys.stdin)["last_key"])'; }
for _ in $(seq 30); do control >/dev/null 2>&1 && break; sleep 1; done
control >/dev/null || fail "the stand-in OpenRouter does not answer"

# The gateway's OpenRouter calls go to the stand-in, as hosted_gateway_test.sh's do: one
# more line in the gateway's settings, and the gateway restarted once to read it (its routes
# are in its database and come back with it).
echo "OPENROUTER_API_BASE=http://provider:8080" >> "$state/shared/litellm.env"
HOSTED_STATE=$state HOSTED_PROJECT=$project HOSTED_NETWORK=$network HOSTED_HTTP_BIND=127.0.0.1:$port GOOGLE_OAUTH_CLIENT_ID='' \
  docker compose -p "$project" -f "$checkout/deploy/hosted/compose.shared.yaml" up -d --no-deps --force-recreate litellm >/dev/null 2>&1 \
  || fail "the gateway could not be restarted"
gateway_ready() {
  docker compose -p "$project" exec -T litellm python -c "import json, urllib.request; assert json.load(urllib.request.urlopen('http://127.0.0.1:4000/health/readiness', timeout=3))['db'] == 'connected'" >/dev/null 2>&1
}
for _ in $(seq 90); do gateway_ready && break; sleep 2; done
gateway_ready || fail "the gateway did not come back after its restart"

serving() { printf '{"client":"%s"}' "$1" | docker compose -p "$project" exec -T litellm python /etc/litellm/gateway.py routes | awk '{print $3}' | paste -sd,; }
outcome() { cut -d' ' -f2 "$state/clients/$1/outcome"; }
detail() { cut -d' ' -f3- "$state/clients/$1/outcome"; }
# The classifier the client's newest audit record names (records hold no message text).
classifier() {
  docker exec "ic-$1" /app/.venv/bin/python -c '
import json
records = [json.loads(line) for line in open("/data/audit/audit.jsonl") if line.startswith("{")]
print([r for r in records if "classifier" in r][-1]["classifier"])
'
}
gw_status() {
  docker compose -p "$project" exec -T -e K="$1" -e G="$2" litellm python -c '
import json, os, urllib.error, urllib.request
body = {"model": os.environ["G"], "messages": [{"role": "user", "content": "ping"}], "max_tokens": 4}
req = urllib.request.Request("http://127.0.0.1:4000/v1/chat/completions", json.dumps(body).encode(),
    {"Authorization": "Bearer " + os.environ["K"], "Content-Type": "application/json"})
try:
    print(urllib.request.urlopen(req, timeout=60).status)
except urllib.error.HTTPError as error:
    print(error.code)
'
}
set_routes() {
  cd "$list"
  sed -i '/^\[limits\]/,$d' "clients/$1/hosting.toml"
  printf '\n[limits]\nroutes = ["%s"]\n' "$2" >> "clients/$1/hosting.toml"
  git commit --quiet -am "$1 on the $2 route"
  git push --quiet "$work/list.git" main
  cd "$src"
}

[ "$(serving e2ealpha)" = stand-in ] && [ "$(serving e2ebravo)" = stand-in ] || fail "the clients do not start on the stand-in route"
bravo_started=$(started e2ebravo)
ok "both clients run on the stand-in route, and the gateway's OpenRouter calls reach the stand-in"

# --- a route that answers the gateway's check but classifies nothing is put back ----------
echo "--- run: alpha's list entry moves it to an OpenRouter route that cannot classify"
calls=$(provider_calls)
set_routes e2ealpha openrouter
hostcmd run > "$work/run-revert.log" 2>&1 || fail "run failed: $(tail -n 5 "$work/run-revert.log")"
grep -q 'FAIL website: a model route classified the message' "$work/run-revert.log" \
  || fail "the gate did not fail on the model check: $(grep -E '^ *\| ' "$work/run-revert.log" | tail -n 5)"
[ "$(outcome e2ealpha)" = reverted ] || fail "the change was not reverted: $(cat "$state/clients/e2ealpha/outcome")"
[[ "$(detail e2ealpha)" == *"routes stand-in, are back and passed"* ]] || fail "the outcome does not say the routes before it passed: $(detail e2ealpha)"
[ "$(serving e2ealpha)" = stand-in ] || fail "the gateway does not serve the routes before the change: $(serving e2ealpha)"
[ "$(provider_calls)" -gt "$calls" ] || fail "the change never reached its route"
[[ "$(classifier e2ealpha)" == litellm:* ]] || fail "after the revert no model route classified the check's message: $(classifier e2ealpha)"
hostcmd check e2ealpha > "$work/check-after-revert.log" 2>&1 || fail "the client's check fails after the revert: $(grep -E '^ *\| ' "$work/check-after-revert.log" | tail -n 5)"
ok "run applies a route that answers the gateway's check but classifies nothing, its gate fails, and the routes before it are back and classify again"

# --- run leaves a refused change alone; reload-models tries it again ----------------------
calls=$(provider_calls)
before=$(cat "$state/clients/e2ealpha/outcome")
hostcmd run > "$work/run-held.log" 2>&1 || fail "the next run failed"
[ "$(provider_calls)" = "$calls" ] || fail "run tried the refused change again"
[ "$(cat "$state/clients/e2ealpha/outcome")" = "$before" ] && [ "$(serving e2ealpha)" = stand-in ] || fail "run changed alpha's models"
ok "the next run leaves the refused change alone"
if hostcmd reload-models e2ealpha > "$work/reload-revert.log" 2>&1; then fail "reload-models kept a change that failed its gate"; fi
[ "$(provider_calls)" -gt "$calls" ] || fail "reload-models did not try the refused change again"
[ "$(outcome e2ealpha)" = reverted ] && [ "$(serving e2ealpha)" = stand-in ] || fail "reload-models did not revert it again: $(cat "$state/clients/e2ealpha/outcome")"
ok "reload-models tries the refused change at once, fails non-zero and puts the routes back again"

# --- a new gateway key that fails the gate: the key before it is back on the service -----
put inbox-core/hosted/clients/e2ealpha/INBOX_CORE_MODEL_API_KEY "$key_a_next"
alpha_started=$(started e2ealpha)
if hostcmd reload-models e2ealpha > "$work/reload-key.log" 2>&1; then fail "reload-models kept a new key whose routes classify nothing"; fi
[ "$(started e2ealpha)" != "$alpha_started" ] || fail "the service was not restarted for the new key"
[ "$(outcome e2ealpha)" = reverted ] || fail "the key change was not reverted: $(cat "$state/clients/e2ealpha/outcome")"
grep -q "^INBOX_CORE_MODEL_API_KEY=${key_a}\$" "$state/clients/e2ealpha/service.env" || fail "the service is not back on the key before the change"
[ "$(docker exec ic-e2ealpha /app/.venv/bin/python -c 'import os; print(os.environ["INBOX_CORE_MODEL_API_KEY"])')" = "$key_a" ] \
  || fail "the running service does not hold the key before the change"
[ "$(gw_status "$key_a" assistant-e2ealpha)" = 200 ] || fail "the key before the change does not answer on alpha's group"
[ "$(gw_status "$key_a_next" assistant-e2ealpha)" != 200 ] || fail "the refused key still answers"
[ "$(serving e2ealpha)" = stand-in ] || fail "the routes before the change are not back"
grep -q 'client e2ealpha: reverted\. the change to routes openrouter with a new gateway key failed' <<<"$(operator)" \
  || fail "the operator was not told of the refused key, in words apart from the refused routes: $(operator)"
put inbox-core/hosted/clients/e2ealpha/INBOX_CORE_MODEL_API_KEY "$key_a"
ok "a new key that fails the gate is put back: the service runs on the key before it, which answers, the new one does not, and the operator is told"

# --- a change whose route classifies passes, and is what is put back later -----------------
answers model
calls=$(provider_calls)
models=$(hostcmd reload-models e2ealpha) || fail "reload-models of a route that classifies failed: $(tail -n 3 "$state/history.log")"
[[ "$models" == *"assistant-e2ealpha: openrouter"* ]] || fail "reload-models does not list the new route: $models"
[ "$(outcome e2ealpha)" = models ] && [[ "$(detail e2ealpha)" == *"a model route answered on every channel"* ]] \
  || fail "the passing change is not recorded: $(cat "$state/clients/e2ealpha/outcome")"
[ ! -e "$state/clients/e2ealpha/gateway.refused" ] || fail "a change that passed is still held"
[ "$(provider_calls)" -gt "$calls" ] || fail "the passing change did not reach its route"
[[ "$(classifier e2ealpha)" == litellm:* ]] || fail "the check's message was not classified by a model route: $(classifier e2ealpha)"
ok "a change whose route classifies passes its gate on the client's channels and is kept"

# --- when the settings before it fail too: revert-failed, the operator is told -----------------
answers text
put inbox-core/hosted/clients/e2ealpha/OPENROUTER_API_KEY "$alpha_openrouter"
if hostcmd reload-models e2ealpha > "$work/reload-revert-failed.log" 2>&1; then fail "reload-models kept a change that failed its gate"; fi
[ "$(outcome e2ealpha)" = revert-failed ] || fail "the outcome is not revert-failed: $(cat "$state/clients/e2ealpha/outcome")"
[[ "$(detail e2ealpha)" == *"routes openrouter with a new openrouter key failed"*"routes openrouter, are back but failed the same check"* ]] \
  || fail "the outcome does not say which change failed and that the settings before it failed: $(detail e2ealpha)"
[ "$(provider_key)" = "${host_openrouter: -6}" ] || fail "the settings before the change (the host's OpenRouter key) are not what serves"
grep -q 'client e2ealpha: revert-failed\.' <<<"$(operator)" || fail "the operator was not told: $(operator)"
calls=$(provider_calls)
hostcmd run > "$work/run-held-2.log" 2>&1 || fail "the run after revert-failed failed"
[ "$(provider_calls)" = "$calls" ] || fail "run tried the refused change again after revert-failed"
[ "$(grep -c 'revert-failed' <<<"$(operator)")" = 1 ] || fail "the operator heard revert-failed more than once: $(operator)"
ok "when the settings before it fail the same check the outcome is revert-failed, the operator hears it once, and run leaves it alone"

# --- a paused client's model change waits for it to serve again ----------------------------
hostcmd pause e2ealpha >/dev/null || fail "pause failed"
calls=$(provider_calls)
if hostcmd reload-models e2ealpha > "$work/reload-paused.log" 2>&1; then fail "reload-models changed a paused client's models"; fi
grep -q 'is paused' "$work/reload-paused.log" || fail "the refusal does not say why: $(tail -n 2 "$work/reload-paused.log")"
[ "$(provider_calls)" = "$calls" ] || fail "a paused client's change reached its route"
hostcmd resume e2ealpha >/dev/null || fail "resume failed"
ok "reload-models refuses a paused client, whose channels cannot be checked"

# --- the other client ----------------------------------------------------------------------
[ "$(started e2ebravo)" = "$bravo_started" ] || fail "bravo's service was restarted by alpha's model changes"
[ "$(serving e2ebravo)" = stand-in ] || fail "bravo's routes changed: $(serving e2ebravo)"
[ "$(gw_status sk-e2e-gateway-key-b-00000000000000 assistant-e2ebravo)" = 200 ] || fail "bravo's key no longer answers"
ok "the other client is never restarted and its routes and key are untouched"

summary
