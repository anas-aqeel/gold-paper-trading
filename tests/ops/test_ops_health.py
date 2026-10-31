"""Health checks and their limits, the one alert relay (open, new band, clear, the writer down) and the heartbeat, on
the real store. Frozen clock at 18:00 PKT Tue 27 Oct 2026 unless moved; no network."""

from __future__ import annotations

import dataclasses
import logging
from collections import namedtuple

import pytest

from goldpaper.ops import health
from goldpaper.output.compose import alert_message
from goldpaper.output.notifier import Outbox, OutboxNotifier
from goldpaper.types import Run, SendResult

TT, WORLD = health.TT_SERIES, health.WORLD_SERIES
Usage = namedtuple("Usage", "total used free")
STATES = {("clock", "offset"): {"offset_seconds": 0.4, "measured_at": "2026-10-27T12:55:00Z"},
          ("chain", "verify"): {"ok": True, "checked": 42, "checked_at": "2026-10-27T12:30:00Z"},
          ("token", "claude"): {"expires_on": "2027-06-01"}}


def make_healthy(k, settings, skip=()):
    """Everything within its limit at 18:00 PKT (13:00Z): skip names the parts to leave out."""
    if "tt" not in skip:
        k.obs(*TT, "422156", "2026-10-27T12:50:28Z")             # 9.5 min old, counter open
    k.obs(*WORLD, "4061.16", "2026-10-27T12:59:00Z")             # 1 min old, world market open
    k.fetches("2026-10-27T12:45:00Z")
    for (kind, key), data in STATES.items():
        if kind not in skip:
            k.at("2026-10-27T12:55:00Z").writer.append_state(kind, key, data)
    (settings.backups_dir / "20261027T120700Z.tar.gz.age").write_bytes(b"x")
    return k


@pytest.fixture
def healthy(kstore, settings, monkeypatch, writer_socket):
    monkeypatch.setattr(health, "_disk_usage", lambda p: Usage(100, 50, 50))
    return make_healthy(kstore, settings)


def _run(settings, k, clock, calendar, at=None):
    if at:
        clock.set(at)
    return {c.name: c for c in health.run_health(settings, store=k.reader, clock=clock, calendar=calendar)}


def test_all_checks_pass(settings, healthy, frozen_clock, calendar):
    checks = _run(settings, healthy, frozen_clock, calendar)
    assert set(checks) == {"tt_bar_age", "world_spot_age", "news_age", "disk_free", "clock_offset", "backup_age",
                           "chain_verified", "token_expiry_days", "writer_alive", "notify_delivery", "stuck_runs",
                           "agent_egress"}
    assert {n: c.message for n, c in checks.items() if not c.ok} == {}
    assert all(c.checked_at == "2026-10-27T13:00:00Z" for c in checks.values())
    assert checks["tt_bar_age"].message == "TT-bar price read 9 minutes ago (17:50 PKT)."
    assert (checks["disk_free"].value, checks["disk_free"].limit) == ("50%", "15%")


# ------------------------------------------------------------------ data age

def test_tt_bar_age(settings, healthy, frozen_clock, calendar):
    assert _run(settings, healthy, frozen_clock, calendar, "2026-10-27T13:25:28Z")["tt_bar_age"].ok    # 35 min
    c = _run(settings, healthy, frozen_clock, calendar, "2026-10-27T13:26:28Z")["tt_bar_age"]           # 36 min
    assert (c.ok, c.value, c.limit) == (False, "36 minutes", "35 minutes") and "would make no decision" in c.message
    c = _run(settings, healthy, frozen_clock, calendar, "2026-10-27T17:30:00Z")["tt_bar_age"]           # 22:30 PKT
    assert c.ok and c.limit == "market closed" and "counter is closed" in c.message


def test_tt_bar_missing(kstore, settings, frozen_clock, calendar, writer_socket):
    assert not _run(settings, make_healthy(kstore, settings, skip=("tt",)), frozen_clock, calendar)["tt_bar_age"].ok


def test_world_spot_age(settings, healthy, frozen_clock, calendar):
    assert _run(settings, healthy, frozen_clock, calendar, "2026-10-27T13:04:00Z")["world_spot_age"].ok     # 5 min
    c = _run(settings, healthy, frozen_clock, calendar, "2026-10-27T13:05:00Z")["world_spot_age"]           # 6 min
    assert not c.ok and "while its market is open" in c.message
    healthy.obs(*WORLD, "4061.16", "2026-10-30T20:50:00Z")      # Friday, 10 min before the 17:00 New York close
    c = _run(settings, healthy, frozen_clock, calendar, "2026-10-31T10:00:00Z")["world_spot_age"]
    assert not c.ok and "no price was read near its last close" in c.message
    healthy.obs(*WORLD, "4061.16", "2026-10-30T20:59:00Z")
    c = _run(settings, healthy, frozen_clock, calendar)["world_spot_age"]
    assert c.ok and c.limit == "last close"


