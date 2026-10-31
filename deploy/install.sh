#!/usr/bin/env bash
# goldpaper installer and updater (PHASE1 "Install and updates"). Owner: builder 'ops'.
#
#   sudo deploy/install.sh            install, or update to, the reviewed tag checked out in this repo
#   sudo deploy/install.sh --check    only the checks before installing (nothing is changed)
#   sudo deploy/install.sh --allow-open-egress
#                                     also enable the predictor's run timers although its egress allowlist (the
#                                     drop-in deploy/egress/agent-egress.conf) is not installed: only for a first
#                                     run you watch. Without it the run timers stay off until the drop-in is in place.
#
# Run it on the VPS (Ubuntu 24.04) from a checkout of a reviewed, tagged release (the VPS has a read-only deploy key).
# It installs everything read-only and root-owned under /opt/goldpaper/releases/<tag>, with packages from the
# hash-locked list, creates the service users, folders, permissions and systemd units, runs the full test suite and
# the contract checks as an unprivileged user, and STOPS AT THE FIRST FAILURE, leaving the running release untouched.
#
# An update (an install when /opt/goldpaper/current exists) also: refuses while a predictor run is in progress, stops
# the timers, takes a backup, verifies the record chain, switches to the new release, migrates the store forward only,
# verifies the chain again and restarts the timers. Nothing here contains a secret, an email address, a phone number
# or a model name: you enter those on the VPS (deploy/set-secret.sh, /etc/goldpaper/config.toml). It asks for the two
# email addresses (the AI's Gmail sender and your inbox) when they are missing or not one plain address, and leaves
# [notifier] adapter on "outbox": email starts when you enter the Gmail app password
# (sudo /opt/goldpaper/current/deploy/set-secret.sh gmail_app_password).
set -Eeuo pipefail
umask 022

PREFIX=/opt/goldpaper
DATA=/var/lib/goldpaper
ETC=/etc/goldpaper
CRED=$ETC/credentials
UNIT_DIR=/etc/systemd/system
PYTHON=${GOLDPAPER_PYTHON:-python3.12}
GROUP=goldpaper
USERS=(goldpaper-collector goldpaper-writer goldpaper-agent goldpaper-sender)
SECRETS=(claude_oauth_token healthchecks_ping_url backup_age_recipient gmail_app_password)
NEWS_SOURCES=(src_brecorder src_app src_fed)
KEEP_RELEASES=3
MIN_SYSTEMD=249   # OnSuccess= in units

SRC=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
CHECK_ONLY=0
ALLOW_OPEN_EGRESS=0
RUN_TIMERS=(goldpaper-run-daily.timer goldpaper-run-retry.timer)
EGRESS_DROPINS=(/etc/systemd/system/goldpaper-run-daily.service.d/egress.conf
                /etc/systemd/system/goldpaper-run-retry.service.d/egress.conf)
REL=""
CREATED_REL=0
TIMERS_STOPPED=0
TIMERS_STARTED=0
PROMPTING=0
CLEANED_UP=0

say() { printf '%s\n' "$*" >&2 || true; }   # never fails: after an SSH drop the terminal is gone; clean up anyway

