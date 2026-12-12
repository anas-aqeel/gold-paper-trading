"""The command line: one subcommand per job, called by the systemd units. Exit codes: 0 ok, 1 failed, 2 not configured
or bad usage, 3 skipped (busy or holiday), 75 a run failed and its retry is due (the unit restarts it 30 min later)."""

from __future__ import annotations

import argparse
import dataclasses
import fcntl
import functools
import json
import logging
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from collections import Counter
from contextlib import closing, contextmanager, nullcontext
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

from goldpaper import RELEASE_TAG
from goldpaper.agent import cycle, review, runner
from goldpaper.agent.budget import BudgetGovernor
from goldpaper.config import Settings, load_settings, read_secret
from goldpaper.contracts import Registries
from goldpaper.data import backfill, db, writer as wr
from goldpaper.data.collectors import base, macro, news, prices, voices
from goldpaper.data.http import HostThrottle, urllib_transport
from goldpaper.decision import events, reviews, scoreboard
from goldpaper.ids import new_id
from goldpaper.knowledge import reports as rp
from goldpaper.ops import backup, control, health
from goldpaper.output import compose, dashboard, notifier as nt
from goldpaper.output.compose import alert_message
from goldpaper.records import chain
from goldpaper.timeutil import MarketCalendar, SystemClock, fmt_pkt, karachi_date, to_utc_str
from goldpaper.types import Cutoff, NewsItem, Notification

OK, FAILED, NOT_BUILT, SKIPPED, RETRY = 0, 1, 2, 3, 75
PRICE_TOOLS = ("live-gold-rate", "gold-api", "sarafa")   # `collect all` order: gold-api second verifies world spot
SILVER_TOOLS = ("gold-api-xag", "silver")   # the dashboard's only: hourly, after the news (a block pauses all pakgold)
WRITER_USER_ROLES = {"goldpaper-collector": "collector", "goldpaper-agent": "agent", "goldpaper-sender": "sender",
                     "goldpaper-writer": "admin"}
RUN_EXIT = {"decided": OK, "no_decision_data": OK, "no_decision_agent": OK, "skipped_holiday": SKIPPED,
            "skipped_owner": SKIPPED,
            "no_decision_budget": SKIPPED, "not_due": SKIPPED}
UNIT_NAME = re.compile(r"^[A-Za-z0-9@._:-]{1,200}$")
NOTIFY_TEST_POLL_SECONDS = 2
JOB_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")

log = logging.getLogger("goldpaper.cli")
Command = Callable[[argparse.Namespace, Settings], int]


class JobBusy(RuntimeError):
    """Another run of the same job holds the lock: skip and log."""


@contextmanager
def job_lock(job: str, locks_dir: Path) -> Iterator[None]:
    """A non-blocking flock on locks_dir/<job>.lock, released when the process exits (never stale)."""
    if not JOB_NAME.match(job):
        raise ValueError(f"not a job name: {job!r} (lower-case letters, digits, '.', '_' and '-')")
    Path(locks_dir).mkdir(parents=True, exist_ok=True)
    path = Path(locks_dir) / f"{job}.lock"
    try:
        fd, writable = os.open(path, os.O_RDWR | os.O_CREAT, 0o660), True
    except PermissionError:    # made by another service user: flock works on a read-only descriptor too
        fd, writable = os.open(path, os.O_RDONLY), False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise JobBusy(f"The job '{job}' is already running, so this start was skipped.") from None
        if writable:           # who holds it, for a person looking at the folder
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        yield
    finally:
        os.close(fd)           # closing the only descriptor releases the flock


def say(text: str) -> None:
    print(text, file=sys.stderr)


def emit(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str))


def _pkt(ts: Any) -> str:
    return fmt_pkt(ts) if ts else "an unknown time"


_clock, _sleep = SystemClock, time.sleep   # seams the tests replace


def _calendar():
    return MarketCalendar.from_registry(Registries().root)


def _store(settings: Settings):
    return db.SqliteStoreReader(db.connect_ro(settings.db_path))


def _writer(settings: Settings):
    return wr.WriterClient(settings.writer_socket)


def _transport():
    return urllib_transport


def _outbox(settings: Settings, clock):
    short = settings.notify_style == "short" and settings.dashboard_url
    return nt.OutboxNotifier(settings.outbox_dir, clock,
                             functools.partial(compose.short, link=settings.dashboard_url) if short else None)


def _governor(settings: Settings, store, writer, clock) -> BudgetGovernor:
    return BudgetGovernor(store=store, writer=writer, rules=settings.rules, clock=clock,
                          weekly_budget=settings.weekly_budget)


