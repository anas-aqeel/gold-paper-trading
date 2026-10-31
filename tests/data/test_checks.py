"""Data checks (PHASE1 Data checks): every check with good and bad inputs. Pure functions, no store."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from goldpaper.config import RULES
from goldpaper.data import checks
from goldpaper.timeutil import MarketCalendar, parse_utc, to_utc_str
from goldpaper.types import PriceQuote

TT, WORLD, FX = "gold.pk.rwp.tt_bar.tola_24k", "gold.world.spot.usd_oz", "fx.usdpkr.open_market"
ASSOC = "gold.pk.khi.association.tola_24k"
T0 = "2026-10-27T12:00:00Z"            # 17:00 PKT, Tuesday: counter open, world market open
PARITY = Decimal("4061.16") * 280 * Decimal("0.375")   # 426,421.8


def check(obs, **kw):
    args = dict(previous=None, world=None, fx=None, prev_world=None, prev_fx=None, second_source=None,
                held_since=None, now=parse_utc(obs.observed_at), clock_skew_seconds=None, rules=RULES)
    args.update(kw)
    return checks.check_observation(obs, **args)


@pytest.fixture
def world(make_obs):
    return make_obs(WORLD, "spot", "4061.16", T0, source_id="src_livepriceofgold")


@pytest.fixture
def fx(make_obs):
    return make_obs(FX, "sell", "280", T0)


# ------------------------------------------------------------------ parity and the wide bound

def test_parity_formula():
    assert checks.parity_pkr_per_tola(Decimal("4061.16"), Decimal("280"), RULES) == PARITY
    assert PARITY == Decimal("426421.800")


def test_tt_bar_near_parity_passes(make_obs, world, fx):
    v = check(make_obs(TT, "sell", "422156.0000", T0), world=world, fx=fx)
    assert v.status == "unverified" and v.flags == () and v.reason is None   # one source, passed (Q7)
    assert v.details["parity_gap_pct"] == "-1.0004"   # 422,156 / 426,421.8 − 1


def test_per_10g_read_as_per_tola_is_suspect(make_obs, world, fx):
    """A per-10 g price read as per tola (the association's 10 g figure, Rs 361,913) is 15% below parity."""
    v = check(make_obs(TT, "sell", "361913", T0), world=world, fx=fx)
    assert v.status == "suspect" and "wide_bound" in v.flags
    assert "per-10 g" in v.reason


@pytest.mark.parametrize("factor,status", [("0.899", "suspect"), ("0.901", "unverified"), ("1.099", "unverified"),
                                           ("1.101", "suspect")])
def test_wide_bound_is_ten_percent(make_obs, world, fx, factor, status):
    value = str((PARITY * Decimal(factor)).quantize(Decimal("0.0001")))
    assert check(make_obs(TT, "sell", value, T0), world=world, fx=fx).status == status


def test_rereading_never_clears_the_wide_bound(make_obs, world, fx):
    earlier = make_obs(TT, "sell", "361913", "2026-10-27T11:00:00Z")
    v = check(make_obs(TT, "sell", "361913", T0), world=world, fx=fx, held_since=earlier,
              previous=make_obs(TT, "sell", "422156", "2026-10-27T10:00:00Z"), prev_world=world, prev_fx=fx)
    assert v.status == "suspect" and "wide_bound" in v.flags


def test_parity_needs_both_world_and_fx(make_obs, world):
    v = check(make_obs(TT, "sell", "361913", T0), world=world, fx=None)
    assert v.status == "unverified" and "parity_pkr_per_tola" not in v.details


def test_non_positive_value_is_suspect(make_obs):
    assert check(make_obs(TT, "sell", "0", T0)).status == "suspect"


# ------------------------------------------------------------------ the change check and its clearing rule

def _change_case(make_obs, world, fx, new: str, *, held_minutes: int | None = None):
    prev = make_obs(TT, "sell", "422156", "2026-10-27T11:00:00Z")
    obs = make_obs(TT, "sell", new, T0)
    held = None
    if held_minutes is not None:
        held = make_obs(TT, "sell", new, to_utc_str(parse_utc(T0) - timedelta(minutes=held_minutes)))
    return check(obs, world=world, fx=fx, previous=prev, prev_world=world, prev_fx=fx, held_since=held)


def test_change_against_flat_parity_beyond_3pct_is_suspect(make_obs, world, fx):
    v = _change_case(make_obs, world, fx, "435000")           # +3.04% while parity did not move
    assert v.status == "suspect" and "change_mismatch" in v.flags and v.details["parity_change_pct"] == "0.0000"


def test_change_within_3pct_passes(make_obs, world, fx):
    assert _change_case(make_obs, world, fx, "434000").status == "unverified"   # +2.81%


def test_change_that_follows_parity_passes(make_obs, fx):
    """A local rate catching up with a world move passes (DESIGN §1.2)."""
    prev_world = make_obs(WORLD, "spot", "3900", "2026-10-27T11:00:00Z", source_id="src_livepriceofgold")
    world = make_obs(WORLD, "spot", "4061.16", T0, source_id="src_livepriceofgold")
    prev = make_obs(TT, "sell", "405000", "2026-10-27T11:00:00Z")
    v = check(make_obs(TT, "sell", "422156", T0), world=world, fx=fx, previous=prev, prev_world=prev_world,
              prev_fx=fx)
    assert v.status == "unverified"


def test_change_mismatch_cleared_after_holding_30_minutes(make_obs, world, fx):
    v = _change_case(make_obs, world, fx, "435000", held_minutes=30)
    assert v.status == "unverified" and "change_mismatch" not in v.flags and "change_cleared_by" in v.details


def test_change_mismatch_not_cleared_at_29_minutes(make_obs, world, fx):
    assert _change_case(make_obs, world, fx, "435000", held_minutes=29).status == "suspect"


def test_unchanged_value_has_no_change_check(make_obs, fx):
    """'When a local value changes': an unchanged local rate while parity moves is not a typo."""
    prev_world = make_obs(WORLD, "spot", "3800", "2026-10-27T11:00:00Z", source_id="src_livepriceofgold")
    world = make_obs(WORLD, "spot", "4061.16", T0, source_id="src_livepriceofgold")
    prev = make_obs(TT, "sell", "422156", "2026-10-27T11:00:00Z")
    v = check(make_obs(TT, "sell", "422156", T0), world=world, fx=fx, previous=prev, prev_world=prev_world,
              prev_fx=fx)
    assert v.status == "unverified"


# ------------------------------------------------------------------ times and the clock

def test_future_source_time_is_suspect(make_obs):
    obs = make_obs(WORLD, "spot", "4061.16", T0, source_id="src_gold_api")
    late = replace(obs, source_ts="2026-10-27T12:02:00Z")
    v = check(late, now=parse_utc(T0))
    assert v.status == "suspect" and "future_time" in v.flags


def test_a_few_seconds_ahead_is_not_the_future(make_obs):
    obs = replace(make_obs(WORLD, "spot", "4061.16", T0, source_id="src_gold_api"), source_ts="2026-10-27T12:00:30Z")
    assert check(obs, now=parse_utc(T0)).status == "unverified"


def test_the_future_tolerance_is_a_rule(make_obs):
    """The 60 s tolerance lives in config.Rules (integration, 31 Oct 2026), so changing it is one reviewed number."""
    obs = replace(make_obs(WORLD, "spot", "4061.16", T0, source_id="src_gold_api"), source_ts="2026-10-27T12:00:30Z")
    assert RULES.source_future_tolerance_seconds == 60
    v = check(obs, now=parse_utc(T0), rules=replace(RULES, source_future_tolerance_seconds=10))
    assert v.status == "suspect" and "future_time" in v.flags


def test_no_timezone_flag_is_kept_and_not_suspect(make_obs):
    obs = make_obs("gold.pk.khi.sarafa_card.tola_24k", "level", "418800", T0, source_id="src_sarafa_pk",
                   source_ts=None, flags=("no_timezone",))
    v = check(obs)
    assert v.status == "unverified" and v.flags == ("no_timezone",)


@pytest.mark.parametrize("skew,flagged", [(2.0, True), (-2.0, True), (1.9, False), (None, False)])
def test_clock_skew_flag(make_obs, skew, flagged):
    v = check(make_obs(WORLD, "spot", "4061.16", T0, source_id="src_gold_api"), clock_skew_seconds=skew)
    assert ("clock_suspect" in v.flags) is flagged and v.status == "unverified"


def test_clock_offset_from_http_date():
    received = parse_utc("2026-10-27T17:48:33Z")
    assert checks.clock_offset_seconds("Tue, 27 Oct 2026 17:48:31 GMT", received) == 2.0
    assert checks.clock_offset_seconds("Tue, 27 Oct 2026 17:48:34 -0000", received) == -1.0
    with pytest.raises(ValueError):
        checks.clock_offset_seconds("yesterday", received)


# ------------------------------------------------------------------ verification (two sources)

@pytest.mark.parametrize("other,status", [("4062.10", "verified"), ("4081.00", "verified"),
                                          ("4082.00", "unverified"), ("4000", "unverified")])
def test_world_spot_verified_within_half_percent(make_obs, other, status):
    mine = make_obs(WORLD, "spot", "4061.16", T0, source_id="src_livepriceofgold")
    v = check(mine, second_source=make_obs(WORLD, "spot", other, T0, source_id="src_gold_api"))
    assert v.status == status
    if status == "unverified":
        assert "differ" in v.reason


def test_same_source_never_verifies(make_obs):
    mine = make_obs(WORLD, "spot", "4061.16", T0, source_id="src_gold_api")
    assert check(mine, second_source=make_obs(WORLD, "spot", "4061.16", T0, source_id="src_gold_api")
                 ).status == "unverified"


def test_association_verified_only_when_exactly_equal(make_obs):
    kw = dict(source_tool="association_press", session_date="2026-10-27", extra={"quoted_usd_oz": "3996"})
    br = make_obs(ASSOC, "level", "422136", T0, source_id="src_brecorder", **kw)
    app_same = make_obs(ASSOC, "level", "422136", T0, source_id="src_app", **kw)
    app_other = make_obs(ASSOC, "level", "422236", T0, source_id="src_app", **kw)
    assert check(br, second_source=app_same).status == "verified"
    assert check(br, second_source=app_other).status == "unverified"


def test_association_formula_break_is_suspect(make_obs):
    obs = make_obs(ASSOC, "level", "422236", T0, source_id="src_brecorder", source_tool="association_press",
                   extra={"quoted_usd_oz": "3996"})
    v = check(obs)
    assert v.status == "suspect" and "formula_break" in v.flags


def test_offset_rebased_is_held_as_one_source(make_obs):
    kw = dict(source_tool="association_press", extra={"quoted_usd_oz": "3996"},
              flags=("formula_break", "offset_rebased"))
    br = make_obs(ASSOC, "level", "422236", T0, source_id="src_brecorder", **kw)
    app = make_obs(ASSOC, "level", "422236", T0, source_id="src_app", **kw)
    v = check(br, second_source=app)
    assert v.status == "unverified" and "offset_rebased" in v.flags


def test_chain_break_only_flags(make_obs):
    obs = make_obs(ASSOC, "level", "422136", T0, source_id="src_brecorder", source_tool="association_press",
                   extra={"quoted_usd_oz": "3996"}, flags=("chain_break",))
    assert check(obs).status == "unverified"


def test_association_formula_and_chain():
    assert checks.association_formula_ok(Decimal("422136"), Decimal("3996"), RULES)
    assert checks.association_formula_ok(Decimal("487136"), Decimal("4646"), RULES)     # 24 Aug (research 08)
    assert not checks.association_formula_ok(Decimal("422236"), Decimal("3996"), RULES)
    assert checks.association_chain_ok(Decimal("423436"), Decimal("-1300"), Decimal("422136"))
    assert not checks.association_chain_ok(Decimal("483036"), Decimal("-1800"), Decimal("466136"))  # 29 Aug gap


# ------------------------------------------------------------------ freshness

def quote(name, side, observed_at):
    return PriceQuote(observation_id="obs_01M5Z80K90E4M2JBPP4EF0ZKYE", name=name, side=side, value="1", unit="x",
                      source_id="s", observed_at=observed_at, stored_at=observed_at, status="unverified")


@pytest.fixture
def cal(calendar) -> MarketCalendar:
    return calendar


@pytest.mark.parametrize("observed,at,expected", [
    ("2026-10-27T12:56:00Z", "2026-10-27T13:00:00Z", "fresh"),          # 4 min old, market open
    ("2026-10-27T12:54:59Z", "2026-10-27T13:00:00Z", "stale"),          # just over 5 min
    ("2026-10-30T20:58:00Z", "2026-10-31T12:00:00Z", "market_closed"),  # Saturday: Friday's close counts
    ("2026-10-30T15:00:00Z", "2026-10-31T12:00:00Z", "stale"),          # not the close
    ("2026-10-27T21:03:00Z", "2026-10-27T21:30:00Z", "market_closed"),  # daily break 17:00-18:00 ET
    ("2026-11-06T21:28:00Z", "2026-11-06T21:30:00Z", "fresh"),          # after 1 Nov: 16:30 EST Friday is open
    ("2026-11-06T21:58:00Z", "2026-11-06T22:30:00Z", "market_closed"),  # closed from 22:00Z (Sat 03:00 PKT)
])
def test_world_spot_freshness(cal, observed, at, expected):
    assert checks.freshness(quote(WORLD, "spot", observed), at=parse_utc(at), calendar=cal, rules=RULES) == expected


@pytest.mark.parametrize("observed,at,expected", [
    ("2026-10-27T12:26:00Z", "2026-10-27T13:00:00Z", "fresh"),          # 18:00 PKT, read 34 min ago
    ("2026-10-27T12:24:00Z", "2026-10-27T13:00:00Z", "stale"),          # 36 min
    ("2026-10-27T15:50:00Z", "2026-10-27T17:50:00Z", "market_closed"),  # 22:50 PKT, read at 20:50
    ("2026-10-27T14:00:00Z", "2026-10-27T17:50:00Z", "stale"),          # last read 19:00 PKT: not the close
    ("2026-10-31T15:40:00Z", "2026-11-01T10:00:00Z", "market_closed"),  # Sunday: Saturday's close counts
    ("2026-11-07T15:45:00Z", "2026-11-09T09:00:00Z", "market_closed"),  # Iqbal Day holiday (9 Nov)
])
def test_tt_bar_freshness(cal, observed, at, expected):
    assert checks.freshness(quote(TT, "sell", observed), at=parse_utc(at), calendar=cal, rules=RULES) == expected


def test_association_freshness(cal):
    q = quote(ASSOC, "level", "2026-10-31T11:00:00Z")                       # Saturday's rate
    assert checks.freshness(q, at=parse_utc("2026-10-31T13:00:00Z"), calendar=cal, rules=RULES) == "fresh"
    assert checks.freshness(q, at=parse_utc("2026-11-01T13:00:00Z"), calendar=cal, rules=RULES) == "market_closed"
    assert checks.freshness(q, at=parse_utc("2026-11-02T08:00:00Z"), calendar=cal, rules=RULES) == "stale"


def test_other_series_follow_the_tool_schedule(cal):
    q = quote(FX, "sell", "2026-10-27T12:31:00Z")
    assert checks.freshness(q, at=parse_utc("2026-10-27T13:00:00Z"), calendar=cal, rules=RULES) == "fresh"
    assert checks.freshness(q, at=parse_utc("2026-10-27T13:02:00Z"), calendar=cal, rules=RULES) == "stale"
    assert checks.price_tool_interval_seconds("2026-10-27T13:00:00Z") == 900     # 18:00 PKT
    assert checks.price_tool_interval_seconds("2026-10-27T18:00:00Z") == 3600    # 23:00 PKT
    assert checks.price_tool_interval_seconds("2026-11-01T08:00:00Z") == 3600    # Sunday
