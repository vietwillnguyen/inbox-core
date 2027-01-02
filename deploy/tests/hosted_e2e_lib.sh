# shellcheck shell=bash
# Shared setup of the hosted end-to-end scripts (hosted_e2e.sh, hosted_ops_e2e.sh,
# hosted_demo_restore_e2e.sh, hosted_models_e2e.sh, hosted_zalo_e2e.sh), which
# source it. It makes a client list of made-up organisations (the caller sets
# E2E_CLIENT_SPECS, "name:Organisation name:FACT" each, before sourcing), a release of this
# checkout, a folder of parameters read as Parameter Store would be, and the agent's
# configuration, and it removes everything the script started, whatever happens.
# Real Docker: about 3 GB of memory. Everything started is named ic-e2e*.
set -euo pipefail

src=$(cd "$(dirname "$0")/../.." && pwd)
base_image=${HOSTED_E2E_IMAGE:-inboxcore/inbox-core:demo}
work=$(mktemp -d)
passed=0
failures=0
# E2E_KEEP_GOING=1 reports every failing check and still ends non-zero: for showing each
# check fail against a deliberately broken agent, not for a normal run; each script ends
# with `summary`, which carries the failure count into its exit status.
fail() {
  echo "FAIL: $*" >&2
  [ -n "${E2E_KEEP_GOING:-}" ] || exit 1
  failures=$((failures + 1))
}
ok() { passed=$((passed + 1)); echo "ok   $*"; }
summary() {
  [ "$failures" = 0 ] || { echo "$failures checks failed" >&2; exit 1; }
  echo "$passed checks passed"
}

export GIT_CONFIG_GLOBAL=$work/gitconfig GIT_CONFIG_NOSYSTEM=1
git config --global user.email "test@example.com"
git config --global user.name "test"
git config --global init.defaultBranch main
git config --global advice.detachedHead false
git config --global protocol.file.allow always
# No background housekeeping in any repository here. From git 2.54 a commit,
# fetch or push starts a detached commit-graph write, and a local clone that
# hardlinks the objects folder meanwhile fails with "hardlink different from
# source". Ubuntu 24.04's git 2.43 runs gc --auto after a push, which only
# gc.auto 0 turns off.
git config --global maintenance.auto false
git config --global gc.auto 0

project=ic-e2e-shared
network=ic-e2e-hosted
zalo_project=ic-e2e-zalo
image_repo=ic-e2e/inbox-core
port=${HOSTED_E2E_PORT:-18080}
chat=chat.example.test
domain=clients.example.test

