from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from goldpaper.contracts import validate
from goldpaper.ids import new_id
from goldpaper.records import write_tools as wt
from goldpaper.timeutil import parse_utc
from goldpaper.types import Run

from kfixtures import (RUN_AT, SIZE_BASIS, THESIS, WEB_URL, answer, as_critic, board, brief, costed, critique, decide,
                       fetched, goal_rig, level, make_rig, make_state, objection, ok, reasoned, reasoning, scenarios,
                       seeded_rig, shift, stage_events, view, waited)

TT = "gold.pk.rwp.tt_bar.tola_24k"
FED = "https://example.org/illustrative/fed-holds"
WAITING = {"horizon": "days", "rs_per_tola": "3000.00"}   # reasoned()'s cost answer (Stage 15)
NOT_NEW = (" Not new: {} (cite only news opened with read_news or pages fetched with WebFetch in this run that the "
           "last view did not cite).")


def drafted(rig, **kw):
    """reasoned() and the draft stored; returns the draft."""
    reasoned(rig)
    ok(rig.tools.write_view(view(**kw)))
    return rig.tools.latest_view()


def critiqued(rig, *objections):
    return rig.store.reader.record(ok(as_critic(rig, critique(*objections))).record_id).body


def ids(report):
    return [f["finding_id"] for f in report["findings"]]


def first(r):
    return r.errors[0].message


def with_chances(**chances):
    return [dict(v, chances=chances) for v in view()["views"]]


def test_the_macro_reader_is_fundamental_evidence_and_the_technicals_report_is_not(rig):
    reasoned(rig)
    tech = rig.readers.ask("technicals", {})["digest"]["report_id"]
    assert "no fundamental driver acts on it" in first(rig.tools.write_view(view(evidence=[tech])))
    ok(rig.tools.write_view(view(evidence=[rig.readers.ask("macro", {})["digest"]["report_id"]])))


def test_the_local_specialists_report_is_fundamental_evidence_and_technicals_is_not(rig):
    """The same Report as the technicals tool's is refused as evidence of direction; as local's (the local specialist
    owns the rupee, the premium and local demand) it is accepted."""
    from goldpaper.ids import new_id
    from goldpaper.types import PendingRecord
    reasoned(rig)
    body = rig.store.reader.record(rig.readers.ask("technicals", {})["digest"]["report_id"]).body
    assert "no fundamental driver acts on it" in first(rig.tools.write_view(view(evidence=[body["report_id"]])))
    local = body | {"report_id": new_id("rpt", rig.clock.now()), "producer": body["producer"] | {"name": "local"}}
    rig.store.writer.append_records([PendingRecord(record_type="report", record_id=local["report_id"], body=local,
                                                   run=rig.state.cutoff.ref(), as_of=local["as_of"])])
    rig.state.read_ids.append(local["report_id"])
    ok(rig.tools.write_view(view(evidence=[local["report_id"]])))


def test_a_drivers_effect_is_never_a_levels_distance(rig):
    """A live view gave a driver the BUY level's distance from the price (Rs 12,156) as its effect: refused."""
    reasoned(rig)
    told = view(drivers=[dict(view()["drivers"][0], rupees_per_tola="-12156")])
    assert "a level's distance from the price now" in str(rig.tools.write_view(told).errors)
    ok(rig.tools.write_view(view()))


def test_a_drivers_size_needs_a_basis_a_figure_read_and_a_conversion(rig):
    """Stage 8: sizes were level distances, $100-an-ounce rules of thumb or guesses (HJHQ, J75Y), taken as the view's
    own numbers. The size is a number this run showed (a conversion's answer) or worked from figures its size_basis
    writes, and that basis names at least one figure it read; a size of 0 needs none."""
    reasoned(rig)
    for basis in ("(Illustrative) The page moves gold.", "(Illustrative) $25 an ounce on the page, roughly Rs 2,600."):
        told = view(drivers=[dict(view()["drivers"][0], rupees_per_tola="2600", size_basis=basis)])
        assert "Driver 1's Rs 2,600 a tola has no basis: write in size_basis the figure from its evidence that gives " \
               "these rupees (with convert_units and convert_currency where units differ), or give 0 and say no " \
               "source sizes it." in [e.message for e in rig.tools.write_view(told).errors], basis
    worked = "(Illustrative) Rs 2,500 a tola for the $25 on the page, less Rs 25 for the rupee: Rs 2,475."
    ok(rig.tools.write_view(view(drivers=[dict(view()["drivers"][0], rupees_per_tola="2475", size_basis=worked)])))


def test_a_world_gold_size_through_the_conversions_and_a_rupee_size_from_a_percentage_pass(rig):
    """Review (Stage 8): a target's dollar gap through convert_units and convert_currency; a usd_pkr driver sized as
    a cited 1% on the TT-bar buy (420,956 × 1% = 4,209.56, so Rs 4,210), rupee-native: no conversion needed."""
    g, ing, pkr = rig.gateway, "https://example.org/illustrative/ing-q1", "https://example.org/illustrative/pkr-1pct"
    for url, page in ((ing, "(Illustrative) ING sees gold at $4,250 in Q1."),
                      (pkr, "(Illustrative) The rupee could weaken 1% by December.")):
        g.log_web("WebFetch", {"url": url, "prompt": "What does it say?"}, {"url": url, "code": 200, "result": page})
    reasoned(rig)
    tola = g.dispatch("convert_units", {"value": "188.84", "from_unit": "troy_ounce", "to_unit": "tola",
                                        "kind": "price_per_unit"})["result"]
    rs = Decimal(g.dispatch("convert_currency", {"amount": tola, "from": "USD", "to": "PKR"})["result"]).quantize(1)
    gap = (f"(Illustrative) ING's $4,250 Q1 target is $188.84 above $4,061.16 an ounce: ${Decimal(tola):.2f} a tola, "
           f"Rs {rs:,}.")
    share = "(Illustrative) A 1% weaker rupee on the TT-bar buy of Rs 420,956 is Rs 4,210 a tola."
    gold = dict(view()["drivers"][0], rupees_per_tola=str(rs), size_basis=gap, evidence=[ing])
    rupee = dict(view()["drivers"][0], channel="usd_pkr", rupees_per_tola="4210", size_basis=share, evidence=[pkr])
    ok(rig.tools.write_view(view(drivers=[gold, rupee])))


def test_a_draft_is_a_predictor_report_with_three_horizons_and_its_drivers(rig):
    d = drafted(rig)
    assert validate(d) == [] and d["opinion_stage"] == "draft" and d["as_of"] == RUN_AT
    assert (d["producer"]["name"], d["producer"]["model"]) == ("predictor", "example-model-id")
    assert d["run"]["root_run_id"] == rig.state.cutoff.root_run_id and d["run"]["session_id"] == "session-test-0001"
    (driver,) = d["findings"]
    assert (driver["type"], driver["category"], driver["assigned_by"]) == ("driver", "gold.world", "model")
    assert driver["extensions"][wt.DRIVER] == {"channel": "world_gold", "basis": "fundamental",
                                                "rupees_per_tola": "2500", "horizons": ["days", "weeks", "months"],
                                                "evidence": [WEB_URL], "size_basis": SIZE_BASIS}
    del driver["extensions"][wt.DRIVER]["size_basis"]
    assert validate(d) == [], "optional when stored: views before Stage 8 have none"
    buy = rig.store.reader.latest_observation(TT, "buy", stored_by=RUN_AT)
    assert [(v["horizon"], v["days"], v["ends_at"], v["call"], v["drivers"]) for v in d["views"]] == [
        ("days", 7, "2026-11-03T13:00:00Z", "up", [driver["finding_id"]]),
        ("weeks", 28, "2026-11-24T13:00:00Z", "up", [driver["finding_id"]]),
        ("months", 91, "2027-01-26T13:00:00Z", "up", [driver["finding_id"]])]
    for v in d["views"]:   # scored on the TT-bar buy; flat within a round trip: 422,156 - 420,956 + 2,000 packing
        assert v["reference"] == {"series": TT, "side": "buy", "value": "420956.00",
                                  "observation_id": buy.observation_id} and v["flat_band"] == "3200.00"
    s = d["extensions"][wt.SIGNALS]
    assert (s["draft_ref"], s["critique_ref"], s["round2"], s["struck"], s["answers"]) == (None, None, False, [], [])
    assert s["prechecks"] == {"urls_cited": 1, "urls_opened": 1}
    assert d["summary"] == "Draft view: days up 50% · weeks up 50% · months up 50%. Proposed: BUY 1."
    assert rig.state.writes[-1] == {"tool": "write_view", "record_id": d["report_id"], "stage": "draft",
                                    "round2": False}
    assert (rig.runlog.events[-1].type, rig.runlog.events[-1].data["stage"]) == ("report", "draft")


def test_the_call_is_the_largest_chance_a_tie_flat():
    assert wt.call({"up": "0.4", "flat": "0.4", "down": "0.2"}) == "flat"
    assert wt.call({"up": "0.2", "flat": "0.25", "down": "0.55"}) == "down"
    assert wt.call({"up": "0.40", "flat": "0.2", "down": "0.4"}) == "flat", "up tied with down: no direction (7920)"
    assert [wt.call({"up": u, "flat": "0.2", "down": d}) for u, d in (("0.41", "0.39"), ("0.39", "0.41"))] == [
        "up", "down"]
    views = [{"horizon": h, "call": c, "chances": {c: p}}
             for h, c, p in (("days", "down", "0.55"), ("weeks", "up", "0.6"), ("months", "up", "0.70"))]
    assert wt.horizons_line({"views": views}) == "days down 55% · weeks up 60% · months up 70%"


def _driver(**kw):
    return [dict(view()["drivers"][0], **kw)]


def _call(**kw):
    return view()["thesis"] | kw


@pytest.mark.parametrize("make, field, words", [
    (lambda st: view(views=with_chances(up="0.5", flat="0.3", down="0.1")), "views/0/chances",
     "The days chances sum to 0.9, not 1."),
    (lambda st: view(views=[view()["views"][0]] * 3), "views", "views must hold one each for days, weeks and months."),
    (lambda st: view(evidence=[st.read_ids[0]]), "views/0", "The days view is called up, but no fundamental driver "
     "acts on it with a news item, a news, macro or local Report or a web page as evidence"),   # a price is no reason
    (lambda st: view(drivers=_driver(basis="price")), "views/0", "no fundamental driver acts on it"),
    (lambda st: view(drivers=_driver(horizons=["days"])), "views/1", "The weeks view is called up"),
    (lambda st: view(evidence=["https://example.org/never-fetched"]), "evidence",
     "https://example.org/never-fetched is cited, but this run did not show it"),
    (lambda st: view(drivers=_driver(statement="(Illustrative) The TT-bar rose Rs 1,234 today.")), None,
     "Rs 1,234: no answer, page, record or brief of this run shows it"),
    (lambda st: view(proposed={"action": "HOLD", "tolas": 1, "asymmetry": "(Illustrative) Little either way."}),
     "proposed/tolas", "HOLD proposes 0 tolas; BUY at least 1."),
    (lambda st: view(tolas=3), "proposed/tolas", "BUY 3 costs Rs 1,272,468: 3 × (TT-bar sell Rs 422,156 + Rs 2,000 "
     "packing), more than the cash of Rs 1,000,000. The most you can buy is 2."),
    (lambda st: view(action="SELL"), "proposed/tolas", "You hold 0 tolas, so you can't sell 1."),   # before the goal
    (lambda st: view() | {"answers": [answer("fnd_01M5Z80K90E4M2JBPP4EF0ZKYE")]}, "answers",
     "A draft has no answers"),
    # Stage 14: the call's test is a watch test on a stored series, checked after today; its texts' numbers are sourced
    # (review: the refusal lists the stored series and their sides; a by that is no date, or beyond 91 days, refused)
    (lambda st: view(thesis=_call(test=THESIS["test"] | {"series": "gold.world.spot.eur_oz"})), "thesis/test",
     "The call's test needs a stored series and one of its sides: gold.pk.khi.sarafa_card.tola_24k (level); "),
    (lambda st: view(thesis=_call(test=THESIS["test"] | {"side": None})), "thesis/test",
     "; gold.pk.rwp.tt_bar.tola_24k (buy or sell); gold.pk.rwp.rawa.tola_24k (buy or sell); gold.world.spot.usd_oz "
     "(spot); "),
    *[(lambda st, by=by: view(thesis=_call(by=by)), "thesis/by",
       "The call's by is a real Karachi date after today, by 2027-01-26 at the latest.")
      for by in ("2026-10-27", "2026-11-31", "2027-01-27")],
    (lambda st: view(thesis=_call(why="(Illustrative) Funds bought 7,701.5 tonnes.")), None,
     "7,701.5: no answer, page, record or brief of this run shows it"),
    (lambda st: view(plan_summary="(Illustrative) Buy more at Rs 401,234."), None, "Rs 401,234: no answer"),
])
def test_a_wrong_view_is_refused_with_the_field_to_fix(rig, make, field, words):
    reasoned(rig)
    r = rig.tools.write_view(make(rig.state))
    assert r.status == "rejected" and any(e.field == field and words in e.message for e in r.errors), r.errors
    assert [w["tool"] for w in rig.state.writes] == ["write_reasoning"]
    assert [x for x in rig.store.reader.records("report") if x.body["producer"]["name"] == "predictor"] == []


