#!/usr/bin/env bash
# The gateway's spend records and what reads them (deploy/demo/litellm/
# spend_report.py): a row for every model call with the route that answered,
# its cost and status, a fallback to the next route and inbox-core's tags;
# never the prompt or the reply, even when a provider's error echoes the
# request; the rows outlive a restart; rows past the retention period are
# deleted; `spend_report.py show` adds them up; and the spend watch alerts a
# Discord webhook once a window at 50% and at 80% of the daily budget, and once
# a day with a summary of the day before, again only once after a restart.
#
# Runs the bundle's LiteLLM image with the bundle's config (the cleanup job run
# every minute instead of every hour), its routes and spend_report.py, Postgres with
# the gateway's own role as demo.sh makes it, Redis, one stand-in server for
# Gemini's and OpenRouter's APIs, and a stand-in for Discord's webhook over
# HTTPS with a certificate made for the run. Needs Docker and openssl; no key,
# no network beyond pulling the images. Touches only containers and a network
# named inboxcore-spendtest-*, which it removes.
#
#   ./deploy/tests/spend_records_test.sh
set -euo pipefail

demo=$(cd "$(dirname "$0")/../demo" && pwd)
root=$(cd "$demo/../.." && pwd)
litellm_image=$(sed -n 's/^ *image: \(ghcr.io\/berriai\/litellm:.*\)$/\1/p' "$demo/compose.yaml" | head -n 1)
postgres_image=$(sed -n 's/^ *image: \(pgvector\/pgvector:.*\)$/\1/p' "$demo/compose.yaml" | head -n 1)
[ -n "$litellm_image" ] && [ -n "$postgres_image" ] || { echo "FAIL: no LiteLLM or Postgres image in compose.yaml" >&2; exit 1; }
prefix=inboxcore-spendtest
net=$prefix-net
names=("$prefix-gateway" "$prefix-watch" "$prefix-provider" "$prefix-discord" "$prefix-redis" "$prefix-postgres")
# Fresh secrets each run, as demo.sh makes them.
secret() { python3 -c "import secrets; print(secrets.token_hex(16))"; }
redis_password=$(secret)
db_password=$(secret)
master_key="sk-$(secret)"
# Words a visitor might write, and a reply: neither may reach the records.
prompt_marker="visitor-says-$(secret)"
reply_marker="model-replies-$(secret)"
work=$(mktemp -d)
cleanup() {
  docker rm -f "${names[@]}" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT
docker rm -f "${names[@]}" >/dev/null 2>&1 || true
docker network rm "$net" >/dev/null 2>&1 || true
passed=0
fail() {
  echo "FAIL: $*" >&2
  docker logs "$prefix-gateway" 2>&1 | tail -n 20 >&2 || true
  docker logs "$prefix-watch" 2>&1 | tail -n 20 >&2 || true
  exit 1
}
ok() { passed=$((passed + 1)); echo "ok   $*"; }
# The report and the watch read the records by the UTC day of the clock they run
# under. A part of the test that makes or dates records on one day must read
# them on that day: if fewer than $1 seconds are left of the UTC day, wait for
# the next one first.
clear_of_midnight() {
  local left=$((86400 - $(date -u +%s) % 86400))
  [ "$left" -lt "$1" ] || return 0
  echo "     ${left}s left of the UTC day: waiting for the next one"
  sleep $((left + 2))
}

docker network create "$net" >/dev/null
docker run -d --name "$prefix-redis" --network "$net" --network-alias redis \
  redis:7-alpine redis-server --requirepass "$redis_password" >/dev/null
docker run -d --name "$prefix-postgres" --network "$net" --network-alias postgres \
  -e POSTGRES_PASSWORD="$(secret)" "$postgres_image" >/dev/null
redis() { docker exec "$prefix-redis" redis-cli -a "$redis_password" --no-auth-warning "$@"; }
sql() { docker exec -i "$prefix-postgres" psql -q -X -At -v ON_ERROR_STOP=1 -U postgres -d litellm -c "$1"; }

# Answers like Gemini's generateContent and OpenRouter's chat completions, with
# the status /control last set for each; 418 answers 400 with the request
# echoed in the error, as some providers do.
docker run -d --name "$prefix-provider" --network "$net" --network-alias provider -p 127.0.0.1::8080 \
  -e REPLY="$reply_marker" python:3.12-alpine python -u -c '
import json, os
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
        raw = self.rfile.read(int(self.headers["Content-Length"])) or b"{}"
        if self.path == "/control":
            status.update(json.loads(raw))
            return self.reply(200, status)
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
        self.reply(200, {"id": "t", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100}})
    def log_message(self, *a): pass
