from __future__ import annotations

import pytest

from goldpaper.config import RULES
from goldpaper.contracts import chain_hash, content_hash, validate
from goldpaper.records import write_tools as wt
from goldpaper.records.chain import verify_chain

from kfixtures import PREV_RUN_ID, RUN_AT, decide, full_run, make_rig, make_state, reasoning, shift, stage1, view


def write(rig, tool, tool_input):
    """Call a write tool as the model does; returns the receipt@1 (or the problems of a refused input)."""
    a = rig.gateway.dispatch(tool, tool_input)
    return a.get("receipt") or a


def errs(answer):
    return answer.get("errors") or answer.get("problems")


def reasoned(rig):
    """The blind view (its answer shows the portfolio), then the reasoning: the decision may follow."""
    rig.gateway.dispatch("write_opinion", view())
    assert rig.tools.write_reasoning(reasoning(rig.state)).status == "accepted"


def test_sentences():
    for one in ("Gold should rise as the U.S. dollar weakens.", "Gold is up vs. the dollar.",
                "The TT-bar is Rs. 430,000 now.", "No full stop"):
        assert wt.sentences(one) == 1, one
    assert wt.sentences("World gold rose. The TT-bar follows late!") == 2
    assert wt.sentences("One. Two. Three.") == 3 and wt.sentences("  ") == 0


def test_the_blind_view_is_stored_and_unlocks_stage_two(rig):
    a = rig.gateway.dispatch("write_opinion", view())
    r, st = a["receipt"], rig.state
    assert r["status"] == "accepted" and r["record_type"] == "report" and a["stage2"].startswith("Stage 2")
    assert st.blind_receipt_id == r["receipt_id"] and st.blind_report_id == r["record_id"] and st.revealed
    rec = rig.store.reader.record(r["record_id"])
    assert r["hash"] == rec.hash == chain_hash(rec.prev_hash, rec.body) and r["prev_hash"] == rec.prev_hash
    body = rec.body
    assert validate(body, "report") == [] and body["opinion_stage"] == "blind" and body["status"] == "complete"
    assert (body["producer"]["kind"], body["producer"]["model"]) == ("composite", "example-model-id")
    assert body["producer"]["prompt_ref"] == st.stage1_pack_hash and body["findings"] == []
    assert body["summary"] == "Blind view on the TT-bar sell over 14 days: up 45%, flat 35%, down 20%."
    v = body["view"]
    assert v == {"view_id": v["view_id"], "probabilities": {"up": 0.45, "flat": 0.35, "down": 0.2},
                 "reference_series": "gold.pk.rwp.tt_bar.tola_24k", "reference_side": "sell",
                 "reference_value": "422156.0000", "reference_unit": "PKR/tola",
                 "reference_observed_at": "2026-10-27T12:50:00Z", "flat_band_pct": "0.5", "horizon_days": 14,
                 "ends_at": "2026-11-10T13:00:00Z", "rationale": view()["reason"]}
    assert rig.store.reader.records("receipt", where={"receipt_id": r["receipt_id"]})[0].body["receipt"] == r
    assert [e.type for e in rig.runlog.events][-4:] == ["report", "blind_view", "tool_call", "reveal"]


@pytest.mark.parametrize("tool_input, field", [
    (view(up=0.5), "up"),                                                    # adds up to 1.05
    (view(reason="World gold rose. The TT-bar lags."), "reason"),            # two sentences
    ({"up": 0.45, "flat": 0.35, "down": 0.2}, None),                         # the schema, checked by the gateway
    (view(down=1.2), "down"),
])
def test_wrong_views_are_refused_with_the_field_to_fix_and_counted(rig, tool_input, field):
    a = write(rig, "write_opinion", tool_input)
    assert a.get("status") != "accepted" and errs(a)[0]["code"] == "LLM_OUTPUT_INVALID"
    assert field in {e["field"] for e in errs(a)}
    assert rig.state.blind_receipt_id is None and rig.state.rejected_writes == {"write_opinion": 1}
    assert rig.gateway.failures == 0, "the model's mistake, never an internal failure"


