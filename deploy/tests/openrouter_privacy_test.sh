#!/usr/bin/env bash
# What the demo's gateway asks of OpenRouter: the openrouter route sends the
# provider preferences data_collection: deny (skip providers that store user
# data non-transiently and may train on it) and zdr: true (only endpoints with
# a zero data retention policy). OpenRouter's request format is the oracle:
# https://openrouter.ai/docs/features/provider-routing
#
# Runs the bundle's LiteLLM image with the bundle's config against a stand-in
# for OpenRouter that records each request body. Needs Docker; no key, no
# network beyond pulling the images. Touches only containers and a network
# named inboxcore-ortest-*, which it removes.
#
#   ./deploy/tests/openrouter_privacy_test.sh
set -euo pipefail

demo=$(cd "$(dirname "$0")/../demo" && pwd)
root=$(cd "$demo/../.." && pwd)
litellm_image=$(sed -n 's/^ *image: \(ghcr.io\/berriai\/litellm:.*\)$/\1/p' "$demo/compose.yaml" | head -n 1)
[ -n "$litellm_image" ] || { echo "FAIL: no LiteLLM image in compose.yaml" >&2; exit 1; }
net=inboxcore-ortest-net
# A fresh password and master key each run, as demo.sh makes them, so none sits in the source.
redis_password=$(python3 -c "import secrets; print(secrets.token_hex(16))")
master_key="sk-$(python3 -c "import secrets; print(secrets.token_hex(16))")"
containers=(inboxcore-ortest-gateway inboxcore-ortest-openrouter inboxcore-ortest-redis)
routes=$(mktemp -d)
cleanup() {
  docker rm -f "${containers[@]}" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  rm -rf "$routes"
}
trap cleanup EXIT
docker rm -f "${containers[@]}" >/dev/null 2>&1 || true
docker network rm "$net" >/dev/null 2>&1 || true
# The routes file demo.sh writes for DEMO_MODELS=openrouter.
python3 -I "$demo/litellm/routes.py" openrouter > "$routes/assistant.yaml"
python3 -I "$demo/litellm/routes.py" embedding openrouter > "$routes/embedding.yaml"
passed=0
fail() {
  echo "FAIL: $*" >&2
  docker logs inboxcore-ortest-gateway 2>&1 | tail -n 30 >&2 || true
  exit 1
}
ok() { passed=$((passed + 1)); echo "ok   $*"; }

docker network create "$net" >/dev/null
docker run -d --name inboxcore-ortest-redis --network "$net" --network-alias redis \
  redis:7-alpine redis-server --requirepass "$redis_password" >/dev/null
# Answers like OpenRouter's chat completions endpoint and prints each body.
docker run -d --name inboxcore-ortest-openrouter --network "$net" --network-alias openrouter \
  python:3.12-alpine python -u -c '
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        print("BODY " + json.dumps(json.loads(body)), flush=True)
        out = json.dumps({"id": "t", "object": "chat.completion", "created": 0,
            "model": "m", "choices": [{"index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": "ok"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)
    def log_message(self, *a): pass
HTTPServer(("", 8080), H).serve_forever()
' >/dev/null
docker run -d --name inboxcore-ortest-gateway --network "$net" -p 127.0.0.1::4000 \
  -e LITELLM_MASTER_KEY="$master_key" -e REDIS_PASSWORD="$redis_password" \
  -e DEMO_DAILY_BUDGET_USD=1.00 -e DEMO_GEMINI_MODEL=gemini/gemini-3.5-flash-lite \
  -e DEMO_OPENROUTER_MODEL=openrouter/google/gemini-3.5-flash-lite \
  -e OPENROUTER_API_KEY=dummy -e OPENROUTER_API_BASE=http://openrouter:8080 \
  -e PYTHONPATH=/etc/litellm -e STANDIN_RULES=/etc/litellm/standin.toml \
  -e LITELLM_LOCAL_MODEL_COST_MAP=True \
  -v "$demo/litellm/config.yaml:/etc/litellm/config.yaml:ro" \
  -v "$demo/litellm/standin_provider.py:/etc/litellm/standin_provider.py:ro" \
  -v "$demo/litellm/spend_cap.py:/etc/litellm/spend_cap.py:ro" \
  -v "$routes:/etc/litellm/routes:ro" \
  -v "$root/src/inbox_core/testing/standin_model.py:/etc/litellm/standin_model.py:ro" \
  -v "$demo/client/standin.toml:/etc/litellm/standin.toml:ro" \
  "$litellm_image" --config /etc/litellm/config.yaml --port 4000 --num_workers 1 >/dev/null
gateway=http://$(docker port inboxcore-ortest-gateway 4000/tcp | head -n 1)
for _ in $(seq 90); do
  curl -fsS "$gateway/health/liveliness" >/dev/null 2>&1 && break
  sleep 2
done
curl -fsS "$gateway/health/liveliness" >/dev/null || fail "the gateway did not start"

# The body OpenRouter received for one call to a gateway model name.
body_for() {
  local group=$1 before
  before=$(docker logs inboxcore-ortest-openrouter 2>&1 | grep -c '^BODY ' || true)
  curl -fsS "$gateway/v1/chat/completions" -H "Authorization: Bearer $master_key" \
    -H 'Content-Type: application/json' \
    -d "{\"model\": \"$group\", \"messages\": [{\"role\": \"user\", \"content\": \"hello\"}]}" \
    >/dev/null || fail "$group: the gateway refused the call"
  docker logs inboxcore-ortest-openrouter 2>&1 | grep '^BODY ' | sed -n "$((before + 1))p" | cut -c6-
}
# A value in a JSON body, by its keys, as JSON (null when absent).
field() {
  python3 -c 'import json, sys
v = json.loads(sys.argv[1])
for k in sys.argv[2:]:
    v = v.get(k) if isinstance(v, dict) else None
print(json.dumps(v))' "$@"
}

sent=$(body_for assistant)
[ -n "$sent" ] || fail "openrouter: OpenRouter got no call"
[ "$(field "$sent" model)" = '"google/gemini-3.5-flash-lite"' ] || fail "openrouter: model in $sent"
ok "the gateway calls the scored model"
[ "$(field "$sent" provider data_collection)" = '"deny"' ] || fail "openrouter: sent $sent"
ok "it skips providers that store data and may train on it"
[ "$(field "$sent" provider zdr)" = 'true' ] || fail "openrouter: sent $sent"
ok "it keeps to zero data retention endpoints"

echo "all ${passed} checks passed"
