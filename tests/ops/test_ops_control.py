"""The owner's controls (Stage 9): the whitelist, the spool to apply path (systemctl mocked, the store's real writer),
the run times' one source of truth and an owner-skipped slot."""
from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

from goldpaper import cli
from goldpaper.data.writer import WRITER_ROLES, check_role
from goldpaper.ops import control
from goldpaper.output.notifier import OutboxNotifier
from goldpaper.timeutil import FrozenClock, parse_utc

NOW = "2026-10-27T10:00:00Z"            # Tue 27 Oct, 3 PM PKT


@pytest.mark.parametrize("request_", [{"action": a} for a in ("run_now", "pause", "resume", "skip_next")] + [
    {"action": "set_times", "review": "10:00", "evening": "13:00"},
    {"action": "set_times", "review": "12:00", "evening": "21:00"}])
def test_the_whitelist_takes_each_action(request_):
    assert control.check(request_) == request_


@pytest.mark.parametrize("request_, words", [
    (None, "one of"), ([], "one of"), ({}, "one of"), ({"action": "reboot"}, "one of"), ({"action": 1}, "one of"),
    ({"action": "pause", "review": "12:00"}, "takes action only"),
    ({"action": "set_times", "review": "12:00"}, "takes action, evening, review only"),
    ({"action": "set_times", "review": "12:00", "evening": "18:00", "days": "Sun"}, "takes action"),
    ({"action": "set_times", "review": "9:00", "evening": "18:00"}, "HH:MM"),
    ({"action": "set_times", "review": "12:00", "evening": 1800}, "HH:MM"),
    ({"action": "set_times", "review": "12:00", "evening": "24:00"}, "HH:MM"),
    ({"action": "set_times", "review": "09:59", "evening": "18:00"}, "between 10:00 and 21:00"),
    ({"action": "set_times", "review": "12:00", "evening": "21:01"}, "between 10:00 and 21:00"),
    ({"action": "set_times", "review": "18:00", "evening": "12:00"}, "at least 3 hours"),
    ({"action": "set_times", "review": "12:00", "evening": "14:59"}, "at least 3 hours")])
def test_the_whitelist_refuses_everything_else_in_plain_words(request_, words):
    with pytest.raises(ValueError, match=words):
        control.check(request_)


@pytest.fixture
def rig(kstore, settings, tmp_path):
    (spool := settings.data_dir / "control" / "spool").mkdir(parents=True)
    calls, clock = [], FrozenClock(NOW)

    def apply(owner=os.getuid(), fail=False):
        def systemctl(*args):
            calls.append(args)
            if fail:
                raise subprocess.CalledProcessError(1, ["systemctl", *args])
        return control.apply(settings, writer=kstore.writer, notifier=OutboxNotifier(settings.outbox_dir, clock),
                             clock=clock, next_run=lambda: "2026-10-27T13:00:00Z", systemctl=systemctl, owner=owner,
                             dropin=tmp_path / "times.conf")
    return spool, apply, calls, kstore.reader, settings, tmp_path


def mails(settings):
    return sorted(p.read_text().strip() for p in (settings.outbox_dir / "queue").glob("*.txt"))


def test_each_action_is_carried_out_recorded_and_confirmed_in_one_line(rig):
    spool, apply, calls, store, settings, tmp = rig
    now = parse_utc(NOW)
    for req in ({"action": "run_now"}, {"action": "pause"}, {"action": "skip_next"}):
        control.spool(spool, req, now)
    assert apply() == 3 and list(spool.iterdir()) == []
    assert calls == [("start", "--no-block", "goldpaper-run@owner.service")]
    assert (store.state("budget", "stop_all") or {})["active"] is True
    assert store.state("schedule", "skip")["slot"] == "2026-10-27T13:00:00Z"
    done = sorted(store.states("control").values(), key=lambda c: c["action"])
    assert [(c["action"], c["ok"]) for c in done] == [("pause", True), ("run_now", True), ("skip_next", True)]
    assert mails(settings) == ["Done: a full review started; its email follows when it is done.",
                               "Done: all runs are paused until you resume them.",
                               "Done: the 27 Oct 2026, 18:00 PKT run will be skipped."]
    control.spool(spool, {"action": "resume"}, now)
    apply()
    assert store.state("budget", "stop_all")["active"] is False