def test_near_one_chances_are_rescaled_with_a_warning(rig):
    r = rig.tools.write_opinion(view(down=0.21))
    assert r.status == "accepted" and [w.code for w in r.warnings] == ["PROBABILITIES_RENORMALISED"]
    v = rig.store.reader.record(r.record_id).body["view"]
    assert v["probabilities"] == {"up": 0.4455, "flat": 0.3465, "down": 0.2079}


def test_the_reports_asked_for_are_pinned_as_children(rig):
    rid = rig.readers.ask("news", {})["digest"]["report_id"]
    body = rig.store.reader.record(rig.tools.write_opinion(view()).record_id).body
    child = rig.store.reader.record(rid).body
    assert body["children"] == [{"report_id": rid, "producer": "news", "kind": "tool", "status": child["status"],
                                 "content_hash": content_hash(child), "summary": child["summary"]}]


def test_the_order_is_blind_view_reveal_reasoning_then_one_decision_per_slot(rig, kstore, settings):
    assert "blind view first" in rig.tools.write_decision(decide()).errors[0].message
    assert "blind view first" in rig.tools.write_reasoning(reasoning(rig.state)).errors[0].message
    rig.tools.write_opinion(view())
    assert "could not be shown" in rig.tools.write_decision(decide()).errors[0].message
    assert "could not be shown" in rig.tools.write_reasoning(reasoning(rig.state)).errors[0].message, "before reveal"
    assert "already stored" in rig.tools.write_opinion(view()).errors[0].message
    rig.gateway.reveal(rig.state)
    assert "Write your reasoning first" in rig.tools.write_decision(decide()).errors[0].message
    assert rig.tools.write_reasoning(reasoning(rig.state)).status == "accepted"
    assert "already stored" in rig.tools.write_reasoning(reasoning(rig.state)).errors[0].message, "one per run"
    assert rig.tools.write_decision(decide()).status == "accepted"
    assert "one decision per run" in rig.tools.write_decision(decide("HOLD")).errors[0].message
    # a retry has a new root: the slot's decision still stands alone
    retry = make_rig(kstore, settings, state=make_state(run_id="run_01M5Z8ZZ00E4M2JBPP4EF0ZKYE",
                                                         as_of=shift(RUN_AT, minutes=40)))
    stage1(retry)
    reasoned(retry)
    assert "one decision per run" in retry.tools.write_decision(decide()).errors[0].message
    assert len(kstore.reader.records("decision")) == 1
    slots = RULES.run_slots_pkt
    assert wt.decisions_on(kstore.reader, "2026-10-27T18:59:59Z", slots)      # the 18:00 PKT slot, to 23:59 PKT
    assert wt.decisions_on(kstore.reader, "2026-10-27T12:59:59Z", slots) == []   # the 12:00 PKT slot
    assert wt.decisions_on(kstore.reader, "2026-10-28T07:00:00Z", slots) == []   # the next day's 12:00 PKT slot


def test_the_reasoning_is_stored_chained_with_its_receipt_and_pinned_in_the_snapshot(rig):
    finding = rig.gateway.dispatch("ask", {"producer": "news"})["digest"]["top"][0]["finding_id"]
    rig.gateway.dispatch("write_opinion", view())
    tool_input = reasoning(rig.state, evidence=[rig.state.read_ids[0], finding])   # a brief price, a news finding
    r = write(rig, "write_reasoning", tool_input)
    rec = rig.store.reader.record(r["record_id"])
    assert r["status"] == "accepted" and r["record_type"] == "reasoning" and r["record_id"].startswith("rsn_")
    assert r["hash"] == rec.hash == chain_hash(rec.prev_hash, rec.body) and r["prev_hash"] == rec.prev_hash
    assert validate(rec.body, "reasoning") == [] and rec.body["as_of"] == RUN_AT
    assert (rec.body["scenarios"], rec.body["premortem"]) == (tool_input["scenarios"], tool_input["premortem"])
    assert rec.body["blind_view_ref"] == rig.state.blind_report_id and rig.state.reasoning_id == rec.record_id
    assert rig.store.reader.records("receipt", where={"receipt_id": r["receipt_id"]})[0].body["receipt"] == r
    assert [e.type for e in rig.runlog.events][-2:] == ["reasoning", "tool_call"]
    d = rig.store.reader.record(rig.tools.write_decision(decide()).record_id).body
    assert rig.store.reader.record(d["snapshot_ref"]).body["reasoning_ref"] == rec.record_id
    assert rec.seq < rig.store.reader.record(d["decision_id"]).seq and verify_chain(rig.store.reader).ok


