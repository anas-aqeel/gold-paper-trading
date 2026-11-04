"""The analysis tools and the long view, in Decimal over the stored daily closes (the last reading of each Karachi day,
as price_history shows them). Backfilled monthly averages count only before the first daily row; a window the stored
history cannot measure is refused with ValueError and a plain message, which the readers pass on."""

from __future__ import annotations

from bisect import bisect_right
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Mapping, NamedTuple, Sequence

from goldpaper import units
from goldpaper.contracts import dec
from goldpaper.data.checks import FX, TT_BAR, WORLD_SERIES
from goldpaper.data.collectors.prices import INTERBANK
from goldpaper.data.db import SqliteStoreReader
from goldpaper.knowledge import reports as rp
from goldpaper.knowledge.gate import observation_gate, readable
from goldpaper.timeutil import fmt_day, karachi_date
from goldpaper.types import Cutoff, Observation, RunState

SERIES = {"tt_bar_buy": (TT_BAR, "buy"), "tt_bar_sell": (TT_BAR, "sell"), "world": WORLD_SERIES,
          "interbank": (INTERBANK, "level"), "parity": None}
LABELS = {"tt_bar_buy": "TT-bar buy (what you get), Rs a tola", "tt_bar_sell": "TT-bar sell (what you pay before "
          "packing), Rs a tola", "world": "World gold, $ an ounce", "interbank": "SBP interbank dollar, Rs",
          "parity": "Parity (world gold × the interbank dollar, else the open-market mid, × 0.375), Rs a tola"}
MAX_GAP_DAYS = 5        # a weekend and a holiday; a longer gap breaks a daily stretch
MIN_WINDOWS = 20
MIN_CHANGES = 5
LONG_VIEW_DAYS = (30, 90, 365)


class Point(NamedTuple):
    day: date
    value: Decimal
    ids: tuple[str, ...]
    monthly: bool = False


def day_closes(store: SqliteStoreReader, cutoff: Cutoff, name: str, side: str, since: str | None = None,
               usable: bool = False) -> list[tuple[date, Observation]]:
    """The last reading of each Karachi day stored by the cutoff, oldest first; monthly averages only before the
    first daily row; usable: no suspect reading."""
    rows = [o for o in store.select(Observation, "observation", [
        ("name = ?", name), ("side = ?", side), ("mode = ?", "live"), ("stored_at <= ?", cutoff.as_of),
        ("observed_at <= ?", cutoff.as_of), ("observed_at >= ?", since),
        ("status != ?", "suspect" if usable else None)], "observed_at, stored_at, observation_id")
        if readable(observation_gate(o), cutoff.gate_run())]
    daily = next((o.observed_at for o in rows if o.extra.get("backfill") != "monthly"), None)
    rows = [o for o in rows if o.extra.get("backfill") != "monthly" or daily is None or o.observed_at < daily]
    return sorted({karachi_date(o.observed_at): o for o in rows}.items())   # the last one of a day wins


def points(store: SqliteStoreReader, cutoff: Cutoff, series: str) -> list[Point]:
    """A SERIES name's daily closes, suspect readings left out; parity uses the latest interbank close by that day
    (at most MAX_GAP_DAYS old), else that day's open-market mid."""
    if series != "parity":
        return [Point(d, dec(o.value), (o.observation_id,), o.extra.get("backfill") == "monthly")
                for d, o in day_closes(store, cutoff, *SERIES[series], usable=True)]
    bank = points(store, cutoff, "interbank")
    buy, sell = (dict(day_closes(store, cutoff, FX, s, usable=True)) for s in ("buy", "sell"))
    mid = {d: Point(d, units.fx_mid(buy[d].value, sell[d].value), (buy[d].observation_id, sell[d].observation_id))
           for d in buy.keys() & sell.keys()}
    out, days = [], [p.day for p in bank]
    for w in points(store, cutoff, "world"):
        i = bisect_right(days, w.day)
        if fx := bank[i - 1] if i and (w.day - bank[i - 1].day).days <= MAX_GAP_DAYS else mid.get(w.day):
            out.append(Point(w.day, units.parity(w.value, fx.value), w.ids + fx.ids, w.monthly))
    return out


