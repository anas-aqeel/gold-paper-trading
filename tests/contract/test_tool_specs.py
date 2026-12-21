"""The tool inputs of each session, built from the record schemas and producers.json."""

from __future__ import annotations

import copy
import json

import pytest
from jsonschema import Draft7Validator

from goldpaper.contracts import Registries, covers
from goldpaper.knowledge import analysis, registries as kr

from kfixtures import THESIS, critique, level, objection, registries_with, view

TT = "gold.pk.rwp.tt_bar.tola_24k"
ID = "01M5Z80K90E4M2JBPP4EF0ZKYE"


def validators(registries, session="predictor_1"):
    return {s.name: Draft7Validator(s.input_schema) for s in kr.session_tools(registries, session)}


def test_each_session_has_its_own_closed_tool_list(registries):
    for session, names in kr.SESSION_TOOLS.items():
        specs = kr.session_tools(registries, session)
        assert tuple(s.name for s in specs) == names
        for s in specs:
            Draft7Validator.check_schema(s.input_schema)
            assert s.input_schema["additionalProperties"] == {"type": "null"} and s.description, s.name   # 4 Dec
            assert '"additionalProperties": false' not in json.dumps(s.input_schema), "an unknown key only as null"
            assert "$ref" not in json.dumps(s.input_schema), f"{s.name}: an input stands alone"
    assert {session: {s.name for s in kr.session_tools(registries, session) if s.kind == "write"}
            for session in kr.SESSION_TOOLS} == {"predictor_1": {"write_reasoning", "write_view"},
                                                 "predictor_2": {"write_view", "write_decision"},
                                                 "critic": {"write_critique"}, "reviewer_a": {"write_judgement"},
                                                 "reviewer_b": {"write_review"}}
    assert set(kr.SESSION_TOOLS["critic"]) == {"ask", *kr.READS, "write_critique"}, "no conversions"
    for session, readers in (("predictor_1", ["prices", "news", "macro", "technicals", "voices"]),
                             ("critic", ["macro", "technicals", "voices"])):
        ask = kr.session_tools(registries, session)[0]
        assert ask.name == "ask" and ask.input_schema["properties"]["producer"]["enum"] == readers
        assert [r for r in kr.ASKABLE["predictor"] if f"- {r}:" in ask.description] == readers
        assert 'Optional: ask with params {"series": ...}, series tt_bar_buy (default), tt_bar_sell, world, ' \
               "interbank or parity." in ask.description, "a parameter, never read as a tool name (Stage 8)"
    for bad in ({"producer": "critic"}, {"producer": "predictor"},
                {"producer": "news", "as_of": "2026-10-27T13:00:00Z"}):
        assert list(Draft7Validator(ask.input_schema).iter_errors(bad)), bad
    assert list(Draft7Validator(ask.input_schema).iter_errors({"producer": "prices"})), "the critic asks no prices"


