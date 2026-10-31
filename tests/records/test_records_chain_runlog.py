"""Chain integrity (DESIGN §3), receipts (receipt@1) and the run log's stage order (reference.stage_problems)."""

from __future__ import annotations

import dataclasses

import pytest

from goldpaper.contracts import chain_hash, validate
from goldpaper.records import receipts as rc
from goldpaper.records.chain import expected_hash, verify_chain
from goldpaper.records.runlog import RunLog
from goldpaper.timeutil import FrozenClock
from goldpaper.types import Problem

from kfixtures import PREV_RUN_ID, RUN_AT, RUN_ID, buy_call, full_run, make_rig, opinion, stage1, stage2


# ------------------------------------------------------------------ the chain

class ListStore:
    """A StoreReader stand-in holding an edited copy of a chain (the real store's triggers forbid edits)."""

    def __init__(self, records):
        self.records_ = list(records)

    def chain(self, after_seq=0):
        return iter(r for r in self.records_ if r.seq > after_seq)


def test_a_whole_run_leaves_an_intact_chain(kstore, settings, reference):
    full_run(kstore, settings, run_id=PREV_RUN_ID, as_of="2026-10-26T13:00:00Z")
    full_run(kstore, settings)
    v = verify_chain(kstore.reader)
    recs = list(kstore.reader.chain())
    assert v.ok and v.checked == len(recs) > 10 and v.head_hash == recs[-1].hash and v.first_bad_seq is None
    for r in recs:
        assert expected_hash(r) == reference.chain_hash(r.prev_hash, r.body) == r.hash


def test_an_empty_chain_is_intact(kstore):
    v = verify_chain(kstore.reader)
    assert v.ok and v.checked == 0 and v.head_hash is None


@pytest.mark.parametrize("tamper, why", [
    (lambda r: dataclasses.replace(r, body=dict(r.body) | {"rationale": "edited"}), "no longer give its hash"),
    (lambda r: dataclasses.replace(r, prev_hash="sha256:" + "1" * 64), "prev_hash is not the hash"),
    (lambda r: dataclasses.replace(r, seq=r.seq + 1), "missing or out of order"),
    (lambda r: dataclasses.replace(r, content_hash="sha256:" + "2" * 64), "content_hash does not match"),
])
def test_verify_chain_finds_the_first_break(kstore, settings, tamper, why):
    full_run(kstore, settings)
    recs = list(kstore.reader.chain())
    i = next(n for n, r in enumerate(recs) if r.record_type == "prediction")
    recs[i] = tamper(recs[i])
    v = verify_chain(ListStore(recs))
    assert not v.ok and v.first_bad_seq == recs[i].seq and why in v.message
    assert v.checked == i


def test_verify_chain_checks_the_hash_inside_a_prediction(kstore, settings):
    full_run(kstore, settings)
    recs = list(kstore.reader.chain())
    i = next(n for n, r in enumerate(recs) if r.record_type == "prediction")
    body = dict(recs[i].body) | {"hash": "sha256:" + "3" * 64}
    recs[i] = dataclasses.replace(recs[i], body=body)
    v = verify_chain(ListStore(recs))
    assert not v.ok and "hash inside the record" in v.message


@pytest.mark.parametrize("record_type, tamper, why", [
    # review finding 29: the row columns the gate reads are outside the hash; each is checked against the body
    ("prediction", lambda r: dataclasses.replace(r, stored_at="2026-10-26T13:00:00Z"), "stored time differs"),
    ("prediction", lambda r: dataclasses.replace(r, as_of="2026-10-26T13:00:00Z"), "cutoff differs"),
    ("report", lambda r: dataclasses.replace(r, run=dataclasses.replace(r.run, mode="replay")), "run mode differs"),
    ("prediction", lambda r: dataclasses.replace(r, run=dataclasses.replace(r.run, root_run_id="run_01M5WKAE00E4M2"
                                                                                               "JBPP4EF0ZKYE")),
     "root_run_id differs"),
    ("report", lambda r: dataclasses.replace(r, record_type="prediction"), "record type or id was changed"),
    ("snapshot", lambda r: dataclasses.replace(r, record_id="snp_01M5Z80K90E4M2JBPP4EF0ZKYZ"),
     "record type or id was changed"),
])
def test_verify_chain_checks_the_row_columns_against_the_body(kstore, settings, record_type, tamper, why):
    full_run(kstore, settings)
    assert verify_chain(kstore.reader).ok
    recs = list(kstore.reader.chain())
    i = next(n for n, r in enumerate(recs) if r.record_type == record_type)
    recs[i] = tamper(recs[i])
    v = verify_chain(ListStore(recs))
    assert not v.ok and v.first_bad_seq == recs[i].seq and why in v.message, v.message


def test_the_writer_refuses_a_body_naming_another_id(kstore):
    from goldpaper.contracts import ContractError
    from goldpaper.types import PendingRecord, RunRef
    run = RunRef(run_id=RUN_ID, root_run_id=RUN_ID, mode="live")
    with pytest.raises(ContractError, match="must be the record id"):
        kstore.writer.append_records([PendingRecord(
            record_type="lesson_proposal", record_id="prp_01M5Z80K90E4M2JBPP4EF0ZK00",
            body={"proposal_id": "prp_01M5Z80K90E4M2JBPP4EF0ZK99", "stored_at": None}, run=run, as_of=RUN_AT)])


