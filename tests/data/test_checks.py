from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from goldpaper.config import RULES
from goldpaper.data import checks
from goldpaper.timeutil import parse_utc
from goldpaper.units import fx_mid, parity

TT, WORLD, FX = "gold.pk.rwp.tt_bar.tola_24k", "gold.world.spot.usd_oz", "fx.usdpkr.open_market"
T0 = "2026-10-27T12:00:00Z"            # 17:00 PKT, Tuesday: counter open, world market open
PARITY = Decimal("4061.16") * Decimal("0.375") * Decimal("278.75")   # world × 0.375 × the dollar mid: 424,518.13125


def check(obs, **kw):
    args = dict(world=None, fx_buy=None, fx_sell=None, second_source=None, now=parse_utc(obs.observed_at),
                clock_skew_seconds=None, rules=RULES)
    return checks.check_observation(obs, **{**args, **kw})


@pytest.fixture
def market(make_obs):
    """World spot and both dollar sides as the price check takes them (mid 278.75)."""
    return {"world": make_obs(WORLD, "spot", "4061.16", T0, source_id="src_livepriceofgold"),
            "fx_buy": make_obs(FX, "buy", "277.50", T0), "fx_sell": make_obs(FX, "sell", "280.00", T0)}


def test_parity_is_world_times_0375_times_the_dollar_mid(make_obs, market):
    assert parity("4061.16", fx_mid("277.50", "280.00")) == PARITY == Decimal("424518.13125")
    v = check(make_obs(TT, "sell", "422156.0000", T0), **market)
    assert (v.status, v.flags, v.reason) == ("unverified", (), None)          # one source, passed (Q7)
    assert v.details["parity_pkr_per_tola"] == "424518.1312" and v.details["parity_gap_pct"] == "-0.5564"  # half-even
    assert v.details["parity_fx_buy_obs"] == market["fx_buy"].observation_id


@pytest.mark.parametrize("factor,status", [("0.8999", "suspect"), ("0.9", "unverified"), ("1.1", "unverified"),
                                           ("1.1001", "suspect")])
def test_suspect_only_beyond_ten_percent_both_ways(make_obs, market, factor, status):
    v = check(make_obs(TT, "sell", str(PARITY * Decimal(factor)), T0), **market)
    assert v.status == status and ("wide_bound" in v.flags) is (status == "suspect")


def test_per_10g_read_as_per_tola_is_suspect_and_there_is_no_change_rule(make_obs, market):
    """Rs 361,913 (a per-10 g figure) read as per tola is 15% below parity; 9% above parity passes, however far the
    price moved since the last reading."""
    v = check(make_obs(TT, "sell", "361913", T0), **market)
    assert v.status == "suspect" and "wide_bound" in v.flags and "per-10 g" in v.reason
    assert {check(make_obs(n, "sell", "361913", T0), **market).status for n in checks.LOCAL_SERIES} == {"suspect"}
    assert check(make_obs(TT, "sell", str(PARITY * Decimal("1.09")), T0), **market).status == "unverified"
    assert check(make_obs(TT, "sell", "0", T0)).status == "suspect"


@pytest.mark.parametrize("missing", ["world", "fx_buy", "fx_sell"])
def test_the_check_needs_world_spot_and_both_dollar_sides(make_obs, market, missing):
    v = check(make_obs(TT, "sell", "361913", T0), **(market | {missing: None}))
    assert v.status == "unverified" and "parity_gap_pct" not in v.details


@pytest.mark.parametrize("source_ts,tolerance,status", [("2026-10-27T12:02:00Z", 60, "suspect"),
                                                        ("2026-10-27T12:00:30Z", 60, "unverified"),
                                                        ("2026-10-27T12:00:30Z", 10, "suspect")])
def test_future_source_time_is_suspect(make_obs, source_ts, tolerance, status):
    obs = replace(make_obs(WORLD, "spot", "4061.16", T0, source_id="src_gold_api"), source_ts=source_ts)
    v = check(obs, rules=replace(RULES, source_future_tolerance_seconds=tolerance))
    assert v.status == status and ("future_time" in v.flags) is (status == "suspect")


def test_no_timezone_flag_is_kept_and_not_suspect(make_obs):
    obs = make_obs("gold.pk.khi.sarafa_card.tola_24k", "level", "418800", T0, source_id="src_sarafa_pk",
                   source_ts=None, flags=("no_timezone",))
    assert check(obs).status == "unverified" and check(obs).flags == ("no_timezone",)


@pytest.mark.parametrize("skew,flagged", [(2.0, True), (-2.0, True), (1.9, False), (None, False)])
def test_clock_skew_flag(make_obs, skew, flagged):
    v = check(make_obs(WORLD, "spot", "4061.16", T0, source_id="src_gold_api"), clock_skew_seconds=skew)
    assert ("clock_suspect" in v.flags) is flagged and v.status == "unverified"


@pytest.mark.parametrize("date,sent,received,offset", [
    ("17:48:31 GMT", "17:48:31", "17:48:33", 0.0),     # a slow answer is not a wrong clock
    ("17:48:31 GMT", "17:48:34", "17:48:34", 2.0),     # 3 s ahead in whole seconds: 2 s proven
    ("17:48:34 -0000", "17:48:31", "17:48:31", -2.0)])
def test_clock_offset_from_http_date(date, sent, received, offset):
    sent, received = (parse_utc(f"2026-10-27T{t}Z") for t in (sent, received))
    assert checks.clock_offset_seconds(f"Tue, 27 Oct 2026 {date}", sent, received) == offset
    with pytest.raises(ValueError):
        checks.clock_offset_seconds("yesterday", sent, received)


@pytest.mark.parametrize("other,source,status", [("4062.10", "src_gold_api", "verified"),
                                                 ("4081.00", "src_gold_api", "verified"),
                                                 ("4082.00", "src_gold_api", "unverified"),
                                                 ("4061.16", "src_livepriceofgold", "unverified")])   # same source
def test_world_spot_verified_within_half_percent(make_obs, other, source, status):
    mine = make_obs(WORLD, "spot", "4061.16", T0, source_id="src_livepriceofgold")
    v = check(mine, second_source=make_obs(WORLD, "spot", other, T0, source_id=source))
    assert v.status == status and (status == "verified" or source != "src_gold_api" or "differ" in v.reason)
