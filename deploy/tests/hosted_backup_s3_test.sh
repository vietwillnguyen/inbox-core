#!/usr/bin/env bash
# deploy/hosted/backup-s3.sh against a stand-in AWS CLI that records its
# arguments: names under chatwoot/ and clients/<name>/ stay under the hosted/
# prefix, and nothing that could leave it, or delete, is sent.
#
#   ./deploy/tests/hosted_backup_s3_test.sh
set -euo pipefail

src=$(cd "$(dirname "$0")/../.." && pwd)
s3=$src/deploy/hosted/backup-s3.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
passed=0
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { passed=$((passed + 1)); echo "ok   $*"; }
expect_eq() { [ "$1" = "$2" ] || fail "$3: expected '$2', got '$1'"; }

mkdir -p "$work/bin"
cat > "$work/bin/aws" <<'AWS'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$TEST_AWS_ARGS"
cat "$TEST_AWS_ANSWER"
AWS
chmod +x "$work/bin/aws"
export PATH=$work/bin:$PATH TEST_AWS_ARGS=$work/aws-args TEST_AWS_ANSWER=$work/aws-answer
: > "$TEST_AWS_ARGS"; : > "$TEST_AWS_ANSWER"
cat > "$work/backup-s3.conf" <<'CONF'
AWS_REGION=ap-southeast-2
BACKUP_BUCKET=inbox-core-hosted-backups-123456789012
BACKUP_PREFIX=hosted
CONF
export INBOX_CORE_BACKUP_S3_CONF=$work/backup-s3.conf
echo archive > "$work/archive.tar"

"$s3" put clients/alpine/20261221T060000Z.tar "$work/archive.tar"
expect_eq "$(tail -n 1 "$TEST_AWS_ARGS")" \
  "--region ap-southeast-2 --cli-connect-timeout 20 --cli-read-timeout 120 s3 cp --only-show-errors --no-progress ${work}/archive.tar s3://inbox-core-hosted-backups-123456789012/hosted/clients/alpine/20261221T060000Z.tar" \
  "a client's upload"
"$s3" put chatwoot/20261221T060000Z.tar "$work/archive.tar"
[[ "$(tail -n 1 "$TEST_AWS_ARGS")" == *"/hosted/chatwoot/20261221T060000Z.tar" ]] || fail "the chatwoot upload"
"$s3" get clients/alpine/20261221T060000Z.tar "$work/back.tar"
[[ "$(tail -n 1 "$TEST_AWS_ARGS")" == *"s3://inbox-core-hosted-backups-123456789012/hosted/clients/alpine/20261221T060000Z.tar ${work}/back.tar" ]] || fail "the download"
ok "uploads and downloads stay under hosted/chatwoot and hosted/clients/<name>"

printf 'hosted/chatwoot/b.tar\thosted/clients/alpine/a.tar\thosted/clients/\thostedx/d.tar\n' > "$TEST_AWS_ANSWER"
expect_eq "$("$s3" list | paste -sd ' ')" "chatwoot/b.tar clients/alpine/a.tar" "the names listed"
echo None > "$TEST_AWS_ANSWER"
expect_eq "$("$s3" list)" "" "an empty bucket's list"
ok "list prints names under the prefix, folders included, and nothing for an empty bucket"

: > "$TEST_AWS_ARGS"
for args in "put ../x.tar ${work}/archive.tar" "put clients/../x.tar ${work}/archive.tar" "put /clients/x.tar ${work}/archive.tar" \
  "put clients//x.tar ${work}/archive.tar" "put clients/a.tar ${work}/nothere" "get" "delete clients/a.tar" "list extra"; do
  # shellcheck disable=SC2086 # the arguments' words
  if "$s3" $args 2>/dev/null; then fail "backup-s3 ${args} passed"; fi
done
expect_eq "$(cat "$TEST_AWS_ARGS")" "" "aws was called for a refused command"
ok "names that leave the prefix, other commands and a missing file are refused before aws runs"

echo "$passed passed"