NO_LEVEL = "(Illustrative) No buy level: the evidence favours buying now, before the dollar slides further."


@pytest.mark.parametrize("action", ["BUY", "HOLD"])
def test_without_a_buy_level_the_view_says_why(rig, action):
    """We only buy (Stage 14): a level is a point to buy at, given only where the forecast supports acting; none is
    fine when the view says why, and a SELL level never stands in for it."""
    reasoned(rig, int(action == "BUY"))
    for levels in ([], [level("SELL", 1, "440000")]):
        assert first(rig.tools.write_view(view(action=action, levels=levels, no_level=None))).startswith(
            "No BUY level: say why in no_level")
    ok(rig.tools.write_view(view(action=action, levels=[], no_level=NO_LEVEL)))
    s = rig.tools.latest_view()["extensions"][wt.SIGNALS]
    assert (s["levels"], s["no_level"], s["changed"]) == ([], NO_LEVEL, "(Illustrative) Nothing material.")


def test_a_view_rests_on_its_cost_answer_which_gives_the_waiting_cost(rig):
    """A BUY of n tolas rests on remaining_move_after_costs for n tolas and a horizon whose chances its scenarios
    carry, a wait on one for any size (Stage 14): code stamps the newest such answer's waiting cost (the
    chance-weighted TT-bar buy at the end less the one now) and its horizon."""
    costs_first = ("Call remaining_move_after_costs for {} tolas and a horizon, with scenarios whose chances of up, "
                   "flat and down (its chances_by_flat_band) are that horizon's chances in this view, within 0.01: the "
                   "trade and the cost of waiting rest on its rupees after costs for that view.")
    fetched(rig.state)
    ok(rig.tools.write_reasoning(reasoning(rig.state)))
    assert [(e.field, e.message) for e in rig.tools.write_view(view(action="HOLD")).errors] == [
        ("proposed/tolas", costs_first.format("any number of"))]
    assert costed(rig, 2)["waiting_cost"] == "3000", "Rs 430,956 at 0.5, 420,956 at 0.3, 410,956 at 0.2: 420,956 now"
    ok(rig.tools.write_view(view(action="HOLD")))
    assert rig.tools.latest_view()["extensions"][wt.SIGNALS]["proposed"]["waiting_cost"] == {
        "horizon": "days", "rs_per_tola": "3000.00"}
    ok(as_critic(rig, critique()))
    assert first(rig.tools.write_view(view("final"))) == costs_first.format(1), "an answer for 2 tolas: not a BUY of 1"
    # Stage 8 (7920, AG28): scenarios unlike the view's chances. At a TT-bar buy of 420,956 and a band of 3,200,
    # 430,956 is up, 420,956 flat and 410,956 down: up 0.6, flat 0.2, down 0.2 against the view's 0.5, 0.3, 0.2
    assert costed(rig, 1, ("0.6", "0.2", "0.2"))["chances_by_flat_band"] == {"up": "0.6", "flat": "0.2", "down": "0.2"}
    assert first(rig.tools.write_view(view("final"))) == costs_first.format(1), "the trade is of this view's chances"
    assert costed(rig, 1, ("0.505", "0.295", "0.2"))["chances_by_flat_band"]["up"] == "0.505"   # within 0.01
    ok(rig.tools.write_view(view("final")))


def _priced(rig, tolas, up, horizon="days"):
    """An answer at the view's 0.5, 0.3, 0.2 whose up scenario is the TT-bar buy `up`: its waiting cost differs."""
    return rig.readers.remaining_move_after_costs(tolas, [{"price": up, "chance": "0.5"}, {
        "price": "420956", "chance": "0.3"}, {"price": "410956", "chance": "0.2"}], horizon)["waiting_cost"]


MOVED = [x | {"chances": {"up": "0.45", "flat": "0.35", "down": "0.2"}} if x["horizon"] == "months" else x
         for x in view()["views"]]   # every horizon of view() has 0.5, 0.3, 0.2; here the months has not
SIZES = ((1, "430956", "days"), (2, "440956", "days"), (1, "450956", "days"))   # waiting costs 3,000, 8,000, 13,000


@pytest.mark.parametrize("proposed, answers, stamped", [
    (view(action="HOLD"), SIZES, ("days", "13000.00")),            # the newest of any size, not the newest 2-tola one
    (view(tolas=2), SIZES, ("days", "8000.00")),                    # a BUY: its own size's
    (view(tolas=2), SIZES[1:2] + ((2, "435956", "months"),), ("months", "5500.00")),   # the horizon it was priced for
    (view(tolas=2, views=MOVED), SIZES[1:2] + ((2, "435956", "months"),), ("days", "8000.00")),   # not the months now
])
def test_the_newest_answer_for_the_priced_horizon_is_stamped(rig, proposed, answers, stamped):
    """Review (Stage 14): a wait stamps the newest answer of any size, a BUY the newest for its tolas, in call order;
    the horizon stamped is the one the scenarios were priced for, checked against that horizon's chances only."""
    reasoned(rig, 0)
    for tolas, up, horizon in answers:
        _priced(rig, tolas, up, horizon)
    ok(rig.tools.write_view(proposed))
    assert rig.tools.latest_view()["extensions"][wt.SIGNALS]["proposed"]["waiting_cost"] == dict(
        zip(("horizon", "rs_per_tola"), stamped))


def test_from_the_goal_s_start_a_sell_is_refused(rig):
    """Review (Stage 14): this goal only buys, so neither a SELL nor a SELL level from its start (Rules.goal_since); a
    SELL before it still reads as before."""
    reasoned(rig)
    assert first(rig.tools.write_view(view(action="SELL"))) == "You hold 0 tolas, so you can't sell 1."
    rig.tools.rules = replace(rig.tools.rules, goal_since="2026-10-27")
    r = rig.tools.write_view(view(action="SELL"))
    assert [(e.field, e.message) for e in r.errors] == [
        ("levels/0/action", "This goal only buys: a level is a price to buy at."),
        ("proposed/action", "This goal only buys: propose BUY n tolas now, or HOLD (wait) with a plan.")]


def test_session_2_s_new_chances_need_a_new_answer_and_only_the_predictor_s_own_counts(rig):
    """Review (Stage 8): the shared run state keeps the critic's remaining_move_after_costs out of the predictor's
    trade; chances changed after an accepted objection need an answer of their own."""
    reasoned(rig, 0)                                          # the cost of waiting at the draft's 0.5, 0.3, 0.2
    ok(rig.tools.write_view(view(action="HOLD")))
    c = rig.store.reader.record(ok(as_critic(rig, critique(objection("C5", "major")))).record_id).body
    changed = view("final", action="HOLD", answers=[answer(c["findings"][0]["finding_id"])],
                   views=with_chances(up="0.45", flat="0.35", down="0.2"))
    rig.state.role = "critic"
    costed(rig, 1, ("0.45", "0.35", "0.2"))                   # the critic's check at the new chances
    rig.state.role = "predictor"
    assert first(rig.tools.write_view(changed)).startswith(
        "Call remaining_move_after_costs for any number of tolas and a horizon"), "not the predictor's; new chances"
    costed(rig, 1, ("0.45", "0.35", "0.2"))
    ok(rig.tools.write_view(changed))


def _pass_of(rig, rid, status="done"):
    rig.state.passes.append({"use_id": "u1", "specialist": "news", "agent_type": "news_deep", "pass": "deep",
                             "kind": "first", "status": status, "report_id": rid})


@pytest.mark.parametrize("status", ["done", "failed"])
def test_a_specialist_report_is_read_only_in_full_and_a_failed_one_is_exempt(rig, status):
    """Review (Stage 8): a summary section or one finding is not the Report; a failed pass's Report needs no read."""
    rid = rig.readers.ask("prices", {})["digest"]["report_id"]
    body = rig.store.reader.record(rid).body
    _pass_of(rig, rid, status)
    reasoned(rig)
    rig.readers.get_report(rid, "summary"), rig.readers.get_finding(body["findings"][0]["finding_id"])
    if status == "done":
        assert first(rig.tools.write_view(view())) == (
            f"Read every specialist Report of this run with get_report before the draft; not read yet: {rid}.")
        rig.readers.get_report(rid, "findings")
    ok(rig.tools.write_view(view()))


def test_a_news_item_the_critic_opened_counts_for_session_2(rig):
    """The run's sessions share one state: what any of them read with read_news is read (§3.16)."""
    reasoned(rig, 0)
    news = next(i for i in rig.state.read_ids if i.startswith("nws_"))
    ok(rig.tools.write_view(view(action="HOLD")))
    rig.state.role = "critic"
    rig.readers.read_news(news)
    ok(as_critic(rig, critique()))
    costed(rig, 1)
    ok(rig.tools.write_view(view("final", evidence=[news])))


def test_a_prices_report_or_our_own_record_is_no_reason_but_a_flat_call_needs_none(rig):
    rpt = rig.readers.ask("prices", {})["digest"]["report_id"]
    reasoned(rig)
    rig.readers.get_report(rig.state.reasoning_id)                       # shown, so citable, but no reason
    news = next(i for i in rig.state.read_ids if i.startswith("nws_"))
    for own in (rpt, rig.state.reasoning_id):
        assert "no fundamental driver acts on it" in first(rig.tools.write_view(view(evidence=[own])))
    costed(rig, 1, ("0.2", "0.6", "0.2"))
    ok(rig.tools.write_view(view(evidence=[rpt], action="HOLD", views=with_chances(up="0.2", flat="0.6", down="0.2"))))
    ok(as_critic(rig, critique()))
    assert first(rig.tools.write_view(view("final", evidence=[news]))) == (   # listed, not read (Stage 8)
        f"Driver 1 cites {news}, which you have not read: open a news item with read_news, and a page with WebFetch "
        "(a search result is not the page), before citing it; or leave it out.")
    rig.readers.read_news(news)
    ok(rig.tools.write_view(view("final", evidence=[news])))                    # a news item is a reason


def test_a_voices_note_is_no_reason_alone(kstore, settings):
    note = kstore.news("(Illustrative) A guest sees gold at $5,000", source_id="src_kitco",
                       categories=("sentiment.voices",))
    rig = seeded_rig(kstore, settings)
    reasoned(rig)
    rig.readers.read_news(note.item_id)
    assert "no fundamental driver acts on it" in first(rig.tools.write_view(view(evidence=[note.item_id])))
    # nor its page, any page of a voice or an odds source, fetched on the web
    for url in (note.url, "https://www.kitco.com/news/article/2026-10-27/illustrative",
                "https://kalshi.com/markets/kxgoldd"):
        fetched(rig.state, url)
        assert "no fundamental driver acts on it" in first(rig.tools.write_view(view(evidence=[url]))), url
    ok(rig.tools.write_view(view(evidence=[note.item_id, WEB_URL])))          # beside a reason it may be cited


