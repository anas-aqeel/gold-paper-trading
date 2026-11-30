"""cli backfill, run once: world gold history (gold-api daily averages when its key is set, and NBP's daily gold price
from 2013 in dollars at NBP's own dollar rate, dated the business day before: the market it prices), world silver
(gold-api's, the dashboard's only) and the interbank dollar (APP's archive of SBP closes, then the Bundesbank's
twice-monthly rate for older days), as live observations marked extra.backfill; `backfill app-gold`: the sarafa
association's 24-karat rate a tola from APP's whole archive of daily gold-rate posts (extra.backfill "app_archive").
Fetches go through the collectors' guards and stop at the first failure; a row is stored only before its series'
first collected row and once per Karachi day (the first source to give that day wins), so a re-run adds only what is
new."""

from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Mapping
from urllib.parse import quote, urlencode

from goldpaper.contracts import dec, dec_str, problem
from goldpaper.data import http
from goldpaper.data.checks import ASSET, WORLD_SERIES
from goldpaper.data.dedupe import normalise_text
from goldpaper.units import GRAMS
from goldpaper.data.collectors import news, prices
from goldpaper.data.collectors.base import CollectContext, Fetch, fetch, refused
from goldpaper.data.collectors.prices import INTERBANK
from goldpaper.timeutil import karachi_date, to_utc_str
from goldpaper.types import CollectResult, Observation, Problem, RunMode

GOLD_API, APP, APP_GOLD = "feed_gold_api_history", "feed_app_interbank", "feed_app_gold_history"
GOLD_API_XAG = "feed_gold_api_xag_history"
NBP, BUNDESBANK = "feed_nbp_gold", "feed_bundesbank_usdpkr"
DAYS = 365
GOLD_API_CALLS = 3              # the year in three /history calls (its free tier allows 10 an hour)
APP_MAX_PAGES = {"app_interbank": 10, "app_gold": 40}   # 100 posts a page; the gold archive is ~1,200 posts (2026)
ASSOCIATION, NO_10G = "gold.pk.association.tola_24k", "10-gram price not read"
_NUM = r"(\d{1,3}(?:,\s?\d{2,3})+(?!\d)|\d{4,})"   # 'Rs 87, 200' and 'Rs 4,54,336' too
LEVEL = re.compile(r"(?:sold|selling for|traded|settled?|settling|stood|standing|stands|steady|reach(?:ed|ing)?|"
                   r"unchanged|recorded|closed?|(?<!last )(?<!previous )closing|"
                   r"(?<!compared )(?<!against )(?<!from )to)\s+(?:at\s+)?"
                   r"(?:(?:Rs|PKR)\.?\s*)*" + _NUM, re.I)    # a price, not its change or the day before's
TITLED = re.compile(r"\b(?:to|at)\s+(?:Rs|PKR)\.?\s*" + _NUM, re.I)   # 'Gold rates up by Rs 400 to Rs 217,200'
KARAT = re.compile(r"\b(2[0-4]|18)[\s-]*(?:karats?|carats?|k)\b", re.I)
GRAMS_10 = re.compile(r"\b(per\s+)?(?:10|ten)[\s-]*g(?:rams?)?\b", re.I)
OTHER = re.compile(r"\b(?:2[0-3]|18)[\s-]*(?:karats?|carats?|k)\b|\bsilver\b|\binternational\b|\bglobal", re.I)
SENTENCE = re.compile(r"(?<=[\w%)])\.\s+(?=[A-Z])")    # 'Rs. 238,683' is no sentence end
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


def app_gold_rate(title: str, text: str | None) -> tuple[Decimal | None, Decimal | None, str | None]:
    """An APP gold-rate post's 24-karat price a tola and its 10-gram price (None when not given or more than 0.05% off
    the tola price's), or why it is skipped: not a gold-rate post, no 24-karat tola rate (silver, 22 karat or 10 grams
    only), no level (a change only), or two rates (in the text, the title's against the text's, or a 10-gram price
    more than 1% off: a mistyped tola price). The tola rate is the one price before the first 10-gram sentence, each
    sentence cut at 22 karat, silver or the world price; a karat-less tola price counts as 24 when the post names no
    other karat. A second market's later in the post is not it."""
    def levels(t: str, pattern: re.Pattern = LEVEL) -> list[Decimal]:
        return [v for m in pattern.finditer(t) if (v := dec(re.sub(r"[,\s]", "", m[1]))) >= 10000]
    text, head, tail = normalise_text(text), [], ""
    for s in SENTENCE.split(text):
        s = s[:m.start()] if (m := OTHER.search(s)) else s
        if g := GRAMS_10.search(s):     # 'per 10g': its price is before it
            head.append("" if g[1] else s[:g.start()])
            tail = s if g[1] else s[g.start():]
            break
        head.append(s)
    head_text = " ".join(head)
    if not (re.search(r"\bgold\b", title, re.I) and re.search(r"\b(?:price|rate)s?\b", head_text, re.I)):
        return None, None, "not a gold-rate post"
    if "tola" not in (head_text + title).lower() or not (
            "24" in {m[1] for m in KARAT.finditer(head_text)} or not {m[1] for m in KARAT.finditer(text)} - {"24"}):
        return None, None, "no 24-karat tola rate"
    if len(found := set(levels(head_text))) != 1 or (titled := levels(title, TITLED)) and found != set(titled):
        return None, None, "two rates" if found else "no level"
    (tola,) = found
    gram = next(iter(levels(tail)), None)
    off = gram and abs(gram / (tola * 10 / GRAMS["tola"]) - 1)
    if off and off > Decimal("0.01"):      # 'sold at Rs.182,700' beside 10 grams at Rs.242,370 (23 Nov 2024)
        return None, None, "two rates"
    return tola, gram if gram and off <= Decimal("0.0005") else None, None


