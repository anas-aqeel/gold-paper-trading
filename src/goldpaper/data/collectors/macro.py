"""Macro collectors: US Treasury yields (the par and real yield curve CSVs), the dollar index computed from ECB
reference rates with the DXY formula, APP's daily interbank dollar post (the backfill's parser) and CFTC managed-money
positions in COMEX gold (weekly). A body that does not parse stores nothing; a series' day already stored is skipped. A
source's date is stamped at noon Karachi time (07:00 UTC), as the backfill does."""

from __future__ import annotations

import csv
import io
import json
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Mapping
from urllib.parse import quote, urlencode

from goldpaper.contracts import dec, dec_str, problem
from goldpaper.data import http
from goldpaper.data.collectors import news, prices
from goldpaper.data.collectors.base import CollectContext, Fetch, fetch, refused
from goldpaper.timeutil import karachi_date, to_utc_str
from goldpaper.types import CollectResult, Observation

DXY, COT = "fx.usd_index.ecb", "positioning.comex_gold.managed_money"
DXY_BASE = Decimal("50.14348112")
DXY_WEIGHTS = {"JPY": Decimal("0.136"), "GBP": Decimal("0.119"), "CAD": Decimal("0.091"), "SEK": Decimal("0.042"),
               "CHF": Decimal("0.036")}     # on USD/x; EUR/USD weighs -0.576 (GBP's -0.119 is on GBP/USD)
COMEX_GOLD = ("088691", "GOLD - COMMODITY EXCHANGE INC.")
ECB_CUBE = "{http://www.ecb.int/vocabulary/2002-08-01/eurofxref}Cube"
KINDS = {"treasury_csv": (("text/csv",), b"Date"), "ecb_xml": (("text/xml", "application/xml"), b"<"),
         "cftc_json": (("application/json",), b"["), "app_interbank": (("application/json",), b"[")}
APP_DAYS = 7                # APP's posts of the last week: a long weekend or Eid holidays never leave a gap


def dollar_index(rates: Mapping[str, Decimal]) -> Decimal:
    """The DXY formula on ECB rates (units of each currency per euro): 50.14348112 × EURUSD^-0.576 × USDJPY^0.136 ×
    GBPUSD^-0.119 × USDCAD^0.091 × USDSEK^0.042 × USDCHF^0.036."""
    usd, out = rates["USD"], DXY_BASE * rates["USD"] ** Decimal("-0.576")
    for currency, weight in DXY_WEIGHTS.items():
        out *= (rates[currency] / usd) ** weight
    return out


def treasury_rows(body: bytes, feed: Mapping[str, Any]) -> list[tuple[str, str, str, str, dict]]:
    """(series, side, day, percent, extra) for each of the feed's columns; an empty cell is skipped."""
    rows = csv.DictReader(io.StringIO(body.decode("utf-8-sig")))
    if missing := sorted({"Date", *feed["series"]} - set(rows.fieldnames or ())):
        raise ValueError(f"the CSV has no column {missing[0]!r}")
    return [(name, "level", datetime.strptime(r["Date"], "%m/%d/%Y").date().isoformat(), dec_str(dec(r[col]), 2), {})
            for r in rows for col, name in feed["series"].items() if (r[col] or "").strip()]


def ecb_rows(body: bytes, feed: Mapping[str, Any]) -> list[tuple[str, str, str, str, dict]]:
    """The dollar index of each day in the ECB file, with the six rates behind it."""
    if b"<!DOCTYPE" in body or b"<!ENTITY" in body:
        raise ValueError("the file declares a DOCTYPE or ENTITY")
    out = []
    for day in (c for c in ET.fromstring(body).iter(ECB_CUBE) if c.get("time")):
        rates = {c.get("currency"): dec(c.get("rate")) for c in day if c.get("currency") in (*DXY_WEIGHTS, "USD")}
        out.append((DXY, "level", date.fromisoformat(day.get("time")).isoformat(), dec_str(dollar_index(rates), 4),
                    {"ecb_rates": {k: str(v) for k, v in sorted(rates.items())}}))
    if not out:
        raise ValueError("the file holds no dated rates")
    return out


def cftc_rows(body: bytes, feed: Mapping[str, Any]) -> list[tuple[str, str, str, str, dict]]:
    """COMEX gold's managed-money longs and shorts at each report date (Tuesday's positions)."""
    out = []
    for r in json.loads(body):
        if (r["cftc_contract_market_code"], r["market_and_exchange_names"]) != COMEX_GOLD:
            raise ValueError(f"a row is for {str(r['market_and_exchange_names'])[:60]!r}, not COMEX gold")
        day = date.fromisoformat(r["report_date_as_yyyy_mm_dd"][:10]).isoformat()
        out += [(COT, side, day, dec_str(dec(r[f"m_money_positions_{side}_all"]), 0), {}) for side in ("long", "short")]
    return out


