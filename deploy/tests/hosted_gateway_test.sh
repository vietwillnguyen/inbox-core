#!/usr/bin/env bash
# The multi-client host's shared gateway, as compose.shared.yaml runs it: the
# pinned LiteLLM image with the shared Postgres and Redis, two made-up clients
# (alpha and bravo) each with a model group and a gateway key of their own.
# Proves what deploy/hosted/litellm/gateway.py and spend_cap.py rely on: a key
# reaches only its own group; each client's daily cap counts apart and, once
# Redis cannot be read, no call goes through; a client's routes and key change
# while the gateway runs (its container never restarts), a change whose route
# does not answer is put back, and the old key stops working only once the new
# one is in; every call is recorded under its client, a caller cannot move its
# cost to another client, and no message text or key reaches the gateway's
# logs, its records or the commands' output.
#
# A stand-in server answers for Gemini's and OpenRouter's APIs, so no key, no
# model and no network beyond pulling the images are used. Needs Docker. Touches
# only a compose project, a network and containers named inboxcore-gwtest*,
# which it removes.
#
#   ./deploy/tests/hosted_gateway_test.sh
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
hosted=$root/deploy/hosted
project=inboxcore-gwtest
net=$project-net
secret() { python3 -c "import secrets; print(secrets.token_hex(16))"; }
work=$(mktemp -d)
mkdir -p "$work/shared"
hosted_state=$work
outputs=$work/outputs.log
: > "$outputs"
passed=0
fail() {
  echo "FAIL: $*" >&2
  tail -n 5 "$outputs" >&2 || true
  compose logs --tail 20 litellm >&2 2>&1 || true
  exit 1
}
ok() { passed=$((passed + 1)); echo "ok   $*"; }

compose() {
  HOSTED_STATE=$hosted_state HOSTED_PROJECT=$project HOSTED_NETWORK=$net \
    docker compose -p "$project" -f "$hosted/compose.shared.yaml" "$@"
}
cleanup() {
  compose down -v --remove-orphans >/dev/null 2>&1 || true
  docker rm -f "$project-provider" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  rm -rf "$work"
}
[ -n "${KEEP:-}" ] || trap cleanup EXIT
cleanup_first() { compose down -v --remove-orphans >/dev/null 2>&1 || true; docker rm -f "$project-provider" >/dev/null 2>&1 || true; docker network rm "$net" >/dev/null 2>&1 || true; }
cleanup_first
docker network create "$net" >/dev/null

# Fresh secrets, as the host agent makes them.
redis_password=$(secret)
db_password=$(secret)
gateway_secrets=$work/shared/gateway.secrets
cat > "$gateway_secrets" <<ENV
LITELLM_MASTER_KEY=sk-$(secret)
LITELLM_SALT_KEY=sk-$(secret)
LITELLM_DB_PASSWORD=$db_password
ENV
cat > "$work/shared/chatwoot.env" <<ENV
POSTGRES_PASSWORD=$(secret)
REDIS_PASSWORD=$redis_password
ENV
# The gateway's own settings and what the stand-in server changes: where the
# provider SDKs send their calls.
{
  cat "$gateway_secrets"
  echo "DATABASE_URL=postgresql://litellm:${db_password}@postgres:5432/litellm"
  echo "REDIS_PASSWORD=$redis_password"
  echo "DEMO_DAILY_BUDGET_USD=5"
  echo "GEMINI_API_BASE=http://provider:8080"
  echo "OPENROUTER_API_BASE=http://provider:8080"
} > "$work/shared/litellm.env"
: > "$work/shared/spend.env"
: > "$work/shared/mail.env"
mkdir -p "$work/routes"

prompt_marker="visitor-says-$(secret)"
reply_marker="model-replies-$(secret)"
embed_marker="text-to-embed-$(secret)"
gemini_key="AIza-test-$(secret)"
openrouter_key="sk-or-test-$(secret)"
key_alpha="sk-alpha-$(secret)"
key_bravo="sk-bravo-$(secret)"
key_bravo_next="sk-bravo-next-$(secret)"
key_carol="sk-carol-$(secret)"

