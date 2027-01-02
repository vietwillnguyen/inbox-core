#!/usr/bin/env bash
# The multi-client host's uptime check: the shared chat and every client's tab, asked from
# outside the server by a scheduled job in the private client repository
# (hosted-uptime.yml), never by this public one, whose Actions logs anyone can read.
#
#   UPTIME_WEBHOOK_URL=https://discord.com/api/webhooks/<id>/<token> \
#     ./deploy/uptime/hosted.sh --state FILE --chat-host chat.example.com CLIENT_REPOSITORY
#
# CLIENT_REPOSITORY is a checkout of the client list: each clients/<name>/hosting.toml names
# its tab's host, so a client added to the list is checked from the next run with nothing
# else to change. UPTIME_SKIP names clients to leave out, separated by spaces: one that is
# paused, or listed before it has its model key, is not served. Each address is asked and
# alerted by check.sh, with FILE as its --state.
#
# A hosting.toml that cannot be read is named on stderr and fails the run, after the
# others are checked: the host keeps that client running on the settings it last accepted.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
usage() { echo "usage: hosted.sh --state FILE --chat-host HOST CLIENT_REPOSITORY" >&2; exit 2; }
[ $# -eq 5 ] && [ "$1" = --state ] && [ "$3" = --chat-host ] && [ -n "$2" ] || usage
state=$2 chat_host=$4 list=$5
[[ "$chat_host" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]] || { echo "hosted.sh: --chat-host must be a lowercase host name" >&2; exit 2; }
[ -d "$list/clients" ] || { echo "hosted.sh: ${list} has no clients folder: it is not a client repository" >&2; exit 2; }

read -r -a skipped <<< "${UPTIME_SKIP:-}"
skip() {
  local name
  for name in "${skipped[@]}"; do [ "$name" != "$1" ] || return 0; done
  return 1
}

urls=("https://${chat_host}/api")
unread=0
for file in "$list"/clients/*/hosting.toml; do
  [ -f "$file" ] || continue
  name=$(basename "$(dirname "$file")")
  if skip "$name"; then echo "skip ${name}"; continue; fi
  # hosting.py is the host's own reader, so both read the same address; a host name needs no quotes.
  host=$(python3 -I "$here/../hosted/hosting.py" env "$file" "$name" | sed -n 's/^TAB_HOST=//p') || host=""
  if [ -z "$host" ]; then unread=$((unread + 1)); continue; fi
  urls+=("https://${host}/tab")
done

rc=0
UPTIME_NAME="inbox-core hosted" UPTIME_HINT="Check the host with: sudo inbox-core-host status" \
  "$here/check.sh" --state "$state" "${urls[@]}" || rc=$?
[ "$unread" -eq 0 ] || { echo "hosted.sh: ${unread} hosting.toml could not be read, so their addresses were not checked" >&2; exit 1; }
exit "$rc"
