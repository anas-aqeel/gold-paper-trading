from __future__ import annotations

from decimal import Decimal as D

from goldpaper.config import RULES
from goldpaper.decision import ledger as lg

from kfixtures import NEXT_RUN_ID, PREV_RUN_ID, decide, full_run, make_state

START = lg.Book(D(1000000))
TT = "gold.pk.rwp.tt_bar.tola_24k"


def buy(book, n, tt_sell):
    assert lg.refusal(book, "BUY", n, D(tt_sell), RULES) is None
    return lg.apply(book, "BUY", n, n * (D(tt_sell) + RULES.packing_per_tola_pkr))


def sell(book, n, tt_buy):
    assert lg.refusal(book, "SELL", n, D(0), RULES) is None
    return lg.apply(book, "SELL", n, n * D(tt_buy))


def test_buy_then_sell_one_at_exact_rupees():
    b = buy(START, 2, 430000)                                       # 2 × (430,000 + 2,000 packing)
    assert (b.cash, b.tolas, b.cost, b.realised, b.average_cost()) == (D(136000), 2, D(864000), 0, D(432000))
    assert (b.unrealised(D(425000)), b.net_worth(D(425000))) == (D(-14000), D(986000))
    b = sell(b, 1, 440000)
    assert (b.cash, b.tolas, b.cost, b.realised, b.average_cost()) == (D(576000), 1, D(432000), D(8000), D(432000))
    assert (b.unrealised(D(440000)), b.net_worth(D(440000))) == (D(8000), D(1016000))


def test_refused_buy_and_sell_in_plain_english():
    assert lg.refusal(START, "BUY", 3, D(430000), RULES) == (
        "BUY 3 costs Rs 1,296,000: 3 × (TT-bar sell Rs 430,000 + Rs 2,000 packing), more than the cash of "
        "Rs 1,000,000. The most you can buy is 2.")
    one = buy(START, 1, 430000)
    assert lg.refusal(one, "SELL", 2, D(430000), RULES) == "You hold 1 tola, so you can't sell 2."
    assert lg.refusal(START, "SELL", 1, D(430000), RULES) == "You hold 0 tolas, so you can't sell 1."
    assert lg.refusal(START, "HOLD", 0, D(430000), RULES) is None and lg.apply(one, "HOLD", 0, D(0)) == one
    assert lg.refusal(lg.Book(D(849000)), "BUY", 2, D(424000), RULES).endswith(
        "The most you can buy is 1."), "849,000 // (424,000 + 2,000 packing)"


def test_a_partial_sell_takes_its_share_of_the_cost_to_the_paisa_half_even():
    b = buy(buy(buy(START, 1, 300000), 1, 301000), 1, 302001)        # cost 909,001: no whole-paisa average
    assert (b.cost, b.average_cost()) == (D(909001), D("303000.33"))
    b = sell(b, 1, 310000)                                           # takes 303,000.333… → 303,000.33
    assert (b.cost, b.realised, b.average_cost()) == (D("606000.67"), D("6999.67"), D("303000.34"))
    half = lg.apply(lg.Book(D(0), 2, D("606000.65")), "SELL", 1, D(0))
    assert half.cost == D("303000.33"), "303,000.325 takes 303,000.32: half-even, never half-up"
    three = lg.Book(D(0), 3, D("1000000.01"))                       # average 333,333.336… shown as 333,333.34
    assert three.unrealised(D(340000)) == D("19999.99"), "held × TT-bar buy − cost held, not the shown average"
    two = lg.apply(three, "SELL", 2, D(680000))                      # takes 666,666.67, not 2 × 333,333.34
    assert (two.cost, two.realised) == (D("333333.34"), D("13333.33"))
    b = sell(b, 2, 305000)                                           # the last tolas take the rest exactly
    assert (b.tolas, b.cost, b.average_cost(), b.realised) == (0, D(0), None, D(10999))
    assert b.cash == D(1000000) - D(909001) + D(920000) == D(1010999)


