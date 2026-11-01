from __future__ import annotations

from decimal import Decimal

import pytest

from goldpaper.config import RULES
from goldpaper.contracts import chain_hash
from goldpaper.decision.checks_engine import CALL_RULES, EVENT_RULE, Fill, classify_dir3, entry_fill, exit_fill, net_pkr
from goldpaper.ids import is_id
from goldpaper.knowledge.reports import TT_SERIES, deadline_day
from goldpaper.timeutil import MarketCalendar
from goldpaper.types import Observation, to_dict

ENTRY_AT = "2026-10-27T13:15:00Z"   # 18:15 PKT: the first TT-bar reading after the call
D = "2026-11-11T19:00:00Z"


def ob(at: str, value: str, *, side: str = "buy") -> Observation:
    return Observation(observation_id=f"obs_{at}", asset="gold.pk.24k", name=TT_SERIES, side=side, value=value,
                       unit="PKR/tola", source_id="src_pakgold", source_tool="live_gold_rate", source_ts=None,
                       observed_at=at, fetched_at=at, available_at=at, stored_at=at)


def entered(desk, sell: str = "422300.0000", buy: str = "421100.0000") -> None:
    """The entry reading: 18:15 PKT on the call's day, within 1% of the 422,156 the call saw."""
    desk.tt(ENTRY_AT, sell=sell, buy=buy)


def only(outcomes, component="call", target=None):
    hits = [o for o in outcomes if o.component == component and target in (None, o.target_id)]
    assert len(hits) == 1, outcomes
    return hits[0]


def test_every_rule_code_written_is_in_the_registry(registries):
    assert set(CALL_RULES.values()) | {EVENT_RULE} <= {r["code"] for r in registries.rules}


def test_net_pkr_is_exact():
    assert net_pkr(Decimal("422156"), Decimal("430000"), RULES) == Decimal("13688")      # 7,844 × 2 − 2,000
    assert net_pkr(Decimal("422156"), Decimal("420956"), RULES) == Decimal("-4400")      # the cost line: Rs 4,400
    assert net_pkr("422300.5000", "423300.5000", RULES) == 0                              # Rs 1,000 a tola: break-even
    assert net_pkr("422300.1234", "422301.0000", RULES) == Decimal("-1998.2468")          # no rounding inside
    with pytest.raises(TypeError):
        net_pkr(422156.0, Decimal("430000"), RULES)                                         # money is never a float


@pytest.mark.parametrize("end,expected", [
    ("425000", "up"), ("424266.78", "flat"), ("424266.79", "up"),          # band edge: 422,156 × 1.005 = 424,266.78
    ("420045.22", "flat"), ("420045.21", "down"), ("422156", "flat"),
])
def test_classify_dir3_flat_band(end, expected):
    assert classify_dir3(Decimal("422156"), Decimal(end), Decimal("0.5")) == expected


def test_entry_fill_first_sell_and_the_one_percent_guard():
    assert entry_fill(Decimal("422156"), [], RULES) == (None, "pending")
    late, first = ob("2026-10-28T07:00:00Z", "430000", side="sell"), ob(ENTRY_AT, "422300", side="sell")
    assert entry_fill(Decimal("422156"), [late, first], RULES) == (Fill(first.observation_id, Decimal("422300"),
                                                                        ENTRY_AT), "filled")
    # 422,156 × 1.01 = 426,377.56: exactly 1% above still fills, a paisa more does not.
    assert entry_fill(Decimal("422156"), [ob(ENTRY_AT, "426377.56", side="sell")], RULES)[1] == "filled"
    assert entry_fill(Decimal("422156"), [ob(ENTRY_AT, "426377.57", side="sell")], RULES)[1] == "not_filled"


