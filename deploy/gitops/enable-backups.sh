#!/usr/bin/env bash
# Sets up scheduled backups on a host the bootstrap prepared: the same script
# runs from the bootstrap (--backup-command) on a new host, and by hand on a
# running one, which keeps its conversations. It knows nothing about any cloud.
# Run it as root from the clone the agent deploys from:
#
#   sudo /opt/inbox-core/deploy/gitops/enable-backups.sh --backup-command CMD
#
# It installs this clone's deploy agent (an agent written by an older bootstrap
# has no backup command; the new one reads the same deploy.conf), the
# inbox-core-backup service and timer, and sets BACKUP_COMMAND in deploy.conf.
# Running it again replaces what it wrote, and nothing else.
#
# Options (defaults in brackets):
#   --backup-command CMD   what keeps a backup off this host, called as
#                          "CMD put NAME FILE", "CMD get NAME FILE" and "CMD list"
#                          (on AWS, /usr/local/libexec/inbox-core/backup-s3) (required)
#   --schedule CALENDAR    when to back up, in systemd's OnCalendar syntax
#                          ['*-*-* 00/6:00:00', every six hours]
#   --root DIR             write every file under DIR and run no systemctl: for tests
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
backup_command=""
schedule='*-*-* 00/6:00:00'
root=""

die() { echo "enable-backups.sh: $*" >&2; exit 1; }
say() { echo "enable-backups.sh: $*"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --backup-command) backup_command=${2:-}; shift 2 ;;
    --schedule) schedule=${2:-}; shift 2 ;;
    --root) root=${2:-}; shift 2 ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) die "unknown option $1 (see --help)" ;;
  esac
done

[ -n "$backup_command" ] || die "--backup-command CMD is required"
# deploy.conf quotes it: no quote, newline or other control character in it.
[[ "$backup_command" =~ ^[A-Za-z0-9_./:=@%+,\ -]+$ ]] \
  || die "--backup-command must be a plain command line (letters, digits, spaces and _ . / : = @ % + , -)"
[[ "$schedule" =~ ^[A-Za-z0-9*/:.,\ -]+$ ]] || die "--schedule must be a systemd calendar expression"
[ -n "$root" ] || [ "$(id -u)" = 0 ] || die "run as root"
conf=${root}/etc/inbox-core/deploy.conf
[ -f "$conf" ] || die "no ${conf}: prepare the host with deploy/gitops/bootstrap.sh first"

# The agent, swapped in whole by a rename: a deploy running now keeps reading
# the file it started with.
mkdir -p "${root}/usr/local/sbin" "${root}/etc/systemd/system"
tmp=$(mktemp "${root}/usr/local/sbin/.inbox-core-deploy.XXXXXX")
install -m 0755 "$here/inbox-core-deploy" "$tmp"
mv "$tmp" "${root}/usr/local/sbin/inbox-core-deploy"

install -m 0644 "$here/systemd/inbox-core-backup.service" "${root}/etc/systemd/system/"
sed "s|^OnCalendar=.*|OnCalendar=${schedule}|" "$here/systemd/inbox-core-backup.timer" \
  > "${root}/etc/systemd/system/inbox-core-backup.timer"
chmod 0644 "${root}/etc/systemd/system/inbox-core-backup.timer"

# BACKUP_COMMAND in deploy.conf, once: any earlier line is replaced.
tmp=$(mktemp "${conf}.XXXXXX")
grep -v '^BACKUP_COMMAND=' "$conf" > "$tmp" || true
printf "BACKUP_COMMAND='%s'\n" "$backup_command" >> "$tmp"
chmod 0644 "$tmp"
mv "$tmp" "$conf"

if [ -z "$root" ]; then
  systemctl daemon-reload
  # Starting the timer backs nothing up yet: the first backup is at the next
  # scheduled time.
  systemctl enable --now inbox-core-backup.timer
  say "backups every '${schedule}' (UTC); run one now with: sudo inbox-core-deploy backup"
fi
say "done"
