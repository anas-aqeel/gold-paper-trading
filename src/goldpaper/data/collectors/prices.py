"""Price collectors: your tools in src/tools (wrapped, never rewritten) and gold-api.com (the second world source and
our clock check). robots.txt is checked for every page a tool reads, for our user agent and the tool's; while it runs,
redirects stay on the same host and nothing is stored from a page that tried to leave it. Failures are logged, never
guessed; the tools' own codes pass through verbatim."""

from __future__ import annotations

import importlib.util
import json
import sys
import urllib.request
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from goldpaper.contracts import content_hash, dec, dec_str, problem
from goldpaper.data import http
from goldpaper.data.checks import FX_SERIES, RAWA, SARAFA, TT_BAR, WORLD_SERIES, clock_offset_seconds
from goldpaper.data.collectors.base import CollectContext, backoff_state, fetch, refused
from goldpaper.data.writer import alert_state
from goldpaper.ids import new_id
from goldpaper.timeutil import karachi_date, parse_source_time, parse_utc, to_utc_str
from goldpaper.types import CollectResult, FetchLog, Observation, Problem, RecordId, RunMode, UtcStr

ToolFn = Callable[[], Mapping[str, Any]]
# The pages each tool reads (key → url, source) and the user agent it sends, as in the tools (tested).
LIVE_GOLD_RATE_FILE, LIVE_GOLD_RATE_FN = "live_gold_rate.py", "live_gold_rate"
LIVE_GOLD_RATE_PAGES = {
    "international_usd": ("https://www.livepriceofgold.com/usa-gold-price.html", "src_livepriceofgold"),
    "converted_spot_pkr": ("https://www.livepriceofgold.com/pakistan-gold-price.html", "src_livepriceofgold"),
    "local_pkr": ("https://www.pakgold.net/", "src_pakgold"),
}
LIVE_GOLD_RATE_UA = "Mozilla/5.0 GoldMarketReader/3.0"
SARAFA_CARD_FILE, SARAFA_CARD_FN = "association_rate.py", "readlatestgoldprice"
SARAFA_CARD_PAGES = {"sarafa": ("https://sarafa.pk/en/", "src_sarafa_pk")}
SARAFA_CARD_UA = "GoldPriceReader/1.0"
ASSET_LOCAL = "gold.pk.24k"
GOLD_API_FEED = "feed_gold_api_xau"
CLOCK_ALERT_KEY = "clock_offset"
_TOOL_ERROR_OUTCOME = {"HTTP_ERROR": "http_error", "TIMEOUT": "network_error", "NETWORK_ERROR": "network_error"}


