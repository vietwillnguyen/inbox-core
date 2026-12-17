#!/usr/bin/env bash
# The SMTP settings demo.sh gives Chatwoot, for its password reset, invitation
# and notification emails (docs/demo.md, "Email from Chatwoot").
#
# Without DEMO_SMTP_PASSWORD Chatwoot gets no SMTP settings at all, as before
# mail existed. With it, Chatwoot's rails and sidekiq get Resend's server, its
# user name, the password and the sender, from an env file only they read and
# only the owner can read; a setting can replace each default. A password that
# cannot be written safely turns mail off with a warning rather than stopping
# the deploy, and the password never reaches demo.sh's output.
#
# demo.sh runs from a copy in a temporary directory, with a docker shim that
# stops it at its first compose up, build or one-off run: the env file is
# written before any of those. Starts no container; `docker compose config`
# reads the compose file the way up would.
#
#   ./deploy/tests/demo_mail_test.sh
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
passed=0
out=
ok() { passed=$((passed + 1)); echo "ok   $*"; }
fail() { echo "FAIL: $*" >&2; printf '%s\n' "$out" | tail -n 30 >&2; exit 1; }

mkdir -p "$work/deploy" "$work/src/inbox_core/examples/tool_library" "$work/bin"
cp -R "$root/deploy/demo" "$root/deploy/chatwoot" "$work/deploy/"
rm -rf "$work/deploy/demo/.local" "$work/deploy/demo/.env" "$work/deploy/chatwoot/.local"
cp "$root/src/inbox_core/examples/tool_library/client.toml" "$work/src/inbox_core/examples/tool_library/"

real_docker=$(command -v docker || echo false)
cat > "$work/bin/docker" <<SHIM
#!/usr/bin/env bash
for arg in "\$@"; do
  case "\$arg" in up|build|run) echo "STOPPED BY THE TEST at: docker \$*"; exit 3 ;; esac
done
exec "$real_docker" "\$@"
SHIM
chmod +x "$work/bin/docker"

demo="$work/deploy/demo"
mail="$demo/.local/mail.env"
project=inboxcore-mailtest-demo
password='re_test_not_a_real_key_0123456789'

up() {
  out=$(cd "$demo" && env -u DEMO_SMTP_PASSWORD -u DEMO_SMTP_ADDRESS -u DEMO_SMTP_PORT \
    -u DEMO_SMTP_USERNAME -u DEMO_MAIL_SENDER \
    PATH="$work/bin:$PATH" DEMO_MAX_STACKS=0 DEMO_PROJECT="$project" "$@" ./demo.sh up 2>&1 || true)
  [[ "$out" == *"STOPPED BY THE TEST"* ]] || fail "up did not reach Chatwoot's containers"
}

# The environment compose gives service $1, as KEY=value lines.
service_env() {
  # The files up writes after Chatwoot is up, which compose needs to read the rest.
  touch "$demo/.local/service.env" "$demo/.local/reset.env"
  (cd "$demo" && docker compose -p "$project" -f compose.yaml --env-file .local/bundle.env config --format json) |
    python3 -I -c 'import json, sys
env = json.load(sys.stdin)["services"][sys.argv[1]].get("environment") or {}
for key, value in sorted(env.items()):
    print(f"{key}={value}")' "$1"
}

up
[ -f "$mail" ] || fail "up wrote no $mail"
if grep -q . "$mail"; then fail "without DEMO_SMTP_PASSWORD, $mail is not empty: $(cat "$mail")"; fi
env_now=$(service_env rails)
grep -q '^SECRET_KEY_BASE=' <<<"$env_now" || fail "compose gave rails none of Chatwoot's settings"
if grep -q '^SMTP_' <<<"$env_now"; then fail "without a password, rails got SMTP settings"; fi
[[ "$out" == *"email from Chatwoot is off"* ]] || fail "up did not say that email is off"
ok "without DEMO_SMTP_PASSWORD, Chatwoot gets no SMTP settings"

up DEMO_SMTP_PASSWORD="$password"
[ "$(stat -c %a "$mail")" = 600 ] || fail "$mail is readable by others"
expected="SMTP_ADDRESS='smtp.resend.com'
SMTP_PORT='587'
SMTP_USERNAME='resend'
SMTP_PASSWORD='${password}'
MAILER_SENDER_EMAIL='inbox-core <no-reply@vnlabs.dev>'"
[ "$(cat "$mail")" = "$expected" ] || fail "$mail is not Resend's settings: $(cat "$mail")"
[[ "$out" != *"$password"* ]] || fail "up printed the password"
[[ "$out" == *"email from Chatwoot through smtp.resend.com:587 as inbox-core <no-reply@vnlabs.dev>"* ]] ||
  fail "up did not say where email goes"
ok "with DEMO_SMTP_PASSWORD, the env file has Resend's server, user name, password and sender, mode 600"

for service in rails sidekiq; do
  env_now=$(service_env "$service")
  grep -qx 'SMTP_ADDRESS=smtp.resend.com' <<<"$env_now" || fail "$service did not get SMTP_ADDRESS"
  grep -qx "SMTP_PASSWORD=${password}" <<<"$env_now" || fail "$service did not get SMTP_PASSWORD"
  grep -qx 'MAILER_SENDER_EMAIL=inbox-core <no-reply@vnlabs.dev>' <<<"$env_now" ||
    fail "$service did not get MAILER_SENDER_EMAIL"
done
for service in postgres redis; do
  env_now=$(service_env "$service")
  if grep -q '^SMTP_' <<<"$env_now"; then fail "$service got the SMTP settings"; fi
done
ok "rails and sidekiq get them; postgres and redis do not"

up DEMO_SMTP_PASSWORD="$password" DEMO_SMTP_ADDRESS=smtp.example.com DEMO_SMTP_PORT=465 \
  DEMO_SMTP_USERNAME=someone DEMO_MAIL_SENDER='Shop <hello@example.com>'
expected="SMTP_ADDRESS='smtp.example.com'
SMTP_PORT='465'
SMTP_USERNAME='someone'
SMTP_PASSWORD='${password}'
MAILER_SENDER_EMAIL='Shop <hello@example.com>'
SMTP_TLS='true'
SMTP_ENABLE_STARTTLS_AUTO='false'"
[ "$(cat "$mail")" = "$expected" ] || fail "the settings did not replace the defaults: $(cat "$mail")"
ok "each setting replaces its default, and port 465 speaks TLS from the start"

up DEMO_SMTP_PASSWORD="it's-quoted"
if grep -q . "$mail"; then fail "a password with a quote was written: $(cat "$mail")"; fi
[[ "$out" == *"email from Chatwoot is off"* ]] || fail "up did not say that email is off"
[[ "$out" != *"it's-quoted"* ]] || fail "up printed the password"
ok "a password with a quote turns email off, with a warning that does not print it"

up DEMO_SMTP_PASSWORD="$password" DEMO_SMTP_PORT=smtp
if grep -q . "$mail"; then fail "a port that is not a number was written: $(cat "$mail")"; fi
ok "a port that is not a number turns email off"

up
if grep -q . "$mail"; then fail "taking the password away left settings behind: $(cat "$mail")"; fi
ok "taking the password away turns email off again"

echo "$passed checks passed"
