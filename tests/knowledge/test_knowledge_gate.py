"""The time gate and the blind lock equal tests/contract/reference.py's rules (SCHEMA §16.2, §16.3; research 10 §10
tests 1–5). The synthetic cases mirror tests/contract/check_contracts.py; the property test compares every function
with its reference twin on many generated inputs; the store tests check the gate views of real stored rows."""

from __future__ import annotations

import itertools
import json
import random

import pytest

from goldpaper.knowledge import gate

T = "2027-03-10T05:30:00Z"
LIVE = {"root_run_id": "run_live", "mode": "live", "as_of": T}
REPLAY = {"root_run_id": "run_replay", "mode": "replay", "as_of": T}


def g(root, mode, as_of, stored_at, available_at=None):
    return {"root_run_id": root, "mode": mode, "as_of": as_of, "stored_at": stored_at, "available_at": available_at}


child_same_root = g("run_live", "live", T, "2027-03-10T05:30:02Z")
later_cycle = g("run_next", "live", "2027-03-11T05:30:00Z", "2027-03-11T05:31:00Z")
earlier_cycle = g("run_prev", "live", "2027-03-09T05:30:00Z", "2027-03-09T05:31:00Z")
replay_child = g("run_replay", "replay", T, "2027-06-01T12:00:00Z")


# ------------------------------------------------------------------ research 10 tests 1–3 (the gate)

def test_same_root_child_readable_later_cycle_refused_replay_reads_own_children():
    assert gate.readable(child_same_root, LIVE)
    assert gate.gateway({"tool": "get_report", "record_type": "report", "producer": "news", "gate": later_cycle},
                        LIVE) == gate.NOT_AVAILABLE
    assert gate.readable(replay_child, REPLAY) and not gate.readable(replay_child, LIVE)
    assert gate.readable(earlier_cycle, REPLAY) and not gate.readable(later_cycle, REPLAY)
    assert not gate.readable(g("run_live", "live", "2027-03-11T05:30:00Z", "2027-03-11T05:30:05Z"), LIVE)


def test_stored_at_equal_to_cutoff_is_readable_one_second_later_is_not():
    assert gate.readable(g("run_other", "live", "2027-03-09T05:30:00Z", T), LIVE)
    assert not gate.readable(g("run_other", "live", "2027-03-09T05:30:00Z", "2027-03-10T05:30:01Z"), LIVE)


def test_report_1_0_counts_from_created_at():
    body = {"run": {"root_run_id": "run_old", "mode": "live"}, "as_of": "2027-03-09T05:30:00Z",
            "created_at": "2027-03-10T06:00:00Z"}
    assert not gate.readable(gate.gate_view("report", body), LIVE)


def test_live_read_set_unchanged_by_replays_and_tests():
    store = [child_same_root, later_cycle, earlier_cycle]
    noise = [replay_child, g("run_test", "test", "2027-03-01T00:00:00Z", "2027-03-01T00:00:05Z"),
             g("run_replay2", "replay", "2027-03-05T00:00:00Z", "2027-03-05T00:00:09Z")]
    before = [i for i, x in enumerate(store) if gate.readable(x, LIVE)]
    after = [i for i, x in enumerate(store + noise) if gate.readable(x, LIVE)]
    assert before == after


def test_backfilled_row_invisible_at_t_except_to_a_backfill_study():
    backfilled = g("run_backfill", "backfill", "2027-03-08T00:00:00Z", "2027-03-20T00:00:00Z", "2027-03-08T00:00:00Z")
    late_live = g("run_late", "live", "2027-03-08T00:00:00Z", "2027-03-20T00:00:00Z", "2027-03-08T00:00:00Z")
    assert not gate.readable(backfilled, LIVE) and not gate.readable(late_live, LIVE)
    assert gate.readable(backfilled, {"root_run_id": "run_study", "mode": "backfill", "as_of": T})


# ------------------------------------------------------------------ research 10 test 5 (the lock)

