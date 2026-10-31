"""The collector interface and the shared run loop. Owner: builder 'data'.

PHASE1 flow steps 1–3: timers start the collectors; each checks that the source is active and allowed by robots.txt
(news feeds also ask "changed since last time?"); it sends one row per price or news item to the store writer, and
every request gets a fetch-log row. Scheduler: one lock per job (goldpaper.ops.locks); after downtime APP and GDELT
fetch back to the last good fetch (marked late); missed prices and Business Recorder's today-only feed can't be
recovered, so the gap is logged.
"""

from __future__ import annotations

import dataclasses
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Mapping, Protocol

from goldpaper.config import Settings
from goldpaper.contracts import Registries, problem
from goldpaper.data.checks import price_tool_interval_seconds
from goldpaper.data.db import StoreReader
from goldpaper.data.http import HostThrottle, Transport
from goldpaper.data.robots import RobotsGuard, RobotsVerdict
from goldpaper.data.writer import StoreWriter
from goldpaper.ids import new_id
from goldpaper.timeutil import UTC, Clock, MarketCalendar, age_seconds, parse_utc, to_utc_str
from goldpaper.types import CollectResult, FetchLog, FetchOutcome, Problem, RunMode

GAP_FACTOR = 2
"""A feed whose last good fetch is older than GAP_FACTOR × its polling interval had downtime: the gap is logged."""


@dataclass(frozen=True, slots=True)
class CollectContext:
    """Everything a collector may use. No collector opens the database for writing or reads the web except through
    `transport` (tests pass the fake_transport fixture)."""
    settings: Settings
    registries: Registries
    calendar: MarketCalendar
    clock: Clock
    transport: Transport
    robots: RobotsGuard
    store: StoreReader
    throttle: HostThrottle


class Collector(Protocol):
    name: str
    """Stable collector name, stored in every FetchLog (e.g. 'live_gold_rate', 'rss', 'gdelt', 'association_reader')."""

    def collect(self, ctx: CollectContext) -> CollectResult:
        """Fetch (or read stored rows, for the association reader) and return rows plus one FetchLog per request.
        Never raises for a source failure: it becomes a FetchLog with outcome and problem."""
        ...


# A collector may also leave operational state for run_collector to write before its rows (optional attribute):
#   pending_states: list[tuple[kind, key, data]]   e.g. ('clock', 'offset', {...}) or ('alert', key, {...})
# An ('alert', key, data) entry with data['open'] true is written only if that alert is not already open.


def run_mode(settings: Settings) -> RunMode:
    """The mode stamped on rows: the settings' mode ('live', 'replay', 'backfill'), and 'test' for anything else."""
    return settings.mode if settings.mode in ("live", "replay", "backfill", "test") else "test"  # type: ignore


def run_collector(collector: Collector, ctx: CollectContext, writer: StoreWriter) -> CollectResult:
    """Run one collector and hand its rows to the writer: observations and news first, then the fetch logs with
    items_new / items_updated / items_skipped filled from the writer's acks. Returns the result with those counts.

    A row the writer rejects adds its problem to the result. Collectors' pending_states are written first."""
    result = collector.collect(ctx)
    # State first (a clock measurement must flag the rows of the very fetch that measured it), then the rows.
    pending = list(getattr(collector, "pending_states", None) or ())
    for kind, key, data in pending:
        if kind == "alert" and data.get("open"):
            current = ctx.store.state("alert", key)
            if current and current.get("open"):
                continue
        writer.append_state(kind, key, data)
    if pending and isinstance(getattr(collector, "pending_states", None), list):
        collector.pending_states.clear()  # type: ignore[attr-defined]
    counts: dict[str | None, Counter] = {}
    problems = list(result.problems)

    def count(fetch_id: str | None, what: str) -> None:
        counts.setdefault(fetch_id, Counter())[what] += 1

    if result.observations:
        for row, ack in zip(result.observations, writer.append_observations(result.observations)):
            count(row.fetch_id, "new" if ack.action == "stored" else ack.action)
            if ack.action == "rejected" and ack.problem:
                problems.append(ack.problem)
    if result.news:
        for item, ack in zip(result.news, writer.append_news(result.news)):
            what = ("updated" if ack.status == "updated" else "new") if ack.action == "stored" else ack.action
            count(item.fetch_id, what)
            if ack.action == "rejected" and ack.problem:
                problems.append(ack.problem)
    logs = []
    for log in result.fetch_logs:
        c = counts.get(log.fetch_id, Counter())
        logs.append(dataclasses.replace(log, items_new=c["new"], items_updated=c["updated"],
                                        items_skipped=c["skipped"] + c["rejected"]))
    if logs:
        for ack in writer.append_fetch_logs(logs):
            if ack.action == "rejected" and ack.problem:
                problems.append(ack.problem)
    return dataclasses.replace(result, fetch_logs=tuple(logs), problems=tuple(problems))


