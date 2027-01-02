#!/usr/bin/env bash
# Decides which CI jobs a run needs, printed as name=true or name=false lines
# for $GITHUB_OUTPUT. A push to a branch, or a pull request from a fork, runs the
# jobs that the files changed against the base reach. A push to main or to a tmp/
# branch, and a manual run, run every job. A pull request from this repository
# runs none: its branch's push run tested the same commit.
#
# Usage: EVENT=push REF_NAME=feature HEAD_REPO=owner/repo BASE_REPO=owner/repo \
#        scripts/ci_plan.sh [base]        (base defaults to origin/main)
set -euo pipefail

base=${1:-origin/main}
jobs=(python demo shell hosted hosted_ops hosted_zalo tunnel backup terraform)
declare -A on=()
for j in "${jobs[@]}"; do on[$j]=false; done
any=false

everything() {
  for j in "${jobs[@]}"; do on[$j]=true; done
  any=true
}

# Each predicate names the files one job's scripts read; the comment above each
# case says what that is. Keep them in step with the scripts, not with the docs.

# Every file that is not documentation runs the Python checks. docs/hosted.md is
# the one doc a test reads (tests/hosted/test_uptime_outside.py).
python_needs() {
  case "$1" in
    docs/hosted.md) return 0 ;;
    docs/*) return 1 ;;
    */*) return 0 ;;
    *.md | LICENSE | NOTICE) return 1 ;;
    *) return 0 ;;
  esac
}

# The demo bundle: the service source, the demo's own tree, and the image's inputs.
demo_needs() {
  case "$1" in
    src/* | tests/demo_e2e/* | tests/conftest.py | tests/helpers.py) return 0 ;;
    deploy/demo/* | deploy/chatwoot/* | pyproject.toml | uv.lock | .dockerignore) return 0 ;;
    *) return 1 ;;
  esac
}

# The shell tests: every script under deploy/ except Terraform and Markdown, the
# shell scripts anywhere, and the three src folders the shell tests run code from.
shell_needs() {
  case "$1" in
    deploy/*.tf | deploy/*.md) return 1 ;;
    deploy/* | scripts/* | *.sh | .shellcheckrc) return 0 ;;
    src/inbox_core/examples/* | src/inbox_core/testing/* | src/inbox_core/evals/*) return 0 ;;
    *) return 1 ;;
  esac
}

# The multi-client host: its own code, the demo and Chatwoot trees it reuses, the
# host tests and the service source the image is built from. Not the AWS host.
hosted_needs() {
  case "$1" in
    deploy/hosted/aws/*) return 1 ;;
    deploy/hosted/* | deploy/demo/* | deploy/chatwoot/* | deploy/tests/hosted_*) return 0 ;;
    src/* | pyproject.toml | uv.lock | .dockerignore) return 0 ;;
    *) return 1 ;;
  esac
}

# The backup-and-restore scripts (hosted_ops_e2e.sh, hosted_demo_restore_e2e.sh): the host's code, the shared
# helpers, and the demo modules the host runs for a client (client_info.py seeds
# and checks it, smoke.py checks its channels, backup_archive.py makes the archive),
# the demo's command whose backup moves onto the host, plus the Dockerfile that builds the image. The service source is left out on
# purpose: a service change that breaks backups shows on main only.
hosted_ops_needs() {
  case "$1" in
    deploy/hosted/aws/*) return 1 ;;
    deploy/hosted/* | deploy/tests/hosted_ops_e2e.sh | deploy/tests/hosted_demo_restore_e2e.sh | deploy/tests/hosted_e2e_lib.sh) return 0 ;;
    deploy/demo/client_info.py | deploy/demo/smoke.py | deploy/demo/backup_archive.py | deploy/demo/demo.sh) return 0 ;;
    deploy/chatwoot/Dockerfile) return 0 ;;
    *) return 1 ;;
  esac
}

# The Zalo relay on the multi-client host (hosted_zalo_e2e.sh): what the hosted jobs
# read, the stand-in Zalo it serves over TLS, and the relay's fakes that stand-in answers from.
hosted_zalo_needs() {
  case "$1" in
    deploy/tests/zalo_standin.py | tests/zalo/fakes.py) return 0 ;;
    *) hosted_needs "$1" ;;
  esac
}

# The tunnel run and the backup run deploy a checkout of the whole repository
# through the agent: the demo stack is built from the service source.
tunnel_needs() {
  case "$1" in
    deploy/demo/* | deploy/gitops/* | deploy/chatwoot/* | deploy/tests/tunnel_e2e.sh | deploy/tests/proxy-tunnel/*) return 0 ;;
    src/* | pyproject.toml | uv.lock | .dockerignore) return 0 ;;
    *) return 1 ;;
  esac
}

backup_needs() {
  case "$1" in
    deploy/demo/* | deploy/gitops/* | deploy/chatwoot/* | deploy/aws/files/backup-s3.sh | deploy/tests/backup_e2e.sh) return 0 ;;
    src/* | pyproject.toml | uv.lock | .dockerignore) return 0 ;;
    *) return 1 ;;
  esac
}

# The Terraform jobs and checkov read only their own two trees.
terraform_needs() {
  case "$1" in
    deploy/aws/* | deploy/hosted/aws/*) return 0 ;;
    *) return 1 ;;
  esac
}

# plan_files reads the changed paths on stdin; it runs in this shell, not a pipe,
# so the job flags it sets survive the loop.
plan_files() {
  local f
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    case "$f" in
      .github/workflows/ci.yml | scripts/ci_plan.sh) everything; return 0 ;;
    esac
    for j in "${jobs[@]}"; do
      if "${j}_needs" "$f"; then on[$j]=true; fi
    done
  done
}

if [ "${EVENT:?}" = pull_request ] && [ "${HEAD_REPO:?}" = "${BASE_REPO:?}" ]; then
  :
elif [ "$EVENT" != push ] && [ "$EVENT" != pull_request ]; then
  everything
elif [ "$EVENT" = push ] && { [ "${REF_NAME:-}" = main ] || [[ "${REF_NAME:-}" == tmp/* ]]; }; then
  everything
elif files=$(git diff --name-only "$base...HEAD" 2>/dev/null); then
  any=true
  plan_files <<<"$files"
else
  everything
fi

for j in "${jobs[@]}"; do printf '%s=%s\n' "$j" "${on[$j]}"; done
printf 'any=%s\n' "$any"
