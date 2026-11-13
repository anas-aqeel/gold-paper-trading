"""Three price rules, as context for the predictor and the critic (strategy_signals) and as benchmarks on the
scoreboard, over parity's daily closes (world gold × the interbank dollar × 0.375: parity, not the TT-bar, whose own
history is short): S1 holds while the 50-day average is above the 200-day; S4 holds from a 126-day move above 0.5 of
its own volatility until it turns negative; DJ holds in December and January, a hypothesis tracked only. A rule's
state on a day uses that day's close and earlier ones only. Base rates count non-overlapping windows. Rules are
evidence of basis 'price': they time entries and check levels, never set a level or carry direction alone."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from itertools import accumulate
from typing import Sequence

from goldpaper.knowledge.analysis import Point, _num

RULES = {"S1": "the 50-day average above the 200-day", "S4": "the 126-day move in units of its own volatility (in "
         "above 0.5, out below 0)", "DJ": "December and January (a hypothesis, tracking only)"}
FAST, SLOW, L, Z_IN = 50, 200, 126, Decimal("0.5")
HORIZONS = (7, 28, 91)


def states(pts: Sequence[Point]) -> dict[str, list[bool | None]]:
    """Each rule's state at each close; None while its history is too short."""
    v, n = [p.value for p in pts], len(pts)
    pre = [Decimal(0), *accumulate(v)]
    s1 = [None if i < SLOW - 1 else (pre[i + 1] - pre[i + 1 - FAST]) / FAST > (pre[i + 1] - pre[i + 1 - SLOW]) / SLOW
          for i in range(n)]
    r = [Decimal(0)] + [(v[i] / v[i - 1]).ln() for i in range(1, n)]
    rs, rq = [Decimal(0), *accumulate(r)], [Decimal(0), *accumulate(x * x for x in r)]
    s4, held = [], False
    for i in range(n):
        if i <= L:
            s4.append(None)
            continue
        s, q = rs[i + 1] - rs[i + 1 - L], rq[i + 1] - rq[i + 1 - L]
        sd = max((q - s * s / L) / (L - 1), Decimal(0)).sqrt()      # rounding can dip a zero spread below 0
        z = s / (sd * Decimal(L).sqrt()) if sd else Decimal(0)
        held = z > Z_IN if not held else z >= 0
        s4.append(held)
    return {"S1": s1, "S4": s4, "DJ": [p.day.month in (12, 1) for p in pts]}


def flips(rule: str, pts: Sequence[Point], held: bool) -> str:
    """What the next close must do to flip the rule, in plain words."""
    v, rs = [p.value for p in pts], lambda x: f"Rs {x.quantize(Decimal(1)):,}"
    if rule == "S1":    # next close p: (sum50 - v[-50] + p) / 50 against (sum200 - v[-200] + p) / 200
        p = (50 * (sum(v[-SLOW:]) - v[-SLOW]) - 200 * (sum(v[-FAST:]) - v[-FAST])) / 150
        if p <= 0:
            return "no next close can turn it OUT" if held else "IN on any next close"
        return f"{'OUT on a close below' if held else 'IN on a close above'} {rs(p)}"
    if rule == "S4":    # OUT exactly below the close L days back; IN at about that × e^(0.5 × σ × √L), σ as now
        r = [(b / a).ln() for a, b in zip(v[-L - 1:], v[-L:])]
        mu = sum(r) / L
        sd = (sum((x - mu) ** 2 for x in r) / (L - 1)).sqrt()
        return f"OUT on a close below {rs(v[-L])}" if held else \
            f"IN on a close above about {rs(v[-L] * (Z_IN * sd * Decimal(L).sqrt()).exp())}"
    return "OUT on 1 Feb" if held else "IN on 1 Dec"


def base_rates(pts: Sequence[Point], held: Sequence[bool | None], cost: Decimal) -> list[dict]:
    """For each horizon: in what share of non-overlapping windows that start IN (and that start OUT) the close
    `days` later beats `cost` (the round trip, a fraction), and how many windows there are."""
    out = []
    for days in HORIZONS:
        free, n, hits, j = {True: date.min, False: date.min}, {True: 0, False: 0}, {True: 0, False: 0}, 0
        for i, p in enumerate(pts):
            if held[i] is None or p.day < free[held[i]]:
                continue
            while j < len(pts) and pts[j].day < p.day + timedelta(days=days):
                j += 1
            if j == len(pts):
                break
            s = held[i]
            n[s], hits[s], free[s] = n[s] + 1, hits[s] + (pts[j].value / p.value - 1 > cost), pts[j].day
        out.append({"days": days} | {k: {"share": _num(Decimal(hits[s]) / n[s], 2) if n[s] else None,
                                         "windows": n[s]} for k, s in (("in", True), ("out", False))})
    return out


def signals(pts: Sequence[Point], cost: Decimal) -> list[dict]:
    """Each rule at the last close: IN or OUT (None while too short), what flips it, its base rates."""
    out = []
    for rule, held in states(pts).items():
        now = held[-1] if held else None
        out.append({"rule": rule, "what": RULES[rule], "state": None if now is None else "IN" if now else "OUT",
                    "flips": flips(rule, pts, now) if now is not None else
                    f"needs {SLOW if rule == 'S1' else L + 2} daily closes; {len(pts)} are stored",
                    "base_rates": base_rates(pts, held, cost)})
    return out