@pytest.mark.parametrize("buys,how,value", [
    ([("2026-10-29T08:00:00Z", "424800"), ("2026-10-30T09:00:00Z", "428200"), ("2026-11-02T08:00:00Z", "415000")],
     "target", "428200"),
    ([("2026-10-29T08:00:00Z", "415900"), ("2026-10-30T09:00:00Z", "428200")], "stop", "415900"),  # gap fills beyond
    ([("2026-10-29T08:00:00Z", "428000")], "target", "428000"),                                    # levels inclusive
    ([("2026-10-29T08:00:00Z", "416000")], "stop", "416000"),
    ([("2026-10-29T16:30:00Z", "430000"),     # 21:30 PKT: the counter is shut
      ("2026-11-01T08:00:00Z", "430000"),     # a Sunday
      ("2026-11-09T08:00:00Z", "430000"),     # Iqbal Day
      ("2026-11-11T15:45:00Z", "425000"),     # 20:45 PKT on the deadline day
      ("2026-11-12T07:00:00Z", "440000")], "deadline", "425000"),   # after the deadline
])
def test_exit_fill(calendar, buys, how, value):
    fill, got = exit_fill(Decimal("428000"), Decimal("416000"), [ob(a, v) for a, v in buys], D, calendar, now=D)
    assert (got, fill.value) == (how, Decimal(value))


def test_three_session_window_matches_the_reference(reference, calendar):
    """Sessions after Fri 6 Nov up to Wed 11 Nov: Sat 7, Tue 10, Wed 11 = 3 (Iqbal Day skipped) → unresolved."""
    for ts in (D, "2026-11-10T13:00:00Z", "2026-11-14T19:00:00Z"):
        assert deadline_day(ts) == reference.deadline_session(ts)
    for day in [f"2026-10-{d}" for d in range(28, 32)] + [f"2026-11-{d:02d}" for d in range(1, 12)]:
        if not calendar.is_session(day):     # the reference has no counter hours: compare on session days
            continue
        at = f"{day}T08:00:00Z"
        ref = reference.end_value([{"observation_id": "obs_x", "name": TT_SERIES, "side": "buy", "value": "425000",
                                    "status": "unverified", "observed_at": at,
                                    "run": {"root_run_id": None, "mode": "live"}, "stored_at": at}],
                                  {"name": TT_SERIES, "side": "buy"}, D,
                                  {"root_run_id": None, "mode": "live", "as_of": "2026-11-12T00:00:00Z"},
                                  sorted(calendar.holidays))
        mine = exit_fill(Decimal("999999"), Decimal("1"), [ob(at, "425000")], D, calendar, now="2026-11-12T00:00:00Z")
        assert (mine[1] == "unresolved") == (ref is None), day


def test_buy_target_first_came_true(desk):
    p = desk.call("BUY")
    entered(desk)
    desk.tt("2026-10-29T08:00:00Z", sell="426000.0000", buy="424800.0000")
    desk.tt("2026-10-30T09:00:00Z", sell="429400.0000", buy="428200.0000")     # buy ≥ 428,000: target
    desk.tt("2026-11-02T08:00:00Z", sell="416200.0000", buy="415000.0000")     # a later stop doesn't matter
    out = only(desk.resolve("2026-10-30T09:30:00Z"))
    assert (out.result, out.component, out.rule) == ("came_true", "call", CALL_RULES["BUY"])
    assert out.target_id == p["prediction_id"] and out.target_as_of == desk.CALL_AS_OF
    assert out.resolves_at == D and out.resolved_at == "2026-10-30T09:30:00Z"
    assert out.realized_value == "428200.0000" and out.net_pkr == "9800.0000"   # (428,200 − 422,300) × 2 − 2,000
    assert out.baseline == 0.35 and out.scenario_tags == ("scenario.fed_week",)
    entry = desk.store.latest_observation(TT_SERIES, "sell", observed_by=ENTRY_AT)
    exit_ = desk.store.latest_observation(TT_SERIES, "buy", observed_by="2026-10-30T09:00:00Z")
    assert (out.entry_observation_id, out.exit_observation_id) == (entry.observation_id, exit_.observation_id)
    assert "target reached" in out.notes and "Rs 9,800" in out.notes and "Rs 2,000 packing" in out.notes


