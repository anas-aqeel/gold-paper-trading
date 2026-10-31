#!/usr/bin/env bash
# The [notifier] section of the admin config: read and edit it. Sourced by deploy/install.sh and deploy/set-secret.sh
# (not run on its own). The caller sets CONFIG (the admin TOML) and defines say().
#
# Only lines inside [notifier] count: a `to = ...` in another section is not the recipient. An existing key is replaced
# where it stands (never added a second time: a duplicate TOML key would stop every service from loading the config),
# and the file is rewritten in place, so it keeps its owner and mode. The addresses are personal data: nothing here
# prints them.
set -Eeuo pipefail
[[ ${BASH_SOURCE[0]} != "$0" ]] || { printf 'source this file from install.sh or set-secret.sh\n' >&2; exit 2; }

# One plain email address (the same rule as goldpaper.output.notifier.email_problem): no name, no list, ASCII only.
EMAIL_RE='^[A-Za-z0-9_%+-]+(\.[A-Za-z0-9_%+-]+)*@([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$'
NOTIFIER_HEADER='^[[:space:]]*\[notifier\][[:space:]]*(#.*)?$'

is_email() {  # value: true when it is exactly one plain email address
    [[ ${#1} -le 254 && $1 =~ $EMAIL_RE ]]
}

notifier_line() {  # key: the line number of 'key = ...' inside [notifier]; empty when there is none
    [[ -f $CONFIG ]] || return 0
    awk -v key="$1" '
        /^[[:space:]]*\[/ { inside = ($0 ~ /^[[:space:]]*\[notifier\][[:space:]]*(#.*)?$/) }
        inside && $0 ~ ("^[[:space:]]*" key "[[:space:]]*=") { print NR; exit }' "$CONFIG"
}

notifier_value() {  # key: its "..." value inside [notifier]; empty when absent, empty or not a plain string
    local n
    n=$(notifier_line "$1")
    [[ -n $n ]] || return 0
    sed -n "${n}p" "$CONFIG" | sed -nE 's/^[^=]*=[[:space:]]*"([^"]*)"[[:space:]]*(#.*)?$/\1/p'
}

set_notifier_key() {  # key value: 'key = "value"' in [notifier]: replaces that line where it is, else goes right
    local key=$1 value=$2 n edited  # under the [notifier] header, else a [notifier] section is added at the end
    n=$(notifier_line "$key")
    if [[ -n $n ]]; then
        edited=$(awk -v n="$n" -v line="$key = \"$value\"" 'NR == n {print line; next} {print}' "$CONFIG")
    elif grep -Eq "$NOTIFIER_HEADER" "$CONFIG"; then
        edited=$(awk -v line="$key = \"$value\"" \
                 '{print} /^[[:space:]]*\[notifier\][[:space:]]*(#.*)?$/ && !done {print line; done = 1}' "$CONFIG")
    else
        edited=$(cat "$CONFIG"; printf '\n[notifier]\n%s = "%s"\n' "$key" "$value")
    fi
    printf '%s\n' "$edited" > "$CONFIG"
}

interactive() {  # true when someone can answer a question (the tests replace this)
    [[ -t 0 ]]
}

ask_address() {  # key, what it is: ask until [notifier] key holds one plain address (personal data: kept only there)
    local key=$1 what=$2 value=""
    if is_email "$(notifier_value "$key")"; then return 0; fi
    if [[ -n $(notifier_line "$key") ]]; then
        say "[notifier] $key in $CONFIG is not one plain email address (a WhatsApp number left from before?)."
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
