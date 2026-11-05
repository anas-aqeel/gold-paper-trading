"""The scoreboard (plan §3.8), code only and folded from the records readable at the cutoff, like the ledger. Every
view (draft and final) is scored at each horizon once it ends, under res.view.dir3.v1: its frozen reference TT-bar buy
against the last stored one by its end (none in the 3 market sessions before it: unresolved), up or down beyond its
frozen flat band, else flat; the three-class Brier and log score, and skill over the move_odds base rate of the
stored days before its own. Contested decisions are kept apart. Also: which level of each final view was hit first and
when, the critic's keep-or-drop line (D9) and the rules' benchmark beside buy-and-hold. dir3, brier and log_score are the twins of
reference.py."""

from __future__ import annotations

from bisect import bisect_left
from datetime import timedelta
from decimal import Decimal
from typing import Any, Mapping, Sequence

from goldpaper.config import Rules
from goldpaper.contracts import dec
from goldpaper.decision import ledger
from goldpaper.knowledge import analysis as an, reports as rp, strategy
from goldpaper.knowledge.gate import observation_gate, readable, record_gate
from goldpaper.records.write_tools import SIGNALS
from goldpaper.timeutil import MarketCalendar, fmt_pkt, karachi_date
from goldpaper.types import Cutoff, Observation, RunState

CLASSES = ("up", "flat", "down")
SESSIONS_BACK = 3


def dir3(start: Decimal, end: Decimal, band: Decimal) -> str:
    """reference.dir3."""
    return "up" if end > start + band else "down" if end < start - band else "flat"


def brier(chances: Mapping[str, Any], outcome: str) -> Decimal:
    """reference.brier: the three-class Brier score, 0 (sure and right) to 2."""
    return sum((dec(chances[k]) - (k == outcome)) ** 2 for k in CLASSES)


def log_score(chances: Mapping[str, Any], outcome: str, floor: Decimal) -> Decimal:
    """reference.log_score: ln of the chance given to what happened, never below ln(floor)."""
    return max(dec(chances[outcome]), floor).ln()


def _mean(xs: Sequence[Decimal]) -> str:
    return an._num(sum(xs) / len(xs), 3) if xs else "n/a"


def _end(store: Any, cutoff: Cutoff, ref: Mapping[str, Any], ends_at: str, calendar: MarketCalendar) -> Decimal | None:
    """The last reading of the reference series stored by the cutoff and observed by ends_at, within the 3 market
    sessions before it."""
    o = store.latest_observation(ref["series"], ref["side"], stored_by=cutoff.as_of, observed_by=ends_at, usable=True)
    if o is None or not readable(observation_gate(o), cutoff.gate_run()):
        return None
    day, sessions = karachi_date(ends_at), 0
    while day > karachi_date(o.observed_at):
        sessions, day = sessions + calendar.is_session(day), day - timedelta(days=1)
    return dec(o.value) if sessions < SESSIONS_BACK else None


def _base(history: Mapping[str, list], view: Mapping[str, Any], days: int, band_pct: Decimal, cache: dict
          ) -> dict | None:
    """The move_odds shares from the days before the view's day, on the TT-bar buy, else parity; None while too
    short. history: each series' daily closes at the scoreboard's cutoff, read once."""
    day = karachi_date(view["as_of"])
    for series, pts in history.items():
        if (key := (series, day, days, band_pct.quantize(Decimal("0.01")))) not in cache:
            try:
                cache[key] = an.move_odds(pts[:bisect_left([p.day for p in pts], day)], days, key[3])
            except ValueError:
                cache[key] = None
        if cache[key] is not None:
            return cache[key]
    return None


def _levels_hit(store: Any, cutoff: Cutoff, view: Mapping[str, Any], until: str) -> str | None:
    """'BUY 1 on 28 Oct 2026, 15:00 PKT': the first level crossed after the view and before `until`, else None."""
    first = None
    for lv in view["extensions"][SIGNALS]["levels"]:
        price, above = dec(lv["price"]), lv["crosses"] == "above"
        for o in store.select(Observation, "observation", [
                ("name = ?", lv["board"]["series"]), ("side = ?", lv["board"]["side"]), ("mode = ?", "live"),
                ("observed_at > ?", view["as_of"]), ("observed_at <= ?", until), ("stored_at <= ?", cutoff.as_of),
                ("status != ?", "suspect")], "observed_at"):
            if (dec(o.value) >= price if above else dec(o.value) <= price) and (not first or o.observed_at < first[0]):
                first = (o.observed_at, lv["label"])
                break
    return f"{first[1]} on {fmt_pkt(first[0])}" if first else None