def app_gold_days(posts: list[news.RawItem], *, fetch_id: str, fetched_at: str, mode: RunMode,
                  skipped: Counter) -> list[Observation]:
    """Each rate post as a row (its time, the post's own), the sarafa association's 24-karat rate a tola; `skipped`
    counts the rest by why."""
    rows = []
    for p in sorted(posts, key=lambda p: p.published_at or ""):
        tola, gram, why = app_gold_rate(p.title, p.text)
        if why or not p.published_at:
            skipped[why or "no time"] += 1
            continue
        skipped[NO_10G] += gram is None
        rows.append(prices._obs(ASSOCIATION, "level", str(tola), "PKR/tola", "src_app", tool="app_gold",
                                source_ts=p.published_at, fetched_at=fetched_at, fetch_id=fetch_id,
                                raw={"post": p.fixed_id, "tola": str(tola), "per_10g": gram and str(gram)}, mode=mode,
                                flags=[], extra={"backfill": "app_archive", "post": p.fixed_id, "url": p.url,
                                                 "per_10g": gram and str(gram)}, asset=ASSET))
    return rows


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
        self.skipped: Counter = Counter()      # APP's gold posts not stored, by why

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
            if (most := APP_MAX_PAGES.get(feed["kind"])) and len(logs) == 1:
                total = (http.header(f.resp.headers, "X-WP-TotalPages") or "").strip()
                pages = int(total) if total.isdigit() else 1
                urls += [f"{f.url}&page={n}" for n in range(2, min(pages, most) + 1)]
                problems += [problem("TRUNCATED", f"APP has {pages} pages of these posts; the first {most} were read.",
                                     source="src_app")] if pages > most else []
        if feed["kind"] == "app_gold":
            grams = self.skipped.pop(NO_10G, 0)
            problems.append(problem("UNKNOWN_VALUE", "APP posts not stored as a rate: " + (", ".join(
                f"{n} {why}" for why, n in self.skipped.most_common()) or "none") + f"; {grams} stored without its "
                "10-gram price.", source="src_app"))
        return CollectResult(observations=tuple(_new(ctx, rows)), fetch_logs=tuple(logs), problems=tuple(problems))

    def _rows(self, f: Fetch, mode: RunMode) -> tuple[list[Observation], list[Problem]]:
        body, at, kind = f.resp.body or b"", f.resp.fetched_at, f.feed["kind"]
        if kind in APP_MAX_PAGES:
            posts, found = news.parse_wp_rest(body, f.feed)
            if fatal := next((p for p in found if p.field == "body"), None):
                raise ValueError(fatal.message)
            if kind == "app_gold":
                return app_gold_days(posts, fetch_id=f.fetch_id, fetched_at=at, mode=mode, skipped=self.skipped), []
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
        name, side, unit = (INTERBANK, "level", "PKR/USD") if kind == "bundesbank_csv" else (
            f.feed.get("metric", WORLD_SERIES[0]), "spot", "USD/oz")
        return [prices._obs(name, side, v, unit, f.feed["source_id"], tool=kind, source_ts=f"{d}T07:00:00Z",
                            fetched_at=at, fetch_id=f.fetch_id, raw={"day": d, "value": v}, mode=mode, flags=[],
                            extra={"backfill": "daily"}) for d, v in days], []


def _urls(feed: Mapping[str, Any], now: datetime) -> list[str]:
    """gold-api's year in GOLD_API_CALLS windows; APP's first page of interbank posts of the last DAYS, of gold
    posts of all time (oldest first); NBP's gold prices and dollar rates a calendar year at a time; the Bundesbank's
    series from HISTORY_FROM."""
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
    if feed["kind"] == "app_gold":
        return [url(feed["params"])]
    return [url(feed["params"] | {"after": to_utc_str(start)})]


def _new(ctx: CollectContext, rows: list[Observation]) -> list[Observation]:
    """One row a Karachi day (the last), before the series' first collected row, on a day no row is stored for."""
    if not rows:
        return []
    stored = ctx.store.select(Observation, "observation", [("name = ?", rows[0].name), ("side = ?", rows[0].side),
                                                           ("mode = ?", ctx.settings.mode)], "observed_at")
    first = next((o.observed_at for o in stored if not o.extra.get("backfill")), None)
    seen = {karachi_date(o.observed_at) for o in stored}
    out = {karachi_date(o.observed_at): o for o in sorted(rows, key=lambda o: o.observed_at)}
    return [o for k, o in sorted(out.items()) if k not in seen and (first is None or o.observed_at < first)]


def collectors(gold_api_key: str | None) -> list[Backfill]:
    """World gold and silver from gold-api with your key, then NBP's gold from 2013; the interbank dollar from APP,
    then the Bundesbank."""
    return [Backfill(f, gold_api_key) for f in (GOLD_API, GOLD_API_XAG) if gold_api_key] + [
        Backfill(NBP), Backfill(APP), Backfill(BUNDESBANK)]