def test_news_feed_late(settings, healthy, frozen_clock, calendar):
    c = _run(settings, healthy, frozen_clock, calendar, "2026-10-27T13:46:00Z")["news_age"]     # 61 min > 4 × 15 min
    assert not c.ok and c.value == "6 late" and "feed_brecorder_latest" in c.message and "partial" in c.message
    assert "feed_gdelt_gold" not in c.message                   # GDELT is hourly: 4 h allowed
    assert _run(settings, healthy, frozen_clock, calendar, "2026-10-27T13:45:00Z")["news_age"].ok


# ------------------------------------------------------------------ disk, clock, backup, chain, writer, token

@pytest.mark.parametrize("free,ok", [(15, True), (14, False)])
def test_disk_free(settings, healthy, frozen_clock, calendar, monkeypatch, free, ok):
    monkeypatch.setattr(health, "_disk_usage", lambda p: Usage(100, 100 - free, free))
    assert _run(settings, healthy, frozen_clock, calendar)["disk_free"].ok is ok


@pytest.mark.parametrize("offset,ok", [(1.9, True), (-1.9, True), (2.0, False), (-3.5, False)])
def test_clock_offset(settings, healthy, frozen_clock, calendar, offset, ok):
    healthy.writer.append_state("clock", "offset", {"offset_seconds": offset, "measured_at": "2026-10-27T12:55:00Z"})
    c = _run(settings, healthy, frozen_clock, calendar)["clock_offset"]
    assert c.ok is ok and ok or "no new call" in c.message
    assert not _run(settings, healthy, frozen_clock, calendar, "2026-10-27T14:56:00Z")["clock_offset"].ok   # > 2 h


def test_missing_states_fail(kstore, settings, frozen_clock, calendar, writer_socket):
    (settings.backups_dir).mkdir(exist_ok=True)
    checks = _run(settings, make_healthy(kstore, settings, skip=("clock", "chain", "token")), frozen_clock, calendar)
    assert not checks["clock_offset"].ok and not checks["chain_verified"].ok
    assert "has not been entered" in checks["token_expiry_days"].message


def test_backup_age(settings, healthy, frozen_clock, calendar):
    assert _run(settings, healthy, frozen_clock, calendar, "2026-10-27T13:37:00Z")["backup_age"].ok      # 90 min
    c = _run(settings, healthy, frozen_clock, calendar, "2026-10-27T13:38:00Z")["backup_age"]
    assert not c.ok and c.limit == "90 minutes"
    (settings.backups_dir / "latest.tar.gz.age").write_bytes(b"x")       # not a stamped name: ignored
    assert not _run(settings, healthy, frozen_clock, calendar)["backup_age"].ok
    (settings.backups_dir / "20261027T133000Z.tar.gz.age").write_bytes(b"x")
    assert _run(settings, healthy, frozen_clock, calendar)["backup_age"].ok
    for p in settings.backups_dir.iterdir():
        p.unlink()
    assert _run(settings, healthy, frozen_clock, calendar)["backup_age"].message == "No backup has been made yet."


def test_chain_verify_states(settings, healthy, frozen_clock, calendar):
    healthy.writer.append_state("chain", "verify", {"ok": False, "checked": 7, "checked_at": "2026-10-27T12:30:00Z",
                                                    "message": "break at seq 8"})
    c = _run(settings, healthy, frozen_clock, calendar)["chain_verified"]
    assert not c.ok and "new calls are paused" in c.message and "break at seq 8" in c.message
    healthy.writer.append_state("chain", "verify", {"ok": True, "checked": 7, "checked_at": "2026-10-26T10:00:00Z"})
    assert not _run(settings, healthy, frozen_clock, calendar)["chain_verified"].ok   # 27 h old


def test_writer_down(settings, healthy, frozen_clock, calendar, writer_socket):
    writer_socket.close()
    settings.writer_socket.unlink()
    c = _run(settings, healthy, frozen_clock, calendar)["writer_alive"]
    assert not c.ok and "not answering" in c.message


def test_notify_delivery_stuck_messages(settings, healthy, frozen_clock, calendar):
    m = alert_message(key="x", text="hello", cleared=False, clock=frozen_clock)
    OutboxNotifier(settings.outbox_dir, frozen_clock).send(m)
    assert _run(settings, healthy, frozen_clock, calendar)["notify_delivery"].ok      # waiting, never tried: fine
    ob = Outbox(settings.outbox_dir)
    for _ in range(3):
        ob.record_attempt(ob.waiting()[0].name, SendResult(msg_id=m.msg_id, ok=False, adapter="w"), m.created_at)
    c = _run(settings, healthy, frozen_clock, calendar)["notify_delivery"]
    assert not c.ok and c.value == "1 stuck" and "could not be delivered after 3 tries" in c.message


