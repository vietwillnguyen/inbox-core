#!/usr/bin/env bash
# Behaviour tests for the deploy agent (deploy/gitops/inbox-core-deploy) and
# the Parameter Store secrets step (deploy/aws/files/fetch-ssm-secrets.sh).
#
# The agent runs against a local git remote with release tags whose
# deploy/demo/demo.sh is a stand-in that records each call and fails when told
# to. Nothing here touches Docker, a network or a cloud. CI runs it in a plain
# ubuntu:24.04 container:
#
#   docker run --rm -v "$PWD:/src:ro" ubuntu:24.04 \
#     sh -c 'apt-get update -q && apt-get install -y -q git python3 >/dev/null && /src/deploy/tests/agent_test.sh'
#
# It needs bash, git, flock and python3, and runs as any user.
set -euo pipefail

src=$(cd "$(dirname "$0")/../.." && pwd)
agent=$src/deploy/gitops/inbox-core-deploy
fetch=$src/deploy/aws/files/fetch-ssm-secrets.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

passed=0
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { passed=$((passed + 1)); echo "ok   $*"; }
expect_eq() { [ "$1" = "$2" ] || fail "$3: expected '$2', got '$1'"; }

# A git configuration of its own: never the user's.
export GIT_CONFIG_GLOBAL=$work/gitconfig GIT_CONFIG_NOSYSTEM=1
git config --global user.email "test@example.com"
git config --global user.name "test"
git config --global init.defaultBranch main
git config --global advice.detachedHead false
# No background housekeeping in any repository here. From git 2.54 a commit,
# fetch or push starts a detached commit-graph write, and a local clone that
# hardlinks the objects folder meanwhile fails with "hardlink different from
# source". Ubuntu 24.04's git 2.43 runs gc --auto after a push, which only
# gc.auto 0 turns off.
git config --global maintenance.auto false
git config --global gc.auto 0

# --- a remote with releases --------------------------------------------------
git init --quiet --bare "$work/origin.git"
git clone --quiet "$work/origin.git" "$work/dev" 2>/dev/null
mkdir -p "$work/dev/deploy/demo"
cat > "$work/dev/deploy/demo/demo.sh" <<'STUB'
#!/usr/bin/env bash
# Stand-in for the bundle: records the call and the settings file it was given.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
echo "$(cat "$here/VERSION") $1" >> "$TEST_CALLS"
[ -f "$DEMO_ENV_FILE" ] || exit 9
# The client up was given: its two files, or "shop"; and the delivery mode.
if [ "$1" = up ]; then
  ( set -a; . "$DEMO_ENV_FILE"
    if [ -n "${DEMO_CLIENT_DIR:-}" ]; then cat "$DEMO_CLIENT_DIR/client.toml" "$DEMO_KNOWLEDGE"; else echo shop; fi
  ) > "$TEST_CLIENT_SEEN"
  ( set -a; . "$DEMO_ENV_FILE"; echo "${DEMO_MODE:-client}" ) > "$TEST_MODE_SEEN"
  ( set -a; . "$DEMO_ENV_FILE"; echo "channels=${DEMO_MODE_CHANNELS:-} inboxes=${DEMO_MODE_INBOXES:-}" ) > "$TEST_MODES_SEEN"
fi
# The running service's modes, as smoke.py --show-modes prints them.
if [ "$1" = modes ]; then echo "modes_channel_email=draft (the runtime setting for email)"; fi
# The model spend, as spend_report.py prints it.
if [ "$1" = spend ]; then echo "Model spend (UTC), 2026-12-15 09:30"; fi
# The model routes the gateway was restarted with.
if [ "$1" = reload-models ]; then
  ( set -a; . "$DEMO_ENV_FILE"; echo "${DEMO_MODELS:-}" ) > "$TEST_MODELS_SEEN"
fi
# An inbox to reconnect, as smoke.py reports it: a warning that passes, or a
# failure with --strict.
if [ "$1" = smoke ] && [ -f "$TEST_SMOKE_WARNS" ]; then
  echo "warn Messenger (Example Page): the inbox is connected (Chatwoot needs it reconnected to Meta (Settings, Inboxes))"
  [ "${2:-}" != --strict ] || exit 1
fi
case "$1" in
  up) [ ! -f "$here/UP_FAILS" ] ;;
  # A client whose files say BREAKS_SMOKE fails it too.
  smoke) [ ! -f "$here/SMOKE_FAILS" ] && [ ! -f "$TEST_BREAK_ALL" ] && ! grep -qx "$(cat "$TEST_MODE_SEEN")" "$TEST_BAD_MODES" \
    && ! grep -qxF "$(cat "$TEST_MODES_SEEN" 2>/dev/null)" "$TEST_BAD_MODES" \
    && ! grep -q BREAKS_SMOKE "$TEST_CLIENT_SEEN" \
    && ! { [ -s "$TEST_MODELS_SEEN" ] && grep -qxF "$(cat "$TEST_MODELS_SEEN")" "$TEST_BAD_MODELS"; } \
    && ! { [[ " $* " == *" --models "* ]] && [ -s "$TEST_MODELS_SEEN" ] \
      && grep -qxF "$(cat "$TEST_MODELS_SEEN")" "$TEST_DEAD_MODELS"; } ;;
esac
STUB
chmod +x "$work/dev/deploy/demo/demo.sh"

# release TAG [up-fails|smoke-fails]
release() {
  local tag=$1 how=${2:-}
  (
    cd "$work/dev"
    echo "$tag" > deploy/demo/VERSION
    rm -f deploy/demo/UP_FAILS deploy/demo/SMOKE_FAILS
    case "$how" in
      up-fails) touch deploy/demo/UP_FAILS ;;
      smoke-fails) touch deploy/demo/SMOKE_FAILS ;;
    esac
    git add -A
    git commit --quiet -m "release $tag"
    git tag "$tag"
    git push --quiet origin HEAD:main "$tag" 2>/dev/null
  )
}

git clone --quiet "$work/origin.git" "$work/checkout" 2>/dev/null || true

mkdir -p "$work/etc"
cat > "$work/etc/demo.settings" <<'SETTINGS'
DEMO_DOMAIN=demo.example.com
DEMO_TUNNEL=on
SETTINGS
cat > "$work/secrets.sh" <<'SECRETS'
#!/usr/bin/env bash
[ -f "$TEST_SECRETS_FAIL" ] && { echo "secret store unreachable" >&2; exit 1; }
echo "GEMINI_API_KEY='test-key'"
echo "DEMO_TUNNEL_TOKEN='test-token'"
[ ! -s "$TEST_ALERT_URL" ] || echo "DEMO_ALERT_URL='$(cat "$TEST_ALERT_URL")'"
# The models parameter, when the test sets one.
[ ! -s "$TEST_MODELS" ] || echo "DEMO_MODELS='$(cat "$TEST_MODELS")'"
SECRETS
chmod +x "$work/secrets.sh"

export TEST_CALLS=$work/calls TEST_BREAK_ALL=$work/break-all TEST_SECRETS_FAIL=$work/secrets-fail
export TEST_SMOKE_WARNS=$work/smoke-warns
export TEST_CLIENT_SEEN=$work/client-seen TEST_MODE_SEEN=$work/mode-seen
# The modes by channel and by inbox up was given, as one line.
export TEST_MODES_SEEN=$work/modes-seen
# Modes whose smoke test fails, one a line; the alert URL the secrets carry.
export TEST_BAD_MODES=$work/bad-modes TEST_ALERT_URL=$work/alert-url
# The model routes the secrets carry, those reload-models applied, and those
# whose smoke test fails.
export TEST_MODELS=$work/models TEST_MODELS_SEEN=$work/models-seen TEST_BAD_MODELS=$work/bad-models
# And routes on which no model answers: the service hands each check's message
# to a person, which smoke.py passes for a client with no [smoke] table unless
# it is given --models.
export TEST_DEAD_MODELS=$work/dead-models
: > "$TEST_MODELS"
: > "$TEST_MODELS_SEEN"
: > "$TEST_BAD_MODELS"
: > "$TEST_DEAD_MODELS"
: > "$TEST_BAD_MODES"
: > "$TEST_MODE_SEEN"
: > "$TEST_ALERT_URL"

# The console's request, as the settings command reports it: the id in
# $TEST_REQUEST_ID, and a line for each restore and result the agent asked for.
cat > "$work/settings.sh" <<'SETTINGS_STUB'
#!/usr/bin/env bash
case "$1" in
  request-id) cat "$TEST_REQUEST_ID" ;;
  restore) echo restore >> "$TEST_SETTINGS_CALLS" ;;
  result) echo "result $2 $3" >> "$TEST_SETTINGS_CALLS" ;;
esac
SETTINGS_STUB
chmod +x "$work/settings.sh"
export TEST_REQUEST_ID=$work/request-id TEST_SETTINGS_CALLS=$work/settings-calls
: > "$TEST_REQUEST_ID"
: > "$TEST_SETTINGS_CALLS"

# A stand-in curl, first on PATH: records where each alert went and what it said.
mkdir -p "$work/bin"
cat > "$work/bin/curl" <<'CURL'
#!/usr/bin/env bash
# The URL comes on stdin (curl -K -), never on the command line.
config=$(cat)
url=$(sed -n 's/^url = "\(.*\)"$/\1/p' <<<"$config")
data=""
while [ $# -gt 0 ]; do
  case "$1" in --data-binary|-d) data=$2; shift 2 ;; *) shift ;; esac
done
printf '%s\t%s\t%s\n' "$url" "$data" "$*" >> "$TEST_ALERTS"
[ ! -f "$TEST_ALERTS_FAIL" ]
CURL
chmod +x "$work/bin/curl"
export PATH="$work/bin:$PATH" TEST_ALERTS=$work/alerts TEST_ALERTS_FAIL=$work/alerts-fail
: > "$TEST_ALERTS"

# configure NAME [INITIAL_TAG]: a host with its own state directory.
configure() {
  local name=$1 initial=${2:-}
  mkdir -p "$work/$name"
  cat > "$work/$name/deploy.conf" <<CONF
CHECKOUT_DIR=$work/checkout
TAG_PATTERN='demo-v*'
INITIAL_TAG=$initial
SETTINGS_FILE=$work/etc/demo.settings
SECRETS_COMMAND=$work/secrets.sh
SETTINGS_COMMAND=$work/settings.sh
ENV_FILE=$work/etc/demo.env
STATE_DIR=$work/$name/state
SMOKE_ATTEMPTS=2
SMOKE_RETRY_SECONDS=0
CONF
  export INBOX_CORE_DEPLOY_CONF=$work/$name/deploy.conf
  STATE=$work/$name/state
}

# run_agent ARGS...: runs the agent, keeps its exit status in $status and its
# output in $out, and the demo.sh calls it made in $calls.
run_agent() {
  : > "$TEST_CALLS"
  set +e
  out=$("$agent" "$@" 2>&1)
  status=$?
  set -e
  calls=$(paste -sd ',' "$TEST_CALLS")
}
field() { grep "^$1=" "$STATE/status" | cut -d= -f2-; }
head_tag() { git -C "$work/checkout" describe --tags --exact-match HEAD; }

# --- the deploy agent ---------------------------------------------------------
release demo-v0.1.0
release demo-v0.2.0
configure host demo-v0.1.0

run_agent run
expect_eq "$status" 0 "first run exit status"
expect_eq "$calls" "demo-v0.1.0 up,demo-v0.1.0 smoke" "first run brings up the initial tag"
expect_eq "$(cat "$STATE/current")" demo-v0.1.0 "current after the first run"
expect_eq "$(field outcome)" deployed "status after the first run"
expect_eq "$(head_tag)" demo-v0.1.0 "checkout after the first run"
ok "a fresh host starts at the pinned initial tag, not the newest"

