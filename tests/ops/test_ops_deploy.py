"""deploy/: the systemd units and timers parse and verify, follow the rules (own user per role, hardening, minimal
writable paths, own secret only, PHASE1 schedules), call real CLI commands, and the scripts pass shellcheck (or
bash -n when shellcheck is not installed)."""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import pytest

from goldpaper import cli

REPO = Path(__file__).resolve().parents[2]
DEPLOY = REPO / "deploy"
UNITS = DEPLOY / "systemd"
SCRIPTS = sorted(DEPLOY.glob("*.sh"))
PY = "/opt/goldpaper/current/.venv/bin/python -I -m goldpaper.cli"
USERS = {"goldpaper-collector", "goldpaper-writer", "goldpaper-agent", "goldpaper-sender"}
DATA = "/var/lib/goldpaper"
SYSTEMD_ANALYZE = shutil.which("systemd-analyze")


def parse_unit(path: Path) -> dict[str, dict[str, list[str]]]:
    """A systemd unit file → {section: {key: [values]}} (keys may repeat, as systemd allows). Strict: every
    non-comment line is a [Section] or Key=Value inside a section."""
    out: dict[str, dict[str, list[str]]] = {}
    section = None
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        m = re.fullmatch(r"\[([A-Za-z]+)\]", line)
        if m:
            section = m.group(1)
            out.setdefault(section, defaultdict(list))
            continue
        m = re.fullmatch(r"([A-Za-z][A-Za-z0-9]*)=(.*)", line)
        assert m and section, f"{path.name}:{n}: not 'Key=Value' in a section: {raw!r}"
        out[section][m.group(1)].append(m.group(2))
    return out


def units(suffix: str) -> dict[str, dict]:
    return {p.name: parse_unit(p) for p in sorted(UNITS.glob(f"*{suffix}"))}


SERVICES, TIMERS = units(".service"), units(".timer")


def one(unit: dict, section: str, key: str) -> str | None:
    vals = unit.get(section, {}).get(key, [])
    return vals[-1] if vals else None


# ------------------------------------------------------------------ parsing and systemd-analyze

def test_every_unit_file_parses():
    files = [p for p in UNITS.iterdir() if p.is_file()]
    assert files and all(p.suffix in (".service", ".timer", ".path", ".target", ".slice") for p in files)
    for p in files:
        parse_unit(p)
    assert len(SERVICES) >= 15 and len(TIMERS) >= 13


def _verify(folder: Path) -> subprocess.CompletedProcess:
    return subprocess.run([SYSTEMD_ANALYZE, "verify", "--man=no", *sorted(str(p) for p in folder.iterdir())],
                          capture_output=True, text=True, timeout=120)


@pytest.mark.skipif(not SYSTEMD_ANALYZE, reason="systemd-analyze not installed (the parser test above still runs)")
def test_systemd_analyze_verify(tmp_path):
    """The units as they will run, with the install path pointed at this checkout's Python (verify checks that the
    ExecStart program exists). A deliberately broken copy must fail, so the check is known to bite."""
    good = tmp_path / "good"
    good.mkdir()
    for p in UNITS.iterdir():
        (good / p.name).write_text(p.read_text().replace("/opt/goldpaper/current/.venv/bin/python", sys.executable))
    r = _verify(good)
    assert r.returncode == 0 and r.stderr.strip() == "", r.stderr
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "goldpaper-run-retry.timer").write_text(
        (UNITS / "goldpaper-run-retry.timer").read_text().replace("18:40:00", "18:40,19:20:00"))
    (bad / "goldpaper-run-retry.service").write_text((good / "goldpaper-run-retry.service").read_text())
    r = _verify(bad)
    assert r.returncode != 0 or "Failed to parse calendar specification" in r.stderr


# ------------------------------------------------------------------ services follow the rules

def test_every_service_runs_as_its_role_and_is_hardened():
    for name, u in SERVICES.items():
        s = u["Service"]
        assert one(u, "Service", "User") in USERS, f"{name}: never root, one of the four service users"
        assert one(u, "Service", "Group") == "goldpaper"
        for key, want in (("NoNewPrivileges", "yes"), ("ProtectSystem", "strict"), ("PrivateTmp", "yes"),
                          ("ProtectHome", "yes"), ("PrivateDevices", "yes"), ("CapabilityBoundingSet", ""),
                          ("UMask", "0027"), ("SystemCallFilter", "@system-service"), ("Slice", "goldpaper.slice")):
            assert one(u, "Service", key) == want, f"{name}: {key}"
        fams = one(u, "Service", "RestrictAddressFamilies").split()
        assert set(fams) <= {"AF_UNIX", "AF_INET", "AF_INET6"} and "AF_UNIX" in fams, name
        rw = " ".join(s["ReadWritePaths"]).split()
        assert rw and all(p.startswith(DATA + "/") for p in rw), f"{name}: writable paths only under {DATA}"
        if one(u, "Service", "PrivateNetwork") == "yes":
            assert fams == ["AF_UNIX"] and one(u, "Service", "IPAddressDeny") == "any"
        if one(u, "Service", "Type") == "oneshot":
            assert one(u, "Service", "TimeoutStartSec"), f"{name}: a maximum run time"
            assert one(u, "Service", "SuccessExitStatus") == "3", f"{name}: 'skipped' is not a failure"
        if name != "goldpaper-alert@.service":
            assert one(u, "Unit", "OnFailure") == "goldpaper-alert@%n.service", f"{name}: alerts on failure"


def test_each_job_calls_a_real_cli_command():
    parser = cli.build_parser()
    for name, u in SERVICES.items():
        for cmd in u["Service"]["ExecStart"]:
            assert cmd.startswith(PY + " "), f"{name}: runs the installed release with python -I"
            argv = [a.replace("%i", "src_app").replace("%n", "x.service") for a in cmd[len(PY) + 1:].split()]
            args = parser.parse_args(argv)
            assert args.command in cli.COMMANDS, name