clean_up() {  # every stop (die, a failed command, an interrupt) runs this once, before exit 1
    trap '' INT TERM HUP                        # a second Ctrl-C does not cut the clean-up short
    [[ $CLEANED_UP -eq 0 ]] || return 0         # once: a failure after it (in the EXIT trap, say) does not repeat it
    CLEANED_UP=1
    local switched=0                            # 'current' points at the new release (also when stopped mid-switch)
    if [[ -n $REL && $(readlink -f "$PREFIX/current" || true) == "$REL" ]]; then switched=1; fi
    if [[ $switched -eq 0 && $CREATED_REL -eq 1 && -n $REL ]]; then
        say "Removing the half-installed release $REL; the running release is unchanged."
        chmod -R u+w "$REL" 2>/dev/null || true
        rm -rf -- "$REL" || say "Could not remove $REL: remove it before installing again."
    fi
    if [[ $TIMERS_STOPPED -eq 1 && $switched -eq 0 ]]; then
        say "Restarting the timers of the running release."
        systemctl start goldpaper.target || true
    fi
    if [[ $switched -eq 1 && $TIMERS_STARTED -eq 0 ]]; then
        say "The new release is in place but did not finish its checks: timers stay stopped. Read deploy/README.md"
        say "\"When an update stops\" before starting them again."
    fi
}
die() { say "STOPPED: $*"; clean_up; exit 1; }
on_error() {
    [[ $BASHPID -eq $$ ]] || exit 1             # inside $(...) (set -E): only the main script stops and cleans up
    say "STOPPED at line $1: '$2' failed."; clean_up; exit 1
}
trap 'on_error $LINENO "$BASH_COMMAND"' ERR
# Ctrl-C or an SSH drop (at the email prompt, say) cleans up like a failure; at a prompt, off the prompt's line first.
trap '[[ $PROMPTING -eq 0 ]] || say ""; die "interrupted."' INT TERM HUP

for arg in "$@"; do
    case $arg in
        --check) CHECK_ONLY=1 ;;
        --allow-open-egress) ALLOW_OPEN_EGRESS=1 ;;
        -h|--help) sed -n '2,22p' "${BASH_SOURCE[0]}"; exit 0 ;;
        *) die "unknown option $arg" ;;
    esac
done

# The [notifier] helpers (is_email, notifier_value, set_notifier_key, ask_address) act on CONFIG.
CONFIG=$ETC/config.toml
# shellcheck source=deploy/notifier-config.sh
source "$SRC/deploy/notifier-config.sh"

as_user() {  # run the goldpaper CLI of the new release as one service user, with the admin config
    local user=$1; shift
    runuser -u "$user" -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 GOLDPAPER_CONFIG="$ETC/config.toml" \
        GOLDPAPER_NOTIFIER=outbox "$REL/.venv/bin/python" -I -m goldpaper.cli "$@"
}

# ------------------------------------------------------------------ 1. checks before anything changes
[[ $EUID -eq 0 ]] || die "run as root (sudo deploy/install.sh)."
for cmd in "$PYTHON" git systemctl systemd-analyze runuser useradd groupadd install tar age; do
    command -v "$cmd" >/dev/null 2>&1 || die "'$cmd' is missing. Ubuntu: sudo apt install python3.12 python3.12-venv git age"
done
"$PYTHON" -c 'import sys, venv; assert sys.version_info >= (3, 11)' 2>/dev/null \
    || die "$PYTHON must be 3.11 or newer with venv (sudo apt install python3.12-venv)."
sd_version=$(systemctl --version | awk 'NR==1 {print $2}')
[[ $sd_version =~ ^[0-9]+$ && $sd_version -ge $MIN_SYSTEMD ]] || die "systemd $MIN_SYSTEMD or newer is needed."
TAG=$(git -C "$SRC" describe --exact-match --tags HEAD 2>/dev/null) \
    || die "HEAD is not a tagged release. Check out the reviewed tag first (git checkout <tag>)."
[[ $TAG =~ ^[A-Za-z0-9._-]{1,64}$ ]] || die "unexpected tag name '$TAG'."
[[ -z $(git -C "$SRC" status --porcelain --untracked-files=no) ]] \
    || die "the checkout has local changes; install only the reviewed tag as it is."
REL=$PREFIX/releases/$TAG
[[ ! -e $REL ]] || die "release $TAG is already installed at $REL."
UPDATE=0
if [[ -L $PREFIX/current ]]; then
    UPDATE=1
    PREV=$(readlink -f "$PREFIX/current")
    if systemctl is-active --quiet goldpaper-run-daily.service goldpaper-run-retry.service; then
        die "a predictor run is in progress; update after it has finished (after 21:00 PKT is safest)."
    fi
fi
say "Installing goldpaper $TAG from $SRC ($([[ $UPDATE -eq 1 ]] && echo "update from $PREV" || echo "first install"))."
if [[ $CHECK_ONLY -eq 1 ]]; then
    say "Checks passed; nothing was changed (--check)."
    exit 0
