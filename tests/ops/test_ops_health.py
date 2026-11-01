from __future__ import annotations

import dataclasses
import logging
from collections import namedtuple

import pytest

from goldpaper.ops import health
from goldpaper.output.compose import alert_message
from goldpaper.output.notifier import Outbox, OutboxNotifier
from goldpaper.types import Run, SendResult

Usage = namedtuple("Usage", "total used free")
STATES = {("clock", "offset"): {"offset_seconds": 0.4, "measured_at": "2026-10-27T12:55:00Z"},
          ("chain", "verify"): {"ok": True, "checked": 42, "checked_at": "2026-10-27T12:30:00Z"},
          ("token", "claude"): {"expires_on": "2027-06-01"}}


def make_healthy(k, settings, skip=()):
    """Everything within its limit at 18:00 PKT (13:00Z): skip names the states to leave out."""
    for (kind, key), data in STATES.items():
        if kind not in skip:
            k.at("2026-10-27T12:55:00Z").writer.append_state(kind, key, data)
    (settings.backups_dir / "20261027T120700Z.tar.gz.age").write_bytes(b"x")
    return k


@pytest.fixture
def healthy(kstore, settings, monkeypatch, writer_socket):
    monkeypatch.setattr(health, "_disk_usage", lambda p: Usage(100, 50, 50))
    return make_healthy(kstore, settings)


def _run(settings, k, clock, at=None):
    if at:
        clock.set(at)
    return {c.name: c for c in health.run_health(settings, store=k.reader, clock=clock)}


def test_all_checks_pass_and_none_watches_price_or_news_age(settings, healthy, frozen_clock):
    """Prices and news are read only at run start: the run's data gate judges them, not the health check."""
    checks = _run(settings, healthy, frozen_clock)
    assert set(checks) == {"disk_free", "clock_offset", "backup_age", "chain_verified", "token_expiry_days",
                           "writer_alive", "notify_delivery", "stuck_runs", "agent_egress"}
    assert {n: c.message for n, c in checks.items() if not c.ok} == {}
    assert all(c.checked_at == "2026-10-27T13:00:00Z" for c in checks.values())
    assert (checks["disk_free"].value, checks["disk_free"].limit) == ("50%", "15%")


@pytest.mark.parametrize("free,ok", [(15, True), (14, False)])
def test_disk_free(settings, healthy, frozen_clock, monkeypatch, free, ok):
    monkeypatch.setattr(health, "_disk_usage", lambda p: Usage(100, 100 - free, free))
    assert _run(settings, healthy, frozen_clock)["disk_free"].ok is ok


@pytest.mark.parametrize("offset,ok", [(1.9, True), (-1.9, True), (2.0, False), (-3.5, False)])
def test_clock_offset_is_the_last_measurement_however_old(settings, healthy, frozen_clock, offset, ok):
    healthy.writer.append_state("clock", "offset", {"offset_seconds": offset, "measured_at": "2026-10-27T12:55:00Z"})
    c = _run(settings, healthy, frozen_clock, "2026-10-28T06:00:00Z")["clock_offset"]   # 17 h later, before a run
    assert c.ok is ok and "27 Oct 2026, 17:55 PKT" in c.message and (ok or "no new decision" in c.message)


def test_missing_states_fail(kstore, settings, frozen_clock, writer_socket):
    checks = _run(settings, make_healthy(kstore, settings, skip=("clock", "chain", "token")), frozen_clock)
    assert not checks["clock_offset"].ok and not checks["chain_verified"].ok
    assert "has not been entered" in checks["token_expiry_days"].message