def test_numbers_in_the_text_come_from_the_run():
    assert wt.numbers_in({"a": "Rs1,300 and $4,061.16/oz", "b": 0.2183, "c": [7]}) == {"1300", "4061.16", "0.2183",
                                                                                     "7"}
    text = "In 3 days, per C4, the 2026 high, Rs 1,300, 22%, 2.5, S&P500 and fnd_01M5Z80K90E4M2JBPP4EF0ZKYE"
    assert [c[0] for c in wt.claims([text])] == ["Rs 1,300", "22%", "2.5"]   # the year is no claim (a live refusal)
    seen = sorted(Decimal(x) for x in ("0.2183", "4061.16", "422156", "2.137", "2026", "1300"))
    for w in ("22%", "21%", "Rs 4,061", "$4,061.16", "2.14", "2.13", "2.1", "Rs 1,300"):
        assert wt.found(wt.claims([w])[0], seen), w           # rounded or cut to the places written
    for w in ("20%", "23%", "Rs 422,000", "2.15", "Rs 4,063"):
        assert not wt.found(wt.claims([w])[0], seen), w
    # a name's digits are no claim (a live reasoning naming the KSE-100 was refused 3 times): its numbers still are
    names = "KSE-100 rallied, S&P 500, FTSE 100, Nikkei 225, G-7 and G20 met, COVID-19; KSE-100 at 160,000, up 3%"
    assert [c[0] for c in wt.claims([names])] == ["160,000", "3%"]
    assert [c[0] for c in wt.claims(["by end-2027, from 1980's $850 to Rs 2,050 and 2,050 tolas"])] == [
        "$850", "Rs 2,050", "2,050"]                   # years are no claims; money, and a number with a comma, are


def test_a_difference_midpoint_or_change_of_two_numbers_written_with_it_is_derived():
    """Stage 8 (AJS2, CDTS, HJHQ refused 3.875%, Rs 19,144 and 5.28%): pairs of the found numbers written alongside,
    exact at the written places; never pairs of all the run has seen (a question's dates and times alone gave 7.5%)."""
    ops = sorted(Decimal(x) for x in ("3.75", "4", "420956", "440100"))
    for w in ("3.875%", "3.88%", "Rs 19,144", "Rs 430,528", "4.55%", "4.35%", "4.5%", "Rs 861,056"):
        assert wt.derived(wt.claims([w])[0], ops), w   # 440,100 / 420,956 − 1 = 4.548%; 420,956 / 440,100 − 1 = −4.350%
    for w in ("3.87%", "Rs 19,145", "Rs 19,143", "4.54%", "4.36%", "4.55", "Rs 861,057", "Rs 4,210"):
        assert not wt.derived(wt.claims([w])[0], ops), w   # a % change only as a percentage; a sum only exact
    # a share of a percentage written with it (review): 1% of 420,956 = 4,209.56; 420,956 × 1.01 = 425,165.56
    ok = wt.chained(wt.claims(["Rs 420,956, 1%"]), sorted(Decimal(x) for x in ("1", "420956")))
    ops, rates = sorted({c[1] for c in ok}), {c[1] / 100 for c in ok if c[2]}
    assert (ops, rates) == ([Decimal(1), Decimal(420956)], {Decimal("0.01")})
    assert [wt.derived(wt.claims([w])[0], ops, rates)
            for w in ("Rs 4,210", "Rs 425,166", "Rs 416,746", "Rs 4,211")] == [True, True, True, False]


def _refused(texts, shown):
    return [p.message.split(":")[0] for p in wt.WriteTools._unsourced(texts, sorted(Decimal(x) for x in shown))]


def test_a_written_chain_counts_each_step_written_and_never_an_unwritten_one():
    """Fix 0.9.4 (the local follow-up refused 3 times): a claim one step from numbers written with it, each shown or
    itself such a step, to a fixed point of at most 3 rounds; never a step left out, nor an invented number."""
    shown = ("3500", "3570.89", "373136")   # $3,500 and $3,570.89 a troy ounce; parity Rs 373,136
    texts = ["World gold is $3,570.89.",
             "A $3,500 retest cuts parity by 1.985% (Rs 7,407 of Rs 373,136) to Rs 365,729."]
    assert _refused(texts, shown) == [], ("1.985% from $3,570.89 to $3,500; Rs 7,407 is 1.985% of Rs 373,136; "
                                          "Rs 365,729 the difference")
    assert _refused(texts[1:], shown) == ["1.985%", "Rs 7,407", "Rs 365,729"], "an operand is written, never only seen"
    assert _refused(["Rs 365,728 (Rs 373,136 × 3,500 / 3,570.89)."], shown) == ["Rs 365,728"], "the middle unwritten"
    assert _refused(["Parity Rs 373,136 falls to Rs 361,234."], shown) == ["Rs 361,234"], "invented"
    rough = ["World gold is $3,570.89, its 5 Nov low $3,496; parity Rs 373,136.",
             "If gold falls 2.1%, parity goes to Rs 365,300."]   # review: a 2-figure % (3,570.89 to 3,496: -2.097%)
    assert _refused(rough, shown + ("3496",)) == ["Rs 365,300"], "a rough % carries no price worked from it"
    chain = ("Rs 1,000 and Rs 250 make Rs 1,250; with Rs 1,000, Rs 2,250; with Rs 1,250, Rs 3,500; with Rs 2,250, "
             "Rs 5,750.")
    assert _refused([chain], ("1000", "250")) == ["Rs 5,750"], "four steps: the fourth is past 3 rounds"


def test_a_derived_number_needs_both_numbers_written_with_it(rig):
    rig.state.numbers |= wt.numbers_in({"result": "(Illustrative) The 9 Nov high was Rs 440,100."})
    told = reasoning(rig.state)
    told["premortem"]["would_reverse_if"] = "(Illustrative) The TT-bar buy climbs Rs 19,144, or 4.55%, to the high."
    assert first(rig.tools.write_reasoning(told)) == (
        "Rs 19,144: no answer, page, record or brief of this run shows it (your tool input does not count), nor is it "
        "one step (sum, difference, midpoint, product, ratio or %) from two numbers written with it, each shown or "
        "itself such a step. Take it from a tool (convert_currency and convert_units for longer sums), write each "
        "step, or leave it out.")
    rig.state.numbers |= wt.numbers_in({"result": "(Illustrative) Parity Rs 404,142; world $3,871.09 an ounce; "
                                                  "TT-bar buy Rs 404,878; flat band Rs 3,200."})
    told["premortem"]["would_reverse_if"] = ("(Illustrative) Parity Rs 404,142 over world $3,871.09 an ounce and "
                                             "0.375 is a dollar of 278.4.")
    assert first(rig.tools.write_reasoning(told)).startswith("278.4: no answer"), "a chain of two steps never is"
    told["premortem"]["would_reverse_if"] = ("(Illustrative) The TT-bar buy climbs from Rs 420,956 by Rs 19,144, or "
                                             "4.55%, to the Rs 440,100 high; parity Rs 404,142 over world $3,871.09 "
                                             "an ounce is 104.4 rupees a dollar-ounce; back above Rs 408,078 "
                                             "(Rs 404,878 plus Rs 3,200).")
    ok(rig.tools.write_reasoning(told)), "one step each: a difference, a % change, a ratio, a sum (17-18 Nov)"


def test_a_number_from_a_tool_answer_or_the_view_itself_may_be_claimed(rig):
    reasoned(rig)
    told = view(drivers=_driver(statement="(Illustrative) Gold fell Rs 1,300 a tola; a 50% chance it recovers."))
    assert "Rs 1,300: no answer, page, record" in first(rig.tools.write_view(told)), "the view's own 50% is fine"
    rig.state.numbers |= wt.numbers_in({"title": "(Illustrative) Gold price falls by Rs1,300 per tola"})
    ok(rig.tools.write_view(told))


def test_levels_are_points_to_re_decide_on_the_board_prices_each_with_its_evidence(rig):
    """How close a level may sit is the critic's judgment (C4, C13), never a refusal; its evidence was shown."""
    reasoned(rig)
    near = rig.tools.write_view(view(levels=[level("BUY", 1, "422500"), level("BUY", "all", "430000"),
                                             level("SELL", 1, "420956"), level(evidence=["https://example.org/x"])]))
    assert [(e.field, e.message) for e in near.errors] == [
        ("evidence", "https://example.org/x is cited, but this run did not show it: cite only ids from the brief or a "
                     "tool answer, or URLs you searched or fetched in this run."),
        ("levels/1/tolas", "Level 2: a BUY level needs whole tolas."),
        ("levels/2/price", "Level 3 (sell 1 tola if the case holds) is the TT-bar buy now: a level is a price to "
                           "re-decide at, away from it.")]
    ok(rig.tools.write_view(view(levels=[level("BUY", 1, "424000"), level("SELL", "all", "419000")])))
    buy, sell = ({k: v for k, v in x.items() if k != "premium_check"}   # its own test
                 for x in rig.tools.latest_view()["extensions"][wt.SIGNALS]["levels"])
    assert buy == level("BUY", 1, "424000.00") | {
        "label": "buy 1 tola if the case holds", "board": {"series": TT, "side": "sell"}, "crosses": "above",
        "board_now": "422156.00", "distance": "1844.00", "other_board_now": "420956.00", "set_on": "2026-10-27",
        "first_price": "424000.00", "first_deadline": "2026-11-10", "edge": {
            "expected_entry": "424809", "edge_rs": "-2653", "edge_pct": "-0.63", "waiting_cost": WAITING}}
    assert sell == level("SELL", "all", "419000.00") | {
        "label": "sell all if the case holds", "board": {"series": TT, "side": "buy"}, "crosses": "below",
        "board_now": "420956.00", "distance": "-1956.00", "other_board_now": "422156.00", "set_on": "2026-10-27",
        "first_price": "419000.00", "first_deadline": "2026-11-10"}   # 0.3 × 424,000 + 0.7 × (422,156 + 3,000)


def test_each_level_carries_historys_odds_of_reaching_it_and_the_answer_lists_them(rig, monkeypatch):
    """Code's history_odds on each level, 7 and 28 days (its own board's closes, else parity's), never the model's
    claim, and in write_view's answer so the final view's reason may quote them; none when history is short."""
    from datetime import date, timedelta
    from goldpaper.knowledge import analysis as an
    closes = [an.Point(date(2025, 1, 1) + timedelta(days=i), Decimal(98 if i % 10 == 2 else 100), ("x",))
              for i in range(600)]
    monkeypatch.setattr(an, "points", lambda store, cutoff, s: closes if s == "parity" else [])
    reasoned(rig)
    r = rig.tools.write_view(view(levels=[level("BUY", 1, "424000"), level("SELL", "all", "412537")]))
    buy, sell = rig.tools.latest_view()["extensions"][wt.SIGNALS]["levels"]
    assert validate(rig.tools.latest_view()) == [] and buy["history_odds"][0]["reached"]["share"] == "0.10"
    assert [(x["days"], x["series"], x["reached"]["share"]) for x in sell["history_odds"]] == [
        (7, "parity", "0.70"), (28, "parity", "0.90")]   # 2% under the TT-bar buy: every dip but from one
    history = [w.message for w in r.warnings if w.code == "LEVEL_HISTORY"]
    assert history == [wt.level_history(1, buy), wt.level_history(2, sell)]
    assert history[1].startswith(
        "Level 2 (sell all at Rs 412,537, 2.0% below the TT-bar buy): in history it was reached within 7 days 70% of "
        "the time (") and history[1].endswith(f"; parity {closes[0].day} to {closes[-1].day}.")
    assert buy["history_chance"] == {"days": 14, "share": "0.10"}, "at its own 14 days (both windows 10% here)"
    assert {"70", "90"} <= rig.state.numbers, "shown by code: a reason may quote them"


