"""The predictor's read tools: its only view of data (PHASE1 Readers). Owner: builder 'knowledge'.

Every call goes through gate.gateway() with the run's state (RunState.gate_run()); a refused read returns the problem
code and nothing else. Every record id returned is appended to state.read_ids; every Digest returned is appended to
state.seen as {report_id, content_hash, signals, digest_builder_version}. Inputs are what the model typed (validated
against the ToolSpec input schema by the gateway); outputs are plain dicts (contract JSON) the gateway serialises.

PHASE1 Readers bullets: prices; news (new since the last shown run by default, newest 20, then truncated; older on
request); memory (resolved past calls with outcomes, up to 10, 'empty' until the first resolves); no lessons until
Phase 2; anything stored after the cutoff answers 'not available at cutoff'; until the blind view is stored, open calls
and other runs' predictor reports answer 'locked'; past calls (with what they saw and their outcome) and reports can
also be opened by id. Research 10 §8: memory 1.1.0, get_prediction (call, snapshot, outcome), the guarded get_report,
records@1.

What each method returns (JSON-ready; the payload itself is untouched contract JSON):
- ask → {'digest': digest@1.1, 'handles': {...}, 'problems'?: [...]}
- get_report → {'report': report@1} or {'report_id', 'section', <section>: ...}, plus 'handles'
- get_finding → {'report_id', 'finding', 'evidence', 'metrics', 'handles'}
- get_prediction → {'records': records@1, 'handles': {...}}
- refused → {'problems': [{code, message, field, source}]}
'handles' maps the short handles the model cites in write_opinion (c1.. findings, m1.. metrics and prices, e1.. news,
evidence and past records) to the ids they stand for (HandleTable). After every call, `last_reads` holds the gateway
descriptors checked and their answers, for the gateway's tool_call event (goldpaper.records.runlog).
A record that does not exist answers NOT_AVAILABLE_AT_CUTOFF, exactly like one past the gate, so an answer never
reveals that a later record exists.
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
from goldpaper.knowledge.gate import LOCKED, NOT_AVAILABLE, gateway, readable, record_gate
from goldpaper.knowledge.registries import ASKABLE, LATER_PREDICTION_PARTS, PREDICTION_PARTS, REPORT_SECTIONS, \
    askable_cards
from goldpaper.timeutil import PKT, Clock, MarketCalendar, to_utc_str
from goldpaper.types import RunState, StoredRecord

ABSENT_GATE = {"root_run_id": None, "mode": "live", "as_of": "9999-12-31T23:59:59Z",
               "stored_at": "9999-12-31T23:59:59Z", "available_at": None}
"""The gate view of a record that does not exist: never readable, so the answer equals the gate's."""

PROBLEM_TEXT = {
    NOT_AVAILABLE: "Not available at the cutoff: this record does not exist for this run (it is from another run and "
                   "was stored after the cutoff, or it was never stored).",
    LOCKED: "Locked until your blind view is stored: open calls and other runs' predictor reports can't be read "
            "before write_opinion(stage='blind') is accepted.",
}


# ------------------------------------------------------------------ handles (SCHEMA §7.5, §10)

@dataclass(frozen=True, slots=True)
class Handle:
    """One short handle: what the model cites, and what code maps it to. kind: observation (a stored price row shown
    in the brief), news (a stored news item version), metric / evidence / finding (inside the Report report_id), record
    (one of our own records: a past call, its snapshot or outcome)."""
    handle: str
    kind: Literal["observation", "news", "metric", "evidence", "finding", "record"]
    ref_id: str
    report_id: str | None = None