expect_eq "$(stat -c %a "$work/etc/demo.env")" 600 "settings file mode"
grep -qx "DEMO_DOMAIN=demo.example.com" "$work/etc/demo.env" || fail "settings missing from demo.env"
grep -qx "GEMINI_API_KEY='test-key'" "$work/etc/demo.env" || fail "secret missing from demo.env"
ok "the bundle's settings file holds the settings and the secrets, mode 600"

grep -q DEMO_CLIENT_DIR "$work/etc/demo.env" && fail "a host without a client named one"
grep -q DEMO_KNOWLEDGE_CHANGED "$work/etc/demo.env" && fail "a host without a client gave a knowledge time"
expect_eq "$(cat "$TEST_CLIENT_SEEN")" shop "the client up was given"
expect_eq "$(field client)" "" "status client without a client"
ok "with no client configured the bundle runs its own shop"

run_agent run
expect_eq "$status" 0 "second run exit status"
expect_eq "$calls" "demo-v0.2.0 up,demo-v0.2.0 smoke" "second run deploys the newer tag"
expect_eq "$(field previous)" demo-v0.1.0 "previous after the upgrade"
expect_eq "$(head_tag)" demo-v0.2.0 "checkout after the upgrade"
ok "a new release tag is deployed"

run_agent run
expect_eq "$status" 0 "idle run exit status"
expect_eq "$calls" "" "an idle run calls demo.sh"
expect_eq "$(cat "$STATE/current")" demo-v0.2.0 "current after an idle run"
[[ "$out" == *"no new tag"* ]] || fail "idle run does not say so: $out"
ok "nothing happens when there is no new tag"

(cd "$work/dev" && git tag other-v9.0.0 && git tag demo-v0.1.5 HEAD~1 && git push --quiet origin other-v9.0.0 demo-v0.1.5 2>/dev/null)
run_agent run
expect_eq "$calls" "" "tags outside the pattern or older than the current one"
ok "tags outside the pattern, or older than the current tag, are ignored"

release demo-v0.3.0 smoke-fails
run_agent run
expect_eq "$status" 1 "failed deploy exit status"
expect_eq "$calls" "demo-v0.3.0 up,demo-v0.3.0 smoke,demo-v0.3.0 smoke,demo-v0.2.0 up,demo-v0.2.0 smoke" "rollback calls"
expect_eq "$(cat "$STATE/current")" demo-v0.2.0 "current after the rollback"
expect_eq "$(field outcome)" rolled-back "status after the rollback"
expect_eq "$(field tag)" demo-v0.3.0 "status names the failed tag"
expect_eq "$(head_tag)" demo-v0.2.0 "checkout after the rollback"
grep -qx demo-v0.3.0 "$STATE/failed" || fail "failed tag not recorded"
grep -q "outcome=rolled-back tag=demo-v0.3.0 previous=demo-v0.2.0" "$STATE/history.log" || fail "history line missing"
ok "a tag whose smoke test fails is rolled back to the previous tag"

run_agent run
expect_eq "$calls" "" "a failed tag is retried"
ok "a failed tag is not retried by the timer"

release demo-v0.4.0 up-fails
run_agent run
expect_eq "$status" 1 "up failure exit status"
expect_eq "$calls" "demo-v0.4.0 up,demo-v0.2.0 up,demo-v0.2.0 smoke" "up failure calls"
expect_eq "$(field outcome)" rolled-back "status after an up failure"
ok "a tag whose bring-up fails is rolled back without a smoke test"

release demo-v0.10.0
run_agent run
expect_eq "$calls" "demo-v0.10.0 up,demo-v0.10.0 smoke" "version order"
ok "tags are compared in version order (0.10 after 0.4), skipping failed ones"

touch "$TEST_SECRETS_FAIL"
cp "$work/etc/demo.env" "$work/demo.env.before"
release demo-v0.11.0
run_agent run
expect_eq "$status" 1 "secrets failure exit status"
expect_eq "$calls" "" "a deploy without its secrets calls demo.sh"
expect_eq "$(field outcome)" failed "status when the secrets cannot be read"
expect_eq "$(cat "$STATE/current")" demo-v0.10.0 "current when the secrets cannot be read"
cmp -s "$work/etc/demo.env" "$work/demo.env.before" || fail "a failed fetch changed demo.env"
grep -qx demo-v0.11.0 "$STATE/failed" && fail "a secrets failure marked the tag failed"
rm "$TEST_SECRETS_FAIL"
run_agent run
expect_eq "$calls" "demo-v0.11.0 up,demo-v0.11.0 smoke" "retry after the secrets come back"
ok "no secrets, no deploy: the stack and its settings are left alone, and the tag is retried"

"$agent" pause >/dev/null
release demo-v0.12.0
run_agent run
expect_eq "$calls" "" "a paused agent deploys"
run_agent status
[[ "$out" == *"paused=yes"* ]] || fail "status does not show the pause"
"$agent" resume >/dev/null
run_agent run
expect_eq "$calls" "demo-v0.12.0 up,demo-v0.12.0 smoke" "after resume"
ok "pause holds new tags back until resume"

run_agent deploy demo-v0.3.0
expect_eq "$status" 1 "explicit deploy of a broken tag"
expect_eq "$(cat "$STATE/current")" demo-v0.12.0 "current after a broken explicit deploy"
run_agent deploy demo-v0.2.0
expect_eq "$status" 0 "explicit deploy of an older tag"
expect_eq "$(cat "$STATE/current")" demo-v0.2.0 "current after an explicit deploy"
ok "deploy TAG deploys any tag, old or previously failed, with the same gate"

run_agent redeploy
expect_eq "$calls" "demo-v0.2.0 up,demo-v0.2.0 smoke" "redeploy"
ok "redeploy brings the current tag up again"

touch "$TEST_BREAK_ALL"
"$agent" deploy demo-v0.12.0 >/dev/null 2>&1 || true
release demo-v0.13.0
run_agent run
expect_eq "$status" 1 "double failure exit status"
expect_eq "$(field outcome)" rollback-failed "status when the previous tag fails too"
rm "$TEST_BREAK_ALL"
ok "a rollback whose smoke test also fails is reported as rollback-failed"

(
  exec 9>"$STATE/lock"
  flock -n 9
  run_agent run
  expect_eq "$status" 0 "locked run exit status"
  expect_eq "$calls" "" "a second agent ran while one held the lock"
)
ok "only one deploy runs at a time"

configure newest ""
run_agent run
expect_eq "$calls" "demo-v0.13.0 up,demo-v0.13.0 smoke" "no initial tag"
ok "with no initial tag a fresh host starts at the newest tag"

configure broken demo-v0.3.0
run_agent run
expect_eq "$status" 1 "first deploy failure exit status"
expect_eq "$(field outcome)" failed "status of a failed first deploy"
[ -s "$STATE/current" ] && fail "a failed first deploy set a current tag"
ok "a failed first deploy has nothing to return to and says so"

# Newer tags exist, but run never tries one in place of the failed initial tag.
run_agent run
expect_eq "$status" 0 "run after a failed first deploy exit status"
expect_eq "$calls" "" "run after a failed first deploy"
[[ "$out" == *"the initial tag demo-v0.3.0 failed and nothing is deployed"*"inbox-core-deploy deploy TAG"* ]] \
  || fail "run after a failed first deploy does not say to deploy a tag by hand: $out"
[[ "$out" != *"no new tag"* ]] || fail "run after a failed first deploy says there is no new tag: $out"
ok "after a failed first deploy, run deploys nothing and says to deploy a tag by hand"

# --- a client pinned to a commit ------------------------------------------------
git init --quiet --bare "$work/client.git"
git clone --quiet "$work/client.git" "$work/client-dev" 2>/dev/null
mkdir -p "$work/client-dev/inbox"
# client_commit MESSAGE: commits the client's working copy to main, prints its id.
client_commit() {
  (cd "$work/client-dev" && git add -A && git commit --quiet -m "$1" && git push --quiet origin HEAD:main 2>/dev/null && git rev-parse HEAD)
}
echo 'name = "v1"' > "$work/client-dev/inbox/client.toml"
echo '## v1 answers' > "$work/client-dev/inbox/answers.md"
c1=$(client_commit v1)
echo 'name = "v2"' > "$work/client-dev/inbox/client.toml"
echo '## v2 answers' > "$work/client-dev/inbox/answers.md"
c2=$(client_commit v2)
rm "$work/client-dev/inbox/answers.md"
c3=$(client_commit "no knowledge file")
echo '## v4 answers' > "$work/client-dev/inbox/answers.md"
rm "$work/client-dev/inbox/client.toml"
ln -s ../../etc/demo.settings "$work/client-dev/inbox/client.toml"
c4=$(client_commit "client.toml is a symlink")

# set_conf KEY VALUE: sets one line of the current host's deploy.conf.
set_conf() {
  sed -i "/^$1=/d" "$INBOX_CORE_DEPLOY_CONF"
  echo "$1=$2" >> "$INBOX_CORE_DEPLOY_CONF"
}
client_url=file://$work/client.git

configure client demo-v0.13.0
set_conf CLIENT_REPOSITORY "$client_url"
set_conf CLIENT_COMMIT "$c1"
set_conf CLIENT_DIRECTORY inbox
set_conf CLIENT_KNOWLEDGE answers.md
run_agent run
expect_eq "$status" 0 "client deploy exit status"
expect_eq "$calls" "demo-v0.13.0 up,demo-v0.13.0 smoke" "client deploy calls"
expect_eq "$(cat "$TEST_CLIENT_SEEN")" 'name = "v1"
## v1 answers' "the client up was given"
grep -qx "DEMO_CLIENT_DIR=$STATE/client" "$work/etc/demo.env" || fail "demo.env does not name the client"
grep -qx "DEMO_KNOWLEDGE=$STATE/client/knowledge.md" "$work/etc/demo.env" || fail "demo.env does not name the knowledge file"
grep -qx "DEMO_LOGO=$STATE/client/logo" "$work/etc/demo.env" || fail "demo.env does not name the client's logo"
expect_eq "$(field client)" "$client_url@$c1:inbox" "status client"
ok "the client's files come from the pinned commit, not the newest on its branch"

# The console's Knowledge view says when the knowledge last changed: the pinned commit's time, in UTC.
c1_time=$(date -u -d "@$(git -C "$work/client.git" show -s --format=%ct "$c1")" +%Y-%m-%dT%H:%M:%SZ)
grep -qx "DEMO_KNOWLEDGE_CHANGED=$c1_time" "$work/etc/demo.env" \
  || fail "demo.env does not give the pinned commit's time $c1_time: $(grep KNOWLEDGE_CHANGED "$work/etc/demo.env")"
ok "the settings carry the pinned client commit's time as when the knowledge last changed"

mv "$work/client.git" "$work/client.git.away"
run_agent redeploy
expect_eq "$status" 0 "redeploy without the client remote"
expect_eq "$(cat "$TEST_CLIENT_SEEN")" 'name = "v1"
## v1 answers' "the client after a redeploy without its remote"
ok "a commit already fetched deploys again without its remote"