def test_a_deleted_record_breaks_the_chain(kstore, settings):
    full_run(kstore, settings)
    recs = list(kstore.reader.chain())
    del recs[3]
    v = verify_chain(ListStore(recs))
    assert not v.ok and v.first_bad_seq == 5


# ------------------------------------------------------------------ receipts

def test_accepted_and_rejected_receipts_are_valid_receipt_1_0(kstore, settings, frozen_clock):
    rig = full_run(kstore, settings)
    stored = kstore.reader.record(rig.state.prediction_id)
    a = rc.accepted("write_prediction", stored, run_id=RUN_ID, clock=frozen_clock)
    assert validate(a.contract(), "receipt", "1.0") == []
    assert (a.hash, a.prev_hash, a.record_id) == (stored.hash, stored.prev_hash, stored.record_id)
    assert a.hash == chain_hash(a.prev_hash, stored.body)
    r = rc.rejected("write_prediction", "prediction",
                    [Problem(code="LLM_OUTPUT_INVALID", message="target is missing.", field="target", level="error")],
                    run_id=RUN_ID, clock=frozen_clock)
    c = r.contract()
    assert validate(c, "receipt", "1.0") == []
    assert c["record_id"] is None and c["hash"] is None and c["errors"][0]["field"] == "target"
    assert rc.receipt_from_dict(c) == r
    with pytest.raises(ValueError):
        rc.rejected("write_prediction", "prediction", [], run_id=RUN_ID, clock=frozen_clock)


def test_receipt_example_matches_the_contract(repo_root):
    import json
    ex = json.loads((repo_root / "contracts/examples/p1-write-prediction.receipt.json").read_text())
    assert rc.receipt_from_dict(ex).contract() == ex


# ------------------------------------------------------------------ the run log

def test_run_log_is_consecutive_and_hash_chained(kstore):
    log = RunLog(run_id=RUN_ID, writer=kstore.writer, clock=FrozenClock(RUN_AT))
    a = log.log("context", "runner", data={"stage": 1})
    b = log.log_tool_call("ask", {"producer": "prices"}, reads=[{"read": {"tool": "ask"}, "answer": "ok"}])
    assert (a.seq, b.seq) == (1, 2) and a.prev_hash is None and b.prev_hash == a.hash
    stored = kstore.reader.run_events(RUN_ID)
    assert [e.hash for e in stored] == [a.hash, b.hash]
    assert b.data["input_hash"].startswith("sha256:") and "producer" not in b.data


def test_stage_markers_are_logged_once_per_run(kstore):
    log = RunLog(run_id=RUN_ID, writer=kstore.writer, clock=FrozenClock(RUN_AT))
    first = log.log("blind_view", "write_tools", data={"receipt_id": "rcp_a"})
    again = log.log("blind_view", "gateway", data={"receipt_id": "rcp_a"})
    assert again is first and len(kstore.reader.run_events(RUN_ID)) == 1


def test_a_whole_run_passes_the_reference_stage_check(kstore, settings, reference):
    """The gateway logs each read with the descriptors the readers checked; the write tools log blind_view; the
    runner logs reveal. reference.stage_problems finds nothing wrong."""
    prev = full_run(kstore, settings, run_id=PREV_RUN_ID, as_of="2026-10-26T13:00:00Z")
    kstore.prices()
    rig = make_rig(kstore, settings)
    stage1(rig)

    def call(tool, fn, *args, write=None):
        out = fn(*args)
        reads = list(rig.readers.last_reads) if write is None else []
        answer = "ok" if "problems" not in (out if isinstance(out, dict) else {}) else out["problems"][0]["code"]
        rig.runlog.log_tool_call(tool, {"args": list(map(str, args))}, answer=answer, reads=reads, write=write)
        return out

    call("ask", rig.readers.ask, "news", {})
    locked = call("get_prediction", rig.readers.get_prediction, prev.state.prediction_id)
    assert locked["problems"][0]["code"] == "RECORD_LOCKED_UNTIL_BLIND"
    call("write_opinion", rig.tools.write_opinion, "blind", opinion(), write={"tool": "write_opinion",
                                                                              "stage": "blind"})
    b2 = stage2(rig)
    rig.runlog.log("reveal", "gateway", data={"pack_hash": b2.pack_hash})
    opened = call("get_prediction", rig.readers.get_prediction, prev.state.prediction_id)
    assert "records" in opened
    call("write_opinion", rig.tools.write_opinion, "final", opinion(), write={"tool": "write_opinion",
                                                                              "stage": "final"})
    call("write_prediction", rig.tools.write_prediction, buy_call(), write={"tool": "write_prediction"})
    events = rig.runlog.stage_events()
    assert [e["type"] for e in events].count("blind_view") == 1
    blind = next(e for e in events if e["type"] == "blind_view")
    assert blind["receipt_id"] == rig.state.blind_receipt_id
    assert reference.stage_problems(events, rig.state.cutoff.gate_run()) == []
    # and the check would catch a lie: an open call answered before the blind view
    bad = [dict(e, answer="ok") if e.get("answer") == "RECORD_LOCKED_UNTIL_BLIND" else e for e in events]
    assert reference.stage_problems(bad, rig.state.cutoff.gate_run())
