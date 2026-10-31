"""The time gate and the blind lock equal tests/contract/reference.py's rules: the named cases, every function against
its twin on generated inputs and on the contract examples, and the gate views of real stored rows."""

from __future__ import annotations

import json
import random

import pytest

from goldpaper.knowledge import gate

from kfixtures import make_rig

T = "2027-03-10T05:30:00Z"
LIVE = {"root_run_id": "run_live", "mode": "live", "as_of": T}
REPLAY = {"root_run_id": "run_replay", "mode": "replay", "as_of": T}


def g(root, mode, as_of, stored_at, available_at=None):
    return {"root_run_id": root, "mode": mode, "as_of": as_of, "stored_at": stored_at, "available_at": available_at}


later_cycle = g("run_next", "live", "2027-03-11T05:30:00Z", "2027-03-11T05:31:00Z")
earlier_cycle = g("run_prev", "live", "2027-03-09T05:30:00Z", "2027-03-09T05:31:00Z")
replay_child = g("run_replay", "replay", T, "2027-06-01T12:00:00Z")


def test_the_gate():
    assert gate.readable(g("run_live", "live", T, "2027-03-10T05:30:02Z"), LIVE), "the cycle's own child"
    assert gate.gateway({"tool": "get_report", "gate": later_cycle}, LIVE) == gate.NOT_AVAILABLE
    assert gate.readable(replay_child, REPLAY) and not gate.readable(replay_child, LIVE)
    assert gate.readable(earlier_cycle, REPLAY) and not gate.readable(later_cycle, REPLAY)
    assert gate.readable(g("run_other", "live", "2027-03-09T05:30:00Z", T), LIVE), "stored at the cutoff"
    assert not gate.readable(g("run_other", "live", "2027-03-09T05:30:00Z", "2027-03-10T05:30:01Z"), LIVE)
    old_report = {"run": {"root_run_id": "run_old", "mode": "live"}, "as_of": "2027-03-09T05:30:00Z",
                  "created_at": "2027-03-10T06:00:00Z"}
    assert not gate.readable(gate.gate_view("report", old_report), LIVE), "a 1.0 Report counts from created_at"


R5 = {"root_run_id": "run_cycle", "mode": "live", "as_of": T}
LOCKED_READS = [{"tool": "get_prediction", "record_type": "prediction", "status": "open"},
                {"tool": "get_prediction", "record_type": "snapshot", "status": "open"},
                {"tool": "get_report", "record_type": "report", "producer": "predictor", "root_run_id": "run_other"},
                {"tool": "ask", "record_type": "digest", "producer": "predictor", "root_run_id": "run_other"}]
OPEN_READS = [{"tool": "ask", "record_type": "digest", "producer": "news", "root_run_id": "run_cycle"},
              {"tool": "prices"}, {"tool": "get_prediction", "record_type": "prediction", "status": "resolved"},
              {"tool": "get_report", "record_type": "report", "producer": "predictor", "root_run_id": "run_cycle"}]


@pytest.mark.parametrize("read", LOCKED_READS)
def test_open_calls_and_other_runs_predictor_reports_are_locked_until_the_blind_view(read):
    assert gate.gateway(read, R5 | {"blind_receipt_id": None}) == gate.LOCKED
    assert gate.gateway(read, R5 | {"blind_receipt_id": "rcp_x"}) is None


@pytest.mark.parametrize("read", OPEN_READS)
def test_stage_one_reads_prices_news_resolved_calls_and_its_own_reports(read):
    assert gate.gateway(read, R5 | {"blind_receipt_id": None}) is None


def test_the_gate_answers_before_the_lock():
    """A lock answer would reveal that a later record exists."""
    read = {"tool": "get_prediction", "record_type": "prediction", "status": "open", "gate": later_cycle}
    assert gate.gateway(read, R5 | {"blind_receipt_id": None}) == gate.NOT_AVAILABLE


