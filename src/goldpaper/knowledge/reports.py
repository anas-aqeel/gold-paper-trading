"""The Phase 1 tool producers: prices, news and memory, each returning a stored Report (report@1.1). Owner: 'knowledge'.

Phase 1's news and prices are tools reading the store; their Reports have no view, no judgement, the source's own
words quoted, and honest statuses ('failed' is never 'nothing found'). Adapters turn your tools' raw output into
Reports; raw_ref points to the stored original; your tools' warning codes pass through.
Examples to match: contracts/examples/p1-prices.report.json, p1-news.report.json, p1-news-failed.report.json,
p1-memory.report.json. Every Report is validated (goldpaper.contracts.validate) and stored through the writer before
its Digest is returned; its stored_at is set by the writer.

PHASE1 Readers:
- prices: the latest stored value per price and side, with source, time and status (the association rate's
  'previous day' rule applied here);
- news: stored items only; by default those new since the last shown run, newest 20, then "truncated" (TRUNCATED);
  older stored items on request; story groups with "also reported by N"; untagged items left out;
- memory: resolved past calls with outcomes, up to 10; "empty" until the first one resolves; no lessons until lesson
  records arrive in Phase 2.

Every row and record a producer reads passes the time gate (goldpaper.knowledge.gate.readable) at the run's cutoff.
The shared helpers here (price_series, readable_latest, price_quote, the evidence and metric builders, news_coverage)
are also used by the context builder and the write tools, so the brief, the Reports and the predictor's Report show
the same values the same way.

The association rate (metrics.json 1.2: gold.pk.khi.association.*) is not on the prices card yet; the prices Report
and the brief add it as context when a reading exists (it never makes the Report partial). Making it a card metric
needs contracts/examples/p1-prices.report.json to change with it (a coordinated change).
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from goldpaper.config import RULES, Rules
from goldpaper.contracts import Registries, assert_valid, content_hash, dec_str, problem
from goldpaper.data.db import SqliteStoreReader, read_article
from goldpaper.ids import new_id
from goldpaper.knowledge.gate import news_gate, observation_gate, readable, record_gate
from goldpaper.knowledge.registries import covers
from goldpaper.timeutil import PKT, Clock, MarketCalendar, age_seconds, fmt_pkt, karachi_date, parse_utc, to_utc_str
from goldpaper.types import FetchLog, NewsItem, Observation, PendingRecord, PriceQuote, RunRef, RunState, StoredRecord

ASSET = "gold.pk.24k"
TT_SERIES = "gold.pk.rwp.tt_bar.tola_24k"
WORLD_SERIES = "gold.world.spot.usd_oz"
FX_SERIES = "fx.usdpkr.open_market"
ASSOCIATION_METRICS = ("gold.pk.khi.association.tola_24k", "gold.pk.khi.association.g10_24k")
NEWS_FEED_KINDS = ("rss", "wp_rest", "gdelt_doc")
OK_FETCH = ("ok", "not_modified", "skipped_overlap")
SERIES_LABELS = {
    TT_SERIES: "TT-bar (Rawalpindi/Islamabad)",
    "gold.pk.rwp.rawa.tola_24k": "Rawa (Rawalpindi/Islamabad)",
    "gold.pk.khi.sarafa_card.tola_24k": "sarafa.pk Karachi card",
    "gold.pk.khi.association.tola_24k": "Association rate (Karachi, per tola)",
    "gold.pk.khi.association.g10_24k": "Association rate (Karachi, per 10 g)",
    WORLD_SERIES: "World spot",
    FX_SERIES: "Open-market dollar",
}
RESULT_WORDS = {"came_true": "came true", "false": "did not come true", "not_filled": "not filled",
                "unresolved": "unresolved", "void": "void"}

ArticleText = Callable[[NewsItem], "str | None"]
"""Gives a news item's stored article text (or None). The text files live in settings.articles_dir (kept 90 days);
the runner passes article_text_loader(settings.articles_dir). Without one, a news statement is its title."""


# ------------------------------------------------------------------ small text helpers

def cut(text: str | None, limit: int) -> str | None:
    """Text cut to `limit` characters at a word boundary, with an ellipsis (None stays None)."""
    if text is None or len(text) <= limit:
        return text
    head = text[: limit - 1]
    if " " in head:
        head = head.rsplit(" ", 1)[0]
    return head + "…"


def fmt_amount(value: Decimal | str, unit: str) -> str:
    """'Rs 422,156' (PKR/tola, PKR/10g; decimals only when there are some), '$4,061.16/oz', 'Rs 277.50' (PKR/USD)."""
    d = Decimal(value)
    if unit == "USD/oz":
        return f"${d:,.2f}/oz"
    if unit == "PKR/USD":
        return f"Rs {d:,.2f}"
    whole = d == d.to_integral_value()
    return f"Rs {d:,.0f}" if whole else f"Rs {d:,.2f}"


def article_text_loader(articles_dir: Path) -> ArticleText:
    """An ArticleText reading item.text_ref under articles_dir (goldpaper.data.db.read_article: a ref that leaves the
    folder, or a pruned file (text is kept 90 days), gives None, never an error)."""
    def load(item: NewsItem) -> str | None:
        return read_article(Path(articles_dir), item.text_ref)
    return load


def body_hash(stored: StoredRecord) -> str:
    """The content hash of a stored record's body exactly as stored (records@1 items, child_ref, seen[] and
    report_refs all pin a record by this). The writer's own content_hash column leaves a body's 'hash' field out,
    so for a prediction the two differ; the contracts use this one."""
    return content_hash(stored.body)


def _norm_sha(h: str | None) -> str | None:
    """A 'sha256:<hex>' hash from a stored hash that may be bare hex; None when it isn't one."""
    if not h:
        return None
    h = h if h.startswith("sha256:") else "sha256:" + h
    return h if len(h) == 71 and all(c in "0123456789abcdef" for c in h[7:]) else None


