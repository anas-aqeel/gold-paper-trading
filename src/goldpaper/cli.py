"""The command line: one subcommand per job, called by the systemd units in deploy/ (PHASE1 Scheduler).

    python -m goldpaper.cli <command> [options]

Every job takes its lock (ops.locks), runs and exits 0 (ok), 1 (failed), 2 (not configured / bad usage) or 3 (skipped:
lock busy, holiday, budget, source not active). Plain English on stderr; JSON on stdout where noted. Producers queue
messages in the file outbox; only `notify retry` (the sender service) delivers them. The small factories below
(_clock, _store, _writer, ...) are what tests replace.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import os
import pwd
import re
import shutil
import sys
import tempfile
import time
import traceback
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Callable, Sequence

from goldpaper.config import Settings, load_settings, read_secret
from goldpaper.ops.locks import JobBusy, job_lock

OK, FAILED, NOT_BUILT, SKIPPED = 0, 1, 2, 3
PRICE_TOOLS = ("live-gold-rate", "sarafa", "gold-api", "association")
WRITER_USER_ROLES = {"goldpaper-collector": "collector", "goldpaper-agent": "agent", "goldpaper-sender": "sender",
                     "goldpaper-writer": "admin"}
"""Each service user's role at the writer socket (data.writer.WRITER_ROLES); GOLDPAPER_WRITER_CLIENTS overrides the
list of names."""
RUN_EXIT = {"decided": OK, "no_decision_data": OK, "no_decision_agent": OK, "skipped_holiday": SKIPPED,
            "no_decision_budget": SKIPPED, "missed": SKIPPED}
UNIT_NAME = re.compile(r"^[A-Za-z0-9@._:-]{1,200}$")
NOTIFY_TEST_POLL_SECONDS = 2

log = logging.getLogger("goldpaper.cli")


def say(text: str) -> None:
    print(text, file=sys.stderr)


def emit(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str))


def _pkt(ts: Any) -> str:
    from goldpaper.timeutil import fmt_pkt
    return fmt_pkt(ts) if ts else "an unknown time"


# ------------------------------------------------------------------ factories (tests replace these)

def _clock():
    from goldpaper.timeutil import SystemClock
    return SystemClock()


def _registries(settings: Settings):
    from goldpaper.contracts import Registries
    return Registries()


def _calendar(settings: Settings):
    from goldpaper.timeutil import MarketCalendar
    return MarketCalendar.from_registry(_registries(settings).root)


def _store(settings: Settings):
    """A read-only reader over the live store (the replay store when settings.mode is not 'live')."""
    from goldpaper.data.db import SqliteStoreReader, connect_ro
    return SqliteStoreReader(connect_ro(settings.db_path if settings.mode == "live" else settings.replay_db_path))


def _writer(settings: Settings):
    from goldpaper.data.writer import WriterClient
    return WriterClient(settings.writer_socket)


def _transport():
    from goldpaper.data.http import urllib_transport
    return urllib_transport


def _outbox(settings: Settings, clock):
    from goldpaper.output.notifier import OutboxNotifier
    return OutboxNotifier(settings.outbox_dir, clock)


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _locked(job: str, settings: Settings, body: Callable[[], int]) -> int:
    try:
        with job_lock(job, settings.locks_dir):
            return body()
    except JobBusy as e:
        say(str(e))
        return SKIPPED


# ------------------------------------------------------------------ collect, the writer, the store

def _collect_context(settings: Settings, clock, store, writer):
    from goldpaper.data.collectors.base import CollectContext
    from goldpaper.data.http import HostThrottle
    from goldpaper.data.robots import RobotsGuard
    reg, transport = _registries(settings), _transport()
    return CollectContext(settings=settings, registries=reg, calendar=_calendar(settings), clock=clock,
                          transport=transport, store=store, throttle=HostThrottle(clock, state_dir=settings.locks_dir),
                          robots=RobotsGuard(settings=settings, registries=reg, transport=transport, clock=clock,
                                             store=store, writer=writer))


def _collectors(what: str, settings: Settings) -> list[Any] | None:
    """A price tool, or every active news feed of one source in turn, then the association-rate reader when one of
    them carries the rate (PHASE1 flow 5). None: neither a tool nor a known source; []: the source is not active."""
    from goldpaper.data.collectors import association, gold_api, news, prices
    from goldpaper.knowledge.reports import NEWS_FEED_KINDS
    tools = {"live-gold-rate": prices.LiveGoldRateCollector, "sarafa": prices.SarafaCardCollector,
             "gold-api": gold_api.GoldApiCollector, "association": association.AssociationReader}
    if what in tools:
        return [tools[what]()]
    reg = _registries(settings)
    if not reg.source(what):
        return None
    if not reg.source_active(what):
        return []
    feeds = [f for f in reg.active_feeds() if f["source_id"] == what and f["kind"] in NEWS_FEED_KINDS]
    return [news.FeedCollector(f["feed_id"]) for f in feeds] + \
        ([association.AssociationReader()] if any(f.get("carries_association_rate") for f in feeds) else [])


def cmd_collect(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.data.collectors import base

    def body() -> int:
        steps = _collectors(args.what, settings)
        if not steps:
            say(f"Unknown source or tool {args.what!r}." if steps is None else
                f"Source {args.what!r} is not active in contracts/registry/sources.json; nothing fetched.")
            return NOT_BUILT if steps is None else SKIPPED
        clock, store, writer = _clock(), _store(settings), _writer(settings)
        ctx, crashed = _collect_context(settings, clock, store, writer), 0
        for collector in steps:
            name = getattr(collector, "feed_id", None) or collector.name
            try:
                r = base.run_collector(collector, ctx, writer)
            except Exception as e:  # noqa: BLE001 - one feed's crash must not stop the next feed
                crashed += 1
                say(f"{name}: crashed ({type(e).__name__}: {e}); the next one still runs.")
                traceback.print_exc(file=sys.stderr)
                continue
            outcomes = ", ".join(f"{k} {v}" for k, v in sorted(Counter(f.outcome for f in r.fetch_logs).items()))
            say(f"{name}: {len(r.observations)} price rows, {len(r.news)} news items, {len(r.fetch_logs)} fetches "
                f"({outcomes or 'none'}), {len(r.problems)} problems")
        return FAILED if crashed else OK

    return _locked(f"collect-{args.what}", settings, body)


def _writer_roles() -> dict[int, Any]:
    """peer uid → WriterRole: the writer's own user is admin; each listed service user gets its own role."""
    from goldpaper.data.writer import WRITER_ROLES
    roles = {os.getuid(): WRITER_ROLES["admin"]}
    names = os.environ.get("GOLDPAPER_WRITER_CLIENTS") or ",".join(WRITER_USER_ROLES)
    for n in filter(None, (n.strip() for n in names.split(","))):
        if n not in WRITER_USER_ROLES:
            log.info("writer: user %s has no writer role; not allowed", n)
            continue
        try:
            uid = pwd.getpwnam(n).pw_uid
        except KeyError:
            log.info("writer: user %s does not exist here; not allowed", n)
            continue
        if uid != os.getuid():
            roles[uid] = WRITER_ROLES[WRITER_USER_ROLES[n]]
    return roles