fi

# ------------------------------------------------------------------ 2. users, group, folders
getent group "$GROUP" >/dev/null || groupadd --system "$GROUP"
for u in "${USERS[@]}"; do
    id -u "$u" >/dev/null 2>&1 || useradd --system --gid "$GROUP" --home-dir /nonexistent --no-create-home \
        --shell /usr/sbin/nologin "$u"
done

d() { install -d -o "$1" -g "$GROUP" -m "$2" "$3"; }   # owner, mode, path
d root 0750 "$DATA"
d goldpaper-writer 2750 "$DATA/store"          # the store: only the writer writes it
d goldpaper-writer 2750 "$DATA/backups"        # encrypted backups; latest.tar.gz.age is what the GitHub job pulls
d goldpaper-collector 2750 "$DATA/raw"
d goldpaper-collector 2750 "$DATA/articles"    # article text, 90 days, never backed up (Q6)
d goldpaper-agent 2750 "$DATA/packs"
d goldpaper-agent 2750 "$DATA/runs"
d goldpaper-agent 0700 "$DATA/agent"           # a fresh CLAUDE_CONFIG_DIR per run, wiped after archiving
d root 0750 "$DATA/outbox"
for sub in queue tmp alerts keys; do d root 2770 "$DATA/outbox/$sub"; done   # every producer queues here
d goldpaper-sender 2750 "$DATA/outbox/sent"
d goldpaper-sender 2750 "$DATA/outbox/attempts"
d root 3770 "$DATA/locks"                       # one lock file per job; sticky: no one removes another's
install -d -o root -g "$GROUP" -m 0750 "$ETC"
install -d -o root -g root -m 0700 "$CRED"
install -d -o root -g root -m 0755 "$PREFIX" "$PREFIX/releases"

# ------------------------------------------------------------------ 3. the release, read-only, hash-locked packages
CREATED_REL=1
install -d -o root -g root -m 0755 "$REL"
git -C "$SRC" archive --format=tar "$TAG" | tar -x --no-same-owner -C "$REL"
chmod -R a+rX,go-w "$REL"                      # readable by the service users (your tools included), writable by none
sed -i -E "s/^RELEASE_TAG = .*/RELEASE_TAG = \"$TAG\"  # stamped by deploy\/install.sh/" "$REL/src/goldpaper/__init__.py"
"$PYTHON" -m venv "$REL/.venv"
"$REL/.venv/bin/python" -m pip install --quiet --no-cache-dir --disable-pip-version-check --require-hashes \
    --no-deps -r "$REL/requirements.lock"
