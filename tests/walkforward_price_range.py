"""The honest walk-forward test of price_range (Stage 10), read-only. For every close from 2018-01-01 whose outcome is
known: the 7- and 28-day up, flat and down chances from parity's closes to that day only (the tool's own functions),
scored on what followed (Brier, log score) next to the unconditional base rate of the windows ended by then; a
reliability table and results by period. Then a BUY level 2% under the TT-bar sell, 28 days: how often the tool said
it is reached against how often it was, and its P10, P50 and P90 against the realised outcomes. Prices as today's
board: every past day's move applied to a TT-bar buy of Rs 400,000 (sell Rs 401,200, packing Rs 2,000, flat band
Rs 3,200). Consecutive days' windows overlap: about n / horizon of the outcomes are independent.

    python -I tests/walkforward_price_range.py STORE.sqlite3 > report.md
"""
from __future__ import annotations

import sys
from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from goldpaper.decision.scoreboard import brier, dir3, log_score   # noqa: E402
from goldpaper.knowledge import analogs as al   # noqa: E402

NOW, SPREAD, PACKING, BAND, FLOOR = Decimal(400000), Decimal(1200), Decimal(2000), Decimal(3200), Decimal("0.01")
START, HORIZONS, LEVEL_DAYS, LEVEL_DIP = date(2018, 1, 1), (7, 28), 28, Decimal("0.02")
PERIODS = ((2018, 2019), (2020, 2021), (2022, 2023), (2024, 2026))


def walk(days: list[date], values: list[Decimal], start: date = START) -> dict:
    """Every forecast and level outcome, from the tool's functions on the closes to each day."""
    feats, last, out = al.situation(days, values), days[-1], {"forecasts": [], "levels": []}
    level = (NOW + SPREAD) * (1 - LEVEL_DIP)
    fwd = {h: [values[al.end(days, i, h)] / values[i] - 1 for i in range(len(days))] for h in HORIZONS}
    for t, day in enumerate(days):
        if day < start or feats[t] is None:
            continue
        order = al.ranked(feats, t)
        for h in HORIZONS:
            if day + timedelta(days=h) > last:
                continue
            picked = al.pick(order, days, t, h)
            if len(picked) < al.MIN_ANALOGS:
                continue
            ended = bisect_right(days, day - timedelta(days=h))   # the windows ended by this day: a prefix
            out["forecasts"].append({"day": day, "days": h, "outcome": dir3(NOW, NOW * (1 + fwd[h][t]), BAND),
                                     "tool": al.split([fwd[h][i] for i in picked], NOW, BAND),
                                     "base": al.split(fwd[h][:ended], NOW, BAND)})
            if h != LEVEL_DAYS:
                continue
            said = al.level_odds(days, values, picked, t, h, now=NOW, level=level, action="BUY", spread_now=SPREAD,
                                 packing=PACKING)
            j = al.touch(days, values, t, h, (level - SPREAD) / NOW)
            known = j is not None and days[j] + timedelta(days=h) <= last
            out["levels"].append({"day": day, "said": said, "reached": j is not None, "pnl": known and (
                NOW * values[al.end(days, j, h)] / values[t] - level - PACKING)})
    return out


def _pct(x: Decimal) -> str:
    return f"{(x * 100).quantize(Decimal('0.1'))}%"


def scores(rows: list[dict]) -> dict:
    n = len(rows)
    b = {k: sum(brier(r[k], r["outcome"]) for r in rows) / n for k in ("tool", "base")}
    lg = {k: sum(log_score(r[k], r["outcome"], FLOOR) for r in rows) / n for k in ("tool", "base")}
    return {"n": n, "brier_tool": b["tool"], "brier_base": b["base"], "skill": 1 - b["tool"] / b["base"],
            "log_tool": lg["tool"], "log_base": lg["base"]}