def test_backup_age_covers_saturday_evening_to_monday_after_its_retry(settings, healthy, frozen_clock):
    """The backup of the Tue 17:07 PKT run; a backup follows each run, so the limit spans Sun and a Mon retry."""
    assert _run(settings, healthy, frozen_clock, "2026-10-29T10:07:00Z")["backup_age"].ok      # 46 h
    c = _run(settings, healthy, frozen_clock, "2026-10-29T10:08:00Z")["backup_age"]
    assert not c.ok and c.limit == "46 hours" and "Newest backup is 46 hours old (limit 46 hours)" in c.message
    (settings.backups_dir / "latest.tar.gz.age").write_bytes(b"x")       # not a stamped name: ignored
    assert not _run(settings, healthy, frozen_clock)["backup_age"].ok
    (settings.backups_dir / "20261029T100000Z.tar.gz.age").write_bytes(b"x")
    assert _run(settings, healthy, frozen_clock)["backup_age"].ok
    for p in settings.backups_dir.iterdir():
        p.unlink()
    assert _run(settings, healthy, frozen_clock)["backup_age"].message == "No backup has been made yet."


def test_chain_verify_states(settings, healthy, frozen_clock):
    healthy.writer.append_state("chain", "verify", {"ok": False, "checked": 7, "checked_at": "2026-10-27T12:30:00Z",
                                                    "message": "break at seq 8"})
    c = _run(settings, healthy, frozen_clock)["chain_verified"]
    assert not c.ok and "new decisions are paused" in c.message and "break at seq 8" in c.message
    healthy.writer.append_state("chain", "verify", {"ok": True, "checked": 7, "checked_at": "2026-10-26T10:00:00Z"})
    assert not _run(settings, healthy, frozen_clock)["chain_verified"].ok   # 27 h old


def test_writer_down(settings, healthy, frozen_clock, writer_socket):
    writer_socket.close()
    settings.writer_socket.unlink()
    c = _run(settings, healthy, frozen_clock)["writer_alive"]
    assert not c.ok and "not answering" in c.message


def test_notify_delivery_stuck_messages(settings, healthy, frozen_clock):
    m = alert_message(key="x", text="hello", cleared=False, clock=frozen_clock)
    OutboxNotifier(settings.outbox_dir, frozen_clock).send(m)
    assert _run(settings, healthy, frozen_clock)["notify_delivery"].ok      # waiting, never tried: fine
    ob = Outbox(settings.outbox_dir)
    for _ in range(3):
        ob.record_attempt(ob.waiting()[0].name, SendResult(msg_id=m.msg_id, ok=False, adapter="w"), m.created_at)
    c = _run(settings, healthy, frozen_clock)["notify_delivery"]
    assert not c.ok and c.value == "1 stuck" and "could not be delivered after 3 tries" in c.message


@pytest.mark.parametrize("expires_on,ok,limit", [
    ("2026-11-28", True, "more than 30 days"), ("2026-11-26", False, "30 days"), ("2026-11-10", False, "14 days"),
    ("2026-11-04", False, "14 days"), ("2026-11-03", False, "7 days"), ("2026-10-28", False, "1 days"),
    ("2026-10-27", False, "0 days"),             # expires today: the expired band
])
def test_token_expiry_bands(settings, healthy, frozen_clock, expires_on, ok, limit):
    healthy.writer.append_state("token", "claude", {"expires_on": expires_on})
    c = _run(settings, healthy, frozen_clock)["token_expiry_days"]
    assert (c.ok, c.limit) == (ok, limit) and (ok or "claude setup-token" in c.message)


def test_a_broken_check_does_not_hide_the_others(settings, healthy, frozen_clock, monkeypatch):
    monkeypatch.setattr(healthy.reader, "runs", lambda *a, **k: 1 / 0)
    checks = _run(settings, healthy, frozen_clock)
    assert not checks["stuck_runs"].ok and "could not run (ZeroDivisionError)" in checks["stuck_runs"].message
    assert checks["disk_free"].ok and checks["backup_age"].ok and checks["clock_offset"].ok


def test_a_run_left_started_fails_the_stuck_runs_check(settings, healthy, frozen_clock):
    """A runner killed mid-run leaves its run 'started': health says so after the session timeout + 10 minutes."""
    healthy.writer.append_run(Run(run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYE", root_run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYE",
                                  mode="live", kind="daily", scheduled_for="2026-10-27T13:00:00Z",
                                  as_of="2026-10-27T13:00:00Z", started_at="2026-10-27T13:00:00Z"))
    assert _run(settings, healthy, frozen_clock, "2026-10-27T13:40:00Z")["stuck_runs"].ok
    c = _run(settings, healthy, frozen_clock, "2026-10-27T13:41:00Z")["stuck_runs"]
    assert not c.ok and "18:00 PKT" in c.message and "still marked running" in c.message


