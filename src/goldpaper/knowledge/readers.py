"""The predictor's, the critic's and the specialists' read tools. Every read passes gate.gateway(); a record that does
not exist answers like one past the gate. Ids returned go into state.read_ids, Digests into state.seen. The history
tools return stored rows that pass the gate; the analysis tools compute over them (knowledge.analysis). The conversion
tools use units.py, as the price check does, and round only their answer. With specialists on, a Scope keeps each
caller's news and asks to its categories: a specialist's own, the predictor's every one no specialist owns."""

from __future__ import annotations

from datetime import timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from functools import partial
from typing import Any, Callable, Mapping

from goldpaper import units
from goldpaper.config import ROLES, RULES, Rules
from goldpaper.contracts import Registries, covers, dec, problem
from goldpaper.data.db import SqliteStoreReader
from goldpaper.data.writer import StoreWriter
from goldpaper.ids import new_id
from goldpaper.decision import scoreboard
from goldpaper.knowledge import analysis as an, reports as rp, strategy
from goldpaper.knowledge.digest import BUILD_DIGEST_VERSION, build_digest
from goldpaper.knowledge.gate import NOT_AVAILABLE, gateway, news_gate, record_gate
from goldpaper.knowledge.reports import Scope, scoped
from goldpaper.records.write_tools import SIGNALS
from goldpaper.timeutil import Clock, MarketCalendar, fmt_pkt, karachi_date, parse_utc, to_utc_str
from goldpaper.types import NewsItem, Observation, RunState, StoredRecord

NEVER = "9999-12-31T23:59:59Z"
ANSWER_PLACES = Decimal("1e-10")
PROBLEM_TEXT = {
    NOT_AVAILABLE: "Not available at the cutoff: this record does not exist for this run (it is from another run and "
                   "was stored after the cutoff, or it was never stored).",
}
NEWS_HISTORY_MAX = 100
NEWS_EXCERPT_CHARS, NEWS_TEXT_CHARS = 300, 6000
PRICE_COLUMNS = ("date", "side", "value", "status", "source", "read_at", "observation_id")
RULES_NOTE = ("Context only, never a decision: price rules are evidence of basis 'price'; they time entries and set "
              "levels but cannot carry a direction alone. Parity, not the TT-bar. Each window counts once (no "
              "overlap); a share from few windows means little.")


def answer_number(x: Decimal) -> str:
    """A conversion's answer: half-even to 10 decimal places, trailing zeros dropped."""
    return format(x.quantize(ANSWER_PLACES, ROUND_HALF_EVEN).normalize(), "f")