def report(res: dict) -> str:
    q = lambda x: str(x.quantize(Decimal("0.001")))   # noqa: E731
    lines = ["| Horizon | Forecasts | Brier tool | Brier base | Skill | Log tool | Log base |",
             "|---|---|---|---|---|---|---|"]
    for h in HORIZONS:
        s = scores([r for r in res["forecasts"] if r["days"] == h])
        lines.append(f"| {h} days | {s['n']} | {q(s['brier_tool'])} | {q(s['brier_base'])} | {_pct(s['skill'])} | "
                     f"{q(s['log_tool'])} | {q(s['log_base'])} |")
    lines += ["", "Reliability (every class's chance, pooled): predicted bin, mean predicted, observed, count.", ""]
    for h in HORIZONS:
        for who in ("tool", "base"):
            bins: dict = defaultdict(list)
            for r in (r for r in res["forecasts"] if r["days"] == h):
                for k in ("up", "flat", "down"):
                    p = Decimal(r[who][k])
                    bins[min(int(p * 10), 9)].append((p, r["outcome"] == k))
            lines.append(f"- {h} days, {who}: " + "; ".join(
                f"{b * 10}-{b * 10 + 10}%: {_pct(sum(p for p, _ in xs) / len(xs))} → "
                f"{_pct(Decimal(sum(o for _, o in xs)) / len(xs))} ({len(xs)})" for b, xs in sorted(bins.items())))
    lines += ["", "| Period | Horizon | Forecasts | Brier tool | Brier base | Skill |", "|---|---|---|---|---|---|"]
    for a, z in PERIODS:
        for h in HORIZONS:
            rows = [r for r in res["forecasts"] if r["days"] == h and a <= r["day"].year <= z]
            if rows:
                s = scores(rows)
                lines.append(f"| {a}-{z} | {h} days | {s['n']} | {q(s['brier_tool'])} | {q(s['brier_base'])} | "
                             f"{_pct(s['skill'])} |")
    lv = res["levels"]
    told = [r for r in lv if "pkr_per_tola" in r["said"] and r["pnl"] is not False]
    lines += ["", f"BUY level {_pct(LEVEL_DIP)} under the TT-bar sell, {LEVEL_DAYS} days, {len(lv)} days: the tool "
              f"said reached {_pct(sum(Decimal(r['said']['reached']) for r in lv) / len(lv))} on average; it was "
              f"reached on {_pct(Decimal(sum(r['reached'] for r in lv)) / len(lv))}." if lv else "No level days."]
    if told:
        below = {k: Decimal(sum(r["pnl"] < Decimal(r["said"]["pkr_per_tola"][k]) for r in told)) / len(told)
                 for k in ("p10", "p50", "p90")}
        ranked = sorted(told, key=lambda r: Decimal(r["said"]["pkr_per_tola"]["p50"]))
        thirds = [ranked[i * len(ranked) // 3:(i + 1) * len(ranked) // 3] for i in range(3)]
        mid = lambda xs: sorted(xs)[len(xs) // 2]   # noqa: E731
        lines += [f"Reached with the outcome known and the tool's outcomes given: {len(told)} days. Realised below "
                  f"the tool's P10 {_pct(below['p10'])} (10% if right), P50 {_pct(below['p50'])} (50%), P90 "
                  f"{_pct(below['p90'])} (90%).",
                  "By the tool's P50, in thirds: " + "; ".join(
                      f"said P50 median Rs {mid([Decimal(r['said']['pkr_per_tola']['p50']) for r in th]):,.0f}, "
                      f"realised median Rs {mid([r['pnl'] for r in th]):,.0f} ({len(th)} days)" for th in thirds if th)
                  + "."]
    return "\n".join(lines)


def main(db_path: str) -> None:
    from goldpaper.data import db
    from goldpaper.knowledge import analysis as an
    from goldpaper.timeutil import SystemClock, to_utc_str
    from goldpaper.types import Cutoff
    now = to_utc_str(SystemClock().now())
    pts = [p for p in an.points(db.SqliteStoreReader(db.connect_ro(Path(db_path))), Cutoff(
        run_id="run_walkforward", root_run_id="run_walkforward", mode="live", as_of=now, slot=now), "parity")
        if not p.monthly]
    print(f"Parity daily closes {pts[0].day} to {pts[-1].day} ({len(pts)}).\n")
    print(report(walk([p.day for p in pts], [p.value for p in pts])))


if __name__ == "__main__":
    main(sys.argv[1])