@pytest.mark.parametrize("target,entry_sell,exit_buy,net", [
    ("423200.0000", "425900.0000", "423200.0000", "-7400.0000"),   # target reached 0.9% above: a loss after costs
    ("423300.0000", "422300.0000", "423300.0000", "0.0000"),       # exactly zero: no money made
])
def test_a_target_reached_without_profit_after_costs_is_false(desk, target, entry_sell, exit_buy, net):
    desk.call("BUY", target=target)
    entered(desk, sell=entry_sell, buy="421100.0000")
    desk.tt("2026-10-29T08:00:00Z", sell="424500.0000", buy=exit_buy)
    out = only(desk.resolve("2026-10-29T09:00:00Z"))
    assert (out.result, out.net_pkr) == ("false", net)


def test_buy_stop_first_is_false(desk):
    desk.call("BUY")
    entered(desk)
    desk.tt("2026-10-29T08:00:00Z", sell="417100.0000", buy="415900.0000")     # through the 416,000 stop
    desk.tt("2026-10-30T09:00:00Z", sell="429400.0000", buy="428200.0000")
    out = only(desk.resolve("2026-10-30T10:00:00Z"))
    assert (out.result, out.realized_value, out.net_pkr) == ("false", "415900.0000", "-14800.0000")
    assert "stop reached" in out.notes


def test_buy_time_exit_at_the_fixed_deadline(desk):
    desk.call("BUY")
    entered(desk)
    desk.tt("2026-11-10T15:45:00Z", sell="425200.0000", buy="424000.0000")
    desk.tt("2026-11-11T15:45:00Z", sell="426200.0000", buy="425000.0000")     # 20:45 PKT, the last in hours
    desk.tt("2026-11-11T16:30:00Z", sell="429200.0000", buy="428000.0000")     # 21:30 PKT: shut, ignored
    # The deadline fixed in the call's note holds even under a calendar without Iqbal Day (12th session: Tue 10).
    plain = MarketCalendar(version="later")
    assert desk.resolve("2026-11-10T19:00:00Z", calendar=plain) == []
    assert desk.resolve("2026-11-11T18:59:59Z") == []
    out = only(desk.resolve(D))
    assert (out.result, out.realized_value, out.net_pkr) == ("false", "425000.0000", "3400.0000")
    assert "time exit" in out.notes                                            # in profit, but not the target


def test_buy_not_filled_more_than_one_percent_above(desk):
    desk.call("BUY")
    entered(desk, sell="426400.0000", buy="425200.0000")                       # > 426,377.56
    out = only(desk.resolve("2026-10-27T13:20:00Z"))
    assert out.result == "not_filled" and out.realized_value is None and out.net_pkr is None
    assert out.entry_observation_id is not None and out.exit_observation_id is None
    assert "Not filled" in out.notes and "Rs 426,400" in out.notes


def test_entry_is_the_first_sell_after_the_call_was_written(desk):
    desk.call("BUY")
    desk.tt("2026-10-27T13:05:00Z", sell="427000.0000", buy="425800.0000")     # after the cutoff, before the call
    entered(desk)
    desk.tt("2026-10-30T09:00:00Z", sell="429400.0000", buy="428200.0000")
    out = only(desk.resolve("2026-10-30T10:00:00Z"))
    assert out.result == "came_true" and out.net_pkr == "9800.0000"            # entry 422,300, not 427,000


def test_a_baseline_not_yet_available_stays_null_in_the_outcome(desk):
    desk.call("BUY", baseline=None)
    entered(desk)
    desk.tt("2026-11-11T15:45:00Z", sell="425200.0000", buy="424000.0000")
    assert only(desk.resolve(D)).baseline is None


@pytest.mark.parametrize("last_day,expected", [("2026-11-07", "false"), ("2026-11-06", "unresolved")])
def test_unresolved_without_a_price_in_the_last_three_sessions(desk, last_day, expected):
    desk.call("BUY")
    entered(desk)
    desk.tt(f"{last_day}T10:00:00Z", sell="425200.0000", buy="424000.0000")
    out = only(desk.resolve(D))
    assert out.result == expected
    if expected == "unresolved":
        assert out.realized_value is None and out.entry_observation_id is not None and "never guessed" in out.notes