R5 = {"root_run_id": "run_cycle", "mode": "live", "as_of": T}
LOCKED_READS = [{"tool": "get_prediction", "record_type": "prediction", "status": "open"},
                {"tool": "get_prediction", "record_type": "snapshot", "status": "open"},
                {"tool": "account", "record_type": "account"}, {"tool": "positions", "record_type": "position"},
                {"tool": "exits", "record_type": "exit"}, {"tool": "store_as_of", "record_type": "case"},
                {"tool": "store_as_of", "record_type": "case_event"},
                {"tool": "open_items"}, {"tool": "remaining_move_after_costs"},
                {"tool": "get_report", "record_type": "report", "producer": "predictor", "root_run_id": "run_other"},
                {"tool": "ask", "record_type": "digest", "producer": "predictor", "root_run_id": "run_other"},
                {"tool": "ask", "producer": "memory_analyst"}]
OPEN_READS = [{"tool": "ask", "record_type": "digest", "producer": "news", "root_run_id": "run_cycle"},
              {"tool": "prices"}, {"tool": "get_prediction", "record_type": "prediction", "status": "resolved"},
              {"tool": "get_report", "record_type": "report", "producer": "predictor", "root_run_id": "run_cycle"}]


@pytest.mark.parametrize("read", LOCKED_READS)
def test_stage_one_reads_no_open_decision_account_case_or_other_run_predictor(read):
    assert gate.gateway(read, R5 | {"blind_receipt_id": None}) == gate.LOCKED
    assert gate.gateway(read, R5 | {"blind_receipt_id": "rcp_x"}) is None


@pytest.mark.parametrize("read", OPEN_READS)
def test_stage_one_may_read_prices_news_resolved_calls_and_its_own_reports(read):
    assert gate.gateway(read, R5 | {"blind_receipt_id": None}) is None


def test_specialist_reads_its_own_cases_through_last_run_only():
    assert gate.gateway({"tool": "last_run", "record_type": "case", "reader": "news"},
                        R5 | {"blind_receipt_id": None}) is None
    assert gate.gateway({"tool": "get_prediction", "record_type": "prediction", "status": "open", "reader": "news"},
                        R5 | {"blind_receipt_id": None}) == gate.LOCKED
    for rd in ({"tool": "open_items", "record_type": "case", "reader": "news"},
               {"tool": "store_as_of", "record_type": "case", "reader": "memory_analyst"}):
        assert gate.gateway(rd, R5 | {"blind_receipt_id": None}) == gate.LOCKED


def test_gate_answers_before_the_lock():
    """A lock answer would reveal that a later record exists."""
    assert gate.gateway({"tool": "get_prediction", "record_type": "prediction", "status": "open", "gate": later_cycle},
                        R5 | {"blind_receipt_id": None}) == gate.NOT_AVAILABLE


# ------------------------------------------------------------------ every function equals its reference twin

def test_constants_match_the_reference(reference):
    assert gate.BLIND_LOCKED_TOOLS == reference.BLIND_LOCKED_TOOLS
    assert gate.BLIND_LOCKED_RECORD_TYPES == reference.BLIND_LOCKED_RECORD_TYPES
    assert gate.DECISION_RECORD_TYPES == reference.DECISION_RECORD_TYPES


def _gen_cases(seed: int, n: int):
    rnd = random.Random(seed)
    times = ["2027-03-09T05:30:00Z", T, "2027-03-10T05:30:01Z", "2027-03-11T05:30:00Z"]
    roots = ["run_a", "run_b", None]
    modes = ["live", "replay", "backfill", "test"]
    tools = ["ask", "get_report", "get_prediction", "open_items", "remaining_move_after_costs", "last_run",
             "store_as_of", "prices", "account"]
    rtypes = [None, "report", "digest", "prediction", "snapshot", "decision", "case", "case_event", "account",
              "position", "exit", "outcome"]
    producers = [None, "predictor", "news", "prices", "memory_analyst", "memory"]
    for _ in range(n):
        record = g(rnd.choice(roots), rnd.choice(modes), rnd.choice(times), rnd.choice(times),
                   rnd.choice([None] + times))
        run = {"root_run_id": rnd.choice(roots[:2]), "mode": rnd.choice(modes), "as_of": rnd.choice(times),
               "blind_receipt_id": rnd.choice([None, "rcp_x"])}
        read = {"tool": rnd.choice(tools), "record_type": rnd.choice(rtypes), "producer": rnd.choice(producers),
                "status": rnd.choice([None, "open", "resolved"]), "root_run_id": rnd.choice(roots),
                "reader": rnd.choice(["predictor", "news"])}
        if rnd.random() < 0.6:
            read["gate"] = record
        yield record, run, read


