from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from goldpaper.config import RULES
from goldpaper.data import checks
from goldpaper.timeutil import parse_utc, to_utc_str
from goldpaper.types import PriceQuote

TT, WORLD, FX = "gold.pk.rwp.tt_bar.tola_24k", "gold.world.spot.usd_oz", "fx.usdpkr.open_market"
ASSOC = "gold.pk.khi.association.tola_24k"
T0 = "2026-10-27T12:00:00Z"            # 17:00 PKT, Tuesday: counter open, world market open
PARITY = Decimal("4061.16") * 280 * Decimal("0.375")   # 426,421.8


def check(obs, **kw):
    args = dict(previous=None, world=None, fx=None, prev_world=None, prev_fx=None, second_source=None,
                held_since=None, now=parse_utc(obs.observed_at), clock_skew_seconds=None, rules=RULES)
    return checks.check_observation(obs, **{**args, **kw})


@pytest.fixture
def world(make_obs):
    return make_obs(WORLD, "spot", "4061.16", T0, source_id="src_livepriceofgold")


@pytest.fixture
def fx(make_obs):
    return make_obs(FX, "sell", "280", T0)


def test_tt_bar_near_parity_passes(make_obs, world, fx):
    assert checks.parity_pkr_per_tola(Decimal("4061.16"), Decimal("280"), RULES) == PARITY == Decimal("426421.800")
    v = check(make_obs(TT, "sell", "422156.0000", T0), world=world, fx=fx)
    assert (v.status, v.flags, v.reason) == ("unverified", (), None)          # one source, passed (Q7)
    assert v.details["parity_gap_pct"] == "-1.0004"


@pytest.mark.parametrize("factor,status", [("0.899", "suspect"), ("0.901", "unverified"), ("1.099", "unverified"),
                                           ("1.1", "unverified"), ("1.101", "suspect")])
def test_wide_bound_is_ten_percent(make_obs, world, fx, factor, status):
    value = str((PARITY * Decimal(factor)).quantize(Decimal("0.0001")))
    assert check(make_obs(TT, "sell", value, T0), world=world, fx=fx).status == status


def test_per_10g_read_as_per_tola_is_suspect_and_rereading_never_clears_it(make_obs, world, fx):
    """The association's 10 g figure (Rs 361,913) read as per tola is 15% below parity."""
    v = check(make_obs(TT, "sell", "361913", T0), world=world, fx=fx,
              held_since=make_obs(TT, "sell", "361913", "2026-10-27T11:00:00Z"),
              previous=make_obs(TT, "sell", "422156", "2026-10-27T10:00:00Z"), prev_world=world, prev_fx=fx)
    assert v.status == "suspect" and "wide_bound" in v.flags and "per-10 g" in v.reason
    assert check(make_obs(TT, "sell", "361913", T0), world=world).status == "unverified"    # parity needs both
    assert check(make_obs(TT, "sell", "0", T0)).status == "suspect"
    assert {check(make_obs(n, "sell", "361913", T0), world=world, fx=fx).status for n in checks.LOCAL_SERIES} == \
        {"suspect"}                                                                             # every local series


@pytest.mark.parametrize("new,held_minutes,status", [
    ("435000", None, "suspect"),        # +3.04% while parity did not move
    ("434000", None, "unverified"),     # +2.81%
    ("434820.68", None, "unverified"),  # +3.00% exactly
    ("435000", 30, "unverified"),       # held on two readings 30 min apart
    ("435000", 29, "suspect"),
])
def test_change_against_parity(make_obs, world, fx, new, held_minutes, status):
    held = None if held_minutes is None else \
        make_obs(TT, "sell", new, to_utc_str(parse_utc(T0) - timedelta(minutes=held_minutes)))
    v = check(make_obs(TT, "sell", new, T0), world=world, fx=fx, previous=make_obs(TT, "sell", "422156",
              "2026-10-27T11:00:00Z"), prev_world=world, prev_fx=fx, held_since=held)
    assert v.status == status and ("change_mismatch" in v.flags) is (status == "suspect")
    assert v.details["parity_change_pct"] == "0.0000" and ("change_cleared_by" in v.details) is bool(held_minutes == 30)


def test_a_hold_needs_the_same_value(make_obs, world, fx):
    v = check(make_obs(TT, "sell", "435000", T0), world=world, fx=fx, previous=make_obs(TT, "sell", "422156",
              "2026-10-27T11:00:00Z"), prev_world=world, prev_fx=fx,
              held_since=make_obs(TT, "sell", "434999", "2026-10-27T11:00:00Z"))
    assert v.status == "suspect"


@pytest.mark.parametrize("prev_world,previous", [("3900", "405000"),    # catching up with a world move
                                                 ("3800", "422156")])   # unchanged while parity moved: no check
def test_changes_that_follow_parity_or_no_change_pass(make_obs, fx, prev_world, previous):
    at = "2026-10-27T11:00:00Z"
    v = check(make_obs(TT, "sell", "422156", T0), fx=fx, prev_fx=fx,
              world=make_obs(WORLD, "spot", "4061.16", T0, source_id="src_livepriceofgold"),
              prev_world=make_obs(WORLD, "spot", prev_world, at, source_id="src_livepriceofgold"),
              previous=make_obs(TT, "sell", previous, at))
    assert v.status == "unverified"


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


