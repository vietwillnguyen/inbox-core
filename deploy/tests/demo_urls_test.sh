#!/usr/bin/env bash
# What `demo.sh urls` (and the end of `up`) prints: every address and command
# for the configuration it is given, with that configuration's ports and
# project, and never a secret. Runs a copy of demo.sh in a scratch directory,
# so its .local/ is the test's own; starts nothing and needs no Docker.
#
#   ./deploy/tests/demo_urls_test.sh
set -euo pipefail

here=$(cd "$(dirname "$0")/../demo" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/repo/deploy/demo"
cp "$here/demo.sh" "$here/client_info.py" "$work/repo/deploy/demo/"
demo=$work/repo/deploy/demo/demo.sh
local_dir=$work/repo/deploy/demo/.local
passed=0
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { passed=$((passed + 1)); echo "ok   $*"; }

# A clean environment; settings from the file named, or none.
urls() {
  local file=$1; shift
  env -i PATH="$PATH" HOME="$HOME" DEMO_ENV_FILE="$file" "$@" "$demo" urls 2>&1
}
says() {
  local what=$1 out=$2 expected=$3
  grep -qxF -- "$expected" <<<"$out" || fail "${what}: no line '${expected}' in:
${out}"
  ok "$what"
}
lacks() {
  local what=$1 out=$2 unexpected=$3
  if grep -qF -- "$unexpected" <<<"$out"; then fail "${what}: said '${unexpected}' in:
${out}"; fi
  ok "$what"
}

none=/nonexistent/demo.env
out=$(urls "$none")
says "the visitor page" "$out" "  Visitor page       http://demo.localhost:3930"
says "the owner dashboard" "$out" "  Owner dashboard    http://chat.demo.localhost:3930"
says "where the sign-in is kept" "$out" \
  "  Dashboard sign-in  ${local_dir}/people.env (CHATWOOT_ADMIN_EMAIL and CHATWOOT_ADMIN_PASSWORD)"
says "what to run when the sign-in is refused" "$out" \
  "  Sign-in refused    DEMO_ENV_FILE=${none} ./deploy/demo/demo.sh signin"
says "the draft tab" "$out" "  Draft tab          http://bot.demo.localhost:3930/tab (opens inside a conversation in the dashboard)"
says "no reports before the seed" "$out" "  Reports            in the owner dashboard, once up has seeded it"
says "the counters" "$out" "  Counters           DEMO_ENV_FILE=${none} ./deploy/demo/demo.sh metrics"
says "the model spend" "$out" "  Model spend        DEMO_ENV_FILE=${none} ./deploy/demo/demo.sh spend"
says "the audit records" "$out" \
  "  Audit records      DEMO_ENV_FILE=${none} ./deploy/demo/demo.sh audit"
says "run from the repository's root" "$out" "From ${work}/repo:"
says "no console sources for a sync over plain HTTP" "$out" \
  "  Knowledge sync     reads the client file's sources: the console's list is offered to a sync only at an https address"
lacks "no LiteLLM dashboard unless asked for" "$out" "LiteLLM"
lacks "no trace page without the viewer" "$out" "trace page"

# A second copy on other ports: its own ports, and its project on every command.
out=$(urls "$none" DEMO_PROJECT=second DEMO_HTTP_BIND=127.0.0.1:3990 DEMO_HTTPS_BIND=127.0.0.1:3991 DEMO_LITELLM_UI=on)
says "the project's name" "$out" "The second demo:"
says "the bound port" "$out" "  Visitor page       http://demo.localhost:3990"
says "the project on each command" "$out" \
  "  Smoke test         DEMO_ENV_FILE=${none} DEMO_PROJECT=second DEMO_HTTP_BIND=127.0.0.1:3990 DEMO_HTTPS_BIND=127.0.0.1:3991 DEMO_LITELLM_UI=on ./deploy/demo/demo.sh smoke"
says "the LiteLLM dashboard when on" "$out" \
  "  LiteLLM dashboard  http://llm.demo.localhost:3990/ui (user admin, password LITELLM_MASTER_KEY in ${local_dir}/secrets.env)"
# The product's name and logo, which the seed applies on every run: carried on
# each command, the logo from where demo.sh was run, and an empty one too.
out=$(cd "$work" && urls "$none" DEMO_PRODUCT_NAME="Help desk" DEMO_PRODUCT_LOGO=elsewhere/product.png)
says "the product's name and logo on each command" "$out" \
  "  Smoke test         DEMO_ENV_FILE=${none} DEMO_PRODUCT_NAME=Help\\ desk DEMO_PRODUCT_LOGO=${work}/elsewhere/product.png ./deploy/demo/demo.sh smoke"
out=$(urls "$none" DEMO_PRODUCT_LOGO=)
says "an empty product logo on each command" "$out" \
  "  Smoke test         DEMO_ENV_FILE=${none} DEMO_PRODUCT_LOGO='' ./deploy/demo/demo.sh smoke"
out=$(urls "$none" DEMO_LITELLM_UI=private DEMO_LITELLM_UI_PORT=4100)
says "the LiteLLM dashboard when private" "$out" \
  "  LiteLLM dashboard  http://127.0.0.1:4100/ui on this host only, through a private tunnel (user admin, password LITELLM_MASTER_KEY in ${local_dir}/secrets.env)"

# The report links name the account the last up of this project seeded.
mkdir -p "$local_dir"
printf 'DEMO_PROJECT=second\n' > "$local_dir/bundle.env"
printf 'CHATWOOT_ACCOUNT_ID=7\nCHATWOOT_ADMIN_TOKEN=secret-admin-token\n' > "$local_dir/tokens.env"
printf 'CHATWOOT_ADMIN_PASSWORD=secret-password\n' > "$local_dir/people.env"
printf 'LITELLM_MASTER_KEY=sk-secret-master\nINBOX_CORE_SYNC_READ_KEY=secret-sync-read-key\n' > "$local_dir/secrets.env"
out=$(urls "$none" DEMO_PROJECT=second DEMO_LITELLM_UI=on)
says "the seeded account's reports" "$out" \
  "  Reports            http://chat.demo.localhost:3930/app/accounts/7/reports/overview (signed in)"
says "the bot's reports" "$out" \
  "  Bot reports        http://chat.demo.localhost:3930/app/accounts/7/reports/bot (signed in)"
for secret in secret-password secret-admin-token sk-secret-master secret-sync-read-key; do
  lacks "never the secret ${secret}" "$out" "$secret"
done
out=$(urls "$none" DEMO_PROJECT=other)
says "not another project's account" "$out" "  Reports            in the owner dashboard, once up has seeded it"

# The trace viewer's commands, in a checkout that has it.
mkdir -p "$work/repo/src/inbox_core/evals"
: > "$work/repo/src/inbox_core/evals/trace.py"
out=$(urls "$none")
says "the audit records for the live trace page" "$out" \
  "  Live trace page    DEMO_ENV_FILE=${none} ./deploy/demo/demo.sh audit > audit.jsonl"
says "the live trace page" "$out" \
  "                     uv run python -m inbox_core.evals view audit.jsonl --knowledge ${work}/repo/deploy/demo/client/knowledge.md --out live.html"
says "the eval trace page" "$out" \
  "  Eval trace page    uv run python -m inbox_core.evals view triage.jsonl grounded.jsonl --out traces.html (files from evals --records)"

# The settings file deploy/aws writes on the instance: the public host names.
cat > "$work/aws.env" <<'ENV'
DEMO_ADMIN_EMAIL=owner@quillmoor.example
DEMO_BOT_HOST=inbox-core-bot.vnlabs.dev
DEMO_CHAT_HOST=inbox-core-chat.vnlabs.dev
DEMO_DAILY_BUDGET_USD=1.00
DEMO_DOMAIN=inbox-core.vnlabs.dev
DEMO_MODEL=stand-in
DEMO_TUNNEL=on
DEMO_TUNNEL_TOKEN=dummy-tunnel-token
ENV
out=$(urls "$work/aws.env")
says "the AWS visitor page" "$out" "  Visitor page       https://inbox-core.vnlabs.dev"
says "the AWS dashboard" "$out" "  Owner dashboard    https://inbox-core-chat.vnlabs.dev"
says "the AWS draft tab" "$out" "  Draft tab          https://inbox-core-bot.vnlabs.dev/tab (opens inside a conversation in the dashboard)"
says "the repository's sources address for the knowledge sync" "$out" \
  "  Knowledge sync     in the client's repository, the variable KNOWLEDGE_SYNC_SOURCES_URL=https://inbox-core-bot.vnlabs.dev/tab/sync/knowledge-sources"
says "where the sync's read key is kept" "$out" \
  "                     and the secret KNOWLEDGE_SYNC_READ_KEY, the value of INBOX_CORE_SYNC_READ_KEY in ${local_dir}/secrets.env"
lacks "never the sync's read key" "$out" "secret-sync-read-key"
lacks "never the tunnel token" "$out" "dummy-tunnel-token"

echo "passed: ${passed}"
