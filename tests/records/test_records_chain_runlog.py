from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from goldpaper.contracts import chain_hash, content_hash, validate
from goldpaper.records import write_tools as rc
from goldpaper.records.chain import verify_chain
from goldpaper.records.runlog import RunLog
from goldpaper.timeutil import FrozenClock
from goldpaper.types import Problem

from kfixtures import PREV_RUN_ID, RUN_AT, RUN_ID, full_run


def test_a_whole_run_leaves_an_intact_chain(kstore, settings, reference):
    assert verify_chain(kstore.reader).checked == 0 and verify_chain(kstore.reader).ok
    full_run(kstore, settings, run_id=PREV_RUN_ID, as_of="2026-10-26T13:00:00Z")
    full_run(kstore, settings)
    v = verify_chain(kstore.reader)
    recs = list(kstore.reader.chain())
    assert v.ok and v.checked == len(recs) > 10 and v.head_hash == recs[-1].hash and v.first_bad_seq is None
    for r in recs:
        assert chain_hash(r.prev_hash, r.body) == reference.chain_hash(r.prev_hash, r.body) == r.hash


def _forge(r, **edits):
    """Edit the body and recompute its hashes, as a forger would."""
    body = {k: v for k, v in r.body.items() if k != "hash"} | edits
    h = chain_hash(r.prev_hash, body)
    return dataclasses.replace(r, body=body | {"hash": h}, hash=h, content_hash=content_hash(body))


@pytest.mark.parametrize("tamper, why", [
    (lambda r: dataclasses.replace(r, body=dict(r.body) | {"rationale": "edited"}), "no longer give its hash"),
    (lambda r: dataclasses.replace(r, prev_hash="sha256:" + "1" * 64), "prev_hash is not the hash"),
    (lambda r: dataclasses.replace(r, seq=r.seq + 1), "missing or out of order"),
    (lambda r: dataclasses.replace(r, content_hash="sha256:" + "2" * 64), "content_hash does not match"),
    (lambda r: dataclasses.replace(r, body=dict(r.body) | {"hash": "sha256:" + "3" * 64}), "hash inside the record"),
    (lambda r: _forge(r, prev_hash="sha256:" + "4" * 64), "prev_hash inside the record"),
])
def test_verify_chain_finds_the_first_break(kstore, settings, tamper, why):
    full_run(kstore, settings)
    recs = list(kstore.reader.chain())
    i = next(n for n, r in enumerate(recs) if r.record_type == "prediction")
    recs[i] = tamper(recs[i])
    v = verify_chain(SimpleNamespace(chain=lambda: recs))      # an edited copy: the real store's triggers forbid edits
    assert not v.ok and v.first_bad_seq == recs[i].seq and why in v.message and v.checked == i


@pytest.mark.parametrize("record_type, tamper, why", [
    # the row columns the gate reads are outside the hash; each is checked against the body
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
    v = verify_chain(SimpleNamespace(chain=lambda: recs))
    assert not v.ok and v.first_bad_seq == recs[i].seq and why in v.message, v.message


def test_a_rejected_receipt_is_valid_and_names_no_record(frozen_clock):
    bad = Problem(code="LLM_OUTPUT_INVALID", message="target is missing.", field="target", level="error")
    c = rc.receipt("write_prediction", "prediction", run_id=RUN_ID, clock=frozen_clock, errors=[bad]).contract()
    assert validate(c, "receipt") == [] and c["status"] == "rejected"
    assert c["record_id"] is None and c["hash"] is None and c["errors"][0]["field"] == "target"


def test_run_log_is_consecutive_hash_chained_and_logs_stage_markers_once(kstore):
    log = RunLog(run_id=RUN_ID, writer=kstore.writer, clock=FrozenClock(RUN_AT))
    a = log.log("blind_view", "write_tools", data={"receipt_id": "rcp_a"})
    b = log.log_tool_call("ask", {"producer": "prices"}, reads=[{"read": {"tool": "ask"}, "answer": "ok"}])
    assert (a.seq, b.seq) == (1, 2) and a.prev_hash is None and b.prev_hash == a.hash
    assert log.log("blind_view", "gateway", data={"receipt_id": "rcp_a"}) is a
    assert [e.hash for e in kstore.reader.run_events(RUN_ID)] == [a.hash, b.hash]
    assert b.data["input_hash"].startswith("sha256:") and "producer" not in b.data
