"""The predictor's read tools, its only view of data (PHASE1 Readers). Owner: 'knowledge'.

Every read passes gate.gateway() (the gate, then the blind lock); a refused read returns {'problems': [...]} only, and a
record that does not exist answers NOT_AVAILABLE_AT_CUTOFF like one past the gate. Inputs were checked against the tool
schema by the gateway. Every id returned goes into state.read_ids; every Digest into state.seen. `last_reads` holds the
gateway descriptors checked and their answers for the run log.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Mapping, Sequence

from goldpaper.config import RULES, Rules
from goldpaper.contracts import ContractError, Registries, problem, read_lenient, validate
from goldpaper.data.db import SqliteStoreReader
from goldpaper.data.writer import StoreWriter
from goldpaper.ids import is_id, new_id
from goldpaper.knowledge import reports as rp
from goldpaper.knowledge.digest import BUILD_DIGEST_VERSION, build_digest
from goldpaper.knowledge.gate import LOCKED, NOT_AVAILABLE, gateway, record_gate
from goldpaper.knowledge.registries import askable_cards
from goldpaper.timeutil import PKT, Clock, MarketCalendar, to_utc_str
from goldpaper.types import RunState, StoredRecord

NEVER = "9999-12-31T23:59:59Z"
PROBLEM_TEXT = {
    NOT_AVAILABLE: "Not available at the cutoff: this record does not exist for this run (it is from another run and "
                   "was stored after the cutoff, or it was never stored).",
    LOCKED: "Locked until your blind view is stored: open calls and other runs' predictor reports can't be read "
            "before write_opinion(stage='blind') is accepted.",
}


def model_time(value: str | None) -> str | None:
    """The model's date (YYYY-MM-DD, Karachi time) or zoned date-time as a stored UTC time; ValueError if not real."""
    if not value:
        return None
    if len(value) == 10:
        return to_utc_str(datetime.fromisoformat(value).replace(tzinfo=PKT))
    if len(value) == 16 or (len(value) > 16 and value[16] in "+-Z"):
        value = value[:16] + ":00" + value[16:]
    return to_utc_str(datetime.fromisoformat(value.replace("Z", "+00:00")))


# ------------------------------------------------------------------ handles

@dataclass(frozen=True, slots=True)
class Handle:
    """What the model cites and what it stands for: observation (a price row of the brief), news (a news item),
    metric / evidence / finding (inside Report report_id), record (a past call, its snapshot or outcome)."""
    handle: str
    kind: Literal["observation", "news", "metric", "evidence", "finding", "record"]
    ref_id: str
    report_id: str | None = None


