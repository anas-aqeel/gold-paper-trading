"""deploy/: the units (merged with the shared hardening drop-in) verify and follow the rules (one user per role, own
secret only, minimal writable paths, PHASE1 schedules, real CLI commands); the scripts parse; set-secret.sh and the
installer's helpers and clean-up behave."""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import tomllib
from collections import defaultdict
from pathlib import Path

import pytest

from goldpaper import cli

REPO = Path(__file__).resolve().parents[2]
DEPLOY, UNITS = REPO / "deploy", REPO / "deploy" / "systemd"
PY = "/opt/goldpaper/current/.venv/bin/python -I -m goldpaper.cli"
USERS = {"goldpaper-collector", "goldpaper-writer", "goldpaper-agent", "goldpaper-sender"}
DATA = "/var/lib/goldpaper"
ANALYZE = shutil.which("systemd-analyze")
IS_ROOT = os.geteuid() == 0


def parse_unit(path: Path, base: dict | None = None) -> dict[str, dict[str, list[str]]]:
    """A unit file → {section: {key: [values]}}, on top of `base` (a drop-in it is merged with). Strict: every
    non-comment line is a [Section] or Key=Value inside one."""
    out = {s: defaultdict(list, {k: list(v) for k, v in kv.items()}) for s, kv in (base or {}).items()}
    section = None
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if m := re.fullmatch(r"\[([A-Za-z]+)\]", line):
            section = m.group(1)
            out.setdefault(section, defaultdict(list))
            continue
        m = re.fullmatch(r"([A-Za-z][A-Za-z0-9]*)=(.*)", line)
        assert m and section, f"{path.name}:{n}: not 'Key=Value' in a section: {raw!r}"
        out[section][m.group(1)].append(m.group(2))
    return out


HARDENING = parse_unit(UNITS / "goldpaper-.service.d" / "hardening.conf")
SERVICES = {p.name: parse_unit(p, HARDENING) for p in sorted(UNITS.glob("*.service"))}
TIMERS = {p.name: parse_unit(p) for p in sorted(UNITS.glob("*.timer"))}


def one(unit: dict, key: str, section: str = "Service") -> str | None:
    vals = unit.get(section, {}).get(key, [])
    return vals[-1] if vals else None


def rw(name: str) -> set[str]:
    return set(" ".join(SERVICES[name]["Service"]["ReadWritePaths"]).split())


@pytest.mark.skipif(not ANALYZE, reason="systemd-analyze not installed (the parser above still runs)")
def test_systemd_analyze_verifies_the_units_with_their_drop_in(tmp_path):
    """As the installer does it: the folder (drop-in included) copied, the Python path pointed at this checkout. A
    broken drop-in or calendar must fail, so the check is known to bite."""
    def verify(folder):
        files = sorted(str(p) for p in folder.iterdir() if p.is_file())
        return subprocess.run([ANALYZE, "verify", "--man=no", *files], capture_output=True, text=True, timeout=120)
    good = tmp_path / "good"
    shutil.copytree(UNITS, good)
    for p in good.rglob("*"):
        if p.is_file():
            p.write_text(p.read_text().replace("/opt/goldpaper/current/.venv/bin/python", sys.executable))
    r = verify(good)
    assert r.returncode == 0 and r.stderr.strip() == "", r.stderr
    conf = good / "goldpaper-.service.d" / "hardening.conf"
    conf.write_text(conf.read_text() + "NoSuchKey=yes\n")
    assert "NoSuchKey" in verify(good).stderr                   # the drop-in is read
    (good / "goldpaper-run-retry.timer").write_text(
        (UNITS / "goldpaper-run-retry.timer").read_text().replace("18:40:00", "18:40,19:20:00"))
    r = verify(good)
    assert r.returncode != 0 or "Failed to parse calendar specification" in r.stderr


