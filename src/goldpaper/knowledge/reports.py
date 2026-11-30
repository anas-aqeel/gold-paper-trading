"""The prices, news, macro and voices tool Reports and the helpers the brief, readers, write tools and ledger share.
Tools give no opinion; 'failed' is never 'nothing found'; every row passes the gate at the cutoff."""

from __future__ import annotations

import logging
import operator
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo

from goldpaper.config import RULES, Rules
from goldpaper.contracts import Registries, assert_valid, content_hash, covers, dec, dec_str, problem
from goldpaper.data.checks import ASSET, FX as FX_SERIES, RAWA, SARAFA, TT_BAR as TT_SERIES, WORLD_SERIES as _W
from goldpaper.data.collectors import macro
from goldpaper.data.collectors.news import NEWS_FEED_KINDS
from goldpaper.data.collectors.prices import INTERBANK
from goldpaper.data.collectors.voices import VOICES, is_voice
from goldpaper.data.db import SqliteStoreReader, read_article
from goldpaper.data.dedupe import group_stories
from goldpaper.ids import new_id
from goldpaper.knowledge.gate import news_gate, observation_gate, readable, record_gate
from goldpaper.timeutil import PKT, Clock, fmt_day, fmt_pkt, karachi_date, parse_utc, pkt_at, to_pkt, to_utc_str
from goldpaper.types import (Cutoff, FetchLog, NewsItem, Observation, PendingRecord, PriceQuote, RunRef, RunState,
                             StoredRecord)

log = logging.getLogger("goldpaper.reports")

WORLD_SERIES = _W[0]
KITCO_SPOT = "gold.world.spot.usd_oz.kitco"
OK_FETCH = ("ok", "not_modified")
SERIES_LABELS = {
    TT_SERIES: "TT-bar (Rawalpindi/Islamabad)",
    RAWA: "Rawa (Rawalpindi/Islamabad)",
    SARAFA: "sarafa.pk Karachi card",
    WORLD_SERIES: "World spot",
    FX_SERIES: "Open-market dollar",
    INTERBANK: "SBP interbank dollar",
    "rates.us.yield_3m": "US 3-month Treasury yield",
    "rates.us.yield_1y": "US 1-year Treasury yield",
    "rates.us.yield_10y": "US 10-year Treasury yield",
    "rates.us.real_yield_10y": "US 10-year real yield",
    macro.DXY: "Dollar index (DXY formula, ECB rates)",
    macro.COT: "COMEX gold managed money (CFTC)",
}
DISPLAY_ORDER = (TT_SERIES, WORLD_SERIES, FX_SERIES, RAWA, SARAFA)
UNIT_FORMATS = {"pct": "{:.2f}%", "index": "{:.2f}", "contracts": "{:,.0f} contracts"}
MOVE_CATEGORIES = ("local.pk.gold_market", "technicals")   # an event run on a price move or price wake-up asks them
EVENT_CATEGORY = {"fomc": "macro.us.monetary_policy", "us_cpi": "macro.us.inflation", "us_jobs": "macro.us.labour",
                  "sbp_mpc": "local.pk.monetary_policy", "holiday": "local.pk.market_calendar"}
HORIZONS = (("days", 7), ("weeks", 28), ("months", 91))
VOICE_DAYS, VOICE_ITEMS, ODDS_DAYS, SURVEY_DAYS = 14, 3, 7, 400
LADDER_AT = tuple(Decimal(q) for q in ("0.9", "0.75", "0.5", "0.25", "0.1"))
LADDERS = {  # an "above X" series: (title, what settles when, strike format)
    "odds.gold.kalshi": ("Kalshi: gold's next close in bands", "gold's close (world price, $ an ounce) at {}",
                         lambda x: f"${x:,.0f}"),
    "odds.fed.kalshi": ("Kalshi: the Fed's next decision in bands", "the Fed's upper rate bound after its next "
                        "meeting (settles {})", lambda x: f"{x:.2f}%")}
VOICES_NOTE = "Voices are opinions: weigh each by its record and bias, never a reason alone for a direction."
OPS = {"gt": operator.gt, "ge": operator.ge, "lt": operator.lt, "le": operator.le}   # a watch test's comparisons
OPPOSING = Decimal("0.6")   # a specialist's chance at or above this, against a call, is dissent to answer
BCP47 = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})*")   # an evidence's language; GDELT gives names ("spanish")
TECHNICALS = "technicals"   # price only; its chances are which of its levels comes first, kept out of the map

ArticleText = Callable[[NewsItem], "str | None"]


@dataclass(frozen=True, slots=True)
class Scope:
    """The categories a caller's readers serve: a specialist's own (`trees`, each with all under it, and parent `tags`
    exactly); for the predictor (own False) every other one, a parent of an owned category too."""
    trees: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    own: bool = True

    def keeps(self, code: str) -> bool:
        hit = code in self.tags or any(covers(t, code) for t in self.trees)
        return hit if self.own else not (hit or any(covers(code, t) for t in self.trees))

    def any(self, codes: Iterable[str]) -> bool:
        return any(self.keeps(c) for c in codes)


def trimmed_mean(chances: Sequence[Mapping[str, str]]) -> dict[str, str] | None:
    """Up, flat and down averaged without each one's highest and lowest (from 3 views on), then scaled to sum to 1."""
    if not chances:
        return None
    trim, mean = len(chances) >= 3, {}
    for k in ("up", "flat", "down"):
        xs = sorted(Decimal(c[k]) for c in chances)[trim:len(chances) - trim]
        mean[k] = sum(xs) / len(xs)
    return {k: str((v / sum(mean.values())).quantize(Decimal("0.0001"))) for k, v in mean.items()}


def scoped(reg: Registries, codes: Iterable[str], scope: Scope) -> list[str]:
    """Every active category under `codes` that the scope keeps."""
    return [x for x in sorted(reg.active(reg.categories, "code")) if any(covers(s, x) for s in codes)
            and scope.keeps(x)]