set_conf CLIENT_COMMIT "$c2"
release demo-v0.14.0
cp "$work/etc/demo.env" "$work/demo.env.before"
run_agent run
expect_eq "$status" 1 "unreachable client exit status"
expect_eq "$calls" "" "a deploy without its client calls demo.sh"
[[ "$out" == *"could not fetch ${c2} from"* ]] || fail "the failed client fetch is not in the agent's output: $out"
expect_eq "$(field outcome)" failed "status when the client cannot be fetched"
[[ "$(field detail)" == *"nothing was changed"* ]] || fail "client failure detail: $(field detail)"
expect_eq "$(cat "$STATE/current")" demo-v0.13.0 "current when the client cannot be fetched"
expect_eq "$(head_tag)" demo-v0.13.0 "checkout when the client cannot be fetched"
cmp -s "$work/etc/demo.env" "$work/demo.env.before" || fail "a failed client fetch changed demo.env"
expect_eq "$(cat "$STATE/client/client.toml")" 'name = "v1"' "the client files after a failed fetch"
grep -qx demo-v0.14.0 "$STATE/failed" && fail "a client failure marked the tag failed"
mv "$work/client.git.away" "$work/client.git"
run_agent run
expect_eq "$calls" "demo-v0.14.0 up,demo-v0.14.0 smoke" "retry once the client remote is back"
expect_eq "$(cat "$TEST_CLIENT_SEEN")" 'name = "v2"
## v2 answers' "the client after the retry"
ok "no client, no deploy: the release, its settings and its client are left alone, and the tag is retried"

# refused_client COMMIT WHY: a commit whose client is refused, with nothing changed.
refused_client() {
  set_conf CLIENT_COMMIT "$1"
  run_agent redeploy
  expect_eq "$status" 1 "$2: exit status"
  expect_eq "$calls" "" "$2: demo.sh calls"
  expect_eq "$(field outcome)" failed "$2: status"
  expect_eq "$(cat "$STATE/client/client.toml")" 'name = "v2"' "$2: the client files"
  [ -z "$(find "$STATE" -maxdepth 1 -name 'client.??????')" ] || fail "$2: a staging directory was left"
}
refused_client "$c3" "a commit without the knowledge file"
refused_client "$c4" "a symlinked client.toml"
refused_client 0123456789abcdef0123456789abcdef01234567 "a commit the remote does not have"
ok "a commit without the files, with a symlink for one, or not in the remote is refused, changing nothing"

# misconfigured KEY VALUE WHY: the agent refuses to start with KEY=VALUE.
misconfigured() {
  cp "$INBOX_CORE_DEPLOY_CONF" "$work/deploy.conf.good"
  set_conf "$1" "$2"
  run_agent run
  expect_eq "$status" 2 "$3: exit status"
  [[ "$out" == *"$1"* ]] || fail "$3: the message does not name $1: $out"
  cp "$work/deploy.conf.good" "$INBOX_CORE_DEPLOY_CONF"
}
misconfigured CLIENT_COMMIT main "a branch for a commit"
misconfigured CLIENT_COMMIT "${c1:0:12}" "a short commit id"
misconfigured CLIENT_DIRECTORY ../inbox "a directory outside the repository"
misconfigured CLIENT_DIRECTORY /inbox "an absolute directory"
misconfigured CLIENT_KNOWLEDGE ../answers.md "a knowledge file outside the directory"
misconfigured CLIENT_DIRECTORY "" "a repository and commit without a directory"
ok "a client named by branch, by short id, or by a path outside the repository is refused"


# --- settings changed on the host, without replacing it ------------------------
# set-client and set-mode keep their value in the state directory, which a
# redeploy, a new tag and a reboot keep; deploy.conf (from the user data) is the
# default until then.
configure runtime demo-v0.13.0
set_conf CLIENT_REPOSITORY "$client_url"
set_conf CLIENT_COMMIT "$c1"
set_conf CLIENT_DIRECTORY inbox
set_conf CLIENT_KNOWLEDGE answers.md
run_agent run
expect_eq "$(cat "$TEST_CLIENT_SEEN")" 'name = "v1"
## v1 answers' "the first deploy's client"
expect_eq "$(cat "$TEST_MODE_SEEN")" client "the first deploy's mode"
expect_eq "$(field mode)" "" "status mode before any set-mode"

run_agent set-mode auto
expect_eq "$status" 0 "set-mode exit status"
expect_eq "$calls" "demo-v0.13.0 up,demo-v0.13.0 smoke" "set-mode brings the current tag up again"
expect_eq "$(cat "$TEST_MODE_SEEN")" auto "the mode up was given"
expect_eq "$(field outcome)" reconfigured "status after set-mode"
expect_eq "$(field mode)" auto "status mode after set-mode"
expect_eq "$(cat "$STATE/current")" demo-v0.13.0 "current after set-mode"
grep -qx "DEMO_MODE=auto" "$work/etc/demo.env" || fail "demo.env does not carry the mode"
ok "set-mode switches the delivery mode and redeploys the current tag in place"

release demo-v0.14.1
run_agent run
expect_eq "$calls" "demo-v0.14.1 up,demo-v0.14.1 smoke" "the next tag"
expect_eq "$(cat "$TEST_MODE_SEEN")" auto "the mode a new tag is given"
run_agent redeploy
expect_eq "$(cat "$TEST_MODE_SEEN")" auto "the mode after a redeploy"
ok "the mode holds for new tags and redeploys"

run_agent set-client "$c2"
expect_eq "$status" 0 "set-client exit status"
expect_eq "$calls" "demo-v0.14.1 up,demo-v0.14.1 smoke" "set-client brings the current tag up again"
expect_eq "$(cat "$TEST_CLIENT_SEEN")" 'name = "v2"
## v2 answers' "the client after set-client"
expect_eq "$(field client)" "$client_url@$c2:inbox" "status client after set-client"
expect_eq "$(cat "$TEST_MODE_SEEN")" auto "set-client keeps the mode"
run_agent redeploy
expect_eq "$(cat "$TEST_CLIENT_SEEN")" 'name = "v2"
## v2 answers' "the client after a redeploy"
ok "set-client pins another commit of the client and redeploys in place; it holds"

rm "$work/client-dev/inbox/client.toml"
echo 'name = "v5"' > "$work/client-dev/inbox/client.toml"
echo '## v5 answers, updated' > "$work/client-dev/inbox/answers.md"
c5=$(client_commit "updated knowledge")
run_agent set-client "$c5"
expect_eq "$status" 0 "set-client to a commit with new knowledge"
expect_eq "$(cat "$TEST_CLIENT_SEEN")" 'name = "v5"
## v5 answers, updated' "the knowledge after set-client"
ok "a knowledge update is a new commit of the client, taken in place by set-client"

cp "$work/etc/demo.env" "$work/demo.env.before"
run_agent set-client 0123456789abcdef0123456789abcdef01234567
expect_eq "$status" 1 "set-client to a commit the remote lacks"
expect_eq "$calls" "" "a client that cannot be fetched calls demo.sh"
expect_eq "$(field outcome)" failed "status when the new client cannot be fetched"
[[ "$(field detail)" == *"nothing was changed"* ]] || fail "detail: $(field detail)"
cmp -s "$work/etc/demo.env" "$work/demo.env.before" || fail "a refused set-client changed demo.env"
touch "$TEST_SECRETS_FAIL"
run_agent set-client "$c2"
rm "$TEST_SECRETS_FAIL"
expect_eq "$status" 1 "set-client when the secrets cannot be fetched"
expect_eq "$calls" "" "a change without its secrets calls demo.sh"
expect_eq "$(field outcome)" failed "status when the secrets cannot be fetched"
[[ "$(field detail)" == *"nothing was changed"* ]] || fail "detail: $(field detail)"
expect_eq "$(cat "$STATE/client/client.toml")" 'name = "v5"' "the client files after a change without its secrets"
cmp -s "$work/etc/demo.env" "$work/demo.env.before" || fail "a set-client without its secrets changed demo.env"
run_agent redeploy
expect_eq "$(cat "$TEST_CLIENT_SEEN")" 'name = "v5"
## v5 answers, updated' "the client after a refused set-client"
ok "set-client to a commit that cannot be had, or without its secrets, changes nothing, and is not kept"

echo draft > "$TEST_BAD_MODES"
run_agent set-mode draft
expect_eq "$status" 1 "set-mode whose smoke test fails"
expect_eq "$calls" "demo-v0.14.1 up,demo-v0.14.1 smoke,demo-v0.14.1 smoke,demo-v0.14.1 up,demo-v0.14.1 smoke" "a failed change is reverted"
expect_eq "$(field outcome)" reverted "status after a reverted change"
expect_eq "$(field mode)" auto "the mode after a reverted change"
expect_eq "$(cat "$TEST_MODE_SEEN")" auto "the mode brought back up"
grep -qx demo-v0.14.1 "$STATE/failed" && fail "a reverted change marked the tag failed"
expect_eq "$(cat "$STATE/current")" demo-v0.14.1 "current after a reverted change"
: > "$TEST_BAD_MODES"
ok "a change whose smoke test fails is reverted to the settings before it, and the tag is not blamed"

run_agent set-mode default
expect_eq "$status" 0 "set-mode default"
expect_eq "$(cat "$TEST_MODE_SEEN")" client "the client's own mode again"
grep -q '^DEMO_MODE=' "$work/etc/demo.env" && fail "demo.env still names a mode"
run_agent set-client default
expect_eq "$(cat "$TEST_CLIENT_SEEN")" 'name = "v1"
## v1 answers' "the client from deploy.conf again"
ok "default drops a setting: the client's own mode, and the user data's client pin"

(
  exec 9>"$STATE/lock"
  flock -n 9
  run_agent set-mode draft
  expect_eq "$status" 1 "set-mode while a deploy runs"
  [[ "$out" == *"try again"* ]] || fail "set-mode while locked: $out"
  [ -e "$STATE/mode" ] && fail "set-mode while locked kept the setting"
  true
)
ok "set-mode while a deploy runs fails and says so, rather than skipping quietly"

run_agent status
[[ "$out" == *"outcome="* ]] || fail "status: $out"
run_agent set-mode sometimes
expect_eq "$status" 2 "an unknown mode"
run_agent set-client main
expect_eq "$status" 2 "a branch for set-client"
run_agent set-client "$c1" answers.md
expect_eq "$status" 2 "set-client with a knowledge file"
run_agent set-mode
expect_eq "$status" 2 "set-mode without a mode"
ok "set-mode and set-client refuse what they cannot use, before changing anything"

# set-mode for one kind of channel or one inbox: kept beside the mode for every
# channel, merged key by key over the user data's lists, through the same gate.
run_agent set-mode draft
expect_eq "$(cat "$TEST_MODE_SEEN")" draft "the mode for every channel"
run_agent set-mode auto --channel web_widget
expect_eq "$status" 0 "set-mode for a channel"
expect_eq "$calls" "demo-v0.14.1 up,demo-v0.14.1 smoke" "set-mode for a channel brings the current tag up again"
expect_eq "$(cat "$TEST_MODE_SEEN")" draft "the mode for every channel is unchanged"
expect_eq "$(cat "$TEST_MODES_SEEN")" "channels=web_widget=auto inboxes=" "the modes up was given"
expect_eq "$(field outcome)" reconfigured "status after set-mode for a channel"
expect_eq "$(field mode_channels)" web_widget=auto "status after set-mode for a channel"
[[ "$(field detail)" == "mode auto for channel web_widget: up and smoke test passed" ]] || fail "detail: $(field detail)"
run_agent set-mode off --inbox 12
expect_eq "$(cat "$TEST_MODES_SEEN")" "channels=web_widget=auto inboxes=12=off" "an inbox beside a channel"
run_agent set-mode draft --channel email
expect_eq "$(cat "$TEST_MODES_SEEN")" "channels=email=draft,web_widget=auto inboxes=12=off" "two channels"
run_agent set-mode draft --channel whatsapp
expect_eq "$status" 0 "set-mode for the whatsapp channel"
expect_eq "$(cat "$TEST_MODES_SEEN")" "channels=email=draft,web_widget=auto,whatsapp=draft inboxes=12=off" "whatsapp beside two channels"
run_agent set-mode default --channel whatsapp
expect_eq "$(cat "$TEST_MODES_SEEN")" "channels=email=draft,web_widget=auto inboxes=12=off" "the whatsapp setting dropped"
run_agent status
[[ "$out" == *"set_mode=draft"* ]] || fail "status set_mode: $out"
[[ "$out" == *"set_mode_channels=email=draft,web_widget=auto"* ]] || fail "status set_mode_channels: $out"
[[ "$out" == *"set_mode_inboxes=12=off"* ]] || fail "status set_mode_inboxes: $out"
[[ "$out" == *"modes_channel_email=draft (the runtime setting for email)"* ]] || fail "status modes: $out"
ok "set-mode sets one kind of channel or one inbox, beside the mode for every channel, and status shows each"

