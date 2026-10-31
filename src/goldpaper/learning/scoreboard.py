"""Scoreboard v1. Owner: builder 'decision'.

PHASE1 Scoreboard v1 bullets and flow step 14:
- recomputed by code after each outcome: calls made and resolved, and BUY and AVOID came-true rates beside their
  baselines once available;
- shown in the daily message;
- with fewer than 10 non-overlapping 12-trading-day results it says "too few to judge"; Phase 1 tests the machinery,
  not skill (Q15);
- the blind vs final comparison comes with the Phase 2 scoreboard; both views are stored and resolved from day 1.
Counts use n_ind (goldpaper.timeutil.count_independent, = reference.count_independent) and the one record() function
(reference.record: counts of outcomes readable at the cutoff, so a score as of T never changes when later outcomes are
added). Rates are 4-decimal strings (reference.rate). Only 'final' views and calls count; not_filled is excluded from
hit rates and reported on its own (DESIGN §4).

How compute() counts (all recomputed from the stored records on every call, nothing cached):
- calls made: prediction records readable at the cutoff (the time gate, reference.readable); calls resolved: those with
  a readable 'call' outcome (the first one stored, should a target ever have two);
- per kind (BUY, AVOID): n = came_true + false results only. not_filled and unresolved are counted on their own and
  never enter the rate; a void call is resolved but not scored;
- baseline: the mean of the scored calls' no-skill baselines (fixed in each call when written), shown only once at
  least one call carries one (baselines are 'not yet available' until 20 trading days are stored; the fixed fallback
  a call stores meanwhile, marked 'baseline=not_yet_available' in its note, never counts);
- "too few to judge": fewer than rules.scoreboard_min_independent (10) independent 12-session blocks among the scored
  results (n_ind), overall for the flag and per kind for each line.
The time gate is the one in goldpaper.knowledge.gate (gate_view and readable, the reference twins).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Mapping, Sequence

from goldpaper.config import Rules
from goldpaper.contracts import q4
from goldpaper.knowledge.gate import gate_view, readable
from goldpaper.knowledge.reports import stored_baseline
from goldpaper.timeutil import count_independent
from goldpaper.types import Cutoff

SCORED_RESULTS = ("came_true", "false")
CALL_KINDS = ("BUY", "AVOID")


@dataclass(frozen=True, slots=True)
class CallLine:
    """One call kind's line: n resolved, n_ind, came_true, rate (None below 1 resolved), baseline (mean of the calls'
    baselines, None when not yet available), not_filled count, unresolved count."""
    kind: str
    n: int
    n_ind: int
    came_true: int
    rate: str | None
    baseline: str | None
    not_filled: int = 0
    unresolved: int = 0


@dataclass(frozen=True, slots=True)
class Scoreboard:
    as_of: str
    calls_made: int
    calls_resolved: int
    buy: CallLine
    avoid: CallLine
    too_few_to_judge: bool
    lines: tuple[str, ...] = field(default_factory=tuple)
    """Plain-English lines for the daily message, e.g. 'BUY came true 3 of 5 (baseline 41%) – too few to judge'."""


# ------------------------------------------------------------------ the one record() function

def record(outcomes: Sequence[Mapping[str, Any]], run: Mapping[str, Any]) -> dict:
    """reference.record(): {n, n_ind, hits, raw, record_ids} of outcomes readable at the run's cutoff."""
    seen = [o for o in outcomes if readable(gate_view("outcome", o), run)]
    hits = sum(1 for o in seen if o["result"] == "came_true")
    return {"n": len(seen), "n_ind": count_independent([o["target_as_of"] for o in seen]), "hits": hits,
            "raw": rate(hits, len(seen)) if seen else None, "record_ids": sorted(o["outcome_id"] for o in seen)}


def rate(hits: int, n: int) -> str:
    """reference.rate(): a 4-decimal string, half-even."""
    if n < 1:
        raise ValueError("a rate needs at least one result")
    return q4(Decimal(hits) / Decimal(n))


# ------------------------------------------------------------------ the scoreboard

def _body(rec: Any) -> dict:
    """A stored record's body with stored_at filled from the row when the body lacks it."""
    body = dict(rec.body)
    if not body.get("stored_at"):
        body["stored_at"] = rec.stored_at
    return body


