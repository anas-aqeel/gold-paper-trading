"""The no-skill baseline attached to each call. Owner: builder 'knowledge'.

PHASE1 Write tools: "The baseline is fixed before the first call: for a BUY, the random-walk chance of hitting the
target before the stop, from stored TT-bar volatility; for an AVOID, the share of stored 12-trading-day round trips
that netted ≤ 0. It shows 'not yet available' until 20 trading days are stored." DESIGN §4 (BUY and AVOID baselines).
Both read only TT-bar rows readable at the cutoff (the time gate); the method is fixed here and versioned
(BASELINE_METHOD) so it can't be picked after the fact.

The method, fixed (p1.random_walk_barrier.v1):
- daily closes: one TT-bar value per session, the last non-suspect reading in counter hours, readable at the cutoff;
- volatility: driftless, sigma² = Σ r² / Σ k over consecutive stored closes (r the log change, k the sessions between
  them, so a missing session doesn't shrink the estimate);
- BUY: the walk is on the TT-bar buy (the series the exits are judged on), starting at the latest TT-bar buy readable
  at the cutoff. P(target before stop within H = 12 sessions) for a driftless Brownian motion in log price, absorbed at
  ln(stop) and ln(target): with w = ln(target/stop) and x = ln(start/stop),
      P = x/w − Σ_{n≥1} 2(−1)^{n+1}/(nπ) · sin(nπx/w) · exp(−n²π²σ²H / (2w²)),
  summed until a term's exponential factor drops below 1e-15 (at most 10,000 terms); the infinite-horizon limit is the
  gambler's-ruin share x/w. Continuous monitoring: the real checks run after each reading, so this is a slight upper
  bound;
- AVOID (avoid_share.v1): for every stored session d with a TT-bar sell close and a TT-bar buy close on the 12th session
  after d (calendar in force), net = bar_tola × (buy − sell) − packing; the share with net ≤ 0.
Probabilities are rounded to 4 decimals.
"""

from __future__ import annotations

import math
from decimal import Decimal

from goldpaper.config import Rules
from goldpaper.data.db import SqliteStoreReader
from goldpaper.knowledge.gate import observation_gate, readable
from goldpaper.timeutil import MarketCalendar, karachi_date
from goldpaper.types import Cutoff, Observation

BASELINE_METHOD = "p1.random_walk_barrier.v1+avoid_share.v1"
TT_SERIES = "gold.pk.rwp.tt_bar.tola_24k"
MAX_TERMS = 10_000


def _readable_rows(store: SqliteStoreReader, cutoff: Cutoff, side: str) -> list[Observation]:
    """TT-bar rows of one side observed by the cutoff that pass the time gate (a backfill study may read rows stored
    later whose available_at is by the cutoff, so stored_by is left open for it and the gate decides)."""
    run = cutoff.gate_run()
    rows = store.observations(TT_SERIES, side, observed_to=cutoff.as_of,
                              stored_by=None if cutoff.mode == "backfill" else cutoff.as_of, mode="live")
    return [o for o in rows if readable(observation_gate(o), run)]


def daily_closes(store: SqliteStoreReader, cutoff: Cutoff, calendar: MarketCalendar, side: str) -> list[tuple[str, Decimal]]:
    """One TT-bar value per session (the last reading in counter hours), sessions up to the cutoff, readable at it.
    Suspect rows are left out (they are flagged wrong numbers). Oldest first, as (YYYY-MM-DD, value)."""
    last: dict[str, Observation] = {}
    for o in _readable_rows(store, cutoff, side):
        if o.status == "suspect" or not calendar.in_counter_hours(o.observed_at):
            continue
        day = karachi_date(o.observed_at).isoformat()
        cur = last.get(day)
        if cur is None or (o.observed_at, o.stored_at or "", o.observation_id) > \
                (cur.observed_at, cur.stored_at or "", cur.observation_id):
            last[day] = o
    return [(d, Decimal(last[d].value)) for d in sorted(last)]


def session_sigma(closes: list[tuple[str, Decimal]], calendar: MarketCalendar) -> float:
    """The driftless per-session volatility of log price: sqrt(Σ r² / Σ k) (see module doc). 0.0 with < 2 closes."""
    num, den = 0.0, 0
    for (d0, v0), (d1, v1) in zip(closes, closes[1:]):
        k = calendar.sessions_between(d0, d1)
        if k <= 0 or v0 <= 0 or v1 <= 0:
            continue
        r = math.log(float(v1) / float(v0))
        num += r * r
        den += k
    return math.sqrt(num / den) if den else 0.0


def barrier_probability(start: Decimal, target: Decimal, stop: Decimal, sigma: float, horizon: int) -> float:
    """P(the target is hit before the stop within `horizon` sessions) for a driftless random walk in log price with
    per-session volatility sigma (the series in the module doc). Unrounded."""
    if start >= target:
        return 1.0
    if start <= stop:
        return 0.0
    w = math.log(float(target) / float(stop))
    x = math.log(float(start) / float(stop))
    p = x / w
    if sigma <= 0 or horizon <= 0:
        return 0.0
    for n in range(1, MAX_TERMS + 1):
        decay = math.exp(-(n * math.pi) ** 2 * sigma * sigma * horizon / (2 * w * w))
        if decay < 1e-15:
            break
        p -= 2 * (-1) ** (n + 1) / (n * math.pi) * math.sin(n * math.pi * x / w) * decay
    return min(1.0, max(0.0, p))


def buy_baseline(entry: Decimal, target: Decimal, stop: Decimal, *, store: SqliteStoreReader, cutoff: Cutoff,
                 calendar: MarketCalendar, rules: Rules) -> float | None:
    """P(target before stop within rules.call_horizon_sessions) for a driftless random walk in log price with the
    stored per-session volatility (closed form for the two-barrier problem, truncated at the horizon by a fixed
    numerical method). None when fewer than rules.baseline_min_sessions sessions are stored. The walk starts at the
    latest TT-bar buy readable at the cutoff (the exit series); `entry` (the TT-bar sell) is used only when no buy
    reading exists."""
    closes = daily_closes(store, cutoff, calendar, "buy")
    if len(closes) < rules.baseline_min_sessions:
        return None
    rows = _readable_rows(store, cutoff, "buy")
    start = Decimal(max(rows, key=lambda o: (o.observed_at, o.stored_at or "", o.observation_id)).value) \
        if rows else Decimal(entry)
    sigma = session_sigma(closes, calendar)
    return round(barrier_probability(start, Decimal(target), Decimal(stop), sigma, rules.call_horizon_sessions), 4)


def avoid_baseline(*, store: SqliteStoreReader, cutoff: Cutoff, calendar: MarketCalendar, rules: Rules) -> float | None:
    """The share of stored 12-session round trips (buy at TT-bar sell + packing, sell at TT-bar buy 12 sessions later)
    that netted ≤ 0. None when fewer than rules.baseline_min_sessions sessions are stored, or no round trip is
    complete yet."""
    sells = dict(daily_closes(store, cutoff, calendar, "sell"))
    buys = dict(daily_closes(store, cutoff, calendar, "buy"))
    if min(len(sells), len(buys)) < rules.baseline_min_sessions:
        return None
    trips = losses = 0
    for day, sell in sells.items():
        exit_day = calendar.nth_session_after(day, rules.call_horizon_sessions).isoformat()
        if exit_day not in buys:
            continue
        net = rules.bar_tola * (buys[exit_day] - sell) - rules.packing_per_bar_pkr
        trips += 1
        losses += net <= 0
    return round(losses / trips, 4) if trips else None