# ------------------------------------------------------------------ prices: which series, the latest readable value

DISPLAY_ORDER = (TT_SERIES, WORLD_SERIES, FX_SERIES, "gold.pk.rwp.rawa.tola_24k", *ASSOCIATION_METRICS,
                 "gold.pk.khi.sarafa_card.tola_24k")
"""How prices are listed to the model: the TT-bar (the paper fill price) first, the rest as context."""


def price_series(registries: Registries) -> list[tuple[str, str]]:
    """(name, side) of every price the prices tool and the brief show: the prices card's metrics with their registry
    sides, plus the association rate (context) when its metrics are active; TT-bar first (DISPLAY_ORDER), sides in
    registry order."""
    card = registries.card("prices") or {"metrics": []}
    names = list(card["metrics"]) + [n for n in ASSOCIATION_METRICS if n not in card["metrics"]]
    rank = {n: i for i, n in enumerate(DISPLAY_ORDER)}
    names = sorted(names, key=lambda n: (rank.get(n, len(rank)), names.index(n)))
    out = []
    for n in names:
        m = registries.metric(n)
        if m is None or m.get("status") != "active":
            continue
        out += [(n, s) for s in m["sides"]]
    return out


def readable_latest(store: SqliteStoreReader, state: RunState, name: str, side: str) -> Observation | None:
    """The latest row of (name, side) readable at the run's cutoff (stored by it, and through the gate). A backfill
    study may read rows stored later whose available_at is by the cutoff, so it looks at every row observed by then."""
    c = state.cutoff
    run = c.gate_run()
    if c.mode != "backfill":
        o = store.latest_observation(name, side, stored_by=c.as_of, observed_by=c.as_of, mode="live")
        return o if o is not None and readable(observation_gate(o), run) else None
    rows = [o for o in store.observations(name, side, observed_to=c.as_of, mode="live")
            if readable(observation_gate(o), run)]
    return max(rows, key=lambda o: (o.observed_at, o.stored_at or "", o.observation_id)) if rows else None


def price_quote(obs: Observation, *, at: str, calendar: MarketCalendar, rules: Rules,
                registries: Registries) -> PriceQuote:
    """The PriceQuote a reader shows for one stored row at the cutoff `at`: freshness from goldpaper.data.checks
    (stale → status 'stale' unless already suspect; market closed → flag 'market_closed', which is not stale); a daily
    fixing (the association rate) is never stale by the clock: a value from an earlier Karachi date than the cutoff's
    is flagged 'previous_day' (no rate today: yesterday's stays in force)."""
    from goldpaper.data.checks import freshness  # the data builder's one freshness rule

    metric = registries.metric(obs.name) or {}
    q = PriceQuote(observation_id=obs.observation_id, name=obs.name, side=obs.side, value=obs.value, unit=obs.unit,
                   source_id=obs.source_id, observed_at=obs.observed_at, stored_at=obs.stored_at or at,
                   status=obs.status, flags=tuple(obs.flags), age_seconds=age_seconds(obs.observed_at, at))
    flags = list(q.flags)
    status = q.status
    if metric.get("schedule") == "daily_fixing":
        day = obs.session_date or karachi_date(obs.observed_at).isoformat()
        if day < karachi_date(at).isoformat() and "previous_day" not in flags:
            flags.append("previous_day")
    else:
        fr = freshness(q, at=parse_utc(at), calendar=calendar, rules=rules)
        if fr == "stale" and status != "suspect":
            status = "stale"
        elif fr == "market_closed" and "market_closed" not in flags:
            flags.append("market_closed")
    return replace(q, status=status, flags=tuple(flags))


