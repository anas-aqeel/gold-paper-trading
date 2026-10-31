"""The write tools: write_opinion (blind, then final), write_prediction, remember; their Receipts and the decision
snapshot. The model writes only judgement; code fills every id, time and price. prediction@1 has no deadline field: it
is fixed in the call's note (deadline_at=..., read by deadline_of); a baseline not yet available is marked
'baseline=not_yet_available' (the field then holds the gambler's-ruin share for a BUY, 0.5 for an AVOID)."""

from __future__ import annotations

import math
import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Literal, Mapping, Sequence

from goldpaper.config import Rules, Settings
from goldpaper.contracts import Registries, assert_valid, bytes_hash, content_hash, dec_str, problem, validate
from goldpaper.data.db import SqliteStoreReader
from goldpaper.data.writer import StoreWriter
from goldpaper.ids import new_id
from goldpaper.knowledge import reports as rp
from goldpaper.knowledge.readers import Handle, HandleTable, model_time
from goldpaper.records.baseline import BASELINE_METHOD, avoid_baseline, buy_baseline
from goldpaper.records.runlog import RunLog
from goldpaper.timeutil import Clock, MarketCalendar, karachi_date, parse_utc, to_utc_str
from goldpaper.types import (Call, MarketValue, Observation, PendingRecord, Problem, Receipt, RecordId, RunRef,
                             RunState, StoredRecord, to_dict)

INVALID = "LLM_OUTPUT_INVALID"
PREDICTOR_QUESTION = "Daily review: should we buy, and what do we expect over 14 days?"
STD_EVENT = "res.std_e12.v1"
MARKET_SERIES = ((rp.TT_SERIES, "sell"), (rp.TT_SERIES, "buy"), (rp.WORLD_SERIES, "spot"), (rp.FX_SERIES, "buy"),
                 (rp.FX_SERIES, "sell"), (rp.ASSOCIATION_METRICS[0], "level"))
RANGE_FAR = Decimal("0.5")
PLACEHOLDER_HASH = "sha256:" + "0" * 64   # a hash the writer fills (a link or the chain)
PROVENANCE_KEYS = ("session_id", "model", "claude_code_version", "policy_hash", "release_tag")
_DATE_LIKE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}(T[0-9]{2}:[0-9]{2}(:[0-9]{2})?(Z|[+-][0-9]{2}:[0-9]{2}))?$")


def _fe(message: str, field: str | None) -> Problem:
    return Problem(code=INVALID, message=message, field=field, level="error")


def deadline_of(prediction: Mapping[str, Any]) -> str:
    return rp.DEADLINE_TAG.search(prediction["note"]).group(1)


def calls_on(store: SqliteStoreReader, as_of: str) -> list[StoredRecord]:
    """One call per Karachi day (Q13), whatever the run."""
    day = karachi_date(as_of)
    return [p for p in store.records("prediction") if karachi_date(p.as_of) == day]


def count_sentences(text: str) -> int:
    return len([p for p in re.split(r"(?<=[.!?])\s+", text.strip()) if p.strip()])


def parse_call(tool_input: Mapping[str, Any]) -> Call | list[Problem]:
    """The schema-valid input → Call, or problems: a level of zero, a rationale not one or two sentences."""
    errors = [_fe(f"{k} must be above zero.", k) for k in ("target", "stop") if Decimal(tool_input[k]) <= 0]
    n = count_sentences(tool_input["rationale"])
    if not 1 <= n <= 2:
        errors.append(_fe(f"rationale must be one or two sentences; yours has {n}.", "rationale"))
    return errors or Call(call=tool_input["call"], target=tool_input["target"], stop=tool_input["stop"],
                          confidence=float(tool_input["confidence"]),
                          expected_net_return_pct=tool_input["expected_net_return_pct"],
                          p_event=float(tool_input["p_event"]), rationale=tool_input["rationale"].strip(),
                          scenario_tags=tuple(tool_input.get("scenario_tags") or ()),
                          strategy_tags=tuple(tool_input.get("strategy_tags") or ()))


def check_call(call: Call, *, entry_tt_sell: Decimal, entry_tt_buy: Decimal, rules: Rules) -> list[Problem]:
    """Stop below today's TT-bar buy; a BUY target above entry + Rs 1,000 a tola; an AVOID's above entry."""
    entry, buy, target, stop = Decimal(entry_tt_sell), Decimal(entry_tt_buy), Decimal(call.target), Decimal(call.stop)
    fmt = (lambda d: rp.fmt_amount(d, "PKR/tola"))
    errors = []
    if stop >= buy:
        errors.append(_fe(f"The stop is judged on the TT-bar buy, which is {fmt(buy)} now; a stop at or above it would "
                          f"sell at the next reading. Put it below {fmt(buy)}; you gave {fmt(stop)}.", "stop"))
    floor = entry + rules.buy_min_target_margin_per_tola
    if call.call == "BUY" and target <= floor:
        errors.append(_fe(f"For a BUY the target (on the TT-bar buy) must be above {fmt(floor)}: today's TT-bar "
                          f"sell {fmt(entry)} plus {fmt(rules.buy_min_target_margin_per_tola)} a tola (the "
                          f"{fmt(rules.packing_per_bar_pkr)} packing on a {rules.bar_tola.normalize():f}-tola bar). "
                          f"You gave {fmt(target)}.", "target"))
    elif call.call == "AVOID" and target <= entry:
        errors.append(_fe(f"The target must be above today's TT-bar sell of {fmt(entry)} (an AVOID's levels define "
                          f"the buy it is judged against); you gave {fmt(target)}.", "target"))
    return errors