def test_the_view_input_is_the_judgement_the_model_writes():
    v = Draft7Validator(kr.view_input_schema())
    answer = {"objection": f"fnd_{ID}", "verdict": "reject", "reason": "x", "evidence": ["https://example.org/a"]}
    web = ["https://example.org/a"]
    wake = {"kind": "time", "condition": {"at": "2026-10-28T14:00+05:00"}, "reason": "x", "evidence": web,
            "expires_at": "2026-10-29"}
    because = {"text": "x", "evidence": web}
    branch = {"when": "Strong", "gold": "down", "we_do": "x", "chance": "0.5"}
    play = {"event": "US CPI for November", "branches": [branch, branch], "evidence": web}
    for ok in (view(), view("final", answers=[answer]), view(action="HOLD"), view(levels=[], no_level="x"),
               view(playbook=[play]),
               view(lowered_because=because, fallback_skipped=because),
               view(levels=[level("SELL", "all", "419000", web), level("BUY", 2, "425000.50", web, fallback={
                   "action": "none"}, fallback_why="x")]),
               view(wake_ups=[wake, wake | {"kind": "news", "condition": {"categories": ["geopolitics"],
                                                                         "words": ["Iran", "Hormuz"]}},
                              wake | {"kind": "voice", "condition": {"forecaster_id": "fcr_ing"}, "why_another": "y"},
                              wake | {"kind": "calendar", "condition": {"event": "US CPI for November"}}])):
        assert not list(v.iter_errors(ok)), ok
    d = view()["drivers"][0]
    for bad in ({"stage": "blind"}, {"views": view()["views"][:2]}, {"drivers": []},
                {"proposed": {"action": "BUY", "tolas": 1}}, {"long_view": {"text": "x", "evidence": []}},
                {"views": [dict(x, chances={"up": 0.5, "flat": 0.3, "down": 0.2}) for x in view()["views"]]},
                {"views": [dict(x, call="up") for x in view()["views"]]}, {"drivers": [dict(d, channel="gold")]},
                {"drivers": [dict(d, rupees_per_tola=2500)]}, {"drivers": [dict(d, horizons=["years"])]},
                {"drivers": [dict(d, evidence=["the dollar"])]}, {"drivers": [dict(d, size_basis="")]},
                {"drivers": [{k: x for k, x in d.items() if k != "size_basis"}]},   # required as input (Stage 8)
                {"levels": [{"action": "HOLD", "tolas": 1, "price": "1", "reason": "x"}]},
                {"levels": [{"action": "BUY", "tolas": 1, "price": "1", "reason": "x", "board_now": "1"}]},
                {"levels": [{"action": "BUY", "tolas": 1, "price": "1", "reason": "x", "evidence": []}]},
                {"changed": ""}, {"wake_ups": [wake] * 6}, {"wake_ups": [wake | {"kind": "moon"}]},
                {"wake_ups": [wake | {"condition": {"words": ["two words"]}}]},
                {"answers": [dict(answer, verdict="maybe")]}, {"report_id": f"rpt_{ID}"},
                # Stage 14: the call and the plan's line are written, waiting_cost is code's
                {"plan_summary": "x" * 161}, {"plan_summary": " \n "},
                # Stage 15: each level's deadline, own odds and fallback are written; its edge and trail are code's
                *[{"levels": [{k: x for k, x in level().items() if k != name}]}
                  for name in ("deadline", "reach_chance", "fallback")],
                {"levels": [level(reach_chance="1.5")]}, {"levels": [level(fallback={"action": "sell", "tolas": 1})]},
                {"levels": [level(edge={"expected_entry": "1", "edge_rs": "1", "edge_pct": "1"})]},
                {"lowered_because": {"text": "x"}}, {"fallback_skipped": {"text": "x", "evidence": []}},
                {"thesis": THESIS | {"call": "x" * 301}},
                {"thesis": THESIS | {"confidence": "1.2"}}, {"thesis": THESIS | {"by": "soon"}},
                {"thesis": THESIS | {"test": {"series": "world", "op": "gt"}}},
                {"thesis": {k: x for k, x in THESIS.items() if k != "wrong_if"}},
                # review: a test names a stored series and one of its sides (series and sides as enums)
                {"thesis": THESIS | {"test": THESIS["test"] | {"series": "gold.world.spot.eur_oz"}}},
                {"thesis": THESIS | {"test": THESIS["test"] | {"side": None}}},
                {"wake_ups": [wake | {"kind": "price", "condition": {"test": THESIS["test"] | {"side": None}}}]},
                {"proposed": view()["proposed"] | {"waiting_cost": {"horizon": "days", "rs_per_tola": "1"}}},
                # 30 Nov: each branch's chance is written
                {"playbook": [play | {"branches": [{k: x for k, x in branch.items() if k != "chance"}] * 2}]},
                {"playbook": [play | {"branches": [branch | {"chance": "70%"}] * 2}]}):
        assert list(v.iter_errors(view() | bad)), bad
    for name in ("thesis", "plan_summary"):
        assert list(v.iter_errors({k: x for k, x in view().items() if k != name})), f"{name} is required"
    test = kr.view_input_schema()["properties"]["thesis"]["properties"]["test"]["properties"]
    assert "gold.world.spot.usd_oz (spot); gold.world.spot.usd_oz.kitco (spot)" in test["series"]["description"]
    assert not list(v.iter_errors(view(wake_ups=[wake | {"kind": "price", "condition": {"test": THESIS["test"]}}])))


