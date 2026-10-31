#!/usr/bin/env bash
# Enter one secret on the VPS (PHASE1 Install: "You enter the tokens on the VPS; they never go in the repo").
#
#   sudo /opt/goldpaper/current/deploy/set-secret.sh claude_oauth_token    (or deploy/set-secret.sh in the checkout)
#                                                       then paste the token from `claude setup-token`, press Enter
#
# The value is read from the terminal without echo (or from stdin when piped) and written root-only (0600) to
# /etc/goldpaper/credentials/<name>. Only the one service that needs it loads it, with systemd LoadCredential=:
#   claude_oauth_token     goldpaper-run-daily/-retry (the agent)    from `claude setup-token` on your own device
#   healthchecks_ping_url  goldpaper-health                          https://hc-ping.com/<your check's id>
#   backup_age_recipient   goldpaper-backup                          the age PUBLIC key (age1...); never the private key
#   gmail_app_password     goldpaper-notify (the sender)             the Google app password of the AI's own Gmail
#                                                                    account: 16 letters (spaces are dropped)
# The value is never printed, logged or put in a command line.
#
# After gmail_app_password it also lifts a hold on email delivery (and the sender's pause after failed tries), and,
# when [notifier] from and to in /etc/goldpaper/config.toml are each one plain email address, switches [notifier]
# adapter from "outbox" to "gmail_smtp". Check with:
#   sudo goldpaper notify-test
# (WhatsApp was skipped for now; whatsapp_token comes back only if it is chosen later.)
set -Eeuo pipefail
umask 077

# Fixed paths on the VPS; the overrides exist for the tests only (they run this script against a temp folder).
CRED=${GOLDPAPER_CREDENTIALS_DIR:-/etc/goldpaper/credentials}
CONFIG=${GOLDPAPER_CONFIG:-/etc/goldpaper/config.toml}
DATA=${GOLDPAPER_DATA_DIR:-/var/lib/goldpaper}
NAMES=(claude_oauth_token healthchecks_ping_url backup_age_recipient gmail_app_password)

die() { printf 'STOPPED: %s\n' "$*" >&2; exit 1; }
say() { printf '%s\n' "$*" >&2; }
# shellcheck source=deploy/notifier-config.sh
source "$(dirname "${BASH_SOURCE[0]}")/notifier-config.sh"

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
    gmail_app_password)
        value=${value//[[:space:]]/}            # Google shows it as four groups of four letters
        if [[ $value =~ ^(sk-|AIza|ghp_|gho_|github_pat_|xox[abpr]-|ya29\.|AKIA|hc-ping|https?:) ]] \
           || [[ ${#value} -ge 20 && $value =~ [0-9_.-] ]]; then
            die "that looks like an API key or token, not a Gmail app password; nothing changed."
        fi
        [[ $value =~ ^[A-Za-z]{16}$ ]] \
            || die "a Gmail app password is 16 letters (Google shows it as four groups of four); nothing changed." ;;
esac

install -d -o root -g root -m 0700 "$CRED"
tmp=$(mktemp "$CRED/.$name.XXXXXX")
printf '%s\n' "$value" > "$tmp"
chmod 0600 "$tmp"
mv -f -- "$tmp" "$CRED/$name"
unset value
say "Saved $name (root-only). It is loaded by its service on the next start."
if [[ $name == claude_oauth_token ]]; then
    say 'Now record its expiry date (one year from today): sudo goldpaper token expires-on YYYY-MM-DD'
fi

if [[ $name == gmail_app_password ]]; then
    # A new password lifts a hold on delivery (a refused login stops all sending until you act) and the sender's pause.
    rm -f -- "$DATA/outbox/attempts/held.json" "$DATA/outbox/attempts/channel.json"
    bad=0
    for key in from to; do
        is_email "$(notifier_value "$key")" && continue
        bad=1
        what="your own inbox, one address"
        [[ $key == to ]] || what="the AI's own Gmail address, the sender"
        if [[ -n $(notifier_line "$key") ]]; then
            say "Email stays off: [notifier] $key in $CONFIG is not one plain email address (a WhatsApp number left"
            say "  from before?). Put $what there."
        else
            say "Email stays off: [notifier] $key is not set in $CONFIG. Put $what there."
        fi
    done
    if [[ ! -f $CONFIG ]]; then
        say "There is no $CONFIG yet: run the installer first."
    elif [[ $bad -eq 1 ]]; then
        say "Then run this again (it switches email on), or set [notifier] adapter = \"gmail_smtp\" yourself."
    else
        adapter=$(notifier_value adapter)
        case $adapter in
            gmail_smtp) say "Email is on ([notifier] adapter = \"gmail_smtp\")." ;;
            ""|outbox)
                set_notifier_key adapter gmail_smtp          # in place: the file keeps its owner and mode
                say "Email is on: [notifier] adapter = \"gmail_smtp\" in $CONFIG." ;;
            *) say "[notifier] adapter is \"$adapter\" in $CONFIG; left as it is (email needs \"gmail_smtp\")." ;;
        esac
        say 'Check delivery now: sudo goldpaper notify-test   (one email with the subject "goldpaper test")'
    fi
fi