def _locked(job: str, settings: Settings, body: Callable[[], int]) -> int:
    try:
        with job_lock(job, settings.locks_dir):
            return body()
    except JobBusy as e:
        say(str(e))
        return SKIPPED


def locked(job: str) -> Callable[[Command], Command]:
    """The command runs under job_lock(job), '{what}' filled from its arguments; a busy job is skipped (exit 3)."""
    def wrap(cmd: Command) -> Command:
        @functools.wraps(cmd)
        def run(args: argparse.Namespace, settings: Settings) -> int:
            return _locked(job.format(**vars(args)), settings, lambda: cmd(args, settings))
        return run
    return wrap


def _collect_context(settings: Settings, clock, store):
    return base.CollectContext(settings=settings, registries=Registries(), clock=clock, transport=_transport(),
                               store=store, throttle=HostThrottle(clock, state_dir=settings.locks_dir))


def _collectors(what: str) -> list[Any] | None:
    """`all`: the live gold rate, world spot, the sarafa.pk card, then Kitco's gold quote and every active news, macro
    and voices feed; `hourly` (the check): the live gold rate, world spot, the news feeds (one GDELT request), then
    world and pakgold silver; or one tool or source."""
    tools = {"live-gold-rate": prices.LiveGoldRateCollector, "gold-api": prices.GoldApiCollector,
             "silver": prices.SilverRateCollector, "gold-api-xag": lambda: prices.GoldApiCollector(prices.GOLD_API_XAG),
             "sarafa": prices.SarafaCardCollector}
    if what in tools:
        return [tools[what]()]
    reg = Registries()
    if what == "hourly":
        return [tools[t]() for t in PRICE_TOOLS[:2]] + [news.FeedCollector(f["feed_id"]) for f in reg.active_feeds()
                                                        if rp.news_feed(f)] + [tools[t]() for t in SILVER_TOOLS]
    if what != "all" and not reg.source(what):
        return None
    if what != "all" and not reg.source_active(what):
        return []
    kinds = {**dict.fromkeys(news.KINDS, news.FeedCollector), **dict.fromkeys(macro.KINDS, macro.MacroCollector),
             **dict.fromkeys(voices.KINDS, voices.VoicesCollector),
             **dict.fromkeys(voices.KitcoSpotCollector.kinds, voices.KitcoSpotCollector)}
    feeds = [f for f in reg.active_feeds() if what in ("all", f["source_id"]) and f["kind"] in kinds]
    return [tools[t]() for t in PRICE_TOOLS if what == "all"] + [kinds[f["kind"]](f["feed_id"]) for f in feeds]


@locked("collect-{what}")
def cmd_collect(args: argparse.Namespace, settings: Settings) -> int:
    steps = _collectors(args.what)
    if not steps:
        say(f"Unknown source or tool {args.what!r}." if steps is None else
            f"Source {args.what!r} is not active in contracts/sources.json; nothing fetched.")
        return NOT_BUILT if steps is None else SKIPPED
    clock, store, writer = _clock(), _store(settings), _writer(settings)
    ctx, crashed = _collect_context(settings, clock, store), 0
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


def _writer_roles() -> dict[int, Any]:
    roles = {os.getuid(): wr.WRITER_ROLES["admin"]}
    for n in WRITER_USER_ROLES:
        try:
            uid = pwd.getpwnam(n).pw_uid
        except KeyError:
            log.info("writer: user %s does not exist here; not allowed", n)
            continue
        if uid != os.getuid():
            roles[uid] = wr.WRITER_ROLES[WRITER_USER_ROLES[n]]
    roles.setdefault(0, wr.WRITER_ROLES["control"])   # root: `control apply` (the owner's controls) only
    return roles


@locked("writer")
def cmd_writer(args: argparse.Namespace, settings: Settings) -> int:
    settings.writer_socket.parent.mkdir(parents=True, exist_ok=True)
    local = wr.LocalWriter(db.connect_rw(settings.db_path), clock=_clock(), registries=Registries(),
                           rules=settings.rules, calendar=_calendar(), articles_dir=settings.articles_dir,
                           live_store=settings.mode == "live")
    roles = _writer_roles()
    say(f"Store writer serving {settings.writer_socket} for "
        f"{', '.join(f'uid {u} ({r.name})' for u, r in sorted(roles.items()))}.")
    wr.WriterServer(settings.writer_socket, local, roles=roles).serve_forever()
    return OK


