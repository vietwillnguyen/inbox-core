#!/usr/bin/env bash
# demo.sh's DEMO_CLIENT_DIR and DEMO_KNOWLEDGE: which other clients it starts
# with and which it refuses, and where it finds their files. Runs `demo.sh
# settings`, which reads the settings and starts nothing: no Docker, no network.
#
#   ./deploy/tests/demo_client_test.sh
set -euo pipefail

demo=$(cd "$(dirname "$0")/../demo" && pwd)/demo.sh
passed=0
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { passed=$((passed + 1)); echo "ok   $*"; }

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/other" "$work/no-knowledge" "$work/no-config" "$work/bad-toml" "$work/no-name" "$work/elsewhere"
cat > "$work/other/client.toml" <<'TOML'
[organisation]
name = "Made-up Club"
summary = "a made-up club"

[[triage.categories]]
name = "faq"
auto_answer = true
TOML
printf '## Opening hours\nAlways.\n' > "$work/other/knowledge.md"
cp "$work/other/client.toml" "$work/no-knowledge/client.toml"
cp "$work/other/knowledge.md" "$work/no-config/knowledge.md"
printf '[organisation\n' > "$work/bad-toml/client.toml"
cp "$work/other/knowledge.md" "$work/bad-toml/knowledge.md"
printf '[organisation]\nsummary = "nameless"\n[[triage.categories]]\nname = "faq"\n' > "$work/no-name/client.toml"
cp "$work/other/knowledge.md" "$work/no-name/knowledge.md"
cp "$work/other/knowledge.md" "$work/elsewhere/built.md"
: > "$work/elsewhere/empty.md"

# A clean environment with no settings file, run from $work so relative paths
# are resolved from there, as from the directory a person runs demo.sh in.
run() { (cd "$work" && env -i PATH="$PATH" HOME="$HOME" DEMO_ENV_FILE=/nonexistent/demo.env "$@" "$demo" settings 2>&1); }

says() {
  local what=$1 expected=$2; shift 2
  local out
  out=$(run "$@") || fail "$what: refused: $out"
  grep -qxE "${expected%%:*}: +${expected#*: }" <<<"$out" || fail "$what: said: $out"
  ok "$what"
}
refuses() {
  local what=$1 expected=$2; shift 2
  local out
  if out=$(run "$@"); then fail "$what: started: $out"; fi
  [[ "$out" == *"$expected"* ]] || fail "$what: said: $out"
  ok "$what"
}

says "the bundled shop by default" "client: the bundled shop, deploy/demo/client/client.toml"
says "a relative client directory, from where demo.sh is run" "client: $work/other/client.toml" \
  DEMO_CLIENT_DIR=other
says "its knowledge.md by default" "knowledge: $work/other/knowledge.md" DEMO_CLIENT_DIR=other/
says "an absolute client directory" "client: $work/other/client.toml" DEMO_CLIENT_DIR="$work/other"
says "a knowledge file elsewhere" "knowledge: $work/elsewhere/built.md" \
  DEMO_CLIENT_DIR=no-knowledge DEMO_KNOWLEDGE=elsewhere/built.md
refuses "a client directory that is not there" "no directory at $work/missing" DEMO_CLIENT_DIR=missing
refuses "a client directory without client.toml" "no client.toml in $work/no-config" \
  DEMO_CLIENT_DIR=no-config
refuses "a client directory without knowledge.md" "no knowledge file at $work/no-knowledge/knowledge.md" \
  DEMO_CLIENT_DIR=no-knowledge
refuses "an empty knowledge file" "is empty" DEMO_CLIENT_DIR=other DEMO_KNOWLEDGE=elsewhere/empty.md
refuses "a client.toml that is not TOML" "is not valid TOML" DEMO_CLIENT_DIR=bad-toml
refuses "a client.toml without the organisation's name" "has no [organisation] name" \
  DEMO_CLIENT_DIR=no-name
refuses "DEMO_KNOWLEDGE without DEMO_CLIENT_DIR" "DEMO_KNOWLEDGE needs DEMO_CLIENT_DIR" \
  DEMO_KNOWLEDGE=elsewhere/built.md
# The inbox's hours: the shop's own; another client's open every day all day,
# so the widget never says "We will be back as soon as possible" to a visitor
# the assistant can answer.
says "the shop keeps its hours" \
  'hours: tue-fri 08:00-18:00, sat 09:00-16:00 \(Europe/London\)'
says "another client is open every day all day" 'hours: sun-sat all-day \(UTC\)' \
  DEMO_CLIENT_DIR=other