class HandleTable:
    """The run's handles, a pure function of state.read_ids in order, so the brief, the readers and the write tools
    agree and an earlier handle never changes: obs_ → m; nws_ → e; another producer's Report → c per finding, m per
    metric, e per evidence entry; prd_/snp_/out_ → e."""

    LETTER = {"observation": "m", "metric": "m", "news": "e", "evidence": "e", "record": "e", "finding": "c"}

    def __init__(self) -> None:
        self.by_handle: dict[str, Handle] = {}
        self.by_ref: dict[tuple[str, str], Handle] = {}
        self.count = {"m": 0, "e": 0, "c": 0}
        self.seen_ids: set[str] = set()

    @classmethod
    def build(cls, state: RunState, store: SqliteStoreReader) -> "HandleTable":
        t = cls()
        for rid in state.read_ids:
            t.add_id(rid, store)
        return t

    def _add(self, kind: str, ref_id: str, report_id: str | None = None) -> Handle:
        if (kind, ref_id) not in self.by_ref:
            letter = self.LETTER[kind]
            self.count[letter] += 1
            h = Handle(f"{letter}{self.count[letter]}", kind, ref_id, report_id)  # type: ignore[arg-type]
            self.by_handle[h.handle] = self.by_ref[(kind, ref_id)] = h
        return self.by_ref[(kind, ref_id)]

    def add_id(self, rid: str, store: SqliteStoreReader) -> str | None:
        """Add one read id; return the handle it stands for (None for a Report or an unknown prefix)."""
        if rid in self.seen_ids:
            return self.handle_of(rid)
        self.seen_ids.add(rid)
        kind = {"obs": "observation", "nws": "news", "prd": "record", "snp": "record", "out": "record"}.get(rid[:3])
        if kind:
            return self._add(kind, rid).handle
        rec = store.record(rid) if rid.startswith("rpt_") else None
        if rec is not None and rec.body["producer"]["name"] != "predictor":
            for key, kind in (("findings", "finding"), ("metrics", "metric"), ("evidence", "evidence")):
                for x in rec.body[key]:
                    self._add(kind, x[f"{kind}_id"], rid)
        return None

    def get(self, handle: str) -> Handle | None:
        return self.by_handle.get(handle)

    def handle_of(self, ref_id: str) -> str | None:
        return next((h.handle for (_, r), h in self.by_ref.items() if r == ref_id), None)

    def for_report(self, report_id: str) -> dict[str, str]:
        return {h.handle: h.ref_id for h in self.by_handle.values() if h.report_id == report_id}

    def for_ids(self, ids: Sequence[str]) -> dict[str, str]:
        return {h.handle: h.ref_id for h in self.by_handle.values() if h.ref_id in set(ids)}


# ------------------------------------------------------------------ the readers