def test_net_worth_is_start_plus_realised_plus_unrealised_exactly():
    b, price = START, D(0)
    for action, n, price in [("BUY", 1, D("300000.01")), ("BUY", 2, D(301000)), ("SELL", 1, D("299999.99")),
                             ("HOLD", 0, D(305000)), ("BUY", 1, D(302500)), ("SELL", 2, D(310000)),
                             ("SELL", 1, D(290000))]:
        b = buy(b, n, price) if action == "BUY" else sell(b, n, price) if action == "SELL" else b
        assert b.net_worth(price) == D(1000000) + b.realised + b.unrealised(price), action
    assert b.tolas == 0 and b.cost == 0


def test_buy_and_hold_buys_what_the_cash_allows_at_the_first_sell():
    assert lg.benchmark(D(422156), D(420956), RULES) == (2, D(151688) + 2 * D(420956))   # = Rs 993,600
    assert lg.benchmark(D(330000), D(331000), RULES) == (3, D(1000000) - 3 * D(332000) + 3 * D(331000))


def test_the_ledger_is_folded_from_the_stored_decisions_at_the_cutoff(kstore, settings):
    """BUY 2 on Monday at the 27 Oct sample (TT-bar sell Rs 422,156), SELL 1 on Tuesday at a TT-bar buy of 430,000."""
    full_run(kstore, settings, run_id=PREV_RUN_ID, as_of="2026-10-26T13:00:00Z", decision=decide("BUY", 2))
    rig = full_run(kstore, settings, decision=decide("SELL", 1),
                   overrides={(TT, "buy"): "430000", (TT, "sell"): "431200"})
    records = lg.decisions(kstore.reader, rig.state.cutoff)
    assert [(r.body["action"], r.body["fill"]["amount"]) for r in records] == [("BUY", "848312.00"),
                                                                               ("SELL", "430000.00")]
    assert lg.book_of(records, RULES) == lg.Book(D("581688.00"), 1, D("424156.00"), D("5844.00"))
    assert lg.anchor(records) == D(422156)
    assert lg.summary(rig.state, kstore.reader, RULES) == {
        "book": lg.Book(D("581688.00"), 1, D("424156.00"), D("5844.00")), "tt_buy": D(430000),
        "net_worth": D(1011688), "pnl": D(11688), "first": D(422156), "hold": (2, D(1011688))}
    assert lg.lines(rig.state, kstore.reader, RULES) == [
        "Cash: Rs 581,688", "Tolas held: 1 (average cost Rs 424,156 a tola)", "Realised P&L: +Rs 5,844",
        "Unrealised P&L: +Rs 5,844 (at the TT-bar buy Rs 430,000)", "Net worth: Rs 1,011,688",
        "Buy-and-hold: Rs 1,011,688 (2 tolas bought at the TT-bar sell Rs 422,156 plus packing)",
        "Net worth vs buy-and-hold: Rs 0 (0.00%)"]
    other = make_state(run_id=NEXT_RUN_ID, as_of="2026-10-27T12:59:59Z").cutoff
    assert [r.body["action"] for r in lg.decisions(kstore.reader, other)] == ["BUY"], "stored after its cutoff: unseen"
    kstore.prices("2026-10-28T06:55:00Z", overrides={(TT, "buy"): "480000", (TT, "sell"): "481200"})  # > 10% off
    assert kstore.reader.latest_observation(TT, "buy").status == "suspect"
    suspect = make_state(run_id=NEXT_RUN_ID, as_of="2026-10-28T07:05:00Z")
    assert lg.summary(suspect, kstore.reader, RULES) == {"book": lg.book_of(records, RULES), "tt_buy": None}
    assert lg.lines(suspect, kstore.reader, RULES)[3:] == [
        "Unrealised P&L and net worth: not available (the TT-bar buy at the cutoff is missing, failed or suspect)."]
