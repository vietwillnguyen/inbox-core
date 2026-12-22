#!/usr/bin/env bash
# Prepares an Ubuntu or Debian host to run the multi-client stack
# (docs/hosted.md) and starts it. The AWS instance's user data calls this with
# the same five values every time, and they name only where to read settings:
# nothing here is a client, a model or a secret, so adding a client never
# changes the user data. Run as root from a clone of the repository:
#
#   sudo ./deploy/hosted/bootstrap.sh --region ap-southeast-2 --prefix /inbox-core/hosted \
#       --tag-pattern 'v*' --client-repository git@example.com:org/clients.git \
#       --client-key-parameter /inbox-core/hosted/client-repo-deploy-key
#
# Options (defaults in brackets):
#   --checkout DIR              the clone releases are read from [this script's clone]
#   --region REGION             the region Parameter Store is read in (required)
#   --prefix PATH               the Parameter Store prefix of every setting (required)
#   --tag-pattern GLOB          release tags to roll out ['v*']
#   --client-repository URL     the private repository of client folders (required)
#   --client-key-parameter NAME the parameter holding its read-only deploy key [none]
#   --params-command CMD        another way to read settings than Parameter Store
#   --interval SPAN             how often the timer looks for changes [5min]
#   --swap-size SIZE            swap file size, 0 for none [2G]
#   --no-packages               do not install packages (they are already there)
#   --no-start                  install and enable, but do not start the first run
#   --root DIR                  write every file under DIR, add no swap and run no
#                               systemctl: for tests
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
checkout=$(cd "$here/../.." && pwd)
region="" prefix="" tag_pattern='v*' client_repository="" key_parameter="" params_command=""
interval=5min swap_size=2G packages=yes start=yes root=""

die() { echo "bootstrap.sh: $*" >&2; exit 1; }
say() { echo "bootstrap.sh: $*"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --checkout) checkout=$2; shift 2 ;;
    --region) region=$2; shift 2 ;;
    --prefix) prefix=$2; shift 2 ;;
    --tag-pattern) tag_pattern=$2; shift 2 ;;
    --client-repository) client_repository=$2; shift 2 ;;
    --client-key-parameter) key_parameter=$2; shift 2 ;;
    --params-command) params_command=$2; shift 2 ;;
    --interval) interval=$2; shift 2 ;;
    --swap-size) swap_size=$2; shift 2 ;;
    --no-packages) packages=no; shift ;;
    --no-start) start=no; shift ;;
    --root) root=$2; shift 2 ;;
    -h|--help) sed -n '2,28p' "$0"; exit 0 ;;
    *) die "unknown option $1 (see --help)" ;;
  esac
done

[ -n "$region" ] || die "--region is required"
[[ "$region" =~ ^[a-z]{2}-[a-z]+-[0-9]$ ]] || die "--region must look like ap-southeast-2"
[[ "$prefix" =~ ^/[A-Za-z0-9._/-]+$ && "$prefix" != */ ]] || die "--prefix must be a path such as /inbox-core/hosted"
[ -n "$client_repository" ] || die "--client-repository is required"
# The values go into a shell file in quotes: plain characters only.
[[ "$client_repository" =~ ^[A-Za-z0-9._~:/@%+-]+$ ]] || die "--client-repository must be a plain URL"
[[ -z "$key_parameter" || "$key_parameter" =~ ^/[A-Za-z0-9._/-]+$ ]] || die "--client-key-parameter must be a parameter name"
[[ "$tag_pattern" =~ ^[A-Za-z0-9._*?-]+$ ]] || die "--tag-pattern must be a tag glob such as 'v*'"
case "$swap_size" in 0|[1-9]*[GM]) ;; *) die "--swap-size must look like 2G, 512M or 0" ;; esac
if [ -z "$root" ] || [ "$packages" = yes ]; then
  [ "$(id -u)" = 0 ] || die "run as root"
fi

