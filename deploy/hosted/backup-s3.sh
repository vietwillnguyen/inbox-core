#!/usr/bin/env bash
# The hosted agent's BACKUP_COMMAND on AWS: keeps backups in the backup bucket
# (deploy/hosted/aws/backup.tf) under the hosted/ prefix, in one folder for the
# shared Chatwoot (chatwoot/) and one for each client (clients/<name>/). It
# runs as root on the instance with the instance role, which may put, get and
# list objects under that prefix and nothing else: it cannot delete a backup,
# and the bucket's lifecycle rule expires them.
#
#   backup-s3 put NAME FILE    upload FILE as PREFIX/NAME (the same NAME again
#                              makes a new version; the bucket keeps the old one)
#   backup-s3 get NAME FILE    download PREFIX/NAME to FILE
#   backup-s3 list             every name under PREFIX, one a line, folders included
#
# NAME is plain words joined by slashes, such as clients/alpine/20261221T060000Z.tar.
# Configuration: /etc/inbox-core/backup-s3.conf (INBOX_CORE_BACKUP_S3_CONF
# overrides), a shell file with AWS_REGION, BACKUP_BUCKET and BACKUP_PREFIX.
# Every call retries with backoff and has a connect and a read timeout. Nothing
# here prints what a backup holds.
set -euo pipefail

CONF=${INBOX_CORE_BACKUP_S3_CONF:-/etc/inbox-core/backup-s3.conf}
[ -f "$CONF" ] || { echo "backup-s3: no configuration at $CONF" >&2; exit 2; }
# shellcheck source=/dev/null
. "$CONF"
: "${AWS_REGION:?set AWS_REGION in $CONF}"
: "${BACKUP_BUCKET:?set BACKUP_BUCKET in $CONF}"
: "${BACKUP_PREFIX:?set BACKUP_PREFIX in $CONF}"
[[ "$BACKUP_BUCKET" =~ ^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$ ]] || { echo "backup-s3: BACKUP_BUCKET is not a bucket name" >&2; exit 2; }
[[ "$BACKUP_PREFIX" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "backup-s3: BACKUP_PREFIX must be one plain name" >&2; exit 2; }

export AWS_RETRY_MODE=standard AWS_MAX_ATTEMPTS=5 AWS_PAGER=""
aws_cli() { aws --region "$AWS_REGION" --cli-connect-timeout 20 --cli-read-timeout 120 "$@"; }
usage() { echo "backup-s3: usage: backup-s3 put NAME FILE | get NAME FILE | list" >&2; exit 2; }
# A name is plain words joined by single slashes: no empty or dot-only part, so it stays under the prefix.
plain_name() { [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*$ ]] || { echo "backup-s3: $1 is not a backup name" >&2; exit 2; }; }

case "${1:-}" in
  put)
    [ $# -eq 3 ] || usage
    plain_name "$2"
    [ -f "$3" ] || { echo "backup-s3: no file at $3" >&2; exit 2; }
    aws_cli s3 cp --only-show-errors --no-progress "$3" "s3://${BACKUP_BUCKET}/${BACKUP_PREFIX}/$2"
    ;;
  get)
    [ $# -eq 3 ] || usage
    plain_name "$2"
    aws_cli s3 cp --only-show-errors --no-progress "s3://${BACKUP_BUCKET}/${BACKUP_PREFIX}/$2" "$3"
    ;;
  list)
    [ $# -eq 1 ] || usage
    aws_cli s3api list-objects-v2 --bucket "$BACKUP_BUCKET" --prefix "${BACKUP_PREFIX}/" \
      --query 'Contents[].Key' --output text \
      | tr '\t' '\n' \
      | awk -v prefix="${BACKUP_PREFIX}/" 'index($0, prefix) == 1 { name = substr($0, length(prefix) + 1); if (name != "" && name !~ /\/$/) print name }'
    ;;
  *) usage ;;
esac
