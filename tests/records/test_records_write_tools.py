"""The write tools: every refusal rule of PHASE1 Write tools and record chain, the resend count, handles, and what
code fills in (ids, times, prices, baseline, snapshot)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from goldpaper.config import RULES
from goldpaper.contracts import chain_hash, content_hash, validate
from goldpaper.knowledge import reports as rp
from goldpaper.records import write_tools as wt
from goldpaper.records.receipts import stored_receipt
from goldpaper.types import Call

from kfixtures import (PREV_RUN_ID, RUN_AT, buy_call, full_run, make_rig, make_state, opinion, shift, stage1,
                       stage2)

ENTRY = Decimal("422156")


# ------------------------------------------------------------------ parse_call and check_call (pure)

def test_parse_call_accepts_judgement_only():
    c = wt.parse_call(buy_call(scenario_tags=["scenario.fed_week"]))
    assert isinstance(c, Call) and c.call == "BUY" and c.target == "430000" and c.scenario_tags == ("scenario.fed_week",)


@pytest.mark.parametrize("bad, field", [
    ({"call": "SELL"}, "call"),
    ({"call": None}, "call"),
    ({"target": 430000.0}, "target"),
    ({"target": 430000}, "target"),
    ({"stop": "4.1e5"}, "stop"),
    ({"confidence": 1.2}, "confidence"),
    ({"p_event": True}, "p_event"),
    ({"rationale": "One. Two. Three."}, "rationale"),
    ({"rationale": "x" * 401}, "rationale"),
    ({"entry": "422156"}, "entry"),
    ({"prediction_id": "prd_01M5Z87B38B43SJWEXYWHFKWTK"}, "prediction_id"),
    ({"expected_net_return_pct": 0.9}, "expected_net_return_pct"),
])
def test_parse_call_refuses_with_the_field_to_fix(bad, field):
    errs = wt.parse_call(buy_call() | bad)
    assert isinstance(errs, list) and field in {e.field for e in errs}
    assert all(e.code == "LLM_OUTPUT_INVALID" and e.message for e in errs)


def test_parse_call_lists_every_missing_field():
    errs = wt.parse_call({})
    assert {e.field for e in errs} >= {"call", "target", "stop", "confidence", "expected_net_return_pct", "p_event",
                                       "rationale"}


def test_check_call_buy_target_must_clear_entry_plus_1000_a_tola():
    ok = wt.parse_call(buy_call(target="423157"))
    assert wt.check_call(ok, entry_tt_sell=ENTRY, rules=RULES) == []
    for target in ("423156", "423000", "422156", "421000"):
        errs = wt.check_call(wt.parse_call(buy_call(target=target)), entry_tt_sell=ENTRY, rules=RULES)
        assert [e.field for e in errs] == ["target"], target
        assert "Rs 423,156" in errs[0].message and "Rs 1,000 a tola" in errs[0].message


def test_check_call_stop_must_be_below_entry_for_buy_and_avoid():
    for kind in ("BUY", "AVOID"):
        errs = wt.check_call(wt.parse_call(buy_call(call=kind, stop="422156")), entry_tt_sell=ENTRY, rules=RULES)
        assert [e.field for e in errs] == ["stop"]


BUY_SIDE = Decimal("420956")   # the TT-bar buy of 27 Oct 2026: Rs 1,200 under the sell


@pytest.mark.parametrize("kind", ["BUY", "AVOID"])
def test_check_call_judges_the_stop_on_the_tt_bar_buy(kind):
    """Finding 15: the checks engine fires the stop on the TT-bar buy, so a stop inside the buy-sell gap (here
    421,500: under the sell, over the buy) would be hit by the first reading with no price move. It is refused."""
    errs = wt.check_call(wt.parse_call(buy_call(call=kind, stop="421500")), entry_tt_sell=ENTRY,
                         entry_tt_buy=BUY_SIDE, rules=RULES)
    assert [e.field for e in errs] == ["stop"] and "TT-bar buy" in errs[0].message and "Rs 420,956" in errs[0].message
    for stop in ("420956", "421000"):
        errs = wt.check_call(wt.parse_call(buy_call(call=kind, stop=stop)), entry_tt_sell=ENTRY,
                             entry_tt_buy=BUY_SIDE, rules=RULES)
        assert [e.field for e in errs] == ["stop"], stop
    assert wt.check_call(wt.parse_call(buy_call(call=kind, stop="420955")), entry_tt_sell=ENTRY,
                         entry_tt_buy=BUY_SIDE, rules=RULES) == []


def test_check_call_avoid_levels_on_the_same_sides_without_the_margin():
    assert wt.check_call(wt.parse_call(buy_call(call="AVOID", target="422500")), entry_tt_sell=ENTRY,
                         rules=RULES) == []
    errs = wt.check_call(wt.parse_call(buy_call(call="AVOID", target="422000")), entry_tt_sell=ENTRY, rules=RULES)
    assert [e.field for e in errs] == ["target"]


# ------------------------------------------------------------------ write_opinion: order and content

@pytest.fixture
def rig(kstore, settings):
    kstore.prices()
    kstore.news("(Illustrative) Gold price falls by Rs1,300 per tola", categories=("local.pk.gold_market",))
    kstore.fetches()
    r = make_rig(kstore, settings)
    stage1(r)
    return r


def stored_report(rig, receipt):
    return rig.store.reader.record(receipt.record_id).body


def test_blind_view_is_stored_and_unlocks_stage_two(rig):
    r = rig.tools.write_opinion("blind", opinion())
    assert r.status == "accepted" and r.record_type == "report" and r.errors == ()
    st = rig.state
    assert st.blind_receipt_id == r.receipt_id and st.blind_report_id == r.record_id
    rec = rig.store.reader.record(r.record_id)
    assert r.hash == rec.hash == chain_hash(rec.prev_hash, rec.body) and r.prev_hash == rec.prev_hash
    body = rec.body
    assert validate(body, "report", "1.1") == []
    assert body["opinion_stage"] == "blind" and body["producer"]["name"] == "predictor"
    assert body["producer"]["kind"] == "composite" and body["producer"]["model"] == "example-model-id"
    assert body["producer"]["prompt_ref"] == st.stage1_pack_hash
    v = body["view"]
    assert v["reference_series"] == "gold.pk.rwp.tt_bar.tola_24k" and v["reference_value"] == "422156.0000"
    assert v["horizon_days"] == 14 and v["ends_at"] == "2026-11-10T13:00:00Z" and v["flat_band_pct"] == "0.5"
    assert v["drivers"] == [body["findings"][0]["finding_id"]]
    # the cited price (handle m1, the TT-bar buy in the brief) became a metric with its evidence, built by code
    m = body["metrics"][0]
    assert body["findings"][0]["metric_ids"] == [m["metric_id"]]
    assert (m["name"], m["side"], m["value"]) == ("gold.pk.rwp.tt_bar.tola_24k", "buy", "420956.0000")
    assert m["evidence_id"] in {e["evidence_id"] for e in body["evidence"]}
    # the receipt is stored too, so the run's blind Receipt can be found by id
    rcpt = [x for x in rig.store.reader.records("receipt") if x.record_id == r.receipt_id]
    assert stored_receipt(rcpt[0]) == r.contract()
    assert [e.type for e in rig.runlog.events][-2:] == ["report", "blind_view"]


@pytest.mark.parametrize("stage", ["final"])
def test_final_before_blind_is_refused(rig, stage):
    r = rig.tools.write_opinion(stage, opinion())
    assert r.status == "rejected" and r.errors[0].field == "stage" and "blind view first" in r.errors[0].message
    assert r.record_id is None and r.hash is None and rig.state.final_report_id is None


def test_final_before_the_reveal_is_refused_then_accepted(rig):
    rig.tools.write_opinion("blind", opinion())
    r = rig.tools.write_opinion("final", opinion())
    assert r.status == "rejected" and "not been shown yet" in r.errors[0].message
    stage2(rig)
    r = rig.tools.write_opinion("final", opinion(direction="flat", probs=(0.3, 0.4, 0.3)))
    assert r.status == "accepted" and rig.state.final_report_id == r.record_id
    assert stored_report(rig, r)["opinion_stage"] == "final"


def test_second_blind_and_second_final_are_refused(rig):
    rig.tools.write_opinion("blind", opinion())
    assert rig.tools.write_opinion("blind", opinion()).status == "rejected"
    stage2(rig)
    rig.tools.write_opinion("final", opinion())
    r = rig.tools.write_opinion("final", opinion())
    assert r.status == "rejected" and "already stored" in r.errors[0].message


@pytest.mark.parametrize("mutate, field", [
    (lambda o: o.pop("view"), "output"),
    (lambda o: o.update(view=None), "view"),
    (lambda o: o["findings"][0].update(category="made.up"), "findings/0/category"),
    (lambda o: o["view"]["probabilities"].update(up=0.9), "view.probabilities"),
    (lambda o: o["view"].update(direction="down"), "view.direction"),
    (lambda o: o["view"].update(events=[]), "view.events"),
    (lambda o: o.update(findings=[]), "findings"),
])
def test_missing_or_wrong_opinion_fields_are_refused(rig, mutate, field):
    o = opinion()
    mutate(o)
    r = rig.tools.write_opinion("blind", o)
    assert r.status == "rejected", r
    assert field in {e.field for e in r.errors}, r.errors
    assert rig.state.blind_receipt_id is None


def test_probabilities_close_to_one_are_rescaled_with_a_warning(rig):
    r = rig.tools.write_opinion("blind", opinion(probs=(0.45, 0.35, 0.21)))
    assert r.status == "accepted" and r.warnings[0].code == "PROBABILITIES_RENORMALISED"
    p = stored_report(rig, r)["view"]["probabilities"]
    assert abs(sum(p.values()) - 1) < 1e-3


def test_unknown_handles_are_dropped_and_ranges_checked(rig):
    o = opinion(low="4300", high="432000", drivers=["f1", "f9"])
    o["findings"][0]["evidence_refs"] = ["e1", "e99"]
    o["findings"][0]["metric_refs"] = ["m2", "m77"]
    r = rig.tools.write_opinion("blind", o)
    assert r.status == "accepted"
    codes = [w.code for w in r.warnings]
    assert codes.count("LLM_REF_UNKNOWN") == 3 and "RANGE_IMPLAUSIBLE" in codes
    body = stored_report(rig, r)
    f = body["findings"][0]
    assert len(f["evidence_ids"]) == 1 and len(f["metric_ids"]) == 1
    assert body["view"]["expected_low"] is None and body["view"]["expected_high"] == "432000"
    news = next(e for e in body["evidence"] if e["kind"] == "article")
    assert news["document_ref"].startswith("nws_") and news["captured_by"] == "tool"


def test_a_child_finding_carries_its_evidence_forward_and_the_child_is_pinned(rig):
    rid = rig.readers.ask("news", {})["digest"]["report_id"]
    o = opinion()
    o["findings"][0]["derived_from"] = ["c1"]
    r = rig.tools.write_opinion("blind", o)
    body = stored_report(rig, r)
    child = rig.store.reader.record(rid).body
    assert body["findings"][0]["derived_from"] == [child["findings"][0]["finding_id"]]
    assert set(child["findings"][0]["evidence_ids"]) <= set(body["findings"][0]["evidence_ids"])
    assert body["children"] == [{"report_id": rid, "producer": "news", "kind": "tool", "status": child["status"],
                                 "content_hash": content_hash(child), "summary": child["summary"]}]
    assert body["coverage"]["sources_ok"] == ["news"]


def test_a_blind_view_does_not_rest_on_past_calls(kstore, settings):
    prev = full_run(kstore, settings, run_id=PREV_RUN_ID, as_of="2026-10-26T13:00:00Z")
    from kfixtures import add_outcome
    add_outcome(kstore, prev.state.prediction_id, stored_at="2026-10-27T09:00:00Z")
    kstore.prices()
    rig = make_rig(kstore, settings)
    stage1(rig)
    rig.readers.ask("memory", {})
    o = opinion()
    o["findings"][0]["derived_from"] = ["c1"]   # the memory report's finding about the past call
    r = rig.tools.write_opinion("blind", o)
    assert r.status == "accepted"
    assert any(w.code == "LLM_REF_UNKNOWN" and "blind view" in w.message for w in r.warnings)
    body = stored_report(rig, r)
    assert all(e["kind"] != "memory_record" for e in body["evidence"])


def test_model_partial_status_and_gaps_are_kept(rig):
    r = rig.tools.write_opinion("blind", opinion(status="partial", gaps=["No world news this cycle."]))
    body = stored_report(rig, r)
    assert body["status"] == "partial" and body["coverage"]["gaps"] == ["No world news this cycle."]
    assert "MODEL_REPORTED_PARTIAL" in [w.code for w in r.warnings]


# ------------------------------------------------------------------ the resend count

def test_two_resends_then_no_decision_agent(rig):
    t = rig.tools
    assert t.resends_left("write_opinion") == 2
    for left in (2, 1, 0):
        r = t.write_opinion("final", opinion())
        assert r.status == "rejected"
        assert t.resends_left("write_opinion") == left
    r = t.write_opinion("blind", opinion())
    assert r.status == "rejected" and "No resends left" in r.errors[0].message
    assert rig.state.rejected_writes == {"write_opinion": 3}
    assert t.resends_left("write_prediction") == 2, "each write tool counts its own refusals"
    refusals = [x for x in rig.store.reader.records("receipt") if x.body["status"] == "rejected"]
    assert len(refusals) == 4, "every refusal is stored"


# ------------------------------------------------------------------ write_prediction

def ready(rig):
    assert rig.tools.write_opinion("blind", opinion()).status == "accepted"
    stage2(rig)
    assert rig.tools.write_opinion("final", opinion()).status == "accepted"
    return rig


def test_call_before_the_final_view_is_refused(rig):
    r = rig.tools.write_prediction(buy_call())
    assert r.status == "rejected" and "final view first" in r.errors[0].message
    rig.tools.write_opinion("blind", opinion())
    assert rig.tools.write_prediction(buy_call()).status == "rejected"


def test_wrong_levels_are_refused_and_a_fixed_resend_is_accepted(rig):
    ready(rig)
    r = rig.tools.write_prediction(buy_call(target="423000"))
    assert r.status == "rejected" and r.errors[0].field == "target"
    r = rig.tools.write_prediction(buy_call(stop="425000"))
    assert r.status == "rejected" and {e.field for e in r.errors} == {"stop"}
    assert rig.tools.write_prediction(buy_call()).status == "accepted"


def test_exactly_one_call_per_run(rig):
    ready(rig)
    assert rig.tools.write_prediction(buy_call()).status == "accepted"
    r = rig.tools.write_prediction(buy_call(call="AVOID"))
    assert r.status == "rejected" and "Only one call per run" in r.errors[0].message


def test_a_second_call_on_the_same_trading_day_is_refused_across_runs(kstore, settings):
    """Finding 18: a retry has a new root_run_id, so the per-root check alone would let it store a second call for
    the day. The write tool also refuses when a live call already exists for the cutoff's Karachi date."""
    first = full_run(kstore, settings)
    assert first.state.prediction_id
    retry_id = "run_01M5Z8ZZ00E4M2JBPP4EF0ZKYE"
    later = shift(RUN_AT, minutes=40)
    rig = make_rig(kstore, settings, state=make_state(run_id=retry_id, as_of=later))
    stage1(rig)
    assert rig.tools.write_opinion("blind", opinion()).status == "accepted"
    stage2(rig)
    assert rig.tools.write_opinion("final", opinion()).status == "accepted"
    r = rig.tools.write_prediction(buy_call())
    assert r.status == "rejected" and "one call per trading day" in r.errors[0].message
    assert len(kstore.reader.records("prediction")) == 1