def test_new_run_times_are_the_one_source_for_the_code_and_the_timer_from_the_next_day(rig, monkeypatch):
    spool, apply, calls, store, settings, tmp = rig
    control.spool(spool, {"action": "set_times", "review": "11:30", "evening": "17:00"}, parse_utc(NOW))
    assert apply() == 1 and calls == [("daemon-reload",), ("restart", "goldpaper-run-daily.timer")]
    assert json.loads((settings.data_dir / "control" / "schedule.json").read_text()) == {
        "slots": ["11:30", "17:00"], "from": "2026-10-28", "before": ["12:00", "18:00"]}
    cal = [x.removeprefix("OnCalendar=") for x in (tmp / "times.conf").read_text().splitlines()[3:]]
    assert cal == [f"Mon..Sat *-*-* {t}:00 Asia/Karachi" for t in ("11:30", "12:00", "17:00", "18:00", "19:00")]
    if shutil.which("systemd-analyze"):   # each a calendar systemd reads
        assert subprocess.run(["systemd-analyze", "calendar", *cal], capture_output=True, timeout=30).returncode == 0
    today, tomorrow = parse_utc(NOW), parse_utc("2026-10-27T19:30:00Z")     # 11:59 PM, then 12:30 AM PKT
    assert control.scheduled(settings, today).rules.run_slots_pkt == ("12:00", "18:00")
    assert control.slots(settings, tomorrow) == ("11:30", "17:00")
    assert mails(settings) == ["Done: runs at 11:30 and 17:00 Karachi time, Monday to Saturday, from 28 Oct 2026."]
    seen = []
    monkeypatch.setitem(cli.COMMANDS, "due", lambda args, s: seen.append(s.rules.run_slots_pkt) or 0)
    monkeypatch.setattr(cli, "_clock", lambda: FrozenClock("2026-10-28T06:00:00Z"))   # Wed 11 AM PKT
    monkeypatch.setenv("GOLDPAPER_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(tmp / "none.toml"))
    cli.main(["due"])
    assert seen == [("11:30", "17:00")], "every job reads the same schedule"


def test_a_bad_or_foreign_request_is_refused_recorded_and_removed(rig):
    spool, apply, calls, store, settings, tmp = rig
    (spool / "req_01M5Z80K90E4M2JBPP4EF0ZKYA.json").write_text('{"action": "reboot"}')
    (spool / "req_01M5Z80K90E4M2JBPP4EF0ZKYB.json").write_text("not json")
    (tmp / "secret").write_text('{"action": "run_now"}')
    (spool / "req_01M5Z80K90E4M2JBPP4EF0ZKYC.json").symlink_to(tmp / "secret")
    assert apply() == 0 and list(spool.iterdir()) == [] and calls == [] and (tmp / "secret").exists()
    control.spool(spool, {"action": "run_now"}, parse_utc(NOW))
    assert apply(owner=os.getuid() + 1) == 0 and calls == [], "only what the dashboard user wrote"
    control.spool(spool, {"action": "run_now"}, parse_utc(NOW))
    assert apply(fail=True) == 0
    results = {c["result"] for c in store.states("control").values() if not c["ok"]}
    assert results == {"The action must be one of run_now, pause, resume, skip_next, set_times.",
                       "The request is not valid JSON.", "The request could not be read.",
                       "The request was not written by the dashboard.",
                       "Command '['systemctl', 'start', '--no-block', 'goldpaper-run@owner.service']' returned "
                       "non-zero exit status 1."}
    assert all(m.startswith("Not done: ") for m in mails(settings))


def test_roots_writer_role_writes_the_controls_state_only():
    role = WRITER_ROLES["control"]
    for kind in ("control", "budget", "schedule"):
        check_role(role, "append_state", (kind, "k", {"active": False}))
    for op, args in (("append_state", ("source", "k", {})), ("append_records", []), ("append_run", None)):
        with pytest.raises(PermissionError):
            check_role(role, op, args)
    assert cli._writer_roles()[0].name == ("admin" if os.getuid() == 0 else "control")
