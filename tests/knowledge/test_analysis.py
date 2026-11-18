"""The analysis tools against hand-computed Decimal values, their refusals on short or coarse history, and the long
view on the real store."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from goldpaper.config import RULES
from goldpaper.data.collectors.prices import INTERBANK
from goldpaper.ids import new_id
from goldpaper.knowledge import analysis as an
from goldpaper.knowledge.context import cost_line
from goldpaper.timeutil import parse_utc
from goldpaper.types import Observation

from kfixtures import RUN_AT, make_rig, make_state, shift

WORLD = "gold.world.spot.usd_oz"
START = date(2026, 9, 1)
PATTERN = [100] * 5 + [110] + [100] * 3 + [90] + [102] * 10       # one 20-day period


def daily(*values: int) -> list[an.Point]:
    return [an.Point(START + timedelta(days=i), Decimal(v), (f"obs_{i}",)) for i, v in enumerate(values)]


def put(kstore, name: str, side: str, value: str, at: str, *, source: str = "src_nbp",
        backfill: str | None = None) -> Observation:
    """A backfilled-style row observed at `at`, stored on 20 Oct 2026 or, if later, then (before the run's cutoff)."""
    o = Observation(observation_id=new_id("obs", parse_utc(at)), asset=None, name=name, side=side, value=value,
                    unit=kstore.registries.metric(name)["unit"], source_id=source, source_tool="test", source_ts=at,
                    observed_at=at, fetched_at=at, available_at=at, extra={"backfill": backfill} if backfill else {})
    kstore.at(max(at, "2026-10-20T00:00:00Z"))
    assert kstore.writer.append_observations([o])[0].action == "stored"
    return o


def test_move_odds_counts_each_window_from_start_to_end():
    pts = daily(*[100] * 10, *[110] * 10, *[100] * 10)    # +10% from day 10, -9.09% from day 20
    out = an.move_odds(pts, 7, "3")
    # 23 windows: starts 3-9 end at 110 (up), starts 13-19 end at 100 from 110 (down), the other 9 flat
    assert (out["windows"], out["independent_windows"], out["up"], out["flat"], out["down"], out["share"]) == \
        (23, 4, "0.30", "0.39", "0.30", "0.30")
    assert an.move_odds(pts, 7, "-9.09")["share"] == "0.30" and an.move_odds(pts, 7, "-9.1")["share"] == "0.00"
    assert (out["from"], out["to"], out["monthly_averages_until"]) == ("2026-09-01", "2026-09-30", None)


def test_move_odds_never_ends_a_window_on_its_start_and_an_unchanged_window_is_flat():
    weekdays = [p for p in daily(*range(100, 135)) if p.day.weekday() < 5]     # world gold: Mon-Fri, rising
    out = an.move_odds(weekdays, 1, "0")             # a window from a Friday ends on the Monday, never the Friday
    assert (out["windows"], out["up"], out["flat"], out["down"]) == (24, "1.00", "0.00", "0.00")
    out = an.move_odds(daily(*[100] * 30), 7, "0")
    assert (out["up"], out["flat"], out["down"]) == ("0.00", "1.00", "0.00")


def test_move_odds_refuses_history_too_short_or_too_coarse():
    with pytest.raises(ValueError, match="Only 13 windows of 7 days fit the stored daily history"):
        an.move_odds(daily(*[100] * 20), 7, "1")
    months = [an.Point(date(2024 + (4 + i) // 12, (4 + i) % 12 + 1, 15), Decimal(100 if i < 15 else 120), ("x",),
                       True) for i in range(30)]                     # 15 May 2024 to 15 Oct 2026
    for days in (7, 28):
        with pytest.raises(ValueError, match="Only 0 windows .* monthly history.* Days and weeks base rates wait"):
            an.move_odds(months, days, "1")
    out = an.move_odds(months, 91, "3")       # each window ends on the 15th three months on: 3 of 27 cross the jump
    assert (out["windows"], out["up"], out["flat"], out["down"], out["monthly_averages_until"]) == \
        (27, "0.11", "0.89", "0.00", "2026-10-15")


def test_daily_range_is_the_average_day_to_day_move():
    pts = daily(100, 102, 101, 104, 104, 100)
    pts += [an.Point(START + timedelta(days=20), Decimal(150), ("obs_gap",))]   # after a 15-day gap: not a day's move
    out = an.daily_range(pts, 30, START + timedelta(days=20))
    # |2|, |1|, |3|, 0, |4| → 2.00; 2% + 0.980392% + 2.970297% + 0% + 3.846154% → 1.96%
    assert (out["changes"], out["average"], out["average_pct"], out["largest"]) == (5, "2.00", "1.96", "4.00")
    with pytest.raises(ValueError, match="Only 4 day-to-day changes"):
        an.daily_range(pts[:5], 30, START + timedelta(days=5))


def test_bracket_odds_counts_which_close_comes_first_with_ranges_on_effective_windows():
    pts = daily(*(PATTERN * 9)[:167])                  # 160 windows of 7 days: 8 whole periods
    # The target +5% and the stop -5% of each start, over the next 7 days' closes. Targets: days 0-4 (110 on day 5),
    # 9 (90, then 102) and 18-19 (102, then 110 on day 25). Stops: days 5-8 (110, then 100; 100, then 90). Neither:
    # days 10-17, ending flat (10-12) or at 100 from 102 (13-17): on average 5 × -2/102 / 8 = -1.23%.
    out = an.bracket_odds({"tt_bar_buy": pts, "parity": []}, start=Decimal(400000), target="420000", stop="380000",
                          entry=Decimal(403200))
    week, month, quarter = out["horizons"]
    assert (week["series"], week["windows"], week["effective_windows"], week["neither_average_move_pct"]) == (
        "tt_bar_buy", 160, "23.7", "-1.23")
    # Wilson on 166 days / 7 = 23.71 windows: q = 1.96² / 23.71 = 0.162; 0.40 → (0.40 + q/2 ± √(0.24 q + q²/4)) /
    # (1 + q) = 0.23 to 0.60; on all 160 windows it would be 0.33 to 0.48
    assert [week[k] for k in ("target_first", "stop_first", "neither")] == [
        {"share": "0.40", "low": "0.23", "high": "0.60"}, {"share": "0.20", "low": "0.09", "high": "0.40"},
        {"share": "0.40", "low": "0.23", "high": "0.60"}]
    # 0.4 × (420,000 − 403,200) + 0.2 × (380,000 − 403,200) + 0.4 × (400,000 × (1 − 5/408) − 403,200) = −1,160.78
    assert week["expected_pkr_per_tola"] == "-1161"
    assert month == {"days": 28, "refused": "28 days: too little daily history, tt_bar_buy 5.9 and parity 0.0 "
                                            "effective windows (the stretch's days / 28); at least 20 are needed."}
    assert quarter["refused"].startswith("91 days: too little daily history, tt_bar_buy 1.8 and parity 0.0")
    assert out["note"].startswith("Daily closes only: a touch within a day is missed.")
    short = an.bracket_odds({"tt_bar_buy": pts[:140], "parity": pts}, start=Decimal(400000), target="420000",
                            stop="380000", entry=Decimal(403200))["horizons"][0]
    assert short == week | {"series": "parity"}, "139 days of TT-bar are 19.9 windows of 7 days: parity stands in"


def test_bracket_odds_refuses_crossed_levels_and_needs_20_independent_windows():
    for target, stop in (("380000", "420000"), ("400000", "380000"), ("420000", "400000")):
        with pytest.raises(ValueError, match=r"The stop \(Rs \d+\) must be below the TT-bar buy the windows start "
                                             r"from \(Rs 400000\)"):
            an.bracket_odds({}, start=Decimal(400000), target=target, stop=stop, entry=Decimal(403200))
    weekdays = [p for p in daily(*[100] * 141) if p.day.weekday() < 5]      # 101 closes, 1 Sep 2026 to 19 Jan 2027
    flat = an.bracket_odds({"tt_bar_buy": weekdays}, start=Decimal(400000), target="420000", stop="380000",
                           entry=Decimal(400000))["horizons"]
    # 140 days / 7 = 20 windows, as move_odds counts them, though only 96 weekdays start one; Wilson for 0 of 20: up
    # to 2 × (q/2) / (1 + q) = 0.16, q = 1.96² / 20
    assert (flat[0]["windows"], flat[0]["effective_windows"]) == (96, "20.0")
    assert (flat[0]["target_first"], flat[0]["neither"], flat[0]["expected_pkr_per_tola"]) == (
        {"share": "0.00", "low": "0.00", "high": "0.16"}, {"share": "1.00", "low": "0.84", "high": "1.00"}, "0")
    assert "refused" in flat[1] and "refused" in an.bracket_odds(
        {"tt_bar_buy": weekdays[:-1]}, start=Decimal(400000), target="420000", stop="380000",
        entry=Decimal(400000))["horizons"][0]
    near = an.bracket_odds({"tt_bar_buy": daily(*[100] * 560)}, start=Decimal(400000), target="420000", stop="380000",
                           entry=Decimal(400000))["horizons"][1]
    assert near["refused"].startswith("28 days: too little daily history, tt_bar_buy 19.9 effective windows"), \
        "559 days / 28 = 19.96, rounded down: never 20.0 on a refusal"


def test_bracket_odds_counts_a_close_exactly_at_the_target():
    # the level 420,956 × 432,000 / 420,956 as a 28-digit ratio is 432,000.0…01: compared cross-multiplied, a close of
    # 432,000 reaches it; 115 of 134 windows meet one within 7 days, the 19 starting on one do not
    pts = daily(*[432000 if i % 7 == 6 else 420956 for i in range(141)])
    week = an.bracket_odds({"tt_bar_buy": pts}, start=Decimal(420956), target="432000", stop="400000",
                           entry=Decimal(424156))["horizons"][0]
    assert (week["windows"], week["target_first"]["share"], week["stop_first"]["share"]) == (134, "0.86", "0.00")


def test_the_bracket_odds_tool_uses_parity_while_the_tt_bar_history_is_short(kstore, settings):
    first, tt = date(2026, 10, 26) - timedelta(days=166), "gold.pk.rwp.tt_bar.tola_24k"
    for i in range(167):                 # parity = world × 280 × 0.375 = world × 105: 4,000 → Rs 420,000
        at = f"{first + timedelta(days=i)}T07:00:00Z"
        if i % 15 == 0:                  # a twice-monthly rupee rate, carried up to 16 days
            put(kstore, INTERBANK, "level", "280.00", at, source="src_bundesbank", backfill="daily")
        put(kstore, WORLD, "spot", str(40 * PATTERN[i % 20]), at)
    buy = kstore.obs(tt, "buy", "420000", shift(RUN_AT, minutes=-10))
    sell = kstore.obs(tt, "sell", "421200", shift(RUN_AT, minutes=-10))
    rig = make_rig(kstore, settings)
    out = rig.gateway_for("critic").dispatch("bracket_odds", {"target": "441000", "stop": "399000"})
    week = out["horizons"][0]
    assert (out["tt_bar_buy_now"], out["entry"], out["ids"]) == ("420000", "423200", [buy.observation_id,
                                                                                       sell.observation_id])
    assert (week["series"], week["windows"], week["target_first"]["share"], week["stop_first"]["share"]) == (
        "parity", 160, "0.40", "0.20")
    # 0.4 × 17,800 − 0.2 × 24,200 + 0.4 × (420,000 × (1 − 5/408) − 423,200) = −1,058.82
    assert week["expected_pkr_per_tola"] == "-1059" and rig.state.read_ids == out["ids"]
    held = rig.readers.bracket_odds("441000", "399000", "420000")["horizons"][0]    # if we hold instead of selling
    assert held["expected_pkr_per_tola"] == "2141"            # 0.4 × 21,000 − 0.2 × 21,000 − 0.4 × 5,147.06
    # A dip buy costing Rs 408,200 starts at a TT-bar buy of 405,000 (less the 3,200 round trip): the target is +8.89%
    # and the stop -1.48% from there, so the 102 → 100 fall (-1.96%) now stops days 13-19. Per 20 days: target 0-4
    # and 9, stop 5-8 and 13-19, neither 10-12 (ending flat).
    dip = rig.readers.bracket_odds("441000", "399000", "408200")
    week = dip["horizons"][0]
    assert (dip["tt_bar_buy_now"], dip["start_tt_bar_buy"], dip["entry"]) == ("420000", "405000", "408200")
    assert [week[k]["share"] for k in ("target_first", "stop_first", "neither")] == ["0.30", "0.55", "0.15"]
    assert week["expected_pkr_per_tola"] == "4300"     # 0.3 × 32,800 − 0.55 × 9,200 − 0.15 × 3,200
    (p,) = rig.readers.bracket_odds("441000", "406000", "408200")["problems"]
    assert p["field"] == "stop" and "(Rs 405000)" in p["message"]
    # move_pct left out: the flat band, 3,200 / 420,000 = 0.76% of the TT-bar buy, as every view is scored
    odds = rig.gateway_for("critic").dispatch("move_odds", {"series": "parity", "days": 7})
    assert odds["move_pct"] == "0.76" and odds == rig.readers.move_odds("parity", 7, "0.76")
    (p,) = rig.readers.bracket_odds("399000", "441000")["problems"]
    assert p["code"] == "LLM_OUTPUT_INVALID" and p["message"].startswith("The stop (Rs 441000) must be below")
    assert [rig.readers.bracket_odds(t, s)["problems"][0]["field"] for t, s in (
        ("399000", "441000"), ("420000", "399000"), ("441000", "420000"))] == ["target", "target", "stop"]


def test_remaining_move_after_costs_in_rupees():
    out = an.after_costs(2, [{"price": "445000", "chance": "0.6"}, {"price": "415000", "chance": "0.3"},
                             {"price": "424156", "chance": "0.1"}], tt_sell="422156", tt_buy="420956",
                         packing=RULES.packing_per_tola_pkr)
    assert (out["round_trip_per_tola"], out["break_even_tt_bar_buy"]) == ("3200", "424156")
    assert "loses Rs 3,200" in cost_line(Decimal("422156"), Decimal("420956"), RULES), "the ledger's cost line"
    assert [(s["bought_pkr"], s["held_pkr"]) for s in out["scenarios"]] == [
        ("41688", "48088"), ("-18312", "-11912"), ("0", "6400")]
    # 0.6 × 41,688 − 0.3 × 18,312 = 19,519.2; 0.6 × 48,088 − 0.3 × 11,912 + 0.1 × 6,400 = 25,919.2
    assert out["if_bought_now"] == {"expected_pkr": "19519", "worst_pkr": "-18312"}
    assert out["if_held"] == {"expected_pkr": "25919", "worst_pkr": "-11912"}
    for bad in ([{"price": "445000", "chance": "0.6"}, {"price": "415000", "chance": "0.3"}],
                [{"price": "-1", "chance": "1"}]):
        with pytest.raises(ValueError, match="positive and the chances between 0 and 1, adding up to 1"):
            an.after_costs(1, bad, tt_sell="422156", tt_buy="420956", packing=RULES.packing_per_tola_pkr)


def test_monthly_averages_give_way_to_daily_rows(kstore):
    for month, v in (("2026-08", "4411.00"), ("2026-09", "4319.00"), ("2026-10", "4105.00")):
        put(kstore, WORLD, "spot", v, f"{month}-15T07:00:00Z", backfill="monthly")
    put(kstore, WORLD, "spot", "4200.00", "2026-09-20T07:00:00Z", source="src_gold_api", backfill="daily")
    kstore.obs(WORLD, "spot", "4061.16", shift(RUN_AT, minutes=-20))
    pts = an.points(kstore.reader, make_state().cutoff, "world")
    assert [(str(p.day), str(p.value), p.monthly) for p in pts] == [
        ("2026-08-15", "4411.00", True), ("2026-09-15", "4319.00", True), ("2026-09-20", "4200.00", False),
        ("2026-10-27", "4061.16", False)]


def test_parity_uses_the_days_open_market_mid_else_a_recent_interbank_close(kstore):
    put(kstore, WORLD, "spot", "4000.00", "2026-10-15T07:00:00Z", backfill="monthly")
    kstore.prices(shift(RUN_AT, minutes=-10))                           # world 4,061.16; dollar 277.50 / 280.00
    cutoff = make_state().cutoff
    # 4,061.16 × 0.375 × the open-market mid 278.75 (no interbank close yet); the monthly row has no dollar that day
    assert [p.value for p in an.points(kstore.reader, cutoff, "parity")] == [Decimal("424518.13125")]
    put(kstore, INTERBANK, "level", "276.80", "2026-10-14T11:00:00Z", source="src_app", backfill="daily")
    # 4,000 × 0.375 × 276.80 on 15 Oct; on 27 Oct that close is 13 days old, so the mid again
    assert [p.value for p in an.points(kstore.reader, cutoff, "parity")] == [Decimal("415200"),
                                                                             Decimal("424518.13125")]
    put(kstore, INTERBANK, "level", "276.80", "2026-10-23T11:00:00Z", source="src_app", backfill="daily")
    par = an.points(kstore.reader, cutoff, "parity")
    assert [p.value for p in par] == [Decimal("415200"), Decimal("424518.13125")], \
        "the same day's open-market mid, as the hourly checks use, never Friday's interbank close (16 Nov)"


def test_parity_carries_a_twice_monthly_rupee_rate_up_to_16_days(kstore):
    put(kstore, INTERBANK, "level", "277.10", "2026-10-15T07:00:00Z", source="src_bundesbank", backfill="daily")
    for day in ("2026-10-27", "2026-10-31", "2026-11-01"):                # no open-market dollar on these days
        put(kstore, WORLD, "spot", "4000.00", f"{day}T07:00:00Z", source="src_nbp", backfill="daily")
    cutoff = make_state(as_of="2026-11-02T13:00:00Z").cutoff
    # 4,000 × 0.375 × 277.10 on 27 and 31 Oct (12 and 16 days on); none on 1 Nov (17 days)
    assert [(str(p.day), p.value) for p in an.points(kstore.reader, cutoff, "parity")] == [
        ("2026-10-27", Decimal("415650")), ("2026-10-31", Decimal("415650"))]


def test_long_view_lines_and_their_ids(kstore):
    tt = "gold.pk.rwp.tt_bar.tola_24k"
    kstore.prices("2026-10-26T07:00:00Z", overrides={(tt, "buy"): "425000"})
    kstore.prices(shift(RUN_AT, minutes=-10))                           # TT-bar buy 420,956 today
    put(kstore, INTERBANK, "level", "276.80", "2026-10-26T11:00:00Z", source="src_app", backfill="daily")
    state = make_state()
    tt_line, parity_line, premium = an.long_view(kstore.reader, state)
    assert tt_line.startswith("TT-bar buy (what you get), Rs a tola: now Rs 420,956 (27 Oct 2026); 30 days high "
                              "Rs 425,000 (26 Oct 2026), low Rs 420,956 (27 Oct 2026);")
    assert "now Rs 4,044 (1.0%) below the 365-day high. Stored from 26 Oct 2026. Ids: obs_" in tt_line
    assert parity_line.startswith("Parity (world gold × the open-market dollar mid, else the interbank dollar, × "
                                  "0.375), Rs a tola: now Rs 424,518"), "the day's mid, not yesterday's interbank close"
    assert premium == "TT-bar buy premium over parity on 27 Oct 2026: -Rs 3,562 (-0.84%)."   # 420,956 − 424,518.13
    assert state.read_ids and all(i in tt_line + parity_line for i in state.read_ids)


def test_a_suspect_reading_stays_in_price_history_but_out_of_the_analysis(kstore):
    tt = "gold.pk.rwp.tt_bar.tola_24k"
    bad = kstore.obs(tt, "buy", "0", "2026-10-26T07:00:00Z")
    kstore.prices(shift(RUN_AT, minutes=-10))
    cutoff = make_state().cutoff
    assert bad.status == "suspect" and bad.observation_id in [o.observation_id for _, o in
                                                              an.day_closes(kstore.reader, cutoff, tt, "buy")]
    assert [(str(p.day), p.value) for p in an.points(kstore.reader, cutoff, "tt_bar_buy")] == [
        ("2026-10-27", Decimal("420956"))]


def test_averages_rsi_and_swings_against_hand_values():
    pts = daily(100, *[102, 104, 106, 108, 110, 112, 114, 116, 118, 120], 119, 118, 117, 116)   # +2 ×10, -1 ×4
    assert an.average(pts, 5) == 118 and an.average(pts, 15) == 112                 # 590 / 5, 1,680 / 15
    # Wilder: gains 20/14, losses 4/14 → RS 5 → 100 - 100/6; then +0 and -3: 3380/2744 against 1264/2744
    assert an.rsi(pts).quantize(Decimal("0.0001")) == Decimal("83.3333")
    assert an.rsi(daily(*[p.value for p in pts], 116, 113)).quantize(Decimal("0.0001")) == Decimal("72.7821")
    assert an.rsi(daily(*range(100, 116))) == 100
    with pytest.raises(ValueError, match="The 20-day average needs 20 daily closes; 15 are stored."):
        an.average(pts, 20)
    with pytest.raises(ValueError, match="RSI 14 needs 15 daily closes; 14 are stored."):
        an.rsi(pts[:14])
    highs, lows = an.swings(daily(100, 101, 103, 102, 100, 98, 99, 101, 104, 103), START + timedelta(days=9))
    assert [(p.day.day, p.value) for p in highs] == [(3, 103)] and [(p.day.day, p.value) for p in lows] == [(6, 98)]


def test_reach_odds_count_each_close_that_got_the_levels_distance_within_the_days():
    """A dip to 98 every 10 days: from a close of 100, a level 2% down (98, a close at it counts) is reached within 7
    days from 7 of each 10 starts (from the dip itself, never: 2% under 98 is not seen); 193 windows end by the last
    close, 135 reached; 199 days / 7 = 28.4 effective windows."""
    dips = daily(*[98 if i % 10 == 2 else 100 for i in range(200)])
    row = an.reach_odds({"tt_bar_buy": dips}, now=Decimal(400000), price=Decimal(392000), days=7)
    assert (row["series"], row["days"], row["from"], row["to"], row["effective_windows"]) == (
        "tt_bar_buy", 7, dips[0].day.isoformat(), dips[-1].day.isoformat(), "28.4")
    assert row["reached"]["share"] == "0.70" and Decimal(row["reached"]["low"]) < Decimal("0.70") < Decimal(
        row["reached"]["high"])
    up = an.reach_odds({"tt_bar_buy": dips}, now=Decimal(400000), price=Decimal(401000), days=7)
    assert up["reached"]["share"] == "0.10", "one-sided: 0.25% above is reached from the dips only (back to 100)"
    rising = daily(*[100 + i for i in range(200)])   # +5% within 7 days from a close of 140 at most (147, at it)
    assert an.reach_odds({"tt_bar_buy": rising}, now=Decimal(100), price=Decimal(105), days=7)["reached"]["share"] \
        == str((Decimal(41) / 193).quantize(Decimal("0.01")))
    short = daily(*[100] * 100)
    assert an.reach_odds({"tt_bar_sell": short, "parity": dips}, now=Decimal(400000), price=Decimal(392000),
                         days=7)["series"] == "parity", "the level's own board first, parity when it is too short"
    assert an.reach_odds({"tt_bar_sell": short, "parity": short}, now=Decimal(400000), price=Decimal(392000),
                         days=28) is None


@pytest.mark.parametrize("gap, start", [(6, 0), (7, 100)])
def test_a_six_day_holiday_gap_keeps_the_daily_stretch_and_seven_days_break_it(gap, start):
    """Parity's 24-26 Dec 2025 (Wed-Fri) and the weekend: 23 Dec to 29 Dec, 6 days; 7 days start a new stretch."""
    pts = daily(*[100] * 100) + [an.Point(START + timedelta(days=99 + gap + i), Decimal(100), ()) for i in range(100)]
    assert an.move_odds(pts, 7, "1")["from"] == pts[start].day.isoformat()