# A dedicated agent for reading the conversation so far, only for a client
# whose [history] reads it.
mkdir -p "$work/history" && cp "$work/other/knowledge.md" "$work/history/"
{ printf '[history]\nturns = 6\n\n'; cat "$work/other/client.toml"; } > "$work/history/client.toml"
mkdir -p "$work/suggest" && cp "$work/other/knowledge.md" "$work/suggest/"
{ printf '[suggestions]\nenabled = true\n\n'; cat "$work/other/client.toml"; } > "$work/suggest/client.toml"
mkdir -p "$work/suggest-off" && cp "$work/other/knowledge.md" "$work/suggest-off/"
{ printf '[suggestions]\nenabled = false\n\n'; cat "$work/other/client.toml"; } > "$work/suggest-off/client.toml"
reader_line="reader: a dedicated agent's token, which the seed makes \\(history, suggested answers\\)"
says "the shop needs no reader" "reader: off"
says "a client without [history] or [suggestions] needs none" "reader: off" DEMO_CLIENT_DIR=other
says "a client that reads history gets a dedicated reader" "$reader_line" DEMO_CLIENT_DIR=history
says "a client that writes suggestions gets a dedicated reader" "$reader_line" DEMO_CLIENT_DIR=suggest
says "a client with suggestions off gets no reader" "reader: off" DEMO_CLIENT_DIR=suggest-off
mkdir -p "$work/with space" && cp "$work/other/"* "$work/with space/"
says "a path with a space in it" "client: $work/with space/client.toml" DEMO_CLIENT_DIR="with space"

# A page.toml beside client.toml is checked like the configuration.
mkdir -p "$work/bad-look"
cp "$work/other/"* "$work/bad-look/"
cat > "$work/bad-look/page.toml" <<'TOML'
[page]
eyebrow = "Choose love"
website = "https://example.org"

[page.colors]
background = "#fffdf7"
surface = "#f8f1dc"
text = "#3b4736"
muted = "#c0c0c0"
line = "#e3d8bb"
brand = "#4f6a3d"
on_brand = "#fffdf7"
accent = "#e4b158"
on_accent = "#3b4736"
TOML
refuses "a page.toml with unreadable colours" "muted on background has a contrast of" \
  DEMO_CLIENT_DIR=bad-look

# The client's logo, which the widget shows: none for the bundled shop, the
# one page.toml names, or DEMO_LOGO instead (the deploy agent's), from where
# demo.sh is run.
mkdir -p "$work/logo-look"
cp "$work/other/"* "$work/logo-look/"
sed -e 's/^muted = .*/muted = "#5e6a57"/' -e 's|^website = .*|&\nlogo = "../static/club-logo.png"|' \
  "$work/bad-look/page.toml" > "$work/logo-look/page.toml"
says "the bundled shop has no logo" "logo: none"
says "the logo page.toml names, beside it" "logo: $work/logo-look/../static/club-logo.png" \
  DEMO_CLIENT_DIR=logo-look
says "DEMO_LOGO instead, from where demo.sh is run" "logo: $work/elsewhere/fetched" \
  DEMO_CLIENT_DIR=logo-look DEMO_LOGO=elsewhere/fetched
says "DEMO_LOGO for the bundled shop" "logo: $work/elsewhere/fetched" DEMO_LOGO=elsewhere/fetched
# The client's test file, which the service imports at start: named by the deploy
# agent (DEMO_GOLDEN), used when it is there, and none otherwise.
printf '[[cases]]\nid = "faq-hours"\n' > "$work/elsewhere/golden.toml"
says "no test file by default" "test file: none" DEMO_CLIENT_DIR=other
says "a test file the client has, from where demo.sh is run" "test file: $work/elsewhere/golden.toml" \
  DEMO_CLIENT_DIR=other DEMO_GOLDEN=elsewhere/golden.toml
says "a test file the commit did not have" "test file: none" \
  DEMO_CLIENT_DIR=other DEMO_GOLDEN=elsewhere/absent.toml
refuses "a test file for the bundled shop" "DEMO_GOLDEN needs DEMO_CLIENT_DIR" DEMO_GOLDEN=elsewhere/golden.toml
# The product's name and logo the owner's dashboard shows: inbox-core's mark,
# another from where demo.sh is run, or Chatwoot's own with an empty one.
says "the dashboard shows inbox-core's mark" \
  "dashboard: inbox-core, $(cd "$(dirname "$0")/../demo" && pwd)/brand/inbox-core.png"
says "another product name and logo" "dashboard: Helpdesk, $work/elsewhere/product.png" \
  DEMO_PRODUCT_NAME=Helpdesk DEMO_PRODUCT_LOGO=elsewhere/product.png
says "an empty product logo shows Chatwoot's own" "dashboard: Chatwoot's own name and logo" DEMO_PRODUCT_LOGO=

# `up` in a project that is running for another client: refused before it
# writes .local/ or touches a container. A copy of deploy/demo runs against a
# stand-in docker that answers only the two questions the check asks (is the
# project's postgres running, and which Chatwoot accounts it holds) and
# records anything else it is asked, which would mean up went on.
copy="$work/copy/demo"
mkdir -p "$copy" "$work/bin"
cp -R "$(dirname "$demo")/." "$copy" && rm -rf "$copy/.local"
cat > "$work/bin/docker" <<'SH'
#!/usr/bin/env bash
case "$1" in
  ps) [ -z "${FAKE_ACCOUNTS+x}" ] || echo fake-postgres ;;
  exec) printf '%s\n' "$FAKE_ACCOUNTS" ;;
  *) echo "docker $*" >> "$FAKE_CALLS"; exit 1 ;;
