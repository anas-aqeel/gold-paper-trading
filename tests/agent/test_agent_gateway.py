"""The gateway: exactly the predictor's tools, input schemas, the run log of every call, the blind-then-reveal step,
refusals and failures as plain answers, and the in-process SDK server (PHASE1 Readers, Guardrails; ARCHITECTURE T2)."""

from __future__ import annotations

import asyncio
import json

import pytest

from goldpaper.agent import gateway as gw
from goldpaper.agent.gateway import Gateway
from goldpaper.knowledge.registries import PREDICTOR_TOOLS, ToolSpec, predictor_tools
from goldpaper.records.runlog import RunLog


@pytest.fixture
def specs(registries):
    return predictor_tools(registries)


@pytest.fixture
def make_gateway(run_state, mem_store, frozen_clock, registries, calendar, settings, specs, doubles):
    def make(*, reveal="default", readers=None, write_tools=None):
        log = RunLog(run_id=run_state.cutoff.run_id, writer=mem_store, clock=frozen_clock)
        rd = readers or doubles.DoubleReaders(state=run_state, store=mem_store, writer=mem_store,
                                              registries=registries, calendar=calendar, clock=frozen_clock)
        wt = write_tools or doubles.DoubleWriteTools(state=run_state, store=mem_store, writer=mem_store,
                                                     registries=registries, calendar=calendar, rules=settings.rules,
                                                     settings=settings, clock=frozen_clock, provenance={}, runlog=log)
        briefs = doubles.BriefDoubles()
        rv = (lambda st: briefs.build_stage2(st, mem_store, calendar=calendar, rules=settings.rules,
                                             clock=frozen_clock)) if reveal == "default" else reveal
        return Gateway(state=run_state, readers=rd, write_tools=wt, runlog=log, tool_specs=specs, reveal=rv)
    return make


def events(mem_store, run_state):
    return mem_store.run_events(run_state.cutoff.run_id)


# ------------------------------------------------------------------ names and the allowlist

def test_names_ids_and_allowlist():
    assert gw.TOOL_NAMES == PREDICTOR_TOOLS
    assert gw.tool_id("ask") == "mcp__gold__ask"
    with pytest.raises(ValueError):
        gw.tool_id("place_order")
    ids = gw.allowed_tool_ids()
    assert ids == tuple(f"mcp__gold__{n}" for n in PREDICTOR_TOOLS) + ("Skill",)
    assert gw.bare_name("mcp__gold__write_prediction") == "write_prediction"
    assert gw.bare_name("mcp__evil__ask") == "mcp__evil__ask"


def test_the_build_fails_if_the_predictor_gets_a_tool_not_on_its_list(make_gateway, specs):
    extra = ToolSpec(name="place_order", kind="write", description="x", input_schema={"type": "object"},
                     returns="receipt@1")
    with pytest.raises(ValueError, match="exactly"):
        Gateway(state=None, readers=None, write_tools=None, runlog=None, tool_specs=specs + [extra])
    with pytest.raises(ValueError, match="missing"):
        Gateway(state=None, readers=None, write_tools=None, runlog=None, tool_specs=specs[:-1])
    with pytest.raises(ValueError):
        Gateway(state=None, readers=None, write_tools=None, runlog=None, tool_specs=specs + [specs[0]])


# ------------------------------------------------------------------ dispatch

def test_reads_route_to_the_readers_and_log_a_tool_call(make_gateway, mem_store, run_state):
    g = make_gateway()
    a = g.dispatch("ask", {"producer": "prices", "question": "today?"})
    assert a["digest"]["producer"]["name"] == "prices"
    assert g.readers.calls[-1] == ("ask", "prices", {"question": "today?"})   # producer is not passed on
    ev = events(mem_store, run_state)[-1]
    assert ev.type == "tool_call" and ev.data["tool"] == "ask" and ev.data["answer"] == "ok"
    assert ev.data["input_hash"].startswith("sha256:") and "today?" not in json.dumps(ev.data)
    assert ev.data["reads"][0]["read"]["producer"] == "prices"                # the gateway descriptor is logged
    assert a["digest"]["report_id"] in ev.refs