def _component(body: Mapping[str, Any]) -> str | None:
    """Outcome component; outcomes written before components existed (contracts/examples) are calls on prd_ ids."""
    return body.get("component") or ("call" if str(body.get("target_id", "")).startswith("prd_") else None)


def _mean(values: Sequence[Any]) -> str | None:
    vals = [Decimal(str(v)) for v in values if v is not None]
    return q4(sum(vals, Decimal(0)) / len(vals)) if vals else None


def _percent(r: str) -> str:
    return f"{(Decimal(r) * 100).quantize(Decimal(1))}%"


def _baseline(outcome: Mapping[str, Any], prediction: Mapping[str, Any]) -> Any:
    """The call's no-skill baseline, or None while it was 'not yet available' when the call was written: prediction@1
    needs a number there, so write_prediction stores a fixed fallback and marks the note (knowledge.reports
    .stored_baseline); a fallback is never shown as a baseline."""
    real = stored_baseline(prediction)
    if real is None:
        return None
    return outcome.get("baseline") if outcome.get("baseline") is not None else real


def _line(kind: str, outcomes: Sequence[Mapping[str, Any]], preds: Mapping[str, Mapping[str, Any]],
          run: Mapping[str, Any]) -> tuple[CallLine, list[str]]:
    scored = [o for o in outcomes if o["result"] in SCORED_RESULTS]
    counts = record(scored, run)
    baseline = _mean([_baseline(o, preds[o["target_id"]]) for o in scored])
    line = CallLine(kind=kind, n=counts["n"], n_ind=counts["n_ind"], came_true=counts["hits"], rate=counts["raw"],
                    baseline=baseline, not_filled=sum(1 for o in outcomes if o["result"] == "not_filled"),
                    unresolved=sum(1 for o in outcomes if o["result"] == "unresolved"))
    return line, [o["target_as_of"] for o in scored]


def _text(line: CallLine, min_ind: int) -> str:
    if line.n == 0:
        text = f"{line.kind}: no results yet"
    else:
        base = f"baseline {_percent(line.baseline)}" if line.baseline is not None else "baseline not yet available"
        text = f"{line.kind} came true {line.came_true} of {line.n} ({_percent(line.rate or '0')}; {base})"
    extras = [f"{line.not_filled} not filled" if line.not_filled else "",
              f"{line.unresolved} unresolved" if line.unresolved else ""]
    text += "".join(f"; {e}" for e in extras if e)
    if line.n and line.n_ind < min_ind:
        text += " – too few to judge"
    return text


def compute(store: Any, cutoff: Cutoff, rules: Rules) -> Scoreboard:
    """The scoreboard as of the cutoff, from prediction and outcome records readable at it (the time gate).
    store: goldpaper.data.db.SqliteStoreReader."""
    run = cutoff.gate_run()
    preds: dict[str, dict] = {}
    for rec in store.records("prediction"):
        body = _body(rec)
        if readable(gate_view("prediction", body), run):
            preds[body.get("prediction_id") or rec.record_id] = body
    calls: dict[str, dict] = {}
    for rec in store.records("outcome"):      # seq order: the first outcome of a target wins
        body = _body(rec)
        if _component(body) == "call" and body.get("target_id") in preds and body["target_id"] not in calls \
                and readable(gate_view("outcome", body), run):
            calls[body["target_id"]] = body
    min_ind = rules.scoreboard_min_independent
    lines, scored_times = {}, []
    for kind in CALL_KINDS:
        line, times = _line(kind, [o for t, o in calls.items() if preds[t].get("call") == kind], preds, run)
        lines[kind] = line
        scored_times += times
    n_ind = count_independent(scored_times)
    too_few = n_ind < min_ind
    text = [f"Calls made {len(preds)}, resolved {len(calls)}.", _text(lines["BUY"], min_ind),
            _text(lines["AVOID"], min_ind)]
    if too_few:
        text.append(f"Too few to judge: {n_ind} independent 12-trading-day result{'s' if n_ind != 1 else ''} so far, "
                    f"{min_ind} needed. Phase 1 tests the machinery, not skill.")
    return Scoreboard(as_of=cutoff.as_of, calls_made=len(preds), calls_resolved=len(calls), buy=lines["BUY"],
                      avoid=lines["AVOID"], too_few_to_judge=too_few, lines=tuple(text))