def _without_counter_argument(state):
    out = reasoning(state)
    del out["scenarios"][0]["counter_argument"]
    return out


@pytest.mark.parametrize("make, field, words", [
    (lambda st: reasoning(st, directions=("up", "down")), "scenarios", "the list is too short (minItems 3)"),
    (lambda st: reasoning(st, directions=("up", "flat", "up")), "scenarios", "No scenario has the TT-bar going down"),
    (lambda st: reasoning(st, directions=("down", "flat", "down")), "scenarios",
     "No scenario has the TT-bar going up"),
    (_without_counter_argument, "scenarios/0", "'counter_argument' is a required property"),
    (lambda st: reasoning(st, evidence=["obs_01M5Z80K90E4M2JBPP4EF0ZKYE"]), "scenarios/0/evidence",
     "Scenario 1 cites obs_01M5Z80K90E4M2JBPP4EF0ZKYE, which this run did not show you"),    # an invented handle
    (lambda st: reasoning(st, evidence=["the TT-bar price"]), "scenarios/0/evidence/0", "does not match"),
    (lambda st: reasoning(st, premise="x" * 201), "scenarios/0/premise", "is too long"),
])
def test_wrong_reasoning_is_refused_with_the_field_to_fix_and_counted(rig, make, field, words):
    rig.gateway.dispatch("write_opinion", view())
    a = write(rig, "write_reasoning", make(rig.state))
    assert a.get("status") != "accepted" and errs(a)[0]["code"] == "LLM_OUTPUT_INVALID"
    assert errs(a)[0]["field"] == field and words in errs(a)[0]["message"], errs(a)
    assert rig.state.reasoning_id is None and rig.state.rejected_writes == {"write_reasoning": 1}
    assert rig.store.reader.records("reasoning") == [] and rig.gateway.failures == 0


def test_two_resends_then_no_decision_agent(rig):
    g = rig.gateway
    write(rig, "write_opinion", view())
    for left in (2, 1, 0):
        assert write(rig, "write_opinion", view())["status"] == "rejected"
        assert g.resends_left("write_opinion") == left
    a = write(rig, "write_opinion", view())
    assert "No resends left" in a["problems"][0]["message"] and rig.state.rejected_writes == {"write_opinion": 3}
    assert g.resends_left("write_decision") == 2, "each write tool counts its own refusals"
    bad = write(rig, "write_decision", decide(tolas=0))
    assert "Resends left for write_decision: 2." in bad["problems"][-1]["message"]
    assert len(rig.store.reader.records("receipt", where={"status": "rejected"})) == 3, "every refused write is stored"


def test_a_buy_is_filled_at_the_stored_tt_bar_sell_plus_packing_with_its_snapshot(rig):
    reasoned(rig)
    tt = "gold.pk.rwp.tt_bar.tola_24k"
    rig.store.prices(shift(RUN_AT, minutes=1), overrides={(tt, "sell"): "430000", (tt, "buy"): "428800"})  # too late
    rig.clock.advance(minutes=4)
    r = rig.tools.write_decision(decide("BUY", 2))
    rec = rig.store.reader.record(r.record_id)
    d = rec.body
    assert r.status == "accepted" and r.record_id.startswith("dcn_") and validate(d, "decision") == []
    assert d["hash"] == rec.hash == r.hash and d["prev_hash"] == rec.prev_hash == r.prev_hash
    assert d["as_of"] == RUN_AT and d["written_at"] == shift(RUN_AT, minutes=4)
    sell = rig.store.reader.latest_observation("gold.pk.rwp.tt_bar.tola_24k", "sell", stored_by=RUN_AT)
    assert (d["action"], d["tolas"]) == ("BUY", 2) and d["fill"] == {
        "series": "gold.pk.rwp.tt_bar.tola_24k", "side": "sell", "price": "422156.00", "packing_per_tola": "2000.00",
        "amount": "848312.00", "observation_id": sell.observation_id}
    mc = {(m["name"], m["side"]): m["value"] for m in d["market_conditions"]}
    assert mc[("gold.pk.rwp.tt_bar.tola_24k", "buy")] == "420956.0000" and len(mc) == 5
    assert mc[("gold.world.spot.usd_oz", "spot")] == "4061.1600"
    snap = rig.store.reader.record(d["snapshot_ref"])
    assert snap.seq == rec.seq + 1 and snap.body["decision_hash"] == rec.hash
    assert snap.body["decision_id"] == r.record_id
    assert snap.body["decision_kind"] == "BUY" and snap.body["market_values"] == d["market_conditions"]
    assert rig.state.decision_id == r.record_id
    last = rig.runlog.events[-1]
    assert last.type == "decision" and (last.data["action"], last.data["tolas"]) == ("BUY", 2)


