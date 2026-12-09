from __future__ import annotations

import pytest

from goldpaper.config import RULES
from goldpaper.contracts import chain_hash, validate
from goldpaper.records import write_tools as wt
from goldpaper.records.chain import verify_chain

from kfixtures import (PREV_RUN_ID, RUN_AT, RUN_ID, as_critic, brief, costed, critique, decide, fetched, full_run,
                       make_rig, make_state, ok, reasoning, ready, shift, stage_events, view)


def write(rig, tool, tool_input):
    """Call a session 1 write tool as the model does; returns the receipt@1 (or the problems of a refused input)."""
    a = rig.gateway.dispatch(tool, tool_input)
    return a.get("receipt") or a


def errs(answer):
    return answer.get("errors") or answer.get("problems")


def first(r):
    return r.errors[0].message


def test_sentences():
    for one in ("Gold should rise as the U.S. dollar weakens.", "Gold is up vs. the dollar.",
                "The TT-bar is Rs. 430,000 now.", "No full stop"):
        assert wt.sentences(one) == [one], one
    assert wt.sentences(" World gold rose. The TT-bar follows late!") == ["World gold rose.",
                                                                          "The TT-bar follows late!"]
    assert len(wt.sentences("One. Two. Three.")) == 3 and wt.sentences("  ") == []


def test_the_order_is_reasoning_draft_critique_final_then_one_decision_per_slot(rig, kstore, settings, reference):
    t, st = rig.tools, rig.state
    fetched(st)
    costed(rig, 1)
    for r in (t.write_decision(decide()), t.write_view(view())):
        assert "Write your reasoning first" in first(r)
    assert first(as_critic(rig, critique())) == "There is no view waiting for a critique."
    ok(t.write_reasoning(reasoning(st)))
    for r in (t.write_reasoning(reasoning(st)), t.write_view(view("final")), t.write_decision(decide())):
        assert "Your reasoning is stored; write your draft view next" in first(r)
    ok(t.write_view(view()))
    for r in (t.write_view(view()), t.write_view(view("final")), t.write_decision(decide())):
        assert "The critic reviews your latest view next" in first(r)
    assert first(t.write_critique(critique())) == "The predictor cannot use write_critique."
    st.role = "critic"
    for r in (t.write_view(view("final")), t.write_decision(decide()), t.write_reasoning(reasoning(st))):
        assert first(r).startswith("The critic cannot use write_"), "the critic writes no view, decision or reasoning"
    st.role = "predictor"
    ok(as_critic(rig, critique()))
    assert first(as_critic(rig, critique())) == "There is no view waiting for a critique."
    for r in (t.write_decision(decide()), t.write_view(view())):
        assert "answer it in your final view next" in first(r)
    ok(t.write_view(view("final")))
    ok(t.write_decision(decide()))
    for r in (t.write_decision(decide("HOLD")), t.write_view(view("final")), t.write_reasoning(reasoning(st))):
        assert "one decision per run" in first(r)
    assert [wt.write_stage(w) for w in st.writes] == ["reasoning", "draft", "critique", "final", "decision"]
    assert reference.stage_problems(stage_events(rig.runlog), st.gate_run()) == []
    assert len(kstore.reader.records("receipt", where={"status": "rejected"})) == 19, "every refused write is stored"
    # a retry has a new root: the slot's decision still stands alone
    retry = make_rig(kstore, settings, state=make_state(run_id="run_01M5Z8ZZ00E4M2JBPP4EF0ZKYE",
                                                         as_of=shift(RUN_AT, minutes=40)))
    brief(retry)
    ready(retry)
    assert f"This slot's decision is already stored: {kstore.reader.records('decision')[0].record_id}, by run " \
        f"{RUN_ID} at 27 Oct 2026, 18:00 PKT; there is one decision per run slot." == \
        first(retry.tools.write_decision(decide())), "it names the other run"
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
    assert rig.state.reasoning_id == rec.record_id and rig.state.writes[0]["record_id"] == rec.record_id
    assert rig.store.reader.records("receipt", where={"receipt_id": r["receipt_id"]})[0].body["receipt"] == r
    assert [e.type for e in rig.runlog.events][-2:] == ["reasoning", "tool_call"]
    fetched(rig.state)
    costed(rig, 1)
    ok(rig.tools.write_view(view()))
    ok(as_critic(rig, critique()))
    ok(rig.tools.write_view(view("final")))
    d = rig.store.reader.record(rig.tools.write_decision(decide()).record_id).body
    assert rig.store.reader.record(d["snapshot_ref"]).body["reasoning_ref"] == rec.record_id
    assert rec.seq < rig.store.reader.record(d["decision_id"]).seq and verify_chain(rig.store.reader).ok


