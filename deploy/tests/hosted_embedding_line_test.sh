#!/usr/bin/env bash
# The multi-client host turns hybrid search on for a client only when its gateway state has the
# gemini route and a Gemini key (the client's own or the host's), and names the client's own
# embedding group. Runs the host's own embedding_line on made-up settings: no Docker, no network.
#
#   ./deploy/tests/hosted_embedding_line_test.sh
# shellcheck disable=SC2034 # H_ROUTES, HOST_ROUTES and HOST_GEMINI are read by the eval'd embedding_line and host_setting

set -euo pipefail

host=$(cd "$(dirname "$0")/../hosted" && pwd)/inbox-core-host
passed=0
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { passed=$((passed + 1)); echo "ok   $*"; }

function_text() { awk -v name="$1" '$0 ~ "^"name"\\(\\) \\{" {on=1} on {print} on && /^}/ {exit}' "$host"; }
eval "$(function_text embedding_line)"
eval "$(function_text provider_key)"
# Stand-ins for the host's parameter store: the host's default routes and Gemini key.
host_setting() { case "$1" in DEFAULT_ROUTES) printf '%s' "$HOST_ROUTES" ;; GEMINI_API_KEY) printf '%s' "$HOST_GEMINI" ;; esac; }

H_ROUTES="" HOST_ROUTES="" HOST_GEMINI="AIza-host-key-for-tests"
[ "$(embedding_line alpha "")" = "INBOX_CORE_EMBEDDING_MODEL=litellm_proxy/embedding-alpha" ] \
  || fail "the default routes have gemini and the host has its key: the line is expected"
ok "default routes and a host Gemini key name the client's embedding group"

H_ROUTES="openrouter"
[ -z "$(embedding_line alpha "")" ] || fail "no gemini route: no line"
ok "a client without the gemini route gets no line"

H_ROUTES="openrouter,gemini" HOST_GEMINI=""
[ -z "$(embedding_line alpha "")" ] || fail "no Gemini key anywhere: no line"
ok "a client with no Gemini key gets no line"

[ "$(embedding_line alpha "GEMINI_API_KEY=AIza-own-key")" = "INBOX_CORE_EMBEDDING_MODEL=litellm_proxy/embedding-alpha" ] \
  || fail "the client's own key is enough"
ok "a client's own Gemini key is enough"

echo "$passed passed"