def askable(reg: Registries, scope: Scope) -> list[str]:
    """The tool producers a caller kept to `scope` may ask: prices always, the others when they serve its categories."""
    return [p for p in ("prices", "macro", "technicals", "news", "voices")
            if p == "prices" or scoped(reg, reg.card(p, "tool")["categories"], scope)]


def card_scope(card: Mapping[str, Any]) -> Scope:
    """A specialist's own categories, from its card."""
    return Scope(trees=tuple(card["categories"]), tags=tuple(card.get("parent_tags", ())))


def cut(text: str | None, limit: int) -> str | None:
    if text is None or len(text) <= limit:
        return text
    head = text[: limit - 1]
    return (head.rsplit(" ", 1)[0] if " " in head else head) + "…"


def fmt_amount(value: Decimal | str, unit: str) -> str:
    d = Decimal(value)
    if unit in UNIT_FORMATS:
        return UNIT_FORMATS[unit].format(d)
    if unit == "USD/oz":
        return f"${d:,.2f}/oz"
    return f"Rs {d:,.0f}" if unit != "PKR/USD" and d == d.to_integral_value() else f"Rs {d:,.2f}"


def fmt_rs(value: Any, signed: bool = False) -> str:
    d = dec(value)
    return ("-" if d < 0 else "+" if signed and d > 0 else "") + fmt_amount(abs(d), "PKR")


def fmt_pct(p: Any) -> str:
    return f"{(Decimal(str(p)) * 100).quantize(Decimal(1))}%"


def flat_band(sell: Any, buy: Any, packing: Decimal) -> tuple[Decimal, Decimal]:
    """The one flat band every view is scored on: the TT-bar sell − buy + packing, in rupees and in percent of the
    TT-bar buy (to 2 places)."""
    rs = dec(sell) - dec(buy) + packing
    return rs, (rs / dec(buy) * 100).quantize(Decimal("0.01"))


def article_text_loader(articles_dir: Path) -> ArticleText:
    return lambda item: read_article(Path(articles_dir), item.text_ref)


def body_hash(stored: StoredRecord) -> str:
    return content_hash(stored.body)


def side_word(side: str | None) -> str:
    return "" if side in ("spot", "level", None) else f"{side} "


def series_label(name: str, side: str | None) -> str:
    """'TT-bar (Rawalpindi/Islamabad) sell'; a spot or level series by its name only."""
    return f"{SERIES_LABELS.get(name, name)} {side_word(side)}".strip()


def quote_words(q: PriceQuote) -> str:
    extra = [f.replace("_", " ") for f in q.flags if f in ("market_closed", "not_confirmed_today", "no_timezone",
                                                           "wide_bound")]
    return ", ".join([fmt_amount(q.value, q.unit), f"read {fmt_pkt(q.observed_at)}", q.status] + extra)


def source_name(registries: Registries, source_id: str | None) -> str:
    return (registries.source(source_id) or {}).get("name", source_id) if source_id else "unknown"


def _p(code: str, message: str, registries: Registries, **kw: Any) -> dict:
    return problem(code, message, reg=registries, **kw).contract()


def _failed_warnings(registries: Registries, failed: Sequence[dict], partly: Sequence[tuple[str, str]]) -> list[dict]:
    return [_p("SOURCE_FAILED", f"{source_name(registries, f['source'])}: {f['error']}", registries,
               source=f["source"]) for f in failed] + [_p("SOURCE_FAILED", m, registries, source=s) for s, m in partly]


def price_series(registries: Registries) -> list[tuple[str, str]]:
    card = registries.card("prices") or {"metrics": []}
    names = sorted(card["metrics"], key=lambda n: DISPLAY_ORDER.index(n) if n in DISPLAY_ORDER else len(DISPLAY_ORDER))
    return [(n, s) for n in names if (m := registries.metric(n)) and m.get("status") == "active" for s in m["sides"]]


def readable_latest(store: SqliteStoreReader, state: RunState, name: str, side: str,
                    observed_by: str | None = None, usable: bool = False) -> Observation | None:
    """usable: never a suspect reading (scoring)."""
    c = state.cutoff
    o = store.latest_observation(name, side, stored_by=c.as_of, observed_by=min(observed_by or c.as_of, c.as_of),
                                 mode="live", usable=usable)
    return o if o is not None and readable(observation_gate(o), c.gate_run()) else None


def price_quote(obs: Observation, slot: str) -> PriceQuote:
    """The reading as a run sees it: 'failed' when the run's collection, from its slot on, did not read it."""
    return PriceQuote(observation_id=obs.observation_id, name=obs.name, side=obs.side, value=obs.value, unit=obs.unit,
                      source_id=obs.source_id, observed_at=obs.observed_at, flags=tuple(obs.flags),
                      status="failed" if obs.fetched_at < slot else obs.status)


def readable_quotes(state: RunState, store: SqliteStoreReader, *, registries: Registries
                    ) -> list[tuple[str, str, Observation | None, PriceQuote | None]]:
    out = []
    for name, side in price_series(registries):
        o = readable_latest(store, state, name, side)
        out.append((name, side, o, price_quote(o, state.cutoff.slot) if o else None))
    return out


def kitco_check(store: SqliteStoreReader, state: RunState) -> str | None:
    """Kitco's gold quote against world spot, when this run's collection read both (a check; never world spot)."""
    k, w = (readable_latest(store, state, name, "spot") for name in (KITCO_SPOT, WORLD_SERIES))
    if not (k and w and min(k.fetched_at, w.fetched_at) >= state.cutoff.slot):
        return None
    gap = (dec(k.value) / dec(w.value) - 1) * 100
    return (f"{fmt_amount(k.value, k.unit)} (read {fmt_pkt(k.observed_at)}), {gap:+.2f}% vs world spot "
            f"{fmt_amount(w.value, w.unit)} (read {fmt_pkt(w.observed_at)})")


