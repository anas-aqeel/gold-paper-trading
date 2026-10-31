"""World spot from gold-api.com every 60 s (keyless, terms permit it; already approved). Owner: builder 'data'.

PHASE1 Price collectors: "gold-api.com: world spot every 60 s, cross-checked against the tool's world spot"; Scheduler:
"pulled forward from Phase 2 as a second world source so world spot can be verified". The response's updatedAt is the
source time; the row is gold.world.spot.usd_oz side spot, source src_gold_api. Two sources within 0.5% → verified
(goldpaper.data.checks). Endpoint: feeds.json feed_gold_api_xau.

The response's HTTPS Date header also measures our clock against internet time (PHASE1 Data checks: 2 s or more off →
alert and no new call): each fetch leaves a ('clock', 'offset') state row, and opens or clears the clock alert.
"""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping
from urllib.parse import urlsplit

from goldpaper.contracts import bytes_hash, dec_str, problem
from goldpaper.data import http
from goldpaper.data.checks import clock_offset_seconds
from goldpaper.data.collectors.base import (CollectContext, backoff_log, backoff_until, feed_active, note_rate_limit,
                                            refused_log, run_mode)
from goldpaper.ids import new_id
from goldpaper.timeutil import parse_source_time, parse_utc, to_utc_str
from goldpaper.types import CollectResult, FetchLog, Observation, Problem, RecordId, RunMode, UtcStr

FEED_ID = "feed_gold_api_xau"
CLOCK_ALERT_KEY = "clock_offset"


def observation_from_gold_api(payload: Mapping[str, Any], *, fetch_id: RecordId, fetched_at: UtcStr,
                              mode: RunMode = "live") -> Observation | Problem:
    """Pure mapping of the JSON body ({'name','price','symbol','updatedAt',...}) to one Observation with the price as
    a 4-decimal string (from the JSON number's text, never via float when avoidable: parse with
    json.loads(parse_float=Decimal)). A missing or non-positive price → Problem SOURCE_FAILED."""
    def failed(msg: str) -> Problem:
        return problem("SOURCE_FAILED", msg, field="price", source="src_gold_api")

    if not isinstance(payload, Mapping):
        return failed("gold-api.com did not return a JSON object.")
    if payload.get("symbol") not in (None, "XAU") or payload.get("currency") not in (None, "USD"):
        return failed(f"gold-api.com answered for {payload.get('symbol')}/{payload.get('currency')}, not XAU/USD.")
    price = payload.get("price")
    if isinstance(price, bool) or price is None:
        return failed("gold-api.com gave no price.")
    try:
        # A float only arrives when the caller parsed without parse_float=Decimal: its shortest repr is the JSON text.
        value = Decimal(repr(price)) if isinstance(price, float) else Decimal(str(price))
    except InvalidOperation:
        return failed(f"gold-api.com gave a price that is not a number: {str(price)[:40]!r}.")
    if not value.is_finite() or value <= 0:
        return failed(f"gold-api.com gave a price that is not positive: {price}.")
    ts, prob = parse_source_time(payload.get("updatedAt"), source="src_gold_api", field="updatedAt")
    flags = ("no_timezone",) if prob is not None and prob.code == "NO_TIMEZONE" else ()
    observed_at = ts or fetched_at
    return Observation(
        observation_id=new_id("obs", parse_utc(fetched_at)), asset=None, name="gold.world.spot.usd_oz", side="spot",
        value=dec_str(value, 4), unit="USD/oz", source_id="src_gold_api", source_tool="gold_api", source_ts=ts,
        observed_at=observed_at, fetched_at=fetched_at, available_at=fetched_at, flags=flags, fetch_id=fetch_id,
        mode=mode, extra={"updatedAtReadable": payload.get("updatedAtReadable"), "price_text": str(price)})