class HandleTable:
    """The run's handles, a pure function of state.read_ids (in order) and the stored records they name, so the
    readers, the brief and the write tools always agree: an earlier handle never changes when more is read.
    obs_ ids → m; nws_ ids → e; a Report (rpt_, not the predictor's own) → c for each finding, m for each metric, e for
    each evidence entry; prd_/snp_/out_ → e."""

    LETTER = {"observation": "m", "metric": "m", "news": "e", "evidence": "e", "record": "e", "finding": "c"}

    def __init__(self) -> None:
        self.by_handle: dict[str, Handle] = {}
        self.by_ref: dict[tuple[str, str], Handle] = {}
        self.count: dict[str, int] = {"m": 0, "e": 0, "c": 0}
        self.seen_ids: set[str] = set()

    @classmethod
    def build(cls, state: RunState, store: SqliteStoreReader) -> "HandleTable":
        t = cls()
        for rid in state.read_ids:
            t.add_id(rid, store)
        return t

    def _add(self, kind: str, ref_id: str, report_id: str | None = None) -> Handle:
        key = (kind, ref_id)
        if key in self.by_ref:
            return self.by_ref[key]
        letter = self.LETTER[kind]
        self.count[letter] += 1
        h = Handle(handle=f"{letter}{self.count[letter]}", kind=kind,  # type: ignore[arg-type]
                   ref_id=ref_id, report_id=report_id)
        self.by_handle[h.handle] = h
        self.by_ref[key] = h
        return h

    def add_id(self, rid: str, store: SqliteStoreReader | None = None) -> list[Handle]:
        """Add one read id (as read_ids would) and return the handles it gave (none for an id read before)."""
        if rid in self.seen_ids:
            return []
        self.seen_ids.add(rid)
        prefix = rid[:3]
        if prefix == "obs":
            return [self._add("observation", rid)]
        if prefix == "nws":
            return [self._add("news", rid)]
        if prefix in ("prd", "snp", "out"):
            return [self._add("record", rid)]
        if prefix == "rpt" and store is not None:
            rec = store.record(rid)
            if rec is None or rec.record_type != "report" or rec.body["producer"]["name"] == "predictor":
                return []
            b = rec.body
            return ([self._add("finding", f["finding_id"], rid) for f in b["findings"]]
                    + [self._add("metric", m["metric_id"], rid) for m in b["metrics"]]
                    + [self._add("evidence", e["evidence_id"], rid) for e in b["evidence"]])
        return []

    def get(self, handle: str) -> Handle | None:
        return self.by_handle.get(handle)

    def handle_of(self, ref_id: str) -> str | None:
        return next((h.handle for (k, r), h in self.by_ref.items() if r == ref_id), None)

    def for_report(self, report_id: str) -> dict[str, str]:
        return {h.handle: h.ref_id for h in self.by_handle.values() if h.report_id == report_id}

    def for_ids(self, ids: Sequence[str]) -> dict[str, str]:
        want = set(ids)
        return {h.handle: h.ref_id for h in self.by_handle.values() if h.ref_id in want}


# ------------------------------------------------------------------ the readers

def _since_to_utc(value: str | None) -> str | None:
    """The model's 'since' (YYYY-MM-DD read as Karachi time, or a date-time with its zone) as a stored UTC time."""
    if not value:
        return None
    if len(value) == 10:
        return to_utc_str(datetime.fromisoformat(value).replace(tzinfo=PKT))
    return to_utc_str(datetime.fromisoformat(value.replace("Z", "+00:00")))