def test_invalid_input_is_refused_before_anything_runs(make_gateway, mem_store, run_state):
    g = make_gateway()
    a = g.dispatch("ask", {"producer": "broker"})
    assert a["problems"][0]["code"] == "LLM_OUTPUT_INVALID" and a["problems"][0]["field"] == "producer"
    a = g.dispatch("get_report", {"report_id": "../../etc/passwd"})
    assert a["problems"][0]["code"] == "LLM_OUTPUT_INVALID"
    a = g.dispatch("write_prediction", dict(call="BUY", target="1", stop="0", confidence=0.5,
                                            expected_net_return_pct="1", p_event=0.5, rationale="x",
                                            entry="400000"))   # a typed-in entry price is not even accepted
    assert a["problems"][0]["code"] == "LLM_OUTPUT_INVALID"
    a = g.dispatch("remember", "not an object")  # type: ignore[arg-type]
    assert a["problems"][0]["code"] == "LLM_OUTPUT_INVALID"
    assert g.readers.calls == [] and mem_store.stored == []
    assert [e.data["answer"] for e in events(mem_store, run_state)] == ["LLM_OUTPUT_INVALID"] * 4


def test_a_malformed_write_counts_against_the_two_resends(make_gateway, run_state):
    """The gateway refuses a write whose input breaks its schema before the write tools see it; that refusal counts
    like theirs (PHASE1: two resends, then 'no decision (agent)'), so a model can't loop on malformed writes."""
    g = make_gateway()
    bad = dict(call="BUY", target="1", stop="0", confidence=0.5, expected_net_return_pct="1", p_event=0.5,
               rationale="x", entry="400000")
    lefts = []
    for _ in range(3):
        a = g.dispatch("write_prediction", bad)
        assert a["problems"][0]["code"] == "LLM_OUTPUT_INVALID"
        lefts.append(g.write_tools.resends_left("write_prediction"))
    assert run_state.rejected_writes["write_prediction"] == 3 and lefts[-1] == 0
    assert "Resends left for write_prediction: 0." in a["problems"][-1]["message"]
    g.dispatch("remember", {"text": ""})                                  # remember is not a decision write
    assert "remember" not in run_state.rejected_writes


def test_unknown_tool_is_refused_and_counted_as_a_blocked_attempt(make_gateway, mem_store, run_state):
    g = make_gateway()
    a = g.dispatch("place_order", {"side": "buy"})
    assert a["problems"][0]["code"] == "UNKNOWN_VALUE"
    assert run_state.blocked_tools == 1
    ev = events(mem_store, run_state)[-1]
    assert ev.type == "refusal" and ev.actor == "guardrail" and ev.data["tool"] == "place_order"
    assert g.record_block("Bash") == 2 and run_state.blocked_tools == 2


def test_refusals_pass_through_as_problems_never_exceptions(make_gateway, mem_store, run_state):
    g = make_gateway()
    a = g.dispatch("get_report", {"report_id": "rpt_01M5Z870BGQJYZE13Y23CC08KX"})
    assert gw.is_refusal(a) and a["problems"][0]["code"] == "RECORD_LOCKED_UNTIL_BLIND"
    a = g.dispatch("get_finding", {"finding_id": "fnd_01M5Z80K90M4Y44N9C69NTYZYP"})
    assert a["problems"][0]["code"] == "NOT_AVAILABLE_AT_CUTOFF"
    assert [e.data["answer"] for e in events(mem_store, run_state)] == ["RECORD_LOCKED_UNTIL_BLIND",
                                                                        "NOT_AVAILABLE_AT_CUTOFF"]


