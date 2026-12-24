#!/usr/bin/env bash
# demo.sh's model guard: which DEMO_MODELS (the routes behind "assistant", in
# order), DEMO_MODEL (one route, the setting before it) and DEMO_OPENROUTER_MODEL
# settings it starts with, skips or refuses; the same for the delivery mode (DEMO_MODE,
# DEMO_MODE_CHANNELS and DEMO_MODE_INBOXES)
# and the alert URL (DEMO_ALERT_URL); and where the audit records go. Runs
# `demo.sh settings`, which reads the settings and starts nothing: no Docker,
# no network, no key (a dummy is given).
#
#   ./deploy/tests/demo_model_test.sh
set -euo pipefail

demo=$(cd "$(dirname "$0")/../demo" && pwd)/demo.sh
passed=0
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { passed=$((passed + 1)); echo "ok   $*"; }

# A clean environment with no settings file, so the local defaults apply.
run() { env -i PATH="$PATH" HOME="$HOME" DEMO_ENV_FILE=/nonexistent/demo.env "$@" "$demo" settings 2>&1; }

accepts() {
  local what=$1; shift
  local out
  out=$(run "$@") || fail "$what: refused: $out"
  ok "$what"
}
# Starts, and settings prints this line (a setting and its value).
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

accepts "the stand-in needs no key"
accepts "Gemini direct with its key" DEMO_MODEL=gemini GEMINI_API_KEY=dummy
refuses "Gemini direct without its key" "needs GEMINI_API_KEY" DEMO_MODEL=gemini

# The slug the model comparison scored (2026-12-03).
says "OpenRouter's default model, Gemini Flash-Lite" "openrouter: openrouter/google/gemini-3.5-flash-lite" \
  DEMO_MODEL=openrouter OPENROUTER_API_KEY=dummy
accepts "Gemini Flash-Lite named on OpenRouter" DEMO_MODEL=openrouter OPENROUTER_API_KEY=dummy \
  DEMO_OPENROUTER_MODEL=openrouter/google/gemini-3.5-flash-lite
accepts "any free OpenRouter model" DEMO_MODEL=openrouter OPENROUTER_API_KEY=dummy \
  DEMO_OPENROUTER_MODEL=openrouter/nvidia/nemotron-3.5-super-vl:free
refuses "OpenRouter without its key" "needs OPENROUTER_API_KEY" DEMO_MODEL=openrouter
refuses "a paid OpenRouter model not on the list" "must be a free OpenRouter model" \
  DEMO_MODEL=openrouter OPENROUTER_API_KEY=dummy DEMO_OPENROUTER_MODEL=openrouter/google/gemini-3.5-pro
refuses "a listed slug with a suffix" "must be a free OpenRouter model" \
  DEMO_MODEL=openrouter OPENROUTER_API_KEY=dummy DEMO_OPENROUTER_MODEL=openrouter/google/gemini-3.5-flash-lite-preview
refuses "a model outside OpenRouter on the OpenRouter route" "must be a free OpenRouter model" \
  DEMO_MODEL=openrouter OPENROUTER_API_KEY=dummy DEMO_OPENROUTER_MODEL=gemini/gemini-3.5-flash-lite
refuses "an unknown model group" "DEMO_MODEL must be" DEMO_MODEL=gpt

# DEMO_MODELS: the routes in order, each taking over when the one before fails.
says "the stand-in by default" "models: stand-in"
says "one route named the old way" "models: gemini" DEMO_MODEL=gemini GEMINI_API_KEY=dummy
says "two routes in order" "models: gemini, then openrouter" \
  DEMO_MODELS=gemini,openrouter GEMINI_API_KEY=dummy OPENROUTER_API_KEY=dummy
says "the other order" "models: openrouter, then gemini" \
  DEMO_MODELS=openrouter,gemini GEMINI_API_KEY=dummy OPENROUTER_API_KEY=dummy
says "spaces around the commas" "models: gemini, then openrouter" \
  "DEMO_MODELS=gemini, openrouter" GEMINI_API_KEY=dummy OPENROUTER_API_KEY=dummy
says "DEMO_MODELS wins over DEMO_MODEL" "models: gemini" \
  DEMO_MODELS=gemini DEMO_MODEL=openrouter GEMINI_API_KEY=dummy
says "each route's model is shown" "gemini: gemini/gemini-3.5-flash-lite" \
  DEMO_MODELS=gemini,openrouter GEMINI_API_KEY=dummy OPENROUTER_API_KEY=dummy
