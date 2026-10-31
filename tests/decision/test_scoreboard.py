"""Scoreboard v1 (PHASE1 Scoreboard v1): counts, rates beside baselines, 'too few to judge', recomputed from records
readable at the cutoff, and record()/rate() equal to tests/contract/reference.py."""

from __future__ import annotations

from datetime import date, timedelta
from itertools import product

import pytest

from goldpaper.config import RULES
from goldpaper.ids import new_id
from goldpaper.learning.scoreboard import CallLine, compute, rate, record
from goldpaper.timeutil import parse_utc
from goldpaper.types import Cutoff, Outcome, RunRef, to_dict

RUN = "run_01M5Z80K90E4M2JBPP4EF0ZKYE"
FIRST_MONDAY = date(2026, 10, 26)      # session index 252: the start of a 12-session block (reference.session_index)


def as_of_in_block(k: int) -> str:
    """A cutoff (18:00 PKT) in the k-th 12-session block from 26 Oct 2026: blocks are two weeks long."""
    return f"{FIRST_MONDAY + timedelta(days=14 * k + 1)}T13:00:00Z"


def plus_days(at: str, days: int) -> str:
    return (parse_utc(at) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def cutoff(as_of: str, *, mode: str = "live", root: str = RUN) -> Cutoff:
    return Cutoff(run_id=root, root_run_id=root, mode=mode, as_of=as_of)  # type: ignore[arg-type]


def call(desk, bodies, kind: str, as_of: str, *, baseline: float | None = 0.35) -> dict:
    written = (parse_utc(as_of) + timedelta(minutes=8)).strftime("%Y-%m-%dT%H:%M:%SZ")   # written at 18:08 PKT
    p = bodies["prediction"](kind, as_of=as_of, written_at=written, baseline=baseline)
    return dict(desk.add("prediction", p["prediction_id"], p, stored_at=p["written_at"]).body)


def settle(desk, p: dict, result: str, *, days: int = 15, component: str = "call", baseline="call") -> dict:
    """Store an outcome for a call `days` after its cutoff (as the checks engine writes it)."""
    at = plus_days(p["as_of"], days)
    out = Outcome(outcome_id=new_id("out", parse_utc(at)), target_id=p["prediction_id"], target_as_of=p["as_of"],
                  component=component, rule="res.call.buy.v1", resolves_at=at, resolved_at=at,  # type: ignore[arg-type]
                  result=result, realized_value=None,  # type: ignore[arg-type]
                  baseline=p["baseline"] if baseline == "call" else baseline,
                  run=RunRef(run_id=None, root_run_id=None, mode="live"))
    body = to_dict(out) | {"stored_at": None, "prev_hash": None, "hash": None}
    return dict(desk.add("outcome", out.outcome_id, body, stored_at=at).body)


# ------------------------------------------------------------------ rate and record against the reference

def test_rate_matches_the_reference(reference):
    for n in range(1, 31):
        for hits in range(n + 1):
            assert rate(hits, n) == reference.rate(hits, n)
    assert rate(2, 3) == "0.6667" and rate(1, 8) == "0.1250"


def test_rate_needs_at_least_one_result():
    with pytest.raises(ValueError):
        rate(0, 0)


def _outcome(oid: int, *, stored_at: str, mode: str = "live", root: str | None = None, result: str = "came_true",
             target_as_of: str = "2026-10-27T13:00:00Z", available_at: str | None = None) -> dict:
    o = {"outcome_id": f"out_{oid:026d}", "target_as_of": target_as_of, "result": result, "stored_at": stored_at,
         "run": {"run_id": None, "root_run_id": root, "mode": mode}}
    if available_at:
        o["available_at"] = available_at
    return o


def test_record_matches_the_reference(reference):
    outs = [
        _outcome(1, stored_at="2026-11-12T00:00:00Z"),
        _outcome(2, stored_at="2026-11-20T00:00:00Z", result="false", target_as_of="2026-11-03T13:00:00Z"),
        _outcome(3, stored_at="2026-11-12T00:00:00Z", mode="replay", root=RUN),
        _outcome(4, stored_at="2026-11-12T00:00:00Z", mode="replay", root="run_01M5Z80K90E4M2JBPP4EF0ZKZZ"),
        _outcome(5, stored_at="2026-11-30T00:00:00Z", mode="backfill", available_at="2026-11-10T00:00:00Z",
                 target_as_of="2026-12-01T13:00:00Z"),
        _outcome(6, stored_at="2026-11-14T00:00:00Z", mode="test", root=RUN, result="false"),
    ]
    for mode, as_of in product(("live", "replay", "backfill", "test"),
                               ("2026-11-11T00:00:00Z", "2026-11-13T00:00:00Z", "2026-12-31T00:00:00Z")):
        run = {"run_id": RUN, "root_run_id": RUN, "mode": mode, "as_of": as_of}
        assert record(outs, run) == reference.record(outs, run), (mode, as_of)
    assert record([], {"run_id": RUN, "root_run_id": RUN, "mode": "live", "as_of": "2026-11-11T00:00:00Z"})["raw"] is None


# ------------------------------------------------------------------ compute

@pytest.fixture
def book(desk, bodies):
    """Eight calls on eight different days: 3 scored BUYs (2 came true), 1 not filled, 1 unresolved, 2 AVOIDs
    (1 came true) and one still open."""
    days = [as_of_in_block(0)] + [plus_days(as_of_in_block(0), d) for d in (1, 2, 3, 6, 7, 8, 9)]
    b = [call(desk, bodies, "BUY", days[i], baseline=bl) for i, bl in enumerate((0.35, 0.40, 0.45, 0.30, 0.30))]
    a = [call(desk, bodies, "AVOID", days[5], baseline=0.59), call(desk, bodies, "AVOID", days[6], baseline=None)]
    open_call = call(desk, bodies, "BUY", days[7])
    for p, result in zip(b + a, ("came_true", "came_true", "false", "not_filled", "unresolved", "came_true", "false")):
        settle(desk, p, result)
    return {"buys": b, "avoids": a, "open": open_call, "days": days}


def test_compute_counts_and_rates(desk, book):
    board = compute(desk.store, cutoff("2027-01-01T00:00:00Z"), RULES)
    assert (board.calls_made, board.calls_resolved) == (8, 7)
    assert board.buy == CallLine(kind="BUY", n=3, n_ind=1, came_true=2, rate="0.6667", baseline="0.4000",
                                 not_filled=1, unresolved=1)
    assert board.avoid == CallLine(kind="AVOID", n=2, n_ind=1, came_true=1, rate="0.5000", baseline="0.5900")
    assert board.too_few_to_judge and board.as_of == "2027-01-01T00:00:00Z"
    assert board.lines == (
        "Calls made 8, resolved 7.",
        "BUY came true 2 of 3 (67%; baseline 40%); 1 not filled; 1 unresolved – too few to judge",
        "AVOID came true 1 of 2 (50%; baseline 59%) – too few to judge",
        "Too few to judge: 1 independent 12-trading-day result so far, 10 needed. "
        "Phase 1 tests the machinery, not skill.",
    )


def test_compute_reads_only_what_was_readable_at_the_cutoff(desk, bodies, book):
    t = plus_days(book["days"][1], 15)            # the first two outcomes are stored by then; later ones are not
    before = compute(desk.store, cutoff(t), RULES)
    assert (before.calls_made, before.calls_resolved) == (8, 2) and before.buy.came_true == 2
    # A score as of T never changes when later records are added.
    late = call(desk, bodies, "BUY", plus_days(t, 1))
    settle(desk, late, "false", days=1)
    assert compute(desk.store, cutoff(t), RULES) == before
    early = compute(desk.store, cutoff(book["days"][3]), RULES)
    assert (early.calls_made, early.calls_resolved) == (3, 0)   # the 4th call is stored 8 min after that cutoff


def test_compute_own_root_reads_its_call_before_it_is_stored(desk, bodies):
    p = call(desk, bodies, "BUY", as_of_in_block(0))
    run_id = p["run"]["root_run_id"]
    at_cutoff = Cutoff(run_id=run_id, root_run_id=run_id, mode="live", as_of=p["as_of"])
    assert compute(desk.store, at_cutoff, RULES).calls_made == 1       # stored at 18:08, as_of 18:00, same root
    assert compute(desk.store, cutoff(p["as_of"]), RULES).calls_made == 0


def test_baseline_not_yet_available(desk, bodies):
    p = call(desk, bodies, "BUY", as_of_in_block(0), baseline=None)
    settle(desk, p, "came_true")
    board = compute(desk.store, cutoff("2027-01-01T00:00:00Z"), RULES)
    assert board.buy.baseline is None and board.buy.rate == "1.0000"
    assert "BUY came true 1 of 1 (100%; baseline not yet available) – too few to judge" in board.lines


@pytest.mark.parametrize("blocks,too_few", [(9, True), (10, False)])
def test_too_few_to_judge_counts_independent_blocks(desk, bodies, blocks, too_few):
    for k in range(blocks):
        settle(desk, call(desk, bodies, "BUY", as_of_in_block(k)), "came_true" if k % 2 else "false")
    board = compute(desk.store, cutoff("2028-01-01T00:00:00Z"), RULES)
    assert board.buy.n == blocks and board.buy.n_ind == blocks and board.too_few_to_judge is too_few
    assert ("too few to judge" in board.lines[1]) is too_few
    assert any(line.startswith("Too few to judge") for line in board.lines) is too_few


def test_overlapping_results_are_one_independent_window(desk, bodies):
    for d in range(11):                            # eleven calls inside one 12-session block
        settle(desk, call(desk, bodies, "BUY", plus_days(as_of_in_block(0), d)), "came_true")
    board = compute(desk.store, cutoff("2027-06-01T00:00:00Z"), RULES)
    assert board.buy.n == 11 and board.buy.n_ind <= 2 and board.too_few_to_judge


def test_mixed_kinds_reach_ten_together(desk, bodies):
    for k in range(10):
        settle(desk, call(desk, bodies, "BUY" if k < 5 else "AVOID", as_of_in_block(k)), "false")
    board = compute(desk.store, cutoff("2028-01-01T00:00:00Z"), RULES)
    assert not board.too_few_to_judge                          # 10 blocks overall...
    assert all("too few to judge" in line for line in board.lines[1:3])   # ...but 5 per kind


def test_view_outcomes_duplicates_and_void(desk, bodies):
    p = call(desk, bodies, "BUY", as_of_in_block(0))
    settle(desk, p, "came_true")
    settle(desk, p, "false", days=16)                          # a second outcome for the same call: ignored
    settle(desk, p, "false", component="view_dir3")             # not a call outcome
    v = call(desk, bodies, "AVOID", as_of_in_block(1))
    settle(desk, v, "void")
    board = compute(desk.store, cutoff("2027-06-01T00:00:00Z"), RULES)
    assert (board.calls_made, board.calls_resolved) == (2, 2)
    assert (board.buy.n, board.buy.came_true) == (1, 1)
    assert board.avoid.n == 0 and "AVOID: no results yet" in board.lines


def test_outcomes_without_a_component_are_calls(desk, bodies):
    """contracts/examples outcomes (p4-similar-calls) carry no component: they are call outcomes on prd_ ids."""
    p = call(desk, bodies, "BUY", as_of_in_block(0))
    body = {"outcome_id": new_id("out"), "target_id": p["prediction_id"], "target_as_of": p["as_of"],
            "resolved_at": "2026-11-12T00:00:00Z", "result": "came_true", "realized_value": "429400.0000",
            "baseline": 0.35, "scenario_tags": [], "notes": None,
            "run": {"run_id": None, "root_run_id": None, "mode": "live"}, "stored_at": None}
    desk.add("outcome", body["outcome_id"], body, stored_at="2026-11-12T00:00:00Z")
    assert compute(desk.store, cutoff("2027-01-01T00:00:00Z"), RULES).buy.came_true == 1


def test_empty_store(desk):
    board = compute(desk.store, cutoff("2026-10-27T13:00:00Z"), RULES)
    assert (board.calls_made, board.calls_resolved, board.too_few_to_judge) == (0, 0, True)
    assert board.buy == CallLine(kind="BUY", n=0, n_ind=0, came_true=0, rate=None, baseline=None)
    assert board.lines[:3] == ("Calls made 0, resolved 0.", "BUY: no results yet", "AVOID: no results yet")


def test_scoreboard_over_the_checks_engine(desk):
    """End to end inside this area: the engine resolves calls, the scoreboard recomputes from the records."""
    buy = desk.call("BUY")
    avoid = desk.call("AVOID", baseline=0.59)
    desk.tt("2026-10-27T13:15:00Z", sell="422300.0000", buy="421100.0000")
    desk.tt("2026-10-30T09:00:00Z", sell="429400.0000", buy="428200.0000")
    desk.tt("2026-11-11T15:45:00Z", sell="422200.0000", buy="421000.0000")
    desk.resolve("2026-10-30T10:00:00Z")
    mid = compute(desk.store, cutoff("2026-10-30T10:00:00Z"), RULES)
    assert (mid.calls_made, mid.calls_resolved, mid.buy.came_true, mid.avoid.n) == (2, 1, 1, 0)
    desk.resolve(desk.DEADLINE)
    end = compute(desk.store, cutoff(desk.DEADLINE), RULES)
    assert (end.calls_resolved, end.avoid.came_true, end.avoid.baseline) == (2, 1, "0.5900")
    assert {o["target_id"] for o in desk.outcomes()} == {buy["prediction_id"], avoid["prediction_id"]}


def test_a_fallback_baseline_shows_as_not_yet_available(desk, bodies):
    """A call written before 20 trading days were stored carries prediction@1's required number as a fixed fallback,
    marked 'baseline=not_yet_available' in its note; the scoreboard never shows it as a baseline (integrator)."""
    as_of = as_of_in_block(0)
    written = plus_days(as_of, 0)
    p = bodies["prediction"]("BUY", as_of=as_of, written_at=written, baseline=0.42)
    p["note"] = "Deadline: end of 12 Nov 2026. Baseline not yet available (baseline=not_yet_available)."
    p = dict(desk.add("prediction", p["prediction_id"], p, stored_at=written).body)
    settle(desk, p, "came_true", baseline=0.42)                    # even an outcome that copied the fallback
    board = compute(desk.store, cutoff(plus_days(as_of, 30)), RULES)
    assert board.buy.baseline is None
    assert "baseline not yet available" in board.lines[1]
