"""Scoreboard v1 (PHASE1 Scoreboard v1): counts, rates beside baselines, 'too few to judge', recomputed from records
readable at the cutoff, and record()/rate() equal to tests/contract/reference.py."""

from __future__ import annotations

from datetime import date, timedelta
from itertools import product

import pytest

from goldpaper.config import RULES
from goldpaper.decision.scoreboard import CallLine, compute, rate, record
from goldpaper.types import Cutoff

from kfixtures import shift

RUN = "run_01M5Z80K90E4M2JBPP4EF0ZKYE"
FIRST_MONDAY = date(2026, 10, 26)      # session index 252: the start of a 12-session block (reference.session_index)


def as_of_in_block(k: int) -> str:
    """A cutoff (18:00 PKT) in the k-th 12-session block from 26 Oct 2026: blocks are two weeks long."""
    return f"{FIRST_MONDAY + timedelta(days=14 * k + 1)}T13:00:00Z"


def cutoff(as_of: str) -> Cutoff:
    return Cutoff(run_id=RUN, root_run_id=RUN, mode="live", as_of=as_of)


def call(desk, kind: str, as_of: str, **kw) -> dict:
    return desk.call(kind, as_of=as_of, written_at=shift(as_of, minutes=8), **kw)    # written at 18:08 PKT


# ------------------------------------------------------------------ rate and record against the reference

def test_rate_matches_the_reference(reference):
    for n in range(1, 31):
        for hits in range(n + 1):
            assert rate(hits, n) == reference.rate(hits, n)
    with pytest.raises(ValueError):
        rate(0, 0)


def test_record_matches_the_reference(reference):
    def o(i, stored_at, mode="live", root=None, result="came_true", target_as_of="2026-10-27T13:00:00Z", **kw):
        return {"outcome_id": f"out_{i:026d}", "target_as_of": target_as_of, "result": result, "stored_at": stored_at,
                "run": {"run_id": None, "root_run_id": root, "mode": mode}, **kw}
    outs = [o(1, "2026-11-12T00:00:00Z"),
            o(2, "2026-11-20T00:00:00Z", result="false", target_as_of="2026-11-03T13:00:00Z"),
            o(3, "2026-11-12T00:00:00Z", mode="replay", root=RUN),
            o(4, "2026-11-12T00:00:00Z", mode="replay", root="run_01M5Z80K90E4M2JBPP4EF0ZKZZ"),
            o(5, "2026-11-30T00:00:00Z", mode="backfill", available_at="2026-11-10T00:00:00Z",
              target_as_of="2026-12-01T13:00:00Z"),
            o(6, "2026-11-14T00:00:00Z", mode="test", root=RUN, result="false")]
    for mode, as_of in product(("live", "replay", "backfill", "test"),
                               ("2026-11-11T00:00:00Z", "2026-11-13T00:00:00Z", "2026-12-31T00:00:00Z")):
        run = {"run_id": RUN, "root_run_id": RUN, "mode": mode, "as_of": as_of}
        assert record(outs, run) == reference.record(outs, run), (mode, as_of)


# ------------------------------------------------------------------ compute

@pytest.fixture
def book(desk):
    """Eight calls on eight days: 3 scored BUYs (2 came true), 1 not filled, 1 unresolved, 2 AVOIDs (1 came true; one
    baseline not yet available) and one still open."""
    days = [shift(as_of_in_block(0), days=d) for d in (0, 1, 2, 3, 6, 7, 8, 9)]
    b = [call(desk, "BUY", days[i], baseline=bl) for i, bl in enumerate((0.35, 0.40, 0.45, 0.30, 0.30))]
    a = [call(desk, "AVOID", days[5], baseline=0.59), call(desk, "AVOID", days[6], fallback_baseline=True)]
    call(desk, "BUY", days[7])
    for p, result in zip(b + a, ("came_true", "came_true", "false", "not_filled", "unresolved", "came_true", "false")):
        desk.settle(p, result)
    return days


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


def test_compute_reads_only_what_was_readable_at_the_cutoff(desk, book):
    t = shift(book[1], days=15)            # the first two outcomes are stored by then; later ones are not
    before = compute(desk.store, cutoff(t), RULES)
    assert (before.calls_made, before.calls_resolved, before.buy.came_true) == (8, 2, 2)
    desk.settle(call(desk, "BUY", shift(t, days=1)), "false", days=1)
    assert compute(desk.store, cutoff(t), RULES) == before          # a score as of T never changes
    early = compute(desk.store, cutoff(book[3]), RULES)
    assert (early.calls_made, early.calls_resolved) == (3, 0)       # the 4th call is stored 8 min after that cutoff