def test_a_critique_is_a_critic_report_with_its_objections_and_checklist(rig):
    d = drafted(rig)
    driver = ids(d)[0]
    c = critiqued(rig, objection("C1", "blocking", WEB_URL), objection("C12", "blocking", driver),
                  objection("C3", evidence=[WEB_URL]), objection("C4", "minor", rig.state.read_ids[0]))
    assert validate(c) == [] and c["producer"]["name"] == "critic" and "views" not in c
    assert [f["type"] for f in c["findings"]] == ["objection"] * 4 and c["findings"][0]["category"] == "other"
    assert [f["extensions"][wt.OBJECTION] for f in c["findings"][:3]] == [
        {"check": "C1", "severity": "blocking", "target": WEB_URL, "fix": "(Illustrative) Weigh it.", "evidence": []},
        {"check": "C12", "severity": "blocking", "target": driver, "fix": "(Illustrative) Weigh it.", "evidence": []},
        {"check": "C3", "severity": "major", "target": None, "fix": "(Illustrative) Weigh it.",
         "evidence": [WEB_URL]}]
    cl = c["extensions"][wt.CHECKLIST]
    assert (cl["reviews"], cl["reasoning"], cl["round"]) == (d["report_id"], rig.state.reasoning_id, 1)
    assert [x["result"] for x in cl["checks"]] == ["fail", "pass", "fail", "fail"] + ["pass"] * 7 + ["fail"] + [
        "pass"] * 2
    assert c["summary"] == f"Critique of view {d['report_id']}: 2 blocking, 1 major, 1 minor objections."
    assert rig.state.writes[-1] == {"tool": "write_critique", "record_id": c["report_id"]}


def test_prechecks_count_the_cited_urls_opened_when_the_view_is_written(rig):
    st = rig.state
    st.web.append({"at": RUN_AT, "tool": "WebSearch", "input": "gold", "result_hash": "sha256:" + "0" * 64,
                   "urls": ["https://example.org/search-hit"]})
    reasoned(rig)
    cites = [WEB_URL, "https://example.org/search-hit", st.read_ids[0]]
    assert "Driver 1 cites https://example.org/search-hit, which you have not read" in first(
        rig.tools.write_view(view(evidence=cites))), "a driver cites only pages it opened (Stage 8)"
    long_view = {"text": "(Illustrative) Gold sits below its high.", "evidence": cites}
    ok(rig.tools.write_view(view(evidence=[WEB_URL, st.read_ids[0]], long_view=long_view)))
    facts = {"urls_cited": 2, "urls_opened": 1}
    assert rig.tools.latest_view()["extensions"][wt.SIGNALS]["prechecks"] == facts, "a search result is not opened"
    fetched(st, "https://example.org/search-hit")                      # the critic opens it later: facts stand
    assert critiqued(rig)["extensions"][wt.CHECKLIST]["reviews"] == rig.tools.latest_view()["report_id"]
    assert rig.tools.latest_view()["extensions"][wt.SIGNALS]["prechecks"] == facts


@pytest.mark.parametrize("make, field, words", [
    (lambda: critique(objection("C3", "blocking", WEB_URL)), "objections/0",
     "Objection 1 (C3) can be major or minor, not blocking: blocking is for C1, C2, C8, C10 and C12."),
    (lambda: critique(objection("C1", "blocking")), "objections/0",
     "Objection 1 (C1) is blocking, so it names its target"),
    (lambda: critique(objection("C1", "blocking", "https://example.org/elsewhere")), "objections/0",
     "Objection 1 (C1) targets https://example.org/elsewhere, which is not a driver of view"),
    (lambda: critique(objection("C3")) | {"checks": critique()["checks"]}, "objections/0",
     "Objection 1 (C3): mark C3 fail in the checklist."),
    (lambda: critique() | {"checks": [dict(x, result="fail") if x["check"] == "C9" else x
                                      for x in critique()["checks"]]}, "checks",
     "C9 is marked fail but has no objection: add one, or mark it pass or n_a."),
    (lambda: critique() | {"checks": critique()["checks"][:11] + critique()["checks"][:1]}, "checks",
     "checks must hold each of C1 to C14 once."),
    (lambda: critique() | {"checks": critique()["checks"][:13]}, "checks",
     "checks must hold each of C1 to C14 once."),   # the stored contract still takes 12 and 13: older critiques
    (lambda: critique(objection("C5", evidence=["https://example.org/unread"])), "objections/0/evidence",
     "Objection 1 (C5) cites https://example.org/unread, which this run did not show you."),
])
def test_a_wrong_critique_is_refused_with_the_field_to_fix(rig, make, field, words):
    drafted(rig)
    r = as_critic(rig, make())
    assert r.status == "rejected" and any(e.field == field and words in e.message for e in r.errors), r.errors
    assert [w["tool"] for w in rig.state.writes] == ["write_reasoning", "write_view"]


def test_the_final_answers_every_blocking_and_major_objection(rig):
    d = drafted(rig)
    c = critiqued(rig, objection("C1", "blocking", WEB_URL), objection("C3"), objection("C4", "minor"),
                  objection("C9", "minor"))
    b, m, _, nine = ids(c)
    assert [e.message for e in rig.tools.write_view(view("final")).errors] == [
        f"Answer objection {b} (C1, blocking): accept it, or reject it with a reason and evidence.",
        f"Answer objection {m} (C3, major): accept it, or reject it with a reason and evidence.",
        f"Answer objection {nine} (C9, minor): accept it, or reject it with a reason and evidence."], \
        "a minor objection needs no answer, but the trade not taken (C9) always does"
    wrong = [answer(b), answer(b), answer("fnd_01M5Z80K90E4M2JBPP4EF0ZKYE"), answer(m, "reject"), answer(nine)]
    assert [e.message for e in rig.tools.write_view(view("final", answers=wrong)).errors] == [
        f"fnd_01M5Z80K90E4M2JBPP4EF0ZKYE is not an objection of critique {c['report_id']}.",
        "Answer each objection once.", f"Your reject of {m} needs evidence: an id or URL this run showed."]
    ok(rig.tools.write_view(view("final", answers=[answer(b), answer(m), answer(nine, "reject", [WEB_URL])])))
    f = rig.tools.latest_view()
    s = f["extensions"][wt.SIGNALS]
    assert validate(f) == [] and f["opinion_stage"] == "final" and f["summary"].startswith("Final view: ")
    assert (s["draft_ref"], s["critique_ref"], s["round2"], s["struck"]) == (d["report_id"], c["report_id"], False,
                                                                             [])
    assert [a["objection"] for a in s["answers"]] == [b, m, nine]


def test_a_rejected_blocking_objection_goes_back_to_the_critic_then_strikes_its_target(rig, reference):
    st = rig.state
    d = drafted(rig)
    fetched(st, FED)
    (b1,) = ids(critiqued(rig, objection("C1", "blocking", WEB_URL)))
    r = ok(rig.tools.write_view(view("final", answers=[answer(b1, "reject", [FED])])))
    f1 = rig.tools.latest_view()
    assert [w.code for w in r.warnings] == ["LEVEL_PREMIUM", "LEVEL_EDGE", "ROUND_TWO"] and f1["extensions"][
        wt.SIGNALS]["round2"]
    assert f1["extensions"][wt.SIGNALS]["struck"] == []
    assert "The critic reviews your latest view next" in first(rig.tools.write_decision(decide()))
    c2 = critiqued(rig, objection("C1", "blocking", WEB_URL))
    assert (c2["extensions"][wt.CHECKLIST]["reviews"], c2["extensions"][wt.CHECKLIST]["round"]) == (f1["report_id"], 2)
    (b2,) = ids(c2)
    assert first(rig.tools.write_view(view("final", answers=[answer(b2, "reject", [FED])]))) == (
        f"{WEB_URL} is struck: you rejected a blocking objection against it at the critique cap, so leave it out of "
        "your evidence, or accept the objection.")
    r2 = ok(rig.tools.write_view(view("final", evidence=[FED], answers=[answer(b2, "reject", [FED])])))
    s = rig.tools.latest_view()["extensions"][wt.SIGNALS]
    assert [w.code for w in r2.warnings] == ["LEVEL_PREMIUM", "LEVEL_EDGE"] and (s["round2"], s["struck"]) == (
        False, [WEB_URL])
    assert (s["draft_ref"], s["critique_ref"]) == (d["report_id"], c2["report_id"])
    assert first(as_critic(rig, critique())) == "There is no view waiting for a critique.", "at most two critiques"
    ok(rig.tools.write_decision(decide()))
    assert [wt.write_stage(w) for w in st.writes] == ["reasoning", "draft", "critique", "final", "critique", "final",
                                                      "decision"]
    assert reference.stage_problems(stage_events(rig.runlog), st.gate_run()) == []


def test_a_changed_trade_goes_back_to_the_critic(rig):
    drafted(rig)
    critiqued(rig)
    assert [w.code for w in ok(rig.tools.write_view(view("final", action="HOLD"))).warnings] == [
        "LEVEL_PREMIUM", "LEVEL_EDGE", "ROUND_TWO"]


def test_with_one_critique_allowed_a_rejected_blocking_objection_strikes_at_once(rig):
    """A struck driver strikes the evidence it rests on: the final cannot restate it under a new id."""
    rig.state.critique_cap = 1            # degrade mode, or too little time for round 2
    driver = ids(drafted(rig))[0]
    fetched(rig.state, FED)
    (b,) = ids(critiqued(rig, objection("C12", "blocking", driver)))
    assert first(rig.tools.write_view(view("final", action="HOLD", answers=[answer(b, "reject", [FED])]))) == (
        f"{WEB_URL} is struck: you rejected a blocking objection against it at the critique cap, so leave it out of "
        "your evidence, or accept the objection.")
    r = ok(rig.tools.write_view(view("final", action="HOLD", evidence=[FED], answers=[answer(b, "reject", [FED])])))
    s = rig.tools.latest_view()["extensions"][wt.SIGNALS]
    assert [w.code for w in r.warnings] == ["LEVEL_PREMIUM", "LEVEL_EDGE"] and (s["round2"], s["struck"]) == (
        False, [driver, WEB_URL])
    ok(rig.tools.write_decision(decide("HOLD")))


@pytest.mark.parametrize("verdict, contested", [("accept", False), ("reject", True)])
def test_a_rejected_major_objection_tags_the_decision_contested(rig, verdict, contested):
    drafted(rig)
    (m,) = ids(critiqued(rig, objection("C6")))
    ok(rig.tools.write_view(view("final", answers=[answer(m, verdict, [WEB_URL])])))
    d = rig.store.reader.record(ok(rig.tools.write_decision(decide())).record_id).body
    assert validate(d) == [] and d["contested"] is contested and d["view_ref"] == rig.tools.latest_view()["report_id"]


# ---- wake-ups: conditions code checks between runs (Stage 7)

MON = "2026-11-02T13:00:00Z"               # Mon 2 Nov 2026, 18:00 PKT: the US jobs report is on Fri 6 Nov, 18:30 PKT


def wake(kind, condition, expires="2026-11-07", **kw):
    return {"kind": kind, "condition": condition, "reason": "(Illustrative) The rupee is unsettled.",
            "evidence": [WEB_URL], "expires_at": expires} | kw


BELOW = {"series": TT, "side": "buy", "measure": "level", "window": None, "op": "lt", "threshold": "415000"}


@pytest.fixture
def monday(kstore, settings):
    kstore.prices(shift(MON, minutes=-10))
    rig = make_rig(kstore, settings, state=make_state(run_id=new_id("run", parse_utc(MON)), as_of=MON))
    brief(rig)
    reasoned(rig)
    return rig