def test_readable_blind_locked_gateway_equal_reference_on_generated_inputs(reference):
    for record, run, read in _gen_cases(20261031, 4000):
        assert gate.readable(record, run) == reference.readable(record, run), (record, run)
        assert gate.blind_locked(read, run) == reference.blind_locked(read, run), (read, run)
        assert gate.gateway(read, run) == reference.gateway(read, run), (read, run)


def test_gate_view_equals_reference_on_every_contract_example(reference, repo_root):
    kinds = {"report", "prediction", "snapshot", "lesson", "invalidation", "outcome", "case", "case_event"}
    checked = 0
    for p in sorted((repo_root / "contracts" / "examples").glob("*.json")):
        doc = json.loads(p.read_text())
        kind = doc.get("contract")
        bodies = []
        if kind in kinds:
            bodies.append((kind, doc))
        if kind == "records":
            bodies += [(it["record_type"], it["body"]) for it in doc["items"] if it["body"] is not None]
        for rt, body in bodies:
            try:
                expected = reference.gate_view(rt, body)
            except KeyError:
                continue
            assert gate.gate_view(rt, body) == expected, p.name
            checked += 1
    assert checked >= 10


def test_stage_problems_accepts_logs_built_from_gateway_answers(reference):
    """Answers logged as the gateway gives them always pass reference.stage_problems (the runner's post-check)."""
    events, seq = [], 0
    for blind_at in (2, 5):
        events, seq = [], 0
        for i, read in enumerate(LOCKED_READS + OPEN_READS):
            seq += 1
            if seq == blind_at:
                events.append({"seq": seq, "type": "blind_view", "receipt_id": "rcp_b"})
                seq += 1
                events.append({"seq": seq, "type": "reveal"})
                seq += 1
            run = R5 | {"blind_receipt_id": "rcp_b" if any(e["type"] == "blind_view" for e in events) else None}
            events.append({"seq": seq, "type": "tool_call", "read": read, "answer": gate.gateway(read, run) or "ok"})
        assert reference.stage_problems(events, R5) == []


# ------------------------------------------------------------------ gate views of stored rows and records

def test_observation_and_news_gate_views(kstore):
    o = kstore.obs("gold.pk.rwp.tt_bar.tola_24k", "sell", "422156", "2026-10-27T12:50:00Z",
                   stored_at="2026-10-27T12:51:00Z")
    run = {"root_run_id": "run_x", "mode": "live", "as_of": "2026-10-27T12:50:30Z"}
    assert not gate.readable(gate.observation_gate(o), run), "stored after the cutoff: not readable"
    assert gate.readable(gate.observation_gate(o), run | {"as_of": "2026-10-27T12:51:00Z"})
    n = kstore.news("(Illustrative) Gold steady", stored_at="2026-10-27T10:00:00Z")
    assert gate.readable(gate.news_gate(n), run)
    assert not gate.readable(gate.news_gate(n), run | {"as_of": "2026-10-27T09:59:59Z"})


def test_record_gate_matches_reference_gate_view_for_stored_reports(kstore, settings, reference):
    from kfixtures import make_rig
    kstore.prices()
    rig = make_rig(kstore, settings)
    out = rig.readers.ask("prices", {})
    stored = kstore.reader.record(out["digest"]["report_id"])
    assert gate.record_gate(stored) == reference.gate_view("report", stored.body)
    # an unknown gate view never passes
    for run in itertools.product(["run_a"], ["live", "backfill"]):
        assert not gate.readable({"root_run_id": None, "mode": "live", "as_of": "9999-12-31T23:59:59Z",
                                  "stored_at": "9999-12-31T23:59:59Z", "available_at": None},
                                 {"root_run_id": run[0], "mode": run[1], "as_of": "2030-01-01T00:00:00Z"})