@pytest.mark.parametrize("expires_on,ok,limit", [
    ("2026-11-28", True, "more than 30 days"), ("2026-11-26", False, "30 days"), ("2026-11-10", False, "14 days"),
    ("2026-11-04", False, "14 days"), ("2026-11-03", False, "7 days"), ("2026-10-28", False, "1 days"),
    ("2026-10-27", False, "0 days"),             # expires today: the expired band
])
def test_token_expiry_bands(settings, healthy, frozen_clock, calendar, expires_on, ok, limit):
    healthy.writer.append_state("token", "claude", {"expires_on": expires_on})
    c = _run(settings, healthy, frozen_clock, calendar)["token_expiry_days"]
    assert (c.ok, c.limit) == (ok, limit) and (ok or "claude setup-token" in c.message)


def test_a_broken_check_does_not_hide_the_others(settings, healthy, frozen_clock, calendar, monkeypatch):
    monkeypatch.setattr(healthy.reader, "latest_observation", lambda *a, **k: 1 / 0)
    checks = _run(settings, healthy, frozen_clock, calendar)
    assert not checks["tt_bar_age"].ok and "could not run (ZeroDivisionError)" in checks["tt_bar_age"].message
    assert not checks["world_spot_age"].ok and checks["disk_free"].ok and checks["backup_age"].ok


def test_a_run_left_started_fails_the_stuck_runs_check(settings, healthy, frozen_clock, calendar):
    """A runner killed mid-run leaves its run 'started': health says so after the session timeout + 10 minutes."""
    healthy.writer.append_run(Run(run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYE", root_run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYE",
                                  mode="live", kind="daily", scheduled_for="2026-10-27T13:00:00Z",
                                  as_of="2026-10-27T13:00:00Z", started_at="2026-10-27T13:00:00Z"))
    assert _run(settings, healthy, frozen_clock, calendar, "2026-10-27T13:30:00Z")["stuck_runs"].ok
    c = _run(settings, healthy, frozen_clock, calendar, "2026-10-27T13:31:00Z")["stuck_runs"]
    assert not c.ok and "18:00 PKT" in c.message and "still marked running" in c.message


def test_a_missing_egress_allowlist_fails_health_in_live_mode(settings, healthy, frozen_clock, calendar, monkeypatch,
                                                               tmp_path):
    """Go-live blocker: until deploy/agent-egress.conf is installed, the predictor's sessions have open internet."""
    dropin = tmp_path / "goldpaper-run@.service.d" / "egress.conf"
    monkeypatch.setattr(health, "EGRESS_DROPINS", (dropin,))
    live = dataclasses.replace(settings, mode="live")
    c = _run(live, healthy, frozen_clock, calendar)["agent_egress"]
    assert not c.ok and "whole internet" in c.message and str(dropin) in c.message
    dropin.parent.mkdir()
    dropin.write_text("[Service]\nIPAddressDeny=any\n")
    assert _run(live, healthy, frozen_clock, calendar)["agent_egress"].ok
    assert _run(settings, healthy, frozen_clock, calendar)["agent_egress"].ok      # not the VPS: not checked


# ------------------------------------------------------------------ the one relay

def _queue(settings):
    return [p.read_text() for p in sorted((settings.outbox_dir / "queue").glob("*.txt"))]


def _relay(settings, k, clock, calendar, writer=None, notifier=None):
    checks = health.run_health(settings, store=k.reader, clock=clock, calendar=calendar)
    return health.relay(checks, store=k.reader, writer=writer or k.writer, clock=clock,
                        notifier=notifier or OutboxNotifier(settings.outbox_dir, clock))


def test_a_check_alerts_once_clears_and_reopens(settings, healthy, frozen_clock, calendar):
    assert _relay(settings, healthy, frozen_clock, calendar) == 0
    frozen_clock.set("2026-10-27T13:50:28Z")                  # TT-bar 60 min old (other checks fail too)
    assert _relay(settings, healthy, frozen_clock, calendar) >= 1
    assert any(t.startswith("Alert: TT-bar price is 60 minutes old") for t in _queue(settings))
    assert healthy.reader.state("alert", "relay:health:tt_bar_age")["open"] is True
    n = len(_queue(settings))
    frozen_clock.advance(minutes=15)
    assert _relay(settings, healthy, frozen_clock, calendar) == 0 and len(_queue(settings)) == n   # still open
    healthy.obs(*TT, "422156", "2026-10-27T14:04:00Z")
    _relay(settings, healthy, frozen_clock, calendar)
    assert any(t.startswith("Cleared: TT-bar price read 1 minute ago") for t in _queue(settings))
    assert healthy.reader.state("alert", "relay:health:tt_bar_age")["open"] is False
    frozen_clock.advance(minutes=60)                          # stale again → a new alert goes out
    _relay(settings, healthy, frozen_clock, calendar)
    assert sum(t.startswith("Alert: TT-bar price is") for t in _queue(settings)) == 2


