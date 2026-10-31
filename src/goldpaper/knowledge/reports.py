"""The prices, news and memory tool Reports (report@1.1, stored through the writer) and the helpers the brief, the
readers and the write tools share. Owner: 'knowledge'. PHASE1 Readers: tools with no view or judgement, the source's own
words quoted, honest statuses ('failed' is never 'nothing found'); every row passes the time gate at the cutoff.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from goldpaper.config import RULES, Rules
from goldpaper.contracts import Registries, assert_valid, content_hash, dec, dec_str, problem
from goldpaper.data.checks import (ASSOCIATION_SERIES as ASSOCIATION_METRICS, FX_SERIES as _FX, RAWA, SARAFA,
                                   TT_BAR as TT_SERIES, WORLD_SERIES as _W, freshness)
from goldpaper.data.collectors.news import NEWS_FEED_KINDS
from goldpaper.data.db import SqliteStoreReader, read_article
from goldpaper.data.dedupe import group_stories
from goldpaper.ids import new_id
from goldpaper.knowledge.gate import news_gate, observation_gate, readable, record_gate
from goldpaper.knowledge.registries import covers
from goldpaper.timeutil import PKT, Clock, MarketCalendar, age_seconds, fmt_pkt, karachi_date, parse_utc, to_utc_str
from goldpaper.types import FetchLog, NewsItem, Observation, PendingRecord, PriceQuote, RunRef, RunState, StoredRecord

ASSET = "gold.pk.24k"
WORLD_SERIES, FX_SERIES = _W[0], _FX[0]
OK_FETCH = ("ok", "not_modified", "skipped_overlap")
SERIES_LABELS = {
    TT_SERIES: "TT-bar (Rawalpindi/Islamabad)",
    RAWA: "Rawa (Rawalpindi/Islamabad)",
    SARAFA: "sarafa.pk Karachi card",
    ASSOCIATION_METRICS[0]: "Association rate (Karachi, per tola)",
    ASSOCIATION_METRICS[1]: "Association rate (Karachi, per 10 g)",
    WORLD_SERIES: "World spot",
    FX_SERIES: "Open-market dollar",
}
DISPLAY_ORDER = (TT_SERIES, WORLD_SERIES, FX_SERIES, RAWA, *ASSOCIATION_METRICS, SARAFA)
"""The TT-bar (the paper fill price) first, the rest as context."""
RESULT_WORDS = {"came_true": "came true", "false": "did not come true", "not_filled": "not filled",
                "unresolved": "unresolved", "void": "void"}
DEADLINE_TAG = re.compile(r"deadline_at=([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)")
BASELINE_NOT_YET = "baseline=not_yet_available"

ArticleText = Callable[[NewsItem], "str | None"]
"""A news item's stored article text (kept 90 days), or None."""


# ------------------------------------------------------------------ small helpers

def cut(text: str | None, limit: int) -> str | None:
    """Text cut to `limit` characters at a word boundary, with an ellipsis (None stays None)."""
    if text is None or len(text) <= limit:
        return text
    head = text[: limit - 1]
    return (head.rsplit(" ", 1)[0] if " " in head else head) + "…"


def fmt_amount(value: Decimal | str, unit: str) -> str:
    """'Rs 422,156' (decimals only when there are some), '$4,061.16/oz', 'Rs 277.50' (PKR/USD)."""
    d = Decimal(value)
    if unit == "USD/oz":
        return f"${d:,.2f}/oz"
    return f"Rs {d:,.0f}" if unit != "PKR/USD" and d == d.to_integral_value() else f"Rs {d:,.2f}"


def fmt_rs(value: Any, signed: bool = False) -> str:
    """'Rs 422,136', '-Rs 2,000' (or '+Rs 6,200' when signed); floats are refused (contracts.dec)."""
    d = dec(value)
    return ("-" if d < 0 else "+" if signed and d > 0 else "") + fmt_amount(abs(d), "PKR")


def fmt_pct(p: Any) -> str:
    """A probability or rate as a whole percent: '0.42' → '42%'."""
    return f"{(Decimal(str(p)) * 100).quantize(Decimal(1))}%"


def article_text_loader(articles_dir: Path) -> ArticleText:
    return lambda item: read_article(Path(articles_dir), item.text_ref)


def body_hash(stored: StoredRecord) -> str:
    """The content hash of a body exactly as stored (records@1 items, child_ref, seen[] and report_refs pin by it)."""
    return content_hash(stored.body)