@locked("init-db")
def cmd_init_db(args: argparse.Namespace, settings: Settings) -> int:
    path = settings.db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(db.connect_rw(path)) as conn:
        emit({"db": str(path), "schema_version": db.migrate(conn)})
    return OK


@locked("backfill")
def cmd_backfill(args: argparse.Namespace, settings: Settings) -> int:
    """Once: world gold and interbank dollar history for the long view and base rates; `app-gold`: the sarafa
    association's daily gold rate from APP's archive. A re-run adds only new rows."""
    clock, store, writer = _clock(), _store(settings), _writer(settings)
    ctx, failed, key = _collect_context(settings, clock, store), False, read_secret("gold_api_key")
    if args.what != "app-gold" and not key:
        say("No gold_api_key: world gold and silver history skipped (set it with set-secret.sh gold_api_key).")
    for collector in [backfill.Backfill(backfill.APP_GOLD)] if args.what == "app-gold" else backfill.collectors(key):
        r = base.run_collector(collector, ctx, writer)
        failed |= any(f.outcome != "ok" for f in r.fetch_logs)
        say(f"{collector.feed_id}: {sum(f.items_new for f in r.fetch_logs)} rows stored from {len(r.fetch_logs)} "
            "fetches." + "".join(f"\n  {p.message}" for p in r.problems))
    return FAILED if failed else OK


def cmd_prune_articles(args: argparse.Namespace, settings: Settings) -> int:
    """After every news collection: article text older than 90 days goes (Q6), a feed's after its text_days (Kitco's
    30, PLAN §3.6)."""
    days, clock = settings.rules.article_text_days, _clock()
    try:
        with job_lock("prune-articles", settings.locks_dir):
            n = wr.prune_article_texts(settings.articles_dir, clock=clock, days=days)
            for f in (f for f in Registries().feeds if "text_days" in f):     # paused or retired too
                before = to_utc_str(clock.now() - timedelta(days=f["text_days"]))
                for i in _store(settings).select(NewsItem, "news_item", [("feed_id = ?", f["feed_id"]),
                                                 ("first_stored_at < ?", before)], "item_id"):
                    if i.text_ref and (path := settings.articles_dir / i.text_ref).is_file():
                        path.unlink()
                        n += 1
    except JobBusy:
        return OK
    say(f"Removed {n} article text files older than {days} days.")
    return OK


@locked("run")
def cmd_run(args: argparse.Namespace, settings: Settings) -> int:
    """daily: the cycle of the current slot; event: the event run the hourly check just allowed (none: skipped); owner:
    a review now, in the day's event slot, because the owner asked."""
    clock, store, writer = _clock(), _store(settings), _writer(settings)
    trigger = {"at": to_utc_str(clock.now()), "items": [events.OWNER]} if args.kind == "owner" else \
        events.pending(store, clock.now()) if args.kind == "event" else None
    if args.kind == "event" and trigger is None:
        say("No event run: the hourly check handed over no fresh trigger.")
        return SKIPPED
    run = cycle.Cycle(
        settings=settings, clock=clock, backend=runner.SdkBackend(), environ=os.environ, store=store, writer=writer,
        registries=Registries(), calendar=_calendar(), notifier=_outbox(settings, clock),
        governor=_governor(settings, store, writer, clock), kind="event" if trigger else args.kind,
        trigger=trigger).run()
    emit({"run_id": run.run_id, "kind": run.kind, "status": run.status, "reason": run.reason, "attempt": run.attempt})
    say(f"Run {run.run_id}: {run.status}" + (f" ({run.reason})" if run.reason else ""))
    return RETRY if (run.status, run.attempt, run.kind) == ("failed", 1, "daily") else RUN_EXIT.get(run.status, FAILED)


def cmd_due(args: argparse.Namespace, settings: Settings) -> int:
    """The collection's ExecCondition: 0 when `run daily` starts an attempt now, else 1 (the unit is skipped)."""
    return OK if cycle.due(_store(settings), Registries(), settings.rules, _clock().now()) else FAILED


