"""The analysis tools, the long view and the technicals Report, in Decimal over the stored daily closes (the last
reading of each Karachi day, as price_history shows them). Backfilled monthly averages count only before the first daily
row; a window the stored history cannot measure is refused with ValueError and a plain message, which the readers pass
on."""

from __future__ import annotations

from bisect import bisect_right
from datetime import date, timedelta
from decimal import ROUND_FLOOR, ROUND_HALF_EVEN, Decimal
from statistics import median
from typing import Any, Callable, Mapping, NamedTuple, Sequence

from goldpaper import units
from goldpaper.contracts import Registries, dec, problem
from goldpaper.data.checks import FX, TT_BAR, WORLD_SERIES
from goldpaper.data.collectors.prices import INTERBANK
from goldpaper.data.db import SqliteStoreReader
from goldpaper.knowledge import reports as rp
from goldpaper.knowledge.gate import observation_gate, readable
from goldpaper.timeutil import Clock, fmt_day, karachi_date, parse_utc, to_utc_str
from goldpaper.types import Cutoff, Observation, PendingRecord, RunState

SERIES = {"tt_bar_buy": (TT_BAR, "buy"), "tt_bar_sell": (TT_BAR, "sell"), "world": WORLD_SERIES,
          "interbank": (INTERBANK, "level"), "parity": None}
LABELS = {"tt_bar_buy": "TT-bar buy (what you get), Rs a tola", "tt_bar_sell": "TT-bar sell (what you pay before "
          "packing), Rs a tola", "world": "World gold, $ an ounce", "interbank": "SBP interbank dollar, Rs",
          "parity": "Parity (world gold × the open-market dollar mid, else the interbank dollar, × 0.375), Rs a tola"}
MAX_GAP_DAYS = 6        # a weekend and three holidays (24-26 Dec 2025); a longer gap breaks a daily stretch
FX_CARRY_DAYS = 16      # the Bundesbank's twice-monthly rupee rate, carried forward (never interpolated)
MIN_WINDOWS = 20
MIN_CHANGES = 5
LONG_VIEW_DAYS = (30, 90, 365)
WEEK_DAYS = 7           # the premium's recent range: this week's reads (before the fall, it was near 0)
UNITS = {"tt_bar_buy": "PKR/tola", "tt_bar_sell": "PKR/tola", "world": "USD/oz", "interbank": "PKR/USD",
         "parity": "PKR/tola"}
AVERAGE_DAYS, RSI_DAYS, RANGE_DAYS, SWING_DAYS, SWING_SIDE = (20, 50, 200), 14, 30, 91, 2
Z95 = Decimal("1.96")
BRACKET_NOTE = ("Daily closes only: a touch within a day is missed. Every stored day starts a window, so the 95% "
                "ranges count the stretch's days / horizon days as the sample, as move_odds' independent windows. "
                "Windows start at the TT-bar buy the entry implies: the entry less today's round trip (TT-bar sell − "
                "buy + packing) for a buy, the TT-bar buy now for a holding; the target's and the stop's distances "
                "are from it. Rupees a tola after costs from entry: the target and the stop at their levels, neither "
                "at its average end move. Where the TT-bar buy's own daily history is too short, parity stands in: "
                "its moves, not the TT-bar's premium.")


class Point(NamedTuple):
    day: date
    value: Decimal
    ids: tuple[str, ...]
    monthly: bool = False


def readings(store: SqliteStoreReader, cutoff: Cutoff, name: str, side: str, since: str | None = None,
             usable: bool = False) -> list[Observation]:
    """Every reading stored by the cutoff, oldest first; usable: no suspect reading."""
    return [o for o in store.select(Observation, "observation", [
        ("name = ?", name), ("side = ?", side), ("mode = ?", "live"), ("stored_at <= ?", cutoff.as_of),
        ("observed_at <= ?", cutoff.as_of), ("observed_at >= ?", since),
        ("status != ?", "suspect" if usable else None)], "observed_at, stored_at, observation_id")
        if readable(observation_gate(o), cutoff.gate_run())]


