"""Health checks, their thresholds, alerts (open, repeat, clear, token bands) and the heartbeat ping.
Frozen clock at 18:00 PKT Tue 27 Oct 2026 unless moved; fake store; no network."""

from __future__ import annotations

import logging
from collections import namedtuple

import pytest

from goldpaper.contracts import Registries
from goldpaper.ops import health
from goldpaper.output.notifier import OutboxNotifier
from goldpaper.types import SendResult

TT, WORLD = health.TT_SERIES, health.WORLD_SERIES
Usage = namedtuple("Usage", "total used free")


@pytest.fixture
def healthy(settings, store, frozen_clock, monkeypatch, writer_socket):
    """Everything within its limit at 18:00 PKT (13:00Z) on Tue 27 Oct 2026."""
    store.put_obs(*TT, "2026-10-27T12:50:28Z")              # 9.5 min old, counter open
    store.put_obs(*WORLD, "2026-10-27T12:59:00Z")           # 1 min old, world market open
    for f in Registries(settings.registry_dir).active_feeds():
        if f["kind"] in health.NEWS_KINDS:
            store.put_fetch(f["feed_id"], "2026-10-27T12:45:00Z")
    store.state_rows[("clock", "offset")] = {"offset_seconds": 0.4, "measured_at": "2026-10-27T12:55:00Z",
                                             "source": "https Date"}
    store.state_rows[("chain", "verify")] = {"ok": True, "checked": 42, "head_hash": "sha256:00",
                                             "checked_at": "2026-10-27T12:30:00Z"}
    store.state_rows[("token", "claude")] = {"expires_on": "2027-06-01"}
    store.state_rows[("source", "src_app")] = {"paused": False, "reason": None, "since": None}
    (settings.backups_dir / "20261027T120700Z.tar.gz.age").write_bytes(b"x")
    monkeypatch.setattr(health, "_disk_usage", lambda p: Usage(100, 50, 50))
    return store


def _by_name(checks):
    return {c.name: c for c in checks}


def _run(settings, store, clock, calendar):
    return _by_name(health.run_health(settings, store=store, clock=clock, calendar=calendar))


def test_all_checks_pass(settings, healthy, frozen_clock, calendar):
    checks = _run(settings, healthy, frozen_clock, calendar)
    assert set(checks) == {"tt_bar_age", "world_spot_age", "news_age", "disk_free",
                           "clock_offset", "backup_age", "chain_verified", "token_expiry_days", "writer_alive",
                           "notify_delivery", "stuck_runs", "agent_egress"}
    failing = {n: c.message for n, c in checks.items() if not c.ok}
    assert failing == {}
    assert all(c.checked_at == "2026-10-27T13:00:00Z" for c in checks.values())
    assert checks["tt_bar_age"].message == "TT-bar price read 9 minutes ago (17:50 PKT)."
    assert checks["disk_free"].value == "50%" and checks["disk_free"].limit == "15%"
    assert ("latest_observation", *TT, "2026-10-27T13:00:00Z", "test") in healthy.calls   # stored_by the check time


# ------------------------------------------------------------------ data age

def test_tt_bar_threshold_in_counter_hours(settings, healthy, frozen_clock, calendar):
    healthy.put_obs(*TT, "2026-10-27T12:25:00Z")             # exactly 35 min: still fresh
    assert _run(settings, healthy, frozen_clock, calendar)["tt_bar_age"].ok
    healthy.put_obs(*TT, "2026-10-27T12:24:00Z")             # 36 min: stale
    c = _run(settings, healthy, frozen_clock, calendar)["tt_bar_age"]
    assert not c.ok and c.value == "36 minutes" and c.limit == "35 minutes"
    assert "A run now would make no decision" in c.message


