#!/usr/bin/env bash
# The destroy prompt of demo.sh and stack.sh, and demo.sh smoke and signin before up.
#
# destroy must delete on y, Y, yes or YES, and on any other answer (or none)
# delete nothing and say so. smoke and signin on a bundle that was never brought up must
# say to run up first instead of failing on a missing file, as must stack.sh
# mode and retention. Each script runs from a copy in a temporary directory
# with a docker shim that records the commands it is given and runs none, so
# this needs no Docker.
#
#   ./deploy/tests/destroy_prompt_test.sh
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
passed=0
ok() { passed=$((passed + 1)); echo "ok   $*"; }
fail() { echo "FAIL: $*" >&2; printf '%s\n' "$out" | tail -n 30 >&2; exit 1; }

mkdir -p "$work/deploy" "$work/bin"
cp -R "$root/deploy/demo" "$root/deploy/chatwoot" "$work/deploy/"
rm -rf "$work/deploy/demo/.local" "$work/deploy/demo/.env" "$work/deploy/chatwoot/.local"

cat > "$work/bin/docker" <<SHIM
#!/usr/bin/env bash
echo "docker \$*" >> "$work/docker.log"
SHIM
chmod +x "$work/bin/docker"

destroy() {
  local script=$1 answer=$2
  : > "$work/docker.log"
  out=$(printf '%s' "$answer" | env PATH="$work/bin:$PATH" "$script" destroy 2>&1) || fail "$script destroy exited non-zero on '$answer'"
}

for script in "$work/deploy/demo/demo.sh" "$work/deploy/chatwoot/stack.sh"; do
  name=$(basename "$script")
  for answer in y Y yes Yes YES; do
    destroy "$script" "$answer"$'\n'
    grep -q 'down -v' "$work/docker.log" || fail "$name: destroy did not delete on '$answer'"
  done
  ok "$name: destroy deletes on y, Y, yes, Yes and YES"
  for answer in n no "" maybe yess; do
    destroy "$script" "$answer"$'\n'
    grep -q 'down -v' "$work/docker.log" && fail "$name: destroy deleted on '$answer'"
    [[ "$out" == *"Nothing was deleted"* ]] || fail "$name: destroy on '$answer' did not say nothing was deleted"
  done
  destroy "$script" ""
  grep -q 'down -v' "$work/docker.log" && fail "$name: destroy deleted with no answer"
  [[ "$out" == *"Nothing was deleted"* ]] || fail "$name: destroy with no answer did not say nothing was deleted"
  ok "$name: destroy on any other answer, or none, deletes nothing and says so"
done

out=$(env PATH="$work/bin:$PATH" "$work/deploy/demo/demo.sh" smoke 2>&1) && fail "demo.sh: smoke before up succeeded"
[[ "$out" == *"run ./deploy/demo/demo.sh up first"* ]] || fail "demo.sh: smoke before up did not say to run up first"
[[ "$out" == *"No such file"* ]] && fail "demo.sh: smoke before up failed with a shell error"
[ "$(printf '%s\n' "$out" | wc -l)" -eq 1 ] || fail "demo.sh: smoke before up printed more than one line"
ok "demo.sh: smoke before up says to run up first"

for args in "signin" "signin sync"; do
  : > "$work/docker.log"
  # shellcheck disable=SC2086
  out=$(env PATH="$work/bin:$PATH" "$work/deploy/demo/demo.sh" $args 2>&1) && fail "demo.sh: $args before up succeeded"
  [[ "$out" == *"run ./deploy/demo/demo.sh up first"* ]] || fail "demo.sh: $args before up did not say to run up first"
  [ "$(printf '%s\n' "$out" | wc -l)" -eq 1 ] || fail "demo.sh: $args before up printed more than one line"
  [ -s "$work/docker.log" ] && fail "demo.sh: $args before up ran docker"
  ok "demo.sh: $args before up says to run up first"
done

for args in "mode draft" "retention 30"; do
  : > "$work/docker.log"
  # shellcheck disable=SC2086
  out=$(env PATH="$work/bin:$PATH" "$work/deploy/chatwoot/stack.sh" $args 2>&1) && fail "stack.sh: $args before up succeeded"
  [[ "$out" == *"run ./deploy/chatwoot/stack.sh up first"* ]] || fail "stack.sh: $args before up did not say to run up first"
  [[ "$out" == *"No such file"* ]] && fail "stack.sh: $args before up failed with a shell error"
  [ "$(printf '%s\n' "$out" | wc -l)" -eq 1 ] || fail "stack.sh: $args before up printed more than one line"
  [ -s "$work/docker.log" ] && fail "stack.sh: $args before up ran docker"
  ok "stack.sh: $args before up says to run up first"
done

echo "$passed checks passed"
