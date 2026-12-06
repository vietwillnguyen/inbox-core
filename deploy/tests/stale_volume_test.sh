#!/usr/bin/env bash
# demo.sh up and stack.sh up against a database volume they did not make.
#
# Each script generates its secrets into its own .local/, but the database keeps
# the password it was created with in the compose project's volume. A copy of
# the repository whose .local/ is new (a second checkout, or .local/ deleted)
# used to meet an earlier bring-up's volume and fail inside Chatwoot's
# db:chatwoot_prepare with "password authentication failed". This checks, for
# both scripts, that a first and a second up get past the database, that up
# with new secrets stops at once with a message naming destroy and the project
# setting, and that destroy, the way out, works from that partial state.
#
# Each script runs from a copy in a temporary directory, under its own compose
# project, with a docker shim that stops it at its first image build or
# one-off run, the steps after the database check. Needs Docker; touches only
# the compose projects inboxcore-staletest-demo and inboxcore-staletest-stack,
# which it removes.
#
#   ./deploy/tests/stale_volume_test.sh
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
work=$(mktemp -d)
projects=(inboxcore-staletest-demo inboxcore-staletest-stack)
remove_projects() {
  local p
  for p in "${projects[@]}"; do
    docker ps -aq --filter "label=com.docker.compose.project=$p" | xargs -r docker rm -f >/dev/null
    docker volume ls -q --filter "label=com.docker.compose.project=$p" | xargs -r docker volume rm >/dev/null
    docker network ls -q --filter "label=com.docker.compose.project=$p" | xargs -r docker network rm >/dev/null
  done
}
cleanup() { remove_projects 2>/dev/null || true; rm -rf "$work"; }
trap cleanup EXIT
remove_projects
passed=0
ok() { passed=$((passed + 1)); echo "ok   $*"; }
fail() { echo "FAIL: $*" >&2; printf '%s\n' "$out" | tail -n 30 >&2; exit 1; }

# The scripts and what they read, without any .local/ of this checkout.
mkdir -p "$work/deploy" "$work/src/inbox_core/examples/tool_library" "$work/bin"
cp -R "$root/deploy/demo" "$root/deploy/chatwoot" "$work/deploy/"
rm -rf "$work/deploy/demo/.local" "$work/deploy/demo/.env" "$work/deploy/chatwoot/.local"
cp "$root/src/inbox_core/examples/tool_library/client.toml" "$work/src/inbox_core/examples/tool_library/"

# Passes every docker command through, except a compose build or run.
real_docker=$(command -v docker)
cat > "$work/bin/docker" <<SHIM
#!/usr/bin/env bash
for arg in "\$@"; do
  case "\$arg" in build|run) echo "STOPPED BY THE TEST at: docker \$*"; exit 3 ;; esac
done
exec "$real_docker" "\$@"
SHIM
chmod +x "$work/bin/docker"

# up, as the user runs it; prints its output and never fails this script. It
# starts only a database, so it is not held by demo stacks this machine runs.
up() {
  local script=$1
  shift
  env PATH="$work/bin:$PATH" DEMO_MAX_STACKS=0 "$@" "$script" up 2>&1 || true
}

check() {
  local name=$1 script=$2 local_dir=$3 password_file=$4 destroy=$5 setting=$6
  shift 6

  out=$(up "$script" "$@")
  [[ "$out" == *"STOPPED BY THE TEST"* ]] || fail "$name: a first up did not get past the database"
  [[ "$out" == *"password authentication failed"* || "$out" == *"another password"* ]] && fail "$name: a first up was refused"
  ok "$name: a first up gets past the database"

  out=$(up "$script" "$@")
  [[ "$out" == *"STOPPED BY THE TEST"* ]] || fail "$name: a second up did not get past the database"
  ok "$name: a second up, after a partial first one, gets past the database"

  rm -rf "$local_dir"
  out=$(up "$script" "$@")
  [[ "$out" == *"STOPPED BY THE TEST"* ]] && fail "$name: up with new secrets went on to Chatwoot"
  [[ "$out" == *"_postgres_data) was made with another password than ${password_file}"* ]] ||
    fail "$name: up with new secrets did not say the volume is from an earlier bring-up"
  [[ "$out" == *"$destroy"* && "$out" == *"$setting"* ]] || fail "$name: the message does not say how to recover"
  ok "$name: up with new secrets against an earlier volume stops with a message naming the way out"

  # The way out the message names, from this partial state: no service.env yet.
  local project=${1#*=}
  out=$(echo y | env PATH="$work/bin:$PATH" "$@" "$script" destroy 2>&1) || fail "$name: destroy after a partial up failed"
  [ -z "$(docker volume ls -q --filter "label=com.docker.compose.project=$project")" ] ||
    fail "$name: destroy left the project's volumes"
  out=$(up "$script" "$@")
  [[ "$out" == *"STOPPED BY THE TEST"* ]] || fail "$name: up after destroy did not get past the database"
  ok "$name: destroy works after a partial up, and the next up gets past the database"
}

check "demo.sh" "$work/deploy/demo/demo.sh" "$work/deploy/demo/.local" \
  "deploy/demo/.local/secrets.env" "./deploy/demo/demo.sh destroy" "DEMO_PROJECT" \
  DEMO_PROJECT=inboxcore-staletest-demo
check "stack.sh" "$work/deploy/chatwoot/stack.sh" "$work/deploy/chatwoot/.local" \
  "deploy/chatwoot/.local/chatwoot.env" "./deploy/chatwoot/stack.sh destroy" "STACK_PROJECT" \
  STACK_PROJECT=inboxcore-staletest-stack

echo "$passed checks passed"
