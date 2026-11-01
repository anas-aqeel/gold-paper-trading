"""What every collector shares: a fetch only for an active, unpaused feed and source, not backing off after a 429; a
401/403 pauses the source; one FetchLog per request; rows go to the single writer."""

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
from goldpaper.data.writer import StoreWriter, alert_state
from goldpaper.ids import new_id
from goldpaper.timeutil import UTC, Clock, parse_utc, to_utc_str
from goldpaper.types import CollectResult, FetchLog, HttpResponse

BACKOFF_MAX_SECONDS = 6 * 3600
RETRY_AFTER_MAX_SECONDS = 24 * 3600
_REFUSED = {
    "source_inactive": ("source_inactive", "The feed or its source is not active; nothing was fetched."),
    "source_paused": ("source_paused", "The source is paused; nothing was fetched until you clear the pause."),
}


@dataclass(frozen=True, slots=True)
class CollectContext:
    settings: Settings
    registries: Registries
    clock: Clock
    transport: http.Transport
    store: SqliteStoreReader
    throttle: http.HostThrottle


class Collector(Protocol):
    name: str                                     # stored in every FetchLog
    pending_states: list[tuple[str, str, dict]]   # written by run_collector before the rows

    def collect(self, ctx: CollectContext) -> CollectResult: ...


def run_collector(collector: Collector, ctx: CollectContext, writer: StoreWriter) -> CollectResult:
    """State first (a clock measurement flags the rows of its own fetch), then rows, then fetch logs with the
    writer's new/updated/skipped counts; a rejected row adds its problem."""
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
    return price_tool_interval_seconds(at) if feed.get("kind") == "page_reader" else int(feed["every_seconds"])


def refused_log(ctx: CollectContext, feed: Mapping[str, Any], collector: str, url: str | None, reason: str,
                message: str | None = None, source_id: str | None = None) -> FetchLog:
    """The FetchLog of a request not made (reason: a _REFUSED key, or 'rate_limited')."""
    outcome, text = _REFUSED.get(reason, (reason, message))
    now, sid = to_utc_str(ctx.clock.now()), source_id or feed["source_id"]
    return FetchLog(fetch_id=new_id("fch", ctx.clock.now()), feed_id=feed["feed_id"], source_id=sid,
                    collector=collector, url=url, started_at=now, finished_at=now, outcome=outcome,  # type: ignore
                    problem=problem("SOURCE_FAILED", message or text, source=sid, reg=ctx.registries))


def refused(ctx: CollectContext, feed: Mapping[str, Any] | None, collector: str,
            pages: Sequence[tuple[str | None, str]]) -> CollectResult | None:
    """The result of a fetch not made (inactive, backing off, or a page's source paused), else None."""
    if not feed or feed.get("status") != "active" or not all(
            ctx.registries.source_active(s) for s in (feed["source_id"], *(feed.get("also_sources") or ()))):
        return CollectResult(fetch_logs=(refused_log(ctx, feed or {"feed_id": "unknown", "source_id": "unknown"},
                                                     collector, None, "source_inactive"),))
    backoff = ctx.store.state("backoff", feed["feed_id"]) or {}
    if backoff.get("open") and parse_utc(backoff["until"]) > ctx.clock.now():
        return CollectResult(fetch_logs=(refused_log(ctx, feed, collector, pages[0][0], "rate_limited", (
            f"Not fetched: the site asked us to slow down (HTTP 429), so the next request waits until "
            f"{backoff['until']}.")),))
    for url, source_id in pages:
        if (ctx.store.state("source", source_id) or {}).get("paused"):
            log = refused_log(ctx, feed, collector, url, "source_paused", source_id=source_id)
            return CollectResult(fetch_logs=(log,), problems=(log.problem,))
    return None


