"""price_range: the odds of a further fall against a recovery, from the past days most like today. Today's situation
from parity's daily closes (world gold × the dollar × 0.375, back to 2013): the drawdown from the 365-day high, the
close against its 200- and 50-day averages, the 20-day change and the 20-day average daily range. The K nearest past
days by those five, each scaled by its spread over the history to the day (a normalised distance), at least the
horizon apart so no two forward windows overlap, and only days whose window ended by the cutoff: what followed them,
applied to today's TT-bar buy (parity's moves, not the TT-bar's premium). Fewer than MIN_ANALOGS: refused, never
guessed. A day's situation uses that close and earlier ones only. Code only; tests/contract/reference.py holds its
twin (rule 10)."""

from __future__ import annotations

from bisect import bisect_right
from datetime import date, timedelta
from decimal import Decimal
from typing import Sequence

from goldpaper.knowledge.analysis import Point, _num, _share

FEATURES = ("drawdown_365d_pct", "vs_200d_pct", "vs_50d_pct", "change_20d_pct", "range_20d_pct")
K, MIN_ANALOGS, MIN_OUTCOMES = 40, 20, 10
HORIZONS = (7, 28, 91)
METHOD = (f"The {K} past days nearest today's situation (the five features, each in units of its spread over the "
          "history), at least the horizon apart so their windows never overlap, each window ended by the cutoff; "
          f"fewer than {MIN_ANALOGS}: refused. Their moves are applied to today's TT-bar buy; up, flat and down on the "
          "flat band views are scored on. Daily closes only: a touch within a day is missed. P10, P50 and P90: 1 in "
          "10 ended below, half below, 9 in 10 below. A buy level is a TT-bar sell, bought at it plus packing and "
          "sold at the TT-bar buy the horizon after the touch; a sell level is a TT-bar buy, sold at it against "
          "holding on that long. Unconditional: every past window, for comparison.")


def situation(days: Sequence[date], values: Sequence[Decimal]) -> list[tuple[Decimal, ...] | None]:
    """Each day's five features in percent, from that close and earlier ones; None before 200 closes and a year."""
    pre, rng, out, lo = [Decimal(0)], [Decimal(0), Decimal(0)], [], 0
    for i, v in enumerate(values):
        pre.append(pre[-1] + v)
        if i:
            rng.append(rng[-1] + abs(v / values[i - 1] - 1))
        while days[lo] <= days[i] - timedelta(days=365):
            lo += 1
        if i < 199 or days[0] > days[i] - timedelta(days=365):
            out.append(None)
            continue
        out.append(tuple(x * 100 for x in (v / max(values[lo:i + 1]) - 1, v * 200 / (pre[-1] - pre[-201]) - 1,
                                           v * 50 / (pre[-1] - pre[-51]) - 1, v / values[i - 20] - 1,
                                           (rng[i + 1] - rng[i - 19]) / 20)))
    return out


def ranked(feats: Sequence[tuple[Decimal, ...] | None], t: int) -> list[int]:
    """The days before t with a situation, nearest to day t's first (ties: the earlier day): squared distance, each
    feature over its variance across the situations to day t."""
    seen, now = [f for f in feats[:t + 1] if f is not None], feats[t]
    mean = [sum(f[k] for f in seen) / len(seen) for k in range(len(FEATURES))]
    var = [sum((f[k] - mean[k]) ** 2 for f in seen) / len(seen) for k in range(len(FEATURES))]
    dist = {i: sum((f[k] - now[k]) ** 2 / var[k] for k in range(len(FEATURES)) if var[k] > 0)
            for i, f in enumerate(feats[:t]) if f is not None}
    return sorted(dist, key=lambda i: (dist[i], i))


def end(days: Sequence[date], i: int, horizon: int) -> int:
    """The last close by `horizon` days after day i."""
    return bisect_right(days, days[i] + timedelta(days=horizon)) - 1


def pick(order: Sequence[int], days: Sequence[date], t: int, horizon: int, k: int = K) -> list[int]:
    """The first k of `order` whose window ended by day t, each at least `horizon` days from those taken."""
    out: list[int] = []
    for i in order:
        if days[i] + timedelta(days=horizon) <= days[t] and all(abs((days[i] - days[j]).days) >= horizon
                                                               for j in out):
            out.append(i)
            if len(out) == k:
                break
    return out


def split(moves: Sequence[Decimal], now: Decimal, band: Decimal) -> dict[str, str]:
    """Up, flat and down shares of moves applied to `now`, on the flat band (scoreboard.dir3); flat the rest of 1."""
    up, down = (_share(sum(now * m * sign > band for m in moves), len(moves)) for sign in (1, -1))
    return {"up": up, "flat": str(1 - Decimal(up) - Decimal(down)), "down": down}


