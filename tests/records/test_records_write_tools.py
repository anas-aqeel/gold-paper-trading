"""The write tools through the gateway: every refusal rule of PHASE1 Write tools and record chain, the two resends,
handles, and what code fills in (ids, times, prices, baseline, snapshot)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from goldpaper.config import RULES
from goldpaper.contracts import chain_hash, content_hash, validate
from goldpaper.knowledge import reports as rp
from goldpaper.records import write_tools as wt

from kfixtures import PREV_RUN_ID, RUN_AT, add_outcome, buy_call, full_run, make_rig, make_state, opinion, shift, \
    stage1, stage2

ENTRY, BUY_SIDE = Decimal("422156"), Decimal("420956")   # the TT-bar sell and buy of 27 Oct 2026


@pytest.fixture
def rig(kstore, settings):
    kstore.prices()
    kstore.news("(Illustrative) Gold price falls by Rs1,300 per tola", categories=("local.pk.gold_market",))
    kstore.fetches()
    r = make_rig(kstore, settings)
    stage1(r)
    return r


def write(rig, tool, **tool_input):
    """Call a write tool as the model does; returns the receipt@1 (or the problems of a refused input)."""
    a = rig.gateway.dispatch(tool, tool_input)
    return a.get("receipt") or a


def errs(answer):
    return answer.get("errors") or answer.get("problems")


def ready(rig):
    assert write(rig, "write_opinion", stage="blind", output=opinion())["status"] == "accepted"
    assert write(rig, "write_opinion", stage="final", output=opinion())["status"] == "accepted"
    return rig


# ------------------------------------------------------------------ the call's rules (pure)

def test_parse_call_refuses_what_the_schema_cannot_see():
    assert wt.parse_call(buy_call()).target == "430000"
    for bad, field in (({"stop": "0"}, "stop"), ({"rationale": "One. Two. Three."}, "rationale"),
                       ({"rationale": "  "}, "rationale")):
        assert [e.field for e in wt.parse_call(buy_call() | bad)] == [field]


@pytest.mark.parametrize("kind, target, stop, field", [
    ("BUY", "423157", "420955", None), ("BUY", "423156", "420955", "target"), ("BUY", "421000", "420955", "target"),
    ("BUY", "430000", "421500", "stop"), ("BUY", "430000", "420956", "stop"),   # inside the buy–sell gap
    ("AVOID", "422500", "420955", None), ("AVOID", "422000", "420955", "target"), ("AVOID", "430000", "422156", "stop"),
])
def test_check_call_levels(kind, target, stop, field):
    errors = wt.check_call(wt.parse_call(buy_call(call=kind, target=target, stop=stop)), entry_tt_sell=ENTRY,
                           entry_tt_buy=BUY_SIDE, rules=RULES)
    assert [e.field for e in errors] == ([field] if field else [])
    if field == "target" and kind == "BUY":
        assert "Rs 423,156" in errors[0].message and "Rs 1,000 a tola" in errors[0].message
    if field == "stop":
        assert "TT-bar buy" in errors[0].message and "Rs 420,956" in errors[0].message


# ------------------------------------------------------------------ write_opinion

def test_blind_view_is_stored_and_unlocks_stage_two(rig):
    a = rig.gateway.dispatch("write_opinion", {"stage": "blind", "output": opinion()})
    r, st = a["receipt"], rig.state
    assert r["status"] == "accepted" and r["record_type"] == "report" and a["stage2"].startswith("Stage 2")
    assert st.blind_receipt_id == r["receipt_id"] and st.blind_report_id == r["record_id"] and st.revealed
    rec = rig.store.reader.record(r["record_id"])
    assert r["hash"] == rec.hash == chain_hash(rec.prev_hash, rec.body) and r["prev_hash"] == rec.prev_hash
    body = rec.body
    assert validate(body, "report", "1.1") == [] and body["opinion_stage"] == "blind"
    assert (body["producer"]["kind"], body["producer"]["model"]) == ("composite", "example-model-id")
    assert body["producer"]["prompt_ref"] == st.stage1_pack_hash
    v = body["view"]
    assert v["reference_series"] == "gold.pk.rwp.tt_bar.tola_24k" and v["reference_value"] == "422156.0000"
    assert v["horizon_days"] == 14 and v["ends_at"] == "2026-11-10T13:00:00Z" and v["flat_band_pct"] == "0.5"
    assert v["drivers"] == [body["findings"][0]["finding_id"]]
    m = body["metrics"][0]   # the cited price (handle m1, the TT-bar buy in the brief), built by code
    assert body["findings"][0]["metric_ids"] == [m["metric_id"]]
    assert (m["name"], m["side"], m["value"]) == ("gold.pk.rwp.tt_bar.tola_24k", "buy", "420956.0000")
    assert rig.store.reader.records("receipt", where={"receipt_id": r["receipt_id"]})[0].body["receipt"] == r
    assert [e.type for e in rig.runlog.events][-4:] == ["report", "blind_view", "tool_call", "reveal"]
    ev = next(e for e in rig.runlog.events if e.type == "report")
    assert ev.data["p_event_deadline_at"] == "2026-11-11T19:00:00Z", "fixed when written (report@1.1 has no field)"


def test_the_order_is_blind_reveal_final_once_each(rig):
    assert "blind view first" in errs(write(rig, "write_opinion", stage="final", output=opinion()))[0]["message"]
    rig.tools.write_opinion("blind", opinion())
    assert "not been shown yet" in rig.tools.write_opinion("final", opinion()).errors[0].message
    assert rig.tools.write_opinion("blind", opinion()).status == "rejected"
    stage2(rig)
    assert rig.tools.write_opinion("final", opinion(direction="flat", probs=(0.3, 0.4, 0.3))).status == "accepted"
    assert "already stored" in rig.tools.write_opinion("final", opinion()).errors[0].message


@pytest.mark.parametrize("mutate, field", [
    (lambda o: o.pop("view"), "output"),                                   # the schema, checked by the gateway
    (lambda o: o["findings"][0].update(category="made.up"), "output/findings/0/category"),
    (lambda o: o.update(view=None), "view"),
    (lambda o: o["view"]["probabilities"].update(up=0.9), "view.probabilities"),
    (lambda o: o["view"].update(direction="down"), "view.direction"),
    (lambda o: o["view"].update(events=[]), "view.events"),
    (lambda o: o.update(findings=[]), "findings"),
    (lambda o: o["findings"][0].update(occurred_at="2026-02-30"), "findings[0].occurred_at"),
    (lambda o: o["findings"][0].update(valid_until="2026-10-27T25:00+05:00"), "findings[0].valid_until"),
])
def test_wrong_opinions_are_refused_with_the_field_to_fix_and_counted(rig, mutate, field):
    o = opinion()
    mutate(o)
    a = write(rig, "write_opinion", stage="blind", output=o)
    assert a.get("status") != "accepted" and errs(a)[0]["code"] == "LLM_OUTPUT_INVALID"
    assert field in {e["field"] for e in errs(a)}
    assert rig.state.blind_receipt_id is None and rig.state.rejected_writes == {"write_opinion": 1}
    assert rig.gateway.failures == 0, "the model's mistake, never an internal failure"


def test_rescaled_probabilities_unknown_handles_and_implausible_ranges_are_warnings(rig):
    o = opinion(probs=(0.45, 0.35, 0.21), low="4300", high="432000", drivers=["f1", "f9"])
    o["findings"][0] |= {"evidence_refs": ["e1", "e99"], "metric_refs": ["m2", "m77"]}
    r = rig.tools.write_opinion("blind", o)
    codes = [w.code for w in r.warnings]
    assert r.status == "accepted" and codes.count("LLM_REF_UNKNOWN") == 3
    assert {"PROBABILITIES_RENORMALISED", "RANGE_IMPLAUSIBLE"} <= set(codes)
    body = rig.store.reader.record(r.record_id).body
    f, v = body["findings"][0], body["view"]
    assert len(f["evidence_ids"]) == 1 and len(f["metric_ids"]) == 1
    assert abs(sum(v["probabilities"].values()) - 1) < 1e-3
    assert v["expected_low"] is None and v["expected_high"] == "432000"
    news = next(e for e in body["evidence"] if e["kind"] == "article")
    assert news["document_ref"].startswith("nws_") and news["captured_by"] == "tool"


def test_a_child_finding_carries_its_evidence_forward_and_the_child_is_pinned(rig):
    rid = rig.readers.ask("news", {})["digest"]["report_id"]
    o = opinion(status="partial", gaps=["No world news this cycle."])
    o["findings"][0]["derived_from"] = ["c1"]
    r = rig.tools.write_opinion("blind", o)
    body, child = rig.store.reader.record(r.record_id).body, rig.store.reader.record(rid).body
    assert body["findings"][0]["derived_from"] == [child["findings"][0]["finding_id"]]
    assert set(child["findings"][0]["evidence_ids"]) <= set(body["findings"][0]["evidence_ids"])
    assert body["children"] == [{"report_id": rid, "producer": "news", "kind": "tool", "status": child["status"],
                                 "content_hash": content_hash(child), "summary": child["summary"]}]
    assert body["status"] == "partial" and body["coverage"]["gaps"] == ["No world news this cycle."]
    assert "MODEL_REPORTED_PARTIAL" in [w.code for w in r.warnings]


def test_a_blind_view_does_not_rest_on_past_calls(kstore, settings):
    prev = full_run(kstore, settings, run_id=PREV_RUN_ID, as_of="2026-10-26T13:00:00Z")
    add_outcome(kstore, prev.state.prediction_id, stored_at="2026-10-27T09:00:00Z")
    kstore.prices()
    rig = make_rig(kstore, settings)
    stage1(rig)
    rig.readers.ask("memory", {})
    o = opinion()
    o["findings"][0]["derived_from"] = ["c1"]   # the memory report's finding about the past call
    r = rig.tools.write_opinion("blind", o)
    assert r.status == "accepted" and any(w.code == "LLM_REF_UNKNOWN" and "blind view" in w.message for w in r.warnings)
    assert all(e["kind"] != "memory_record" for e in rig.store.reader.record(r.record_id).body["evidence"])


def test_two_resends_then_no_decision_agent(rig):
    g = rig.gateway
    for left in (2, 1, 0):
        assert write(rig, "write_opinion", stage="final", output=opinion())["status"] == "rejected"
        assert g.resends_left("write_opinion") == left
    a = write(rig, "write_opinion", stage="blind", output=opinion())
    assert "No resends left" in a["problems"][0]["message"] and rig.state.rejected_writes == {"write_opinion": 3}
    assert g.resends_left("write_prediction") == 2, "each write tool counts its own refusals"
    bad = write(rig, "write_prediction", **buy_call(entry="400000"))
    assert "Resends left for write_prediction: 2." in bad["problems"][-1]["message"]
    assert len(rig.store.reader.records("receipt", where={"status": "rejected"})) == 3, "every refused write is stored"


# ------------------------------------------------------------------ write_prediction

def test_the_call_comes_after_the_final_view_and_once_per_day(rig, kstore, settings):
    assert "final view first" in rig.tools.write_prediction(buy_call()).errors[0].message
    ready(rig)
    assert [e.field for e in rig.tools.write_prediction(buy_call(target="423000")).errors] == ["target"]
    assert [e.field for e in rig.tools.write_prediction(buy_call(stop="421500")).errors] == ["stop"]
    assert rig.tools.write_prediction(buy_call()).status == "accepted"
    assert "one call per trading day" in rig.tools.write_prediction(buy_call(call="AVOID")).errors[0].message
    # a retry has a new root: the day's call still stands alone
    retry = make_rig(kstore, settings, state=make_state(run_id="run_01M5Z8ZZ00E4M2JBPP4EF0ZKYE",
                                                         as_of=shift(RUN_AT, minutes=40)))
    stage1(retry)
    ready(retry)
    assert "one call per trading day" in retry.tools.write_prediction(buy_call()).errors[0].message
    assert len(kstore.reader.records("prediction")) == 1


def test_code_fills_ids_times_prices_and_writes_the_snapshot_in_the_same_batch(rig):
    ready(rig)
    rig.clock.advance(minutes=4)
    r = rig.tools.write_prediction(buy_call(scenario_tags=["scenario.fed_week"]))
    rec = rig.store.reader.record(r.record_id)
    p = rec.body
    assert r.status == "accepted" and validate(p, "prediction", "1.0") == []
    assert p["hash"] == rec.hash == r.hash and p["prev_hash"] == rec.prev_hash == r.prev_hash
    assert p["as_of"] == RUN_AT and p["written_at"] == shift(RUN_AT, minutes=4)
    assert p["entry"] == {"series": "gold.pk.rwp.tt_bar.tola_24k", "side": "sell", "kind": "market", "limit": None,
                          "valid_for": {"value": 1, "unit": "sessions"}}
    assert p["size"] == {"cash_pct": "0.00", "pkr": "844312.0000", "tola": "2", "bars": ["2-tola bar"],
                         "hypothetical": False}
    assert p["exit_rules"]["side"] == "buy" and p["exit_rules"]["target"] == "430000.0000"
    assert p["exit_rules"]["deadline_sessions"] == 12 and p["horizon_days"] == 14
    mc = {(m["name"], m["side"]): m["value"] for m in p["market_conditions"]}
    assert mc[("gold.pk.rwp.tt_bar.tola_24k", "sell")] == "422156.0000"
    assert mc[("gold.world.spot.usd_oz", "spot")] == "4061.1600"
    assert len(p["observation_ids"]) == len(p["market_conditions"])
    assert wt.deadline_of(p) == "2026-11-11T19:00:00Z" and "baseline=not_yet_available" in p["note"]
    assert 0 < p["baseline"] < 1 and rp.stored_baseline(p) is None, "not yet available: the scoreboard reads None"
    assert {x["report_id"] for x in p["report_refs"]} >= {rig.state.final_report_id, rig.state.blind_report_id}
    snap = rig.store.reader.record(p["snapshot_ref"])
    assert snap.seq == rec.seq + 1 and snap.body["decision_hash"] == rec.hash
    assert snap.body["decision_id"] == r.record_id and snap.body["market_values"] == p["market_conditions"]
    assert rig.state.prediction_id == r.record_id
    assert rig.runlog.events[-1].type == "decision" and rig.runlog.events[-1].data["deadline_at"] == wt.deadline_of(p)


def test_avoid_is_a_hypothetical_buy(rig):
    ready(rig)
    r = rig.tools.write_prediction(buy_call(call="AVOID", target="425000", confidence=0.6))
    p = rig.store.reader.record(r.record_id).body
    assert p["call"] == "AVOID" and p["size"]["hypothetical"] is True and p["baseline"] == 0.5


def test_remember_stores_a_proposal_never_shown_back(rig):
    rig.readers.ask("news", {})
    r = rig.tools.remember("Local rates lag world rises in Fed weeks.", ["c1", "z9"])
    assert r.status == "accepted" and r.record_type == "lesson_proposal" and r.record_id.startswith("prp_")
    assert r.warnings[0].code == "LLM_REF_UNKNOWN"
    body = rig.store.reader.record(r.record_id).body
    assert body["evidence"][0]["handle"] == "c1" and body["evidence"][0]["record_id"].startswith("fnd_")
    assert rig.tools.remember("   ").status == "rejected"
    assert errs(write(rig, "remember", text="x" * 501))[0]["code"] == "LLM_OUTPUT_INVALID"