def test_every_service_runs_as_its_role_hardened_with_minimal_writable_paths():
    assert len(SERVICES) == 12 and len(TIMERS) == 12
    for name, u in SERVICES.items():
        assert one(u, "User") in USERS and one(u, "Group") == "goldpaper", f"{name}: never root"
        for key, want in (("NoNewPrivileges", "yes"), ("ProtectSystem", "strict"), ("PrivateTmp", "yes"),
                          ("ProtectHome", "yes"), ("PrivateDevices", "yes"), ("CapabilityBoundingSet", ""),
                          ("UMask", "0027"), ("SystemCallFilter", "@system-service"), ("Slice", "goldpaper.slice")):
            assert one(u, key) == want, f"{name}: {key}"
        fams = one(u, "RestrictAddressFamilies").split()
        assert set(fams) <= {"AF_UNIX", "AF_INET", "AF_INET6"} and "AF_UNIX" in fams, name
        assert rw(name) and all(p.startswith(DATA + "/") for p in rw(name)), name
        if one(u, "PrivateNetwork") == "yes":
            assert fams == ["AF_UNIX"] and one(u, "IPAddressDeny") == "any"
        if one(u, "Type") == "oneshot":
            assert one(u, "TimeoutStartSec") and one(u, "SuccessExitStatus") == "3", f"{name}: 'skipped' is ok"
        assert (one(u, "MemoryDenyWriteExecute") == "yes") is (name != "goldpaper-run@.service"), name
        if name != "goldpaper-alert@.service":
            assert one(u, "OnFailure", "Unit") == "goldpaper-alert@%n.service", f"{name}: alerts on failure"
    assert rw("goldpaper-writer.service") == {f"{DATA}/store", f"{DATA}/locks"}
    assert rw("goldpaper-backup.service") == {f"{DATA}/backups", f"{DATA}/locks"}
    assert all(f"{DATA}/store" not in rw(n) for n in SERVICES if n != "goldpaper-writer.service")
    assert all(f"{DATA}/articles" not in rw(n) for n in SERVICES if n != "goldpaper-news@.service")
    assert {f"{DATA}/packs", f"{DATA}/runs", f"{DATA}/agent", f"{DATA}/outbox/queue"} <= rw("goldpaper-run@.service")
    assert not {f"{DATA}/outbox", f"{DATA}/outbox/sent"} & rw("goldpaper-run@.service")
    assert rw("goldpaper-notify.service") == {f"{DATA}/outbox", f"{DATA}/locks"}   # only the sender moves messages
    assert one(SERVICES["goldpaper-gold-api.service"], "TimeoutStartSec") == "50s"


def test_each_job_calls_a_real_cli_command():
    parser = cli.build_parser()
    for name, u in SERVICES.items():
        for cmd in u["Service"]["ExecStart"] + u["Service"].get("ExecStartPost", []):
            assert cmd.startswith(PY + " "), f"{name}: the installed release with python -I"
            instance = {"goldpaper-run@.service": "daily", "goldpaper-prices@.service": "sarafa"}.get(name, "src_app")
            argv = [a.replace("%i", instance) for a in cmd[len(PY) + 1:].split()]
            assert parser.parse_args(argv).command in cli.COMMANDS, name
    assert SERVICES["goldpaper-news@.service"]["Service"]["ExecStartPost"] == [f"{PY} prune-articles"]
    assert one(SERVICES["goldpaper-prices@.service"], "OnSuccess", "Unit") == "goldpaper-resolve.service"