def test_each_wake_up_kind_is_stored_in_utc_with_its_condition_checkable_by_code(monday):
    ok(monday.tools.write_view(view(wake_ups=[
        wake("time", {"at": "2026-11-05T14:00+05:00"}, "2026-11-06"), wake("price", {"test": BELOW}),
        wake("news", {"categories": ["geopolitics"], "words": ["Hormuz"]}), wake("voice", {"forecaster_id": "fcr_ing"}),
        wake("calendar", {"event": "US jobs report for October", "at": "2026-11-06T09:00+05:00"})])))
    stored = monday.tools.latest_view()["extensions"][wt.SIGNALS]["wake_ups"]   # a calendar time given: code's kept
    assert [(w["kind"], w["condition"], w["expires_at"]) for w in stored] == [
        ("time", {"at": "2026-11-05T09:00:00Z"}, "2026-11-06T18:59:59Z"),
        ("price", {"test": BELOW}, "2026-11-07T18:59:59Z"),
        ("news", {"categories": ["geopolitics"], "words": ["Hormuz"]}, "2026-11-07T18:59:59Z"),
        ("voice", {"forecaster_id": "fcr_ing"}, "2026-11-07T18:59:59Z"),
        ("calendar", {"event": "US jobs report for October", "at": "2026-11-06T13:30:00Z"}, "2026-11-07T18:59:59Z")]


def test_a_wake_up_code_cannot_check_or_that_outlives_7_days_is_refused(monday):
    r = monday.tools.write_view(view(wake_ups=[
        wake("price", {"test": BELOW}, "2026-11-20"), wake("time", {"at": "2026-11-02T12:00+05:00"}),
        wake("price", {"test": BELOW | {"op": "gt"}}), wake("news", {"categories": ["geopolitics.moon"]}),
        wake("voice", {"forecaster_id": "fcr_lbma_survey"}), wake("calendar", {"event": "FOMC rate decision"}),
        wake("time", {"at": "2026-11-05T14:00+05:00", "event": "US jobs report for October"}),
        wake("news", {"words": ["Hormuz"]}, evidence=["https://example.org/unseen"])]))
    assert [(e.field, e.message) for e in r.errors] == [
        ("wake_ups/0", "Wake-up 1: it expires after the cutoff, at most 7 days on."),
        ("wake_ups/1", "Wake-up 2: its time comes after the cutoff and by its expiry."),
        ("wake_ups/2", "Wake-up 3: its test is already true at the cutoff."),
        ("wake_ups/3", "Wake-up 4: geopolitics.moon is not a category."),
        ("wake_ups/4", "Wake-up 5: fcr_lbma_survey has no feed of its own: watch for it with a news wake-up's "
                       "words."),
        ("wake_ups/5", "Wake-up 6: no calendar event named 'FOMC rate decision' comes before it expires."),
        ("wake_ups/6", "Wake-up 7: a time wake-up's condition has at only."),
        ("evidence", "https://example.org/unseen is cited, but this run did not show it: cite only ids from the brief "
                     "or a tool answer, or URLs you searched or fetched in this run.")]


def test_after_an_extra_run_today_each_wake_up_says_why_another_run(monday, kstore):
    kstore.writer.append_run(Run(run_id="run_01M8RWQZ00E4M2JBPP4EF0ZKYE", root_run_id="run_01M8RWQZ00E4M2JBPP4EF0ZKYE",
                                 mode="live", kind="event", scheduled_for="2026-11-02T09:00:00Z", status="decided"))
    assert first(monday.tools.write_view(view(wake_ups=[wake("price", {"test": BELOW})]))) == (
        "Wake-up 1: the day has had an extra run: why_another says what is still unstable, what that run found and "
        "why the next routine run is too late.")
    why = "(Illustrative) The 14:00 run found the rupee still sliding; at 18:00 the board will have moved."
    ok(monday.tools.write_view(view(wake_ups=[wake("price", {"test": BELOW}, why_another=why)])))
    assert monday.tools.latest_view()["extensions"][wt.SIGNALS]["wake_ups"][0]["why_another"] == why


def premium_week(kstore, settings):
    """World gold $4,000 and the dollar 280/282 all week: parity Rs 421,500. The TT-bar buy 4% over it at the cutoff;
    this week 2%, 3% and 5% (a 4.5% read 30 minutes after the 3% one and a 9% read with the board shut not counted;
    a 0% read 8 days back outside the week). The rig at RUN_AT with its brief shown."""
    for days, hours, pct in ((-8, 0, 0), (-6, 0, 2), (-5, 0, 3), (-5, 0.5, 4.5), (-4, 5.17, 9), (-3, 0, 5), (0, 0, 4)):
        buy = (Decimal(421500) * (100 + Decimal(str(pct))) / 100).quantize(Decimal(1))
        kstore.prices(shift("2026-10-27T12:50:00Z", days=days, hours=hours), overrides={
            ("gold.world.spot.usd_oz", "spot"): "4000.00", ("fx.usdpkr.open_market", "buy"): "280.00",
            ("fx.usdpkr.open_market", "sell"): "282.00", (TT, "buy"): str(buy), (TT, "sell"): str(buy + 1200)})
    rig = make_rig(kstore, settings)
    brief(rig)
    return rig


def test_each_level_carries_its_premium_facts_and_the_answer_says_them(kstore, settings):
    """premium_check on each level: the premium now (the long view's), this week's at each open-board read an hour
    apart, the premium the level needs at today's parity, and the world price that reaches it at today's premium;
    write_view's answer says it, so a reason may quote it."""
    rig = premium_week(kstore, settings)
    assert kstore.reader.latest_observation(TT, "buy", observed_by=shift(RUN_AT, days=-4, hours=5.17)).flags == (
        "market_closed",), "23:00 PKT: the board is shut"
    reasoned(rig)
    reach = level("BUY", 1, "426915") | {"reason": "(Illustrative) World gold near $3,885 at today's premium."}
    assert "3,885: no answer, page, record or brief" in first(rig.tools.write_view(view(levels=[reach])))
    r = ok(rig.tools.write_view(view(levels=[level("BUY", 1, "426915"), level("SELL", "all", "446790")])))
    buy, sell = (x["premium_check"] for x in rig.tools.latest_view()["extensions"][wt.SIGNALS]["levels"])
    week = {"min": "2.00", "median": "3.50", "max": "5.00", "n": 4}
    assert buy == {"now_pct": "4.00", "week": week, "needs_pct": "1.00",   # (426,915 - 1,200) / 421,500 - 1
                   "world_needed": {"usd": "3884.62", "pct": "-2.88"}}  # $4,000 × 1.01 / 1.04
    assert sell == {"now_pct": "4.00", "week": week, "needs_pct": "6.00",  # 446,790 / 421,500 - 1
                    "world_needed": {"usd": "4076.92", "pct": "1.92"}}  # $4,000 × 1.06 / 1.04
    assert validate(rig.tools.latest_view()) == []
    assert [w.message for w in r.warnings if w.code == "LEVEL_PREMIUM"] == [
        "Level 1 (buy 1 tola at Rs 426,915): reached if world gold falls to about $3,885 (−2.9%) with today's 4.0% "
        "premium; at today's world price the premium would have to drop to 1.0% (this week 2.0% to 5.0%).",
        "Level 2 (sell all at Rs 446,790): reached if world gold rises to about $4,077 (+1.9%) with today's 4.0% "
        "premium; at today's world price the premium would have to rise to 6.0% (this week 2.0% to 5.0%)."]
    as_critic(rig, critique())
    ok(rig.tools.write_view(view("final", levels=[reach])))   # its numbers were shown by code
    from goldpaper.agent.specialists import shared_facts
    from goldpaper.knowledge.context import critic_brief
    line = ("Local premium this week (the TT-bar buy over parity at each read with the board open, an hour apart): "
            "2.00% to 5.00% (median 3.50%), 4 reads.")
    assert f"- {line}\n" in brief(make_rig(kstore, settings)).text, "the predictor's prices block"
    assert f"- {line} Each level's premium_check holds what it needs (C13)." in critic_brief(
        rig.state, kstore.reader, registries=kstore.registries, rules=settings.rules).text
    assert f"- {line}" in shared_facts(kstore.reader, rig.state.cutoff, kstore.registries, Decimal(2000))[0]


def test_no_premium_check_without_parity(rig, monkeypatch):
    from goldpaper.knowledge import analysis as an
    closes = an.points(rig.store.reader, rig.state.cutoff, "tt_bar_buy")
    monkeypatch.setattr(an, "points", lambda store, cutoff, s: [] if s == "parity" else closes)
    reasoned(rig)
    r = ok(rig.tools.write_view(view()))
    (lv,) = rig.tools.latest_view()["extensions"][wt.SIGNALS]["levels"]
    assert "premium_check" not in lv and not [w for w in r.warnings if w.code == "LEVEL_PREMIUM"]


# --- Stage 15: commitment and the edge of waiting

def _wait(rig, *levels, **kw):
    """A draft that waits, with `levels` (or none, with no_level)."""
    return rig.tools.write_view(view(action="HOLD", levels=list(levels), **kw))


def _refusals(r):
    return [(e.field, e.message) for e in r.errors]


@pytest.mark.parametrize("make, field, words", [
    *[(lambda d=d: level(deadline=d), "levels/0/deadline",
       "Level 1: its deadline is a real Karachi date after today, by 2026-11-17 at the latest.")
      for d in ("2026-10-27", "2026-11-18", "2026-11-31")],
    (lambda: level(fallback={"action": "buy"}), "levels/0/fallback", "Level 1: a fallback buy needs its tolas."),
    (lambda: level(fallback={"action": "none"}), "levels/0/fallback_why",
     "Level 1: a fallback of none needs fallback_why: why not buy at market if the level is not reached by its "
     "deadline."),
    (lambda: level(fallback={"action": "none"}, fallback_why="(Illustrative) Rs 401,234 is too far."), None,
     "Rs 401,234: no answer"),
])
def test_a_level_stands_at_most_21_days_with_a_fallback(rig, make, field, words):
    """Stage 15: every level has a real deadline after today and at most Rules.level_deadline_max_days on, and a
    fallback: a buy of whole tolas, or none with its reason (number-checked)."""
    reasoned(rig)
    r = rig.tools.write_view(view(levels=[make()]))
    assert any(e.field == field and words in e.message for e in r.errors), r.errors
    ok(rig.tools.write_view(view(levels=[level(deadline="2026-11-17")])))


def test_the_edge_of_waiting_is_worked_from_the_levels_own_odds(rig):
    """Stage 15: expected entry = 30% × Rs 410,000 + 70% × (Rs 422,156 + the Rs 3,000 waiting cost) = Rs 420,609.20,
    Rs 1,546.80 (0.37%) under the sell now; in write_view's answer and the owner's plan line."""
    reasoned(rig)
    r = ok(rig.tools.write_view(view()))
    (lv,) = rig.tools.latest_view()["extensions"][wt.SIGNALS]["levels"]
    assert (lv["deadline"], lv["reach_chance"], lv["fallback"]) == ("2026-11-10", "0.3", {"action": "buy", "tolas": 1})
    assert lv["edge"] == {"expected_entry": "420609", "edge_rs": "1547", "edge_pct": "0.37", "waiting_cost": WAITING}
    assert [w.message for w in r.warnings if w.code == "LEVEL_EDGE"] == [
        "Level 1 (buy 1 tola at Rs 410,000 by 10 Nov): your 30% chance gives an expected entry of Rs 420,609 (waiting "
        "cost Rs 3,000 over a few days) against Rs 422,156 now: Rs 1,547 (0.37%) cheaper."]
    assert wt.plan_words(lv) == ("Our chance by 10 Nov: 30% · if not reached: buy 1 tola at market · this plan's "
                                 "expected cost vs buying now: Rs 1,547 cheaper.")
    assert wt.plan_words(lv | {"history_chance": {"days": 7, "share": "0.22"}, "fallback": {"action": "none"}}) == (
        "Our chance by 10 Nov: 30% (history 22%) · if not reached: no buy · this plan's expected cost vs buying now: "
        "Rs 1,547 cheaper.")