def day_closes(store: SqliteStoreReader, cutoff: Cutoff, name: str, side: str, since: str | None = None,
               usable: bool = False) -> list[tuple[date, Observation]]:
    """The last reading of each Karachi day stored by the cutoff, oldest first; monthly averages only before the
    first daily row; usable: no suspect reading."""
    rows = readings(store, cutoff, name, side, since, usable)
    daily = next((o.observed_at for o in rows if o.extra.get("backfill") != "monthly"), None)
    rows = [o for o in rows if o.extra.get("backfill") != "monthly" or daily is None or o.observed_at < daily]
    return sorted({karachi_date(o.observed_at): o for o in rows}.items())   # the last one of a day wins


def points(store: SqliteStoreReader, cutoff: Cutoff, series: str) -> list[Point]:
    """A SERIES name's daily closes, suspect readings left out; parity uses that day's open-market mid (the rate
    the hourly checks use, collected hourly), else the latest interbank close by that day at most FX_CARRY_DAYS old
    (the history before the open-market series began)."""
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
        age = (w.day - bank[i - 1].day).days if i else FX_CARRY_DAYS + 1
        if fx := mid.get(w.day) or (bank[i - 1] if age <= FX_CARRY_DAYS else None):
            out.append(Point(w.day, units.parity(w.value, fx.value), w.ids + fx.ids, w.monthly))
    return out


def _share(n: int, total: int) -> str:
    return str((Decimal(n) / total).quantize(Decimal("0.01"), ROUND_HALF_EVEN))


def _num(x: Decimal, places: int = 0) -> str:
    return str(x.quantize(Decimal(1).scaleb(-places), ROUND_HALF_EVEN))


def _stretch(pts: Sequence[Point], days: int) -> Sequence[Point]:
    """The latest stretch with no gap over max(6, days / 2) days."""
    i = len(pts) - 1
    while i > 0 and (pts[i].day - pts[i - 1].day).days <= max(MAX_GAP_DAYS, days // 2):
        i -= 1
    return pts[i:]


def move_odds(pts: Sequence[Point], days: int, move_pct: Any) -> dict:
    """Base rates over every window of `days` in the latest stretch with no gap over max(6, days / 2) days, each from
    a point to the point nearest `days` later (never itself): the share that rose by at least |move_pct|% (up), fell
    by at least |move_pct|% (down) or neither (flat: unchanged too); `share` is the one move_pct's sign asks for."""
    band, run, moves, j = abs(dec(move_pct)) / 100, _stretch(pts, days), [], 0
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
                         f"{MIN_WINDOWS}. Days and weeks base rates wait until our daily history is long enough; "
                         "parity (world gold in rupees) has years of it: ask that series, not this one again.")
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


def _first_hits(pts: Sequence[Point], days: int, now: Decimal, up: Decimal, down: Decimal
                ) -> tuple[Sequence[Point], list, list]:
    """From each daily close with `days` stored after it: True (False) when a close by then is first at or above up /
    now (at or below down / now) times it, compared cross-multiplied so a close at the level counts; else neither, kept
    as its move to the last close by then."""
    run, hits, ends = _stretch([p for p in pts if not p.monthly], days), [], []
    for i, p in enumerate(run):
        if (end := p.day + timedelta(days=days)) > run[-1].day:
            break
        j, hi, lo = i + 1, p.value * up, p.value * down
        while j < len(run) and run[j].day <= end and lo < run[j].value * now < hi:
            j += 1
        if j < len(run) and run[j].day <= end:
            hits.append(run[j].value * now >= hi)
        else:
            ends.append(run[j - 1].value / p.value - 1)
    return run, hits, ends


def _wilson(k: int, n: int, m: Decimal) -> dict:
    """k of n windows as a share, with its 95% Wilson range on m effective windows."""
    p, q = Decimal(k) / n, Z95 * Z95 / m
    mid, half = (p + q / 2) / (1 + q), (q * p * (1 - p) + q * q / 4).sqrt() / (1 + q)
    return {"share": _share(k, n), "low": _num(max(mid - half, Decimal(0)), 2),
            "high": _num(min(mid + half, Decimal(1)), 2)}


