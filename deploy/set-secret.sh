#!/usr/bin/env bash
# Enter one secret on the VPS; it never goes in the repo, a log or a command line.
#
#   sudo /opt/goldpaper/current/deploy/set-secret.sh NAME     paste the value, press Enter (not shown)
#   sudo /opt/goldpaper/current/deploy/set-secret.sh --addresses
#                                         ask for [notifier] from and to (one plain email address each)
#
# NAME and the one service that loads it (LoadCredential=):
#   claude_oauth_token     goldpaper-run@     from `claude setup-token` on your own device
#   healthchecks_ping_url  goldpaper-health   https://hc-ping.com/<your check's id>
#   backup_age_recipient   goldpaper-backup   the age PUBLIC key (age1...), never the private key
#   gmail_app_password     goldpaper-notify   the 16-letter Google app password of the AI's own Gmail account
#   gold_api_key           goldpaper-backfill optional: a gold-api key for daily world gold history
# Values are written root-only (0600) to /etc/goldpaper/credentials/NAME. A new gmail_app_password lifts a hold on
# email and, with both addresses set, switches [notifier] adapter to "gmail_smtp"; check with: sudo goldpaper notify-test
#
# Sourced by install.sh: NAMES and the [notifier] helpers only (CONFIG is the admin TOML; the caller defines say).
# Only lines inside [notifier] count; a key is replaced where it stands (a duplicate TOML key would stop every service)
# and the file keeps its owner and mode. The addresses are personal data: nothing here prints them.
set -Eeuo pipefail

NAMES=(claude_oauth_token healthchecks_ping_url backup_age_recipient gmail_app_password gold_api_key)

# One plain email address (the same rule as goldpaper.output.notifier.EMAIL_ADDRESS): no name, no list, ASCII only.
EMAIL_RE='^[A-Za-z0-9_%+-]+(\.[A-Za-z0-9_%+-]+)*@([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$'