def test_a_sell_is_filled_at_the_tt_bar_buy_and_a_hold_has_no_fill(kstore, settings):
    full_run(kstore, settings, run_id=PREV_RUN_ID, as_of="2026-10-26T13:00:00Z", decision=decide("BUY", 2))
    d = kstore.reader.record(full_run(kstore, settings, decision=decide("SELL", 2)).state.decision_id).body
    assert d["fill"]["side"] == "buy" and d["fill"]["packing_per_tola"] == "0.00"
    assert d["fill"]["price"] == "420956.00" and d["fill"]["amount"] == "841912.00"
    hold = full_run(kstore, settings, run_id="run_01M62ZMR00E4M2JBPP4EF0ZKYE", as_of="2026-10-28T13:00:00Z",
                    decision=decide("HOLD", tolas=3))
    h = kstore.reader.record(hold.state.decision_id).body
    assert (h["action"], h["tolas"], h["fill"]) == ("HOLD", 0, None) and validate(h, "decision") == []


@pytest.mark.parametrize("decision, field, words", [
    (decide("BUY", 3), "tolas", "BUY 3 costs Rs 1,272,468: 3 × (TT-bar sell Rs 422,156 + Rs 2,000 packing), more "
                                "than the cash of Rs 1,000,000. The most you can buy is 2."),
    (decide("SELL", 1), "tolas", "You hold 0 tolas, so you can't sell 1."),
    (decide("BUY", None), "tolas", "BUY needs tolas: a whole number of at least 1."),
    (decide(reason="One. Two. Three."), "reason", "reason must be one or two sentences; yours has 3."),
])
def test_a_decision_that_cannot_be_filled_is_refused_in_plain_english(rig, decision, field, words):
    reasoned(rig)
    a = write(rig, "write_decision", decision)
    assert a["status"] == "rejected" and [(e["field"], e["message"]) for e in errs(a)] == [(field, words)]
    assert rig.state.decision_id is None and rig.store.reader.records("decision") == []


def test_no_fill_without_a_stored_tt_bar_price(kstore, settings):
    kstore.prices(skip=[("gold.pk.rwp.tt_bar.tola_24k", "buy")])
    rig = make_rig(kstore, settings)
    stage1(rig)
    reasoned(rig)
    assert "nothing can be filled" in rig.tools.write_decision(decide("HOLD")).errors[0].message


def test_a_failed_receipt_write_leaves_the_stored_decision_on_the_run(rig, monkeypatch):
    reasoned(rig)
    append = rig.tools.writer.append_records

    def fail_on_the_decision_receipt(pending):
        if pending[0].record_type == "receipt" and str(pending[0].body["record_id"]).startswith("dcn_"):
            raise OSError("the writer restarted")
        return append(pending)

    monkeypatch.setattr(rig.tools.writer, "append_records", fail_on_the_decision_receipt)
    assert "internal error" in errs(write(rig, "write_decision", decide()))[0]["message"]
    assert rig.gateway.failures == 1
    assert rig.state.decision_id == wt.decisions_on(rig.store.reader, RUN_AT, RULES.run_slots_pkt)[0].record_id