def test_the_market_order_expires_after_its_one_session(desk):
    """valid_for is 1 session: a call written at 18:08 PKT fills only until 21:00 PKT that day, never days later."""
    desk.call("BUY")
    assert desk.resolve("2026-10-27T15:59:00Z") == []                           # 20:59 PKT: still valid
    desk.tt("2026-10-29T08:00:00Z", sell="422300.0000", buy="421100.0000")      # two days later (after an outage)
    out = only(desk.resolve("2026-10-29T09:00:00Z"))
    assert out.result == "not_filled" and out.entry_observation_id is None and "expired" in out.notes
    assert "27 Oct 2026, 21:00 PKT" in out.notes


def test_a_call_written_after_the_close_is_valid_for_the_next_session(desk):
    desk.call("BUY", written_at="2026-10-27T16:30:00Z")                        # 21:30 PKT, after the close
    assert desk.engine().entry_valid_until("2026-10-27T16:30:00Z", {"value": 1, "unit": "sessions"}) == \
        "2026-10-28T16:00:00Z"
    desk.tt("2026-10-28T06:00:00Z", sell="422156.0000", buy="420956.0000")      # 11:00 PKT next day: fills
    desk.tt("2026-10-29T08:00:00Z", sell="429400.0000", buy="428200.0000")
    assert only(desk.resolve("2026-10-29T09:00:00Z")).result == "came_true"


def test_unresolved_when_never_filled_before_the_deadline(desk):
    desk.call("BUY", valid_for=20)                                              # valid past the deadline
    assert desk.resolve("2026-11-10T00:00:00Z") == []
    out = only(desk.resolve(D))
    assert out.result == "unresolved" and out.entry_observation_id is None and "never filled" in out.notes


def test_bad_readings_never_fill_or_exit(desk):
    desk.k.prices(skip=[("gold.pk.rwp.tt_bar.tola_24k", "sell"), ("gold.pk.rwp.tt_bar.tola_24k", "buy")])
    desk.call("BUY")
    desk.tt("2026-10-27T13:10:00Z", sell="42230.0000", buy="42110.0000")        # per-10 g read as tola: suspect
    entered(desk)
    desk.tt("2026-10-30T07:00:00Z", sell="430000.0000", buy="429000.0000", flags=("market_closed",))
    assert desk.store.latest_observation(TT_SERIES, "sell", observed_by="2026-10-27T13:10:00Z").status == "suspect"
    assert desk.resolve("2026-11-02T00:00:00Z") == []                           # nothing usable crossed a level
    desk.tt("2026-11-02T08:00:00Z", sell="429400.0000", buy="428200.0000")
    out = only(desk.resolve("2026-11-02T09:00:00Z"))
    assert out.result == "came_true" and out.net_pkr == "9800.0000"


def test_a_reading_before_the_days_base_confirmation_is_a_real_price(desk):
    """pakgold confirms its base in the evening; earlier readings carry not_confirmed_today and still fill."""
    desk.call("BUY")
    desk.tt(ENTRY_AT, sell="422156.0000", buy="420956.0000", flags=("not_confirmed_today",))
    desk.tt("2026-10-29T06:00:00Z", sell="429400.0000", buy="428200.0000", flags=("not_confirmed_today",))
    assert only(desk.resolve("2026-10-29T07:00:00Z")).result == "came_true"


def test_an_unchanged_price_never_stops_a_call_out(desk):
    desk.call("BUY")
    for day in ("27", "28", "29"):
        desk.tt(f"2026-10-{day}T13:15:00Z", sell="422156.0000", buy="420956.0000")
    assert desk.resolve("2026-10-29T14:00:00Z") == []


def test_reads_only_rows_stored_by_now(desk):
    desk.call("BUY")
    entered(desk)
    desk.tt("2026-10-29T08:00:00Z", sell="429400.0000", buy="428200.0000", stored_at="2026-10-29T08:30:00Z")
    assert desk.resolve("2026-10-29T08:29:59Z") == []
    assert only(desk.resolve("2026-10-29T08:30:00Z")).result == "came_true"


def test_void_when_the_call_saw_no_tt_bar_sell(desk):
    p = desk.call("BUY", store=False)
    p["market_conditions"] = []
    out = desk.engine().resolve_call(p, desk.clock.now())
    assert out.result == "void" and "can't be checked" in out.notes