def side_word(side: str) -> str:
    return "" if side in ("spot", "level") else f"{side} "


def quote_words(q: PriceQuote) -> str:
    """'Rs 422,156, read 27 Oct 2026, 22:50 PKT, unverified, market closed'."""
    extra = [f.replace("_", " ") for f in q.flags if f in ("market_closed", "previous_day", "not_confirmed_today",
                                                           "no_timezone", "wide_bound", "change_mismatch")]
    return ", ".join([fmt_amount(q.value, q.unit), f"read {fmt_pkt(q.observed_at)}", q.status] + extra)


def _source_name(registries: Registries, source_id: str | None) -> str:
    return (registries.source(source_id) or {}).get("name", source_id) if source_id else "unknown"


def _p(code: str, message: str, registries: Registries, **kw: Any) -> dict:
    return problem(code, message, reg=registries, **kw).contract()


# ------------------------------------------------------------------ prices

def price_series(registries: Registries) -> list[tuple[str, str]]:
    """(name, side) of every price shown: the prices card's metrics plus the association rate, in DISPLAY_ORDER."""
    card = registries.card("prices") or {"metrics": []}
    names = list(card["metrics"]) + [n for n in ASSOCIATION_METRICS if n not in card["metrics"]]
    names.sort(key=lambda n: DISPLAY_ORDER.index(n) if n in DISPLAY_ORDER else len(DISPLAY_ORDER))
    return [(n, s) for n in names if (m := registries.metric(n)) and m.get("status") == "active" for s in m["sides"]]


def readable_latest(store: SqliteStoreReader, state: RunState, name: str, side: str) -> Observation | None:
    """The latest row of (name, side) stored and observed by the cutoff."""
    c = state.cutoff
    o = store.latest_observation(name, side, stored_by=c.as_of, observed_by=c.as_of, mode="live")
    return o if o is not None and readable(observation_gate(o), c.gate_run()) else None


def price_quote(obs: Observation, *, at: str, calendar: MarketCalendar, rules: Rules,
                registries: Registries) -> PriceQuote:
    """The quote for one row at the cutoff: stale unless suspect; market closed is a flag, not stale. A daily fixing
    (the association rate) is never stale by the clock: an earlier Karachi date is flagged 'previous_day'."""
    q = PriceQuote(observation_id=obs.observation_id, name=obs.name, side=obs.side, value=obs.value, unit=obs.unit,
                   source_id=obs.source_id, observed_at=obs.observed_at, stored_at=obs.stored_at, status=obs.status,
                   flags=tuple(obs.flags), age_seconds=age_seconds(obs.observed_at, at))
    flags, status = list(q.flags), q.status
    if (registries.metric(obs.name) or {}).get("schedule") == "daily_fixing":
        if (obs.session_date or karachi_date(obs.observed_at).isoformat()) < karachi_date(at).isoformat():
            flags.append("previous_day")
    else:
        fr = freshness(q, at=parse_utc(at), calendar=calendar, rules=rules)
        status = "stale" if fr == "stale" and status != "suspect" else status
        flags += ["market_closed"] if fr == "market_closed" else []
    return replace(q, status=status, flags=tuple(dict.fromkeys(flags)))


def readable_quotes(state: RunState, store: SqliteStoreReader, *, registries: Registries, calendar: MarketCalendar,
                    rules: Rules) -> list[tuple[str, str, Observation | None, PriceQuote | None]]:
    out = []
    for name, side in price_series(registries):
        o = readable_latest(store, state, name, side)
        q = price_quote(o, at=state.cutoff.as_of, calendar=calendar, rules=rules, registries=registries) if o else None
        out.append((name, side, o, q))
    return out


def evidence_from_observation(obs: Observation, *, evidence_id: str, registries: Registries) -> dict:
    """A data_feed evidence entry for the fetch that produced a row (available_at = fetched_at)."""
    s = registries.source(obs.source_id) or {}
    return {"evidence_id": evidence_id, "kind": "data_feed", "source_id": obs.source_id,
            "source_name": s.get("name", obs.source_id), "url": s.get("url"), "title": None, "author": None,
            "author_ref": None, "language": None, "published_at": None, "fetched_at": obs.fetched_at,
            "available_at": obs.fetched_at, "excerpt": None, "content_hash": obs.raw_sha256,
            "document_ref": None, "captured_by": "tool", "reliability": s.get("reliability"), "credibility": None}