def pause_on_block(collector: Collector, ctx: CollectContext, source_id: str, url: str, status: int | None) -> None:
    """A 401/403 pauses the source, with one alert, until you resume it; a block is never worked around."""
    if status not in http.BLOCK_STATUSES or ("source", source_id) in [r[:2] for r in collector.pending_states]:
        return
    now, name = to_utc_str(ctx.clock.now()), (ctx.registries.source(source_id) or {}).get("name", source_id)
    reason = f"the site answered HTTP {status} to {url} (blocked)."
    collector.pending_states.append(("source", source_id, {"paused": True, "reason": reason, "since": now, "url": url}))
    if row := alert_state(ctx.store, f"source_paused:{source_id}", f"{name} is paused: {reason} Nothing is fetched "
                          "from it until you clear the pause.", is_open=True, at=now):
        collector.pending_states.append(row)


def _retry_after(raw: str, now: datetime) -> int | None:
    """Retry-After as seconds or an HTTP date, capped at 24 h."""
    if raw.isdigit():
        return min(int(raw), RETRY_AFTER_MAX_SECONDS)
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return None
    secs = int(((when if when.tzinfo else when.replace(tzinfo=UTC)) - now).total_seconds())
    return max(0, min(secs, RETRY_AFTER_MAX_SECONDS))


def backoff_state(feed: Mapping[str, Any], store: SqliteStoreReader, now: datetime, status: int | None,
                  headers: Mapping[str, str] | None) -> tuple[str, str, dict] | None:
    """A 429 opens or extends the ('backoff', feed) row (Retry-After, else 2^strikes intervals, at most 6 h); a normal
    answer closes an open one."""
    prev, fid = store.state("backoff", feed["feed_id"]) or {}, feed["feed_id"]
    if status == 429:
        retry = _retry_after((http.header(headers, "Retry-After") or "").strip(), now)
        strikes = int(prev.get("strikes") or 0) + 1 if prev.get("open") else 1
        wait = retry if retry is not None else \
            min(BACKOFF_MAX_SECONDS, max(60, interval_seconds(feed, now)) * 2 ** strikes)
        until = to_utc_str(now + timedelta(seconds=wait))
        return "backoff", fid, {"open": True, "until": until, "strikes": strikes, "retry_after_seconds": retry,
                                "since": prev.get("since") if prev.get("open") else to_utc_str(now),
                                "text": f"{fid} answered 429 (slow down); no request before {until}."}
    if prev.get("open") and status is not None and status < 400:
        return "backoff", fid, {"open": False, "until": None, "strikes": 0, "since": prev.get("since"),
                                "cleared_at": to_utc_str(now)}
    return None


@dataclass
class Fetch:
    feed: Mapping[str, Any]
    collector: str
    url: str
    started: datetime
    fetch_id: str
    resp: HttpResponse

    def log(self, **kw: Any) -> FetchLog:
        r, body = self.resp, self.resp.body
        return FetchLog(**{"fetch_id": self.fetch_id, "feed_id": self.feed["feed_id"],
                           "source_id": self.feed["source_id"], "collector": self.collector, "url": self.url,
                           "started_at": to_utc_str(self.started), "finished_at": r.fetched_at,
                           "outcome": http.outcome_of(r), "http_status": r.status, "problem": r.problem,
                           "bytes": None if body is None else len(body),
                           "content_sha256": None if body is None else bytes_hash(body), **kw})


def fetch(collector: Collector, ctx: CollectContext, feed: Mapping[str, Any], url: str, *, expect: tuple[str, ...],
          prefix: bytes, interval: float | None = None, conditional: http.Conditional | None = None) -> Fetch:
    """One throttled GET; a 401/403 pauses the source, a 429 opens the back-off."""
    ctx.throttle.wait(urlsplit(url).hostname or "", interval or float(feed["min_interval_seconds"]))
    started = ctx.clock.now()
    resp = http.get(url, settings=ctx.settings, clock=ctx.clock, transport=ctx.transport, conditional=conditional,
                    expect=expect, expect_prefix=prefix, source_id=feed["source_id"])
    pause_on_block(collector, ctx, feed["source_id"], url, resp.status)
    if row := backoff_state(feed, ctx.store, ctx.clock.now(), resp.status, resp.headers):
        collector.pending_states.append(row)
    return Fetch(feed, collector.name, url, started, new_id("fch", started), resp)
