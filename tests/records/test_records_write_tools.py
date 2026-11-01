from __future__ import annotations

import pytest

from goldpaper.config import RULES
from goldpaper.contracts import chain_hash, validate
from goldpaper.records import write_tools as wt
from goldpaper.records.chain import verify_chain

from kfixtures import PREV_RUN_ID, RUN_AT, brief, decide, full_run, make_rig, make_state, reasoning, shift


def write(rig, tool, tool_input):
    """Call a write tool as the model does; returns the receipt@1 (or the problems of a refused input)."""
    a = rig.gateway.dispatch(tool, tool_input)
    return a.get("receipt") or a


def errs(answer):
    return answer.get("errors") or answer.get("problems")


def reasoned(rig):
    """The reasoning is stored: the decision may follow."""
    assert rig.tools.write_reasoning(reasoning(rig.state)).status == "accepted"


def test_sentences():
    for one in ("Gold should rise as the U.S. dollar weakens.", "Gold is up vs. the dollar.",
                "The TT-bar is Rs. 430,000 now.", "No full stop"):
        assert wt.sentences(one) == 1, one
    assert wt.sentences("World gold rose. The TT-bar follows late!") == 2
    assert wt.sentences("One. Two. Three.") == 3 and wt.sentences("  ") == 0


def test_the_order_is_reasoning_then_one_decision_per_slot(rig, kstore, settings):
    assert "Write your reasoning first" in rig.tools.write_decision(decide()).errors[0].message
    assert rig.tools.write_reasoning(reasoning(rig.state)).status == "accepted"
    assert "already stored" in rig.tools.write_reasoning(reasoning(rig.state)).errors[0].message, "one per run"
    assert rig.tools.write_decision(decide()).status == "accepted"
    assert "one decision per run" in rig.tools.write_decision(decide("HOLD")).errors[0].message
    # a retry has a new root: the slot's decision still stands alone
    retry = make_rig(kstore, settings, state=make_state(run_id="run_01M5Z8ZZ00E4M2JBPP4EF0ZKYE",
                                                         as_of=shift(RUN_AT, minutes=40)))
    brief(retry)
    reasoned(retry)
    assert "one decision per run" in retry.tools.write_decision(decide()).errors[0].message
    assert len(kstore.reader.records("decision")) == 1
    slots = RULES.run_slots_pkt
    assert wt.decisions_on(kstore.reader, "2026-10-27T18:59:59Z", slots)      # the 18:00 PKT slot, to 23:59 PKT
    assert wt.decisions_on(kstore.reader, "2026-10-27T12:59:59Z", slots) == []   # the 12:00 PKT slot
    assert wt.decisions_on(kstore.reader, "2026-10-28T07:00:00Z", slots) == []   # the next day's 12:00 PKT slot


def test_the_reasoning_is_stored_chained_with_its_receipt_and_pinned_in_the_snapshot(rig):
    finding = rig.gateway.dispatch("ask", {"producer": "news"})["digest"]["top"][0]["finding_id"]
    tool_input = reasoning(rig.state, evidence=[rig.state.read_ids[0], finding])   # a brief price, a news finding
    r = write(rig, "write_reasoning", tool_input)
    rec = rig.store.reader.record(r["record_id"])
    assert r["status"] == "accepted" and r["record_type"] == "reasoning" and r["record_id"].startswith("rsn_")
    assert r["hash"] == rec.hash == chain_hash(rec.prev_hash, rec.body) and r["prev_hash"] == rec.prev_hash
    assert validate(rec.body, "reasoning") == [] and rec.body["as_of"] == RUN_AT
    assert (rec.body["scenarios"], rec.body["premortem"]) == (tool_input["scenarios"], tool_input["premortem"])
    assert rig.state.reasoning_id == rec.record_id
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
    (lambda st: reasoning(st, evidence=["https://example.org/never-fetched"]), "scenarios/0/evidence",
     "Scenario 1 cites https://example.org/never-fetched, which this run did not show you"),        # not in the web log
    (lambda st: reasoning(st, evidence=["the TT-bar price"]), "scenarios/0/evidence/0", "does not match"),
    (lambda st: reasoning(st, premise="x" * 201), "scenarios/0/premise", "is too long"),
])
def test_wrong_reasoning_is_refused_with_the_field_to_fix_and_counted(rig, make, field, words):
    a = write(rig, "write_reasoning", make(rig.state))
    assert a.get("status") != "accepted" and errs(a)[0]["code"] == "LLM_OUTPUT_INVALID"
    assert errs(a)[0]["field"] == field and words in errs(a)[0]["message"], errs(a)
    assert rig.state.reasoning_id is None and rig.state.rejected_writes == {"write_reasoning": 1}
    assert rig.store.reader.records("reasoning") == [] and rig.gateway.failures == 0


def test_a_url_the_run_searched_or_fetched_is_evidence(rig):
    g = rig.gateway
    g.log_web("WebSearch", {"query": "gold price trend october 2026"}, {"query": "gold price trend october 2026",
              "results": [{"tool_use_id": "s1", "content": [{"title": "(Illustrative) Gold weekly",
                                                             "url": "https://example.org/gold-weekly"}]}]})
    g.log_web("WebFetch", {"url": "https://example.org/fed", "prompt": "What did the Fed say?"},
              {"url": "https://example.org/fed", "code": 200, "result": "(Illustrative) Rates held."})
    g.log_web("WebFetch", {"url": "https://example.org/blocked", "prompt": "x"}, error="HTTP 403")
    assert [w["urls"] for w in rig.state.web] == [["https://example.org/gold-weekly"], ["https://example.org/fed"], []]
    blocked = write(rig, "write_reasoning", reasoning(rig.state, evidence=["https://example.org/blocked"]))
    assert errs(blocked)[0]["field"] == "scenarios/0/evidence", "a page that failed to load was never read"
    r = write(rig, "write_reasoning", reasoning(rig.state, evidence=[rig.state.read_ids[0],
                                                                      "https://example.org/gold-weekly",
                                                                      "https://example.org/fed"]))
    assert r["status"] == "accepted"
    assert rig.store.reader.record(r["record_id"]).body["scenarios"][0]["evidence"][1:] == [
        "https://example.org/gold-weekly", "https://example.org/fed"]


def test_two_resends_then_no_decision_agent(rig):
    g = rig.gateway
    write(rig, "write_reasoning", reasoning(rig.state))
    for left in (2, 1, 0):
        assert write(rig, "write_reasoning", reasoning(rig.state))["status"] == "rejected"
        assert g.resends_left("write_reasoning") == left
    a = write(rig, "write_reasoning", reasoning(rig.state))
    assert "No resends left" in a["problems"][0]["message"] and rig.state.rejected_writes == {"write_reasoning": 3}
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
    brief(rig)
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
