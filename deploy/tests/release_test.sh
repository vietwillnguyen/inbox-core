#!/usr/bin/env bash
# Behaviour tests for deploy/release.sh against a local bare remote.
# Nothing here touches a network. It needs bash and git.
set -euo pipefail

src=$(cd "$(dirname "$0")/../.." && pwd)
release=$src/deploy/release.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

passed=0
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { passed=$((passed + 1)); echo "ok   $*"; }

export GIT_CONFIG_GLOBAL=$work/gitconfig GIT_CONFIG_NOSYSTEM=1
git config --global user.email "test@example.com"
git config --global user.name "test"
git config --global init.defaultBranch main
# No background housekeeping in any repository here. From git 2.54 a commit,
# fetch or push starts a detached commit-graph write, and a local clone that
# hardlinks the objects folder meanwhile fails with "hardlink different from
# source". Ubuntu 24.04's git 2.43 runs gc --auto after a push, which only
# gc.auto 0 turns off.
git config --global maintenance.auto false
git config --global gc.auto 0

git init --quiet --bare "$work/origin.git"
git clone --quiet "$work/origin.git" "$work/dev" 2>/dev/null
cd "$work/dev"
git commit --quiet --allow-empty -m one
git push --quiet origin main

remote_tags() { git ls-remote --tags --refs "$work/origin.git" | sed 's|.*refs/tags/||' | sort -V | tr '\n' ' '; }
# expect_refused MESSAGE ARGS...: release.sh fails, says MESSAGE, pushes nothing new.
expect_refused() {
  local want=$1; shift
  local before out
  before=$(remote_tags)
  if out=$("$release" "$@" 2>&1 </dev/null); then fail "accepted: $*"; fi
  grep -q "$want" <<<"$out" || fail "expected '$want', got: $out"
  [ "$(remote_tags)" = "$before" ] || fail "pushed a tag on refusal: $*"
}

"$release" -y >/dev/null 2>&1
[ "$(remote_tags)" = "demo-v0.1.0 " ] || fail "first release: $(remote_tags)"
ok "the first release is demo-v0.1.0"

git commit --quiet --allow-empty -m two && git push --quiet origin main
"$release" --yes >/dev/null 2>&1
[ "$(remote_tags)" = "demo-v0.1.0 demo-v0.1.1 " ] || fail "patch bump: $(remote_tags)"
[ "$(git cat-file -t demo-v0.1.1)" = tag ] || fail "not an annotated tag"
[ "$(git rev-parse 'demo-v0.1.1^{commit}')" = "$(git rev-parse main)" ] || fail "tag is not main"
ok "the next release bumps the patch, as an annotated tag on main"

git tag -a demo-v0.1.9 -m x main~1 && git push --quiet origin demo-v0.1.9
git commit --quiet --allow-empty -m three && git push --quiet origin main
"$release" -y >/dev/null 2>&1
grep -q "demo-v0.1.10 " <<<"$(remote_tags)" || fail "version order: $(remote_tags)"
ok "versions compare in version order (0.1.9 -> 0.1.10)"

git commit --quiet --allow-empty -m four && git push --quiet origin main
"$release" -y v0.3.0 >/dev/null 2>&1
grep -q "demo-v0.3.0 " <<<"$(remote_tags)" || fail "explicit version: $(remote_tags)"
ok "an explicit version is used as given"

expect_refused "already exists" -y 0.3.0
expect_refused "not newer" -y 0.2.0
expect_refused "is not X.Y.Z" -y 1.2
ok "an existing, older or malformed version is refused"

echo x > dirty
expect_refused "not clean" -y
rm dirty
ok "a dirty tree is refused"

git commit --quiet --allow-empty -m unpushed
expect_refused "not the same as origin/main" -y
git reset --quiet --hard origin/main
ok "main ahead of the remote is refused"

git checkout --quiet -b other
expect_refused "not on main" -y
git checkout --quiet main
ok "another branch is refused"

expect_refused "nothing tagged"
ok "without -y, no answer tags nothing"

echo "all $passed passed"