def impossible_dates(output: Any, path: str = "") -> list[Problem]:
    """Date-shaped strings that are not real dates or times are refused."""
    if isinstance(output, Mapping):
        return [e for k, v in output.items() for e in impossible_dates(v, f"{path}.{k}" if path else str(k))]
    if isinstance(output, list):
        return [e for i, v in enumerate(output) for e in impossible_dates(v, f"{path}[{i}]")]
    if isinstance(output, str) and _DATE_LIKE.match(output):
        try:
            model_time(output)
        except ValueError:
            return [_fe(f"{path}: {output!r} is not a real date or time; use YYYY-MM-DD (Karachi time) or a "
                        "date-time with its zone.", path or None)]
    return []


def accepted(action: str, stored: StoredRecord, *, run_id: RecordId, clock: Clock,
             warnings: Sequence[Problem] = ()) -> Receipt:
    now = clock.now()
    r = Receipt(receipt_id=new_id("rcp", now), action=action, record_type=stored.record_type,
                record_id=stored.record_id, status="accepted", hash=stored.hash, prev_hash=stored.prev_hash,
                created_at=to_utc_str(now), run_id=run_id, errors=(), warnings=tuple(warnings))
    assert_valid(r.contract(), "receipt")
    return r


def rejected(action: str, record_type: str, errors: Sequence[Problem], *, run_id: RecordId, clock: Clock) -> Receipt:
    now = clock.now()
    r = Receipt(receipt_id=new_id("rcp", now), action=action, record_type=record_type, record_id=None,
                status="rejected", hash=None, prev_hash=None, created_at=to_utc_str(now), run_id=run_id,
                errors=tuple(errors), warnings=())
    assert_valid(r.contract(), "receipt")
    return r


def receipt_record(receipt: Receipt, run: RunRef, as_of: str | None) -> PendingRecord:
    body = {"receipt": receipt.contract(), "receipt_id": receipt.receipt_id, "record_id": receipt.record_id,
            "action": receipt.action, "status": receipt.status}
    return PendingRecord(record_type="receipt", record_id=receipt.receipt_id, body=body, run=run, as_of=as_of)


def agent_file_paths(agent_home: Path) -> list[str]:
    home = Path(agent_home)
    return [str(p) for p in [home / "CLAUDE.md", home / "GOAL.md", *sorted((home / ".claude" / "skills").rglob("*"))]
            if p.is_file()]


def file_hashes(paths: Sequence[str], root: str) -> list[dict]:
    base = Path(root).resolve()
    out = [{"path": (base / p).resolve().relative_to(base).as_posix(), "hash": bytes_hash((base / p).read_bytes())}
           for p in paths]
    return sorted(out, key=lambda d: d["path"])


def named_file_hashes(files: Sequence[Mapping[str, str]]) -> dict:
    entries = sorted(({"path": f["path"], "hash": f["hash"]} for f in files), key=lambda d: d["path"])
    skills = [e for e in entries if ".claude" in PurePosixPath(e["path"]).parts]
    top = {PurePosixPath(e["path"]).name: e["hash"] for e in entries if e not in skills}
    if "CLAUDE.md" not in top or "GOAL.md" not in top:
        raise ValueError("a decision snapshot needs the hashes of CLAUDE.md and GOAL.md")
    return {"prompt": top["CLAUDE.md"], "agent_files": content_hash(entries), "goal": top["GOAL.md"],
            "lessons": bytes_hash(b""), "playbooks": content_hash(skills)}


def build_snapshot(state: RunState, *, snapshot_id: RecordId, decision_id: RecordId,
                   decision_kind: Literal["BUY", "AVOID"], market_values: Sequence[MarketValue],
                   provenance: Mapping[str, Any], files: Sequence[Mapping[str, str]]) -> PendingRecord:
    """What the model saw, from the run state; decision_hash is linked to the prediction in the batch."""
    c = state.cutoff
    if state.blind_report_id is None:
        raise ValueError("no blind view in this run: a decision snapshot needs blind_view_ref")
    if not state.stage1_pack_hash or not state.stage2_pack_hash:
        raise ValueError("a decision snapshot needs both pack hashes (stage 1 and the stage-2 reveal)")
    seen = [{k: s[k] for k in ("report_id", "content_hash", "signals", "digest_builder_version")} for s in state.seen]
    body = {
        "contract": "snapshot", "schema_version": "1.0", "snapshot_id": snapshot_id, "decision_id": decision_id,
        "decision_kind": decision_kind, "decision_hash": PLACEHOLDER_HASH,
        "run": {"run_id": c.run_id, "root_run_id": c.root_run_id, "mode": c.mode},
        "as_of": c.as_of, "stored_at": c.as_of, "signals": c.signals,
        "packs": {"stage1": state.stage1_pack_hash, "stage2": state.stage2_pack_hash},
        "seen": [s for i, s in enumerate(seen) if s not in seen[:i]],
        "read_ids": list(dict.fromkeys(state.read_ids))[:500], "lessons_in_force": [],
        "blind_view_ref": state.blind_report_id, "market_values": [to_dict(m) for m in market_values],
        "provenance": {k: provenance[k] for k in PROVENANCE_KEYS} | {"file_hashes": named_file_hashes(files)},
    }
    assert_valid(body, "snapshot")
    return PendingRecord(record_type="snapshot", record_id=snapshot_id, body=body, run=c.ref(), as_of=c.as_of,
                         links={"decision_hash": (0, "hash")})


