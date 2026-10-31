"""The predictor's Phase 1 toolbox, generated from producers.json (PHASE1 Registries, Guardrails: the build fails if
the predictor is given a tool not on its list)."""

from __future__ import annotations

import copy
import json

import pytest
from jsonschema import Draft7Validator

from goldpaper.contracts import Registries, load_schema
from goldpaper.knowledge import registries as kr


def test_tools_are_exactly_the_phase_one_list_in_order(registries):
    specs = kr.predictor_tools(registries)
    assert tuple(s.name for s in specs) == kr.PREDICTOR_TOOLS
    assert [s.kind for s in specs] == ["ask", "read", "read", "read", "write", "write", "write"]
    assert [s.returns for s in specs] == ["digest@1", "report@1", "report@1", "records@1", "receipt@1", "receipt@1",
                                          "receipt@1"]
    for s in specs:
        Draft7Validator.check_schema(s.input_schema)
        assert s.input_schema.get("additionalProperties") is False, s.name
        assert '"$comment": "enum-from-registry' not in json.dumps(s.input_schema), \
            "registry bindings are rendered to exact enums"
        assert s.description and s.phase == 1


def test_no_order_tool_and_no_web_tool(registries):
    names = " ".join(s.name for s in kr.predictor_tools(registries))
    for bad in ("order", "broker", "trade", "search", "fetch", "bash"):
        assert bad not in names


def test_ask_offers_only_the_phase_one_readers(registries):
    ask = kr.predictor_tools(registries)[0]
    assert ask.input_schema["properties"]["producer"]["enum"] == list(kr.ASKABLE)
    tool_input = load_schema("request", "1.0", "tool-input")
    assert set(tool_input["properties"]) | {"producer"} == set(ask.input_schema["properties"])
    v = Draft7Validator(ask.input_schema)
    assert not list(v.iter_errors({"producer": "news", "categories": ["gold"], "max_findings": 5}))
    assert list(v.iter_errors({"producer": "memory_analyst"}))
    assert list(v.iter_errors({"producer": "news", "as_of": "2026-10-27T13:00:00Z"})), "the cutoff is set by code"


def test_write_prediction_takes_judgement_only(registries):
    spec = {s.name: s for s in kr.predictor_tools(registries)}["write_prediction"]
    props = set(spec.input_schema["properties"])
    assert props == {"call", "target", "stop", "confidence", "expected_net_return_pct", "p_event", "rationale",
                     "scenario_tags", "strategy_tags"}
    v = Draft7Validator(spec.input_schema)
    ok = {"call": "BUY", "target": "430000", "stop": "415000", "confidence": 0.4, "expected_net_return_pct": "0.9",
          "p_event": 0.5, "rationale": "One. Two."}
    assert not list(v.iter_errors(ok))
    for extra in ({"entry": "422156"}, {"prediction_id": "prd_x"}, {"written_at": "2026-10-27T13:00:00Z"}):
        assert list(v.iter_errors(ok | extra)), extra
    assert list(v.iter_errors(ok | {"target": 430000.5})), "a float is never a price"


def test_write_opinion_schema_is_the_rendered_llm_output(registries, reference):
    spec = {s.name: s for s in kr.predictor_tools(registries)}["write_opinion"]
    assert spec.input_schema["properties"]["stage"]["enum"] == ["blind", "final"]
    ref = reference.render_llm_schema(load_schema("report", "1.1", "llm-output"), reference.Registries(),
                                      reference.Registries().card("predictor"))
    # the rendered llm-output schema, with its definitions hoisted to the tool's root (a '$ref' resolves there)
    hoisted = {k: v for k, v in ref.items() if k not in ("definitions", "$schema")}
    assert spec.input_schema["properties"]["output"] == hoisted
    assert spec.input_schema.get("definitions", {}) == ref.get("definitions", {})
    assert '"definitions"' not in json.dumps(spec.input_schema["properties"])
    assert kr.render_opinion_schema(registries, max_findings=3)["properties"]["findings"]["maxItems"] == 3


def test_get_prediction_accepts_later_parts_so_a_newer_prompt_never_breaks(registries):
    spec = {s.name: s for s in kr.predictor_tools(registries)}["get_prediction"]
    v = Draft7Validator(spec.input_schema)
    assert not list(v.iter_errors({"decision_id": "prd_01MEEWGPAGZFES3MWWFGG2GTFK", "parts": ["call", "since"]}))
    assert list(v.iter_errors({"decision_id": "rpt_01MEEWGPAGZFES3MWWFGG2GTFK"}))


def _reg_with(tmp_path, registries, mutate):
    root = tmp_path / "registry"
    root.mkdir()
    for name, data in registries.raw.items():
        d = copy.deepcopy(data)
        if name == "producers":
            mutate(d)
        (root / f"{name}.json").write_text(json.dumps(d))
    return Registries(root)


def test_a_live_tool_not_on_the_list_fails_the_build(tmp_path, registries):
    def add_read_tool(d):
        d["read_tools"].append({"name": "place_order", "phase": 1, "description": "x"})
    with pytest.raises(ValueError, match="place_order"):
        kr.predictor_tools(_reg_with(tmp_path, registries, add_read_tool))


def test_a_live_producer_not_on_the_list_fails_the_build(tmp_path, registries):
    def activate(d):
        for p in d["producers"]:
            if p["name"] == "scoreboard":
                p["status"], p["phase"] = "active", 1
    with pytest.raises(ValueError, match="scoreboard"):
        kr.predictor_tools(_reg_with(tmp_path, registries, activate))


def test_covers_equals_reference(reference):
    for scope, code in [("geopolitics", "geopolitics"), ("geopolitics", "geopolitics.conflict"),
                        ("geo", "geopolitics"), ("macro.us", "macro.us.inflation"), ("macro.us", "macro.global")]:
        assert kr.covers(scope, code) == reference.covers(scope, code)
