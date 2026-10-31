"""Price collectors over YOUR tools in src/tools (wrapped, never rewritten or deleted). Owner: builder 'data'.

PHASE1 Price collectors:
- your live gold rate tool (src/tools/live_gold_rate.py, function live_gold_rate, contract v3): world spot, TT-bar and
  Rawa buy/sell (Rawalpindi/Islamabad), open-market dollar (Q4); pakgold's own local-confirmation time
  (local.base_confirmed_at) is kept in Observation.extra, and one not from today flags not_confirmed_today;
- your sarafa.pk tool (src/tools/association_rate.py, function readlatestgoldprice, contract v2): the Karachi sarafa
  card, stored under its own name gold.pk.khi.sarafa_card.tola_24k (never as the association rate); its "5:37 pm"
  time has no zone, so source_ts is null with NO_TIMEZONE;
- the wrapper checks robots.txt for every page the tool reads before calling it (goldpaper.data.robots); a source that
  is disallowed or blocked is paused and you're alerted; failures are logged, never guessed;
- the tools' own warning and error codes pass through verbatim (problems.json passthrough_sources).
Metric names, units and sides: contracts/registry/metrics.json. Values stay the tools' own decimal strings.
"""

from __future__ import annotations

import contextlib
import importlib.util
import sys
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping
from urllib.parse import urlsplit

from goldpaper.contracts import content_hash, dec, problem
from goldpaper.data.collectors.base import (CollectContext, backoff_log, backoff_until, feed_active, note_rate_limit,
                                            refused_log, run_mode)
from goldpaper.data.http import BLOCK_STATUSES
from goldpaper.data.http import strip_secrets as http_strip
from goldpaper.ids import new_id
from goldpaper.timeutil import karachi_date, parse_source_time, parse_utc, to_utc_str
from goldpaper.types import CollectResult, FetchLog, Observation, Problem, RecordId, RunMode, UtcStr

ToolFn = Callable[[], Mapping[str, Any]]

LIVE_GOLD_RATE_FILE = "live_gold_rate.py"
LIVE_GOLD_RATE_FN = "live_gold_rate"
SARAFA_CARD_FILE = "association_rate.py"
SARAFA_CARD_FN = "readlatestgoldprice"

# The pages each tool reads, the source each page belongs to, and the user agent the tool sends (copied from the
# tools; tests/data check they still match the files). robots.txt is checked for every page, for our user agent and
# the tool's, before the tool runs.
LIVE_GOLD_RATE_PAGES = {
    "international_usd": ("https://www.livepriceofgold.com/usa-gold-price.html", "src_livepriceofgold"),
    "converted_spot_pkr": ("https://www.livepriceofgold.com/pakistan-gold-price.html", "src_livepriceofgold"),
    "local_pkr": ("https://www.pakgold.net/", "src_pakgold"),
}
LIVE_GOLD_RATE_UA = "Mozilla/5.0 GoldMarketReader/3.0"
SARAFA_CARD_PAGES = {"sarafa": ("https://sarafa.pk/en/", "src_sarafa_pk")}
SARAFA_CARD_UA = "GoldPriceReader/1.0"

TT_BAR = "gold.pk.rwp.tt_bar.tola_24k"
RAWA = "gold.pk.rwp.rawa.tola_24k"
WORLD = "gold.world.spot.usd_oz"
FX_OPEN = "fx.usdpkr.open_market"
SARAFA = "gold.pk.khi.sarafa_card.tola_24k"
ASSET_LOCAL = "gold.pk.24k"
_TOOL_ERROR_OUTCOME = {"HTTP_ERROR": "http_error", "TIMEOUT": "network_error", "NETWORK_ERROR": "network_error",
                       "INVALID_RESPONSE": "bad_content", "EXTRACTION_FAILED": "bad_content",
                       "INTERNAL_ERROR": "bad_content"}


