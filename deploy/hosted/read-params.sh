#!/usr/bin/env bash
# The hosted host's one AWS-specific step: reads settings and secrets from
# AWS Systems Manager Parameter Store with the instance role, which may read
# /inbox-core/hosted/* and nothing else (deploy/hosted/aws/iam.tf).
#
#   read-params.sh get NAME     the value of one parameter, on stdout; exit 3 when it
#                               does not exist or is empty
#   read-params.sh list PATH    the full names of the parameters one level under PATH,
#                               one per line; nothing, and exit 0, when there are none
#
# AWS_REGION names the region. Values travel on a pipe, never on a command line
# other processes can read. inbox-core-host reads it through HOSTED_PARAMS_COMMAND,
# so a host that is not on AWS (and the tests) put another command there.
set -euo pipefail

: "${AWS_REGION:?set AWS_REGION}"
command=${1:-}

case "$command" in
  get)
    name=${2:?usage: read-params.sh get NAME}
    # A missing parameter is exit code 254 with ParameterNotFound on stderr.
    if ! out=$(aws ssm get-parameter --region "$AWS_REGION" --with-decryption --name "$name" \
      --query Parameter.Value --output text 2>&1); then
      case "$out" in *ParameterNotFound*) exit 3 ;; *) echo "read-params: $out" >&2; exit 1 ;; esac
    fi
    [ -n "$out" ] && [ "$out" != None ] || exit 3
    printf '%s\n' "$out"
    ;;
  list)
    path=${2:?usage: read-params.sh list PATH}
    aws ssm get-parameters-by-path --region "$AWS_REGION" --path "$path" --query 'Parameters[].Name' \
      --output text | tr '\t' '\n' | sed '/^$/d'
    ;;
  *) echo "usage: read-params.sh get NAME | list PATH" >&2; exit 2 ;;
esac
