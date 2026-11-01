from __future__ import annotations

import copy
import json

import pytest
from jsonschema import Draft7Validator

from goldpaper.contracts import Registries, covers
from goldpaper.knowledge import registries as kr


def test_tools_are_exactly_the_phase_one_list_with_closed_schemas(registries):
    specs = kr.predictor_tools(registries)
    assert tuple(s.name for s in specs) == kr.PREDICTOR_TOOLS
    assert [s.kind for s in specs] == ["ask"] + ["read"] * 6 + ["write"] * 2
    for s in specs:
        Draft7Validator.check_schema(s.input_schema)
        assert s.input_schema["additionalProperties"] is False and s.description, s.name
        assert '"$comment": "enum-from-registry' not in json.dumps(s.input_schema), "bindings are rendered to enums"
    ask = Draft7Validator(specs[0].input_schema)
    assert specs[0].input_schema["properties"]["producer"]["enum"] == list(kr.ASKABLE)
    assert list(ask.iter_errors({"producer": "memory"}))
    assert list(ask.iter_errors({"producer": "news", "as_of": "2026-10-27T13:00:00Z"})), "the cutoff is set by code"


def test_the_write_tools_take_judgement_only():
    decision = Draft7Validator(kr.decision_input_schema())
    for ok in ({"action": "HOLD", "reason": "One."}, {"action": "SELL", "tolas": 2, "reason": "One."}):
        assert not list(decision.iter_errors(ok)), ok
    for bad in ({"tolas": 0}, {"tolas": 1.5}, {"tolas": "2"}, {"action": "AVOID"}, {"price": "422156"},
                {"decision_id": "dcn_x"}):
        assert list(decision.iter_errors({"action": "BUY", "tolas": 1, "reason": "One."} | bad)), bad


def test_the_history_tools_take_a_known_series_and_bounded_days(registries):
    specs = {s.name: Draft7Validator(s.input_schema) for s in kr.predictor_tools(registries)}
    prices, news = specs["price_history"], specs["news_history"]
    assert not list(prices.iter_errors({"series": "gold.pk.rwp.tt_bar.tola_24k", "days": 365}))
    assert not list(news.iter_errors({"days": 120, "query": "fed rates"})) and not list(news.iter_errors({"days": 1}))
    for bad in ({"days": 366}, {"days": 0}, {"days": "30"}, {"series": "gold.pk.made_up"}, {"side": "sell"}):
        assert list(prices.iter_errors({"series": "gold.pk.rwp.tt_bar.tola_24k", "days": 30} | bad)), bad
    for bad in ({"days": 121}, {"query": "x" * 101}, {"since": "2026-01-01"}):
        assert list(news.iter_errors({"days": 30} | bad)), bad


def test_the_conversion_tools_take_decimal_strings_and_known_units_only(registries):
    specs = {s.name: Draft7Validator(s.input_schema) for s in kr.predictor_tools(registries)}
    units, money = specs["convert_units"], specs["convert_currency"]
    ok = {"value": "422156.25", "from_unit": "tola", "to_unit": "10g", "kind": "price_per_unit"}
    assert not list(units.iter_errors(ok)) and not list(money.iter_errors({"amount": "-100", "from": "USD",
                                                                          "to": "PKR"}))
    for bad in ({"value": 422156.25}, {"value": 422156}, {"value": "4.2e5"}, {"value": "422,156"},
                {"from_unit": "ounce"}, {"kind": "price"}, {"rate": "1"}):
        assert list(units.iter_errors(ok | bad)), bad
    for bad in ({"amount": 100.5}, {"from": "EUR"}, {"rate": "300"}):
        assert list(money.iter_errors({"amount": "100", "from": "USD", "to": "PKR"} | bad)), bad


@pytest.mark.parametrize("mutate, name", [
    (lambda d: d["read_tools"].append({"name": "place_order", "phase": 1, "description": "x"}), "place_order"),
    (lambda d: d["producers"].append(dict(d["producers"][1], name="scoreboard")), "scoreboard"),
])
def test_a_live_tool_or_reader_not_on_the_list_fails_the_build(tmp_path, registries, mutate, name):
    for file, data in registries.raw.items():
        d = copy.deepcopy(data)
        if file == "producers":
            mutate(d)
        (tmp_path / f"{file}.json").write_text(json.dumps(d))
    with pytest.raises(ValueError, match=name):
        kr.predictor_tools(Registries(tmp_path))


def test_covers_equals_reference(reference):
    for scope, code in [("geopolitics", "geopolitics.conflict"), ("geo", "geopolitics"), ("macro.us", "macro.global")]:
        assert covers(scope, code) == reference.covers(scope, code)