is_email() { [[ ${#1} -le 254 && $1 =~ $EMAIL_RE ]]; }

notifier_line() {  # key: the line number of 'key = ...' inside [notifier]; empty when there is none
    [[ -f $CONFIG ]] || return 0
    awk -v key="$1" '/^[[:space:]]*\[/ { inside = ($0 ~ /^[[:space:]]*\[notifier\][[:space:]]*(#.*)?$/) }
        inside && $0 ~ ("^[[:space:]]*" key "[[:space:]]*=") { print NR; exit }' "$CONFIG"
}

notifier_value() {  # key: its "..." value inside [notifier]; empty when absent or not a plain string
    local n
    n=$(notifier_line "$1")
    [[ -n $n ]] || return 0
    sed -n "${n}p" "$CONFIG" | sed -nE 's/^[^=]*=[[:space:]]*"([^"]*)"[[:space:]]*(#.*)?$/\1/p'
}

set_notifier_key() {  # key value: replace that line, else add it under [notifier], else add a [notifier] section
    local key=$1 value=$2 n edited
    n=$(notifier_line "$key")
    if [[ -n $n ]]; then
        edited=$(awk -v n="$n" -v line="$key = \"$value\"" 'NR == n {print line; next} {print}' "$CONFIG")
    elif grep -Eq '^[[:space:]]*\[notifier\][[:space:]]*(#.*)?$' "$CONFIG"; then
        edited=$(awk -v line="$key = \"$value\"" \
                 '{print} /^[[:space:]]*\[notifier\][[:space:]]*(#.*)?$/ && !done {print line; done = 1}' "$CONFIG")
    else
        edited=$(cat "$CONFIG"; printf '\n[notifier]\n%s = "%s"\n' "$key" "$value")
    fi
    printf '%s\n' "$edited" > "$CONFIG.tmp" && chown --reference="$CONFIG" "$CONFIG.tmp" \
        && chmod --reference="$CONFIG" "$CONFIG.tmp" && mv -f -- "$CONFIG.tmp" "$CONFIG"   # a full disk leaves it whole
}

interactive() { [[ -t 0 ]]; }   # someone can answer (the tests replace this)

ask_address() {  # key, what it is: ask until [notifier] key holds one plain address
    local key=$1 what=$2 value=""
    if is_email "$(notifier_value "$key")"; then return 0; fi
    if [[ -n $(notifier_line "$key") ]]; then
        say "[notifier] $key in $CONFIG is not one plain email address."
    fi
    if ! interactive; then
        say "Set [notifier] $key in $CONFIG: $what."
        return 0
    fi
    while :; do
        if ! IFS= read -r -p "Email address: $what? " value; then
            say "No address entered; set [notifier] $key in $CONFIG later."
            return 0
        fi
        value=${value#"${value%%[![:space:]]*}"}
        value=${value%"${value##*[![:space:]]}"}
        if is_email "$value"; then break; fi
        say "That is not one plain email address (like name@example.com: no name, no list); try again."
    done
    set_notifier_key "$key" "$value"
    say "Saved [notifier] $key in $CONFIG."
}

[[ ${BASH_SOURCE[0]} == "$0" ]] || return 0      # sourced: the helpers only

umask 077
# Fixed paths on the VPS; the overrides exist for the tests only (they run this script against a temp folder).
CRED=${GOLDPAPER_CREDENTIALS_DIR:-/etc/goldpaper/credentials}
CONFIG=${GOLDPAPER_CONFIG:-/etc/goldpaper/config.toml}
DATA=${GOLDPAPER_DATA_DIR:-/var/lib/goldpaper}
die() { printf 'STOPPED: %s\n' "$*" >&2; exit 1; }
say() { printf '%s\n' "$*" >&2; }

[[ $EUID -eq 0 ]] || die "run as root (sudo)."
[[ $# -eq 1 ]] || die "usage: $0 NAME | --addresses   (NAME: ${NAMES[*]})"
if [[ $1 == --addresses ]]; then
    ask_address from "the AI's own Gmail address, the sender (its app password is entered with set-secret.sh)"
    ask_address to "your own inbox, where the messages go (exactly one address)"
    exit 0
fi
name=$1
[[ " ${NAMES[*]} " == *" $name "* ]] || die "unknown secret '$name' (one of: ${NAMES[*]})."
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
[[ $name != claude_oauth_token ]] || say 'Now record its expiry date (one year from today): sudo goldpaper token expires-on YYYY-MM-DD'
[[ $name == gmail_app_password ]] || exit 0

rm -f -- "$DATA/outbox/attempts/held.json" "$DATA/outbox/attempts/channel.json"   # a new password lifts the hold
[[ -f $CONFIG ]] || { say "There is no $CONFIG yet: run the installer first."; exit 0; }
bad=0
for key in from to; do
    is_email "$(notifier_value "$key")" && continue
    bad=1
    what="your own inbox, one address"
    [[ $key == to ]] || what="the AI's own Gmail address, the sender"
    if [[ -n $(notifier_line "$key") ]]; then
        say "Email stays off: [notifier] $key in $CONFIG is not one plain email address. Put $what there."
    else
        say "Email stays off: [notifier] $key is not set in $CONFIG. Put $what there."
    fi
done
if [[ $bad -eq 1 ]]; then
    say "Then run this again (it switches email on), or: sudo $0 --addresses"
    exit 0
fi
case $(notifier_value adapter) in
    gmail_smtp) say "Email is on ([notifier] adapter = \"gmail_smtp\")." ;;
    ""|outbox) set_notifier_key adapter gmail_smtp
               say "Email is on: [notifier] adapter = \"gmail_smtp\" in $CONFIG." ;;
    *) say "[notifier] adapter is \"$(notifier_value adapter)\" in $CONFIG; left as it is (email needs \"gmail_smtp\")." ;;
esac
say 'Check delivery now: sudo goldpaper notify-test   (one email with the subject "goldpaper test")'