run_agent redeploy
expect_eq "$(cat "$TEST_MODES_SEEN")" "channels=email=draft,web_widget=auto inboxes=12=off" "the modes after a redeploy"
echo "channels=email=draft,web_widget=draft inboxes=12=off" > "$TEST_BAD_MODES"
run_agent set-mode draft --channel web_widget
expect_eq "$status" 1 "set-mode for a channel whose smoke test fails"
expect_eq "$(field outcome)" reverted "status after a reverted set-mode for a channel"
expect_eq "$(cat "$TEST_MODES_SEEN")" "channels=email=draft,web_widget=auto inboxes=12=off" "the modes brought back up"
expect_eq "$(cat "$STATE/mode-channels")" "email=draft
web_widget=auto" "the setting after a reverted change"
: > "$TEST_BAD_MODES"
ok "the modes hold for redeploys, and a change whose smoke test fails is put back"

printf 'DEMO_DOMAIN=demo.example.com\nDEMO_TUNNEL=on\nDEMO_MODE_CHANNELS=messenger=off,email=auto\n' > "$work/etc/demo.settings"
run_agent redeploy
expect_eq "$(cat "$TEST_MODES_SEEN")" "channels=messenger=off,email=draft,web_widget=auto inboxes=12=off" "merged over the user data's"
run_agent set-mode default --channel email
expect_eq "$(cat "$TEST_MODES_SEEN")" "channels=messenger=off,email=auto,web_widget=auto inboxes=12=off" "default for a channel"
[[ "$(field detail)" == "mode for channel email back to the host's first-boot setting, else the rest of the order: up and smoke test passed" ]] \
  || fail "detail: $(field detail)"
run_agent set-mode default --channel web_widget
run_agent set-mode default --inbox 12
[ -e "$STATE/mode-channels" ] && fail "no setting left, but the file is kept"
expect_eq "$(cat "$TEST_MODES_SEEN")" "channels=messenger=off,email=auto inboxes=" "back to the user data's alone"
printf 'DEMO_DOMAIN=demo.example.com\nDEMO_TUNNEL=on\n' > "$work/etc/demo.settings"
run_agent set-mode default
ok "set-mode default for a channel or inbox drops the host's setting, back to the user data's"

for refused in "auto --channel webchat" "auto --inbox main" "auto --inbox 0" "sometimes --channel email" \
  "auto --channels email" "auto --channel" "auto --channel email extra"; do
  # shellcheck disable=SC2086
  run_agent set-mode $refused
  expect_eq "$status" 2 "set-mode $refused"
  expect_eq "$calls" "" "set-mode $refused calls demo.sh"
done
[ -e "$STATE/mode-channels" ] && fail "a refused set-mode kept a setting"
echo "webchat=auto" > "$STATE/mode-channels"
run_agent status
expect_eq "$status" 2 "a hand-edited setting the agent cannot use"
[[ "$out" == *"mode-channels must hold lines of KEY=MODE"* ]] || fail "status with a bad setting: $out"
rm "$STATE/mode-channels"
ok "set-mode for a channel or inbox refuses what it cannot use, before changing anything"

# reload-models: the model routes read again and applied with the gateway alone.
tag=$(cat "$STATE/current")
echo gemini,openrouter > "$TEST_MODELS"
run_agent reload-models
expect_eq "$status" 0 "reload-models exit status"
expect_eq "$calls" "${tag} reload-models,${tag} smoke" "reload-models restarts the gateway alone, gated on the smoke test"
expect_eq "$(cat "$TEST_MODELS_SEEN")" gemini,openrouter "the routes the gateway was given"
expect_eq "$(field outcome)" reconfigured "status after reload-models"
expect_eq "$(cat "$STATE/current")" "$tag" "current after reload-models"
run_agent status
[[ "$out" == *"models=gemini,openrouter"* ]] || fail "status does not show the models: $out"
run_agent models
expect_eq "$status" 0 "models exit status"
expect_eq "$calls" "${tag} models" "models asks the bundle"
ok "reload-models applies new model routes with the gateway alone, no redeploy, and status shows them"

# spend: read from the bundle, and never waits for the deploy lock.
exec 8>"$STATE/lock"
flock -n 8 || fail "could not take the deploy lock for the spend test"
run_agent spend
exec 8>&-
expect_eq "$status" 0 "spend exit status"
expect_eq "$calls" "${tag} spend" "spend asks the bundle"
[[ "$out" == *"Model spend (UTC)"* ]] || fail "spend does not print the bundle's report: $out"
run_agent spend today
expect_eq "$status" 2 "spend with an argument"
ok "spend prints the bundle's report without the deploy lock"

echo openrouter,gemini > "$TEST_MODELS"
echo openrouter,gemini > "$TEST_BAD_MODELS"
run_agent reload-models
expect_eq "$status" 1 "reload-models whose smoke test fails"
expect_eq "$calls" "${tag} reload-models,${tag} smoke,${tag} smoke,${tag} reload-models,${tag} smoke" "a failed reload is reverted"
expect_eq "$(field outcome)" reverted "status after a reverted reload"
expect_eq "$(cat "$TEST_MODELS_SEEN")" gemini,openrouter "the routes brought back"
grep -qx "DEMO_MODELS='gemini,openrouter'" "$work/etc/demo.env" || fail "demo.env after a reverted reload"
grep -qx "$tag" "$STATE/failed" && fail "a reverted reload marked the tag failed"
: > "$TEST_BAD_MODELS"
cp "$work/etc/demo.env" "$work/demo.env.before"
touch "$TEST_SECRETS_FAIL"
run_agent reload-models
rm -f "$TEST_SECRETS_FAIL"
expect_eq "$status" 1 "reload-models without its secrets"
expect_eq "$calls" "" "reload-models without its secrets restarts nothing"
cmp -s "$work/etc/demo.env" "$work/demo.env.before" || fail "reload-models without its secrets changed demo.env"
(
  exec 9>"$STATE/lock"
  flock -n 9
  run_agent reload-models
  expect_eq "$status" 1 "reload-models while a deploy runs"
  [[ "$out" == *"try again"* ]] || fail "reload-models while locked: $out"
  true
)
: > "$TEST_MODELS"
ok "a reload whose smoke test fails is reverted, one without its secrets or beside a deploy changes nothing"

# apply-settings: a change the console asked for is applied once, and told back.
echo openrouter,gemini > "$TEST_MODELS"
run_agent apply-settings
expect_eq "$status" 0 "apply-settings with no request"
expect_eq "$calls" "" "no request restarts nothing"
echo req-1 > "$TEST_REQUEST_ID"
run_agent apply-settings
expect_eq "$status" 0 "apply-settings with a request"
expect_eq "$calls" "${tag} reload-models,${tag} smoke" "a request restarts the gateway alone, gated on the smoke test"
expect_eq "$(cat "$TEST_MODELS_SEEN")" openrouter,gemini "the routes the console wrote"
expect_eq "$(cat "$TEST_SETTINGS_CALLS")" "result req-1 applied" "the console is told it was applied"
run_agent apply-settings
expect_eq "$calls" "" "a request already applied is not applied again"
ok "apply-settings reloads the models once for a console request and reports it applied"

: > "$TEST_SETTINGS_CALLS"
echo gemini,openrouter > "$TEST_MODELS"
echo gemini,openrouter > "$TEST_BAD_MODELS"
echo req-2 > "$TEST_REQUEST_ID"
run_agent apply-settings
expect_eq "$status" 1 "apply-settings whose smoke test fails"
expect_eq "$calls" "${tag} reload-models,${tag} smoke,${tag} smoke,${tag} reload-models,${tag} smoke" "a failed change is reverted, as reload-models does"
expect_eq "$(cat "$TEST_SETTINGS_CALLS")" "restore
result req-2 reverted" "the console's values are put back in the secret store and it is told"
expect_eq "$(field outcome)" reverted "status after a reverted console change"
run_agent apply-settings
expect_eq "$calls" "" "a reverted request is not retried every minute"
: > "$TEST_BAD_MODELS"
: > "$TEST_MODELS"
ok "a console change that fails the smoke test is reverted, the store restored, and not retried"

: > "$TEST_SETTINGS_CALLS"
echo openrouter > "$TEST_MODELS"
echo openrouter > "$TEST_DEAD_MODELS"
echo req-no-route > "$TEST_REQUEST_ID"
run_agent apply-settings
expect_eq "$status" 1 "apply-settings whose routes no model answers on"
expect_eq "$calls" "${tag} reload-models,${tag} smoke,${tag} smoke,${tag} reload-models,${tag} smoke" "a change no route answers is reverted"
expect_eq "$(cat "$TEST_SETTINGS_CALLS")" "restore
result req-no-route reverted" "the console's old key or order is put back in the secret store and it is told"
expect_eq "$(field outcome)" reverted "status after a console change no route answers"
expect_eq "$(cat "$TEST_MODELS_SEEN")" openrouter,gemini "the routes brought back"
: > "$TEST_SETTINGS_CALLS"
printf '%s\n' openrouter openrouter,gemini > "$TEST_DEAD_MODELS"
echo req-no-route-back > "$TEST_REQUEST_ID"
run_agent apply-settings
expect_eq "$status" 1 "apply-settings whose routes, old and new, no model answers on"
expect_eq "$calls" "${tag} reload-models,${tag} smoke,${tag} smoke,${tag} reload-models,${tag} smoke,${tag} smoke" "the old routes are brought back and checked too"
expect_eq "$(cat "$TEST_SETTINGS_CALLS")" "restore
result req-no-route-back revert-failed" "the console is told the old routes failed the gate as well"
expect_eq "$(field outcome)" revert-failed "status when no model answers on the old routes either"
: > "$TEST_DEAD_MODELS"
: > "$TEST_MODELS"
ok "a console change that leaves no model route answering fails its gate and is reverted, the store restored; revert-failed when the old routes fail it too"

: > "$TEST_SETTINGS_CALLS"
echo req-3 > "$TEST_REQUEST_ID"
touch "$TEST_SECRETS_FAIL"
run_agent apply-settings
rm -f "$TEST_SECRETS_FAIL"
expect_eq "$calls" "" "apply-settings without its secrets restarts nothing"
expect_eq "$(cat "$TEST_SETTINGS_CALLS")" "restore
result req-3 failed" "an unreadable store is reported failed, with the values put back"
(
  exec 9>"$STATE/lock"
  flock -n 9
  echo req-4 > "$TEST_REQUEST_ID"
  run_agent apply-settings
  expect_eq "$status" 0 "apply-settings while a deploy runs"
  [[ "$out" == *"skipping"* ]] || fail "apply-settings while locked: $out"
  expect_eq "$calls" "" "apply-settings beside a deploy restarts nothing"
  true
)
: > "$TEST_REQUEST_ID"
: > "$TEST_SETTINGS_CALLS"
ok "apply-settings reports a failure, and waits for a deploy rather than restarting beside it"

echo auto > "$STATE/mode"
cat > "$STATE/client-commit" <<<"not-a-commit"
run_agent run
expect_eq "$status" 2 "a hand-edited client-commit"
[[ "$out" == *"client-commit"* ]] || fail "the message does not name the file: $out"
rm "$STATE/client-commit" "$STATE/mode"
ok "a setting file edited into something unusable stops the agent and names the file"

