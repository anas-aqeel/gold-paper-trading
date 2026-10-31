"""The write tools: write_opinion (blind, then final), write_prediction, remember. Owner: builder 'knowledge'.

PHASE1 Write tools and record chain (all bullets) and Predictor v1:
- each record is saved when written, with its stored time: blind view, final view, the call, lesson proposals;
- the model writes only judgement; code fills in every id, time and price;
- each write returns 'saved' or a list of what's wrong; two resends are allowed, then the day is 'no decision (agent)';
- a write is refused for: missing fields, a final view before the blind view, no final view (write_prediction before
  the final view), a second call, a target or stop on the wrong side of entry, or a BUY target (TT-bar buy) ≤ entry +
  Rs 1,000 a tola (Rs 2,000 packing ÷ 2 tola);
- code attaches the prices at the moment of the call, a no-skill baseline (goldpaper.records.baseline) and a decision
  snapshot (goldpaper.records.snapshot), written in the same writer batch as the prediction;
- lesson proposals are stored and listed weekly; none is shown back to the predictor until Phase 2;
- open calls can't be changed or closed early in Phase 1 (no HOLD, EXIT or amend).
write_opinion turns the model's llm-output (contracts/report/1.1/llm-output.schema.json) into the predictor's Report
(kind composite, children = the Reports it read, pinned by hash; opinion_stage from stage) like
contracts/examples/p1-predictor.report.json. The accepted blind Receipt sets state.blind_receipt_id (unlocking stage
2). The prediction matches contracts/prediction/1.0 (entry: TT-bar sell at market; exits on the TT-bar buy; size one
2-tola bar, hypothetical for AVOID; deadline 12 sessions from the calendar in force; horizon_days 14).

How refusals count: every refused write is stored as a rejected Receipt and counts against that tool
(state.rejected_writes). The first refusal leaves two resends; after the third refusal resends_left() is 0, every
later write of that tool is refused at once, and the runner records 'no decision (agent)'. Refusals carry the
registered code LLM_OUTPUT_INVALID with the field to fix and a plain-English message.

Handles: the model cites what it was shown by short handle (goldpaper.knowledge.readers.HandleTable); code maps each
one back to an id and copies the cited evidence and metrics into the Report, so it stands alone (SCHEMA §7.7). A
handle it wasn't given is dropped with LLM_REF_UNKNOWN. A blind view rests on today's prices, news and lessons only
(SCHEMA §16.3), so a blind view's reference to a past call is dropped with a warning.

Contract gaps handled here until a coordinated prediction 1.1 (reported to the scaffolder):
- prediction@1 requires `baseline` as a number, but PHASE1 says it is 'not yet available' until 20 trading days are
  stored. Then the field holds the fixed fallback (BUY: the infinite-horizon gambler's-ruin share of the same random
  walk, which needs no history; AVOID: 0.5) and `note` says 'baseline=not_yet_available'.
- prediction@1 has no deadline field; the deadline fixed at write time (12 sessions, holiday list in force) goes into
  `note` as 'deadline_at=...' (goldpaper.knowledge.reports.fixed_deadline reads it back) and into the 'decision' run
  event.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from typing import Any, Mapping, Sequence

from jsonschema import Draft7Validator

from goldpaper.config import Rules, Settings
from goldpaper.contracts import Registries, canonical_bytes, dec_str, problem, validate
from goldpaper.data.db import StoreReader
from goldpaper.data.writer import StoreWriter
from goldpaper.ids import new_id
from goldpaper.knowledge import reports as rp
from goldpaper.knowledge.readers import Handle, HandleTable
from goldpaper.knowledge.registries import REMEMBER_MAX_CHARS, render_opinion_schema
from goldpaper.records import receipts as rc
from goldpaper.records.baseline import BASELINE_METHOD, avoid_baseline, buy_baseline
from goldpaper.records.snapshot import PLACEHOLDER_HASH, agent_file_paths, build_snapshot, file_hashes
from goldpaper.timeutil import PKT, Clock, MarketCalendar, karachi_date, parse_utc, to_utc_str
from goldpaper.types import Call, FieldError, MarketValue, Observation, PendingRecord, Problem, Receipt, RunState, \
    StoredRecord

INVALID = "LLM_OUTPUT_INVALID"
PREDICTOR_QUESTION = "Daily review: should we buy, and what do we expect over 14 days?"
CALL_FIELDS = ("call", "target", "stop", "confidence", "expected_net_return_pct", "p_event", "rationale",
               "scenario_tags", "strategy_tags")
REQUIRED_CALL_FIELDS = CALL_FIELDS[:7]
DECIMAL = re.compile(r"^[0-9]+(\.[0-9]+)?$")
SIGNED_DECIMAL = re.compile(r"^-?[0-9]+(\.[0-9]+)?$")
CODE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*$")
STD_EVENT = "res.std_e12.v1"
MARKET_SERIES = ((rp.TT_SERIES, "sell"), (rp.TT_SERIES, "buy"), (rp.WORLD_SERIES, "spot"), (rp.FX_SERIES, "buy"),
                 (rp.FX_SERIES, "sell"), (rp.ASSOCIATION_METRICS[0], "level"))
RANGE_FAR = Decimal("0.5")
"""expected_low/high further than 50% from the reference value is implausible (a lakh or per-10 g slip): set null."""


# ------------------------------------------------------------------ the call: parse and check (pure)

def _fe(message: str, field: str | None) -> FieldError:
    return FieldError(code=INVALID, message=message, field=field)


def count_sentences(text: str) -> int:
    """Sentences in a rationale: pieces ending in . ! or ? followed by a space (a decimal point is not an end)."""
    return len([p for p in re.split(r"(?<=[.!?])\s+", text.strip()) if p.strip()])


def parse_call(tool_input: Mapping[str, Any]) -> Call | list[FieldError]:
    """The model's write_prediction input → Call, or the field errors (missing field, wrong type, probability outside
    0–1, rationale not one or two sentences, a float where a decimal string is needed). Any other field (an id, a
    time, an entry price) is refused: code fills those in."""
    if not isinstance(tool_input, Mapping):
        return [_fe("Send an object with the call's fields: call, target, stop, confidence, expected_net_return_pct, "
                    "p_event and rationale.", None)]
    errors: list[FieldError] = []
    for k in tool_input:
        if k not in CALL_FIELDS:
            errors.append(_fe(f"Unknown field {k!r}: you write only judgement; code fills in every id, time and "
                              "price.", k))
    for k in REQUIRED_CALL_FIELDS:
        if tool_input.get(k) is None:
            errors.append(_fe(f"{k} is missing.", k))
    call = tool_input.get("call")
    if call is not None and call not in ("BUY", "AVOID"):
        errors.append(_fe("call must be BUY or AVOID.", "call"))
    for k, pat in (("target", DECIMAL), ("stop", DECIMAL), ("expected_net_return_pct", SIGNED_DECIMAL)):
        v = tool_input.get(k)
        if v is None:
            continue
        if not isinstance(v, str):
            errors.append(_fe(f"{k} must be a decimal string such as '430000' (digits only), not a "
                              f"{type(v).__name__}.", k))
        elif not pat.match(v.strip()):
            errors.append(_fe(f"{k} must be digits only (a decimal string such as '430000'); you gave {v[:30]!r}.", k))
        elif k in ("target", "stop") and Decimal(v) <= 0:
            errors.append(_fe(f"{k} must be above zero.", k))
    for k in ("confidence", "p_event"):
        v = tool_input.get(k)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or (isinstance(v, float) and not math.isfinite(v)):
            errors.append(_fe(f"{k} must be a number between 0 and 1.", k))
        elif not 0 <= v <= 1:
            errors.append(_fe(f"{k} must be between 0 and 1; you gave {v}.", k))
    rationale = tool_input.get("rationale")
    if rationale is not None:
        if not isinstance(rationale, str) or not rationale.strip():
            errors.append(_fe("rationale must be one or two sentences of text.", "rationale"))
        elif len(rationale) > 400:
            errors.append(_fe(f"rationale must be at most 400 characters; yours has {len(rationale)}.", "rationale"))
        elif count_sentences(rationale) > 2:
            errors.append(_fe(f"rationale must be one or two sentences; yours has {count_sentences(rationale)}.",
                              "rationale"))
    for k in ("scenario_tags", "strategy_tags"):
        v = tool_input.get(k, [])
        if not isinstance(v, (list, tuple)) or not all(isinstance(t, str) and CODE.match(t) for t in v):
            errors.append(_fe(f"{k} must be a list of codes such as 'scenario.fed_week'.", k))
    if errors:
        return errors
    return Call(call=call, target=tool_input["target"].strip(), stop=tool_input["stop"].strip(),
                confidence=float(tool_input["confidence"]),
                expected_net_return_pct=tool_input["expected_net_return_pct"].strip(),
                p_event=float(tool_input["p_event"]), rationale=rationale.strip(),
                scenario_tags=tuple(tool_input.get("scenario_tags") or ()),
                strategy_tags=tuple(tool_input.get("strategy_tags") or ()))


def check_call(call: Call, *, entry_tt_sell: Decimal, rules: Rules,
               entry_tt_buy: Decimal | None = None) -> list[FieldError]:
    """Level rules: BUY target > entry (on the TT-bar buy) and > entry + Rs 1,000 a tola; stop < entry; AVOID levels
    on the same sides (they define the hypothetical buy). Empty when fine.

    The stop is judged on the TT-bar buy (the checks engine fires it when a TT-bar buy is at or below it), so with
    entry_tt_buy given it must also be below today's TT-bar buy: a stop inside the buy–sell gap would be hit by the
    first reading after entry with no price move at all (review finding 15)."""
    entry = Decimal(entry_tt_sell)
    target, stop = Decimal(call.target), Decimal(call.stop)
    fmt = (lambda d: rp.fmt_amount(d, "PKR/tola"))
    errors = []
    if entry_tt_buy is not None and stop >= Decimal(entry_tt_buy):
        buy = Decimal(entry_tt_buy)
        errors.append(_fe(f"The stop is judged on the TT-bar buy, which is {fmt(buy)} now; a stop at or above it would "
                          f"sell at the next reading. Put it below {fmt(buy)}; you gave {fmt(stop)}.", "stop"))
    elif stop >= entry:
        errors.append(_fe(f"The stop must be below today's TT-bar sell of {fmt(entry)}; you gave {fmt(stop)}.",
                          "stop"))
    if call.call == "BUY":
        floor = entry + rules.buy_min_target_margin_per_tola
        if target <= floor:
            errors.append(_fe(f"For a BUY the target (on the TT-bar buy) must be above {fmt(floor)}: today's TT-bar "
                              f"sell {fmt(entry)} plus {fmt(rules.buy_min_target_margin_per_tola)} a tola (the "
                              f"{fmt(rules.packing_per_bar_pkr)} packing on a {rules.bar_tola.normalize():f}-tola bar). "
                              f"You gave {fmt(target)}.", "target"))
    elif target <= entry:
        errors.append(_fe(f"The target must be above today's TT-bar sell of {fmt(entry)} (an AVOID's levels define "
                          f"the buy it is judged against); you gave {fmt(target)}.", "target"))
    return errors


# ------------------------------------------------------------------ small helpers

@lru_cache(maxsize=8)
def _validator(schema_bytes: bytes) -> Draft7Validator:
    import json
    return Draft7Validator(json.loads(schema_bytes))


def _schema_errors(schema: Mapping[str, Any], doc: Any) -> list[tuple[str, str]]:
    v = _validator(canonical_bytes(schema))
    return [("/".join(map(str, e.path)) or "output", e.message[:300])
            for e in sorted(v.iter_errors(doc), key=lambda e: list(map(str, e.path)))]


def _model_time(value: str | None) -> str | None:
    """The model's date (Karachi time) or zoned date-time as a stored UTC time."""
    if not value:
        return None
    if len(value) == 10:
        return to_utc_str(datetime.fromisoformat(value).replace(tzinfo=PKT))
    if len(value) == 16 or (len(value) > 16 and value[16] in "+-Z"):
        value = value[:16] + ":00" + value[16:]
    return to_utc_str(datetime.fromisoformat(value.replace("Z", "+00:00")))