class Readers:

    def __init__(self, *, state: RunState, store: SqliteStoreReader, writer: StoreWriter, registries: Registries,
                 clock: Clock, rules: Rules = RULES, article_text: rp.ArticleText | None = None):
        self.state, self.store, self.writer, self.registries = state, store, writer, registries
        self.clock, self.rules, self.article_text = clock, rules, article_text
        self.last_reads: list[dict] = []
        self.scope: Scope | None = None    # None: Phase 2, every category

    def _hidden(self, stored: StoredRecord) -> bool:
        """What a specialist never reads: a predictor or critic record, another specialist's Report of this cycle."""
        if not (self.scope and self.scope.own):
            return False
        b = stored.body
        return stored.record_type != "report" or b["producer"]["name"] in ROLES or (
            b["producer"]["kind"] != "tool" and b["producer"]["name"] != self.state.role
            and b["run"]["root_run_id"] == self.state.cutoff.root_run_id)

    def _refuse(self, code: str, message: str | None = None, *, field: str | None = None) -> dict:
        return {"problems": [problem(code, message or PROBLEM_TEXT[code], field=field, reg=self.registries).contract()]}

    def _check(self, read: dict) -> str | None:
        code = gateway(read, self.state.gate_run())
        self.last_reads.append({"read": read, "answer": code or "ok"})
        return code

    def _absent(self, tool: str, record_type: str, why: str | None = None) -> dict:
        gate = {"root_run_id": None, "mode": "live", "as_of": NEVER, "stored_at": NEVER, "available_at": None}
        self._check({"tool": tool, "record_type": record_type, "gate": gate})
        return self._refuse(NOT_AVAILABLE, why)

    def _report_read(self, stored: StoredRecord, tool: str, **more: Any) -> dict:
        """A Report's read, by its id (and what of it: a review's missed evidence excludes what its run read)."""
        return {"tool": tool, "record_type": "report", "report_id": stored.record_id, **more,
                "producer": stored.body["producer"]["name"], "root_run_id": stored.body["run"]["root_run_id"],
                "gate": record_gate(stored)}

    # --- ask
    def ask(self, producer: str, tool_input: Mapping[str, Any]) -> dict:
        """Run a producer as of the cutoff, store its Report, return its Digest."""
        self.last_reads = []
        c = self.state.cutoff
        if code := self._check({"tool": "ask", "record_type": "digest", "producer": producer,
                                "root_run_id": c.root_run_id}):
            return self._refuse(code)
        try:
            since = rp.model_time(tool_input.get("since"))
        except ValueError:
            return self._refuse("LLM_OUTPUT_INVALID", f"since {tool_input.get('since')!r} is not a real date or time; "
                                "use YYYY-MM-DD (Karachi time) or a date-time with its zone.", field="since")
        params = dict(tool_input.get("params") or {})
        price_only = self.scope and self.scope.own and self.scope.keeps(rp.TECHNICALS)
        if price_only and producer not in ("prices", "technicals"):
            return self._refuse("UNKNOWN_VALUE", "A price-only view asks only prices and technicals.", field="producer")
        if producer == "technicals" and (params.get("series") or "tt_bar_buy") not in an.SERIES:
            return self._refuse("LLM_OUTPUT_INVALID", f"params.series must be one of {', '.join(an.SERIES)}.",
                                field="params")
        active, serves = set(self.registries.active(self.registries.categories, "code")), \
            self.registries.card(producer, "tool")["categories"]
        asked = tool_input.get("categories") or []
        kept = [x for x in asked if x in active and (not serves or any(covers(s, x) or covers(x, s) for s in serves))]
        warnings = [problem("UNKNOWN_VALUE", f"Unknown category {x!r}; left out." if x not in active else
                            f"{producer} does not cover {x!r} (it covers {', '.join(serves)}); left out.",
                            field="categories", reg=self.registries).contract() for x in asked if x not in kept]
        if self.scope and (pool := kept or serves):   # every category it covers that this caller's readers serve
            if not (kept := scoped(self.registries, pool, self.scope)):
                return self._refuse("UNKNOWN_VALUE", (f"{producer} serves none of your categories here: ask "
                                                      f"{', '.join(rp.askable(self.registries, self.scope))}; there "
                                                      "are no other tools."
                                                      if self.scope.own else f"A specialist owns what {producer} "
                                                      "covers here: ask the specialist (the Agent tool)."),
                                    field="categories")
        request = {"request_id": new_id("req", self.clock.now()), "requested_by": self.state.role, "asset": rp.ASSET,
                   "question": tool_input.get("question"), "categories": kept,
                   "since": min(since, c.as_of) if since else None, "as_of": c.as_of,
                   "max_findings": tool_input.get("max_findings"), "params": params}
        pending = {"prices": rp.prices_report, "macro": rp.macro_report, "technicals": an.technicals_report,
                   "news": partial(rp.news_report, article_text=self.article_text, rules=self.rules),
                   "voices": partial(rp.voices_report, article_text=self.article_text)}[producer](
            self.state, self.store, registries=self.registries, clock=self.clock, request=request)
        stored = self.writer.append_records([pending])[0]
        self.state.read_ids.append(stored.record_id)
        self.state.seen.append({"report_id": stored.record_id, "content_hash": rp.body_hash(stored),
                                "signals": c.signals, "digest_builder_version": BUILD_DIGEST_VERSION})
        return {"digest": build_digest(stored.body, signals=c.signals)} | ({"problems": warnings} if warnings else {})

    # --- get_report and get_finding
    def get_report(self, report_id: str, section: str | None = None) -> dict:
        """A Report (a section of it), or a reasoning record, as of the cutoff; to a review's pass B, a review too
        (its pass A's words); to its pass A, a view without its review_if (a review it set off would tell the
        outcome)."""
        self.last_reads = []
        stored, rv = self.store.record(report_id), self.state.review or {}
        kinds = ("report", "reasoning", "review") if rv.get("pass") == "B" else ("report", "reasoning")
        if stored is None or stored.record_type not in kinds or self._hidden(stored):
            return self._absent("get_report", "report")
        report = stored.record_type == "report"
        read = self._report_read(stored, "get_report", section=section) if report else {
            "tool": "get_report", "record_type": stored.record_type, "gate": record_gate(stored)}
        if self.state.role == "predictor" and not self.state.reasoning_id and (
                not report or stored.body["producer"]["name"] == "predictor") and not gateway(
                read, self.state.gate_run()):   # a fresh view first (Stage 17); no gate read is logged
            return self._refuse("FRESH_VIEW_FIRST", "Your last view and reasoning come after you write your reasoning: "
                                                   "form today's view from today's evidence first.")
        if code := self._check(read):
            return self._refuse(code)
        self.state.read_ids.append(stored.record_id)
        if section in (None, "findings"):   # read in full: a summary or one finding is not the Report
            self.state.opened.add(stored.record_id)
        if not report:
            return {stored.record_type: dict(stored.body)}
        if section is None:   # a specialist never sees the question a follow-up asked (it may name the position)
            return {"report": _for_pass_a(stored.body) if rv.get("pass") == "A" else dict(stored.body) | (
                {"request": dict(stored.body["request"], question=None)} if self.scope and self.scope.own else {})}
        return {"report_id": stored.record_id, "section": section, section: stored.body[section]}

    def get_finding(self, finding_id: str) -> dict:
        self.last_reads = []
        reports = (self.store.record(i) for i in reversed(self.state.read_ids) if i.startswith("rpt_"))
        found = next(((r, f) for r in reports for f in r.body["findings"] if f["finding_id"] == finding_id), None)
        if found is None or self._hidden(found[0]):   # it looks only in Reports this session or pass has read
            return self._absent("get_finding", "report", f"{finding_id} is in no Report you have read: read the "
                                                         "Report that holds it with get_report first.")
        stored, finding = found
        if code := self._check(self._report_read(stored, "get_finding", finding_id=finding_id)):
            return self._refuse(code)
        ev = [e for e in stored.body["evidence"] if e["evidence_id"] in finding["evidence_ids"]]
        mets = [m for m in stored.body["metrics"] if m["metric_id"] in finding["metric_ids"]]
        return {"report_id": stored.record_id, "finding": dict(finding), "evidence": ev, "metrics": mets}

    # --- price_history and news_history
    def _since(self, days: int) -> str:
        return to_utc_str(parse_utc(self.state.cutoff.as_of) - timedelta(days=days))

    def price_history(self, series: str, days: int) -> dict:
        """The last reading of each Karachi day and side stored by the cutoff, oldest first, one row each."""
        self.last_reads = []
        c = self.state.cutoff
        self._check({"tool": "price_history", "record_type": "observation", "series": series, "days": days})
        last = sorted(((d, o) for side in (self.registries.metric(series) or {}).get("sides", ())
                       for d, o in an.day_closes(self.store, c, series, side, self._since(days))),
                      key=lambda x: (x[0], x[1].side))
        self.state.read_ids.extend(o.observation_id for _, o in last)
        return {"series": series, "label": rp.series_label(series, None), "unit": last[0][1].unit if last else None,
                "columns": list(PRICE_COLUMNS),
                "rows": [[str(d), o.side, answer_number(Decimal(o.value)), o.status,
                          rp.source_name(self.registries, o.source_id), fmt_pkt(o.observed_at, with_date=False),
                          o.observation_id] for d, o in last],
                "note": "Stored since collection began; world gold (World Bank monthly averages, or gold-api daily) "
                        "and the interbank dollar (APP's archive) also before it, backfilled and marked by their "
                        "source." + " Use WebSearch for older history." * (self.state.role != "reviewer")}

    def news_history(self, days: int, query: str | None = None) -> dict:
        """Stored, tagged items first stored in the last `days`, newest first, at most NEWS_HISTORY_MAX."""
        self.last_reads = []
        self._check({"tool": "news_history", "record_type": "news", "days": days, "query": query})
        found = rp.readable_news(self.store, self.state, since=self._since(days), categories=None,
                                 query=(query or "").strip() or None)
        items = [i for i in found if self.scope is None or self.scope.any(i.categories)][:NEWS_HISTORY_MAX]
        self.state.read_ids.extend(i.item_id for i in items)
        out = {"items": [self._item(i) | {"excerpt": rp.cut(self._text(i), NEWS_EXCERPT_CHARS)} for i in items],
               "count": len(items)}
        return out | ({"note": f"{len(found)} stored items match, none in your categories: " + (
            "they are not yours to read." if self.scope.own else "a specialist owns them: ask it (the Agent tool).")}
            if found and not items else {})

    def _text(self, item: NewsItem) -> str | None:
        return self.article_text(item) if self.article_text else None

    def _item(self, i: NewsItem) -> dict:
        return {"item_id": i.item_id, "title": i.title, "source": rp.publisher(i, self.registries), "url": i.url,
                "published_at": i.published_at and fmt_pkt(i.published_at),
                "first_stored_at": fmt_pkt(i.first_stored_at), "categories": list(i.categories)}

    def read_news(self, item_id: str) -> dict:
        """One stored item's article text (at most NEWS_TEXT_CHARS; None when the feed gave only a title or the text
        is past 90 days), as of the cutoff."""
        self.last_reads = []
        item = rp.news_item(self.store, item_id)
        if item is None or (self.scope and not self.scope.any(item.categories)):
            return self._absent("read_news", "news")
        if code := self._check({"tool": "read_news", "record_type": "news", "item_id": item.item_id,
                                "gate": news_gate(item)}):
            return self._refuse(code)
        self.state.read_ids.append(item.item_id)
        self.state.opened.add(item.item_id)
        return self._item(item) | {"text": rp.cut(self._text(item), NEWS_TEXT_CHARS)}

    # --- move_odds, daily_range and remaining_move_after_costs
    def _analysis(self, tool: Callable[..., dict], series: str, *args: Any) -> dict:
        """A tool over a series' daily closes; history too short or coarse for it is a plain refusal."""
        self.last_reads = []
        self._check({"tool": tool.__name__, "record_type": "observation", "series": series})
        try:
            return {"series": series, "label": an.LABELS[series]} | tool(
                an.points(self.store, self.state.cutoff, series), *args)
        except ValueError as e:
            return self._refuse(NOT_AVAILABLE, str(e))

    def move_odds(self, series: str, days: int, move_pct: str | None = None) -> dict:
        """move_pct by default the run's flat band (rp.flat_band), so its flat is the views' flat."""
        if move_pct is None:
            buy, sell = (rp.readable_latest(self.store, self.state, rp.TT_SERIES, s) for s in ("buy", "sell"))
            if buy is None or sell is None:
                return self._refuse(NOT_AVAILABLE, "No TT-bar buy and sell were stored by the cutoff: give move_pct.")
            move_pct = str(rp.flat_band(sell.value, buy.value, self.rules.packing_per_tola_pkr)[1])
        return self._analysis(an.move_odds, series, days, move_pct)

    def daily_range(self, series: str, days: int) -> dict:
        return self._analysis(an.daily_range, series, days, karachi_date(self.state.cutoff.as_of))

    def bracket_odds(self, target: str, stop: str, entry: str | None = None) -> dict:
        """From the TT-bar buy and sell stored by the cutoff; entry by default the sell plus packing. The windows
        start at the TT-bar buy now for a holding (entry the TT-bar buy now), else at the entry less the flat band."""
        self.last_reads = []
        self._check({"tool": "bracket_odds", "record_type": "observation", "series": "tt_bar_buy"})
        st = self.state
        buy, sell = (rp.readable_latest(self.store, st, rp.TT_SERIES, s) for s in ("buy", "sell"))
        if buy is None or sell is None:
            return self._refuse(NOT_AVAILABLE, "No TT-bar buy and sell were stored by the cutoff.")
        now, band = dec(buy.value), rp.flat_band(sell.value, buy.value, self.rules.packing_per_tola_pkr)[0]
        cost = dec(entry) if entry else now + band
        start = now if cost == now else cost - band
        try:
            out = an.bracket_odds({s: an.points(self.store, st.cutoff, s) for s in ("tt_bar_buy", "parity")},
                                  start=start, target=target, stop=stop, entry=cost)
        except ValueError as e:
            return self._refuse("LLM_OUTPUT_INVALID", str(e), field="target" if dec(target) <= start else "stop")
        if all("refused" in h for h in out["horizons"]):
            return self._refuse(NOT_AVAILABLE, " ".join(h["refused"] for h in out["horizons"]))
        st.read_ids.extend([buy.observation_id, sell.observation_id])
        return {"tt_bar_buy_now": str(now)} | out | {"ids": [buy.observation_id, sell.observation_id]}

    def remaining_move_after_costs(self, tolas: int, scenarios: list, horizon: str) -> dict:
        """At the TT-bar buy and sell stored by the cutoff; with the scenarios' chances of up, flat and down, each
        price classed on the flat band as views are scored (scoreboard.dir3), kept with the horizon they price for
        write_view (the predictor's), in call order."""
        st = self.state
        buy, sell = (rp.readable_latest(self.store, st, rp.TT_SERIES, s) for s in ("buy", "sell"))
        if buy is None or sell is None:
            return self._refuse(NOT_AVAILABLE, "No TT-bar buy and sell were stored by the cutoff.")
        try:
            out = an.after_costs(tolas, scenarios, tt_sell=sell.value, tt_buy=buy.value,
                                 packing=self.rules.packing_per_tola_pkr)
        except ValueError as e:
            return self._refuse("LLM_OUTPUT_INVALID", str(e), field="scenarios")
        band = rp.flat_band(sell.value, buy.value, self.rules.packing_per_tola_pkr)[0]
        split = dict.fromkeys(("up", "flat", "down"), Decimal(0))
        for s in scenarios:
            split[scoreboard.dir3(dec(buy.value), dec(s["price"]), band)] += dec(s["chance"])
        st.read_ids.extend([buy.observation_id, sell.observation_id])
        if st.role == "predictor":   # only the predictor's own answers back its trade, never the critic's
            st.after_costs.append({"tolas": tolas, "horizon": horizon} | split
                                  | {"waiting_cost": dec(out["waiting_cost"])})
        return out | {"chances_by_flat_band": {k: str(v) for k, v in split.items()},
                      "ids": [buy.observation_id, sell.observation_id]}

    def strategy_signals(self) -> dict:
        """The three price rules over parity's daily closes at the cutoff (knowledge.strategy), with the round trip
        at the stored TT-bar prices as the bar a window must beat."""
        self.last_reads = []
        self._check({"tool": "strategy_signals", "record_type": "observation", "series": "parity"})
        buy, sell = (rp.readable_latest(self.store, self.state, rp.TT_SERIES, s) for s in ("buy", "sell"))
        pts = [p for p in an.points(self.store, self.state.cutoff, "parity") if not p.monthly]
        if not (buy and sell and pts):
            return self._refuse(NOT_AVAILABLE, "The rules need the TT-bar buy and sell and parity's daily closes "
                                               "stored by the cutoff.")
        each = dec(sell.value) + self.rules.packing_per_tola_pkr
        cost = (each - dec(buy.value)) / each
        return {"series": "parity", "label": an.LABELS["parity"], "last_close": {
            "date": str(pts[-1].day), "value": an._num(pts[-1].value)}, "round_trip_pct": an._num(cost * 100, 2),
            "rules": strategy.signals(pts, cost), "note": RULES_NOTE}

    def disagreement_map(self) -> dict:
        """From each specialist's first pass of this run (its latest Report when not asked): per horizon the views'
        chances, the pairs at 0.6 or above on opposite sides and the trimmed mean; technicals' chances (which of its
        levels comes first, not direction) stay out. Code-built, no model text."""
        self.last_reads, rows, views = [], [], []
        for name, stored in rp.specialist_firsts(self.store, self.state).items():
            if stored is None or self._check(self._report_read(stored, "disagreement_map")):
                rows.append({"specialist": name, "report_id": None, "pass": self.state.picks[name]["pass"],
                             "status": "not asked yet" if self.state.picks[name]["pass"] else "no Report"})
                continue
            b = stored.body
            self.state.read_ids.append(b["report_id"])   # shown: the orchestrator may cite it
            rows.append({"specialist": name, "report_id": b["report_id"], "pass": b["continuity"]["pass"],
                         "status": b["status"], "cutoff": b["as_of"], "level_first": name == rp.TECHNICALS,
                         "this_run": b["run"]["root_run_id"] == self.state.cutoff.root_run_id})
            views += [(name, v) for v in b.get("views", []) if name != rp.TECHNICALS]
        horizons = []
        for h, _ in rp.HORIZONS:
            mine = [(n, v["chances"]) for n, v in views if v["horizon"] == h]
            horizons.append({"horizon": h, "views": [{"specialist": n, **c} for n, c in mine],
                             "opposing": [[a, b] for a, ca in mine for b, cb in mine
                                          if Decimal(ca["up"]) >= rp.OPPOSING <= Decimal(cb["down"])],
                             "trimmed_mean": rp.trimmed_mean([c for _, c in mine])})
        return {"specialists": rows, "horizons": horizons}

    def forecasters(self) -> dict:
        """forecasters.json's active entries: whom a call may name, each with its track record."""
        self.last_reads = []
        records = scoreboard.track_records(self.store, self.state.cutoff, self.rules,
                                           MarketCalendar.from_registry(self.registries.root))
        return {"forecasters": [{k: f[k] for k in ("forecaster_id", "name", "kind", "note")} | {
            "record": scoreboard.track_record(records.get(f["forecaster_id"], {}), self.rules.track_min_calls)}
                                for f in self.registries.raw["forecasters"]["items"] if f["status"] == "active"],
                "note": f"A record counts from {self.rules.track_min_calls} scored calls in a horizon. A voice not "
                        "listed is unlisted: leave forecaster_id out."}

    def scoreboard(self) -> dict:
        self.last_reads = []
        self._check({"tool": "scoreboard", "record_type": "report"})
        s = scoreboard.compute(self.store, self.state.cutoff, self.rules,
                               MarketCalendar.from_registry(self.registries.root))
        return {k: s[k] for k in ("as_of", "scored", "open", "unresolved", "lines")}

    # --- convert_units and convert_currency
    def convert_units(self, d: Mapping[str, Any]) -> dict:
        out = units.convert_units(d["value"], d["from_unit"], d["to_unit"], d["kind"])
        return {"result": answer_number(out), "unit": d["to_unit"], "kind": d["kind"]}

    def convert_currency(self, d: Mapping[str, Any]) -> dict:
        """At the mid of the open-market dollar's buy and sell stored by the cutoff."""
        st = self.state
        buy, sell = (rp.readable_latest(self.store, st, rp.FX_SERIES, side) for side in ("buy", "sell"))
        if buy is None or sell is None:
            return self._refuse(NOT_AVAILABLE, "No open-market dollar buy and sell were stored by the cutoff, so "
                                "nothing can be converted.")
        mid = units.fx_mid(buy.value, sell.value)
        try:
            out = units.convert_currency(d["amount"], d["from"], d["to"], mid)
        except ValueError as e:
            return self._refuse("LLM_OUTPUT_INVALID", str(e), field="to")
        st.read_ids.extend([buy.observation_id, sell.observation_id])

        def rate(o: Observation) -> dict:
            return {"rate": o.value, "read_at": fmt_pkt(o.observed_at),
                    "status": rp.price_quote(o, st.cutoff.slot).status}
        return {"result": answer_number(out), "currency": d["to"], "mid_rate": answer_number(mid), "buy": rate(buy),
                "sell": rate(sell), "source": rp.source_name(self.registries, buy.source_id)}


def _for_pass_a(body: Mapping[str, Any]) -> dict:
    """A Report as a review's pass A reads it: a view without its review_if."""
    x = body.get("extensions", {}).get(SIGNALS) or {}
    kept = {k: v for k, v in x.items() if k != "review_if"}
    return dict(body) | ({"extensions": body["extensions"] | {SIGNALS: kept}} if kept != x else {})
