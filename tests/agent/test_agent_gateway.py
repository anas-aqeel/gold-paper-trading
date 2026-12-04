from __future__ import annotations

import asyncio
import json
import re

import jsonschema
import pytest

from goldpaper.agent import gateway as gw
from goldpaper.agent.gateway import Gateway
from goldpaper.knowledge.registries import SESSION_TOOLS, session_tools

from kfixtures import (WEB_URL, as_critic, brief, critique, decide, fetched, make_rig, make_state, objection, ok,
                       reasoned, reasoning, seeded_rig, stage_events, view)

TT = "gold.pk.rwp.tt_bar.tola_24k"


def events(rig):
    return rig.store.reader.run_events(rig.state.cutoff.run_id)


def test_names_ids_and_the_build_fails_on_a_tool_not_on_the_list(registries):
    assert "mcp__predictor__ask" in gw.gold_tool_ids("predictor_1")
    assert gw.gold_tool_ids("critic") == tuple(f"mcp__critic__{n}" for n in SESSION_TOOLS["critic"])
    for session, name in (("predictor_1", "place_order"), ("critic", "write_view"), ("critic", "write_decision"),
                          ("predictor_1", "write_critique"), ("predictor_1", "write_decision"),
                          ("predictor_2", "write_reasoning")):
        assert f"mcp__{gw.role_of(session)}__{name}" not in gw.gold_tool_ids(session)
    extra = gw.ToolSpec("place_order", "write", "x", {"type": "object"})
    for session in SESSION_TOOLS:
        specs = session_tools(registries, session)
        others = [x for x in session_tools(registries, "predictor_2") if x.name not in SESSION_TOOLS[session]]
        for bad in (specs + [extra], specs[:-1], specs + [specs[0]], specs[:-1] + others[:1]):
            with pytest.raises(ValueError, match="exactly"):
                Gateway(session=session, state=None, readers=None, write_tools=None, runlog=None, tool_specs=bad,
                        clock=None)


def test_a_read_routes_to_the_readers_and_logs_a_tool_call(rig):
    a = rig.gateway.dispatch("ask", {"producer": "prices", "question": "today?"})
    ev = events(rig)[-1]
    assert a["digest"]["producer"]["name"] == "prices" and ev.type == "tool_call" and ev.data["answer"] == "ok"
    assert ev.data["input_hash"].startswith("sha256:") and "today?" not in json.dumps(ev.data)
    assert ev.data["reads"][0]["read"]["producer"] == "prices" and a["digest"]["report_id"] in ev.refs


def test_invalid_input_is_refused_before_anything_runs(rig):
    before, shown = len(rig.store.reader.chain()), list(rig.state.read_ids)
    session = {"write_decision": "predictor_2", "write_critique": "critic"}
    for name, tool_input, field in [
        ("ask", {"producer": "broker"}, "producer"), ("ask", {"producer": "news", "as_of": "2030-01-01"}, "as_of"),
        ("get_report", {"report_id": "../../etc/passwd"}, "report_id"),
        ("get_report", {"report_id": "rpt_01M5Z870BGQJYZE13Y23CC08KX", "section": "secrets"}, "section"),
        ("write_decision", decide(price="400000"), "price"), ("write_decision", decide(tolas=0), "tolas"),
        ("write_decision", decide("SELL", 1.5), "tolas"), ("price_history", {"series": TT, "days": 366}, "days"),
        ("news_history", {"days": 121}, "days"), ("write_reasoning", "not an object", None),
        ("convert_units", {"value": 1.5, "from_unit": "tola", "to_unit": "gram", "kind": "amount"}, "value"),
        ("convert_currency", {"amount": "1", "from": "USD", "to": "EUR"}, "to"),
        ("write_view", view(stage="blind"), "stage"), ("write_view", view(tolas="2 at Rs 1"), "proposed/tolas"),
        ("write_critique", {"objections": [], "checks": "all pass"}, "checks"),
        ("move_odds", {"series": "tt_bar_buy", "days": 7, "move_pct": 3.0}, "move_pct"),
        ("remaining_move_after_costs", {"tolas": 1, "scenarios": [{"price": "1", "chance": 0.5}], "horizon": "days"},
         "scenarios/0/chance")]:
        a = rig.gateway_for(session.get(name, "predictor_1")).dispatch(name, tool_input)
        assert a["problems"][0]["code"] == "LLM_OUTPUT_INVALID" and a["problems"][0]["field"] == field, (name, a)
    assert len(rig.store.reader.chain()) == before and rig.state.read_ids == shown, "only the brief's ids"
    assert {e.data["answer"] for e in events(rig) if e.type == "tool_call"} == {"LLM_OUTPUT_INVALID"}


