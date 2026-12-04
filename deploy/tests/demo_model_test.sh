#!/usr/bin/env bash
# demo.sh's model guard: which DEMO_MODEL and DEMO_OPENROUTER_MODEL settings it
# starts with and which it refuses. Runs `demo.sh settings`, which reads the
# settings and starts nothing: no Docker, no network, no key (a dummy is given).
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
says "a paid OpenRouter model goes through the group that refuses data collection" "gateway group: openrouter" \
  DEMO_MODEL=openrouter OPENROUTER_API_KEY=dummy DEMO_OPENROUTER_MODEL=openrouter/google/gemini-3.5-flash-lite
says "any free OpenRouter model, through the free group" "gateway group: openrouter-free" \
  DEMO_MODEL=openrouter OPENROUTER_API_KEY=dummy DEMO_OPENROUTER_MODEL=openrouter/nvidia/nemotron-3.5-super-vl:free
refuses "OpenRouter without its key" "needs OPENROUTER_API_KEY" DEMO_MODEL=openrouter
refuses "a paid OpenRouter model not on the list" "must be a free OpenRouter model" \
  DEMO_MODEL=openrouter OPENROUTER_API_KEY=dummy DEMO_OPENROUTER_MODEL=openrouter/google/gemini-3.5-pro
refuses "a listed slug with a suffix" "must be a free OpenRouter model" \
  DEMO_MODEL=openrouter OPENROUTER_API_KEY=dummy DEMO_OPENROUTER_MODEL=openrouter/google/gemini-3.5-flash-lite-preview
refuses "a model outside OpenRouter on the OpenRouter route" "must be a free OpenRouter model" \
  DEMO_MODEL=openrouter OPENROUTER_API_KEY=dummy DEMO_OPENROUTER_MODEL=gemini/gemini-3.5-flash-lite
refuses "an unknown model group" "DEMO_MODEL must be" DEMO_MODEL=gpt

echo "all ${passed} checks passed"
