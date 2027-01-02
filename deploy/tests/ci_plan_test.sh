#!/usr/bin/env bash
# Behaviour tests for scripts/ci_plan.sh: which CI jobs a run asks for, given the
# event, the branch and the files a change touches. Nothing here touches a
# network. It needs bash and git.
set -euo pipefail

src=$(cd "$(dirname "$0")/../.." && pwd)
plan=$src/scripts/ci_plan.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

passed=0
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { passed=$((passed + 1)); echo "ok   $*"; }

export GIT_CONFIG_GLOBAL=$work/gitconfig GIT_CONFIG_NOSYSTEM=1
git config --global user.email "test@example.com"
git config --global user.name "test"
git config --global init.defaultBranch main

# A repository with main, and a branch per case that changes the given paths.
repo=$work/repo
git init --quiet "$repo"
cd "$repo"
mkdir -p docs src/inbox_core/evals deploy/hosted/aws deploy/tests deploy/demo deploy/aws/files .github/workflows scripts
echo base > README.md
echo base > docs/guide.md
echo base > src/inbox_core/evals/run.py
echo base > deploy/hosted/aws/main.tf
echo base > deploy/tests/backup_e2e.sh
echo base > .github/workflows/ci.yml
git add -A
git commit --quiet -m base

# branch_with NAME PATH...: a branch off main that changes each PATH, then back to main.
branch_with() {
  local name=$1; shift
  git checkout --quiet -b "$name" main
  local p
  for p in "$@"; do
    mkdir -p "$(dirname "$p")"
    echo "changed $name" >> "$p"
  done
  git add -A
  git commit --quiet -m "change $name"
  git checkout --quiet main
}

branch_with docs-only docs/guide.md
branch_with docs-hosted docs/hosted.md
branch_with service src/inbox_core/evals/run.py
branch_with host deploy/hosted/inbox-core-host
branch_with host-aws deploy/hosted/aws/main.tf
branch_with demo-command deploy/demo/demo.sh
branch_with demo-move deploy/tests/hosted_demo_restore_e2e.sh
branch_with backup deploy/tests/backup_e2e.sh
branch_with workflow .github/workflows/ci.yml
branch_with plan scripts/ci_plan.sh
branch_with readme README.md
branch_with zalo-fakes tests/zalo/fakes.py
branch_with zalo-standin deploy/tests/zalo_standin.py

# plan BRANCH EVENT REF_NAME HEAD_REPO BASE_REPO: the plan for a checkout of BRANCH.
plan() {
  local branch=$1 event=$2 ref=$3 head=$4 base=$5
  git checkout --quiet "$branch"
  EVENT=$event REF_NAME=$ref HEAD_REPO=$head BASE_REPO=$base "$plan" main
  git checkout --quiet main
}
# jobs_on FILE: the jobs in a plan that are true, space-separated, in plan order.
jobs_on() { awk -F= '$2 == "true" && $1 != "any" { printf "%s ", $1 }' "$1" | sed 's/ $//'; }
# expect PLAN WANT_JOBS WANT_ANY: the true jobs are exactly WANT_JOBS.
expect() {
  local got; got=$(jobs_on "$1")
  [ "$got" = "$2" ] || fail "jobs on: want '$2', got '$got'"
  grep -qx "any=$3" "$1" || fail "any: want $3 in $(cat "$1" | tr '\n' ' ')"
}

run() { plan "$1" "$2" "$3" "$4" "$5" > "$work/out.$1"; echo "$work/out.$1"; }

out=$(run docs-only push docs-only owner/repo owner/repo)
expect "$out" "" true
ok "a documentation-only branch runs no job, and the run still reports (any=true)"

out=$(run docs-hosted push docs-hosted owner/repo owner/repo)
expect "$out" "python" true
ok "docs/hosted.md, which a test reads, runs the Python checks and nothing else"

out=$(run service push service owner/repo owner/repo)
expect "$out" "python demo shell hosted hosted_zalo tunnel backup" true
ok "a service change runs the jobs that build the image, not the hosted backup script (medium risk, by choice)"

out=$(run host push host owner/repo owner/repo)
expect "$out" "python shell hosted hosted_ops hosted_zalo" true
ok "a change to the multi-client host runs the hosted jobs, the backup script included"

out=$(run demo-command push demo-command owner/repo owner/repo)
expect "$out" "python demo shell hosted hosted_ops hosted_zalo tunnel backup" true
ok "a change to the demo's command runs the hosted backup jobs too, which move its backup onto the host"

out=$(run demo-move push demo-move owner/repo owner/repo)
expect "$out" "python shell hosted hosted_ops hosted_zalo" true
ok "a change to the script that moves a demo onto the host runs its own job"

out=$(run host-aws push host-aws owner/repo owner/repo)
expect "$out" "python terraform" true
ok "an AWS Terraform change runs the Terraform jobs, not the hosted jobs"

out=$(run backup push backup owner/repo owner/repo)
expect "$out" "python shell backup" true
ok "a change to the backup end-to-end script runs its own job and the shell tests, not the others"

out=$(run workflow push workflow owner/repo owner/repo)
expect "$out" "python demo shell hosted hosted_ops hosted_zalo tunnel backup terraform" true
ok "a change to ci.yml runs every job"

out=$(run plan push plan owner/repo owner/repo)
expect "$out" "python demo shell hosted hosted_ops hosted_zalo tunnel backup terraform" true
ok "a change to the plan script runs every job"

out=$(run readme push readme owner/repo owner/repo)
expect "$out" "" true
ok "the top-level README runs no job"

out=$(run zalo-fakes push zalo-fakes owner/repo owner/repo)
expect "$out" "python hosted_zalo" true
ok "the relay's fakes, which the stand-in Zalo answers from, run the hosted Zalo job and not the other hosted jobs"

out=$(run zalo-standin push zalo-standin owner/repo owner/repo)
expect "$out" "python shell hosted_zalo" true
ok "the stand-in Zalo runs the hosted Zalo job and the shell tests, not the other hosted jobs"

out=$(run docs-only push main owner/repo owner/repo)
expect "$out" "python demo shell hosted hosted_ops hosted_zalo tunnel backup terraform" true
ok "a push to main runs every job, even for a documentation-only commit"

out=$(run docs-only push tmp/check owner/repo owner/repo)
expect "$out" "python demo shell hosted hosted_ops hosted_zalo tunnel backup terraform" true
ok "a push to a tmp/ branch runs every job"

out=$(run docs-only workflow_dispatch docs-only owner/repo owner/repo)
expect "$out" "python demo shell hosted hosted_ops hosted_zalo tunnel backup terraform" true
ok "a manual run on a branch runs every job"

out=$(run service pull_request service owner/repo owner/repo)
expect "$out" "" false
ok "a pull request from this repository runs nothing, its branch's push run covers the commit"

out=$(run service pull_request service forker/repo owner/repo)
expect "$out" "python demo shell hosted hosted_zalo tunnel backup" true
ok "a pull request from a fork runs the jobs its files reach, like a branch push"

# An unknown base cannot be compared, so the plan runs everything rather than guess.
git checkout --quiet service
EVENT=push REF_NAME=service HEAD_REPO=owner/repo BASE_REPO=owner/repo "$plan" no-such-base > "$work/out.nobase"
git checkout --quiet main
expect "$work/out.nobase" "python demo shell hosted hosted_ops hosted_zalo tunnel backup terraform" true
ok "a branch whose base cannot be read runs every job"

echo "$passed checks passed"