def bracket_odds(series: Mapping[str, Sequence[Point]], *, start: Decimal, target: Any, stop: Any,
                 entry: Decimal) -> dict:
    """If we buy (or hold) at `entry` a tola, the TT-bar buy then `start`, with a target above and a stop below `start`
    on the TT-bar buy: over 7, 28 and 91 days from each stored day, which close came first, one at the target's
    distance from `start` up or one at the stop's down, or neither. Each series in turn (the TT-bar buy, then parity)
    until one has MIN_WINDOWS windows per day of horizon; a horizon none has is a refused row."""
    target, stop = dec(target), dec(stop)
    if not stop < start < target:
        raise ValueError(f"The stop (Rs {stop}) must be below the TT-bar buy the windows start from (Rs {start}) and "
                         f"the target (Rs {target}) above it.")
    rows = []
    for _, days in rp.HORIZONS:
        short = []
        for name, pts in series.items():
            run, hits, ends = _first_hits(pts, days, start, target, stop)
            n, t = len(hits) + len(ends), sum(hits)
            m = Decimal((run[-1].day - run[0].day).days if run else 0) / days
            move = sum(ends) / len(ends) if ends else Decimal(0)
            if m < MIN_WINDOWS:
                short.append(f"{name} {m.quantize(Decimal('0.1'), ROUND_FLOOR)}")
                continue
            rows.append({"days": days, "series": name, "from": run[0].day.isoformat(), "to": run[-1].day.isoformat(),
                         "windows": n, "effective_windows": _num(m, 1), "target_first": _wilson(t, n, m),
                         "stop_first": _wilson(len(hits) - t, n, m), "neither": _wilson(len(ends), n, m),
                         "neither_average_move_pct": _num(move * 100, 2) if ends else None,
                         "expected_pkr_per_tola": _num((t * (target - entry) + (len(hits) - t) * (stop - entry)
                                                        + len(ends) * (start * (1 + move) - entry)) / n)})
            break
        else:
            rows.append({"days": days, "refused": f"{days} days: too little daily history, {' and '.join(short)} "
                                                  f"effective windows (the stretch's days / {days}); at least "
                                                  f"{MIN_WINDOWS} are needed."})
    return {"start_tt_bar_buy": str(start), "target": str(target), "stop": str(stop), "entry": str(entry),
            "horizons": rows, "note": BRACKET_NOTE}


def reach_odds(series: Mapping[str, Sequence[Point]], *, now: Decimal, price: Decimal, days: int) -> dict | None:
    """How often a close got `price`'s distance from `now` (up for a price above, down for one below) within `days` of
    each stored daily close, a close at it counting, with its 95% range: each series in turn (a level's own board,
    then parity's moves) until one has MIN_WINDOWS windows per day of horizon; None when none has."""
    up, down = (price, Decimal(0)) if price >= now else (Decimal("Infinity"), price)
    for name, pts in series.items():
        run, hits, ends = _first_hits(pts, days, now, up, down)
        m = Decimal((run[-1].day - run[0].day).days if run else 0) / days
        if m >= MIN_WINDOWS:
            return {"days": days, "series": name, "from": run[0].day.isoformat(), "to": run[-1].day.isoformat(),
                    "effective_windows": _num(m, 1), "reached": _wilson(len(hits), len(hits) + len(ends), m)}
    return None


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
            "waiting_cost": _num(sum(c * p for p, c in rows) - buy),   # a tola, likely dearer later when positive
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
    if (pct := premium_pct(tt, par)) is not None:
        lines.append(f"TT-bar buy premium over parity on {fmt_day(tt.day)}: {rs(tt.value - par.value)} "
                     f"({_num(pct, 2)}%).")
    return lines


def premium_pct(tt: Point | None, par: Point | None) -> Decimal | None:
    """The TT-bar buy's premium over parity, in %, from their last daily closes on the same day (else None)."""
    return (tt.value - par.value) / par.value * 100 if tt and par and tt.day == par.day else None