def test_each_service_loads_only_its_own_secret_and_only_the_sender_delivers():
    holders = defaultdict(set)
    for n, u in SERVICES.items():
        for c in u["Service"].get("LoadCredential", []):
            name, path = c.split(":", 1)
            holders[name].add(n)
            assert path == f"/etc/goldpaper/credentials/{name}"
        env = u["Service"]["Environment"]
        assert "GOLDPAPER_CONFIG=/etc/goldpaper/config.toml" in env
        assert ("GOLDPAPER_NOTIFIER=outbox" in env) is (n not in ("goldpaper-notify.service",
                                                                  "goldpaper-writer.service"))
    assert holders == {"claude_oauth_token": {"goldpaper-run@.service"},
                       "healthchecks_ping_url": {"goldpaper-health.service"},
                       "backup_age_recipient": {"goldpaper-backup.service"},
                       "gmail_app_password": {"goldpaper-notify.service"}}
    run = SERVICES["goldpaper-run@.service"]
    assert one(run, "User") == "goldpaper-agent" and one(run, "KillMode") == "control-group"
    assert "IPAddressDeny" not in run["Service"]               # the egress drop-in adds it once the proxy exists
    egress = parse_unit(DEPLOY / "agent-egress.conf")
    assert egress["Service"]["IPAddressDeny"] == ["any"] and egress["Service"]["IPAddressAllow"] == ["localhost"]


# ------------------------------------------------------------------ timers and PHASE1 schedules

def _next(spec: str, base: str, n: int) -> list[str]:
    r = subprocess.run([ANALYZE, "calendar", f"--iterations={n}", f"--base-time={base}", spec], capture_output=True,
                       text=True, timeout=30, check=True, env={"TZ": "UTC", "LANG": "C"})
    return re.findall(r"(?:Next elapse|Iteration #\d+): \w{3} (\S+ \S+) UTC", r.stdout)


def test_every_timer_has_its_service_and_belongs_to_the_target():
    for name, t in TIMERS.items():
        target = one(t, "Unit", "Timer") or name.replace(".timer", ".service")
        assert re.sub(r"@[^.]+\.service$", "@.service", target) in SERVICES, f"{name} → {target}"
        assert one(t, "WantedBy", "Install") == "goldpaper.target" and one(t, "PartOf", "Unit") == "goldpaper.target"
    assert parse_unit(UNITS / "goldpaper-notify.path")["Path"]["PathChanged"] == [f"{DATA}/outbox/queue"]
    persistent = {n for n, t in TIMERS.items() if one(t, "Persistent", "Timer") == "true"}
    assert persistent == {"goldpaper-backup.timer", "goldpaper-verify-chain.timer", "goldpaper-resolve.timer"}
    assert TIMERS["goldpaper-gold-api.timer"]["Timer"]["OnCalendar"] == ["*-*-* *:*:30"]   # never in the cutoff second


@pytest.mark.skipif(not ANALYZE, reason="systemd-analyze not installed")
def test_schedules_match_phase1():
    cal = {n: t["Timer"]["OnCalendar"] for n, t in TIMERS.items()}
    assert _next(cal["goldpaper-run-daily.timer"][0], "2026-10-31 14:00:00 UTC", 2) == \
        ["2026-11-02 13:00:00", "2026-11-03 13:00:00"]          # 18:00 PKT Mon–Sat: Sunday skipped
    retry = sorted(x for spec in cal["goldpaper-run-retry.timer"] for x in _next(spec, "2026-10-27 13:00:00 UTC", 1))
    assert retry == ["2026-10-27 13:40:00", "2026-10-27 14:20:00", "2026-10-27 15:00:00", "2026-10-27 15:40:00"]
    assert _next(cal["goldpaper-weekly.timer"][0], "2026-10-27 00:00:00 UTC", 1) == ["2026-11-01 14:00:00"]
    assert _next(cal["goldpaper-verify-chain.timer"][0], "2026-10-27 00:00:00 UTC", 1) == ["2026-10-27 12:30:00"]
    assert _next(cal["goldpaper-resolve.timer"][0], "2026-10-27 00:00:00 UTC", 1) == ["2026-10-27 16:20:00"]
    assert _next(cal["goldpaper-health.timer"][0], "2026-10-27 13:00:00 UTC", 2) == ["2026-10-27 13:02:00",
                                                                                      "2026-10-27 13:17:00"]
    assert _next(cal["goldpaper-backup.timer"][0], "2026-10-27 13:00:00 UTC", 1) == ["2026-10-27 13:07:00"]
    prices = cal["goldpaper-prices@.timer"]
    fires = sorted({x for spec in prices for x in _next(spec, "2026-10-27 11:29:00 UTC", 12)
                    if x <= "2026-10-27 13:30:00"})
    assert fires == ["2026-10-27 11:30:00", "2026-10-27 11:45:00", "2026-10-27 12:00:00", "2026-10-27 12:15:00",
                     "2026-10-27 12:30:00", "2026-10-27 12:45:00", "2026-10-27 12:55:00", "2026-10-27 13:00:00",
                     "2026-10-27 13:15:00", "2026-10-27 13:30:00"]     # 17:55 for the 18:00 run
    sunday = sorted({x for spec in prices for x in _next(spec, "2026-11-01 04:59:00 UTC", 3)
                     if x < "2026-11-01 08:00:00"})
    assert sunday == ["2026-11-01 05:00:00", "2026-11-01 06:00:00", "2026-11-01 07:00:00"]


