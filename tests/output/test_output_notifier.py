from __future__ import annotations

import dataclasses
import errno
import json
from pathlib import Path

import pytest

from goldpaper.output import compose, notifier
from goldpaper.output.notifier import ADAPTERS, NotConfigured, Outbox, OutboxNotifier, get_notifier, retry_queued
from goldpaper.types import Notification, SendResult


class FakeSender:
    """A delivery adapter for tests: answers from a script of outcomes ('ok', 'fail' = not now, retried, 'refuse' =
    refused for good, not retried, 'raise'), records what it got."""

    name = "fake_sender"

    def __init__(self, clock, script=()):
        self.clock, self.script, self.got = clock, list(script), []

    def send(self, message: Notification) -> SendResult:
        self.got.append(message.msg_id)
        outcome = self.script.pop(0) if self.script else "ok"
        if outcome == "raise":
            raise RuntimeError("adapter blew up")
        if outcome == "fail":
            return SendResult(msg_id=message.msg_id, ok=False, adapter=self.name, queued=True, detail="HTTP 503")
        if outcome == "refuse":
            return SendResult(msg_id=message.msg_id, ok=False, adapter=self.name, queued=False,
                              detail="login refused")
        return SendResult(msg_id=message.msg_id, ok=True, adapter=self.name,
                          sent_at=self.clock.now().strftime("%Y-%m-%dT%H:%M:%SZ"), detail="delivered")


def _msg(clock, text="Hello", kind="test", key=None) -> Notification:
    n = compose.alert_message(key=key or "k", text=text, cleared=False, clock=clock)
    return dataclasses.replace(n, kind=kind, dedupe_key=key)


def _names(folder: Path, pattern="*.json") -> list[str]:
    return sorted(p.name for p in folder.glob(pattern))


def test_outbox_writes_json_and_text(settings, frozen_clock):
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    n = compose.no_decision_message(label="data", reason="x", failed_data=[], ledger_lines=[],
                                    slot="2026-10-27T13:00:00Z", clock=frozen_clock)
    r = ob.send(n)
    assert r == SendResult(msg_id=n.msg_id, ok=True, adapter="outbox", queued=True, detail="queued in the outbox")
    q = settings.outbox_dir / "queue"
    name = f"20261027T130000Z_{n.msg_id}"
    assert _names(q, "*") == [f"{name}.json", f"{name}.txt"]
    data = json.loads((q / f"{name}.json").read_text(encoding="utf-8"))
    assert data["msg_id"] == n.msg_id and data["kind"] == "no_decision" and data["text"] == n.text
    assert data["queued_at"] == "2026-10-27T13:00:00Z"
    assert (q / f"{name}.txt").read_text(encoding="utf-8") == n.text + "\n"
    waiting = Outbox(settings.outbox_dir).waiting()
    assert [w.message for w in waiting] == [n]                        # round trip


def test_open_alert_is_not_written_twice_until_cleared(settings, frozen_clock):
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    q = settings.outbox_dir / "queue"
    a1 = compose.alert_message(key="disk_free", text="Disk space low.", cleared=False, clock=frozen_clock)
    assert ob.send(a1).queued
    a2 = compose.alert_message(key="disk_free", text="Disk space still low.", cleared=False, clock=frozen_clock)
    r2 = ob.send(a2)
    assert r2.ok and not r2.queued and r2.detail == "duplicate"
    assert len(_names(q)) == 1
    other = compose.alert_message(key="backup_age", text="Backup old.", cleared=False, clock=frozen_clock)
    assert ob.send(other).queued                                       # a different key is its own alert
    c = compose.alert_message(key="disk_free", text="Disk space is fine again.", cleared=True, clock=frozen_clock)
    assert ob.send(c).queued
    c2 = compose.alert_message(key="disk_free", text="Still fine.", cleared=True, clock=frozen_clock)
    assert ob.send(c2).queued                                          # an all-clear is never dropped
    a3 = compose.alert_message(key="disk_free", text="Disk space low again.", cleared=False, clock=frozen_clock)
    assert ob.send(a3).queued                                          # cleared → the next failure alerts again
    assert len(_names(q)) == 5
    assert ob.send(a3).detail == "duplicate" and len(_names(q)) == 5    # still open: not written again


def test_all_clear_closes_every_band_of_an_alert(settings, frozen_clock):
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    for band in ("30 days", "14 days"):
        assert ob.send(compose.alert_message(key=f"token_expiry_days#{band}", text=f"Token: {band}.", cleared=False,
                                             clock=frozen_clock)).queued
    assert ob.send(compose.alert_message(key="token_expiry_days#14 days", text="again", cleared=False,
                                         clock=frozen_clock)).detail == "duplicate"
    ob.send(compose.alert_message(key="token_expiry_days_other", text="other", cleared=False, clock=frozen_clock))
    assert ob.send(compose.alert_message(key="token_expiry_days", text="New token.", cleared=True,
                                         clock=frozen_clock)).queued
    assert ob.send(compose.alert_message(key="token_expiry_days#14 days", text="expiring again", cleared=False,
                                         clock=frozen_clock)).queued
    assert ob.send(compose.alert_message(key="token_expiry_days_other", text="other again", cleared=False,
                                         clock=frozen_clock)).detail == "duplicate"   # a different key stays open