cleanup() {
  local rc=$?
  # The one EXIT trap: a section's own trap would chain `|| true` onto the exit status it must keep.
  for background in "${prober:-}" "${listener:-}"; do
    [ -z "$background" ] || kill "$background" 2>/dev/null || true
  done
  # A stand-in container a script put on the network, which would keep the network from being removed.
  [ -z "${provider:-}" ] || docker rm -f "$provider" >/dev/null 2>&1 || true
  if [ -n "${HOSTED_E2E_KEEP:-}" ]; then echo "kept: $work (HOSTED_E2E_KEEP)" >&2; exit "$rc"; fi
  if [ "$rc" -ne 0 ]; then
    # What the containers said, for whoever reads the failure (no message text is in these logs).
    for container in $(for pair in "${E2E_CLIENT_SPECS[@]}"; do echo "ic-${pair%%:*}"; done) "${project}-proxy-1" "$zalo_project"; do
      docker logs --tail 30 "$container" 2>&1 | sed "s/^/[$container] /" >&2 || true
    done
  fi
  for entry in "$work"/state/clients/*/; do
    [ -d "$entry" ] || continue
    docker compose -p "ic-$(basename "$entry")" down -v --remove-orphans >/dev/null 2>&1 || true
  done
  for pair in "${E2E_CLIENT_SPECS[@]}"; do
    docker rm -f "ic-${pair%%:*}" "ic-${pair%%:*}-retention" "ic-${pair%%:*}-steps" >/dev/null 2>&1 || true
  done
  docker rm -f "$zalo_project" >/dev/null 2>&1 || true
  docker volume rm "${zalo_project}_relay_data" >/dev/null 2>&1 || true
  docker compose -p "$project" down -v --remove-orphans >/dev/null 2>&1 || true
  # A single-client demo a script brought up beside the host.
  [ -z "${demo_project:-}" ] || docker compose -p "$demo_project" down -v --remove-orphans >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
  docker rmi "${image_repo}:hosted-v0.0.1" "${image_repo}:hosted-v0.0.2" "${image_repo}:hosted-v0.0.3" >/dev/null 2>&1 || true
  rm -rf "$work"
  exit "$rc"
}
trap cleanup EXIT

# --- the made-up list: the clients the script names ------------------------------------------
list=$work/list-src
mkdir -p "$list/clients"
cd "$list"
git init --quiet
for pair in "${E2E_CLIENT_SPECS[@]}"; do
  IFS=: read -r name org fact <<<"$pair"
  mkdir -p "clients/$name"
  cat > "clients/$name/client.toml" <<TOML
[organisation]
name = "$org"
summary = "a made-up organisation for a test"

[triage]
confidence_threshold = 0.7
fallback_category = "other"

[triage.languages]
en = "English"

[[triage.categories]]
name = "faq"
auto_answer = true
description = "a general question"

[[triage.categories]]
name = "other"
description = "anything else"
TOML
  printf '## Opening hours\n%s: always open.\n' "$fact" > "clients/$name/knowledge.md"
  # One client keeps a test file beside its client.toml, as a client's repository does.
  if [ "$name" = e2ealpha ]; then
    cat > "clients/$name/golden.toml" <<TOML
[[cases]]
id = "faq-hours"
language = "en"
text = "What are your opening hours?"
expected_category = "faq"
expected_tier = "auto_answer"
must_mention = ["always open"]
TOML
  fi
  cat > "clients/$name/hosting.toml" <<TOML
[chatwoot]
account_name = "$org"
admin_email = "admin@${name}.example.com"

[tab]
host = "${name}.${domain}"

[modes]
default = "draft"

[retention]
days = 14
TOML
  # One client keeps its audit records for a period of its own; the others, the default.
  [ "$name" != e2ebravo ] || printf 'audit_days = 90\n' >> "clients/$name/hosting.toml"
done
git add -A
git commit --quiet -m "the made-up clients"
git clone --quiet --bare "$list" "$work/list.git"
cd "$src"

# --- the release: this checkout, tagged; its image is the demo's ----------------
checkout=$work/checkout
git clone --quiet --no-hardlinks "$src" "$checkout" 2>/dev/null
# The working copy's files (committed or not) are the release under test.
rsync -a --delete --exclude .git --exclude node_modules --exclude .venv --exclude .terraform "$src/" "$checkout/" 2>/dev/null \
  || { (cd "$src" && tar --exclude=.git --exclude=.venv --exclude=.terraform -cf - .) | (cd "$checkout" && tar -xf -); }
git -C "$checkout" add -A >/dev/null
git -C "$checkout" commit --quiet --allow-empty -m "release under test"
git -C "$checkout" tag hosted-v0.0.1
# The host fetches release tags from its origin (the project's repository).
git init --quiet --bare "$work/release.git"
git -C "$checkout" remote set-url origin "$work/release.git"
git -C "$checkout" push --quiet origin HEAD:refs/heads/main hosted-v0.0.1
docker tag "$base_image" "${image_repo}:hosted-v0.0.1"

# --- parameters: a folder of files, read as Parameter Store would be ------------
params=$work/params
mkdir -p "$params/inbox-core/hosted/host" "$params/inbox-core/hosted/installation" "$params/inbox-core/hosted/clients"
put() { mkdir -p "$(dirname "$params/$1")"; printf '%s\n' "$2" > "$params/$1"; }
put inbox-core/hosted/host/CHAT_HOST "$chat"
put inbox-core/hosted/host/DOMAIN "$domain"
put inbox-core/hosted/host/TUNNEL off
put inbox-core/hosted/host/SUPER_ADMIN_EMAIL owner@example.com
put inbox-core/hosted/host/PRODUCT_NAME "Example Inbox"
put inbox-core/hosted/host/LIST_BRANCH main
# The gateway answers from its stand-in route: no provider key and no network. Live
# clients may not use it unless the host says so, as a test host does.
put inbox-core/hosted/host/STAND_IN_ROUTES on
put inbox-core/hosted/host/DEFAULT_ROUTES stand-in
cat > "$work/params.sh" <<'SH'
#!/usr/bin/env bash
# The test's stand-in for read-params.sh: get NAME (exit 3 when missing), list PATH.
case "$1" in
  get) [ -s "$PARAMS_DIR$2" ] || exit 3; cat "$PARAMS_DIR$2" ;;
  list) [ -d "$PARAMS_DIR$2" ] && find "$PARAMS_DIR$2" -mindepth 1 -maxdepth 1 -type f | sed "s|^$PARAMS_DIR||" | sort || true ;;
esac
SH
chmod +x "$work/params.sh"
export PARAMS_DIR=$params

cat > "$work/host.conf" <<CONF
CHECKOUT_DIR=$checkout
STATE_DIR=$work/state
PARAM_PREFIX=/inbox-core/hosted
PARAMS_COMMAND=$work/params.sh
REMOTE=origin
TAG_PATTERN=hosted-v*
LIST_REPOSITORY=$work/list.git
SHARED_PROJECT=$project
NETWORK=$network
ZALO_PROJECT=$zalo_project
HTTP_BIND=127.0.0.1:$port
PROXY_ADDR=127.0.0.1:$port
PUBLIC_SCHEME=http
IMAGE_REPOSITORY=$image_repo
GATE_ATTEMPTS=40
CHATWOOT_WAIT_ATTEMPTS=150
CONF
export INBOX_CORE_HOST_CONF=$work/host.conf
host=$src/deploy/hosted/inbox-core-host
hostcmd() { "$host" "$@"; }

started() { docker inspect -f '{{.State.StartedAt}}' "ic-$1"; }
status() { curl -s -o /dev/null -m 10 -w '%{http_code}' -H "Host: $1" "http://127.0.0.1:$port$2"; }
# shellcheck disable=SC2034 # read by the scripts that source this file
state=$work/state