def evidence_from_observation(obs: Observation, *, evidence_id: str, registries: Registries) -> dict:
    s = registries.source(obs.source_id) or {}
    return {"evidence_id": evidence_id, "kind": "data_feed", "source_id": obs.source_id,
            "source_name": s.get("name", obs.source_id), "url": s.get("url"), "title": None, "author": None,
            "language": None, "published_at": None, "fetched_at": obs.fetched_at, "available_at": obs.fetched_at,
            "excerpt": None, "content_hash": obs.raw_sha256, "document_ref": None, "reliability": s.get("reliability")}


def metric_from_observation(obs: Observation, quote: PriceQuote | None, *, metric_id: str, evidence_id: str,
                            registries: Registries) -> dict:
    m = registries.metric(obs.name) or {"scale": 4, "unit": obs.unit}
    return {"metric_id": metric_id, "name": obs.name, "side": obs.side,
            "value": dec_str(obs.value, int(m.get("scale", 4))), "unit": m.get("unit", obs.unit),
            "session_date": None,
            "observed_at": obs.source_ts, "available_at": obs.available_at,
            "status": quote.status if quote else obs.status, "change": None, "evidence_id": evidence_id,
            "raw_ref": f"fetch/{obs.fetch_id}" if obs.fetch_id else None, "extensions": {}}


def report_shell(card: Mapping[str, Any], request: Mapping[str, Any], state: RunState, clock: Clock) -> dict:
    now, c = to_utc_str(clock.now()), state.cutoff
    return {
        "contract": "report", "schema_version": "1.0", "report_id": new_id("rpt", clock.now()), "asset": ASSET,
        "producer": {"name": card["name"], "kind": card["kind"], "version": card["version"],
                     "implementation": card["implementation"], "model": None,
                     "prompt_ref": None, "code_ref": None},
        "request": dict(request),
        "run": {"run_id": new_id("run", clock.now()), "parent_run_id": c.run_id, "root_run_id": c.root_run_id,
                "mode": c.mode, "session_id": None, "started_at": now, "finished_at": now},
        "created_at": now, "as_of": c.as_of, "stored_at": now, "status": "empty", "status_reason": None,
        "summary": "", "findings": [], "metrics": [],
        "evidence": [], "children": [], "coverage": {"categories": [], "sources_ok": [], "sources_failed": [],
                                                     "gaps": []},
        "warnings": [], "errors": [], "extensions": {},
    }


def tool_finding(clock: Clock, kind: str, category: str, title: str, statement: str, available_at: str,
                 occurred_at: str | None = None) -> dict:
    """A finding a tool's rules state, without judgement: an analysis of stored rows or a scheduled event."""
    return {"finding_id": new_id("fnd", clock.now()), "type": kind, "category": category, "also_categories": [],
            "title": cut(title, 160), "statement": cut(statement, 700), "occurred_at": occurred_at,
            "published_at": None, "available_at": available_at, "valid_until": None, "entities": [], "impact": None,
            "confidence": None, "importance": None, "assigned_by": "rules", "evidence_ids": [], "metric_ids": [],
            "derived_from": [], "scenario_tags": [], "extensions": {}}


def _pending(report: dict) -> PendingRecord:
    assert_valid(report, "report")
    r = report["run"]
    return PendingRecord(record_type="report", record_id=report["report_id"], body=report,
                         run=RunRef(run_id=r["run_id"], root_run_id=r["root_run_id"], mode=r["mode"]),
                         as_of=report["as_of"])


def _price_warnings(label: str, side: str, obs: Observation, quote: PriceQuote, field: str,
                    registries: Registries) -> list[dict]:
    kw = {"field": field, "source": obs.source_id}
    out = []
    if obs.source_ts is None and "no_timezone" in obs.flags:
        out.append(_p("NO_TIMEZONE", f"{label}: the source gave a time with no time zone; value time left null.",
                      registries, field=f"{field}.observed_at", source=obs.source_id))
    if quote.status == "failed":
        out.append(_p("SOURCE_FAILED", f"{label} {side} was not read by this run's collection (last read "
                                       f"{fmt_pkt(quote.observed_at)}).", registries, **kw))
    if "wide_bound" in quote.flags:
        out.append(_p("UNIT_SUSPECT", f"{label} {side} is more than 10% from parity: it may be the wrong unit.",
                      registries, **kw))
    return out


def prices_report(state: RunState, store: SqliteStoreReader, *, registries: Registries, clock: Clock,
                  request: Mapping[str, Any]) -> PendingRecord:
    card = registries.card("prices")
    r = report_shell(card, request, state, clock)
    evidence: dict[tuple[str, str | None], dict] = {}
    lines: dict[str, list[str]] = {}
    for name, side, obs, quote in readable_quotes(state, store, registries=registries):
        label = SERIES_LABELS.get(name, name)
        if obs is None or quote is None:
            if name in card["metrics"]:
                r["coverage"]["gaps"].append(f"No {label} {side} reading was stored by the cutoff.")
            continue
        ev = evidence.setdefault((obs.source_id, obs.fetch_id), evidence_from_observation(
            obs, evidence_id=new_id("evd", clock.now()), registries=registries))
        r["metrics"].append(metric_from_observation(obs, quote, metric_id=new_id("met", clock.now()),
                                                    evidence_id=ev["evidence_id"], registries=registries))
        r["warnings"] += _price_warnings(label, side, obs, quote, f"metrics[{len(r['metrics']) - 1}]", registries)
        lines.setdefault(label, []).append(f"{side_word(side)}{quote_words(quote)}")
    if check := kitco_check(store, state):
        lines["Kitco check"] = [check]
    r["evidence"] = list(evidence.values())
    r["coverage"]["sources_ok"] = list(dict.fromkeys(e["source_id"] for e in r["evidence"]))
    r["findings"] = [f for f in [_premium(state, store, clock)] if f]
    if not r["metrics"]:
        r.update(status="failed", status_reason="No price was readable at the cutoff.", warnings=[],
                 summary="Prices unavailable: nothing was stored by the cutoff. This is not the same as 'no change'.",
                 errors=[_p("ALL_SOURCES_FAILED", "No price series had a reading stored by the cutoff.", registries)])
    else:
        r["status"] = "partial" if r["coverage"]["gaps"] else "complete"
        r["status_reason"] = "; ".join(r["coverage"]["gaps"])[:500] or None
        r["summary"] = cut(" ".join(f"{label}: {'; '.join(ls)}." for label, ls in lines.items()), 1500)
    return _pending(r)