_DATE_LIKE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}(T[0-9]{2}:[0-9]{2}(:[0-9]{2})?(Z|[+-][0-9]{2}:[0-9]{2}))?$")


def impossible_dates(output: Any, path: str = "") -> list[FieldError]:
    """Strings in the model's output shaped like a date (the schema's date_or_time pattern) that are not real dates
    or times ('2026-02-30', '2026-13-45', 'T25:00'): each is a refusal of that field (review finding 9: they used to
    raise inside the tool and come back as an internal failure, uncounted)."""
    out: list[FieldError] = []
    if isinstance(output, Mapping):
        for k, v in output.items():
            out += impossible_dates(v, f"{path}.{k}" if path else str(k))
    elif isinstance(output, (list, tuple)):
        for i, v in enumerate(output):
            out += impossible_dates(v, f"{path}[{i}]")
    elif isinstance(output, str) and _DATE_LIKE.match(output):
        try:
            _model_time(output)
        except ValueError:
            out.append(_fe(f"{path}: {output!r} is not a real date or time; use YYYY-MM-DD (Karachi time) or a "
                           "date-time with its zone.", path or None))
    return out


def _to_problem(e: FieldError | Problem) -> Problem:
    if isinstance(e, Problem):
        return e
    return Problem(code=e.code, message=e.message, field=e.field, source=None, level="error")