def test_a_too_long_text_names_the_limit_not_the_text(rig):
    long = "The rupee firmed. " * 25   # 450 characters
    msg = rig.gateway_for("predictor_2").dispatch("write_decision", decide(reason=long))["problems"][0]["message"]
    assert "the text is too long (450 characters; the limit is 400)" in msg and "rupee" not in msg


def test_an_unknown_tool_is_refused_and_counted_as_a_blocked_attempt(rig):
    a = rig.gateway.dispatch("place_order", {"side": "buy"})
    assert a["problems"][0]["code"] == "UNKNOWN_VALUE" and rig.state.blocked_tools == 1
    ev = events(rig)[-1]
    assert ev.type == "refusal" and ev.actor == "guardrail" and ev.data["tool"] == "place_order"
    assert rig.gateway.record_block("Bash") == 2
    critic = rig.gateway_for("critic")   # the critic writes no view or decision; the predictor no critique
    for g, name in ((critic, "write_view"), (critic, "write_decision"), (rig.gateway, "write_critique")):
        assert g.dispatch(name, {})["problems"][0]["code"] == "UNKNOWN_VALUE"
    assert rig.state.blocked_tools == 5 and rig.store.reader.records("report") == []


def test_refusals_and_failures_are_plain_answers_never_exceptions(rig, monkeypatch):
    g = rig.gateway
    assert g.dispatch("get_finding", {"finding_id": "fnd_01M5Z80K90M4Y44N9C69NTYZYP"})["problems"][0]["code"] == \
        "NOT_AVAILABLE_AT_CUTOFF"
    monkeypatch.setattr(rig.readers, "ask", lambda *a: (_ for _ in ()).throw(RuntimeError("/var/lib/goldpaper db")))
    a = g.dispatch("ask", {"producer": "news"})
    assert a["problems"][0]["code"] == "SOURCE_FAILED" and "/var/lib" not in json.dumps(a) and g.failures == 1
    assert [e.data for e in events(rig) if e.type == "error"] == [{"tool": "ask", "error": "RuntimeError"}]


def test_history_reads_then_the_reasoning_then_one_decision(rig, reference):
    g = rig.gateway
    h = g.dispatch("price_history", {"series": TT, "days": 30})
    assert [r[1] for r in h["rows"]] == ["buy", "sell"] and h["rows"][0][6] in rig.state.read_ids
    n = g.dispatch("news_history", {"days": 30, "query": "gold"})
    assert n["count"] == 1 and n["items"][0]["item_id"] in rig.state.read_ids
    assert {e.data["reads"][0]["read"]["tool"] for e in events(rig) if e.type == "tool_call"} == {"price_history",
                                                                                                  "news_history"}
    two = rig.gateway_for("predictor_2")
    assert "Write your reasoning first" in two.dispatch("write_decision", decide())["errors"][0]["message"]
    assert g.dispatch("write_reasoning", reasoning(rig.state, evidence=[h["rows"][0][6]]))["status"] == "accepted"
    assert reference.stage_problems(stage_events(rig.runlog), rig.state.gate_run()) == []
    assert [r["status"] for r in two.receipts + g.receipts] == ["rejected", "accepted"]


