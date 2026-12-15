#!/usr/bin/env bash
# The demo's secrets from AWS Systems Manager Parameter Store, printed as
# KEY='value' lines for the deploy agent (its SECRETS_COMMAND). This is the only
# AWS-specific step on the host. It runs as root on the instance and uses the
# instance role, which may read these parameters and nothing else.
#
# Configuration: /etc/inbox-core/ssm-secrets.conf (written by the instance's
# user data; INBOX_CORE_SSM_SECRETS_CONF overrides), a shell file with
#
#   AWS_REGION=ap-southeast-2
#   SECRET_PARAMETERS="DEMO_MODELS=/inbox-core/demo/models DEMO_TUNNEL_TOKEN=/inbox-core/demo/cloudflare-tunnel-token"
#   OPTIONAL_PARAMETERS="DEMO_ALERT_URL=/inbox-core/demo/alert-url GEMINI_API_KEY=/inbox-core/demo/gemini-api-key OPENROUTER_API_KEY=/inbox-core/demo/openrouter-api-key"
#
# It fails, printing nothing, if any of SECRET_PARAMETERS is missing or empty,
# so a deploy never starts with half its secrets. One of OPTIONAL_PARAMETERS
# that is missing, empty or still REPLACE_ME is left out instead, with a note
# on stderr: the deploy goes ahead without it.
set -euo pipefail

CONF=${INBOX_CORE_SSM_SECRETS_CONF:-/etc/inbox-core/ssm-secrets.conf}
[ -f "$CONF" ] || { echo "fetch-ssm-secrets: no configuration at $CONF" >&2; exit 2; }
# shellcheck source=/dev/null
. "$CONF"
: "${AWS_REGION:?set AWS_REGION in $CONF}"
: "${SECRET_PARAMETERS:?set SECRET_PARAMETERS in $CONF}"

OPTIONAL_PARAMETERS=${OPTIONAL_PARAMETERS:-}
read -r -a pairs <<< "$SECRET_PARAMETERS"
read -r -a optional <<< "$OPTIONAL_PARAMETERS"
names=()
for pair in "${pairs[@]}" "${optional[@]}"; do names+=("${pair#*=}"); done

# GetParameters takes at most 10 names a call, so ask in batches; any batch
# failing fails the fetch before anything is printed. The values travel on a
# pipe, never on a command line other processes can read.
responses=()
for ((i = 0; i < ${#names[@]}; i += 10)); do
  responses+=("$(aws ssm get-parameters --region "$AWS_REGION" --with-decryption \
    --names "${names[@]:i:10}" --output json)")
done
(IFS=,; printf '[%s]' "${responses[*]}") | python3 -I -c '
import json, re, shlex, sys

batches = json.load(sys.stdin)
response = {
    "Parameters": [p for batch in batches for p in batch.get("Parameters") or []],
    "InvalidParameters": [n for batch in batches for n in batch.get("InvalidParameters") or []],
}
# Required pairs, then "--optional", then optional ones.
args = sys.argv[1:]
cut = args.index("--optional")
required = [pair.split("=", 1) for pair in args[:cut]]
optional = [pair.split("=", 1) for pair in args[cut + 1 :]]
optional_names = {name for _, name in optional}
invalid = [name for name in response.get("InvalidParameters") or [] if name not in optional_names]
if invalid:
    sys.exit("fetch-ssm-secrets: missing parameters: " + " ".join(invalid))
values = {p["Name"]: p["Value"] for p in response.get("Parameters", [])}
lines = []
for (key, name), needed in [(pair, True) for pair in required] + [(pair, False) for pair in optional]:
    if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key):
        sys.exit(f"fetch-ssm-secrets: {key!r} is not a variable name")
    value = values.get(name, "")
    if not value.strip() or value.startswith("REPLACE_ME"):
        if needed:
            sys.exit(f"fetch-ssm-secrets: {name} is empty or still a placeholder")
        print(f"fetch-ssm-secrets: {name} is not set; going on without {key}", file=sys.stderr)
        continue
    if "\n" in value:
        sys.exit(f"fetch-ssm-secrets: {name} holds more than one line")
    lines.append(f"{key}={shlex.quote(value)}")
print("\n".join(lines))
' "${pairs[@]}" --optional "${optional[@]}"