# ------------------------------------------------------------------ the write tools

class WriteTools:
    """One per run. Every method returns a Receipt (also stored) and logs a run event through the RunLog."""

    def __init__(self, *, state: RunState, store: StoreReader, writer: StoreWriter, registries: Registries,
                 calendar: MarketCalendar, rules: Rules, settings: Settings, clock: Clock,
                 provenance: Mapping[str, Any], runlog: Any):
        """runlog: goldpaper.records.runlog.RunLog for this run (None: nothing is logged). provenance: the
        snapshot.provenance() dict; it is read at write time, so the runner may fill session_id once the session
        has started."""
        self.state = state
        self.store = store
        self.writer = writer
        self.registries = registries
        self.calendar = calendar
        self.rules = rules
        self.settings = settings
        self.clock = clock
        self.provenance = provenance
        self.runlog = runlog

    # --- bookkeeping
    def resends_left(self, tool: str) -> int:
        """How many more resends this tool allows: rules.write_resends (2) until the second refusal, then one fewer
        per refusal; 0 after the third refusal (→ the runner records 'no decision (agent)')."""
        r = self.state.rejected_writes.get(tool, 0)
        return max(0, self.rules.write_resends + 1 - max(r, 1))

    def _exhausted(self, tool: str) -> bool:
        return self.state.rejected_writes.get(tool, 0) > self.rules.write_resends

    def _log(self, type_: str, data: Mapping[str, Any], refs: Sequence[str] = ()) -> None:
        if self.runlog is not None:
            self.runlog.log(type_, "write_tools", data=data, refs=refs)

    def _store_receipt(self, receipt: Receipt) -> None:
        c = self.state.cutoff
        self.writer.append_records([rc.receipt_record(receipt, c.ref(), c.as_of)])

    def _refuse(self, tool: str, record_type: str, errors: Sequence[FieldError | Problem], *,
                count: bool = True) -> Receipt:
        if count:
            self.state.rejected_writes[tool] = self.state.rejected_writes.get(tool, 0) + 1
        receipt = rc.rejected(tool, record_type, [_to_problem(e) for e in errors],
                              run_id=self.state.cutoff.run_id, clock=self.clock)
        self._store_receipt(receipt)
        self._log("refusal", {"tool": tool, "receipt_id": receipt.receipt_id, "resends_left": self.resends_left(tool),
                              "errors": [p.contract() for p in receipt.errors]}, refs=[receipt.receipt_id])
        return receipt

    def _no_resends(self, tool: str, record_type: str) -> Receipt:
        return self._refuse(tool, record_type, [_fe(
            f"No resends left for {tool}: it was refused {self.state.rejected_writes.get(tool, 0)} times. Today is "
            "recorded as no decision (agent).", None)], count=False)

    def _warn(self, code: str, message: str, field: str | None = None) -> Problem:
        return problem(code, message, field=field, reg=self.registries)

    # ------------------------------------------------------------------ write_opinion
    def write_opinion(self, stage: str, output: Mapping[str, Any]) -> Receipt:
        """stage 'blind' first (refused once a blind exists), then 'final' (refused before the blind Receipt and before
        the reveal). Stores the predictor Report 1.1; accepted blind → state.blind_receipt_id, state.blind_report_id
        and a 'blind_view' run event (logged once per run; the gateway may log it too)."""
        tool, st = "write_opinion", self.state
        if self._exhausted(tool):
            return self._no_resends(tool, "report")
        if stage not in ("blind", "final"):
            return self._refuse(tool, "report", [_fe("stage must be 'blind' or 'final'.", "stage")])
        if stage == "blind" and st.blind_receipt_id:
            return self._refuse(tool, "report", [_fe(
                "Your blind view is already stored. Read your open calls, then write stage 'final'.", "stage")])
        if stage == "final":
            if not st.blind_receipt_id:
                return self._refuse(tool, "report", [_fe(
                    "Write your blind view first (stage 'blind'); the final view comes after your open calls are "
                    "shown.", "stage")])
            if not st.revealed:
                return self._refuse(tool, "report", [_fe(
                    "Your open calls have not been shown yet; the final view comes after them.", "stage")])
            if st.final_report_id:
                return self._refuse(tool, "report", [_fe(
                    "Your final view is already stored. Now write your call with write_prediction.", "stage")])
        schema = render_opinion_schema(self.registries)
        errs = _schema_errors(schema, output)
        if errs:
            return self._refuse(tool, "report", [_fe(f"{path}: {msg}", path) for path, msg in errs[:10]])
        bad_dates = impossible_dates(output)
        if bad_dates:
            return self._refuse(tool, "report", bad_dates[:10])
        report, warnings, errors = self._opinion_report(stage, output)
        if errors:
            return self._refuse(tool, "report", errors)
        bad = validate(report, "report", "1.1")
        if bad:
            return self._refuse(tool, "report", [_fe(f"The Report built from your output is not valid: {b}", None)
                                                 for b in bad[:5]])
        c = st.cutoff
        stored = self.writer.append_records([PendingRecord(record_type="report", record_id=report["report_id"],
                                                           body=report, run=c.ref(), as_of=c.as_of)])[0]
        receipt = rc.accepted(tool, stored, run_id=c.run_id, clock=self.clock, warnings=warnings)
        self._store_receipt(receipt)
        if stage == "blind":
            st.blind_receipt_id, st.blind_report_id = receipt.receipt_id, stored.record_id
        else:
            st.final_report_id = stored.record_id
        # The view's P(E) round trip ends 12 sessions after its cutoff, counted with the holiday list in force now;
        # it is fixed here (report@1.1 has no field for it) so a later calendar edit can't move it (review finding 19).
        p_event_deadline = self.calendar.session_deadline(c.as_of, self.rules.call_horizon_sessions)
        self._log("report", {"tool": tool, "stage": stage, "report_id": stored.record_id,
                             "receipt_id": receipt.receipt_id, "hash": stored.hash,
                             "p_event_deadline_at": p_event_deadline, "calendar_version": self.calendar.version},
                  refs=[stored.record_id, receipt.receipt_id])
        if stage == "blind":
            self._log("blind_view", {"receipt_id": receipt.receipt_id, "report_id": stored.record_id},
                      refs=[receipt.receipt_id, stored.record_id])
        return receipt

    def _opinion_report(self, stage: str, out: Mapping[str, Any]) -> tuple[dict, list[Problem], list[FieldError]]:
        """The predictor's Report from the model's (schema-valid) output: handles mapped to ids, every fixed field
        stamped by code. Returns (report, warnings, errors)."""
        st, c, reg = self.state, self.state.cutoff, self.registries
        now = self.clock.now()
        warnings: list[Problem] = []
        errors: list[FieldError] = []
        table = HandleTable.build(st, self.store)
        b = _OpinionBuilder(self, table, stage, warnings)

        # the view: required, probabilities that add up, direction the most likely, P(E) given
        v = out.get("view")
        ref_obs = rp.readable_latest(self.store, st, rp.TT_SERIES, "sell")
        if v is None:
            errors.append(_fe("A view is required: your chances of up, flat and down on the TT-bar sell over 14 days, "
                              "your 80% range and P(E).", "view"))
        if ref_obs is None:
            errors.append(_fe("No TT-bar sell was stored by the cutoff, so a view can't be anchored.", "view"))
        if not out.get("findings"):
            errors.append(_fe("Give at least one finding: what your view rests on, citing the handles you were shown.",
                              "findings"))
        if errors:
            return {}, warnings, errors
        probs = dict(v["probabilities"])
        total = sum(probs.values())
        if abs(total - 1) > 0.02:
            errors.append(_fe(f"Your probabilities add up to {total:.3f}; they must add up to 1.", "view.probabilities"))
        elif abs(total - 1) > 1e-9:
            probs = {k: round(x / total, 4) for k, x in probs.items()}
            warnings.append(self._warn("PROBABILITIES_RENORMALISED", f"Probabilities added up to {total:.3f}; rescaled "
                                       "to 1.", "view.probabilities"))
        if v["direction"] in probs and probs[v["direction"]] < max(probs.values()) - 1e-12:
            best = max(probs, key=probs.get)
            errors.append(_fe(f"direction '{v['direction']}' must be your most likely outcome; that is '{best}'.",
                              "view.direction"))
        if not any(e["rule"] == STD_EVENT for e in v["events"]):
            errors.append(_fe(f"Give P(E) as an event with rule {STD_EVENT}: the chance that buying now and selling 12 "
                              "trading days later makes money after costs.", "view.events"))
        refs = [f["ref"] for f in out["findings"]]
        if len(set(refs)) != len(refs):
            errors.append(_fe("Each finding needs its own ref (f1, f2, ...).", "findings"))
        for i, f in enumerate(out["findings"]):
            if f["type"] == "scheduled" and not f.get("occurred_at"):
                errors.append(_fe("A scheduled finding needs occurred_at (when it is due).",
                                  f"findings[{i}].occurred_at"))
        if errors:
            return {}, warnings, errors

        findings = b.findings(out["findings"])
        if not findings:
            return {}, warnings, [_fe("No finding was left after dropping what Phase 1 can't record; give at least one "
                                      "finding of type analysis or event.", "findings")]
        ref_value = Decimal(ref_obs.value)
        low, high = (Decimal(v["expected_low"]) if v["expected_low"] else None,
                     Decimal(v["expected_high"]) if v["expected_high"] else None)
        if low is not None and high is not None and low > high:
            warnings.append(self._warn("RANGE_IMPLAUSIBLE", "expected_low was above expected_high; both set to null.",
                                       "view.expected_low"))
            low = high = None
        for name, val in (("expected_low", low), ("expected_high", high)):
            if val is not None and abs(val / ref_value - 1) > RANGE_FAR:
                warnings.append(self._warn("RANGE_IMPLAUSIBLE", f"{name} is more than 50% from today's TT-bar sell "
                                           "(a lakh or per-10 g slip?); set to null.", f"view.{name}"))
                low = None if name == "expected_low" else low
                high = None if name == "expected_high" else high
        series, side, band, rule = reg.reference_series(rp.ASSET)
        metric = reg.metric(series) or {"unit": "PKR/tola"}
        view = {
            "view_id": new_id("viw", now), "direction": v["direction"], "probabilities": probs,
            "reference_series": series, "reference_side": side, "reference_value": dec_str(ref_value, 4),
            "reference_unit": metric["unit"], "reference_observed_at": ref_obs.observed_at,
            "reference_session_date": None, "flat_band_pct": band, "horizon_days": self.rules.view_horizon_days,
            "ends_at": to_utc_str(parse_utc(c.as_of) + timedelta(days=self.rules.view_horizon_days)),
            "resolution_rule": rule, "expected_low": None if low is None else str(low),
            "expected_high": None if high is None else str(high), "events": [dict(e) for e in v["events"]],
            "confidence": {"level": v["confidence"]["level"],
                           "basis": b.text(v["confidence"]["basis"], 300, "view.confidence.basis")},
            "drivers": b.own_refs(v["driver_refs"], "view.driver_refs"),
            "counterpoints": b.own_refs(v["counter_refs"], "view.counter_refs"),
            "change_indicators": [b.text(x, 200, "view.change_indicators") for x in v["change_indicators"]],
            "scenario_tags": list(v["scenario_tags"]), "rationale": b.text(v["rationale"], 800, "view.rationale"),
        }
        if out.get("continuity") is not None:
            warnings.append(self._warn("UNKNOWN_VALUE", "The predictor keeps no continuity block (its memory is its "
                                       "decision snapshots); ignored.", "continuity"))
        if out.get("new_evidence"):
            warnings.append(self._warn("LLM_REF_UNKNOWN", "Phase 1 has no web access, so sources you name yourself "
                                       "can't be checked; new_evidence was dropped.", "new_evidence"))
        children = b.children()
        status = out["status"]
        gaps = [b.text(g, 300, "gaps") for g in out.get("gaps", [])]
        if status == "partial":
            warnings.append(self._warn("MODEL_REPORTED_PARTIAL", "The predictor said its work was partial; its gaps "
                                       "are in coverage.gaps.", "status"))
        if status == "empty":
            status = "complete"
        cats = list(dict.fromkeys(cat for f in findings for cat in [f["category"], *f["also_categories"]]))
        card = reg.card("predictor") or {"version": "1.0.0", "history": []}
        hist = card.get("history") or []
        prov = self.provenance
        started = min(c.as_of, to_utc_str(now))
        report = {
            "contract": "report", "schema_version": "1.1", "report_id": new_id("rpt", now), "asset": rp.ASSET,
            "producer": {"name": "predictor", "kind": "composite", "version": card["version"],
                         "implementation": hist[-1]["implementation"] if hist else "claude_agent_sdk",
                         "model": prov["model"], "prompt_ref": st.stage1_pack_hash,
                         "code_ref": rp.cut(str(prov.get("release_tag") or ""), 100) or None},
            "request": {"request_id": new_id("req", now), "requested_by": "scheduler", "asset": rp.ASSET,
                        "question": PREDICTOR_QUESTION, "categories": [], "since": None, "as_of": c.as_of,
                        "depth": "normal", "horizon_days": self.rules.view_horizon_days, "max_findings": None,
                        "params": {}},
            "run": {"run_id": c.run_id, "parent_run_id": None if c.run_id == c.root_run_id else c.root_run_id,
                    "root_run_id": c.root_run_id, "mode": c.mode, "session_id": prov.get("session_id"),
                    "trace_id": None, "transcript_ref": None, "started_at": started, "finished_at": to_utc_str(now),
                    "usage": None},
            "created_at": to_utc_str(now), "as_of": c.as_of, "stored_at": to_utc_str(now), "opinion_stage": stage,
            "status": status, "status_reason": rp.cut("; ".join(gaps), 500) if status == "partial" and gaps else None,
            "summary": b.text(out["summary"], 1500, "summary"), "view": view, "continuity": None,
            "findings": findings, "metrics": list(b.metrics.values()), "evidence": list(b.evidence.values()),
            "children": children,
            "coverage": {"categories": cats,
                         "sources_ok": [ch["producer"] for ch in children if ch["status"] != "failed"],
                         "sources_failed": [{"source": ch["producer"], "error": "failed"} for ch in children
                                            if ch["status"] == "failed"],
                         "gaps": gaps},
            "warnings": [w.contract() for w in warnings], "errors": [], "extensions": {},
        }
        return report, warnings, errors

    # ------------------------------------------------------------------ write_prediction
    def write_prediction(self, tool_input: Mapping[str, Any]) -> Receipt:
        """Exactly one call per run, after the final view. Builds prediction@1 (ids, times, entry, market conditions,
        baseline, report_refs, snapshot_ref) + snapshot@1 and appends both in one batch."""
        tool, st = "write_prediction", self.state
        c = st.cutoff
        if self._exhausted(tool):
            return self._no_resends(tool, "prediction")
        if st.prediction_id or any(p.run and p.run.root_run_id == c.root_run_id
                                   for p in self.store.records("prediction", root_run_id=c.root_run_id)):
            return self._refuse(tool, "prediction", [_fe("Only one call per run: today's call is already stored, and "
                                                         "Phase 1 has no amend.", "call")])
        if self._call_today():
            # Exactly one call per trading day (Q13), across runs: a retry after a failed wrap-up has a new root.
            return self._refuse(tool, "prediction", [_fe("Today's call is already stored (by an earlier run today), "
                                                         "and there is one call per trading day.", "call")])
        if not st.final_report_id:
            return self._refuse(tool, "prediction", [_fe(
                "Write your final view first (write_opinion, stage 'final'); the call comes after it.", "call")])
        parsed = parse_call(tool_input)
        if isinstance(parsed, list):
            return self._refuse(tool, "prediction", parsed)
        call = parsed
        known_tags = self.registries.active(self.registries.vocab["scenario_tags"])
        unknown_tags = [t for t in call.scenario_tags if t not in known_tags]
        if unknown_tags:
            return self._refuse(tool, "prediction", [_fe(f"Unknown scenario tags {unknown_tags}; use the listed ones.",
                                                         "scenario_tags")])
        rows = {key: rp.readable_latest(self.store, st, *key) for key in MARKET_SERIES}
        sell = rows[(rp.TT_SERIES, "sell")]
        if sell is None:
            return self._refuse(tool, "prediction", [_fe("No TT-bar sell was stored by the cutoff, so no call can be "
                                                         "priced today.", "call")])
        entry = Decimal(sell.value)
        buy = rows[(rp.TT_SERIES, "buy")]
        if buy is None:
            return self._refuse(tool, "prediction", [_fe("No TT-bar buy was stored by the cutoff, so the call's stop "
                                                         "and target can't be judged today.", "call")])
        level_errors = check_call(call, entry_tt_sell=entry, entry_tt_buy=Decimal(buy.value), rules=self.rules)
        if level_errors:
            return self._refuse(tool, "prediction", level_errors)
        return self._store_prediction(call, entry, rows)

    def _call_today(self) -> bool:
        """A call of this mode is already stored for the cutoff's Karachi date. Replays and backfills are exempt: each
        one replays a day on its own root in the separate store."""
        c = self.state.cutoff
        if c.mode in ("replay", "backfill"):
            return False
        day = karachi_date(c.as_of)
        for p in self.store.records("prediction"):
            as_of = p.as_of or (p.body or {}).get("as_of")
            mode = p.run.mode if p.run is not None else ((p.body or {}).get("run") or {}).get("mode", "live")
            if as_of and mode == c.mode and karachi_date(as_of) == day:
                return True
        return False

    def _baseline(self, call: Call, entry: Decimal) -> tuple[float, bool]:
        """(baseline, available). Not available → the fixed fallback (module doc)."""
        c = self.state.cutoff
        target, stop = Decimal(call.target), Decimal(call.stop)
        if call.call == "BUY":
            b = buy_baseline(entry, target, stop, store=self.store, cutoff=c, calendar=self.calendar, rules=self.rules)
            if b is not None:
                return b, True
            buy = rp.readable_latest(self.store, self.state, rp.TT_SERIES, "buy")
            start = Decimal(buy.value) if buy else entry
            if start >= target:
                return 1.0, False
            if start <= stop:
                return 0.0, False
            return round(math.log(float(start / stop)) / math.log(float(target / stop)), 4), False
        b = avoid_baseline(store=self.store, cutoff=c, calendar=self.calendar, rules=self.rules)
        return (b, True) if b is not None else (0.5, False)

    def _files(self) -> list[dict]:
        home = self.settings.agent_home
        return file_hashes(agent_file_paths(home), str(home))

    def _store_prediction(self, call: Call, entry: Decimal, rows: Mapping[tuple[str, str], Observation | None]
                          ) -> Receipt:
        st, c, now = self.state, self.state.cutoff, self.clock.now()
        prediction_id, snapshot_id = new_id("prd", now), new_id("snp", now)
        market = [MarketValue(name=n, side=s, value=dec_str(o.value, 4), observed_at=o.observed_at)
                  for (n, s), o in rows.items() if o is not None]
        baseline, available = self._baseline(call, entry)
        deadline_at = self.calendar.session_deadline(c.as_of, self.rules.call_horizon_sessions)
        note = rp.deadline_note(deadline_at, self.calendar.version)
        if not available:
            note += (" Baseline not yet available (fewer than 20 trading days stored): the baseline field holds the "
                     f"fixed fallback ({rp.BASELINE_NOT_YET}).")
        final = self.store.record(st.final_report_id) if st.final_report_id else None
        report_refs = []
        for rid in [st.final_report_id, st.blind_report_id] + [s["report_id"] for s in st.seen]:
            rec = self.store.record(rid) if rid else None
            if rec is not None and not any(r["report_id"] == rid for r in report_refs):
                report_refs.append({"report_id": rid, "content_hash": rp.body_hash(rec)})
        source_ids = []
        if final is not None:
            source_ids = [e["evidence_id"] for e in final.body["evidence"]] + \
                         [m["metric_id"] for m in final.body["metrics"]]
        card = self.registries.card("predictor") or {"version": "1.0.0"}
        prov = {k: self.provenance[k] for k in ("session_id", "model", "claude_code_version", "policy_hash",
                                                 "release_tag")}
        body = {
            "contract": "prediction", "schema_version": "1.0", "prediction_id": prediction_id,
            "written_at": to_utc_str(now), "as_of": c.as_of, "stored_at": to_utc_str(now),
            "run": {"run_id": c.run_id, "root_run_id": c.root_run_id, "mode": c.mode}, "asset": rp.ASSET,
            "call": call.call,
            "entry": {"series": rp.TT_SERIES, "side": "sell", "kind": "market", "limit": None,
                      "valid_for": {"value": 1, "unit": "sessions"}},
            "size": {"cash_pct": "0.00", "pkr": dec_str(entry * self.rules.bar_tola, 4),
                     "tola": f"{self.rules.bar_tola.normalize():f}",
                     "bars": [f"{self.rules.bar_tola.normalize():f}-tola bar"],
                     "hypothetical": call.call == "AVOID"},
            "exit_rules": {"series": rp.TT_SERIES, "side": "buy", "target": dec_str(call.target, 4),
                           "stop": dec_str(call.stop, 4), "trailing": None,
                           "deadline_sessions": self.rules.call_horizon_sessions,
                           "check_times": [self.calendar.open.strftime("%H:%M"), self.calendar.close.strftime("%H:%M")],
                           "time_exit": "bid_at_deadline"},
            "horizon_days": self.rules.view_horizon_days,
            "expected_net_return_pct": dec_str(call.expected_net_return_pct, 2), "confidence": call.confidence,
            "baseline": baseline, "p_event": call.p_event, "report_refs": report_refs, "judge_call_refs": [],
            "observation_ids": [o.observation_id for o in rows.values() if o is not None],
            "source_ids": source_ids, "strategy_tags": list(call.strategy_tags),
            "scenario_tags": list(call.scenario_tags), "market_conditions": [
                {"name": m.name, "side": m.side, "value": m.value, "observed_at": m.observed_at} for m in market],
            "rationale": call.rationale, "origin": "planned", "predictor_version": card["version"],
            "provenance": prov, "snapshot_ref": snapshot_id, "journal": None, "note": note[:500],
            "prev_hash": None, "hash": PLACEHOLDER_HASH,
        }
        bad = validate(body, "prediction", "1.0")
        if bad:
            return self._refuse("write_prediction", "prediction",
                                [_fe(f"The call could not be recorded: {x}", None) for x in bad[:5]])
        snap = build_snapshot(st, snapshot_id=snapshot_id, decision_id=prediction_id, decision_kind=call.call,
                              market_values=market, provenance=prov, files=self._files())
        pred = PendingRecord(record_type="prediction", record_id=prediction_id, body=body, run=c.ref(), as_of=c.as_of)
        stored_pred, stored_snap = self.writer.append_records([pred, snap])
        receipt = rc.accepted("write_prediction", stored_pred, run_id=c.run_id, clock=self.clock)
        self._store_receipt(receipt)
        st.prediction_id = prediction_id
        self._log("decision", {"tool": "write_prediction", "prediction_id": prediction_id,
                               "snapshot_id": stored_snap.record_id, "receipt_id": receipt.receipt_id,
                               "hash": stored_pred.hash, "deadline_at": deadline_at,
                               "calendar_version": self.calendar.version, "baseline": baseline if available else None,
                               "baseline_method": BASELINE_METHOD, "baseline_available": available},
                  refs=[prediction_id, stored_snap.record_id, receipt.receipt_id])
        return receipt

    # ------------------------------------------------------------------ remember
    def remember(self, text: str, evidence_ids: Sequence[str] = ()) -> Receipt:
        """Store a lesson proposal (record_type 'lesson_proposal', ids prp_); never shown back in Phase 1. Evidence is
        given by handle; a handle the model wasn't given is dropped with LLM_REF_UNKNOWN."""
        tool, st = "remember", self.state
        c = st.cutoff
        if self._exhausted(tool):
            return self._no_resends(tool, "lesson_proposal")
        if not isinstance(text, str) or not text.strip():
            return self._refuse(tool, "lesson_proposal", [_fe("text is missing: one plain sentence or two.", "text")])
        if len(text) > REMEMBER_MAX_CHARS:
            return self._refuse(tool, "lesson_proposal", [_fe(
                f"text must be at most {REMEMBER_MAX_CHARS} characters; yours has {len(text)}.", "text")])
        table = HandleTable.build(st, self.store)
        evidence, warnings = [], []
        for h in evidence_ids or ():
            hd = table.get(h) if isinstance(h, str) else None
            if hd is None:
                warnings.append(self._warn("LLM_REF_UNKNOWN", f"Handle {h!r} was not given to you; dropped.",
                                           "evidence_ids"))
                continue
            evidence.append({"handle": hd.handle, "kind": hd.kind, "record_id": hd.ref_id,
                             "report_id": hd.report_id})
        now = self.clock.now()
        pid = new_id("prp", now)
        body = {"proposal_id": pid, "status": "proposed", "text": text.strip(), "evidence": evidence,
                "run": {"run_id": c.run_id, "root_run_id": c.root_run_id, "mode": c.mode}, "as_of": c.as_of,
                "proposed_at": to_utc_str(now), "stored_at": to_utc_str(now),
                "shown_back": "never in Phase 1 (lesson approval arrives in Phase 2)"}
        stored = self.writer.append_records([PendingRecord(record_type="lesson_proposal", record_id=pid, body=body,
                                                           run=c.ref(), as_of=c.as_of)])[0]
        receipt = rc.accepted(tool, stored, run_id=c.run_id, clock=self.clock, warnings=warnings)
        self._store_receipt(receipt)
        self._log("report", {"tool": tool, "proposal_id": pid, "receipt_id": receipt.receipt_id},
                  refs=[pid, receipt.receipt_id])
        return receipt


