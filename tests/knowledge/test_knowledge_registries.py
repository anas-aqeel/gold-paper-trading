"""The predictor's Phase 1 toolbox from producers.json (PHASE1 Registries, Guardrails: the build fails if the predictor
is given a tool not on its list)."""

from __future__ import annotations

import copy
import json

import pytest
from jsonschema import Draft7Validator

from goldpaper.contracts import Registries, load_schema
from goldpaper.knowledge import registries as kr


def test_tools_are_exactly_the_phase_one_list_with_closed_schemas(registries):
    specs = kr.predictor_tools(registries)
    assert tuple(s.name for s in specs) == kr.PREDICTOR_TOOLS
    assert [s.kind for s in specs] == ["ask", "read", "read", "read", "write", "write", "write"]
    for s in specs:
        Draft7Validator.check_schema(s.input_schema)
        assert s.input_schema["additionalProperties"] is False and s.description, s.name
        assert '"$comment": "enum-from-registry' not in json.dumps(s.input_schema), "bindings are rendered to enums"
    ask = Draft7Validator(specs[0].input_schema)
    assert specs[0].input_schema["properties"]["producer"]["enum"] == list(kr.ASKABLE)
    assert list(ask.iter_errors({"producer": "memory_analyst"}))
    assert list(ask.iter_errors({"producer": "news", "as_of": "2026-10-27T13:00:00Z"})), "the cutoff is set by code"


def test_write_prediction_takes_judgement_only(registries):
    v = Draft7Validator(kr.call_input_schema(registries))
    ok = {"call": "BUY", "target": "430000", "stop": "415000", "confidence": 0.4, "expected_net_return_pct": "0.9",
          "p_event": 0.5, "rationale": "One. Two."}
    assert not list(v.iter_errors(ok))
    for bad in ({"entry": "422156"}, {"prediction_id": "prd_x"}, {"target": 430000.5}, {"call": "SELL"},
                {"scenario_tags": ["scenario.moon_landing"]}, {"confidence": 1.2}):
        assert list(v.iter_errors(ok | bad)), bad


def test_write_opinion_schema_is_the_rendered_llm_output_with_definitions_at_the_root(registries, reference):
    schema = kr.opinion_input_schema(registries)
    ref = reference.render_llm_schema(load_schema("report", "1.1", "llm-output"), reference.Registries(),
                                      reference.Registries().card("predictor"))
    assert schema["properties"]["output"] == {k: v for k, v in ref.items() if k not in ("definitions", "$schema")}
    assert schema["definitions"] == ref["definitions"] and schema["properties"]["stage"]["enum"] == ["blind", "final"]


@pytest.mark.parametrize("mutate, name", [
    (lambda d: d["read_tools"].append({"name": "place_order", "phase": 1, "description": "x"}), "place_order"),
    (lambda d: [p.update(status="active", phase=1) for p in d["producers"] if p["name"] == "scoreboard"], "scoreboard"),
])
def test_a_live_tool_or_reader_not_on_the_list_fails_the_build(tmp_path, registries, mutate, name):
    root = tmp_path / "registry"
    root.mkdir()
    for file, data in registries.raw.items():
        d = copy.deepcopy(data)
        if file == "producers":
            mutate(d)
        (root / f"{file}.json").write_text(json.dumps(d))
    with pytest.raises(ValueError, match=name):
        kr.predictor_tools(Registries(root))


def test_covers_equals_reference(reference):
    for scope, code in [("geopolitics", "geopolitics.conflict"), ("geo", "geopolitics"), ("macro.us", "macro.global")]:
        assert kr.covers(scope, code) == reference.covers(scope, code)
