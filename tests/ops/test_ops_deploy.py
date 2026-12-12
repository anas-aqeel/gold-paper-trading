from __future__ import annotations

import contextlib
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
from goldpaper.data import writer as wr
from goldpaper.config import REPO_ROOT, RULES, SECRET_ENV

DEPLOY, UNITS = REPO_ROOT / "deploy", REPO_ROOT / "deploy" / "systemd"
PY = "/opt/goldpaper/current/.venv/bin/python -I -m goldpaper.cli"
USERS = {"goldpaper-collector", "goldpaper-writer", "goldpaper-agent", "goldpaper-sender", "goldpaper-dashboard"}
DROPIN = "/etc/systemd/system/goldpaper-run-daily.timer.d"   # the run times' timer drop-in, `control apply` writes it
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
    shutil.copy(good / "goldpaper-run@.service", good / "goldpaper-run@owner.service")   # as install.sh verifies it
    r = verify(good)
    ours = [l for l in r.stderr.splitlines() if str(good) in l or "goldpaper" in l]   # not the host's own units
    assert r.returncode == 0 and ours == [], r.stderr
    for conf in (good / "goldpaper-.service.d" / "hardening.conf", good / "goldpaper-run@owner.service.d" /
                 "collect.conf"):
        conf.write_text(conf.read_text() + "NoSuchKey=yes\n")
        assert f"{conf.name}:" in verify(good).stderr            # each drop-in is read
    (good / "goldpaper-run-daily.timer").write_text(
        (UNITS / "goldpaper-run-daily.timer").read_text().replace("12,18,19:00:00", "12:00,18:00:00"))
    r = verify(good)
    assert r.returncode != 0 or "Failed to parse calendar specification" in r.stderr


def test_every_service_runs_as_its_role_hardened_with_minimal_writable_paths():
    assert len(SERVICES) == 14 and len(TIMERS) == 7
    for name, u in SERVICES.items():
        root = name == "goldpaper-control.service"   # systemctl only; the sandbox below still applies
        assert (one(u, "User") in USERS or root and one(u, "User") is None) and one(u, "Group") == "goldpaper", name
        for key, want in (("NoNewPrivileges", "yes"), ("ProtectSystem", "strict"), ("PrivateTmp", "yes"),
                          ("ProtectHome", "yes"), ("PrivateDevices", "yes"), ("CapabilityBoundingSet", ""),
                          ("UMask", "0027"), ("SystemCallFilter", "@system-service"), ("Slice", "goldpaper.slice")):
            assert one(u, key) == want, f"{name}: {key}"
        fams = one(u, "RestrictAddressFamilies").split()
        assert set(fams) <= {"AF_UNIX", "AF_INET", "AF_INET6"} and "AF_UNIX" in fams, name
        assert rw(name) and all(p.startswith(DATA + "/") or root and p == DROPIN for p in rw(name)), name
        if one(u, "PrivateNetwork") == "yes":
            assert fams == ["AF_UNIX"] and one(u, "IPAddressDeny") == "any"
        if one(u, "Type") == "oneshot":
            assert one(u, "TimeoutStartSec") and one(u, "SuccessExitStatus") == "3", f"{name}: 'skipped' is ok"
        # Claude Code's runtime compiles code
        agent = name in ("goldpaper-run@.service", "goldpaper-check.service", "goldpaper-review.service")
        assert (one(u, "MemoryDenyWriteExecute") == "yes") is not agent, name
        if name != "goldpaper-alert@.service":
            assert one(u, "OnFailure", "Unit") == "goldpaper-alert@%n.service", f"{name}: alerts on failure"
    assert rw("goldpaper-writer.service") == {f"{DATA}/store", f"{DATA}/locks"}
    assert rw("goldpaper-backup.service") == {f"{DATA}/backups", f"{DATA}/locks"}
    assert all(f"{DATA}/store" not in rw(n) for n in SERVICES if n != "goldpaper-writer.service")
    assert all(f"{DATA}/articles" not in rw(n) for n in SERVICES if not n.startswith("goldpaper-collect"))
    assert rw("goldpaper-collect.service") == rw("goldpaper-collect-hourly.service") == {f"{DATA}/articles",
                                                                                         f"{DATA}/locks"}
    assert {f"{DATA}/packs", f"{DATA}/runs", f"{DATA}/agent", f"{DATA}/outbox/queue"} <= rw("goldpaper-run@.service")
    assert not {f"{DATA}/outbox", f"{DATA}/outbox/sent"} & rw("goldpaper-run@.service")
    assert rw("goldpaper-notify.service") == {f"{DATA}/outbox", f"{DATA}/locks"}   # only the sender moves messages
    collect, run = SERVICES["goldpaper-collect.service"], SERVICES["goldpaper-run@.service"]
    assert one(collect, "User") == "goldpaper-collector" and one(collect, "TimeoutStartSec") == "15min"
    assert one(run, "TimeoutStartSec") == f"{RULES.run_cap_minutes + 10}min" == "115min", "the longest cap plus 10"
    check = SERVICES["goldpaper-check.service"]
    assert one(check, "TimeoutStartSec") == f"{RULES.event_cap_minutes + 10}min", "the event run's cap plus 10"
    assert rw("goldpaper-check.service") == rw("goldpaper-run@.service") and one(check, "Restart") is None