def test_the_critique_input_is_objections_and_the_checklist():
    c = Draft7Validator(kr.critique_input_schema())
    assert not list(c.iter_errors(critique(objection("C1", "blocking", "https://example.org/a"), objection("C9"))))
    for bad in ({"checks": critique()["checks"][:11]}, {"objections": [objection("C15")]},
                {"objections": [objection(severity="fatal")]}, {"objections": [objection(target="the dollar")]},
                {"checks": [dict(x, result="ok") for x in critique()["checks"]]}, {"reviews": f"rpt_{ID}"},
                {"prechecks": {}}):
        assert list(c.iter_errors(critique() | bad)), bad


def test_the_decision_input_is_judgement_only():
    decision = Draft7Validator(kr.decision_input_schema())
    assert kr.decision_input_schema()["properties"]["reason"]["description"] == (
        "What we do and why, in one to three short plain sentences a non-trader understands; the main risk is in "
        "biggest_risk, so leave it out.")
    for ok in ({"action": "HOLD", "reason": "One."}, {"action": "SELL", "tolas": 2, "reason": "One."}):
        assert not list(decision.iter_errors(ok)), ok
    for bad in ({"tolas": 0}, {"tolas": 1.5}, {"tolas": "2"}, {"action": "AVOID"}, {"price": "422156"},
                {"decision_id": "dcn_x"}):
        assert list(decision.iter_errors({"action": "BUY", "tolas": 1, "reason": "One."} | bad)), bad


def test_a_carried_watch_item_is_its_id_alone():
    """Live 9 Dec: four passes sent {"carry": id} only; code keeps the item's text and test."""
    watch = kr.report_input_schema()["properties"]["watch"]["items"]
    assert not list(Draft7Validator(watch).iter_errors({"carry": "wch_01M5Z80K90M4Y44N9C69NTYZYP"}))
    assert kr.report_input_schema()["properties"]["summary"]["maxLength"] == 2500


def test_the_read_tools_take_known_series_ids_and_bounded_days(registries):
    s = validators(registries)
    assert not list(s["price_history"].iter_errors({"series": TT, "days": 365}))
    assert not list(s["price_history"].iter_errors({"series": "rates.us.real_yield_10y", "days": 90}))
    assert not list(s["news_history"].iter_errors({"days": 120, "query": "fed rates"}))
    for bad in ({"days": 366}, {"days": 0}, {"days": "30"}, {"series": "gold.pk.made_up"}, {"side": "sell"}):
        assert list(s["price_history"].iter_errors({"series": TT, "days": 30} | bad)), bad
    for bad in ({"days": 121}, {"query": "x" * 101}, {"since": "2026-01-01"}):
        assert list(s["news_history"].iter_errors({"days": 30} | bad)), bad
    for name in ("move_odds", "daily_range"):
        assert validators(registries, "critic")[name].schema["properties"]["series"]["enum"] == list(analysis.SERIES)
    odds = {"series": "parity", "days": 7, "move_pct": "-3"}
    assert not list(s["move_odds"].iter_errors(odds)) and not list(s["daily_range"].iter_errors({"series": "world",
                                                                                                 "days": 30}))
    assert not list(s["move_odds"].iter_errors({"series": "parity", "days": 7})), "move_pct defaults to the flat band"
    for bad in ({"move_pct": 3}, {"move_pct": "3%"}, {"series": TT}, {"days": 0}):
        assert list(s["move_odds"].iter_errors(odds | bad)), bad
    bracket = {"target": "441000", "stop": "399000"}
    assert "for a BUY level (a TT-bar sell), that level plus Rs 2,000 packing" in " ".join(
        s["bracket_odds"].schema["properties"]["entry"]["description"].split())
    assert not list(s["bracket_odds"].iter_errors(bracket)) and not list(s["bracket_odds"].iter_errors(
        bracket | {"entry": "420000.50"}))
    for bad in ({"target": 441000}, {"stop": "Rs 399,000"}, {"entry": None}, {"tolas": 1}):
        assert list(s["bracket_odds"].iter_errors(bracket | bad)), bad
    assert list(s["bracket_odds"].iter_errors({"target": "441000"}))
    trip = {"tolas": 2, "scenarios": [{"price": "430000", "chance": "0.6"}, {"price": "415000", "chance": "0.4"}],
            "horizon": "weeks"}
    assert not list(s["remaining_move_after_costs"].iter_errors(trip))
    for bad in ({"tolas": 0}, {"scenarios": []}, {"scenarios": [{"price": 430000, "chance": "1"}]},
                {"scenarios": [{"price": "430000", "chance": 0.6}]},
                {"scenarios": [{"price": "430000", "chance": "1.5"}]}, {"horizon": "years"}):
        assert list(s["remaining_move_after_costs"].iter_errors(trip | bad)), bad
    assert list(s["remaining_move_after_costs"].iter_errors({k: x for k, x in trip.items() if k != "horizon"})), \
        "the horizon its chances are checked against (Stage 14 review)"
    assert not list(s["read_news"].iter_errors({"item_id": f"nws_{ID}"}))
    assert list(s["read_news"].iter_errors({"item_id": f"rpt_{ID}"}))
    for ok in (f"rpt_{ID}", f"rsn_{ID}"):   # a Report, a view, a critique or the run's reasoning
        assert not list(s["get_report"].iter_errors({"report_id": ok}))
    assert list(s["get_report"].iter_errors({"report_id": f"fnd_{ID}"}))