def test_numbers_answers_and_web_results_show_go_into_the_run(rig):
    g = rig.gateway
    g.dispatch("convert_units", {"value": "1", "from_unit": "tola", "to_unit": "gram", "kind": "amount"})
    g.log_web("WebFetch", {"url": WEB_URL, "prompt": "p"}, {"url": WEB_URL, "result": "(Illustrative) Up 2.75%."})
    g.log_web("WebFetch", {"url": "https://example.org/x", "prompt": "p"}, error="HTTP 403 after 9876 bytes")
    assert {"11.6638038", "2.75"} <= rig.state.numbers and "9876" not in rig.state.numbers


REFUSED = "Rs 512,345: no answer, page, record or brief of this run shows it (your tool input does not count)"


def test_no_number_comes_from_a_write_or_the_echo_of_its_own_input(rig):
    """The reasoning's text is checked like the view's (its pre-mortem reaches the owner's message); a refusal echoing
    an unfound number, a conversion echoing its typed value (7920 t139) and a page echoing its prompt (even one that
    states it: the summariser answers the prompt) add nothing to the run's numbers: the same claim stays refused."""
    g, claim = rig.gateway, "(Illustrative) The TT-bar rose Rs 512,345."
    fetched(rig.state)
    assert g.dispatch("write_reasoning", reasoning(rig.state, premise=claim))["errors"][0]["message"].startswith(
        REFUSED)
    typed = {"value": "512345", "from_unit": "tola", "to_unit": "tola", "kind": "price_per_unit"}
    assert g.dispatch("convert_units", typed)["result"] == "512345"
    g.log_web("WebFetch", {"url": WEB_URL, "prompt": "Is it Rs 512,345?"},
              {"url": WEB_URL, "result": "(Illustrative) The page says Rs 512,345."})
    assert "512345" not in rig.state.numbers
    assert g.dispatch("write_reasoning", reasoning(rig.state, premise=claim))["errors"][0]["message"].startswith(
        REFUSED)


def test_the_analysts_own_scenario_and_level_prices_may_be_quoted(rig, monkeypatch):
    """Review (Stage 8): remaining_move_after_costs' scenario prices and bracket_odds' target and stop are the
    analyst's own prices, like levels: an asymmetry line quoting one is accepted in the draft and in session 2's
    final, a pre-mortem quoting a checked level too."""
    g, two = rig.gateway, rig.gateway_for("predictor_2")
    fetched(rig.state)
    prices = [{"price": "431000", "chance": "0.5"}, {"price": "420956", "chance": "0.3"},
              {"price": "410000", "chance": "0.2"}]
    out = g.dispatch("remaining_move_after_costs", {"tolas": 1, "scenarios": prices, "horizon": "days"})
    line = f"(Illustrative) Up to Rs 431,000 (50%) nets Rs {int(out['scenarios'][0]['bought_pkr']):,} after costs."
    monkeypatch.setattr(rig.readers, "bracket_odds", lambda target, stop, entry=None: {"target": target, "stop": stop})
    g.dispatch("bracket_odds", {"target": "441000", "stop": "405000"})
    told = reasoning(rig.state)
    told["premortem"]["would_reverse_if"] = "(Illustrative) The TT-bar buy breaks below Rs 405,000 before Rs 441,000."
    assert g.dispatch("write_reasoning", told)["status"] == "accepted"
    proposed = {"action": "BUY", "tolas": 1, "asymmetry": line}
    assert g.dispatch("write_view", view(proposed=proposed))["status"] == "accepted"
    ok(as_critic(rig, critique()))
    assert two.dispatch("write_view", view("final", proposed=proposed))["status"] == "accepted"