def metric_from_observation(obs: Observation, quote: PriceQuote | None, *, metric_id: str, evidence_id: str,
                            registries: Registries) -> dict:
    """A Report metric: registry scale and unit; observed_at only when the source gave a zoned time."""
    m = registries.metric(obs.name) or {"scale": 4, "unit": obs.unit}
    return {"metric_id": metric_id, "name": obs.name, "side": obs.side,
            "value": dec_str(obs.value, int(m.get("scale", 4))), "unit": m.get("unit", obs.unit),
            "session_date": obs.session_date if m.get("schedule") == "daily_fixing" else None,
            "observed_at": obs.source_ts, "available_at": obs.available_at,
            "status": quote.status if quote else obs.status, "change": None, "evidence_id": evidence_id,
            "raw_ref": f"fetch/{obs.fetch_id}" if obs.fetch_id else None, "extensions": {}}


def _shell(card: Mapping[str, Any], request: Mapping[str, Any], state: RunState, clock: Clock) -> dict:
    """The fields every tool Report shares: a child run of this cycle, as of the cutoff (the writer sets stored_at)."""
    now, c = to_utc_str(clock.now()), state.cutoff
    keys = ("request_id", "requested_by", "asset", "question", "categories", "since", "as_of", "depth",
            "horizon_days", "max_findings", "params")
    hist = card.get("history") or []
    return {
        "contract": "report", "schema_version": "1.1", "report_id": new_id("rpt", clock.now()), "asset": ASSET,
        "producer": {"name": card["name"], "kind": card["kind"], "version": card["version"],
                     "implementation": hist[-1]["implementation"] if hist else card["name"], "model": None,
                     "prompt_ref": None, "code_ref": None},
        "request": {k: request.get(k, [] if k == "categories" else {} if k == "params" else None) for k in keys},
        "run": {"run_id": new_id("run", clock.now()), "parent_run_id": c.run_id, "root_run_id": c.root_run_id,
                "mode": c.mode, "session_id": None, "trace_id": None, "transcript_ref": None, "started_at": now,
                "finished_at": now, "usage": None},
        "created_at": now, "as_of": c.as_of, "stored_at": now, "opinion_stage": "final", "status": "empty",
        "status_reason": None, "summary": "", "view": None, "continuity": None, "findings": [], "metrics": [],
        "evidence": [], "children": [], "coverage": {"categories": [], "sources_ok": [], "sources_failed": [],
                                                     "gaps": []},
        "warnings": [], "errors": [], "extensions": {},
    }


def _pending(report: dict) -> PendingRecord:
    assert_valid(report, "report", "1.1")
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
    if quote.status == "stale" and obs.name not in (WORLD_SERIES, FX_SERIES):
        out.append(_p("LOCAL_STALE", f"{label} {side} is stale at the cutoff (read {fmt_pkt(quote.observed_at)}).",
                      registries, **kw))
    if "previous_day" in quote.flags:
        out.append(_p("NO_SESSION", f"{label}: no rate today; the last session's rate stays in force.", registries,
                      **kw))
    if "wide_bound" in quote.flags:
        out.append(_p("UNIT_SUSPECT", f"{label} {side} is more than 10% from parity: it may be the wrong unit.",
                      registries, **kw))
    return out


def prices_report(state: RunState, store: SqliteStoreReader, *, registries: Registries, calendar: MarketCalendar,
                  clock: Clock, request: Mapping[str, Any], rules: Rules = RULES) -> PendingRecord:
    """The latest readable value of every price, per side. A missing card series → partial; nothing → failed."""
    card = registries.card("prices")
    r = _shell(card, request, state, clock)
    evidence: dict[tuple[str, str | None], dict] = {}
    lines: dict[str, list[str]] = {}
    for name, side, obs, quote in readable_quotes(state, store, registries=registries, calendar=calendar, rules=rules):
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
    r["evidence"] = list(evidence.values())
    r["coverage"]["sources_ok"] = list(dict.fromkeys(e["source_id"] for e in r["evidence"]))
    if not r["metrics"]:
        r.update(status="failed", status_reason="No price was readable at the cutoff.", warnings=[],
                 summary="Prices unavailable: nothing was stored by the cutoff. This is not the same as 'no change'.",
                 errors=[_p("ALL_SOURCES_FAILED", "No price series had a reading stored by the cutoff.", registries)])
    else:
        r["status"] = "partial" if r["coverage"]["gaps"] else "complete"
        r["status_reason"] = "; ".join(r["coverage"]["gaps"])[:500] or None
        r["summary"] = cut(" ".join(f"{label}: {'; '.join(ls)}." for label, ls in lines.items()), 1500)
    return _pending(r)