def test_installer_enables_every_timer_creates_every_folder_and_keeps_run_timers_off_without_egress():
    text = (DEPLOY / "install.sh").read_text()
    assert "NEWS_SOURCES=(src_brecorder src_app src_fed)" in text and "PRICE_TOOLS=(live-gold-rate sarafa)" in text
    created = set(re.findall(r'"\$DATA/([a-z/]+)"', text)) | {f"outbox/{s}" for s in ("queue", "tmp", "alerts", "keys")}
    assert {p for n in SERVICES for p in rw(n) if p.removeprefix(DATA + "/") not in created} == set()
    assert "EGRESS_DROPINS=(/etc/systemd/system/goldpaper-run@.service.d/egress.conf)" in text
    block = text[text.index("egress_missing=()"):text.index('systemctl enable "${timers[@]}"')]
    assert 'systemctl disable --now "${RUN_TIMERS[@]}"' in block and "WARNING" in block


def test_no_secrets_numbers_or_model_names_in_deploy():
    for p in DEPLOY.rglob("*"):
        if p.is_file():
            t = p.read_text(encoding="utf-8")
            assert not re.search(r"\+?92\d{10}|\b03\d{9}\b", t), f"{p.name}: no phone numbers"
            emails = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}", t)
            assert all(re.search(r"@example\.(com|org|net)$|\.(service|timer)$", e) for e in emails), p.name
            assert not re.search(r"^\s*model\s*=\s*\"[^\"]+\"", t, re.M), f"{p.name}: no model name"
    assert tomllib.loads((DEPLOY / "config.example.toml").read_text())["notifier"] == {"adapter": "outbox"}


# ------------------------------------------------------------------ scripts

