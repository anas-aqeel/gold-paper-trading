"""The predictor's read tools. Every read passes gate.gateway(); a record that does not exist answers like one past the
gate. Ids returned go into state.read_ids, Digests into state.seen. The history tools return stored rows that pass the
gate. The conversion tools use units.py, as the price check does, and round only their answer."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Mapping

from goldpaper import units
from goldpaper.config import RULES, Rules
from goldpaper.contracts import Registries, problem
from goldpaper.data.db import SqliteStoreReader
from goldpaper.data.writer import StoreWriter
from goldpaper.ids import new_id
from goldpaper.knowledge import reports as rp
from goldpaper.knowledge.digest import BUILD_DIGEST_VERSION, build_digest
from goldpaper.knowledge.gate import NOT_AVAILABLE, gateway, observation_gate, readable, record_gate
from goldpaper.timeutil import PKT, Clock, fmt_pkt, karachi_date, parse_utc, to_utc_str
from goldpaper.types import Observation, RunState, StoredRecord

NEVER = "9999-12-31T23:59:59Z"
ANSWER_PLACES = Decimal("1e-10")
PROBLEM_TEXT = {
    NOT_AVAILABLE: "Not available at the cutoff: this record does not exist for this run (it is from another run and "
                   "was stored after the cutoff, or it was never stored).",
}
NEWS_HISTORY_MAX = 100
PRICE_COLUMNS = ("date", "side", "value", "status", "source", "read_at", "observation_id")


def model_time(value: str | None) -> str | None:
    """A model date (YYYY-MM-DD, Karachi) or zoned date-time as stored UTC; ValueError if not real."""
    if not value:
        return None
    if len(value) == 10:
        return to_utc_str(datetime.fromisoformat(value).replace(tzinfo=PKT))
    if len(value) == 16 or (len(value) > 16 and value[16] in "+-Z"):
        value = value[:16] + ":00" + value[16:]
    return to_utc_str(datetime.fromisoformat(value.replace("Z", "+00:00")))


def answer_number(x: Decimal) -> str:
    """A conversion's answer: half-even to 10 decimal places, trailing zeros dropped."""
    return format(x.quantize(ANSWER_PLACES, ROUND_HALF_EVEN).normalize(), "f")


