#!/usr/bin/env bash
# Lets the inbox-core console change the model at run time on a host the
# bootstrap prepared. It runs by hand on a running host (docs/aws.md, "Change the
# model from the console"), which keeps its conversations, and knows nothing
# about any cloud beyond the settings command it is given. Run it as root from
# the clone the agent deploys from:
#
#   sudo /opt/inbox-core/deploy/gitops/enable-settings.sh --settings-command CMD
#
# It installs this clone's deploy agent, the inbox-core-settings service (the
# broker the console service reaches over a socket: CMD serve), the
# inbox-core-apply-settings service and timer (inbox-core-deploy apply-settings
# every minute) and sets SETTINGS_COMMAND in deploy.conf. Running it again
# replaces what it wrote, and nothing else, and restarts the broker.
#
# Options:
#   --settings-command CMD   the host's settings broker, called as "CMD serve",
#                            "CMD request-id", "CMD restore" and "CMD result ID OUTCOME"
#                            (on AWS, /usr/local/libexec/inbox-core/ssm-settings) (required)
#   --root DIR               write every file under DIR and run no systemctl: for tests
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
settings_command=""
root=""

die() { echo "enable-settings.sh: $*" >&2; exit 1; }
say() { echo "enable-settings.sh: $*"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --settings-command) settings_command=${2:-}; shift 2 ;;
    --root) root=${2:-}; shift 2 ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) die "unknown option $1 (see --help)" ;;
  esac
done

[ -n "$settings_command" ] || die "--settings-command CMD is required"
# deploy.conf quotes it: no quote, newline or other control character in it.
[[ "$settings_command" =~ ^[A-Za-z0-9_./:=@%+,\ -]+$ ]] \
  || die "--settings-command must be a plain command line (letters, digits, spaces and _ . / : = @ % + , -)"
[ -n "$root" ] || [ "$(id -u)" = 0 ] || die "run as root"
conf=${root}/etc/inbox-core/deploy.conf
[ -f "$conf" ] || die "no ${conf}: prepare the host with deploy/gitops/bootstrap.sh first"

# The agent, swapped in whole by a rename: a deploy running now keeps reading
# the file it started with.
mkdir -p "${root}/usr/local/sbin" "${root}/etc/systemd/system"
tmp=$(mktemp "${root}/usr/local/sbin/.inbox-core-deploy.XXXXXX")
install -m 0755 "$here/inbox-core-deploy" "$tmp"
mv "$tmp" "${root}/usr/local/sbin/inbox-core-deploy"

# The broker's unit names its command, so it is written here, not copied.
cat > "${root}/etc/systemd/system/inbox-core-settings.service" <<UNIT
[Unit]
Description=inbox-core demo: the settings broker the console changes the model through
Documentation=https://github.com/vietwillnguyen/inbox-core/blob/main/docs/aws.md
Wants=network-online.target
After=network-online.target

[Service]
ExecStart=${settings_command} serve
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
install -m 0644 "$here/systemd/inbox-core-apply-settings.service" "$here/systemd/inbox-core-apply-settings.timer" \
  "${root}/etc/systemd/system/"

# SETTINGS_COMMAND in deploy.conf, once: any earlier line is replaced.
tmp=$(mktemp "${conf}.XXXXXX")
grep -v '^SETTINGS_COMMAND=' "$conf" > "$tmp" || true
printf "SETTINGS_COMMAND='%s'\n" "$settings_command" >> "$tmp"
chmod 0644 "$tmp"
mv "$tmp" "$conf"

if [ -z "$root" ]; then
  systemctl daemon-reload
  systemctl enable inbox-core-settings.service inbox-core-apply-settings.timer
  # Restart, not start: a running broker keeps the code it started with, so a run
  # again after a release that changed the broker brings the new one in.
  systemctl restart inbox-core-settings.service
  systemctl start inbox-core-apply-settings.timer
  say "the console may change the model; the gateway restarts alone, at most a minute after a change"
  say "the next deploy (or: sudo inbox-core-deploy redeploy) gives the service its broker socket"
fi
say "done"
