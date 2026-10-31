"""Scoreboard v1 (PHASE1 Scoreboard v1, flow 14, Q15): recomputed from the stored records on every call.

- Calls made: predictions readable at the cutoff (the time gate); resolved: those with a readable 'call' outcome (the
  first one stored).
- Per kind (BUY, AVOID): n = came_true + false; not_filled and unresolved are counted on their own; void is resolved
  but not scored. The baseline is the mean of the scored calls' baselines, shown once one is available (a fallback
  stored while 'not yet available' never counts).
- "Too few to judge": fewer than rules.scoreboard_min_independent independent 12-session blocks (n_ind).
record() and rate() are the twins of reference.record and reference.rate.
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
    """One call kind: n scored, n_ind, came_true, rate (None below 1), baseline (None while not yet available)."""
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
    """Plain-English lines for the messages."""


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


def _percent(r: str) -> str:
    return f"{(Decimal(r) * 100).quantize(Decimal(1))}%"


def _line(kind: str, outcomes: Sequence[Mapping[str, Any]], preds: Mapping[str, Mapping[str, Any]],
          run: Mapping[str, Any]) -> CallLine:
    scored = [o for o in outcomes if o["result"] in SCORED_RESULTS]
    counts = record(scored, run)
    bases = [Decimal(str(o["baseline"])) for o in scored if stored_baseline(preds[o["target_id"]]) is not None
             and o["baseline"] is not None]
    return CallLine(kind=kind, n=counts["n"], n_ind=counts["n_ind"], came_true=counts["hits"], rate=counts["raw"],
                    baseline=q4(sum(bases, Decimal(0)) / len(bases)) if bases else None,
                    not_filled=sum(o["result"] == "not_filled" for o in outcomes),
                    unresolved=sum(o["result"] == "unresolved" for o in outcomes))


def _text(line: CallLine, min_ind: int) -> str:
    if line.n == 0:
        text = f"{line.kind}: no results yet"
    else:
        base = f"baseline {_percent(line.baseline)}" if line.baseline is not None else "baseline not yet available"
        text = f"{line.kind} came true {line.came_true} of {line.n} ({_percent(line.rate or '0')}; {base})"
    text += "".join(f"; {n} {what}" for n, what in ((line.not_filled, "not filled"), (line.unresolved, "unresolved"))
                    if n)
    return text + (" – too few to judge" if line.n and line.n_ind < min_ind else "")


def compute(store: Any, cutoff: Cutoff, rules: Rules) -> Scoreboard:
    """The scoreboard as of the cutoff from the prediction and outcome records readable at it.
    store: data.db.SqliteStoreReader."""
    run = cutoff.gate_run()
    preds = {r.record_id: r.body for r in store.records("prediction") if readable(gate_view("prediction", r.body), run)}
    calls: dict[str, Mapping[str, Any]] = {}
    for r in store.records("outcome", where={"component": "call"}):      # seq order: the first outcome wins
        if r.body["target_id"] in preds and readable(gate_view("outcome", r.body), run):
            calls.setdefault(r.body["target_id"], r.body)
    min_ind = rules.scoreboard_min_independent
    lines = {k: _line(k, [o for t, o in calls.items() if preds[t]["call"] == k], preds, run) for k in CALL_KINDS}
    n_ind = count_independent([o["target_as_of"] for o in calls.values() if o["result"] in SCORED_RESULTS])
    text = [f"Calls made {len(preds)}, resolved {len(calls)}.", _text(lines["BUY"], min_ind),
            _text(lines["AVOID"], min_ind)]
    if n_ind < min_ind:
        text.append(f"Too few to judge: {n_ind} independent 12-trading-day result{'s' if n_ind != 1 else ''} so far, "
                    f"{min_ind} needed. Phase 1 tests the machinery, not skill.")
    return Scoreboard(as_of=cutoff.as_of, calls_made=len(preds), calls_resolved=len(calls), buy=lines["BUY"],
                      avoid=lines["AVOID"], too_few_to_judge=n_ind < min_ind, lines=tuple(text))