def test_the_dashboard_reads_on_the_tailnet_only_and_root_carries_out_its_spooled_controls():
    """Stage 9: the dashboard's own user, the tailnet only (caddy keeps 80 and 443), the spool its one writable path;
    root's oneshot, started by a path unit, has no network and writes the control folder, the queue and the drop-in."""
    dash, ctl = SERVICES["goldpaper-dashboard.service"], SERVICES["goldpaper-control.service"]
    assert one(dash, "User") == "goldpaper-dashboard" and rw("goldpaper-dashboard.service") == {f"{DATA}/control/spool"}
    assert one(dash, "IPAddressDeny") == "any" and one(dash, "IPAddressAllow").split() == ["localhost", "100.64.0.0/10"]
    assert one(dash, "RestrictAddressFamilies") == "AF_UNIX AF_INET", "the tailnet's IPv4 address only"
    assert one(dash, "ExecStart") == f"{PY} dashboard serve" and one(dash, "WantedBy", "Install") == "goldpaper.target"
    assert one(dash, "PartOf", "Unit") == "goldpaper.target", "an update stops it with the timers, never waits on it"
    assert one(ctl, "User") is None and (one(ctl, "PrivateNetwork"), one(ctl, "CapabilityBoundingSet")) == ("yes", "")
    assert rw("goldpaper-control.service") == {f"{DATA}/control", f"{DATA}/outbox/queue", DROPIN}
    path = parse_unit(UNITS / "goldpaper-control.path")["Path"]
    assert path == {"PathExistsGlob": [f"{DATA}/control/spool/*.json"], "Unit": ["goldpaper-control.service"]}


def test_each_job_calls_a_real_cli_command():
    parser = cli.build_parser()
    sock = tomllib.loads((DEPLOY / "config.example.toml").read_text())["paths"]["writer_socket"]
    wait = f"/bin/sh -c 'until [ -S {sock} ]; do sleep 0.2; done'"   # jobs After= the writer find its socket
    assert SERVICES["goldpaper-writer.service"]["Service"]["ExecStartPost"] == [wait]
    for name, u in SERVICES.items():
        for cmd in [c for k in ("ExecCondition", "ExecStart", "ExecStartPost") for c in u["Service"].get(k, [])
                    if c != wait]:
            assert cmd.startswith(PY + " "), f"{name}: the installed release with python -I"
            argv = [a.replace("%i", "daily") for a in cmd[len(PY) + 1:].split()]
            assert parser.parse_args(argv).command in cli.COMMANDS, name
    collect = SERVICES["goldpaper-collect.service"]
    assert collect["Service"]["ExecStart"] == [f"{PY} collect all"]
    assert collect["Service"]["ExecStartPost"] == [f"{PY} prune-articles"]
    assert collect["Service"]["ExecCondition"] == [f"{PY} due"], "only when the run starts an attempt now"
    assert SERVICES["goldpaper-check.service"]["Service"]["ExecStart"] == [f"{PY} check --then-run"], \
        "one ExecStart: a second loses LoadCredential on systemd 249"