def test_a_missing_egress_allowlist_fails_health_in_live_mode(settings, healthy, frozen_clock, monkeypatch,
                                                               tmp_path):
    """Go-live blocker: until deploy/agent-egress.conf is installed, the predictor's sessions have open internet."""
    dropin = tmp_path / "goldpaper-run@.service.d" / "egress.conf"
    monkeypatch.setattr(health, "EGRESS_DROPINS", (dropin,))
    live = dataclasses.replace(settings, mode="live")
    c = _run(live, healthy, frozen_clock)["agent_egress"]
    assert not c.ok and "whole internet" in c.message and str(dropin) in c.message
    dropin.parent.mkdir()
    dropin.write_text("[Service]\nIPAddressDeny=any\n")
    assert _run(live, healthy, frozen_clock)["agent_egress"].ok
    assert _run(settings, healthy, frozen_clock)["agent_egress"].ok      # not the VPS: not checked


def _queue(settings):
    return [p.read_text() for p in sorted((settings.outbox_dir / "queue").glob("*.txt"))]


def _relay(settings, k, clock, writer=None, notifier=None):
    checks = health.run_health(settings, store=k.reader, clock=clock)
    return health.relay(checks, store=k.reader, writer=writer or k.writer, clock=clock,
                        notifier=notifier or OutboxNotifier(settings.outbox_dir, clock))


def _backup_limit_90_min(settings):
    """The relay tests use a stale backup as their alert: with a 90-minute limit, 17:07 PKT's is stale at 19:00 PKT."""
    return dataclasses.replace(settings, rules=dataclasses.replace(settings.rules, backup_max_age_minutes=90))


def test_a_check_alerts_once_clears_and_reopens(settings, healthy, frozen_clock):
    settings = _backup_limit_90_min(settings)
    assert _relay(settings, healthy, frozen_clock) == 0
    frozen_clock.set("2026-10-27T14:00:00Z")                  # the backup of 17:07 PKT is 113 min old
    assert _relay(settings, healthy, frozen_clock) == 1
    assert any(t.startswith("Alert: Newest backup is 113 minutes old") for t in _queue(settings))
    assert healthy.reader.state("alert", "relay:health:backup_age")["open"] is True
    n = len(_queue(settings))
    frozen_clock.advance(minutes=15)
    assert _relay(settings, healthy, frozen_clock) == 0 and len(_queue(settings)) == n   # still open
    (settings.backups_dir / "20261027T141000Z.tar.gz.age").write_bytes(b"x")
    _relay(settings, healthy, frozen_clock)
    assert any(t.startswith("Cleared: Newest backup is 5 minutes old") for t in _queue(settings))
    assert healthy.reader.state("alert", "relay:health:backup_age")["open"] is False
    frozen_clock.advance(minutes=120)                         # too old again → a new alert goes out
    _relay(settings, healthy, frozen_clock)
    assert sum(t.startswith("Alert: Newest backup is") for t in _queue(settings)) == 2


def test_a_new_token_band_alerts_again(settings, healthy, frozen_clock):
    healthy.writer.append_state("token", "claude", {"expires_on": "2026-11-20"})   # 24 days: the 30-day band
    assert _relay(settings, healthy, frozen_clock) == 1
    frozen_clock.set("2026-11-01T13:00:00Z")                  # 19 days: same band
    assert not any("token" in t and "19 days" in t for t in _queue(settings))
    healthy.writer.append_state("token", "claude", {"expires_on": "2026-11-15"})   # 14 days: a new band
    _relay(settings, healthy, frozen_clock)
    assert any("expires in 14 days" in t for t in _queue(settings))
    healthy.writer.append_state("token", "claude", {"expires_on": "2027-11-01"})   # a new token entered
    _relay(settings, healthy, frozen_clock)
    assert any(t.startswith("Cleared: The Claude login token is good until 1 Nov 2027") for t in _queue(settings))