def test_without_an_edge_a_wait_is_refused_from_the_goals_start(rig):
    """Stage 15: a wait needs a level at least 0.5% cheaper by its own odds, or a waiting cost below -0.5% of the sell
    (-Rs 2,110.78 here); before the goal's start it reads as before."""
    reasoned(rig, 0)
    refused = ("By your own odds, waiting isn't cheaper than buying now (waiting cost Rs 3,000; best level edge {}): "
               "buy a step now (1 tola is fine), or show a level nearer the price, or new evidence (reach_because) "
               "that a level's odds beat history's.")   # fix 0.9.4: never a chance that would pass
    rig.tools.rules = replace(rig.tools.rules, goal_since="2026-10-01")
    two = (level(), level(price="380000", reach_chance="0.05"))
    assert _refusals(_wait(rig, *two)) == [("proposed/action", refused.format("0.37%"))]
    assert _refusals(_wait(rig, level(price="425000"))) == [("proposed/action", refused.format("-0.70%"))]
    assert _refusals(_wait(rig, no_level="(Illustrative) None.")) == [("proposed/action", refused.format("none"))]
    ok(_wait(rig, level(reach_chance="0.5")))   # 0.5 × 410,000 + 0.5 × 425,156: Rs 4,578 (1.08%) cheaper
    assert rig.tools.latest_view()["extensions"][wt.SIGNALS]["levels"][0]["edge"]["edge_pct"] == "1.08"


def test_within_three_days_of_a_buy_a_wait_needs_no_edge(kstore, settings):
    """Owner (24 Nov): never rush. Yesterday bought a step, so today's wait without an edge (0.37%) stands."""
    waited(kstore, settings, [level()], buy=1)
    ok(_wait(goal_rig(kstore, settings), level()))

def test_within_three_days_of_a_buy_a_step_without_an_edge_waits_too(kstore, settings):
    """Owner (24 Nov), live 2 Dec: a second no-edge step two days after the first is refused; a wait stands."""
    waited(kstore, settings, [level()], buy=1)
    rig = goal_rig(kstore, settings)
    assert "Steps are paced: we bought" in " ".join(e.message for e in rig.tools.write_view(view()).errors)
    ok(_wait(rig, level()))


def test_no_buy_fills_at_a_board_marked_closed(kstore, settings):
    """Live 2 Dec, 21:01 PKT: the TT-bar read was marked market_closed; a BUY is refused, a wait is not."""
    rig = goal_rig(kstore, settings, as_of="2026-10-27T18:10:00Z")   # read 23:00 PKT: the board is shut
    assert "The local market is closed" in " ".join(e.message for e in rig.tools.write_view(view()).errors)
    ok(_wait(rig, level()))   # no edge (0.37%) and no recent buy: a wait still stands while the board is shut
    assert rig.state.tag == "board_closed"


def test_a_wait_whose_waiting_cost_is_below_the_bar_needs_no_level_edge(kstore, settings):
    """Stage 15: likely cheaper later by -Rs 2,228 a tola (up Rs 3,544 at 50%, down Rs 20,000 at 20%): a wait
    stands, and the edge counts no negative waiting cost (0.3 × 410,000 + 0.7 × 422,156 = Rs 418,509.20)."""
    rig = goal_rig(kstore, settings)
    assert rig.readers.remaining_move_after_costs(1, [{"price": "424500", "chance": "0.5"}, {
        "price": "420956", "chance": "0.3"}, {"price": "400956", "chance": "0.2"}], "days")["waiting_cost"] == "-2228"
    ok(_wait(rig, level()))
    s = rig.tools.latest_view()["extensions"][wt.SIGNALS]
    assert (s["proposed"]["waiting_cost"]["rs_per_tola"], s["levels"][0]["edge"]) == ("-2228.00", {
        "expected_entry": "418509", "edge_rs": "3647", "edge_pct": "0.86", "waiting_cost": {
            "horizon": "days", "rs_per_tola": "-2228.00"}})


def test_a_level_reached_since_the_last_run_is_not_lowered_without_new_evidence(kstore, settings):
    """The live trail (19-20 Nov): a level of Rs 397,200, the TT-bar sell through it at Rs 388,302, then a wait with
    the level moved down to Rs 381,000: refused; buying, keeping the level, or new evidence opened this run is fine."""
    waited(kstore, settings, [level(price="397200")], sell="402912")
    kstore.prices("2026-10-27T06:21:00Z", overrides=board("388302"))   # 11:21 PKT, the counter open
    rig = goal_rig(kstore, settings, sell="393226")
    lower = level(price="381000", reach_chance="0.6")   # its own edge clears 0.5%
    refused = ("lowered_because", "Level Rs 397,200 was reached since the last run (sell Rs 388,302 at 27 Oct 2026, "
                                  "11:21 PKT): buy now, keep it, or say what new evidence (opened this run) changed "
                                  "the call in lowered_because.")
    assert _refusals(_wait(rig, lower)) == [refused]
    assert _refusals(_wait(rig, lower, lowered_because={"text": "(Illustrative) The case broke.", "evidence": [
        WEB_URL]})) == [(refused[0], refused[1] + NOT_NEW.format(WEB_URL))], "cited before"
    fetched(rig.state, "https://example.org/illustrative/new")
    ok(_wait(rig, lower, lowered_because={"text": "(Illustrative) The case broke.",
                                          "evidence": ["https://example.org/illustrative/new"]}))
    s = rig.tools.latest_view()["extensions"][wt.SIGNALS]
    assert s["reached_since_last"] == [{"price": "397200.00", "tolas": 1, "set_on": "2026-10-26",
                                        "first_price": "397200.00", "sell": "388302.00", "at": "2026-10-27T06:21:00Z"}]
    assert (s["levels"][0]["set_on"], s["levels"][0]["first_price"]) == ("2026-10-27", "381000.00"), "4% away: new"


@pytest.mark.parametrize("draft", [view(levels=[level(price="381000", reach_chance="0.6")]),   # buying now
                                   view(action="HOLD", levels=[level(price="397200", reach_chance="0.6"),   # kept
                                                               level(price="381000", reach_chance="0.6")])])
def test_a_reached_level_bought_or_kept_needs_no_reason(kstore, settings, draft):
    waited(kstore, settings, [level(price="397200")], sell="402912")
    kstore.prices("2026-10-27T06:21:00Z", overrides=board("388302"))
    rig = goal_rig(kstore, settings, sell="393226")
    ok(rig.tools.write_view(draft))


def test_reached_reads_only_what_the_cutoff_could_see(kstore, settings):
    """A sell at the level read before the cutoff but stored after it, or read after it, is not seen: no look-ahead;
    a later cutoff sees it."""
    from goldpaper.knowledge import reports as rp
    waited(kstore, settings, [level(price="415000")])
    kstore.obs(TT, "sell", "414500", "2026-10-27T06:00:00Z", stored_at=shift(RUN_AT, minutes=5))
    kstore.obs(TT, "sell", "414000", shift(RUN_AT, minutes=10))
    cutoff = make_state().cutoff
    assert wt.levels_since(kstore.reader, cutoff, rp.last_final(kstore.reader, cutoff)) == ([], [])
    later = make_state(as_of=shift(RUN_AT, hours=1)).cutoff
    (reached,), expired = wt.levels_since(kstore.reader, later, rp.last_final(kstore.reader, later))
    assert (reached["sell"], reached["at"], expired) == ("414500.00", "2026-10-27T06:00:00Z", [])


def test_an_expired_levels_fallback_is_listed_and_taken_or_skipped_on_new_evidence(kstore, settings):
    """Stage 15: a level whose deadline passed unreached is listed for the predictor and the critic with its
    fallback; a proposal that buys less than the fallbacks needs fallback_skipped on new evidence."""
    from goldpaper.knowledge import context
    from goldpaper.config import RULES
    waited(kstore, settings, [level(price="415000", deadline="2026-10-27"), level(price="405000",
                                                                                   fallback={"action": "none"},
                                                                                   fallback_why="(Illustrative) x")])
    rig = goal_rig(kstore, settings, as_of=shift(RUN_AT, days=1), run_id="run_01M62ZMR00E4M2JBPP4EF0ZKYE")
    line = "- Expired: buy 1 tola at Rs 415,000 by 27 Oct, not reached; its fallback: buy 1 tola at market."
    assert line in brief(rig).text
    wait = level(reach_chance="0.5")
    refused = ("fallback_skipped", "Level Rs 415,000's deadline (27 Oct) has come unreached: its fallback is buy 1 "
                                   "tola at market. Propose BUY 1 tola or more, or say what new evidence (opened this "
                                   "run) changed the call in fallback_skipped.")
    assert _refusals(_wait(rig, wait)) == [refused]
    fetched(rig.state, "https://example.org/illustrative/new")
    ok(_wait(rig, wait, fallback_skipped={"text": "(Illustrative) The dollar turned.",
                                          "evidence": ["https://example.org/illustrative/new"]}))
    assert line in context.critic_brief(rig.state, kstore.reader, registries=kstore.registries, rules=RULES).text


# --- Stage 15 review

NEW = "https://example.org/illustrative/new"


def _new(rig, text="(Illustrative) The case broke."):
    """A page fetched this run, cited as the reason."""
    fetched(rig.state, NEW)
    return {"text": text, "evidence": [NEW]}


def test_with_no_cash_for_a_tola_a_wait_needs_no_edge_and_owes_no_level(kstore, settings):
    """Review (1): after BUY 2 the cash (Rs 151,688) buys no tola: a wait without an edge stands, yesterday's level
    may go without a reason, and the answer says why."""
    waited(kstore, settings, [level(reach_chance="0.5")], buy=2)
    rig = goal_rig(kstore, settings)
    r = ok(_wait(rig, no_level="(Illustrative) The budget is spent."))
    assert [w.message for w in r.warnings if w.code == "BUDGET"] == [
        "The cash (Rs 151,688) buys no tola at Rs 424,156 (TT-bar sell + packing): a wait needs no edge, no level is "
        "owed, and no_level may say the budget is spent."]


def test_a_fallback_owed_is_capped_at_what_the_cash_buys_and_owed_on_its_deadline_day(kstore, settings):
    """Review (1, 2): a level due today (its deadline day) with a fallback of 2 tolas while the cash buys 1."""
    waited(kstore, settings, [level(price="415000", deadline="2026-10-27", fallback={"action": "buy", "tolas": 2})],
           buy=1)
    rig = goal_rig(kstore, settings)
    assert _refusals(_wait(rig, level(reach_chance="0.5"))) == [(
        "fallback_skipped", "Level Rs 415,000's deadline (27 Oct) has come unreached: its fallback is buy 2 tolas at "
        "market. Propose BUY 1 tola or more (the cash buys 1), or say what new evidence (opened this run) changed the "
        "call in fallback_skipped.")]


def test_a_fallback_owed_waits_for_an_open_board(kstore, settings):
    """1 Dec: on its deadline day at 23:00 PKT the board is shut, so the fallback buy waits for the next open run."""
    waited(kstore, settings, [level(price="415000", deadline="2026-10-27", fallback={"action": "buy", "tolas": 1})],
           buy=1, as_of="2026-10-24T13:00:00Z")
    ok(_wait(goal_rig(kstore, settings, as_of="2026-10-27T18:10:00Z"), level(reach_chance="0.5")))


