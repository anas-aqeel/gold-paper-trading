from __future__ import annotations

from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace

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
        "net_worth": D(1011688), "pnl": D(11688), "hold": (2, D(1011688), D(424156)),
        "weekly": (1, D(575844) + D(430000), D(424156)), "headline": D(11688), "period": {   # Stage 17
            "label": "1", "start": "2026-10-26T13:00:00Z", "cash": "1000000", "release": None, "added": []}}
    assert lg.lines(rig.state, kstore.reader, RULES) == [
        "Cash: Rs 581,688", "Tolas held: 1 (average cost Rs 424,156 a tola)", "Realised P&L: +Rs 5,844",
        "Unrealised P&L: +Rs 5,844 (at the TT-bar buy Rs 430,000)", "Net worth: Rs 1,011,688",
        "Buy-and-hold: Rs 1,011,688 (2 tolas bought at Rs 424,156 a tola, packing in)",
        "Net worth vs buy-and-hold: Rs 0 (0.00%)"][:5] + [
        "Test period 1 (from 26 Oct 2026); every period together: +Rs 11,688",
        "Buy-and-hold: Rs 1,011,688 (2 tolas bought at Rs 424,156 a tola, packing in)",
        "Net worth vs buy-and-hold: Rs 0 (0.00%)"]
    other = make_state(run_id=NEXT_RUN_ID, as_of="2026-10-27T12:59:59Z").cutoff
    assert [r.body["action"] for r in lg.decisions(kstore.reader, other)] == ["BUY"], "stored after its cutoff: unseen"
    kstore.prices("2026-10-28T06:55:00Z", overrides={(TT, "buy"): "480000", (TT, "sell"): "481200"})  # > 10% off
    assert kstore.reader.latest_observation(TT, "buy").status == "suspect"
    suspect = make_state(run_id=NEXT_RUN_ID, as_of="2026-10-28T07:05:00Z")
    assert lg.summary(suspect, kstore.reader, RULES) == {"book": lg.book_of(records, RULES), "tt_buy": None}
    assert lg.headline(kstore.reader, suspect.cutoff, RULES) == D(11688), "at the last usable buy, Rs 430,000"
    assert lg.lines(suspect, kstore.reader, RULES)[3:] == [
        "Unrealised P&L and net worth: not available (the TT-bar buy at the cutoff is missing, failed or suspect)."]


def test_a_test_period_keeps_its_own_book_and_the_headline_keeps_every_period(kstore, settings):
    """Stage 17: period 2 (Rs 500,000) begins after Monday's BUY 2: Tuesday's book counts from it, its P&L against
    its own cash; the headline adds period 1's result at its end (Rs 993,600 - Rs 1,000,000), so a fresh start
    never hides it. Period 1 runs from its first decision."""
    (first,) = lg.periods(kstore.reader, RULES, make_state(as_of="2026-10-26T12:00:00Z").cutoff)
    assert lg.period_words(first, D(0)) == "Test period 1 (no decision yet); every period together: Rs 0"
    full_run(kstore, settings, run_id=PREV_RUN_ID, as_of="2026-10-26T13:00:00Z", decision=decide("BUY", 2))
    kstore.writer.append_state("period", "2", {"label": "2", "start": "2026-10-27T00:00:00Z", "release": "x",
                                               "cash": "500000"})
    rig = full_run(kstore, settings, decision=decide("BUY", 1))
    c = rig.state.cutoff
    assert [(p["label"], p["start"]) for p in lg.periods(kstore.reader, RULES, c)] == [
        ("1", "2026-10-26T13:00:00Z"), ("2", "2026-10-27T00:00:00Z")]
    assert lg.book(kstore.reader, c, RULES) == lg.Book(D("75844.00"), 1, D("424156.00"))
    s = lg.summary(rig.state, kstore.reader, RULES)
    assert (s["pnl"], s["headline"]) == (D(-3200), D(-6400) + D(-3200)), "each at its end's TT-bar buy 420,956"
    assert lg.lines(rig.state, kstore.reader, RULES)[5] == ("Test period 2 (from 27 Oct 2026); every period together: "
                                                            "-Rs 9,600")
    assert lg.timing(kstore.reader, c, replace(RULES, goal_since="2026-10-01")).startswith(
        "Bought 1 tola at average Rs 424,156"), "this period's buy only, not period 1's two"


def _rec(at, sell=None, slot=None):
    """A decision as the ledger reads it: its time, the TT-bar sell it saw (None: not in its conditions), its slot."""
    return SimpleNamespace(as_of=at, body={"market_conditions": [{"name": TT, "side": "sell", "value": sell}] * bool(
        sell)} | ({"slot": slot} if slot else {}))