def test_tt_bar_outside_counter_hours_is_market_closed(settings, healthy, frozen_clock, calendar):
    frozen_clock.set("2026-10-27T17:30:00Z")                 # 22:30 PKT: counter closed
    healthy.put_obs(*TT, "2026-10-27T15:55:00Z")
    c = _run(settings, healthy, frozen_clock, calendar)["tt_bar_age"]
    assert c.ok and c.limit == "market closed" and "counter is closed" in c.message


def test_tt_bar_missing(settings, healthy, frozen_clock, calendar):
    del healthy.obs[TT]
    assert not _run(settings, healthy, frozen_clock, calendar)["tt_bar_age"].ok


def test_world_spot_threshold_while_open(settings, healthy, frozen_clock, calendar):
    healthy.put_obs(*WORLD, "2026-10-27T12:55:00Z")          # 5 min
    assert _run(settings, healthy, frozen_clock, calendar)["world_spot_age"].ok
    healthy.put_obs(*WORLD, "2026-10-27T12:54:00Z")          # 6 min
    c = _run(settings, healthy, frozen_clock, calendar)["world_spot_age"]
    assert not c.ok and "while its market is open" in c.message


def test_world_spot_weekend_counts_the_last_close(settings, healthy, frozen_clock, calendar):
    frozen_clock.set("2026-10-31T10:00:00Z")                 # Saturday: closed since Fri 17:00 New York (21:00Z)
    healthy.put_obs(*WORLD, "2026-10-30T20:59:00Z")
    c = _run(settings, healthy, frozen_clock, calendar)["world_spot_age"]
    assert c.ok and c.limit == "last close"
    healthy.put_obs(*WORLD, "2026-10-30T20:50:00Z")          # 10 min before the close: the close was missed
    assert not _run(settings, healthy, frozen_clock, calendar)["world_spot_age"].ok


def test_news_feed_late(settings, healthy, frozen_clock, calendar):
    healthy.put_fetch("feed_brecorder_latest", "2026-10-27T11:59:00Z")   # 61 min > 4 × 15 min
    c = _run(settings, healthy, frozen_clock, calendar)["news_age"]
    assert not c.ok and c.value == "1 late" and "feed_brecorder_latest" in c.message and "partial" in c.message
    healthy.put_fetch("feed_brecorder_latest", "2026-10-27T12:00:00Z")   # exactly 60 min: fine
    healthy.put_fetch("feed_gdelt_gold", "2026-10-27T09:00:00Z")         # GDELT hourly: 4 h allowed
    assert _run(settings, healthy, frozen_clock, calendar)["news_age"].ok


# ------------------------------------------------------------------ disk, clock, backup, chain, writer

@pytest.mark.parametrize("free,ok", [(15, True), (14, False), (90, True)])
def test_disk_free(settings, healthy, frozen_clock, calendar, monkeypatch, free, ok):
    monkeypatch.setattr(health, "_disk_usage", lambda p: Usage(100, 100 - free, free))
    assert _run(settings, healthy, frozen_clock, calendar)["disk_free"].ok is ok


@pytest.mark.parametrize("offset,ok", [(1.9, True), (-1.9, True), (2.0, False), (-3.5, False)])
def test_clock_offset(settings, healthy, frozen_clock, calendar, offset, ok):
    healthy.state_rows[("clock", "offset")]["offset_seconds"] = offset
    c = _run(settings, healthy, frozen_clock, calendar)["clock_offset"]
    assert c.ok is ok
    if not ok:
        assert "no new call" in c.message


def test_clock_offset_missing_or_old(settings, healthy, frozen_clock, calendar):
    healthy.state_rows[("clock", "offset")]["measured_at"] = "2026-10-27T10:59:00Z"   # over 2 h ago
    assert not _run(settings, healthy, frozen_clock, calendar)["clock_offset"].ok
    del healthy.state_rows[("clock", "offset")]
    assert not _run(settings, healthy, frozen_clock, calendar)["clock_offset"].ok