@locked("check")
def cmd_check(args: argparse.Namespace, settings: Settings) -> int:
    """Hourly, code only: the triggers since the last run, an alert at once, and the event run's trigger when the gate
    allows one (`run event`, or --then-run here); a story candidate gets one quick check by the fast model."""
    clock, store, writer = _clock(), _store(settings), _writer(settings)
    try:
        with job_lock("run", settings.locks_dir):
            busy = False
    except JobBusy:
        busy = True

    def ask(prompt: str) -> Any:
        cfg = Path(settings.data_dir) / "agent" / f"check-{new_id('run', clock.now())}"
        try:
            return runner.quick_answer(prompt, model=str(settings.fast_model), environ=os.environ, config_dir=cfg)
        finally:
            shutil.rmtree(cfg, ignore_errors=True)
    out = events.run_check(store=store, writer=writer, notifier=_outbox(settings, clock),
                           governor=_governor(settings, store, writer, clock), calendar=_calendar(),
                           registries=Registries(), rules=settings.rules, clock=clock, ask=ask,
                           fast_model=settings.fast_model, article_text=rp.article_text_loader(settings.articles_dir),
                           busy=busy)
    emit(out)
    say(f"Check: {len(out['triggers'])} new triggers, {len(out['stories'])} stories quick-checked; " + (
        "an event run follows." if out["event_run"] else f"no event run ({out['why_not'] or 'nothing new'})."))
    if out["event_run"] and args.then_run:   # one ExecStart: on systemd 249 a second loses LoadCredential (1 Dec)
        return cmd_run(argparse.Namespace(kind="event"), settings)
    return OK


def cmd_notify(args: argparse.Namespace, settings: Settings) -> int:
    clock, outbox = _clock(), nt.Outbox(settings.outbox_dir)
    if args.action == "list":
        waiting = outbox.waiting()
        for w in waiting[-args.limit:] if args.limit else waiting:
            print(f"--- {_pkt(w.message.created_at)} · {w.message.kind} · {w.name}\n{w.message.text}\n")
        say(f"{len(waiting)} message(s) waiting in the outbox.")
        return OK
    if args.action == "skip":
        return _locked("notify", settings, lambda: _notify_skip(args.unit or "", outbox, clock))
    if args.action == "unit-failed":
        return _notify_unit_failed(args.unit or "", settings, clock)
    return _locked("notify", settings, lambda: _notify_retry(settings, outbox, clock))


def _unit_state(unit: str) -> str:
    try:
        return subprocess.run(["systemctl", "show", "-p", "SubState", "--value", unit], capture_output=True,
                              text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):   # no systemd here: alert as before
        return ""


def _notify_unit_failed(unit: str, settings: Settings, clock: Any) -> int:
    if not UNIT_NAME.match(unit):
        say("notify unit-failed needs a systemd unit name.")
        return NOT_BUILT
    if _unit_state(unit) == "auto-restart":   # a retry follows (any systemd version): its own failure alerts
        say(f"{unit} failed and restarts soon; no alert yet.")
        return OK
    res = _outbox(settings, clock).send(alert_message(
        key=f"unit-failed:{unit}:{karachi_date(clock.now()).isoformat()}", clock=clock, cleared=False,
        text=f"The job {unit} failed. Its log: journalctl -u {unit}"))
    say(f"Alert for {unit}: {res.detail}")
    return OK if res.ok else FAILED


def _notify_retry(settings: Settings, outbox: Any, clock: Any) -> int:
    held = outbox.held()
    try:
        notifier = nt.get_notifier(settings, clock)
    except (nt.NotConfigured, ValueError) as e:
        if settings.notifier != nt.OutboxNotifier.name and (held is None or held.get("name") == nt.NOT_STARTED):
            detail = nt.hide_addresses(f"The sender ({settings.notifier}) cannot start: {e}", settings.notify_to,
                                       settings.notify_from)
            outbox.ensure()
            outbox.hold_not_started(settings.notifier, detail, (held or {}).get("at") or to_utc_str(clock.now()))
        raise
    waiting = len(outbox.waiting())
    if isinstance(notifier, nt.OutboxNotifier):
        if nt.delivery_adapter() == nt.OutboxNotifier.name and (lifted := outbox.release_hold()) is not None:
            say(f"Email is off ([notifier] adapter 'outbox'): lifted the hold of {_pkt(lifted.get('at'))} "
                f"({lifted.get('detail')}).")
        say(f"No sender is configured yet (notifier 'outbox'): the outbox is the destination and {waiting} message(s) "
            f"are waiting. Read them with: goldpaper notify list")
        return OK
    if held is not None and held.get("name") == nt.NOT_STARTED:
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
    results = nt.retry_queued(notifier, settings.outbox_dir, clock)
    say(f"Delivered {sum(r.ok and not r.queued for r in results)} of {len(results)} message(s) via {notifier.name}; "
        "the rest stay queued for retry.")
    return OK