configure fresh demo-v0.13.0
run_agent set-mode draft
expect_eq "$status" 0 "set-mode before the first deploy"
expect_eq "$calls" "" "set-mode before the first deploy brings anything up"
run_agent run
expect_eq "$(cat "$TEST_MODE_SEEN")" draft "the first deploy's mode"
run_agent set-client "$c1"
expect_eq "$status" 2 "set-client on a host with no client"
[[ "$out" == *"CLIENT_REPOSITORY"* ]] || fail "set-client without a client: $out"
ok "before the first deploy a setting is kept for it; set-client needs a client in deploy.conf"

# --- following the client's branch ---------------------------------------------
# follow-client BRANCH (or CLIENT_BRANCH in deploy.conf): every run reads the
# branch's newest commit and applies it as set-client would, with the smoke test
# as the gate. A commit that fails it is reverted and tried again on the next
# runs, up to three times.
# client_version NAME [BREAKS_SMOKE]: a new commit on the client's main with both files.
client_version() {
  rm -f "$work/client-dev/inbox/client.toml"
  echo "name = \"$1\"${2:+ # $2}" > "$work/client-dev/inbox/client.toml"
  echo "## $1 answers" > "$work/client-dev/inbox/answers.md"
  client_commit "$1"
}
seen_name() { head -n 1 "$TEST_CLIENT_SEEN"; }
history_lines() { grep -c . "$STATE/history.log" || true; }
# Tags of their own, so the hosts below never see the demo-v* tags others release.
release follow-v0.1.0
configure follow follow-v0.1.0
set_conf TAG_PATTERN "'follow-v*'"
set_conf CLIENT_REPOSITORY "$client_url"
set_conf CLIENT_COMMIT "$c1"
set_conf CLIENT_DIRECTORY inbox
set_conf CLIENT_KNOWLEDGE answers.md
run_agent run
expect_eq "$(seen_name)" 'name = "v1"' "the first deploy's client"
c6=$(client_version v6)
run_agent run
expect_eq "$calls" "" "a run that follows no branch"
run_agent status
[[ "$out" == *"follow_client=off"* ]] || fail "status before follow-client: $out"
ok "without follow-client a new commit on the client's branch changes nothing"

run_agent follow-client main
expect_eq "$status" 0 "follow-client exit status"
expect_eq "$calls" "follow-v0.1.0 up,follow-v0.1.0 smoke" "follow-client brings the newest commit up at once"
expect_eq "$(seen_name)" 'name = "v6"' "the client after follow-client"
expect_eq "$(field client)" "$client_url@$c6:inbox" "status client after follow-client"
expect_eq "$(field outcome)" reconfigured "status after follow-client"
expect_eq "$(cat "$STATE/client-branch")" main "the branch kept"
run_agent status
[[ "$out" == *"follow_client=main"* ]] || fail "status while following: $out"
ok "follow-client takes the branch's newest commit in place, through the smoke test"

run_agent run
expect_eq "$status" 0 "an idle run while following"
expect_eq "$calls" "" "an idle run while following calls demo.sh"
c7=$(client_version v7)
release follow-v0.2.0
run_agent run
expect_eq "$status" 0 "a run with a new tag and a new commit"
expect_eq "$calls" "follow-v0.2.0 up,follow-v0.2.0 smoke,follow-v0.2.0 up,follow-v0.2.0 smoke" "the new tag, then the new commit"
expect_eq "$(seen_name)" 'name = "v7"' "the client after the run"
expect_eq "$(cat "$STATE/client-commit")" "$c7" "the commit kept"
run_agent redeploy
expect_eq "$(seen_name)" 'name = "v7"' "the client after a redeploy"
ok "each run applies a new commit on the branch, after any new tag, and it holds"

bad_then_good="follow-v0.2.0 up,follow-v0.2.0 smoke,follow-v0.2.0 smoke,follow-v0.2.0 up,follow-v0.2.0 smoke"
echo https://discord.com/api/webhooks/1/follow-token > "$TEST_ALERT_URL"
: > "$TEST_ALERTS"
c8a=$(client_version v8a BREAKS_SMOKE)
run_agent run
expect_eq "$status" 1 "a commit that fails the smoke test"
expect_eq "$calls" "$bad_then_good" "the bad commit, then the last good one"
expect_eq "$(field outcome)" reverted "status after a bad commit"
expect_eq "$(cat "$STATE/client-attempts")" "$c8a 1" "the attempts kept for a bad commit"
grep -qx "$c8a" "$STATE/client-failed" 2>/dev/null && fail "a commit reverted once is recorded as failed"
c8=$(client_version v8 BREAKS_SMOKE)
for attempt in 1 2 3; do
  run_agent run
  expect_eq "$status" 1 "attempt $attempt of a commit that fails the smoke test"
  expect_eq "$calls" "$bad_then_good" "attempt $attempt: the bad commit, then the last good one"
  expect_eq "$(seen_name)" 'name = "v7"' "the client brought back up after attempt $attempt"
  expect_eq "$(field client)" "$client_url@$c7:inbox" "status client after attempt $attempt"
  if [ "$attempt" -lt 3 ]; then
    expect_eq "$(field outcome)" reverted "status after attempt $attempt"
    expect_eq "$(cat "$STATE/client-attempts")" "$c8 $attempt" "a new commit counts its own attempts"
    grep -qx "$c8" "$STATE/client-failed" 2>/dev/null && fail "attempt $attempt recorded the commit as failed"
  fi
done
expect_eq "$(field outcome)" failed "status once a bad commit is given up on"
[[ "$(field detail)" == *"failed the smoke test 3 times"* ]] || fail "detail: $(field detail)"
grep -qx "$c8" "$STATE/client-failed" || fail "the bad commit is not recorded"
[ -e "$STATE/client-attempts" ] && fail "the attempts outlive a commit given up on"
grep -qx follow-v0.2.0 "$STATE/failed" && fail "a bad client commit marked the tag failed"
[[ "$(tail -n 1 "$TEST_ALERTS")" == *"failed"*"$c8"*"not tried again"* ]] || fail "no alert that the commit is given up on: $(tail -n 1 "$TEST_ALERTS")"
: > "$TEST_ALERT_URL"
lines=$(history_lines)
run_agent run
expect_eq "$status" 0 "a run after a bad commit"
expect_eq "$calls" "" "the bad commit is tried again"
expect_eq "$(history_lines)" "$lines" "history lines for a commit already refused"
[[ "$out" == *"failed before"* ]] || fail "the run does not say why it waits: $out"
run_agent status
[[ "$out" == *"failed_client_commits=$c8"* ]] || fail "status does not list the bad commit: $out"
ok "a commit that fails the smoke test is reverted, tried again, and given up on with an alert after three tries"

rm "$work/client-dev/inbox/answers.md"
c9=$(client_commit "v9 without its knowledge file")
run_agent run
expect_eq "$status" 1 "a commit that lacks its files"
expect_eq "$calls" "" "a commit that lacks its files calls demo.sh"
expect_eq "$(field outcome)" failed "status for a commit that lacks its files"
[[ "$(field detail)" == *"lacks its files"* ]] || fail "detail: $(field detail)"
expect_eq "$(cat "$STATE/client/client.toml")" 'name = "v7"' "the client files after a commit that lacks its files"
grep -qx "$c9" "$STATE/client-failed" || fail "the commit without its files is not recorded"
run_agent run
expect_eq "$calls" "" "a commit that lacks its files is tried again"
client_version v10 >/dev/null
run_agent run
expect_eq "$status" 0 "the next good commit"
expect_eq "$(seen_name)" 'name = "v10"' "the client after the next good commit"
ok "a commit without its files changes nothing; the next good commit is taken"

client_version v10b >/dev/null
touch "$TEST_BREAK_ALL"
run_agent run
expect_eq "$status" 1 "a commit whose revert fails"
expect_eq "$(field outcome)" revert-failed "status when the revert fails"
[ -e "$STATE/client-attempts" ] && fail "a revert that fails counts an attempt"
rm "$TEST_BREAK_ALL"
run_agent run
expect_eq "$status" 0 "the run after a revert that failed"
expect_eq "$(seen_name)" 'name = "v10b"' "the commit is tried again once the smoke test passes"
expect_eq "$(field outcome)" reconfigured "status once the commit passes"
ok "a revert that fails records nothing against the commit; the next run tries it again"

mv "$work/client.git" "$work/client.git.away"
cp "$work/etc/demo.env" "$work/demo.env.before"
lines=$(history_lines)
run_agent run
expect_eq "$status" 0 "a run when the branch cannot be read"
expect_eq "$calls" "" "a branch that cannot be read calls demo.sh"
[[ "$out" == *"could not read main"* ]] || fail "the run does not say the branch could not be read: $out"
expect_eq "$(history_lines)" "$lines" "history lines when the branch cannot be read"
cmp -s "$work/etc/demo.env" "$work/demo.env.before" || fail "an unreadable branch changed demo.env"
mv "$work/client.git.away" "$work/client.git"
ok "a branch that cannot be read keeps the last good client, quietly, until the next run"

run_agent pause
client_version v11 >/dev/null
run_agent run
expect_eq "$calls" "" "a paused host follows the branch"
run_agent resume
run_agent run
expect_eq "$(seen_name)" 'name = "v11"' "the client after resume"
ok "pause holds new commits as it holds new tags"

run_agent set-client "$c7"
expect_eq "$status" 0 "set-client while following"
expect_eq "$(seen_name)" 'name = "v7"' "the pinned client"
expect_eq "$(cat "$STATE/client-branch")" off "set-client stops following"
[[ "$out" == *"follow-client main"* ]] || fail "set-client does not say how to follow again: $out"
c12=$(client_version v12)
run_agent run
expect_eq "$calls" "" "a pinned host follows the branch"
run_agent follow-client main
expect_eq "$(seen_name)" 'name = "v12"' "the client after following again"
run_agent follow-client off
expect_eq "$status" 0 "follow-client off"
expect_eq "$calls" "" "follow-client off brings anything up"
client_version v13 >/dev/null
run_agent run
expect_eq "$calls" "" "a run after follow-client off"
expect_eq "$(field client)" "$client_url@$c12:inbox" "the client stays at the last commit followed"
run_agent follow-client default
expect_eq "$calls" "" "follow-client default without a branch in deploy.conf"
[ -e "$STATE/client-branch" ] && fail "follow-client default kept the setting"
ok "set-client and follow-client off pin the client where it is; follow-client takes the branch again"

(
  exec 9>"$STATE/lock"
  flock -n 9
  run_agent follow-client main
  expect_eq "$status" 1 "follow-client while a deploy runs"
  [[ "$out" == *"try again"* ]] || fail "follow-client while locked: $out"
  [ -e "$STATE/client-branch" ] && fail "follow-client while locked kept the setting"
  true
)
for bad in -main "a..b" "a b" "main.lock" "/main" "main/" "refs//x" ""; do
  run_agent follow-client "$bad"
  expect_eq "$status" 2 "follow-client '$bad'"
done
run_agent follow-client
expect_eq "$status" 2 "follow-client without a branch"
[ -e "$STATE/client-branch" ] && fail "a refused follow-client kept a setting"
echo "bad name" > "$STATE/client-branch"
run_agent run
expect_eq "$status" 2 "a hand-edited client-branch"
[[ "$out" == *"client-branch"* ]] || fail "the message does not name the file: $out"
rm "$STATE/client-branch"
ok "follow-client refuses what it cannot use, before changing anything"

