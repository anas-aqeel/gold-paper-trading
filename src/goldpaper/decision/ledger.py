"""The paper ledger (Q14), recomputed from the decision records readable at the cutoff: Rs 1,000,000 of paper cash
and 1-tola bars. BUY n pays n × (TT-bar sell + packing); SELL n is paid n × TT-bar buy and takes n / held of the cost
held (to the paisa, half-even; selling all that is held takes the rest), so net worth = start + realised + unrealised
exactly. Buy-and-hold buys as many tolas as the cash allows at the first decision's TT-bar sell and keeps them.
Test periods (Stage 17): the book counts from the current period's start with its cash and any cash added to it; the
headline sums every period's result, so a fresh start never improves it and added cash is never profit."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Mapping, Sequence

from goldpaper.config import Rules
from goldpaper.knowledge import analysis, reports as rp
from goldpaper.knowledge.gate import readable, record_gate
from goldpaper.timeutil import fmt_day, karachi_date
from goldpaper.types import Cutoff, RunState, StoredRecord

PAISA = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class Book:
    cash: Decimal
    tolas: int = 0
    cost: Decimal = Decimal(0)        # what the tolas held cost, packing included
    realised: Decimal = Decimal(0)

    def average_cost(self) -> Decimal | None:
        return (self.cost / self.tolas).quantize(PAISA, ROUND_HALF_EVEN) if self.tolas else None

    def unrealised(self, tt_buy: Decimal) -> Decimal:
        return self.tolas * tt_buy - self.cost

    def net_worth(self, tt_buy: Decimal) -> Decimal:
        return self.cash + self.tolas * tt_buy


def refusal(book: Book, action: str, n: int, tt_sell: Decimal, rules: Rules) -> str | None:
    """Why BUY or SELL n cannot be filled, in plain English; None when it can."""
    each = tt_sell + rules.packing_per_tola_pkr
    if action == "BUY" and n * each > book.cash:
        return (f"BUY {n} costs {rp.fmt_rs(n * each)}: {n} × (TT-bar sell {rp.fmt_rs(tt_sell)} + "
                f"{rp.fmt_rs(rules.packing_per_tola_pkr)} packing), more than the cash of {rp.fmt_rs(book.cash)}. "
                f"The most you can buy is {int(book.cash // each)}.")
    if action == "SELL" and n > book.tolas:
        return f"You hold {book.tolas} tola{'s' * (book.tolas != 1)}, so you can't sell {n}."
    return None


def apply(book: Book, action: str, n: int, amount: Decimal) -> Book:
    """amount: what a BUY paid or a SELL was paid (the decision's fill)."""
    if action == "BUY":
        return Book(book.cash - amount, book.tolas + n, book.cost + amount, book.realised)
    if action == "SELL":
        taken = book.cost if n == book.tolas else (book.cost * n / book.tolas).quantize(PAISA, ROUND_HALF_EVEN)
        return Book(book.cash + amount, book.tolas - n, book.cost - taken, book.realised + amount - taken)
    return book


def benchmark(anchor_sell: Decimal, tt_buy: Decimal, rules: Rules) -> tuple[int, Decimal]:
    """Buy-and-hold: (tolas bought at anchor_sell plus packing, the cash left plus those tolas at tt_buy)."""
    each = anchor_sell + rules.packing_per_tola_pkr
    n = int(rules.start_cash_pkr // each)
    return n, rules.start_cash_pkr - n * each + n * tt_buy


def decisions(store: Any, cutoff: Cutoff) -> list[StoredRecord]:
    run = cutoff.gate_run()
    return [d for d in store.records("decision") if readable(record_gate(d), run)]


def book_of(records: Sequence[StoredRecord], rules: Rules) -> Book:
    book = Book(rules.start_cash_pkr)
    for r in records:
        b = r.body
        book = apply(book, b["action"], b["tolas"], Decimal(b["fill"]["amount"]) if b["fill"] else Decimal(0))
    return book


def _sell(r: StoredRecord) -> Decimal | None:
    """The TT-bar sell a decision saw (its market conditions: a HOLD has no fill)."""
    return next((Decimal(m["value"]) for m in r.body["market_conditions"]
                 if (m["name"], m["side"]) == (rp.TT_SERIES, "sell")), None)


def anchor(records: Sequence[StoredRecord]) -> Decimal | None:
    """The TT-bar sell the first decision saw."""
    return _sell(records[0]) if records else None


def cash_in(p: Mapping[str, Any], by: str | None = None) -> Decimal:
    """A period's cash put in by `by` (all of it with None): its start's and each `goldpaper period add-cash`."""
    return Decimal(p["cash"]) + sum((Decimal(a["amount"]) for a in p["added"] if by is None or a["at"] <= by),
                                    Decimal(0))


def hold(p: Mapping[str, Any], records: Sequence[StoredRecord], sell_now: Decimal | None, tt_buy: Decimal,
         rules: Rules, by: str | None = None) -> tuple[int, Decimal, Decimal | None] | None:
    """Buy-and-hold ('everything on the first day'): the period's cash all in at its first decision's TT-bar sell
    (sell_now before one); each cash added by `by`, with the cash left, all in at the first TT-bar sell on or after it
    (cash until then); kept. (tolas, worth at tt_buy, average cost a tola with packing, None without a tola); None
    without a first price."""
    lots = [(Decimal(p["cash"]), anchor(records) or sell_now)] + [
        (Decimal(a["amount"]), next((s for r in records if r.as_of >= a["at"] and (s := _sell(r)) is not None), None))
        for a in p["added"] if by is None or a["at"] <= by]
    if lots[0][1] is None:
        return None
    cash, n, paid = Decimal(0), 0, Decimal(0)
    for c, s in lots:
        cash += c
        if s is not None:
            k = int(cash // (each := s + rules.packing_per_tola_pkr))
            cash, n, paid = cash - k * each, n + k, paid + k * each
    return n, cash + n * tt_buy, paid / n if n else None


def timing(store: Any, cutoff: Cutoff, rules: Rules) -> str:
    """The buying-timing score of the current test period under the goal: our buys' average cost a tola (packing in)
    against the average TT-bar sell plus packing over the same days (daily closes, from the later of
    rules.goal_since and the period's start to the cutoff)."""
    p, _, records = period(store, cutoff, rules)
    since = max(date.fromisoformat(rules.goal_since), karachi_date(p["start"]) if p["start"] else date.min)
    buys = [d.body for d in records if d.body["action"] == "BUY" and karachi_date(d.as_of) >= since]
    days = [p.value for p in analysis.points(store, cutoff, "tt_bar_sell") if p.day >= since]
    if not buys or not days:
        return "Buying since " + fmt_day(since) + ": no purchase yet."
    n = sum(b["tolas"] for b in buys)
    paid = sum(Decimal(b["fill"]["amount"]) for b in buys) / n
    return (f"Bought {n} tola{'s' * (n != 1)} at average {rp.fmt_rs(paid.quantize(Decimal(1)))}; the average TT-bar "
            f"sell (+packing) over the same days was "
            f"{rp.fmt_rs((sum(days) / len(days) + rules.packing_per_tola_pkr).quantize(Decimal(1)))}.")


def periods(store: Any, rules: Rules, cutoff: Cutoff) -> list[dict]:
    """The test periods begun by the cutoff, oldest first: period 1 implicit from its first decision (None before
    one) with the starting cash (its book holds every decision before period 2), then each `goldpaper period start`
    row; each with `added`, the cash added to it by the cutoff (`goldpaper period add-cash`), oldest first."""
    rows = sorted((p for p in store.states("period").values() if p["start"] <= cutoff.as_of), key=lambda p: p["start"])
    first = next((d.as_of for d in decisions(store, cutoff) if not rows or d.as_of < rows[0]["start"]), None)
    adds = sorted((a for a in store.states("deposit").values() if a["at"] <= cutoff.as_of), key=lambda a: a["at"])
    return [p | {"added": [a for a in adds if a["period"] == p["label"]]}
            for p in [{"label": "1", "start": first, "cash": str(rules.start_cash_pkr), "release": None}] + rows]


def _span(store: Any, cutoff: Cutoff, rules: Rules, ps: Sequence[dict], i: int) -> tuple[Rules, list[StoredRecord]]:
    """Period i's rules (the cash put in as the start) and decisions, before the next period's start."""
    end = ps[i + 1]["start"] if i + 1 < len(ps) else None
    return replace(rules, start_cash_pkr=cash_in(ps[i])), [
        d for d in decisions(store, cutoff) if (not i or d.as_of >= ps[i]["start"]) and (end is None or d.as_of < end)]


def period(store: Any, cutoff: Cutoff, rules: Rules) -> tuple[dict, Rules, list[StoredRecord]]:
    """The current test period, its rules (the cash put in as the start) and its decisions."""
    ps = periods(store, rules, cutoff)
    return ps[-1], *_span(store, cutoff, rules, ps, len(ps) - 1)


def book(store: Any, cutoff: Cutoff, rules: Rules) -> Book:
    """The current test period's book."""
    _, r, records = period(store, cutoff, rules)
    return book_of(records, r)


def headline(store: Any, cutoff: Cutoff, rules: Rules) -> Decimal | None:
    """Every test period's profit and loss summed, each at the TT-bar buy at its end (the next start, else the
    cutoff): continuous, so a fresh start never improves it; None while an end's price is missing."""
    ps, total = periods(store, rules, cutoff), Decimal(0)
    for i, end in enumerate([p["start"] for p in ps[1:]] + [cutoff.as_of]):
        r, records = _span(store, cutoff, rules, ps, i)
        buy = rp.readable_latest(store, RunState(cutoff=replace(cutoff, as_of=end)), rp.TT_SERIES, "buy", usable=True)
        if buy is None:
            return None
        total += book_of(records, r).net_worth(Decimal(buy.value)) - r.start_cash_pkr
    return total


def period_words(p: Mapping[str, Any], total: Decimal | None) -> str | None:
    """'Test period 2 (from 1 Dec 2026; Rs 1,000,000 added 12 Dec 2026); every period together: -Rs 3,200'; None
    without the headline."""
    since = "; ".join([f"from {fmt_day(karachi_date(p['start']))}" if p["start"] else "no decision yet"] + [
        f"{rp.fmt_rs(a['amount'])} added {fmt_day(karachi_date(a['at']))}" for a in p["added"]])
    return None if total is None else (f"Test period {p['label']} ({since}); every period together: "
                                       f"{rp.fmt_rs(total, signed=True)}")


def weekly(p: Mapping[str, Any], records: Sequence[StoredRecord], tt_buy: Decimal, rules: Rules
           ) -> tuple[int, Decimal, Decimal | None]:
    """Steady weekly buying from the period's start: 1 tola at each Karachi week's first scheduled run's TT-bar sell
    plus packing while the cash put in by then buys one; (tolas, worth at tt_buy, average entry a tola)."""
    paid, n, weeks = Decimal(0), 0, set()
    for r in records:
        week, sell = karachi_date(r.as_of).isocalendar()[:2], _sell(r)
        if r.body.get("slot") != "event" and week not in weeks and sell is not None:
            weeks.add(week)
            if cash_in(p, r.as_of) - paid >= (each := sell + rules.packing_per_tola_pkr):
                paid, n = paid + each, n + 1
    return n, cash_in(p) - paid + n * tt_buy, paid / n if n else None


def summary(state: RunState, store: Any, rules: Rules) -> dict:
    """The ledger at the run's cutoff, of the current test period: its book and tt_buy (None when the TT-bar buy is
    missing, suspect or not read by this run); with a tt_buy, also net_worth, pnl (against the cash put in), hold
    (buy-and-hold's tolas, worth and average cost), weekly (steady weekly buying's tolas, worth and average entry) and
    the period with the headline."""
    base = rules
    current, rules, records = period(store, state.cutoff, base)
    book = book_of(records, rules)
    sell, buy = (o if o and rp.price_quote(o, state.cutoff.slot).status not in ("suspect", "failed") else None
                 for o in (rp.readable_latest(store, state, rp.TT_SERIES, s) for s in ("sell", "buy")))
    if buy is None:
        return {"book": book, "tt_buy": None}
    tt_buy, worth = Decimal(buy.value), book.net_worth(Decimal(buy.value))
    return {"book": book, "tt_buy": tt_buy, "net_worth": worth, "pnl": worth - rules.start_cash_pkr,
            "hold": hold(current, records, sell and Decimal(sell.value), tt_buy, base),
            "weekly": weekly(current, records, tt_buy, rules),
            "period": current, "headline": headline(store, state.cutoff, base)}


def lines(state: RunState, store: Any, rules: Rules) -> list[str]:
    """summary() as lines, against buy-and-hold."""
    s = summary(state, store, rules)
    book, tt_buy, avg = s["book"], s["tt_buy"], s["book"].average_cost()
    out = [f"Cash: {rp.fmt_rs(book.cash)}",
           f"Tolas held: {book.tolas}" + (f" (average cost {rp.fmt_rs(avg)} a tola)" if avg is not None else ""),
           f"Realised P&L: {rp.fmt_rs(book.realised, signed=True)}"]
    if tt_buy is None:
        return out + ["Unrealised P&L and net worth: not available (the TT-bar buy at the cutoff is missing, failed "
                      "or suspect)."]
    worth = s["net_worth"]
    out += [f"Unrealised P&L: {rp.fmt_rs(book.unrealised(tt_buy), signed=True)} (at the TT-bar buy "
            f"{rp.fmt_rs(tt_buy)})", f"Net worth: {rp.fmt_rs(worth)}"] + [
        x for x in [period_words(s["period"], s["headline"])] if x]
    if s["hold"] is None:
        return out
    n, value, entry = s["hold"]
    pct = ((worth - value) / value * 100).quantize(PAISA, ROUND_HALF_EVEN)
    return out + [f"Buy-and-hold: {rp.fmt_rs(value)} ({n} tola{'s' * (n != 1)} " + (
                      f"bought at {rp.fmt_rs(entry.quantize(Decimal(1)))} a tola, packing in)" if n else
                      "bought: the cash buys none)"),
                  f"Net worth vs buy-and-hold: {rp.fmt_rs(worth - value, signed=True)} "
                  f"({'+' if pct > 0 else ''}{pct}%)"]