def _notify_skip(target: str, outbox: Any, clock: Any) -> int:
    found = [w for w in outbox.waiting() if target and target in (w.name, w.message.msg_id)]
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
    """One test email; it lifts a hold."""
    now, outbox = _clock().now(), nt.Outbox(settings.outbox_dir)
    msg = Notification(msg_id=new_id("msg", now), kind="test", created_at=to_utc_str(now),
                       text=f"Test message from goldpaper, {fmt_pkt(now)}. If you can read this, email delivery "
                            "works. Paper test, not advice.")
    hint = "Look for an email with the subject 'goldpaper test' in your inbox (the first one may land in spam)."
    secret = getattr(nt.ADAPTERS.get(settings.notifier), "secret_name", None)
    if settings.notifier != "outbox" and (secret is None or read_secret(secret)):
        res = nt.get_notifier(settings, _clock()).send(msg)      # the sender's own context, or development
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
    if nt.delivery_adapter() == "outbox":
        say("No sender is set up yet ([notifier] adapter is 'outbox' in /etc/goldpaper/config.toml), so nothing can "
            "be delivered; messages wait in the outbox (sudo goldpaper notify list). To send email through Gmail: "
            f"{nt.SET_SECRET_COMMAND} (with [notifier] from and to set, it switches the adapter to 'gmail_smtp'), then "
            "run this again.")
        return NOT_BUILT
    outbox.channel_ok()                                      # you asked for a try now: no pause before this one
    if not (res := _outbox(settings, _clock()).send(msg)).ok:
        say(f"Could not queue the test message: {res.detail}")
        return FAILED
    say(f"Queued the test message; waiting up to {args.wait} s for the sender (goldpaper-notify) to deliver it...")
    return _await_delivery(outbox, nt.queue_name(msg), msg.created_at, args.wait, hint)


def _await_delivery(outbox: Any, name: str, since: str, wait: int, hint: str) -> int:
    waited = 0
    while True:
        if (receipt := outbox.dir(nt.SENT) / f"{name}.sent.json").is_file():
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


@locked("health")
def cmd_health(args: argparse.Namespace, settings: Settings) -> int:
    clock, store = _clock(), _store(settings)
    checks = health.run_health(settings, store=store, clock=clock)
    emit([dataclasses.asdict(c) for c in checks])
    failing = [c for c in checks if not c.ok]
    for c in failing:
        say(f"FAIL {c.name}: {c.message}")
    if not args.no_alerts:
        n = health.relay(checks, store=store, writer=_writer(settings), notifier=_outbox(settings, clock), clock=clock)
        say(f"{len(failing)} of {len(checks)} checks failing; {n} message(s) queued.")
        if url := read_secret("healthchecks_ping_url"):
            # /fail only when email is broken: a check failing for days must not hide a silent VPS
            pinged = health.heartbeat(url, ok=not any(c.name == "notify_delivery" for c in failing),
                                      transport=_transport())
            say("Heartbeat sent." if pinged else "Heartbeat could not be sent (see the warning above).")
    return OK


@locked("backup")
def cmd_backup(args: argparse.Namespace, settings: Settings) -> int:
    try:
        path = backup.make_backup(settings, _clock())
    except backup.BackupError as e:
        say(f"Backup failed: {e}")
        return FAILED
    emit({"backup": str(path), "bytes": path.stat().st_size})
    return OK


def cmd_restore_test(args: argparse.Namespace, settings: Settings) -> int:
    with nullcontext(args.work_dir) if args.work_dir else \
            tempfile.TemporaryDirectory(prefix="goldpaper-restore-", ignore_cleanup_errors=True) as work:
        report = backup.restore_test(Path(args.backup), Path(args.identity), Path(work))
    emit(dataclasses.asdict(report))
    say(report.message)
    return OK if report.ok else FAILED


@locked("verify-chain")
def cmd_verify_chain(args: argparse.Namespace, settings: Settings) -> int:
    """Writes ('chain', 'verify'): no new decision while it is not ok."""
    v = chain.verify_chain(_store(settings))
    data = {"ok": bool(v.ok), "checked": v.checked, "head_hash": v.head_hash, "first_bad_seq": v.first_bad_seq,
            "message": v.message, "checked_at": to_utc_str(_clock().now())}
    _writer(settings).append_state("chain", "verify", data)
    emit(data)
    say(f"Record chain: {'ok' if v.ok else 'BROKEN'}, {v.checked} records checked. {v.message}".strip())
    return OK if v.ok else FAILED


