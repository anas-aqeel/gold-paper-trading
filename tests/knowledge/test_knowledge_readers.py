"""The predictor's read tools: every read passes the gate, then the blind lock (PHASE1 Readers; research 10 §8:
get_prediction, the guarded get_report, records@1). Every answer is checked against reference.gateway."""

from __future__ import annotations

import pytest

from goldpaper.contracts import content_hash, validate
from goldpaper.knowledge.digest import BUILD_DIGEST_VERSION, build_digest
from goldpaper.knowledge.readers import HandleTable

from kfixtures import NEXT_RUN_ID, PREV_RUN_ID, RUN_AT, add_outcome, full_run, make_rig, make_state, shift

YESTERDAY = "2026-10-26T13:00:00Z"


def assert_answers_match_reference(rig, reference):
    for r in rig.readers.last_reads:
        assert (reference.gateway(r["read"], rig.state.gate_run()) or "ok") == r["answer"], r


@pytest.fixture
def rig(kstore, settings):
    kstore.prices()
    kstore.news("(Illustrative) Gold price falls by Rs1,300 per tola", categories=("local.pk.gold_market",))
    kstore.fetches()
    r = make_rig(kstore, settings)
    kstore.at(shift(RUN_AT, seconds=2))   # the cycle's children are stored a second or two after the cutoff
    return r


# ------------------------------------------------------------------ ask

def test_ask_returns_the_digest_and_handles_and_records_what_was_seen(rig, reference):
    out = rig.readers.ask("prices", {})
    d = out["digest"]
    stored = rig.store.reader.record(d["report_id"])
    assert stored.stored_at > RUN_AT, "a child stored after the cutoff is still readable by its own cycle"
    assert d == build_digest(stored.body, signals="shown") == reference.build_digest(stored.body)
    assert rig.state.read_ids == [d["report_id"]]
    assert rig.state.seen == [{"report_id": d["report_id"], "content_hash": content_hash(stored.body),
                               "signals": "shown", "digest_builder_version": BUILD_DIGEST_VERSION}]
    assert set(out["handles"].values()) == {m["metric_id"] for m in stored.body["metrics"]} | \
        {e["evidence_id"] for e in stored.body["evidence"]}
    assert stored.body["run"]["parent_run_id"] == rig.state.cutoff.run_id
    assert stored.body["request"]["as_of"] == RUN_AT and stored.body["request"]["requested_by"] == "predictor"
    assert_answers_match_reference(rig, reference)


def test_ask_hidden_signals_setting_is_obeyed(kstore, settings):
    kstore.prices()
    rig = make_rig(kstore, settings, state=make_state(signals="hidden"))
    out = rig.readers.ask("news", {})
    assert out["digest"]["signals"] == "hidden" and rig.state.seen[0]["signals"] == "hidden"


@pytest.mark.parametrize("producer", ["memory_analyst", "scoreboard", "predictor", "web"])
def test_ask_anything_else_is_unknown(rig, producer):
    out = rig.readers.ask(producer, {})
    assert out["problems"][0]["code"] == "UNKNOWN_VALUE" and rig.state.read_ids == []


def test_ask_refuses_a_cutoff_from_the_model_and_drops_unknown_categories(rig):
    assert rig.readers.ask("news", {"as_of": "2030-01-01T00:00:00Z"})["problems"][0]["code"] == "UNKNOWN_VALUE"
    out = rig.readers.ask("news", {"categories": ["local.pk", "made.up"]})
    assert out["problems"][0]["code"] == "UNKNOWN_VALUE" and "made.up" in out["problems"][0]["message"]
    stored = rig.store.reader.record(out["digest"]["report_id"])
    assert stored.body["request"]["categories"] == ["local.pk"]


def test_ask_since_a_date_is_karachi_midnight(rig):
    out = rig.readers.ask("news", {"since": "2026-10-27"})
    stored = rig.store.reader.record(out["digest"]["report_id"])
    assert stored.body["request"]["since"] == "2026-10-26T19:00:00Z"


# ------------------------------------------------------------------ get_report and get_finding

def test_get_report_of_its_own_child_and_one_section(rig, reference):
    rid = rig.readers.ask("news", {})["digest"]["report_id"]
    out = rig.readers.get_report(rid)
    assert out["report"]["report_id"] == rid and out["handles"]
    sec = rig.readers.get_report(rid, "summary")
    assert sec == {"report_id": rid, "section": "summary", "summary": out["report"]["summary"],
                   "handles": out["handles"]}
    assert rig.readers.get_report(rid, "secrets")["problems"][0]["code"] == "UNKNOWN_VALUE"
    assert_answers_match_reference(rig, reference)


def test_unknown_and_later_records_answer_the_same_not_available(kstore, settings, reference):
    kstore.prices()
    later = make_rig(kstore, settings, state=make_state(run_id=NEXT_RUN_ID, as_of="2026-10-28T13:00:00Z"))
    kstore.at("2026-10-28T13:00:02Z")
    later_id = later.readers.ask("prices", {})["digest"]["report_id"]
    rig = make_rig(kstore, settings)
    for rid in (later_id, "rpt_01M5Z80M88SZJGDGPC334T0FW9", "not-an-id"):
        out = rig.readers.get_report(rid)
        assert out == {"problems": [out["problems"][0]]} and out["problems"][0]["code"] == "NOT_AVAILABLE_AT_CUTOFF"
        assert_answers_match_reference(rig, reference)
    assert rig.state.read_ids == []


