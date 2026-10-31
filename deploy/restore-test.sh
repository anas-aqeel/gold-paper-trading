#!/usr/bin/env bash
# The restore test (PHASE1: "A daily GitHub job restores the newest backup and re-checks the record chain").
# It runs where the age PRIVATE key is (the backup repo's GitHub job, or your own computer), never on the VPS.
#
#   deploy/restore-test.sh BACKUP.tar.gz.age IDENTITY_FILE
#
# Run it from a checkout of the same goldpaper release. It makes a hash-locked virtual environment in a temp folder
# (or uses $GOLDPAPER_VENV if set), decrypts the backup into a temp folder, runs SQLite's integrity check, checks every
# file against the backup's manifest, re-verifies the record chain, counts rows and prints the report as JSON.
# Exit 0 = passed; 1 = failed (the report says why). The decrypted copy is deleted at the end.
set -Eeuo pipefail
umask 077

die() { printf 'STOPPED: %s\n' "$*" >&2; exit 1; }
[[ $# -eq 2 ]] || die "usage: $0 BACKUP.tar.gz.age IDENTITY_FILE"
backup=$(readlink -f -- "$1")
identity=$(readlink -f -- "$2")
[[ -f $backup ]] || die "no backup file at $1"
[[ -f $identity ]] || die "no identity file at $2"
command -v age >/dev/null 2>&1 || die "age is not installed (Ubuntu: sudo apt install age; GitHub runner: apt-get install age)."

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

venv=${GOLDPAPER_VENV:-}
if [[ -z $venv ]]; then
    venv=$work/venv
    python3 -m venv "$venv"
    "$venv/bin/python" -m pip install --quiet --disable-pip-version-check --require-hashes --no-deps \
        -r "$repo/requirements.lock"
fi
export PYTHONPATH=$repo/src
"$venv/bin/python" -m goldpaper.cli restore-test "$backup" --identity "$identity" --work-dir "$work/restore"