def cmd_token(args: argparse.Namespace, settings: Settings) -> int:
    """The token's expiry date only; the token itself is never read here."""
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
    if not Registries().source(args.source_id):
        say(f"Unknown source {args.source_id!r}.")
        return NOT_BUILT
    store, writer = _store(settings), _writer(settings)
    if not (store.state("source", args.source_id) or {}).get("paused"):
        say(f"Source {args.source_id} is not paused.")
        return OK
    now = to_utc_str(_clock().now())
    writer.append_state("source", args.source_id, {"paused": False, "reason": "resumed by you", "since": now,
                                                   "resumed_at": now})
    if row := wr.alert_state(store, f"source_paused:{args.source_id}", f"{args.source_id} is resumed.",
                             is_open=False, at=now):
        writer.append_state(*row)
    say(f"Source {args.source_id} resumed.")
    return OK


def cmd_period(args: argparse.Namespace, settings: Settings) -> int:
    """start: a new test period (Stage 17), its label, start, release and cash; the book counts from it, the headline
    keeps every period's result. add-cash: cash added to the current period (the owner, 12 Dec), never profit: the
    benchmarks invest it from its first decision on. Confirmed by email."""
    try:
        cash = Decimal(args.cash) if args.cash else None if args.action == "add-cash" else settings.rules.start_cash_pkr
    except InvalidOperation:
        cash = None
    if cash is None or not cash.is_finite() or cash <= 0:
        say(f"Not an amount above 0: --cash {args.cash!r}.")
        return NOT_BUILT
    clock, store = _clock(), _store(settings)
    now = to_utc_str(clock.now())
    rows = store.states("period").values()
    current = max(rows, key=lambda p: p["start"])["label"] if rows else "1"
    if args.action == "add-cash":
        if args.label != current:
            say(f"Test period {args.label} is not the current one ({current}): cash is added to the current period.")
            return NOT_BUILT
        if now in store.states("deposit"):   # one row a second: a second add would replace it
            say("Cash was added this second already; add the next amount a second later.")
            return NOT_BUILT
        _writer(settings).append_state("deposit", now, {"period": current, "at": now, "amount": str(cash),
                                                        "release": RELEASE_TAG})
        text = (f"Done: {rp.fmt_rs(cash)} cash added to test period {current} at {fmt_pkt(now)} (release "
                f"{RELEASE_TAG}). It is cash put in, never profit: the P&L counts against it, buy-and-hold invests it "
                f"at the next decision and weekly buying counts it from the next week's first run.")
        _outbox(settings, clock).send(compose.control_message(text, clock=clock))
        say(text)
        return OK
    if args.label in store.states("period") or args.label == "1":
        say(f"Test period {args.label} already exists.")
        return NOT_BUILT
    _writer(settings).append_state("period", args.label, {"label": args.label, "start": now, "release": RELEASE_TAG,
                                                          "cash": str(cash)})
    text = (f"Done: test period {args.label} starts {fmt_pkt(now)} with {rp.fmt_rs(cash)} cash (release "
            f"{RELEASE_TAG}); the book counts from it, and the headline keeps every period's result.")
    _outbox(settings, clock).send(compose.control_message(text, clock=clock))
    say(text)
    return OK


def cmd_gate_report(args: argparse.Namespace, settings: Settings) -> int:
    """Gate G's report by email (plan §3.8): each condition met or not, with its numbers; you decide go or no-go."""
    store, clock = _store(settings), _clock()
    now, run_id = to_utc_str(clock.now()), new_id("run", clock.now())
    cutoff = Cutoff(run_id=run_id, root_run_id=run_id, mode=settings.mode, as_of=now, slot=now)
    gov = _governor(settings, store, None, clock)
    message = compose.gate_report(scoreboard.gate_g(store, cutoff, settings.rules, _calendar(), gov.own_weekly_pct(),
                                                    gov.plan_weekly_pct()), clock=clock)
    _outbox(settings, clock).send(message)
    say(message.text)
    return OK