def premium_week(store: SqliteStoreReader, cutoff: Cutoff) -> dict | None:
    """This week's premium: the TT-bar buy over parity at each usable read of the last 7 days with the board open, an
    hour or more after the last one counted, as the price check stored it (world spot and the open-market mid in force
    then); {min, median, max, n} in %, None without one."""
    pcts, last = [], None
    for o in readings(store, cutoff, TT_BAR, "buy", to_utc_str(parse_utc(cutoff.as_of) - timedelta(days=WEEK_DAYS)),
                      usable=True):
        t, gap = parse_utc(o.observed_at), o.extra.get("checks", {}).get("parity_gap_pct")
        if gap is not None and "market_closed" not in o.flags and (last is None or t - last >= timedelta(hours=1)):
            pcts.append(dec(gap))
            last = t
    return {"min": _num(min(pcts), 2), "median": _num(median(pcts), 2), "max": _num(max(pcts), 2),
            "n": len(pcts)} if pcts else None


def premium_line(store: SqliteStoreReader, cutoff: Cutoff) -> str:
    """The briefs' line on this week's premium."""
    w = premium_week(store, cutoff)
    return "Local premium this week (the TT-bar buy over parity at each read with the board open, an hour apart): " + (
        f"{w['min']}% to {w['max']}% (median {w['median']}%), {w['n']} reads." if w else "no read yet.")


def premium_check(action: str, price: Decimal, spread: Decimal, pts: Mapping[str, Sequence[Point]],
                  week: dict | None) -> dict | None:
    """A level's premium facts: the TT-bar buy's premium over parity now (the long view's) and this week's; the
    premium the level needs at today's parity (a BUY level, on the TT-bar sell, less today's sell - buy); and the world
    price that reaches it at today's premium (parity's 0.375 and dollar mid, as today's world close × the parity
    needed / today's), with its % from today's. None without parity or the board."""
    tt, par = (pts[s][-1] if pts[s] else None for s in ("tt_bar_buy", "parity"))
    world = next((w for w in reversed(pts["world"]) if par and w.day == par.day), None)
    if (now := premium_pct(tt, par)) is None or world is None:
        return None
    need = (price - spread if action == "BUY" else price) / par.value
    move = need / (1 + now / 100)
    return {"now_pct": _num(now, 2), "week": week, "needs_pct": _num((need - 1) * 100, 2),
            "world_needed": {"usd": _num(world.value * move, 2), "pct": _num((move - 1) * 100, 2)}}


def average(pts: Sequence[Point], n: int) -> Decimal:
    if len(pts) < n:
        raise ValueError(f"The {n}-day average needs {n} daily closes; {len(pts)} are stored.")
    return sum(p.value for p in pts[-n:]) / n


def rsi(pts: Sequence[Point], n: int = RSI_DAYS) -> Decimal:
    """Wilder's RSI: the first n day-to-day changes averaged, each later one smoothed in as (average × (n - 1) +
    change) / n; 100 when nothing fell."""
    if len(pts) <= n:
        raise ValueError(f"RSI {n} needs {n + 1} daily closes; {len(pts)} are stored.")
    moves = [b.value - a.value for a, b in zip(pts, pts[1:])]
    up, down = sum(max(m, 0) for m in moves[:n]) / n, sum(max(-m, 0) for m in moves[:n]) / n
    for m in moves[n:]:
        up, down = (up * (n - 1) + max(m, 0)) / n, (down * (n - 1) + max(-m, 0)) / n
    return Decimal(100) if not down else 100 - 100 / (1 + up / down)


def swings(pts: Sequence[Point], today: date, days: int = SWING_DAYS) -> tuple[list[Point], list[Point]]:
    """The swing highs and lows of the last `days`: a close above (below) the SWING_SIDE closes on each side."""
    recent, k = [p for p in pts if p.day > today - timedelta(days=days)], SWING_SIDE

    def turns(sign: int) -> list[Point]:
        return [p for i, p in enumerate(recent[k:len(recent) - k], k)
                if all(sign * (p.value - q.value) > 0 for q in recent[i - k:i] + recent[i + 1:i + k + 1])]
    return turns(1), turns(-1)