@pytest.mark.parametrize("exit_buy,result,net", [
    ("421000.0000", "came_true", "-4600.0000"),     # buying would have lost money
    ("423300.0000", "came_true", "0.0000"),         # nets exactly zero: still came true
    ("425000.0000", "false", "3400.0000"),          # buying would have made money
])
def test_avoid_is_judged_at_the_deadline(desk, exit_buy, result, net):
    desk.call("AVOID", baseline=0.59)
    entered(desk)
    desk.tt("2026-10-30T09:00:00Z", sell="431400.0000", buy="430200.0000")     # past its target: ignored
    desk.tt("2026-11-03T09:00:00Z", sell="424000.0000", buy="415000.0000")     # past its stop: ignored
    desk.tt("2026-11-11T15:45:00Z", sell="430000.0000", buy=exit_buy)
    assert desk.resolve("2026-11-11T18:00:00Z") == []
    out = only(desk.resolve(D))
    assert (out.result, out.net_pkr, out.rule, out.baseline) == (result, net, CALL_RULES["AVOID"], 0.59)
    assert out.realized_value == exit_buy and "Shadow buy at Rs 422,300" in out.notes


def test_avoid_not_filled_and_unresolved(desk):
    desk.call("AVOID")
    entered(desk, sell="426400.0000", buy="425200.0000")
    assert only(desk.resolve("2026-10-27T14:00:00Z")).result == "not_filled"
    desk.call("AVOID", as_of="2026-10-28T13:00:00Z", written_at="2026-10-28T13:08:00Z")
    desk.tt("2026-10-28T13:15:00Z", sell="422300.0000", buy="421100.0000")
    desk.tt("2026-11-05T10:00:00Z", sell="425200.0000", buy="424000.0000")
    assert only(desk.resolve("2026-11-13T00:00:00Z")).result == "unresolved"


def test_outcomes_are_new_chained_records_written_once(desk):
    desk.call("BUY")
    entered(desk)
    assert desk.resolve("2026-10-28T10:00:00Z") == [] and desk.outcomes() == []   # open calls write nothing
    desk.tt("2026-10-30T09:00:00Z", sell="429400.0000", buy="428200.0000")
    [out] = desk.resolve("2026-10-30T09:30:00Z")
    rec = desk.store.records("outcome")[0]
    assert rec.record_id == out.outcome_id and is_id(out.outcome_id, "out") and rec.as_of is None
    assert rec.body["run"] == {"run_id": None, "root_run_id": None, "mode": "live"}
    assert set(rec.body) == set(to_dict(out)) and rec.body["stored_at"] == "2026-10-30T09:30:00Z" == out.stored_at
    assert rec.body["hash"] == out.hash == chain_hash(rec.prev_hash, rec.body)
    call = desk.store.records("prediction")[0]
    assert call.body["hash"] == chain_hash(call.prev_hash, call.body)                # the call is untouched
    assert desk.resolve("2026-11-20T14:00:00Z") == [] and len(desk.outcomes()) == 1  # idempotent


def view_prices(desk, end_sell: str = "425000.0000") -> None:
    entered(desk)
    desk.tt("2026-11-10T12:45:00Z", sell=end_sell, buy="423800.0000")         # 17:45 PKT on the view's last day


def test_view_dir3_and_range_resolve_at_ends_at(desk, registries):
    _, final = desk.views()
    view_prices(desk)
    assert desk.resolve("2026-11-10T12:59:59Z") == []
    outs = desk.resolve(desk.VIEW_ENDS)
    d3, rng = only(outs, "view_dir3", final.record_id), only(outs, "view_range", final.record_id)
    assert d3.rule == registries.reference_series()[3] and d3.resolves_at == desk.VIEW_ENDS and d3.baseline is None
    assert d3.result == "came_true" and d3.realized_value == "425000.0000" and "+0.67%" in d3.notes
    assert rng.result == "came_true" and "inside the 80% range" in rng.notes


@pytest.mark.parametrize("end_sell,dir3,in_range", [
    ("423000.0000", "false", "came_true"),          # flat, but the view called up
    ("433000.0000", "came_true", "false"),          # up, outside the 418,000–432,000 range
    ("417000.0000", "false", "false"),              # down and below the range
    ("432000.0000", "came_true", "came_true"),      # the range's ends are inside it
])
def test_view_classes_and_range(desk, end_sell, dir3, in_range):
    _, final = desk.views()
    view_prices(desk, end_sell=end_sell)
    outs = desk.resolve(desk.VIEW_ENDS)
    assert (only(outs, "view_dir3", final.record_id).result, only(outs, "view_range", final.record_id).result) == \
        (dir3, in_range)


