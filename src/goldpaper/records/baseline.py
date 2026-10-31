"""The no-skill baseline attached to each call, fixed before the first call (method p1.random_walk_barrier.v1 +
avoid_share.v1); 'not yet available' until 20 trading days are stored (PHASE1 Write tools). Owner: 'knowledge'.

- Daily closes: one TT-bar value per session, the last non-suspect reading in counter hours, readable at the cutoff.
- Volatility: driftless, sigma² = Σ r² / Σ k over consecutive closes (r the log change, k the sessions between them).
- BUY: P(target before stop within H = 12 sessions) for a driftless Brownian motion in log price starting at the
  latest TT-bar buy, absorbed at ln(stop) and ln(target); with w = ln(target/stop) and x = ln(start/stop),
      P = x/w − Σ_{n≥1} 2(−1)^{n+1}/(nπ) · sin(nπx/w) · exp(−n²π²σ²H / (2w²)),
  summed until a term's factor drops below 1e-15 (at most 10,000 terms).
- AVOID: the share of stored sessions d whose round trip (TT-bar sell at d, TT-bar buy 12 sessions later, packing)
  netted ≤ 0. Probabilities are rounded to 4 decimals.
"""

from __future__ import annotations

import math
from decimal import Decimal

from goldpaper.config import Rules
from goldpaper.data.checks import TT_BAR as TT_SERIES
from goldpaper.data.db import SqliteStoreReader
from goldpaper.knowledge.gate import observation_gate, readable
from goldpaper.timeutil import MarketCalendar, karachi_date
from goldpaper.types import Cutoff, Observation

BASELINE_METHOD = "p1.random_walk_barrier.v1+avoid_share.v1"
MAX_TERMS = 10_000


def _readable_rows(store: SqliteStoreReader, cutoff: Cutoff, side: str) -> list[Observation]:
    rows = store.observations(TT_SERIES, side, observed_to=cutoff.as_of, stored_by=cutoff.as_of, mode="live")
    return [o for o in rows if readable(observation_gate(o), cutoff.gate_run())]


def daily_closes(store: SqliteStoreReader, cutoff: Cutoff, calendar: MarketCalendar,
                 side: str) -> list[tuple[str, Decimal]]:
    """[(YYYY-MM-DD, close)] oldest first; suspect rows are left out."""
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
    """sqrt(Σ r² / Σ k); 0.0 with fewer than 2 closes."""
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
    """P(target before stop within `horizon` sessions), unrounded (the series in the module doc)."""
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
    """None below rules.baseline_min_sessions sessions; the walk starts at the latest TT-bar buy (entry if none)."""
    closes = daily_closes(store, cutoff, calendar, "buy")
    if len(closes) < rules.baseline_min_sessions:
        return None
    rows = _readable_rows(store, cutoff, "buy")
    start = Decimal(max(rows, key=lambda o: (o.observed_at, o.stored_at or "", o.observation_id)).value) \
        if rows else Decimal(entry)
    sigma = session_sigma(closes, calendar)
    return round(barrier_probability(start, Decimal(target), Decimal(stop), sigma, rules.call_horizon_sessions), 4)


def avoid_baseline(*, store: SqliteStoreReader, cutoff: Cutoff, calendar: MarketCalendar, rules: Rules) -> float | None:
    """None below rules.baseline_min_sessions sessions or before the first round trip is complete."""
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