def readable_quotes(state: RunState, store: SqliteStoreReader, *, registries: Registries, calendar: MarketCalendar,
                    rules: Rules) -> list[tuple[str, str, Observation | None, PriceQuote | None]]:
    """(name, side, row, quote) for every price series, in price_series order; row and quote None when nothing is
    readable at the cutoff."""
    out = []
    for name, side in price_series(registries):
        o = readable_latest(store, state, name, side)
        q = price_quote(o, at=state.cutoff.as_of, calendar=calendar, rules=rules, registries=registries) if o else None
        out.append((name, side, o, q))
    return out


def side_word(side: str) -> str:
    """'sell ' / 'buy ' for two-sided prices; nothing for 'spot' and 'level' (one-sided)."""
    return "" if side in ("spot", "level") else f"{side} "


def quote_words(q: PriceQuote) -> str:
    """'Rs 422,156, read 27 Oct 2026, 22:50 PKT, unverified, market closed' for briefs and summaries."""
    extra = [f.replace("_", " ") for f in q.flags if f in ("market_closed", "previous_day", "not_confirmed_today",
                                                           "no_timezone", "wide_bound", "change_mismatch")]
    return ", ".join([fmt_amount(q.value, q.unit), f"read {fmt_pkt(q.observed_at)}", q.status] + extra)


# ------------------------------------------------------------------ Report pieces built by code

def _source_name(registries: Registries, source_id: str | None, fallback: str) -> str:
    s = registries.source(source_id) if source_id else None
    return s["name"] if s else fallback


def evidence_from_observation(obs: Observation, *, evidence_id: str, registries: Registries) -> dict:
    """A data_feed evidence entry for the fetch that produced a stored row (captured by our tool: available_at =
    fetched_at; no document copy for a data feed)."""
    s = registries.source(obs.source_id) or {}
    return {"evidence_id": evidence_id, "kind": "data_feed", "source_id": obs.source_id,
            "source_name": s.get("name", obs.source_id), "url": s.get("url"), "title": None, "author": None,
            "author_ref": None, "language": None, "published_at": None, "fetched_at": obs.fetched_at,
            "available_at": obs.fetched_at, "excerpt": None, "content_hash": _norm_sha(obs.raw_sha256),
            "document_ref": None, "captured_by": "tool", "reliability": s.get("reliability"), "credibility": None}


def metric_from_observation(obs: Observation, quote: PriceQuote | None, *, metric_id: str, evidence_id: str,
                            registries: Registries) -> dict:
    """A Report metric for one stored row: value at the registry's scale, the registry unit, observed_at only when the
    source gave a zoned time (a fetch time is not an observed time), status as the reader shows it at the cutoff."""
    m = registries.metric(obs.name) or {"scale": 4, "unit": obs.unit, "schedule": "continuous"}
    return {"metric_id": metric_id, "name": obs.name, "side": obs.side,
            "value": dec_str(obs.value, int(m.get("scale", 4))), "unit": m.get("unit", obs.unit),
            "session_date": obs.session_date if m.get("schedule") == "daily_fixing" else None,
            "observed_at": obs.source_ts, "available_at": obs.available_at,
            "status": (quote.status if quote else obs.status), "change": None, "evidence_id": evidence_id,
            "raw_ref": f"fetch/{obs.fetch_id}" if obs.fetch_id else None, "extensions": {}}


def evidence_from_news(item: NewsItem, *, evidence_id: str, registries: Registries, text: str | None) -> dict:
    """An article evidence entry for one stored news item version. GDELT results are attributed to their publisher
    (source_id null, the link's host as name), never to GDELT. document_ref is our stored row (title, link, text file)."""
    gdelt = item.source_id == "src_gdelt"
    host = (item.url or "").split("//", 1)[-1].split("/", 1)[0] or "unknown publisher"
    return {"evidence_id": evidence_id, "kind": "article", "source_id": None if gdelt else item.source_id,
            "source_name": host if gdelt else _source_name(registries, item.source_id, item.source_id),
            "url": item.url, "title": cut(item.title, 300), "author": None, "author_ref": None,
            "language": item.language, "published_at": item.published_at, "fetched_at": item.fetched_at,
            "available_at": item.fetched_at, "excerpt": cut(text, 600) if text else None,
            "content_hash": _norm_sha(item.fingerprint), "document_ref": item.item_id, "captured_by": "tool",
            "reliability": None, "credibility": None}


