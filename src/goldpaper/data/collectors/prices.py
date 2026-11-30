"""Price collectors: the live gold rate, pakgold silver and sarafa.pk page readers, gold-api.com (the second world gold
source and our clock check; world silver too) and the parser of APP's daily interbank dollar post. While a reader runs,
redirects stay on the same host and nothing is stored from a page that tried to leave it. Failures are logged, never
guessed; the readers' own codes pass through verbatim."""

from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlsplit

from goldpaper.contracts import content_hash, dec, dec_str, problem
from goldpaper.data import http
from goldpaper.data.checks import ASSET, FX, RAWA, SARAFA, TT_BAR, WORLD_SERIES, clock_offset_seconds
from goldpaper.data.collectors import live_gold_rate, sarafa
from goldpaper.data.collectors.base import CollectContext, Fetch, backoff_state, fetch, pause_on_block, refused
from goldpaper.data.collectors.news import RawItem
from goldpaper.data.dedupe import normalise_text
from goldpaper.data.writer import alert_state
from goldpaper.ids import new_id
from goldpaper.timeutil import Clock, karachi_date, parse_source_time, parse_utc, to_utc_str
from goldpaper.types import CollectResult, FetchLog, Observation, Problem, RecordId, RunMode, UtcStr

LIVE_GOLD_RATE_PAGES = {k: (u, "src_pakgold" if k == "local_pkr" else "src_livepriceofgold")
                        for k, u in live_gold_rate.URLS.items()}           # page key → (url, source)
SARAFA_CARD_PAGES = {"sarafa": (sarafa.SOURCE_URL, "src_sarafa_pk")}
SILVER_PAGES = {"silver_pkr": (live_gold_rate.SILVER_URL, "src_pakgold")}
GOLD_API_FEED, GOLD_API_XAG = "feed_gold_api_xau", "feed_gold_api_xag"
CLOCK_ALERT_KEY = "clock_offset"
INTERBANK = "fx.usdpkr.interbank"
APP_INTERBANK = re.compile(r"against (?:the )?US Dollar in (?:the )?interbank trading,? and closed at "
                           r"Rs\.? ?(\d{3}(?:\.\d{1,2})?)\b")
_TOOL_ERROR_OUTCOME = {"HTTP_ERROR": "http_error", "TIMEOUT": "network_error", "NETWORK_ERROR": "network_error"}


def _passthrough(items: Any, tool: str, level: str | None = None) -> list[Problem]:
    out = []
    for w in (w for w in items or () if isinstance(w, Mapping) and w.get("code")):
        msg = w.get("message") or f"{tool} reported {w['code']}" + (f" for {w['source']}" if w.get("source") else "")
        p = problem(str(w["code"]), msg, field=w.get("field"), source=tool)
        out.append(replace(p, level=level or p.level))
    return out


def _value(v: Any) -> str | None:
    """A reader's value as its own decimal text; None when null, a float or not a number."""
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


def _failed(raw: Mapping[str, Any], tool: str, what: str) -> Problem:
    return problem("SOURCE_FAILED", f"The {what} returned status {raw.get('status')!r}; no prices were stored.",
                   source=tool)


def _board_flags(confirmed_at: Any, ts: str | None, fetched_at: UtcStr) -> list[str]:
    """A pakgold board's flags: not_confirmed_today (its rate was not set today, Karachi), no_timezone (no page time)."""
    confirmed, _ = parse_source_time(confirmed_at)
    return ["not_confirmed_today"] * (confirmed is None or karachi_date(confirmed) != karachi_date(fetched_at)) \
        + ["no_timezone"] * (ts is None)