# ------------------------------------------------------------------ news

def news_coverage(store: SqliteStoreReader, registries: Registries, as_of: str
                  ) -> tuple[list[str], list[dict], list[tuple[str, str]]]:
    """Which news sources worked at their last fetch stored by the cutoff: (sources_ok, sources_failed [{source,
    error}], partly_failed [(source_id, message)]). A source fails when every one of its feeds' last fetch failed."""
    by_source: dict[str, list[tuple[str, FetchLog | None]]] = {}
    for feed in registries.active_feeds():
        if feed["kind"] in NEWS_FEED_KINDS:
            logs = [lg for lg in store.fetch_logs(feed_id=feed["feed_id"], until=as_of) if lg.stored_at <= as_of]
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
            why = "never fetched yet" if lg is None else lg.problem.message if lg.problem else (
                lg.outcome.replace("_", " ") + (f" (HTTP {lg.http_status})" if lg.http_status else ""))
            failed.append({"source": source_id, "error": cut(why, 300)})
    return ok, failed, partly


def default_news_since(store: SqliteStoreReader, as_of: str, rules: Rules) -> str:
    """'New' = first stored after the cutoff of the last run whose brief was shown; the first run gets the last 24 h."""
    return store.last_shown_cutoff(as_of) or to_utc_str(parse_utc(as_of) - timedelta(hours=rules.first_run_news_hours))


def readable_news(store: SqliteStoreReader, state: RunState, *, since: str | None, categories: Sequence[str] | None,
                  query: str | None = None, limit: int = 200) -> list[NewsItem]:
    """Tagged news readable at the cutoff: every item first stored after `since`, or with a query older ones too."""
    c = state.cutoff
    items = (store.news_search(query, stored_by=c.as_of, since=since, limit=limit) if query else
             store.news_first_stored_between(since, c.as_of, mode="live"))
    return [i for i in items if i.categories and readable(news_gate(i), c.gate_run())
            and (not categories or any(covers(s, cat) for s in categories for cat in i.categories))]


def ordered_story_leads(items: Sequence[NewsItem], rules: Rules) -> list[tuple[NewsItem, tuple[NewsItem, ...], int]]:
    """Story groups (lead, others, also reported by N): fresh ones first, then old ones, each newest first."""
    groups = group_stories(sorted(items, key=lambda i: (i.first_stored_at, i.item_id), reverse=True), rules)
    leads = sorted(((g.lead, tuple(g.others), g.also_reported_by) for g in groups),
                   key=lambda x: (x[0].first_stored_at, x[0].item_id), reverse=True)
    return [x for x in leads if not x[0].is_old] + [x for x in leads if x[0].is_old]


def evidence_from_news(item: NewsItem, *, evidence_id: str, registries: Registries, text: str | None) -> dict:
    """An article evidence entry. GDELT results are attributed to their publisher (the link's host), never GDELT."""
    gdelt = item.source_id == "src_gdelt"
    host = (item.url or "").split("//", 1)[-1].split("/", 1)[0] or "unknown publisher"
    return {"evidence_id": evidence_id, "kind": "article", "source_id": None if gdelt else item.source_id,
            "source_name": host if gdelt else _source_name(registries, item.source_id), "url": item.url,
            "title": cut(item.title, 300), "author": None, "author_ref": None, "language": item.language,
            "published_at": item.published_at, "fetched_at": item.fetched_at, "available_at": item.fetched_at,
            "excerpt": cut(text, 600), "content_hash": item.fingerprint, "document_ref": item.item_id,
            "captured_by": "tool", "reliability": None, "credibility": None}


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
        "impact": None, "confidence": None, "importance": None, "novelty": None, "assigned_by": "rules",
        "evidence_ids": [e["evidence_id"] for e in evs], "metric_ids": [], "derived_from": [], "supersedes": None,
        "supersede_reason": None, "forecast": None, "scenario_tags": [], "extensions": {}}
    return finding, evs