def test_backup_age(settings, healthy, frozen_clock, calendar):
    frozen_clock.set("2026-10-27T13:37:00Z")                 # 90 min after the 12:07Z backup
    assert _run(settings, healthy, frozen_clock, calendar)["backup_age"].ok
    frozen_clock.set("2026-10-27T13:38:00Z")                 # 91 min
    c = _run(settings, healthy, frozen_clock, calendar)["backup_age"]
    assert not c.ok and c.limit == "90 minutes"
    (settings.backups_dir / "latest.tar.gz.age").write_bytes(b"x")       # not a stamped name: ignored
    (settings.backups_dir / "20261027T133000Z.tar.gz.age").write_bytes(b"x")
    assert _run(settings, healthy, frozen_clock, calendar)["backup_age"].ok


def test_no_backup_yet(settings, healthy, frozen_clock, calendar):
    (settings.backups_dir / "20261027T120700Z.tar.gz.age").unlink()
    assert _run(settings, healthy, frozen_clock, calendar)["backup_age"].message == "No backup has been made yet."


def test_chain_verify_states(settings, healthy, frozen_clock, calendar):
    healthy.state_rows[("chain", "verify")] = {"ok": False, "checked": 7, "head_hash": None,
                                               "checked_at": "2026-10-27T12:30:00Z", "message": "break at seq 8"}
    c = _run(settings, healthy, frozen_clock, calendar)["chain_verified"]
    assert not c.ok and "new calls are paused" in c.message and "break at seq 8" in c.message
    healthy.state_rows[("chain", "verify")] = {"ok": True, "checked": 7, "checked_at": "2026-10-26T10:00:00Z"}
    assert not _run(settings, healthy, frozen_clock, calendar)["chain_verified"].ok   # 27 h old
    del healthy.state_rows[("chain", "verify")]
    assert not _run(settings, healthy, frozen_clock, calendar)["chain_verified"].ok


def test_writer_down(settings, healthy, frozen_clock, calendar, writer_socket):
    writer_socket.close()
    settings.writer_socket.unlink()
    c = _run(settings, healthy, frozen_clock, calendar)["writer_alive"]
    assert not c.ok and "not answering" in c.message


def test_notify_delivery_stuck_messages(settings, healthy, frozen_clock, calendar):
    from goldpaper.output.compose import alert_message
    from goldpaper.output.notifier import Outbox
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    m = alert_message(key="x", text="hello", cleared=False, clock=frozen_clock)
    ob.send(m)
    assert _run(settings, healthy, frozen_clock, calendar)["notify_delivery"].ok      # waiting, never tried: fine
    name = Outbox(settings.outbox_dir).waiting()[0].name
    for _ in range(3):
        Outbox(settings.outbox_dir).record_attempt(name, SendResult(msg_id=m.msg_id, ok=False, adapter="w"),
                                                   "2026-10-27T13:00:00Z")
    c = _run(settings, healthy, frozen_clock, calendar)["notify_delivery"]
    assert not c.ok and c.value == "1 stuck" and "could not be delivered after 3 tries" in c.message


# ------------------------------------------------------------------ token expiry bands (30, 14, 7, 1 days)

@pytest.mark.parametrize("expires_on,ok,limit", [
    ("2026-11-28", True, "more than 30 days"),   # 32 days
    ("2026-11-26", False, "30 days"),            # 30 days
    ("2026-11-10", False, "14 days"),            # 14 days
    ("2026-11-04", False, "14 days"),            # 8 days: still the 14-day band
    ("2026-11-03", False, "7 days"),
    ("2026-10-28", False, "1 days"),
    ("2026-10-27", False, "0 days"),             # expires today: expired band
])
def test_token_expiry_bands(settings, healthy, frozen_clock, calendar, expires_on, ok, limit):
    healthy.state_rows[("token", "claude")] = {"expires_on": expires_on}
    c = _run(settings, healthy, frozen_clock, calendar)["token_expiry_days"]
    assert (c.ok, c.limit) == (ok, limit)
    if not ok:
        assert "claude setup-token" in c.message