def cmd_writer(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.data.db import connect_rw
    from goldpaper.data.writer import LocalWriter, WriterServer

    def body() -> int:
        settings.writer_socket.parent.mkdir(parents=True, exist_ok=True)
        local = LocalWriter(connect_rw(settings.db_path), clock=_clock(), registries=_registries(settings),
                            rules=settings.rules, calendar=_calendar(settings), articles_dir=settings.articles_dir,
                            live_store=settings.mode == "live")
        roles = _writer_roles()
        say(f"Store writer serving {settings.writer_socket} for "
            f"{', '.join(f'uid {u} ({r.name})' for u, r in sorted(roles.items()))}.")
        WriterServer(settings.writer_socket, local, roles=roles).serve_forever()
        return OK

    return _locked("writer", settings, body)


def cmd_init_db(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.data.db import connect_rw
    from goldpaper.data.store_schema import migrate

    def body() -> int:
        path = settings.replay_db_path if args.replay else settings.db_path
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = connect_rw(path)
        try:
            emit({"db": str(path), "schema_version": migrate(conn)})
        finally:
            conn.close()
        return OK

    return _locked("init-db", settings, body)


def cmd_prune_articles(args: argparse.Namespace, settings: Settings) -> int:
    """Run after every news collection (ExecStartPost): article text older than 90 days goes (Q6). Another collector
    pruning right now (the lock is busy) is not a failure."""
    from goldpaper.data.writer import prune_article_texts
    days = settings.rules.article_text_days
    try:
        with job_lock("prune-articles", settings.locks_dir):
            n = prune_article_texts(settings.articles_dir, clock=_clock(), days=days)
    except JobBusy:
        return OK
    say(f"Removed {n} article text files older than {days} days.")
    return OK


# ------------------------------------------------------------------ the daily run, checks engine, scoreboard, weekly

def cmd_run(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.agent.budget import BudgetGovernor
    from goldpaper.agent.runner import DailyRunner, SdkBackend

    def body() -> int:
        clock, store, writer = _clock(), _store(settings), _writer(settings)
        run = DailyRunner(settings=settings, clock=clock, backend=SdkBackend(), environ=os.environ, store=store,
                          writer=writer, registries=_registries(settings), calendar=_calendar(settings),
                          notifier=_outbox(settings, clock),
                          governor=BudgetGovernor(store=store, writer=writer, rules=settings.rules, clock=clock)
                          ).run(kind=args.kind)
        emit({"run_id": run.run_id, "kind": run.kind, "status": run.status, "reason": run.reason,
              "attempt": run.attempt})
        say(f"Run {run.run_id}: {run.status}" + (f" ({run.reason})" if run.reason else ""))
        return RUN_EXIT.get(run.status, FAILED)

    return _locked("run", settings, body)   # one lock for daily and retry: they never overlap


def cmd_resolve(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.decision.checks_engine import ChecksEngine

    def body() -> int:
        clock = _clock()
        outcomes = ChecksEngine(store=_store(settings), writer=_writer(settings), registries=_registries(settings),
                                calendar=_calendar(settings), rules=settings.rules, clock=clock).resolve(clock.now())
        emit({"outcomes": [{"outcome_id": o.outcome_id, "target_id": o.target_id, "component": o.component,
                            "result": o.result} for o in outcomes]})
        return OK

    return _locked("resolve", settings, body)


def cmd_scoreboard(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.decision.scoreboard import compute
    from goldpaper.ids import new_id
    from goldpaper.timeutil import to_utc_str
    from goldpaper.types import Cutoff
    now = _clock().now()
    rid = new_id("run", now)
    board = compute(_store(settings), Cutoff(run_id=rid, root_run_id=rid, mode="live", as_of=to_utc_str(now)),
                    settings.rules)
    if args.json:
        emit(dataclasses.asdict(board))
    else:
        print("\n".join(board.lines))
    return OK


def cmd_weekly(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.output.compose import weekly_inputs, weekly_message

    def body() -> int:
        clock = _clock()
        msg = weekly_message(**weekly_inputs(_store(settings), clock.now(), settings.rules), clock=clock)
        res = _outbox(settings, clock).send(msg)
        say(f"Weekly summary {msg.msg_id}: {res.detail}")
        return OK if res.ok else FAILED

    return _locked("weekly", settings, body)


# ------------------------------------------------------------------ the notifier queue

def cmd_notify(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.output.notifier import Outbox
    clock, outbox = _clock(), Outbox(settings.outbox_dir)
    if args.action == "list":
        waiting = outbox.waiting() if outbox.dir("queue").is_dir() else []
        for w in waiting[-args.limit:] if args.limit else waiting:
            print(f"--- {_pkt(w.message.created_at)} · {w.message.kind} · {w.name}\n{w.message.text}\n")
        say(f"{len(waiting)} message(s) waiting in the outbox.")
        return OK
    if args.action == "skip":
        return _locked("notify", settings, lambda: _notify_skip(args.unit or "", outbox, clock))
    if args.action == "unit-failed":
        return _notify_unit_failed(args.unit or "", settings, clock)
    return _locked("notify", settings, lambda: _notify_retry(settings, outbox, clock))


def _notify_unit_failed(unit: str, settings: Settings, clock: Any) -> int:
    """The OnFailure= alert of every unit: one per unit per day."""
    from goldpaper.output.compose import alert_message
    from goldpaper.timeutil import karachi_date
    if not UNIT_NAME.match(unit):
        say("notify unit-failed needs a systemd unit name.")
        return NOT_BUILT
    res = _outbox(settings, clock).send(alert_message(
        key=f"unit-failed:{unit}:{karachi_date(clock.now()).isoformat()}", clock=clock, cleared=False,
        text=f"The job {unit} failed. Its log: journalctl -u {unit}"))
    say(f"Alert for {unit}: {res.detail}")
    return OK if res.ok else FAILED


def _notify_retry(settings: Settings, outbox: Any, clock: Any) -> int:
    """The sender's delivery run. A sender that cannot start holds delivery with the reason (so health fails); email
    off ([notifier] adapter 'outbox') lifts a hold: the outbox is the destination."""
    from goldpaper.output.notifier import (NOT_STARTED, NotConfigured, OutboxNotifier, delivery_adapter, get_notifier,
                                           retry_queued)
    from goldpaper.timeutil import to_utc_str
    held = outbox.held()
    try:
        notifier = get_notifier(settings, clock)
    except (NotConfigured, ValueError) as e:
        if settings.notifier != OutboxNotifier.name and (held is None or held.get("name") == NOT_STARTED):
            detail = f"The sender ({settings.notifier}) cannot start: {e}"
            for value, label in ((settings.notify_to, "[your address]"), (settings.notify_from, "[sender address]")):
                if value and value.strip():
                    detail = re.sub(re.escape(value.strip()), label, detail, flags=re.I)
            outbox.ensure()
            outbox.hold_not_started(settings.notifier, detail, (held or {}).get("at") or to_utc_str(clock.now()))
        raise
    waiting = len(outbox.waiting())
    if isinstance(notifier, OutboxNotifier):
        if delivery_adapter() == OutboxNotifier.name and (lifted := outbox.release_hold()) is not None:
            say(f"Email is off ([notifier] adapter 'outbox'): lifted the hold of {_pkt(lifted.get('at'))} "
                f"({lifted.get('detail')}).")
        say(f"No sender is configured yet (notifier 'outbox'): the outbox is the destination and {waiting} message(s) "
            f"are waiting. Read them with: goldpaper notify list")
        return OK
    if held is not None and held.get("name") == NOT_STARTED:
        outbox.release_hold()                    # it starts again: the cause was fixed
        say(f"The sender starts again; lifted the hold of {_pkt(held.get('at'))} ({held.get('detail')}).")
    elif held is not None:
        say(f"Delivery is on hold since {_pkt(held.get('at'))}: {held.get('detail')} {waiting} message(s) wait in the "
            "outbox. After fixing the cause run: goldpaper notify-test (it lifts the hold).")
        return SKIPPED
    if not outbox.channel_due(clock.now()):
        failures = outbox.channel()["failures"]
        say(f"The sender pauses after {failures} failed tr{'y' if failures == 1 else 'ies'} in a row; the next try is "
            f"after {_pkt(outbox.channel_next_try())}. {waiting} message(s) wait in the outbox.")
        return OK
    results = retry_queued(notifier, settings.outbox_dir, clock)
    say(f"Delivered {sum(r.ok and not r.queued for r in results)} of {len(results)} message(s) via {notifier.name}; "
        "the rest stay queued for retry.")
    return OK


def _notify_skip(target: str, outbox: Any, clock: Any) -> int:
    """Set aside one waiting message (its name or msg_id): moved to sent/, marked skipped; its hold is lifted."""
    from goldpaper.timeutil import to_utc_str
    found = [w for w in (outbox.waiting() if outbox.dir("queue").is_dir() else [])
             if target and target in (w.name, w.message.msg_id)]
    if not found:
        say(f"No waiting message is called {target!r}. The names are in: sudo goldpaper notify list")
        return NOT_BUILT
    item = found[0]
    outbox.ensure()
    outbox.skip(item.name, to_utc_str(clock.now()))
    say(f"Set aside {item.name} ({item.message.kind}); it is kept in the outbox's sent/ folder, marked skipped.")
    if (outbox.held() or {}).get("name") == item.name:
        outbox.release_hold()
        outbox.channel_ok()
        say("Lifted the hold on delivery (this message caused it); the rest go out with the sender's next run. "
            "Check with: sudo goldpaper notify-test")
    return OK


def cmd_notify_test(args: argparse.Namespace, settings: Settings) -> int:
    """One test email (subject 'goldpaper test'), after install or after fixing a hold (it lifts the hold). Where this
    process holds the delivery adapter and its secret, it sends directly; otherwise it queues and waits up to --wait
    seconds for the sender's receipt or failed try. Exit 0 delivered, 1 not, 2 no sender set up (email off)."""
    from goldpaper.ids import new_id
    from goldpaper.output.notifier import (ADAPTERS, SET_SECRET_COMMAND, Outbox, delivery_adapter, get_notifier,
                                           queue_name)
    from goldpaper.timeutil import fmt_pkt, to_utc_str
    from goldpaper.types import Notification
    now, outbox = _clock().now(), Outbox(settings.outbox_dir)
    msg = Notification(msg_id=new_id("msg", now), kind="test", created_at=to_utc_str(now),
                       text=f"Test message from goldpaper, {fmt_pkt(now)}. If you can read this, email delivery "
                            "works. Paper test, not advice.")
    hint = "Look for an email with the subject 'goldpaper test' in your inbox (the first one may land in spam)."
    secret = getattr(ADAPTERS.get(settings.notifier), "secret_name", None)
    if settings.notifier != "outbox" and (secret is None or read_secret(secret)):
        res = get_notifier(settings, _clock()).send(msg)      # the sender's own context, or development
        sent = res.ok and not res.queued
        if sent:
            outbox.ensure()
            outbox.release_hold()
            outbox.channel_ok()
        say(f"Sent the test email through {res.adapter}. {hint}" if sent else f"Not sent: {res.detail}")
        return OK if sent else FAILED
    outbox.ensure()
    if (lifted := outbox.release_hold()) is not None:
        say(f"Lifted the hold on delivery (since {_pkt(lifted.get('at'))}: {lifted.get('detail')})")
    if delivery_adapter() == "outbox":
        say("No sender is set up yet ([notifier] adapter is 'outbox' in /etc/goldpaper/config.toml), so nothing can "
            "be delivered; messages wait in the outbox (sudo goldpaper notify list). To send email through Gmail: "
            f"{SET_SECRET_COMMAND} (with [notifier] from and to set, it switches the adapter to 'gmail_smtp'), then "
            "run this again.")
        return NOT_BUILT
    outbox.channel_ok()                                      # you asked for a try now: no pause before this one
    if not (res := _outbox(settings, _clock()).send(msg)).ok:
        say(f"Could not queue the test message: {res.detail}")
        return FAILED
    say(f"Queued the test message; waiting up to {args.wait} s for the sender (goldpaper-notify) to deliver it...")
    return _await_delivery(outbox, queue_name(msg), msg.created_at, args.wait, hint)


def _await_delivery(outbox: Any, name: str, since: str, wait: int, hint: str) -> int:
    from goldpaper.output.notifier import SENT
    waited = 0
    while True:
        if (receipt := outbox.dir(SENT) / f"{name}.sent.json").is_file():
            data = json.loads(receipt.read_text(encoding="utf-8"))
            say(f"Delivered by {data.get('adapter')} at {_pkt(data.get('sent_at'))}. {hint}")
            return OK
        failed = outbox.attempts(name) or ([{"detail": f"delivery went on hold: {h['detail']}"}]
                                           if (h := outbox.held()) else [])
        if failed:
            say(f"Not delivered: {failed[-1].get('detail')}")
            return FAILED
        if (other := outbox.latest_attempt(since)) is not None:   # an older message goes first and failed
            say(f"Not delivered: the sender's last try (an older message, {other[0]}, goes first) failed: "
                f"{other[1].get('detail')} The test message stays queued and goes out after it.")
            return FAILED
        if waited >= wait:
            say(f"Not delivered within {wait} s; the test message stays queued and the sender tries again within 5 "
                "minutes. Look at: journalctl -u goldpaper-notify, and goldpaper notify list.")
            return FAILED
        _sleep(NOTIFY_TEST_POLL_SECONDS)
        waited += NOTIFY_TEST_POLL_SECONDS


# ------------------------------------------------------------------ health, heartbeat, backups, chain

def cmd_health(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.ops import health

    def body() -> int:
        clock, store = _clock(), _store(settings)
        checks = health.run_health(settings, store=store, clock=clock, calendar=_calendar(settings))
        emit([dataclasses.asdict(c) for c in checks])
        failing = [c for c in checks if not c.ok]
        for c in failing:
            say(f"FAIL {c.name}: {c.message}")
        if not args.no_alerts:
            n = health.relay(checks, store=store, writer=_writer(settings), notifier=_outbox(settings, clock),
                             clock=clock)
            say(f"{len(failing)} of {len(checks)} checks failing; {n} message(s) queued.")
            if url := read_secret("healthchecks_ping_url"):
                pinged = health.heartbeat(url, ok=not failing, transport=_transport())
                say("Heartbeat sent." if pinged else "Heartbeat could not be sent (see the warning above).")
        return OK

    return _locked("health", settings, body)


def cmd_heartbeat(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.ops.health import heartbeat
    if not (url := read_secret("healthchecks_ping_url")):
        say("No heartbeat URL is configured (secret healthchecks_ping_url).")
        return NOT_BUILT
    ok = heartbeat(url, ok=True, transport=_transport())
    say("Heartbeat sent." if ok else "Heartbeat failed.")
    return OK if ok else FAILED


def cmd_backup(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.ops.backup import BackupError, make_backup

    def body() -> int:
        try:
            path = make_backup(settings, _clock(), age_binary=os.environ.get("GOLDPAPER_AGE", "age"))
        except BackupError as e:
            say(f"Backup failed: {e}")
            return FAILED
        emit({"backup": str(path), "bytes": path.stat().st_size})
        return OK

    return _locked("backup", settings, body)


def cmd_restore_test(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.ops.backup import restore_test
    work = Path(args.work_dir) if args.work_dir else Path(tempfile.mkdtemp(prefix="goldpaper-restore-"))
    try:
        report = restore_test(Path(args.backup), Path(args.identity), work,
                              age_binary=os.environ.get("GOLDPAPER_AGE", "age"))
    finally:
        if not args.work_dir:
            shutil.rmtree(work, ignore_errors=True)
    emit(dataclasses.asdict(report))
    say(report.message)
    return OK if report.ok else FAILED


def cmd_verify_chain(args: argparse.Namespace, settings: Settings) -> int:
    """The daily re-check; writes state ('chain', 'verify'): no new call while it is not ok."""
    from goldpaper.records.chain import verify_chain
    from goldpaper.timeutil import to_utc_str

    def body() -> int:
        v = verify_chain(_store(settings))
        data = {"ok": bool(v.ok), "checked": v.checked, "head_hash": v.head_hash, "first_bad_seq": v.first_bad_seq,
                "message": v.message, "checked_at": to_utc_str(_clock().now())}
        _writer(settings).append_state("chain", "verify", data)
        emit(data)
        say(f"Record chain: {'ok' if v.ok else 'BROKEN'}, {v.checked} records checked. {v.message}".strip())
        return OK if v.ok else FAILED

    return _locked("verify-chain", settings, body)


# ------------------------------------------------------------------ admin entries

def cmd_token(args: argparse.Namespace, settings: Settings) -> int:
    """Record the Claude login token's expiry date; the token itself is never read or stored here."""
    from goldpaper.timeutil import karachi_date, to_utc_str
    try:
        day = date.fromisoformat(args.date)
    except ValueError:
        say(f"Not a date: {args.date!r}; use YYYY-MM-DD.")
        return NOT_BUILT
    clock = _clock()
    if day <= karachi_date(clock.now()):
        say(f"{day} is not in the future; enter the expiry date of the new token.")
        return NOT_BUILT
    _writer(settings).append_state("token", "claude", {"expires_on": day.isoformat(),
                                                       "entered_at": to_utc_str(clock.now())})
    say(f"Recorded: the Claude login token expires on {day}. Alerts come 30, 14, 7 and 1 days before.")
    return OK


def cmd_source(args: argparse.Namespace, settings: Settings) -> int:
    """Clear a source's pause after you have looked at it; robots.txt is still checked before the next fetch."""
    from goldpaper.data.writer import alert_state
    from goldpaper.timeutil import to_utc_str
    if not _registries(settings).source(args.source_id):
        say(f"Unknown source {args.source_id!r}.")
        return NOT_BUILT
    store, writer = _store(settings), _writer(settings)
    if not (store.state("source", args.source_id) or {}).get("paused"):
        say(f"Source {args.source_id} is not paused.")
        return OK
    now = to_utc_str(_clock().now())
    writer.append_state("source", args.source_id, {"paused": False, "reason": "resumed by you", "since": now,
                                                   "resumed_at": now})
    if row := alert_state(store, f"source_paused:{args.source_id}", f"{args.source_id} is resumed; robots.txt is "
                          "checked again before the next fetch.", is_open=False, at=now):
        writer.append_state(*row)
    say(f"Source {args.source_id} resumed. robots.txt and the site's terms are still checked before every fetch.")
    return OK


def cmd_budget(args: argparse.Namespace, settings: Settings) -> int:
    """Show or clear the budget governor's stop-all (a login, billing, unknown or startup-check error)."""
    from goldpaper.agent.budget import BudgetGovernor
    gov = BudgetGovernor(store=_store(settings), writer=_writer(settings) if args.action == "clear-stop" else None,
                         rules=settings.rules, clock=_clock())
    stop = gov.stop_all_in_force()
    if args.action == "show":
        emit({"stop_all": stop, "weekly_utilization_pct": gov.weekly_utilization_pct()})
        say(f"Runs are stopped: {stop.get('reason')}" if stop else "Runs are not stopped.")
    elif not stop:
        say("Runs are not stopped; nothing to clear.")
    else:
        gov.clear_stop_all(note=f"cleared by you: {args.note}" if args.note else "cleared by you")
        say(f"Cleared the stop ({stop.get('reason') or 'no reason recorded'}). The next daily run starts as "
            "scheduled; a startup-check mismatch stops it again if the cause is still there.")
    return OK


COMMANDS: dict[str, Callable[[argparse.Namespace, Settings], int]] = {
    "collect": cmd_collect, "writer": cmd_writer, "init-db": cmd_init_db, "run": cmd_run, "resolve": cmd_resolve,
    "scoreboard": cmd_scoreboard, "weekly": cmd_weekly, "notify": cmd_notify, "notify-test": cmd_notify_test,
    "health": cmd_health, "heartbeat": cmd_heartbeat, "backup": cmd_backup, "restore-test": cmd_restore_test,
    "verify-chain": cmd_verify_chain, "prune-articles": cmd_prune_articles, "token": cmd_token, "source": cmd_source,
    "budget": cmd_budget,
}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="goldpaper", description="Gold paper-trading research system (paper only).")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("collect", help="one price tool, or the news feeds of one source").add_argument(
        "what", metavar="|".join(PRICE_TOOLS) + "|SOURCE_ID")
    sub.add_parser("writer", help="the single store writer").add_argument("action", choices=["serve"])
    sub.add_parser("init-db", help="create or migrate the store").add_argument("--replay", action="store_true")
    sub.add_parser("run", help="the daily predictor run").add_argument("kind", choices=["daily", "retry"])
    sub.add_parser("resolve", help="checks engine: resolve due calls and views")
    sub.add_parser("scoreboard", help="print the scoreboard").add_argument("--json", action="store_true")
    sub.add_parser("weekly", help="the Sunday summary")
    n = sub.add_parser("notify", help="the notifier queue")
    n.add_argument("action", choices=["retry", "list", "unit-failed", "skip"])
    n.add_argument("unit", nargs="?", metavar="UNIT_OR_NAME", help="the failed unit, or the message to skip")
    n.add_argument("--limit", type=int, default=0, help="with 'list': only the newest N")
    sub.add_parser("notify-test", help="send one test email").add_argument("--wait", type=int, default=120)
    sub.add_parser("health", help="health checks and alerts").add_argument("--no-alerts", action="store_true")
    sub.add_parser("heartbeat", help="ping the heartbeat")
    sub.add_parser("backup", help="encrypted backup")
    rt = sub.add_parser("restore-test", help="restore a backup and verify it")
    rt.add_argument("backup")
    rt.add_argument("--identity", required=True, help="age identity file (never on the VPS)")
    rt.add_argument("--work-dir", help="keep the restored files here (default: a temp folder, removed)")
    sub.add_parser("verify-chain", help="re-check the record chain")
    sub.add_parser("prune-articles", help="delete article text older than 90 days")
    t = sub.add_parser("token", help="record the Claude login token's expiry date")
    t.add_argument("action", choices=["expires-on"])
    t.add_argument("date", help="YYYY-MM-DD")
    so = sub.add_parser("source", help="resume a paused source")
    so.add_argument("action", choices=["resume"])
    so.add_argument("source_id")
    bu = sub.add_parser("budget", help="show or clear the agent's stop-all")
    bu.add_argument("action", choices=["show", "clear-stop"])
    bu.add_argument("--note", default="", help="with 'clear-stop': what you fixed")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    try:
        return COMMANDS[args.command](args, load_settings())
    except NotImplementedError as e:
        say(f"{'Not configured' if type(e).__name__ == 'NotConfigured' else 'Not built yet'}: {e}")
        return NOT_BUILT
    except KeyboardInterrupt:
        return FAILED
    except Exception as e:  # noqa: BLE001 - a job failure is reported in plain words, with the trace for the journal
        traceback.print_exc(file=sys.stderr)
        say(f"Failed: {type(e).__name__}: {e}")
        return FAILED


if __name__ == "__main__":
    raise SystemExit(main())