def test_a_failed_send_is_tried_again_and_a_dead_writer_never_repeats_all_clears(settings, healthy, frozen_clock):
    settings = _backup_limit_90_min(settings)
    class Down:
        name = "down"

        def send(self, m):
            return SendResult(msg_id=m.msg_id, ok=False, adapter="down", detail="disk full")

    class DeadWriter:
        def append_state(self, *a, **k):
            raise ConnectionRefusedError("writer socket")
    frozen_clock.set("2026-10-27T14:00:00Z")                                       # the backup is too old
    assert _relay(settings, healthy, frozen_clock, notifier=Down()) == 0
    assert healthy.reader.state("alert", "relay:health:backup_age") is None        # not recorded: tried again
    assert _relay(settings, healthy, frozen_clock, writer=DeadWriter()) >= 1   # the writer down still alerts
    n = len(_queue(settings))
    assert _relay(settings, healthy, frozen_clock, writer=DeadWriter()) == 0 and len(_queue(settings)) == n
    _relay(settings, healthy, frozen_clock)                              # recorded now
    (settings.backups_dir / "20261027T135500Z.tar.gz.age").write_bytes(b"x")
    _relay(settings, healthy, frozen_clock, writer=DeadWriter())
    assert not any(t.startswith("Cleared: Newest backup") for t in _queue(settings))   # no all-clear until saved


def test_relay_sends_other_parts_alert_rows_once(settings, healthy, frozen_clock):
    """The collectors write ('alert', key) rows with writer.alert_state; health relays them; a
    row a failing check of the same name covers is not sent again."""
    w = healthy.writer
    w.append_state("alert", "source_paused:src_app", {"open": True, "opened_at": "2026-10-27T12:00:00Z",
                                                      "text": "APP is paused: the site answered HTTP 403."})
    w.append_state("clock", "offset", {"offset_seconds": 3.0, "measured_at": "2026-10-27T12:55:00Z"})
    w.append_state("alert", "clock_offset", {"open": True, "opened_at": "2026-10-27T12:55:00Z", "text": "+3 s"})
    assert _relay(settings, healthy, frozen_clock) == 2              # the paused source and the clock check
    assert _relay(settings, healthy, frozen_clock) == 0              # once per opening
    assert sorted(t.split(".")[0] for t in _queue(settings) if t.startswith("Alert:")) == \
        ["Alert: APP is paused: the site answered HTTP 403", "Alert: Clock was 3"]
    w.append_state("alert", "source_paused:src_app", {"open": False, "opened_at": "2026-10-27T12:00:00Z",
                                                      "text": "APP is active again."})
    assert _relay(settings, healthy, frozen_clock) == 1
    assert any(t.startswith("Cleared: APP is active again.") for t in _queue(settings))


class PingTransport:
    def __init__(self, status=200, error=None):
        self.status, self.error, self.urls = status, error, []

    def __call__(self, url, headers, timeout):
        self.urls.append((url, timeout))
        if self.error:
            raise OSError(self.error)
        return self.status, {}, b"OK"


PING = "https://ping.example.org/check-token-for-tests"


def test_heartbeat_ok_and_fail_urls():
    t = PingTransport()
    assert health.heartbeat(PING, ok=True, transport=t) and health.heartbeat(PING + "/", ok=False, transport=t)
    assert t.urls == [(PING, 10.0), (PING + "/fail", 10.0)]
    assert [health.token_band(d, (30, 14, 7, 1)) for d in (31, 30, 15, 14, 2, 1, 0, -3)] == \
        [None, 30, 30, 14, 7, 1, 0, 0]


@pytest.mark.parametrize("url,transport", [(None, PingTransport()), ("http://ping.example.org/plain", PingTransport()),
                                           (PING, PingTransport(status=500)), (PING, PingTransport(error="timed out"))])
def test_heartbeat_failures_return_false_and_never_log_the_url(url, transport, caplog):
    caplog.set_level(logging.WARNING, logger="goldpaper.health")
    assert health.heartbeat(url, ok=True, transport=transport) is False
    assert "check-token-for-tests" not in caplog.text and caplog.records