def test_token_expiry_not_entered(settings, healthy, frozen_clock, calendar):
    del healthy.state_rows[("token", "claude")]
    c = _run(settings, healthy, frozen_clock, calendar)["token_expiry_days"]
    assert not c.ok and "has not been entered" in c.message


def test_a_broken_check_does_not_hide_the_others(settings, healthy, frozen_clock, calendar, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(healthy, "latest_observation", boom)
    checks = _run(settings, healthy, frozen_clock, calendar)
    assert not checks["tt_bar_age"].ok and "could not run" in checks["tt_bar_age"].message
    assert not checks["world_spot_age"].ok
    assert checks["disk_free"].ok and checks["backup_age"].ok


# ------------------------------------------------------------------ alerts through the notifier

def _queue(settings):
    return sorted((settings.outbox_dir / "queue").glob("*.txt"))


def _tt_only(settings, store, clock, calendar):
    return [c for c in health.run_health(settings, store=store, clock=clock, calendar=calendar)
            if c.name == "tt_bar_age"]


def test_alerts_open_once_clear_and_reopen(settings, healthy, writer, frozen_clock, calendar):
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    assert health.alerts_for(_run(settings, healthy, frozen_clock, calendar).values(), store=healthy, writer=writer,
                             notifier=ob, clock=frozen_clock) == 0
    healthy.put_obs(*TT, "2026-10-27T12:00:00Z")             # 60 min old
    checks = _tt_only(settings, healthy, frozen_clock, calendar)
    assert health.alerts_for(checks, store=healthy, writer=writer, notifier=ob, clock=frozen_clock) == 1
    st = healthy.state("alert", "health:tt_bar_age")
    assert st["open"] is True and st["opened_at"] == "2026-10-27T13:00:00Z" and st["limit"] == "35 minutes"
    assert _queue(settings)[0].read_text().startswith("Alert: TT-bar price is 60 minutes old")
    frozen_clock.advance(minutes=15)
    checks = _tt_only(settings, healthy, frozen_clock, calendar)
    assert health.alerts_for(checks, store=healthy, writer=writer, notifier=ob, clock=frozen_clock) == 0   # still open
    healthy.put_obs(*TT, "2026-10-27T13:14:00Z")             # fresh again
    checks = _tt_only(settings, healthy, frozen_clock, calendar)
    assert health.alerts_for(checks, store=healthy, writer=writer, notifier=ob, clock=frozen_clock) == 1
    st = healthy.state("alert", "health:tt_bar_age")
    assert st["open"] is False and st["cleared_at"] == "2026-10-27T13:15:00Z"
    assert st["opened_at"] == "2026-10-27T13:00:00Z"
    assert any(p.read_text().startswith("Cleared: TT-bar price read 1 minute ago") for p in _queue(settings))
    frozen_clock.advance(minutes=60)                         # stale again → a new alert goes out
    checks = _tt_only(settings, healthy, frozen_clock, calendar)
    assert health.alerts_for(checks, store=healthy, writer=writer, notifier=ob, clock=frozen_clock) == 1
    assert len(_queue(settings)) == 3
    assert healthy.state("alert", "health:tt_bar_age")["opened_at"] == "2026-10-27T14:15:00Z"


def test_token_band_change_alerts_again(settings, healthy, writer, frozen_clock, calendar):
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)

    def run():
        checks = [c for c in health.run_health(settings, store=healthy, clock=frozen_clock, calendar=calendar)
                  if c.name == "token_expiry_days"]
        return health.alerts_for(checks, store=healthy, writer=writer, notifier=ob, clock=frozen_clock)
    healthy.state_rows[("token", "claude")] = {"expires_on": "2026-11-20"}   # 24 days → the 30-day band
    assert run() == 1
    frozen_clock.advance(days=5)                             # 19 days: same band, nothing new
    assert run() == 0
    frozen_clock.set("2026-11-06T13:00:00Z")                 # 14 days → the 14-day band
    assert run() == 1
    assert healthy.state("alert", "health:token_expiry_days")["limit"] == "14 days"
    assert healthy.state("alert", "health:token_expiry_days")["opened_at"] == "2026-10-27T13:00:00Z"
    texts = [p.read_text() for p in _queue(settings)]
    assert any("expires in 24 days" in t for t in texts) and any("expires in 14 days" in t for t in texts)
    healthy.state_rows[("token", "claude")] = {"expires_on": "2027-11-01"}   # a new token entered
    assert run() == 1
    assert any(p.read_text().startswith("Cleared: The Claude login token is good until 1 Nov 2027")
               for p in _queue(settings))