def test_each_write_renames_within_its_own_folder(settings, frozen_clock, monkeypatch):
    """The run, check, health and alert units mount queue, alerts and keys apart (ReadWritePaths), so a rename from one
    folder into another fails there (EXDEV, found on the VPS); here it fails the same way."""
    real = notifier.os.replace

    def replace(a, b):
        if Path(a).parent != Path(b).parent:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real(a, b)
    monkeypatch.setattr(notifier.os, "replace", replace)
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    assert ob.send(compose.alert_message(key="agent-stopped", text="stopped", cleared=False, clock=frozen_clock)).queued
    frozen_clock.advance(hours=24)
    assert ob.send(compose.alert_message(key="agent-stopped", text="still", cleared=False, clock=frozen_clock)).queued
    ob.outbox.channel_failed("2026-10-28T13:00:00Z")
    assert [p.name for p in settings.outbox_dir.rglob(".*")] == []        # no temp file left behind


def test_an_alert_never_cleared_may_repeat_after_a_day(settings, frozen_clock):
    """The runner's event alerts (e.g. 'agent-stopped') are never cleared: they repeat at most once a day."""
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    first = compose.alert_message(key="agent-stopped", text="Runs stopped: login failed.", cleared=False,
                                  clock=frozen_clock)
    assert ob.send(first).queued
    frozen_clock.advance(hours=23, minutes=59)
    assert ob.send(compose.alert_message(key="agent-stopped", text="again", cleared=False,
                                         clock=frozen_clock)).detail == "duplicate"
    frozen_clock.advance(minutes=1)
    assert ob.send(compose.alert_message(key="agent-stopped", text="still stopped", cleared=False,
                                         clock=frozen_clock)).queued
    assert ob.send(compose.alert_message(key="agent-stopped", text="and again", cleared=False,
                                         clock=frozen_clock)).detail == "duplicate"


def test_a_run_message_is_written_once_per_slot(settings, frozen_clock):
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)

    def msg(slot):
        return compose.no_decision_message(label="data", reason="x", failed_data=[], ledger_lines=[], slot=slot,
                                           clock=frozen_clock)
    first, again = msg("2026-10-27T13:00:00Z"), msg("2026-10-27T13:00:00Z")
    assert ob.send(first).queued
    assert ob.send(again).detail == "duplicate"
    assert ob.send(msg("2026-10-27T07:00:00Z")).queued                # the day's 12:00 run has its own message
    no_key = dataclasses.replace(first, msg_id=again.msg_id, dedupe_key=None)
    assert ob.send(no_key).queued                                      # no key → no dedupe
    assert len(_names(settings.outbox_dir / "queue")) == 3


def test_unwritable_outbox_reports_failure_without_raising(settings, frozen_clock, monkeypatch):
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)

    def boom(self, message, *, queued_at):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(Outbox, "put", boom)
    a = compose.alert_message(key="disk_free", text="Disk full.", cleared=False, clock=frozen_clock)
    r = ob.send(a)
    assert not r.ok and not r.queued and "No space left on device" in r.detail
    monkeypatch.undo()
    assert ob.send(a).queued, "a failed write must not leave the alert marked as open"


def test_retry_with_the_outbox_adapter_moves_nothing(settings, frozen_clock):
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    ob.send(_msg(frozen_clock))
    assert retry_queued(ob, settings.outbox_dir, frozen_clock) == []
    assert len(_names(settings.outbox_dir / "queue")) == 1


def test_retry_delivers_oldest_first_and_marks_sent(settings, frozen_clock):
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    sent_ids = []
    for i in range(3):
        m = _msg(frozen_clock, text=f"message {i}")
        ob.send(m)
        sent_ids.append(m.msg_id)
        frozen_clock.advance(seconds=30)
    sender = FakeSender(frozen_clock)
    results = retry_queued(sender, settings.outbox_dir, frozen_clock)
    assert sender.got == sent_ids
    assert [r.ok and not r.queued for r in results] == [True, True, True]
    assert _names(settings.outbox_dir / "queue", "*") == []
    sent = settings.outbox_dir / "sent"
    assert len(_names(sent, "*.txt")) == 3 and len(_names(sent, "*.sent.json")) == 3
    receipt = json.loads(sorted(sent.glob("*.sent.json"))[0].read_text())
    assert receipt["adapter"] == "fake_sender" and receipt["msg_id"] == sent_ids[0]
    assert retry_queued(sender, settings.outbox_dir, frozen_clock) == []   # nothing left


