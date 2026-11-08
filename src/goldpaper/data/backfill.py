"""cli backfill, run once: world gold history (gold-api daily averages when its key is set, and NBP's daily gold price
from 2013 in dollars at NBP's own dollar rate, dated the business day before: the market it prices) and the interbank
dollar (APP's archive of SBP closes, then the Bundesbank's twice-monthly rate for older days), as live observations
marked extra.backfill. Fetches go through the
collectors' guards and stop at the first failure; a row is stored only before its series' first collected row and
once per Karachi day (the first source to give that day wins), so a re-run adds only what is new."""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Mapping
from urllib.parse import quote, urlencode

from goldpaper.contracts import dec, dec_str, problem
from goldpaper.data import http
from goldpaper.data.checks import WORLD_SERIES
from goldpaper.units import GRAMS
from goldpaper.data.collectors import news, prices
from goldpaper.data.collectors.base import CollectContext, Fetch, fetch, refused
from goldpaper.data.collectors.prices import INTERBANK
from goldpaper.timeutil import karachi_date, to_utc_str
from goldpaper.types import CollectResult, Observation, Problem, RunMode

GOLD_API, APP = "feed_gold_api_history", "feed_app_interbank"
NBP, BUNDESBANK = "feed_nbp_gold", "feed_bundesbank_usdpkr"
DAYS = 365
GOLD_API_CALLS = 3              # the year in three /history calls (its free tier allows 10 an hour)
APP_MAX_PAGES = 10
HISTORY_FROM = date(2013, 1, 2)   # NBP's gold prices begin here; one NBP query covers at most 367 days
BBK_CSV = ("application/vnd.bbk.data+csv", "text/csv")


def nbp_days(body: bytes) -> dict[str, Decimal]:
    """{YYYY-MM-DD: value} from NBP's gold prices (PLN a gram) or its table A rates of one currency (PLN a unit)."""
    doc = json.loads(body, parse_float=Decimal)
    rows = doc["rates"] if isinstance(doc, dict) else doc
    return {str(date.fromisoformat(r.get("data") or r["effectiveDate"])): dec(r.get("cena") or r["mid"]) for r in rows}


