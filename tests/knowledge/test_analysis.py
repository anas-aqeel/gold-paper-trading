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

from kfixtures import RUN_AT, make_state, shift

WORLD = "gold.world.spot.usd_oz"
START = date(2026, 9, 1)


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


def test_parity_uses_a_recent_interbank_close_else_the_open_market_mid(kstore):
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
    assert [p.value for p in par] == [Decimal("415200"), Decimal("421548.408")]    # Friday's close, 4 days old
    assert par[-1].ids[-1] == kstore.reader.latest_observation(INTERBANK, "level").observation_id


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
    assert parity_line.startswith("Parity (world gold × the interbank dollar, else the open-market mid, × 0.375), Rs a "
                                  "tola: now Rs 421,548")
    assert premium == "TT-bar buy premium over parity on 27 Oct 2026: -Rs 592 (-0.14%)."     # 420,956 − 421,548.41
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