def load_user_tool(tools_dir: Path, filename: str, function: str) -> ToolFn:
    """Import one of your tools by path under a private name, without writing bytecode next to it."""
    path = Path(tools_dir) / filename
    spec = importlib.util.spec_from_file_location(f"_goldpaper_user_tool_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)  # type: ignore[union-attr]
    finally:
        sys.dont_write_bytecode = saved
    if not callable(fn := getattr(module, function, None)):
        raise ImportError(f"{path} has no function {function}")
    return fn


def _passthrough(items: Any, tool: str, level: str | None = None) -> list[Problem]:
    out = []
    for w in (w for w in items or () if isinstance(w, Mapping) and w.get("code")):
        msg = w.get("message") or f"{tool} reported {w['code']}" + (f" for {w['source']}" if w.get("source") else "")
        p = problem(str(w["code"]), msg, field=w.get("field"), source=tool)
        out.append(replace(p, level=level or p.level))
    return out


def _value(v: Any) -> str | None:
    """A tool value as its own decimal text; None when null, a float or not a number."""
    if isinstance(v, bool) or not isinstance(v, (int, str)):
        return None
    try:
        dec(v)
    except ValueError:
        return None
    return str(v).strip()


def _obs(name: str, side: str, value: str, unit: str, source_id: str, *, tool: str, source_ts: str | None,
         fetched_at: UtcStr, fetch_id: RecordId | None, raw: Mapping[str, Any], mode: RunMode, flags: list[str],
         extra: Mapping[str, Any], asset: str | None = None) -> Observation:
    observed_at = source_ts or fetched_at
    return Observation(
        observation_id=new_id("obs", parse_utc(fetched_at)), asset=asset, name=name, side=side, value=value,
        unit=unit, source_id=source_id, source_tool=tool, source_ts=source_ts, observed_at=observed_at,
        fetched_at=fetched_at, available_at=fetched_at, flags=tuple(dict.fromkeys(flags)), fetch_id=fetch_id,
        session_date=karachi_date(observed_at).isoformat() if asset else None, raw_sha256=content_hash(raw),
        mode=mode, extra=dict(extra))


def _contract(raw: Mapping[str, Any], tool: str, major: str, ok: bool, what: str) -> list[Problem]:
    if not ok:
        return [problem("SOURCE_FAILED", f"Your {what} returned status {raw.get('status')!r}; no prices were stored.",
                        source=tool)]
    if not (version := str(raw.get("schema_version") or "")).startswith(major + "."):
        return [problem("UNKNOWN_VALUE", f"Your {what} returned contract {version!r}, not {major}.x; nothing was "
                        "read.", field="schema_version", source=tool)]
    return []


def observations_from_live_gold_rate(raw: Mapping[str, Any], *, fetch_id: RecordId, fetched_at: UtcStr,
                                     mode: RunMode = "live", page_fetch_ids: Mapping[str, RecordId] | None = None
                                     ) -> tuple[list[Observation], list[Problem]]:
    """A v3 result → TT-bar and Rawa buy/sell, world spot, open-market dollar; each row points at its page's fetch."""
    tool = "live_gold_rate"
    problems = _passthrough(raw.get("warnings"), tool) + _passthrough(raw.get("errors"), tool, "error")
    if bad := _contract(raw, tool, "3", raw.get("status") in ("success", "partial"), "live gold rate tool"):
        return [], problems + bad
    pages, rows = dict(page_fetch_ids or {}), []
    meta = {"tool_status": raw.get("status"), "tool_schema_version": raw.get("schema_version"),
            "tool_retrieved_at": raw.get("retrieved_at"), "read_mode": raw.get("read_mode")}

    def add(name: str, side: str, v: Any, field: str, unit: str, source_id: str, page: str, **kw: Any) -> None:
        if (value := _value(v)) is None:
            problems.append(problem("UNKNOWN_VALUE", f"Your live gold rate tool gave no value for {field}; no row was "
                                    "stored (never guessed).", field=field, source=tool))
        else:
            rows.append(_obs(name, side, value, unit, source_id, tool=tool, fetched_at=fetched_at, raw=raw, mode=mode,
                             fetch_id=pages.get(page, fetch_id), **kw))

    def src_time(block: Mapping[str, Any], field: str) -> str | None:
        ts, p = parse_source_time(block.get("source_updated_at"), source=tool, field=field)
        problems.extend([p] if p else [])
        return ts

    local = raw.get("local") or {}
    if local.get("status") == "available":
        ts = src_time(local, "local.source_updated_at")
        confirmed, _ = parse_source_time(local.get("base_confirmed_at"))
        flags = ["not_confirmed_today"] * (confirmed is None or karachi_date(confirmed) != karachi_date(fetched_at)) \
            + ["no_timezone"] * (ts is None)
        extra = {**meta, **{k: local.get(k) for k in ("base_confirmed_at", "market", "timestamp_kind",
                                                       "pricing_method")}}
        for block, name in (("tt_bar", TT_BAR), ("rawa", RAWA)):
            b = local.get(block) or {}
            if str(b.get("purity_karat")) != "24" or b.get("unit") != "tola":
                problems.append(problem("UNIT_SUSPECT", f"local.{block} is not 24K per tola; not stored.",
                                        field=f"local.{block}", source=tool))
                continue
            for side in ("buy", "sell"):
                add(name, side, b.get(side), f"local.{block}.{side}", "PKR/tola", "src_pakgold", "local_pkr",
                    source_ts=ts, flags=flags, extra=extra, asset=ASSET_LOCAL)
        fx = (raw.get("fx") or {}).get("pakgold_open_market") or {}
        for side in ("buy", "sell"):
            add(FX_SERIES[0], side, fx.get(side), f"fx.pakgold_open_market.{side}", "PKR/USD", "src_pakgold",
                "local_pkr", source_ts=ts, flags=[f for f in flags if f == "no_timezone"],
                extra={**meta, "fx_source": "pakgold_open_market"})
    else:
        problems.append(problem("SOURCE_FAILED", "Your live gold rate tool has no local (pakgold) prices this time.",
                                field="local", source=tool))
    intl = raw.get("international") or {}
    if intl.get("status") != "available":
        problems.append(problem("SOURCE_FAILED", "Your live gold rate tool has no world spot this time.",
                                field="international", source=tool))
    elif str(intl.get("unit")) != "troy_ounce" or intl.get("currency") != "USD":
        problems.append(problem("UNIT_SUSPECT", "international spot is not USD per troy ounce; not stored.",
                                field="international", source=tool))
    else:
        page, cross = intl.get("source") or "international_usd", raw.get("international_cross_check") or {}
        ts = src_time(intl, "international.source_updated_at")
        add(WORLD_SERIES[0], "spot", intl.get("spot"), "international.spot", "USD/oz",
            "src_pakgold" if page == "local_pkr" else "src_livepriceofgold", page, source_ts=ts,
            flags=[] if ts else ["no_timezone"],
            extra={**meta, "page": page, "timestamp_kind": intl.get("timestamp_kind"),
                   "cross_check": {k: cross.get(k) for k in ("spot", "source", "source_updated_at")}})
    return rows, problems


def observations_from_sarafa_card(raw: Mapping[str, Any], *, fetch_id: RecordId, fetched_at: UtcStr,
                                  mode: RunMode = "live") -> tuple[list[Observation], list[Problem]]:
    """A v2 result → one sarafa_card level row (never the association rate); its zoneless time → NO_TIMEZONE."""
    tool = "association_rate"
    ok = raw.get("status") == "success"
    if bad := _contract(raw, tool, "2", ok, "sarafa.pk tool"):
        return [], ([] if ok else _passthrough([raw.get("error") or {}], tool, "error")) + bad
    if raw.get("unit") != "tola" or str(raw.get("purity_karat")) != "24" or raw.get("currency") != "PKR":
        return [], [problem("UNIT_SUSPECT", "The sarafa.pk card is not 24K PKR per tola; not stored.", field="price",
                            source=tool)]
    if (v := _value(raw.get("price"))) is None:
        return [], [problem("UNKNOWN_VALUE", "The sarafa.pk card has no price; nothing was stored.", field="price",
                            source=tool)]
    ts, p = parse_source_time(raw.get("source_updated_at"), source=tool, field="source_updated_at")
    extra = {"tool_schema_version": raw.get("schema_version"), "tool_retrieved_at": raw.get("retrieved_at"),
             "source_updated_at_text": raw.get("source_updated_at"),
             **{k: raw.get(k) for k in ("source_data_timestamp", "city", "pathoor_price_per_tola")}}
    return [_obs(SARAFA, "level", v, "PKR/tola", "src_sarafa_pk", tool=tool, source_ts=ts, fetched_at=fetched_at,
                 fetch_id=fetch_id, raw=raw, mode=mode, flags=["no_timezone"] if p and p.code == "NO_TIMEZONE" else [],
                 extra=extra, asset=ASSET_LOCAL)], [p] if p else []


class _ToolCollector:
    """One guarded run of one of your tools; one FetchLog per page it read, from its own per-page report."""
    name = feed_id = user_agent = tool_file = tool_fn = ""
    pages: Mapping[str, tuple[str, str]] = {}

    def __init__(self, tool: ToolFn | None = None):
        self._tool = tool
        self.pending_states: list[tuple[str, str, dict]] = []

    def _run_tool(self, ctx: CollectContext) -> tuple[Any, str | None, list[tuple[str, str]]]:
        """(result, failure text, refused redirects)."""
        self._tool = self._tool or load_user_tool(ctx.settings.tools_dir, self.tool_file, self.tool_fn)
        guard, previous = http.SameHostRedirects(), getattr(urllib.request, "_opener", None)
        urllib.request.install_opener(urllib.request.build_opener(guard))
        try:
            return self._tool(), None, guard.refused
        except Exception as e:  # noqa: BLE001 (your tool failing is logged, never guessed)
            return None, f"Your {self.name} tool failed: {type(e).__name__}: {str(e)[:200]}", guard.refused
        finally:
            urllib.request.install_opener(previous)

    def collect(self, ctx: CollectContext) -> CollectResult:
        feed = ctx.registries.feed(self.feed_id)
        if no := refused(ctx, feed, self.name, list(self.pages.values()), (self.user_agent,)):
            return no
        started = ctx.clock.now()
        raw, failure, redirects = self._run_tool(ctx)
        finished = ctx.clock.now()
        fetch_ids = {key: new_id("fch", started) for key in self.pages}
        logs = {k: FetchLog(fetch_id=fetch_ids[k], feed_id=self.feed_id, source_id=sid, collector=self.name, url=url,
                            started_at=to_utc_str(started), finished_at=to_utc_str(finished), outcome="ok")
                for k, (url, sid) in self.pages.items()}
        if not isinstance(raw, Mapping):
            text = failure or f"Your {self.name} tool returned nothing usable."
            out = tuple(replace(lg, outcome="bad_content", problem=problem("SOURCE_FAILED", text, source=lg.source_id))
                        for lg in logs.values())
            return CollectResult(fetch_logs=out, problems=tuple(lg.problem for lg in out))
        rows, problems = self._map(raw, fetch_ids, to_utc_str(finished), ctx.settings.mode)
        left = self._left_host(redirects)
        logs = {k: self._page_log(ctx, lg, self._page_reports(raw).get(k) or {}, left.get(k)) for k, lg in logs.items()}
        problems += [lg.problem for k, lg in logs.items() if k in left]
        rows = [o for o in rows if o.fetch_id not in {fetch_ids.get(k) for k in left}]
        limited = any(lg.outcome == "rate_limited" for lg in logs.values())
        if row := backoff_state(feed, ctx.store, finished, 429 if limited else 200, None):
            self.pending_states.append(row)
        return CollectResult(observations=tuple(rows), fetch_logs=tuple(logs.values()), problems=tuple(problems))

    def _left_host(self, redirects: list[tuple[str, str]]) -> dict[str | None, str]:
        """page → where a redirect tried to send the tool off its host (by the page's URL, else its host)."""
        left: dict[str | None, str] = {}
        for old, new in redirects:
            key = next((k for k, (u, _) in self.pages.items() if u == old), None) or next(
                (k for k, (u, _) in self.pages.items() if urlsplit(u).hostname == urlsplit(old).hostname), None)
            left.setdefault(key, new)
        return left

    @staticmethod
    def _page_log(ctx: CollectContext, log: FetchLog, rep: Mapping[str, Any], left_to: str | None) -> FetchLog:
        code, status = (rep.get("error") or {}).get("code"), rep.get("http_status")
        log = replace(log, http_status=status if isinstance(status, int) else None)
        if code and log.http_status in http.BLOCK_STATUSES:
            ctx.robots.report_block(log.source_id, log.url, log.http_status)
        if left_to:
            return replace(log, outcome="bad_content", problem=problem(
                "SOURCE_FAILED", f"{log.url} redirected your tool to another host ({left_to}); the redirect was not "
                "followed and nothing from this page was stored.", source=log.source_id))
        if not code:
            return log
        return replace(log, outcome="rate_limited" if (code, log.http_status) == ("HTTP_ERROR", 429) else
                       _TOOL_ERROR_OUTCOME.get(code, "bad_content"), problem=problem(
                           "SOURCE_FAILED", f"{log.url} failed in your tool: {code} "
                           f"({rep['error'].get('message', '')}).", source=log.source_id))


class LiveGoldRateCollector(_ToolCollector):
    name, feed_id, pages, user_agent = "live_gold_rate", "feed_live_gold_rate", LIVE_GOLD_RATE_PAGES, LIVE_GOLD_RATE_UA
    tool_file, tool_fn = LIVE_GOLD_RATE_FILE, LIVE_GOLD_RATE_FN

    def _map(self, raw, fetch_ids, fetched_at, mode):
        return observations_from_live_gold_rate(raw, fetch_id=fetch_ids["local_pkr"], fetched_at=fetched_at,
                                                mode=mode, page_fetch_ids=fetch_ids)

    def _page_reports(self, raw):
        return raw.get("sources") or {}


class SarafaCardCollector(_ToolCollector):
    name, feed_id, pages, user_agent = "association_rate", "feed_sarafa_card", SARAFA_CARD_PAGES, SARAFA_CARD_UA
    tool_file, tool_fn = SARAFA_CARD_FILE, SARAFA_CARD_FN

    def _map(self, raw, fetch_ids, fetched_at, mode):
        return observations_from_sarafa_card(raw, fetch_id=fetch_ids["sarafa"], fetched_at=fetched_at, mode=mode)

    def _page_reports(self, raw):
        return {} if raw.get("status") == "success" else {"sarafa": {"error": raw.get("error")}}


def observation_from_gold_api(payload: Mapping[str, Any], *, fetch_id: RecordId, fetched_at: UtcStr,
                              mode: RunMode = "live") -> Observation | Problem:
    """gold-api.com JSON (parsed with parse_float=Decimal) → one world spot row; not XAU/USD or no price → Problem."""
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
    """World spot every 60 s; its HTTPS Date header measures our clock (2 s off → alert, no new call)."""
    name = "gold_api"

    def __init__(self) -> None:
        self.pending_states: list[tuple[str, str, dict]] = []

    def collect(self, ctx: CollectContext) -> CollectResult:
        feed = ctx.registries.feed(GOLD_API_FEED)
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