out=$(run DEMO_MODELS=gemini,openrouter OPENROUTER_API_KEY=dummy) || fail "a route without its key stopped the rest: $out"
grep -qxE 'models: +openrouter' <<<"$out" || fail "the route without its key was not skipped: $out"
[[ "$out" == *"skipping the gemini route: it needs GEMINI_API_KEY"* ]] || fail "the skipped route is not reported: $out"
ok "a route without its key is skipped with a warning, and the rest run"
refuses "no route with its key" "no model route can run: gemini openrouter needs its key" \
  DEMO_MODELS=gemini,openrouter
refuses "a route named twice" "DEMO_MODELS names gemini twice" \
  DEMO_MODELS=gemini,gemini GEMINI_API_KEY=dummy
refuses "an unknown route" "DEMO_MODELS: gpt is not a route" DEMO_MODELS=gemini,gpt GEMINI_API_KEY=dummy
refuses "no route at all" "DEMO_MODELS names no route" DEMO_MODELS=,
refuses "a paid OpenRouter model not on the list, in a list" "must be a free OpenRouter model" \
  DEMO_MODELS=gemini,openrouter GEMINI_API_KEY=dummy OPENROUTER_API_KEY=dummy \
  DEMO_OPENROUTER_MODEL=openrouter/google/gemini-3.5-pro

# The delivery mode: the client's own unless DEMO_MODE names one.
says "the client's own mode by default" "delivery mode: the client's own"
for mode in off draft auto; do
  says "delivery mode ${mode}" "delivery mode: ${mode}" DEMO_MODE=$mode
done
refuses "an unknown delivery mode" "DEMO_MODE must be off, draft or auto" DEMO_MODE=on

# The modes by channel and by inbox: the client's own unless named, written without spaces.
says "the client's own modes by channel by default" "by channel: the client's own"
says "the client's own modes by inbox by default" "by inbox: the client's own"
says "a mode for two kinds of channel" "by channel: web_widget=auto,email=draft" \
  "DEMO_MODE_CHANNELS=web_widget=auto, email = draft"
says "a mode for an inbox" "by inbox: 3=off,12=auto" DEMO_MODE_INBOXES=3=off,12=auto
refuses "a channel that is not one" "DEMO_MODE_CHANNELS: webchat is not a kind of channel" \
  DEMO_MODE_CHANNELS=webchat=auto
refuses "a channel with no mode" "DEMO_MODE_CHANNELS: email is not key=mode" DEMO_MODE_CHANNELS=email
refuses "an unknown mode for a channel" "the mode for email must be off, draft or auto" \
  DEMO_MODE_CHANNELS=email=on
refuses "a channel named twice" "DEMO_MODE_CHANNELS: email is named twice" \
  DEMO_MODE_CHANNELS=email=auto,email=draft
refuses "an inbox by name" "DEMO_MODE_INBOXES: support is not a Chatwoot inbox id" \
  DEMO_MODE_INBOXES=support=auto
refuses "a glob for a mode" "the mode for email must be off, draft or auto" "DEMO_MODE_CHANNELS=email=*"

# When the knowledge last changed: a UTC time the deploy agent sets, else unknown (never shown wrong).
says "no knowledge time by default" "knowledge as of: unknown"
says "a UTC time is kept" "knowledge as of: 2026-12-23T23:45:00Z" DEMO_KNOWLEDGE_CHANGED=2026-12-23T23:45:00Z
says "a time with an offset is left out" "knowledge as of: unknown" DEMO_KNOWLEDGE_CHANGED=2026-12-23T15:45:00-08:00
says "words are left out" "knowledge as of: unknown" "DEMO_KNOWLEDGE_CHANGED=yesterday"

# The alert URL: one Apprise URL, shown only as on or off; anything else turns alerts off.
says "no alerts by default" "alerts: off"
hook=https://discord.com/api/webhooks/123/secret-hook-token
says "alerts with a Discord webhook" "alerts: on" DEMO_ALERT_URL=$hook
out=$(run DEMO_ALERT_URL=$hook)
[[ "$out" == *secret-hook-token* ]] && fail "settings printed the alert URL: $out"
ok "settings never prints the alert URL"
says "two URLs turn alerts off" "alerts: off" "DEMO_ALERT_URL=json://a json://b"
says "not a URL turns alerts off" "alerts: off" DEMO_ALERT_URL=discord
says "a quote in the URL turns alerts off" "alerts: off" "DEMO_ALERT_URL=json://a'b"
out=$(run DEMO_ALERT_URL=discord)
[[ "$out" == *"DEMO_ALERT_URL is not one Apprise URL"* ]] || fail "a refused alert URL is not reported: $out"
ok "a refused alert URL is reported"

# The audit records: a file on the service's data volume, not its log.
says "the audit records' file" "audit records: /data/audit/audit.jsonl on the inboxcore-demo_service_data volume"

echo "all ${passed} checks passed"