def _news_coverage_into(r: dict, store: SqliteStoreReader, registries: Registries, as_of: str, kept: bool) -> tuple:
    ok, failed, partly = news_coverage(store, registries, as_of)
    names = [_source_name(registries, f["source"]) for f in failed]
    r["coverage"].update(sources_ok=ok, sources_failed=failed)
    r["warnings"] += [_p("SOURCE_FAILED", msg, registries, source=s) for s, msg in partly]
    r["warnings"] += [_p("SOURCE_FAILED", f"{n}: {f['error']}", registries, source=f["source"])
                      for n, f in zip(names, failed)]
    if failed and not ok:
        r["coverage"]["gaps"].append("Every news source failed at its last fetch."
                                     + (" These items were stored before that." if kept else ""))
    elif failed:
        r["coverage"]["gaps"].append("Failed: " + ", ".join(names) + ".")
    return ok, failed, partly, names


def news_report(state: RunState, store: SqliteStoreReader, *, registries: Registries, clock: Clock,
                request: Mapping[str, Any], rules: Rules = RULES,
                article_text: ArticleText | None = None) -> PendingRecord:
    """Findings of type event in the source's own words, newest first (old items last), at most max_findings
    (default 20) then TRUNCATED. A failed feed → partial; every feed failed and nothing to show → failed."""
    card = registries.card("news")
    r = _shell(card, request, state, clock)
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
    ok, failed, partly, names = _news_coverage_into(r, store, registries, state.cutoff.as_of, bool(kept))
    if failed and not ok and not kept:
        r.update(status="failed", status_reason="No source could be read.", warnings=[], evidence=[],
                 summary="News unavailable this cycle: every source failed. This is not the same as 'no news'.",
                 errors=[_p("ALL_SOURCES_FAILED", "Every news source failed; see coverage.sources_failed.",
                            registries)])
        return _pending(r)
    counts: dict[str, int] = {}
    for f in kept:
        counts[f["category"]] = counts.get(f["category"], 0) + 1
    parts = [f"{len(kept)} {'story' if len(kept) == 1 else 'stories'} "
             + (f"since {fmt_pkt(since)}" if since else "on request")
             + (f" (of {len(leads)})" if len(leads) > len(kept) else "")]
    parts += [", ".join(f"{n} {c}" for c, n in sorted(counts.items(), key=lambda x: (-x[1], x[0])))] if counts else []
    parts += ["Failed: " + ", ".join(names)] if failed else []
    r["summary"] = cut(". ".join(parts) + ".", 1500)
    r["status"] = "partial" if (failed or partly) else ("complete" if kept else "empty")
    r["status_reason"] = cut("; ".join(r["coverage"]["gaps"] + [m for _, m in partly]), 500) or None
    return _pending(r)


# ------------------------------------------------------------------ past calls and memory

def resolved_calls(store: SqliteStoreReader, state: RunState) -> list[tuple[StoredRecord, StoredRecord]]:
    """(call, its call outcome) for every other run's call whose outcome is readable at the cutoff, newest outcome
    first: the one rule for 'resolved at the cutoff' (memory, get_prediction, stage 2, the daily message)."""
    c, run = state.cutoff, state.cutoff.gate_run()
    out, seen = [], set()
    for o in reversed(store.records("outcome", stored_by=c.as_of, where={"component": "call"})):
        p = store.record(o.body["target_id"]) if o.body["target_id"] not in seen else None
        seen.add(o.body["target_id"])
        if p and readable(record_gate(o), run) and readable(record_gate(p), run) and p.run.root_run_id != c.root_run_id:
            out.append((p, o))
    return out


def call_label(body: Mapping[str, Any]) -> str:
    """'prd_… (cutoff 20 Oct 2026, 18:00 PKT)': how a past call is named to the model, never 'your view'."""
    return f"{body['prediction_id']} (cutoff {fmt_pkt(body['as_of'])})"


def called_price(body: Mapping[str, Any]) -> str | None:
    """The TT-bar sell the call saw."""
    return next((m["value"] for m in body["market_conditions"] if (m["name"], m["side"]) == (TT_SERIES, "sell")), None)


def deadline_day(deadline_at: str):
    """The Karachi date of a deadline session (19:00Z is midnight in Karachi at the session's end)."""
    return (parse_utc(deadline_at) - timedelta(seconds=1)).astimezone(PKT).date()


def deadline_note(deadline_at: str, calendar_version: str) -> str:
    """The deadline sentence write_prediction puts in a call's note (prediction@1 has no deadline field)."""
    d = deadline_day(deadline_at)
    return f"Deadline: end of {d.day} {d.strftime('%b %Y')} (deadline_at={deadline_at}, calendar {calendar_version})."