def test_own_root_reads_its_call_before_it_is_stored(desk):
    p = call(desk, "BUY", as_of_in_block(0))
    root = p["run"]["root_run_id"]
    assert compute(desk.store, Cutoff(run_id=root, root_run_id=root, mode="live", as_of=p["as_of"]),
                   RULES).calls_made == 1
    assert compute(desk.store, cutoff(p["as_of"]), RULES).calls_made == 0


def test_baseline_not_yet_available(desk):
    desk.settle(call(desk, "BUY", as_of_in_block(0), baseline=0.42, fallback_baseline=True), "came_true",
                baseline=0.42)               # even an outcome that copied the fallback
    board = compute(desk.store, cutoff("2027-01-01T00:00:00Z"), RULES)
    assert board.buy.baseline is None and board.buy.rate == "1.0000"
    assert "BUY came true 1 of 1 (100%; baseline not yet available) – too few to judge" in board.lines


@pytest.mark.parametrize("blocks,too_few", [(9, True), (10, False)])
def test_too_few_to_judge_counts_independent_blocks(desk, blocks, too_few):
    for k in range(blocks):
        desk.settle(call(desk, "BUY" if k < 5 else "AVOID", as_of_in_block(k)), "came_true" if k % 2 else "false")
    board = compute(desk.store, cutoff("2028-01-01T00:00:00Z"), RULES)
    assert board.buy.n + board.avoid.n == blocks and board.too_few_to_judge is too_few
    assert all("too few to judge" in line for line in board.lines[1:3])     # never 10 per kind here
    assert any(line.startswith("Too few to judge") for line in board.lines) is too_few


def test_overlapping_results_are_one_independent_window(desk):
    for d in range(11):                            # eleven calls inside one 12-session block
        desk.settle(call(desk, "BUY", shift(as_of_in_block(0), days=d)), "came_true")
    board = compute(desk.store, cutoff("2027-06-01T00:00:00Z"), RULES)
    assert board.buy.n == 11 and board.buy.n_ind <= 2 and board.too_few_to_judge


def test_view_outcomes_duplicates_and_void(desk):
    p = call(desk, "BUY", as_of_in_block(0))
    desk.settle(p, "came_true")
    desk.settle(p, "false", days=16)                           # a second outcome for the same call: ignored
    desk.settle(p, "false", component="view_dir3")             # not a call outcome
    desk.settle(call(desk, "AVOID", as_of_in_block(1)), "void")
    board = compute(desk.store, cutoff("2027-06-01T00:00:00Z"), RULES)
    assert (board.calls_made, board.calls_resolved, board.buy.n, board.buy.came_true) == (2, 2, 1, 1)
    assert board.avoid.n == 0 and "AVOID: no results yet" in board.lines


def test_empty_store(desk):
    board = compute(desk.store, cutoff("2026-10-27T13:00:00Z"), RULES)
    assert (board.calls_made, board.calls_resolved, board.too_few_to_judge) == (0, 0, True)
    assert board.buy == CallLine(kind="BUY", n=0, n_ind=0, came_true=0, rate=None, baseline=None)
    assert board.lines[:3] == ("Calls made 0, resolved 0.", "BUY: no results yet", "AVOID: no results yet")


def test_scoreboard_over_the_checks_engine(desk):
    """The engine resolves calls; the scoreboard recomputes from the records."""
    buy = desk.call("BUY")
    avoid = call(desk, "AVOID", "2026-10-28T13:00:00Z", baseline=0.59)
    desk.tt("2026-10-27T13:15:00Z", sell="422300.0000", buy="421100.0000")
    desk.tt("2026-10-28T13:15:00Z", sell="422300.0000", buy="421100.0000")
    desk.tt("2026-10-30T09:00:00Z", sell="429400.0000", buy="428200.0000")
    desk.tt("2026-11-12T15:45:00Z", sell="422200.0000", buy="421000.0000")
    desk.resolve("2026-10-30T10:00:00Z")
    mid = compute(desk.store, cutoff("2026-10-30T10:00:00Z"), RULES)
    assert (mid.calls_made, mid.calls_resolved, mid.buy.came_true, mid.avoid.n) == (2, 1, 1, 0)
    desk.resolve("2026-11-12T19:00:00Z")
    end = compute(desk.store, cutoff("2026-11-12T19:00:00Z"), RULES)
    assert (end.calls_resolved, end.avoid.came_true, end.avoid.baseline) == (2, 1, "0.5900")
    assert {o["target_id"] for o in desk.outcomes()} == {buy["prediction_id"], avoid["prediction_id"]}