@pytest.mark.parametrize("mine,other,flags,status", [
    ("422136", "422136", (), "verified"),                   # two outlets agree exactly
    ("422136", "422236", (), "unverified"),
    ("422236", None, (), "suspect"),                        # 100 × 3,996 + 22,536 = 422,136
    ("422236", "422236", ("formula_break", "offset_rebased"), "unverified"),   # held as one-source
    ("422136", None, ("chain_break",), "unverified"),       # a chain break only flags
])
def test_association_rate(make_obs, mine, other, flags, status):
    kw = dict(source_tool="association_press", session_date="2026-10-27", extra={"quoted_usd_oz": "3996"})
    obs = make_obs(ASSOC, "level", mine, T0, source_id="src_brecorder", flags=flags, **kw)
    second = make_obs(ASSOC, "level", other, T0, source_id="src_app", **kw) if other else None
    v = check(obs, second_source=second)
    assert v.status == status and ("formula_break" in v.flags) is (mine == "422236")


def test_association_formula():
    assert checks.association_formula_ok(Decimal("422136"), Decimal("3996"), RULES)
    assert checks.association_formula_ok(Decimal("487136"), Decimal("4646"), RULES)       # 24 Aug
    assert not checks.association_formula_ok(Decimal("422236"), Decimal("3996"), RULES)


def quote(name, observed_at, side="sell"):
    return PriceQuote(observation_id="obs_01M5Z80K90E4M2JBPP4EF0ZKYE", name=name, side=side, value="1", unit="x",
                      source_id="s", observed_at=observed_at, status="unverified")


@pytest.mark.parametrize("name,observed,at,expected", [
    (WORLD, "2026-10-27T12:56:00Z", "2026-10-27T13:00:00Z", "fresh"),          # 4 min old, market open
    (WORLD, "2026-10-27T12:54:59Z", "2026-10-27T13:00:00Z", "stale"),          # just over 5 min
    (WORLD, "2026-10-30T20:58:00Z", "2026-10-31T12:00:00Z", "market_closed"),  # Saturday: Friday's close counts
    (WORLD, "2026-10-30T15:00:00Z", "2026-10-31T12:00:00Z", "stale"),          # not the close
    (WORLD, "2026-10-27T21:03:00Z", "2026-10-27T21:30:00Z", "market_closed"),  # daily break 17:00-18:00 ET
    (WORLD, "2026-11-06T21:28:00Z", "2026-11-06T21:30:00Z", "fresh"),          # after 1 Nov: 16:30 EST Friday is open
    (WORLD, "2026-11-06T21:58:00Z", "2026-11-06T22:30:00Z", "market_closed"),  # closed from 22:00Z
    (TT, "2026-10-27T12:26:00Z", "2026-10-27T13:00:00Z", "fresh"),             # 18:00 PKT, read 34 min ago
    (TT, "2026-10-27T12:24:00Z", "2026-10-27T13:00:00Z", "stale"),             # 36 min
    (TT, "2026-10-27T15:50:00Z", "2026-10-27T17:50:00Z", "market_closed"),     # 22:50 PKT, read at 20:50
    (TT, "2026-10-27T14:00:00Z", "2026-10-27T17:50:00Z", "stale"),             # last read 19:00 PKT: not the close
    (TT, "2026-10-31T15:40:00Z", "2026-11-01T10:00:00Z", "market_closed"),     # Sunday: Saturday's close counts
    (TT, "2026-11-07T15:45:00Z", "2026-11-09T09:00:00Z", "market_closed"),     # Iqbal Day holiday (9 Nov)
    (ASSOC, "2026-10-31T11:00:00Z", "2026-10-31T13:00:00Z", "fresh"),          # Saturday's rate on Saturday
    (ASSOC, "2026-10-31T11:00:00Z", "2026-11-01T13:00:00Z", "market_closed"),  # ... on Sunday
    (ASSOC, "2026-10-31T11:00:00Z", "2026-11-02T08:00:00Z", "stale"),          # ... on Monday
    (FX, "2026-10-27T12:31:00Z", "2026-10-27T13:00:00Z", "fresh"),             # within two 15-min tool intervals
    (FX, "2026-10-27T12:31:00Z", "2026-10-27T13:02:00Z", "stale"),
])
def test_freshness(calendar, name, observed, at, expected):
    assert checks.freshness(quote(name, observed), at=parse_utc(at), calendar=calendar, rules=RULES) == expected


def test_price_tool_schedule():
    assert checks.price_tool_interval_seconds("2026-10-27T13:00:00Z") == 900     # 18:00 PKT
    assert checks.price_tool_interval_seconds("2026-10-27T18:00:00Z") == 3600    # 23:00 PKT
    assert checks.price_tool_interval_seconds("2026-11-01T08:00:00Z") == 3600    # Sunday