def _premium(state: RunState, store: SqliteStoreReader, clock: Clock) -> dict | None:
    """The TT-bar's premium over parity on the last day both have a daily close, as the long view counts it."""
    from goldpaper.knowledge import analysis as an     # local import: analysis imports this module
    pts = {s: an.points(store, state.cutoff, s) for s in ("tt_bar_buy", "tt_bar_sell", "parity")}
    if not all(pts.values()) or len({p[-1].day for p in pts.values()}) > 1:
        return None
    par, day = pts["parity"][-1].value, pts["parity"][-1].day

    def gap(side: str) -> str:
        v = pts[f"tt_bar_{side}"][-1].value
        return f"TT-bar {side} {fmt_rs(v)} is {fmt_rs(abs(v - par).quantize(Decimal(1)))} " \
               f"({dec_str(abs(v - par) / par * 100, 2)}%) {'above' if v >= par else 'below'} parity"
    return tool_finding(clock, "analysis", "local.pk.gold_market", "TT-bar premium over parity",
                        f"{gap('buy')}; {gap('sell')}. Parity {fmt_rs(par.quantize(Decimal(1)))} on {fmt_day(day)}: "
                        "world spot × the open-market dollar mid (else the interbank dollar) × 0.375 tola an ounce.",
                        state.cutoff.as_of)


def news_feed(feed: Mapping[str, Any]) -> bool:
    return feed["kind"] in NEWS_FEED_KINDS and not is_voice(feed)


def feed_coverage(store: SqliteStoreReader, registries: Registries, cutoff: Cutoff,
                  keep: Callable[[Mapping[str, Any]], bool] = news_feed
                  ) -> tuple[list[str], list[dict], list[tuple[str, str]]]:
    """(sources_ok, sources_failed, partly_failed) of the feeds kept at the cutoff: a source fails when all its feeds
    failed their last fetch or were not fetched by this run's collection (from its slot on)."""
    by_source: dict[str, list[tuple[str, FetchLog | None]]] = {}
    for feed in registries.active_feeds():
        if keep(feed):
            logs = [lg for lg in store.fetch_logs(feed_id=feed["feed_id"], since=cutoff.slot, until=cutoff.as_of)
                    if lg.stored_at <= cutoff.as_of]
            last = max(logs, key=lambda lg: (lg.started_at, lg.stored_at)) if logs else None
            by_source.setdefault(feed["source_id"], []).append((feed["feed_id"], last))
    ok, failed, partly = [], [], []
    for source_id, feeds in by_source.items():
        bad = [(fid, lg) for fid, lg in feeds if lg is None or lg.outcome not in OK_FETCH]
        if len(bad) < len(feeds):
            ok.append(source_id)
            if bad:
                partly.append((source_id, f"{len(bad)} of {len(feeds)} feeds failed at their last fetch: "
                                          + ", ".join(fid for fid, _ in bad)))
        else:
            lg = bad[-1][1]
            why = "not fetched by this run" if lg is None else lg.problem.message if lg.problem else (
                lg.outcome.replace("_", " ") + (f" (HTTP {lg.http_status})" if lg.http_status else ""))
            failed.append({"source": source_id, "error": cut(why, 300)})
    return ok, failed, partly


def default_news_since(store: SqliteStoreReader, as_of: str, rules: Rules) -> str:
    """First stored after the last shown cutoff; the first run gets the last 24 h."""
    return store.last_shown_cutoff(as_of) or to_utc_str(parse_utc(as_of) - timedelta(hours=rules.first_run_news_hours))


def readable_news(store: SqliteStoreReader, state: RunState, *, since: str | None, categories: Sequence[str] | None,
                  query: str | None = None, limit: int = 200, voices: bool = False) -> list[NewsItem]:
    """The voices' items only for their own reader (voices=True), every other item only for the others."""
    c = state.cutoff
    items = (store.news_search(query, stored_by=c.as_of, since=since, limit=limit) if query else
             store.news_first_stored_between(since, c.as_of, mode="live"))
    return [i for i in items if i.categories and (VOICES in i.categories) == voices
            and readable(news_gate(i), c.gate_run())
            and (not categories or any(covers(s, cat) for s in categories for cat in i.categories))]


def last_final(store: SqliteStoreReader, cutoff: Cutoff) -> Mapping[str, Any] | None:
    """The latest final view readable at the cutoff from an earlier run (never the cutoff's own)."""
    return next((r.body for r in reversed(store.records("report")) if r.body["producer"]["name"] == "predictor"
                 and r.body.get("opinion_stage") == "final" and r.body["run"]["root_run_id"] != cutoff.root_run_id
                 and readable(record_gate(r), cutoff.gate_run())), None)


def call_day(thesis: Mapping[str, Any]) -> date | None:
    """A stored call's `by` as a date; None, with a log line, for one that is no date, so one bad record never stops
    the scoreboard or an email."""
    try:
        return date.fromisoformat(thesis["by"])
    except ValueError:
        log.warning("the call's by %r is no date: skipped", thesis["by"])
        return None


def model_time(value: str | None, *, end: bool = False) -> str | None:
    """A model date (YYYY-MM-DD, Karachi: its start, or with end its last second) or zoned date-time as stored UTC;
    ValueError if not real."""
    if not value:
        return None
    if len(value) == 10:
        return to_utc_str(datetime.fromisoformat(value).replace(tzinfo=PKT) + (timedelta(days=1, seconds=-1) if end
                                                                               else timedelta()))
    if len(value) == 16 or (len(value) > 16 and value[16] in "+-Z"):
        value = value[:16] + ":00" + value[16:]
    return to_utc_str(datetime.fromisoformat(value.replace("Z", "+00:00")))