def test_steady_weekly_buying_takes_one_tola_at_each_weeks_first_scheduled_run():
    """Stage 17: while the cash put in by then buys one; an event run never counts; (tolas, worth, average entry)."""
    days = [_rec("2026-11-23T07:00:00Z", "400000", "event"), _rec("2026-11-23T13:00:00Z", "410000"),
            _rec("2026-11-24T07:00:00Z", "300000"), _rec("2026-11-30T07:00:00Z", "420000"),
            _rec("2026-12-07T07:00:00Z", "430000")]
    p = {"cash": "900000", "added": []}
    assert lg.weekly(p, days, D(420000), RULES) == (2, D(900000) - D(412000) - D(422000) + 2 * D(420000), D(417000))
    p = {"cash": "500000", "added": [{"at": "2026-12-01T00:00:00Z", "amount": "800000"}]}   # after week 49's run
    assert lg.weekly(p, days, D(420000), RULES) == (2, D(1300000) - D(844000) + 2 * D(420000), D(422000))


def test_buy_and_hold_pools_the_cash_left_with_each_added_cash_at_the_next_sell():
    """Added before the first decision: all of it at that sell (3 tolas, never 1 + 1 + 0); added later: with the cash
    left, at the first decision on or after it that saw a TT-bar sell; none: kept as cash; a period's cash that buys
    no tola: (0, cash, None)."""
    p = {"cash": "500000", "start": "2026-11-01T00:00:00Z", "added": [
        {"at": "2026-11-01T01:00:00Z", "amount": "500000"}, {"at": "2026-11-01T02:00:00Z", "amount": "300000"}]}
    assert lg.hold(p, [_rec("2026-11-02T07:00:00Z", "422156")], None, D(420956), RULES) == (
        3, D(1300000) - 3 * D(424156) + 3 * D(420956), D(424156))
    recs = [_rec("2026-11-02T07:00:00Z", "422156"), _rec("2026-11-03T07:00:00Z"), _rec("2026-11-04T07:00:00Z", "398000")]
    p = {"cash": "1000000", "start": "2026-11-02T07:00:00Z", "added": [{"at": "2026-11-02T08:00:00Z",
                                                                         "amount": "700000"}]}
    assert lg.hold(p, recs, None, D(400000), RULES) == (4, D(1700000) - 2 * D(424156) - 2 * D(400000) + 4 * D(400000),
                                                        (2 * D(424156) + 2 * D(400000)) / 4), "151,688 + 700,000 left"
    assert lg.hold(p, recs[:2], None, D(400000), RULES) == (2, D(851688) + 2 * D(400000), D(424156))
    assert lg.hold({"cash": "300000", "start": None, "added": []}, recs, None, D(400000), RULES) == (0, D(300000), None)


def test_added_cash_is_put_in_never_profit_and_the_benchmarks_invest_it_from_its_next_decision(kstore, settings):
    """The owner, 12 Dec: `goldpaper period add-cash` adds to the current period. Book and P&L count it as cash put
    in; buy-and-hold keeps it as cash until the first decision on or after it, then buys at that decision's TT-bar
    sell with the cash left."""
    full_run(kstore, settings, run_id=PREV_RUN_ID, as_of="2026-10-26T13:00:00Z", decision=decide("BUY", 2))
    kstore.writer.append_state("deposit", "2026-10-27T00:00:00Z", {"period": "1", "at": "2026-10-27T00:00:00Z",
                                                                   "amount": "500000", "release": "x"})
    before = make_state(run_id=NEXT_RUN_ID, as_of="2026-10-26T23:00:00Z").cutoff
    assert lg.periods(kstore.reader, RULES, before)[0]["added"] == [], "not yet added at that cutoff"
    rig = full_run(kstore, settings, decision=decide("BUY", 1), overrides={(TT, "buy"): "430000", (TT, "sell"): "431200"})
    c, s = rig.state.cutoff, lg.summary(rig.state, kstore.reader, RULES)
    records = lg.decisions(kstore.reader, c)
    assert lg.book(kstore.reader, c, RULES) == lg.Book(D("218488.00"), 3, D("1281512.00"))
    assert s["pnl"] == 3 * D(430000) + D(218488) - D(1500000) == s["headline"] == D(8488), "never profit"
    assert s["hold"] == (3, D(218488) + 3 * D(430000), D(1281512) / 3), "a tola at 27 Oct's 431,200 + packing"
    assert lg.hold(s["period"], records[:1], None, D(430000), RULES) == (
        2, D(151688) + D(500000) + 2 * D(430000), D(424156)), "no decision since it was added: kept as cash"
    assert lg.hold(s["period"], records, None, D(430000), RULES, by="2026-10-26T23:59:59Z") == (
        2, D(151688) + 2 * D(430000), D(424156)), "added after `by`: left out"
    assert lg.lines(rig.state, kstore.reader, RULES)[5] == (
        "Test period 1 (from 26 Oct 2026; Rs 500,000 added 27 Oct 2026); every period together: +Rs 8,488")
