#!/usr/bin/env bash
# Enter one secret on the VPS (PHASE1 Install: "You enter the tokens on the VPS; they never go in the repo").
#
#   sudo deploy/set-secret.sh claude_oauth_token        then paste the token from `claude setup-token`, press Enter
#
# The value is read from the terminal without echo (or from stdin when piped) and written root-only (0600) to
# /etc/goldpaper/credentials/<name>. Only the one service that needs it loads it, with systemd LoadCredential=:
#   claude_oauth_token     goldpaper-run-daily/-retry (the agent)    from `claude setup-token` on your own device
#   healthchecks_ping_url  goldpaper-health                          https://hc-ping.com/<your check's id>
#   backup_age_recipient   goldpaper-backup                          the age PUBLIC key (age1...); never the private key
#   whatsapp_token         goldpaper-notify (the sender)             later, once you choose the WhatsApp sender
# The value is never printed, logged or put in a command line.
set -Eeuo pipefail
umask 077

CRED=/etc/goldpaper/credentials
NAMES=(claude_oauth_token healthchecks_ping_url backup_age_recipient whatsapp_token)

die() { printf 'STOPPED: %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run as root (sudo)."
[[ $# -eq 1 ]] || die "usage: $0 NAME   (one of: ${NAMES[*]})"
name=$1
ok=0
for n in "${NAMES[@]}"; do [[ $n == "$name" ]] && ok=1; done
[[ $ok -eq 1 ]] || die "unknown secret '$name' (one of: ${NAMES[*]})."

if [[ -t 0 ]]; then
    IFS= read -r -s -p "Value for $name (not shown): " value
    printf '\n' >&2
else
    IFS= read -r value || true
fi
value=${value//$'\r'/}
[[ -n $value ]] || die "empty value; nothing changed."
case $name in
    healthchecks_ping_url) [[ $value == https://* ]] || die "the ping URL must start with https://" ;;
    backup_age_recipient) [[ $value == age1* || $value == ssh-ed25519\ * || $value == ssh-rsa\ * ]] \
        || die "that is not an age public key (age1...); never enter the private key here." ;;
    claude_oauth_token) [[ $value != sk-ant-api* ]] || die "that looks like an API key; use the token from claude setup-token." ;;
esac

install -d -o root -g root -m 0700 "$CRED"
tmp=$(mktemp "$CRED/.$name.XXXXXX")
printf '%s\n' "$value" > "$tmp"
chmod 0600 "$tmp"
mv -f -- "$tmp" "$CRED/$name"
unset value
printf 'Saved %s (root-only). It is loaded by its service on the next start.\n' "$name" >&2
if [[ $name == claude_oauth_token ]]; then
    printf 'Now record its expiry date (one year from today): sudo goldpaper token expires-on YYYY-MM-DD\n' >&2
fi