def test_a_number_in_the_pre_mortem_needs_a_source_like_one_in_the_view(rig):
    """The pre-mortem reaches the owner's message ('What would change its mind'), so its numbers are checked too."""
    told = reasoning(rig.state)
    told["premortem"]["would_reverse_if"] = "(Illustrative) World spot closes above $4,135."
    assert "$4,135: no answer, page, record or brief" in first(rig.tools.write_reasoning(told))


def test_a_refused_figure_only_re_rounded_is_told_so(rig):
    """Live 9 Dec: a pass lost its last resend on Rs 7,735 then Rs 7,734; the second refusal says why it can't pass."""
    told = reasoning(rig.state)
    told["premortem"]["would_reverse_if"] = "(Illustrative) World spot closes above $4,135."
    assert "You wrote this figure before" not in first(rig.tools.write_reasoning(told))
    told["premortem"]["would_reverse_if"] = "(Illustrative) World spot closes above $4,134."
    assert "You wrote this figure before" in first(rig.tools.write_reasoning(told))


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
    assert g.resends_left("write_view") == 2, "each write tool counts its own refusals"
    bad = write(rig, "write_view", view(stage="blind"))
    assert "Resends left for write_view: 2." in bad["problems"][-1]["message"]
    assert len(rig.store.reader.records("receipt", where={"status": "rejected"})) == 3, "every refused write is stored"


def test_a_buy_is_filled_at_the_stored_tt_bar_sell_plus_packing_with_its_snapshot(rig):
    ready(rig, "BUY", 2)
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
    assert d["view_ref"] == rig.tools.latest_view()["report_id"] and d["contested"] is False
    mc = {(m["name"], m["side"]): m["value"] for m in d["market_conditions"]}
    assert mc[("gold.pk.rwp.tt_bar.tola_24k", "buy")] == "420956.0000" and len(mc) == 5
    assert mc[("gold.world.spot.usd_oz", "spot")] == "4061.1600"
    snap = rig.store.reader.record(d["snapshot_ref"])
    assert snap.seq == rec.seq + 1 and snap.body["decision_hash"] == rec.hash
    assert snap.body["decision_id"] == r.record_id
    assert snap.body["decision_kind"] == "BUY" and snap.body["market_values"] == d["market_conditions"]
    assert rig.state.decision_id == r.record_id and rig.state.writes[-1]["record_id"] == r.record_id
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


def test_a_reason_may_run_to_three_short_sentences(rig):
    """Fix 0.9.5: five runs in a row wrote a short first sentence and were refused at three."""
    ready(rig, "BUY", 1)
    ok(rig.tools.write_decision(decide(reason="We buy a tola. The dollar slides. The bar follows.")))


@pytest.mark.parametrize("decision, field, words", [
    (decide("BUY", None), "tolas", "BUY needs tolas: a whole number of at least 1."),
    (decide(reason="One. Two. Three. Four."), "reason", "reason must be one to three short sentences; yours has 4."),
    (decide("BUY", 2), "action", "proposes BUY 1; the decision must match it."),
    (decide("HOLD"), "action", "proposes BUY 1; the decision must match it."),
])
def test_a_decision_unlike_the_final_view_is_refused_in_plain_english(rig, decision, field, words):
    ready(rig, "BUY", 1)
    r = rig.tools.write_decision(decision)
    assert r.status == "rejected" and [(e.field, e.message) for e in r.errors][0][0] == field
    assert words in r.errors[0].message
    assert rig.state.decision_id is None and rig.store.reader.records("decision") == []


def test_a_failed_receipt_write_leaves_the_stored_decision_on_the_run(rig, monkeypatch):
    ready(rig)
    append = rig.tools.writer.append_records

    def fail_on_the_decision_receipt(pending):
        if pending[0].record_type == "receipt" and str(pending[0].body["record_id"]).startswith("dcn_"):
            raise OSError("the writer restarted")
        return append(pending)

    monkeypatch.setattr(rig.tools.writer, "append_records", fail_on_the_decision_receipt)
    g = rig.gateway_for("predictor_2")
    assert "internal error" in errs(g.dispatch("write_decision", decide()))[0]["message"]
    assert g.failures == 1
    assert rig.state.decision_id == wt.decisions_on(rig.store.reader, RUN_AT, RULES.run_slots_pkt)[0].record_id