def cmd_review(args: argparse.Namespace, settings: Settings) -> int:
    """Reviews (Stage 17): `run RUN_ID` or `dates FROM TO` queue yours (first at 22:30, up to 3 a night; the rest
    wait); `next` is the nightly job; `compare --cases N --models A B` prints its cost and queues it (test mode)."""
    clock, store, writer = _clock(), _store(settings), _writer(settings)
    now, v = to_utc_str(clock.now()), args.values
    if args.action == "next":
        try:
            with job_lock("run", settings.locks_dir):
                done, note, end = review.Reviews(
                    settings=settings, clock=clock, backend=runner.SdkBackend(), environ=os.environ, store=store,
                    writer=writer, registries=Registries(), calendar=_calendar(), notifier=_outbox(settings, clock),
                    governor=_governor(settings, store, writer, clock)).next()
        except JobBusy:
            say("A run is under way: tonight's reviews wait for the next night.")
            return SKIPPED
        say(note)
        return {"failed": FAILED, "skipped": SKIPPED}.get(end, OK)
    if args.action == "compare":
        if not (args.models and 1 <= (args.cases or 0) <= 8):   # never a default: it costs 2 × cases sessions
            say("compare runs only with --cases N (1 to 8) and --models FIRST SECOND given.")
            return NOT_BUILT
        say(review.estimate(store, settings.rules, args.cases))
        writer.append_state(reviews.KIND, f"compare:{new_id('req', clock.now())}", {
            "status": "queued", "kind": "compare", "cases": args.cases, "models": args.models, "queued_at": now})
        return OK
    try:
        days = tuple(date.fromisoformat(x) for x in v) if args.action == "dates" else ()
    except ValueError:
        days = ()
    if len(v) != (2 if args.action == "dates" else 1) or (args.action == "dates" and not days):
        say("review run RUN_ID, or review dates FROM TO (YYYY-MM-DD, Karachi days).")
        return NOT_BUILT
    if days and days[0] > days[1]:
        say(f"review dates: FROM ({days[0]}) is after TO ({days[1]}).")
        return NOT_BUILT
    keys = reviews.requested(store, writer, now, run_id=None if days else v[0], days=days or None)
    say(f"{len(keys)} review{'s' * (len(keys) != 1)} queued: up to 3 run each night at 22:30 PKT, yours first."
        if keys else "Nothing queued: no decision there, or its review is queued already.")
    return OK if keys else NOT_BUILT


def cmd_budget(args: argparse.Namespace, settings: Settings) -> int:
    gov = _governor(settings, _store(settings), _writer(settings) if args.action == "clear-stop" else None, _clock())
    stop = gov.stop_all_in_force()
    if args.action == "show":
        emit({"stop_all": stop, "weekly_utilization_pct": gov.weekly_utilization_pct(), "runs_today": gov.runs_today(),
              "week_usd": {m: str(v) for m, v in gov.week_use().items()}})
        say(f"Runs are stopped: {stop.get('reason')}" if stop else "Runs are not stopped.")
    elif not stop:
        say("Runs are not stopped; nothing to clear.")
    else:
        gov.clear_stop_all(note=f"cleared by you: {args.note}" if args.note else "cleared by you")
        say(f"Cleared the stop ({stop.get('reason') or 'no reason recorded'}). The next run starts as "
            "scheduled; a startup-check mismatch stops it again if the cause is still there.")
    return OK


def cmd_dashboard(args: argparse.Namespace, settings: Settings) -> int:
    """The owner's dashboard on [dashboard] bind (the Tailscale address): read-only store; controls only spooled."""
    dashboard.serve(dashboard.Desk(settings=settings, store=_store(settings), clock=_clock(), registries=Registries(),
                                   calendar=_calendar()))
    return OK


def cmd_control(args: argparse.Namespace, settings: Settings) -> int:
    """Root, from goldpaper-control.path: each control the dashboard spooled, checked against the whitelist."""
    clock, registries = _clock(), Registries()
    try:
        owner = pwd.getpwnam("goldpaper-dashboard").pw_uid
    except KeyError:
        owner = -1          # no dashboard user here: nothing it could have written is taken
    n = control.apply(settings, store=_store(settings), writer=_writer(settings), notifier=_outbox(settings, clock),
                      clock=clock, next_run=lambda: events.next_run(to_utc_str(clock.now()), _calendar(), registries,
                                                                    settings.rules),
                      systemctl=control.systemctl, owner=owner)
    say(f"{n} control request{'s' * (n != 1)} done.")
    return OK


