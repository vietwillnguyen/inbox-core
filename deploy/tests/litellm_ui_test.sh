#!/usr/bin/env bash
# The LiteLLM dashboard switch (DEMO_LITELLM_UI): off by default; on, through
# the proxy, accepted only for a loopback-only local run and refused with the
# settings the AWS demo runs with; private, with those settings too, published
# on the host's loopback only and never through the proxy. The gateway keeps
# its metadata-only records in every mode. Runs `demo.sh settings`, which
# starts nothing, and `docker compose config`, which only renders the files.
#
#   ./deploy/tests/litellm_ui_test.sh
set -euo pipefail

here=$(cd "$(dirname "$0")/../demo" && pwd)
demo=$here/demo.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
passed=0
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { passed=$((passed + 1)); echo "ok   $*"; }

# A clean environment; settings from the file named, or none.
run() {
  local file=$1; shift
  env -i PATH="$PATH" HOME="$HOME" DEMO_ENV_FILE="$file" "$@" "$demo" settings 2>&1
}
says() {
  local what=$1 file=$2 expected=$3; shift 3
  local out
  out=$(run "$file" "$@") || fail "$what: refused: $out"
  grep -qxE "${expected%%:*}: +${expected#*: }" <<<"$out" || fail "$what: said: $out"
  ok "$what"
}
refuses() {
  local what=$1 file=$2 expected=$3; shift 3
  local out
  if out=$(run "$file" "$@"); then fail "$what: started: $out"; fi
  [[ "$out" == *"$expected"* ]] || fail "$what: said: $out"
  ok "$what"
}

none=/nonexistent/demo.env
says "off by default" "$none" "litellm ui: off"
says "on in a local run" "$none" "litellm ui: http://llm.demo.localhost:3930/ui" DEMO_LITELLM_UI=on
says "on in a second local copy" "$none" "litellm ui: http://llm.demo.localhost:3980/ui" \
  DEMO_LITELLM_UI=on DEMO_HTTP_BIND=127.0.0.1:3980 DEMO_HTTPS_BIND=127.0.0.1:3981
refuses "a value other than off, on or private" "$none" "DEMO_LITELLM_UI must be off, on (a local run) or private" \
  DEMO_LITELLM_UI=1
says "private in a local run" "$none" "litellm ui: private: http://127.0.0.1:4000/ui on this host's loopback only" \
  DEMO_LITELLM_UI=private
says "private on another port" "$none" "litellm ui: private: http://127.0.0.1:4100/ui on this host's loopback only" \
  DEMO_LITELLM_UI=private DEMO_LITELLM_UI_PORT=4100
for port in 80 1023 65536 04000 4k; do
  refuses "the port ${port}" "$none" "DEMO_LITELLM_UI_PORT must be a port number, 1024 to 65535" \
    DEMO_LITELLM_UI=private DEMO_LITELLM_UI_PORT="$port"
done

# The settings file deploy/aws writes on the instance (main.tf's demo_settings).
cat > "$work/aws.env" <<'ENV'
DEMO_ADMIN_EMAIL=owner@quillmoor.example
DEMO_BOT_HOST=demo-bot.example.com
DEMO_CHAT_HOST=demo-chat.example.com
DEMO_DAILY_BUDGET_USD=1.00
DEMO_DOMAIN=demo.example.com
DEMO_TUNNEL=on
DEMO_TUNNEL_TOKEN=dummy
ENV
says "the AWS settings start without it" "$work/aws.env" "litellm ui: off"
refuses "the AWS settings with it in the environment" "$work/aws.env" "never on a server or the AWS demo" \
  DEMO_LITELLM_UI=on
cp "$work/aws.env" "$work/aws-ui.env"
echo DEMO_LITELLM_UI=on >> "$work/aws-ui.env"
refuses "the AWS settings with it in the file" "$work/aws-ui.env" "cannot be used with DEMO_TUNNEL=on"
says "the AWS settings with private in the environment" "$work/aws.env" \
  "litellm ui: private: http://127.0.0.1:4000/ui on this host's loopback only" DEMO_LITELLM_UI=private
cp "$work/aws.env" "$work/aws-private.env"
echo DEMO_LITELLM_UI=private >> "$work/aws-private.env"
says "the AWS settings with private in the file" "$work/aws-private.env" \
  "litellm ui: private: http://127.0.0.1:4000/ui on this host's loopback only"
