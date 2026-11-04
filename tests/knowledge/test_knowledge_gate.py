from __future__ import annotations

import random

from goldpaper.knowledge import gate

from kfixtures import full_run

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
    assert not gate.readable(gate.gate_view("report", old_report), LIVE), "no stored_at: counts from created_at"


def test_twins_equal_the_reference_on_generated_inputs(reference):
    rnd = random.Random(20261031)
    times = ["2027-03-09T05:30:00Z", T, "2027-03-10T05:30:01Z", "2027-03-11T05:30:00Z"]
    modes, roots = ["live", "replay", "backfill", "test"], ["run_a", "run_b", None]
    for _ in range(4000):
        record = g(rnd.choice(roots), rnd.choice(modes), rnd.choice(times), rnd.choice(times),
                   rnd.choice([None] + times))
        run = {"root_run_id": rnd.choice(roots[:2]), "mode": rnd.choice(modes), "as_of": rnd.choice(times)}
        read = {"tool": rnd.choice(["ask", "get_report", "get_finding", "prices"]),
                "record_type": rnd.choice([None, "report", "digest", "decision", "snapshot", "receipt"]),
                "producer": rnd.choice([None, "predictor", "news"]),
                "root_run_id": rnd.choice(roots)} | ({"gate": record} if rnd.random() < 0.6 else {})
        assert gate.readable(record, run) == reference.readable(record, run), (record, run)
        assert gate.gateway(read, run) == reference.gateway(read, run), (read, run)


def test_gate_view_equals_the_reference_on_every_stored_record(kstore, settings, reference):
    full_run(kstore, settings)
    stored = [r for r in kstore.reader.chain() if r.record_type == "report" or "stored_at" in r.body]
    assert {r.record_type for r in stored} >= {"report", "decision", "snapshot"}
    for r in stored:
        assert gate.record_gate(r) == reference.gate_view(r.record_type, r.body), r.record_type


def test_answers_logged_as_the_gateway_gives_them_and_the_writes_in_order(reference):
    reads = [{"tool": "get_report", "gate": later_cycle}, {"tool": "get_report", "gate": earlier_cycle},
             {"tool": "price_history"}]
    events = [{"seq": n, "type": "tool_call", "read": r, "answer": gate.gateway(r, LIVE) or "ok"}
              for n, r in enumerate(reads, 1)]
    writes = [{"tool": "write_reasoning"}, {"tool": "write_view", "stage": "draft"}, {"tool": "write_critique"},
              {"tool": "write_view", "stage": "final"}, {"tool": "write_decision"}]
    events += [{"seq": n, "type": "report", "write": w} for n, w in enumerate(writes, 4)]
    assert reference.stage_problems(events, LIVE) == []
    assert reference.stage_problems([dict(events[0], answer="ok")], LIVE) == [
        "seq 1: answered ok, the gateway must answer NOT_AVAILABLE_AT_CUTOFF"]
    assert reference.stage_problems([dict(events[7], seq=4), dict(events[3], seq=5)], LIVE) == \
        ["seq 4: decision before the reasoning"]
    assert reference.stage_problems([events[3], events[7]], LIVE) == ["seq 8: decision before the draft"]


def test_gate_views_of_stored_rows(kstore):
    o = kstore.obs("gold.pk.rwp.tt_bar.tola_24k", "sell", "422156", "2026-10-27T12:50:00Z",
                   stored_at="2026-10-27T12:51:00Z")
    run = {"root_run_id": "run_x", "mode": "live", "as_of": "2026-10-27T12:50:30Z"}
    assert not gate.readable(gate.observation_gate(o), run), "stored after the cutoff"
    assert gate.readable(gate.observation_gate(o), run | {"as_of": "2026-10-27T12:51:00Z"})
    n = kstore.news("(Illustrative) Gold steady", stored_at="2026-10-27T10:00:00Z")
    assert gate.readable(gate.news_gate(n), run)
    assert not gate.readable(gate.news_gate(n), run | {"as_of": "2026-10-27T09:59:59Z"})
