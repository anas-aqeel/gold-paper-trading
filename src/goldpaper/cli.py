"""The command line: one subcommand per job, called by the systemd units in deploy/. Owner: builder 'ops'.

    python -m goldpaper.cli <command> [options]        (or `goldpaper <command>` once installed)

Every job takes its lock (goldpaper.ops.locks), loads Settings (goldpaper.config.load_settings), builds its
dependencies, runs, and exits 0 (ok), 1 (failed), 2 (not built yet / not configured / bad usage) or 3 (skipped: lock
busy, holiday, budget, source not active). Messages are plain English on stderr; stdout carries JSON only where noted.

Commands (PHASE1 Scheduler, flow 1–15):
  collect <live-gold-rate|sarafa|gold-api|feed FEED_ID|source SOURCE_ID|association>
                                       collectors (timers: 60 s / 15 min / hourly). 'source' runs every active news
                                       feed of one source in turn (one host throttle), then the association-rate
                                       reader if one of them carries the rate (PHASE1 flow 5)
  writer serve                         the single store writer service
  init-db [--replay]                   create or migrate the live (or replay) store (JSON)
  run daily | run retry                the 18:00 PKT run and its one retry (JSON: the run's final state)
  resolve                              the checks engine after a TT-bar reading (JSON: outcomes written)
  scoreboard [--json]                  print the scoreboard as of now
  weekly                               the Sunday 19:00 summary
  notify retry | list | unit-failed UNIT | skip NAME
                                       the sender's delivery run; read waiting messages; the OnFailure= alert of
                                       every unit; set aside one waiting message that Gmail keeps refusing (it moves
                                       to outbox/sent, marked skipped)
  notify-test [--wait SECONDS]         send one short test email (subject 'goldpaper test') and say whether Gmail
                                       took it: run it after install, and after fixing a hold (it lifts the hold)
  health [--no-alerts]                 every 15 min: checks (JSON), alerts, heartbeat ping
  heartbeat                            ping healthchecks.io once (a manual test)
  backup | restore-test BACKUP --identity FILE [--work-dir DIR]
  verify-chain                         the daily record-chain re-check (JSON); writes state ('chain', 'verify')
  prune-articles                       delete article text older than 90 days (Q6)
  token expires-on YYYY-MM-DD          record when the Claude login token expires (never the token itself)
  source resume SOURCE_ID              clear a source's pause after you have checked it (robots.txt, site terms)
  budget show | clear-stop [--note T]  the agent's stop-all (login, billing, unknown or startup errors): show it, or
                                       clear it after you have fixed the cause
  registries                           print the registry versions and hash (JSON)
  version                              print the package and pinned SDK versions (JSON)

Who calls what (deploy/systemd): producers (collectors, the runner, health, weekly) always queue messages in the
file outbox; only `notify retry`, run by the sender service, uses the delivery adapter from the admin config (email
through Gmail, 'gmail_smtp', once its app password is entered).
Dependencies are built by the small factory functions below (_clock, _store, _writer, ...), so tests replace them.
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
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Sequence

from goldpaper import RELEASE_TAG, __version__
from goldpaper.config import Settings, load_settings, read_secret
from goldpaper.ops.locks import JobBusy, job_lock

Handler = Callable[[argparse.Namespace, Settings], int]

OK, FAILED, NOT_BUILT, SKIPPED = 0, 1, 2, 3
NEWS_KINDS = ("rss", "wp_rest", "gdelt_doc")
WRITER_CLIENT_USERS = ("goldpaper-collector", "goldpaper-agent", "goldpaper-sender", "goldpaper-writer")
"""The service users the writer accepts on its socket (deploy/install.sh creates them). Override with
GOLDPAPER_WRITER_CLIENTS (comma-separated user names)."""
FAILED_FETCH = ("http_error", "network_error", "bad_content", "robots_disallowed", "source_paused", "rate_limited")

log = logging.getLogger("goldpaper.cli")


def say(text: str) -> None:
    """A plain-English line for the person reading the journal (stderr)."""
    print(text, file=sys.stderr)


def emit(obj: Any) -> None:
    """JSON on stdout (only for commands documented to print JSON)."""
    print(json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str))


# ------------------------------------------------------------------ factories (tests replace these)

def _clock():
    from goldpaper.timeutil import SystemClock
    return SystemClock()


def _registries(settings: Settings):
    from goldpaper.contracts import Registries
    return Registries(settings.registry_dir)


def _calendar(settings: Settings):
    from goldpaper.timeutil import MarketCalendar
    return MarketCalendar.from_registry(settings.registry_dir)


def _store(settings: Settings):
    """A read-only StoreReader over the live store (or the replay store when settings.mode is not 'live')."""
    from goldpaper.data.db import SqliteStoreReader, connect_ro
    path = settings.db_path if settings.mode == "live" else settings.replay_db_path
    return SqliteStoreReader(connect_ro(path))


def _writer(settings: Settings):
    """The StoreWriter every job uses: the single writer over its Unix socket."""
    from goldpaper.data.writer import WriterClient
    return WriterClient(settings.writer_socket)


def _transport():
    from goldpaper.data.http import urllib_transport
    return urllib_transport


def _outbox(settings: Settings, clock):
    """Producers always queue in the file outbox; they never hold a delivery credential."""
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


# ------------------------------------------------------------------ collect

def _collect_context(settings: Settings, clock, store, writer):
    from goldpaper.data.collectors.base import CollectContext
    from goldpaper.data.http import HostThrottle
    from goldpaper.data.robots import RobotsGuard
    from goldpaper.data.writer import ReadWriteStore
    reg, transport = _registries(settings), _transport()
    robots = RobotsGuard(settings=settings, registries=reg, transport=transport, clock=clock,
                         store=ReadWriteStore(store, writer))
    return CollectContext(settings=settings, registries=reg, calendar=_calendar(settings), clock=clock,
                          transport=transport, robots=robots, store=store,
                          # state_dir: the per-host spacing (GDELT 5 s) holds across the separately started collectors
                          throttle=HostThrottle(clock, state_dir=settings.locks_dir))


def _summary(name: str, result: Any) -> str:
    outcomes = Counter(f.outcome for f in result.fetch_logs)
    return (f"{name}: {len(result.observations)} price rows, {len(result.news)} news items, "
            f"{len(result.fetch_logs)} fetches ({', '.join(f'{k} {v}' for k, v in sorted(outcomes.items())) or 'none'}),"
            f" {len(result.problems)} problems")


def cmd_collect(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.data.collectors import association, gold_api, news, prices
    from goldpaper.data.collectors.base import run_collector
    what, target = args.what, args.feed_id
    if what in ("feed", "source") and not target:
        say(f"collect {what} needs a {'feed_id' if what == 'feed' else 'source_id'} from contracts/registry.")
        return NOT_BUILT
    if what not in ("feed", "source") and target:
        say(f"collect {what} takes no extra argument (got {target!r}).")
        return NOT_BUILT
    job = f"collect-{what}" + (f"-{target}" if target else "")
    reg = _registries(settings)

    def plan() -> list[Any] | None:
        if what == "live-gold-rate":
            return [prices.LiveGoldRateCollector()]
        if what == "sarafa":
            return [prices.SarafaCardCollector()]
        if what == "gold-api":
            return [gold_api.GoldApiCollector()]
        if what == "association":
            return [association.AssociationReader()]
        if what == "feed":
            if not reg.feed(target):
                say(f"Unknown feed {target!r}: not in contracts/registry/feeds.json.")
                return None
            return [news.FeedCollector(target)]
        if not reg.source_active(target):
            say(f"Source {target!r} is not active in contracts/registry/sources.json; nothing fetched.")
            return []
        feeds = [f for f in reg.active_feeds() if f["source_id"] == target and f.get("kind") in NEWS_KINDS]
        steps: list[Any] = [news.FeedCollector(f["feed_id"]) for f in feeds]
        if any(f.get("carries_association_rate") for f in feeds):
            steps.append(association.AssociationReader())
        return steps

    def body() -> int:
        steps = plan()
        if steps is None:
            return NOT_BUILT
        if not steps:
            return SKIPPED
        clock = _clock()
        store, writer = _store(settings), _writer(settings)
        ctx = _collect_context(settings, clock, store, writer)
        crashed = 0
        for collector in steps:
            name = getattr(collector, "name", type(collector).__name__)
            if getattr(collector, "feed_id", None) and collector.feed_id != name:
                name = f"{name} {collector.feed_id}"
            try:
                say(_summary(name, run_collector(collector, ctx, writer)))
            except NotImplementedError:
                raise
            except Exception as e:  # noqa: BLE001 - one feed's crash must not stop the next feed
                crashed += 1
                say(f"{name}: crashed ({type(e).__name__}: {e}); the next one still runs.")
                traceback.print_exc(file=sys.stderr)
        return FAILED if crashed else OK

    return _locked(job, settings, body)


# ------------------------------------------------------------------ the writer and the store

WRITER_USER_ROLES = {"goldpaper-collector": "collector", "goldpaper-agent": "agent", "goldpaper-sender": "sender",
                     "goldpaper-writer": "admin"}
"""Each service user's role at the writer socket (goldpaper.data.writer.WRITER_ROLES): least privilege per service."""