def stored_baseline(body: Mapping[str, Any]) -> float | None:
    """A call's baseline as the scoreboard reads it: None while it was 'not yet available' (the note says so)."""
    return None if BASELINE_NOT_YET in (body.get("note") or "") else body.get("baseline")


def evidence_from_record(stored: StoredRecord, *, evidence_id: str) -> dict:
    """A memory_record evidence entry for one of our own records (a past call or its outcome)."""
    names = {"prediction": "prediction registry", "outcome": "outcomes", "snapshot": "decision snapshots"}
    return {"evidence_id": evidence_id, "kind": "memory_record", "source_id": None,
            "source_name": names.get(stored.record_type, stored.record_type), "url": None, "title": None,
            "author": None, "author_ref": None, "language": None, "published_at": None, "fetched_at": None,
            "available_at": stored.stored_at, "excerpt": None, "content_hash": body_hash(stored),
            "document_ref": stored.record_id, "captured_by": "tool", "reliability": None, "credibility": None}


def _memory_finding(p: StoredRecord, o: StoredRecord, clock: Clock) -> tuple[dict, list[dict]]:
    b, ob = p.body, o.body
    evs = [evidence_from_record(x, evidence_id=new_id("evd", clock.now())) for x in (p, o)]
    er, price, result = b["exit_rules"], called_price(b), RESULT_WORDS.get(ob["result"], ob["result"])
    statement = (f"{b['call']} one 2-tola bar" + (f" with the TT-bar sell at {fmt_amount(price, 'PKR/tola')}"
                                                   if price else "")
                 + f"; target {fmt_amount(er['target'], 'PKR/tola')} and stop {fmt_amount(er['stop'], 'PKR/tola')}"
                 f" on the TT-bar buy over {er['deadline_sessions']} trading days. Outcome: {result} (resolved "
                 f"{fmt_pkt(o.stored_at)})" + (f"; net Rs {Decimal(ob['net_pkr']):,.0f}" if ob.get("net_pkr") else "")
                 + ".")
    return {"finding_id": new_id("fnd", clock.now()), "type": "record", "category": "memory.past_prediction",
            "also_categories": [], "title": cut(f"{call_label(b)}: {b['call']}, {result}", 160),
            "statement": cut(statement, 700), "occurred_at": None, "published_at": None,
            "available_at": o.stored_at, "valid_until": None, "entities": [], "impact": None, "confidence": None,
            "importance": None, "novelty": None, "assigned_by": "rules",
            "evidence_ids": [e["evidence_id"] for e in evs],
            "metric_ids": [], "derived_from": [], "supersedes": None, "supersede_reason": None, "forecast": None,
            "scenario_tags": list(b.get("scenario_tags", [])), "extensions": {}}, evs


def memory_report(state: RunState, store: SqliteStoreReader, *, registries: Registries, clock: Clock,
                  request: Mapping[str, Any], rules: Rules = RULES) -> PendingRecord:
    """Resolved past calls with their outcomes, newest first, up to 10; empty until the first one resolves.
    params.query: words that must all appear in the call's rationale; since: outcomes stored after it."""
    card = registries.card("memory")
    r = _shell(card, request, state, clock)
    cap = min(request.get("max_findings") or card.get("default_max_findings") or rules.memory_max_items,
              rules.memory_max_items)
    since = request.get("since")
    words = str((request.get("params") or {}).get("query") or "").lower().split()
    found = [(p, o) for p, o in resolved_calls(store, state) if not (since and o.stored_at <= since)
             and all(w in f"{p.body['rationale']} {p.body['call']}".lower() for w in words)]
    tally: dict[str, int] = {}
    for p, o in found[:cap]:
        finding, evs = _memory_finding(p, o, clock)
        r["findings"].append(finding)
        r["evidence"] += evs
        tally[o.body["result"]] = tally.get(o.body["result"], 0) + 1
    r["coverage"]["categories"] = ["memory.past_prediction"]
    if len(found) > cap:
        r["warnings"].append(_p("TRUNCATED", f"Kept the newest {cap} of {len(found)} resolved calls.", registries,
                                field="findings"))
    n = len(r["findings"])
    r["status"] = "complete" if n else "empty"
    r["summary"] = (f"{n} resolved past call{'s' if n != 1 else ''} (newest first): "
                    + ", ".join(f"{k} {RESULT_WORDS.get(c, c)}" for c, k in sorted(tally.items())) + "." if n else
                    "No resolved past call matches the query." if words else "No past call has resolved yet.")
    return _pending(r)