def evidence_from_record(stored: StoredRecord, *, evidence_id: str) -> dict:
    """A memory_record evidence entry for one of our own stored records (a past call, its outcome or snapshot)."""
    names = {"prediction": "prediction registry", "outcome": "outcomes", "snapshot": "decision snapshots",
             "lesson": "lessons"}
    return {"evidence_id": evidence_id, "kind": "memory_record", "source_id": None,
            "source_name": names.get(stored.record_type, stored.record_type), "url": None, "title": None,
            "author": None, "author_ref": None, "language": None, "published_at": None, "fetched_at": None,
            "available_at": stored.stored_at, "excerpt": None, "content_hash": body_hash(stored),
            "document_ref": stored.record_id, "captured_by": "tool", "reliability": None, "credibility": None}


def request_echo(request: Mapping[str, Any]) -> dict:
    """The Report's copy of its request@1 (without contract, version, producer and run)."""
    keys = ("request_id", "requested_by", "asset", "question", "categories", "since", "as_of", "depth",
            "horizon_days", "max_findings", "params")
    return {k: request.get(k, [] if k == "categories" else {} if k == "params" else None) for k in keys}


def _producer(card: Mapping[str, Any]) -> dict:
    hist = card.get("history") or []
    impl = hist[-1]["implementation"] if hist else card["name"]
    return {"name": card["name"], "kind": card["kind"], "version": card["version"], "implementation": impl,
            "model": None, "prompt_ref": None, "code_ref": None}


def _shell(card: Mapping[str, Any], request: Mapping[str, Any], state: RunState, clock: Clock) -> dict:
    """The fields every tool Report shares (report@1.1): a child run of this cycle, created now, as of the cutoff;
    stored_at is a placeholder the writer replaces."""
    now = to_utc_str(clock.now())
    c = state.cutoff
    return {
        "contract": "report", "schema_version": "1.1", "report_id": new_id("rpt", clock.now()),
        "asset": request.get("asset") or ASSET, "producer": _producer(card), "request": request_echo(request),
        "run": {"run_id": new_id("run", clock.now()), "parent_run_id": c.run_id, "root_run_id": c.root_run_id,
                "mode": c.mode, "session_id": None, "trace_id": None, "transcript_ref": None, "started_at": now,
                "finished_at": now, "usage": None},
        "created_at": now, "as_of": c.as_of, "stored_at": now, "opinion_stage": "final", "status": "empty",
        "status_reason": None, "summary": "", "view": None, "continuity": None, "findings": [], "metrics": [],
        "evidence": [], "children": [],
        "coverage": {"categories": [], "sources_ok": [], "sources_failed": [], "gaps": []},
        "warnings": [], "errors": [], "extensions": {},
    }


def _pending(report: dict) -> PendingRecord:
    assert_valid(report, "report", "1.1")
    r = report["run"]
    return PendingRecord(record_type="report", record_id=report["report_id"], body=report,
                         run=RunRef(run_id=r["run_id"], root_run_id=r["root_run_id"], mode=r["mode"]),
                         as_of=report["as_of"])


def _p(code: str, message: str, *, field: str | None = None, source: str | None = None,
       registries: Registries | None = None) -> dict:
    return problem(code, message, field=field, source=source, reg=registries).contract()


# ------------------------------------------------------------------ prices

