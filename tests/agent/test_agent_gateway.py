from __future__ import annotations

import asyncio
import json

import jsonschema
import pytest

from goldpaper.agent import gateway as gw
from goldpaper.agent.gateway import Gateway
from goldpaper.knowledge.registries import PREDICTOR_TOOLS, predictor_tools

from kfixtures import PREV_RUN_ID, decide, full_run, make_rig, reasoning, seeded_rig, stage_events, view


def events(rig):
    return rig.store.reader.run_events(rig.state.cutoff.run_id)


def test_names_ids_and_the_build_fails_on_a_tool_not_on_the_list(registries):
    assert gw.tool_id("ask") == "mcp__gold__ask"
    assert gw.allowed_tool_ids() == tuple(f"mcp__gold__{n}" for n in PREDICTOR_TOOLS) + ("Skill",)
    with pytest.raises(ValueError):
        gw.tool_id("place_order")
    specs = predictor_tools(registries)
    extra = gw.ToolSpec("place_order", "write", "x", {"type": "object"})
    for bad in (specs + [extra], specs[:-1], specs + [specs[0]]):
        with pytest.raises(ValueError, match="exactly"):
            Gateway(state=None, readers=None, write_tools=None, runlog=None, tool_specs=bad, reveal=None)


def test_a_read_routes_to_the_readers_and_logs_a_tool_call(rig):
    a = rig.gateway.dispatch("ask", {"producer": "prices", "question": "today?"})
    ev = events(rig)[-1]
    assert a["digest"]["producer"]["name"] == "prices" and ev.type == "tool_call" and ev.data["answer"] == "ok"
    assert ev.data["input_hash"].startswith("sha256:") and "today?" not in json.dumps(ev.data)
    assert ev.data["reads"][0]["read"]["producer"] == "prices" and a["digest"]["report_id"] in ev.refs


def test_invalid_input_is_refused_before_anything_runs(rig):
    before = len(rig.store.reader.chain())
    for name, tool_input, field in [
        ("ask", {"producer": "broker"}, "producer"), ("ask", {"producer": "news", "as_of": "2030-01-01"}, None),
        ("get_report", {"report_id": "../../etc/passwd"}, "report_id"),
        ("get_report", {"report_id": "rpt_01M5Z870BGQJYZE13Y23CC08KX", "section": "secrets"}, "section"),
        ("write_decision", decide(price="400000"), None), ("write_decision", decide(tolas=0), "tolas"),
        ("write_decision", decide("SELL", 1.5), "tolas"), ("write_opinion", view(up="0.5"), "up"),
        ("write_opinion", "not an object", None),
        ("convert_units", {"value": 1.5, "from_unit": "tola", "to_unit": "gram", "kind": "amount"}, "value"),
        ("convert_currency", {"amount": "1", "from": "USD", "to": "EUR"}, "to")]:
        a = rig.gateway.dispatch(name, tool_input)
        assert a["problems"][0]["code"] == "LLM_OUTPUT_INVALID" and a["problems"][0]["field"] == field, (name, a)
    assert len(rig.store.reader.chain()) == before and rig.state.read_ids[-1].startswith("nws_")
    assert {e.data["answer"] for e in events(rig) if e.type == "tool_call"} == {"LLM_OUTPUT_INVALID"}


def test_a_too_long_text_names_the_limit_not_the_text(rig):
    long = "The rupee firmed. " * 19   # 342 characters
    msg = rig.gateway.dispatch("write_opinion", view(reason=long))["problems"][0]["message"]
    assert "the text is too long (342 characters; the limit is 300)" in msg and "rupee" not in msg


def test_an_unknown_tool_is_refused_and_counted_as_a_blocked_attempt(rig):
    a = rig.gateway.dispatch("place_order", {"side": "buy"})
    assert a["problems"][0]["code"] == "UNKNOWN_VALUE" and rig.state.blocked_tools == 1
    ev = events(rig)[-1]
    assert ev.type == "refusal" and ev.actor == "guardrail" and ev.data["tool"] == "place_order"
    assert rig.gateway.record_block("Bash") == 2


def test_refusals_and_failures_are_plain_answers_never_exceptions(kstore, settings, monkeypatch):
    prev = full_run(kstore, settings, run_id=PREV_RUN_ID, as_of="2026-10-26T13:00:00Z")
    kstore.prices()
    rig = make_rig(kstore, settings)
    g = rig.gateway
    a = g.dispatch("get_report", {"report_id": prev.state.blind_report_id})
    assert gw.is_refusal(a) and a["problems"][0]["code"] == "RECORD_LOCKED_UNTIL_BLIND"
    assert g.dispatch("get_finding", {"finding_id": "fnd_01M5Z80K90M4Y44N9C69NTYZYP"})["problems"][0]["code"] == \
        "NOT_AVAILABLE_AT_CUTOFF"
    monkeypatch.setattr(rig.readers, "ask", lambda *a: (_ for _ in ()).throw(RuntimeError("/var/lib/goldpaper db")))
    a = g.dispatch("ask", {"producer": "news"})
    assert a["problems"][0]["code"] == "SOURCE_FAILED" and "/var/lib" not in json.dumps(a) and g.failures == 1
    assert [e.data for e in events(rig) if e.type == "error"] == [{"tool": "ask", "error": "RuntimeError"}]


