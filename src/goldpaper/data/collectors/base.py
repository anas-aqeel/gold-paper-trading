"""The collector interface and the steps every collector shares (PHASE1 flow 1–3): a fetch is made only for an active
feed and source, not backing off after a 429, and allowed by robots.txt; every request gets a FetchLog; the rows go
to the single writer.
"""

from __future__ import annotations

import dataclasses
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Mapping, Protocol, Sequence
from urllib.parse import urlsplit

from goldpaper.config import Settings
from goldpaper.contracts import Registries, bytes_hash, problem
from goldpaper.data import http
from goldpaper.data.checks import price_tool_interval_seconds
from goldpaper.data.db import SqliteStoreReader
from goldpaper.data.robots import RobotsGuard
from goldpaper.data.writer import StoreWriter
from goldpaper.ids import new_id
from goldpaper.timeutil import UTC, Clock, MarketCalendar, parse_utc, to_utc_str
from goldpaper.types import CollectResult, FetchLog, HttpResponse

BACKOFF_MAX_SECONDS = 6 * 3600       # without Retry-After each 429 in a row doubles the wait, at most 6 h
RETRY_AFTER_MAX_SECONDS = 24 * 3600
_REFUSED = {
    "source_inactive": ("source_inactive", "The feed or its source is not active; nothing was fetched."),
    "source_paused": ("source_paused", "The source is paused; nothing was fetched until you clear the pause."),
    "disallowed": ("robots_disallowed", "robots.txt disallows this address (or the site blocks us); nothing fetched."),
    "robots_unreachable": ("robots_disallowed", "robots.txt could not be read, so nothing was fetched (never guessed); "
                                                "retried next time."),
}


@dataclass(frozen=True, slots=True)
class CollectContext:
    """Everything a collector may use: it reads the web only through `transport` and never writes the store itself."""
    settings: Settings
    registries: Registries
    calendar: MarketCalendar
    clock: Clock
    transport: http.Transport
    robots: RobotsGuard
    store: SqliteStoreReader
    throttle: http.HostThrottle


class Collector(Protocol):
    name: str
    """Stored in every FetchLog (e.g. 'live_gold_rate', 'rss', 'gdelt', 'association_reader')."""
    pending_states: list[tuple[str, str, dict]]
    """State rows (clock offset, alerts, back-off, cursor) that run_collector writes before the rows."""

    def collect(self, ctx: CollectContext) -> CollectResult:
        """Rows plus one FetchLog per request; a source failure is a FetchLog with its problem, never an exception."""
        ...


def run_collector(collector: Collector, ctx: CollectContext, writer: StoreWriter) -> CollectResult:
    """Run one collector and hand its output to the writer: state first (a clock measurement flags the rows of the
    very fetch that measured it), then prices and news, then the fetch logs with items_new / updated / skipped from the
    writer's acks. A row the writer rejects adds its problem to the result."""
    result = collector.collect(ctx)
    for row in collector.pending_states:
        writer.append_state(*row)
    collector.pending_states.clear()
    counts: dict[str | None, Counter] = {}
    problems = list(result.problems)
    for rows, append in ((result.observations, writer.append_observations), (result.news, writer.append_news)):
        for row, ack in zip(rows, append(rows) if rows else ()):
            counts.setdefault(row.fetch_id, Counter())[ack.status if ack.status == "updated" else
                                                       "new" if ack.action == "stored" else ack.action] += 1
            problems += [ack.problem] if ack.action == "rejected" and ack.problem else []
    logs = tuple(dataclasses.replace(log, items_new=c["new"], items_updated=c["updated"],
                                     items_skipped=c["skipped"] + c["rejected"])
                 for log in result.fetch_logs for c in [counts.get(log.fetch_id, Counter())])
    for ack in writer.append_fetch_logs(logs) if logs else ():
        problems += [ack.problem] if ack.action == "rejected" and ack.problem else []
    return dataclasses.replace(result, fetch_logs=logs, problems=tuple(problems))


def interval_seconds(feed: Mapping[str, Any], at: datetime) -> int:
    """A feed's polling interval: your price tools 15 min by day, hourly otherwise; others feeds.json every_seconds."""
    return price_tool_interval_seconds(at) if feed.get("kind") == "user_tool" else int(feed["every_seconds"])


def refused_log(ctx: CollectContext, feed: Mapping[str, Any], collector: str, url: str | None, reason: str,
                message: str | None = None, source_id: str | None = None) -> FetchLog:
    """The FetchLog of a request that was not made (reason: a RobotsVerdict reason, or 'rate_limited')."""
    outcome, text = _REFUSED.get(reason, (reason, message))
    now = to_utc_str(ctx.clock.now())
    sid = source_id or feed["source_id"]
    return FetchLog(fetch_id=new_id("fch", ctx.clock.now()), feed_id=feed["feed_id"], source_id=sid,
                    collector=collector, url=url, started_at=now, finished_at=now, outcome=outcome,  # type: ignore
                    problem=problem("SOURCE_FAILED", message or text, source=sid, reg=ctx.registries))


