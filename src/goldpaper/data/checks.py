"""Data checks, run in the store writer before each save. Owner: builder 'data'.

PHASE1 Data checks (all bullets): they flag wrong numbers, not surprising ones; failing rows are kept with the reason.
- parity (expected local price) = world $/oz × open-market dollar × 0.375;
- a local price more than 10% from parity → suspect (catches a per-10 g price read as per tola); re-reading never clears it;
- a change that differs from parity's change by more than 3% → suspect; cleared if it holds on two readings ≥ 30 min apart;
- status: verified (two sources agree: world spot within 0.5%, association rate exactly), unverified (one source,
  passed the checks; Q7), stale, suspect;
- every successful price reading is stored even if unchanged;
- world spot fresh if ≤ 5 min old while its market is open; when shut, the last close counts, flagged market_closed;
- TT-bar fresh if read ≤ 35 min ago in counter hours, otherwise market_closed (Q1); pakgold's local confirmation time
  not from today flags not_confirmed_today;
- a source time with no zone is stored as missing; a source time in the future marks the row suspect; our clock 2 s or
  more off internet time → alert and no new call.
Association rate (Q3): kept only if rate = 100 × quoted $/oz + Rs 22,536; a chain break only flags it.
All arithmetic in Decimal; thresholds from goldpaper.config.Rules.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from email.utils import parsedate_to_datetime
from typing import Literal, Mapping

from goldpaper.config import Rules
from goldpaper.contracts import dec, dec_str
from goldpaper.timeutil import (MarketCalendar, PKT, UTC, age_seconds, is_future, karachi_date, parse_utc,
                                world_last_close, world_market_open)
from goldpaper.types import ObsStatus, Observation, PriceQuote

LOCAL_SERIES = ("gold.pk.rwp.tt_bar.tola_24k", "gold.pk.rwp.rawa.tola_24k", "gold.pk.khi.sarafa_card.tola_24k",
                "gold.pk.khi.association.tola_24k")
WORLD_SERIES = ("gold.world.spot.usd_oz", "spot")
FX_SERIES = ("fx.usdpkr.open_market", "sell")

COUNTER_SERIES = ("gold.pk.rwp.tt_bar.tola_24k", "gold.pk.rwp.rawa.tola_24k")
"""Priced at the Rawalpindi/Islamabad counter: fresh only in counter hours (Q1)."""
ASSOCIATION_SERIES = ("gold.pk.khi.association.tola_24k", "gold.pk.khi.association.g10_24k")
"""A daily fixing: the latest announcement stays in force until the next one."""

FUTURE_TOLERANCE_SECONDS = 60
"""Kept for callers that import it; the check reads Rules.source_future_tolerance_seconds (the same 60 s)."""
"""A source time more than this far ahead of our clock is 'in the future' (suspect). Page times are minute-resolution
and servers' clocks differ by a few seconds; a whole minute ahead is a wrong time, not jitter."""

PRICE_TOOL_DAY = ("10:00", "22:00")
"""Your price tools run every 15 min Mon–Sat 10:00–22:00 PKT and hourly otherwise (PHASE1 Scheduler)."""


@dataclass(frozen=True, slots=True)
class CheckVerdict:
    """status, flags (the row's own flags plus any the checks added) and a plain-English reason when the row is
    suspect or stale. details: the numbers the checks used (parity, gap %, ...) as decimal strings, kept with the row
    for research (DESIGN §1.2: the parity gap is a feature, never a gate)."""
    status: ObsStatus
    flags: tuple[str, ...]
    reason: str | None
    details: Mapping[str, str] = field(default_factory=dict)


def parity_pkr_per_tola(world_usd_oz: Decimal, usd_pkr: Decimal, rules: Rules) -> Decimal:
    """world $/oz × open-market dollar × 0.375 (unrounded Decimal)."""
    return dec(world_usd_oz) * dec(usd_pkr) * rules.tola_in_oz


def _pct(new: Decimal, old: Decimal) -> Decimal:
    return (new / old - 1) * 100