@pytest.mark.parametrize("script", sorted(DEPLOY.glob("*.sh")), ids=lambda p: p.name)
def test_scripts_are_valid_shell(script):
    assert script.read_text().startswith("#!/usr/bin/env bash\n") and "set -Eeuo pipefail" in script.read_text()
    checker = shutil.which("shellcheck")
    r = subprocess.run([checker, "-x", "-S", "warning", str(script)] if checker else ["bash", "-n", str(script)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


def test_the_email_rule_is_the_same_in_the_script_and_the_code():
    from goldpaper.output.notifier import EMAIL_ADDRESS
    (bash_re,) = re.findall(r"^EMAIL_RE='([^']*)'$", (DEPLOY / "set-secret.sh").read_text(), re.M)
    assert bash_re == "^" + EMAIL_ADDRESS.pattern.replace("(?:", "(") + "$"
    assert 'source "$SRC/deploy/set-secret.sh"' in (DEPLOY / "install.sh").read_text()


def _set_secret(tmp_path, *args: str, value: str = "") -> subprocess.CompletedProcess:
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "GOLDPAPER_CREDENTIALS_DIR": str(tmp_path / "cred"),
           "GOLDPAPER_CONFIG": str(tmp_path / "config.toml"), "GOLDPAPER_DATA_DIR": str(tmp_path / "data")}
    return subprocess.run(["bash", str(DEPLOY / "set-secret.sh"), *args], input=value + "\n", env=env,
                          capture_output=True, text=True, timeout=30)


@pytest.mark.skipif(not IS_ROOT, reason="set-secret.sh runs as root only")
@pytest.mark.parametrize("name, value", [("telegram_token", "x"), ("whatsapp_token", "x"),
                                         ("gmail_app_password", "abcd efgh ijkl mno"),
                                         ("gmail_app_password", "sk-" + "ant-api03-" + "Q" * 30),
                                         ("gmail_app_password", "ghp_" + "a1" * 18),
                                         ("claude_oauth_token", "sk-" + "ant-api03-xyz"),
                                         ("backup_age_recipient", "AGE-SECRET-KEY-1XYZ")])
def test_set_secret_refuses_bad_input_and_never_echoes_it(tmp_path, name, value):
    r = _set_secret(tmp_path, name, value=value)
    assert r.returncode == 1 and "STOPPED" in r.stderr and not (tmp_path / "cred" / name).exists()
    assert value not in r.stdout + r.stderr


@pytest.mark.skipif(not IS_ROOT, reason="set-secret.sh runs as root only")
def test_set_secret_saves_the_gmail_app_password_and_turns_email_on_with_two_addresses(tmp_path):
    attempts = tmp_path / "data" / "outbox" / "attempts"
    attempts.mkdir(parents=True)
    for f in ("held.json", "channel.json"):
        (attempts / f).write_text("{}")
    cfg = tmp_path / "config.toml"
    cfg.write_text('[elsewhere]\nfrom = "ai-sender@example.com"\n\n[notifier]\nadapter = "outbox"\n'
                   'to = "+923001234567"\n')
    r = _set_secret(tmp_path, "gmail_app_password", value="abcd efgh ijkl mnop")
    saved = tmp_path / "cred" / "gmail_app_password"
    assert r.returncode == 0 and saved.read_text() == "abcdefghijklmnop\n" and saved.stat().st_mode & 0o777 == 0o600
    assert not (attempts / "held.json").exists() and not (attempts / "channel.json").exists()   # the hold is lifted
    assert "Email stays off: [notifier] from is not set" in r.stderr and "a WhatsApp number left" in r.stderr
    assert "abcd" not in r.stdout + r.stderr and "+923001234567" not in r.stderr
    assert tomllib.loads(cfg.read_text())["notifier"]["adapter"] == "outbox"
    cfg.write_text('[notifier]\nfrom = "ai-sender@example.com"\nto = "you@example.org"\n\n[run]\nmode = "live"\n')
    cfg.chmod(0o640)
    r = _set_secret(tmp_path, "gmail_app_password", value="ABCDEFGHIJKLMNOP")
    assert r.returncode == 0 and "Email is on" in r.stderr and "sudo goldpaper notify-test" in r.stderr
    assert tomllib.loads(cfg.read_text()) == {"notifier": {"adapter": "gmail_smtp", "from": "ai-sender@example.com",
                                                           "to": "you@example.org"}, "run": {"mode": "live"}}
    assert cfg.stat().st_mode & 0o777 == 0o640


def _helpers(cfg: Path, body: str, *, answers: str | None = None) -> subprocess.CompletedProcess:
    """`body` in bash with set-secret.sh sourced (its [notifier] helpers only), as install.sh does; with `answers`,
    ask_address reads them as typed at a terminal."""
    script = f"""set -Eeuo pipefail
CONFIG={cfg}
say() {{ printf '%s\\n' "$*" >&2; }}
source {DEPLOY / "set-secret.sh"}
{"interactive() { return 0; }" if answers is not None else ""}
{body}
"""
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30, input=answers or "")


