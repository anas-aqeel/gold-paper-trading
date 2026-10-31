#!/usr/bin/env bash
# `goldpaper` for you on the VPS (installed as /usr/local/sbin/goldpaper by deploy/install.sh).
#
#   sudo goldpaper notify list                 read the messages waiting in the outbox
#   sudo goldpaper notify-test                 send one test email (subject 'goldpaper test') and wait for it
#   sudo goldpaper notify skip NAME            set aside one waiting message Gmail keeps refusing (kept in sent/)
#   sudo goldpaper health --no-alerts          print the health checks (JSON)
#   sudo goldpaper token expires-on 2027-10-31 record when the Claude login token expires
#   sudo goldpaper source resume src_app       clear a paused source after you have checked it
#   sudo goldpaper scoreboard                  the scoreboard as of now
#
# It runs the CLI of the current release as a service user (never as root), with the admin config. Commands that
# change what the system may do (token, source resume, budget clear-stop, verify-chain) run as 'goldpaper-writer',
# the store writer's own user: the writer lets only that user clear a stop, resume a source or record the chain
# check (each service user may write only its own kind of rows). Everything else runs as 'goldpaper-sender'.
# Jobs that need their own user or secret (backup, the daily run) are started through systemd instead:
#   sudo systemctl start goldpaper-backup.service
set -Eeuo pipefail
[[ $EUID -eq 0 ]] || { printf 'run with sudo\n' >&2; exit 2; }
user=goldpaper-sender
case "${1:-}" in
    token|source|budget|verify-chain) user=goldpaper-writer ;;
esac
exec runuser -u "$user" -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 \
    GOLDPAPER_CONFIG=/etc/goldpaper/config.toml GOLDPAPER_NOTIFIER=outbox \
    /opt/goldpaper/current/.venv/bin/python -I -m goldpaper.cli "$@"