def _benchmark(store: Any, cutoff: Cutoff, decisions: Sequence[Any], tt_buy: Decimal, rules: Rules) -> list[str]:
    """Each rule's paper book from the first decision on: at each decision's TT-bar prices, all in (whole tolas, plus
    packing) when the rule held at the last close before that day, all out when it did not."""
    pts = [p for p in an.points(store, cutoff, "parity") if not p.monthly]
    held, days, out = strategy.states(pts), [p.day for p in pts], []
    for rule, st in held.items():
        book, trades = ledger.Book(rules.start_cash_pkr), 0
        for d in decisions:
            i = bisect_left(days, karachi_date(d.as_of)) - 1
            tt = {m["side"]: dec(m["value"]) for m in d.body["market_conditions"] if m["name"] == rp.TT_SERIES}
            each, now = tt["sell"] + rules.packing_per_tola_pkr, st[i] if i >= 0 else None
            if now and not book.tolas and (n := int(book.cash // each)):
                book, trades = ledger.apply(book, "BUY", n, n * each), trades + 1
            elif now is False and book.tolas:
                book, trades = ledger.apply(book, "SELL", book.tolas, book.tolas * tt["buy"]), trades + 1
        out.append(f"{rule} ({strategy.RULES[rule]}): {rp.fmt_rs(book.net_worth(tt_buy))}, {trades} trade"
                   f"{'s' * (trades != 1)}")
    n, value = ledger.benchmark(ledger.anchor(decisions), tt_buy, rules)
    return out + [f"buy-and-hold: {rp.fmt_rs(value)} ({n} tola{'s' * (n != 1)})"]


def compute(store: Any, cutoff: Cutoff, rules: Rules, calendar: MarketCalendar) -> dict:
    """The scored views and the report lines at the cutoff."""
    run = cutoff.gate_run()
    views = [r.body for r in store.records("report") if r.body["producer"]["name"] == "predictor"
             and r.body.get("opinion_stage") and readable(record_gate(r), run)]
    decisions = ledger.decisions(store, cutoff)
    contested = {d.body.get("view_ref") for d in decisions if d.body.get("contested")}
    scored, cache, open_, unresolved = [], {}, 0, 0
    history = {s: an.points(store, cutoff, s) for s in ("tt_bar_buy", "parity")}
    for v in views:
        for h in v["views"]:
            if h["ends_at"] > cutoff.as_of:
                open_ += 1
                continue
            start, band = dec(h["reference"]["value"]), dec(h["flat_band"])
            if (end := _end(store, cutoff, h["reference"], h["ends_at"], calendar)) is None:
                unresolved += 1
                continue
            outcome, base = dir3(start, end, band), _base(history, v, h["days"], band / start * 100, cache)
            scored.append({"view": v["report_id"], "root": v["run"]["root_run_id"], "stage": v["opinion_stage"],
                           "horizon": h["horizon"], "outcome": outcome, "brier": brier(h["chances"], outcome),
                           "log": log_score(h["chances"], outcome, rules.log_score_floor),
                           "base": base and brier(base, outcome), "contested": v["report_id"] in contested})
    lines = [f"Views scored: {len(scored)} horizon calls ({open_} still open, {unresolved} unresolved)."]
    for horizon in ("days", "weeks", "months"):
        for stage in ("final", "draft"):
            s = [x for x in scored if (x["horizon"], x["stage"]) == (horizon, stage) and not x["contested"]]
            with_base = [x for x in s if x["base"] is not None]
            skill = (1 - sum(x["brier"] for x in with_base) / sum(x["base"] for x in with_base)
                     if with_base and sum(x["base"] for x in with_base) else None)
            if s:
                lines.append(f"{horizon}, {stage}: mean Brier {_mean([x['brier'] for x in s])}, log score "
                             f"{_mean([x['log'] for x in s])} ({len(s)} scored); skill over the base rate "
                             + (f"{an._num(skill, 2)} ({len(with_base)} with one)" if skill is not None else "n/a"))
    if c := [x for x in scored if x["contested"]]:
        lines.append(f"Contested decisions, kept apart: {len(c)} final calls, mean Brier "
                     f"{_mean([x['brier'] for x in c])}.")
    lines.append(_critic(scored, views, rules))
    finals = [v for v in views if v["opinion_stage"] == "final"]
    hits = [_levels_hit(store, cutoff, v, nxt["as_of"] if nxt else cutoff.as_of)
            for v, nxt in zip(finals, [*finals[1:], None])]
    lines.append(f"Levels: {sum(map(bool, hits))} of {len(finals)} final views had a level hit before the next one"
                 + "".join(f"; last: {h}" for h in [h for h in hits if h][-1:]) + ".")
    buy = rp.readable_latest(store, RunState(cutoff=cutoff), rp.TT_SERIES, "buy")
    if decisions and buy is not None:
        lines.append("Rule benchmarks from the first decision (parity rules, our TT-bar fills and costs): "
                     + "; ".join(_benchmark(store, cutoff, decisions, dec(buy.value), rules)) + ".")
    return {"as_of": cutoff.as_of, "scored": len(scored), "open": open_, "unresolved": unresolved, "lines": lines}


def _critic(scored: Sequence[dict], views: Sequence[Mapping[str, Any]], rules: Rules) -> str:
    """D9: keep the critic if, after 40+ scored 7-day draft and final pairs, the final's mean Brier is no worse than
    the draft's and 20-80% of objections are accepted; else rewrite it once, then retire it."""
    days = {(x["root"], x["stage"]): x["brier"] for x in scored if x["horizon"] == "days"}
    pairs = [(days[r, "draft"], days[r, "final"]) for r, s in days if s == "final" and (r, "draft") in days]
    answers = [a for v in views if v["opinion_stage"] == "final" for a in v["extensions"][SIGNALS]["answers"]]
    took = sum(a["verdict"] == "accept" for a in answers)
    pct = Decimal(took * 100) / len(answers) if answers else None
    text = (f"Critic: {len(pairs)} scored 7-day draft and final pairs (the rule needs {rules.keep_min_pairs}); final "
            f"mean Brier {_mean([f for _, f in pairs])} against the draft's {_mean([d for d, _ in pairs])}; "
            f"{took} of {len(answers)} objections accepted" + (f" ({an._num(pct)}%)" if pct is not None else ""))
    if len(pairs) < rules.keep_min_pairs:
        return text + "."
    lo, hi = rules.critic_accept_pct
    keep = sum(f for _, f in pairs) <= sum(d for d, _ in pairs) and pct is not None and lo <= pct <= hi
    return text + (": keep it." if keep else ": rewrite it once, then retire it if it still fails.")
