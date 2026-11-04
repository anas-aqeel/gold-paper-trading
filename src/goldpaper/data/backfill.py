"""cli backfill, run once: world gold history (gold-api daily averages when its key is set, else the World Bank's
monthly averages) and APP's archive of SBP interbank dollar closes, as live observations marked extra.backfill
('daily' or 'monthly'). Fetches go through the collectors' guards and stop at the first failure; a row is stored only
before its series' first collected row and once per source and Karachi day, so a re-run adds only what is new."""

from __future__ import annotations

import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Mapping
from urllib.parse import quote, urlencode

from goldpaper.contracts import dec_str, problem
from goldpaper.data import http
from goldpaper.data.checks import WORLD_SERIES
from goldpaper.data.collectors import news, prices
from goldpaper.data.collectors.base import CollectContext, Fetch, fetch, refused
from goldpaper.timeutil import karachi_date, to_utc_str
from goldpaper.types import CollectResult, Observation, Problem, RunMode

WORLD_BANK, GOLD_API, APP = "feed_world_bank_gold_monthly", "feed_gold_api_history", "feed_app_interbank"
DAYS = 365
WORLD_BANK_MONTHS = 60          # five years of monthly averages: enough windows for a months base rate
GOLD_API_CALLS = 3              # the year in three /history calls (its free tier allows 10 an hour)
APP_MAX_PAGES = 10
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
XLSX_MAX_BYTES = 50_000_000     # unpacked
_M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def pink_sheet_gold(body: bytes) -> list[tuple[str, str]]:
    """(YYYY-MM, $ an ounce) from the Pink Sheet's 'Monthly Prices' sheet, column 'Gold' in ($/troy oz), oldest first;
    an error when the workbook is not laid out that way."""
    book = zipfile.ZipFile(io.BytesIO(body))
    if sum(i.file_size for i in book.infolist()) > XLSX_MAX_BYTES:
        raise ValueError("the workbook unpacks to more than 50 MB")

    def xml(name: str) -> ET.Element:
        data = book.read(name)
        if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
            raise ValueError(f"{name} declares a DOCTYPE or ENTITY")
        return ET.fromstring(data)
    words = ["".join(t.text or "" for t in si.iter(_M + "t")) for si in xml("xl/sharedStrings.xml")]
    rid = next(s.get(_R + "id") for s in xml("xl/workbook.xml").iter(_M + "sheet") if s.get("name") == "Monthly Prices")
    sheet = next(r.get("Target") for r in xml("xl/_rels/workbook.xml.rels") if r.get("Id") == rid)
    rows = [{re.sub(r"\d", "", c.get("r", "")): words[int(v.text)] if c.get("t") == "s" else v.text
             for c in row.iter(_M + "c") if (v := c.find(_M + "v")) is not None and v.text}
            for row in xml("xl/" + sheet).iter(_M + "row")]
    head = next(i for i, r in enumerate(rows) if "Gold" in r.values())
    col = next(k for k, v in rows[head].items() if v == "Gold")
    if rows[head + 1].get(col) != "($/troy oz)":
        raise ValueError("the Gold column is not in $/troy oz")
    return [(f"{m[1]}-{m[2]}", dec_str(Decimal(r[col]), 2)) for r in rows[head + 2:]
            if (m := re.fullmatch(r"(\d{4})M(\d{2})", r.get("A", "")))
            and re.fullmatch(r"[0-9.]+(E-?\d+)?", r.get(col, ""))]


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

    def collect(self, ctx: CollectContext) -> CollectResult:
        feed = ctx.registries.feed(self.feed_id)
        if no := refused(ctx, feed, self.name, [(feed and feed["url"], feed and feed["source_id"])]):
            return no
        if self.key:   # gold-api's key travels in a header: never in a URL, a log or a row
            send = ctx.transport
            ctx = replace(ctx, transport=lambda url, headers, timeout: send(url, {**headers, "x-api-key": self.key},
                                                                            timeout))
        xlsx, urls, rows, logs, problems = feed["kind"] == "pink_sheet_xlsx", _urls(feed, ctx.clock.now()), [], [], []
        while urls:
            f = fetch(self, ctx, feed, urls.pop(0), expect=(XLSX,) if xlsx else ("application/json",),
                      prefix=b"PK" if xlsx else b"[")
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
        monthly = kind == "pink_sheet_xlsx"
        days = [(f"{m}-15", v) for m, v in pink_sheet_gold(body)[-WORLD_BANK_MONTHS:]] if monthly \
            else gold_api_days(body)
        return [prices._obs(WORLD_SERIES[0], "spot", v, "USD/oz", f.feed["source_id"], tool=kind,
                            source_ts=f"{d}T07:00:00Z", fetched_at=at, fetch_id=f.fetch_id, raw={"day": d, "value": v},
                            mode=mode, flags=[], extra={"backfill": "monthly" if monthly else "daily"})
                for d, v in days], []


def _urls(feed: Mapping[str, Any], now: datetime) -> list[str]:
    """The World Bank file; gold-api's year in GOLD_API_CALLS windows; APP's first page of the last DAYS."""
    def url(params: Mapping[str, Any]) -> str:
        return feed["url"] + "?" + urlencode(params, quote_via=quote)
    start, step = now - timedelta(days=DAYS), timedelta(days=-(-DAYS // GOLD_API_CALLS))
    if feed["kind"] == "gold_api_history":
        return [url(feed["params"] | {"startTimestamp": int((start + i * step).timestamp()),
                                      "endTimestamp": int(min(start + (i + 1) * step, now).timestamp())})
                for i in range(GOLD_API_CALLS)]
    return [url(feed["params"] | {"after": to_utc_str(start)})] if feed["kind"] == "app_interbank" else [feed["url"]]


def _new(ctx: CollectContext, rows: list[Observation]) -> list[Observation]:
    """One row a source and Karachi day (the last), before the series' first collected row, not stored before."""
    if not rows:
        return []
    stored = ctx.store.select(Observation, "observation", [("name = ?", rows[0].name), ("side = ?", rows[0].side),
                                                           ("mode = ?", ctx.settings.mode)], "observed_at")
    first = next((o.observed_at for o in stored if not o.extra.get("backfill")), None)
    seen = {(o.source_id, karachi_date(o.observed_at)) for o in stored}
    out = {(o.source_id, karachi_date(o.observed_at)): o for o in rows}
    return [o for k, o in sorted(out.items()) if k not in seen and (first is None or o.observed_at < first)]


def collectors(gold_api_key: str | None) -> list[Backfill]:
    """World gold from gold-api with your key, else from the World Bank; then the interbank dollar."""
    return [Backfill(GOLD_API, gold_api_key) if gold_api_key else Backfill(WORLD_BANK), Backfill(APP)]