site=$("$REL/.venv/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
printf '%s\n' "$REL/src" > "$site/goldpaper-src.pth"   # the package is used from src/ (no build backend needed)
"$REL/.venv/bin/python" -I -c 'import goldpaper.cli' || die "the new release does not import."
"$REL/.venv/bin/python" -m compileall -q "$REL/src" "$site" >/dev/null

# ------------------------------------------------------------------ 4. tests and contract checks (stop on failure)
TESTDIR=$(mktemp -d /tmp/goldpaper-test.XXXXXX)
cleanup_tests() { rm -rf -- "$TESTDIR"; }
trap cleanup_tests EXIT
"$PYTHON" -m venv "$TESTDIR/venv"
"$TESTDIR/venv/bin/python" -m pip install --quiet --no-cache-dir --disable-pip-version-check --require-hashes \
    --no-deps -r "$REL/requirements-dev.lock"
chmod -R a+rX "$TESTDIR"
install -d -o nobody -m 0700 "$TESTDIR/home"
say "Running the test suite as 'nobody' (no network, no secrets)..."
(cd "$REL" && runuser -u nobody -- env -i PATH=/usr/bin:/bin HOME="$TESTDIR/home" LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 "$TESTDIR/venv/bin/python" -m pytest -q -p no:cacheprovider "$REL/tests") \
    || die "the tests failed; nothing was switched. The release folder is removed."
(cd "$REL" && runuser -u nobody -- env -i PATH=/usr/bin:/bin HOME="$TESTDIR/home" \
    "$TESTDIR/venv/bin/python" -I "$REL/tests/contract/check_contracts.py") \
    || die "the contract checks failed; nothing was switched."
install -d -m 0755 "$TESTDIR/units"                # the units as they will run, pointed at this release
for unit in "$REL"/deploy/systemd/goldpaper*; do
    sed "s#/opt/goldpaper/current#$REL#g" "$unit" > "$TESTDIR/units/$(basename "$unit")"
done
verify_out=$(systemd-analyze verify --man=no "$TESTDIR"/units/goldpaper* 2>&1) \
    || die "a systemd unit does not verify: $verify_out"
[[ -z $verify_out ]] || die "systemd-analyze warns about a unit (a warning means a line is ignored): $verify_out"
chown -R root:root "$REL"
chmod -R a-w "$REL"                             # read-only and admin-owned (agent_home included)

# ------------------------------------------------------------------ 5. admin config and secrets (never overwritten)
if [[ ! -f $ETC/config.toml ]]; then
    install -o root -g "$GROUP" -m 0640 "$REL/deploy/config.example.toml" "$ETC/config.toml"
    say "Wrote $ETC/config.toml from the example: set [agent] model before the first run."
fi
# Email through Gmail: the two addresses go only into the admin config. The adapter stays "outbox" until the app
# password is entered (set-secret.sh gmail_app_password switches it on and lifts any hold). An address that is set but
# is not one plain address (a WhatsApp number from the old design, say) is asked for again and replaced in place.
PROMPTING=1
ask_address from "the AI's own Gmail address, the sender (its app password is entered with set-secret.sh)"
ask_address to "your own inbox, where the messages go (exactly one address)"
PROMPTING=0
missing=()
for s in "${SECRETS[@]}"; do
    [[ -f $CRED/$s ]] || install -o root -g root -m 0600 /dev/null "$CRED/$s"   # empty = not set (read_secret)
    [[ -s $CRED/$s ]] || missing+=("$s")
done

# ------------------------------------------------------------------ 6. update: stop, back up, verify (old release)
if [[ $UPDATE -eq 1 ]]; then
    say "Stopping the timers..."
    systemctl stop goldpaper.target
    TIMERS_STOPPED=1
    for _ in $(seq 1 60); do      # let running jobs (not the writer) finish, at most 5 minutes
        busy=$(systemctl list-units --type=service --state=activating,active --no-legend 'goldpaper-*' \
               | awk '{print $1}' | grep -v '^goldpaper-writer.service$' || true)
        [[ -z $busy ]] && break
        sleep 5
    done
    [[ -z ${busy:-} ]] || die "jobs still running after 5 minutes: $busy"
    say "Backing up before the update..."
    systemctl start goldpaper-backup.service || die "the backup before the update failed (is backup_age_recipient set?)."
    say "Verifying the record chain before the update..."
    systemctl start goldpaper-verify-chain.service || die "the record chain check failed; not updating. Look at it first."
fi

# ------------------------------------------------------------------ 7. units, switch, migrate forward, verify, start
for f in "$UNIT_DIR"/goldpaper*; do                 # remove units the new release no longer ships
    [[ -f $f ]] || continue
    [[ -f $REL/deploy/systemd/$(basename "$f") ]] || rm -f -- "$f"
done
install -o root -g root -m 0644 "$REL"/deploy/systemd/goldpaper* "$UNIT_DIR"/
systemctl daemon-reload

ln -sfn "$REL" "$PREFIX/current.new"
mv -T "$PREFIX/current.new" "$PREFIX/current"
say "Switched $PREFIX/current to $TAG."

systemctl stop goldpaper-writer.service 2>/dev/null || true
say "Migrating the store forward (never backwards)..."
as_user goldpaper-writer init-db
systemctl enable goldpaper.target goldpaper-writer.service >/dev/null
systemctl start goldpaper-writer.service
for _ in $(seq 1 20); do [[ -S /run/goldpaper/writer.sock ]] && break; sleep 0.5; done
[[ -S /run/goldpaper/writer.sock ]] || die "the store writer did not start (journalctl -u goldpaper-writer)."
say "Verifying the record chain after the update..."
systemctl start goldpaper-verify-chain.service || die "the record chain check failed after the migration."

timers=()
for t in "$REL"/deploy/systemd/*.timer; do
    name=$(basename "$t")
    [[ $name == *@.timer ]] && continue
    timers+=("$name")
done
for s in "${NEWS_SOURCES[@]}"; do timers+=("goldpaper-news@$s.timer"); done
# GO-LIVE BLOCKER (PHASE1 Guardrails): the predictor's sessions may reach only Anthropic's hosts, through a local
# proxy, with everything else blocked. Until that drop-in is installed for both run units, their timers stay off.
egress_missing=()
for d in "${EGRESS_DROPINS[@]}"; do [[ -f $d ]] || egress_missing+=("$d"); done
if [[ ${#egress_missing[@]} -gt 0 ]]; then
    if [[ $ALLOW_OPEN_EGRESS -eq 1 ]]; then
        say "WARNING: the predictor's egress allowlist is NOT installed (${egress_missing[*]}); its sessions can reach"
        say "WARNING: the whole internet. Run timers enabled anyway (--allow-open-egress): watch the first runs."
    else
        say "The predictor's egress allowlist is not installed (${egress_missing[*]}): the daily and retry run timers"
        say "stay OFF. Install deploy/egress/agent-egress.conf as those drop-ins once the local proxy is approved"
        say "(deploy/README.md \"Egress\"), or re-run with --allow-open-egress for a run you watch."
        keep=()
        for t in "${timers[@]}"; do
            [[ " ${RUN_TIMERS[*]} " == *" $t "* ]] || keep+=("$t")
        done
        timers=("${keep[@]}")
        systemctl disable --now "${RUN_TIMERS[@]}" >/dev/null 2>&1 || true
    fi
fi
systemctl enable "${timers[@]}" goldpaper-notify.path >/dev/null
systemctl start goldpaper.target
TIMERS_STARTED=1

# ------------------------------------------------------------------ 8. tidy up and tell you what is left to do
mapfile -t old < <(find "$PREFIX/releases" -mindepth 1 -maxdepth 1 -type d ! -name '.*' -printf '%T@ %p\n' \
                   | sort -n | awk '{print $2}' | grep -v -x -F "$REL" | head -n -$((KEEP_RELEASES - 1)) || true)
for o in "${old[@]}"; do
    [[ -n $o && $o != "$(readlink -f "$PREFIX/current")" ]] || continue
    chmod -R u+w "$o" && rm -rf -- "$o"
done
install -o root -g root -m 0755 "$REL/deploy/goldpaper-admin.sh" /usr/local/sbin/goldpaper

say "Installed goldpaper $TAG. Timers: $(systemctl list-timers --no-legend 'goldpaper-*' | wc -l) active."
if [[ ${#missing[@]} -gt 0 ]]; then
    say "Still to enter on the VPS (sudo $PREFIX/current/deploy/set-secret.sh NAME): ${missing[*]}"
fi
if [[ ! -s $CRED/gmail_app_password ]]; then
    say "Email: messages wait in the outbox until you enter the Gmail app password of the AI's account:"
    say "  sudo $PREFIX/current/deploy/set-secret.sh gmail_app_password"
    say "  (with [notifier] from and to set, [notifier] adapter then becomes \"gmail_smtp\")"
    if [[ $(notifier_value adapter) == gmail_smtp ]]; then
        say "WARNING: [notifier] adapter is already \"gmail_smtp\" without the app password: the sender stops with"
        say "'not configured' and every message stays queued until you enter it."
    fi
fi
say "Check email delivery: sudo goldpaper notify-test   (one email with the subject \"goldpaper test\")"
grep -Eq '^[[:space:]]*model[[:space:]]*=' "$ETC/config.toml" \
    || say "Set [agent] model in $ETC/config.toml (the most capable model on your plan); runs refuse to start without it."
say "Enter the Claude token's expiry date: sudo goldpaper token expires-on YYYY-MM-DD"