def test_each_run_collects_first_retries_once_30_minutes_after_a_failure_then_backs_up():
    """The run's unit pulls in the collection and starts after it ends (the collector's user and network, so the
    run's egress and writer role stay as they are); exit 75, a timeout or a kill restarts it, a refusal never."""
    run = SERVICES["goldpaper-run@.service"]
    owner = parse_unit(UNITS / "goldpaper-run@owner.service.d" / "collect.conf")   # `due` skips collect.service then
    for key in ("Wants", "After"):
        assert "goldpaper-collect.service" in " ".join(run["Unit"][key]).split()
        assert owner["Unit"][key] == ["goldpaper-collect-hourly.service"]
    assert 'cp "$TESTDIR/units/goldpaper-run@.service" "$TESTDIR/units/goldpaper-run@owner.service"' in (
        DEPLOY / "install.sh").read_text(), "the installer verifies the owner's run with its drop-in"
    assert (one(run, "Restart"), one(run, "RestartSec")) == ("on-failure", "30min")
    prevented, success = one(run, "RestartPreventExitStatus").split(), one(run, "SuccessExitStatus").split()
    assert sorted(prevented + success) == [str(c) for c in (cli.FAILED, cli.NOT_BUILT, cli.SKIPPED)]
    assert str(cli.RETRY) not in prevented + success
    assert "goldpaper-collect.service" not in {one(t, "Unit", "Timer") for t in TIMERS.values()}
    # an encrypted backup follows each run that ends well; no timer of its own
    assert one(run, "OnSuccess", "Unit") == one(SERVICES["goldpaper-review.service"], "OnSuccess", "Unit") == \
        "goldpaper-backup.service"
    assert "goldpaper-backup.service" not in {one(t, "Unit", "Timer") or n.replace(".timer", ".service")
                                              for n, t in TIMERS.items()}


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
    assert holders == {"claude_oauth_token": {"goldpaper-run@.service", "goldpaper-check.service",
                                              "goldpaper-review.service"},
                       "healthchecks_ping_url": {"goldpaper-health.service"},
                       "backup_age_recipient": {"goldpaper-backup.service"},
                       "gmail_app_password": {"goldpaper-notify.service"},
                       "gold_api_key": {"goldpaper-backfill.service"}}
    run = SERVICES["goldpaper-run@.service"]
    assert one(run, "User") == "goldpaper-agent" and one(run, "KillMode") == "control-group"
    # the agent searches and fetches the public web, never this host, the tailnet, private or metadata ranges
    assert one(run, "IPAddressDeny").split() == ["localhost", "link-local", "multicast", "10.0.0.0/8", "172.16.0.0/12",
                                                 "192.168.0.0/16", "100.64.0.0/10", "fc00::/7"]
    assert one(run, "IPAddressAllow") == "127.0.0.53"                       # the DNS stub
    (names,) = re.findall(r"^NAMES=\((.*)\)$", (DEPLOY / "set-secret.sh").read_text(), re.M)
    assert sorted(names.split()) == sorted(holders) == sorted(SECRET_ENV)   # install.sh and set-secret.sh use NAMES


def test_sudo_goldpaper_runs_each_command_as_a_user_whose_role_may_write_its_state():
    (case,) = re.findall(r"^\s*([\w|-]+)\) user=goldpaper-writer ;;$", (DEPLOY / "goldpaper-admin.sh").read_text(), re.M)
    writes = {"verify-chain": "chain", "token": "token", "source": "source", "budget": "budget", "period": "period",
              "review": "review"}
    for command, kind in writes.items():
        user = "goldpaper-writer" if command in case.split("|") else "goldpaper-sender"
        wr.check_role(wr.WRITER_ROLES[cli.WRITER_USER_ROLES[user]], "append_state", (kind, "k", {"active": True}))