def check_observation(obs: Observation, *, previous: Observation | None, world: Observation | None,
                      fx: Observation | None, prev_world: Observation | None, prev_fx: Observation | None,
                      second_source: Observation | None, held_since: Observation | None,
                      now: datetime, clock_skew_seconds: float | None, rules: Rules) -> CheckVerdict:
    """The status, flags and reason for one new row, given what is already stored:
    previous: the series' last usable value; world/fx: the latest stored world spot and open-market sell (for parity);
    prev_world/prev_fx: their values at `previous` (for parity's change); second_source: another source's reading of
    the same thing (gold-api vs your tool's world spot); held_since: an earlier reading of the same value ≥ 30 min ago
    (clears a change mismatch). Pure: no store access.

    Incoming flags set by the collector are kept (no_timezone, not_confirmed_today, late, market_closed, and the
    association reader's formula_break / chain_break / offset_rebased). Never 'stale': freshness is decided by the
    writer with the calendar (``freshness``), and by readers at their cutoff."""
    flags: list[str] = list(obs.flags)
    reasons: list[str] = []
    details: dict[str, str] = {}
    suspect = False

    def flag(f: str) -> None:
        if f not in flags:
            flags.append(f)

    value = dec(obs.value)
    if value <= 0:
        suspect = True
        reasons.append(f"The value {obs.value} is not a positive price.")

    # Times: a source time in the future is wrong; our own clock being off is flagged (the runner makes no new call).
    if obs.source_ts and is_future(obs.source_ts, now, rules.source_future_tolerance_seconds):
        flag("future_time")
        suspect = True
        reasons.append(f"The source time {obs.source_ts} is in the future.")
    if clock_skew_seconds is not None and abs(clock_skew_seconds) >= rules.clock_skew_alert_seconds:
        flag("clock_suspect")

    # Parity checks for local per-tola prices (DESIGN §1.2): gross errors only.
    if obs.name in LOCAL_SERIES and value > 0 and world is not None and fx is not None:
        parity = parity_pkr_per_tola(dec(world.value), dec(fx.value), rules)
        gap = _pct(value, parity)
        details.update(parity_pkr_per_tola=dec_str(parity), parity_gap_pct=dec_str(gap),
                       parity_world_obs=world.observation_id, parity_fx_obs=fx.observation_id)
        if abs(gap) > rules.parity_wide_pct:
            flag("wide_bound")
            suspect = True
            reasons.append(f"{dec_str(gap, 2)}% from parity (Rs {dec_str(parity, 0)}): more than "
                           f"{rules.parity_wide_pct}%, maybe a wrong unit such as a per-10 g price read as per tola.")
        elif (previous is not None and prev_world is not None and prev_fx is not None
              and dec(previous.value) > 0 and dec(previous.value) != value):
            prev_parity = parity_pkr_per_tola(dec(prev_world.value), dec(prev_fx.value), rules)
            d_local, d_parity = _pct(value, dec(previous.value)), _pct(parity, prev_parity)
            details.update(change_pct=dec_str(d_local), parity_change_pct=dec_str(d_parity))
            if abs(d_local - d_parity) > rules.parity_change_pct:
                held = (held_since is not None and dec(held_since.value) == value
                        and parse_utc(held_since.observed_at)
                        <= parse_utc(obs.observed_at) - timedelta(minutes=rules.change_hold_minutes))
                if held:
                    details["change_cleared_by"] = held_since.observation_id  # type: ignore[union-attr]
                else:
                    flag("change_mismatch")
                    suspect = True
                    reasons.append(f"Changed {dec_str(d_local, 2)}% while parity changed {dec_str(d_parity, 2)}%: "
                                   f"more than {rules.parity_change_pct}% apart. Cleared if it holds on two readings "
                                   f"{rules.change_hold_minutes} min apart.")

    # The association rate: the formula decides; a chain break only flags (Q3).
    if obs.name in ASSOCIATION_SERIES:
        quoted = obs.extra.get("quoted_usd_oz") if obs.extra else None
        if obs.name == ASSOCIATION_SERIES[0] and quoted is not None and not association_formula_ok(value, dec(quoted),
                                                                                                   rules):
            flag("formula_break")
        if "formula_break" in flags and "offset_rebased" not in flags:
            suspect = True
            reasons.append(f"The rate is not 100 × the quoted $/oz + Rs {rules.association_offset_pkr}.")

    if suspect:
        return CheckVerdict("suspect", tuple(flags), " ".join(reasons), details)

    # Verification: two sources agree.
    status: ObsStatus = "unverified"
    if second_source is not None and second_source.source_id != obs.source_id and dec(second_source.value) > 0:
        other = dec(second_source.value)
        if (obs.name, obs.side) == WORLD_SERIES:
            diff = abs(_pct(value, other))
            details["second_source_diff_pct"] = dec_str(diff)
            if diff <= rules.world_verify_pct:
                status = "verified"
            else:
                reasons.append(f"The two world sources differ by {dec_str(diff, 2)}%, more than "
                               f"{rules.world_verify_pct}%.")
        elif obs.name in ASSOCIATION_SERIES:
            if other == value and "offset_rebased" not in flags:
                status = "verified"
            elif other != value:
                reasons.append(f"Another outlet reports Rs {second_source.value}.")
        if status == "verified":
            details["verified_with"] = second_source.observation_id
    return CheckVerdict(status, tuple(flags), " ".join(reasons) or None, details)


# ------------------------------------------------------------------ freshness (read time and write time)

