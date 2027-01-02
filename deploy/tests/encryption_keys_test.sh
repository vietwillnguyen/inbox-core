#!/usr/bin/env bash
# The Active Record encryption keys demo.sh and stack.sh give Chatwoot.
#
# Chatwoot's Instagram Unified Login and the encryption of email inboxes'
# sign-in tokens (deploy/chatwoot/email_tokens.rb) need
# ACTIVE_RECORD_ENCRYPTION_PRIMARY_KEY, _DETERMINISTIC_KEY and
# _KEY_DERIVATION_SALT, and once Chatwoot has encrypted a token with them,
# other keys cannot read it. This checks, for both scripts,
# that a first up makes all three, that a second up keeps them, that up adds
# them to a secrets file made before they existed without touching its other
# values, that a key already there is kept while the missing ones are added,
# and (demo.sh) that Chatwoot's env file gets the kept values.
#
# Each script runs from a copy in a temporary directory, with a docker shim
# that stops it at its first compose up, build or one-off run: the keys are
# written before any of those. Starts no container and needs no Docker daemon
# beyond what the scripts ask before up.
#
#   ./deploy/tests/encryption_keys_test.sh
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
passed=0
out=
ok() { passed=$((passed + 1)); echo "ok   $*"; }
fail() { echo "FAIL: $*" >&2; printf '%s\n' "$out" | tail -n 30 >&2; exit 1; }
keys=(ACTIVE_RECORD_ENCRYPTION_PRIMARY_KEY ACTIVE_RECORD_ENCRYPTION_DETERMINISTIC_KEY
  ACTIVE_RECORD_ENCRYPTION_KEY_DERIVATION_SALT)

# The scripts and what they read, without any .local/ of this checkout.
mkdir -p "$work/deploy" "$work/src/inbox_core/examples/tool_library" "$work/bin"
cp -R "$root/deploy/demo" "$root/deploy/chatwoot" "$work/deploy/"
rm -rf "$work/deploy/demo/.local" "$work/deploy/demo/.env" "$work/deploy/chatwoot/.local"
cp "$root/src/inbox_core/examples/tool_library/client.toml" "$work/src/inbox_core/examples/tool_library/"

# Passes every docker command through, except a compose up, build or run.
real_docker=$(command -v docker || echo false)
cat > "$work/bin/docker" <<SHIM
#!/usr/bin/env bash
for arg in "\$@"; do
  case "\$arg" in up|build|run) echo "STOPPED BY THE TEST at: docker \$*"; exit 3 ;; esac
done
exec "$real_docker" "\$@"
SHIM
chmod +x "$work/bin/docker"

up() {
  local script=$1
  shift
  out=$(env PATH="$work/bin:$PATH" DEMO_MAX_STACKS=0 "$@" "$script" up 2>&1 || true)
  [[ "$out" == *"STOPPED BY THE TEST"* ]] || fail "up did not reach Chatwoot's containers"
}

# Fails unless each key is in file $1 exactly once.
once() {
  local name found
  for name in "${keys[@]}"; do
    found=$(grep -c "^${name}=" "$1" || true)
    [ "$found" = 1 ] || fail "${name} is in $1 ${found} times"
  done
}

# The three keys' lines in file $1.
snapshot() { grep '^ACTIVE_RECORD_ENCRYPTION_' "$1" | sort; }

check() {
  local name=$1 script=$2 secrets=$3 chatwoot=$4
  shift 4

  up "$script" "$@"
  local key first
  once "$secrets"
  for key in "${keys[@]}"; do
    grep -qE "^${key}=[0-9a-f]{64}\$" "$secrets" || fail "$name: ${key} is not 32 random bytes"
  done
  first=$(snapshot "$secrets")
  [ "$(snapshot "$chatwoot")" = "$first" ] || fail "$name: Chatwoot's env file has other keys than $secrets"
  [ "$(stat -c %a "$secrets")" = 600 ] || fail "$name: $secrets is readable by others"
  ok "$name: a first up makes the three keys, readable only by their owner"

  up "$script" "$@"
  [ "$(snapshot "$secrets")" = "$first" ] || fail "$name: a second up changed the keys"
  [ "$(snapshot "$chatwoot")" = "$first" ] || fail "$name: a second up gave Chatwoot other keys"
  ok "$name: a second up keeps them"

  # A secrets file made before the keys existed.
  local before
  grep -v '^ACTIVE_RECORD_ENCRYPTION_' "$secrets" > "$work/old" || true
  cat "$work/old" > "$secrets"
  up "$script" "$@"
  before=$(grep -v '^ACTIVE_RECORD_ENCRYPTION_' "$secrets")
  [ "$before" = "$(cat "$work/old")" ] || fail "$name: adding the keys changed the file's other values"
  once "$secrets"
  [ "$(snapshot "$chatwoot")" = "$(snapshot "$secrets")" ] || fail "$name: Chatwoot did not get the added keys"
  ok "$name: up adds them to a secrets file made before they existed, and changes nothing else"

  # One key kept from before, two missing.
  local kept=ACTIVE_RECORD_ENCRYPTION_PRIMARY_KEY=kept-from-before
  { grep -v '^ACTIVE_RECORD_ENCRYPTION_' "$secrets"; echo "$kept"; } > "$work/one"
  cat "$work/one" > "$secrets"
  up "$script" "$@"
  once "$secrets"
  grep -qx "$kept" "$secrets" || fail "$name: up replaced a key that was there"
  ok "$name: up keeps a key that is there and adds only the missing ones"
}

demo_local="$work/deploy/demo/.local"
check "demo.sh" "$work/deploy/demo/demo.sh" "$demo_local/secrets.env" "$demo_local/chatwoot.env" \
  DEMO_PROJECT=inboxcore-keystest-demo
stack_local="$work/deploy/chatwoot/.local"
check "stack.sh" "$work/deploy/chatwoot/stack.sh" "$stack_local/chatwoot.env" "$stack_local/chatwoot.env" \
  STACK_PROJECT=inboxcore-keystest-stack

echo "$passed checks passed"
