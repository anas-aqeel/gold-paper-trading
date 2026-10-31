"""World spot from gold-api.com every 60 s, keyless (PHASE1 Price collectors: the second world source, so world spot
can be verified). The response's updatedAt is the source time; its HTTPS Date header measures our clock against
internet time (PHASE1 Data checks: 2 s or more off → alert and no new call).
"""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from goldpaper.contracts import dec_str, problem
from goldpaper.data import http
from goldpaper.data.checks import WORLD_SERIES, clock_offset_seconds
from goldpaper.data.collectors.base import CollectContext, fetch, refused
from goldpaper.data.writer import alert_state
from goldpaper.ids import new_id
from goldpaper.timeutil import parse_source_time, parse_utc
from goldpaper.types import CollectResult, Observation, Problem, RecordId, RunMode, UtcStr

FEED_ID = "feed_gold_api_xau"
CLOCK_ALERT_KEY = "clock_offset"


def observation_from_gold_api(payload: Mapping[str, Any], *, fetch_id: RecordId, fetched_at: UtcStr,
                              mode: RunMode = "live") -> Observation | Problem:
    """The JSON body ({'price', 'symbol', 'currency', 'updatedAt', ...}, parsed with parse_float=Decimal) as one world
    spot row, the price a 4-decimal string; no positive price, or not XAU/USD → a Problem."""
    def failed(msg: str) -> Problem:
        return problem("SOURCE_FAILED", f"gold-api.com {msg}", field="price", source="src_gold_api")

    if payload.get("symbol") not in (None, "XAU") or payload.get("currency") not in (None, "USD"):
        return failed(f"answered for {payload.get('symbol')}/{payload.get('currency')}, not XAU/USD.")
    price = payload.get("price")
    try:
        value = Decimal(repr(price) if isinstance(price, float) else str(price))
    except InvalidOperation:
        return failed(f"gave a price that is not a number: {str(price)[:40]!r}.")
    if not value.is_finite() or value <= 0:
        return failed(f"gave no positive price ({price}).")
    ts, prob = parse_source_time(payload.get("updatedAt"), source="src_gold_api", field="updatedAt")
    return Observation(
        observation_id=new_id("obs", parse_utc(fetched_at)), asset=None, name=WORLD_SERIES[0], side="spot",
        value=dec_str(value, 4), unit="USD/oz", source_id="src_gold_api", source_tool="gold_api", source_ts=ts,
        observed_at=ts or fetched_at, fetched_at=fetched_at, available_at=fetched_at, fetch_id=fetch_id, mode=mode,
        flags=("no_timezone",) if prob is not None and prob.code == "NO_TIMEZONE" else (),
        extra={"updatedAtReadable": payload.get("updatedAtReadable"), "price_text": str(price)})


class GoldApiCollector:
    name = "gold_api"

    def __init__(self) -> None:
        self.pending_states: list[tuple[str, str, dict]] = []

    def collect(self, ctx: CollectContext) -> CollectResult:
        feed = ctx.registries.feed(FEED_ID)
        if no := refused(ctx, feed, self.name, [(feed and feed["url"], "src_gold_api")]):
            return no
        f = fetch(self, ctx, feed, feed["url"], expect=("application/json",), prefix=b"{")
        got: Observation | Problem | None = None
        if f.resp.body is not None:
            try:
                payload = json.loads(f.resp.body, parse_float=Decimal)
            except (ValueError, UnicodeDecodeError):
                payload = None
            got = observation_from_gold_api(payload, fetch_id=f.fetch_id, fetched_at=f.resp.fetched_at,
                                            mode=ctx.settings.mode) if isinstance(payload, dict) else \
                problem("SOURCE_FAILED", "gold-api.com did not return a JSON object.", source="src_gold_api")
        self._measure_clock(f.resp, ctx)
        log = f.log(outcome="bad_content", problem=got) if isinstance(got, Problem) else f.log()
        return CollectResult(observations=(got,) if isinstance(got, Observation) else (), fetch_logs=(log,),
                             problems=(log.problem,) if log.problem else ())

    def _measure_clock(self, resp: Any, ctx: CollectContext) -> None:
        """Our clock minus internet time from the Date header: stored, and the clock alert opened or cleared."""
        try:
            offset = clock_offset_seconds(http.header(resp.headers, "Date"), parse_utc(resp.fetched_at))
        except ValueError:
            return
        at, limit = resp.fetched_at, ctx.settings.rules.clock_skew_alert_seconds
        self.pending_states.append(("clock", "offset", {"offset_seconds": offset, "measured_at": at,
                                                        "source": "https Date header of api.gold-api.com"}))
        text = f"The VPS clock is {offset:+.0f} s off internet time (limit {limit} s). No new call is made until it " \
               f"is fixed." if abs(offset) >= limit else \
               f"The VPS clock is back within {limit} s of internet time ({offset:+.0f} s)."
        if row := alert_state(ctx.store, CLOCK_ALERT_KEY, text, is_open=abs(offset) >= limit, at=at):
            self.pending_states.append(row)