# A server that answers like Gemini's generateContent and batchEmbedContents and OpenRouter's chat
# completions, a 4-number vector for each text embedded (whatever the model is called, so two model
# names give vectors of one size), with the status /control last set for each, 1000 prompt tokens
# and 100 reply tokens a call (0.0009 US dollars at the gateway's prices).
docker run -d --name "$project-provider" --network "$net" --network-alias provider \
  -e REPLY="$reply_marker" python:3.12-alpine python -u -c '
import json, os, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
status = {"openrouter": 200, "gemini": 200}
seen_models = []
class H(BaseHTTPRequestHandler):
    def reply(self, code, body):
        out = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)
    def do_GET(self):
        self.reply(200, {"models": seen_models})
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"])) or b"{}"
        if self.path == "/control":
            status.update(json.loads(raw))
            return self.reply(200, status)
        if ":batchEmbedContents" in self.path or ":embedContent" in self.path:
            seen_models.append(self.path.split("/models/")[1].split(":")[0])
            body = json.loads(raw)
            texts = body.get("requests") or [body]
            vectors = [{"values": [float(len(str(t))), 1.0, 2.0, 3.0]} for t in texts]
            if ":embedContent" in self.path:
                return self.reply(200, {"embedding": vectors[0]})
            return self.reply(200, {"embeddings": vectors})
        provider = "gemini" if ":generateContent" in self.path else "openrouter"
        code = status[provider]
        if code == 418:
            return self.reply(400, {"error": {"code": 400, "message": "bad request: " + raw.decode()}})
        if code != 200:
            return self.reply(code, {"error": {"code": code, "message": "unavailable"}})
        text = os.environ["REPLY"] + " from " + provider
        if provider == "gemini":
            return self.reply(200, {"candidates": [{"index": 0, "finishReason": "STOP",
                "content": {"role": "model", "parts": [{"text": text}]}}],
                "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 100, "totalTokenCount": 1100}})
        self.reply(200, {"id": uuid.uuid4().hex, "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100}})
    def log_message(self, *a): pass
ThreadingHTTPServer(("", 8080), H).serve_forever()
' >/dev/null
# models_asked: the Gemini model names the provider was asked for, in order.
models_asked() {
  compose exec -T litellm python -c '
import json, urllib.request
print(" ".join(json.load(urllib.request.urlopen("http://provider:8080/", timeout=10))["models"]))
'
}
provider_answers() {
  compose exec -T litellm python -c '
import json, sys, urllib.request
req = urllib.request.Request("http://provider:8080/control", json.dumps({"gemini": int(sys.argv[1]), "openrouter": int(sys.argv[2])}).encode(),
    {"Content-Type": "application/json"})
urllib.request.urlopen(req, timeout=10).read()
' "$1" "$2"
}

compose up -d postgres redis >/dev/null 2>&1 || fail "could not start the shared Postgres and Redis"
for _ in $(seq 60); do
  compose exec -T postgres pg_isready -q -h postgres -U postgres >/dev/null 2>&1 && break
  sleep 1
done
compose exec -T postgres pg_isready -q -h postgres -U postgres >/dev/null 2>&1 || fail "the database did not start"
# The gateway's database and role, as the agent's gateway_database makes them.
sql_text=$(sed -n '/^gateway_database() {$/,/^}$/p' "$hosted/inbox-core-host" | sed -n '/^\\getenv/,/^SQL$/p' | sed '$d')
[ -n "$sql_text" ] || fail "the agent has no gateway_database"
compose exec -T -e LITELLM_DB_PASSWORD="$db_password" postgres psql -q -v ON_ERROR_STOP=1 -U postgres -d postgres >/dev/null <<SQL || fail "could not make the gateway's database"
$sql_text
SQL
compose up -d litellm >/dev/null 2>&1 || fail "could not start the gateway"
ready=""
for _ in $(seq 90); do
  if compose exec -T litellm python -c "import json, urllib.request; assert json.load(urllib.request.urlopen('http://127.0.0.1:4000/health/readiness', timeout=3))['db'] == 'connected'" >/dev/null 2>&1; then ready=1; break; fi
  sleep 2
done
[ -n "$ready" ] || fail "the gateway did not start with its database"
compose exec -T litellm python /etc/litellm/spend_report.py ensure >/dev/null || fail "could not keep the records metadata only"
started() { docker inspect -f '{{.State.StartedAt}}' "$(compose ps -q litellm)"; }
gateway_started=$(started)

gateway() { compose exec -T litellm python /etc/litellm/gateway.py "$@"; }
# spec NAME CAP KEY ROUTES...: a client's wanted state, as the agent's gateway_spec builds it.
spec() {
  python3 -I - "$@" <<PYTHON
import json, sys
name, cap, key, *routes = sys.argv[1:]
spec = {"client": name, "cap_usd": float(cap), "client_key": key, "routes": routes,
    "provider_keys": {r: {"gemini": "$gemini_key", "openrouter": "$openrouter_key"}[r] for r in routes}}
if "${EMBEDDING_MODEL:-}":
    spec["embedding_model"] = "${EMBEDDING_MODEL:-}"
print(json.dumps(spec))
PYTHON
}
# payload SPEC STATE: what check and abort take, as the agent's gateway_payload makes it.
payload() {
  GW_SPEC=$1 GW_STATE=$2 python3 -I -c '
import json, os, uuid
spec, state = json.loads(os.environ["GW_SPEC"]), json.loads(os.environ["GW_STATE"])
print(json.dumps({"client": spec["client"], "client_key": spec["client_key"],
    "added": state["added"], "created_key": state["created_key"]}))
'
}
# stage SPEC: apply, check and settle, as client_models does; prints nothing, fails when any step does.
stage() {
  local state
  state=$(printf '%s' "$1" | gateway apply 2>>"$outputs") || return 1
  printf '%s\n' "$state" >> "$outputs"
  payload "$1" "$state" | gateway check >>"$outputs" 2>&1 || { payload "$1" "$state" | gateway abort >>"$outputs" 2>&1; return 1; }
  printf '%s' "$1" | gateway settle >>"$outputs" 2>&1
}
routes_of() { printf '{"client":"%s"}' "$1" | gateway routes | grep '^  order' | awk '{print $3}' | paste -sd, - ; }
# ask KEY GROUP [TAGS_JSON]: one call as inbox-core makes it. Prints the status and the answer's route.
ask() {
  compose exec -T -e K="$1" -e G="$2" -e T="${3:-[]}" -e M="$prompt_marker" litellm python -c '
import json, os, urllib.error, urllib.request
body = {"model": os.environ["G"], "messages": [{"role": "user", "content": os.environ["M"]}],
        "metadata": {"tags": json.loads(os.environ["T"])}}
req = urllib.request.Request("http://127.0.0.1:4000/v1/chat/completions", json.dumps(body).encode(),
    {"Authorization": "Bearer " + os.environ["K"], "Content-Type": "application/json"})
try:
    reply = urllib.request.urlopen(req, timeout=60)
    print(reply.status, json.load(reply)["choices"][0]["message"]["content"].split()[-1])
except urllib.error.HTTPError as error:
    print(error.code, "refused")
'
}
# embed KEY GROUP [TAGS_JSON] [REPEAT]: one embedding call as inbox-core makes it. Prints the status and the
# vector's size, then the headers that name what served it (or "refused").
embed() {
  compose exec -T -e K="$1" -e G="$2" -e T="${3:-[]}" -e M="$embed_marker" -e R="${4:-1}" litellm python -c '
import json, os, urllib.error, urllib.request
body = {"model": os.environ["G"], "input": [os.environ["M"] * int(os.environ["R"])],
        "metadata": {"tags": json.loads(os.environ["T"])}}
req = urllib.request.Request("http://127.0.0.1:4000/v1/embeddings", json.dumps(body).encode(),
    {"Authorization": "Bearer " + os.environ["K"], "Content-Type": "application/json"})
try:
    reply = urllib.request.urlopen(req, timeout=60)
    data = json.load(reply)
    print(reply.status, len(data["data"][0]["embedding"]), data.get("model"), reply.headers.get("x-litellm-model-id"), reply.headers.get("x-litellm-model-name"))
except urllib.error.HTTPError as error:
    print(error.code, "refused")
'
}
redis() { compose exec -T redis redis-cli -a "$redis_password" --no-auth-warning "$@"; }
report() { compose exec -T litellm python /etc/litellm/spend_report.py "$@"; }
rows() { compose exec -T postgres psql -q -X -At -U postgres -d litellm -c "$1"; }
wait_rows() {
  for _ in $(seq 60); do
    [ "$(rows 'SELECT count(*) FROM "LiteLLM_SpendLogs"')" -ge "$1" ] && return 0
    sleep 1
  done
  fail "the gateway recorded fewer than $1 calls"
}

alpha=$(spec alpha 0.002 "$key_alpha" gemini openrouter)
bravo=$(spec bravo 1 "$key_bravo" gemini openrouter)
stage "$alpha" || fail "could not add alpha"
stage "$bravo" || fail "could not add bravo"
carol=$(spec carol 1 "$key_carol" gemini)
stage "$carol" || fail "could not add carol"
[ "$(routes_of alpha)" = "gemini,openrouter" ] || fail "alpha's routes: $(routes_of alpha)"
ok "two clients are added through stored models, each with a group and a key"

# --- a key reaches only its own group ---------------------------------------
[ "$(ask "$key_bravo" assistant-bravo)" = "200 gemini" ] || fail "bravo on its own group: $(ask "$key_bravo" assistant-bravo)"
[ "$(ask "$key_bravo" assistant-alpha)" = "403 refused" ] || fail "bravo's key reached alpha's group"
[ "$(ask "$key_alpha" assistant-bravo)" = "403 refused" ] || fail "alpha's key reached bravo's group"
[ "$(ask not-a-key assistant-bravo | cut -c1-3)" = "401" ] || fail "an unknown key was served"
ok "a client's key answers on its own group and is refused on another client's"

# --- each client's cap counts apart ----------------------------------------
refused=""
for _ in 1 2 3 4 5 6; do
  case "$(ask "$key_alpha" assistant-alpha)" in 200*) ;; *) refused=1; break ;; esac
done
[ -n "$refused" ] || fail "alpha was not refused after its cap of 0.002 US dollars"
for _ in 1 2 3 4 5; do
  [ "$(ask "$key_bravo" assistant-bravo)" = "200 gemini" ] || fail "bravo was refused because alpha spent its cap"
done
alpha_spent=$(redis get inbox-core:spend:1d:alpha | tr -d '\r')
bravo_spent=$(redis get inbox-core:spend:1d:bravo | tr -d '\r')
# A call costs 0.0009: alpha's cap of 0.002 lets three through (the first is the add's own check),
# and bravo, with a cap of 1, has gone well past what alpha was allowed.
python3 -I -c 'import sys; a, b = map(float, sys.argv[1:]); assert 0.002 <= a < 0.0037 and b > 0.005, (a, b)' "$alpha_spent" "$bravo_spent" \
  || fail "counts: alpha $alpha_spent, bravo $bravo_spent"
ok "alpha stops at its own daily cap while bravo, with its own count, still answers"

# --- Redis down: nothing goes through ---------------------------------------
compose stop redis >/dev/null 2>&1
out=$(ask "$key_bravo" assistant-bravo)
compose start redis >/dev/null 2>&1
case "$out" in 200*) fail "bravo was served with Redis down: $out" ;; esac
for _ in $(seq 30); do
  [ "$(ask "$key_bravo" assistant-bravo)" = "200 gemini" ] && recovered=1 && break
  sleep 2
done
[ -n "${recovered:-}" ] || fail "bravo was not served again once Redis was back"
# The records keep being written once Redis is back.
before=$(rows 'SELECT count(*) FROM "LiteLLM_SpendLogs"')
ask "$key_bravo" assistant-bravo >/dev/null
wait_rows $((before + 1))
ok "with Redis unreadable the call is refused (the cap fails closed), and serves again when it is back"

# --- routes and key change while the gateway runs ---------------------------
bravo_swapped=$(spec bravo 1 "$key_bravo" openrouter gemini)
stage "$bravo_swapped" || fail "could not reorder bravo's routes"
[ "$(routes_of bravo)" = "openrouter,gemini" ] || fail "bravo's order after the change: $(routes_of bravo)"
[ "$(ask "$key_bravo" assistant-bravo)" = "200 openrouter" ] || fail "bravo is not answered by its new first route"
# A change one of whose routes does not answer is refused and the old order stays.
provider_answers 200 500
if stage "$bravo"; then fail "a route that does not answer was accepted"; fi
[ "$(routes_of bravo)" = "openrouter,gemini" ] || fail "the old order was not put back: $(routes_of bravo)"
[ "$(ask "$key_bravo" assistant-bravo)" = "200 gemini" ] || fail "bravo is not served by its old routes after the refused change"
provider_answers 200 200
# A new key: the old one is refused only once the new one is in.
bravo_rotated=$(spec bravo 1 "$key_bravo_next" openrouter gemini)
state=$(printf '%s' "$bravo_rotated" | gateway apply)
[ "$(ask "$key_bravo" assistant-bravo)" = "200 openrouter" ] || fail "the old key stopped before the new one was in"
[ "$(ask "$key_bravo_next" assistant-bravo)" = "200 openrouter" ] || fail "the new key is not served beside the old"
payload "$bravo_rotated" "$state" | gateway check >/dev/null || fail "the new key did not pass its check"
printf '%s' "$bravo_rotated" | gateway settle >/dev/null
before=$(rows 'SELECT count(*) FROM "LiteLLM_SpendLogs"')
ask "$key_bravo_next" assistant-bravo >/dev/null
wait_rows $((before + 1))
[ "$(ask "$key_bravo" assistant-bravo | cut -c1-3)" = "401" ] || fail "the old key still works after the change"
[ "$(ask "$key_bravo_next" assistant-bravo)" = "200 openrouter" ] || fail "the new key stopped working"
[ "$(started)" = "$gateway_started" ] || fail "the gateway restarted"
ok "reorder, a refused change that puts the old order back, and a key change all apply with the gateway never restarted"

# --- records by client -------------------------------------------------------
# bravo's call that claims to be alpha's: the gateway sets the client from the key.
calls_before=$(report show alpha | grep '^all ' | awk '{print $2}')
ask "$key_bravo_next" assistant-bravo '["client:alpha","purpose:answer"]' >/dev/null
wait_rows 8
for _ in $(seq 30); do
  bravo_report=$(report show bravo)
  grep -q 'purpose answer' <<<"$bravo_report" && break
  sleep 1
done
calls_after=$(report show alpha | grep '^all ' | awk '{print $2}')
[ "$calls_before" = "$calls_after" ] || fail "a call with a forged client tag was counted for alpha ($calls_before to $calls_after)"
grep -q 'purpose answer' <<<"$bravo_report" || fail "bravo's own tagged call is not in its report: $bravo_report"
monthly=$(report monthly)
[[ "$monthly" == *alpha* && "$monthly" == *bravo* && "$monthly" == *"Model cost by client"* ]] || fail "the monthly report: $monthly"
# A call refused at the door (a key asking for another client's group) never reaches a route
# or the hook, so it carries no client; every call that reached a route does.
untagged=$(rows "SELECT count(*) FROM \"LiteLLM_SpendLogs\" WHERE model_id <> '' AND request_tags::text NOT LIKE '%client:%'")
[ "$untagged" = 0 ] || fail "$untagged calls that reached a route are recorded under no client"
ok "calls are recorded under their key's client, a forged tag moves no cost, and the report and the monthly cost count per client"

# --- embeddings on the client's own group -----------------------------------
# carol has the gemini route, so the host gave her an embedding group beside her chat group.
[ "$(embed "$key_carol" embedding-carol | cut -d' ' -f1,2)" = "200 4" ] || fail "carol's key did not embed on her own group: $(embed "$key_carol" embedding-carol)"
[ "$(ask "$key_carol" assistant-carol)" = "200 gemini" ] || fail "carol's key lost her chat group"
[ "$(embed "$key_carol" embedding-bravo)" = "403 refused" ] || fail "carol's key embedded on bravo's group"
[ "$(embed "$key_bravo_next" embedding-carol)" = "403 refused" ] || fail "bravo's key embedded on carol's group"
ok "a client's key embeds on its own embedding group and is refused on another client's"

# The cost lands in the client's own count, the call is tagged with the client whatever tag it sent,
# and it is recorded under that client.
spent_before=$(redis get inbox-core:spend:1d:carol | tr -d '\r')
[ "$(embed "$key_carol" embedding-carol '["client:bravo"]' 2000 | cut -d' ' -f1)" = 200 ] || fail "carol's long embedding was refused"
for _ in $(seq 30); do
  spent_after=$(redis get inbox-core:spend:1d:carol | tr -d '\r')
  python3 -I -c 'import sys; b, a = map(float, sys.argv[1:]); sys.exit(0 if a - b > 0.001 else 1)' "${spent_before:-0}" "${spent_after:-0}" && break
  sleep 1
done
python3 -I -c 'import sys; b, a = map(float, sys.argv[1:]); assert a - b > 0.001, (b, a)' "${spent_before:-0}" "${spent_after:-0}" \
  || fail "the embedding's cost was not counted for carol: $spent_before to $spent_after"
for _ in $(seq 30); do
  [ "$(rows "SELECT count(*) FROM \"LiteLLM_SpendLogs\" WHERE model_group = 'embedding-carol' AND request_tags::text LIKE '%client:carol%'")" -ge 2 ] && break
  sleep 1
done
[ "$(rows "SELECT count(*) FROM \"LiteLLM_SpendLogs\" WHERE model_group = 'embedding-carol' AND request_tags::text LIKE '%client:carol%'")" -ge 2 ] || fail "carol's embeddings are not recorded under her"
[ "$(rows "SELECT count(*) FROM \"LiteLLM_SpendLogs\" WHERE model_group = 'embedding-carol' AND request_tags::text LIKE '%client:bravo%'")" = 0 ] || fail "an embedding carried another client's tag"
ok "an embedding's cost counts in its client's cap, and it is tagged and recorded under its client"

# The service tells a change of embedding model by the model the gateway names in a header: the
# response's own model field always repeats the group's name.
first=$(embed "$key_carol" embedding-carol)
[ "$(cut -d' ' -f3 <<<"$first")" = embedding-carol ] || fail "the response model field is not the group's name: $first"
[ "$(cut -d' ' -f5 <<<"$first")" = gemini/gemini-embedding-2 ] || fail "the header does not name the model: $first"
EMBEDDING_MODEL=gemini/gemini-embedding-3 stage "$(EMBEDDING_MODEL=gemini/gemini-embedding-3 spec carol 1 "$key_carol" gemini)" || fail "could not change carol's embedding model"
second=$(embed "$key_carol" embedding-carol)
[ "$(cut -d' ' -f2,3,5 <<<"$second")" = "4 embedding-carol gemini/gemini-embedding-3" ] || fail "the header did not follow the model change: $second"
[ "$(models_asked | tr ' ' '\n' | tail -n 1)" = gemini-embedding-3 ] || fail "the provider was not asked for the new model"
ok "a change of embedding model keeps the vector size and the response's model field but changes the header"

# --- no text and no key anywhere --------------------------------------------
provider_answers 418 418
ask "$key_bravo_next" assistant-bravo >/dev/null || true
provider_answers 200 200
# The gateway logs the refused call after it answers: wait for that line.
# (The log goes to a variable: grep -q ends a pipe early, which pipefail reads as a failure.)
for _ in $(seq 30); do
  gateway_log=$(compose logs litellm 2>&1)
  grep -q "(text withheld)" <<<"$gateway_log" && break
  sleep 1
done
grep -q "(text withheld)" <<<"$gateway_log" || fail "the provider's refusal never reached the gateway's log"
leaks=""
for needle in "$prompt_marker" "$reply_marker" "$embed_marker" "$gemini_key" "$openrouter_key" "$key_alpha" "$key_bravo" "$key_bravo_next"; do
  grep -qF -- "$needle" "$outputs" && leaks+=" output:${needle:0:12}"
  ! grep -qF -- "$needle" <<<"$gateway_log" || leaks+=" log:${needle:0:12}"
  [ "$(rows "SELECT count(*) FROM \"LiteLLM_SpendLogs\" t WHERE t::text LIKE '%${needle}%'")" = 0 ] || leaks+=" records:${needle:0:12}"
done
[ -z "$leaks" ] || fail "found where it must not be:$leaks"
ok "no message text, reply or key is in the gateway's logs, records or the commands' output"

# --- removing a client -------------------------------------------------------
printf '{"client":"alpha"}' | gateway remove >/dev/null || fail "could not remove alpha"
[ -z "$(routes_of alpha)" ] || fail "alpha's routes are still served"
[ "$(ask "$key_alpha" assistant-alpha | cut -c1-3)" = "401" ] || fail "alpha's key still works"
[ "$(ask "$key_bravo_next" assistant-bravo)" = "200 openrouter" ] || fail "removing alpha changed bravo"
ok "removing a client drops its routes and key and leaves the others as they were"

echo "$passed checks passed"