def test_other_runs_predictor_reports_are_locked_until_the_blind_view(kstore, settings, reference):
    prev = full_run(kstore, settings, run_id=PREV_RUN_ID, as_of=YESTERDAY)
    kstore.prices()
    rig = make_rig(kstore, settings)
    out = rig.readers.get_report(prev.state.final_report_id)
    assert out["problems"][0]["code"] == "RECORD_LOCKED_UNTIL_BLIND"
    assert_answers_match_reference(rig, reference)
    child = next(i for i in prev.state.read_ids if i.startswith("rpt_"))
    assert "report" in rig.readers.get_report(child), "another run's tool Report is not locked"
    rig.state.blind_receipt_id = "rcp_01M5Z87B3890YH3E0HGRJM6BBA"
    assert rig.readers.get_report(prev.state.final_report_id)["report"]["opinion_stage"] == "final"
    assert_answers_match_reference(rig, reference)


def test_get_finding_with_its_evidence_and_handles(rig, reference):
    rid = rig.readers.ask("news", {})["digest"]["report_id"]
    body = rig.store.reader.record(rid).body
    f = body["findings"][0]
    out = rig.readers.get_finding(f["finding_id"])
    assert out["report_id"] == rid and out["finding"] == f
    assert [e["evidence_id"] for e in out["evidence"]] == f["evidence_ids"]
    assert f["finding_id"] in out["handles"].values()
    assert rig.readers.get_finding("fnd_01M5Z80K90M4Y44N9C69NTYZYP")["problems"][0]["code"] == \
        "NOT_AVAILABLE_AT_CUTOFF"
    assert_answers_match_reference(rig, reference)


# ------------------------------------------------------------------ get_prediction (records@1)

def test_an_open_call_is_locked_before_the_blind_view_then_readable(kstore, settings, reference):
    prev = full_run(kstore, settings, run_id=PREV_RUN_ID, as_of=YESTERDAY)
    pid = prev.state.prediction_id
    kstore.prices()
    rig = make_rig(kstore, settings)
    assert rig.readers.get_prediction(pid)["problems"][0]["code"] == "RECORD_LOCKED_UNTIL_BLIND"
    assert_answers_match_reference(rig, reference)
    rig.state.blind_receipt_id = "rcp_01M5Z87B3890YH3E0HGRJM6BBA"
    out = rig.readers.get_prediction(pid)
    rec = out["records"]
    assert validate(rec, "records", "1.0") == []
    assert [(i["part"], i["record_type"], i["status"]) for i in rec["items"]] == \
        [("call", "prediction", "open"), ("snapshot", "snapshot", None)]
    call = rec["items"][0]
    assert call["content_hash"] == content_hash(call["body"]), "records@1 pins the body as stored"
    assert call["receipt_id"] and call["body"]["hash"] == kstore.reader.record(pid).hash
    assert rec["blind_receipt_id"] == rig.state.blind_receipt_id and rec["as_of"] == RUN_AT
    assert rig.state.read_ids[-2:] == [pid, call["body"]["snapshot_ref"]]
    assert set(out["handles"].values()) == {pid, call["body"]["snapshot_ref"]}
    assert_answers_match_reference(rig, reference)


def test_a_resolved_call_is_readable_in_stage_one_with_its_outcome(kstore, settings, reference):
    prev = full_run(kstore, settings, run_id=PREV_RUN_ID, as_of=YESTERDAY)
    pid = prev.state.prediction_id
    out_rec = add_outcome(kstore, pid, stored_at="2026-10-27T09:00:00Z")
    kstore.prices()
    rig = make_rig(kstore, settings)
    rec = rig.readers.get_prediction(pid, ["call", "outcome", "since"])["records"]
    assert [(i["part"], i["status"]) for i in rec["items"]] == [("call", "resolved"), ("outcome", None)]
    assert rec["items"][1]["record_id"] == out_rec.record_id
    assert rec["problems"][0]["code"] == "UNKNOWN_VALUE" and "since" in rec["problems"][0]["message"]
    assert_answers_match_reference(rig, reference)


def test_an_outcome_stored_after_the_cutoff_leaves_the_call_open(kstore, settings):
    prev = full_run(kstore, settings, run_id=PREV_RUN_ID, as_of=YESTERDAY)
    add_outcome(kstore, prev.state.prediction_id, stored_at=shift(RUN_AT, seconds=1))
    kstore.prices()
    rig = make_rig(kstore, settings)
    status, outs = rig.readers.call_status(prev.state.prediction_id)
    assert status == "open" and outs == []


def test_a_call_from_a_later_cycle_is_not_available_even_before_the_blind_view(kstore, settings, reference):
    nxt = full_run(kstore, settings, run_id=NEXT_RUN_ID, as_of="2026-10-28T13:00:00Z")
    rig = make_rig(kstore, settings)
    out = rig.readers.get_prediction(nxt.state.prediction_id)
    assert out["problems"][0]["code"] == "NOT_AVAILABLE_AT_CUTOFF", "the gate comes before the lock"
    assert_answers_match_reference(rig, reference)


# ------------------------------------------------------------------ handles

def test_handles_are_stable_and_rebuilt_from_state(rig):
    from kfixtures import stage1
    stage1(rig)
    first = HandleTable.build(rig.state, rig.store.reader)
    assert first.get("m1").kind == "observation" and first.get("e1").kind == "news"
    rig.readers.ask("news", {})
    rig.readers.ask("prices", {})
    second = HandleTable.build(rig.state, rig.store.reader)
    for h, v in first.by_handle.items():
        assert second.get(h) == v, "an earlier handle never changes"
    assert second.get("c1").kind == "finding"
    assert {h.kind for h in second.by_handle.values()} >= {"observation", "news", "finding", "metric", "evidence"}