def observations_from_live_gold_rate(raw: Mapping[str, Any], *, fetch_id: RecordId, fetched_at: UtcStr,
                                     mode: RunMode = "live", page_fetch_ids: Mapping[str, RecordId] | None = None
                                     ) -> tuple[list[Observation], list[Problem]]:
    """A v3 result → TT-bar and Rawa buy/sell, world spot, open-market dollar; each row points at its page's fetch."""
    tool = "live_gold_rate"
    problems = _passthrough(raw.get("warnings"), tool) + _passthrough(raw.get("errors"), tool, "error")
    if raw.get("status") not in ("success", "partial"):
        return [], problems + [_failed(raw, tool, "live gold rate reader")]
    pages, rows = dict(page_fetch_ids or {}), []
    meta = {"tool_status": raw.get("status"), "tool_schema_version": raw.get("schema_version"),
            "tool_retrieved_at": raw.get("retrieved_at"), "read_mode": raw.get("read_mode")}

    def add(name: str, side: str, v: Any, field: str, unit: str, source_id: str, page: str, **kw: Any) -> None:
        if (value := _value(v)) is None:
            problems.append(problem("UNKNOWN_VALUE", f"The live gold rate reader gave no value for {field}; no row was "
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
        flags = _board_flags(local.get("base_confirmed_at"), ts, fetched_at)
        extra = {**meta, **{k: local.get(k) for k in ("base_confirmed_at", "market", "timestamp_kind",
                                                       "pricing_method")}}
        for block, name in (("tt_bar", TT_BAR), ("rawa", RAWA)):
            b = local.get(block) or {}
            for side in ("buy", "sell"):
                add(name, side, b.get(side), f"local.{block}.{side}", "PKR/tola", "src_pakgold", "local_pkr",
                    source_ts=ts, flags=flags, extra=extra, asset=ASSET)
        fx = (raw.get("fx") or {}).get("pakgold_open_market") or {}
        for side in ("buy", "sell"):
            add(FX, side, fx.get(side), f"fx.pakgold_open_market.{side}", "PKR/USD", "src_pakgold",
                "local_pkr", source_ts=ts, flags=[f for f in flags if f == "no_timezone"],
                extra={**meta, "fx_source": "pakgold_open_market"})
    else:
        problems.append(problem("SOURCE_FAILED", "The live gold rate reader has no local (pakgold) prices this time.",
                                field="local", source=tool))
    intl = raw.get("international") or {}
    if intl.get("status") != "available":
        problems.append(problem("SOURCE_FAILED", "The live gold rate reader has no world spot this time.",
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


def observations_from_silver_rate(raw: Mapping[str, Any], *, fetch_id: RecordId, fetched_at: UtcStr,
                                  mode: RunMode = "live") -> tuple[list[Observation], list[Problem]]:
    """pakgold's silver boards → TT-bar and 999 buy/sell a tola at the page's time, flagged as the gold board's rows
    (not_confirmed_today: the board's own Updated day is not today's)."""
    tool = "pakgold_silver"
    problems = _passthrough(raw.get("warnings"), tool) + _passthrough(raw.get("errors"), tool, "error")
    if raw.get("status") not in ("success", "partial"):
        return [], problems + [_failed(raw, tool, "pakgold silver reader")]
    ts, p = parse_source_time(raw.get("source_updated_at"), source=tool, field="source_updated_at")
    rows = []
    for key, b in raw["boards"].items():   # tt_bar, 999: checks.SILVER_LOCAL
        rows += [_obs(f"silver.pk.rwp.{key}.tola", side, v, "PKR/tola", "src_pakgold", tool=tool, source_ts=ts,
                      fetched_at=fetched_at, fetch_id=fetch_id, raw=raw, mode=mode,
                      flags=_board_flags(b.get("confirmed_at"), ts, fetched_at),
                      extra={"board": key, "base_confirmed_at": b.get("confirmed_at"), "tool_status": raw["status"]})
                 for side in ("buy", "sell") if (v := _value(b.get(side))) is not None]
    return rows, problems + [p] * bool(p)


def observations_from_sarafa_card(raw: Mapping[str, Any], *, fetch_id: RecordId, fetched_at: UtcStr,
                                  mode: RunMode = "live") -> tuple[list[Observation], list[Problem]]:
    """A v2 result → one sarafa_card level row (never the association rate); its zoneless time → NO_TIMEZONE."""
    tool = "association_rate"
    if raw.get("status") != "success":
        return [], _passthrough([raw.get("error") or {}], tool, "error") + [_failed(raw, tool, "sarafa.pk reader")]
    if (v := _value(raw.get("price"))) is None:
        return [], [problem("UNKNOWN_VALUE", "The sarafa.pk card has no price; nothing was stored.", field="price",
                            source=tool)]
    ts, p = parse_source_time(raw.get("source_updated_at"), source=tool, field="source_updated_at")
    extra = {"tool_schema_version": raw.get("schema_version"), "tool_retrieved_at": raw.get("retrieved_at"),
             "source_updated_at_text": raw.get("source_updated_at"),
             **{k: raw.get(k) for k in ("source_data_timestamp", "city", "pathoor_price_per_tola")}}
    return [_obs(SARAFA, "level", v, "PKR/tola", "src_sarafa_pk", tool=tool, source_ts=ts, fetched_at=fetched_at,
                 fetch_id=fetch_id, raw=raw, mode=mode, flags=["no_timezone"] if p and p.code == "NO_TIMEZONE" else [],
                 extra=extra, asset=ASSET)], [p] if p else []


def observations_from_app_interbank(posts: Sequence[RawItem], *, fetch_id: RecordId, fetched_at: UtcStr,
                                    mode: RunMode = "live", extra: Mapping[str, Any] | None = None
                                    ) -> tuple[list[Observation], list[Problem]]:
    """APP's rupee posts → the SBP interbank dollar close, one a Karachi day (the latest post), from the fixed
    sentence '... against the US Dollar in interbank trading and closed at Rs 276.71'. A rupee post without it stores
    nothing and is reported: a changed format fails closed."""
    rows, missed = {}, []
    for p in sorted(posts, key=lambda p: p.published_at or ""):
        if (m := APP_INTERBANK.search(normalise_text(p.text))) and p.published_at:
            rows[karachi_date(p.published_at)] = _obs(
                INTERBANK, "level", m[1], "PKR/USD", "src_app", tool="app_interbank", source_ts=p.published_at,
                fetched_at=fetched_at, fetch_id=fetch_id, raw={"post": p.fixed_id, "close": m[1]}, mode=mode,
                flags=[], extra={"url": p.url, **(extra or {})})
        elif re.match(r"(?:Rupee|Dollar)\b", p.title):
            missed.append(p.url or p.fixed_id)
    return list(rows.values()), [problem("UNKNOWN_VALUE", f"{len(missed)} APP rupee posts lack the fixed interbank "
                                         f"sentence; nothing was stored from them: {', '.join(missed[:3])}.",
                                         source="src_app")] if missed else []


class _ToolCollector:
    """One guarded, host-spaced run of a page reader; one FetchLog per page, from its own per-page report. A second
    site paused or backing off (its own 'feed:source' back-off row) is left out; the feed's own source stops the run."""
    name = feed_id = ""
    pages: Mapping[str, tuple[str, str]] = {}
    read: Callable[[Clock, list[str], str], Mapping[str, Any]]   # (clock, page keys, our user agent)

    def __init__(self, tool: Callable[[], Mapping[str, Any]] | None = None):
        self._tool = tool
        self.pending_states: list[tuple[str, str, dict]] = []

    def _run_tool(self, ctx: CollectContext, keys: list[str]) -> tuple[Any, str | None, list[tuple[str, str]]]:
        """(result, failure text, refused redirects)."""
        guard, previous = http.SameHostRedirects(), getattr(urllib.request, "_opener", None)
        urllib.request.install_opener(urllib.request.build_opener(guard))
        try:
            got = self._tool() if self._tool else self.read(ctx.clock, keys, ctx.settings.user_agent)
            return got, None, guard.refused
        except Exception as e:  # noqa: BLE001 (a reader failing is logged, never guessed)
            return None, f"The {self.name} reader failed: {type(e).__name__}: {str(e)[:200]}", guard.refused
        finally:
            urllib.request.install_opener(previous)

    def collect(self, ctx: CollectContext) -> CollectResult:
        feed = ctx.registries.feed(self.feed_id)
        if no := refused(ctx, feed, self.name, [p for p in self.pages.values() if feed and p[1] == feed["source_id"]]):
            return no
        own = {sid: feed if sid == feed["source_id"] else {**feed, "feed_id": f"{self.feed_id}:{sid}", "source_id": sid}
               for _, sid in self.pages.values()}
        skip = {k: replace(no.fetch_logs[0], feed_id=self.feed_id) for k, (url, sid) in self.pages.items()
                if sid != feed["source_id"] and (no := refused(ctx, own[sid], self.name, [(url, sid)]))}
        keys = [k for k in self.pages if k not in skip]
        for host in {urlsplit(self.pages[k][0]).hostname for k in keys}:
            ctx.throttle.wait(host, float(feed["min_interval_seconds"]))
        started = ctx.clock.now()
        raw, failure, redirects = self._run_tool(ctx, keys)
        finished = ctx.clock.now()
        fetch_ids = {key: new_id("fch", started) for key in keys}
        logs = {k: FetchLog(fetch_id=fetch_ids[k], feed_id=self.feed_id, source_id=sid, collector=self.name, url=url,
                            started_at=to_utc_str(started), finished_at=to_utc_str(finished), outcome="ok")
                for k, (url, sid) in self.pages.items() if k not in skip}
        if not isinstance(raw, Mapping):
            text = failure or f"The {self.name} reader returned nothing usable."
            out = tuple(replace(lg, outcome="bad_content", problem=problem("SOURCE_FAILED", text, source=lg.source_id))
                        for lg in logs.values()) + tuple(skip.values())
            return CollectResult(fetch_logs=out, problems=tuple(lg.problem for lg in out))
        rows, problems = self._map(raw, fetch_ids, to_utc_str(finished), ctx.settings.mode)
        left = self._left_host(redirects)
        logs = {**{k: self._page_log(ctx, lg, self._page_reports(raw).get(k) or {}, left.get(k))
                   for k, lg in logs.items()}, **skip}
        problems += [lg.problem for k, lg in logs.items() if k in left or k in skip]
        rows = [o for o in rows if o.fetch_id not in {fetch_ids.get(k) for k in left}]
        for sid in {self.pages[k][1] for k in keys}:
            limited = any(lg.outcome == "rate_limited" and lg.source_id == sid for lg in logs.values())
            if row := backoff_state(own[sid], ctx.store, finished, 429 if limited else 200, None):
                self.pending_states.append(row)
        return CollectResult(observations=tuple(rows), fetch_logs=tuple(logs.values()), problems=tuple(problems))

    def _left_host(self, redirects: list[tuple[str, str]]) -> dict[str | None, str]:
        """page → where a redirect tried to send the reader off its host (by the page's URL, else its host)."""
        left: dict[str | None, str] = {}
        for old, new in redirects:
            key = next((k for k, (u, _) in self.pages.items() if u == old), None) or next(
                (k for k, (u, _) in self.pages.items() if urlsplit(u).hostname == urlsplit(old).hostname), None)
            left.setdefault(key, new)
        return left

    def _page_log(self, ctx: CollectContext, log: FetchLog, rep: Mapping[str, Any], left_to: str | None) -> FetchLog:
        code, status = (rep.get("error") or {}).get("code"), rep.get("http_status")
        log = replace(log, http_status=status if isinstance(status, int) else None)
        pause_on_block(self, ctx, log.source_id, log.url, log.http_status)
        if left_to:
            return replace(log, outcome="bad_content", problem=problem(
                "SOURCE_FAILED", f"{log.url} redirected the reader to another host ({left_to}); the redirect was not "
                "followed and nothing from this page was stored.", source=log.source_id))
        if not code:
            return log
        return replace(log, outcome="rate_limited" if (code, log.http_status) == ("HTTP_ERROR", 429) else
                       _TOOL_ERROR_OUTCOME.get(code, "bad_content"), problem=problem(
                           "SOURCE_FAILED", f"{log.url} failed in the reader: {code} "
                           f"({rep['error'].get('message', '')}).", source=log.source_id))


class LiveGoldRateCollector(_ToolCollector):
    name, feed_id, pages = "live_gold_rate", "feed_live_gold_rate", LIVE_GOLD_RATE_PAGES
    read = staticmethod(live_gold_rate.live_gold_rate)

    def _map(self, raw, fetch_ids, fetched_at, mode):
        return observations_from_live_gold_rate(raw, fetch_id=fetch_ids["local_pkr"], fetched_at=fetched_at,
                                                mode=mode, page_fetch_ids=fetch_ids)

    def _page_reports(self, raw):
        return raw.get("sources") or {}


class SilverRateCollector(_ToolCollector):
    name, feed_id, pages = "pakgold_silver", "feed_pakgold_silver", SILVER_PAGES
    read = staticmethod(live_gold_rate.silver_rate)

    def _map(self, raw, fetch_ids, fetched_at, mode):
        return observations_from_silver_rate(raw, fetch_id=fetch_ids["silver_pkr"], fetched_at=fetched_at, mode=mode)

    def _page_reports(self, raw):
        return raw.get("sources") or {}


class SarafaCardCollector(_ToolCollector):
    name, feed_id, pages = "association_rate", "feed_sarafa_card", SARAFA_CARD_PAGES
    read = staticmethod(lambda clock, keys, user_agent: sarafa.read(clock, user_agent))

    def _map(self, raw, fetch_ids, fetched_at, mode):
        return observations_from_sarafa_card(raw, fetch_id=fetch_ids["sarafa"], fetched_at=fetched_at, mode=mode)

    def _page_reports(self, raw):
        return {} if raw.get("status") == "success" else {"sarafa": {"error": raw.get("error")}}


def observation_from_gold_api(payload: Mapping[str, Any], *, fetch_id: RecordId, fetched_at: UtcStr,
                              mode: RunMode = "live", symbol: str = "XAU", name: str = WORLD_SERIES[0]
                              ) -> Observation | Problem:
    """gold-api.com JSON (parsed with parse_float=Decimal) → one world spot row of `name`; not symbol/USD or no price
    → Problem."""
    def failed(msg: str) -> Problem:
        return problem("SOURCE_FAILED", f"gold-api.com {msg}", field="price", source="src_gold_api")

    if payload.get("symbol") not in (None, symbol) or payload.get("currency") not in (None, "USD"):
        return failed(f"answered for {payload.get('symbol')}/{payload.get('currency')}, not {symbol}/USD.")
    price = payload.get("price")
    try:
        value = Decimal(str(price))
    except InvalidOperation:
        return failed(f"gave a price that is not a number: {str(price)[:40]!r}.")
    if not value.is_finite() or value <= 0:
        return failed(f"gave no positive price ({price}).")
    ts, prob = parse_source_time(payload.get("updatedAt"), source="src_gold_api", field="updatedAt")
    return _obs(name, "spot", dec_str(value, 4), "USD/oz", "src_gold_api", tool="gold_api", source_ts=ts,
                fetched_at=fetched_at, fetch_id=fetch_id, raw={k: str(v) for k, v in payload.items()}, mode=mode,
                flags=["no_timezone"] if prob is not None and prob.code == "NO_TIMEZONE" else [],
                extra={"updatedAtReadable": payload.get("updatedAtReadable"), "price_text": str(price)})


class GoldApiCollector:
    """World spot at each collection (feed_gold_api_xag: world silver, its feed's metric); gold's HTTPS Date header
    measures our clock (2 s off → alert, no new decision)."""
    name = "gold_api"

    def __init__(self, feed_id: str = GOLD_API_FEED) -> None:
        self.feed_id, self.pending_states = feed_id, []

    def collect(self, ctx: CollectContext) -> CollectResult:
        feed = ctx.registries.feed(self.feed_id)
        if no := refused(ctx, feed, self.name, [(feed and feed["url"], "src_gold_api")]):
            return no
        f = fetch(self, ctx, feed, feed["url"], expect=("application/json",), prefix=b"{")
        got: Observation | Problem | None = None
        if f.resp.body is not None:
            try:
                payload = json.loads(f.resp.body, parse_float=Decimal)
            except (ValueError, UnicodeDecodeError):
                payload = None
            got = observation_from_gold_api(
                payload, fetch_id=f.fetch_id, fetched_at=f.resp.fetched_at, mode=ctx.settings.mode,
                symbol=feed["url"].rsplit("/", 1)[1], name=feed.get("metric", WORLD_SERIES[0])
            ) if isinstance(payload, dict) else problem("SOURCE_FAILED", "gold-api.com did not return a JSON object.",
                                                        source="src_gold_api")
        if self.feed_id == GOLD_API_FEED:
            self._measure_clock(f, ctx)
        log = f.log(outcome="bad_content", problem=got) if isinstance(got, Problem) else f.log()
        return CollectResult(observations=(got,) if isinstance(got, Observation) else (), fetch_logs=(log,),
                             problems=(log.problem,) if log.problem else ())

    def _measure_clock(self, f: Fetch, ctx: CollectContext) -> None:
        try:
            offset = clock_offset_seconds(http.header(f.resp.headers, "Date"), f.started, parse_utc(f.resp.fetched_at))
        except ValueError:
            return
        at, limit = f.resp.fetched_at, ctx.settings.rules.clock_skew_alert_seconds
        self.pending_states.append(("clock", "offset", {"offset_seconds": offset, "measured_at": at,
                                                        "source": "https Date header of api.gold-api.com"}))
        text = f"The VPS clock is {offset:+.0f} s off internet time (limit {limit} s). No new decision is made " \
               f"until it is fixed." if abs(offset) >= limit else \
               f"The VPS clock is back within {limit} s of internet time ({offset:+.0f} s)."
        if row := alert_state(ctx.store, CLOCK_ALERT_KEY, text, is_open=abs(offset) >= limit, at=at):
            self.pending_states.append(row)