def test_an_ids_days_since_or_urls_digits_are_no_typed_figure(rig, kstore, settings):
    """Review (Stage 8): the echo rule drops only what the model typed as a figure. An article whose figure shares a
    digit run with its own id, and a page whose figure is in its URL, still show it; a URL's digits alone show none."""
    assert gw.typed({"item_id": "nws_01M5Z80K90E4M2JBPP4EF0ZKYE", "days": 365, "since": "2026-11-01",
                     "url": "https://example.org/illustrative/gold-hits-4100", "value": "512345"}) == {"512345"}
    item = kstore.news("(Illustrative) Gold outlook", categories=("gold",))
    run = max(re.findall(r"\d{2,}", item.item_id), key=len)
    two = make_rig(kstore, settings, article_text=lambda i: f"(Illustrative) Gold fell ${run} an ounce this week.")
    brief(two)
    two.state.numbers.discard(run)
    two.gateway.dispatch("read_news", {"item_id": item.item_id})
    assert run in two.state.numbers, (item.item_id, run)
    for url, page, shown in (("https://example.org/illustrative/gold-hits-4100", "Gold hit $4,100 an ounce.", "4100"),
                             ("https://example.org/illustrative/note-7777", "Gold was steady.", None)):
        rig.gateway.log_web("WebFetch", {"url": url, "prompt": "What happened?"}, {"url": url, "result": page})
        assert ("4100" in rig.state.numbers, "7777" in rig.state.numbers) == (True, False), url


def test_a_critiques_numbers_never_count(rig):
    """Review (Stage 8): write_critique checks no numbers, so its text lends none to session 2, which re-derives a
    figure with a tool if it wants one."""
    reasoned(rig)
    ok(rig.tools.write_view(view()))
    o = objection("C4", "major", statement="(Illustrative) The dip level should be Rs 413,777, not Rs 410,000.")
    cid = ok(as_critic(rig, critique(o))).record_id
    assert "report" in rig.gateway_for("predictor_2").dispatch("get_report", {"report_id": cid})
    assert "413777" not in rig.state.numbers


def test_a_record_read_back_lends_its_numbers_to_the_reader(rig, kstore, settings):
    """Stage 8: every stored record passed this check when written, so its numbers count once it is read with
    get_report (a specialist's Report, a view, the reasoning; AJS2, CDTS and HJHQ refused them)."""
    rig.gateway.log_web("WebFetch", {"url": WEB_URL, "prompt": "p"},
                        {"url": WEB_URL, "result": "(Illustrative) The TT-bar rose Rs 512,345."})
    claim = "(Illustrative) The TT-bar rose Rs 512,345."
    assert rig.gateway.dispatch("write_reasoning", reasoning(rig.state, premise=claim))["status"] == "accepted"
    two = make_rig(kstore, settings, state=make_state())
    two.state.read_ids.extend(rig.state.read_ids)
    two.state.reasoning_id = rig.state.reasoning_id   # session 2: after the reasoning (Stage 17: a fresh view first)
    assert "512345" not in two.state.numbers
    assert "reasoning" in two.gateway_for("predictor_2").dispatch("get_report", {"report_id": rig.state.reasoning_id})
    assert "512345" in two.state.numbers


def test_each_write_has_its_own_two_resends(rig):
    """Refusals count per write until one is accepted: the final view gets two resends of its own."""
    g = rig.gateway
    for _ in range(2):
        assert g.dispatch("write_reasoning", reasoning(rig.state, directions=("up", "flat", "up")))["status"] == \
            "rejected"
    assert g.resends_left("write_reasoning") == 1
    assert g.dispatch("write_reasoning", reasoning(rig.state))["status"] == "accepted"
    assert "write_reasoning" not in rig.state.rejected_writes and g.resends_left("write_reasoning") == 2


def test_answer_codes_tool_results_and_quoted_news_for_the_archive(rig):
    assert gw.answer_code({"digest": {}, "problems": [{"code": "TRUNCATED"}]}) == "ok", "warnings are not a refusal"
    assert gw.answer_code({"contract": "receipt", "status": "rejected", "errors": [{"code": "X"}]}) == "X"
    r = gw.tool_result({"contract": "receipt", "status": "accepted"})
    assert [json.loads(c["text"]) for c in r["content"]] == [{"contract": "receipt", "status": "accepted"}]
    assert r["is_error"] is False and gw.tool_result({"problems": [{"code": "X"}]})["is_error"] is True
    for name, tool_input in (("news_history", {"days": 30}), ("ask", {"producer": "news"})):
        rig.gateway.quoted.clear()
        rig.gateway.dispatch(name, tool_input)
        q = rig.gateway.quoted
        assert any("Rs1,300" in k for k in q) and all(m.startswith("[quoted news cut: nws_" if name == "news_history"
                                                                  else "[quoted news cut: ") for m in q.values())


