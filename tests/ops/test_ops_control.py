"""The owner's controls (Stage 9): the whitelist, the spool to apply path (systemctl mocked, the store's real writer),
the run times' one source of truth (the timer first, each day at its own times) and what root refuses unread."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from datetime import timedelta

import pytest

from goldpaper import cli
from goldpaper.agent.budget import BudgetGovernor
from goldpaper.data.writer import WRITER_ROLES, check_role
from goldpaper.decision import events
from goldpaper.ops import control
from goldpaper.output import dashboard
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
    ({"action": ["run_now"]}, "one of"), ({"action": "pause", "review": "12:00"}, "takes action only"),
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

    def apply(owner=os.getuid(), fail=None):
        def systemctl(*args):
            calls.append(args)
            if args[0] == fail:
                raise subprocess.CalledProcessError(1, ["systemctl", *args])
        return control.apply(settings, store=kstore.reader, writer=kstore.writer, clock=clock,
                             notifier=OutboxNotifier(settings.outbox_dir, clock), owner=owner, systemctl=systemctl,
                             next_run=lambda: "2026-10-27T13:00:00Z", dropin=tmp_path / "times.conf")
    return spool, apply, calls, kstore.reader, settings, tmp_path


def mails(settings):
    return sorted(p.read_text().strip() for p in (settings.outbox_dir / "queue").glob("*.txt"))


def test_each_action_is_carried_out_recorded_and_confirmed_in_one_line(rig):
    spool, apply, calls, store, settings, tmp = rig
    now = parse_utc(NOW)
    for i, req in enumerate(({"action": "run_now"}, {"action": "pause"}, {"action": "skip_next"})):
        control.spool(spool, req, now + timedelta(seconds=i))     # taken in the order sent
    assert apply() == 3 and list(spool.iterdir()) == []
    assert calls == [("start", "--no-block", "goldpaper-run@owner.service")]
    assert (store.state("budget", "stop_all") or {})["active"] is True
    assert store.state("schedule", "skip")["slot"] == "2026-10-27T13:00:00Z"
    done = sorted(store.states("control").values(), key=lambda c: c["action"])
    assert [(c["action"], c["ok"]) for c in done] == [("pause", True), ("run_now", True), ("skip_next", True)]
    assert mails(settings) == ["Done: a full review started; its email follows when it is done.",
                               "Done: all runs are paused until you resume them.",
                               "Done: the 27 Oct 2026, 18:00 PKT run will be skipped."]
    assert store.state("budget", "stop_all")["reason"] == "Paused by you from the dashboard."
    control.spool(spool, {"action": "run_now"}, now)
    assert apply() == 0 and len(calls) == 1, "no review while paused"
    assert "Not done: Runs are paused; resume them first." in mails(settings)
    control.spool(spool, {"action": "resume"}, now)
    apply()
    assert store.state("budget", "stop_all")["active"] is False


def test_new_run_times_are_the_one_source_for_the_code_and_the_timer_from_the_next_day(rig, monkeypatch):
    spool, apply, calls, store, settings, tmp = rig
    sched = settings.data_dir / "control" / "schedule.json"
    control.spool(spool, {"action": "set_times", "review": "11:30", "evening": "17:00"}, parse_utc(NOW))
    seen_by = []
    monkeypatch.setattr(control, "_reload", lambda systemctl: seen_by.append(((tmp / "times.conf").exists(),
                                                                              sched.exists())))
    umask = os.umask(0o027)   # the control unit's
    try:
        assert apply() == 1 and seen_by == [(True, False)], "the timer has the times before the code reads them"
    finally:
        os.umask(umask)
    assert {p.stat().st_mode & 0o777 for p in (sched, tmp / "times.conf")} == {0o644}, "systemd and every job read them"
    assert json.loads(sched.read_text()) == {"slots": ["11:30", "17:00"], "from": "2026-10-28",
                                             "before": ["12:00", "18:00"]}
    assert sorted(p.name for p in sched.parent.iterdir()) == ["schedule.json", "spool"], "no temp file left"
    cal = [x.removeprefix("OnCalendar=") for x in (tmp / "times.conf").read_text().splitlines()[3:]]
    assert cal == [f"Mon..Sat *-*-* {t}:00 Asia/Karachi" for t in ("11:30", "17:00", "19:00")] + [
        f"Mon..Sat 2026-10-27 {t}:00 Asia/Karachi" for t in ("12:00", "18:00")], "the old times on today only"
    if shutil.which("systemd-analyze"):   # each a calendar systemd reads
        assert subprocess.run(["systemd-analyze", "calendar", *cal], capture_output=True, timeout=30).returncode == 0
    today, tomorrow = parse_utc(NOW), parse_utc("2026-10-27T19:30:00Z")     # 11:59 PM, then 12:30 AM PKT
    assert control.scheduled(settings, today).rules.run_slots_pkt == ("12:00", "18:00")
    assert control.scheduled(settings, tomorrow).rules.run_slots_pkt == ("11:30", "17:00")
    assert mails(settings) == ["Done: runs at 11:30 and 17:00 Karachi time, Monday to Saturday, from 28 Oct 2026."]
    seen = []
    monkeypatch.setitem(cli.COMMANDS, "due", lambda args, s: seen.append(s.rules.run_slots_pkt) or 0)
    monkeypatch.setattr(cli, "_clock", lambda: FrozenClock("2026-10-28T06:00:00Z"))   # Wed 11 AM PKT
    monkeypatch.setenv("GOLDPAPER_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(tmp / "none.toml"))
    cli.main(["due"])
    assert seen == [("11:30", "17:00")], "every job reads the same schedule"


def test_a_failed_reload_changes_nothing_and_says_so_in_plain_words(rig, capsys):
    spool, apply, calls, store, settings, tmp = rig
    (tmp / "times.conf").write_text("the earlier drop-in")
    for fail in ("daemon-reload", "restart"):
        control.spool(spool, {"action": "set_times", "review": "14:00", "evening": "20:00"}, parse_utc(NOW))
        assert apply(fail=fail) == 0
        assert (tmp / "times.conf").read_text() == "the earlier drop-in"
        assert not (settings.data_dir / "control" / "schedule.json").exists()
        assert control.scheduled(settings, parse_utc("2026-10-28T06:00:00Z")).rules.run_slots_pkt == ("12:00", "18:00")
    assert calls[-2:] == [("daemon-reload",), ("restart", "goldpaper-run-daily.timer")], "the old timer back"
    assert {c["result"] for c in store.states("control").values()} == {
        "The system could not carry it out, so nothing changed."}
    assert "CalledProcessError" in capsys.readouterr().err and all("Error" not in m for m in mails(settings))


def test_a_bad_or_foreign_request_is_refused_recorded_and_removed(rig):
    spool, apply, calls, store, settings, tmp = rig
    for n, text in enumerate(('{"action": "reboot"}', "not json", "[" * 4000, '{"action": ["run_now"]}',
                              '{"action": "run_now"}', '{"action": "run_now", "requested_at": "27 Oct"}',
                              '{"action": "run_now", "now": true}')):
        (spool / f"req_01M5Z80K90E4M2JBPP4EF0ZK{n}A.json").write_text(text)
    (tmp / "secret").write_text('{"action": "run_now"}')
    (spool / "req_01M5Z80K90E4M2JBPP4EF0ZKYC.json").symlink_to(tmp / "secret")
    assert apply() == 0 and list(spool.iterdir()) == [] and calls == [] and (tmp / "secret").exists()
    control.spool(spool, {"action": "run_now"}, parse_utc(NOW))
    assert apply(owner=os.getuid() + 1) == 0 and calls == [], "only what the dashboard user wrote"
    control.spool(spool, {"action": "run_now"}, parse_utc(NOW))
    assert apply(fail="start") == 0
    results = {c["result"] for c in store.states("control").values() if not c["ok"]}
    assert results == {"The action must be one of run_now, pause, resume, skip_next, set_times, review_run, "
                       "review_dates.",
                       "The request is not valid JSON.", "The request could not be read.",
                       "The request was not written by the dashboard.", "The request has no valid time it was sent.",
                       "run_now takes action only.", "The system could not carry it out, so nothing changed."}
    assert all(m.startswith("Not done: ") for m in mails(settings))
    assert {c["requested_at"] for c in store.states("control").values()} <= {None, NOW}, "UTC, or none"
    assert sorted(c["action"] for c in store.states("control").values()) == ["run_now"] * 4 + ["unknown"] * 6, \
        "a refusal names the action asked for, when it is one"


@pytest.mark.parametrize("make", [os.mkfifo, os.mkdir, lambda p: (os.mkdir(p), (p / "x").write_text("x"))])
def test_a_pipe_or_folder_in_the_spool_is_removed_unread_and_refused_in_plain_words(rig, make):
    """Root never waits on a pipe the dashboard user made, and leaves nothing that matches the path unit's glob
    (which would start it again and again)."""
    spool, apply, calls, store, settings, tmp = rig
    make(spool / "req_01M5Z80K90E4M2JBPP4EF0ZKYA.json")
    t = threading.Thread(target=apply, daemon=True)
    t.start()
    t.join(10)
    assert not t.is_alive(), "apply waited on the pipe"
    assert not list(spool.glob("*.json"))
    (c,) = store.states("control").values()
    assert (c["ok"], c["result"]) == (False, "The request was not written by the dashboard.")


def test_roots_writer_role_writes_the_controls_state_only():
    role = WRITER_ROLES["control"]
    for kind, key in (("control", "k"), ("budget", "stop_all"), ("schedule", "k")):
        check_role(role, "append_state", (kind, key, {"active": False}))
    for op, args in (("append_state", ("source", "k", {})), ("append_state", ("budget", "runs", {})),
                     ("append_records", []), ("append_run", None)):
        with pytest.raises(PermissionError):
            check_role(role, op, args)
    assert cli._writer_roles()[0].name == ("admin" if os.getuid() == 0 else "control")


def test_each_day_runs_at_its_own_times_after_a_change(rig, kstore, calendar, registries):
    """After today's last run the next is tomorrow's new review time: what skip_next records, what the schedule lists,
    and the hourly check at a new run time starts no event run."""
    spool, apply, calls, store, settings, tmp = rig
    control.spool(spool, {"action": "set_times", "review": "14:00", "evening": "20:00"}, parse_utc(NOW))
    apply()
    evening = "2026-10-27T14:30:00Z"                                     # Tue 7:30 PM PKT, after the 18:00 run
    rules = control.scheduled(settings, parse_utc(evening)).rules
    assert events.next_run(evening, calendar, registries, rules) == "2026-10-28T09:00:00Z"   # Wed 14:00 PKT
    assert events.next_run(NOW, calendar, registries, rules) == "2026-10-27T13:00:00Z"       # today's 18:00 still
    d = dashboard.Desk(settings=settings, store=store, clock=FrozenClock(NOW), registries=registries,
                       calendar=calendar, timers=dict)
    assert [n["at"] for n in dashboard.schedule(d)["next"]] == [
        "2026-10-27T13:00:00Z", "2026-10-28T09:00:00Z", "2026-10-28T15:00:00Z", "2026-10-29T09:00:00Z"]
    at = "2026-10-28T09:00:00Z"                                           # Wed 14:00 PKT: an hourly check too
    gov = BudgetGovernor(store=store, writer=None, rules=settings.rules, clock=FrozenClock(at))
    assert events.gate(store, gov, calendar, registries, control.scheduled(settings, parse_utc(at)).rules, at,
                       False) == "a scheduled run started at 28 Oct 2026, 14:00 PKT"


@pytest.mark.parametrize("request_, words", [
    ({"action": "review_run", "run_id": "../etc"}, "A review names a run by its run id."),
    ({"action": "review_dates", "from": "2026-10-28", "to": "2026-10-27"}, "Review dates run forward"),
    ({"action": "review_dates", "from": "2026-09-01", "to": "2026-10-27"}, "at most 31 days"),
    ({"action": "review_dates", "from": "27 Oct", "to": "2026-10-27"}, "Review dates are YYYY-MM-DD."),
    ({"action": "review_run", "run_id": "run_01M5Z80K90E4M2JBPP4EF0ZKYE", "note": "x"}, "takes action, run_id only")])
def test_a_review_request_is_checked(request_, words):
    with pytest.raises(ValueError, match=words):
        control.check(request_)


def test_the_run_pages_review_button_and_review_these_dates_queue_the_owners(rig, kstore, settings):
    """Stage 17: each spooled request queues the decisions it names for tonight's reviews, his first."""
    from goldpaper.decision import reviews
    from kfixtures import PREV_RUN_ID, full_run
    spool, apply, *_ = rig
    full_run(kstore, settings, run_id=PREV_RUN_ID, as_of="2026-10-26T13:00:00Z")
    for req in ({"action": "review_run", "run_id": PREV_RUN_ID}, {"action": "review_dates", "from": "2026-10-26",
                                                              "to": "2026-10-28"}):
        control.spool(spool, req, parse_utc(NOW))
    assert apply() == 1, "the second finds the decision queued already: refused, recorded"
    assert [r["kind"] for r in kstore.reader.states(reviews.KIND).values()] == ["owner"]
    assert {c["result"] for c in kstore.reader.states("control").values()} == {
        "1 review queued: up to 3 run each night at 22:30, yours first.",
        "No decision there to review, or its review is queued already."}