def test_the_conversion_tools_take_decimal_strings_and_known_units_only(registries):
    s = validators(registries, "predictor_2")
    units, money = s["convert_units"], s["convert_currency"]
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
    (lambda d: d["producers"].append(dict(d["producers"][2], name="scoreboard")), "scoreboard"),
    (lambda d: d["producers"].append(dict(d["producers"][1], name="news_agent")), None),   # an agent is never asked
])
def test_a_live_tool_or_askable_producer_on_no_list_fails_the_build(tmp_path, registries, mutate, name):
    for file, data in registries.raw.items():
        d = copy.deepcopy(data)
        if file == "producers":
            mutate(d)
        (tmp_path / f"{file}.json").write_text(json.dumps(d))
    if name is None:
        assert kr.session_tools(Registries(tmp_path), "critic")
        return
    with pytest.raises(ValueError, match=name):
        kr.session_tools(Registries(tmp_path), "predictor_1")


CARD = {"name": "alpha", "kind": "agent", "version": "1.0.0", "status": "active", "phase": 3, "description": "x",
        "categories": ["macro"], "metrics": [], "params": {}, "default_max_findings": 12,
        "implementation": "claude_agent_sdk", "tools": ["ask", "get_report", "write_report"]}


def test_every_category_has_exactly_one_owner_with_all_five(registries):
    """Plan §3.10: news owns geopolitics, stocks, crypto, risk mood, other and the parent tags gold and markets; voices
    sentiment; macro the economy, the dollar, rates, other commodities and gold's flows, demand and supply; local
    Pakistan; technicals the charts and world gold. No category is left to the predictor."""
    cards = kr.specialist_cards(registries)
    assert list(cards) == ["news", "voices", "macro", "local", "technicals"], "the critic is no specialist"
    owners = {c: [n for n, k in cards.items() if c in k.get("parent_tags", ()) or any(covers(o, c) for o in
                                                                                      k["categories"])]
              for c in registries.active(registries.categories, "code")}
    assert {c: o for c, o in owners.items() if len(o) != 1} == {}
    assert {c: o[0] for c, o in owners.items() if c in ("gold", "gold.world", "gold.flows.etf", "gold.demand",
                                                        "markets", "markets.fx.usd", "markets.rates",
                                                        "markets.commodities", "markets.crypto", "local.pk.fx",
                                                        "technicals.local", "sentiment.positioning")} == {
        "gold": "news", "gold.world": "technicals", "gold.flows.etf": "macro", "gold.demand": "macro",
        "markets": "news", "markets.fx.usd": "macro", "markets.rates": "macro", "markets.commodities": "macro",
        "markets.crypto": "news", "local.pk.fx": "local", "technicals.local": "technicals",
        "sentiment.positioning": "voices"}
    assert registries.card("macro")["kind"] == registries.card("technicals")["kind"] == "tool", "the tool first"
    assert all({"WebSearch", "WebFetch"} <= set(cards[n]["tools"]) for n in ("news", "voices", "macro", "local"))
    assert not {"WebSearch", "WebFetch"} & set(cards["technicals"]["tools"]), "technicals has no web"