configure follow-conf follow-v0.2.0
set_conf TAG_PATTERN "'follow-v*'"
set_conf CLIENT_REPOSITORY "$client_url"
set_conf CLIENT_COMMIT "$c1"
set_conf CLIENT_DIRECTORY inbox
set_conf CLIENT_KNOWLEDGE answers.md
set_conf CLIENT_BRANCH main
run_agent run
expect_eq "$status" 0 "a first run that follows from deploy.conf"
expect_eq "$calls" "follow-v0.2.0 up,follow-v0.2.0 smoke,follow-v0.2.0 up,follow-v0.2.0 smoke" "the first deploy, then the newest commit"
expect_eq "$(seen_name)" 'name = "v13"' "the client a host that follows from deploy.conf runs"
run_agent follow-client off
client_version v14 >/dev/null
run_agent run
expect_eq "$calls" "" "follow-client off over deploy.conf's branch"
mv "$work/client.git" "$work/client.git.away"
run_agent set-client default
mv "$work/client.git.away" "$work/client.git"
expect_eq "$status" 0 "set-client default when the branch cannot be read"
expect_eq "$calls" "follow-v0.2.0 up,follow-v0.2.0 smoke" "set-client default falls back to deploy.conf's commit"
expect_eq "$(seen_name)" 'name = "v1"' "the client when the branch cannot be read"
[ -e "$STATE/client-commit" ] && fail "set-client default kept a commit setting"
run_agent follow-client off
expect_eq "$calls" "" "follow-client off after set-client default"
run_agent set-client default
expect_eq "$status" 0 "set-client default over deploy.conf's branch"
expect_eq "$calls" "follow-v0.2.0 up,follow-v0.2.0 smoke" "set-client default goes straight to the branch's newest commit"
expect_eq "$(seen_name)" 'name = "v14"' "set-client default follows deploy.conf's branch again"
[ -e "$STATE/client-branch" ] && fail "set-client default kept the branch setting"
run_agent follow-client off
c15=$(client_version v15 BREAKS_SMOKE)
run_agent set-client default
expect_eq "$status" 0 "set-client default when the branch's newest commit fails the smoke test"
expect_eq "$calls" "follow-v0.2.0 up,follow-v0.2.0 smoke,follow-v0.2.0 smoke,follow-v0.2.0 up,follow-v0.2.0 smoke,follow-v0.2.0 up,follow-v0.2.0 smoke" "the bad commit, the revert, then deploy.conf's commit"
expect_eq "$(seen_name)" 'name = "v1"' "the client after a bad newest commit"
[ -e "$STATE/client-commit" ] && fail "set-client default kept a commit setting after a bad newest commit"
[ -e "$STATE/client-branch" ] && fail "set-client default kept the branch setting after a bad newest commit"
expect_eq "$(cat "$STATE/client-attempts")" "$c15 1" "the bad newest commit counts an attempt"
run_agent run
expect_eq "$calls" "follow-v0.2.0 up,follow-v0.2.0 smoke,follow-v0.2.0 smoke,follow-v0.2.0 up,follow-v0.2.0 smoke" "the next run follows the branch and tries the commit again"
expect_eq "$(cat "$STATE/client-attempts")" "$c15 2" "the second attempt"
set_conf CLIENT_BRANCH "x..y"
run_agent status
expect_eq "$status" 2 "a branch deploy.conf cannot use"
set_conf CLIENT_BRANCH main
set_conf CLIENT_REPOSITORY ""
set_conf CLIENT_COMMIT ""
set_conf CLIENT_DIRECTORY ""
run_agent status
expect_eq "$status" 2 "CLIENT_BRANCH without a client"
configure follow-shop demo-v0.13.0
run_agent follow-client main
expect_eq "$status" 2 "follow-client on a host with no client"
[[ "$out" == *"CLIENT_REPOSITORY"* ]] || fail "follow-client without a client: $out"
ok "CLIENT_BRANCH in deploy.conf follows from the first run; set-client default goes back to it"

# --- alerts to a Discord webhook -------------------------------------------------
hook=https://discord.com/api/webhooks/123456/secret-token-abc
alerts() { grep -c . "$TEST_ALERTS" || true; }
configure alerting demo-v0.13.0
echo "$hook" > "$TEST_ALERT_URL"
: > "$TEST_ALERTS"
run_agent run
expect_eq "$(alerts)" 0 "alerts after a good deploy"
release demo-v0.15.0 smoke-fails
run_agent run
expect_eq "$(field outcome)" rolled-back "the broken tag is rolled back"
expect_eq "$(alerts)" 1 "alerts after a rollback"
IFS=$'\t' read -r sent_to sent_data _ < "$TEST_ALERTS"
expect_eq "$sent_to" "$hook" "where the alert went"
[[ "$sent_data" == *'"content"'* && "$sent_data" == *"rolled-back"* && "$sent_data" == *"demo-v0.15.0"* ]] \
  || fail "the alert says: $sent_data"
[[ "$sent_data" == *'"allowed_mentions": {"parse": []}'* ]] || fail "the alert may mention people: $sent_data"
for place in "$STATE/history.log" "$STATE/status"; do
  grep -q secret-token-abc "$place" && fail "the webhook's token is in $place"
done
[[ "$out" == *secret-token-abc* ]] && fail "the webhook's token is in the agent's output"
ok "a rolled-back deploy is announced on the Discord webhook; its token is never logged"

touch "$TEST_SECRETS_FAIL"
release demo-v0.16.0
run_agent run
run_agent run
expect_eq "$(alerts)" 2 "one alert for a failure repeated every run"
rm "$TEST_SECRETS_FAIL"
run_agent run
expect_eq "$(field outcome)" deployed "the deploy once the secrets are back"
expect_eq "$(alerts)" 3 "an alert that it is back"
[[ "$(tail -n 1 "$TEST_ALERTS")" == *"deployed"* ]] || fail "the recovery alert: $(tail -n 1 "$TEST_ALERTS")"
run_agent redeploy
expect_eq "$(alerts)" 3 "alerts for an ordinary redeploy"
ok "a failure repeated by the timer is announced once, and so is the recovery"

echo draft > "$TEST_BAD_MODES"
run_agent set-mode draft
expect_eq "$(field outcome)" reverted "a reverted change"
expect_eq "$(alerts)" 4 "an alert for a reverted change"
: > "$TEST_BAD_MODES"
ok "a change that had to be reverted is announced"

touch "$TEST_ALERTS_FAIL"
release demo-v0.17.0 up-fails
run_agent run
expect_eq "$(field outcome)" rolled-back "rolled back while the webhook fails"
[[ "$out" == *"could not send the alert"* ]] || fail "a failed alert is not reported: $out"
rm "$TEST_ALERTS_FAIL"
ok "an alert that cannot be sent is reported and changes nothing else"

echo "json://alerts.example/hook" > "$TEST_ALERT_URL"
: > "$TEST_ALERTS"
release demo-v0.19.0 smoke-fails
run_agent run
expect_eq "$(alerts)" 0 "alerts to a URL that is not Discord's"
[[ "$out" == *"not a Discord webhook"* ]] || fail "a non-Discord URL is not reported: $out"
: > "$TEST_ALERT_URL"
release demo-v0.20.0 smoke-fails
run_agent run
expect_eq "$(alerts)" 0 "alerts without a URL"
ok "a URL that is not a Discord webhook, or none, sends nothing"

# --- the channel check (inbox-core-deploy check, daily from a timer) --------------
check_field() { grep "^$1=" "$STATE/check-status" | cut -d= -f2-; }
configure checking demo-v0.16.0
run_agent check
expect_eq "$status" 0 "a check before any deploy"
expect_eq "$calls" "" "a check before any deploy calls demo.sh"
[[ "$out" == *"nothing is deployed yet"* ]] || fail "a check before any deploy says: $out"
echo "$hook" > "$TEST_ALERT_URL"
run_agent run
expect_eq "$(field outcome)" deployed "the deploy the checks run on"
: > "$TEST_ALERTS"
run_agent check
expect_eq "$status" 0 "a passing check"
expect_eq "$calls" "demo-v0.16.0 smoke" "a check runs the smoke test alone, on the tag running"
expect_eq "$(check_field outcome)" check-passed "a passing check's outcome"
expect_eq "$(alerts)" 0 "alerts after a passing check"
ok "check runs the smoke test on what is running, bringing nothing up"

touch "$TEST_BREAK_ALL"
run_agent check
expect_eq "$status" 1 "a failing check"
expect_eq "$calls" "demo-v0.16.0 smoke,demo-v0.16.0 smoke" "a failing check takes the smoke test's attempts"
expect_eq "$(check_field outcome)" check-failed "a failing check's outcome"
expect_eq "$(alerts)" 1 "alerts after a failing check"
[[ "$(tail -n 1 "$TEST_ALERTS")" == *"inbox-core check on"*"check-failed"*"demo-v0.16.0"* ]] \
  || fail "the check's alert: $(tail -n 1 "$TEST_ALERTS")"
run_agent check
expect_eq "$(alerts)" 1 "one alert for a check failing every day"
expect_eq "$(field outcome)" deployed "a failing check changes the deploy's outcome"
expect_eq "$(head_tag)" demo-v0.16.0 "a failing check changes the tag"
grep -qx demo-v0.16.0 "$STATE/failed" && fail "a failing check marked the tag failed"
grep -q "outcome=check-failed" "$STATE/history.log" || fail "a failing check is not in the history"
rm "$TEST_BREAK_ALL"
run_agent check
expect_eq "$(check_field outcome)" check-passed "the check once the channels answer again"
expect_eq "$(alerts)" 2 "an alert that the check passes again"
[[ "$(tail -n 1 "$TEST_ALERTS")" == *"check-passed"* ]] || fail "the recovery alert: $(tail -n 1 "$TEST_ALERTS")"
run_agent check
expect_eq "$(alerts)" 2 "alerts for an ordinary passing check"
run_agent status
[[ "$out" == *"check_outcome=check-passed"* ]] || fail "status does not show the last check: $out"
ok "a failing check is announced once and changes nothing else; so is the next check that passes"

# INC-117: a model out of credit hands every message to a person, which a client
# with no [smoke] table passes without --models. The check must fail on it and
# alert, and (unlike a model change) roll nothing back.
echo openrouter > "$TEST_MODELS_SEEN"
echo openrouter > "$TEST_DEAD_MODELS"
before=$(alerts)
run_agent check
expect_eq "$status" 1 "a check on which no model route answers"
expect_eq "$calls" "demo-v0.16.0 smoke,demo-v0.16.0 smoke" "a check with no model answer takes the smoke test's attempts and puts nothing back"
expect_eq "$(check_field outcome)" check-failed "the check's outcome when no model route answers"
expect_eq "$(alerts)" "$((before + 1))" "an alert when no model route answers"
[[ "$(check_field detail)" == *"no model route answered"* ]] || fail "the check's detail: $(check_field detail)"
expect_eq "$(field outcome)" deployed "no model answer leaves the deploy's outcome"
expect_eq "$(head_tag)" demo-v0.16.0 "no model answer leaves the tag"
: > "$TEST_MODELS_SEEN"
: > "$TEST_DEAD_MODELS"
run_agent check
expect_eq "$(check_field outcome)" check-passed "the check once a model route answers again"
ok "a check fails and alerts when no model route answers, and rolls nothing back"

(
  exec 9>"$STATE/lock"
  flock -n 9
  CHECK_LOCK_WAIT=1 run_agent check
  expect_eq "$status" 1 "a check while a deploy holds the lock"
  expect_eq "$calls" "" "a check ran beside a deploy"
  expect_eq "$(check_field outcome)" check-failed "a check that could not run"
)
: > "$TEST_ALERT_URL"
ok "a check waits for a deploy, and fails and says so when one holds the lock too long"