class WriteTools:

    def __init__(self, *, state: RunState, store: SqliteStoreReader, writer: StoreWriter, registries: Registries,
                 calendar: MarketCalendar, rules: Rules, settings: Settings, clock: Clock,
                 provenance: Mapping[str, Any], runlog: RunLog):
        self.state, self.store, self.writer, self.registries = state, store, writer, registries
        self.calendar, self.rules, self.settings, self.clock = calendar, rules, settings, clock
        self.provenance, self.runlog = provenance, runlog

    def _log(self, type_: str, data: Mapping[str, Any], refs: Sequence[str]) -> None:
        self.runlog.log(type_, "write_tools", data=data, refs=refs)

    def _store_receipt(self, receipt: Receipt) -> Receipt:
        c = self.state.cutoff
        self.writer.append_records([receipt_record(receipt, c.ref(), c.as_of)])
        return receipt

    def _refuse(self, tool: str, record_type: str, errors: Sequence[Problem]) -> Receipt:
        receipt = rejected(tool, record_type, errors, run_id=self.state.cutoff.run_id, clock=self.clock)
        self._log("refusal", {"tool": tool, "receipt_id": receipt.receipt_id,
                              "errors": [p.contract() for p in receipt.errors]}, [receipt.receipt_id])
        return self._store_receipt(receipt)

    def _accept(self, tool: str, pending: Sequence[PendingRecord], warnings: Sequence[Problem] = ()
                ) -> tuple[list[StoredRecord], Receipt]:
        stored = self.writer.append_records(pending)
        receipt = accepted(tool, stored[0], run_id=self.state.cutoff.run_id, clock=self.clock, warnings=warnings)
        return stored, self._store_receipt(receipt)

    def _warn(self, code: str, message: str, field: str | None = None) -> Problem:
        return problem(code, message, field=field, reg=self.registries)

    def write_opinion(self, stage: str, output: Mapping[str, Any]) -> Receipt:
        """The predictor's Report; an accepted blind view sets state.blind_receipt_id."""
        st, tool = self.state, "write_opinion"
        order = ("Your blind view is already stored. Read your open calls, then write stage 'final'."
                 if stage == "blind" and st.blind_receipt_id else
                 "Write your blind view first (stage 'blind'); the final view comes after your open calls are shown."
                 if stage == "final" and not st.blind_receipt_id else
                 "Your open calls have not been shown yet; the final view comes after them."
                 if stage == "final" and not st.revealed else
                 "Your final view is already stored. Now write your call with write_prediction."
                 if stage == "final" and st.final_report_id else None)
        if order:
            return self._refuse(tool, "report", [_fe(order, "stage")])
        if bad_dates := impossible_dates(output):
            return self._refuse(tool, "report", bad_dates[:10])
        report, warnings, errors = self._opinion_report(stage, output)
        if errors := errors or [_fe(f"The Report built from your output is not valid: {b}", None)
                                for b in validate(report, "report")[:5]]:
            return self._refuse(tool, "report", errors)
        c = st.cutoff
        (stored,), receipt = self._accept(tool, [PendingRecord(record_type="report", record_id=report["report_id"],
                                                               body=report, run=c.ref(), as_of=c.as_of)], warnings)
        if stage == "blind":
            st.blind_receipt_id, st.blind_report_id = receipt.receipt_id, stored.record_id
        else:
            st.final_report_id = stored.record_id
        # The view's P(E) round trip ends 12 sessions after its cutoff, fixed now with the holiday list in force
        # (report@1.1 has no field for it; the checks engine reads it from this event).
        self._log("report", {"tool": tool, "stage": stage, "report_id": stored.record_id,
                             "receipt_id": receipt.receipt_id, "hash": stored.hash,
                             "p_event_deadline_at": self.calendar.session_deadline(c.as_of,
                                                                                   self.rules.call_horizon_sessions),
                             "calendar_version": self.calendar.version}, [stored.record_id, receipt.receipt_id])
        if stage == "blind":
            self._log("blind_view", {"receipt_id": receipt.receipt_id, "report_id": stored.record_id},
                      [receipt.receipt_id, stored.record_id])
        return receipt

    def _view_errors(self, out: Mapping[str, Any], ref_obs: Observation | None) -> list[Problem]:
        v = out.get("view")
        if v is None or ref_obs is None or not out["findings"]:
            return ([_fe("A view is required: your chances of up, flat and down on the TT-bar sell over 14 days, your "
                         "80% range and P(E).", "view")] if v is None else []) + \
                ([_fe("No TT-bar sell was stored by the cutoff, so a view can't be anchored.", "view")]
                 if ref_obs is None else []) + \
                ([_fe("Give at least one finding: what your view rests on, citing the handles you were shown.",
                      "findings")] if not out["findings"] else [])
        probs, errors = v["probabilities"], []
        if abs(sum(probs.values()) - 1) > 0.02:
            errors.append(_fe(f"Your probabilities add up to {sum(probs.values()):.3f}; they must add up to 1.",
                              "view.probabilities"))
        elif probs[v["direction"]] < max(probs.values()) - 1e-12:
            errors.append(_fe(f"direction '{v['direction']}' must be your most likely outcome; that is "
                              f"'{max(probs, key=probs.get)}'.", "view.direction"))
        if not any(e["rule"] == STD_EVENT for e in v["events"]):
            errors.append(_fe(f"Give P(E) as an event with rule {STD_EVENT}: the chance that buying now and selling 12 "
                              "trading days later makes money after costs.", "view.events"))
        if len({f["ref"] for f in out["findings"]}) != len(out["findings"]):
            errors.append(_fe("Each finding needs its own ref (f1, f2, ...).", "findings"))
        errors += [_fe("A scheduled finding needs occurred_at (when it is due).", f"findings[{i}].occurred_at")
                   for i, f in enumerate(out["findings"]) if f["type"] == "scheduled" and not f["occurred_at"]]
        return errors

    def _view(self, v: Mapping[str, Any], ref_obs: Observation, b: "_OpinionBuilder", warnings: list[Problem]) -> dict:
        c, reg = self.state.cutoff, self.registries
        probs, total = dict(v["probabilities"]), sum(v["probabilities"].values())
        if abs(total - 1) > 1e-9:
            probs = {k: round(x / total, 4) for k, x in probs.items()}
            warnings.append(self._warn("PROBABILITIES_RENORMALISED", f"Probabilities added up to {total:.3f}; "
                                       "rescaled to 1.", "view.probabilities"))
        ref_value = Decimal(ref_obs.value)
        rng = {k: Decimal(v[k]) if v[k] else None for k in ("expected_low", "expected_high")}
        if None not in rng.values() and rng["expected_low"] > rng["expected_high"]:
            warnings.append(self._warn("RANGE_IMPLAUSIBLE", "expected_low was above expected_high; both set to null.",
                                       "view.expected_low"))
            rng = dict.fromkeys(rng)
        for k, val in rng.items():
            if val is not None and abs(val / ref_value - 1) > RANGE_FAR:
                warnings.append(self._warn("RANGE_IMPLAUSIBLE", f"{k} is more than 50% from today's TT-bar sell "
                                           "(a lakh or per-10 g slip?); set to null.", f"view.{k}"))
                rng[k] = None
        series, side, band, rule = reg.reference_series(rp.ASSET)
        return {
            "view_id": new_id("viw", self.clock.now()), "direction": v["direction"], "probabilities": probs,
            "reference_series": series, "reference_side": side, "reference_value": dec_str(ref_value, 4),
            "reference_unit": (reg.metric(series) or {"unit": "PKR/tola"})["unit"],
            "reference_observed_at": ref_obs.observed_at, "reference_session_date": None, "flat_band_pct": band,
            "horizon_days": self.rules.view_horizon_days,
            "ends_at": to_utc_str(parse_utc(c.as_of) + timedelta(days=self.rules.view_horizon_days)),
            "resolution_rule": rule, **{k: None if x is None else str(x) for k, x in rng.items()},
            "events": [dict(e) for e in v["events"]],
            "confidence": {"level": v["confidence"]["level"],
                           "basis": b.text(v["confidence"]["basis"], 300, "view.confidence.basis")},
            "drivers": b.own_refs(v["driver_refs"], "view.driver_refs"),
            "counterpoints": b.own_refs(v["counter_refs"], "view.counter_refs"),
            "change_indicators": [b.text(x, 200, "view.change_indicators") for x in v["change_indicators"]],
            "scenario_tags": list(v["scenario_tags"]), "rationale": b.text(v["rationale"], 800, "view.rationale"),
        }

    def _opinion_report(self, stage: str, out: Mapping[str, Any]) -> tuple[dict, list[Problem], list[Problem]]:
        st, c, now = self.state, self.state.cutoff, self.clock.now()
        ref_obs = rp.readable_latest(self.store, st, rp.TT_SERIES, "sell")
        warnings: list[Problem] = []
        if errors := self._view_errors(out, ref_obs):
            return {}, warnings, errors
        b = _OpinionBuilder(self, HandleTable.build(st, self.store), stage, warnings)
        findings = b.findings(out["findings"])
        view = self._view(out["view"], ref_obs, b, warnings)
        children = b.children()
        status = "complete" if out["status"] == "empty" else out["status"]
        gaps = [b.text(g, 300, "gaps") for g in out["gaps"]]
        if status == "partial":
            warnings.append(self._warn("MODEL_REPORTED_PARTIAL", "The predictor said its work was partial; its gaps "
                                       "are in coverage.gaps.", "status"))
        card = self.registries.card("predictor")
        prov = self.provenance
        report = {
            "contract": "report", "schema_version": "1.1", "report_id": new_id("rpt", now), "asset": rp.ASSET,
            "producer": {"name": "predictor", "kind": "composite", "version": card["version"],
                         "implementation": card["implementation"],
                         "model": prov["model"], "prompt_ref": st.stage1_pack_hash,
                         "code_ref": rp.cut(str(prov.get("release_tag") or ""), 100) or None},
            "request": {"request_id": new_id("req", now), "requested_by": "scheduler", "asset": rp.ASSET,
                        "question": PREDICTOR_QUESTION, "categories": [], "since": None, "as_of": c.as_of,
                        "depth": "normal", "horizon_days": self.rules.view_horizon_days, "max_findings": None,
                        "params": {}},
            "run": {"run_id": c.run_id, "parent_run_id": None if c.run_id == c.root_run_id else c.root_run_id,
                    "root_run_id": c.root_run_id, "mode": c.mode, "session_id": prov.get("session_id"),
                    "trace_id": None, "transcript_ref": None, "started_at": min(c.as_of, to_utc_str(now)),
                    "finished_at": to_utc_str(now), "usage": None},
            "created_at": to_utc_str(now), "as_of": c.as_of, "stored_at": to_utc_str(now), "opinion_stage": stage,
            "status": status, "status_reason": rp.cut("; ".join(gaps), 500) if status == "partial" and gaps else None,
            "summary": b.text(out["summary"], 1500, "summary"), "view": view, "continuity": None,
            "findings": findings, "metrics": list(b.metrics.values()), "evidence": list(b.evidence.values()),
            "children": children,
            "coverage": {"categories": list(dict.fromkeys(x for f in findings
                                                          for x in [f["category"], *f["also_categories"]])),
                         "sources_ok": [ch["producer"] for ch in children if ch["status"] != "failed"],
                         "sources_failed": [{"source": ch["producer"], "error": "failed"} for ch in children
                                            if ch["status"] == "failed"],
                         "gaps": gaps},
            "warnings": [w.contract() for w in warnings], "errors": [], "extensions": {},
        }
        return report, warnings, []

    def write_prediction(self, tool_input: Mapping[str, Any]) -> Receipt:
        """One call per trading day, after the final view: prediction and snapshot in one batch."""
        st, tool = self.state, "write_prediction"
        if st.prediction_id or calls_on(self.store, st.cutoff.as_of):
            return self._refuse(tool, "prediction", [_fe("Today's call is already stored, and there is one call per "
                                                         "trading day; Phase 1 has no amend.", "call")])
        if not st.final_report_id:
            return self._refuse(tool, "prediction", [_fe(
                "Write your final view first (write_opinion, stage 'final'); the call comes after it.", "call")])
        call = parse_call(tool_input)
        if isinstance(call, list):
            return self._refuse(tool, "prediction", call)
        rows = {key: rp.readable_latest(self.store, st, *key) for key in MARKET_SERIES}
        sell, buy = rows[(rp.TT_SERIES, "sell")], rows[(rp.TT_SERIES, "buy")]
        if sell is None or buy is None:
            return self._refuse(tool, "prediction", [_fe("No TT-bar buy and sell were stored by the cutoff, so no call "
                                                         "can be priced today.", "call")])
        if errors := check_call(call, entry_tt_sell=Decimal(sell.value), entry_tt_buy=Decimal(buy.value),
                                rules=self.rules):
            return self._refuse(tool, "prediction", errors)
        return self._store_prediction(call, Decimal(sell.value), rows)

    def _baseline(self, call: Call, entry: Decimal) -> tuple[float, bool]:
        kw = {"store": self.store, "cutoff": self.state.cutoff, "calendar": self.calendar, "rules": self.rules}
        target, stop = Decimal(call.target), Decimal(call.stop)
        b = buy_baseline(entry, target, stop, **kw) if call.call == "BUY" else avoid_baseline(**kw)
        if b is not None:
            return b, True
        if call.call == "AVOID":
            return 0.5, False
        start = Decimal(rp.readable_latest(self.store, self.state, rp.TT_SERIES, "buy").value)
        return (1.0 if start >= target else 0.0 if start <= stop else
                round(math.log(float(start / stop)) / math.log(float(target / stop)), 4)), False

    def _prediction_body(self, call: Call, entry: Decimal, rows: Mapping[tuple[str, str], Observation | None],
                         ids: tuple[str, str], baseline: float, note: str) -> dict:
        st, c, r = self.state, self.state.cutoff, self.rules
        read = dict.fromkeys([st.final_report_id, st.blind_report_id, *(s["report_id"] for s in st.seen)])
        refs = [{"report_id": rec.record_id, "content_hash": rp.body_hash(rec)} for rec in map(self.store.record, read)]
        final = self.store.record(st.final_report_id).body
        now, bar = to_utc_str(self.clock.now()), f"{r.bar_tola.normalize():f}"
        return {
            "contract": "prediction", "schema_version": "1.0", "prediction_id": ids[0], "written_at": now,
            "as_of": c.as_of, "stored_at": now, "run": {"run_id": c.run_id, "root_run_id": c.root_run_id,
                                                        "mode": c.mode}, "asset": rp.ASSET, "call": call.call,
            "entry": {"series": rp.TT_SERIES, "side": "sell", "kind": "market", "limit": None,
                      "valid_for": {"value": 1, "unit": "sessions"}},
            "size": {"cash_pct": "0.00", "pkr": dec_str(entry * r.bar_tola, 4), "tola": bar,
                     "bars": [f"{bar}-tola bar"], "hypothetical": call.call == "AVOID"},
            "exit_rules": {"series": rp.TT_SERIES, "side": "buy", "target": dec_str(call.target, 4),
                           "stop": dec_str(call.stop, 4), "trailing": None,
                           "deadline_sessions": r.call_horizon_sessions,
                           "check_times": [self.calendar.open.strftime("%H:%M"), self.calendar.close.strftime("%H:%M")],
                           "time_exit": "bid_at_deadline"},
            "horizon_days": r.view_horizon_days, "expected_net_return_pct": dec_str(call.expected_net_return_pct, 2),
            "confidence": call.confidence, "baseline": baseline, "p_event": call.p_event, "report_refs": refs,
            "judge_call_refs": [], "observation_ids": [o.observation_id for o in rows.values() if o is not None],
            "source_ids": [e["evidence_id"] for e in final["evidence"]] + [m["metric_id"] for m in final["metrics"]],
            "strategy_tags": list(call.strategy_tags), "scenario_tags": list(call.scenario_tags),
            "market_conditions": [{"name": n, "side": s, "value": dec_str(o.value, 4), "observed_at": o.observed_at}
                                  for (n, s), o in rows.items() if o is not None],
            "rationale": call.rationale, "origin": "planned",
            "predictor_version": self.registries.card("predictor")["version"],
            "provenance": {k: self.provenance[k] for k in PROVENANCE_KEYS},
            "snapshot_ref": ids[1], "journal": None, "note": note[:500], "prev_hash": None, "hash": PLACEHOLDER_HASH,
        }

    def _store_prediction(self, call: Call, entry: Decimal, rows: Mapping[tuple[str, str], Observation | None]
                          ) -> Receipt:
        st, c, now = self.state, self.state.cutoff, self.clock.now()
        ids = (new_id("prd", now), new_id("snp", now))
        baseline, available = self._baseline(call, entry)
        deadline_at = self.calendar.session_deadline(c.as_of, self.rules.call_horizon_sessions)
        note = rp.deadline_note(deadline_at, self.calendar.version) + (
            "" if available else " Baseline not yet available (fewer than 20 trading days stored): the baseline field "
                                 f"holds the fixed fallback ({rp.BASELINE_NOT_YET}).")
        body = self._prediction_body(call, entry, rows, ids, baseline, note)
        snap = build_snapshot(st, snapshot_id=ids[1], decision_id=ids[0], decision_kind=call.call,
                              market_values=[MarketValue(**m) for m in body["market_conditions"]],
                              provenance=body["provenance"],
                              files=file_hashes(agent_file_paths(self.settings.agent_home),
                                                str(self.settings.agent_home)))
        (pred, _), receipt = self._accept("write_prediction", [PendingRecord(
            record_type="prediction", record_id=ids[0], body=body, run=c.ref(), as_of=c.as_of), snap])
        st.prediction_id = ids[0]
        self._log("decision", {"tool": "write_prediction", "prediction_id": ids[0], "snapshot_id": ids[1],
                               "receipt_id": receipt.receipt_id, "hash": pred.hash, "deadline_at": deadline_at,
                               "calendar_version": self.calendar.version, "baseline": baseline if available else None,
                               "baseline_method": BASELINE_METHOD, "baseline_available": available},
                  [ids[0], ids[1], receipt.receipt_id])
        return receipt

    def remember(self, text: str, evidence_ids: Sequence[str] = ()) -> Receipt:
        """A lesson_proposal, listed weekly, never shown back in Phase 1."""
        c = self.state.cutoff
        if not text.strip():
            return self._refuse("remember", "lesson_proposal", [_fe("text is missing: one plain sentence or two.",
                                                                    "text")])
        table = HandleTable.build(self.state, self.store)
        handles = [(h, table.get(h)) for h in evidence_ids]
        warnings = [self._warn("LLM_REF_UNKNOWN", f"Handle {h!r} was not given to you; dropped.", "evidence_ids")
                    for h, hd in handles if hd is None]
        now = to_utc_str(self.clock.now())
        pid = new_id("prp", self.clock.now())
        body = {"proposal_id": pid, "status": "proposed", "text": text.strip(),
                "evidence": [{"handle": hd.handle, "kind": hd.kind, "record_id": hd.ref_id, "report_id": hd.report_id}
                             for _, hd in handles if hd is not None],
                "run": {"run_id": c.run_id, "root_run_id": c.root_run_id, "mode": c.mode}, "as_of": c.as_of,
                "proposed_at": now, "stored_at": now, "shown_back": "never in Phase 1"}
        _, receipt = self._accept("remember", [PendingRecord(record_type="lesson_proposal", record_id=pid, body=body,
                                                             run=c.ref(), as_of=c.as_of)], warnings)
        self._log("report", {"tool": "remember", "proposal_id": pid, "receipt_id": receipt.receipt_id},
                  [pid, receipt.receipt_id])
        return receipt


