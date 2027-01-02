#!/usr/bin/env bash
# The gateway's "assistant" routes: a call goes to the first route in the order
# DEMO_MODELS gives; an out-of-credit OpenRouter (HTTP 402) falls back to Gemini
# on the same call; a new order takes effect with a restart of the gateway's
# container alone (same image, nothing rebuilt); when every route fails the
# call fails, so inbox-core hands the message to a person as before; a route
# that hangs is passed over within every route's timeout together; and the
# daily cap is one total across the routes.
#
# Runs the bundle's LiteLLM image with the bundle's config and routes.py against
# one stand-in server for both Gemini's and OpenRouter's APIs, whose answer
# (a status code per provider, or 0 to hang) the test sets as it goes. Needs Docker; no key,
# no network beyond pulling the images. Touches only containers and a network
# named inboxcore-routetest-*, which it removes.
#
#   ./deploy/tests/model_routes_test.sh
set -euo pipefail

demo=$(cd "$(dirname "$0")/../demo" && pwd)
root=$(cd "$demo/../.." && pwd)
litellm_image=$(sed -n 's/^ *image: \(ghcr.io\/berriai\/litellm:.*\)$/\1/p' "$demo/compose.yaml" | head -n 1)
[ -n "$litellm_image" ] || { echo "FAIL: no LiteLLM image in compose.yaml" >&2; exit 1; }
net=inboxcore-routetest-net
gateway_name=inboxcore-routetest-gateway
provider_name=inboxcore-routetest-provider
redis_name=inboxcore-routetest-redis
# A fresh password and master key each run, as demo.sh makes them.
redis_password=$(python3 -c "import secrets; print(secrets.token_hex(16))")
master_key="sk-$(python3 -c "import secrets; print(secrets.token_hex(16))")"
work=$(mktemp -d)
cleanup() {
  docker rm -f "$gateway_name" "$provider_name" "$redis_name" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT
docker rm -f "$gateway_name" "$provider_name" "$redis_name" >/dev/null 2>&1 || true
docker network rm "$net" >/dev/null 2>&1 || true
passed=0
fail() {
  echo "FAIL: $*" >&2
  docker logs "$gateway_name" 2>&1 | tail -n 30 >&2 || true
  exit 1
}
ok() { passed=$((passed + 1)); echo "ok   $*"; }

docker network create "$net" >/dev/null
docker run -d --name "$redis_name" --network "$net" --network-alias redis \
  redis:7-alpine redis-server --requirepass "$redis_password" >/dev/null
# Answers like OpenRouter's chat completions and Gemini's generateContent, with
# the status /control last set for each, and prints a line for each call.
docker run -d --name "$provider_name" --network "$net" --network-alias provider -p 127.0.0.1::8080 \
  python:3.12-alpine python -u -c '
import json, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
status = {"openrouter": 200, "gemini": 200}
class H(BaseHTTPRequestHandler):
    def reply(self, code, body):
        out = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path == "/control":
            status.update(body)
            return self.reply(200, status)
        provider = "gemini" if ":generateContent" in self.path else "openrouter"
        print("CALL " + provider, flush=True)
        code = status[provider]
        if code == 0:
            time.sleep(60)
            return
        if code == 402:
            return self.reply(402, {"error": {"code": 402, "message": "Insufficient credits"}})
        if code != 200:
            return self.reply(code, {"error": {"code": code, "message": "unavailable"}})
        text = "from " + provider
        if provider == "gemini":
            return self.reply(200, {"candidates": [{"index": 0, "finishReason": "STOP",
                "content": {"role": "model", "parts": [{"text": text}]}}],
                "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1, "totalTokenCount": 2}})
        self.reply(200, {"id": "t", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})
    def log_message(self, *a): pass
ThreadingHTTPServer(("", 8080), H).serve_forever()
' >/dev/null
provider=http://$(docker port "$provider_name" 8080/tcp | head -n 1)

# The routes file, as demo.sh writes it, in the directory the gateway reads.
mkdir -p "$work/routes"
routes() { python3 -I "$demo/litellm/routes.py" "$@" > "$work/routes/assistant.yaml"; python3 -I "$demo/litellm/routes.py" embedding "$@" > "$work/routes/embedding.yaml"; }

# start_gateway BUDGET: the gateway as compose runs it, with both keys.
start_gateway() {
  docker rm -f "$gateway_name" >/dev/null 2>&1 || true
  docker run -d --name "$gateway_name" --network "$net" -p 127.0.0.1::4000 \
    -e LITELLM_MASTER_KEY="$master_key" -e REDIS_PASSWORD="$redis_password" \
    -e DEMO_DAILY_BUDGET_USD="$1" -e DEMO_GEMINI_MODEL=gemini/gemini-3.5-flash-lite -e DEMO_GEMINI_EMBEDDING_MODEL=gemini/gemini-embedding-2 \
    -e DEMO_OPENROUTER_MODEL=openrouter/google/gemini-3.5-flash-lite \
    -e GEMINI_API_KEY=dummy -e GEMINI_API_BASE=http://provider:8080 \
    -e OPENROUTER_API_KEY=dummy -e OPENROUTER_API_BASE=http://provider:8080 \
    -e PYTHONPATH=/etc/litellm -e STANDIN_RULES=/etc/litellm/standin.toml \
    -e LITELLM_LOCAL_MODEL_COST_MAP=True \
    -v "$demo/litellm/config.yaml:/etc/litellm/config.yaml:ro" \
    -v "$demo/litellm/standin_provider.py:/etc/litellm/standin_provider.py:ro" \
    -v "$demo/litellm/spend_cap.py:/etc/litellm/spend_cap.py:ro" \
    -v "$work/routes:/etc/litellm/routes:ro" \
    -v "$root/src/inbox_core/testing/standin_model.py:/etc/litellm/standin_model.py:ro" \
    -v "$demo/client/standin.toml:/etc/litellm/standin.toml:ro" \
    "$litellm_image" --config /etc/litellm/config.yaml --port 4000 --num_workers 1 >/dev/null
  wait_gateway
}
wait_gateway() {
  gateway=http://$(docker port "$gateway_name" 4000/tcp | head -n 1)
  for _ in $(seq 90); do
    curl -fsS "$gateway/health/readiness" >/dev/null 2>&1 && return 0
    sleep 2
  done
  fail "the gateway did not start"
}
answer() {
  curl -fsS -X POST "$provider/control" -H 'Content-Type: application/json' \
    -d "{\"openrouter\": $1, \"gemini\": $2}" >/dev/null
}
calls() { docker logs "$provider_name" 2>&1 | grep '^CALL ' | cut -c6- || true; }
# ask: one call for "assistant", as inbox-core makes it. Prints the HTTP
# status, then the reply's text; the providers called are in $asked.
ask() {
  local before out
  before=$(calls | wc -l)
  out=$(curl -sS -o "$work/reply.json" -w '%{http_code}' "$gateway/v1/chat/completions" \
    -H "Authorization: Bearer $master_key" -H 'Content-Type: application/json' \
    -d '{"model": "assistant", "messages": [{"role": "user", "content": "hello"}]}')
  asked=$(calls | sed -n "$((before + 1)),\$p" | paste -sd ' ' -)
  replied=$(python3 -c 'import json, sys
try:
    print(json.load(open(sys.argv[1]))["choices"][0]["message"]["content"])
except Exception:
    print("")' "$work/reply.json")
  status=$out
}

routes openrouter gemini
start_gateway 1.00

answer 200 200
ask
[ "$status" = 200 ] && [ "$replied" = "from openrouter" ] && [ "$asked" = openrouter ] \
  || fail "the first route: status $status, reply '$replied', called '$asked'"
ok "a call goes to the first route"

answer 402 200
ask
[ "$status" = 200 ] && [ "$replied" = "from gemini" ] && [ "$asked" = "openrouter gemini" ] \
  || fail "402 fallback: status $status, reply '$replied', called '$asked'"
ok "an out-of-credit OpenRouter (402) falls back to Gemini on the same call"

# The switch: a new routes file and a restart of the gateway's container alone.
image_before=$(docker inspect -f '{{.Image}}' "$gateway_name")
routes gemini openrouter
started=$(date +%s)
docker restart "$gateway_name" >/dev/null
wait_gateway
took=$(( $(date +%s) - started ))
[ "$(docker inspect -f '{{.Image}}' "$gateway_name")" = "$image_before" ] || fail "the image changed"
answer 200 200
ask
[ "$status" = 200 ] && [ "$replied" = "from gemini" ] && [ "$asked" = gemini ] \
  || fail "after the switch: status $status, reply '$replied', called '$asked'"
ok "a new order takes effect with a restart of the gateway alone, same image (${took}s)"

answer 402 503
ask
[ "$status" != 200 ] && [ "$asked" = "gemini openrouter" ] \
  || fail "every route failing: status $status, reply '$replied', called '$asked'"
ok "when every route fails the call fails ($status), so inbox-core hands off as before"

# A first route that hangs: the gateway gives up on it after its timeout and
# asks the next, inside every route's timeout together (the service's own wait
# outlasts that sum: tests/demo_e2e/test_14_model_reload.py).
route_wait=$(python3 -I -c '
import json, sys
lines = [line for line in open(sys.argv[1]) if not line.startswith("#")]
deployments = json.loads("".join(lines))["model_list"]
print(int(sum(d["litellm_params"]["timeout"] for d in deployments)))
' "$work/routes/assistant.yaml")
answer 200 0
started=$(date +%s)
ask
took=$(( $(date +%s) - started ))
[ "$status" = 200 ] && [ "$replied" = "from openrouter" ] && [ "$asked" = "gemini openrouter" ] \
  && [ "$took" -lt "$route_wait" ] \
  || fail "a hanging route: status $status, reply '$replied', called '$asked', ${took}s of ${route_wait}s"
ok "a first route that hangs falls back in ${took}s, inside the routes' ${route_wait}s together"

# The cap: smaller than one call. A call on Gemini spends it; with Gemini then
# failing, the call is refused before OpenRouter, which has spent nothing.
docker exec "$redis_name" redis-cli -a "$redis_password" --no-auth-warning DEL inbox-core:spend:1d >/dev/null
start_gateway 0.000004
answer 200 200
ask
[ "$status" = 200 ] && [ "$asked" = gemini ] || fail "the cap's first call: status $status, called '$asked'"
answer 200 503
ask
[ "$status" != 200 ] && [ -z "$asked" ] || fail "the cap across routes: status $status, called '$asked'"
grep -q 'budget' "$work/reply.json" || fail "the refusal does not name the budget: $(cat "$work/reply.json")"
ok "the daily cap is one total across the routes, and refuses before any route is called"
docker restart "$gateway_name" >/dev/null
wait_gateway
ask
[ "$status" != 200 ] && [ -z "$asked" ] || fail "the cap after a restart: status $status, called '$asked'"
ok "a restart does not reset the cap"

echo "all ${passed} checks passed"