def test_writable_paths_are_minimal_per_role():
    def rw(name):
        return set(" ".join(SERVICES[name]["Service"]["ReadWritePaths"]).split())
    assert rw("goldpaper-writer.service") == {f"{DATA}/store", f"{DATA}/locks"}
    assert rw("goldpaper-backup.service") == {f"{DATA}/backups", f"{DATA}/locks"}
    assert f"{DATA}/store" not in set().union(*(rw(n) for n in SERVICES if n != "goldpaper-writer.service"))
    agent = rw("goldpaper-run-daily.service")
    assert agent == rw("goldpaper-run-retry.service")
    assert {f"{DATA}/packs", f"{DATA}/runs", f"{DATA}/agent", f"{DATA}/outbox/queue"} <= agent
    assert f"{DATA}/outbox/sent" not in " ".join(agent) and f"{DATA}/outbox" not in agent
    assert rw("goldpaper-notify.service") == {f"{DATA}/outbox", f"{DATA}/locks"}   # only the sender moves messages


def test_each_service_loads_only_its_own_secret():
    creds = {n: [c.split(":")[0] for c in u["Service"].get("LoadCredential", [])] for n, u in SERVICES.items()}
    holders = defaultdict(set)
    for n, cs in creds.items():
        for c in cs:
            holders[c].add(n)
    assert holders == {
        "claude_oauth_token": {"goldpaper-run-daily.service", "goldpaper-run-retry.service"},
        "healthchecks_ping_url": {"goldpaper-health.service"},
        "backup_age_recipient": {"goldpaper-backup.service"},
        "gmail_app_password": {"goldpaper-notify.service"},     # the sender, and only it (email through Gmail)
    }
    for n, u in SERVICES.items():
        for c in u["Service"].get("LoadCredential", []):
            name, path = c.split(":", 1)
            assert path == f"/etc/goldpaper/credentials/{name}"


def test_producers_queue_in_the_outbox_and_only_the_sender_delivers():
    for n, u in SERVICES.items():
        env = u["Service"].get("Environment", [])
        assert "GOLDPAPER_CONFIG=/etc/goldpaper/config.toml" in env, n
        pinned = "GOLDPAPER_NOTIFIER=outbox" in env
        if n in ("goldpaper-notify.service", "goldpaper-writer.service"):
            assert not pinned
        else:
            assert pinned, f"{n}: a producer never holds a delivery adapter"


def test_agent_units():
    for n in ("goldpaper-run-daily.service", "goldpaper-run-retry.service"):
        u = SERVICES[n]
        assert one(u, "Service", "User") == "goldpaper-agent"
        assert one(u, "Service", "KillMode") == "control-group"
        assert "MemoryDenyWriteExecute" not in u["Service"]
        assert "IPAddressDeny" not in u["Service"]          # the egress drop-in adds it once the proxy exists
        assert "egress" in (UNITS / n).read_text().lower()
    others = [n for n in SERVICES if not n.startswith("goldpaper-run-")]
    assert all(one(SERVICES[n], "Service", "MemoryDenyWriteExecute") == "yes" for n in others)
    egress = parse_unit(DEPLOY / "egress" / "agent-egress.conf")
    assert egress["Service"]["IPAddressDeny"] == ["any"] and egress["Service"]["IPAddressAllow"] == ["localhost"]


def test_the_collector_resolves_after_each_tt_bar_reading():
    u = SERVICES["goldpaper-collect-live-gold-rate.service"]
    assert one(u, "Unit", "OnSuccess") == "goldpaper-resolve.service"
    assert one(SERVICES["goldpaper-writer.service"], "Service", "Type") == "simple"
    assert one(SERVICES["goldpaper-writer.service"], "Service", "RuntimeDirectory") == "goldpaper"


# ------------------------------------------------------------------ timers and PHASE1 schedules

def test_every_timer_has_its_service_and_belongs_to_the_target():
    for name, t in TIMERS.items():
        target = one(t, "Timer", "Unit") or name.replace(".timer", ".service")
        base = re.sub(r"@[^.]+\.service$", "@.service", target)
        assert base in SERVICES, f"{name} → {target}"
        assert one(t, "Install", "WantedBy") == "goldpaper.target" and one(t, "Unit", "PartOf") == "goldpaper.target"
        assert all(c.endswith("Asia/Karachi") or not re.search(r"\d\d:\d\d:\d\d \w", c)
                   for c in t["Timer"]["OnCalendar"])
    path = parse_unit(UNITS / "goldpaper-notify.path")
    assert path["Path"]["PathChanged"] == [f"{DATA}/outbox/queue"]


def test_persistent_only_for_idempotent_jobs():
    persistent = {n for n, t in TIMERS.items() if one(t, "Timer", "Persistent") == "true"}
    assert persistent == {"goldpaper-backup.timer", "goldpaper-verify-chain.timer", "goldpaper-resolve.timer",
                          "goldpaper-prune-articles.timer"}


def _next(spec: str, base: str, n: int) -> list[str]:
    r = subprocess.run([SYSTEMD_ANALYZE, "calendar", f"--iterations={n}", f"--base-time={base}", spec],
                       capture_output=True, text=True, timeout=30, check=True, env={"TZ": "UTC", "LANG": "C"})
    return re.findall(r"(?:Next elapse|Iteration #\d+): \w{3} (\S+ \S+) UTC", r.stdout)