def test_a_new_token_band_alerts_again(settings, healthy, frozen_clock, calendar):
    healthy.writer.append_state("token", "claude", {"expires_on": "2026-11-20"})   # 24 days: the 30-day band
    assert _relay(settings, healthy, frozen_clock, calendar) == 1
    healthy.obs(*TT, "422156", "2026-11-01T12:59:00Z", stored_at="2026-11-01T12:59:00Z")
    frozen_clock.set("2026-11-01T13:00:00Z")                  # 19 days: same band (a Sunday, world closed)
    assert not any("token" in t and "19 days" in t for t in _queue(settings))
    healthy.writer.append_state("token", "claude", {"expires_on": "2026-11-15"})   # 14 days: a new band
    _relay(settings, healthy, frozen_clock, calendar)
    assert any("expires in 14 days" in t for t in _queue(settings))
    healthy.writer.append_state("token", "claude", {"expires_on": "2027-11-01"})   # a new token entered
    _relay(settings, healthy, frozen_clock, calendar)
    assert any(t.startswith("Cleared: The Claude login token is good until 1 Nov 2027") for t in _queue(settings))


def test_a_failed_send_is_tried_again_and_a_dead_writer_never_repeats_all_clears(settings, healthy, frozen_clock,
                                                                                calendar):
    class Down:
        name = "down"

        def send(self, m):
            return SendResult(msg_id=m.msg_id, ok=False, adapter="down", detail="disk full")

    class DeadWriter:
        def append_state(self, *a, **k):
            raise ConnectionRefusedError("writer socket")
    frozen_clock.set("2026-10-27T13:50:28Z")
    assert _relay(settings, healthy, frozen_clock, calendar, notifier=Down()) == 0
    assert healthy.reader.state("alert", "relay:health:tt_bar_age") is None        # not recorded: tried again
    assert _relay(settings, healthy, frozen_clock, calendar, writer=DeadWriter()) >= 1   # the writer down still alerts
    n = len(_queue(settings))
    assert _relay(settings, healthy, frozen_clock, calendar, writer=DeadWriter()) == 0 and len(_queue(settings)) == n
    _relay(settings, healthy, frozen_clock, calendar)                              # recorded now
    healthy.obs(*TT, "422156", "2026-10-27T13:50:00Z")
    _relay(settings, healthy, frozen_clock, calendar, writer=DeadWriter())
    assert not any(t.startswith("Cleared: TT-bar") for t in _queue(settings))      # no all-clear until it is saved


def test_relay_sends_other_parts_alert_rows_once(settings, healthy, frozen_clock, calendar):
    """The robots guard and the collectors write ('alert', key) rows with writer.alert_state; health relays them; a
    row the runner sent itself (notified_at) and one a failing check of the same name covers are not sent again."""
    w = healthy.writer
    w.append_state("alert", "source_paused:src_app", {"open": True, "opened_at": "2026-10-27T12:00:00Z",
                                                      "text": "APP is paused: robots.txt now disallows the feed."})
    w.append_state("alert", "agent-crashed", {"open": True, "text": "x", "notified_at": "2026-10-27T12:00:00Z"})
    w.append_state("clock", "offset", {"offset_seconds": 3.0, "measured_at": "2026-10-27T12:55:00Z"})
    w.append_state("alert", "clock_offset", {"open": True, "opened_at": "2026-10-27T12:55:00Z", "text": "+3 s"})
    assert _relay(settings, healthy, frozen_clock, calendar) == 2              # the paused source and the clock check
    assert _relay(settings, healthy, frozen_clock, calendar) == 0              # once per opening
    assert sorted(t.split(".")[0] for t in _queue(settings) if t.startswith("Alert:")) == \
        ["Alert: APP is paused: robots", "Alert: Clock is 3"]
    w.append_state("alert", "source_paused:src_app", {"open": False, "opened_at": "2026-10-27T12:00:00Z",
                                                      "text": "APP is active again."})
    assert _relay(settings, healthy, frozen_clock, calendar) == 1
    assert any(t.startswith("Cleared: APP is active again.") for t in _queue(settings))


# ------------------------------------------------------------------ heartbeat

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