def test_an_internal_failure_is_a_plain_answer_and_counted(make_gateway, mem_store, run_state):
    class Broken:
        last_reads: list = []

        def ask(self, producer, tool_input):
            raise RuntimeError("database is locked at /var/lib/goldpaper/store/live.sqlite3")

    g = make_gateway(readers=Broken())
    a = g.dispatch("ask", {"producer": "news"})
    assert a["problems"][0]["code"] == "SOURCE_FAILED"
    assert "/var/lib" not in json.dumps(a)                 # no internal detail reaches the model
    assert g.failures == 1
    types = [e.type for e in events(mem_store, run_state)]
    assert types == ["error", "tool_call"]
    assert events(mem_store, run_state)[0].data == {"tool": "ask", "error": "RuntimeError"}


def test_blind_view_unlocks_and_reveals_stage2_in_the_same_answer(make_gateway, mem_store, run_state, doubles,
                                                                  reference):
    g = make_gateway()
    assert g.dispatch("get_report", {"report_id": "rpt_01M5Z870BGQJYZE13Y23CC08KX"})["problems"]
    a = g.dispatch("write_opinion", {"stage": "blind", "output": doubles.VALID_OUTPUT})
    assert a["receipt"]["status"] == "accepted" and a["receipt"]["contract"] == "receipt"
    assert a["stage2"].startswith("Stage 2")
    assert run_state.blind_receipt_id == a["receipt"]["receipt_id"] and run_state.revealed
    types = [e.type for e in events(mem_store, run_state)]
    assert types == ["tool_call", "blind_view", "tool_call", "reveal"]   # write logged, then blind_view, then reveal
    reveal = events(mem_store, run_state)[-1]
    assert reveal.data["pack_hash"] == run_state.stage2_pack_hash
    # after the blind view nothing is locked
    assert "report" in g.dispatch("get_report", {"report_id": "rpt_01M5Z870BGQJYZE13Y23CC08KX"})
    assert g.dispatch("write_opinion", {"stage": "final", "output": doubles.VALID_OUTPUT})["status"] == "accepted"
    assert g.dispatch("write_prediction", doubles.VALID_CALL)["status"] == "accepted"
    # the stage order holds by the reference rule (tests/contract/reference.py)
    assert reference.stage_problems(g.runlog.stage_events(), run_state.gate_run()) == []
    assert [r["status"] for r in g.receipts] == ["accepted"] * 3


def test_a_second_blind_view_does_not_reveal_again(make_gateway, doubles):
    g = make_gateway()
    g.dispatch("write_opinion", {"stage": "blind", "output": doubles.VALID_OUTPUT})
    a = g.dispatch("write_opinion", {"stage": "blind", "output": doubles.VALID_OUTPUT})
    assert a["status"] == "rejected" and "stage2" not in a


@pytest.mark.parametrize("reveal", [None, "raise"])
def test_reveal_failure_is_reported_and_counted(make_gateway, doubles, reveal):
    def boom(st):
        raise RuntimeError("boom")
    g = make_gateway(reveal=boom if reveal == "raise" else None)
    a = g.dispatch("write_opinion", {"stage": "blind", "output": doubles.VALID_OUTPUT})
    assert a["receipt"]["status"] == "accepted" and a["stage2"] is None
    assert a["problems"][0]["code"] == "SOURCE_FAILED" and g.failures == 1


def test_answer_code_and_tool_result_shapes():
    assert gw.answer_code({"digest": {}, "problems": [{"code": "TRUNCATED"}]}) == "ok"   # warnings ≠ refusal
    assert gw.answer_code({"problems": [{"code": "NOT_AVAILABLE_AT_CUTOFF"}]}) == "NOT_AVAILABLE_AT_CUTOFF"
    assert gw.answer_code({"contract": "receipt", "status": "rejected", "errors": [{"code": "X"}]}) == "X"
    assert gw.answer_code({"receipt": {"contract": "receipt", "status": "accepted"}, "stage2": "s"}) == "ok"
    r = gw.tool_result({"receipt": {"status": "accepted"}, "stage2": "Stage 2 text"})
    assert [c["text"] for c in r["content"]][1] == "Stage 2 text" and r["is_error"] is False
    r = gw.tool_result({"problems": [{"code": "RECORD_LOCKED_UNTIL_BLIND"}]})
    assert r["is_error"] is True and json.loads(r["content"][0]["text"])["problems"]