install_packages() {
  export DEBIAN_FRONTEND=noninteractive
  apt-get -o DPkg::Lock::Timeout=600 update -q
  apt-get -o DPkg::Lock::Timeout=600 install -y -q ca-certificates curl git python3 unattended-upgrades util-linux
  if docker compose version >/dev/null 2>&1; then
    say "Docker with compose is already installed"
    return 0
  fi
  # shellcheck source=/dev/null
  . /etc/os-release
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL "https://download.docker.com/linux/${ID}/gpg" -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/${ID} ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get -o DPkg::Lock::Timeout=600 update -q
  apt-get -o DPkg::Lock::Timeout=600 install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
}

write_file() { # MODE PATH, content on stdin
  local path=${root}$2
  mkdir -p "$(dirname "$path")"
  cat > "$path"
  chmod "$1" "$path"
}

add_swap() {
  [ "$swap_size" = 0 ] && return 0
  if grep -q . < <(swapon --show --noheadings); then say "swap is already on"; return 0; fi
  [ -f /swapfile ] || { fallocate -l "$swap_size" /swapfile; chmod 600 /swapfile; mkswap /swapfile >/dev/null; }
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
}

[ "$packages" = yes ] && install_packages

# The newest release is the one a fresh host starts at; the agent follows the rest.
git -C "${root}${checkout}" fetch --quiet --force --tags origin 2>/dev/null || true
newest=$(git -C "${root}${checkout}" tag --list "$tag_pattern" --sort=-version:refname | head -n 1)
[ -n "$newest" ] || die "no release tag matches ${tag_pattern} in ${checkout}"
git -C "${root}${checkout}" -c advice.detachedHead=false checkout --quiet --force --detach "refs/tags/${newest}"
if [ -z "$root" ] && [ "$(stat -c %u "$checkout")" != 0 ]; then
  git config --system --add safe.directory "$checkout"
fi

mkdir -p "${root}/usr/local/sbin" "${root}/usr/local/libexec/inbox-core" "${root}/etc/systemd/system" "${root}/var/lib/inbox-core-host"
chmod 700 "${root}/var/lib/inbox-core-host"
install -m 0755 "$here/inbox-core-host" "${root}/usr/local/sbin/inbox-core-host"
install -m 0755 "$here/read-params.sh" "${root}/usr/local/libexec/inbox-core/read-params"
install -m 0755 "$here/backup-s3.sh" "${root}/usr/local/libexec/inbox-core/backup-s3"
install -m 0644 "$here/systemd/inbox-core-host.service" "$here/systemd/inbox-core-host-backup.service" \
  "$here/systemd/inbox-core-host-backup.timer" "$here/systemd/inbox-core-host-check.service" \
  "$here/systemd/inbox-core-host-check.timer" "${root}/etc/systemd/system/"
sed "s|^OnUnitInactiveSec=.*|OnUnitInactiveSec=${interval}|" "$here/systemd/inbox-core-host.timer" \
  | write_file 0644 /etc/systemd/system/inbox-core-host.timer
write_file 0700 /etc/inbox-core/.keep < /dev/null
write_file 0644 /etc/inbox-core/host.conf <<CONF
# Written by deploy/hosted/bootstrap.sh; the same on every host, whatever its clients.
export AWS_REGION='${region}'
CHECKOUT_DIR='${checkout}'
REMOTE=origin
TAG_PATTERN='${tag_pattern}'
STATE_DIR=/var/lib/inbox-core-host
PARAM_PREFIX='${prefix}'
PARAMS_COMMAND='${params_command:-/usr/local/libexec/inbox-core/read-params}'
LIST_REPOSITORY='${client_repository}'
LIST_KEY_PARAMETER='${key_parameter}'
CONF
chmod 700 "${root}/etc/inbox-core"

if [ -z "$root" ]; then
  add_swap
  systemctl daemon-reload
  systemctl enable --now docker.service
  systemctl enable --now inbox-core-host.timer inbox-core-host-backup.timer inbox-core-host-check.timer
  if [ "$start" = yes ]; then
    # Not waited for: the first bring-up pulls and builds images. Watch it with
    #   journalctl -u inbox-core-host -f
    systemctl start --no-block inbox-core-host.service
    say "first run started; follow it with: journalctl -u inbox-core-host -f"
  fi
fi
say "done"