def specialist_firsts(store: SqliteStoreReader, state: RunState) -> dict[str, StoredRecord | None]:
    """Each picked specialist's Report for this run: its first pass's (a failed one gives way to the latest follow-up
    that answered), else (not asked) its latest one."""
    out = {}
    for name, pick in state.picks.items():
        mine = [p for p in state.passes if p["specialist"] == name and p.get("report_id")]
        first = next((p for p in mine if p["kind"] == "first"), None)
        rid = first["report_id"] if first else None if pick["pass"] else pick["last"]
        rec = store.record(rid) if rid else None
        if rec and rec.body["status"] == "failed":
            rec = next((r for p in reversed(mine) if p["kind"] != "first" for r in [store.record(p["report_id"])]
                        if r.body["status"] != "failed"), rec)
        out[name] = rec
    return out


def items_in(store: SqliteStoreReader, state: RunState, scope: Scope, since: str) -> list[NewsItem]:
    """News and voices items in the scope's categories, first stored since `since`, readable at the cutoff."""
    return [i for v in (False, True) for i in readable_news(store, state, since=since, categories=None, voices=v)
            if scope.any(i.categories)]


def good_reports(store: SqliteStoreReader, cutoff: Cutoff, name: str) -> list[StoredRecord]:
    """A specialist's Reports that are not failed, readable at the cutoff (this run's too), oldest first: [-1] is
    its latest."""
    return [r for r in store.records("report") if r.body["producer"]["name"] == name and "continuity" in r.body
            and r.body["status"] != "failed" and readable(record_gate(r), cutoff.gate_run())]


def news_item(store: SqliteStoreReader, item_id: str) -> NewsItem | None:
    """A stored news item by id (its first version)."""
    return next(iter(store.select(NewsItem, "news_item", [("item_id = ?", item_id)], "version")), None)


def live_watch(report: Mapping[str, Any], as_of: str) -> list[dict]:
    """A Report's watch items still open (new or carried) and not expired at as_of."""
    return [w for w in report["continuity"]["watch"] if w["disposition"] in ("new", "carried") and w["until"] > as_of]


def watched(store: SqliteStoreReader, state: RunState, test: Mapping[str, Any], usable: bool = False
            ) -> tuple[Observation, Decimal] | None:
    """A watch test's reading at the cutoff and its value: the latest (level) or its % change since the value in force
    `window` days before (pct_change); None without them. usable: as readable_latest."""
    now = readable_latest(store, state, test["series"], test["side"], usable=usable)
    if now is None or test["measure"] != "pct_change":
        return now and (now, dec(now.value))
    then = readable_latest(store, state, test["series"], test["side"],
                           to_utc_str(parse_utc(now.observed_at) - timedelta(days=test["window"])), usable)
    return (now, (dec(now.value) / dec(then.value) - 1) * 100) if then and dec(then.value) else None


def tripped(store: SqliteStoreReader, state: RunState, test: Mapping[str, Any]) -> bool:
    """A watch test against the stored series at the cutoff, compared by a fixed table; no reading → not tripped."""
    w = watched(store, state, test)
    return w is not None and OPS[test["op"]](w[1], dec(test["threshold"]))


def ordered_story_leads(items: Sequence[NewsItem], rules: Rules) -> list[tuple[NewsItem, tuple[NewsItem, ...], int]]:
    """(lead, others, also reported by N): fresh first, then old, each newest first."""
    groups = group_stories(sorted(items, key=lambda i: (i.first_stored_at, i.item_id), reverse=True), rules)
    leads = sorted(((g.lead, tuple(g.others), g.also_reported_by) for g in groups),
                   key=lambda x: (x[0].first_stored_at, x[0].item_id), reverse=True)
    return [x for x in leads if not x[0].is_old] + [x for x in leads if x[0].is_old]


def publisher(item: NewsItem, registries: Registries) -> str:
    """GDELT results are attributed to their publisher, never GDELT."""
    if item.source_id != "src_gdelt":
        return source_name(registries, item.source_id)
    return (item.url or "").split("//", 1)[-1].split("/", 1)[0] or "unknown publisher"


def evidence_from_news(item: NewsItem, *, evidence_id: str, registries: Registries, text: str | None) -> dict:
    gdelt = item.source_id == "src_gdelt"
    return {"evidence_id": evidence_id, "kind": "article", "source_id": None if gdelt else item.source_id,
            "source_name": publisher(item, registries), "url": item.url,
            "title": cut(item.title, 300), "author": None,
            "language": item.language if BCP47.fullmatch(item.language or "") else None,   # GDELT may name it
            "published_at": item.published_at, "fetched_at": item.fetched_at, "available_at": item.fetched_at,
            "excerpt": cut(text, 600), "content_hash": item.fingerprint, "document_ref": item.item_id,
            "reliability": None}


def _news_finding(lead: NewsItem, others: Sequence[NewsItem], registries: Registries, clock: Clock,
                  article_text: ArticleText | None) -> tuple[dict, list[dict]]:
    texts = {i.item_id: article_text(i) if article_text else None for i in (lead, *others)}
    evs = [evidence_from_news(i, evidence_id=new_id("evd", clock.now()), registries=registries, text=texts[i.item_id])
           for i in (lead, *others)]
    active = set(registries.active(registries.categories, "code"))
    cats = [c for c in lead.categories if c in active]
    finding = {
        "finding_id": new_id("fnd", clock.now()), "type": "event", "category": cats[0] if cats else "other",
        "also_categories": cats[1:6], "title": cut(lead.title, 160),
        "statement": cut(texts[lead.item_id] or lead.title, 700), "occurred_at": None,
        "published_at": lead.published_at, "available_at": lead.fetched_at, "valid_until": None, "entities": [],
        "impact": None, "confidence": None, "importance": None, "assigned_by": "rules",
        "evidence_ids": [e["evidence_id"] for e in evs], "metric_ids": [], "derived_from": [], "scenario_tags": [],
        "extensions": {}}
    return finding, evs