def test_a_tied_top_class_is_false(desk):
    _, final = desk.views(direction="flat", probs=(0.4, 0.4, 0.2))
    view_prices(desk)
    assert only(desk.resolve(desk.VIEW_ENDS), "view_dir3", final.record_id).result == "false"


def test_a_suspect_last_sell_never_ends_a_view(desk, reference, calendar):
    """A per-10 g misread after the last good sell on the view's last day: the view ends on the good one."""
    _, final = desk.views()
    view_prices(desk)
    desk.tt("2026-11-10T12:50:00Z", sell="42500.0000")                        # 17:50 PKT: per-10 g read as tola
    rows = desk.store.observations(TT_SERIES, "sell", stored_by=desk.VIEW_ENDS)
    assert rows[-1].status == "suspect"
    d3 = only(desk.resolve(desk.VIEW_ENDS), "view_dir3", final.record_id)
    assert (d3.result, d3.realized_value) == ("came_true", "425000.0000")
    ref = reference.end_value([{k: getattr(o, k) for k in ("observation_id", "name", "side", "value", "status",
                                                            "observed_at", "stored_at")}
                               | {"run": {"root_run_id": None, "mode": "live"}} for o in rows],
                              {"name": TT_SERIES, "side": "sell"}, desk.VIEW_ENDS,
                              reference.at_deadline(desk.VIEW_ENDS), sorted(calendar.holidays))
    assert ref["value"] == d3.realized_value


def test_view_unresolved_or_read_as_stored_by_ends_at(desk):
    _, final = desk.views()
    entered(desk)
    desk.tt("2026-11-05T10:00:00Z", sell="425000.0000", buy="423800.0000")   # Fri 6, Sat 7, Tue 10 follow: 3
    desk.tt("2026-11-10T12:59:58Z", sell="440000.0000", buy="438800.0000", stored_at="2026-11-10T13:00:05Z")
    outs = [o for o in desk.resolve(desk.VIEW_ENDS) if o.target_id == final.record_id]
    assert {o.result for o in outs} == {"unresolved"} and len(outs) == 2


@pytest.mark.parametrize("exit_buy,result,net", [
    ("424000.0000", "came_true", "1400.0000"),      # (424,000 − 422,300) × 2 − 2,000
    ("421800.0000", "false", "-3000.0000"),
    ("423300.0000", "false", "0.0000"),             # E is "nets more than zero"
])
def test_view_p_event_at_twelve_sessions(desk, exit_buy, result, net):
    blind, final = desk.views()
    view_prices(desk)
    desk.tt("2026-11-11T15:45:00Z", sell="425200.0000", buy=exit_buy)
    assert {o.component for o in desk.resolve(desk.VIEW_ENDS)} == {"view_dir3", "view_range"}
    assert desk.resolve("2026-11-11T18:59:59Z") == []
    outs = desk.resolve(D)
    ev = only(outs, "p_event", final.record_id)
    assert (ev.rule, ev.resolves_at, ev.result, ev.net_pkr) == (EVENT_RULE, D, result, net)
    assert "P(E) 48%" in ev.notes and only(outs, "p_event", blind.record_id).result == result
    assert desk.resolve("2026-11-13T00:00:00Z") == []                         # blind and final, each once


def test_p_event_unresolved_without_a_buy_in_the_last_three_sessions(desk):
    """The last TT-bar buy is on Fri 6 Nov; none on Sat 7, Tue 10 or Wed 11 (the deadline): unresolved, never false."""
    _, final = desk.views()
    entered(desk)
    desk.tt("2026-11-06T10:00:00Z", sell="425200.0000", buy="424000.0000")
    ev = only(desk.resolve(D), "p_event", final.record_id)
    assert (ev.result, ev.exit_observation_id, ev.net_pkr) == ("unresolved", None, None) and "never guessed" in ev.notes