def _share(n: int, total: int) -> str:
    return str((Decimal(n) / total).quantize(Decimal("0.01"), ROUND_HALF_EVEN))


def _num(x: Decimal, places: int = 0) -> str:
    return str(x.quantize(Decimal(1).scaleb(-places), ROUND_HALF_EVEN))


def move_odds(pts: Sequence[Point], days: int, move_pct: Any) -> dict:
    """Base rates over every window of `days` in the latest stretch with no gap over max(5, days / 2) days, each from
    a point to the point nearest `days` later (never itself): the share that rose by at least |move_pct|% (up), fell
    by at least |move_pct|% (down) or neither (flat: unchanged too); `share` is the one move_pct's sign asks for."""
    band, gap = abs(dec(move_pct)) / 100, max(MAX_GAP_DAYS, days // 2)
    i = len(pts) - 1
    while i > 0 and (pts[i].day - pts[i - 1].day).days <= gap:
        i -= 1
    run, moves, j = pts[i:], [], 0
    for n, p in enumerate(run):
        if (end := p.day + timedelta(days=days)) > run[-1].day:
            break
        while j + 1 < len(run) and run[j + 1].day <= end:
            j += 1
        k = j + 1 if j == n or (j + 1 < len(run) and run[j + 1].day - end < end - run[j].day) else j
        moves.append(run[k].value / p.value - 1)
    if len(moves) < MIN_WINDOWS:
        kind = "monthly" if run and run[0].monthly else "daily"
        raise ValueError(f"Only {len(moves)} windows of {days} days fit the stored {kind} history"
                         + (f" ({run[0].day} to {run[-1].day})" if run else "") + f"; a base rate needs at least "
                         f"{MIN_WINDOWS}. Days and weeks base rates wait until our daily history is long enough.")
    up, down = sum(m > 0 and m >= band for m in moves), sum(m < 0 and m <= -band for m in moves)
    monthly = max((p.day for p in run if p.monthly), default=None)
    return {"days": days, "move_pct": str(dec(move_pct)), "windows": len(moves),
            "independent_windows": (run[-1].day - run[0].day).days // days, "from": run[0].day.isoformat(),
            "to": run[-1].day.isoformat(), "monthly_averages_until": monthly and monthly.isoformat(),
            "share": _share(down if dec(move_pct) < 0 else up, len(moves)), "up": _share(up, len(moves)),
            "flat": _share(len(moves) - up - down, len(moves)), "down": _share(down, len(moves))}


def daily_range(pts: Sequence[Point], days: int, today: date) -> dict:
    """The average size of a day's move (one stored day's close to the next, gaps up to 5 days) over the last `days`."""
    recent = [p for p in pts if p.day > today - timedelta(days=days)]
    pairs = [(a, b) for a, b in zip(recent, recent[1:]) if (b.day - a.day).days <= MAX_GAP_DAYS]
    if len(pairs) < MIN_CHANGES:
        raise ValueError(f"Only {len(pairs)} day-to-day changes in the last {days} days of stored daily history; the "
                         f"average daily range needs at least {MIN_CHANGES}.")
    moves, n = [abs(b.value - a.value) for a, b in pairs], Decimal(len(pairs))
    return {"days": days, "changes": len(pairs), "from": pairs[0][0].day.isoformat(),
            "to": pairs[-1][1].day.isoformat(), "average": _num(sum(moves) / n, 2),
            "average_pct": _num(sum(abs(b.value / a.value - 1) for a, b in pairs) * 100 / n, 2),
            "largest": _num(max(moves), 2)}


def after_costs(tolas: int, scenarios: Sequence[Mapping[str, Any]], *, tt_sell: Any, tt_buy: Any,
                packing: Decimal) -> dict:
    """Each scenario's price is the TT-bar buy (what you would get) at its horizon. bought: n tolas bought now at the
    TT-bar sell plus packing and sold then; held: n tolas kept instead of sold now at the TT-bar buy."""
    rows = [(dec(s["price"]), dec(s["chance"])) for s in scenarios]
    if any(p <= 0 or not 0 <= c <= 1 for p, c in rows) or sum(c for _, c in rows) != 1:
        raise ValueError(f"Each price must be positive and the chances between 0 and 1, adding up to 1; they add up "
                         f"to {sum(c for _, c in rows)}.")
    cost, buy = dec(tt_sell) + packing, dec(tt_buy)

    def outcome(base: Decimal) -> tuple[list[Decimal], dict]:
        pnl = [tolas * (p - base) for p, _ in rows]
        return pnl, {"expected_pkr": _num(sum(c * x for (_, c), x in zip(rows, pnl))), "worst_pkr": _num(min(pnl))}
    bought, if_bought = outcome(cost)
    held, if_held = outcome(buy)
    return {"tolas": tolas, "tt_bar_sell": _num(dec(tt_sell)), "tt_bar_buy": _num(buy),
            "packing_per_tola": _num(packing), "round_trip_per_tola": _num(cost - buy),
            "break_even_tt_bar_buy": _num(cost),
            "scenarios": [{"price": str(p), "chance": str(c), "bought_pkr": _num(b), "held_pkr": _num(h)}
                          for (p, c), b, h in zip(rows, bought, held)],
            "if_bought_now": if_bought, "if_held": if_held}


def long_view(store: SqliteStoreReader, state: RunState) -> list[str]:
    """The brief's long-view facts: TT-bar buy and parity highs and lows over 30, 90 and 365 days with dates, how far
    below the high each is now, and the TT-bar buy's premium over parity today. The ids behind them join read_ids."""
    today, lines, last = karachi_date(state.cutoff.as_of), [], {}

    def rs(x: Decimal) -> str:
        return rp.fmt_rs(x.quantize(Decimal(1), ROUND_HALF_EVEN))
    for series in ("tt_bar_buy", "parity"):
        pts = points(store, state.cutoff, series)
        if not pts:
            lines.append(f"{LABELS[series]}: nothing stored yet.")
            continue
        now, parts, shown = pts[-1], [], [pts[-1]]
        for days in LONG_VIEW_DAYS:
            seen = [p for p in pts if p.day > today - timedelta(days=days)] or [now]
            hi, lo = max(seen, key=lambda p: p.value), min(seen, key=lambda p: p.value)
            parts.append(f"{days} days high {rs(hi.value)} ({fmt_day(hi.day)}), low {rs(lo.value)} ({fmt_day(lo.day)})")
            shown += [hi, lo]
        monthly, ids = max((p.day for p in pts if p.monthly), default=None), list(dict.fromkeys(
            i for p in shown for i in p.ids))
        lines.append(f"{LABELS[series]}: now {rs(now.value)} ({fmt_day(now.day)}); " + "; ".join(parts)
                     + f"; now {rs(hi.value - now.value)} ({_num((hi.value - now.value) / hi.value * 100, 1)}%) below "
                     f"the {LONG_VIEW_DAYS[-1]}-day high. Stored from {fmt_day(pts[0].day)}"
                     + (f", monthly averages until {fmt_day(monthly)}" if monthly else "")
                     + f". Ids: {', '.join(ids)}.")
        state.read_ids.extend(ids)
        last[series] = now
    tt, par = last.get("tt_bar_buy"), last.get("parity")
    if tt and par and tt.day == par.day:
        lines.append(f"TT-bar buy premium over parity on {fmt_day(tt.day)}: {rs(tt.value - par.value)} "
                     f"({_num((tt.value - par.value) / par.value * 100, 2)}%).")
    return lines