def test_the_address_helpers_replace_keys_in_place(tmp_path):
    """One plain address each; an address left from before (a WhatsApp number) is asked for again and replaced where
    it stands (never a duplicate key); a key in another section is not the recipient; the file keeps its mode."""
    cfg = tmp_path / "config.toml"
    cfg.write_text('[paths]\ndata_dir = "/var/lib/goldpaper"\n\n[notifier]\nadapter = "outbox"\nto = "+923001234567"\n'
                   'from = ""\n\n[other]\nto = "x@example.org"\n')
    cfg.chmod(0o640)
    r = _helpers(cfg, """for a in 'you@example.org' 'a.b+c@mail.example.org' 'Me <you@example.org>' \
'a@example.org,b@example.org' 'you@example' "$(printf 'you@example.org\\nBcc: x@example.net')" '+923001234567'; do
    if is_email "$a"; then echo "ok $a"; else echo "no"; fi
done
echo "[$(notifier_value to)] [$(notifier_value from)] [$(notifier_line from)]"
ask_address to "your inbox"
""")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["ok you@example.org", "ok a.b+c@mail.example.org"] + ["no"] * 5 + \
        ["[+923001234567] [] [7]"]
    assert "a WhatsApp number left from before?" in r.stderr and "Set [notifier] to in" in r.stderr
    r = _helpers(cfg, 'ask_address to "your inbox"; ask_address from "the sender"',
                 answers="Me <you@example.org>\nyou@example.org\n  ai-sender@example.com  \n")
    assert r.returncode == 0 and r.stderr.count("not one plain email address (like name@example.com") == 1
    parsed = tomllib.loads(cfg.read_text())
    assert parsed["notifier"] == {"adapter": "outbox", "to": "you@example.org", "from": "ai-sender@example.com"}
    assert parsed["other"] == {"to": "x@example.org"} and cfg.stat().st_mode & 0o777 == 0o640
    cfg.write_text('[run]\nmode = "live"\n')
    _helpers(cfg, "set_notifier_key from ai-sender@example.com")
    assert tomllib.loads(cfg.read_text())["notifier"] == {"from": "ai-sender@example.com"}


# ------------------------------------------------------------------ the installer stops and cleans up once

def _installer(tmp_path: Path, body: str) -> str:
    """install.sh's own state, say/die, clean_up and traps, the helpers against a temp admin config, systemctl
    logged to tmp_path/systemctl.log, PREFIX tmp_path and the release tmp_path/releases/v0.1; then `body`."""
    text = (DEPLOY / "install.sh").read_text()
    (tmp_path / "config.toml").write_text('[notifier]\nadapter = "outbox"\n')
    return f"""set -Eeuo pipefail
{text[text.index('REL=""'):text.index('for arg in "$@"')]}
CONFIG={tmp_path / "config.toml"}
source {DEPLOY / "set-secret.sh"}
systemctl() {{ printf '%s\\n' "$*" >> {tmp_path / "systemctl.log"}; }}
PREFIX={tmp_path}
REL={tmp_path / "releases" / "v0.1"}
{body}
say "NOT REACHED"
"""


def _lines(start: str, end: str) -> str:
    text = (DEPLOY / "install.sh").read_text()
    i = text.index("\n" + start) + 1
    return text[i:text.index("\n" + end, i) + 1]


REMOVED, RESTARTED, STAY = "Removing the half-installed release", "Restarting the timers of the running release.", \
    "timers stay stopped"
SWITCH = 'ln -sfn "$REL" "$PREFIX/current"'


