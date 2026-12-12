#!/usr/bin/env bash
# `sudo goldpaper ...` (deploy/README.md, Commands): the current release's CLI as a service user, never root.
set -Eeuo pipefail
[[ $EUID -eq 0 ]] || { printf 'run with sudo\n' >&2; exit 2; }
user=goldpaper-sender
case "${1:-}" in
    token|source|budget|verify-chain|period|review) user=goldpaper-writer ;;
    backfill) user=goldpaper-collector ;;   # fetches and stores prices, as the backfill unit does
esac
exec runuser -u "$user" -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 \
    GOLDPAPER_CONFIG=/etc/goldpaper/config.toml GOLDPAPER_NOTIFIER=outbox \
    /opt/goldpaper/current/.venv/bin/python -I -m goldpaper.cli "$@"