def test_a_subset_must_hold_the_owner_of_each_parent_tag_its_cards_reach_below(registries):
    """With news (which holds the tags gold and markets) off, macro's gold.flows or technicals' gold.world would leave
    the tag gold to no one: such a subset is refused; every other leaves each category exactly one reader."""
    from itertools import combinations
    from goldpaper.knowledge import reports as rp
    from goldpaper.knowledge.context import orchestrator_scope
    from kfixtures import make_state
    five, active, allowed = list(kr.specialist_cards(registries)), registries.active(registries.categories, "code"), 0
    for sub in [c for k in range(1, 6) for c in combinations(five, k)]:
        try:
            cards = kr.specialist_cards(registries, sub)
        except ValueError as e:
            assert "news: it holds the tags gold, markets" in str(e) and "news" not in sub
            continue
        st = make_state()
        st.picks = dict.fromkeys(sub, {})
        me = orchestrator_scope(st, registries)
        assert all(sum(rp.card_scope(cards[n]).keeps(c) for n in sub) + me.keeps(c) == 1 for c in active), sub
        allowed += 1
    assert allowed == 19


@pytest.mark.parametrize("beta, words", [
    (dict(CARD, name="beta", categories=["local.pk"]), None),
    (dict(CARD, name="beta", categories=["macro.us"]), "two owners"),
    (dict(CARD, name="beta", categories=["markets.equities.us"]), "two owners"),
    (dict(CARD, name="beta", categories=["gold"]), "two owners"),             # news holds the tag gold
    (dict(CARD, name="beta", categories=["local.pk"], parent_tags=["markets"]), "two owners"),
    (dict(CARD, name="beta", categories=["local.pk"], tools=["ask", "get_report"]), "write_report"),
    (dict(CARD, name="beta", categories=["local.pk"], tools=["write_report", "write_decision"]), "write_report"),
    (dict(CARD, name="beta", categories=["local.pk"], tools=["write_report", "scoreboard"]), "write_report"),
    (dict(CARD, name="beta", categories=[]), "active categories"),
    (dict(CARD, name="beta", categories=["made.up"]), "active categories"),
])
def test_one_owner_per_category_and_each_specialist_card_on_its_rules(tmp_path, registries, beta, words):
    gone = ("macro", "local")   # their categories go to the placeholders alpha and beta
    reg = registries_with(tmp_path, registries, CARD, beta, drop=gone)
    if words is None:
        assert list(kr.specialist_cards(reg)) == ["news", "voices", "technicals", "alpha", "beta"]
        assert list(kr.specialist_cards(reg, ("beta",))) == ["beta"]
        with pytest.raises(ValueError, match="no live specialist card for"):
            kr.specialist_cards(registries_with(tmp_path, registries, CARD, dict(beta, status="planned"), drop=gone),
                                ("beta",))
        return
    with pytest.raises(ValueError, match=words):
        kr.specialist_cards(reg)


def test_covers_equals_reference(reference):
    for scope, code in [("geopolitics", "geopolitics.conflict"), ("geo", "geopolitics"), ("macro.us", "macro.global")]:
        assert covers(scope, code) == reference.covers(scope, code)


def test_the_write_tools_state_the_checks_they_get_refused_by(registries):
    """Refusal census (23 Nov): the descriptions said a shown id may be cited and gave no length in words, while the
    checker wants news read, pages fetched and Reports read; long text fields now say their limit."""
    specs = {s.name: s for s in kr.session_tools(registries, "predictor_1")}
    for name in ("write_reasoning", "write_view"):
        assert "a news item only after read_news" in specs[name].description and "one step" in specs[name].description
    view = specs["write_view"].input_schema["properties"]
    assert view["changed"]["description"].endswith("At most 300 characters: aim for 225.")   # a target (18 Dec)
    assert view["levels"]["items"]["properties"]["reason"]["description"].endswith("At most 300 characters: aim "
                                                                                   "for 225.")
    (report,) = kr.session_tools(registries, "predictor_1", names=["write_report"])
    assert report.input_schema["properties"]["summary"]["description"].endswith("At most 2500 characters: aim for "
                                                                                "1875.")


def test_silver_stays_out_of_every_agents_tools(registries):
    """30 Nov: silver is the dashboard's only: no watch test, call, wake-up or price_history names it."""
    assert {"silver.world.spot.usd_oz", "silver.pk.rwp.tt_bar.tola"} <= {m["name"] for m in registries.metrics}
    for session in kr.SESSION_TOOLS:
        assert "silver" not in json.dumps([s.input_schema for s in kr.session_tools(registries, session)]), session
    assert "silver" not in registries.watchable_words()
