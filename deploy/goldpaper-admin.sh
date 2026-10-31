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
# The current release's CLI as a service user, never root: token, source, budget and verify-chain as goldpaper-writer
# (the writer lets only it write those rows), everything else as goldpaper-sender. Jobs with their own user or secret
# start through systemd: sudo systemctl start goldpaper-backup.service
set -Eeuo pipefail
[[ $EUID -eq 0 ]] || { printf 'run with sudo\n' >&2; exit 2; }
user=goldpaper-sender
case "${1:-}" in
    token|source|budget|verify-chain) user=goldpaper-writer ;;
esac
exec runuser -u "$user" -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 \
    GOLDPAPER_CONFIG=/etc/goldpaper/config.toml GOLDPAPER_NOTIFIER=outbox \
    /opt/goldpaper/current/.venv/bin/python -I -m goldpaper.cli "$@"