def _news_coverage_into(r: dict, store: SqliteStoreReader, registries: Registries, cutoff: Cutoff,
                        kept: bool) -> tuple:
    ok, failed, partly = feed_coverage(store, registries, cutoff)
    names = [source_name(registries, f["source"]) for f in failed]
    r["coverage"].update(sources_ok=ok, sources_failed=failed)
    r["warnings"] += _failed_warnings(registries, failed, partly)
    if failed and not ok:
        r["coverage"]["gaps"].append("Every news source failed at its last fetch."
                                     + (" These items were stored before that." if kept else ""))
    elif failed:
        r["coverage"]["gaps"].append("Failed: " + ", ".join(names) + ".")
    return ok, failed, partly, names


def news_report(state: RunState, store: SqliteStoreReader, *, registries: Registries, clock: Clock,
                request: Mapping[str, Any], rules: Rules = RULES,
                article_text: ArticleText | None = None) -> PendingRecord:
    """Event findings in the source's words, newest first, at most max_findings; failed feeds → partial."""
    card = registries.card("news", "tool")
    r = report_shell(card, request, state, clock)
    query = (request.get("params") or {}).get("query")
    query = query if isinstance(query, str) and query.strip() else None
    since = request.get("since") or (None if query else default_news_since(store, state.cutoff.as_of, rules))
    cats = list(request.get("categories") or [])
    cap = request.get("max_findings") or card.get("default_max_findings") or rules.reader_news_default
    leads = ordered_story_leads(readable_news(store, state, since=since, categories=cats, query=query), rules)
    for lead, others, _ in leads[:cap]:
        finding, evs = _news_finding(lead, others, registries, clock, article_text)
        r["findings"].append(finding)
        r["evidence"] += evs
    r["warnings"] = [_p("NO_PUBLISH_TIME", "Feed item has no publication time; left null.", registries,
                        field=f"evidence[{i}].published_at", source=e["source_id"])
                     for i, e in enumerate(r["evidence"]) if e["published_at"] is None]
    if len(leads) > cap:
        r["warnings"].insert(0, _p("TRUNCATED", f"Kept the newest {cap} of {len(leads)} stories; ask again with "
                                   "categories or a query for the rest.", registries, field="findings"))
    r["coverage"]["categories"] = cats or list(card.get("categories") or [])
    kept = r["findings"]
    ok, failed, partly, names = _news_coverage_into(r, store, registries, state.cutoff, bool(kept))
    if failed and not ok and not kept:
        r.update(status="failed", status_reason="No source could be read.", warnings=[], evidence=[],
                 summary="News unavailable this cycle: every source failed. This is not the same as 'no news'.",
                 errors=[_p("ALL_SOURCES_FAILED", "Every news source failed; see coverage.sources_failed.",
                            registries)])
        return _pending(r)
    counts = Counter(f["category"] for f in kept)
    parts = [f"{len(kept)} {'story' if len(kept) == 1 else 'stories'} "
             + (f"since {fmt_pkt(since)}" if since else "on request")
             + (f" (of {len(leads)})" if len(leads) > len(kept) else "")]
    parts += [", ".join(f"{n} {c}" for c, n in sorted(counts.items(), key=lambda x: (-x[1], x[0])))] if counts else []
    parts += ["Failed: " + ", ".join(names)] if failed else []
    r["summary"] = cut(". ".join(parts) + ".", 1500)
    r["status"] = "partial" if (failed or partly) else ("complete" if kept else "empty")
    r["status_reason"] = cut("; ".join(r["coverage"]["gaps"] + [m for _, m in partly]), 500) or None
    return _pending(r)


def calendar_events(registries: Registries) -> list[dict]:
    """calendar.json's events at their UTC time, and its holidays (from midnight in Karachi), soonest first."""
    cal = registries.raw["calendar"]
    out = [{"at": to_utc_str(datetime.combine(date.fromisoformat(e["date"]), time.fromisoformat(e["time"]),
                                              ZoneInfo(e["zone"]))), "kind": e["kind"], "name": e["name"],
            "status": e["status"]} for e in cal.get("events", [])]
    out += [{"at": to_utc_str(datetime.combine(date.fromisoformat(h["date"]), time(0), PKT)), "kind": "holiday",
             "name": h["name"], "status": h["status"]} for h in cal["items"]]
    return sorted(out, key=lambda e: e["at"])


def run_start(slot: str, registries: Registries, rules: Rules) -> str:
    """When a run slot starts: the light (last) slot moves to light_run_moved_pkt when a US CPI or jobs release falls
    between the two (18:30 PKT from November to March)."""
    k = to_pkt(slot)
    if f"{k:%H:%M}" != rules.run_slots_pkt[-1]:
        return slot
    moved = to_utc_str(pkt_at(k.date(), rules.light_run_moved_pkt))
    return moved if any(e["kind"] in ("us_cpi", "us_jobs") and slot <= e["at"] < moved
                        for e in calendar_events(registries)) else slot


def _moved(new: Decimal, old: Decimal, unit: str) -> str:
    d = new - old
    return "unchanged" if not d else ("up " if d > 0 else "down ") + fmt_amount(abs(d), unit).replace("%", " points")