# ------------------------------------------------------------------ handles → Report pieces

class _OpinionBuilder:
    """Maps the model's handles to the Report's findings, metrics, evidence and children (SCHEMA §10 step 4)."""

    def __init__(self, tools: WriteTools, table: HandleTable, stage: str, warnings: list[Problem]):
        self.t = tools
        self.table = table
        self.stage = stage
        self.warnings = warnings
        self.now = tools.clock.now()
        self.metrics: dict[str, dict] = {}
        self.evidence: dict[str, dict] = {}
        self.own: dict[str, str] = {}
        self._made: dict[str, str] = {}        # observation / news / record id → minted metric or evidence id
        self._reports: dict[str, StoredRecord | None] = {}
        self._obs: dict[str, Observation] | None = None

    # --- text and handle problems
    def text(self, s: str, limit: int, field: str) -> str:
        if len(s) > limit:
            self.warnings.append(self.t._warn("TEXT_TRUNCATED", f"{field} was cut to {limit} characters at a word "
                                              "boundary.", field))
            return rp.cut(s, limit) or ""
        return s

    def unknown(self, handle: str, field: str, why: str | None = None) -> None:
        self.warnings.append(self.t._warn("LLM_REF_UNKNOWN", why or f"Handle {handle} was not given to you; the "
                                          "reference was dropped.", field))

    def report(self, report_id: str) -> StoredRecord | None:
        if report_id not in self._reports:
            self._reports[report_id] = self.t.store.record(report_id)
        return self._reports[report_id]

    def is_child(self, rec: StoredRecord | None) -> bool:
        c = self.t.state.cutoff
        return bool(rec and rec.record_type == "report" and rec.body["producer"]["name"] != "predictor"
                    and rec.body["run"].get("parent_run_id") == c.run_id
                    and rec.body["run"]["root_run_id"] == c.root_run_id)

    def observations(self) -> dict[str, Observation]:
        """The rows the brief can have shown: the latest readable row of every price series at the cutoff."""
        if self._obs is None:
            self._obs = {}
            for name, side in rp.price_series(self.t.registries):
                o = rp.readable_latest(self.t.store, self.t.state, name, side)
                if o is not None:
                    self._obs[o.observation_id] = o
        return self._obs

    # --- evidence and metrics, copied or built by code
    def _copy_evidence(self, report_id: str, evidence_id: str) -> str | None:
        rec = self.report(report_id)
        e = next((x for x in (rec.body["evidence"] if rec else []) if x["evidence_id"] == evidence_id), None)
        if e is None:
            return None
        if self.stage == "blind" and e["kind"] == "memory_record" \
                and not str(e.get("document_ref") or "").startswith("lsn_"):
            return None
        self.evidence.setdefault(evidence_id, dict(e))
        return evidence_id

    def _copy_metric(self, report_id: str, metric_id: str) -> str | None:
        rec = self.report(report_id)
        m = next((x for x in (rec.body["metrics"] if rec else []) if x["metric_id"] == metric_id), None)
        if m is None or self._copy_evidence(report_id, m["evidence_id"]) is None:
            return None
        self.metrics.setdefault(metric_id, dict(m))
        return metric_id

    def evidence_id(self, h: Handle) -> str | None:
        t = self.t
        if h.kind == "evidence" and h.report_id:
            return self._copy_evidence(h.report_id, h.ref_id)
        if h.kind == "news":
            if h.ref_id not in self._made:
                item = t.store.news_item(h.ref_id)
                if item is None:
                    return None
                e = rp.evidence_from_news(item, evidence_id=new_id("evd", self.now), registries=t.registries, text=None)
                self.evidence[e["evidence_id"]] = e
                self._made[h.ref_id] = e["evidence_id"]
            return self._made[h.ref_id]
        if h.kind == "record":
            if self.stage == "blind" and not h.ref_id.startswith("lsn_"):
                return None
            if h.ref_id not in self._made:
                rec = t.store.record(h.ref_id)
                if rec is None:
                    return None
                e = rp.evidence_from_record(rec, evidence_id=new_id("evd", self.now))
                self.evidence[e["evidence_id"]] = e
                self._made[h.ref_id] = e["evidence_id"]
            return self._made[h.ref_id]
        return None

    def metric_id(self, h: Handle) -> str | None:
        t = self.t
        if h.kind == "metric" and h.report_id:
            return self._copy_metric(h.report_id, h.ref_id)
        if h.kind == "observation":
            if h.ref_id not in self._made:
                o = self.observations().get(h.ref_id)
                if o is None:
                    return None
                key = f"fetch:{o.source_id}:{o.fetch_id}"
                if key not in self._made:
                    e = rp.evidence_from_observation(o, evidence_id=new_id("evd", self.now), registries=t.registries)
                    self.evidence[e["evidence_id"]] = e
                    self._made[key] = e["evidence_id"]
                q = rp.price_quote(o, at=t.state.cutoff.as_of, calendar=t.calendar, rules=t.rules,
                                   registries=t.registries)
                m = rp.metric_from_observation(o, q, metric_id=new_id("met", self.now),
                                               evidence_id=self._made[key], registries=t.registries)
                self.metrics[m["metric_id"]] = m
                self._made[h.ref_id] = m["metric_id"]
            return self._made[h.ref_id]
        return None

    # --- findings
    def findings(self, items: Sequence[Mapping[str, Any]]) -> list[dict]:
        kept = [f for f in items if f["type"] != "forecast"]
        for i, f in enumerate(items):
            if f["type"] == "forecast":
                self.warnings.append(self.t._warn("UNKNOWN_VALUE", "Phase 1 records no third-party forecasts; a "
                                                  "forecast finding was dropped (use type analysis).",
                                                  f"findings[{i}].type"))
        self.own = {f["ref"]: new_id("fnd", self.now) for f in kept}
        out = []
        for i, f in enumerate(kept):
            fid = self.own[f["ref"]]
            ev: list[str] = []
            mets: list[str] = []
            derived: list[str] = []
            ext: dict[str, Any] = {}
            for ref in f["evidence_refs"]:
                h = self.table.get(ref)
                eid = self.evidence_id(h) if h and h.kind in ("news", "evidence", "record") else None
                if eid is None:
                    self.unknown(ref, f"findings[{i}].evidence_refs", self._why(ref, h))
                elif eid not in ev:
                    ev.append(eid)
            for ref in f["metric_refs"]:
                h = self.table.get(ref)
                mid = self.metric_id(h) if h and h.kind in ("metric", "observation") else None
                if mid is None:
                    self.unknown(ref, f"findings[{i}].metric_refs")
                elif mid not in mets:
                    mets.append(mid)
            for ref in f["derived_from"]:
                if ref.startswith("f"):
                    if ref in self.own and self.own[ref] != fid:
                        derived.append(self.own[ref])
                    else:
                        self.unknown(ref, f"findings[{i}].derived_from")
                    continue
                h = self.table.get(ref)
                if h is None or h.kind != "finding" or not h.report_id:
                    self.unknown(ref, f"findings[{i}].derived_from")
                    continue
                carried = self._carry(h, ev, mets, ext)
                if carried is None:
                    self.unknown(ref, f"findings[{i}].derived_from", self._why(ref, h))
                elif carried:
                    derived.append(h.ref_id)
            if f.get("supersedes"):
                self.unknown(f["supersedes"], f"findings[{i}].supersedes",
                             "The predictor has no earlier findings to supersede in Phase 1; dropped.")
            occurred = _model_time(f.get("occurred_at"))
            if occurred and f["type"] != "scheduled" and occurred > self.t.state.cutoff.as_of:
                self.warnings.append(self.t._warn("UNKNOWN_VALUE", "occurred_at was after the cutoff; set to null.",
                                                  f"findings[{i}].occurred_at"))
                occurred = None
            impact = f.get("impact")
            out.append({
                "finding_id": fid, "type": f["type"], "category": f["category"],
                "also_categories": list(f["also_categories"]),
                "title": self.text(f["title"], 160, f"findings[{i}].title"),
                "statement": self.text(f["statement"], 700, f"findings[{i}].statement"),
                "occurred_at": occurred, "published_at": None, "available_at": self.t.state.cutoff.as_of,
                "valid_until": _model_time(f.get("valid_until")),
                "entities": [{"name": self.text(e["name"], 120, f"findings[{i}].entities"), "kind": e["kind"],
                              "ref": None} for e in f["entities"]],
                "impact": None if impact is None else dict(impact) | {
                    "rationale": self.text(impact["rationale"], 400, f"findings[{i}].impact.rationale")},
                "confidence": None if f["confidence"] is None else {
                    "level": f["confidence"]["level"],
                    "basis": self.text(f["confidence"]["basis"], 300, f"findings[{i}].confidence.basis")},
                "importance": f["importance"], "novelty": None, "assigned_by": "model", "evidence_ids": ev,
                "metric_ids": mets, "derived_from": derived, "supersedes": None, "supersede_reason": None,
                "forecast": None, "scenario_tags": list(f["scenario_tags"]), "extensions": ext,
            })
        return out

    def _why(self, ref: str, h: Handle | None) -> str | None:
        """The reason a reference was dropped, when it is the blind rule (a past call cited in a blind view)."""
        if h is not None and self.stage == "blind" and self._is_past_call(h):
            return (f"A blind view rests on today's prices, news and lessons only; the reference {ref} to a past call "
                    "was dropped.")
        return None

    def _is_past_call(self, h: Handle) -> bool:
        """Does this handle stand for (or rest on) one of our own past calls rather than a lesson?"""
        if h.kind == "record":
            return not h.ref_id.startswith("lsn_")
        rec = self.report(h.report_id) if h.report_id else None
        if rec is None:
            return False
        ev = {e["evidence_id"]: e for e in rec.body["evidence"]}

        def past(eid: str) -> bool:
            e = ev.get(eid)
            return bool(e and e["kind"] == "memory_record" and not str(e.get("document_ref") or "").startswith("lsn_"))
        if h.kind == "evidence":
            return past(h.ref_id)
        if h.kind == "finding":
            f = next((x for x in rec.body["findings"] if x["finding_id"] == h.ref_id), None)
            return bool(f and any(past(e) for e in f["evidence_ids"]))
        return False

    def _carry(self, h: Handle, ev: list[str], mets: list[str], ext: dict) -> bool | None:
        """Carry a child finding's evidence, metrics and extensions forward. True: derived_from may name it (its
        Report is a child); False: carried but not named (a Report from another run is not a child); None: refused."""
        rec = self.report(h.report_id or "")
        f = next((x for x in (rec.body["findings"] if rec else []) if x["finding_id"] == h.ref_id), None)
        if f is None:
            return None
        for eid in f["evidence_ids"]:
            if self._copy_evidence(rec.record_id, eid) is None:
                return None
        for mid in f["metric_ids"]:
            if self._copy_metric(rec.record_id, mid) is None:
                return None
        ev += [e for e in f["evidence_ids"] if e not in ev]
        mets += [m for m in f["metric_ids"] if m not in mets]
        ext.update(f.get("extensions") or {})
        return self.is_child(rec)

    def own_refs(self, refs: Sequence[str], field: str) -> list[str]:
        out = []
        for r in refs:
            if r in self.own:
                out.append(self.own[r])
            else:
                self.unknown(r, field)
        return list(dict.fromkeys(out))

    def children(self) -> list[dict]:
        """child_ref for every Report this run asked for (its own child runs), in the order read, pinned by hash."""
        st = self.t.state
        out: list[dict] = []
        for rid in dict.fromkeys([i for i in st.read_ids if i.startswith("rpt_")] + [s["report_id"] for s in st.seen]):
            rec = self.report(rid)
            if not self.is_child(rec):
                continue
            b = rec.body
            out.append({"report_id": rid, "producer": b["producer"]["name"], "kind": b["producer"]["kind"],
                        "status": b["status"], "content_hash": rp.body_hash(rec),
                        "summary": rp.cut(b["summary"], 400) or ""})
        return out[:30]