def prices_report(state: RunState, store: SqliteStoreReader, *, registries: Registries, calendar: MarketCalendar,
                  clock: Clock, request: Mapping[str, Any], rules: Rules = RULES) -> PendingRecord:
    """The prices tool's Report at the run's cutoff (every metric on the prices card, latest per side, readable at the
    cutoff), as a PendingRecord ready for the writer. Missing series → partial with the gap named; nothing at all →
    failed (ALL_SOURCES_FAILED). The association rate rides along as context (see module doc)."""
    card = registries.card("prices")
    if card is None:
        raise ValueError("producers.json has no prices card")
    r = _shell(card, request, state, clock)
    evidence: dict[tuple[str, str | None], dict] = {}
    lines: dict[str, list[str]] = {}
    warnings: list[dict] = []
    for name, side, obs, quote in readable_quotes(state, store, registries=registries, calendar=calendar, rules=rules):
        label = SERIES_LABELS.get(name, name)
        if obs is None or quote is None:
            if name in card["metrics"]:
                r["coverage"]["gaps"].append(f"No {label} {side} reading was stored by the cutoff.")
            continue
        key = (obs.source_id, obs.fetch_id)
        if key not in evidence:
            evidence[key] = evidence_from_observation(obs, evidence_id=new_id("evd", clock.now()), registries=registries)
        r["metrics"].append(metric_from_observation(obs, quote, metric_id=new_id("met", clock.now()),
                                                    evidence_id=evidence[key]["evidence_id"], registries=registries))
        field = f"metrics[{len(r['metrics']) - 1}]"
        if obs.source_ts is None and "no_timezone" in obs.flags:
            warnings.append(_p("NO_TIMEZONE", f"{label}: the source gave a time with no time zone; value time left "
                               "null.", field=f"{field}.observed_at", source=obs.source_id, registries=registries))
        if quote.status == "stale" and name not in (WORLD_SERIES, FX_SERIES):
            warnings.append(_p("LOCAL_STALE", f"{label} {side} is stale at the cutoff (read "
                               f"{fmt_pkt(quote.observed_at)}).", field=field, source=obs.source_id,
                               registries=registries))
        if "previous_day" in quote.flags:
            warnings.append(_p("NO_SESSION", f"{label}: no rate today; the last session's rate stays in force.",
                               field=field, source=obs.source_id, registries=registries))
        if "wide_bound" in quote.flags:
            warnings.append(_p("UNIT_SUSPECT", f"{label} {side} is more than 10% from parity: it may be the wrong unit.",
                               field=field, source=obs.source_id, registries=registries))
        lines.setdefault(label, []).append(f"{side_word(side)}{quote_words(quote)}")
    r["evidence"] = list(evidence.values())
    r["warnings"] = warnings
    r["coverage"]["sources_ok"] = list(dict.fromkeys(e["source_id"] for e in r["evidence"] if e["source_id"]))
    if not r["metrics"]:
        r["status"] = "failed"
        r["status_reason"] = "No price was readable at the cutoff."
        r["summary"] = "Prices unavailable: nothing was stored by the cutoff. This is not the same as 'no change'."
        r["errors"] = [_p("ALL_SOURCES_FAILED", "No price series had a reading stored by the cutoff.",
                          registries=registries)]
        r["warnings"] = []
    else:
        r["status"] = "partial" if r["coverage"]["gaps"] else "complete"
        r["status_reason"] = "; ".join(r["coverage"]["gaps"])[:500] or None
        r["summary"] = cut(" ".join(f"{label}: {'; '.join(ls)}." for label, ls in lines.items()), 1500) or ""
    return _pending(r)


# ------------------------------------------------------------------ news

def news_coverage(store: SqliteStoreReader, registries: Registries, as_of: str
                  ) -> tuple[list[str], list[dict], list[tuple[str, str]]]:
    """Which news sources worked at their last fetch stored by the cutoff: (sources_ok, sources_failed [{source,
    error}], partly_failed [(source_id, message)]). A source fails when every one of its active news feeds' last fetch
    failed (or it has never been fetched); a source with some feeds failing is ok, with a warning."""
    by_source: dict[str, list[tuple[str, FetchLog | None]]] = {}
    for feed in registries.active_feeds():
        if feed["kind"] not in NEWS_FEED_KINDS:
            continue
        logs = [lg for lg in store.fetch_logs(feed_id=feed["feed_id"], until=as_of)
                if lg.stored_at and lg.stored_at <= as_of]
        last = max(logs, key=lambda lg: (lg.started_at, lg.stored_at or "")) if logs else None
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
            fid, lg = bad[-1]
            why = "never fetched yet" if lg is None else (
                lg.problem.message if lg.problem else f"{lg.outcome.replace('_', ' ')}"
                + (f" (HTTP {lg.http_status})" if lg.http_status else ""))
            failed.append({"source": source_id, "error": cut(why, 300)})
    return ok, failed, partly


def default_news_since(store: SqliteStoreReader, as_of: str, rules: Rules) -> str:
    """'New' means first stored after the cutoff of the last run whose brief was shown; the first run gets the last
    24 h (PHASE1 News collector). A failed or skipped run doesn't use up news."""
    last = store.last_shown_cutoff(as_of)
    if last:
        return last
    return to_utc_str(parse_utc(as_of) - timedelta(hours=rules.first_run_news_hours))


def readable_news(store: SqliteStoreReader, state: RunState, *, since: str | None, categories: Sequence[str] | None,
                  query: str | None = None, limit: int = 200) -> list[NewsItem]:
    """News items readable at the cutoff, tagged (untagged items are stored but left out): by default the latest
    version of every item first stored after `since`; with a query, older stored items matching it."""
    c = state.cutoff
    run = c.gate_run()
    if query:
        items = store.news_search(query, stored_by=c.as_of, since=since, limit=limit)
    else:
        items = store.news_first_stored_between(since, c.as_of, categories=list(categories) if categories else None,
                                                mode="live")
    out = [i for i in items if i.categories and readable(news_gate(i), run)]
    if categories:
        out = [i for i in out if any(covers(s, cat) for s in categories for cat in i.categories)]
    return out


