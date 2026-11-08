"""Voices as numbers, through the macro collector's guards: Kalshi's "above X" ladders (gold's daily close, the Fed's
decisions) and the LBMA forecast survey (each analyst's average, high and low for the year, and their means). A chance
is the middle of a two-sided quote at most 10 points wide; a body that does not parse stores nothing. Odds are stored
at every fetch; a survey row once per analyst and page date. VOICES tags the text feeds whose items only the voices
reader serves. Kitco's gold quote, a check on world spot and not a voice, is read the same way."""

from __future__ import annotations

import html
import json
import re
from datetime import datetime
from decimal import Decimal
from typing import Any, Mapping

from goldpaper.contracts import dec, dec_str
from goldpaper.data.collectors import macro, news, prices
from goldpaper.data.collectors.base import CollectContext, Fetch
from goldpaper.timeutil import UTC, parse_source_time, to_utc_str
from goldpaper.types import Observation

VOICES = "sentiment.voices"
MAX_SPREAD = Decimal("0.10")
ANALYST = re.compile(r'leading-tight text-16">([^<]+)</p>\s*<p class="text-11">([^<]*)</p>.*?Range</p>\s*'
                     r'<p class="font-medium text-22">\$([\d,.]+)\s*-\s*\$([\d,.]+)</p>.*?Average</p>\s*'
                     r'<p class="font-medium text-22">\$([\d,.]+)</p>', re.S)
Row = tuple[str, str, str | None, dict]     # side, value, source time, extra


def is_voice(feed: Mapping[str, Any]) -> bool:
    return VOICES in feed.get("categories", ()) or feed["kind"] in KINDS


def _price(bid: Any, ask: Any) -> Decimal | None:
    if bid is None or ask is None or not 0 <= dec(ask) - dec(bid) <= MAX_SPREAD or not 0 < dec(ask) <= 1:
        return None
    return (dec(bid) + dec(ask)) / 2


def _utc(text: str) -> str:
    when, why = parse_source_time(text)
    if when is None:
        raise ValueError(why.message)
    return when


def kalshi_rows(body: bytes, feed: Mapping[str, Any]) -> list[Row]:
    """The "above X" ladder of the series' nearest settlement."""
    priced = [(m, p) for m in json.loads(body, parse_float=Decimal)["markets"] if m.get("strike_type") == "greater"
              and (p := _price(m.get("yes_bid_dollars"), m.get("yes_ask_dollars"))) is not None]
    if not priced:
        raise ValueError("no open 'above' market has a price")
    settle = min(m["close_time"] for m, _ in priced)
    return [("above", dec_str(p, 4), None, {"market": m["ticker"], "strike": str(m["floor_strike"]),
                                            "settles_at": _utc(settle), "bid": m["yes_bid_dollars"],
                                            "ask": m["yes_ask_dollars"]})
            for m, p in priced if m["close_time"] == settle]


def _found(pattern: str, text: str, what: str) -> re.Match:
    if m := re.search(pattern, text, re.S):
        return m
    raise ValueError(f"the page has no {what}")


def lbma_rows(body: bytes, feed: Mapping[str, Any]) -> list[Row]:
    """Each gold analyst's average, high and low, and their means (the consensus), at the page's date."""
    page = body.decode("utf-8")
    gold = _found(r"x-show=\"selectedPanel == 'gold'\"(.*?)x-show=\"selectedPanel == 'silver'\"", page,
                  "gold forecasts")[1]
    year = _found(r"forecast-survey-(\d{4})/", page, "survey year")[1]
    when = _utc(_found(r'"dateModified":"([^"]+)"', page, "date")[1])
    analysts = [(html.unescape(n).strip(), html.unescape(f).strip(), *(dec(v.replace(",", "")) for v in (lo, hi, av)))
                for n, f, lo, hi, av in ANALYST.findall(gold)]
    if not analysts:
        raise ValueError("the page lists no gold analyst")
    mean = ("LBMA consensus", f"mean of {len(analysts)} analysts",
            *(sum(a[i] for a in analysts) / len(analysts) for i in (2, 3, 4)))
    return [(side, dec_str(v, 2), when, {"analyst": name, "firm": firm, "year": year})
            for name, firm, low, high, avg in [*analysts, mean] for side, v in (("average", avg), ("high", high),
                                                                                ("low", low))]


def kitco_rows(body: bytes, feed: Mapping[str, Any]) -> list[Row]:
    """Kitco's gold quote on its price page (the page's Next.js data): the middle of bid and ask at its epoch timestamp
    (its originalTime is New York's time marked Z, never used)."""
    gold = news.next_query(news.next_data(body)["props"], ["USD", "allMetalsQuote"])["gold"]
    q = gold["results"][0]
    bid, ask = dec(q["bid"]), dec(q["ask"])
    if (gold["symbol"], gold["currency"], q["unit"]) != ("AU", "USD", "OUNCE") or not 0 < bid <= ask:
        raise ValueError(f"not a gold quote in dollars an ounce with a bid and an ask: {str(q)[:120]}")
    return [("spot", dec_str((bid + ask) / 2, 4), to_utc_str(datetime.fromtimestamp(int(q["timestamp"]), UTC)),
             {"bid": str(bid), "ask": str(ask)})]


KINDS = {"kalshi_json": (("application/json",), b"{"), "lbma_html": (("text/html",), b"<")}
PARSERS = {"kalshi_json": kalshi_rows, "lbma_html": lbma_rows, "kitco_spot": kitco_rows}


class VoicesCollector(macro.MacroCollector):
    name, kinds = "voices", KINDS

    def _rows(self, f: Fetch, ctx: CollectContext) -> tuple[list[Observation], list]:
        name, at = f.feed["metric"], f.resp.fetched_at
        return [prices._obs(name, side, value, ctx.registries.metric(name)["unit"], f.feed["source_id"],
                            tool=f.feed["kind"], source_ts=ts, fetched_at=at, fetch_id=f.fetch_id,
                            raw={"value": value, **extra}, mode=ctx.settings.mode, flags=[], extra=extra)
                for side, value, ts, extra in PARSERS[f.feed["kind"]](f.resp.body or b"", f.feed)], []

    def _new(self, ctx: CollectContext, rows: list[Observation]) -> list[Observation]:
        """Odds (no source time) are new at every fetch; a dated row is skipped when stored before."""
        def key(o: Observation) -> tuple:
            return o.name, o.side, o.observed_at, o.extra.get("analyst")
        seen = {key(o) for name in {r.name for r in rows if r.source_ts} for o in ctx.store.select(
            Observation, "observation", [("name = ?", name), ("mode = ?", ctx.settings.mode)], "observed_at")}
        return [o for o in rows if key(o) not in seen]


class KitcoSpotCollector(VoicesCollector):
    """Kitco's gold quote, its own series beside world spot (it never sets world spot); not a voice (is_voice)."""
    name, kinds = "kitco_spot", {"kitco_spot": (("text/html",), b"<")}