def test_failed_send_is_retried_next_run(settings, healthy, writer, frozen_clock, calendar):
    class Down:
        name = "down"

        def send(self, m):
            return SendResult(msg_id=m.msg_id, ok=False, adapter="down", detail="disk full")
    healthy.put_obs(*TT, "2026-10-27T12:00:00Z")
    checks = _run(settings, healthy, frozen_clock, calendar).values()
    assert health.alerts_for(checks, store=healthy, writer=writer, notifier=Down(), clock=frozen_clock) == 0
    assert healthy.state("alert", "health:tt_bar_age") is None      # not recorded, so tried again
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    assert health.alerts_for(checks, store=healthy, writer=writer, notifier=ob, clock=frozen_clock) == 1


def test_writer_down_still_alerts_and_never_repeats_all_clears(settings, healthy, frozen_clock, calendar):
    class DeadWriter:
        def append_state(self, *a, **k):
            raise ConnectionRefusedError("writer socket")
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    healthy.put_obs(*TT, "2026-10-27T12:00:00Z")
    checks = _tt_only(settings, healthy, frozen_clock, calendar)
    assert health.alerts_for(checks, store=healthy, writer=DeadWriter(), notifier=ob, clock=frozen_clock) == 1
    assert health.alerts_for(checks, store=healthy, writer=DeadWriter(), notifier=ob, clock=frozen_clock) == 0
    healthy.state_rows[("alert", "health:tt_bar_age")] = {"open": True, "limit": "35 minutes", "opened_at": "x"}
    healthy.put_obs(*TT, "2026-10-27T12:59:00Z")
    checks = _tt_only(settings, healthy, frozen_clock, calendar)
    assert health.alerts_for(checks, store=healthy, writer=DeadWriter(), notifier=ob, clock=frozen_clock) == 0
    assert len(_queue(settings)) == 1                        # no all-clear until its state can be saved


def test_relay_delivers_other_parts_alert_rows_once(settings, healthy, writer, frozen_clock):
    """The robots guard and the collectors write ('alert', key) rows themselves; health relays them."""
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    relay = lambda covered=(): health.relay_state_alerts(store=healthy, writer=writer, notifier=ob,  # noqa: E731
                                                          clock=frozen_clock, covered=covered)
    healthy.state_rows[("alert", "source_paused:src_app")] = {
        "open": True, "opened_at": "2026-10-27T12:00:00Z", "origin": "data.robots",
        "text": "APP is paused: robots.txt now disallows the feed. Nothing is fetched from it until you clear it."}
    healthy.state_rows[("alert", "health:disk_free")] = {"open": True, "opened_at": "x"}      # never relayed
    assert relay() == 1
    assert relay() == 0                                       # once per opening
    assert healthy.state("alert", "relay:source_paused:src_app")["open"] is True
    assert _queue(settings)[0].read_text().startswith("Alert: APP is paused")
    healthy.state_rows[("alert", "source_paused:src_app")] = {"open": False, "opened_at": "2026-10-27T12:00:00Z",
                                                              "text": "APP is active again."}
    assert relay() == 1 and relay() == 0
    assert any(p.read_text().startswith("Cleared: APP is active again.") for p in _queue(settings))
    healthy.state_rows[("alert", "source_paused:src_app")] = {"open": True, "opened_at": "2026-10-28T09:00:00Z",
                                                              "text": "APP is paused again."}
    frozen_clock.advance(hours=20)
    assert relay() == 1                                       # a new opening is a new alert