def test_failed_send_stays_queued_and_is_retried_with_a_pause(settings, frozen_clock):
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    m = _msg(frozen_clock)
    ob.send(m)
    sender = FakeSender(frozen_clock, ["fail", "raise", "ok"])
    r1 = retry_queued(sender, settings.outbox_dir, frozen_clock)
    assert len(r1) == 1 and not r1[0].ok and r1[0].queued and r1[0].detail == "HTTP 503"
    assert retry_queued(sender, settings.outbox_dir, frozen_clock) == []   # pause: 1 minute after the 1st failure
    frozen_clock.advance(minutes=1)
    r2 = retry_queued(sender, settings.outbox_dir, frozen_clock)
    assert not r2[0].ok and r2[0].queued and "adapter blew up" in r2[0].detail
    frozen_clock.advance(minutes=1)
    assert retry_queued(sender, settings.outbox_dir, frozen_clock) == []   # pause doubles: 2 minutes now
    frozen_clock.advance(minutes=1)
    r3 = retry_queued(sender, settings.outbox_dir, frozen_clock)
    assert r3[0].ok and not r3[0].queued
    assert _names(settings.outbox_dir / "queue") == []
    attempts = Outbox(settings.outbox_dir).attempts(f"20261027T130000Z_{m.msg_id}")
    assert [a["ok"] for a in attempts] == [False, False]
    assert sender.got == [m.msg_id] * 3


def test_a_pass_ends_at_the_first_failure_and_a_refusal_holds_delivery(settings, frozen_clock):
    """The next message would most likely fail the same way, so the pass stops; a refusal (ok=False, queued=False:
    not to be retried) also holds all delivery until it is lifted. Nothing is ever lost."""
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    for i in range(3):
        ob.send(_msg(frozen_clock, text=f"message {i}"))
        frozen_clock.advance(seconds=1)
    sender = FakeSender(frozen_clock, ["ok", "fail"])
    assert [r.ok for r in retry_queued(sender, settings.outbox_dir, frozen_clock)] == [True, False]
    assert len(sender.got) == 2 and len(_names(settings.outbox_dir / "queue")) == 2
    frozen_clock.advance(minutes=1)
    refusing = FakeSender(frozen_clock, ["refuse"])
    (r,) = retry_queued(refusing, settings.outbox_dir, frozen_clock)
    assert not r.ok and r.queued and r.detail == "login refused"
    outbox = Outbox(settings.outbox_dir)
    assert outbox.held()["detail"] == "login refused" and outbox.held()["adapter"] == "fake_sender"
    frozen_clock.advance(hours=5)
    assert retry_queued(FakeSender(frozen_clock), settings.outbox_dir, frozen_clock) == []   # held: nothing tried
    assert outbox.release_hold()["detail"] == "login refused" and outbox.held() is None
    assert [x.ok for x in retry_queued(FakeSender(frozen_clock), settings.outbox_dir, frozen_clock)] == [True, True]
    assert _names(settings.outbox_dir / "queue") == []


def test_pause_is_capped_at_an_hour(settings, frozen_clock):
    outbox = Outbox(settings.outbox_dir)
    outbox.ensure()
    for _ in range(10):
        outbox.record_attempt("x", SendResult(msg_id="m", ok=False, adapter="a"), "2026-10-27T13:00:00Z")
    frozen_clock.advance(minutes=59)
    assert not outbox.due("x", frozen_clock.now())
    frozen_clock.advance(minutes=1)
    assert outbox.due("x", frozen_clock.now())


def test_get_notifier_outbox_by_default_and_unknown_names(settings, frozen_clock):
    n = get_notifier(settings, frozen_clock)
    assert isinstance(n, OutboxNotifier) and n.name == "outbox" and set(ADAPTERS) == {"outbox", "gmail_smtp"}
    with pytest.raises(ValueError, match="Unknown notifier 'telegram'"):
        get_notifier(dataclasses.replace(settings, notifier="telegram"), frozen_clock)


def test_unreadable_queue_file_is_skipped(settings, frozen_clock):
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    ob.send(_msg(frozen_clock))
    (settings.outbox_dir / "queue" / "00000000T000000Z_broken.json").write_text("{not json", encoding="utf-8")
    assert len(retry_queued(FakeSender(frozen_clock), settings.outbox_dir, frozen_clock)) == 1
    assert _names(settings.outbox_dir / "queue") == ["00000000T000000Z_broken.json"]   # left for you to look at


@pytest.mark.parametrize("to", ["channel:test", "a@example.org, b@example.org", "Me <you@example.org>"])
def test_only_your_own_inbox_even_for_the_outbox(settings, frozen_clock, to):
    """PHASE1: the notifier posts only to you; Q4: pakgold's numbers are shown only to you. A list, channel or group
    would republish them, so it is refused before a sender is ever switched on."""
    with pytest.raises(NotConfigured, match="only to your\\s+own inbox"):
        get_notifier(dataclasses.replace(settings, notify_to=to), frozen_clock)
    assert isinstance(get_notifier(dataclasses.replace(settings, notify_to="you@example.org"), frozen_clock),
                      OutboxNotifier)