@pytest.mark.skipif(not SYSTEMD_ANALYZE, reason="systemd-analyze not installed")
def test_schedules_match_phase1():
    cal = {n: t["Timer"]["OnCalendar"] for n, t in TIMERS.items()}
    # the daily run: 18:00 PKT (13:00 UTC) Mon–Sat; Sat 31 Oct → Mon 2 Nov (Sunday skipped)
    assert _next(cal["goldpaper-run-daily.timer"][0], "2026-10-31 14:00:00 UTC", 2) == \
        ["2026-11-02 13:00:00", "2026-11-03 13:00:00"]
    # the weekly summary: Sunday 19:00 PKT
    assert _next(cal["goldpaper-weekly.timer"][0], "2026-10-27 00:00:00 UTC", 1) == ["2026-11-01 14:00:00"]
    # world spot every 60 s, health every 15 min, backup hourly
    assert _next(cal["goldpaper-collect-gold-api.timer"][0], "2026-10-27 13:00:30 UTC", 2) == \
        ["2026-10-27 13:01:30", "2026-10-27 13:02:30"]       # at :30, never in the 18:00:00 cutoff second
    h = _next(cal["goldpaper-health.timer"][0], "2026-10-27 13:00:00 UTC", 4)
    assert h == ["2026-10-27 13:02:00", "2026-10-27 13:17:00", "2026-10-27 13:32:00", "2026-10-27 13:47:00"]
    assert _next(cal["goldpaper-backup.timer"][0], "2026-10-27 13:00:00 UTC", 2) == \
        ["2026-10-27 13:07:00", "2026-10-27 14:07:00"]
    # your price tools: the union of their calendars on Tue 27 Oct, 16:30–18:30 PKT, includes 17:55
    fires = sorted({x for spec in cal["goldpaper-collect-live-gold-rate.timer"]
                    for x in _next(spec, "2026-10-27 11:29:00 UTC", 12) if x <= "2026-10-27 13:30:00"})
    assert fires == ["2026-10-27 11:30:00", "2026-10-27 11:45:00", "2026-10-27 12:00:00", "2026-10-27 12:15:00",
                     "2026-10-27 12:30:00", "2026-10-27 12:45:00", "2026-10-27 12:55:00", "2026-10-27 13:00:00",
                     "2026-10-27 13:15:00", "2026-10-27 13:30:00"]
    # ...and hourly on Sunday
    sunday = sorted({x for spec in cal["goldpaper-collect-live-gold-rate.timer"]
                     for x in _next(spec, "2026-11-01 04:59:00 UTC", 3) if x < "2026-11-01 08:00:00"})
    assert sunday == ["2026-11-01 05:00:00", "2026-11-01 06:00:00", "2026-11-01 07:00:00"]
    # the retry slots end before 21:00 PKT
    retry = sorted(x for spec in cal["goldpaper-run-retry.timer"] for x in _next(spec, "2026-10-27 13:00:00 UTC", 1))
    assert retry == ["2026-10-27 13:40:00", "2026-10-27 14:20:00", "2026-10-27 15:00:00", "2026-10-27 15:40:00"]


def test_installer_enables_every_timer_and_creates_every_writable_folder():
    text = (DEPLOY / "install.sh").read_text()
    for src in ("src_brecorder", "src_app", "src_fed"):
        assert src in text
    rw = set()
    for u in SERVICES.values():
        rw |= set(" ".join(u["Service"]["ReadWritePaths"]).split())
    created = set(re.findall(r'"\$DATA/([a-z/]+)"', text))
    for sub in ("queue", "tmp", "alerts", "keys"):
        created.add(f"outbox/{sub}")
    missing = {p for p in rw if p.removeprefix(DATA + "/") not in created}
    assert missing == set(), "every ReadWritePaths= folder must exist before the unit starts"


# ------------------------------------------------------------------ scripts

@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_scripts_are_valid_shell(script):
    text = script.read_text()
    assert text.startswith("#!/usr/bin/env bash\n") and "set -Eeuo pipefail" in text
    checker = shutil.which("shellcheck")
    cmd = [checker, "-x", "-S", "warning", str(script)] if checker else ["bash", "-n", str(script)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


def _set_secret(tmp_path, name: str, value: str) -> subprocess.CompletedProcess:
    """deploy/set-secret.sh against a temp credentials folder, admin config and data folder (never /etc)."""
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "GOLDPAPER_CREDENTIALS_DIR": str(tmp_path / "cred"),
           "GOLDPAPER_CONFIG": str(tmp_path / "config.toml"), "GOLDPAPER_DATA_DIR": str(tmp_path / "data")}
    return subprocess.run(["bash", str(DEPLOY / "set-secret.sh"), name], input=value + "\n", env=env,
                          capture_output=True, text=True, timeout=30)


IS_ROOT = subprocess.run(["id", "-u"], capture_output=True, text=True).stdout.strip() == "0"


def test_set_secret_refuses_bad_input(tmp_path):
    """Run without root it stops before reading anything (and never echoes a value)."""
    r = _set_secret(tmp_path, "claude_oauth_token", "x")
    if not IS_ROOT:
        assert r.returncode == 1 and "run as root" in r.stderr
    r = _set_secret(tmp_path, "telegram_token", "x")
    assert r.returncode == 1 and "x\n" not in r.stdout
    r = _set_secret(tmp_path, "whatsapp_token", "x")                    # WhatsApp was skipped: not a secret here
    assert r.returncode == 1 and not (tmp_path / "cred" / "whatsapp_token").exists()


