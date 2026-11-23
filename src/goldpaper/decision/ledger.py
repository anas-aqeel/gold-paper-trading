"""The paper ledger (Q14), recomputed from the decision records readable at the cutoff: Rs 1,000,000 of paper cash
and 1-tola bars. BUY n pays n × (TT-bar sell + packing); SELL n is paid n × TT-bar buy and takes n / held of the cost
held (to the paisa, half-even; selling all that is held takes the rest), so net worth = start + realised + unrealised
exactly. Buy-and-hold buys as many tolas as the cash allows at the first decision's TT-bar sell and keeps them."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Sequence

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


def anchor(records: Sequence[StoredRecord]) -> Decimal | None:
    """The TT-bar sell the first decision saw (its market conditions: a HOLD has no fill)."""
    return next((Decimal(m["value"]) for r in records[:1] for m in r.body["market_conditions"]
                 if (m["name"], m["side"]) == (rp.TT_SERIES, "sell")), None)


def timing(store: Any, cutoff: Cutoff, rules: Rules) -> str:
    """The buying-timing score since the goal began: our buys' average cost a tola (packing in) against the average
    TT-bar sell plus packing over the same days (daily closes, from rules.goal_since to the cutoff)."""
    since = date.fromisoformat(rules.goal_since)
    buys = [d.body for d in decisions(store, cutoff) if d.body["action"] == "BUY" and karachi_date(d.as_of) >= since]
    days = [p.value for p in analysis.points(store, cutoff, "tt_bar_sell") if p.day >= since]
    if not buys or not days:
        return "Buying since " + fmt_day(since) + ": no purchase yet."
    n = sum(b["tolas"] for b in buys)
    paid = sum(Decimal(b["fill"]["amount"]) for b in buys) / n
    return (f"Bought {n} tola{'s' * (n != 1)} at average {rp.fmt_rs(paid.quantize(Decimal(1)))}; the average TT-bar "
            f"sell (+packing) over the same days was "
            f"{rp.fmt_rs((sum(days) / len(days) + rules.packing_per_tola_pkr).quantize(Decimal(1)))}.")


def summary(state: RunState, store: Any, rules: Rules) -> dict:
    """The ledger at the run's cutoff: its book and tt_buy (None when the TT-bar buy is missing, suspect or not read by
    this run); with a tt_buy, also net_worth, pnl (against the starting cash), first (buy-and-hold's TT-bar sell) and
    hold (buy-and-hold's tolas and value; None without a first)."""
    records = decisions(store, state.cutoff)
    book = book_of(records, rules)
    sell, buy = (o if o and rp.price_quote(o, state.cutoff.slot).status not in ("suspect", "failed") else None
                 for o in (rp.readable_latest(store, state, rp.TT_SERIES, s) for s in ("sell", "buy")))
    if buy is None:
        return {"book": book, "tt_buy": None}
    tt_buy, first = Decimal(buy.value), anchor(records) or (Decimal(sell.value) if sell else None)
    worth = book.net_worth(tt_buy)
    return {"book": book, "tt_buy": tt_buy, "net_worth": worth, "pnl": worth - rules.start_cash_pkr, "first": first,
            "hold": None if first is None else benchmark(first, tt_buy, rules)}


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
            f"{rp.fmt_rs(tt_buy)})", f"Net worth: {rp.fmt_rs(worth)}"]
    if s["hold"] is None:
        return out
    n, value = s["hold"]
    pct = ((worth - value) / value * 100).quantize(PAISA, ROUND_HALF_EVEN)
    return out + [f"Buy-and-hold: {rp.fmt_rs(value)} ({n} tola{'s' * (n != 1)} bought at the TT-bar sell "
                  f"{rp.fmt_rs(s['first'])} plus packing)",
                  f"Net worth vs buy-and-hold: {rp.fmt_rs(worth - value, signed=True)} "
                  f"({'+' if pct > 0 else ''}{pct}%)"]