def _next(spec: str, base: str, n: int) -> list[str]:
    r = subprocess.run([ANALYZE, "calendar", f"--iterations={n}", f"--base-time={base}", spec], capture_output=True,
                       text=True, timeout=30, check=True, env={"TZ": "UTC", "LANG": "C"})
    return re.findall(r"(?:Next elapse|Iter(?:ation|\.) #\d+): \w{3} (\S+ \S+) UTC", r.stdout)


def test_every_timer_has_its_service_and_belongs_to_the_target():
    for name, t in TIMERS.items():
        target = one(t, "Unit", "Timer") or name.replace(".timer", ".service")
        assert re.sub(r"@[^.]+\.service$", "@.service", target) in SERVICES, f"{name} → {target}"
        assert one(t, "WantedBy", "Install") == "goldpaper.target" and one(t, "PartOf", "Unit") == "goldpaper.target"
    assert parse_unit(UNITS / "goldpaper-notify.path")["Path"]["PathChanged"] == [f"{DATA}/outbox/queue"]
    persistent = {n for n, t in TIMERS.items() if one(t, "Persistent", "Timer") == "true"}
    assert persistent == {"goldpaper-verify-chain.timer"}


@pytest.mark.skipif(not ANALYZE, reason="systemd-analyze not installed")
def test_schedules_match_phase1():
    cal = {n: t["Timer"]["OnCalendar"] for n, t in TIMERS.items()}
    assert _next(cal["goldpaper-run-daily.timer"][0], "2026-10-31 07:00:00 UTC", 4) == \
        ["2026-10-31 13:00:00", "2026-10-31 14:00:00", "2026-11-02 07:00:00", "2026-11-02 13:00:00"]   # 12, 18, 19 PKT
    assert _next(cal["goldpaper-check.timer"][0], "2026-10-31 13:30:00 UTC", 5) == [   # hourly 11:00-21:00 PKT
        "2026-10-31 14:00:00", "2026-10-31 15:00:00", "2026-10-31 16:00:00", "2026-11-02 06:00:00",
        "2026-11-02 07:00:00"]                                       # every hour: its gate keeps clear of the runs
    assert len(cal["goldpaper-run-daily.timer"]) == 1
    # Business Recorder's print batch (about 04:30 PKT) before daytime items push it out of the 30-item feed
    assert _next(cal["goldpaper-collect-early.timer"][0], "2026-11-12 00:00:00 UTC", 2) == ["2026-11-12 23:50:00",
                                                                                           "2026-11-13 23:50:00"]
    assert _next(cal["goldpaper-verify-chain.timer"][0], "2026-10-27 00:00:00 UTC", 1) == ["2026-10-27 06:30:00"]
    assert _next(cal["goldpaper-review.timer"][0], "2026-10-31 18:00:00 UTC", 2) == [   # 22:30 PKT, Sundays too
        "2026-11-01 17:30:00", "2026-11-02 17:30:00"]
    assert _next(cal["goldpaper-health.timer"][0], "2026-10-27 13:00:00 UTC", 2) == ["2026-10-27 13:02:00",
                                                                                      "2026-10-27 13:17:00"]


def test_installer_creates_every_folder_a_unit_writes_and_enables_every_timer():
    text = (DEPLOY / "install.sh").read_text()
    assert 'for t in "$REL"/deploy/systemd/*.timer; do timers+=' in text and "egress" not in text
    assert 'systemctl enable "${timers[@]}" goldpaper-notify.path goldpaper-control.path goldpaper-dashboard.service' \
        in text
    created = set(re.findall(r'"\$DATA/([a-z/]+)"', text)) | {f"outbox/{s}" for s in ("queue", "alerts", "keys")}
    assert {p for n in SERVICES for p in rw(n) if p.removeprefix(DATA + "/") not in created} == {DROPIN}
    assert 'install -d -o root -g root -m 0755 "$UNIT_DIR/goldpaper-run-daily.timer.d"' in text