def test_the_stop_inside_the_buy_sell_gap_is_refused_by_write_prediction(rig):
    ready(rig)
    r = rig.tools.write_prediction(buy_call(stop="421500"))      # under the sell 422,156, over the buy 420,956
    assert r.status == "rejected" and [e.field for e in r.errors] == ["stop"]
    assert "TT-bar buy" in r.errors[0].message


def test_code_fills_ids_times_prices_and_writes_the_snapshot_in_the_same_batch(rig):
    ready(rig)
    rig.clock.advance(minutes=4)
    r = rig.tools.write_prediction(buy_call(scenario_tags=["scenario.fed_week"]))
    assert r.status == "accepted" and r.record_type == "prediction"
    rec = rig.store.reader.record(r.record_id)
    p = rec.body
    assert validate(p, "prediction", "1.0") == []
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
    assert "deadline_at=2026-11-11T19:00:00Z" in p["note"] and "baseline=not_yet_available" in p["note"]
    assert 0 < p["baseline"] < 1 and rp.stored_baseline(p) is None, "not yet available: the scoreboard reads None"
    assert {x["report_id"] for x in p["report_refs"]} >= {rig.state.final_report_id, rig.state.blind_report_id}
    # the snapshot: next in the chain, pinned to the prediction's hash
    snap = rig.store.reader.record(p["snapshot_ref"])
    assert snap.seq == rec.seq + 1 and snap.body["decision_hash"] == rec.hash
    assert snap.body["decision_id"] == r.record_id and snap.body["market_values"] == p["market_conditions"]
    assert rig.state.prediction_id == r.record_id
    assert rig.runlog.events[-1].type == "decision" and rig.runlog.events[-1].data["deadline_at"] == \
        "2026-11-11T19:00:00Z"