def test_the_blind_view_unlocks_and_reveals_stage_two_in_the_same_answer(kstore, settings, reference):
    prev = full_run(kstore, settings, run_id=PREV_RUN_ID, as_of="2026-10-26T13:00:00Z")
    rig = seeded_rig(kstore, settings)
    g = rig.gateway
    locked = g.dispatch("get_report", {"report_id": prev.state.blind_report_id})
    assert locked["problems"][0]["code"] == "RECORD_LOCKED_UNTIL_BLIND"
    assert g.dispatch("write_decision", decide())["status"] == "rejected", "no decision before the blind view"
    a = g.dispatch("write_opinion", view())
    assert a["receipt"]["status"] == "accepted" and a["stage2"].startswith("Stage 2")
    assert rig.state.blind_receipt_id == a["receipt"]["receipt_id"] and rig.state.revealed
    t = [e.type for e in events(rig)]
    assert t[-4:] == ["report", "blind_view", "tool_call", "reveal"] and t.count("blind_view") == 1
    assert events(rig)[-1].data["pack_hash"] == rig.state.stage2_pack_hash
    second = g.dispatch("write_opinion", view())
    assert second["status"] == "rejected" and "stage2" not in second
    assert "Tolas held: 1 (average cost Rs 424,156 a tola)" in a["stage2"], "yesterday's BUY 1"
    assert g.dispatch("get_report", {"report_id": prev.state.blind_report_id})["report"]["opinion_stage"] == "blind"
    assert "Write your reasoning first" in g.dispatch("write_decision", decide())["errors"][0]["message"]
    assert g.dispatch("write_reasoning", reasoning(rig.state))["status"] == "accepted"
    assert g.dispatch("write_decision", decide())["status"] == "accepted"
    staged = stage_events(rig.runlog)
    assert reference.stage_problems(staged, rig.state.gate_run()) == []
    lie = [dict(e, answer="ok") if e.get("answer") == "RECORD_LOCKED_UNTIL_BLIND" else e for e in staged]
    assert reference.stage_problems(lie, rig.state.gate_run()), "a locked read logged as 'ok' is caught"
    assert [r["status"] for r in g.receipts] == ["rejected", "accepted", "rejected", "rejected", "accepted", "accepted"]


def test_a_reveal_failure_is_reported_and_counted(rig):
    rig.gateway.reveal = lambda st: {}["boom"]
    a = rig.gateway.dispatch("write_opinion", view())
    assert a["receipt"]["status"] == "accepted" and a["stage2"] is None
    assert a["problems"][0]["code"] == "SOURCE_FAILED" and rig.gateway.failures == 1


def test_answer_codes_tool_results_and_quoted_news_for_the_archive(rig):
    assert gw.answer_code({"digest": {}, "problems": [{"code": "TRUNCATED"}]}) == "ok", "warnings are not a refusal"
    assert gw.answer_code({"contract": "receipt", "status": "rejected", "errors": [{"code": "X"}]}) == "X"
    assert gw.answer_code({"receipt": {"contract": "receipt", "status": "accepted"}, "stage2": "s"}) == "ok"
    r = gw.tool_result({"receipt": {"status": "accepted"}, "stage2": "Stage 2 text"})
    assert r["content"][1]["text"] == "Stage 2 text" and r["is_error"] is False
    assert gw.tool_result({"problems": [{"code": "RECORD_LOCKED_UNTIL_BLIND"}]})["is_error"] is True
    rig.gateway.dispatch("ask", {"producer": "news"})
    q = rig.gateway.quoted
    assert any("Rs1,300" in k for k in q) and all(m.startswith("[quoted news cut: ") for m in q.values())


def test_the_sdk_server_serves_exactly_the_predictor_tools_with_schemas_that_resolve(rig):
    from claude_agent_sdk._internal.sdk_mcp_bridge import SdkMcpBridge

    config = rig.gateway.sdk_server()
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}}

    async def call(*messages):
        bridge = SdkMcpBridge("gold", config["instance"])
        try:
            return [await bridge.handle(m) for m in (init, *messages)][1:]
        finally:
            await bridge.aclose()
    listed, called, bad = asyncio.run(call(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "ask", "arguments": {"producer": "prices"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "place_order", "arguments": {}}}))
    tools = listed["result"]["tools"]
    assert [t["name"] for t in tools] == list(PREDICTOR_TOOLS)
    assert all(t["_meta"]["anthropic/maxResultSizeChars"] == gw.MAX_RESULT_CHARS for t in tools)
    assert {t["name"] for t in tools if t["annotations"]["readOnlyHint"]} == set(PREDICTOR_TOOLS[:5])
    assert json.loads(called["result"]["content"][0]["text"])["digest"]["producer"]["name"] == "prices"
    assert bad["result"]["isError"] is True, "the SDK itself refuses a tool it does not serve"
    # the SDK checks the input against the served schema before our handler runs
    jsonschema.validate(view(), next(t["inputSchema"] for t in tools if t["name"] == "write_opinion"))
    jsonschema.validate(decide(), next(t["inputSchema"] for t in tools if t["name"] == "write_decision"))