# A server with its own certificates.
printf 'DEMO_DOMAIN=demo.example.com\nDEMO_ACME_EMAIL=owner@example.com\nDEMO_LITELLM_UI=on\n' > "$work/tls.env"
refuses "a server with Let's Encrypt" "$work/tls.env" "cannot be used with DEMO_TLS=on"
refuses "a local run published beyond loopback" "$none" "DEMO_HTTP_BIND must be 127.0.0.1" \
  DEMO_LITELLM_UI=on DEMO_HTTP_BIND=0.0.0.0:3930
refuses "a local run with a public name" "$none" "DEMO_DOMAIN must be under localhost" \
  DEMO_LITELLM_UI=on DEMO_DOMAIN=demo.example.com

# What the gateway is started with: its database in every mode; with the
# dashboard, dashboard.yaml; on, a route through the proxy; private, the port on
# the host's loopback and no route. The spend watch never has the master key.
if command -v docker >/dev/null 2>&1; then
  # Copies of the compose files, beside the empty .local/ files they read.
  cp "$here/compose.yaml" "$here/compose.litellm-ui.yaml" "$here/compose.litellm-private.yaml" "$work/"
  mkdir -p "$work/.local"
  for name in chatwoot service reset tunnel; do : > "$work/.local/${name}.env"; done
  printf 'LITELLM_MASTER_KEY=sk-test\nDATABASE_URL=postgresql://test\n' > "$work/.local/litellm.env"
  printf 'DATABASE_URL=postgresql://test\nDEMO_ALERT_URL=\n' > "$work/.local/spend.env"
  # What demo.sh writes for a local run with the dashboard.
  cat > "$work/.local/bundle.env" <<'ENV'
DEMO_DOMAIN=demo.localhost
DEMO_TLS=off
DEMO_ACME_EMAIL=owner@example.com
DEMO_HTTP_BIND=127.0.0.1:3930
DEMO_HTTPS_BIND=127.0.0.1:3931
DEMO_RATE_MESSAGES_PER_MINUTE=6
DEMO_RATE_MESSAGES_BURST=5
DEMO_RATE_CONTACTS_PER_HOUR=30
DEMO_RATE_CONTACTS_BURST=10
DEMO_LITELLM_UI_HOST=llm.demo.localhost
ENV
  # And for private: no host for the proxy, and the port.
  sed -e 's/^DEMO_LITELLM_UI_HOST=.*/DEMO_LITELLM_UI_HOST=/' "$work/.local/bundle.env" > "$work/.local/private.env"
  echo DEMO_LITELLM_UI_PORT=4100 >> "$work/.local/private.env"
  render() {
    docker compose -p inboxcore-litellmuitest --project-directory "$work" -f "$work/compose.yaml" "$@" \
      --env-file "$work/.local/bundle.env" config --format json
  }
  config_default=$(render) || fail "compose.yaml does not render"
  config_ui=$(render -f "$work/compose.litellm-ui.yaml") || fail "compose.litellm-ui.yaml does not render"
  config_private=$(docker compose -p inboxcore-litellmuitest --project-directory "$work" -f "$work/compose.yaml" \
    -f "$work/compose.litellm-ui.yaml" -f "$work/compose.litellm-private.yaml" \
    --env-file "$work/.local/private.env" config --format json) || fail "compose.litellm-private.yaml does not render"
  python3 - "$config_default" "$config_ui" "$config_private" <<'PY' || fail "the gateway's compose settings"
import json, sys
default, ui, private = (json.loads(arg)["services"] for arg in sys.argv[1:])
assert "/etc/litellm/config.yaml" in default["litellm"]["command"], default["litellm"]["command"]
assert "DEMO_LITELLM_UI_HOST" not in default["proxy"]["environment"]
for config in (default, ui, private):
    # Its records in every mode: the database, and the reporter beside the cap.
    assert "postgres" in config["litellm"]["depends_on"], config["litellm"]
    assert config["litellm"]["environment"]["DATABASE_URL"] == "postgresql://test"
    targets = {v["target"] for v in config["litellm"]["volumes"]}
    assert {"/etc/litellm/routes", "/etc/litellm/spend_cap.py", "/etc/litellm/spend_report.py"} <= targets, targets
    watch = config["spend-watch"]
    assert watch["image"] == config["litellm"]["image"], watch["image"]
    assert watch["entrypoint"] == ["python", "/etc/litellm/spend_report.py", "watch"], watch
    assert "LITELLM_MASTER_KEY" not in watch["environment"], watch["environment"]
    assert watch["user"] == "65534:65534", watch
    assert "ports" not in watch