def load_user_tool(tools_dir: Path, filename: str, function: str) -> ToolFn:
    """Import one of your tools by file path (importlib.util.spec_from_file_location, a private module name) and
    return its function. The file is only read, never changed (no bytecode cache is written next to it)."""
    path = Path(tools_dir) / filename
    if not path.is_file():
        raise FileNotFoundError(f"your tool {path} is missing")
    spec = importlib.util.spec_from_file_location(f"_goldpaper_user_tool_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    fn = getattr(module, function, None)
    if not callable(fn):
        raise ImportError(f"{path} has no function {function}")
    return fn


def _passthrough(items: Any, tool: str, level_error: bool = False) -> list[Problem]:
    """Your tool's own warning/error codes, verbatim, with source = the tool's name (problems.json passthrough)."""
    out = []
    for w in items or ():
        if not isinstance(w, Mapping) or not w.get("code"):
            continue
        where = w.get("source")
        msg = w.get("message") or f"{tool} reported {w['code']}" + (f" for {where}" if where else "") + "."
        p = problem(str(w["code"]), msg, field=w.get("field"), source=tool)
        out.append(Problem(code=p.code, message=p.message, field=p.field, source=p.source,
                           level="error" if level_error else p.level))
    return out


def _value(v: Any) -> str | None:
    """A tool value as a decimal string (the tool's own text when it is one), None when null or not a number."""
    if v is None or isinstance(v, bool) or isinstance(v, float):
        return None
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        try:
            dec(v)
        except (TypeError, ValueError):
            return None
        return v.strip()
    return None


def _obs(*, name: str, side: str, value: str, unit: str, source_id: str, tool: str, source_ts: str | None,
         fetched_at: UtcStr, fetch_id: RecordId | None, raw_sha: str, mode: RunMode, flags: list[str],
         extra: Mapping[str, Any], asset: str | None, session: bool) -> Observation:
    observed_at = source_ts or fetched_at
    return Observation(
        observation_id=new_id("obs", parse_utc(fetched_at)), asset=asset, name=name, side=side, value=value,
        unit=unit, source_id=source_id, source_tool=tool, source_ts=source_ts, observed_at=observed_at,
        fetched_at=fetched_at, available_at=fetched_at, flags=tuple(dict.fromkeys(flags)),
        session_date=karachi_date(observed_at).isoformat() if session else None, fetch_id=fetch_id,
        raw_sha256=raw_sha, mode=mode, extra=dict(extra))


def observations_from_live_gold_rate(raw: Mapping[str, Any], *, fetch_id: RecordId, fetched_at: UtcStr,
                                     mode: RunMode = "live",
                                     page_fetch_ids: Mapping[str, RecordId] | None = None
                                     ) -> tuple[list[Observation], list[Problem]]:
    """Pure mapping of a live_gold_rate v3 result to rows: gold.pk.rwp.tt_bar.tola_24k buy/sell,
    gold.pk.rwp.rawa.tola_24k buy/sell, gold.world.spot.usd_oz spot, fx.usdpkr.open_market buy/sell. A null value gives
    no row and a problem; status error gives no rows. Tested on tests/fixtures/prices/live_gold_rate-v3-2026-10-27.json.

    page_fetch_ids (optional): the FetchLog id of each page the tool read ('local_pkr', 'international_usd', ...), so
    each row points at the fetch of the page it came from; fetch_id is used otherwise."""
    tool = "live_gold_rate"
    problems: list[Problem] = _passthrough(raw.get("warnings"), tool) + _passthrough(raw.get("errors"), tool, True)
    status = raw.get("status")
    if status not in ("success", "partial"):
        problems.append(problem("SOURCE_FAILED", f"Your live gold rate tool returned status {status!r}; no prices "
                                                 "were stored.", source=tool))
        return [], problems
    version = str(raw.get("schema_version") or "")
    if not version.startswith("3."):
        problems.append(problem("UNKNOWN_VALUE", f"Your live gold rate tool returned contract {version!r}, not 3.x; "
                                                 "nothing was read.", field="schema_version", source=tool))
        return [], problems
    pages = dict(page_fetch_ids or {})
    raw_sha = content_hash(raw)
    meta = {"tool_status": status, "tool_schema_version": version, "tool_retrieved_at": raw.get("retrieved_at"),
            "read_mode": raw.get("read_mode")}
    rows: list[Observation] = []

    def null(field: str) -> None:
        problems.append(problem("UNKNOWN_VALUE", f"Your live gold rate tool gave no value for {field}; no row "
                                                 "was stored (never guessed).", field=field, source=tool))

    def src_time(text: Any, field: str) -> str | None:
        ts, p = parse_source_time(text, source=tool, field=field)
        if p is not None:
            problems.append(p)
        return ts

    # Local TT-bar and Rawa (pakgold), with pakgold's own local confirmation time.
    local = raw.get("local") or {}
    if local.get("status") == "available":
        ts = src_time(local.get("source_updated_at"), "local.source_updated_at")
        confirmed = local.get("base_confirmed_at")
        flags = []
        confirmed_ts, _ = parse_source_time(confirmed)
        if confirmed_ts is None or karachi_date(confirmed_ts) != karachi_date(fetched_at):
            flags.append("not_confirmed_today")
        if ts is None:
            flags.append("no_timezone")
        extra = {**meta, "base_confirmed_at": confirmed, "market": local.get("market"),
                 "timestamp_kind": local.get("timestamp_kind"), "pricing_method": local.get("pricing_method")}
        for block, name in (("tt_bar", TT_BAR), ("rawa", RAWA)):
            b = local.get(block) or {}
            if str(b.get("purity_karat")) != "24" or b.get("unit") != "tola":
                problems.append(problem("UNIT_SUSPECT", f"local.{block} is not 24K per tola; not stored.",
                                        field=f"local.{block}", source=tool))
                continue
            for side in ("buy", "sell"):
                v = _value(b.get(side))
                if v is None:
                    null(f"local.{block}.{side}")
                    continue
                rows.append(_obs(name=name, side=side, value=v, unit="PKR/tola", source_id="src_pakgold", tool=tool,
                                 source_ts=ts, fetched_at=fetched_at, fetch_id=pages.get("local_pkr", fetch_id),
                                 raw_sha=raw_sha, mode=mode, flags=flags, extra=extra, asset=ASSET_LOCAL,
                                 session=True))
        # The open-market dollar from the same pakgold page.
        fx = (raw.get("fx") or {}).get("pakgold_open_market") or {}
        for side in ("buy", "sell"):
            v = _value(fx.get(side))
            if v is None:
                null(f"fx.pakgold_open_market.{side}")
                continue
            rows.append(_obs(name=FX_OPEN, side=side, value=v, unit="PKR/USD", source_id="src_pakgold", tool=tool,
                             source_ts=ts, fetched_at=fetched_at, fetch_id=pages.get("local_pkr", fetch_id),
                             raw_sha=raw_sha, mode=mode, flags=[f for f in flags if f == "no_timezone"],
                             extra={**meta, "fx_source": "pakgold_open_market"}, asset=None, session=False))
    else:
        problems.append(problem("SOURCE_FAILED", "Your live gold rate tool has no local (pakgold) prices this time.",
                                field="local", source=tool))

    # World spot (livepriceofgold, or the tool's own fallback page), with pakgold's USD card as a cross-check.
    intl = raw.get("international") or {}
    if intl.get("status") == "available":
        page = intl.get("source") or "international_usd"
        source_id = "src_pakgold" if page == "local_pkr" else "src_livepriceofgold"
        ts = src_time(intl.get("source_updated_at"), "international.source_updated_at")
        v = _value(intl.get("spot"))
        if str(intl.get("unit")) != "troy_ounce" or intl.get("currency") != "USD":
            problems.append(problem("UNIT_SUSPECT", "international spot is not USD per troy ounce; not stored.",
                                    field="international", source=tool))
        elif v is None:
            null("international.spot")
        else:
            cross = raw.get("international_cross_check") or {}
            rows.append(_obs(name=WORLD, side="spot", value=v, unit="USD/oz", source_id=source_id, tool=tool,
                             source_ts=ts, fetched_at=fetched_at, fetch_id=pages.get(page, fetch_id), raw_sha=raw_sha,
                             mode=mode, flags=[] if ts else ["no_timezone"],
                             extra={**meta, "page": page, "timestamp_kind": intl.get("timestamp_kind"),
                                    "cross_check": {k: cross.get(k) for k in ("spot", "source", "source_updated_at")}},
                             asset=None, session=False))
    else:
        problems.append(problem("SOURCE_FAILED", "Your live gold rate tool has no world spot this time.",
                                field="international", source=tool))
    return rows, problems


def observations_from_sarafa_card(raw: Mapping[str, Any], *, fetch_id: RecordId, fetched_at: UtcStr,
                                  mode: RunMode = "live") -> tuple[list[Observation], list[Problem]]:
    """Pure mapping of an association_rate (sarafa.pk) v2 result to one gold.pk.khi.sarafa_card.tola_24k level row.
    Tested on tests/fixtures/prices/association_rate-v2-2026-10-27.json (Rs 418,800 on 27 Oct)."""
    tool = "association_rate"
    problems: list[Problem] = []
    if raw.get("status") != "success":
        err = raw.get("error") or {}
        if err.get("code"):
            problems += _passthrough([err], tool, True)
        problems.append(problem("SOURCE_FAILED", f"Your sarafa.pk tool returned status {raw.get('status')!r}; no "
                                                 "price was stored.", source=tool))
        return [], problems
    version = str(raw.get("schema_version") or "")
    if not version.startswith("2."):
        problems.append(problem("UNKNOWN_VALUE", f"Your sarafa.pk tool returned contract {version!r}, not 2.x; "
                                                 "nothing was read.", field="schema_version", source=tool))
        return [], problems
    if raw.get("unit") != "tola" or str(raw.get("purity_karat")) != "24" or raw.get("currency") != "PKR":
        problems.append(problem("UNIT_SUSPECT", "The sarafa.pk card is not 24K PKR per tola; not stored.",
                                field="price", source=tool))
        return [], problems
    v = _value(raw.get("price"))
    if v is None:
        problems.append(problem("UNKNOWN_VALUE", "The sarafa.pk card has no price; nothing was stored.",
                                field="price", source=tool))
        return [], problems
    ts, p = parse_source_time(raw.get("source_updated_at"), source=tool, field="source_updated_at")
    flags = []
    if p is not None:
        problems.append(p)
        if p.code == "NO_TIMEZONE":
            flags.append("no_timezone")
    extra = {"tool_schema_version": version, "tool_retrieved_at": raw.get("retrieved_at"),
             "source_updated_at_text": raw.get("source_updated_at"),
             "source_data_timestamp": raw.get("source_data_timestamp"), "city": raw.get("city"),
             "pathoor_price_per_tola": raw.get("pathoor_price_per_tola")}
    row = _obs(name=SARAFA, side="level", value=v, unit="PKR/tola", source_id="src_sarafa_pk", tool=tool,
               source_ts=ts, fetched_at=fetched_at, fetch_id=fetch_id, raw_sha=content_hash(raw), mode=mode,
               flags=flags, extra=extra, asset=ASSET_LOCAL, session=True)
    return [row], problems


# ------------------------------------------------------------------ redirects inside your tools

class ToolRedirectGuard(urllib.request.HTTPRedirectHandler):
    """Your tools call urllib's urlopen, which would follow a redirect to any host; robots.txt is checked only for the
    pages listed above. While a tool runs, this handler is installed as urllib's default opener (the tool's code is
    not changed): a redirect to another host, or off HTTPS, is not followed (urllib then raises an HTTPError with the
    3xx status, which your tool reports as HTTP_ERROR) and is recorded, so the page's values are never stored
    (review finding 13). Same-host HTTPS redirects are followed as before."""

    def __init__(self) -> None:
        super().__init__()
        self.refused: list[tuple[str, str]] = []

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401 (urllib's signature)
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if new.scheme != "https" or (new.hostname or "").lower() != (old.hostname or "").lower():
            self.refused.append((req.full_url, newurl))
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@contextlib.contextmanager
def guarded_urlopen() -> Iterator[ToolRedirectGuard]:
    """Install ToolRedirectGuard as urllib's default opener for the duration, then put the previous one back."""
    guard = ToolRedirectGuard()
    previous = getattr(urllib.request, "_opener", None)
    urllib.request.install_opener(urllib.request.build_opener(guard))
    try:
        yield guard
    finally:
        urllib.request.install_opener(previous)


def _page_of(url: str, pages: Mapping[str, tuple[str, str]]) -> str | None:
    for key, (page_url, _sid) in pages.items():
        if urlsplit(page_url)._replace(fragment="") == urlsplit(url)._replace(fragment=""):
            return key
    host = (urlsplit(url).hostname or "").lower()
    return next((k for k, (u, _s) in pages.items() if (urlsplit(u).hostname or "").lower() == host), None)


# ------------------------------------------------------------------ the collectors

class _ToolCollector:
    """Shared run of one of your tools: registry and robots checks for every page, then one call, one FetchLog per
    page the tool read (from the tool's own per-page report when it gives one)."""
    name = ""
    feed_id = ""
    pages: Mapping[str, tuple[str, str]] = {}
    user_agent = ""
    tool_file = ""
    tool_fn = ""

    def __init__(self, tool: ToolFn | None = None):
        self._tool = tool
        self.pending_states: list[tuple[str, str, dict]] = []

    def _get_tool(self, ctx: CollectContext) -> ToolFn:
        if self._tool is None:
            self._tool = load_user_tool(ctx.settings.tools_dir, self.tool_file, self.tool_fn)
        return self._tool

    def _map(self, raw: Mapping[str, Any], fetch_ids: Mapping[str, RecordId], fetched_at: UtcStr,
             mode: RunMode) -> tuple[list[Observation], list[Problem]]:
        raise NotImplementedError

    def _page_reports(self, raw: Mapping[str, Any]) -> Mapping[str, Mapping[str, Any]]:
        return {}

    def collect(self, ctx: CollectContext) -> CollectResult:
        reg = ctx.registries
        feed = reg.feed(self.feed_id)
        if not feed_active(feed, reg):
            return CollectResult(fetch_logs=(refused_log(feed=feed or {"feed_id": self.feed_id, "source_id": "unknown"},
                                                         url=None, collector=self.name, verdict=None, clock=ctx.clock,
                                                         registries=reg, outcome="source_inactive"),))
        until = backoff_until(ctx.store, self.feed_id, ctx.clock.now())
        if until is not None:      # a page answered 429 recently: the tool is not run until the back-off passes
            return CollectResult(fetch_logs=(backoff_log(feed=feed, url=None, collector=self.name, until=until,
                                                         clock=ctx.clock, registries=reg),))
        # robots.txt (and pauses) for every page, for our user agent and the tool's own; any refusal → no tool run.
        for _key, (url, source_id) in self.pages.items():
            verdict = ctx.robots.check(url, source_id, user_agents=(self.user_agent,))
            if not verdict.allowed:
                log = refused_log(feed={**feed, "source_id": source_id}, url=url, collector=self.name,
                                  verdict=verdict, clock=ctx.clock, registries=reg)
                return CollectResult(fetch_logs=(log,), problems=(log.problem,) if log.problem else ())
        started = ctx.clock.now()
        tool = self._get_tool(ctx)
        with guarded_urlopen() as guard:
            try:
                raw = tool()
                failure = None
            except Exception as e:  # noqa: BLE001 (your tool failing is logged, never guessed)
                raw, failure = None, f"Your {self.name} tool failed: {type(e).__name__}: {str(e)[:200]}"
        finished = ctx.clock.now()
        fetched_at = to_utc_str(finished)
        mode = run_mode(ctx.settings)
        fetch_ids = {key: new_id("fch", started) for key in self.pages}
        if raw is None or not isinstance(raw, Mapping):
            msg = failure or f"Your {self.name} tool returned nothing usable."
            logs = tuple(FetchLog(fetch_id=fetch_ids[k], feed_id=feed["feed_id"], source_id=sid, collector=self.name,
                                  url=url, started_at=to_utc_str(started), finished_at=fetched_at,
                                  outcome="bad_content", problem=problem("SOURCE_FAILED", msg, source=sid, reg=reg))
                         for k, (url, sid) in self.pages.items())
            return CollectResult(fetch_logs=logs, problems=tuple(lg.problem for lg in logs if lg.problem))
        rows, problems = self._map(raw, fetch_ids, fetched_at, mode)
        reports = self._page_reports(raw)
        redirected: dict[str, str] = {}
        for old_url, new_url in guard.refused:
            key = _page_of(old_url, self.pages)
            if key is not None:
                redirected.setdefault(key, new_url)
        if redirected:   # never store a value from a page that tried to send the tool to another host
            bad_ids = {fetch_ids[k] for k in redirected}
            rows = [o for o in rows if o.fetch_id not in bad_ids]
        logs = []
        any_429 = False
        for key, (url, source_id) in self.pages.items():
            rep = reports.get(key) or {}
            err = rep.get("error") or {}
            code = err.get("code") if isinstance(err, Mapping) else None
            status = rep.get("http_status")
            outcome = "ok" if not code else _TOOL_ERROR_OUTCOME.get(code, "bad_content")
            if code == "HTTP_ERROR" and status == 429:
                outcome = "rate_limited"
                any_429 = True
            if code and status in BLOCK_STATUSES:
                ctx.robots.report_block(source_id, url, status)
            prob = None if not code else problem(
                "SOURCE_FAILED", f"{url} failed in your tool: {code} ({err.get('message', '')}).", source=source_id,
                reg=reg)
            if key in redirected:
                outcome = "bad_content"
                target = http_strip(redirected[key])
                prob = problem("SOURCE_FAILED", f"{url} redirected your tool to another host ({target}); the "
                                                "redirect was not followed and nothing from this page was stored.",
                               source=source_id, reg=reg)
                problems.append(prob)
            logs.append(FetchLog(
                fetch_id=fetch_ids[key], feed_id=feed["feed_id"], source_id=source_id, collector=self.name, url=url,
                started_at=to_utc_str(started), finished_at=fetched_at, outcome=outcome,  # type: ignore[arg-type]
                http_status=status if isinstance(status, int) else None, problem=prob))
        note_rate_limit(self.pending_states, feed, ctx.store, finished, 429 if any_429 else 200, None)
        return CollectResult(observations=tuple(rows), fetch_logs=tuple(logs), problems=tuple(problems))


class LiveGoldRateCollector(_ToolCollector):
    """Collector 'live_gold_rate' (feeds.json feed_live_gold_rate). tool: injectable; default load_user_tool(...)."""
    name = "live_gold_rate"
    feed_id = "feed_live_gold_rate"
    pages = LIVE_GOLD_RATE_PAGES
    user_agent = LIVE_GOLD_RATE_UA
    tool_file = LIVE_GOLD_RATE_FILE
    tool_fn = LIVE_GOLD_RATE_FN

    def __init__(self, tool: ToolFn | None = None):
        super().__init__(tool)

    def _map(self, raw, fetch_ids, fetched_at, mode):
        return observations_from_live_gold_rate(raw, fetch_id=fetch_ids["local_pkr"], fetched_at=fetched_at,
                                                mode=mode, page_fetch_ids=fetch_ids)

    def _page_reports(self, raw):
        return raw.get("sources") or {}

    def collect(self, ctx: CollectContext) -> CollectResult:
        return super().collect(ctx)


class SarafaCardCollector(_ToolCollector):
    """Collector 'association_rate' (feeds.json feed_sarafa_card): your sarafa.pk card tool."""
    name = "association_rate"
    feed_id = "feed_sarafa_card"
    pages = SARAFA_CARD_PAGES
    user_agent = SARAFA_CARD_UA
    tool_file = SARAFA_CARD_FILE
    tool_fn = SARAFA_CARD_FN

    def __init__(self, tool: ToolFn | None = None):
        super().__init__(tool)

    def _map(self, raw, fetch_ids, fetched_at, mode):
        return observations_from_sarafa_card(raw, fetch_id=fetch_ids["sarafa"], fetched_at=fetched_at, mode=mode)

    def _page_reports(self, raw):
        return {"sarafa": {"error": raw.get("error")}} if raw.get("status") != "success" else {}

    def collect(self, ctx: CollectContext) -> CollectResult:
        return super().collect(ctx)