class GoldApiCollector:
    name = "gold_api"

    def __init__(self) -> None:
        self.pending_states: list[tuple[str, str, dict]] = []

    def collect(self, ctx: CollectContext) -> CollectResult:
        reg = ctx.registries
        feed = reg.feed(FEED_ID)
        if not feed_active(feed, reg):
            return CollectResult(fetch_logs=(refused_log(feed=feed or {"feed_id": FEED_ID, "source_id": "src_gold_api"},
                                                         url=None, collector=self.name, verdict=None, clock=ctx.clock,
                                                         registries=reg, outcome="source_inactive"),))
        url = feed["url"]
        until = backoff_until(ctx.store, FEED_ID, ctx.clock.now())
        if until is not None:
            return CollectResult(fetch_logs=(backoff_log(feed=feed, url=url, collector=self.name, until=until,
                                                         clock=ctx.clock, registries=reg),))
        verdict = ctx.robots.check(url, feed["source_id"])
        if not verdict.allowed:
            log = refused_log(feed=feed, url=url, collector=self.name, verdict=verdict, clock=ctx.clock, registries=reg)
            return CollectResult(fetch_logs=(log,), problems=(log.problem,) if log.problem else ())
        ctx.throttle.wait(urlsplit(url).hostname or "", float(feed["min_interval_seconds"]))
        started = ctx.clock.now()
        fetch_id = new_id("fch", started)
        resp = http.get(url, settings=ctx.settings, clock=ctx.clock, transport=ctx.transport,
                        expect=("application/json",), expect_prefix=b"{", source_id=feed["source_id"])
        if resp.problem is not None:
            ctx.robots.report_block(feed["source_id"], url, resp.status)   # 401/403: paused and alerted
        note_rate_limit(self.pending_states, feed, ctx.store, ctx.clock.now(), resp.status, resp.headers)
        problems: list[Problem] = []
        rows: tuple[Observation, ...] = ()
        outcome = http.outcome_of(resp)
        prob = resp.problem
        if resp.body is not None:
            try:
                payload = json.loads(resp.body, parse_float=Decimal)
            except (ValueError, UnicodeDecodeError):
                payload = None
            got = observation_from_gold_api(payload, fetch_id=fetch_id, fetched_at=resp.fetched_at,
                                            mode=run_mode(ctx.settings)) if payload is not None else problem(
                "SOURCE_FAILED", "gold-api.com did not return valid JSON.", source=feed["source_id"], reg=reg)
            if isinstance(got, Problem):
                outcome, prob = "bad_content", got
            else:
                rows = (got,)
        if prob is not None:
            problems.append(prob)
        self._measure_clock(resp, ctx)
        log = FetchLog(fetch_id=fetch_id, feed_id=FEED_ID, source_id=feed["source_id"], collector=self.name,
                       url=http.strip_secrets(url), started_at=to_utc_str(started), finished_at=resp.fetched_at,
                       outcome=outcome, http_status=resp.status, bytes=len(resp.body) if resp.body is not None else None,
                       content_sha256=bytes_hash(resp.body) if resp.body is not None else None, problem=prob)
        return CollectResult(observations=rows, fetch_logs=(log,), problems=tuple(problems))

    def _measure_clock(self, resp, ctx: CollectContext) -> None:
        """Our clock minus internet time from the Date header: stored, and the clock alert opened or cleared."""
        date = http.header(resp.headers or {}, "Date")
        if resp.status is None or not date:
            return
        try:
            offset = clock_offset_seconds(date, parse_utc(resp.fetched_at))
        except ValueError:
            return
        now = resp.fetched_at
        self.pending_states.append(("clock", "offset", {"offset_seconds": offset, "measured_at": now,
                                                        "source": "https Date header of api.gold-api.com"}))
        limit = ctx.settings.rules.clock_skew_alert_seconds
        current = ctx.store.state("alert", CLOCK_ALERT_KEY)
        is_open = bool(current and current.get("open"))
        if abs(offset) >= limit and not is_open:
            self.pending_states.append(("alert", CLOCK_ALERT_KEY, {
                "open": True, "opened_at": now, "cleared_at": None, "origin": "data.gold_api",
                "text": f"The VPS clock is {offset:+.0f} s off internet time (limit {limit} s). No new call is made "
                        f"until it is fixed."}))
        elif abs(offset) < limit and is_open:
            self.pending_states.append(("alert", CLOCK_ALERT_KEY, {
                "open": False, "opened_at": current.get("opened_at"), "cleared_at": now, "origin": "data.gold_api",
                "text": f"The VPS clock is back within {limit} s of internet time ({offset:+.0f} s)."}))