# ------------------------------------------------------------------ helpers shared by the collectors

def refused_log(*, feed: Mapping[str, Any], url: str | None, collector: str, verdict: RobotsVerdict | None,
                clock: Clock, registries: Registries, outcome: FetchOutcome | None = None,
                message: str | None = None) -> FetchLog:
    """The FetchLog of a request that was not made: source inactive, paused, or disallowed by robots.txt."""
    now = clock.now()
    reason = verdict.reason if verdict else (outcome or "source_inactive")
    out: FetchOutcome = outcome or {"source_inactive": "source_inactive", "source_paused": "source_paused",
                                    "disallowed": "robots_disallowed",
                                    "robots_unreachable": "robots_disallowed"}.get(reason, "robots_disallowed")
    text = message or {
        "source_inactive": "The feed or its source is not active in the registries; nothing was fetched.",
        "source_paused": "The source is paused; nothing was fetched until you clear the pause.",
        "disallowed": "robots.txt disallows this address (or the site blocks us); nothing was fetched.",
        "robots_unreachable": "robots.txt could not be read, so nothing was fetched (never guessed); retried next time.",
    }.get(reason, "Nothing was fetched.")
    return FetchLog(fetch_id=new_id("fch", now), feed_id=feed["feed_id"], source_id=feed["source_id"],
                    collector=collector, url=url, started_at=to_utc_str(now), finished_at=to_utc_str(now),
                    outcome=out, problem=problem("SOURCE_FAILED", text, source=feed["source_id"], reg=registries))


def feed_active(feed: Mapping[str, Any] | None, registries: Registries) -> bool:
    return bool(feed and feed.get("status") == "active" and registries.source_active(feed["source_id"])
                and all(registries.source_active(s) for s in feed.get("also_sources") or ()))


def expected_interval_seconds(feed: Mapping[str, Any], at: datetime) -> int:
    """The polling interval of a feed at a time: your price tools 15 min by day and hourly otherwise; others
    feeds.json every_seconds."""
    if feed.get("kind") == "user_tool":
        return price_tool_interval_seconds(at)
    return int(feed["every_seconds"])


def downtime_gap(feed: Mapping[str, Any], store: StoreReader, now: datetime) -> tuple[str, int] | None:
    """(last good fetch time, seconds since) when the feed was down longer than GAP_FACTOR × its interval; None when
    it is on schedule or has never been fetched."""
    last = store.last_good_fetch(feed["feed_id"])
    if last is None:
        return None
    since = age_seconds(last.started_at, now)
    if since > GAP_FACTOR * expected_interval_seconds(feed, now):
        return last.started_at, since
    return None


def gap_problem(feed: Mapping[str, Any], last_good: str, *, recoverable: bool, registries: Registries) -> Problem:
    """The plain-English problem for a downtime gap (PHASE1 Scheduler)."""
    if recoverable:
        text = (f"Catching up after downtime: asking {feed['feed_id']} for items since the last good fetch at "
                f"{last_good} (marked late).")
    else:
        text = (f"Gap: {feed['feed_id']} was not read since {last_good}; what was published meanwhile can't be "
                f"recovered.")
    return problem("SOURCE_FAILED", text, source=feed["source_id"], reg=registries)