def test_twins_equal_the_reference_on_generated_inputs(reference):
    assert (gate.BLIND_LOCKED_TOOLS, gate.BLIND_LOCKED_RECORD_TYPES, gate.DECISION_RECORD_TYPES) == \
        (reference.BLIND_LOCKED_TOOLS, reference.BLIND_LOCKED_RECORD_TYPES, reference.DECISION_RECORD_TYPES)
    rnd = random.Random(20261031)
    times = ["2027-03-09T05:30:00Z", T, "2027-03-10T05:30:01Z", "2027-03-11T05:30:00Z"]
    modes, roots = ["live", "replay", "backfill", "test"], ["run_a", "run_b", None]
    for _ in range(4000):
        record = g(rnd.choice(roots), rnd.choice(modes), rnd.choice(times), rnd.choice(times),
                   rnd.choice([None] + times))
        run = {"root_run_id": rnd.choice(roots[:2]), "mode": rnd.choice(modes), "as_of": rnd.choice(times),
               "blind_receipt_id": rnd.choice([None, "rcp_x"])}
        read = {"tool": rnd.choice(["ask", "get_report", "get_prediction", "open_items", "last_run", "prices"]),
                "record_type": rnd.choice([None, "report", "digest", "prediction", "snapshot", "case", "outcome"]),
                "producer": rnd.choice([None, "predictor", "news", "memory_analyst"]),
                "status": rnd.choice([None, "open", "resolved"]), "root_run_id": rnd.choice(roots),
                "reader": rnd.choice(["predictor", "news"])} | ({"gate": record} if rnd.random() < 0.6 else {})
        assert gate.readable(record, run) == reference.readable(record, run), (record, run)
        assert gate.gateway(read, run) == reference.gateway(read, run), (read, run)


def test_gate_view_equals_the_reference_on_every_contract_example(reference, repo_root):
    checked = 0
    for p in sorted((repo_root / "contracts" / "examples").glob("*.json")):
        doc = json.loads(p.read_text())
        kind = doc.get("contract")
        bodies = ([(kind, doc)] if kind in ("report", "prediction", "snapshot", "outcome") else
                  [(i["record_type"], i["body"]) for i in doc["items"] if i["body"]] if kind == "records" else [])
        for rt, body in bodies:
            try:
                expected = reference.gate_view(rt, body)
            except KeyError:
                continue
            assert gate.gate_view(rt, body) == expected, p.name
            checked += 1
    assert checked >= 10


def test_answers_logged_as_the_gateway_gives_them_pass_the_stage_check(reference):
    for blind_at in (2, 5):
        events, seq, blind = [], 0, None
        for read in LOCKED_READS + OPEN_READS:
            seq += 1
            if seq == blind_at:
                blind = "rcp_b"
                events += [{"seq": seq, "type": "blind_view", "receipt_id": blind}, {"seq": seq + 1, "type": "reveal"}]
                seq += 2
            events.append({"seq": seq, "type": "tool_call", "read": read,
                           "answer": gate.gateway(read, R5 | {"blind_receipt_id": blind}) or "ok"})
        assert reference.stage_problems(events, R5) == []


def test_gate_views_of_stored_rows_and_reports(kstore, settings, reference):
    o = kstore.obs("gold.pk.rwp.tt_bar.tola_24k", "sell", "422156", "2026-10-27T12:50:00Z",
                   stored_at="2026-10-27T12:51:00Z")
    run = {"root_run_id": "run_x", "mode": "live", "as_of": "2026-10-27T12:50:30Z"}
    assert not gate.readable(gate.observation_gate(o), run), "stored after the cutoff"
    assert gate.readable(gate.observation_gate(o), run | {"as_of": "2026-10-27T12:51:00Z"})
    n = kstore.news("(Illustrative) Gold steady", stored_at="2026-10-27T10:00:00Z")
    assert gate.readable(gate.news_gate(n), run)
    assert not gate.readable(gate.news_gate(n), run | {"as_of": "2026-10-27T09:59:59Z"})
    kstore.prices()
    stored = kstore.reader.record(make_rig(kstore, settings).readers.ask("prices", {})["digest"]["report_id"])
    assert gate.record_gate(stored) == reference.gate_view("report", stored.body)