# A Messenger or Instagram inbox to reconnect is not the deployed code's doing:
# the gate warns and deploys, the check fails.
warned() { grep -c "smoke-warned" "$TEST_ALERTS" || true; }
touch "$TEST_SMOKE_WARNS"
echo "$hook" > "$TEST_ALERT_URL"
: > "$TEST_ALERTS"
configure warning demo-v0.16.0
run_agent run
expect_eq "$status" 0 "a deploy whose smoke test warns"
expect_eq "$(field outcome)" deployed "a deploy whose smoke test warns"
expect_eq "$(warned)" 1 "alerts for a smoke test that warns"
[[ "$(tail -n 1 "$TEST_ALERTS")" == *"smoke-warned"*"Messenger (Example Page)"*"reconnected to Meta"* ]] \
  || fail "the warning's alert: $(tail -n 1 "$TEST_ALERTS")"
[[ "$(tail -n 1 "$TEST_ALERTS" | cut -f2)" != *"secret-token-abc"* ]] || fail "the alert's text holds the webhook's token"
run_agent set-mode draft
expect_eq "$(field outcome)" reconfigured "a change of mode whose smoke test warns"
expect_eq "$(warned)" 1 "alerts for a warning that lasts"
run_agent check
expect_eq "$status" 1 "a check on an inbox to reconnect"
expect_eq "$(check_field outcome)" check-failed "a check on an inbox to reconnect"
rm "$TEST_SMOKE_WARNS"
run_agent set-mode default
expect_eq "$(warned)" 1 "alerts once the warning is gone"
touch "$TEST_SMOKE_WARNS"
run_agent set-mode draft
expect_eq "$(warned)" 2 "alerts for a warning that comes back"
rm "$TEST_SMOKE_WARNS"
: > "$TEST_ALERT_URL"
ok "a gate's smoke test that warns deploys and is announced once while it lasts; check fails on it"

# --- the changelog -------------------------------------------------------------
# After a deploy or a change of client passes the smoke test, the agent records
# what shipped in $STATE/changelog.jsonl and writes the page the bundle serves
# at /changelog/, in the look of the client's page.toml, with the logo it names.
# From here on the releases carry the real changelog.py and client_info.py.
cp "$src/deploy/demo/changelog.py" "$src/deploy/demo/client_info.py" "$work/dev/deploy/demo/"
mkdir -p "$work/dev/deploy/demo/client"
cat > "$work/dev/deploy/demo/client/client.toml" <<'TOML'
[organisation]
name = "Made-up Shop"
[[triage.categories]]
name = "faq"
TOML
release log-v0.1.0
# log_client NAME [LOGO]: a commit of a client the changelog page can show,
# with a page.toml naming LOGO (default: the repository's static/logo.png).
log_client() {
  local logo=${2:-../static/logo.png}
  mkdir -p "$work/client-dev/inbox" "$work/client-dev/static"
  rm -f "$work/client-dev/inbox/client.toml"
  cat > "$work/client-dev/inbox/client.toml" <<TOML
[organisation]
name = "Rosa's <Club>"
[[triage.categories]]
name = "faq"
[delivery]
timezone = "UTC"
TOML
  echo "## $1 answers" > "$work/client-dev/inbox/answers.md"
  cat > "$work/client-dev/inbox/page.toml" <<TOML
[page]
logo = "$logo"
[page.colors]
background = "#fffdf7"
surface = "#f8f1dc"
text = "#3b4736"
muted = "#5e6a57"
line = "#e3d8bb"
brand = "#4f6a3d"
on_brand = "#fffdf7"
accent = "#e4b158"
on_accent = "#3b4736"
TOML
  { printf '\211PNG\r\n\032\n'; echo "$1"; } > "$work/client-dev/static/logo.png"
  client_commit "$1"
}
entries() { grep -c . "$STATE/changelog.jsonl" || true; }
entry() { sed -n "${1}p" "$STATE/changelog.jsonl"; }
json_field() { python3 -c 'import json, sys; print(json.loads(sys.argv[1])[sys.argv[2]])' "$1" "$2"; }
changelog_page=$work/checkout/deploy/demo/.local/page/changelog
l1=$(log_client "feat(inbox): first answers")

configure logs log-v0.1.0
set_conf TAG_PATTERN "'log-v*'"
set_conf CLIENT_REPOSITORY "$client_url"
set_conf CLIENT_COMMIT "$l1"
set_conf CLIENT_DIRECTORY inbox
set_conf CLIENT_KNOWLEDGE answers.md
run_agent run
expect_eq "$status" 0 "the first deploy with a changelog"
expect_eq "$(field outcome)" deployed "status of the first deploy with a changelog"
cmp -s "$STATE/client/page.toml" "$work/client-dev/inbox/page.toml" || fail "page.toml was not taken from the client"
cmp -s "$STATE/client/logo" "$work/client-dev/static/logo.png" || fail "the logo page.toml names was not taken"
expect_eq "$(entries)" 1 "entries after the first deploy"
v1=$(json_field "$(entry 1)" version)
[[ "$v1" =~ ^[0-9]{4}\.[0-9]{2}\.[0-9]{2}$ ]] || fail "the first entry's version: $v1"
grep -q "Rosa&#x27;s &lt;Club&gt;" "$changelog_page/index.html" || fail "the page does not name the client"
grep -q 'src="logo.png"' "$changelog_page/index.html" || fail "the page does not show the logo"
cmp -s "$changelog_page/logo.png" "$work/client-dev/static/logo.png" || fail "the logo beside the page"
grep -q -- "--brand: #4f6a3d;" "$changelog_page/index.html" || fail "the page is not in the client's colours"
[[ "$out" == *"changelog: recorded $v1"* ]] || fail "the agent does not say what it recorded: $out"
ok "a deploy takes page.toml and its logo from the client, records an entry and writes the page in the client's look"

(cd "$work/dev" && echo greet > deploy/demo/greeting && git add -A \
  && git commit --quiet -m "feat(delivery): greet visitors by name (#61)" \
  && echo docs > deploy/demo/notes && git add -A && git commit --quiet -m "docs: explain the greeting")
release log-v0.2.0
run_agent run
expect_eq "$(field outcome)" deployed "status of the second deploy"
expect_eq "$(entries)" 2 "entries after a new tag"
v2=$(json_field "$(entry 2)" version)
[ "$v2" = "$v1.2" ] || { [ "$v2" != "$v1" ] && [[ "$v2" =~ ^[0-9.]{10}$ ]]; } || fail "the second entry's version: $v2 after $v1"
grep -q "Greet visitors by name." "$changelog_page/index.html" || fail "the new tag's change is not listed"
grep -q "Explain the greeting" "$changelog_page/index.html" && fail "a documentation change is listed"
[[ "$(entry 2)" == *'"from": "log-v0.1.0"'* ]] || fail "the second entry does not start at the tag before it: $(entry 2)"
[[ "$(entry 2)" == *'"client": null'* ]] || fail "a new tag alone lists client changes: $(entry 2)"
ok "a new tag records the visible changes since the tag before it"

(cd "$work/client-dev" && mkdir -p site && echo terms > site/terms.html && git add -A \
  && git commit --quiet -m "feat: serve a terms page on the website" && git push --quiet origin HEAD:main 2>/dev/null)
l2=$(log_client "feat(inbox): answer questions about holidays")
run_agent set-client "$l2"
expect_eq "$(field outcome)" reconfigured "status after set-client"
expect_eq "$(entries)" 3 "entries after a new client commit"
grep -q "Answer questions about holidays." "$changelog_page/index.html" || fail "the client's change is not listed"
grep -q "Serve a terms page" "$changelog_page/index.html" && fail "a change outside the client's directory is listed"
[[ "$(entry 3)" == *"\"from\": \"$l1\""* ]] || fail "the client's changes do not start at the commit before: $(entry 3)"
# The commit before was fetched alone; the changelog fetched the history between.
[[ "$(entry 3)" == *'"partial": false'* ]] || fail "the client's changes are marked partial: $(entry 3)"
ok "a new client commit records the changes in the client's directory since the commit before"

before=$(cat "$STATE/changelog.jsonl")
run_agent set-mode auto
expect_eq "$(field outcome)" reconfigured "status after set-mode"
run_agent redeploy
expect_eq "$(field outcome)" deployed "status after a redeploy"
release log-v0.3.0 smoke-fails
run_agent run
expect_eq "$(field outcome)" rolled-back "status after a failed tag"
expect_eq "$(cat "$STATE/changelog.jsonl")" "$before" "the changelog after changes that shipped nothing"
[[ "$out" == *"changelog: nothing new to record"* ]] && fail "a rolled-back deploy ran the changelog: $out"
ok "a change of mode, a redeploy and a rolled-back tag add nothing to the changelog"

l3=$(log_client "feat(inbox): a logo outside the repository" ../../../outside.png)
run_agent set-client "$l3"
expect_eq "$(field outcome)" reconfigured "status with a logo outside the repository"
[ -e "$STATE/client/logo" ] && fail "a logo outside the repository was taken"
[[ "$out" == *"outside the client's repository"* ]] || fail "the agent does not say why it took no logo: $out"
grep -q '<img' "$changelog_page/index.html" && fail "the page shows a logo it was not given"
[ -e "$changelog_page/logo.png" ] && fail "the old logo was left beside the page"
rm "$work/client-dev/inbox/page.toml"
l4=$(client_commit "feat(inbox): drop the page's look")
run_agent set-client "$l4"
expect_eq "$(field outcome)" reconfigured "status without a page.toml"
[ -e "$STATE/client/page.toml" ] && fail "a page.toml from an earlier commit was kept"
ok "a logo outside the repository is not taken, and a commit without page.toml takes none"

# The client's test file, golden.toml in the client's directory, is taken from
# the pinned commit and named to demo.sh, which passes it to the service.
printf '[[cases]]\nid = "faq-hours"\n' > "$work/client-dev/inbox/golden.toml"
l4g=$(client_commit "test(inbox): a test file")
run_agent set-client "$l4g"
expect_eq "$(field outcome)" reconfigured "status with a test file"
cmp -s "$STATE/client/golden.toml" "$work/client-dev/inbox/golden.toml" || fail "golden.toml was not taken from the client"
grep -qx "DEMO_GOLDEN=$STATE/client/golden.toml" "$work/etc/demo.env" || fail "demo.env does not name the test file"
rm "$work/client-dev/inbox/golden.toml"
l4h=$(client_commit "test(inbox): drop the test file")
run_agent set-client "$l4h"
expect_eq "$(field outcome)" reconfigured "status without a test file"
[ -e "$STATE/client/golden.toml" ] && fail "a test file from an earlier commit was kept"
ln -s ../../etc/demo.settings "$work/client-dev/inbox/golden.toml"
l4i=$(client_commit "test(inbox): a test file that is a link")
run_agent set-client "$l4i"
expect_eq "$(field outcome)" reconfigured "status with a test file that is a link"
[ -e "$STATE/client/golden.toml" ] && fail "a test file that is a link was taken"
[[ "$out" == *"no test file: golden.toml is not a regular file"* ]] || fail "the agent does not say why it took no test file: $out"
rm "$work/client-dev/inbox/golden.toml"
l4j=$(client_commit "test(inbox): drop the link")
run_agent set-client "$l4j"
ok "a deploy takes golden.toml from the client's commit, takes none when it has none or it is a link, and goes on"

rm "$STATE/changelog.jsonl"
mkdir "$STATE/changelog.jsonl"
l5=$(log_client "feat(inbox): one more answer")
run_agent set-client "$l5"
expect_eq "$status" 0 "a change whose changelog cannot be written"
expect_eq "$(field outcome)" reconfigured "status when the changelog cannot be written"
[[ "$out" == *"the changelog could not be updated"* ]] || fail "the agent does not say the changelog failed: $out"
rmdir "$STATE/changelog.jsonl"
ok "a changelog that cannot be written is reported and leaves the deploy standing"