def test_avoid_is_a_hypothetical_buy(rig):
    ready(rig)
    r = rig.tools.write_prediction(buy_call(call="AVOID", target="425000", confidence=0.6))
    p = rig.store.reader.record(r.record_id).body
    assert p["call"] == "AVOID" and p["size"]["hypothetical"] is True and p["baseline"] == 0.5


def test_unknown_scenario_tag_is_refused(rig):
    ready(rig)
    r = rig.tools.write_prediction(buy_call(scenario_tags=["scenario.moon_landing"]))
    assert r.status == "rejected" and r.errors[0].field == "scenario_tags"


# ------------------------------------------------------------------ remember

def test_remember_stores_a_proposal_never_shown_back(rig):
    rig.readers.ask("news", {})
    r = rig.tools.remember("Local rates lag world rises in Fed weeks.", ["c1", "z9"])
    assert r.status == "accepted" and r.record_type == "lesson_proposal" and r.record_id.startswith("prp_")
    assert r.warnings[0].code == "LLM_REF_UNKNOWN"
    body = rig.store.reader.record(r.record_id).body
    assert body["evidence"][0]["handle"] == "c1" and body["evidence"][0]["record_id"].startswith("fnd_")
    out = rig.readers.ask("memory", {"params": {"kind": "lesson"}})
    assert out["digest"]["status"] == "empty"
    assert rig.tools.remember("   ").status == "rejected"
    assert rig.tools.remember("x" * 501).status == "rejected"