def test_a_carried_level_never_moves_its_deadline_later(kstore, settings):
    """Review (2): yesterday's Rs 415,000 by 5 Nov, carried today, can't stand past 5 Nov; a new level can."""
    waited(kstore, settings, [level(price="415000", deadline="2026-11-05", reach_chance="0.5")])
    rig = goal_rig(kstore, settings)
    assert _refusals(_wait(rig, level(price="415000", reach_chance="0.6", deadline="2026-11-10"))) == [(
        "levels/0/deadline", "Level 1: its deadline is a real Karachi date after today, by 2026-11-05 at the latest "
        "(it carries the level first set at Rs 415,000 on 26 Oct).")]
    ok(_wait(rig, level(price="415000", reach_chance="0.6", deadline="2026-11-05"),
             level(price="380000", reach_chance="0.2", deadline="2026-11-17")))


@pytest.mark.parametrize("today, words", [
    ([level(price="380000", reach_chance="0.2")], "dropped"),                 # more than 3% away: a new trail
    ([level(price="410000", reach_chance="0.5")], "lowered"),                 # 1.2% lower: carried, lowered
])
def test_lowering_or_dropping_a_level_needs_new_evidence(kstore, settings, today, words):
    """Review (2): not only a reached level; raising it toward the price, buying, or new evidence is fine."""
    waited(kstore, settings, [level(price="415000", reach_chance="0.5")])
    rig = goal_rig(kstore, settings)
    assert _refusals(_wait(rig, *today)) == [("lowered_because", f"Level Rs 415,000 (set 26 Oct) is {words}: buy now, "
                                              "keep it, or say what new evidence (opened this run) changed the call in "
                                              "lowered_because.")]
    ok(_wait(rig, *today, lowered_because=_new(rig)))


def test_raising_a_level_toward_the_price_needs_nothing(kstore, settings):
    waited(kstore, settings, [level(price="415000", reach_chance="0.5")])
    ok(_wait(goal_rig(kstore, settings), level(price="418000", reach_chance="0.6"),
             level(price="380000", reach_chance="0.2")))   # the edge


def test_new_evidence_is_news_opened_or_a_page_fetched_this_run_and_the_refusal_names_the_rest(kstore, settings):
    """Review (3, 4): the brief's own TT-bar reading or the last view's id is not new evidence."""
    from goldpaper.knowledge import reports as rp
    prev = waited(kstore, settings, [level(price="415000", reach_chance="0.5")])
    rig = goal_rig(kstore, settings)
    obs, last = rp.readable_latest(kstore.reader, rig.state, TT, "sell").observation_id, prev.tools.latest_view()
    r = _wait(rig, level(price="380000", reach_chance="0.2"), lowered_because={
        "text": "(Illustrative) The case broke.", "evidence": [obs, last["report_id"]]})
    assert [m for _, m in _refusals(r)] == [
        "Level Rs 415,000 (set 26 Oct) is dropped: buy now, keep it, or say what new evidence (opened this run) "
        "changed the call in lowered_because." + NOT_NEW.format(f"{obs}, {last['report_id']}")]


def test_each_old_level_is_carried_once_and_only_within_3_percent(kstore, settings):
    """Review (5): two new levels near yesterday's Rs 415,000 (raised toward the price): the nearer carries it, the
    other starts its own trail; one 4% away does too."""
    waited(kstore, settings, [level(price="415000", reach_chance="0.5")])
    rig = goal_rig(kstore, settings)
    ok(_wait(rig, *(level(price=x, reach_chance="0.5") for x in ("417000", "416000", "398000"))))
    assert [(lv["price"], lv["set_on"], lv["first_price"]) for lv in rig.tools.latest_view()["extensions"][
        wt.SIGNALS]["levels"]] == [("417000.00", "2026-10-27", "417000.00"), ("416000.00", "2026-10-26", "415000.00"),
                                   ("398000.00", "2026-10-27", "398000.00")]


def test_a_levels_edge_uses_the_waiting_cost_of_the_horizon_nearest_its_deadline(rig):
    """Review (6): 14 days to 10 Nov is the weeks: the run's weeks answer (Rs 8,000) prices the edge, not the days'
    (Rs 3,000) the view stamps; 0.3 × 410,000 + 0.7 × (422,156 + 8,000) = Rs 424,109.20."""
    reasoned(rig)
    rig.readers.remaining_move_after_costs(1, [{"price": "440956", "chance": "0.5"}, {
        "price": "420956", "chance": "0.3"}, {"price": "410956", "chance": "0.2"}], "weeks")
    rig.readers.remaining_move_after_costs(1, scenarios(), "days")   # the newest: the view's
    r = ok(rig.tools.write_view(view()))
    s = rig.tools.latest_view()["extensions"][wt.SIGNALS]
    assert (s["proposed"]["waiting_cost"], s["levels"][0]["edge"]) == (WAITING, {
        "expected_entry": "424109", "edge_rs": "-1953", "edge_pct": "-0.46", "waiting_cost": {
            "horizon": "weeks", "rs_per_tola": "8000.00"}})
    assert "expected entry of Rs 424,109 (waiting cost Rs 8,000 over a few weeks)" in next(
        w.message for w in r.warnings if w.code == "LEVEL_EDGE")


def test_a_reading_with_the_counter_shut_never_reaches_a_level(kstore, settings):
    """Review (7): Rs 414,500 read at 10:00 PKT, before the counter opens at 11:00, is no reach."""
    from goldpaper.knowledge import reports as rp
    waited(kstore, settings, [level(price="415000")])
    kstore.obs(TT, "sell", "414500", "2026-10-27T05:00:00Z")
    kstore.obs(TT, "sell", "416000", "2026-10-27T06:00:00Z")
    cutoff = make_state().cutoff
    assert wt.levels_since(kstore.reader, cutoff, rp.last_final(kstore.reader, cutoff)) == ([], [])


# --- Stage 16: the event playbook and event-aware buying

JOBS = "US jobs report for October"   # calendar.json: 6 Nov, 08:30 New York (13:30 UTC)


def play(event=JOBS, evidence=(WEB_URL,), **kw):
    """A playbook row: by default the October jobs report, its two branches citing the fetched page."""
    return {"event": event, "branches": [{"when": "Strong", "gold": "down", "we_do": "We buy 1 tola at our buy point.",
                                          "chance": "0.6"}, {"when": "Weak", "gold": "up", "we_do": "We hold.",
                                                             "chance": "0.4"}],
            "evidence": list(evidence)} | kw


PCE = {"name": "US PCE inflation", "at": "2026-10-28T10:00+05:00"}   # 16 hours after the 27 Oct 18:00 PKT run


@pytest.mark.parametrize("make, words", [
    (lambda st: play("US PCE for October"), "Event 1: US PCE for October is not a calendar event: name one (US jobs "
     "report for October; US CPI for October), or give {name, at} from a news item or page opened this run."),
    (lambda st: play({"name": "US PCE inflation", "at": "2026-10-28T10:00"}),
     "Event 1 (US PCE inflation): at is a date-time with its zone."),
    (lambda st: play(PCE, evidence=[next(i for i in st.read_ids if i.startswith("obs_"))]),
     "Event 1 (US PCE inflation) is not on the calendar: cite the news item you opened or the page you fetched this "
     "run that dates it (not opened: obs_"),
    (lambda st: play("US jobs report for November"), "Event 1 (US jobs report for November) is at 4 Dec 2026, 18:30 "
     "PKT: only events after the cutoff and within 21 days; drop it."),
    (lambda st: play({"name": "US PCE inflation", "at": "2026-10-27T10:00+05:00"}),
     "Event 1 (US PCE inflation) is at 27 Oct 2026, 10:00 PKT: only events after the cutoff"),
])
def test_a_playbook_event_is_a_calendar_one_or_one_dated_from_news_opened_this_run(rig, make, words):
    """Stage 16: no remembered dates; within 21 days."""
    reasoned(rig)
    r = rig.tools.write_view(view(playbook=[make(rig.state)]))
    assert any(e.field == "playbook/0/event" and words in e.message for e in r.errors), r.errors


def test_the_playbook_is_stored_with_each_events_time(rig):
    reasoned(rig)
    ok(rig.tools.write_view(view(playbook=[play(), play(PCE)])))
    assert [x["at"] for x in rig.tools.latest_view()["extensions"][wt.SIGNALS]["playbook"]] == [
        "2026-11-06T13:30:00Z", "2026-10-28T05:00:00Z"]


def test_an_events_two_chances_sum_to_1_and_are_stored_rescaled_to_exactly_1(rig):
    """30 Nov: within 0.02 of 1, rescaled to exactly 1 (2 places); further off, refused. The model's own chances are
    numbers its text may quote ('62%'); an older stored row without them is still valid."""
    reasoned(rig)
    strong, weak = play()["branches"]
    r = rig.tools.write_view(view(playbook=[play(branches=[strong | {"chance": "0.6"}, weak | {"chance": "0.3"}])]))
    assert [(e.field, e.message) for e in r.errors] == [("playbook/0/branches", (
        "Event 1 (US jobs report for October): its branches' chances sum to 0.9: make them sum to 1 (each how likely "
        "that outcome is)."))]
    ok(rig.tools.write_view(view(playbook=[play(branches=[strong | {"chance": "0.62", "when": "Strong (62%)"},
                                                          weak | {"chance": "0.39"}])])))
    body = rig.tools.latest_view()
    assert [b["chance"] for b in body["extensions"][wt.SIGNALS]["playbook"][0]["branches"]] == ["0.61", "0.39"]
    for b in body["extensions"][wt.SIGNALS]["playbook"][0]["branches"]:
        del b["chance"]
    assert validate(body, "report") == []


def test_a_level_waiting_for_an_event_is_reached_only_by_readings_after_it(kstore, settings):
    """Stage 16: the 386,000-style level that waits for the print (after) is not reached by the morning's touch; the
    same level without after is."""
    from goldpaper.knowledge import reports as rp
    waited(kstore, settings, [level(price="415000", after="US PCE inflation"), level(price="414000")],
           playbook=[play({"name": "US PCE inflation", "at": "2026-10-27T18:30+05:00"})])
    kstore.prices("2026-10-27T06:00:00Z", overrides=board("413500"))   # 11:00 PKT, before the print
    cutoff = make_state().cutoff
    (reached,), _ = wt.levels_since(kstore.reader, cutoff, prev := rp.last_final(kstore.reader, cutoff))
    assert reached["price"] == "414000.00" and prev["extensions"][wt.SIGNALS]["levels"][0]["after_at"] == \
        "2026-10-27T13:30:00Z"
    kstore.prices("2026-10-27T13:40:00Z", overrides=board("413500"))   # after the print
    later = make_state(as_of=shift(RUN_AT, hours=1)).cutoff
    assert [r["price"] for r in wt.levels_since(kstore.reader, later, prev)[0]] == ["415000.00", "414000.00"]


def test_a_levels_after_names_a_playbook_event_or_a_zoned_time(rig):
    reasoned(rig)
    r = rig.tools.write_view(view(levels=[level(after="tonight")]))
    assert [(e.field, e.message) for e in r.errors] == [
        ("levels/0/after", "Level 1: after is a playbook event's name or a date-time with its zone.")]
    ok(rig.tools.write_view(view(levels=[level(after="2026-10-28T10:00+05:00")])))
    assert rig.tools.latest_view()["extensions"][wt.SIGNALS]["levels"][0]["after_at"] == "2026-10-28T05:00:00Z"


def test_the_live_25_nov_wait_for_the_print_stands(kstore, settings):
    """Regression (25 Nov): yesterday bought a tola and set Rs 386,000 to wait for today's 18:30 PKT inflation print;
    the sell touches it at 11:00 PKT; today's run keeps it and waits: accepted, nothing reached (steps are paced)."""
    pce = play({"name": "US PCE inflation", "at": "2026-10-27T18:30+05:00"}, branches=[
        {"when": "Hotter", "gold": "down", "we_do": "We buy at Rs 386,000.", "chance": "0.3"},
        {"when": "Cooler", "gold": "up", "we_do": "We hold.", "chance": "0.7"}])
    keep = level(price="386000", after="US PCE inflation")
    waited(kstore, settings, [keep], sell="393226", buy=1, playbook=[pce])
    kstore.prices("2026-10-27T06:00:00Z", overrides=board("385900"))   # 11:00 PKT
    rig = goal_rig(kstore, settings, sell="388000")
    ok(_wait(rig, keep, playbook=[pce]))
    assert rig.tools.latest_view()["extensions"][wt.SIGNALS]["reached_since_last"] == []