def bundesbank_days(body: bytes) -> list[tuple[str, str]]:
    """(YYYY-MM-DD, rupees a dollar) from the Bundesbank's CSV; a day without a value ('.') is left out."""
    return [(r[0], dec_str(dec(r[1]), 4)) for r in csv.reader(io.StringIO(body.decode("utf-8-sig")))
            if len(r) > 1 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", r[0]) and r[1] != "."]


def gold_api_days(body: bytes) -> list[tuple[str, str]]:
    """(YYYY-MM-DD, $ an ounce) from gold-api's /history daily averages."""
    rows = json.loads(body, parse_float=Decimal)
    if not isinstance(rows, list):
        raise ValueError("the answer is not a list of days")
    return [(str(r["day"])[:10], dec_str(r["avg_price"], 4)) for r in rows if isinstance(r, Mapping)
            and re.match(r"\d{4}-\d{2}-\d{2}", str(r.get("day"))) and isinstance(r.get("avg_price"), (Decimal, int))
            and r["avg_price"] > 0]


class Backfill:
    """One backfill feed through the collectors' guards (active, paused, host spacing, 401/403 pause, 429 back-off)."""
    name = "backfill"

    def __init__(self, feed_id: str, key: str | None = None):
        self.feed_id, self.key = feed_id, key
        self.pending_states: list[tuple[str, str, dict]] = []
        self.gold: dict[str, Decimal] = {}     # NBP: gold prices and dollar rates not yet paired (the last day waits
        self.usd: dict[str, Decimal] = {}      # for the next year's first price)

    def collect(self, ctx: CollectContext) -> CollectResult:
        feed = ctx.registries.feed(self.feed_id)
        if no := refused(ctx, feed, self.name, [(feed and feed["url"], feed and feed["source_id"])]):
            return no
        if self.key:   # gold-api's key travels in a header: never in a URL, a log or a row
            send = ctx.transport
            ctx = replace(ctx, transport=lambda url, headers, timeout: send(url, {**headers, "x-api-key": self.key},
                                                                            timeout))
        csv_, urls, rows, logs, problems = feed["kind"] == "bundesbank_csv", _urls(feed, ctx.clock.now()), [], [], []
        while urls:
            url = urls.pop(0)
            f = fetch(self, ctx, feed, url, expect=BBK_CSV if csv_ else ("application/json",),
                      prefix=b'"' if csv_ else b"{" if "/exchangerates/" in url else b"[")
            bad = f.resp.problem
            if bad is None:
                try:
                    got, found = self._rows(f, ctx.settings.mode)
                    rows, problems = rows + got, problems + found
                except Exception as e:  # noqa: BLE001 - a layout we cannot read stores nothing
                    bad = problem("SOURCE_FAILED", f"{f.url} could not be read ({type(e).__name__}: {str(e)[:200]}); "
                                  "nothing was stored from it.", source=feed["source_id"])
            logs.append(f.log(outcome="bad_content", problem=bad) if bad and not f.resp.problem else f.log())
            if bad:
                problems.append(bad)
                break
            if feed["kind"] == "app_interbank" and len(logs) == 1:
                total = (http.header(f.resp.headers, "X-WP-TotalPages") or "").strip()
                pages = int(total) if total.isdigit() else 1
                urls += [f"{f.url}&page={n}" for n in range(2, min(pages, APP_MAX_PAGES) + 1)]
                problems += [problem("TRUNCATED", f"APP has {pages} pages of interbank posts; the newest "
                                     f"{APP_MAX_PAGES} were read.", source="src_app")] if pages > APP_MAX_PAGES else []
        return CollectResult(observations=tuple(_new(ctx, rows)), fetch_logs=tuple(logs), problems=tuple(problems))

    def _rows(self, f: Fetch, mode: RunMode) -> tuple[list[Observation], list[Problem]]:
        body, at, kind = f.resp.body or b"", f.resp.fetched_at, f.feed["kind"]
        if kind == "app_interbank":
            posts, found = news.parse_wp_rest(body, f.feed)
            if fatal := next((p for p in found if p.field == "body"), None):
                raise ValueError(fatal.message)
            return prices.observations_from_app_interbank(posts, fetch_id=f.fetch_id, fetched_at=at, mode=mode,
                                                          extra={"backfill": "daily"})
        if kind == "nbp" and "/cenyzlota/" in f.url:
            self.gold |= nbp_days(body)
            return [], []
        if kind == "nbp":    # day d's price is business day p's market: PLN a gram (d) × grams an ounce ÷ PLN a dollar (p)
            self.usd |= nbp_days(body)
            ds = sorted(self.gold)
            days = [(p, dec_str(self.gold[d] * GRAMS["troy_ounce"] / self.usd[p], 4)) for p, d in zip(ds, ds[1:])
                    if p in self.usd]
            self.gold = {d: self.gold[d] for d in ds[-1:]}
            self.usd = {d: self.usd[d] for d in ds[-1:] if d in self.usd}
        else:
            days = bundesbank_days(body) if kind == "bundesbank_csv" else gold_api_days(body)
        name, side, unit = (INTERBANK, "level", "PKR/USD") if kind == "bundesbank_csv" else (*WORLD_SERIES, "USD/oz")
        return [prices._obs(name, side, v, unit, f.feed["source_id"], tool=kind, source_ts=f"{d}T07:00:00Z",
                            fetched_at=at, fetch_id=f.fetch_id, raw={"day": d, "value": v}, mode=mode, flags=[],
                            extra={"backfill": "daily"}) for d, v in days], []


def _urls(feed: Mapping[str, Any], now: datetime) -> list[str]:
    """gold-api's year in GOLD_API_CALLS windows; APP's first page of the last DAYS; NBP's gold prices and dollar
    rates a calendar year at a time; the Bundesbank's series from HISTORY_FROM."""
    def url(params: Mapping[str, Any], path: str = "") -> str:
        return feed["url"] + path + "?" + urlencode(params, quote_via=quote)
    start, step = now - timedelta(days=DAYS), timedelta(days=-(-DAYS // GOLD_API_CALLS))
    if feed["kind"] == "gold_api_history":
        return [url(feed["params"] | {"startTimestamp": int((start + i * step).timestamp()),
                                      "endTimestamp": int(min(start + (i + 1) * step, now).timestamp())})
                for i in range(GOLD_API_CALLS)]
    if feed["kind"] == "nbp":
        spans = [(max(HISTORY_FROM, date(y, 1, 1)), min(date(y, 12, 31), now.date()))
                 for y in range(HISTORY_FROM.year, now.year + 1)]
        return [url(feed["params"], p.format(a=a, b=b)) for a, b in spans
                for p in ("cenyzlota/{a}/{b}/", "exchangerates/rates/a/usd/{a}/{b}/")]
    if feed["kind"] == "bundesbank_csv":
        return [url(feed["params"] | {"startPeriod": HISTORY_FROM.isoformat()})]
    return [url(feed["params"] | {"after": to_utc_str(start)})]


def _new(ctx: CollectContext, rows: list[Observation]) -> list[Observation]:
    """One row a Karachi day (the last), before the series' first collected row, on a day no row is stored for."""
    if not rows:
        return []
    stored = ctx.store.select(Observation, "observation", [("name = ?", rows[0].name), ("side = ?", rows[0].side),
                                                           ("mode = ?", ctx.settings.mode)], "observed_at")
    first = next((o.observed_at for o in stored if not o.extra.get("backfill")), None)
    seen = {karachi_date(o.observed_at) for o in stored}
    out = {karachi_date(o.observed_at): o for o in rows}
    return [o for k, o in sorted(out.items()) if k not in seen and (first is None or o.observed_at < first)]


def collectors(gold_api_key: str | None) -> list[Backfill]:
    """World gold from gold-api with your key, then NBP's from 2013; the interbank dollar from APP, then the
    Bundesbank."""
    return [Backfill(GOLD_API, gold_api_key)] * bool(gold_api_key) + [Backfill(NBP), Backfill(APP),
                                                                      Backfill(BUNDESBANK)]