def technicals_report(state: RunState, store: SqliteStoreReader, *, registries: Registries, clock: Clock,
                      request: Mapping[str, Any]) -> PendingRecord:
    """The fixed indicator set over one SERIES' daily closes (backfilled days included, monthly averages not); an
    indicator the history is too short for is a gap, never a guess."""
    series = (request.get("params") or {}).get("series") or "tt_bar_buy"
    card, c, today, unit = registries.card("technicals"), state.cutoff, karachi_date(state.cutoff.as_of), UNITS[series]
    r, pts = rp.report_shell(card, request, state, clock), [p for p in points(store, c, series) if not p.monthly]
    r["coverage"]["categories"] = list(card["categories"])
    if not pts:
        why = f"No daily close of {LABELS[series]} was stored by the cutoff."
        r.update(status="failed", status_reason=why, summary=f"Technicals unavailable: {why}",
                 errors=[problem("NOT_AVAILABLE_AT_CUTOFF", why, reg=registries).contract()])
        return rp._pending(r)
    now = pts[-1]
    year = [p for p in pts if p.day > today - timedelta(days=365)] or [now]
    high, (highs, lows) = max(year, key=lambda p: p.value), swings(pts, today)

    def fmt(x: Decimal) -> str:
        return rp.fmt_amount(x.quantize(Decimal(1) if unit == "PKR/tola" else Decimal("0.01"), ROUND_HALF_EVEN), unit)

    def gap_to(x: Decimal) -> str:
        return f"{_num(abs(now.value / x - 1) * 100, 2)}% {'above' if now.value >= x else 'below'}"

    def ranged() -> str:
        d = daily_range(pts, RANGE_DAYS, today)
        return (f"{fmt(Decimal(d['average']))} ({d['average_pct']}%) a day, the largest {fmt(Decimal(d['largest']))}, "
                f"over {d['changes']} day-to-day changes.")

    def near(turns: list[Point]) -> str:
        return ", ".join(f"{fmt(p.value)} ({fmt_day(p.day)})" for p in turns[:2]) + " (the nearest first)." \
            if turns else f"None in the last {SWING_DAYS} days."

    def add(title: str, statement: Callable[[], str]) -> None:
        try:
            r["findings"].append(rp.tool_finding(clock, "analysis", "technicals.world" if series == "world" else
                                                 "technicals.local", title, statement(), c.as_of))
        except ValueError as e:
            r["coverage"]["gaps"].append(str(e))
    for n in AVERAGE_DAYS:
        add(f"{n}-day average", lambda: f"{fmt(a := average(pts, n))} over the {n} daily closes from "
            f"{fmt_day(pts[-n].day)}; the last close is {gap_to(a)} it.")
    add(f"RSI {RSI_DAYS}", lambda: f"{_num(rsi(pts), 1)} (Wilder's, over {len(pts)} daily closes from "
        f"{fmt_day(pts[0].day)}).")
    add(f"Average daily range over {RANGE_DAYS} days", ranged)
    add("Drawdown from the 365-day high", lambda: f"The last close is {gap_to(high.value)} the high of "
        f"{fmt(high.value)} on {fmt_day(high.day)} (stored from {fmt_day(year[0].day)}).")
    add(f"Swing highs above the last close, last {SWING_DAYS} days",
        lambda: near(sorted((p for p in highs if p.value > now.value), key=lambda p: p.value)))
    add(f"Swing lows below the last close, last {SWING_DAYS} days",
        lambda: near(sorted((p for p in lows if p.value < now.value), key=lambda p: -p.value)))
    r.update(status="partial" if r["coverage"]["gaps"] else "complete",
             status_reason=rp.cut("; ".join(r["coverage"]["gaps"]), 500) or None,
             summary=f"Technicals of {LABELS[series]}: {len(r['findings'])} indicators from {len(pts)} daily closes, "
                     f"{fmt_day(pts[0].day)} to {fmt_day(now.day)}; the last close {fmt(now.value)}.")
    return rp._pending(r)
