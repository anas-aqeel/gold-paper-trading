"""deploy/: the systemd units and timers parse and verify, follow the rules (own user per role, hardening, minimal
writable paths, own secret only, PHASE1 schedules), call real CLI commands, and the scripts pass shellcheck (or
bash -n when shellcheck is not installed)."""

from __future__ import annotations

import re
import shutil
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
        "whatsapp_token": {"goldpaper-notify.service"},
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


def test_set_secret_refuses_bad_input(tmp_path):
    """Run without root it stops before reading anything (and never echoes a value)."""
    r = subprocess.run(["bash", str(DEPLOY / "set-secret.sh"), "claude_oauth_token"], input="x\n",
                       capture_output=True, text=True, timeout=30)
    if subprocess.run(["id", "-u"], capture_output=True, text=True).stdout.strip() != "0":
        assert r.returncode == 1 and "run as root" in r.stderr
    r = subprocess.run(["bash", str(DEPLOY / "set-secret.sh"), "telegram_token"], input="x\n",
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 1 and "x\n" not in r.stdout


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