JOBS_DAY = "2026-11-06T07:00:00Z"   # 12:00 PKT on the jobs report's day: the print at 18:30 PKT, 6.5 hours on


@pytest.mark.parametrize("at, ok_", [(JOBS_DAY, True), (shift(JOBS_DAY, days=-2), False)])
def test_within_24_hours_of_a_calendar_event_a_wait_needs_no_edge(kstore, settings, at, ok_):
    rig = goal_rig(kstore, settings, as_of=at)
    r = _wait(rig, level(), playbook=[play()])
    assert (r.status == "accepted") == ok_ and (ok_ or first(r).startswith("By your own odds")), r.errors


def test_a_news_dated_event_never_lifts_the_edge_rule(kstore, settings):
    """Review (10): a news-dated print 16 hours on (a daily speech could be one) leaves a wait needing its edge."""
    r = _wait(goal_rig(kstore, settings), level(), playbook=[play(PCE)])
    assert first(r).startswith("By your own odds")


def test_a_buy_within_24_hours_of_a_calendar_event_says_why_it_cant_wait(kstore, settings):
    """Stage 16: plainly, on evidence opened this run."""
    rig = goal_rig(kstore, settings, as_of=JOBS_DAY)
    obs = next(i for i in rig.state.read_ids if i.startswith("obs_"))
    words = ("US jobs report for October comes at 6 Nov 2026, 18:30 PKT, within 24 hours: a BUY before it needs "
             "why_before: why waiting those hours costs more, on news you opened with read_news or pages you fetched "
             "this run")
    buy = view(levels=[level(reach_chance="0.5")], playbook=[play()])
    assert _refusals(rig.tools.write_view(buy)) == [("why_before", words + ".")]
    assert _refusals(rig.tools.write_view(buy | {"why_before": {"text": "(Illustrative) The dollar is breaking out.",
                                                                "evidence": [obs]}})) == [
        ("why_before", words + f" (not opened: {obs}).")]
    ok(rig.tools.write_view(buy | {"why_before": {"text": "(Illustrative) The dollar is breaking out.",
                                                  "evidence": [WEB_URL]}}))


def test_a_fallback_is_owed_after_the_event_its_level_waits_for(kstore, settings):
    """Review (1): due on its deadline day only once its after has passed."""
    from goldpaper.knowledge import reports as rp
    waited(kstore, settings, [level(price="400000", deadline="2026-10-27", after="2026-10-27T18:30+05:00")])
    for at, n in ((RUN_AT, 0), (shift(RUN_AT, hours=1), 1)):   # 18:00, then 19:00 PKT
        cutoff = make_state(as_of=at).cutoff
        assert len(wt.levels_since(kstore.reader, cutoff, rp.last_final(kstore.reader, cutoff))[1]) == n, at


def test_no_fallback_is_owed_within_24_hours_of_a_calendar_event(kstore, settings):
    """Review (1): yesterday's level due today, the jobs report at 18:30 PKT: a wait for the print stands."""
    waited(kstore, settings, [level(price="400000", deadline="2026-11-06")], as_of=shift(JOBS_DAY, days=-1))
    ok(_wait(goal_rig(kstore, settings, as_of=JOBS_DAY), level(price="380000", deadline="2026-11-10"),
             playbook=[play()]))


def test_a_refused_event_names_no_levels_after_so_one_resend_fixes_both(rig):
    """Review (2): the news-dated event its page doesn't back and the level waiting for it come back together."""
    reasoned(rig)
    obs = next(i for i in rig.state.read_ids if i.startswith("obs_"))
    r = rig.tools.write_view(view(levels=[level(after="US PCE inflation")], playbook=[play(PCE, evidence=[obs])]))
    assert [e.field for e in r.errors] == ["playbook/0/event", "levels/0/after"]


def test_with_no_calendar_event_ahead_the_refusal_names_none(kstore, settings):
    """Review (3): 12 Nov, the next print 22 days on: no empty list to choose from."""
    rig = goal_rig(kstore, settings, as_of="2026-11-12T07:00:00Z")
    r = rig.tools.write_view(view(levels=[level(deadline="2026-11-20")], playbook=[play("US PCE for October")]))
    assert ("playbook/0/event", "Event 1: US PCE for October is not a calendar event: give {name, at} from a news "
                                "item or page opened this run.") in _refusals(r)


def test_a_levels_after_falls_by_its_deadline_day(rig):
    """Review (5)."""
    reasoned(rig)
    r = rig.tools.write_view(view(levels=[level(deadline="2026-11-05", after="2026-11-06T10:00+05:00")]))
    assert _refusals(r) == [("levels/0/after", "Level 1: its after (6 Nov 2026, 10:00 PKT) is past its deadline day: "
                                               "wait for an earlier event, or set a later deadline.")]


# --- fix 0.9.4: a level's own chance far above history's says why


@pytest.fixture
def history(monkeypatch):
    """History's odds of reaching any level: 10% within 7 days, 31% within 28."""
    from goldpaper.knowledge import analysis as an
    monkeypatch.setattr(an, "reach_odds", lambda series, now, price, days: {
        "days": days, "series": "parity", "from": "2025-01-01", "to": "2026-10-26", "effective_windows": "80.0",
        "reached": {"share": {7: "0.10", 28: "0.31"}[days], "low": "0.05", "high": "0.40"}})


def test_historys_chance_is_read_at_the_levels_own_days():
    """Review 2: linear in days between the 7-day and 28-day windows; one window alone stands for both."""
    odds = [{"days": 7, "reached": {"share": "0.10"}}, {"days": 28, "reached": {"share": "0.31"}}]
    today = date(2026, 10, 27)
    at = lambda end, h=odds: wt.history_at({"deadline": end, "history_odds": h}, today)  # noqa: E731
    assert [at(x) for x in ("2026-10-30", "2026-11-10", "2026-11-17", "2026-11-30")] == [
        (Decimal("0.10"), 3), (Decimal("0.17"), 14), (Decimal("0.24"), 21), (Decimal("0.31"), 34)]
    assert at("2026-11-10", odds[:1]) == (Decimal("0.10"), 14) and at("2026-11-10", []) is None


REFUSED = ("levels/0/reach_because", "Level 1 (Rs 410,000): your chance 35% is 18 points above history's 17% for 14 "
           "days: at most 27% without reach_because. Say why in reach_because, on news you opened with read_news or "
           "pages you fetched this run{}, or use a chance of at most 27%.")
EDGE = ("proposed/action", "By your own odds, waiting isn't cheaper than buying now (waiting cost Rs 3,000; best level "
        "edge 0.26%): buy a step now (1 tola is fine), or show a level nearer the price, or new evidence "
        "(reach_because) that a level's odds beat history's.")   # at 27%: Rs 1,092 cheaper; at its own 35%, 0.55%


def test_a_wait_on_a_chance_far_above_historys_comes_back_with_both_refusals_at_once(kstore, settings, history):
    """Review 1, 2, 5: a 14-day level at 35% against history's 17% for 14 days; its edge counts at most 27% until a
    reason opened this run backs it, so the no-edge refusal comes with the first, never on the next resend."""
    rig = goal_rig(kstore, settings)
    obs = next(i for i in rig.state.read_ids if i.startswith("obs_"))
    wait = lambda **kw: _wait(rig, level(reach_chance="0.35", **kw))  # noqa: E731
    assert _refusals(wait()) == [EDGE, (REFUSED[0], REFUSED[1].format(""))]
    because = {"text": "(Illustrative) Funds turned buyers this week.", "evidence": [obs]}
    assert _refusals(wait(reach_because=because)) == [EDGE, (REFUSED[0], REFUSED[1].format(f" (not opened: {obs})"))]
    ok(wait(reach_because=because | {"evidence": [WEB_URL]}))
    assert rig.tools.latest_view()["extensions"][wt.SIGNALS]["levels"][0]["reach_because"]["evidence"] == [WEB_URL]


def test_a_gap_just_over_10_points_never_reads_as_10(kstore, settings, history):
    """Review 5: 27.5% against 17% is 10.5 points: shown as 11, the limit as 27%."""
    r = _wait(goal_rig(kstore, settings), level(reach_chance="0.275"), level(price="380000", reach_chance="0.2"))
    assert any("is 11 points above history's 17% for 14 days: at most 27%" in e.message for e in r.errors), r.errors


@pytest.mark.parametrize("make", [
    lambda: view(levels=[level(reach_chance="0.9")]),                                   # a BUY: no check
    lambda: view(action="HOLD", levels=[level(reach_chance="0.27"), level(price="380000", reach_chance="0.2")]),
])
def test_a_buy_or_a_chance_within_10_points_of_historys_needs_no_reason(kstore, settings, history, make):
    ok(goal_rig(kstore, settings).tools.write_view(make()))


def test_with_no_cash_for_a_tola_a_far_chance_needs_no_reason(kstore, settings, history):
    """Review 6: as the other Stage 15 rules, only while the cash buys a tola."""
    waited(kstore, settings, [level(reach_chance="0.5")], buy=2)
    ok(_wait(goal_rig(kstore, settings), level(reach_chance="0.9"), no_level="(Illustrative) The budget is spent."))


def test_without_historys_chance_a_levels_own_is_never_checked(kstore, settings):
    ok(_wait(goal_rig(kstore, settings), level(reach_chance="0.9")))


# --- fix 0.9.5

CAL_FREE = [{"name": "US October jobs report", "at": "2026-11-06T13:30Z"},
            {"name": "US October CPI", "at": "2026-11-10T18:30+05:00"}]   # calendar.json's times, other words


def test_a_name_and_time_at_a_calendar_events_time_is_that_event(rig):
    """The 26 Nov 16:30 run: {name, at} at exactly a calendar event's time is stored as that event, needs no evidence
    opened, and a level may wait for it by the name written."""
    reasoned(rig)
    obs = next(i for i in rig.state.read_ids if i.startswith("obs_"))
    ok(rig.tools.write_view(view(levels=[level(after="US October CPI")],
                                 playbook=[play(e, evidence=[obs]) for e in CAL_FREE])))
    s = rig.tools.latest_view()["extensions"][wt.SIGNALS]
    assert [(x["event"], x["at"]) for x in s["playbook"]] == [("US jobs report for October", "2026-11-06T13:30:00Z"),
                                                            ("US CPI for October", "2026-11-10T13:30:00Z")]
    assert s["levels"][0]["after_at"] == "2026-11-10T13:30:00Z"


def test_the_quiet_window_holds_for_a_calendar_event_given_by_its_time(kstore, settings):
    rig = goal_rig(kstore, settings, as_of=JOBS_DAY)
    ok(_wait(rig, level(), playbook=[play(CAL_FREE[0])]))   # no edge needed 6.5 hours before the print


def test_history_chance_is_the_figure_the_reach_rule_uses(kstore, settings, history):
    """The stamp: history's 17% at the level's 14 days, not the nearest window's 10%; the plan line and the
    answer read it, and an older stamp (a window's 7 days) too."""
    rig = goal_rig(kstore, settings)
    r = ok(_wait(rig, level(reach_chance="0.27"), level(price="380000", reach_chance="0.2")))
    lv = rig.tools.latest_view()["extensions"][wt.SIGNALS]["levels"][0]
    assert lv["history_chance"] == {"days": 14, "share": "0.17"}
    assert next(w.message for w in r.warnings if w.code == "LEVEL_EDGE").endswith("History gives 17% for 14 days.")
    for h, words in (({"days": 14, "share": "0.17"}, "(history 17%)"), ({"days": 7, "share": "0.19"}, "(history 19%)")):
        assert words in wt.plan_words(lv | {"history_chance": h})