@pytest.mark.skipif(not IS_ROOT, reason="set-secret.sh runs as root only")
@pytest.mark.parametrize("value, says", [
    ("abcd efgh ijkl mno", "16 letters"),
    ("abcd efgh ijkl mnopq", "16 letters"),
    ("abcd 3fgh ijkl mnop", "16 letters"),
    ("sk-" + "ant-api03-" + "Q" * 30, "16 letters"),                   # an API key or token is never 16 letters
    ("AIza" + "SyA0b1c2d3e4f5g6h7i8j9k0l1m2n3o4p5q", "16 letters"),
    ("ghp_" + "a1" * 18, "16 letters"),
    ("ya29.a0AfH6SMB" + "x" * 20, "16 letters"),
])
def test_set_secret_refuses_anything_but_a_gmail_app_password(tmp_path, value, says):
    r = _set_secret(tmp_path, "gmail_app_password", value)
    assert r.returncode == 1 and says in r.stderr and "nothing changed" in r.stderr
    assert not (tmp_path / "cred" / "gmail_app_password").exists()
    assert value not in r.stdout + r.stderr and value.replace(" ", "") not in r.stdout + r.stderr


@pytest.mark.skipif(not IS_ROOT, reason="set-secret.sh runs as root only")
def test_set_secret_saves_the_gmail_app_password_and_turns_email_on(tmp_path):
    """Spaces are dropped; the file is 0600; the value is never shown; a hold on delivery is lifted; with both
    addresses set, [notifier] adapter goes from "outbox" to "gmail_smtp" in place (owner and mode kept)."""
    held = tmp_path / "data" / "outbox" / "attempts" / "held.json"
    held.parent.mkdir(parents=True)
    held.write_text('{"detail": "Gmail refused the login."}')
    cfg = tmp_path / "config.toml"
    cfg.write_text('[notifier]\nadapter = "outbox"\nfrom = "ai-sender@example.com"\nto = "you@example.org"\n\n'
                   '[run]\nmode = "live"\n')
    cfg.chmod(0o640)
    r = _set_secret(tmp_path, "gmail_app_password", "abcd efgh ijkl mnop")
    assert r.returncode == 0, r.stderr
    saved = tmp_path / "cred" / "gmail_app_password"
    assert saved.read_text() == "abcdefghijklmnop\n" and (saved.stat().st_mode & 0o777) == 0o600
    assert "abcd" not in r.stdout + r.stderr and not held.exists()
    assert 'adapter = "gmail_smtp"' in cfg.read_text() and (cfg.stat().st_mode & 0o777) == 0o640
    assert "sudo goldpaper notify-test" in r.stderr
    import tomllib
    assert tomllib.loads(cfg.read_text())["notifier"]["adapter"] == "gmail_smtp"
    # without the two addresses it saves the password but leaves the adapter on "outbox"
    cfg.write_text('[notifier]\nadapter = "outbox"\n')
    r = _set_secret(tmp_path, "gmail_app_password", "ABCDEFGHIJKLMNOP")
    assert r.returncode == 0 and 'adapter = "outbox"' in cfg.read_text()
    assert "Email stays off: [notifier] from is not set" in r.stderr and "[notifier] to is not set" in r.stderr


def _helpers(cfg: Path, body: str, *, answers: str | None = None) -> subprocess.CompletedProcess:
    """Run `body` in bash with deploy/notifier-config.sh sourced against the admin config `cfg` (as install.sh and
    set-secret.sh use it). With `answers`, ask_address reads them as typed at a terminal (the test has none)."""
    script = f"""set -Eeuo pipefail
CONFIG={cfg}
say() {{ printf '%s\\n' "$*" >&2; }}
source {DEPLOY / "notifier-config.sh"}
{"interactive() { return 0; }" if answers is not None else ""}
{body}
"""
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30, input=answers or "")


def test_installer_asks_for_both_addresses_and_leaves_the_outbox_on(tmp_path):
    """install.sh: the two addresses go only into the admin config ([notifier] from, to, added in place when missing;
    one plain address each); it never switches the adapter on itself (that happens when the app password is set)."""
    text = (DEPLOY / "install.sh").read_text()
    assert 'ask_address from "' in text and 'ask_address to "' in text
    assert text.index("ask_address from") < text.index("missing=()") < text.index('systemctl enable "${timers[@]}"')
    assert 'source "$SRC/deploy/notifier-config.sh"' in text and "CONFIG=$ETC/config.toml" in text
    assert "gmail_app_password" in text.split("SECRETS=(")[1].split(")")[0]
    assert "whatsapp_token" not in text
    assert not re.search(r"sed[^\n]*gmail_smtp", text) and "set_notifier_key adapter" not in text  # never email on
    cfg = tmp_path / "config.toml"
    cfg.write_text((DEPLOY / "config.example.toml").read_text())
    cfg.chmod(0o640)
    r = _helpers(cfg, """
for a in 'you@example.org' 'a.b+c@mail.example.org' 'Me <you@example.org>' 'a@example.org,b@example.org' \
         'you@example' 'you@example.org evil' "$(printf 'you@example.org\nBcc: x@example.net')" '+923001234567'; do
    if is_email "$a"; then echo "ok $a"; else echo "no"; fi
done
ask_address from "the sender"
is_email "$(notifier_value from)" || set_notifier_key from ai-sender@example.com
set_notifier_key to you@example.org
is_email "$(notifier_value to)" && echo has-to
""")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["ok you@example.org", "ok a.b+c@mail.example.org", "no", "no", "no", "no",
                                     "no", "no", "has-to"]
    assert "Set [notifier] from in" in r.stderr                         # no terminal: it says what to set
    import tomllib
    assert tomllib.loads(cfg.read_text())["notifier"] == {"adapter": "outbox", "from": "ai-sender@example.com",
                                                          "to": "you@example.org"}
    assert (cfg.stat().st_mode & 0o777) == 0o640