class _OpinionBuilder:
    """Maps the model's handles to the Report's findings, metrics, evidence and children."""

    def __init__(self, tools: WriteTools, table: HandleTable, stage: str, warnings: list[Problem]):
        self.t, self.table, self.stage, self.warnings = tools, table, stage, warnings
        self.now = tools.clock.now()
        self.metrics: dict[str, dict] = {}
        self.evidence: dict[str, dict] = {}
        self.own: dict[str, str] = {}
        self._made: dict[str, str] = {}        # observation / news / record id → minted metric or evidence id

    def text(self, s: str, limit: int, field: str) -> str:
        if len(s) > limit:
            self.warnings.append(self.t._warn("TEXT_TRUNCATED", f"{field} was cut to {limit} characters at a word "
                                              "boundary.", field))
        return rp.cut(s, limit)

    def unknown(self, handle: str, field: str, h: Handle | None = None) -> None:
        why = (f"A blind view rests on today's prices and news only; the reference {handle} to a past call was "
               "dropped." if h is not None and self.stage == "blind" and self._past_call(h) else
               f"Handle {handle} was not given to you; the reference was dropped.")
        self.warnings.append(self.t._warn("LLM_REF_UNKNOWN", why, field))

    def report(self, report_id: str | None) -> StoredRecord | None:
        return self.t.store.record(report_id) if report_id else None

    def is_child(self, rec: StoredRecord | None) -> bool:
        c = self.t.state.cutoff
        run = rec.body["run"] if rec else {}
        return bool(rec and rec.record_type == "report" and rec.body["producer"]["name"] != "predictor"
                    and run["parent_run_id"] == c.run_id and run["root_run_id"] == c.root_run_id)

    def _past_call(self, h: Handle) -> bool:
        if h.kind == "record":
            return True
        rec = self.report(h.report_id)
        ev = {e["evidence_id"]: e["kind"] for e in rec.body["evidence"]} if rec else {}
        if h.kind == "finding":
            f = next(x for x in rec.body["findings"] if x["finding_id"] == h.ref_id)
            return any(ev.get(e) == "memory_record" for e in f["evidence_ids"])
        return ev.get(h.ref_id) == "memory_record"

    def _copy(self, report_id: str, key: str, item_id: str) -> str | None:
        rec = self.report(report_id)
        x = next((x for x in (rec.body[key] if rec else []) if x[f"{key.rstrip('s')}_id"] == item_id), None)
        if x is None or (key == "evidence" and self.stage == "blind" and x["kind"] == "memory_record") or \
                (key == "metrics" and self._copy(report_id, "evidence", x["evidence_id"]) is None):
            return None
        (self.evidence if key == "evidence" else self.metrics).setdefault(item_id, dict(x))
        return item_id

    def _made_evidence(self, ref_id: str, make: Callable[[], dict]) -> str:
        if ref_id not in self._made:
            e = make()
            self.evidence[e["evidence_id"]] = e
            self._made[ref_id] = e["evidence_id"]
        return self._made[ref_id]

    def evidence_id(self, h: Handle) -> str | None:
        t, eid = self.t, new_id("evd", self.now)
        if h.kind == "evidence":
            return self._copy(h.report_id, "evidence", h.ref_id)
        if h.kind == "news":
            return self._made_evidence(h.ref_id, lambda: rp.evidence_from_news(
                t.store.news_item(h.ref_id), evidence_id=eid, registries=t.registries, text=None))
        if h.kind == "record" and self.stage == "final":
            return self._made_evidence(h.ref_id, lambda: rp.evidence_from_record(t.store.record(h.ref_id),
                                                                                 evidence_id=eid))
        return None

    def metric_id(self, h: Handle) -> str | None:
        t = self.t
        if h.kind == "metric":
            return self._copy(h.report_id, "metrics", h.ref_id)
        o = next((o for o in (rp.readable_latest(t.store, t.state, *k) for k in rp.price_series(t.registries))
                  if o is not None and o.observation_id == h.ref_id), None) if h.ref_id not in self._made else None
        if o is not None:
            ev = self._made_evidence(f"fetch:{o.source_id}:{o.fetch_id}", lambda: rp.evidence_from_observation(
                o, evidence_id=new_id("evd", self.now), registries=t.registries))
            q = rp.price_quote(o, at=t.state.cutoff.as_of, calendar=t.calendar, rules=t.rules, registries=t.registries)
            m = rp.metric_from_observation(o, q, metric_id=new_id("met", self.now), evidence_id=ev,
                                           registries=t.registries)
            self.metrics[m["metric_id"]] = m
            self._made[h.ref_id] = m["metric_id"]
        return self._made.get(h.ref_id)

    def _carry(self, h: Handle, ev: list[str], mets: list[str], ext: dict) -> bool | None:
        rec = self.report(h.report_id)
        f = next(x for x in rec.body["findings"] if x["finding_id"] == h.ref_id)
        if any(self._copy(rec.record_id, "evidence", e) is None for e in f["evidence_ids"]) or \
                any(self._copy(rec.record_id, "metrics", m) is None for m in f["metric_ids"]):
            return None
        ev += [e for e in f["evidence_ids"] if e not in ev]
        mets += [m for m in f["metric_ids"] if m not in mets]
        ext.update(f.get("extensions") or {})
        return self.is_child(rec)

    def _refs(self, refs: Sequence[str], kinds: tuple[str, ...], resolve: Any, field: str) -> list[str]:
        out: list[str] = []
        for ref in refs:
            h = self.table.get(ref)
            got = resolve(h) if h and h.kind in kinds else None
            if got is None:
                self.unknown(ref, field, h)
            elif got not in out:
                out.append(got)
        return out

    def _finding(self, i: int, f: Mapping[str, Any]) -> dict:
        fid, ext = self.own[f["ref"]], {}
        ev = self._refs(f["evidence_refs"], ("news", "evidence", "record"), self.evidence_id,
                        f"findings[{i}].evidence_refs")
        mets = self._refs(f["metric_refs"], ("metric", "observation"), self.metric_id, f"findings[{i}].metric_refs")
        derived: list[str] = []
        for ref in f["derived_from"]:
            h = self.table.get(ref)
            if ref in self.own and self.own[ref] != fid:
                derived.append(self.own[ref])
            elif h is not None and h.kind == "finding" and (carried := self._carry(h, ev, mets, ext)) is not None:
                derived += [h.ref_id] if carried else []
            else:
                self.unknown(ref, f"findings[{i}].derived_from", h)
        occurred = model_time(f["occurred_at"])
        if occurred and f["type"] != "scheduled" and occurred > self.t.state.cutoff.as_of:
            self.warnings.append(self.t._warn("UNKNOWN_VALUE", "occurred_at was after the cutoff; set to null.",
                                              f"findings[{i}].occurred_at"))
            occurred = None
        imp, conf, at = f["impact"], f["confidence"], f"findings[{i}]"
        return {
            "finding_id": fid, "type": f["type"], "category": f["category"],
            "also_categories": list(f["also_categories"]),
            "title": self.text(f["title"], 160, f"{at}.title"), "statement": self.text(f["statement"], 700,
                                                                                         f"{at}.statement"),
            "occurred_at": occurred, "published_at": None, "available_at": self.t.state.cutoff.as_of,
            "valid_until": model_time(f["valid_until"]),
            "entities": [{"name": self.text(e["name"], 120, f"{at}.entities"), "kind": e["kind"], "ref": None}
                         for e in f["entities"]],
            "impact": None if imp is None else dict(imp) | {"rationale": self.text(imp["rationale"], 400,
                                                                                   f"{at}.impact.rationale")},
            "confidence": None if conf is None else {"level": conf["level"],
                                                      "basis": self.text(conf["basis"], 300, f"{at}.confidence.basis")},
            "importance": f["importance"], "novelty": None, "assigned_by": "model", "evidence_ids": ev,
            "metric_ids": mets, "derived_from": derived, "supersedes": None, "supersede_reason": None,
            "forecast": None, "scenario_tags": list(f["scenario_tags"]), "extensions": ext,
        }

    def findings(self, items: Sequence[Mapping[str, Any]]) -> list[dict]:
        self.own = {f["ref"]: new_id("fnd", self.now) for f in items}
        return [self._finding(i, f) for i, f in enumerate(items)]

    def own_refs(self, refs: Sequence[str], field: str) -> list[str]:
        for r in refs:
            if r not in self.own:
                self.unknown(r, field)
        return list(dict.fromkeys(self.own[r] for r in refs if r in self.own))

    def children(self) -> list[dict]:
        st = self.t.state
        recs = [self.report(r) for r in dict.fromkeys([i for i in st.read_ids if i.startswith("rpt_")]
                                                       + [s["report_id"] for s in st.seen])]
        return [{"report_id": r.record_id, "producer": r.body["producer"]["name"], "kind": r.body["producer"]["kind"],
                 "status": r.body["status"], "content_hash": rp.body_hash(r), "summary": rp.cut(r.body["summary"], 400)}
                for r in recs if self.is_child(r)][:30]