def test_quoted_news_is_collected_for_the_archive_cut(make_gateway, doubles):
    g = make_gateway()
    g.dispatch("ask", {"producer": "news"})
    q = g.quoted_news()
    assert doubles.NEWS_TITLE in q and doubles.INJECTION in q
    assert all(m.startswith("[quoted news cut: fnd_") for m in q.values())


# ------------------------------------------------------------------ the SDK server

def _bridge_call(config, messages):
    from claude_agent_sdk._internal.sdk_mcp_bridge import SdkMcpBridge

    async def go():
        bridge = SdkMcpBridge("gold", config["instance"])
        try:
            return [await bridge.handle(m) for m in messages]
        finally:
            await bridge.aclose()
    return asyncio.run(go())


def test_sdk_server_lists_exactly_the_predictor_tools_and_routes_calls(make_gateway, mem_store, run_state):
    g = make_gateway()
    config = g.sdk_server()
    assert config["type"] == "sdk" and config["name"] == "gold"
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "test", "version": "0"}}}
    listed, called, bad = _bridge_call(config, [
        init,
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ask",
                                                                        "arguments": {"producer": "prices"}}},
    ])[1:] + _bridge_call(config, [init, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                          "params": {"name": "place_order", "arguments": {}}}])[1:]
    tools = listed["result"]["tools"]
    assert [t["name"] for t in tools] == list(PREDICTOR_TOOLS)
    assert all(t["_meta"]["anthropic/maxResultSizeChars"] == gw.MAX_RESULT_CHARS for t in tools)
    assert {t["name"] for t in tools if t["annotations"]["readOnlyHint"]} == set(gw.READ_TOOLS)
    body = json.loads(called["result"]["content"][0]["text"])
    assert body["digest"]["producer"]["name"] == "prices"
    assert called["result"]["isError"] is False
    assert bad["result"]["isError"] is True                  # the SDK itself refuses a tool it does not serve
    assert [e.data["tool"] for e in events(mem_store, run_state) if e.type == "tool_call"] == ["ask"]


def test_tool_schemas_are_normalised_so_every_ref_resolves(specs, make_gateway, doubles):
    """write_opinion nests the llm-output schema under 'output'; a '$ref': '#/definitions/...' resolves against the
    tool's ROOT. knowledge.registries hoists the definitions there (fixed at the source by the integrator), and the
    gateway's normalise_schema still hoists any nested block a later schema might bring. Both the raw spec and the
    gateway's copy are accepted by the SDK's own check (jsonschema.validate) for a valid opinion."""
    import jsonschema

    raw = next(s for s in specs if s.name == "write_opinion").input_schema
    doc = {"stage": "blind", "output": doubles.VALID_OUTPUT}
    jsonschema.validate(doc, raw)                                    # the source schema resolves every '$ref' now
    nested = {"type": "object", "properties": {"output": {"definitions": raw["definitions"],
                                                          **raw["properties"]["output"]}}}
    with pytest.raises(Exception):                                   # the old nested shape points nowhere
        jsonschema.validate({"output": doubles.VALID_OUTPUT},
                            {"type": "object", "properties": {"output": raw["properties"]["output"]}})
    assert gw.normalise_schema(nested)["definitions"] == raw["definitions"]
    g = make_gateway()
    fixed = g.schemas["write_opinion"]
    assert fixed == gw.normalise_schema(raw) and fixed["definitions"] == raw["definitions"]
    jsonschema.validate(doc, fixed)                                  # what the SDK runs before our handler
    assert "definitions" in fixed and "definitions" not in fixed["properties"]["output"]
    bad = json.loads(json.dumps(doc))
    bad["output"]["view"]["confidence"] = {"level": "certain", "basis": "x"}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, fixed)
    with pytest.raises(ValueError):
        gw.normalise_schema({"properties": {"a": {"definitions": {"x": {"type": "string"}}},
                                            "b": {"definitions": {"x": {"type": "number"}}}}})