@pytest.mark.parametrize("state, stop, says", [
    ("CREATED_REL=1", 'die "the tests failed; nothing was switched."', {REMOVED}),
    ("CREATED_REL=1 TIMERS_STOPPED=1", 'die "the backup before the update failed."', {REMOVED, RESTARTED}),
    (f"CREATED_REL=1 TIMERS_STOPPED=1; {SWITCH}", 'die "the store writer did not start."', {STAY}),
    (f"CREATED_REL=1; {SWITCH}; TIMERS_STARTED=1", "false", set()),       # after the timers started: nothing to undo
    ("CREATED_REL=0", 'die "release v0.1 is already installed."', set()),  # not this run's release to remove
    ("CREATED_REL=1 TIMERS_STOPPED=1", "false", {REMOVED, RESTARTED}),     # a failed command: the same clean-up
    ("CREATED_REL=1 TIMERS_STOPPED=1; rm() { return 1; }", "false", {REMOVED, RESTARTED}),   # a failed removal goes on
    (f"CREATED_REL=1; {_lines('site=$(', 'printf ')}", "", {REMOVED}),       # a failed $(...): stopped once
    ("CREATED_REL=1 TIMERS_STOPPED=1; cleanup_tests() { false; }; trap cleanup_tests EXIT", "false",
     {REMOVED, RESTARTED}),                                                  # a failure in the EXIT trap: not again
])
def test_every_stop_runs_the_clean_up_once(tmp_path, state, stop, says):
    rel = tmp_path / "releases" / "v0.1"
    (rel / "src").mkdir(parents=True)
    r = subprocess.run(["bash", "-c", _installer(tmp_path, f"{state}\n{stop}\n")], capture_output=True, text=True,
                       timeout=30)
    assert r.returncode == 1 and r.stderr.count("STOPPED") == 1 and "NOT REACHED" not in r.stderr, r.stderr
    for line in (REMOVED, RESTARTED, STAY):
        assert r.stderr.count(line) == (line in says), (line, r.stderr)
    log = tmp_path / "systemctl.log"
    assert (log.read_text().splitlines() if log.exists() else []) == (["start goldpaper.target"] if RESTARTED in says
                                                                      else [])
    assert rel.exists() is (REMOVED not in says or "rm()" in state)


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP], ids=["ctrl-c", "term", "hup"])
def test_an_interrupt_at_the_email_prompt_removes_the_half_built_release(tmp_path, sig):
    """Ctrl-C, TERM or HUP (an SSH drop) at the address prompt cleans up like a failure, once, and says so on a new
    line; a second Ctrl-C during the clean-up does not cut it short."""
    import pty
    rel = tmp_path / "releases" / "v0.1"
    script = _installer(tmp_path, """systemctl() { kill -INT $$; sleep 0.2; }
CREATED_REL=1 TIMERS_STOPPED=1
install -d "$REL/src"
interactive() { return 0; }
PROMPTING=1
ask_address from "the sender"
while :; do sleep 0.1; done
""")
    master, slave = pty.openpty()                              # read -p prompts (on stderr) only at a terminal
    try:
        p = subprocess.Popen(["bash", "-c", script], stdin=slave, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        err = b""
        while b"Email address" not in err:
            err += os.read(p.stderr.fileno(), 1024)
        p.send_signal(sig)
        assert p.wait(timeout=30) == 1
        err = (err + p.stderr.read()).decode()
    finally:
        os.close(master)
        os.close(slave)
    assert err.count("STOPPED") == 1 and "? \nSTOPPED: interrupted.\n" in err and "line" not in err
    assert err.count(REMOVED) == 1 and not rel.exists() and rel.parent.is_dir()


def test_installer_check_mode_refuses_an_untagged_checkout_and_changes_nothing():
    before = [Path(p).exists() for p in ("/opt/goldpaper", "/var/lib/goldpaper", "/etc/goldpaper")]
    r = subprocess.run(["bash", str(DEPLOY / "install.sh"), "--check"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "STOPPED" in r.stderr
    assert [Path(p).exists() for p in ("/opt/goldpaper", "/var/lib/goldpaper", "/etc/goldpaper")] == before
