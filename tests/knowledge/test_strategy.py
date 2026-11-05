"""The price rules (S1, S4, the Dec-Jan season) against hand-built daily closes: their states, the close that flips
each (checked by appending it), base rates on non-overlapping windows, and the strategy_signals reader at the cutoff."""
from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal

from goldpaper.knowledge import strategy as stg
from goldpaper.knowledge.analysis import Point

from kfixtures import make_rig, make_state

START = date(2026, 1, 1)


def closes(values, start=START) -> list[Point]:
    return [Point(start + timedelta(days=i), Decimal(v), (f"obs_{i}",)) for i, v in enumerate(values)]


def flip_at(text: str) -> Decimal:
    return Decimal(re.search(r"Rs ([\d,]+)", text)[1].replace(",", ""))


def test_s1_holds_while_the_50_day_average_is_above_the_200_day_and_flips_at_the_close_it_names():
    rising = closes([400000 + 100 * i for i in range(260)])
    st = stg.states(rising)
    assert st["S1"][198] is None and st["S1"][199] is True and st["S1"][-1] is True
    falling = closes([400000 - 100 * i + (i % 9) * 900 for i in range(260)])
    held = stg.states(falling)["S1"][-1]
    p = flip_at(stg.flips("S1", falling, held))
    beyond, short = (p - 2, p + 2) if held else (p + 2, p - 2)
    assert stg.states(closes([x.value for x in falling] + [beyond]))["S1"][-1] is (not held)
    assert stg.states(closes([x.value for x in falling] + [short]))["S1"][-1] is held
    # a steady rise: the 50-day average sits so far above that no close can turn it OUT tomorrow
    assert stg.flips("S1", closes([100] * 150 + [100 + i for i in range(1, 51)]), True) == \
        "no next close can turn it OUT"


def test_s4_goes_in_above_half_its_volatility_and_out_below_the_close_126_days_back():
    up = closes([400000 + 300 * i + (i % 5) * 1000 for i in range(200)])
    st = stg.states(up)["S4"]
    assert st[126] is None and st[127] is True and st[-1] is True
    text = stg.flips("S4", up, True)
    assert text == f"OUT on a close below Rs {up[-126].value:,}"
    assert stg.states(closes([x.value for x in up] + [up[-126].value - 1]))["S4"][-1] is False
    assert stg.states(closes([x.value for x in up] + [up[-126].value + 1]))["S4"][-1] is True
    smooth = closes([str(Decimal(100) * Decimal("1.01") ** i) for i in range(200)])   # every log return equal
    assert stg.states(smooth)["S4"][-1] is False, "a zero spread is a z of 0, never a crash"
    flat = closes([400000 + (i % 2) * 1000 for i in range(200)])
    assert stg.states(flat)["S4"][-1] is False and stg.flips("S4", flat, False).startswith(
        "IN on a close above about Rs ")


def test_the_season_holds_in_december_and_january_only():
    pts = closes([1] * 70, start=date(2026, 11, 25))
    st = stg.states(pts)["DJ"]
    assert (st[0], st[6], st[67], st[68]) == (False, True, True, False)   # 25 Nov, 1 Dec, 31 Jan, 1 Feb
    assert (stg.flips("DJ", pts, True), stg.flips("DJ", pts, False)) == ("OUT on 1 Feb", "IN on 1 Dec")


def test_base_rates_count_each_window_once():
    pts = closes([str(Decimal(100) * Decimal("1.01") ** i) for i in range(30)])     # +1% a day
    held = [True] * 15 + [False] * 15
    days7 = stg.base_rates(pts, held, Decimal("0.0076"))[0]
    # IN starts on days 0 and 7 (ends 7 and 14), then day 14 (ends 21); OUT starts on days 15 and 22 (ends 22, 29)
    assert days7 == {"days": 7, "in": {"share": "1.00", "windows": 3}, "out": {"share": "1.00", "windows": 2}}
    assert stg.base_rates(pts, held, Decimal("0.08"))[0]["in"]["share"] == "0.00"      # +7.2% does not beat 8%
    assert stg.base_rates(pts, held, Decimal("0.0076"))[2] == {"days": 91, "in": {"share": None, "windows": 0},
                                                                "out": {"share": None, "windows": 0}}


def test_strategy_signals_at_the_cutoff(kstore, settings):
    kstore.prices()
    rig = make_rig(kstore, settings)
    out = rig.readers.strategy_signals()
    assert (out["series"], out["round_trip_pct"], out["last_close"]["date"]) == ("parity", "0.75", "2026-10-27")
    s1, s4, dj = out["rules"]
    assert (s1["state"], s1["flips"]) == (None, "needs 200 daily closes; 1 are stored")
    assert (s4["state"], s4["flips"]) == (None, "needs 128 daily closes; 1 are stored")
    assert (dj["state"], dj["flips"]) == ("OUT", "IN on 1 Dec") and "basis 'price'" in out["note"]
    early = make_rig(kstore, settings, state=make_state(as_of="2026-10-27T12:00:00Z"))
    assert early.readers.strategy_signals()["problems"][0]["code"] == "NOT_AVAILABLE_AT_CUTOFF"   # stored later