@pytest.mark.parametrize("session", list(SESSION_TOOLS))
def test_the_sdk_server_is_named_by_role_and_serves_exactly_its_tools(rig, session):
    from claude_agent_sdk._internal.sdk_mcp_bridge import SdkMcpBridge

    g = rig.gateway_for(session)
    config = g.sdk_server()
    assert config["name"] == gw.role_of(session)
    listed = asyncio.run(_list(SdkMcpBridge(config["name"], config["instance"])))["result"]["tools"]
    assert [t["name"] for t in listed] == list(SESSION_TOOLS[session])
    assert {t["name"] for t in listed if not t["annotations"]["readOnlyHint"]} == {
        n for n in SESSION_TOOLS[session] if n.startswith("write_")}


async def _list(bridge):
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}}
    try:
        await bridge.handle(init)
        return await bridge.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    finally:
        await bridge.aclose()


def test_the_sdk_server_answers_calls_with_schemas_that_resolve(rig):
    from claude_agent_sdk._internal.sdk_mcp_bridge import SdkMcpBridge

    config = rig.gateway.sdk_server()
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}}

    async def call(*messages):
        bridge = SdkMcpBridge("predictor", config["instance"])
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
    assert all(t["_meta"]["anthropic/maxResultSizeChars"] == gw.MAX_RESULT_CHARS for t in tools)
    assert json.loads(called["result"]["content"][0]["text"])["digest"]["producer"]["name"] == "prices"
    assert bad["result"]["isError"] is True, "the SDK itself refuses a tool it does not serve"
    # the SDK checks the input against the served schema before our handler runs
    schemas = {t["name"]: t["inputSchema"] for t in tools}
    jsonschema.validate({"series": TT, "days": 90}, schemas["price_history"])
    jsonschema.validate(view(), schemas["write_view"])


def test_an_id_shown_nested_in_an_answer_may_be_cited_and_is_not_read(kstore, settings):
    """Live census (4 Dec): the news Report's item id, only nested in get_report's answer (not one of its report,
    finding, metric or evidence ids), may be cited; it is not read for that. An id never shown is still refused."""
    rig = seeded_rig(kstore, settings, shown=False)
    g = rig.gateway
    digest = g.dispatch("ask", {"producer": "news"})
    shown = json.dumps(g.dispatch("get_report", {"report_id": digest["digest"]["report_id"]}))
    (nested,) = set(re.findall(r"nws_[0-9A-HJKMNP-TV-Z]{26}", shown))
    assert nested not in json.dumps(digest) and nested not in rig.state.read_ids + list(rig.state.opened)
    refused = g.dispatch("write_reasoning", reasoning(rig.state, evidence=["obs_01M8ZV26M82ESDBJVDB39WEMR8"]))
    assert "obs_01M8ZV26M82ESDBJVDB39WEMR8, which this run did not show you" in json.dumps(refused)
    assert g.dispatch("write_reasoning", reasoning(rig.state, evidence=[nested]))["status"] == "accepted"


def test_a_repeated_id_is_stored_once_in_its_order(rig):
    """Live census (4 Dec): [a, b, a] was refused as non-unique before our handler ran; it is stored as [a, b]."""
    a, b = rig.state.read_ids[:2]
    r = rig.gateway.dispatch("write_reasoning", reasoning(rig.state, evidence=[a, b, a]))
    assert rig.store.reader.record(r["record_id"]).body["scenarios"][0]["evidence"] == [a, b]