def ordered_story_leads(items: Sequence[NewsItem], rules: Rules) -> list[tuple[NewsItem, tuple[NewsItem, ...], int]]:
    """Story groups (goldpaper.data.dedupe.group_stories: one story at several outlets shows its earliest item with
    'also reported by N'), ordered fresh first, then old items (published 48 h or more before we first saw them), each
    newest first by first_stored_at."""
    from goldpaper.data.dedupe import group_stories  # the data builder's one grouping rule

    by_new = sorted(items, key=lambda i: (i.first_stored_at or i.stored_at or "", i.item_id), reverse=True)
    groups = group_stories(by_new, rules)
    leads = [(g.lead, tuple(g.others), g.also_reported_by) for g in groups]
    fresh = [x for x in leads if not x[0].is_old]
    old = [x for x in leads if x[0].is_old]
    key = (lambda x: (x[0].first_stored_at or x[0].stored_at or "", x[0].item_id))
    return sorted(fresh, key=key, reverse=True) + sorted(old, key=key, reverse=True)


def _category(registries: Registries, codes: Sequence[str]) -> tuple[str, list[str]]:
    active = set(registries.active(registries.categories, "code"))
    valid = [c for c in codes if c in active]
    return (valid[0] if valid else "other"), valid[1:6]


def news_report(state: RunState, store: SqliteStoreReader, *, registries: Registries, clock: Clock,
                request: Mapping[str, Any], rules: Rules = RULES,
                article_text: ArticleText | None = None) -> PendingRecord:
    """The news tool's Report: findings of type event with the source's own words (assigned_by 'rules'), categories
    from the keyword tags, newest first (old items after fresh ones), at most max_findings (default 20) then TRUNCATED.
    A feed whose last fetch failed → partial with SOURCE_FAILED; every feed failed and nothing stored to show → failed
    with ALL_SOURCES_FAILED (with stored items to show it stays partial: a feed that is down makes news partial, never
    'no news')."""
    card = registries.card("news")
    if card is None:
        raise ValueError("producers.json has no news card")
    r = _shell(card, request, state, clock)
    as_of = state.cutoff.as_of
    params = request.get("params") or {}
    query = params.get("query") if isinstance(params.get("query"), str) and params.get("query").strip() else None
    since = request.get("since") or (None if query else default_news_since(store, as_of, rules))
    cats = list(request.get("categories") or [])
    cap = request.get("max_findings") or card.get("default_max_findings") or rules.reader_news_default
    items = readable_news(store, state, since=since, categories=cats, query=query)
    leads = ordered_story_leads(items, rules)
    kept = leads[:cap]
    for lead, others, also in kept:
        text = article_text(lead) if article_text else None
        evs = [evidence_from_news(i, evidence_id=new_id("evd", clock.now()), registries=registries,
                                  text=article_text(i) if article_text and i is not lead else text)
               for i in (lead, *others)]
        r["evidence"] += evs
        cat, also_cats = _category(registries, lead.categories)
        r["findings"].append({
            "finding_id": new_id("fnd", clock.now()), "type": "event", "category": cat, "also_categories": also_cats,
            "title": cut(lead.title, 160), "statement": cut(text or lead.title, 700), "occurred_at": None,
            "published_at": lead.published_at, "available_at": lead.fetched_at, "valid_until": None,
            "entities": [], "impact": None, "confidence": None, "importance": None, "novelty": None,
            "assigned_by": "rules", "evidence_ids": [e["evidence_id"] for e in evs], "metric_ids": [],
            "derived_from": [], "supersedes": None, "supersede_reason": None, "forecast": None,
            "scenario_tags": [], "extensions": {}})
    for i, e in enumerate(r["evidence"]):
        if e["published_at"] is None:
            r["warnings"].append(_p("NO_PUBLISH_TIME", "Feed item has no publication time; left null.",
                                    field=f"evidence[{i}].published_at", source=e["source_id"],
                                    registries=registries))
    if len(leads) > cap:
        r["warnings"].insert(0, _p("TRUNCATED", f"Kept the newest {cap} of {len(leads)} stories; ask again with "
                                   "categories or a query for the rest.", field="findings", registries=registries))
    ok, failed, partly = news_coverage(store, registries, as_of)
    r["coverage"] = {"categories": cats or list(card.get("categories") or []), "sources_ok": ok,
                     "sources_failed": failed, "gaps": []}
    for source_id, msg in partly:
        r["warnings"].append(_p("SOURCE_FAILED", msg, source=source_id, registries=registries))
    for f in failed:
        r["warnings"].append(_p("SOURCE_FAILED", f"{_source_name(registries, f['source'], f['source'])}: "
                                f"{f['error']}", source=f["source"], registries=registries))
    window = f"since {fmt_pkt(since)}" if since else "on request"
    if failed and not ok:
        r["coverage"]["gaps"].append("Every news source failed at its last fetch."
                                     + (" These items were stored before that." if kept else ""))
    elif failed:
        r["coverage"]["gaps"].append("Failed: " + ", ".join(_source_name(registries, f["source"], f["source"])
                                                            for f in failed) + ".")
    if failed and not ok and not kept:
        r["status"], r["status_reason"] = "failed", "No source could be read."
        r["summary"] = "News unavailable this cycle: every source failed. This is not the same as 'no news'."
        r["errors"] = [_p("ALL_SOURCES_FAILED", "Every news source failed; see coverage.sources_failed.",
                          registries=registries)]
        r["warnings"], r["evidence"] = [], []
        return _pending(r)
    counts: dict[str, int] = {}
    for f in r["findings"]:
        counts[f["category"]] = counts.get(f["category"], 0) + 1
    parts = [f"{len(kept)} {'story' if len(kept) == 1 else 'stories'} {window}"
             + (f" (of {len(leads)})" if len(leads) > len(kept) else "")]
    if counts:
        parts.append(", ".join(f"{n} {c}" for c, n in sorted(counts.items(), key=lambda x: (-x[1], x[0]))))
    if failed:
        parts.append("Failed: " + ", ".join(_source_name(registries, f["source"], f["source"]) for f in failed))
    r["summary"] = cut(". ".join(parts) + ".", 1500) or ""
    r["status"] = "partial" if (failed or partly) else ("complete" if kept else "empty")
    r["status_reason"] = cut("; ".join(r["coverage"]["gaps"] + [m for _, m in partly]), 500) or None
    return _pending(r)