esac
SH
chmod +x "$work/bin/docker"
up() {
  rm -rf "$copy/.local"; : > "$work/calls"
  (cd "$work" && env -i PATH="$work/bin:$PATH" HOME="$HOME" DEMO_ENV_FILE=/nonexistent/demo.env \
    FAKE_CALLS="$work/calls" "$@" "$copy/demo.sh" up 2>&1)
}
switch_refused() {
  local what=$1 running=$2 wanted=$3; shift 3
  local out
  if out=$(up FAKE_ACCOUNTS="$running" "$@"); then fail "$what: started: $out"; fi
  [[ "$out" == *"project was brought up for ${running}, not ${wanted}."* ]] || fail "$what: said: $out"
  [[ "$out" == *"DEMO_PROJECT to another name"* && "$out" == *"demo.sh destroy"* ]] || fail "$what: no way out: $out"
  [ ! -e "$copy/.local" ] || fail "$what: wrote $(ls "$copy/.local")"
  [ ! -s "$work/calls" ] || fail "$what: went on: $(cat "$work/calls")"
  ok "$what"
}
goes_on() {
  local what=$1; shift
  local out
  out=$(up "$@") || true
  [[ "$out" != *"brought up for"* ]] || fail "$what: refused: $out"
  grep -q '^docker compose' "$work/calls" || fail "$what: did not start: $out"
  ok "$what"
}
switch_refused "the shop in a project running for another client" "Made-up Club" "Quillmoor Cycle Works"
switch_refused "another client in a project running for the shop" "Quillmoor Cycle Works" "Made-up Club" \
  DEMO_CLIENT_DIR=other
goes_on "the same client again in its running project" FAKE_ACCOUNTS="Made-up Club" DEMO_CLIENT_DIR=other
goes_on "a project with no Chatwoot account yet" FAKE_ACCOUNTS="" DEMO_CLIENT_DIR=other
goes_on "a project that is not running"

# `up` in a stopped project (after `demo.sh down`) that .local/bundle.env says
# was last brought up for another client: refused just as early, from that
# record, since no postgres is running to ask. The record is the one an earlier
# up wrote: the project's name and, for another client, its copied client.toml.
recorded() {
  local project=$1 client=$2
  mkdir -p "$copy/.local"
  if [ -n "$client" ]; then
    mkdir -p "$copy/.local/client" && cp "$work/$client/client.toml" "$copy/.local/client/client.toml"
    printf 'DEMO_PROJECT=%s\nDEMO_CLIENT_TOML_PATH=./.local/client/client.toml\n' "$project" > "$copy/.local/bundle.env"
  else
    printf 'DEMO_PROJECT=%s\nDEMO_CLIENT_TOML_PATH=\n' "$project" > "$copy/.local/bundle.env"
  fi
}
up_recorded() {
  local project=$1 client=$2; shift 2
  rm -rf "$copy/.local"; recorded "$project" "$client"; : > "$work/calls"
  (cd "$work" && env -i PATH="$work/bin:$PATH" HOME="$HOME" DEMO_ENV_FILE=/nonexistent/demo.env \
    FAKE_CALLS="$work/calls" "$@" "$copy/demo.sh" up 2>&1)
}
stopped_switch_refused() {
  local what=$1 client=$2 recorded_name=$3 wanted=$4; shift 4
  local out before
  rm -rf "$copy/.local"; recorded inboxcore-demo "$client"
  before=$(cd "$copy" && find .local -type f -exec sha256sum {} + | sort)
  if out=$(up_recorded inboxcore-demo "$client" "$@"); then fail "$what: started: $out"; fi
  [[ "$out" == *"project was brought up for ${recorded_name}, not ${wanted}."* ]] || fail "$what: said: $out"
  [[ "$out" == *"DEMO_PROJECT to another name"* && "$out" == *"demo.sh destroy"* ]] || fail "$what: no way out: $out"
  [ "$(cd "$copy" && find .local -type f -exec sha256sum {} + | sort)" = "$before" ] || fail "$what: rewrote .local"
  [ ! -s "$work/calls" ] || fail "$what: went on: $(cat "$work/calls")"
  ok "$what"
}
stopped_goes_on() {
  local what=$1 project=$2 client=$3; shift 3
  local out
  out=$(up_recorded "$project" "$client" "$@") || true
  [[ "$out" != *"brought up for"* ]] || fail "$what: refused: $out"
  grep -q '^docker compose' "$work/calls" || fail "$what: did not start: $out"
  ok "$what"
}
stopped_switch_refused "the shop in a stopped project last up for another client" other \
  "Made-up Club" "Quillmoor Cycle Works"
stopped_switch_refused "another client in a stopped project last up for the shop" "" \
  "Quillmoor Cycle Works" "Made-up Club" DEMO_CLIENT_DIR=other
stopped_goes_on "the same client again in its stopped project" inboxcore-demo other DEMO_CLIENT_DIR=other
stopped_goes_on "the shop again in its stopped project" inboxcore-demo ""
stopped_goes_on "the shop in another project than the recorded one" other-project other

echo "all ${passed} checks passed"