def _installer(tmp_path: Path, body: str) -> str:
    """A bash script with install.sh's own state, say/die, clean_up, on_error and traps (the [notifier] helpers
    sourced against a temp admin config, and systemctl replaced by a line in tmp_path/systemctl.log), then `body`.
    PREFIX is tmp_path and the release is tmp_path/releases/v0.1."""
    text = (DEPLOY / "install.sh").read_text()
    head = text[text.index('REL=""'):text.index('for arg in "$@"')]
    cfg = tmp_path / "config.toml"
    cfg.write_text('[notifier]\nadapter = "outbox"\n')
    return f"""set -Eeuo pipefail
{head}
CONFIG={cfg}
source {DEPLOY / "notifier-config.sh"}
SYSTEMCTL_LOG={tmp_path / "systemctl.log"}
systemctl() {{ printf '%s\\n' "$*" >> "$SYSTEMCTL_LOG"; }}
PREFIX={tmp_path}
REL={tmp_path / "releases" / "v0.1"}
{body}
say "NOT REACHED"
"""


def _systemctl_calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "systemctl.log"
    return log.read_text().splitlines() if log.exists() else []


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP], ids=["ctrl-c", "term", "hup"])
def test_an_interrupted_install_removes_its_half_built_release(tmp_path, sig):
    """Review finding 2 (31 Oct 2026): Ctrl-C at the email prompt (step 5, after the release folder was built) killed
    the installer without its clean-up, and the next run stopped with 'release ... is already installed'. Now an
    interrupt (Ctrl-C, TERM, or HUP when the SSH connection drops) cleans up like a failure: the half-built release
    is removed. It says 'STOPPED: interrupted.' (no line number: inside a trap $LINENO is 1). Waits at ask_address as
    at a terminal."""
    rel = tmp_path / "releases" / "v0.1"
    script = _installer(tmp_path, """interactive() { return 0; }
CREATED_REL=1
install -d "$REL/src"
say READY
ask_address from "the sender"
""")
    typed_r, typed_w = os.pipe()                                        # a terminal no one types into
    try:
        p = subprocess.Popen(["bash", "-c", script], stdin=typed_r, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             text=True)
        assert p.stderr.readline().strip() == "READY"
        assert rel.is_dir()
        p.send_signal(sig)
        rc = p.wait(timeout=30)
        err = p.stderr.read()
    finally:
        os.close(typed_r)
        os.close(typed_w)
    assert rc == 1, err
    assert "STOPPED: interrupted.\n" in err and "line" not in err and "NOT REACHED" not in err
    assert err.count("Removing the half-installed release") == 1
    assert not rel.exists() and rel.parent.is_dir()


def test_an_ssh_drop_at_the_email_prompt_still_cleans_up(tmp_path):
    """Review (31 Oct 2026): an SSH drop at the email prompt hangs up the terminal, so the installer gets SIGHUP and
    every write to the terminal fails. HUP was not trapped (killed with no clean-up), and a failed write in say would
    have stopped the clean-up at its first line. Now the half-built release is still removed and it exits 1."""
    import pty
    rel = tmp_path / "releases" / "v0.1"
    script = _installer(tmp_path, """interactive() { return 0; }
CREATED_REL=1
install -d "$REL/src"
say READY
ask_address from "the sender"
while :; do sleep 0.1; done     # read may see the hang-up before the signal: wait here for it
""")
    master, slave = pty.openpty()
    try:
        p = subprocess.Popen(["bash", "-c", script], stdin=slave, stdout=slave, stderr=slave)
    finally:
        os.close(slave)
    seen = b""
    while b"Email address" not in seen:                                 # at the prompt
        seen += os.read(master, 1024)
    assert b"READY" in seen and rel.is_dir()
    os.close(master)                                                    # the connection drops...
    p.send_signal(signal.SIGHUP)                                        # ...and the hang-up reaches the installer
    assert p.wait(timeout=30) == 1
    assert not rel.exists() and rel.parent.is_dir()


REMOVED = "Removing the half-installed release"
RESTARTED = "Restarting the timers of the running release."
STAY_STOPPED = "timers stay stopped"
SWITCH = 'ln -sfn "$REL" "$PREFIX/current"'


def _lines(start: str, end: str) -> str:
    """install.sh from the line that starts with `start` up to (not including) the line that starts with `end`."""
    text = (DEPLOY / "install.sh").read_text()
    i = text.index("\n" + start) + 1
    return text[i:text.index("\n" + end, i) + 1]


def _switch_and_start() -> str:
    """install.sh step 7: switch 'current' to the new release, then enable and start the timers."""
    return _lines('ln -sfn "$REL"', 'say "Switched') + _lines('systemctl enable "$', "# ---")


@pytest.mark.parametrize("state, stop, says", [
    # step 4, the tests failed: the release was built here, nothing was running (first install)
    ("CREATED_REL=1", 'die "the tests failed; nothing was switched. The release folder is removed."', {REMOVED}),
    # step 6 of an update, the backup or the chain check failed: the timers were stopped, nothing switched
    ("CREATED_REL=1 TIMERS_STOPPED=1", 'die "the backup before the update failed (is backup_age_recipient set?)."',
     {REMOVED, RESTARTED}),
    ("CREATED_REL=1 TIMERS_STOPPED=1", 'die "the record chain check failed; not updating. Look at it first."',
     {REMOVED, RESTARTED}),
    # step 7, after the switch: the new release stays, the timers stay stopped, and it says so
    (f"CREATED_REL=1 TIMERS_STOPPED=1; {SWITCH}",
     'die "the store writer did not start (journalctl -u goldpaper-writer)."', {STAY_STOPPED}),
    # the same on a first install: no timers ran before, none were started
    (f"CREATED_REL=1; {SWITCH}", 'die "the store writer did not start (journalctl -u goldpaper-writer)."',
     {STAY_STOPPED}),
    # step 1, this tag is already installed: that release is not this run's to remove
    ("CREATED_REL=0", 'die "release v0.1 is already installed at $REL."', set()),
    # a failed command (the ERR trap) runs the same clean-up
    ("CREATED_REL=1 TIMERS_STOPPED=1", "false", {REMOVED, RESTARTED}),
], ids=["tests-failed", "backup-failed", "chain-failed", "after-switch", "first-install-after-switch",
        "already-installed", "command-failed"])