def macro_report(state: RunState, store: SqliteStoreReader, *, registries: Registries, clock: Clock,
                 request: Mapping[str, Any]) -> PendingRecord:
    """The latest reading of each macro series with its change since a week before it, and the calendar's events in
    the 91 days after the cutoff by horizon; only those in the request's categories, soonest first."""
    card, c = registries.card("macro"), state.cutoff
    r, now = report_shell(card, request, state, clock), parse_utc(c.as_of)
    cats = list(request.get("categories") or [])

    def asked(code: str) -> bool:
        return not cats or any(covers(s, code) for s in cats)
    evidence, lines = {}, []
    for m in (registries.metric(n) for n in card["metrics"]):
        for side in m["sides"] if asked(m["category"]) else ():
            label, obs = series_label(m["name"], side), readable_latest(store, state, m["name"], side)
            if obs is None:
                r["coverage"]["gaps"].append(f"No {label} reading was stored by the cutoff.")
                continue
            ev = evidence.setdefault((obs.source_id, obs.fetch_id), evidence_from_observation(
                obs, evidence_id=new_id("evd", clock.now()), registries=registries))
            met = metric_from_observation(obs, None, metric_id=new_id("met", clock.now()),
                                          evidence_id=ev["evidence_id"], registries=registries)
            then = readable_latest(store, state, m["name"], side, to_utc_str(parse_utc(obs.observed_at)
                                                                             - timedelta(days=7)))
            new, old = dec(obs.value), then and dec(then.value)
            if old:
                met["change"] = {"abs": dec_str(new - old, m["scale"]), "pct": dec_str((new / old - 1) * 100),
                                 "since": then.observed_at}
            r["metrics"].append(met)
            lines.append(f"{label} {fmt_amount(new, m['unit'])} ({fmt_day(karachi_date(obs.observed_at))})"
                         + (f", {_moved(new, old, m['unit'])} since {fmt_day(karachi_date(then.observed_at))}"
                            if old else ""))
    counts: Counter = Counter()
    for e in calendar_events(registries):
        secs = int((parse_utc(e["at"]) - now).total_seconds())
        horizon = next(((h, days) for h, days in HORIZONS if 0 < secs <= days * 86400), None)
        if horizon and asked(EVENT_CATEGORY[e["kind"]]):
            counts[horizon[0]] += 1
            r["findings"].append(tool_finding(
                clock, "scheduled", EVENT_CATEGORY[e["kind"]], e["name"], f"{fmt_pkt(e['at'])}: in the {horizon[0]} "
                f"horizon (the next {horizon[1]} days)." + " Not yet confirmed." * (e["status"] != "active"),
                c.as_of, occurred_at=e["at"]))
    cap, events = request.get("max_findings") or card["default_max_findings"], len(r["findings"])
    r["findings"], r["evidence"] = r["findings"][:cap], list(evidence.values())
    ok, failed, partly = feed_coverage(store, registries, c, lambda f: f["kind"] in macro.KINDS)
    r["coverage"].update(categories=cats or card["categories"], sources_ok=ok, sources_failed=failed)
    r["warnings"] = [_p("TRUNCATED", f"Kept the first {cap} of {events} calendar events.", registries,
                        field="findings")] * (events > cap) + _failed_warnings(registries, failed, partly)
    r["summary"] = cut("; ".join(lines) + (". " if lines else "") + "Calendar events: " + ", ".join(
        f"{counts[h]} in the {h} ({days} days)" for h, days in HORIZONS) + ".", 1500)
    r["status"] = "partial" if r["coverage"]["gaps"] or failed or partly else \
        "complete" if r["metrics"] or r["findings"] else "empty"
    r["status_reason"] = cut("; ".join(r["coverage"]["gaps"] + [m for _, m in partly]), 500) or None
    return _pending(r)


def ladder_bands(rungs: Sequence[tuple[Decimal, Decimal]]) -> list[tuple[Decimal | None, Decimal | None, Decimal]]:
    """An "above X" ladder (strike, chance) as bands (low, high, chance): cut at the strikes nearest the 90, 75, 50, 25
    and 10% chances, skipping one whose chance does not fall; each band's chance is the difference of its ends', so the
    bands add up to 1."""
    cuts: list[tuple[Decimal | None, Decimal]] = [(None, Decimal(1))]
    for r in sorted({min(sorted(rungs), key=lambda r: abs(r[1] - q)) for q in LADDER_AT}):
        if r[1] < cuts[-1][1]:
            cuts.append(r)
    cuts.append((None, Decimal(0)))
    return [(a[0], b[0], a[1] - b[1]) for a, b in zip(cuts, cuts[1:])]


def _last_rows(store: SqliteStoreReader, state: RunState, name: str, side: str, days: int, by: str = "fetch_id"
               ) -> list[Observation]:
    """The rows of the fetch (by fetch_id) or page date (by observed_at) of a series' latest reading (readable_latest)
    when it is within `days` of the cutoff."""
    last, c = readable_latest(store, state, name, side), state.cutoff
    if last is None or last.observed_at < to_utc_str(parse_utc(c.as_of) - timedelta(days=days)):
        return []
    return store.select(Observation, "observation", [("name = ?", name), ("mode = ?", "live"), (
        "stored_at <= ?", c.as_of), (f"{by} = ?", getattr(last, by))], "observed_at, stored_at")


def _band(low: Decimal | None, high: Decimal | None, fmt: Callable[[Decimal], str]) -> str:
    return f"at most {fmt(high)}" if low is None else f"above {fmt(low)}" if high is None else \
        f"{fmt(low)} to {fmt(high)}"


def _odds(store: SqliteStoreReader, state: RunState) -> list[tuple[str, str, Observation]]:
    """(title, statement, a row) for Kalshi's ladders as bands: the last fetch's markets not settled by the cutoff."""
    out = []
    for name, (title, what, fmt) in LADDERS.items():
        if rows := [o for o in _last_rows(store, state, name, "above", ODDS_DAYS)
                    if o.extra["settles_at"] > state.cutoff.as_of]:
            bands = ladder_bands([(dec(o.extra["strike"]), dec(o.value)) for o in rows])
            out.append((title, f"Kalshi, {what.format(fmt_pkt(rows[0].extra['settles_at']))} (read "
                        f"{fmt_pkt(rows[0].observed_at)}, {len(rows)} strikes): " + "; ".join(
                            f"{_band(lo, hi, fmt)}: {fmt_pct(p)}" for lo, hi, p in bands) + ". Each band is the "
                        "difference of two 'above' chances (the middle of bid and ask).", rows[0]))
    return out


