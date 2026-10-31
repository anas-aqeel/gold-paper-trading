"""Data checks, run in the store writer before each save (PHASE1 Data checks). They flag wrong numbers, not surprising
ones; a failing row is kept with its reason. All arithmetic in Decimal; thresholds from goldpaper.config.Rules.

- parity = world $/oz × open-market dollar × 0.375; a local price > 10% from it is suspect (re-reading never clears
  it);
- a change > 3% apart from parity's change is suspect, cleared if it holds on two readings ≥ 30 min apart;
- verified: two sources agree (world spot within 0.5%, the association rate exactly); else unverified (Q7);
- a source time in the future is suspect; our clock ≥ 2 s off internet time flags the row;
- the association rate (Q3) must equal 100 × the quoted $/oz + Rs 22,536; a chain break only flags it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from email.utils import parsedate_to_datetime
from typing import Literal, Mapping

from goldpaper.config import Rules
from goldpaper.contracts import dec, dec_str
from goldpaper.timeutil import (MarketCalendar, PKT, UTC, age_seconds, is_future, karachi_date, parse_utc,
                                world_last_close, world_market_open)
from goldpaper.types import ObsStatus, Observation, PriceQuote

TT_BAR = "gold.pk.rwp.tt_bar.tola_24k"
RAWA = "gold.pk.rwp.rawa.tola_24k"
SARAFA = "gold.pk.khi.sarafa_card.tola_24k"
ASSOCIATION_SERIES = ("gold.pk.khi.association.tola_24k", "gold.pk.khi.association.g10_24k")
"""A daily fixing: the latest announcement stays in force until the next one."""
WORLD_SERIES = ("gold.world.spot.usd_oz", "spot")
FX_SERIES = ("fx.usdpkr.open_market", "sell")
LOCAL_SERIES = (TT_BAR, RAWA, SARAFA, ASSOCIATION_SERIES[0])
COUNTER_SERIES = (TT_BAR, RAWA)
"""Priced at the Rawalpindi/Islamabad counter: fresh only in counter hours (Q1)."""


@dataclass(frozen=True, slots=True)
class CheckVerdict:
    """status, flags (the row's own plus any added), a plain-English reason, and details: the numbers the checks used
    (parity, gap %, ...) as decimal strings, kept with the row."""
    status: ObsStatus
    flags: tuple[str, ...]
    reason: str | None
    details: Mapping[str, str] = field(default_factory=dict)


def parity_pkr_per_tola(world_usd_oz: Decimal, usd_pkr: Decimal, rules: Rules) -> Decimal:
    """world $/oz × open-market dollar × 0.375 (unrounded)."""
    return dec(world_usd_oz) * dec(usd_pkr) * rules.tola_in_oz


def _pct(new: Decimal, old: Decimal) -> Decimal:
    return (new / old - 1) * 100


def check_observation(obs: Observation, *, previous: Observation | None, world: Observation | None,
                      fx: Observation | None, prev_world: Observation | None, prev_fx: Observation | None,
                      second_source: Observation | None, held_since: Observation | None,
                      now: datetime, clock_skew_seconds: float | None, rules: Rules) -> CheckVerdict:
    """Status, flags and reason of one new row, given what is stored: previous (the series' last usable value),
    world/fx (latest world spot and open-market sell) and prev_world/prev_fx (at previous), second_source (another
    source's reading of the same thing), held_since (an earlier reading of this value). Pure; never 'stale' (the
    writer and the readers decide freshness with the calendar)."""
    flags, reasons, details = list(obs.flags), [], {}
    value = dec(obs.value)
    suspect = value <= 0
    if suspect:
        reasons.append(f"The value {obs.value} is not a positive price.")
    if obs.source_ts and is_future(obs.source_ts, now, rules.source_future_tolerance_seconds):
        flags.append("future_time")
        suspect = True
        reasons.append(f"The source time {obs.source_ts} is in the future.")
    if clock_skew_seconds is not None and abs(clock_skew_seconds) >= rules.clock_skew_alert_seconds:
        flags.append("clock_suspect")

    if obs.name in LOCAL_SERIES and value > 0 and world is not None and fx is not None:
        parity = parity_pkr_per_tola(dec(world.value), dec(fx.value), rules)
        gap = _pct(value, parity)
        details.update(parity_pkr_per_tola=dec_str(parity), parity_gap_pct=dec_str(gap),
                       parity_world_obs=world.observation_id, parity_fx_obs=fx.observation_id)
        if abs(gap) > rules.parity_wide_pct:
            flags.append("wide_bound")
            suspect = True
            reasons.append(f"{dec_str(gap, 2)}% from parity (Rs {dec_str(parity, 0)}): more than "
                           f"{rules.parity_wide_pct}%, maybe a wrong unit such as a per-10 g price read as per tola.")
        elif previous and prev_world and prev_fx and dec(previous.value) > 0 and dec(previous.value) != value:
            d_local = _pct(value, dec(previous.value))
            d_parity = _pct(parity, parity_pkr_per_tola(dec(prev_world.value), dec(prev_fx.value), rules))
            details.update(change_pct=dec_str(d_local), parity_change_pct=dec_str(d_parity))
            hold = parse_utc(obs.observed_at) - timedelta(minutes=rules.change_hold_minutes)
            if abs(d_local - d_parity) <= rules.parity_change_pct:
                pass
            elif held_since and dec(held_since.value) == value and parse_utc(held_since.observed_at) <= hold:
                details["change_cleared_by"] = held_since.observation_id
            else:
                flags.append("change_mismatch")
                suspect = True
                reasons.append(f"Changed {dec_str(d_local, 2)}% while parity changed {dec_str(d_parity, 2)}%: more "
                               f"than {rules.parity_change_pct}% apart. Cleared if it holds on two readings "
                               f"{rules.change_hold_minutes} min apart.")

    if obs.name == ASSOCIATION_SERIES[0] and (obs.extra or {}).get("quoted_usd_oz") is not None \
            and not association_formula_ok(value, dec(obs.extra["quoted_usd_oz"]), rules):
        flags.append("formula_break")
    if obs.name in ASSOCIATION_SERIES and "formula_break" in flags and "offset_rebased" not in flags:
        suspect = True
        reasons.append(f"The rate is not 100 × the quoted $/oz + Rs {rules.association_offset_pkr}.")
    flags = list(dict.fromkeys(flags))
    if suspect:
        return CheckVerdict("suspect", tuple(flags), " ".join(reasons), details)

    status: ObsStatus = "unverified"
    other = second_source
    if other is not None and other.source_id != obs.source_id and dec(other.value) > 0:
        if (obs.name, obs.side) == WORLD_SERIES:
            diff = abs(_pct(value, dec(other.value)))
            details["second_source_diff_pct"] = dec_str(diff)
            if diff <= rules.world_verify_pct:
                status = "verified"
            else:
                reasons.append(f"The two world sources differ by {dec_str(diff, 2)}%, more than "
                               f"{rules.world_verify_pct}%.")
        elif obs.name in ASSOCIATION_SERIES and dec(other.value) != value:
            reasons.append(f"Another outlet reports Rs {other.value}.")
        elif obs.name in ASSOCIATION_SERIES and "offset_rebased" not in flags:
            status = "verified"
        if status == "verified":
            details["verified_with"] = other.observation_id
    return CheckVerdict(status, tuple(flags), " ".join(reasons) or None, details)


# ------------------------------------------------------------------ freshness (at write time and at read time)

def price_tool_interval_seconds(at: datetime | str) -> int:
    """Your price tools' polling interval: 15 min Mon–Sat 10:00–22:00 PKT, hourly otherwise (PHASE1 Scheduler)."""
    k = parse_utc(at).astimezone(PKT)
    return 900 if k.weekday() <= 5 and 10 <= k.hour < 22 else 3600


def _last_session(day: date, calendar: MarketCalendar) -> date | None:
    """The latest session day on or before `day`, within two weeks."""
    return next((d for d in (day - timedelta(days=n) for n in range(15)) if calendar.is_session(d)), None)


def freshness(quote: PriceQuote, *, at: datetime, calendar: MarketCalendar, rules: Rules
              ) -> Literal["fresh", "stale", "market_closed"]:
    """World spot: fresh ≤ 5 min while its market is open; TT-bar: ≤ 35 min in counter hours; when the market is
    shut, a reading from around its last close is 'market_closed', an older one 'stale'. The association rate is fresh
    on its own Karachi date and 'market_closed' on a day off after the last session's rate. Others (dollar, card):
    within two of your price tools' polling intervals."""
    at, observed = parse_utc(at), parse_utc(quote.observed_at)
    age = age_seconds(quote.observed_at, at)
    if quote.name == WORLD_SERIES[0]:
        limit, is_open, close = rules.world_fresh_seconds, world_market_open(at), world_last_close(at)
    elif quote.name in COUNTER_SERIES:
        limit, is_open = rules.tt_fresh_seconds, calendar.in_counter_hours(at)
        day = _last_session(karachi_date(at), calendar)
        if day is not None and calendar.counter_close_at(day) > at:
            day = _last_session(day - timedelta(days=1), calendar)
        close = calendar.counter_close_at(day).astimezone(UTC) if day else None
    elif quote.name in ASSOCIATION_SERIES:
        today, qday = karachi_date(at), karachi_date(observed)
        if qday == today:
            return "fresh"
        off_day = not calendar.is_session(today) and qday == _last_session(today - timedelta(days=1), calendar)
        return "market_closed" if off_day else "stale"
    else:
        return "fresh" if age <= 2 * price_tool_interval_seconds(at) else "stale"
    if is_open:
        return "fresh" if age <= limit else "stale"
    return "market_closed" if close is not None and observed >= close - timedelta(seconds=limit) else "stale"


# ------------------------------------------------------------------ the association rate and our clock

def association_formula_ok(rate_tola: Decimal, quoted_usd_oz: Decimal, rules: Rules) -> bool:
    """rate == 100 × quoted $/oz + Rs 22,536 exactly (held on 52 of 52 sessions)."""
    return dec(rate_tola) == 100 * dec(quoted_usd_oz) + rules.association_offset_pkr


def association_chain_ok(yesterday: Decimal, stated_change: Decimal, today: Decimal) -> bool:
    """yesterday + stated change == today. A break only flags (chain_break)."""
    return dec(yesterday) + dec(stated_change) == dec(today)


def clock_offset_seconds(http_date_header: str, local_received_at: datetime) -> float:
    """Our clock minus internet time, from an HTTPS Date header (whole seconds, so ±1 s is normal; alert at 2 s).
    Raises ValueError for a header that is not an HTTP date."""
    try:
        server = parsedate_to_datetime(http_date_header)
    except (TypeError, ValueError, IndexError) as e:
        raise ValueError(f"not an HTTP date: {http_date_header!r}") from e
    return (parse_utc(local_received_at) - (server if server.tzinfo else server.replace(tzinfo=UTC))).total_seconds()