ThreadingHTTPServer(("", 8080), H).serve_forever()
' >/dev/null
provider=http://$(docker port "$prefix-provider" 8080/tcp | head -n 1)

# Discord's webhook, over HTTPS for discord.com with a certificate made for this
# run: prints each message's JSON body on a line of its own.
mkdir -p "$work/certs"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=discord.com \
  -addext subjectAltName=DNS:discord.com -addext basicConstraints=critical,CA:TRUE \
  -keyout "$work/certs/key.pem" -out "$work/certs/cert.pem" >/dev/null 2>&1
chmod 644 "$work/certs/key.pem" "$work/certs/cert.pem"
docker run -d --name "$prefix-discord" --network "$net" -v "$work/certs:/certs:ro" python:3.12-alpine python -u -c '
import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class H(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        print("POST " + self.path + " " + body.decode(), flush=True)
        self.send_response(204)
        self.end_headers()
    def log_message(self, *a): pass
server = ThreadingHTTPServer(("", 443), H)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain("/certs/cert.pem", "/certs/key.pem")
server.socket = context.wrap_socket(server.socket, server_side=True)
server.serve_forever()
' >/dev/null
discord_ip=$(docker inspect -f "{{(index .NetworkSettings.Networks \"$net\").IPAddress}}" "$prefix-discord")
posts() { docker logs "$prefix-discord" 2>&1 | grep '^POST ' || true; }

# The gateway's database and role, as demo.sh's litellm_database makes them.
# Waits over the network, as demo.sh's db_ready does: on its first start the
# image runs a temporary server that answers on the local socket only, then
# stops it and starts the real one.
db_ready() { docker exec "$prefix-postgres" pg_isready -q -h postgres -U postgres; }
for _ in $(seq 60); do
  db_ready >/dev/null 2>&1 && break
  sleep 1
done
db_ready || fail "the database did not start"
docker exec -i -e LITELLM_DB_PASSWORD="$db_password" "$prefix-postgres" \
  psql -q -v ON_ERROR_STOP=1 -U postgres -d postgres >/dev/null <<SQL || fail "could not make the gateway's database"
$(sed -n '/^litellm_database() {$/,/^}$/p' "$demo/demo.sh" | sed -n '/^\\getenv/,/^SQL$/p' | sed '$d')
SQL
database_url="postgresql://litellm:${db_password}@postgres:5432/litellm"

# The routes file, as demo.sh writes it, and the config with the cleanup job
# every minute, the shortest a crontab allows, instead of every hour (the
# retention period stays 90 days). Not LiteLLM's retention interval: it adds up
# to a minute at random, then an offset of up to that whole interval again, so
# even "3s" can first run two minutes after a start.
mkdir -p "$work/routes"
python3 -I "$demo/litellm/routes.py" gemini openrouter > "$work/routes/assistant.yaml"
python3 -I "$demo/litellm/routes.py" embedding gemini openrouter > "$work/routes/embedding.yaml"
cleanup_cron=$(sed -n 's/^  maximum_spend_logs_cleanup_cron: "\(.*\)"$/\1/p' "$demo/litellm/config.yaml")
[ -n "$cleanup_cron" ] || fail "the config has no cleanup schedule"
grep -q '^  maximum_spend_logs_retention_period: 90d$' "$demo/litellm/config.yaml" || fail "the config does not keep 90 days"
sed 's/^\(  maximum_spend_logs_cleanup_cron: \).*$/\1"* * * * *"/' "$demo/litellm/config.yaml" > "$work/config.yaml"
chmod 644 "$work/config.yaml" "$work/routes/assistant.yaml" "$work/routes/embedding.yaml"

docker run -d --name "$prefix-gateway" --network "$net" -p 127.0.0.1::4000 \
  -e LITELLM_MASTER_KEY="$master_key" -e REDIS_PASSWORD="$redis_password" -e DATABASE_URL="$database_url" \
  -e DEMO_DAILY_BUDGET_USD=1.00 -e DEMO_GEMINI_MODEL=gemini/gemini-3.5-flash-lite -e DEMO_GEMINI_EMBEDDING_MODEL=gemini/gemini-embedding-2 \
  -e DEMO_OPENROUTER_MODEL=openrouter/google/gemini-3.5-flash-lite \
  -e GEMINI_API_KEY=dummy -e GEMINI_API_BASE=http://provider:8080 \
  -e OPENROUTER_API_KEY=dummy -e OPENROUTER_API_BASE=http://provider:8080 \
  -e PYTHONPATH=/etc/litellm -e STANDIN_RULES=/etc/litellm/standin.toml \
  -e LITELLM_LOCAL_MODEL_COST_MAP=True \
  -v "$work/config.yaml:/etc/litellm/config.yaml:ro" \
  -v "$demo/litellm/standin_provider.py:/etc/litellm/standin_provider.py:ro" \
  -v "$demo/litellm/spend_cap.py:/etc/litellm/spend_cap.py:ro" \
  -v "$demo/litellm/spend_report.py:/etc/litellm/spend_report.py:ro" \
  -v "$work/routes:/etc/litellm/routes:ro" \
  -v "$root/src/inbox_core/testing/standin_model.py:/etc/litellm/standin_model.py:ro" \
  -v "$demo/client/standin.toml:/etc/litellm/standin.toml:ro" \
  "$litellm_image" --config /etc/litellm/config.yaml --port 4000 --num_workers 1 >/dev/null
wait_gateway() {
  gateway=http://$(docker port "$prefix-gateway" 4000/tcp | head -n 1)
  for _ in $(seq 90); do
    [[ "$(curl -fsS "$gateway/health/readiness" 2>/dev/null)" == *'"db":"connected"'* ]] && return 0
    sleep 2
  done
  fail "the gateway did not start with its database"
}
wait_gateway
report() { docker exec "$prefix-gateway" python /etc/litellm/spend_report.py "$@"; }
out=$(report ensure) || fail "ensure: $out"
[[ "$out" == *"trigger added"* ]] || fail "ensure did not add the trigger: $out"
out=$(report ensure) || fail "ensure again: $out"
[[ "$out" == *"trigger in place"* ]] || fail "ensure again: $out"
ok "ensure gives the records table its trigger once"

answer() {
  curl -fsS -X POST "$provider/control" -H 'Content-Type: application/json' \
    -d "{\"gemini\": $1, \"openrouter\": $2}" >/dev/null
}
# ask CHANNEL INBOX PURPOSE: one call as inbox-core makes it, with its tags in
# the body's metadata (what the SDK's extra_body sends). Prints the HTTP status.
ask() {
  curl -sS -o /dev/null -w '%{http_code}' "$gateway/v1/chat/completions" \
    -H "Authorization: Bearer $master_key" -H 'Content-Type: application/json' \
    -d "{\"model\": \"assistant\", \"messages\": [{\"role\": \"user\", \"content\": \"${prompt_marker}\"}],
         \"metadata\": {\"tags\": [\"client:quillmoor\", \"channel:$1\", \"inbox:$2\", \"purpose:$3\"]}}"
}
rows() { sql 'SELECT count(*) FROM "LiteLLM_SpendLogs"'; }
# The gateway writes its rows in batches: wait for N.
wait_rows() {
  for _ in $(seq 60); do
    [ "$(rows)" -ge "$1" ] && return 0
    sleep 1
  done
  fail "expected ${1} rows, found $(rows)"
}

# The calls below are today's for show, which runs well within five minutes.
clear_of_midnight 300
answer 200 200
[ "$(ask web_widget 3 triage)" = 200 ] || fail "a call on the first route"
[ "$(ask messenger 12 answer)" = 200 ] || fail "a second call on the first route"
answer 429 200
[ "$(ask instagram 7 answer)" = 200 ] || fail "a call that falls back"
wait_rows 3
got=$(sql "SELECT model_id || ' ' || status || ' ' || COALESCE(metadata->>'attempted_fallbacks', '0') || ' '
             || (spend > 0) || ' ' || (prompt_tokens = 1000) || ' ' || (request_tags ? 'channel:instagram')
           FROM \"LiteLLM_SpendLogs\" ORDER BY \"startTime\"")
expected="assistant-gemini success 0 true true false
assistant-gemini success 0 true true false
assistant-openrouter success 1 true true true"
[ "$got" = "$expected" ] || fail "the rows: $got"
tags=$(sql "SELECT string_agg(t, ' ' ORDER BY t) FROM \"LiteLLM_SpendLogs\", jsonb_array_elements_text(request_tags) t
            WHERE t NOT LIKE 'User-Agent%' AND request_tags ? 'channel:messenger'")
[ "$tags" = "channel:messenger client:quillmoor inbox:12 purpose:answer" ] || fail "the tags: $tags"
ok "every call is a row: route, cost, tokens, status, a fallback and inbox-core's tags"

# A provider that echoes the request in its error, on both routes: failed rows.
answer 418 418
[ "$(ask email 4 triage)" != 200 ] || fail "a call every route refuses"
wait_rows 4
failed=$(sql "SELECT count(*) FROM \"LiteLLM_SpendLogs\" WHERE status = 'failure'")
[ "$failed" -ge 1 ] || fail "no failed row"
# Nothing of the prompt or the reply anywhere in the gateway's database.
no_text() {
  docker exec "$prefix-postgres" pg_dump -U postgres -d litellm > "$work/dump.sql"
  [ -s "$work/dump.sql" ] || fail "an empty dump"
  ! grep -q "$prompt_marker" "$work/dump.sql" || fail "the prompt is in the gateway's database ($1)"
  ! grep -q "$reply_marker" "$work/dump.sql" || fail "the reply is in the gateway's database ($1)"
}
no_text "after a provider echoed it"
errors=$(sql "SELECT count(*) FROM \"LiteLLM_ErrorLogs\"" 2>/dev/null || echo 0)
[ "$errors" = 0 ] || fail "the gateway kept ${errors} error rows"
status=$(sql "SELECT metadata->'error_information'->>'error_code' FROM \"LiteLLM_SpendLogs\" WHERE status = 'failure' LIMIT 1")
[ "$status" = 400 ] || fail "a failed row lost its HTTP status: '$status'"
ok "no prompt or reply in the database, even when a provider echoes the request; a failure keeps its status"

out=$(report show) || fail "show: $out"
for line in "Model spend" "Fallbacks to the next route: 1 today, 1 in the last 7 days." \
  "route gemini" "route openrouter" "channel web_widget" "channel messenger" "channel instagram" \
  "channel email" "purpose triage" "purpose answer" "of 1.00 US dollars spent"; do
  [[ "$out" == *"$line"* ]] || fail "show does not say '$line': $out"
done
all=$(sed -n 's/^all  *//p' <<<"$out" | awk '{print $1, $4}')
[ "$all" = "$(rows) $(rows)" ] || fail "show's totals: '$all' for $(rows) rows"
! grep -q "$prompt_marker\|$reply_marker" <<<"$out" || fail "show printed text"
ok "show adds the calls up by route, channel and purpose, today and over 7 days, with the fallbacks"

# A restart: the rows stay, and so does the trigger.
before=$(rows)
docker restart "$prefix-gateway" >/dev/null
wait_gateway
[ "$(rows)" = "$before" ] || fail "rows after a restart: $(rows) of $before"
answer 418 418
ask email 4 triage >/dev/null
wait_rows $((before + 1))
no_text "after a restart"
ok "the rows outlive a restart, and the trigger still keeps the text out"

# The bundle's own schedule, read as the gateway reads it (it only logs a
# crontab it cannot parse, and then never deletes): at least once an hour by the
# clock, so restarts cannot put the cleanup off for longer.
docker exec -i "$prefix-gateway" python - "$cleanup_cron" <<'PY' || fail "the cleanup schedule '$cleanup_cron' does not run every hour"
import sys
from datetime import datetime, timedelta, timezone
from apscheduler.triggers.cron import CronTrigger
trigger = CronTrigger.from_crontab(sys.argv[1], timezone=timezone.utc)
last = datetime(2026, 1, 1, tzinfo=timezone.utc)
for _ in range(48):
    fire = trigger.get_next_fire_time(None, last + timedelta(seconds=1))
    assert fire - last <= timedelta(hours=1), f"nothing between {last} and {fire}"
    last = fire
PY

# Retention: a row past 90 days goes, one inside it stays. The cleanup runs on
# the minute, so within 60 seconds; it skips one run if the gateway was stopped
# in the middle of one, whose lock in Redis lasts 60 seconds. So at most 120
# seconds, and a few for the run itself.
sql "UPDATE \"LiteLLM_SpendLogs\" SET \"startTime\" = now() - interval '91 days'
     WHERE request_id = (SELECT request_id FROM \"LiteLLM_SpendLogs\" ORDER BY \"startTime\" LIMIT 1)" >/dev/null
sql "UPDATE \"LiteLLM_SpendLogs\" SET \"startTime\" = now() - interval '89 days'
     WHERE request_id = (SELECT request_id FROM \"LiteLLM_SpendLogs\" ORDER BY \"startTime\" DESC LIMIT 1)" >/dev/null
count_older() { sql "SELECT count(*) FROM \"LiteLLM_SpendLogs\" WHERE \"startTime\" < now() - interval '$1 days'"; }
deadline=$((SECONDS + 130))
while [ "$(count_older 90)" != 0 ] && [ "$SECONDS" -lt "$deadline" ]; do sleep 1; done
[ "$(count_older 90)" = 0 ] || fail "a row past 90 days was not deleted"
[ "$(count_older 88)" = 1 ] || fail "a row inside 90 days was deleted"
ok "rows past the 90 days are deleted; younger ones stay"

# The watch: a window at 60% of the budget, the summaries running since long
# ago, and this run's answered calls on the first route put on yesterday, its
# other calls on today. Only the answered ones: the gateway passes over a route
# for 5 seconds after a 429, so whether the refused call above names the first
# route or the second depends on how fast this ran. By the day the watch reads,
# not by when the calls were made: the run may have started the day before. The
# watch and the checks below take well within three minutes.
clear_of_midnight 180
sql "UPDATE \"LiteLLM_SpendLogs\" SET \"startTime\" =
       CASE WHEN model_id = 'assistant-gemini' AND status = 'success'
            THEN date_trunc('day', now() AT TIME ZONE 'UTC') - interval '12 hours'
            ELSE now() AT TIME ZONE 'UTC' END
     WHERE \"startTime\" > now() - interval '1 day'" >/dev/null
moved=$(sql "SELECT count(*) FROM \"LiteLLM_SpendLogs\"
             WHERE \"startTime\"::date = (now() AT TIME ZONE 'UTC')::date - 1")
[ "$moved" -ge 1 ] || fail "no row moved to yesterday"
redis SET inbox-core:spend:1d 0.6 PX 3600000 >/dev/null
redis SET inbox-core:spend:summary:since 2000-01-01 >/dev/null
start_watch() {
  docker rm -f "$prefix-watch" >/dev/null 2>&1 || true
  docker run -d --name "$prefix-watch" --network "$net" --user 65534:65534 \
    --add-host "discord.com:${discord_ip}" -v "$work/certs/cert.pem:/certs/cert.pem:ro" \
    -e SSL_CERT_FILE=/certs/cert.pem -e PYTHONDONTWRITEBYTECODE=1 \
    -e DATABASE_URL="$database_url" -e REDIS_PASSWORD="$redis_password" -e DEMO_DAILY_BUDGET_USD=1.00 \
    -e DEMO_ALERT_URL=https://discord.com/api/webhooks/123/test-token -e SPEND_ORGANISATION="Quillmoor Cycle Works" \
    -e SPEND_WATCH_SECONDS=1 -v "$demo/litellm/spend_report.py:/etc/litellm/spend_report.py:ro" \
    --entrypoint python "$litellm_image" /etc/litellm/spend_report.py watch >/dev/null
}
wait_posts() {
  for _ in $(seq 30); do
    [ "$(posts | wc -l)" -ge "$1" ] && return 0
    sleep 1
  done
  fail "expected ${1} messages to Discord, got: $(posts)"
}
start_watch
wait_posts 2
sleep 3
yesterday=$(date -u -d yesterday +%F)
messages=$(posts | python3 -c '
import json, sys
for line in sys.stdin:
    path, body = line.split(" ", 2)[1:]
    body = json.loads(body)
    assert path == "/api/webhooks/123/test-token", path
    assert body["allowed_mentions"] == {"parse": []}, body
    print(body["content"].splitlines()[0])
') || fail "the messages' form: $(posts)"
[ "$(sort <<<"$messages")" = "$(printf '%s\n' "Quillmoor Cycle Works: 50% of the daily model budget is spent" \
  "Quillmoor Cycle Works: model spend on ${yesterday} (UTC)" | sort)" ] || fail "the first messages: $messages"
summary=$(posts | grep 'model spend on' || true)
[[ "$summary" == *"Calls ${moved} (0 failed, 0 fell back to the next route)"* ]] || fail "the summary: $summary"
[[ "$summary" == *"By route: gemini ${moved} ("* ]] || fail "the summary's routes: $summary"
ok "the watch alerts 50% of the budget once, and sends yesterday's summary once"

redis SET inbox-core:spend:1d 0.85 KEEPTTL >/dev/null
wait_posts 3
docker restart "$prefix-watch" >/dev/null
sleep 5
[ "$(posts | wc -l)" = 3 ] || fail "messages after 80% and a restart: $(posts)"
last=$(posts | tail -n 1)
[[ "$last" == *"80% of the daily model budget is spent"* ]] || fail "the 80% alert: $last"
all_posts=$(posts)
[[ "$all_posts" != *"$prompt_marker"* && "$all_posts" != *"$reply_marker"* ]] || fail "a message carried text"
ok "80% is alerted once, and a restart of the watch repeats nothing"

# A new window alerts again.
redis SET inbox-core:spend:1d 0.55 PX 3600000 >/dev/null
redis DEL inbox-core:spend:1d:alerted:50 inbox-core:spend:1d:alerted:80 >/dev/null
wait_posts 4
last=$(posts | tail -n 1)
[[ "$last" == *"50% of the daily model budget is spent"* ]] || fail "the next window's alert: $last"
ok "the next window alerts again"

echo "all ${passed} checks passed"