# ------------------------------------------------------------------ memory

def resolved_calls(store: SqliteStoreReader, state: RunState) -> list[tuple[StoredRecord, StoredRecord]]:
    """(prediction, its latest call outcome) for every past call with a call outcome readable at the cutoff, newest
    outcome first. Calls of this run's own cycle are left out."""
    c = state.cutoff
    run = c.gate_run()
    stored_by = None if c.mode == "backfill" else c.as_of
    latest: dict[str, StoredRecord] = {}
    for o in store.records("outcome", stored_by=stored_by):
        if o.body.get("component") != "call" or not readable(record_gate(o), run):
            continue
        tid = o.body.get("target_id")
        if tid and (tid not in latest or o.seq > latest[tid].seq):
            latest[tid] = o
    out = []
    for tid, o in latest.items():
        p = store.record(tid)
        if p is None or p.record_type != "prediction" or not readable(record_gate(p), run):
            continue
        if (p.run and p.run.root_run_id == c.root_run_id):
            continue
        out.append((p, o))
    return sorted(out, key=lambda po: (po[1].stored_at, po[1].seq), reverse=True)


def call_label(body: Mapping[str, Any]) -> str:
    """'prd_… (cutoff 20 Oct 2026, 18:00 PKT)': how a past call is named to the model, never 'your view'."""
    return f"{body['prediction_id']} (cutoff {fmt_pkt(body['as_of'])})"


def called_price(body: Mapping[str, Any]) -> str | None:
    """The TT-bar sell the call saw (its frozen market conditions)."""
    return next((m["value"] for m in body.get("market_conditions", [])
                 if (m["name"], m["side"]) == (TT_SERIES, "sell")), None)


DEADLINE_TAG = re.compile(r"deadline_at=([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)")


def deadline_day(deadline_at: str):
    """The Karachi date of a deadline session (a deadline is 19:00Z: midnight in Karachi at the session's end)."""
    return (parse_utc(deadline_at) - timedelta(seconds=1)).astimezone(PKT).date()


def deadline_note(deadline_at: str, calendar_version: str) -> str:
    """The machine-readable deadline sentence write_prediction puts in a call's note (prediction@1 has no deadline
    field yet): 'Deadline: end of 12 Nov 2026 (deadline_at=2026-11-12T19:00:00Z, calendar 1.0).'"""
    d = deadline_day(deadline_at)
    return f"Deadline: end of {d.day} {d.strftime('%b %Y')} (deadline_at={deadline_at}, calendar {calendar_version})."


BASELINE_NOT_YET = "baseline=not_yet_available"


def stored_baseline(body: Mapping[str, Any]) -> float | None:
    """A call's no-skill baseline as the scoreboard should read it: None while it was 'not yet available' (fewer than
    20 trading days stored when the call was written; prediction@1 still needs a number there, so write_prediction
    stores a fixed fallback and marks the note with 'baseline=not_yet_available')."""
    if BASELINE_NOT_YET in (body.get("note") or ""):
        return None
    return body.get("baseline")