# ------------------------------------------------------------------ back-off after "slow down" (HTTP 429)

BACKOFF_KIND = "backoff"
BACKOFF_MAX_SECONDS = 6 * 3600
"""Without a Retry-After, each consecutive 429 doubles the wait (2, 4, 8 ... polling intervals), at most 6 hours."""
RETRY_AFTER_MAX_SECONDS = 24 * 3600


def retry_after_seconds(headers: Mapping[str, str] | None, now: datetime) -> int | None:
    """The Retry-After header as seconds from now (delta-seconds or an HTTP date), capped at 24 h; None if absent or
    unreadable."""
    raw = None
    for k, v in (headers or {}).items():
        if k.lower() == "retry-after":
            raw = str(v).strip()
    if not raw:
        return None
    if raw.isdigit():
        return min(int(raw), RETRY_AFTER_MAX_SECONDS)
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0, min(int((when - now).total_seconds()), RETRY_AFTER_MAX_SECONDS))


def backoff_until(store: StoreReader, feed_id: str, now: datetime) -> str | None:
    """While a feed is backing off after a 429: the time its next request is allowed; else None."""
    st = store.state(BACKOFF_KIND, feed_id)
    if st and st.get("open") and st.get("until") and parse_utc(st["until"]) > now:
        return str(st["until"])
    return None


def backoff_after_429(feed: Mapping[str, Any], store: StoreReader, now: datetime,
                      retry_after: int | None) -> tuple[str, str, dict]:
    """The ('backoff', feed_id, data) state to write after a 429: wait Retry-After when the site gave one, else
    2^strikes polling intervals (at most 6 h). Review finding 13: a 429 used to change nothing, so the feed kept
    polling at its normal rate after being told to slow down."""
    prev = store.state(BACKOFF_KIND, feed["feed_id"]) or {}
    strikes = int(prev.get("strikes") or 0) + 1 if prev.get("open") else 1
    base = max(60, expected_interval_seconds(feed, now))
    wait = retry_after if retry_after is not None else min(BACKOFF_MAX_SECONDS, base * 2 ** strikes)
    until = to_utc_str(now + timedelta(seconds=wait))
    return BACKOFF_KIND, feed["feed_id"], {
        "open": True, "until": until, "strikes": strikes, "retry_after_seconds": retry_after,
        "since": prev.get("since") if prev.get("open") else to_utc_str(now),
        "text": f"{feed['feed_id']} answered 429 (slow down); no request before {until}."}


def backoff_cleared(store: StoreReader, feed_id: str, now: datetime) -> tuple[str, str, dict] | None:
    """The state that ends a back-off after a request the site answered normally; None when none was open."""
    prev = store.state(BACKOFF_KIND, feed_id) or {}
    if not prev.get("open"):
        return None
    return BACKOFF_KIND, feed_id, {"open": False, "until": None, "strikes": 0, "since": prev.get("since"),
                                   "cleared_at": to_utc_str(now)}


def backoff_log(*, feed: Mapping[str, Any], url: str | None, collector: str, until: str, clock: Clock,
                registries: Registries) -> FetchLog:
    """The FetchLog of a request not made because the feed is backing off (outcome rate_limited, no HTTP status)."""
    return refused_log(feed=feed, url=url, collector=collector, verdict=None, clock=clock, registries=registries,
                       outcome="rate_limited", message=f"Not fetched: the site asked us to slow down (HTTP 429), so "
                                                       f"the next request waits until {until}.")


def note_rate_limit(pending: list, feed: Mapping[str, Any], store: StoreReader, now: datetime, status: int | None,
                    headers: Mapping[str, str] | None) -> None:
    """After a request: open or extend the back-off on a 429, end it after a normal answer."""
    if status == 429:
        pending.append(backoff_after_429(feed, store, now, retry_after_seconds(headers, now)))
    elif status is not None and status < 400:
        cleared = backoff_cleared(store, feed["feed_id"], now)
        if cleared:
            pending.append(cleared)