# --- the Parameter Store step, with a stand-in aws command ---------------------
mkdir -p "$work/bin"
cat > "$work/bin/aws" <<'AWS'
#!/usr/bin/env bash
# Stand-in for the AWS CLI: checks the call, answers from $TEST_SSM_RESPONSE.
echo "$*" > "$TEST_AWS_ARGS"
cat "$TEST_SSM_RESPONSE"
AWS
chmod +x "$work/bin/aws"
export TEST_AWS_ARGS=$work/aws-args TEST_SSM_RESPONSE=$work/ssm.json
cat > "$work/ssm.conf" <<'CONF'
AWS_REGION=eu-west-1
SECRET_PARAMETERS="GEMINI_API_KEY=/inbox-core/demo/gemini-api-key DEMO_TUNNEL_TOKEN=/inbox-core/demo/cloudflare-tunnel-token"
CONF
export INBOX_CORE_SSM_SECRETS_CONF=$work/ssm.conf

cat > "$work/ssm.json" <<'JSON'
{"Parameters": [
  {"Name": "/inbox-core/demo/gemini-api-key", "Value": "AIza'with$quote"},
  {"Name": "/inbox-core/demo/cloudflare-tunnel-token", "Value": "eyJtoken"}
], "InvalidParameters": []}
JSON
got=$(PATH="$work/bin:$PATH" "$fetch")
expect_eq "$got" "GEMINI_API_KEY='AIza'\"'\"'with\$quote'
DEMO_TUNNEL_TOKEN=eyJtoken" "fetched secrets"
(eval "$got"; [ "$GEMINI_API_KEY" = "AIza'with\$quote" ]) || fail "quoted value does not round-trip"
args=$(cat "$TEST_AWS_ARGS")
[[ "$args" == *"--region eu-west-1"* && "$args" == *"--with-decryption"* ]] || fail "aws call: $args"
[[ "$args" == *"/inbox-core/demo/gemini-api-key /inbox-core/demo/cloudflare-tunnel-token"* ]] || fail "aws names: $args"
ok "secrets are read from the named parameters in the configured region, shell-quoted"

cat > "$work/ssm.json" <<'JSON'
{"Parameters": [{"Name": "/inbox-core/demo/gemini-api-key", "Value": "k"}],
 "InvalidParameters": ["/inbox-core/demo/cloudflare-tunnel-token"]}
JSON
if out=$(PATH="$work/bin:$PATH" "$fetch" 2>&1); then fail "a missing parameter passed"; fi
[[ "$out" == *"missing parameters: /inbox-core/demo/cloudflare-tunnel-token"* ]] || fail "missing parameter message: $out"
[[ "$out" == *"GEMINI_API_KEY"* ]] && fail "printed a secret when failing"
ok "a missing parameter fails and prints no secret"

cat > "$work/ssm.json" <<'JSON'
{"Parameters": [
  {"Name": "/inbox-core/demo/gemini-api-key", "Value": "REPLACE_ME"},
  {"Name": "/inbox-core/demo/cloudflare-tunnel-token", "Value": "t"}
], "InvalidParameters": []}
JSON
if PATH="$work/bin:$PATH" "$fetch" >/dev/null 2>&1; then fail "a placeholder value passed"; fi
ok "a placeholder value fails"

# Optional parameters (the alert webhook): used when there, skipped when not.
cat > "$work/ssm.conf" <<'CONF'
AWS_REGION=eu-west-1
SECRET_PARAMETERS="DEMO_TUNNEL_TOKEN=/inbox-core/demo/cloudflare-tunnel-token"
OPTIONAL_PARAMETERS="DEMO_ALERT_URL=/inbox-core/demo/alert-url"
CONF
cat > "$work/ssm.json" <<'JSON'
{"Parameters": [
  {"Name": "/inbox-core/demo/cloudflare-tunnel-token", "Value": "t"},
  {"Name": "/inbox-core/demo/alert-url", "Value": "https://discord.com/api/webhooks/1/abc"}
], "InvalidParameters": []}
JSON
got=$(PATH="$work/bin:$PATH" "$fetch")
expect_eq "$got" "DEMO_TUNNEL_TOKEN=t
DEMO_ALERT_URL=https://discord.com/api/webhooks/1/abc" "fetched with an optional parameter"
[[ "$(cat "$TEST_AWS_ARGS")" == *"/inbox-core/demo/cloudflare-tunnel-token /inbox-core/demo/alert-url"* ]] \
  || fail "aws names: $(cat "$TEST_AWS_ARGS")"
for missing in \
  '"InvalidParameters": ["/inbox-core/demo/alert-url"]' \
  '"InvalidParameters": [], "X": 0' ; do
  if [[ "$missing" == *alert-url* ]]; then value=""; else value=', {"Name": "/inbox-core/demo/alert-url", "Value": "REPLACE_ME"}'; fi
  printf '{"Parameters": [{"Name": "/inbox-core/demo/cloudflare-tunnel-token", "Value": "t"}%s], %s}\n' "$value" "$missing" > "$work/ssm.json"
  got=$(PATH="$work/bin:$PATH" "$fetch" 2>/dev/null)
  expect_eq "$got" "DEMO_TUNNEL_TOKEN=t" "an optional parameter that is missing or a placeholder"
done
printf '{"Parameters": [], "InvalidParameters": ["/inbox-core/demo/cloudflare-tunnel-token", "/inbox-core/demo/alert-url"]}\n' > "$work/ssm.json"
if PATH="$work/bin:$PATH" "$fetch" >/dev/null 2>&1; then fail "a missing required parameter passed beside an optional one"; fi
ok "an optional parameter is used when it is there and skipped when not; a required one still fails"

# More than 10 names: GetParameters takes at most 10 a call, as this stand-in
# enforces, so the fetch asks in batches and merges the answers.
cat > "$work/bin/aws" <<'AWS'
#!/usr/bin/env bash
# Stand-in for the AWS CLI that answers from $TEST_SSM_STORE (name=value lines)
# like Parameter Store: unknown names are InvalidParameters, more than 10 fail.
echo x >> "$TEST_AWS_CALLS"
[ "$(wc -l < "$TEST_AWS_CALLS")" != "${TEST_AWS_FAIL_CALL:-0}" ] || { echo "throttled" >&2; exit 254; }
exec python3 -I -c '
import json, os, sys
args = sys.argv[1:]
start = args.index("--names") + 1
end = next((i for i in range(start, len(args)) if args[i].startswith("--")), len(args))
names = args[start:end]
if len(names) > 10:
    sys.exit("ValidationException: at most 10 names")
with open(os.environ["TEST_SSM_STORE"]) as f:
    store = dict(line.split("=", 1) for line in f.read().splitlines())
print(json.dumps({"Parameters": [{"Name": n, "Value": store[n]} for n in names if n in store],
                  "InvalidParameters": [n for n in names if n not in store]}))
' "$@"
AWS
export TEST_SSM_STORE=$work/ssm.store TEST_AWS_CALLS=$work/aws-calls
required="" optional="" store="" want=""
for i in $(seq 1 11); do
  required+=" KEY_$i=/p/$i"; store+="/p/$i=v$i"$'\n'; want+="KEY_$i=v$i"$'\n'
done
for i in 12 13; do optional+=" OPT_$i=/p/$i"; done
store+="/p/12=v12"$'\n'; want+="OPT_12=v12"
printf 'AWS_REGION=eu-west-1\nSECRET_PARAMETERS="%s"\nOPTIONAL_PARAMETERS="%s"\n' "$required" "$optional" > "$work/ssm.conf"
printf '%s' "$store" > "$TEST_SSM_STORE"
: > "$TEST_AWS_CALLS"
got=$(PATH="$work/bin:$PATH" "$fetch" 2>/dev/null)
expect_eq "$got" "$want" "secrets fetched across batches"
expect_eq "$(wc -l < "$TEST_AWS_CALLS")" 2 "calls for 13 names"
ok "more than 10 parameters are fetched in batches of 10"

sed -i '/^\/p\/11=/d' "$TEST_SSM_STORE"
: > "$TEST_AWS_CALLS"
if out=$(PATH="$work/bin:$PATH" "$fetch" 2>&1); then fail "a missing required parameter in the second batch passed"; fi
[[ "$out" == *"missing parameters: /p/11"* ]] || fail "missing parameter message: $out"
[[ "$out" == *"KEY_1="* ]] && fail "printed a secret when failing"
ok "a missing required parameter in a later batch still fails"

printf '%s' "$store" > "$TEST_SSM_STORE"
: > "$TEST_AWS_CALLS"
if out=$(TEST_AWS_FAIL_CALL=2 PATH="$work/bin:$PATH" "$fetch" 2>/dev/null); then fail "a failed batch passed"; fi
expect_eq "$out" "" "output when a batch fails"
ok "a failed batch fails the fetch and prints nothing"

# --- letting the console change the model on a host ---------------------------------
enable_settings=$src/deploy/gitops/enable-settings.sh
host=$work/settings-host
mkdir -p "$host/etc/inbox-core"
printf 'CHECKOUT_DIR=/opt/inbox-core\nSTATE_DIR=/var/lib/inbox-core-deploy\n' > "$host/etc/inbox-core/deploy.conf"
"$enable_settings" --root "$host" --settings-command /usr/local/libexec/inbox-core/ssm-settings >/dev/null
cmp -s "$host/usr/local/sbin/inbox-core-deploy" "$agent" || fail "enable-settings: the agent was not installed"
for unit in inbox-core-apply-settings.service inbox-core-apply-settings.timer; do
  cmp -s "$host/etc/systemd/system/$unit" "$src/deploy/gitops/systemd/$unit" || fail "$unit was not installed from this clone"
done
grep -qx 'ExecStart=/usr/local/libexec/inbox-core/ssm-settings serve' "$host/etc/systemd/system/inbox-core-settings.service" || fail "the broker unit's command"
grep -qx 'WantedBy=multi-user.target' "$host/etc/systemd/system/inbox-core-settings.service" || fail "the broker unit is not enabled at boot"
grep -qx 'ExecStart=/usr/local/sbin/inbox-core-deploy apply-settings' "$host/etc/systemd/system/inbox-core-apply-settings.service" || fail "the apply unit's command"
grep -qx 'OnUnitActiveSec=1min' "$host/etc/systemd/system/inbox-core-apply-settings.timer" || fail "the apply timer runs every minute"
expect_eq "$(grep -c '^SETTINGS_COMMAND=' "$host/etc/inbox-core/deploy.conf")" 1 "SETTINGS_COMMAND lines"
"$enable_settings" --root "$host" --settings-command /usr/local/bin/other >/dev/null
expect_eq "$(grep -c '^SETTINGS_COMMAND=' "$host/etc/inbox-core/deploy.conf")" 1 "SETTINGS_COMMAND lines after a second run"
grep -qx "SETTINGS_COMMAND='/usr/local/bin/other'" "$host/etc/inbox-core/deploy.conf" || fail "the second run's command"
grep -qx 'CHECKOUT_DIR=/opt/inbox-core' "$host/etc/inbox-core/deploy.conf" || fail "the rest of deploy.conf was changed"
for args in "" "--settings-command x'y" "--settings-command x --nope"; do
  # shellcheck disable=SC2086 # the arguments' words
  if "$enable_settings" --root "$host" $args >/dev/null 2>&1; then fail "enable-settings ${args} passed"; fi
done
if "$enable_settings" --root "$work/nohost" --settings-command x >/dev/null 2>&1; then fail "a host without deploy.conf passed"; fi
ok "enable-settings installs the broker and apply timer and sets SETTINGS_COMMAND once; it refuses a quoted command and an unprepared host"

echo "all ${passed} agent and secrets checks passed"