def test_every_stop_runs_the_clean_up_once(tmp_path, state, stop, says):
    """Review (31 Oct 2026): die() only exited, so every stop after the release folder was made (step 3 on) left the
    half-built release (the next install stopped with 'already installed'), a failed backup or chain check during an
    update never restarted the running release's timers, and after the switch the 'timers stay stopped' warning was
    never printed. die, a failed command and an interrupt now run one clean_up, once, and exit 1."""
    rel = tmp_path / "releases" / "v0.1"
    (rel / "src").mkdir(parents=True)
    body = state + "\n" + stop + "\n"
    r = subprocess.run(["bash", "-c", _installer(tmp_path, body)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 1, r.stderr
    assert r.stderr.count("STOPPED") == 1 and "NOT REACHED" not in r.stderr
    for line in (REMOVED, RESTARTED, STAY_STOPPED):
        assert r.stderr.count(line) == (line in says), (line, r.stderr)
    assert rel.exists() is (REMOVED not in says) and rel.parent.is_dir()
    assert _systemctl_calls(tmp_path) == (["start goldpaper.target"] if RESTARTED in says else [])


def test_a_second_interrupt_does_not_cut_the_clean_up_short(tmp_path):
    """Ctrl-C pressed again while the clean-up restarts the running release's timers: the clean-up finishes, once."""
    rel = tmp_path / "releases" / "v0.1"
    script = _installer(tmp_path, """systemctl() { printf '%s\\n' "$*" >> "$SYSTEMCTL_LOG"; kill -INT $$; sleep 0.2; }
CREATED_REL=1
TIMERS_STOPPED=1
install -d "$REL/src"
die "the backup before the update failed (is backup_age_recipient set?)."
""")
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 1, r.stderr
    assert r.stderr.count("STOPPED") == 1 and "interrupted" not in r.stderr
    assert _systemctl_calls(tmp_path) == ["start goldpaper.target"] and not rel.exists()


def test_a_failure_after_the_clean_up_does_not_repeat_it(tmp_path):
    """The exit after a stop runs the EXIT trap (it removes the test folder); a command failing there fires the ERR
    trap: the clean-up has run and does not run again (the timers are restarted once)."""
    script = _installer(tmp_path, """cleanup_tests() { false; }
trap cleanup_tests EXIT
CREATED_REL=1
TIMERS_STOPPED=1
die "the backup before the update failed (is backup_age_recipient set?)."
""")
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 1, r.stderr
    assert r.stderr.count(RESTARTED) == 1 and _systemctl_calls(tmp_path) == ["start goldpaper.target"]


def test_a_release_that_cannot_be_removed_still_restarts_the_timers(tmp_path):
    """A failed removal says so and the clean-up goes on: the running release's timers are restarted."""
    script = _installer(tmp_path, """rm() { return 1; }
CREATED_REL=1
TIMERS_STOPPED=1
die "the backup before the update failed (is backup_age_recipient set?)."
""")
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 1, r.stderr
    assert "Could not remove" in r.stderr and r.stderr.count("STOPPED") == 1
    assert _systemctl_calls(tmp_path) == ["start goldpaper.target"]


def test_a_failed_command_substitution_stops_and_cleans_up_once(tmp_path):
    """Review (31 Oct 2026): with set -E the ERR trap also ran inside $(...), so a failure there (step 3, the new
    venv's site folder) stopped and cleaned up in the subshell and again in the script: two STOPPED, two removals."""
    rel = tmp_path / "releases" / "v0.1"
    script = _installer(tmp_path, f"""CREATED_REL=1
install -d "$REL/src"
{_lines("site=$(", "printf ")}""")
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 1, r.stderr
    assert r.stderr.count("STOPPED") == 1 and r.stderr.count(REMOVED) == 1, r.stderr
    assert not rel.exists() and "NOT REACHED" not in r.stderr


def test_a_failed_timer_count_does_not_stop_a_finished_install(tmp_path):
    """Review (31 Oct 2026): `systemctl list-timers` failing inside the last message's $(...) printed 'STOPPED' and
    'timers stay stopped' (the clean-up ran in the subshell) although the install had finished and started them."""
    rel = tmp_path / "releases" / "v0.1"
    script = _installer(tmp_path, f"""systemctl() {{
    printf '%s\\n' "$*" >> "$SYSTEMCTL_LOG"; [[ $1 != list-timers ]]
}}
TAG=v0.1
CREATED_REL=1
TIMERS_STOPPED=1
install -d "$REL/src"
timers=(goldpaper-backup.timer)
{_switch_and_start()}{_lines('say "Installed goldpaper', "if ")}exit 0
""")
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert "Installed goldpaper v0.1. Timers: 0 active." in r.stderr
    assert "STOPPED" not in r.stderr and STAY_STOPPED not in r.stderr and REMOVED not in r.stderr, r.stderr
    assert rel.is_dir()


def test_a_failure_after_the_timers_started_does_not_say_they_stay_stopped(tmp_path):
    """Review (31 Oct 2026): a stop in step 8 (after step 7 started the timers) said 'timers stay stopped'. Now it
    says that only while they are: the new release stays, nothing is removed or restarted."""
    rel = tmp_path / "releases" / "v0.1"
    script = _installer(tmp_path, f"""CREATED_REL=1
TIMERS_STOPPED=1
install -d "$REL/src"
timers=(goldpaper-backup.timer)
{_switch_and_start()}false
""")
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 1, r.stderr
    assert r.stderr.count("STOPPED") == 1
    assert STAY_STOPPED not in r.stderr and REMOVED not in r.stderr and RESTARTED not in r.stderr, r.stderr
    assert rel.is_dir() and (tmp_path / "current").resolve() == rel
    assert _systemctl_calls(tmp_path) == ["enable goldpaper-backup.timer goldpaper-notify.path",
                                          "start goldpaper.target"]


def test_an_interrupt_as_current_switches_keeps_the_new_release(tmp_path):
    """Review (31 Oct 2026): the switch was recorded by a flag set after `mv -T`, so a stop arriving as mv finished
    removed the release 'current' now points to and restarted the timers on it. The clean-up now reads 'current'."""
    rel = tmp_path / "releases" / "v0.1"
    script = _installer(tmp_path, f"""mv() {{ command mv "$@"; kill -INT $$; }}
CREATED_REL=1
TIMERS_STOPPED=1
install -d "$REL/src"
{_lines('ln -sfn "$REL"', 'say "Switched')}""")
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 1, r.stderr
    assert "STOPPED: interrupted." in r.stderr and r.stderr.count(STAY_STOPPED) == 1, r.stderr
    assert REMOVED not in r.stderr and RESTARTED not in r.stderr and _systemctl_calls(tmp_path) == []
    assert rel.is_dir() and (tmp_path / "current").resolve() == rel


def test_an_interrupt_at_the_address_prompt_stops_on_a_new_line(tmp_path):
    """Review (31 Oct 2026): Ctrl-C at the address prompt printed the stop on the prompt's line
    ('...? ^CSTOPPED: interrupted.'). It now starts a new line first."""
    import pty
    script = _installer(tmp_path, f"""say READY
{_lines("# Email through Gmail", "missing=()")}""")
    master, slave = pty.openpty()                                       # read -p prompts only at a terminal
    try:
        p = subprocess.Popen(["bash", "-c", script], stdin=slave, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        err = b""
        while b"Email address" not in err:
            err += os.read(p.stderr.fileno(), 1024)
        p.send_signal(signal.SIGINT)
        assert p.wait(timeout=30) == 1
        err += p.stderr.read()
    finally:
        os.close(master)
        os.close(slave)
    assert err.count(b"STOPPED") == 1 and b"? \nSTOPPED: interrupted.\n" in err, err


def test_the_email_rule_is_the_same_in_the_scripts_and_the_code():
    from goldpaper.output.notifier import EMAIL_ADDRESS
    lib = (DEPLOY / "notifier-config.sh").read_text()
    (bash_re,) = re.findall(r"^EMAIL_RE='([^']*)'$", lib, re.M)
    assert bash_re == "^" + EMAIL_ADDRESS.pattern.replace("(?:", "(") + "$"
    for script in ("install.sh", "set-secret.sh"):
        text = (DEPLOY / script).read_text()
        assert "notifier-config.sh" in text and "EMAIL_RE=" not in text      # one copy of the rule


OLD_CONFIG = """[paths]
data_dir = "/var/lib/goldpaper"

[notifier]
adapter = "outbox"
to = "+923001234567"
from = ""

[run]
mode = "live"
"""


def test_an_address_left_from_before_is_asked_again_and_replaced_in_place(tmp_path):
    """Review finding 4: `to = "+92..."` (a WhatsApp number from the old design) is not taken as set, and an empty
    `from = ""` is replaced where it stands: never a second `from =` (a duplicate key would stop every service)."""
    import tomllib
    cfg = tmp_path / "config.toml"
    cfg.write_text(OLD_CONFIG)
    cfg.chmod(0o640)
    r = _helpers(cfg, 'echo "[$(notifier_value to)] [$(notifier_value from)] [$(notifier_line from)] '
                      '[$(notifier_value data_dir)]"; ask_address to "your inbox"; ask_address from "the sender"')
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "[+923001234567] [] [7] []"           # [notifier] only: data_dir is in [paths]
    assert "[notifier] to in" in r.stderr and "a WhatsApp number left from before?" in r.stderr
    assert "Set [notifier] to in" in r.stderr and "Set [notifier] from in" in r.stderr
    assert "+923001234567" not in r.stderr                             # the old value is not echoed
    r = _helpers(cfg, 'ask_address to "your inbox"; ask_address from "the sender"; ask_address to "your inbox"',
                 answers="Me <you@example.org>\nyou@example.org\n  ai-sender@example.com  \n")
    assert r.returncode == 0, r.stderr
    assert r.stderr.count("not one plain email address (like name@example.com") == 1   # asked again once
    text = cfg.read_text()
    assert text.count("to = ") == 1 and text.count("from = ") == 1
    parsed = tomllib.loads(text)
    assert parsed["notifier"] == {"adapter": "outbox", "to": "you@example.org", "from": "ai-sender@example.com"}
    assert parsed["paths"] == {"data_dir": "/var/lib/goldpaper"} and parsed["run"] == {"mode": "live"}
    assert text.index("[notifier]") < text.index('to = "you@example.org"') < text.index("[run]")
    assert (cfg.stat().st_mode & 0o777) == 0o640
    # a key in another section is not the recipient: [notifier] gets its own
    cfg.write_text('[other]\nto = "you@example.org"\n\n[notifier]\nadapter = "outbox"\n')
    r = _helpers(cfg, 'echo "[$(notifier_value to)]"; set_notifier_key to me@example.org')
    assert r.stdout.strip() == "[]"
    assert tomllib.loads(cfg.read_text()) == {"other": {"to": "you@example.org"},
                                              "notifier": {"adapter": "outbox", "to": "me@example.org"}}
    # no [notifier] section at all: one is added
    cfg.write_text('[run]\nmode = "live"\n')
    _helpers(cfg, "set_notifier_key from ai-sender@example.com")
    assert tomllib.loads(cfg.read_text())["notifier"] == {"from": "ai-sender@example.com"}


@pytest.mark.skipif(not IS_ROOT, reason="set-secret.sh runs as root only")
def test_set_secret_turns_email_on_only_with_two_plain_addresses(tmp_path):
    """Review finding 4: an address left from before (or one in another section) keeps email off and says which key
    is wrong; the password is still saved and the hold and the sender's pause are lifted."""
    import tomllib
    attempts = tmp_path / "data" / "outbox" / "attempts"
    attempts.mkdir(parents=True)
    cfg = tmp_path / "config.toml"
    cfg.write_text(OLD_CONFIG)
    for f in ("held.json", "channel.json"):
        (attempts / f).write_text("{}")
    r = _set_secret(tmp_path, "gmail_app_password", "abcd efgh ijkl mnop")
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "cred" / "gmail_app_password").read_text() == "abcdefghijklmnop\n"
    assert not (attempts / "held.json").exists() and not (attempts / "channel.json").exists()
    assert tomllib.loads(cfg.read_text())["notifier"]["adapter"] == "outbox"
    assert "Email stays off: [notifier] from in" in r.stderr and "Email stays off: [notifier] to in" in r.stderr
    assert "a WhatsApp number left" in r.stderr
    assert "+923001234567" not in r.stderr
    cfg.write_text('[elsewhere]\nfrom = "ai-sender@example.com"\nto = "you@example.org"\n\n[notifier]\n'
                   'adapter = "outbox"\n')
    r = _set_secret(tmp_path, "gmail_app_password", "abcdefghijklmnop")
    assert r.returncode == 0 and tomllib.loads(cfg.read_text())["notifier"]["adapter"] == "outbox"
    # both set, no adapter line yet: it is added under [notifier]
    cfg.write_text('[notifier]\nfrom = "ai-sender@example.com"\nto = "you@example.org"\n\n[run]\nmode = "live"\n')
    r = _set_secret(tmp_path, "gmail_app_password", "abcdefghijklmnop")
    assert r.returncode == 0, r.stderr
    assert tomllib.loads(cfg.read_text()) == {"notifier": {"adapter": "gmail_smtp", "from": "ai-sender@example.com",
                                                           "to": "you@example.org"}, "run": {"mode": "live"}}
    assert "Email is on" in r.stderr


def test_egress_notes_allow_the_sender_only_gmail_smtp():
    readme = (DEPLOY / "README.md").read_text()
    egress = readme[readme.index("## Egress"):readme.index("## Hardening")]
    assert "smtp.gmail.com:465" in egress and "graph.facebook.com" not in egress
    unit = (UNITS / "goldpaper-notify.service").read_text()
    assert "smtp.gmail.com:465 only" in unit
    from goldpaper.output.notifier import GMAIL_HOST, GMAIL_PORT
    assert (GMAIL_HOST, GMAIL_PORT) == ("smtp.gmail.com", 465)


def test_installer_check_mode_refuses_an_untagged_checkout_and_changes_nothing():
    """`install.sh --check` on this checkout (not a tagged release, or not root) stops with a plain reason and
    touches nothing."""
    before = Path("/opt/goldpaper").exists(), Path("/var/lib/goldpaper").exists(), Path("/etc/goldpaper").exists()
    r = subprocess.run(["bash", str(DEPLOY / "install.sh"), "--check"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "STOPPED" in r.stderr
    assert (Path("/opt/goldpaper").exists(), Path("/var/lib/goldpaper").exists(),
            Path("/etc/goldpaper").exists()) == before


def test_no_secrets_numbers_or_model_names_in_deploy():
    for p in DEPLOY.rglob("*"):
        if p.is_file():
            t = p.read_text(encoding="utf-8")
            assert not re.search(r"\+?92\d{10}|\b03\d{9}\b", t), f"{p.name}: no phone numbers"
            emails = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}", t)
            assert all(re.search(r"@example\.(com|org|net)$", e) for e in emails), f"{p.name}: example addresses only"
            assert not re.search(r"^\s*model\s*=\s*\"[^\"]+\"", t, re.M), f"{p.name}: no model name"


def test_world_spot_never_fires_in_the_cutoff_second():
    """Review finding 20: gold-api at :00 stored its row in the run's cutoff second (18:00:00 PKT)."""
    spec = TIMERS["goldpaper-collect-gold-api.timer"]["Timer"]["OnCalendar"][0]
    assert spec.endswith(":30")


def test_installer_keeps_the_run_timers_off_without_the_egress_allowlist():
    """Review finding 7: without deploy/egress/agent-egress.conf installed for both run units, the installer leaves
    the daily and retry run timers off unless you pass --allow-open-egress (and then warns loudly)."""
    text = (DEPLOY / "install.sh").read_text()
    assert "--allow-open-egress) ALLOW_OPEN_EGRESS=1" in text
    assert "goldpaper-run-daily.service.d/egress.conf" in text and "goldpaper-run-retry.service.d/egress.conf" in text
    block = text[text.index("egress_missing=()"):text.index('systemctl enable "${timers[@]}"')]
    assert 'systemctl disable --now "${RUN_TIMERS[@]}"' in block and "WARNING" in block
    assert text.index("egress_missing=()") < text.index('systemctl enable "${timers[@]}"')
    dropin = (DEPLOY / "egress" / "agent-egress.conf").read_text()
    assert "IPAddressDeny=any" in dropin and "IPAddressAllow=localhost" in dropin