def _writer_uids() -> list[int]:
    return sorted(_writer_roles())


def _writer_roles() -> dict[int, Any]:
    """peer uid → WriterRole. The writer's own user is admin; each listed service user gets its own role; a listed
    name with no known role is refused (logged)."""
    from goldpaper.data.writer import WRITER_ROLES
    names = [n.strip() for n in (os.environ.get("GOLDPAPER_WRITER_CLIENTS") or ",".join(WRITER_CLIENT_USERS))
             .split(",") if n.strip()]
    roles = {os.getuid(): WRITER_ROLES["admin"]}
    for n in names:
        role = WRITER_USER_ROLES.get(n)
        if role is None:
            log.info("writer: user %s has no writer role; not allowed", n)
            continue
        try:
            uid = pwd.getpwnam(n).pw_uid
        except KeyError:
            log.info("writer: user %s does not exist here; not allowed", n)
            continue
        if uid != os.getuid():
            roles[uid] = WRITER_ROLES[role]
    return roles


def cmd_writer(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.data.db import connect_rw
    from goldpaper.data.writer import LocalWriter, WriterServer

    def body() -> int:
        clock = _clock()
        settings.writer_socket.parent.mkdir(parents=True, exist_ok=True)
        local = LocalWriter(connect_rw(settings.db_path), clock=clock, registries=_registries(settings),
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
            version = migrate(conn)
        finally:
            conn.close()
        emit({"db": str(path), "schema_version": version})
        return OK

    return _locked("init-db", settings, body)


def cmd_prune_articles(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.data.writer import prune_article_texts

    def body() -> int:
        n = prune_article_texts(settings.articles_dir, clock=_clock(), days=settings.rules.article_text_days)
        say(f"Removed {n} article text files older than {settings.rules.article_text_days} days.")
        return OK

    return _locked("prune-articles", settings, body)


# ------------------------------------------------------------------ the daily run and the checks engine

RUN_EXIT = {"decided": OK, "no_decision_data": OK, "no_decision_agent": OK, "skipped_holiday": SKIPPED,
            "no_decision_budget": SKIPPED, "missed": SKIPPED, "aborted": FAILED, "failed": FAILED,
            "started": FAILED}


def cmd_run(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.agent.budget import BudgetGovernor
    from goldpaper.agent.runner import DailyRunner, SdkBackend

    def body() -> int:
        clock = _clock()
        store, writer = _store(settings), _writer(settings)
        runner = DailyRunner(settings=settings, clock=clock, backend=SdkBackend(), environ=os.environ, store=store,
                             writer=writer, registries=_registries(settings), calendar=_calendar(settings),
                             notifier=_outbox(settings, clock),
                             governor=BudgetGovernor(store=store, writer=writer, rules=settings.rules, clock=clock))
        run = runner.run(kind=args.kind)
        emit({"run_id": run.run_id, "kind": run.kind, "status": run.status, "reason": run.reason,
              "attempt": run.attempt})
        say(f"Run {run.run_id}: {run.status}" + (f" ({run.reason})" if run.reason else ""))
        return RUN_EXIT.get(run.status, FAILED)

    return _locked("run", settings, body)   # one lock for daily and retry: they never overlap


def cmd_resolve(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.decision.checks_engine import ChecksEngine

    def body() -> int:
        clock = _clock()
        engine = ChecksEngine(store=_store(settings), writer=_writer(settings), registries=_registries(settings),
                              calendar=_calendar(settings), rules=settings.rules, clock=clock)
        outcomes = engine.resolve(clock.now())
        emit({"outcomes": [{"outcome_id": o.outcome_id, "target_id": o.target_id, "component": o.component,
                            "result": o.result} for o in outcomes]})
        return OK

    return _locked("resolve", settings, body)


def _cutoff_now(clock) -> Any:
    from goldpaper.ids import new_id
    from goldpaper.timeutil import to_utc_str
    from goldpaper.types import Cutoff
    now = clock.now()
    rid = new_id("run", now)
    return Cutoff(run_id=rid, root_run_id=rid, mode="live", as_of=to_utc_str(now))


def cmd_scoreboard(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.learning.scoreboard import compute
    board = compute(_store(settings), _cutoff_now(_clock()), settings.rules)
    if args.json:
        emit(dataclasses.asdict(board))
    else:
        print("\n".join(board.lines) or "No resolved calls yet.")
    return OK


# ------------------------------------------------------------------ the weekly summary

def week_start(now: datetime) -> datetime:
    """Monday 00:00 Karachi time of the week that `now` (a Sunday evening, normally) closes, as UTC."""
    from goldpaper.timeutil import PKT, UTC
    k = now.astimezone(PKT)
    monday = k.date() - timedelta(days=k.weekday())
    return datetime(monday.year, monday.month, monday.day, tzinfo=PKT).astimezone(UTC)


def weekly_inputs(store: Any, now: datetime, rules: Any) -> dict:
    """What weekly_message needs, read from the store as of now: the week's calls with their outcome, the scoreboard
    lines, data gaps (failed fetches per feed, runs without a decision) and the week's lesson proposals."""
    from goldpaper.learning.scoreboard import compute
    from goldpaper.output.compose import _short_day
    from goldpaper.timeutil import to_utc_str
    since, until = to_utc_str(week_start(now)), to_utc_str(now)
    results = {}
    for rec in store.records("outcome", stored_by=until):
        b = rec.body
        if b.get("component", "call") == "call" and b.get("target_id"):
            results[b["target_id"]] = b.get("result")
    calls = []
    for rec in store.records("prediction", stored_by=until):
        b = dict(rec.body)
        if since <= str(b.get("as_of") or "") <= until:
            if results.get(b.get("prediction_id")):
                b["result"] = results[b["prediction_id"]]
            calls.append(b)
    failed: dict[str, Counter] = {}
    for f in store.fetch_logs(since=since, until=until):
        if f.outcome in FAILED_FETCH:
            failed.setdefault(f.feed_id, Counter())[f.outcome] += 1
    gaps = [f"{feed}: {sum(c.values())} failed fetches ({', '.join(f'{k} {v}' for k, v in sorted(c.items()))})"
            for feed, c in sorted(failed.items())]
    latest_runs = {r.run_id: r for r in store.runs(since=since)}
    for r in sorted(latest_runs.values(), key=lambda r: r.scheduled_for):
        if r.status not in ("decided", "started", "skipped_holiday"):
            gaps.append(f"{_short_day(r.scheduled_for)}: run {r.kind} ended '{r.status.replace('_', ' ')}'"
                        + (f" ({r.reason})" if r.reason else ""))
    proposals = [str(rec.body.get("text") or rec.body.get("proposal") or rec.body.get("note") or "")
                 for rec in store.records("lesson_proposal", stored_by=until) if rec.stored_at >= since]
    board = compute(store, _cutoff_now(_FixedClock(now)), rules)
    return {"calls": calls, "scoreboard_lines": list(board.lines), "data_gaps": gaps,
            "lesson_proposals": [p for p in proposals if p]}


class _FixedClock:
    def __init__(self, at: datetime):
        self.at = at

    def now(self) -> datetime:
        return self.at


def cmd_weekly(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.output.compose import weekly_message

    def body() -> int:
        clock = _clock()
        msg = weekly_message(**weekly_inputs(_store(settings), clock.now(), settings.rules), clock=clock)
        res = _outbox(settings, clock).send(msg)
        say(f"Weekly summary {msg.msg_id}: {res.detail}")
        return OK if res.ok else FAILED

    return _locked("weekly", settings, body)


# ------------------------------------------------------------------ the notifier queue

UNIT_NAME = re.compile(r"^[A-Za-z0-9@._:-]{1,200}$")


def _not_started_detail(e: Exception, settings: Settings) -> str:
    """Why the sender could not start, for the hold: never an address (the messages never echo one; scrubbed here
    anyway, in case)."""
    text = f"The sender ({settings.notifier}) cannot start: {e}"
    for value, label in ((settings.notify_to, "[your address]"), (settings.notify_from, "[sender address]")):
        if value and str(value).strip():
            text = re.sub(re.escape(str(value).strip()), label, text, flags=re.I)
    return text


def cmd_notify(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.output.compose import alert_message
    from goldpaper.output.notifier import (NOT_STARTED, NotConfigured, Outbox, OutboxNotifier, delivery_adapter,
                                           get_notifier, retry_queued)
    from goldpaper.timeutil import fmt_pkt, karachi_date, to_utc_str
    clock = _clock()
    if args.action == "list":
        waiting = Outbox(settings.outbox_dir).waiting() if (settings.outbox_dir / "queue").is_dir() else []
        for w in waiting[-args.limit:] if args.limit else waiting:
            print(f"--- {fmt_pkt(w.message.created_at)} · {w.message.kind} · {w.name}\n{w.message.text}\n")
        say(f"{len(waiting)} message(s) waiting in the outbox.")
        return OK
    if args.action == "skip":
        return _locked("notify", settings, lambda: _notify_skip(args.unit or "", settings, clock))
    if args.action == "unit-failed":
        unit = args.unit or ""
        if not UNIT_NAME.match(unit):
            say("notify unit-failed needs a systemd unit name.")
            return NOT_BUILT
        today = karachi_date(clock.now()).isoformat()
        msg = alert_message(key=f"unit-failed:{unit}:{today}", clock=clock, cleared=False,
                            text=f"The job {unit} failed. Its log: journalctl -u {unit}")
        res = _outbox(settings, clock).send(msg)
        say(f"Alert for {unit}: {res.detail}")
        return OK if res.ok else FAILED

    def body() -> int:   # retry: the sender's delivery run
        outbox = Outbox(settings.outbox_dir)
        try:
            notifier = get_notifier(settings, clock)
        except (NotConfigured, ValueError) as e:
            # A sender that cannot start delivers nothing and records no attempt: hold delivery with the reason, so
            # the notify_delivery health check (and through it healthchecks.io) fails instead of staying green.
            held = outbox.held()
            if (settings.notifier or OutboxNotifier.name) != OutboxNotifier.name and \
                    (held is None or held.get("name") == NOT_STARTED):
                outbox.ensure()
                outbox.hold_not_started(str(settings.notifier), _not_started_detail(e, settings),
                                        (held or {}).get("at") or to_utc_str(clock.now()))
            raise
        if isinstance(notifier, OutboxNotifier):
            # Email is off ([notifier] adapter 'outbox', read past the admin wrapper's pin): a hold on delivery has
            # nothing left to hold, and only a hold fails notify_delivery now, so lift it.
            lifted = outbox.release_hold() if delivery_adapter() == OutboxNotifier.name else None
            if lifted is not None:
                say(f"Email is off ([notifier] adapter 'outbox'): lifted the hold of "
                    f"{_pkt_or_unknown(lifted.get('at'))} ({lifted.get('detail')}).")
            n = len(outbox.waiting())
            say(f"No sender is configured yet (notifier 'outbox'): the outbox is the destination and {n} message(s) "
                f"are waiting. Read them with: goldpaper notify list")
            return OK
        held = outbox.held()
        if held is not None and held.get("name") == NOT_STARTED:
            outbox.release_hold()                    # it starts again: the cause was fixed
            say(f"The sender starts again; lifted the hold of {_pkt_or_unknown(held.get('at'))} "
                f"({held.get('detail')}).")
            held = None
        if held is not None:
            n = len(outbox.waiting())
            say(f"Delivery is on hold since {_pkt_or_unknown(held.get('at'))}: {held.get('detail')} {n} message(s) "
                "wait in the outbox. After fixing the cause run: goldpaper notify-test (it lifts the hold).")
            return SKIPPED
        nxt = outbox.channel_next_try()
        if nxt is not None and clock.now() < nxt:
            failures = (outbox.channel() or {}).get("failures")
            say(f"The sender pauses after {failures} failed tr{'y' if failures == 1 else 'ies'} in a row; the next "
                f"try is after {fmt_pkt(nxt)}. {len(outbox.waiting())} message(s) wait in the outbox.")
            return OK
        results = retry_queued(notifier, settings.outbox_dir, clock)
        sent = sum(r.ok and not r.queued for r in results)
        say(f"Delivered {sent} of {len(results)} message(s) via {notifier.name}; the rest stay queued for retry.")
        return OK

    return _locked("notify", settings, body)


def _notify_skip(target: str, settings: Settings, clock: Any) -> int:
    """`notify skip NAME`: set aside one waiting message (NAME as `notify list` and the hold show it, or its msg_id).
    It moves to outbox/sent with a receipt saying it was skipped; if it caused the hold, the hold is lifted."""
    from goldpaper.output.notifier import Outbox
    from goldpaper.timeutil import to_utc_str
    outbox = Outbox(settings.outbox_dir)
    waiting = outbox.waiting() if outbox.dir("queue").is_dir() else []
    found = [w for w in waiting if target and target in (w.name, w.message.msg_id)]
    if not found:
        say(f"No waiting message is called {target!r}. The names are in: sudo goldpaper notify list")
        return NOT_BUILT
    item = found[0]
    outbox.ensure()
    outbox.skip(item.name, to_utc_str(clock.now()))
    say(f"Set aside {item.name} ({item.message.kind}); it is kept in the outbox's sent/ folder, marked skipped.")
    held = outbox.held()
    if held is not None and held.get("name") == item.name:
        outbox.release_hold()
        outbox.channel_ok()
        say("Lifted the hold on delivery (this message caused it); the rest go out with the sender's next run. "
            "Check with: sudo goldpaper notify-test")
    return OK


def _pkt_or_unknown(ts: Any) -> str:
    from goldpaper.timeutil import fmt_pkt
    try:
        return fmt_pkt(ts)
    except (TypeError, ValueError):
        return "an unknown time"


NOTIFY_TEST_SUBJECT = "goldpaper test"
NOTIFY_TEST_POLL_SECONDS = 2


def cmd_notify_test(args: argparse.Namespace, settings: Settings) -> int:
    """Send one short test email (subject 'goldpaper test') so you can confirm delivery after install.

    Run as the admin wrapper (`sudo goldpaper notify-test`, user goldpaper-sender, no credential): it lifts a hold on
    delivery if there is one (you have fixed the cause), queues the test message in the outbox, where the sender
    service picks it up at once (goldpaper-notify.path), and waits up to --wait seconds for the sender's receipt
    (outbox/sent/<name>.sent.json) or its failed try (outbox/attempts/<name>.jsonl). The app password never enters
    this process. Where this process holds a delivery adapter itself (GOLDPAPER_NOTIFIER names one and its secret is
    at hand: the sender's own context, or development) it sends directly instead; without the secret it queues.
    Exit 0 delivered; 1 not delivered (the reason is printed); 2 no sender set up yet ([notifier] adapter 'outbox':
    email is off, so a hold on delivery is lifted, as `notify retry` does)."""
    from goldpaper.ids import new_id
    from goldpaper.output.notifier import (ADAPTERS, ATTEMPTS, SENT, SET_SECRET_COMMAND, Outbox, OutboxNotifier,
                                           delivery_adapter, get_notifier, queue_name)
    from goldpaper.timeutil import fmt_pkt, to_utc_str
    from goldpaper.types import Notification
    clock = _clock()
    now = clock.now()
    msg = Notification(msg_id=new_id("msg", now), kind="test", created_at=to_utc_str(now),
                       text=f"Test message from goldpaper, {fmt_pkt(now)}. If you can read this, email delivery "
                            "works. Paper test, not advice.")
    outbox = Outbox(settings.outbox_dir)
    inbox_hint = (f"Look for an email with the subject '{NOTIFY_TEST_SUBJECT}' in your inbox (the first one may land "
                  "in spam: mark it 'not spam').")
    name = settings.notifier or OutboxNotifier.name
    secret = getattr(ADAPTERS.get(name), "secret_name", None)
    if name != OutboxNotifier.name and (secret is None or read_secret(secret) is not None):
        res = get_notifier(settings, clock).send(msg)         # not configured → NotConfigured → exit 2
        if res.ok and not res.queued:
            if outbox.dir(ATTEMPTS).is_dir():
                outbox.release_hold()                          # it works again: queued messages may go out
                outbox.channel_ok()
            say(f"Sent the test email through {res.adapter}. {inbox_hint}")
            return OK
        say(f"Not sent: {res.detail}")
        return FAILED
    if delivery_adapter() == OutboxNotifier.name:
        lifted = outbox.release_hold()                         # email is off: nothing is left to hold
        if lifted is not None:
            say(f"Email is off: lifted the hold on delivery (since {_pkt_or_unknown(lifted.get('at'))}: "
                f"{lifted.get('detail')})")
        say("No sender is set up yet ([notifier] adapter is 'outbox' in /etc/goldpaper/config.toml), so nothing can "
            "be delivered; messages wait in the outbox (sudo goldpaper notify list). To send email through Gmail: "
            f"{SET_SECRET_COMMAND} (with [notifier] from and to set, it switches the adapter to 'gmail_smtp'), then "
            "run this again.")
        return NOT_BUILT
    lifted = paused = None
    if outbox.dir(ATTEMPTS).is_dir():
        lifted, paused = outbox.release_hold(), outbox.channel()
        outbox.channel_ok()                                    # you asked for a try now: no pause before this one
    if lifted is not None:
        say(f"Lifted the hold on delivery (since {_pkt_or_unknown(lifted.get('at'))}: {lifted.get('detail')})")
    elif paused is not None:
        say(f"The sender was pausing after {paused.get('failures')} failed tries in a row; it tries again now.")
    res = _outbox(settings, clock).send(msg)
    if not res.ok:
        say(f"Could not queue the test message: {res.detail}")
        return FAILED
    queued = queue_name(msg)
    say(f"Queued the test message; waiting up to {args.wait} s for the sender (goldpaper-notify) to deliver it...")
    waited = 0.0
    while True:
        receipt = outbox.dir(SENT) / f"{queued}.sent.json"
        if receipt.is_file():
            try:
                data = json.loads(receipt.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            say(f"Delivered by {data.get('adapter') or 'the sender'} at {_pkt_or_unknown(data.get('sent_at'))}. "
                f"{inbox_hint}")
            return OK
        tries = outbox.attempts(queued)
        if tries:
            say(f"Not delivered: {tries[-1].get('detail')}")
            return FAILED
        held = outbox.held()
        if held is not None:
            say(f"Not delivered: delivery went on hold: {held.get('detail')}")
            return FAILED
        other = outbox.latest_attempt(msg.created_at)       # an older message goes first and failed: a pass ends there
        if other is not None:
            say(f"Not delivered: the sender's last try (an older message, {other[0]}, goes first) failed: "
                f"{other[1].get('detail')} The test message stays queued and goes out after it.")
            return FAILED
        if waited >= args.wait:
            say(f"Not delivered within {args.wait} s; the test message stays queued and the sender tries again "
                "within 5 minutes. Look at: journalctl -u goldpaper-notify, and goldpaper notify list.")
            return FAILED
        _sleep(NOTIFY_TEST_POLL_SECONDS)
        waited += NOTIFY_TEST_POLL_SECONDS


# ------------------------------------------------------------------ health, heartbeat, backups, chain

def cmd_health(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.ops import health

    def body() -> int:
        clock = _clock()
        store = _store(settings)
        checks = health.run_health(settings, store=store, clock=clock, calendar=_calendar(settings))
        emit([dataclasses.asdict(c) for c in checks])
        failing = [c for c in checks if not c.ok]
        for c in failing:
            say(f"FAIL {c.name}: {c.message}")
        if not args.no_alerts:
            writer, notifier = _writer(settings), _outbox(settings, clock)
            n = health.alerts_for(checks, store=store, writer=writer, notifier=notifier, clock=clock)
            n += health.relay_state_alerts(store=store, writer=writer, notifier=notifier, clock=clock,
                                           covered=[c.name for c in failing])
            say(f"{len(failing)} of {len(checks)} checks failing; {n} message(s) queued.")
            url = read_secret("healthchecks_ping_url")
            if url:
                pinged = health.heartbeat(url, ok=not failing, transport=_transport())
                say("Heartbeat sent." if pinged else "Heartbeat could not be sent (see the warning above).")
        return OK

    return _locked("health", settings, body)


def cmd_heartbeat(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.ops.health import heartbeat
    url = read_secret("healthchecks_ping_url")
    if not url:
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
    from goldpaper.ops.backup import _report_dict, restore_test
    work = Path(args.work_dir) if args.work_dir else Path(tempfile.mkdtemp(prefix="goldpaper-restore-"))
    try:
        report = restore_test(Path(args.backup), Path(args.identity), work,
                              age_binary=os.environ.get("GOLDPAPER_AGE", "age"))
    finally:
        if not args.work_dir:
            shutil.rmtree(work, ignore_errors=True)
    emit(_report_dict(report))
    say(report.message)
    return OK if report.ok else FAILED


def cmd_verify_chain(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.records.chain import verify_chain
    from goldpaper.timeutil import to_utc_str

    def body() -> int:
        clock = _clock()
        v = verify_chain(_store(settings))
        data = {"ok": bool(v.ok), "checked": v.checked, "head_hash": v.head_hash, "first_bad_seq": v.first_bad_seq,
                "message": v.message, "checked_at": to_utc_str(clock.now())}
        _writer(settings).append_state("chain", "verify", data)
        emit(data)
        say(f"Record chain: {'ok' if v.ok else 'BROKEN'}, {v.checked} records checked. {v.message}".strip())
        return OK if v.ok else FAILED

    return _locked("verify-chain", settings, body)


# ------------------------------------------------------------------ admin entries

def cmd_token(args: argparse.Namespace, settings: Settings) -> int:
    """Record the Claude login token's expiry date (from `claude setup-token`; one year). The token itself is never
    read or stored here (it lives in the claude service's credential file)."""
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
    """Clear a source's pause (PHASE1: a disallowed or blocked source is paused until you've looked at it). It does
    not override robots.txt: the guard checks again before the next fetch and pauses it again if still disallowed."""
    from goldpaper.timeutil import to_utc_str
    reg = _registries(settings)
    if not reg.source(args.source_id):
        say(f"Unknown source {args.source_id!r}.")
        return NOT_BUILT
    clock, store, writer = _clock(), _store(settings), _writer(settings)
    st = store.state("source", args.source_id) or {}
    if not st.get("paused"):
        say(f"Source {args.source_id} is not paused.")
        return OK
    now = to_utc_str(clock.now())
    writer.append_state("source", args.source_id, {"paused": False, "reason": "resumed by you", "since": now,
                                                   "resumed_at": now})
    key = f"source_paused:{args.source_id}"
    alert = store.state("alert", key) or {}
    if alert.get("open"):
        writer.append_state("alert", key, {**alert, "open": False, "cleared_at": now,
                                           "text": f"{args.source_id} is resumed; robots.txt is checked again before "
                                                   f"the next fetch."})
    say(f"Source {args.source_id} resumed. robots.txt and the site's terms are still checked before every fetch.")
    return OK


def cmd_budget(args: argparse.Namespace, settings: Settings) -> int:
    """Show or clear the budget governor's stop-all (PHASE1: a login, billing, unknown or startup-check error stops
    all runs and alerts you; you clear it here once the cause is fixed)."""
    from goldpaper.agent.budget import BudgetGovernor
    clock, store = _clock(), _store(settings)
    if args.action == "show":
        gov = BudgetGovernor(store=store, writer=None, rules=settings.rules, clock=clock)
        stop = gov.stop_all_in_force()
        emit({"stop_all": stop, "weekly_utilization_pct": gov.weekly_utilization_pct()})
        say(f"Runs are stopped: {stop.get('reason')}" if stop else "Runs are not stopped.")
        return OK
    gov = BudgetGovernor(store=store, writer=_writer(settings), rules=settings.rules, clock=clock)
    stop = gov.stop_all_in_force()
    if not stop:
        say("Runs are not stopped; nothing to clear.")
        return OK
    gov.clear_stop_all(note=f"cleared by you: {args.note}" if args.note else "cleared by you")
    say(f"Cleared the stop ({stop.get('reason') or 'no reason recorded'}). The next daily run starts as scheduled; "
        "a startup-check mismatch stops it again if the cause is still there.")
    return OK


# ------------------------------------------------------------------ informational

def cmd_version(args: argparse.Namespace, settings: Settings) -> int:
    try:
        from importlib.metadata import version
        sdk = version("claude-agent-sdk")
    except Exception:  # noqa: BLE001 - the SDK is optional for most commands
        sdk = None
    print(json.dumps({"goldpaper": __version__, "release_tag": RELEASE_TAG, "claude_agent_sdk": sdk}))
    return 0


def cmd_registries(args: argparse.Namespace, settings: Settings) -> int:
    from goldpaper.contracts import Registries
    stamp = Registries(settings.registry_dir).stamp()
    print(json.dumps({"versions": dict(stamp.versions), "hash": stamp.hash}, sort_keys=True))
    return 0


COMMANDS: dict[str, Handler] = {
    "collect": cmd_collect,
    "writer": cmd_writer,
    "init-db": cmd_init_db,
    "run": cmd_run,
    "resolve": cmd_resolve,
    "scoreboard": cmd_scoreboard,
    "weekly": cmd_weekly,
    "notify": cmd_notify,
    "notify-test": cmd_notify_test,
    "health": cmd_health,
    "heartbeat": cmd_heartbeat,
    "backup": cmd_backup,
    "restore-test": cmd_restore_test,
    "verify-chain": cmd_verify_chain,
    "prune-articles": cmd_prune_articles,
    "token": cmd_token,
    "source": cmd_source,
    "budget": cmd_budget,
    "registries": cmd_registries,
    "version": cmd_version,
}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="goldpaper", description="Gold paper-trading research system (paper only).")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect", help="run one collector")
    c.add_argument("what", choices=["live-gold-rate", "sarafa", "gold-api", "feed", "source", "association"])
    c.add_argument("feed_id", nargs="?", help="feeds.json feed_id (with 'feed') or sources.json source_id (with "
                                              "'source')")
    w = sub.add_parser("writer", help="the single store writer")
    w.add_argument("action", choices=["serve"])
    i = sub.add_parser("init-db", help="create or migrate the store")
    i.add_argument("--replay", action="store_true", help="the separate replay/test store")
    r = sub.add_parser("run", help="the daily predictor run")
    r.add_argument("kind", choices=["daily", "retry"])
    sub.add_parser("resolve", help="checks engine: resolve due calls and views")
    s = sub.add_parser("scoreboard", help="print the scoreboard")
    s.add_argument("--json", action="store_true")
    sub.add_parser("weekly", help="the Sunday summary")
    n = sub.add_parser("notify", help="the notifier queue")
    n.add_argument("action", choices=["retry", "list", "unit-failed", "skip"])
    n.add_argument("unit", nargs="?", metavar="UNIT_OR_NAME",
                   help="the failed unit (with 'unit-failed'); the waiting message's name (with 'skip')")
    n.add_argument("--limit", type=int, default=0, help="with 'list': only the newest N")
    nt = sub.add_parser("notify-test", help="send one test email (subject 'goldpaper test') and say if it arrived "
                                            "at Gmail")
    nt.add_argument("--wait", type=int, default=120, help="seconds to wait for the sender (default 120)")
    h = sub.add_parser("health", help="health checks and alerts")
    h.add_argument("--no-alerts", action="store_true", help="print the checks only: no alerts, no heartbeat")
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
    bu.add_argument("--note", default="", help="with 'clear-stop': what you fixed (kept with the state row)")
    sub.add_parser("registries", help="registry versions and hash (JSON)")
    sub.add_parser("version", help="versions (JSON)")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    settings = load_settings()
    try:
        return COMMANDS[args.command](args, settings)
    except NotImplementedError as e:
        label = "Not configured" if type(e).__name__ == "NotConfigured" else "Not built yet"
        print(f"{label}: {e}", file=sys.stderr)
        return NOT_BUILT
    except KeyboardInterrupt:
        return FAILED
    except Exception as e:  # noqa: BLE001 - a job failure is reported in plain words, with the trace for the journal
        traceback.print_exc(file=sys.stderr)
        print(f"Failed: {type(e).__name__}: {e}", file=sys.stderr)
        return FAILED


if __name__ == "__main__":
    raise SystemExit(main())