COMMANDS: dict[str, Command] = {
    "collect": cmd_collect, "writer": cmd_writer, "init-db": cmd_init_db, "run": cmd_run, "check": cmd_check,
    "due": cmd_due,
    "notify": cmd_notify,
    "notify-test": cmd_notify_test,
    "health": cmd_health, "backup": cmd_backup, "restore-test": cmd_restore_test,
    "verify-chain": cmd_verify_chain, "prune-articles": cmd_prune_articles, "token": cmd_token, "source": cmd_source,
    "budget": cmd_budget, "backfill": cmd_backfill, "gate-report": cmd_gate_report, "dashboard": cmd_dashboard,
    "control": cmd_control, "period": cmd_period,
    "review": cmd_review,
}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="goldpaper", description="Gold paper-trading research system (paper only).")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("collect", help="all a run reads, the hourly check's, one price tool, or one source's feeds"
                   ).add_argument("what", metavar="all|hourly|" + "|".join(PRICE_TOOLS + SILVER_TOOLS) + "|SOURCE_ID")
    sub.add_parser("writer", help="the single store writer").add_argument("action", choices=["serve"])
    sub.add_parser("init-db", help="create or migrate the store")
    sub.add_parser("run", help="the cycle of the current slot, the event run the check allowed, or (owner) a review "
                              "now").add_argument("kind", choices=["daily", "event", "owner"])
    sub.add_parser("check", help="hourly, code only: moves, level crosses, breaking stories; alerts, event gate"
                   ).add_argument("--then-run", action="store_true", help="then the event run it allowed, in this process")
    sub.add_parser("due", help="exit 0 when a daily run starts now (the collection's condition), else 1")
    n = sub.add_parser("notify", help="the notifier queue")
    n.add_argument("action", choices=["retry", "list", "unit-failed", "skip"])
    n.add_argument("unit", nargs="?", metavar="UNIT_OR_NAME", help="the failed unit, or the message to skip")
    n.add_argument("--limit", type=int, default=0, help="with 'list': only the newest N")
    sub.add_parser("notify-test", help="send one test email").add_argument("--wait", type=int, default=120)
    sub.add_parser("health", help="health checks and alerts").add_argument("--no-alerts", action="store_true")
    sub.add_parser("backup", help="encrypted backup")
    rt = sub.add_parser("restore-test", help="restore a backup and verify it")
    rt.add_argument("backup")
    rt.add_argument("--identity", required=True, help="age identity file (never on the VPS)")
    rt.add_argument("--work-dir", help="keep the restored files here (default: a temp folder, removed)")
    sub.add_parser("verify-chain", help="re-check the record chain")
    sub.add_parser("prune-articles", help="delete article text older than 90 days")
    sub.add_parser("backfill", help="once: world gold, silver and interbank dollar history").add_argument(
        "what", nargs="?", choices=["app-gold"], help="app-gold: the sarafa association's gold rate from APP's archive")
    t = sub.add_parser("token", help="record the Claude login token's expiry date")
    t.add_argument("action", choices=["expires-on"])
    t.add_argument("date", help="YYYY-MM-DD")
    so = sub.add_parser("source", help="resume a paused source")
    so.add_argument("action", choices=["resume"])
    so.add_argument("source_id")
    pe = sub.add_parser("period", help="start a test period (the book counts from it; the headline sums them all) or "
                                       "add cash to the current one")
    pe.add_argument("action", choices=["start", "add-cash"])
    pe.add_argument("label", help="the period's label (add-cash: the current period's)")
    pe.add_argument("--cash", help="start: its paper cash (default: the rules' starting cash); add-cash: the amount")
    sub.add_parser("gate-report", help="Gate G's report by email: each condition met or not")
    bu = sub.add_parser("budget", help="show or clear the agent's stop-all")
    bu.add_argument("action", choices=["show", "clear-stop"])
    bu.add_argument("--note", default="", help="with 'clear-stop': what you fixed")
    sub.add_parser("dashboard", help="the owner's dashboard ([dashboard] bind)").add_argument(
        "action", choices=["serve"])
    sub.add_parser("control", help="root: carry out the controls the dashboard spooled").add_argument(
        "action", choices=["apply"])
    rv = sub.add_parser("review", help="reviews of past decisions: yours by run or dates, the nightly job, or the "
                                       "reviewer models' comparison")
    rv.add_argument("action", choices=["run", "dates", "next", "compare"])
    rv.add_argument("values", nargs="*", metavar="RUN_ID | FROM TO")
    rv.add_argument("--cases", type=int, help="compare: how many past cases, 1 to 8 (required)")
    rv.add_argument("--models", nargs=2, metavar=("FIRST", "SECOND"), help="compare: the two models (required)")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    try:
        return COMMANDS[args.command](args, control.scheduled(load_settings(), _clock().now()))
    except nt.NotConfigured as e:
        say(f"Not configured: {e}")
        return NOT_BUILT
    except KeyboardInterrupt:
        return FAILED
    except Exception as e:  # noqa: BLE001 - a job failure is reported in plain words, with the trace for the journal
        traceback.print_exc(file=sys.stderr)
        say(f"Failed: {type(e).__name__}: {e}")
        return FAILED


if __name__ == "__main__":
    raise SystemExit(main())