def refused(ctx: CollectContext, feed: Mapping[str, Any] | None, collector: str,
            pages: Sequence[tuple[str | None, str]], user_agents: Sequence[str] = ()) -> CollectResult | None:
    """The CollectResult of a fetch not made, else None: the feed or one of its sources inactive, backing off after a
    429, or a page (url, source_id) paused or disallowed by robots.txt for us and `user_agents`."""
    reg = ctx.registries
    if not feed or feed.get("status") != "active" or not all(
            reg.source_active(s) for s in (feed["source_id"], *(feed.get("also_sources") or ()))):
        return CollectResult(fetch_logs=(refused_log(ctx, feed or {"feed_id": "unknown", "source_id": "unknown"},
                                                     collector, None, "source_inactive"),))
    backoff = ctx.store.state("backoff", feed["feed_id"]) or {}
    if backoff.get("open") and parse_utc(backoff["until"]) > ctx.clock.now():
        return CollectResult(fetch_logs=(refused_log(ctx, feed, collector, pages[0][0], "rate_limited", (
            f"Not fetched: the site asked us to slow down (HTTP 429), so the next request waits until "
            f"{backoff['until']}.")),))
    for url, source_id in pages:
        verdict = ctx.robots.check(url, source_id, user_agents=user_agents)
        if not verdict.allowed:
            log = refused_log(ctx, feed, collector, url, verdict.reason, source_id=source_id)
            return CollectResult(fetch_logs=(log,), problems=(log.problem,))
    return None


def backoff_state(feed: Mapping[str, Any], store: SqliteStoreReader, now: datetime, status: int | None,
                  headers: Mapping[str, str] | None) -> tuple[str, str, dict] | None:
    """The ('backoff', feed_id) state after an answer: a 429 opens or extends it (Retry-After as seconds or an HTTP
    date, capped at 24 h; else 2^strikes polling intervals, at most 6 h); a normal answer closes an open one."""
    prev = store.state("backoff", feed["feed_id"]) or {}
    if status == 429:
        raw, retry = (http.header(headers, "Retry-After") or "").strip(), None
        if raw.isdigit():
            retry = min(int(raw), RETRY_AFTER_MAX_SECONDS)
        elif raw:
            try:
                when = parsedate_to_datetime(raw)
                retry = max(0, min(int(((when if when.tzinfo else when.replace(tzinfo=UTC)) - now).total_seconds()),
                                   RETRY_AFTER_MAX_SECONDS))
            except (TypeError, ValueError, IndexError):
                pass
        strikes = int(prev.get("strikes") or 0) + 1 if prev.get("open") else 1
        wait = retry if retry is not None else \
            min(BACKOFF_MAX_SECONDS, max(60, interval_seconds(feed, now)) * 2 ** strikes)
        until = to_utc_str(now + timedelta(seconds=wait))
        return "backoff", feed["feed_id"], {
            "open": True, "until": until, "strikes": strikes, "retry_after_seconds": retry,
            "since": prev.get("since") if prev.get("open") else to_utc_str(now),
            "text": f"{feed['feed_id']} answered 429 (slow down); no request before {until}."}
    if prev.get("open") and status is not None and status < 400:
        return "backoff", feed["feed_id"], {"open": False, "until": None, "strikes": 0, "since": prev.get("since"),
                                            "cleared_at": to_utc_str(now)}
    return None


@dataclass
class Fetch:
    """One request made by fetch(): its response and what its FetchLog needs."""
    feed: Mapping[str, Any]
    collector: str
    url: str
    started: datetime
    fetch_id: str
    resp: HttpResponse

    def log(self, **kw: Any) -> FetchLog:
        """Its FetchLog; kw overrides (outcome, problem, etag, late, ...)."""
        r, body = self.resp, self.resp.body
        return FetchLog(**{"fetch_id": self.fetch_id, "feed_id": self.feed["feed_id"],
                           "source_id": self.feed["source_id"], "collector": self.collector, "url": self.url,
                           "started_at": to_utc_str(self.started), "finished_at": r.fetched_at,
                           "outcome": http.outcome_of(r), "http_status": r.status, "problem": r.problem,
                           "bytes": None if body is None else len(body),
                           "content_sha256": None if body is None else bytes_hash(body), **kw})


def fetch(collector: Collector, ctx: CollectContext, feed: Mapping[str, Any], url: str, *, expect: tuple[str, ...],
          prefix: bytes, interval: float | None = None, conditional: http.Conditional | None = None) -> Fetch:
    """One throttled GET. A 401/403 pauses the source (the robots guard); a 429 opens the back-off."""
    ctx.throttle.wait(urlsplit(url).hostname or "", interval or float(feed["min_interval_seconds"]))
    started = ctx.clock.now()
    resp = http.get(url, settings=ctx.settings, clock=ctx.clock, transport=ctx.transport, conditional=conditional,
                    expect=expect, expect_prefix=prefix, source_id=feed["source_id"])
    if resp.problem is not None:
        ctx.robots.report_block(feed["source_id"], url, resp.status)
    if row := backoff_state(feed, ctx.store, ctx.clock.now(), resp.status, resp.headers):
        collector.pending_states.append(row)
    return Fetch(feed, collector.name, url, started, new_id("fch", started), resp)
