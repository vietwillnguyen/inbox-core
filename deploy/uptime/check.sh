#!/usr/bin/env bash
# An external uptime check of public addresses, run from outside the server by a scheduled CI
# job, so it sees what a visitor sees: Cloudflare, the tunnel, the proxy and the service behind
# it. The demo's job is .github/workflows/uptime.yml; the multi-client host's runs hosted.sh.
#
#   UPTIME_WEBHOOK_URL=https://discord.com/api/webhooks/<id>/<token> \
#     ./deploy/uptime/check.sh --previous success https://example.com/ https://chat.example.com/api
#
# An address is up when it answers 2xx or 3xx within UPTIME_TIMEOUT seconds
# (default 20), after up to two retries UPTIME_RETRY_DELAY seconds apart
# (default 10). The addresses are asked at the same time, so a whole server that
# is down takes no longer than one address. It prints one line per address and
# exits 1 if any is down.
#
# --previous is how the last check ended: success, failure, or unknown. A
# Discord message goes to UPTIME_WEBHOOK_URL when this check finds something
# down and the last one did not (or is unknown), and when everything is back up
# after a failure; nothing is posted while the state holds.
#
# --state FILE, in its place, keeps which addresses were down, one a line, and
# alerts each on its own: a second address that goes down while the first still
# is gets its message, and so does each one that is back. A missing FILE is a
# check with nothing known. FILE is written only once its message is posted, so
# an alert that could not be sent is tried again by the next check.
#
# A post that fails is tried three times in all, UPTIME_RETRY_DELAY and then
# twice that apart. Without the URL nothing is posted, and the exit status still
# tells. The URL is never printed. UPTIME_NAME and UPTIME_HINT say what is
# checked and what to do about it, the demo unless set.
set -euo pipefail

TIMEOUT=${UPTIME_TIMEOUT:-20}
RETRY_DELAY=${UPTIME_RETRY_DELAY:-10}
NAME=${UPTIME_NAME:-inbox-core demo}
HINT=${UPTIME_HINT:-Check the deploy with: sudo inbox-core-deploy status}
previous="" state=""
usage() { echo "usage: check.sh --previous success|failure|unknown URL... | --state FILE URL..." >&2; exit 2; }

[ $# -ge 3 ] || usage
case "$1" in
  --previous)
    previous=$2
    case "$previous" in success|failure|unknown) ;; *) usage ;; esac ;;
  --state) state=$2; [ -n "$state" ] || usage ;;
  *) usage ;;
esac
shift 2
# Whole seconds, at least one: curl takes a delay of 0 as its own backoff.
for value in "$TIMEOUT" "$RETRY_DELAY"; do
  [[ "$value" =~ ^[1-9][0-9]*$ ]] || { echo "UPTIME_TIMEOUT and UPTIME_RETRY_DELAY must be whole seconds" >&2; exit 2; }
done

# was_down URL: what the last check found, for this address (--state) or for all of them.
was_down() {
  if [ -n "$state" ]; then grep -qxF -- "$1" "$state" 2>/dev/null; else [ "$previous" = failure ]; fi
}

answers=$(mktemp -d)
trap 'rm -rf "$answers"' EXIT
number=0
for url in "$@"; do
  curl --silent --output /dev/null --write-out '%{http_code}' --max-time "$TIMEOUT" \
    --retry 2 --retry-delay "$RETRY_DELAY" --retry-all-errors "$url" > "$answers/$number" 2>/dev/null &
  number=$((number + 1))
done
wait

down=() newly=() back=()
number=0
for url in "$@"; do
  code=$(cat "$answers/$number")
  number=$((number + 1))
  if [[ "$code" =~ ^[23][0-9][0-9]$ ]]; then
    echo "up   ${url} (${code})"
    if was_down "$url"; then back+=("$url"); fi
  else
    [[ "$code" =~ ^[1-9][0-9][0-9]$ ]] || code="no answer"
    echo "down ${url} (${code})"
    down+=("$url")
    was_down "$url" || newly+=("${url} (${code})")
  fi
done
# With one state for all of them, the recovery is told once everything is back.
[ -n "$state" ] || [ ${#down[@]} -eq 0 ] || back=()

message=""
if [ ${#newly[@]} -gt 0 ]; then
  message="${NAME} is down: $(printf '%s, ' "${newly[@]}")"
  message="${message%, }. ${HINT}"
fi
if [ ${#back[@]} -gt 0 ]; then
  message="${message}${message:+$'\n'}${NAME} is back up: ${back[*]}"
fi

posted=yes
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
      posted=no
      break
    fi
    sleep $((RETRY_DELAY * attempt))
    attempt=$((attempt + 1))
  done
fi
if [ -n "$state" ] && [ "$posted" = yes ]; then
  : > "$state"
  [ ${#down[@]} -eq 0 ] || printf '%s\n' "${down[@]}" > "$state"
fi

[ ${#down[@]} -eq 0 ]