def quantile(xs: Sequence[Decimal], q: Decimal) -> Decimal:
    """Linear between the sorted values at q × (n - 1)."""
    s, pos = sorted(xs), q * (len(xs) - 1)
    lo = int(pos)
    return s[lo] + (s[min(lo + 1, len(s) - 1)] - s[lo]) * (pos - lo)


def spread(xs: Sequence[Decimal]) -> dict[str, str]:
    """P10, P50, P90 and the mean, rupees."""
    return {"p10": _num(quantile(xs, Decimal("0.1"))), "p50": _num(quantile(xs, Decimal("0.5"))),
            "p90": _num(quantile(xs, Decimal("0.9"))), "expected": _num(sum(xs) / len(xs))}


def touch(days: Sequence[date], values: Sequence[Decimal], i: int, horizon: int, ratio: Decimal) -> int | None:
    """The first close within `horizon` days after day i at or past `ratio` times day i's (below it for a ratio under
    1, above it otherwise)."""
    for j in range(i + 1, end(days, i, horizon) + 1):
        if (values[j] <= values[i] * ratio) if ratio < 1 else (values[j] >= values[i] * ratio):
            return j
    return None


def level_odds(days: Sequence[date], values: Sequence[Decimal], picked: Sequence[int], t: int, horizon: int, *,
               now: Decimal, level: Decimal, action: str, spread_now: Decimal, packing: Decimal) -> dict:
    """The share of analogs whose TT-bar buy reached the level (a BUY level, a TT-bar sell, less today's spread) within
    the horizon; of those whose next `horizon` days ended by day t, rupees a tola: bought at the level plus packing
    and sold at the TT-bar buy then (BUY), or sold at the level against holding on (SELL)."""
    target, out = level - spread_now if action == "BUY" else level, []
    hits = [(i, j) for i in picked if (j := touch(days, values, i, horizon, target / now)) is not None]
    for i, j in hits:
        if days[j] + timedelta(days=horizon) <= days[t]:
            then = now * values[end(days, j, horizon)] / values[i]
            out.append(then - level - packing if action == "BUY" else level - then)
    row = {"reached": _share(len(hits), len(picked)), "outcomes": len(out)}
    if len(out) < MIN_OUTCOMES:
        return row | {"refused": f"Only {len(out)} analogs reached it with {horizon} days after; at least "
                                 f"{MIN_OUTCOMES} are needed for its outcomes."}
    return row | {"pkr_per_tola": spread(out), "chance_gain": _share(sum(x > 0 for x in out), len(out))}


def price_range(pts: Sequence[Point], *, now: Decimal, band: Decimal, packing: Decimal, spread_now: Decimal,
                level: Decimal | None = None, action: str | None = None) -> dict:
    """The answer at the last close of `pts` (parity's daily closes, monthly averages left out)."""
    days, values = [p.day for p in pts], [p.value for p in pts]
    feats, t = situation(days, values), len(pts) - 1
    if t < 0 or feats[t] is None:
        raise ValueError(f"Today's situation needs 200 daily closes of parity over a year; {len(pts)} are stored.")
    order, rows = ranked(feats, t), []
    for h in HORIZONS:
        picked = pick(order, days, t, h)
        if len(picked) < MIN_ANALOGS:
            rows.append({"days": h, "refused": f"Only {len(picked)} analogs at least {h} days apart; at least "
                                               f"{MIN_ANALOGS} are needed. Too few analogs: no odds."})
            continue
        moves = [values[end(days, i, h)] / values[i] - 1 for i in picked]
        every = [values[end(days, i, h)] / values[i] - 1 for i in range(t) if days[i] + timedelta(days=h) <= days[t]]
        row = {"days": h, "analogs": len(picked), "from": min(days[i] for i in picked).isoformat(),
               "to": max(days[i] for i in picked).isoformat(), "chances": split(moves, now, band),
               "unconditional": split(every, now, band) | {"windows": len(every)},
               "tt_bar_buy": {k: v for k, v in spread([now * (1 + m) for m in moves]).items() if k != "expected"},
               "hold_vs_sell_now": spread([now * m for m in moves]) | {
                   "chance_better": _share(sum(m > 0 for m in moves), len(moves))}}
        if level is not None:
            row["level"] = level_odds(days, values, picked, t, h, now=now, level=level, action=action or "BUY",
                                      spread_now=spread_now, packing=packing)
        rows.append(row)
    return {"basis": f"parity's daily closes, {days[0]} to {days[t]}, their moves applied to today's TT-bar buy",
            "tt_bar_buy_now": _num(now), "flat_band": _num(band),
            "today": {k: _num(x, 2) for k, x in zip(FEATURES, feats[t])}, "horizons": rows, "method": METHOD}