def price_tool_interval_seconds(at: datetime | str) -> int:
    """Your price tools' polling interval at a time: 15 min Mon–Sat 10:00–22:00 PKT, hourly otherwise."""
    k = parse_utc(at).astimezone(PKT)
    start, end = (int(x[:2]) * 60 + int(x[3:]) for x in PRICE_TOOL_DAY)
    minutes = k.hour * 60 + k.minute
    return 900 if k.weekday() <= 5 and start <= minutes < end else 3600


def _last_counter_close(at: datetime, calendar: MarketCalendar) -> datetime | None:
    """The most recent counter close at or before `at` (a session day's close), searching back two weeks."""
    d = parse_utc(at).astimezone(PKT).date()
    for _ in range(15):
        if calendar.is_session(d):
            close = calendar.counter_close_at(d)
            if close <= at:
                return close.astimezone(UTC)
        d -= timedelta(days=1)
    return None


def _last_session_before(day, calendar: MarketCalendar):
    d = day - timedelta(days=1)
    for _ in range(15):
        if calendar.is_session(d):
            return d
        d -= timedelta(days=1)
    return None


def freshness(quote: PriceQuote, *, at: datetime, calendar: MarketCalendar, rules: Rules
              ) -> Literal["fresh", "stale", "market_closed"]:
    """World spot: fresh ≤ 5 min while timeutil.world_market_open, else market_closed (its last close counts).
    TT-bar: fresh ≤ 35 min in counter hours, else market_closed. Others: fresh within their feed interval × 2.

    'market_closed' needs a reading from around the last close (within the series' freshness limit before it, or
    later); an older one is 'stale', since it is not the close. The association rate (a daily fixing) is fresh on its
    own Karachi date; on a day with no session the last session's rate is 'market_closed'; otherwise it is stale and
    the prices reader shows yesterday's rate flagged previous_day. Open-market dollar and the sarafa card follow your
    price tools' schedule (15 min by day, hourly otherwise)."""
    at = parse_utc(at)
    observed = parse_utc(quote.observed_at)
    age = age_seconds(quote.observed_at, at)
    if (quote.name, quote.side) == WORLD_SERIES or quote.name == WORLD_SERIES[0]:
        limit = rules.world_fresh_seconds
        if world_market_open(at):
            return "fresh" if age <= limit else "stale"
        return "market_closed" if observed >= world_last_close(at) - timedelta(seconds=limit) else "stale"
    if quote.name in COUNTER_SERIES:
        limit = rules.tt_fresh_seconds
        if calendar.in_counter_hours(at):
            return "fresh" if age <= limit else "stale"
        close = _last_counter_close(at, calendar)
        if close is None:
            return "stale"
        return "market_closed" if observed >= close - timedelta(seconds=limit) else "stale"
    if quote.name in ASSOCIATION_SERIES:
        day, qday = karachi_date(at), karachi_date(observed)
        if qday == day:
            return "fresh"
        if not calendar.is_session(day) and qday == _last_session_before(day, calendar):
            return "market_closed"
        return "stale"
    return "fresh" if age <= 2 * price_tool_interval_seconds(at) else "stale"


# ------------------------------------------------------------------ the association rate (research 08)

def association_formula_ok(rate_tola: Decimal, quoted_usd_oz: Decimal, rules: Rules) -> bool:
    """rate == 100 × quoted $/oz + Rs 22,536 exactly (research 08: held on 52 of 52 sessions)."""
    return dec(rate_tola) == 100 * dec(quoted_usd_oz) + rules.association_offset_pkr


def association_chain_ok(yesterday: Decimal, stated_change: Decimal, today: Decimal) -> bool:
    """yesterday + stated change == today. A break only flags (chain_break); it never rejects."""
    return dec(yesterday) + dec(stated_change) == dec(today)


# ------------------------------------------------------------------ our clock against internet time

def clock_offset_seconds(http_date_header: str, local_received_at: datetime) -> float:
    """Our clock minus internet time, from an HTTPS response's Date header (RFC 7231). ≥ 2 s in absolute value → alert
    and no new call (the runner reads the latest offset from the store).

    The Date header has whole seconds and is set before the response travels, so ±1 s is normal; that is why the
    alert threshold is 2 s. Raises ValueError for a header that is not an HTTP date."""
    try:
        server = parsedate_to_datetime(http_date_header)
    except (TypeError, ValueError, IndexError) as e:
        raise ValueError(f"not an HTTP date: {http_date_header!r}") from e
    if server is None:
        raise ValueError(f"not an HTTP date: {http_date_header!r}")
    if server.tzinfo is None:          # RFC 7231 dates are always GMT ('-0000' parses as naive)
        server = server.replace(tzinfo=UTC)
    return (parse_utc(local_received_at) - server).total_seconds()