def fixed_deadline(body: Mapping[str, Any], calendar: MarketCalendar) -> str:
    """A call's deadline, fixed when it was written (PHASE1 Checks engine: later edits to the holiday list don't move
    it): the deadline_at in its note; for a call without one, as_of + deadline_sessions on the calendar given."""
    m = DEADLINE_TAG.search(body.get("note") or "")
    if m:
        return m.group(1)
    n = int((body.get("exit_rules") or {}).get("deadline_sessions") or 12)
    return calendar.session_deadline(body["as_of"], n)


def memory_report(state: RunState, store: SqliteStoreReader, *, registries: Registries, clock: Clock,
                  request: Mapping[str, Any], rules: Rules = RULES) -> PendingRecord:
    """The memory tool's Report (version 1.1.0): resolved past calls with their outcomes readable at the cutoff, up to
    10, as findings of type record; status empty until the first outcome exists. Past calls are labelled
    'prd_… (cutoff …)', never 'your view'. params: query (words that must all appear in the call's rationale), kind
    (lesson | past_prediction; lessons arrive in Phase 2, so 'lesson' is empty), since (outcomes stored after it)."""
    card = registries.card("memory")
    if card is None:
        raise ValueError("producers.json has no memory card")
    r = _shell(card, request, state, clock)
    params = request.get("params") or {}
    cap = min(request.get("max_findings") or card.get("default_max_findings") or rules.memory_max_items,
              rules.memory_max_items)
    r["coverage"]["categories"] = ["memory.past_prediction"]
    if params.get("kind") == "lesson":
        r["coverage"]["categories"] = ["memory.lesson"]
        r["summary"] = "No lessons yet: lesson records arrive in Phase 2."
        return _pending(r)
    since = request.get("since")
    words = [w.lower() for w in str(params.get("query") or "").split() if w.strip()]
    found = []
    for p, o in resolved_calls(store, state):
        if since and o.stored_at <= since:
            continue
        text = f"{p.body.get('rationale', '')} {p.body.get('call', '')}".lower()
        if words and not all(w in text for w in words):
            continue
        found.append((p, o))
    kept = found[:cap]
    tally: dict[str, int] = {}
    for p, o in kept:
        b, ob = p.body, o.body
        result = ob.get("result", "unresolved")
        tally[result] = tally.get(result, 0) + 1
        ev_p = evidence_from_record(p, evidence_id=new_id("evd", clock.now()))
        ev_o = evidence_from_record(o, evidence_id=new_id("evd", clock.now()))
        r["evidence"] += [ev_p, ev_o]
        er = b.get("exit_rules", {})
        price = called_price(b)
        net = f"; net Rs {Decimal(ob['net_pkr']):,.0f}" if ob.get("net_pkr") else ""
        statement = (f"{b['call']} one 2-tola bar"
                     + (f" with the TT-bar sell at Rs {Decimal(price):,.0f}" if price else "")
                     + f"; target Rs {Decimal(er.get('target', '0')):,.0f} and stop "
                     f"Rs {Decimal(er.get('stop', '0')):,.0f}"
                     f" on the TT-bar buy over {er.get('deadline_sessions', rules.call_horizon_sessions)} trading days."
                     f" Outcome: {RESULT_WORDS.get(result, result)} (resolved {fmt_pkt(o.stored_at)}){net}.")
        r["findings"].append({
            "finding_id": new_id("fnd", clock.now()), "type": "record", "category": "memory.past_prediction",
            "also_categories": [], "title": cut(f"{call_label(b)}: {b['call']}, {RESULT_WORDS.get(result, result)}",
                                                160),
            "statement": cut(statement, 700), "occurred_at": None, "published_at": None,
            "available_at": o.stored_at, "valid_until": None, "entities": [], "impact": None, "confidence": None,
            "importance": None, "novelty": None, "assigned_by": "rules",
            "evidence_ids": [ev_p["evidence_id"], ev_o["evidence_id"]], "metric_ids": [], "derived_from": [],
            "supersedes": None, "supersede_reason": None, "forecast": None,
            "scenario_tags": list(b.get("scenario_tags", [])), "extensions": {}})
    if len(found) > cap:
        r["warnings"].append(_p("TRUNCATED", f"Kept the newest {cap} of {len(found)} resolved calls.",
                                field="findings", registries=registries))
    if kept:
        r["status"] = "complete"
        r["summary"] = (f"{len(kept)} resolved past call{'s' if len(kept) != 1 else ''} (newest first): "
                        + ", ".join(f"{n} {RESULT_WORDS.get(k, k)}" for k, n in sorted(tally.items())) + ".")
    else:
        r["summary"] = "No past call has resolved yet." if not words else "No resolved past call matches the query."
    return _pending(r)