def _survey(store: SqliteStoreReader, state: RunState) -> list[tuple[str, str, Observation]]:
    """The LBMA survey's consensus, and the analysts whose average is closest to the year's world average so far."""
    from goldpaper.knowledge import analysis as an     # local import: analysis imports this module
    rows = _last_rows(store, state, "forecast.gold.lbma", "average", SURVEY_DAYS, by="observed_at")
    if not rows:
        return []
    year, avg = rows[0].extra["year"], {o.extra["analyst"]: dec(o.value) for o in rows if o.side == "average"}
    mean = {o.side: dec(o.value) for o in rows if o.extra["analyst"] == "LBMA consensus"}
    firm = {o.extra["analyst"]: o.extra["firm"] for o in rows}
    named = sorted((v, a) for a, v in avg.items() if a != "LBMA consensus")
    out = [(f"LBMA survey {year}: the consensus", f"The mean of {len(named)} analysts' forecasts for gold's {year} "
            f"average (survey of {fmt_day(karachi_date(rows[0].observed_at))}): {fmt_amount(mean['average'], 'USD/oz')}"
            f", low {fmt_amount(mean['low'], 'USD/oz')}, high {fmt_amount(mean['high'], 'USD/oz')}; their averages "
            f"run from {fmt_amount(named[0][0], 'USD/oz')} ({named[0][1]}) to {fmt_amount(named[-1][0], 'USD/oz')} "
            f"({named[-1][1]}). Scored on the year's average price.", rows[0])]
    days = [p for p in an.points(store, state.cutoff, "world") if str(p.day.year) == year and not p.monthly]
    if days:
        so_far = sum(p.value for p in days) / len(days)

        def off(v: Decimal) -> str:
            return f"{dec_str(abs(v / so_far - 1) * 100, 1)}% off"
        best = sorted(named, key=lambda x: abs(x[0] - so_far))[:3]
        out.append((f"LBMA survey {year}: the closest analysts so far", f"World gold averaged "
                    f"{fmt_amount(so_far, 'USD/oz')} over {len(days)} stored days of {year} to "
                    f"{fmt_day(days[-1].day)} (world spot, not the LBMA price). Closest averages: " + "; ".join(
                        f"{a} ({firm[a]}) {fmt_amount(v, 'USD/oz')}, {off(v)}" for v, a in best)
                    + f". The consensus is {off(mean['average'])}.", rows[0]))
    return out


def voices_report(state: RunState, store: SqliteStoreReader, *, registries: Registries, clock: Clock,
                  request: Mapping[str, Any], article_text: ArticleText | None = None) -> PendingRecord:
    """The odds and the survey first, then each voice's newest notes (first stored since the request's since, else in
    the last VOICE_DAYS), at most VOICE_ITEMS a feed, one of every feed before the second of any; only the request's
    categories."""
    card, c = registries.card("voices", "tool"), state.cutoff
    r, cats = report_shell(card, request, state, clock), list(request.get("categories") or [])

    def asked(code: str) -> bool:
        return not cats or any(covers(s, code) or covers(code, s) for s in cats)
    for title, statement, o in (_odds(store, state) if asked("sentiment.prediction_markets") else []) + (
            _survey(store, state) if asked("sentiment.analysts") else []):
        ev = evidence_from_observation(o, evidence_id=new_id("evd", clock.now()), registries=registries)
        f = tool_finding(clock, "sentiment", registries.metric(o.name)["category"], title, statement, o.available_at)
        r["findings"].append(f | {"evidence_ids": [ev["evidence_id"]]})
        r["evidence"].append(ev)
    since = request.get("since") or to_utc_str(parse_utc(c.as_of) - timedelta(days=VOICE_DAYS))
    by_feed: dict[str, list[NewsItem]] = {}
    for i in sorted(readable_news(store, state, since=since, categories=None, voices=True) if asked(VOICES) else [],
                    key=lambda i: i.published_at or i.first_stored_at, reverse=True):
        by_feed.setdefault(i.feed_id, []).append(i)
    picks = sorted(((n, i) for items in by_feed.values() for n, i in enumerate(items[:VOICE_ITEMS])),
                   key=lambda x: x[0])
    for _, i in picks:
        src = registries.source(i.source_id) or {}
        # a feed with text_days (Kitco): its text stays out of the store, in articles/ until the prune (PLAN §3.6)
        text = article_text(i) if article_text and "text_days" not in registries.feed(i.feed_id) else None
        ev = evidence_from_news(i, evidence_id=new_id("evd", clock.now()), registries=registries, text=text)
        f = tool_finding(clock, "sentiment", VOICES, i.title, f"{src.get('name')} (bias: {src.get('bias')}), "
                         f"{fmt_pkt(i.published_at or i.first_stored_at)}: {text or i.title}", i.fetched_at)
        r["findings"].append(f | {"published_at": i.published_at, "evidence_ids": [ev["evidence_id"]]})
        r["evidence"].append(ev)
    cap, found = request.get("max_findings") or card["default_max_findings"], len(r["findings"])
    r["findings"] = r["findings"][:cap]
    ok, failed, partly = feed_coverage(store, registries, c, is_voice)
    r["coverage"].update(categories=cats or card["categories"], sources_ok=ok, sources_failed=failed)
    r["warnings"] = [_p("TRUNCATED", f"Kept the first {cap} of {found} findings.", registries, field="findings")] * (
        found > cap) + _failed_warnings(registries, failed, partly)
    r["summary"] = cut(f"{len(picks)} notes from {len({i.source_id for _, i in picks})} voices since {fmt_pkt(since)}; "
                       f"{found - len(picks)} odds and survey findings. {VOICES_NOTE}", 1500)
    r["status"] = "partial" if failed or partly else "complete" if r["findings"] else "empty"
    r["status_reason"] = cut("; ".join(m for _, m in partly), 500) or None
    if failed and not ok and not r["findings"]:
        r.update(status="failed", status_reason="No voices source could be read.", warnings=[], errors=[_p(
            "ALL_SOURCES_FAILED", "Every voices source failed; see coverage.sources_failed. This is not the same as "
            "'nothing said'.", registries)])
    return _pending(r)