class Readers:
    """One per run. Methods return JSON-ready dicts: a Digest (digest@1.1), a Report section, records@1, or
    {'problems': [{code, message, field, source}]} when refused (see the module doc for the exact shapes)."""

    def __init__(self, *, state: RunState, store: SqliteStoreReader, writer: StoreWriter, registries: Registries,
                 calendar: MarketCalendar, clock: Clock, rules: Rules = RULES,
                 article_text: rp.ArticleText | None = None):
        self.state = state
        self.store = store
        self.writer = writer
        self.registries = registries
        self.calendar = calendar
        self.clock = clock
        self.rules = rules
        self.article_text = article_text
        self.last_reads: list[dict] = []

    # --- helpers
    def _refuse(self, code: str, message: str | None = None, *, field: str | None = None) -> dict:
        return {"problems": [problem(code, message or PROBLEM_TEXT.get(code, code), field=field,
                                     reg=self.registries).contract()]}

    def _check(self, read: dict) -> str | None:
        """Gate first, then the lock (gateway); the descriptor and answer are kept for the run log."""
        code = gateway(read, self.state.gate_run())
        self.last_reads.append({"read": read, "answer": code or "ok"})
        return code

    def _absent(self, tool: str, record_type: str) -> dict:
        self._check({"tool": tool, "record_type": record_type, "gate": dict(ABSENT_GATE)})
        return self._refuse(NOT_AVAILABLE)

    def _read(self, *ids: str) -> None:
        self.state.read_ids.extend(ids)

    def _handles(self) -> HandleTable:
        return HandleTable.build(self.state, self.store)

    def _report_read(self, stored: StoredRecord, tool: str) -> dict:
        b = stored.body
        return {"tool": tool, "record_type": "report", "producer": b["producer"]["name"],
                "root_run_id": b["run"]["root_run_id"], "gate": record_gate(stored)}

    # --- ask
    def ask(self, producer: str, tool_input: Mapping[str, Any]) -> dict:
        """ask("prices" | "news" | "memory", tool-input): build the Request (request@1: ids, asset, cutoff and run
        stamped by code), run the producer (goldpaper.knowledge.reports), store its Report, return its Digest with the
        run's signals setting. Another producer name → UNKNOWN_VALUE."""
        self.last_reads = []
        c = self.state.cutoff
        cards = {cd["name"]: cd for cd in askable_cards(self.registries)}
        if producer not in ASKABLE or producer not in cards:
            return self._refuse("UNKNOWN_VALUE", f"There is no reader called {producer!r}; ask one of "
                                f"{', '.join(cards)}.", field="producer")
        code = self._check({"tool": "ask", "record_type": "digest", "producer": producer,
                            "root_run_id": c.root_run_id})
        if code:
            return self._refuse(code)
        ti = {k: v for k, v in dict(tool_input).items() if k != "producer"}
        errors = validate(ti, "request", "1.0", part="tool-input")
        if errors:
            return {"problems": [problem("UNKNOWN_VALUE", f"Input not understood: {e}", field="tool_input",
                                         reg=self.registries).contract() for e in errors[:5]]}
        warnings = []
        active = set(self.registries.active(self.registries.categories, "code"))
        cats = [x for x in ti.get("categories") or [] if x in active]
        for x in ti.get("categories") or []:
            if x not in active:
                warnings.append(problem("UNKNOWN_VALUE", f"Unknown category {x!r}; left out.", field="categories",
                                        reg=self.registries).contract())
        try:
            since = _since_to_utc(ti.get("since"))
        except ValueError:   # matches the pattern but is no real date (2026-13-45): the model's input, not ours
            return self._refuse("LLM_OUTPUT_INVALID", f"since {ti.get('since')!r} is not a real date or time; use "
                                "YYYY-MM-DD (Karachi time) or a date-time with its zone.", field="since")
        if since and since > c.as_of:
            since = c.as_of
        request = {
            "contract": "request", "schema_version": "1.0", "request_id": new_id("req", self.clock.now()),
            "requested_by": "predictor", "producer": producer, "asset": rp.ASSET, "question": ti.get("question"),
            "categories": cats, "since": since, "as_of": c.as_of, "depth": ti.get("depth") or "normal",
            "horizon_days": ti.get("horizon_days"), "max_findings": ti.get("max_findings"),
            "params": dict(ti.get("params") or {}),
            "run": {"parent_run_id": c.run_id, "root_run_id": c.root_run_id, "mode": c.mode},
        }
        errors = validate(request, "request", "1.0")
        if errors:
            return {"problems": [problem("UNKNOWN_VALUE", f"Request not valid: {e}", reg=self.registries).contract()
                                 for e in errors[:5]]}
        common = {"registries": self.registries, "clock": self.clock, "request": request, "rules": self.rules}
        if producer == "prices":
            pending = rp.prices_report(self.state, self.store, calendar=self.calendar, **common)
        elif producer == "news":
            pending = rp.news_report(self.state, self.store, article_text=self.article_text, **common)
        else:
            pending = rp.memory_report(self.state, self.store, **common)
        stored = self.writer.append_records([pending])[0]
        digest = build_digest(stored.body, signals=c.signals)
        self._read(stored.record_id)
        self.state.seen.append({"report_id": stored.record_id, "content_hash": rp.body_hash(stored),
                                "signals": c.signals, "digest_builder_version": BUILD_DIGEST_VERSION})
        out: dict[str, Any] = {"digest": digest, "handles": self._handles().for_report(stored.record_id)}
        if warnings:
            out["problems"] = warnings
        return out

    # --- get_report
    def get_report(self, report_id: str, section: str | None = None) -> dict:
        """A stored Report (or one section: summary, view, findings, metrics, evidence, children) as of the cutoff.
        Gate first (NOT_AVAILABLE_AT_CUTOFF), then the lock (another run's predictor Report →
        RECORD_LOCKED_UNTIL_BLIND)."""
        self.last_reads = []
        if section is not None and section not in REPORT_SECTIONS:
            return self._refuse("UNKNOWN_VALUE", f"Unknown section {section!r}; use one of "
                                f"{', '.join(REPORT_SECTIONS)} or none.", field="section")
        stored = self.store.record(report_id) if is_id(report_id, "rpt") else None
        if stored is None or stored.record_type != "report":
            return self._absent("get_report", "report")
        code = self._check(self._report_read(stored, "get_report"))
        if code:
            return self._refuse(code)
        try:
            read_lenient(stored.body)
        except ContractError as e:
            return self._refuse("UNKNOWN_VALUE", f"This Report is a version this code can't read ({e}).")
        self._read(stored.record_id)
        handles = self._handles().for_report(stored.record_id)
        if section is None:
            return {"report": dict(stored.body), "handles": handles}
        return {"report_id": stored.record_id, "section": section, section: stored.body.get(section),
                "handles": handles}

    # --- get_finding
    def _find_finding(self, finding_id: str) -> tuple[StoredRecord, dict] | None:
        c = self.state.cutoff
        tried: set[str] = set()

        def scan(records: Sequence[StoredRecord]) -> tuple[StoredRecord, dict] | None:
            for rec in records:
                if rec.record_id in tried or rec.record_type != "report":
                    continue
                tried.add(rec.record_id)
                f = next((x for x in rec.body.get("findings", []) if x.get("finding_id") == finding_id), None)
                if f is not None:
                    return rec, f
            return None

        first = [r for r in (self.store.record(i) for i in reversed(self.state.read_ids) if i.startswith("rpt_"))
                 if r is not None]
        return (scan(first) or scan(list(reversed(self.store.records("report", root_run_id=c.root_run_id))))
                or scan(list(reversed(self.store.records(
                    "report", stored_by=None if c.mode == "backfill" else c.as_of)))))

    def get_finding(self, finding_id: str) -> dict:
        """One finding with its evidence and metrics, as of the cutoff, through the same gate and lock."""
        self.last_reads = []
        found = self._find_finding(finding_id) if is_id(finding_id, "fnd") else None
        if found is None:
            return self._absent("get_finding", "report")
        stored, finding = found
        code = self._check(self._report_read(stored, "get_finding"))
        if code:
            return self._refuse(code)
        self._read(stored.record_id)
        ev = [e for e in stored.body["evidence"] if e["evidence_id"] in finding["evidence_ids"]]
        mets = [m for m in stored.body["metrics"] if m["metric_id"] in finding["metric_ids"]]
        ids = [finding_id] + [e["evidence_id"] for e in ev] + [m["metric_id"] for m in mets]
        return {"report_id": stored.record_id, "finding": dict(finding), "evidence": ev, "metrics": mets,
                "handles": self._handles().for_ids(ids)}

    # --- get_prediction
    def call_status(self, prediction_id: str) -> tuple[str, list[StoredRecord]]:
        """('open' | 'resolved' | 'void', the outcome records readable at the cutoff) for one call. Resolved once a
        call outcome is readable; void when that outcome is void."""
        run = self.state.cutoff.gate_run()
        outs = [o for o in self.store.records("outcome", where={"target_id": prediction_id})
                if readable(record_gate(o), run)]
        call_outs = [o for o in outs if o.body.get("component") == "call"]
        if not call_outs:
            return "open", outs
        last = max(call_outs, key=lambda o: o.seq)
        return ("void" if last.body.get("result") == "void" else "resolved"), outs

    def _receipt_id(self, record_id: str) -> str | None:
        rs = [r for r in self.store.records("receipt", where={"record_id": record_id})
              if r.body.get("status") == "accepted"]
        return rs[0].body.get("receipt_id") if rs else None

    def get_prediction(self, decision_id: str, parts: Sequence[str] = ("call", "snapshot", "outcome")) -> dict:
        """records@1 for one past call: call (record, hash, receipt id, status open|resolved|void), snapshot (summary
        ≤ 1,500 tokens), outcome (null while open). An open call before the blind view → RECORD_LOCKED_UNTIL_BLIND.
        Phase 2 parts ('since') → UNKNOWN_VALUE warning, part skipped. Matches contracts/examples/p3-get-prediction.
        The snapshot comes as stored (records@1 bodies are never changed); a Phase 1 snapshot is small."""
        self.last_reads = []
        c = self.state.cutoff
        stored = self.store.record(decision_id) if is_id(decision_id, "prd") else None
        if stored is None or stored.record_type != "prediction":
            return self._absent("get_prediction", "prediction")
        status, outcomes = self.call_status(decision_id)
        code = self._check({"tool": "get_prediction", "record_type": "prediction", "status": status,
                            "gate": record_gate(stored)})
        if code:
            return self._refuse(code)
        items: list[dict] = []
        problems: list[dict] = []

        def item(rec: StoredRecord, part: str, st: str | None, receipt_id: str | None = None) -> dict:
            return {"record_type": rec.record_type, "record_id": rec.record_id, "part": part,
                    "content_hash": rp.body_hash(rec), "stored_at": rec.stored_at, "receipt_id": receipt_id,
                    "status": st, "seen": None, "body": dict(rec.body)}

        for part in dict.fromkeys(parts):
            if part == "call":
                items.append(item(stored, "call", status, self._receipt_id(decision_id)))
            elif part == "snapshot":
                snap = self.store.record(stored.body.get("snapshot_ref", "")) if stored.body.get("snapshot_ref") else None
                if snap is None:
                    problems.append({"level": "warning", "code": "UNKNOWN_VALUE", "record_id": None,
                                     "message": "This call has no stored snapshot."})
                    continue
                sc = self._check({"tool": "get_prediction", "record_type": "snapshot", "status": status,
                                  "gate": record_gate(snap)})
                if sc:
                    problems.append({"level": "error", "code": sc, "record_id": snap.record_id,
                                     "message": PROBLEM_TEXT[sc]})
                    continue
                items.append(item(snap, "snapshot", None))
            elif part == "outcome":
                for o in sorted(outcomes, key=lambda o: o.seq):
                    if self._check({"tool": "get_prediction", "record_type": "outcome", "gate": record_gate(o)}):
                        continue
                    items.append(item(o, "outcome", None))
            elif part in LATER_PREDICTION_PARTS or part not in PREDICTION_PARTS:
                problems.append({"level": "warning", "code": "UNKNOWN_VALUE", "record_id": None,
                                 "message": f"Part {part!r} is not available in Phase 1; skipped."})
        records = {"contract": "records", "schema_version": "1.0", "tool": "get_prediction",
                   "params": {"decision_id": decision_id, "parts": list(parts)},
                   "run": {"run_id": c.run_id, "root_run_id": c.root_run_id, "mode": c.mode, "as_of": c.as_of},
                   "as_of": c.as_of, "created_at": to_utc_str(self.clock.now()),
                   "blind_receipt_id": self.state.blind_receipt_id, "items": items, "problems": problems}
        errors = validate(records, "records", "1.0")
        if errors:
            raise ContractError(f"get_prediction built an invalid records@1: {errors[:3]}")
        self._read(*[i["record_id"] for i in items])
        return {"records": records, "handles": self._handles().for_ids([i["record_id"] for i in items])}
