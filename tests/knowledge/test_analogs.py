"""price_range (Stage 10): today's five features by hand, the analogs (nearest, never overlapping, ended by the cutoff,
refused below the minimum), the statistics by hand, a level's reach and outcomes, the reader at the cutoff, and the
walk-forward test's scoring (tests/walkforward_price_range.py) on a made-up series."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from goldpaper.knowledge import analogs as al, analysis as an
from goldpaper.knowledge.analysis import Point

import walkforward_price_range as wf
from kfixtures import make_rig

START = date(2016, 1, 4)


def walk_series(n: int, start: date = START) -> list[Point]:
    """A made-up daily walk, one close a calendar day, from a fixed seed: no float, no clock."""
    out, v, x = [], Decimal(100000), 12345
    for i in range(n):
        x = (x * 1103515245 + 12345) % 2 ** 31
        v *= 1 + (Decimal(x) / 2 ** 31 - Decimal("0.49")) / 25
        out.append(Point(start + timedelta(days=i), v.quantize(Decimal("0.01")), (f"obs_{i}",)))
    return out


def test_todays_situation_by_hand():
    """A year of 100s, then 90: 10% under the year's high, the 200- and 50-close averages 99.95 and 99.8, 10% under
    the close 20 back, one 10% move in the last 20."""
    days = [START + timedelta(days=i) for i in range(400)]
    feats = al.situation(days, [Decimal(100)] * 399 + [Decimal(90)])
    assert feats[364] is None and feats[365] is not None, "a year of history first"
    assert al.situation(days[:199], [Decimal(100)] * 199)[-1] is None, "and 200 closes"
    assert [an._num(x, 2) for x in feats[-1]] == ["-10.00", "-9.95", "-9.82", "-10.00", "0.50"]


def test_the_analogs_are_the_nearest_days_never_overlapping_and_ended_by_the_cutoff():
    pts = walk_series(3000)
    days, values = [p.day for p in pts], [p.value for p in pts]
    feats = al.situation(days, values)
    t = len(pts) - 1
    order = al.ranked(feats, t)
    assert t not in order and all(feats[i] is not None for i in order) and len(order) == sum(
        f is not None for f in feats[:t])
    for h in al.HORIZONS:
        picked = al.pick(order, days, t, h)
        assert al.MIN_ANALOGS <= len(picked) <= al.K and all(days[i] + timedelta(days=h) <= days[t] for i in picked)
        assert all(abs((days[a] - days[b]).days) >= h for a in picked for b in picked if a != b)
        first = next(i for i in order if days[i] + timedelta(days=h) <= days[t])
        assert picked[0] == first, "the nearest first"
    out = al.price_range(pts[:900], now=Decimal(400000), band=Decimal(3200), packing=Decimal(2000),
                         spread_now=Decimal(1200))
    assert [("refused" in r) for r in out["horizons"]] == [False, True, True], "too few analogs: no odds"
    assert out["horizons"][2]["refused"].startswith("Only ") and "Too few analogs: no odds." in out["horizons"][2][
        "refused"]
    with pytest.raises(ValueError, match="200 daily closes of parity over a year; 199 are stored"):
        al.price_range(pts[:199], now=Decimal(1), band=Decimal(1), packing=Decimal(1), spread_now=Decimal(1))


def test_the_statistics_by_hand():
    moves = [Decimal("0.01"), Decimal(0), Decimal("-0.01"), Decimal("0.005")]   # Rs 4,000, 0, -4,000, 2,000
    assert al.split(moves, Decimal(400000), Decimal(3200)) == {"up": "0.25", "flat": "0.50", "down": "0.25"}
    tens = [Decimal(x) for x in range(10, 0, -1)]
    assert [al.quantile(tens, Decimal(q)) for q in ("0.1", "0.5", "0.9")] == [Decimal("1.9"), Decimal("5.5"),
                                                                            Decimal("9.1")]
    assert al.spread(tens) == {"p10": "2", "p50": "6", "p90": "9", "expected": "6"}   # half to even


def test_a_levels_reach_and_its_outcomes_after_costs():
    """A BUY level of Rs 393,176 (a TT-bar sell) is a TT-bar buy of Rs 391,976 at today's Rs 1,200 spread: 2.006%
    under Rs 400,000. Two analogs over 5 days: the first dips 2.1% on its 2nd close, the second never does."""
    kw = {"now": Decimal(400000), "spread_now": Decimal(1200), "packing": Decimal(2000)}
    days = [START + timedelta(days=i) for i in range(300)]
    values = [Decimal(100)] * 30
    values[2], values[7] = Decimal("97.9"), Decimal(103)
    row = al.level_odds(days[:30], values, [0, 10], 29, 5, level=Decimal(393176), action="BUY", **kw)
    assert row == {"reached": "0.50", "outcomes": 1, "refused": "Only 1 analogs reached it with 5 days after; at "
                                                                "least 10 are needed for its outcomes."}
    cycle = [Decimal(x) for x in ("100", "100", "97.9", "97.9", "97.9", "97.9", "97.9", "103", "100", "100")] * 30
    picked = list(range(0, 290, 10))
    buy = al.level_odds(days, cycle, picked, 299, 7, level=Decimal(393176), action="BUY", **kw)
    # each touches on its 2nd close and is back at 100 seven days later: Rs 400,000 - 393,176 - 2,000
    assert (buy["reached"], buy["outcomes"], buy["chance_gain"]) == ("1.00", 29, "1.00")
    assert buy["pkr_per_tola"] == {"p10": "4824", "p50": "4824", "p90": "4824", "expected": "4824"}
    # a SELL level of Rs 411,000 (a TT-bar buy) is touched at 103 on the 7th close; held on, 97.9 seven days later
    sell = al.level_odds(days, cycle, picked, 299, 7, level=Decimal(411000), action="SELL", **kw)
    assert sell["reached"] == "1.00" and sell["pkr_per_tola"]["p50"] == "19400", "Rs 411,000 against Rs 391,600"


def test_price_range_answers_each_horizon_next_to_every_past_window():
    pts = walk_series(3000)
    out = al.price_range(pts, now=Decimal(400000), band=Decimal(3200), packing=Decimal(2000),
                         spread_now=Decimal(1200), level=Decimal(395000), action="BUY")
    assert list(out["today"]) == list(al.FEATURES) and out["tt_bar_buy_now"] == "400000" and out["flat_band"] == "3200"
    for row, h in zip(out["horizons"], al.HORIZONS):
        assert row["days"] == h and al.MIN_ANALOGS <= row["analogs"] <= al.K
        assert sum(Decimal(x) for x in row["chances"].values()) == 1 and row["unconditional"]["windows"] > al.K
        p = row["tt_bar_buy"]
        assert Decimal(p["p10"]) <= Decimal(p["p50"]) <= Decimal(p["p90"])
        assert Decimal(row["hold_vs_sell_now"]["p50"]) == Decimal(p["p50"]) - 400000
        assert set(row["level"]) >= {"reached", "outcomes"}
    assert "fewer than 20: refused" in out["method"]


def test_the_reader_answers_at_the_cutoff_from_the_stored_tt_bar(kstore, settings, monkeypatch):
    kstore.prices()
    rig = make_rig(kstore, settings)
    assert rig.readers.price_range()["problems"][0]["message"].startswith("Today's situation needs 200 daily closes")
    monkeypatch.setattr(an, "points", lambda store, cutoff, series: walk_series(3000) if series == "parity" else [])
    out = rig.readers.price_range("410000", "BUY")
    assert (out["tt_bar_buy_now"], out["flat_band"]) == ("420956", "3200")   # sell 422,156 - buy + Rs 2,000
    assert len(out["ids"]) == 2 and set(out["ids"]) <= set(rig.state.read_ids)


def test_the_walk_forward_scores_each_day_from_its_past_only():
    pts = walk_series(1300)
    res = wf.walk([p.day for p in pts], [p.value for p in pts], start=pts[900].day)
    rows = [r for r in res["forecasts"] if r["days"] == 7]
    assert rows and rows[0]["day"] == pts[900].day and rows[-1]["day"] == pts[-8].day, "outcomes known only"
    days, values = [p.day for p in pts], [p.value for p in pts]
    r = rows[0]
    t = 900
    assert r["outcome"] == wf.dir3(wf.NOW, wf.NOW * values[al.end(days, t, 7)] / values[t], wf.BAND)
    order = al.ranked(al.situation(days[:t + 1], values[:t + 1]), t)    # the past only gives the same answer
    assert r["tool"] == al.split([values[al.end(days, i, 7)] / values[i] - 1 for i in al.pick(order, days, t, 7)],
                                 wf.NOW, wf.BAND)
    s = wf.scores(rows)
    assert s["n"] == len(rows) and s["skill"] == 1 - s["brier_tool"] / s["brier_base"]
    text = wf.report(res)
    assert "| 7 days |" in text and "Reliability" in text and "BUY level 2.0% under the TT-bar sell" in text
