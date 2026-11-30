"""Data checks run by the writer before each save: they flag wrong numbers, not surprising ones; a failing row is kept
with its reason. Decimal arithmetic; thresholds from config.Rules."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from typing import Mapping

from goldpaper.config import Rules
from goldpaper.contracts import dec, dec_str
from goldpaper.timeutil import UTC, is_future, parse_utc
from goldpaper.types import ObsStatus, Observation
from goldpaper.units import fx_mid, parity

ASSET = "gold.pk.24k"   # Phase 1's one asset
TT_BAR = "gold.pk.rwp.tt_bar.tola_24k"
RAWA = "gold.pk.rwp.rawa.tola_24k"
SARAFA = "gold.pk.khi.sarafa_card.tola_24k"
WORLD_SERIES = ("gold.world.spot.usd_oz", "spot")
FX = "fx.usdpkr.open_market"
LOCAL_SERIES = (TT_BAR, RAWA, SARAFA)
SILVER_WORLD = ("silver.world.spot.usd_oz", "spot")   # silver: the dashboard's only (30 Nov 2026)
SILVER_LOCAL = ("silver.pk.rwp.tt_bar.tola", "silver.pk.rwp.999.tola")
COUNTER_SERIES = (TT_BAR, RAWA, *SILVER_LOCAL)   # the TT-bar counter's hours (Q1): market_closed outside them


@dataclass(frozen=True, slots=True)
class CheckVerdict:
    status: ObsStatus
    flags: tuple[str, ...]
    reason: str | None
    details: Mapping[str, str] = field(default_factory=dict)   # the numbers the checks used, kept with the row


def _pct(new: Decimal, old: Decimal) -> Decimal:
    return (new / old - 1) * 100


def check_observation(obs: Observation, *, world: Observation | None, fx_buy: Observation | None,
                      fx_sell: Observation | None, second_source: Observation | None, now: datetime,
                      clock_skew_seconds: float | None, rules: Rules) -> CheckVerdict:
    """A positive value (a yield may be zero or negative); no future source time; the clock flag; a local price within
    10% of parity (world spot × the dollar mid, skipped without both dollar sides), a local silver price within 40% of
    its parity (world: world silver); world spot verified when a second source agrees."""
    flags, reasons, details = list(obs.flags), [], {}
    value = dec(obs.value)
    suspect = value <= 0 and obs.unit != "pct"
    if suspect:
        reasons.append(f"The value {obs.value} is not a positive price.")
    if obs.source_ts and is_future(obs.source_ts, now, rules.source_future_tolerance_seconds):
        flags.append("future_time")
        suspect = True
        reasons.append(f"The source time {obs.source_ts} is in the future.")
    if clock_skew_seconds is not None and abs(clock_skew_seconds) >= rules.clock_skew_alert_seconds:
        flags.append("clock_suspect")

    band = rules.silver_parity_wide_pct if obs.name in SILVER_LOCAL else rules.parity_wide_pct
    if obs.name in LOCAL_SERIES + SILVER_LOCAL and value > 0 and world and fx_buy and fx_sell:
        par = parity(world.value, fx_mid(fx_buy.value, fx_sell.value))
        gap = _pct(value, par)
        details.update(parity_pkr_per_tola=dec_str(par), parity_gap_pct=dec_str(gap),
                       parity_world_obs=world.observation_id, parity_fx_buy_obs=fx_buy.observation_id,
                       parity_fx_sell_obs=fx_sell.observation_id)
        if abs(gap) > band:
            flags.append("wide_bound")
            suspect = True
            unit = "a per-gram or per-kg price" if obs.name in SILVER_LOCAL else "a per-10 g price"   # off the band
            reasons.append(f"{dec_str(gap, 2)}% from parity (Rs {par:,.0f}): more than "
                           f"{band}%, maybe a wrong unit such as {unit} read as per tola.")
    flags = list(dict.fromkeys(flags))
    if suspect:
        return CheckVerdict("suspect", tuple(flags), " ".join(reasons), details)

    status: ObsStatus = "unverified"
    other = second_source
    if (obs.name, obs.side) == WORLD_SERIES and other is not None and other.source_id != obs.source_id \
            and dec(other.value) > 0:
        diff = abs(_pct(value, dec(other.value)))
        details["second_source_diff_pct"] = dec_str(diff)
        if diff <= rules.world_verify_pct:
            status = "verified"
            details["verified_with"] = other.observation_id
        else:
            reasons.append(f"The two world sources differ by {dec_str(diff, 2)}%, more than "
                           f"{rules.world_verify_pct}%.")
    return CheckVerdict(status, tuple(flags), " ".join(reasons) or None, details)


def clock_offset_seconds(http_date_header: str, sent_at: datetime, received_at: datetime) -> float:
    """Our clock minus internet time, as far as it is proven: the server stamped its whole-second Date header between
    our whole-second send and receive times, so network delay never counts; ValueError when it is not an HTTP date."""
    try:
        server = parsedate_to_datetime(http_date_header)
    except (TypeError, ValueError, IndexError) as e:
        raise ValueError(f"not an HTTP date: {http_date_header!r}") from e
    server = server if server.tzinfo else server.replace(tzinfo=UTC)
    lo, hi = (parse_utc(sent_at) - server).total_seconds() - 1, (parse_utc(received_at) - server).total_seconds() + 1
    return lo if lo > 0 else hi if hi < 0 else 0.0
