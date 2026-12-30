#!/usr/bin/env bash
# The read key the nightly knowledge sync reads the console's sources with
# (docs/knowledge-sync.md#how-the-sync-gets-the-list), as demo.sh and the
# multi-client host make it: one per stack or client, beside the tab secret,
# made once, added to a secrets file made before it existed, never replaced,
# and handed to the service in its settings file.
#
# demo.sh runs from a copy in a temporary directory, with a docker shim that
# stops it at its first compose up, build or one-off run (the secrets are
# written before any of those), and then its write_service_env alone. The host's
# keep_sync_key and sync_settings run alone on a made-up client folder. Starts
# no container.
#
#   ./deploy/tests/sync_read_key_test.sh
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
passed=0
out=
ok() { passed=$((passed + 1)); echo "ok   $*"; }
fail() { echo "FAIL: $*" >&2; printf '%s\n' "$out" | tail -n 30 >&2; exit 1; }

# --- demo.sh -----------------------------------------------------------------
mkdir -p "$work/deploy" "$work/src/inbox_core/examples/tool_library" "$work/bin"
cp -R "$root/deploy/demo" "$root/deploy/chatwoot" "$work/deploy/"
rm -rf "$work/deploy/demo/.local" "$work/deploy/demo/.env" "$work/deploy/chatwoot/.local"
cp "$root/src/inbox_core/examples/tool_library/client.toml" "$work/src/inbox_core/examples/tool_library/"
real_docker=$(command -v docker || echo false)
cat > "$work/bin/docker" <<SHIM
#!/usr/bin/env bash
for arg in "\$@"; do
  case "\$arg" in up|build|run) echo "STOPPED BY THE TEST at: docker \$*"; exit 3 ;; esac
done
exec "$real_docker" "\$@"
SHIM
chmod +x "$work/bin/docker"

demo=$work/deploy/demo/demo.sh
local_dir=$work/deploy/demo/.local
secrets=$local_dir/secrets.env
up() {
  out=$(env PATH="$work/bin:$PATH" DEMO_MAX_STACKS=0 DEMO_PROJECT=inboxcore-synckeytest "$demo" up 2>&1 || true)
  [[ "$out" == *"STOPPED BY THE TEST"* ]] || fail "up did not reach the containers"
}
key() { sed -n 's/^INBOX_CORE_SYNC_READ_KEY=//p' "$1"; }

up
[ "$(grep -c '^INBOX_CORE_SYNC_READ_KEY=' "$secrets")" = 1 ] || fail "the first up made no read key, or more than one"
grep -qE '^INBOX_CORE_SYNC_READ_KEY=[A-Za-z0-9_-]{64}$' "$secrets" || fail "the read key is not 48 random bytes"
[ "$(stat -c %a "$secrets")" = 600 ] || fail "$secrets is readable by others"
[ "$(key "$secrets")" != "$(sed -n 's/^INBOX_CORE_TAB_SECRET=//p' "$secrets")" ] || fail "the read key is the tab secret"
ok "demo.sh: a first up makes one read key beside the tab secret, readable only by its owner"

first=$(key "$secrets")
up
[ "$(key "$secrets")" = "$first" ] || fail "a second up replaced the read key"
[ "$(grep -c '^INBOX_CORE_SYNC_READ_KEY=' "$secrets")" = 1 ] || fail "a second up added another read key"
ok "demo.sh: a second up keeps it"

grep -v '^INBOX_CORE_SYNC_READ_KEY=' "$secrets" > "$work/old"
cat "$work/old" > "$secrets"
up
[ "$(grep -v '^INBOX_CORE_SYNC_READ_KEY=' "$secrets")" = "$(cat "$work/old")" ] || fail "adding the read key changed the file's other values"
[ "$(grep -c '^INBOX_CORE_SYNC_READ_KEY=' "$secrets")" = 1 ] || fail "up did not add one read key to an older secrets file"
ok "demo.sh: up adds it to a secrets file made before it existed, and changes nothing else"

# The service's settings file, from the secrets up kept.
printf 'CHATWOOT_ACCOUNT_ID=1\nCHATWOOT_ADMIN_TOKEN=made-up-token\n' > "$local_dir/tokens.env"
sed -n '/^write_service_env() {/,/^}/p' "$demo" > "$work/function.sh"
[ -s "$work/function.sh" ] || fail "demo.sh has no write_service_env"
(cd "$work/deploy/demo" && set +u && . "$work/function.sh" && write_service_env >/dev/null)
[ "$(grep -c '^INBOX_CORE_SYNC_READ_KEY=' "$local_dir/service.env")" = 1 ] || fail "the service is not given one read key"
[ "$(key "$local_dir/service.env")" = "$(key "$secrets")" ] || fail "the service is given another read key than the one kept"
ok "demo.sh: the service is given the read key the secrets file keeps"

# --- the multi-client host ---------------------------------------------------
host=$root/deploy/hosted/inbox-core-host
function_text() { awk -v name="$1" '$0 ~ "^"name"\\(\\) \\{" {on=1} on {print} on && /^}/ {exit}' "$host"; }
for name in rand cdir keep_sync_key sync_settings; do
  text=$(function_text "$name")
  [ -n "$text" ] || fail "the host has no function ${name}"
  eval "$text"
done
# shellcheck disable=SC2034 # read by cdir, evaluated above from the host script
STATE_DIR=$work/state
d=$(cdir alpha)
mkdir -p "$d"
printf 'INBOX_CORE_WEBHOOK_PATH_TOKEN=made-up-path\nINBOX_CORE_TAB_SECRET=made-up-tab-secret-of-forty-eight-characters\n' > "$d/secrets.env"
chmod 600 "$d/secrets.env"
cp "$d/secrets.env" "$work/client-old"
keep_sync_key "$d"
[ "$(grep -v '^INBOX_CORE_SYNC_READ_KEY=' "$d/secrets.env")" = "$(cat "$work/client-old")" ] || fail "adding the read key changed the client's other secrets"
grep -qE '^INBOX_CORE_SYNC_READ_KEY=[A-Za-z0-9_-]{64}$' "$d/secrets.env" || fail "the client's read key is not 48 random bytes"
[ "$(stat -c %a "$d/secrets.env")" = 600 ] || fail "the client's secrets file is readable by others"
first=$(key "$d/secrets.env")
keep_sync_key "$d"
[ "$(key "$d/secrets.env")" = "$first" ] && [ "$(grep -c '^INBOX_CORE_SYNC_READ_KEY=' "$d/secrets.env")" = 1 ] \
  || fail "a second call replaced or repeated the client's read key"
ok "host: a client's secrets made before the read key get one, once, and keep it"

mkdir -p "$(cdir bravo)"
: > "$(cdir bravo)/secrets.env"
keep_sync_key "$(cdir bravo)"
[ "$(key "$(cdir bravo)/secrets.env")" != "$first" ] || fail "two clients got the same read key"
ok "host: each client has a read key of its own"

out=$(PUBLIC_SCHEME=https H_TAB_HOST=alpha.example.com sync_settings alpha)
[ "$out" = "  sync url: https://alpha.example.com/tab/sync/knowledge-sources (the variable KNOWLEDGE_SYNC_SOURCES_URL of the repository that syncs its knowledge)
  sync key: INBOX_CORE_SYNC_READ_KEY in ${d}/secrets.env (that repository's secret KNOWLEDGE_SYNC_READ_KEY)" ] \
  || fail "the host does not print the repository's two settings"
[[ "$out" != *"$first"* ]] || fail "the host prints the read key"
ok "host: the repository's variable is printed with the client's address, and the key only by where it is kept"

echo "$passed checks passed"
