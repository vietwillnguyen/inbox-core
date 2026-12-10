#!/usr/bin/env bash
# An external uptime check of the demo's public addresses, run from outside the
# server by a scheduled CI job (.github/workflows/uptime.yml), so it sees what a
# visitor sees: Cloudflare, the tunnel, the proxy and the service behind it.
#
#   UPTIME_WEBHOOK_URL=https://discord.com/api/webhooks/<id>/<token> \
#     ./deploy/uptime/check.sh --previous success https://example.com/ https://chat.example.com/api
#
# An address is up when it answers 2xx or 3xx within UPTIME_TIMEOUT seconds
# (default 20), after up to two retries UPTIME_RETRY_DELAY seconds apart
# (default 10). It prints one line per address and exits 1 if any is down.
#
# --previous is how the last check ended: success, failure, or unknown. A
# Discord message goes to UPTIME_WEBHOOK_URL when this check finds something
# down and the last one did not (or is unknown), and when everything is back up
# after a failure; nothing is posted while the state holds. A post that fails
# is tried three times in all, UPTIME_RETRY_DELAY and then twice that apart.
# Without the URL nothing is posted, and the exit status still tells. The URL is
# never printed.
set -euo pipefail

TIMEOUT=${UPTIME_TIMEOUT:-20}
RETRY_DELAY=${UPTIME_RETRY_DELAY:-10}
previous=""
usage() { echo "usage: check.sh --previous success|failure|unknown URL..." >&2; exit 2; }

[ "${1:-}" = --previous ] && [ $# -ge 3 ] || usage
previous=$2
shift 2
case "$previous" in success|failure|unknown) ;; *) usage ;; esac
# Whole seconds, at least one: curl takes a delay of 0 as its own backoff.
for value in "$TIMEOUT" "$RETRY_DELAY"; do
  [[ "$value" =~ ^[1-9][0-9]*$ ]] || { echo "UPTIME_TIMEOUT and UPTIME_RETRY_DELAY must be whole seconds" >&2; exit 2; }
done

down=()
for url in "$@"; do
  code=$(curl --silent --output /dev/null --write-out '%{http_code}' --max-time "$TIMEOUT" \
    --retry 2 --retry-delay "$RETRY_DELAY" --retry-all-errors "$url" 2>/dev/null || true)
  if [[ "$code" =~ ^[23][0-9][0-9]$ ]]; then
    echo "up   ${url} (${code})"
  else
    [[ "$code" =~ ^[1-9][0-9][0-9]$ ]] || code="no answer"
    echo "down ${url} (${code})"
    down+=("${url} (${code})")
  fi
done

message=""
if [ ${#down[@]} -gt 0 ]; then
  if [ "$previous" != failure ]; then
    message="inbox-core demo is down: $(printf '%s, ' "${down[@]}")"
    message="${message%, }. Check the deploy with: sudo inbox-core-deploy status"
  fi
elif [ "$previous" = failure ]; then
  message="inbox-core demo is back up: $(printf '%s ' "$@")"
  message=${message% }
fi

if [ -n "$message" ] && [ -n "${UPTIME_WEBHOOK_URL:-}" ]; then
  # No @mention in the text ever pings anyone.
  body=$(python3 -I -c 'import json, sys; print(json.dumps({"content": sys.argv[1][:1900], "allowed_mentions": {"parse": []}}))' "$message")
  # The URL goes on stdin, so it is on no command line and in no log.
  attempt=1
  until printf 'url = "%s"\n' "$UPTIME_WEBHOOK_URL" | curl -K - --silent --show-error --fail \
    --max-time 15 --output /dev/null \
    -H 'Content-Type: application/json' --data-binary "$body" 2>/dev/null; do
    if [ "$attempt" -ge 3 ]; then
      echo "could not post the alert to the webhook after ${attempt} attempts" >&2
      break
    fi
    sleep $((RETRY_DELAY * attempt))
    attempt=$((attempt + 1))
  done
fi

[ ${#down[@]} -eq 0 ]