def test_no_model_names_in_deploy():
    for p in DEPLOY.rglob("*"):
        if p.is_file():
            t = p.read_text(encoding="utf-8")
            assert not re.search(r"^\s*model\s*=\s*\"[^\"]+\"", t, re.M), f"{p.name}: no model name"
    assert tomllib.loads((DEPLOY / "config.example.toml").read_text())["notifier"] == {"adapter": "outbox"}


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


def _set_secret(tmp_path, *args: str, value: str = "") -> subprocess.CompletedProcess:
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "GOLDPAPER_CREDENTIALS_DIR": str(tmp_path / "cred"),
           "GOLDPAPER_CONFIG": str(tmp_path / "config.toml"), "GOLDPAPER_DATA_DIR": str(tmp_path / "data")}
    return subprocess.run(["bash", str(DEPLOY / "set-secret.sh"), *args], input=value + "\n", env=env,
                          capture_output=True, text=True, timeout=30)


@pytest.mark.skipif(not IS_ROOT, reason="set-secret.sh runs as root only")
@pytest.mark.parametrize("name, value", [("unknown_name", "x"),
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
                   'to = "you at example"\n')
    r = _set_secret(tmp_path, "gmail_app_password", value="abcd efgh ijkl mnop")
    saved = tmp_path / "cred" / "gmail_app_password"
    assert r.returncode == 0 and saved.read_text() == "abcdefghijklmnop\n" and saved.stat().st_mode & 0o777 == 0o600
    assert not (attempts / "held.json").exists() and not (attempts / "channel.json").exists()   # the hold is lifted
    assert "Email stays off: [notifier] from is not set" in r.stderr and "to in" in r.stderr
    assert "abcd" not in r.stdout + r.stderr and "you at example" not in r.stderr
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
    """One plain address each; a value that is not one is asked for again and replaced where it stands (never a
    duplicate key); a key in another section is not the recipient; the file keeps its mode."""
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
    assert "to in" in r.stderr and "is not one plain email address." in r.stderr and "Set [notifier] to in" in r.stderr
    r = _helpers(cfg, 'ask_address to "your inbox"; ask_address from "the sender"',
                 answers="Me <you@example.org>\nyou@example.org\n  ai-sender@example.com  \n")
    assert r.returncode == 0 and r.stderr.count("not one plain email address (like name@example.com") == 1
    parsed = tomllib.loads(cfg.read_text())
    assert parsed["notifier"] == {"adapter": "outbox", "to": "you@example.org", "from": "ai-sender@example.com"}
    assert parsed["other"] == {"to": "x@example.org"} and cfg.stat().st_mode & 0o777 == 0o640
    cfg.write_text('[run]\nmode = "live"\n')
    _helpers(cfg, "set_notifier_key from ai-sender@example.com")
    assert tomllib.loads(cfg.read_text())["notifier"] == {"from": "ai-sender@example.com"}
    before = cfg.read_text()
    _helpers(cfg, "(ulimit -f 0; set_notifier_key to you@example.org) || true")   # a full disk
    assert cfg.read_text() == before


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
AT_UNITS = 'CREATED_REL=1 TIMERS_STOPPED=1 TAG=v0.1 UNIT_DIR=$PREFIX/units; install -d "$REL/deploy/systemd"; '
SWAP = _lines('ln -sfn "$REL"', "systemctl stop goldpaper-writer")      # the switch, then the units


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
    (AT_UNITS + "systemctl() { [[ $1 != daemon-reload ]] || return 1; }", SWAP, {STAY}),   # units swapped after the switch
    (AT_UNITS + 'touch "$REL/deploy/systemd/goldpaper-x.service" "$UNIT_DIR"', SWAP, {STAY}),   # a failed copy stops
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


def test_an_update_removes_the_units_it_no_longer_ships_and_their_links(tmp_path):
    units, wants = tmp_path / "units", tmp_path / "units" / "goldpaper.target.wants"
    setup = ('TAG=v0.1 UNIT_DIR=$PREFIX/units; install -d "$REL/deploy/systemd" "$UNIT_DIR/goldpaper.target.wants" '
             '"$UNIT_DIR/goldpaper-run@.service.d"; touch "$REL/deploy/systemd/goldpaper-kept.timer" '
             '"$UNIT_DIR/goldpaper-gone.timer" "$UNIT_DIR/goldpaper-run@.service.d/local.conf"; '
             'ln -s ../goldpaper-gone.timer ../goldpaper-kept.timer "$UNIT_DIR/goldpaper.target.wants/"\n')
    r = subprocess.run(["bash", "-c", _installer(tmp_path, setup + SWAP + "exit 0\n")], capture_output=True,
                       text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in units.iterdir()) == ["goldpaper-kept.timer", "goldpaper-run@.service.d",
                                                       "goldpaper.target.wants"]
    assert [p.name for p in wants.iterdir()] == ["goldpaper-kept.timer"]
    assert (units / "goldpaper-run@.service.d" / "local.conf").is_file(), "the admin's drop-ins stay"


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
        for _ in range(30):     # a signal landing just before bash blocks in `read` waits there unseen: resend
            p.send_signal(sig)
            with contextlib.suppress(subprocess.TimeoutExpired):
                p.wait(timeout=1)
            if p.returncode is not None:
                break
        assert p.returncode == 1
        err = (err + p.stderr.read()).decode()
    finally:
        os.close(master)
        os.close(slave)
    assert err.count("STOPPED") == 1 and "? \nSTOPPED: interrupted.\n" in err and "line" not in err
    assert err.count(REMOVED) == 1 and not rel.exists() and rel.parent.is_dir()


@pytest.mark.parametrize("listed, refused", [("goldpaper-run@daily.service loaded activating start run", True),
                                              ("", False)])
def test_an_update_refuses_while_a_run_is_running(tmp_path, listed, refused):
    """A oneshot run is 'activating' while it runs: is-active says no (exit 3), list-units with that state lists it."""
    stub = f'systemctl() {{ [[ $* == "list-units "*activating* ]] || return 3; echo "{listed}"; }}'
    body = f'{stub}\ninstall -d "$PREFIX/releases/v0.0"; ln -s "$PREFIX/releases/v0.0" "$PREFIX/current"\n' + \
        _lines("if [[ -L $PREFIX/current", 'say "Installing')
    r = subprocess.run(["bash", "-c", _installer(tmp_path, body)], capture_output=True, text=True, timeout=30)
    assert ("STOPPED: a predictor run is in progress" in r.stderr) is refused and r.returncode == refused, r.stderr


def test_installer_check_mode_refuses_an_untagged_checkout_and_changes_nothing(tmp_path):
    """In a throwaway repo with one commit and no tag; run as 'nobody' (the installer's own test run) it stops first
    at the root check."""
    (tmp_path / "deploy").mkdir()
    for f in ("install.sh", "set-secret.sh"):
        shutil.copy(DEPLOY / f, tmp_path / "deploy" / f)
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "deploy"], ["commit", "-qm", "untagged"]):
        subprocess.run(git + args, check=True, capture_output=True, timeout=30)
    before = [Path(p).exists() for p in ("/opt/goldpaper", "/var/lib/goldpaper", "/etc/goldpaper")]
    r = subprocess.run(["bash", str(tmp_path / "deploy" / "install.sh"), "--check"], capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 1 and "STOPPED" in r.stderr
    assert "STOPPED: HEAD is not a tagged release" in r.stderr or not IS_ROOT, r.stderr
    assert [Path(p).exists() for p in ("/opt/goldpaper", "/var/lib/goldpaper", "/etc/goldpaper")] == before


def test_installer_help_prints_the_header_only():
    text = (DEPLOY / "install.sh").read_text()
    r = subprocess.run(["bash", str(DEPLOY / "install.sh"), "--help"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and r.stdout == text[text.index("\n") + 1:text.index("\nset -Eeuo pipefail") + 1]