PARSERS = {"treasury_csv": treasury_rows, "ecb_xml": ecb_rows, "cftc_json": cftc_rows}


def feed_url(feed: Mapping[str, Any], now: datetime) -> str:
    """Treasury's CSV is the year's as of a week ago: a new year's file is empty until its first trading day's close,
    so December's file is read until the 8th of January (a feed's year_lag_days changes the week). APP's answer holds
    the last week's posts."""
    year = str((now - timedelta(days=int(feed.get("year_lag_days", 7)))).year)
    params = {k: v.replace("{year}", year) for k, v in feed["params"].items()}
    if feed["kind"] == "app_interbank":
        params["after"] = to_utc_str(now - timedelta(days=APP_DAYS))
    return feed["url"].replace("{year}", year) + ("?" + urlencode(params, quote_via=quote) if params else "")


class MacroCollector:
    """One macro feed through the collectors' guards; a conditional GET where the source sends validators."""
    name, kinds = "macro", KINDS

    def __init__(self, feed_id: str):
        self.feed_id = feed_id
        self.pending_states: list[tuple[str, str, dict]] = []

    def collect(self, ctx: CollectContext) -> CollectResult:
        feed = ctx.registries.feed(self.feed_id)
        url = feed and feed_url(feed, ctx.clock.now())
        if no := refused(ctx, feed, self.name, [(url, feed and feed["source_id"])]):
            return no
        last = ctx.store.last_good_fetch(self.feed_id)
        cond = http.Conditional(last.etag, last.last_modified) if last else None
        f = fetch(self, ctx, feed, url, expect=self.kinds[feed["kind"]][0], prefix=self.kinds[feed["kind"]][1],
                  conditional=cond)
        rows, problems, bad = [], [], f.resp.problem
        if f.resp.body is not None:
            try:
                rows, problems = self._rows(f, ctx)
            except Exception as e:  # noqa: BLE001 - a body we cannot read stores nothing
                bad = problem("SOURCE_FAILED", f"{f.url} could not be read ({type(e).__name__}: {str(e)[:200]}); "
                              "nothing was stored from it.", source=feed["source_id"])
        old = cond if f.resp.not_modified and cond else http.Conditional()
        log = f.log(outcome="bad_content" if bad and not f.resp.problem else http.outcome_of(f.resp), problem=bad,
                    etag=http.header(f.resp.headers, "ETag") or old.etag,
                    last_modified=http.header(f.resp.headers, "Last-Modified") or old.last_modified)
        return CollectResult(observations=tuple(self._new(ctx, rows)), fetch_logs=(log,),
                             problems=tuple([bad] if bad else problems))

    def _rows(self, f: Fetch, ctx: CollectContext) -> tuple[list[Observation], list]:
        feed, body, at, mode = f.feed, f.resp.body or b"", f.resp.fetched_at, ctx.settings.mode
        if feed["kind"] == "app_interbank":
            posts, found = news.parse_wp_rest(body, feed)
            if fatal := next((p for p in found if p.field == "body"), None):
                raise ValueError(fatal.message)
            return prices.observations_from_app_interbank(posts, fetch_id=f.fetch_id, fetched_at=at, mode=mode)
        return [prices._obs(name, side, value, ctx.registries.metric(name)["unit"], feed["source_id"],
                            tool=feed["kind"], source_ts=f"{day}T07:00:00Z", fetched_at=at, fetch_id=f.fetch_id,
                            raw={"day": day, "value": value, **extra}, mode=mode, flags=[], extra=extra)
                for name, side, day, value, extra in PARSERS[feed["kind"]](body, feed)], []

    def _new(self, ctx: CollectContext, rows: list[Observation]) -> list[Observation]:
        """The rows of a series, side and Karachi day not stored before (a source's later revision is not taken)."""
        seen = {(o.name, o.side, karachi_date(o.observed_at)) for name in {r.name for r in rows} for o in
                ctx.store.select(Observation, "observation", [("name = ?", name), ("mode = ?", ctx.settings.mode)],
                                 "observed_at")}
        return [o for o in rows if (o.name, o.side, karachi_date(o.observed_at)) not in seen]