class Readers:
    """One per run. Each method returns a JSON-ready dict: a Digest, a Report (section), records@1, or problems."""

    def __init__(self, *, state: RunState, store: SqliteStoreReader, writer: StoreWriter, registries: Registries,
                 calendar: MarketCalendar, clock: Clock, rules: Rules = RULES,
                 article_text: rp.ArticleText | None = None):
        self.state, self.store, self.writer, self.registries = state, store, writer, registries
        self.calendar, self.clock, self.rules, self.article_text = calendar, clock, rules, article_text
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

    def _handles(self) -> HandleTable:
        return HandleTable.build(self.state, self.store)

    # --- ask
    def ask(self, producer: str, tool_input: Mapping[str, Any]) -> dict:
        """Run the prices, news or memory producer as of the cutoff (code stamps ids, cutoff and run), store its
        Report, return its Digest and handles. Unknown categories are dropped with a warning."""
        self.last_reads = []
        c = self.state.cutoff
        if producer not in [cd["name"] for cd in askable_cards(self.registries)]:
            return self._refuse("UNKNOWN_VALUE", f"There is no reader called {producer!r}.", field="producer")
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
                   "depth": tool_input.get("depth") or "normal", "horizon_days": tool_input.get("horizon_days"),
                   "max_findings": tool_input.get("max_findings"), "params": dict(tool_input.get("params") or {})}
        common = {"registries": self.registries, "clock": self.clock, "request": request, "rules": self.rules}
        pending = (rp.prices_report(self.state, self.store, calendar=self.calendar, **common) if producer == "prices"
                   else rp.news_report(self.state, self.store, article_text=self.article_text, **common)
                   if producer == "news" else rp.memory_report(self.state, self.store, **common))
        stored = self.writer.append_records([pending])[0]
        self.state.read_ids.append(stored.record_id)
        self.state.seen.append({"report_id": stored.record_id, "content_hash": rp.body_hash(stored),
                                "signals": c.signals, "digest_builder_version": BUILD_DIGEST_VERSION})
        out: dict[str, Any] = {"digest": build_digest(stored.body, signals=c.signals),
                               "handles": self._handles().for_report(stored.record_id)}
        return out | ({"problems": warnings} if warnings else {})

    # --- get_report and get_finding
    def get_report(self, report_id: str, section: str | None = None) -> dict:
        """A stored Report or one section, through the gate and the lock."""
        self.last_reads = []
        stored = self.store.record(report_id) if is_id(report_id, "rpt") else None
        if stored is None or stored.record_type != "report":
            return self._absent("get_report", "report")
        if code := self._check(self._report_read(stored, "get_report")):
            return self._refuse(code)
        try:
            read_lenient(stored.body)
        except ContractError as e:
            return self._refuse("UNKNOWN_VALUE", f"This Report is a version this code can't read ({e}).")
        self.state.read_ids.append(stored.record_id)
        handles = self._handles().for_report(stored.record_id)
        if section is None:
            return {"report": dict(stored.body), "handles": handles}
        return {"report_id": stored.record_id, "section": section, section: stored.body[section], "handles": handles}

    def get_finding(self, finding_id: str) -> dict:
        """One finding of a Report this run has read, with its evidence and metrics."""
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
        ids = [finding_id] + [e["evidence_id"] for e in ev] + [m["metric_id"] for m in mets]
        return {"report_id": stored.record_id, "finding": dict(finding), "evidence": ev, "metrics": mets,
                "handles": self._handles().for_ids(ids)}

    # --- get_prediction
    def call_status(self, prediction_id: str) -> tuple[str, list[StoredRecord]]:
        """('open' | 'resolved' | 'void', the call outcome readable at the cutoff)."""
        o = next((o for p, o in rp.resolved_calls(self.store, self.state) if p.record_id == prediction_id), None)
        return ("open", []) if o is None else ("void" if o.body["result"] == "void" else "resolved", [o])

    def _receipt_id(self, record_id: str) -> str | None:
        rs = self.store.records("receipt", where={"record_id": record_id, "status": "accepted"})
        return rs[0].body["receipt_id"] if rs else None

    def get_prediction(self, decision_id: str, parts: Sequence[str] = ("call", "snapshot", "outcome")) -> dict:
        """records@1 for one past call: the call (with its status and receipt id), its snapshot, its outcome. An open
        call before the blind view → RECORD_LOCKED_UNTIL_BLIND."""
        self.last_reads = []
        c = self.state.cutoff
        stored = self.store.record(decision_id) if is_id(decision_id, "prd") else None
        if stored is None or stored.record_type != "prediction":
            return self._absent("get_prediction", "prediction")
        status, outcomes = self.call_status(decision_id)
        if code := self._check({"tool": "get_prediction", "record_type": "prediction", "status": status,
                                "gate": record_gate(stored)}):
            return self._refuse(code)
        snap = self.store.record(stored.body["snapshot_ref"])
        by_part = {"call": [(stored, status, self._receipt_id(decision_id))], "snapshot": [(snap, None, None)],
                   "outcome": [(o, None, None) for o in outcomes]}
        items = [{"record_type": r.record_type, "record_id": r.record_id, "part": part,
                  "content_hash": rp.body_hash(r), "stored_at": r.stored_at, "receipt_id": rid, "status": st,
                  "seen": None, "body": dict(r.body)}
                 for part in dict.fromkeys(parts) for r, st, rid in by_part[part]
                 if part == "call" or not self._check({"tool": "get_prediction", "record_type": r.record_type,
                                                        "status": status, "gate": record_gate(r)})]
        records = {"contract": "records", "schema_version": "1.0", "tool": "get_prediction",
                   "params": {"decision_id": decision_id, "parts": list(parts)},
                   "run": {"run_id": c.run_id, "root_run_id": c.root_run_id, "mode": c.mode, "as_of": c.as_of},
                   "as_of": c.as_of, "created_at": to_utc_str(self.clock.now()),
                   "blind_receipt_id": self.state.blind_receipt_id, "items": items, "problems": []}
        if errors := validate(records, "records", "1.0"):
            raise ContractError(f"get_prediction built an invalid records@1: {errors[:3]}")
        ids = [i["record_id"] for i in items]
        self.state.read_ids.extend(ids)
        return {"records": records, "handles": self._handles().for_ids(ids)}