def test_relay_skips_what_a_failing_health_check_already_said(settings, healthy, writer, frozen_clock):
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    healthy.state_rows[("alert", "clock_offset")] = {"open": True, "opened_at": "2026-10-27T12:00:00Z",
                                                     "text": "The VPS clock is +3 s off internet time."}
    assert health.relay_state_alerts(store=healthy, writer=writer, notifier=ob, clock=frozen_clock,
                                     covered=["clock_offset"]) == 0
    assert health.relay_state_alerts(store=healthy, writer=writer, notifier=ob, clock=frozen_clock) == 1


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
    assert health.heartbeat(PING, ok=True, transport=t) is True
    assert health.heartbeat(PING + "/", ok=False, transport=t) is True
    assert t.urls == [(PING, 10.0), (PING + "/fail", 10.0)]


@pytest.mark.parametrize("url,transport", [
    (None, PingTransport()),
    ("", PingTransport()),
    ("http://ping.example.org/plain", PingTransport()),
    (PING, PingTransport(status=500)),
    (PING, PingTransport(error="timed out")),
])
def test_heartbeat_failures_return_false_and_never_log_the_url(url, transport, caplog):
    caplog.set_level(logging.WARNING, logger="goldpaper.health")
    assert health.heartbeat(url, ok=True, transport=transport) is False
    assert "check-token-for-tests" not in caplog.text and caplog.records


def test_token_band_helper():
    assert health.token_band(31, (30, 14, 7, 1)) is None
    assert [health.token_band(d, (30, 14, 7, 1)) for d in (30, 15, 14, 2, 1, 0, -3)] == [30, 30, 14, 7, 1, 0, 0]


def test_a_run_left_started_fails_the_stuck_runs_check(settings, healthy, frozen_clock, calendar):
    """Review finding 17: a runner killed mid-run leaves its run 'started'; health says so after the session timeout
    plus 10 minutes (20 + 10 min)."""
    from goldpaper.types import Run
    run = Run(run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYE", root_run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYE", mode="test",
              kind="daily", scheduled_for="2026-10-27T13:00:00Z", as_of="2026-10-27T13:00:00Z",
              started_at="2026-10-27T13:00:00Z", status="started", attempt=1)
    healthy.run_rows.append(run)
    frozen_clock.set("2026-10-27T13:30:00Z")
    assert _run(settings, healthy, frozen_clock, calendar)["stuck_runs"].ok
    frozen_clock.set("2026-10-27T13:31:00Z")
    c = _run(settings, healthy, frozen_clock, calendar)["stuck_runs"]
    assert not c.ok and "18:00 PKT" in c.message and "still marked running" in c.message


def test_a_missing_egress_allowlist_fails_health_in_live_mode(settings, healthy, frozen_clock, calendar, monkeypatch,
                                                               tmp_path):
    """Review finding 7 (go-live blocker): until deploy/egress/agent-egress.conf is installed for both run units,
    the predictor's sessions have open internet; health says so on the VPS."""
    import dataclasses
    daily, retry = tmp_path / "daily" / "egress.conf", tmp_path / "retry" / "egress.conf"
    monkeypatch.setattr(health, "EGRESS_DROPINS", (daily, retry))
    live = dataclasses.replace(settings, mode="live")
    c = _run(live, healthy, frozen_clock, calendar)["agent_egress"]
    assert not c.ok and "whole internet" in c.message and str(daily) in c.message
    for p in (daily, retry):
        p.parent.mkdir(parents=True)
        p.write_text("[Service]\nIPAddressDeny=any\n")
    assert _run(live, healthy, frozen_clock, calendar)["agent_egress"].ok
    assert _run(settings, healthy, frozen_clock, calendar)["agent_egress"].ok      # not the VPS: not checked