for config in (ui, private):
    assert "/etc/litellm/dashboard.yaml" in config["litellm"]["command"], config["litellm"]["command"]
assert ui["proxy"]["environment"]["DEMO_LITELLM_UI_HOST"] == "llm.demo.localhost"
assert ui["litellm"]["environment"]["LITELLM_MASTER_KEY"] == "sk-test"
# Only private publishes the gateway, on the loopback address alone.
assert "ports" not in default["litellm"] and "ports" not in ui["litellm"]
(port,) = private["litellm"]["ports"]
assert (port["host_ip"], port["published"], port["target"]) == ("127.0.0.1", "4100", 4000), port
assert private["proxy"]["environment"]["DEMO_LITELLM_UI_HOST"] == "", private["proxy"]["environment"]
PY
  ok "the gateway keeps its records in every mode; private publishes it on loopback only, with no route"
else
  echo "skip the compose check: no docker"
fi

# The settings the gateway runs with on the dashboard: dashboard.yaml's
# includes merged as LiteLLM merges them (each included file in order, nested
# includes first, lists extended, every other top-level key replaced whole),
# with the routes file demo.sh writes for the stand-in. The rows are metadata
# only, the master key is kept, the text stays out of LiteLLM's logs, and the
# routes and the daily cap are config.yaml's.
python3 -I "$here/litellm/routes.py" stand-in > "$work/assistant.yaml"
python3 -I "$here/litellm/routes.py" embedding stand-in > "$work/embedding.yaml"
python3 - "$here/litellm/dashboard.yaml" "$work/assistant.yaml" "$work/embedding.yaml" <<'PY' || fail "the dashboard's merged settings"
import os, sys, yaml
main, routes, embedding = sys.argv[1:4]
def load(path):
    with open(path) as f:
        config = yaml.safe_load(f)
    for name in config.pop("include", []):
        included = load({"routes/assistant.yaml": routes, "routes/embedding.yaml": embedding}.get(name) or os.path.join(os.path.dirname(path), name))
        for key, value in included.items():
            if isinstance(value, list) and isinstance(config.get(key), list):
                config[key] = config[key] + value
            else:
                config[key] = value
    return config
merged = load(main)
general, settings = merged["general_settings"], merged["litellm_settings"]
assert general["store_prompts_in_spend_logs"] is False, general
assert general["master_key"] == "os.environ/LITELLM_MASTER_KEY", general
assert general["database_url"] == "os.environ/DATABASE_URL", general
assert general["store_model_in_db"] is True, general
assert general["disable_spend_logs"] is False, general
assert general["disable_error_logs"] is False, general
assert general["maximum_spend_logs_retention_period"] == "90d", general
assert settings["turn_off_message_logging"] is True, settings
assert settings["callbacks"] == ["spend_cap.cap"], settings
assert [(m["model_name"], m["litellm_params"]["order"]) for m in merged["model_list"]] == [("assistant", 10)]
PY
ok "the dashboard keeps prompts and replies out, and serves the routes and cap of config.yaml"

# Without the dashboard: the same records, with the same settings.
python3 - "$here/litellm/config.yaml" "$here/litellm/dashboard-settings.yaml" <<'PY' || fail "the records' settings"
import sys, yaml
config, dashboard = (yaml.safe_load(open(path)) for path in sys.argv[1:])
general = config["general_settings"]
assert general["database_url"] == "os.environ/DATABASE_URL", general
assert general["disable_spend_logs"] is False, general
assert general["store_prompts_in_spend_logs"] is False, general
assert general["disable_error_logs"] is False, general
assert general["maximum_spend_logs_retention_period"] == "90d", general
assert "store_model_in_db" not in general, general
# The dashboard's section repeats config.yaml's, and adds only the models kept in its database.
extra = {k: v for k, v in dashboard["general_settings"].items() if general.get(k) != v}
assert extra == {"store_model_in_db": True}, extra
assert set(general) <= set(dashboard["general_settings"]), general
PY
ok "the gateway keeps metadata-only records for 90 days, with or without the dashboard"

echo "all ${passed} checks passed"
