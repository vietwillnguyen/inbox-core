#!/usr/bin/env bash
# The multi-client host takes a client's test file (golden.toml, beside client.toml) from the
# client's commit when it has one, and names it to the service only then. Runs the host's own
# functions (stage_test_file, golden_line) on a made-up repository: no Docker, no network.
#
#   ./deploy/tests/hosted_test_file_test.sh
set -euo pipefail

host=$(cd "$(dirname "$0")/../hosted" && pwd)/inbox-core-host
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
passed=0
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { passed=$((passed + 1)); echo "ok   $*"; }

# The host's own text for each function, so a change to it is what is run.
function_text() { awk -v name="$1" '$0 ~ "^"name"\\(\\) \\{" {on=1} on {print} on && /^}/ {exit}' "$host"; }
assignments() { grep -E '^(TEST_FILE_NAME|TEST_FILE_MAX_BYTES)=' "$host"; }
log() { printf '%s\n' "$*" >> "$work/log"; }
eval "$(assignments)"
eval "$(function_text blob)"
eval "$(function_text stage_test_file)"
eval "$(function_text golden_line)"
[ "$(declare -F | grep -c -E 'blob|stage_test_file|golden_line')" -ge 3 ] || fail "the host's functions were not found"

git init --quiet "$work/repo"
git -C "$work/repo" config user.name test
git -C "$work/repo" config user.email test@example.com
mkdir -p "$work/repo/club"
printf '[[cases]]\nid = "faq-hours"\n' > "$work/repo/club/golden.toml"
git -C "$work/repo" add -A && git -C "$work/repo" commit --quiet -m with-file
with=$(git -C "$work/repo" rev-parse HEAD)
git -C "$work/repo" rm --quiet club/golden.toml && git -C "$work/repo" commit --quiet -m without
without=$(git -C "$work/repo" rev-parse HEAD)
mkdir -p "$work/repo/club"
ln -s ../../etc/passwd "$work/repo/club/golden.toml"
git -C "$work/repo" add -A && git -C "$work/repo" commit --quiet -m link
linked=$(git -C "$work/repo" rev-parse HEAD)
git -C "$work/repo" rm --quiet club/golden.toml
mkdir -p "$work/repo/club"
head -c 1048577 /dev/zero | tr '\0' 'a' > "$work/repo/club/golden.toml"
git -C "$work/repo" add -A && git -C "$work/repo" commit --quiet -m big
big=$(git -C "$work/repo" rev-parse HEAD)

stage() { rm -f "$work/out"; : > "$work/log"; stage_test_file "$work/repo/.git" "$1" "club/$TEST_FILE_NAME" "$work/out"; }

stage "$with"
cmp -s "$work/out" <(git -C "$work/repo" show "$with:club/golden.toml") || fail "the test file was not taken"
ok "a commit with golden.toml in the client's directory gives its file"

stage "$without"
[ ! -e "$work/out" ] && [ ! -s "$work/log" ] || fail "a commit without one gave a file or a complaint"
ok "a commit without one gives none and says nothing"

stage "$linked"
[ ! -e "$work/out" ] || fail "a link was taken"
grep -q "no test file" "$work/log" || fail "no reason for the link"
ok "a link is left out with a reason"

stage "$big"
[ ! -e "$work/out" ] || fail "an oversize file was taken"
grep -q "no test file" "$work/log" || fail "no reason for the oversize file"
ok "a file over a mebibyte is left out with a reason"

mkdir -p "$work/c/files"
[ -z "$(golden_line "$work/c")" ] || fail "a client with no files names a test file"
: > "$work/c/files/golden.toml"
[ -z "$(golden_line "$work/c")" ] || fail "an empty placeholder is named to the service"
echo 'x = 1' > "$work/c/files/golden.toml"
[ "$(golden_line "$work/c")" = "INBOX_CORE_GOLDEN=/config/golden.toml" ] || fail "a test file is not named to the service"
ok "the service is told of the test file only when there is one"

echo "all $passed checks passed"