class Readers:

    def __init__(self, *, state: RunState, store: SqliteStoreReader, writer: StoreWriter, registries: Registries,
                 clock: Clock, rules: Rules = RULES, article_text: rp.ArticleText | None = None):
        self.state, self.store, self.writer, self.registries = state, store, writer, registries
        self.clock, self.rules, self.article_text = clock, rules, article_text
        self.last_reads: list[dict] = []

    def _refuse(self, code: str, message: str | None = None, *, field: str | None = None) -> dict:
        return {"problems": [problem(code, message or PROBLEM_TEXT[code], field=field, reg=self.registries).contract()]}

    def _check(self, read: dict) -> str | None:
        code = gateway(read, self.state.gate_run())
        self.last_reads.append({"read": read, "answer": code or "ok"})
        return code

    def _absent(self, tool: str, record_type: str) -> dict:
        gate = {"root_run_id": None, "mode": "live", "as_of": NEVER, "stored_at": NEVER, "available_at": None}
        self._check({"tool": tool, "record_type": record_type, "gate": gate})
        return self._refuse(NOT_AVAILABLE)

    def _report_read(self, stored: StoredRecord, tool: str) -> dict:
        return {"tool": tool, "record_type": "report", "producer": stored.body["producer"]["name"],
                "root_run_id": stored.body["run"]["root_run_id"], "gate": record_gate(stored)}

    # --- ask
    def ask(self, producer: str, tool_input: Mapping[str, Any]) -> dict:
        """Run a producer as of the cutoff, store its Report, return its Digest."""
        self.last_reads = []
        c = self.state.cutoff
        if code := self._check({"tool": "ask", "record_type": "digest", "producer": producer,
                                "root_run_id": c.root_run_id}):
            return self._refuse(code)
        try:
            since = model_time(tool_input.get("since"))
        except ValueError:
            return self._refuse("LLM_OUTPUT_INVALID", f"since {tool_input.get('since')!r} is not a real date or time; "
                                "use YYYY-MM-DD (Karachi time) or a date-time with its zone.", field="since")
        active = set(self.registries.active(self.registries.categories, "code"))
        asked = tool_input.get("categories") or []
        warnings = [problem("UNKNOWN_VALUE", f"Unknown category {x!r}; left out.", field="categories",
                            reg=self.registries).contract() for x in asked if x not in active]
        request = {"request_id": new_id("req", self.clock.now()), "requested_by": "predictor", "asset": rp.ASSET,
                   "question": tool_input.get("question"), "categories": [x for x in asked if x in active],
                   "since": min(since, c.as_of) if since else None, "as_of": c.as_of,
                   "max_findings": tool_input.get("max_findings"), "params": dict(tool_input.get("params") or {})}
        common = {"registries": self.registries, "clock": self.clock, "request": request}
        pending = (rp.prices_report(self.state, self.store, **common) if producer == "prices"
                   else rp.news_report(self.state, self.store, article_text=self.article_text, rules=self.rules,
                                       **common))
        stored = self.writer.append_records([pending])[0]
        self.state.read_ids.append(stored.record_id)
        self.state.seen.append({"report_id": stored.record_id, "content_hash": rp.body_hash(stored),
                                "signals": c.signals, "digest_builder_version": BUILD_DIGEST_VERSION})
        return {"digest": build_digest(stored.body, signals=c.signals)} | ({"problems": warnings} if warnings else {})

    # --- get_report and get_finding
    def get_report(self, report_id: str, section: str | None = None) -> dict:
        self.last_reads = []
        stored = self.store.record(report_id)
        if stored is None or stored.record_type != "report":
            return self._absent("get_report", "report")
        if code := self._check(self._report_read(stored, "get_report")):
            return self._refuse(code)
        self.state.read_ids.append(stored.record_id)
        if section is None:
            return {"report": dict(stored.body)}
        return {"report_id": stored.record_id, "section": section, section: stored.body[section]}

    def get_finding(self, finding_id: str) -> dict:
        self.last_reads = []
        reports = (self.store.record(i) for i in reversed(self.state.read_ids) if i.startswith("rpt_"))
        found = next(((r, f) for r in reports for f in r.body["findings"] if f["finding_id"] == finding_id), None)
        if found is None:
            return self._absent("get_finding", "report")
        stored, finding = found
        if code := self._check(self._report_read(stored, "get_finding")):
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
        rows = [o for o in self.store.select(Observation, "observation", [
            ("name = ?", series), ("mode = ?", "live"), ("stored_at <= ?", c.as_of), ("observed_at <= ?", c.as_of),
            ("observed_at >= ?", self._since(days))], "observed_at, stored_at, observation_id")
            if readable(observation_gate(o), c.gate_run())]
        last = sorted({(karachi_date(o.observed_at), o.side): o for o in rows}.items())   # the last one wins
        self.state.read_ids.extend(o.observation_id for _, o in last)
        return {"series": series, "label": rp.series_label(series, None), "unit": rows[0].unit if rows else None,
                "columns": list(PRICE_COLUMNS),
                "rows": [[str(d), o.side, answer_number(Decimal(o.value)), o.status,
                          rp.source_name(self.registries, o.source_id), fmt_pkt(o.observed_at, with_date=False),
                          o.observation_id] for (d, _), o in last],
                "note": "Stored since collection began; use WebSearch for older history."}

    def news_history(self, days: int, query: str | None = None) -> dict:
        """Stored, tagged items first stored in the last `days`, newest first, at most NEWS_HISTORY_MAX."""
        self.last_reads = []
        self._check({"tool": "news_history", "record_type": "news", "days": days, "query": query})
        items = rp.readable_news(self.store, self.state, since=self._since(days), categories=None,
                                 query=(query or "").strip() or None)[:NEWS_HISTORY_MAX]
        self.state.read_ids.extend(i.item_id for i in items)
        return {"items": [{"item_id": i.item_id, "title": i.title, "source": rp.publisher(i, self.registries),
                           "url": i.url, "published_at": i.published_at and fmt_pkt(i.published_at),
                           "first_stored_at": fmt_pkt(i.first_stored_at), "categories": list(i.categories)}
                          for i in items], "count": len(items)}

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
