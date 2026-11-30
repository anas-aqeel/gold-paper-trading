from __future__ import annotations

import functools
import re
from decimal import Decimal as D

import pytest

from goldpaper.config import RULES
from goldpaper.decision import ledger
from goldpaper.output import compose, notifier as nt
from goldpaper.output.compose import DISCLAIMER, MAX_CHARS
from goldpaper.records.write_tools import DRIVER, OBJECTION, SIGNALS, call
from goldpaper.timeutil import FrozenClock
from goldpaper.types import NewsItem, PriceQuote

from kfixtures import (RUN_AT, WEB_URL, answer, as_critic, costed, critique, decide, fetched, level, objection, ok,
                       reasoned, view)

LINK = re.compile(r"https?://|www\.", re.I)
SLOT = "2026-11-11T13:00:00Z"              # Wed 11 Nov 2026, 18:00 PKT: the BUY run of the owner's example
TT = "gold.pk.rwp.tt_bar.tola_24k"


@pytest.fixture
def msg_clock() -> FrozenClock:
    return FrozenClock("2026-11-11T13:30:00Z")   # 18:30 PKT, when the 18:00 run's message goes out


def _quote(side: str, value: str, at: str = SLOT) -> PriceQuote:
    return PriceQuote(observation_id=f"obs_01M5Z7ZZZZ000000000000000{1 + (side == 'buy')}", name=TT, side=side,
                      value=value, unit="PKR/tola", source_id="src_pakgold", observed_at=at, status="unverified")


QUOTES = [_quote("sell", "426584.0000"), _quote("buy", "425384.0000")]
REASON = ("(Illustrative) World gold should rise over the months while the rupee holds. The main risk is a firmer "
          "rupee this week.")


def _decision(action: str = "BUY", tolas: int = 1, **extra) -> dict:
    """What compose reads of a decision@1 body: BUY filled at the TT-bar sell plus packing, SELL at the TT-bar buy."""
    price, packing = ("426584.00", "2000.00") if action == "BUY" else ("425384.00", "0.00")
    fill = None if action == "HOLD" else {"price": price, "packing_per_tola": packing,
                                          "amount": str(tolas * (D(price) + D(packing)))}
    return {"action": action, "tolas": tolas, "fill": fill, "as_of": "2026-11-11T13:05:00Z", "reason": REASON} | extra


RUPEE_FIRMS = "(Illustrative) A firmer rupee after the IMF review."
GOLD_UP = "(Illustrative) World gold back above $4,100."
DRIVERS = [{"finding_id": "fnd_rupee", "title": "(Illustrative) The rupee firms on IMF inflows",
            "extensions": {DRIVER: {"rupees_per_tola": "-4700"}}},
           {"finding_id": "fnd_dollar", "title": "(Illustrative) The dollar weakens after the Fed",
            "extensions": {DRIVER: {"rupees_per_tola": "3274"}}}]
HORIZONS = [   # a final view@1's views: days and weeks down on the rupee, months up on the dollar
    {"horizon": "days", "call": "down", "chances": {"up": "0.25", "flat": "0.32", "down": "0.43"},
     "drivers": ["fnd_rupee"], "what_would_change": [RUPEE_FIRMS]},
    {"horizon": "weeks", "call": "down", "chances": {"up": "0.3", "flat": "0.27", "down": "0.43"},
     "drivers": ["fnd_rupee", "fnd_dollar"], "what_would_change": [RUPEE_FIRMS]},
    {"horizon": "months", "call": "up", "chances": {"up": "0.52", "flat": "0.28", "down": "0.2"},
     "drivers": ["fnd_dollar"], "what_would_change": [GOLD_UP]}]


def _level(action: str, tolas: int | str, price: int, now: int, reason: str = "(Illustrative) the case holds") -> dict:
    """A stored level: BUY on the TT-bar sell, SELL on the TT-bar buy."""
    return {"action": action, "tolas": tolas, "price": f"{price}.00", "reason": reason,
            "board": {"series": TT, "side": "sell" if action == "BUY" else "buy"},
            "crosses": "above" if price > now else "below", "distance": f"{price - now}.00", "board_now": f"{now}.00"}


BUY_DIP = _level("BUY", 1, 418200, 426584, "(Illustrative) the dip comes with a weaker dollar")
EXIT = _level("SELL", "all", 408000, 425384, "(Illustrative) the rupee keeps firming and a further fall looks bigger "
                                             "than a recovery")
C3, C1 = ("fnd_c3", "C3", "major"), ("fnd_c1", "C1", "blocking")


def _critique(*objections: tuple[str, str, str], as_of: str = SLOT) -> dict:
    return {"as_of": as_of, "findings": [{"finding_id": i, "extensions": {OBJECTION: {"check": c, "severity": s}}}
                                         for i, c, s in objections]}


CHANGED = "(Illustrative) The rupee firmed after the noon run."
PLAN = "(Illustrative) Wait for Rs 418,200 on a weaker dollar, then buy 1 tola."
THESIS = {"call": "(Illustrative) The rupee firms this week, then the dollar's slide lifts the bar.",
          "confidence": "0.6", "by": "2026-12-15", "wrong_if": "(Illustrative) The IMF review slips."}
CALL = ("Our call: (Illustrative) The rupee firms this week, then the dollar's slide lifts the bar (60% by 15 Dec "
        "2026; wrong if (Illustrative) The IMF review slips).")


def _final(levels=(BUY_DIP, EXIT), answers=({"objection": "fnd_c3", "verdict": "accept"},), **signals) -> dict:
    """What compose reads of a final view@1 (Stage 14: with its call and plan)."""
    return {"opinion_stage": "final", "findings": DRIVERS, "views": HORIZONS, "extensions": {SIGNALS: {
        "levels": list(levels), "answers": list(answers), "changed": CHANGED, "plan_summary": PLAN,
        "thesis": THESIS} | signals}}


def _account(cash: str, tolas: int, cost: str, hold=(2, "983848"), tt_buy: str | None = "425384") -> dict:
    """ledger.summary() as it is after the decision."""
    book = ledger.Book(D(cash), tolas, D(cost))
    if tt_buy is None:
        return {"book": book, "tt_buy": None}
    worth = book.net_worth(D(tt_buy))
    return {"book": book, "tt_buy": D(tt_buy), "net_worth": worth, "pnl": worth - RULES.start_cash_pkr,
            "hold": (hold[0], D(hold[1]))}


FED_URL = "https://www.example.org/illustrative/fed-statement.html"
WEB = [   # snapshot.web entries as the web log writes them
    {"at": "2026-11-11T13:01:00Z", "tool": "WebSearch", "input": "gold trend https://example.org/q three months",
     "result_hash": "sha256:" + "0" * 64, "urls": ["https://example.org/illustrative/gold-weekly"]},
    {"at": "2026-11-11T13:02:00Z", "tool": "WebFetch", "input": FED_URL, "result_hash": "sha256:" + "1" * 64,
     "urls": [FED_URL]},
    {"at": "2026-11-11T13:03:00Z", "tool": "WebFetch", "input": "https://example.net/illustrative/blocked",
     "result_hash": None, "urls": ["https://example.net/illustrative/blocked"], "error": "HTTP 403"}]


def _news(title: str, source_id: str = "src_brecorder") -> NewsItem:
    return NewsItem(item_id="nws_01M5Z80K90E4M2JBPP4EF0ZKYE", source_id=source_id, feed_id="feed_brecorder_markets",
                    fixed_id="1", version=1, fingerprint="sha256:" + "2" * 64, title=title,
                    url="https://example.org/illustrative/news", published_at=None, modified_at=None,
                    fetched_at="2026-11-11T11:00:00Z", available_at="2026-11-11T11:00:00Z")


NEWS = [_news("(Illustrative) Gold price falls by Rs1,300 per tola https://example.org/x")]


def _message(clock, action="BUY", tolas=1, account=None, levels=(BUY_DIP, EXIT), critiques=(_critique(C3),),
             answers=({"objection": "fnd_c3", "verdict": "accept"},), prices=QUOTES, slot=SLOT, decision=None,
             signals=None, **kw):
    return compose.run_message(decision=_decision(action, tolas, **(decision or {})),
                               views=[_final(levels, answers, **(signals or {}))], critiques=list(critiques),
                               prices=prices,
                               account=account or _account("571416", 1, "428584"), slot=slot, clock=clock, web=WEB,
                               news=NEWS, **kw)


AT_BUY = "At Rs 418,200 (TT-bar sell, now Rs 426,584): we re-decide; we'd buy 1 tola{} only if (Illustrative) the " \
    "dip comes with a weaker dollar."
BUY_MORE, BUY_ONE = AT_BUY.format(" more"), AT_BUY.format("")
SELL_ALL = ("At Rs 408,000 (TT-bar buy, now Rs 425,384): we re-decide; we'd sell all only if (Illustrative) the rupee "
            "keeps firming and a further fall looks bigger than a recovery.")
# a BUY leans on months, the first called up
MONTHS_FIRST = ["", "Would act differently if:", f"- {GOLD_UP}", f"- {RUPEE_FIRMS}"]
DAYS_FIRST = ["", "Would act differently if:", f"- {RUPEE_FIRMS}", f"- {GOLD_UP}"]
SOLD = ["", "If you sell at Rs 408,000: -Rs 20,584 on your 1 tola. Break-even: Rs 428,584 (TT-bar buy)."]
ONE_TOLA = ["", "ACCOUNT", "  Cash          Rs 571,416", "  Gold          1 tola (cost Rs 428,584)",
            "  Net worth     Rs 996,800   (P&L -Rs 3,200)",
            "  vs holding    +Rs 12,952 ahead of simply holding 2 tolas"]
PRICES = "Prices: pakgold.net, 6:00 PM PKT (sell 426,584 / buy 425,384)."
CRITIC = f"Critic: 1 objection, 1 accepted. {DISCLAIMER}"
ROUTINE = ["Watching for: no wake-ups set."]


def _layout(subject: str, top: list[str], levels: list[str], change: list[str], sold: list[str],
            account: list[str], prices: str = PRICES, critic: str = CRITIC, watching: list[str] = ROUTINE
            ) -> list[str]:
    """The approved layout of plain instructions; every case shares the why, the call, the change and the outlook of
    the view above; a BUY's or SELL's Do: line is followed by the plan (a wait's Do: is the plan)."""
    top = [x for t in top for x in ([t, f"Plan: {PLAN}"] if t.startswith(("Do: buy", "Do: sell")) else [t])]
    return [subject, "", *top, *levels,
            "Why: (Illustrative) World gold should rise over the months while the rupee holds. The main risk is a "
            "firmer rupee this week.", CALL, f"Changed since the last run: {CHANGED}", "",
            "Next few days: slightly more likely down (43%) — (Illustrative) The rupee firms on IMF inflows.",
            "Next few weeks: slightly more likely down (43%) — (Illustrative) The rupee firms on IMF inflows.",
            "Next few months: more likely up (52%) — (Illustrative) The dollar weakens after the Fed.",
            *change, "", *watching, *sold, *account,
            "", "---", prices,
            "Sources: Business Recorder ((Illustrative) Gold price falls by Rs1,300 per…); "
            "example.org (fed statement).",
            critic]


def test_an_up_down_tie_reads_about_even_and_little_change_needs_flat_largest():
    """Review (Stage 8): an up/down tie is called flat, but the owner reads it as even, not as little change."""
    def words(up, flat, down):
        ch = {"up": up, "flat": flat, "down": down}
        return compose._chances({"call": call(ch), "chances": ch})
    assert words("0.45", "0.10", "0.45") == "about even (up 45%, down 45%)"
    assert words("0.3", "0.4", "0.3") == words("0.4", "0.4", "0.2") == "probably little change (40%)"
    assert words("0.5", "0.2", "0.3") == "slightly more likely up (50%)"


def _common_checks(text: str) -> None:
    assert text.endswith(DISCLAIMER)
    assert len(text) <= MAX_CHARS
    assert not LINK.search(text), "links are cut"
    assert not re.search(r"[*_`~]{2}|^#", text, re.M), "plain text: no markdown"


def test_the_owners_buy_example_line_by_line(msg_clock):
    """The approved shape, filled from the BUY run of Wed 11 Nov, 18:00 PKT."""
    n = _message(msg_clock)
    assert n.kind == "run" and n.priority == "normal" and n.dedupe_key == f"run:{SLOT}"
    assert n.created_at == "2026-11-11T13:30:00Z" and n.msg_id.startswith("msg_")
    buy = _layout("BUY 1 TOLA NOW · Wed 11 Nov, 6 PM · paper",
                  ["Do: buy 1 tola: Rs 426,584 + Rs 2,000 packing = Rs 428,584."], [BUY_MORE, SELL_ALL], MONTHS_FIRST,
                  SOLD, ONE_TOLA)
    assert n.text.splitlines() == buy
    _common_checks(n.text)
    skill = "days, final: mean Brier 0.380, log score -0.693 (1 scored); skill over the base rate 0.12 (1 with one)"
    scored = _message(msg_clock, score=skill).text.splitlines()
    assert scored == buy[:-5] + ["", f"Score: {skill}"] + buy[-5:], "one score line before the footer, once scored"
    weekly = ["Specialists: 12 of 40 scored 7-day views before keep-or-drop."]
    asked = {"finding_id": "fnd_01M5Z80K90M4Y44N9C69NTYZYP", "extensions": {"specialist/tool_request@1": {
        "name": "cot_net_long", "purpose": "(Illustrative) Managed money's net long in gold futures."}}}
    more = _message(msg_clock, score=skill, weekly=weekly, tool_requests=[("macro", asked)]).text.splitlines()
    assert more == buy[:-5] + [
        "", f"Score: {skill}", *weekly, "",
        "TOOL REQUESTS (to have one built, send its id to your developer; nothing runs until then)",
        "  macro asks for cot_net_long (fnd_01M5Z80K90M4Y44N9C69NTYZYP): (Illustrative) Managed money's net long in "
        "gold futures."] + buy[-5:], \
        "the week's first review adds the specialists' lines; a run's new tool requests come last"


def test_the_gate_g_report_line_by_line(msg_clock):
    n = compose.gate_report([
        ("The critic", True, "Critic: (its line). It was rewritten."),
        ("Weekly use", False, "Phase 2 uses 24.0% of the weekly budget; the specialists need about 2.5× that, "
                              "60.0%; it must stay under 60%, where runs start cutting back.")], clock=msg_clock)
    assert n.kind == "report" and n.text.splitlines() == [
        "Gate G: 1 of 2 conditions met (Wed 11 Nov, 6:30 PM)", "",
        "- The critic: met. (its line). It was rewritten.",
        "- Weekly use: not met. Phase 2 uses 24.0% of the weekly budget; the specialists need about 2.5× that, 60.0%; "
        "it must stay under 60%, where runs start cutting back.", "",
        "Brier: 0 perfect, 2 worst, lower is better. Skill: above 0 beats past frequencies alone. 40 views detect only "
        "large differences.",
        "Go switches the specialists on (Stage 4: news and voices, 2 live weeks); no-go stays on Phase 2. Your call.",
        DISCLAIMER]


@pytest.mark.parametrize("action, tolas, account, levels, layout", [
    ("HOLD", 0, _account("571416", 1, "428584"), (BUY_DIP, EXIT), _layout(
        "WAIT · Wed 11 Nov, 6 PM · paper", [f"Do: {PLAN}"], [BUY_MORE, SELL_ALL],
        DAYS_FIRST, SOLD, ONE_TOLA)),
    ("HOLD", 0, _account("1000000", 0, "0", hold=(2, "993600")), (BUY_DIP,), _layout(
        "WAIT · Wed 11 Nov, 6 PM · paper", [f"Do: {PLAN}"], [BUY_ONE], DAYS_FIRST, [],
        ["", "ACCOUNT", "  Cash          Rs 1,000,000", "  Gold          0 tolas",
         "  Net worth     Rs 1,000,000   (P&L Rs 0)", "  vs holding    +Rs 6,400 ahead of simply holding 2 tolas"])),
    ("SELL", 2, _account("1002456", 0, "0", hold=(2, "1004956")), (BUY_DIP,), _layout(
        "SELL 2 TOLAS · Wed 11 Nov, 6 PM · paper", ["Do: sell 2 tolas at Rs 425,384 each = Rs 850,768."], [BUY_ONE],
        DAYS_FIRST, [],                                          # nothing held: no 'if you sell'
        ["", "ACCOUNT", "  Cash          Rs 1,002,456", "  Gold          0 tolas",
         "  Net worth     Rs 1,002,456   (P&L +Rs 2,456)", "  vs holding    -Rs 2,500 behind simply holding 2 tolas"])),
])
def test_hold_with_tolas_hold_in_cash_and_sell_line_by_line(msg_clock, action, tolas, account, levels, layout):
    t = _message(msg_clock, action, tolas, account, levels).text
    assert t.splitlines() == layout
    _common_checks(t)


def test_an_event_run_line_by_line(msg_clock):
    """Marked EVENT, at its own cutoff (18:03), with what the hourly check saw; its slot keys the message."""
    moved = "The TT-bar buy moved -2.15% since the 11 Nov 2026, 12:00 PKT run's cutoff: Rs 434,700 to Rs 425,384."
    n = _message(msg_clock, "SELL", 1, _account("568216", 1, "428584", hold=(2, "993600")), slot="2026-11-11T12:58:00Z",
                 decision={"as_of": "2026-11-11T13:03:00Z"},
                 trigger={"at": SLOT, "items": [{"kind": "move", "text": moved, "ids": []}]})
    assert n.dedupe_key == "run:2026-11-11T12:58:00Z" and n.text.splitlines() == _layout(
        "EVENT · SELL 1 TOLA · Wed 11 Nov, 6:03 PM · paper",
        [f"Started by the hourly check: {moved}", "Do: sell 1 tola at Rs 425,384 = Rs 425,384."], [BUY_MORE, SELL_ALL],
        DAYS_FIRST, SOLD, ["", "ACCOUNT", "  Cash          Rs 568,216", "  Gold          1 tola (cost Rs 428,584)",
                           "  Net worth     Rs 993,600   (P&L -Rs 6,400)",
                           "  vs holding    Rs 0 ahead of simply holding 2 tolas"])


def test_a_contested_decision_names_what_the_final_rejected(msg_clock):
    """A rejected major leaves the decision contested; a rejected blocking one at the cap; a minor is not named."""
    t = _message(msg_clock, critiques=[_critique(C1, C3, ("fnd_c11", "C11", "minor"))], answers=[
        {"objection": "fnd_c1", "verdict": "reject"}, {"objection": "fnd_c3", "verdict": "reject"}],
        decision={"contested": True}).text
    assert t.splitlines()[-1] == ("Critic: 3 objections, 0 accepted; rejected: a source that does not say this "
                                  f"(blocking), a missed driver (major). {DISCLAIMER}")


def test_a_check_keeps_the_name_it_had_when_its_critique_was_stored(msg_clock):
    """Review (Stage 14): C8 (the waiting cost miscounted) and C6 (a sell) were other checks before the buying goal:
    an older critique's objections keep their old names."""
    c8 = [("fnd_c8", "C8", "major"), ("fnd_c6", "C6", "major")]
    rejected = [{"objection": "fnd_c8", "verdict": "reject"}, {"objection": "fnd_c6", "verdict": "reject"}]
    lines = [_message(msg_clock, critiques=[_critique(*c8, as_of=at)], answers=rejected).text.splitlines()[-1]
             for at in ("2026-11-23T18:59:59Z", "2026-11-23T19:00:00Z")]   # 24 Nov starts at 19:00 UTC
    assert lines == [f"Critic: 2 objections, 0 accepted; rejected: {words}. {DISCLAIMER}" for words in (
        "the gain does not beat the costs (major), selling after a quick rise (major)",
        "the waiting cost miscounted (major), a sell under a buying goal (major)")]


def test_a_blank_plan_or_a_bad_call_date_never_breaks_the_email(msg_clock, caplog):
    """Review (Stage 14): a plan of spaces leaves the wait's own Do: line and no empty Plan: line; a call whose `by`
    is no date (stored before code checked it) is left out, with a log line, and the email still goes."""
    wait = _message(msg_clock, "HOLD", 0, account=_account("1000000", 0, "0"), signals={"plan_summary": "  \n "})
    buy = _message(msg_clock, signals={"plan_summary": " ", "thesis": THESIS | {"by": "2026-11-31"}}).text
    assert wait.text.splitlines()[2] == "Do: wait for a better entry."
    assert "Plan:" not in buy and "Our call" not in buy and "the call's by '2026-11-31' is no date" in caplog.text
    assert compose.headline({"action": "HOLD", "fill": None, "tolas": 0}, "\t") == ("WAIT", "wait for a better entry.")


def test_the_next_dated_event_follows_the_do_line_in_both_styles(msg_clock):
    """Stage 16: the playbook's first event, its two branches in plain words, after the Do: (and Plan:) line; 30 Nov:
    each with its chance (an older view's without)."""
    cpi = {"event": "US CPI for November", "at": "2026-11-25T13:30:00Z", "evidence": ["x"], "branches": [
        {"when": "CPI hotter than expected", "gold": "down", "we_do": "we buy at Rs 374,000.", "chance": "0.30"},
        {"when": "Cooler", "gold": "up", "we_do": "we hold.", "chance": "0.70"}]}
    later = cpi | {"event": {"name": "US jobs", "at": "x"}, "at": "2026-12-04T13:30:00Z"}
    m = _message(msg_clock, signals={"playbook": [later, cpi]})
    nxt = ("Next: 25 Nov 6:30 PM US CPI for November: CPI hotter than expected (30%) → we buy at Rs 374,000 | Cooler "
           "(70%) → we hold.")   # the branch as written: an acronym keeps its case; branches split by |
    old = cpi | {"branches": [{k: x for k, x in b.items() if k != "chance"} for b in cpi["branches"]]}
    assert compose.next_line({"playbook": [old]}) == [nxt.replace(" (30%)", "").replace(" (70%)", "")]
    assert m.text.splitlines()[2:5] == ["Do: buy 1 tola: Rs 426,584 + Rs 2,000 packing = Rs 428,584.", f"Plan: {PLAN}",
                                        nxt]
    assert compose.short(m, DESK).text.splitlines() == [
        "BUY 1 TOLA NOW · Wed 11 Nov, 6 PM · paper", "", "Do: buy 1 tola: Rs 426,584 + Rs 2,000 packing = Rs 428,584.",
        nxt, DESK, DISCLAIMER]
    assert not [x for x in _message(msg_clock).text.splitlines() if x.startswith("Next:")], "none without a playbook"
    risky = _message(msg_clock, signals={"biggest_risk": "(Illustrative) A hot print pushes gold lower."})
    full = risky.text.splitlines()
    assert full[full.index(next(x for x in full if x.startswith("Why: "))) + 1] == (
        "Risk: (Illustrative) A hot print pushes gold lower."), "fix 0.9.4: the risk stays in the full email"
    assert "Risk:" not in compose.short(risky, DESK).text, "the short style keeps its one line"


def test_a_missing_tt_bar_buy_leaves_net_worth_not_available(msg_clock):
    t = _message(msg_clock, account=_account("571416", 1, "428584", tt_buy=None), prices=QUOTES[:1]).text
    assert t.splitlines() == _layout(
        "BUY 1 TOLA NOW · Wed 11 Nov, 6 PM · paper",
        ["Do: buy 1 tola: Rs 426,584 + Rs 2,000 packing = Rs 428,584."], [BUY_MORE, SELL_ALL], MONTHS_FIRST, SOLD,
        ONE_TOLA[:4] + ["  Net worth     not available (the TT-bar buy at the cutoff is missing, failed or suspect)"],
        prices="Prices: pakgold.net, 6:00 PM PKT (sell 426,584 / buy not available).")


@pytest.mark.parametrize("levels, shown, sold", [
    ((BUY_DIP,), [BUY_MORE],
     "If you sell at Rs 425,384 (now): -Rs 3,200 on your 1 tola."),
    ((_level("SELL", 1, 440000, 425384), EXIT, _level("SELL", 1, 412000, 425384)),
     ["At Rs 440,000 (TT-bar buy, now Rs 425,384): we re-decide; we'd sell 1 tola only if (Illustrative) the case "
      "holds.", SELL_ALL, "At Rs 412,000 (TT-bar buy, now Rs 425,384): we re-decide; we'd sell 1 tola only if "
                          "(Illustrative) the case holds.",
      "No buy level: (Illustrative) the evidence favours a recovery; hold through dips."],   # we only buy
     "If you sell at Rs 412,000: -Rs 16,584 on your 1 tola."),     # the highest SELL level below the TT-bar buy
])
def test_what_selling_would_gain_or_lose_at_the_highest_sell_level_below_else_now(msg_clock, levels, shown, sold):
    signals = {"no_level": "(Illustrative) the evidence favours a recovery; hold through dips."}
    assert _message(msg_clock, levels=levels, signals=signals).text.splitlines() == _layout(
        "BUY 1 TOLA NOW · Wed 11 Nov, 6 PM · paper",
        ["Do: buy 1 tola: Rs 426,584 + Rs 2,000 packing = Rs 428,584."], shown, MONTHS_FIRST,
        ["", f"{sold} Break-even: Rs 428,584 (TT-bar buy)."], ONE_TOLA)


def test_two_tolas_bought_show_the_sum_and_a_view_with_no_levels_says_why(msg_clock):
    t = _message(msg_clock, tolas=2, levels=(), signals={
        "no_level": "(Illustrative) The evidence favours a recovery; hold through dips."}).text.splitlines()
    assert t[:5] == ["BUY 2 TOLAS NOW · Wed 11 Nov, 6 PM · paper", "",
                     "Do: buy 2 tolas: 2 × (Rs 426,584 + Rs 2,000 packing) = Rs 857,168.", f"Plan: {PLAN}",
                     "No buy level: (Illustrative) The evidence favours a recovery; hold through dips."]


def test_sources_are_the_first_four_outlets_with_a_topic_no_searches_or_links(msg_clock):
    news = [_news("(Illustrative) Gold firms in Karachi"), _news("(Illustrative) A second story, same outlet"),
            _news("(Illustrative) Remittances rise", "src_app")]
    web = WEB + [{"tool": "WebFetch", "input": u} for u in (
        "https://example.org/illustrative/other-page", "https://example.com/markets/262303668-gold_rally+2026/",
        "https://example.net/a", "https://example.info/b")]
    t = compose.run_message(decision=_decision(), views=[_final()], critiques=[_critique(C3)], prices=QUOTES,
                            account=_account("571416", 1, "428584"), slot=SLOT, clock=msg_clock, web=web,
                            news=news).text
    assert t.splitlines()[-2] == ("Sources: Business Recorder ((Illustrative) Gold firms in Karachi); Associated Press "
                                  "of Pakistan ((Illustrative) Remittances rise); example.org (fed statement); "
                                  "example.com (gold rally 2026).")
    no_reading = compose.run_message(decision=_decision(), views=[_final()], critiques=[], prices=QUOTES,
                                     account=_account("571416", 1, "428584"), slot=SLOT, clock=msg_clock).text
    assert no_reading.splitlines()[-2:] == ["Sources: only the stored prices and news.",
                                            f"Critic: 0 objections, 0 accepted. {DISCLAIMER}"]


def test_two_runs_a_day_are_two_messages(msg_clock):
    noon = "2026-11-11T07:00:00Z"
    a = _message(msg_clock, "HOLD", 0, slot=noon, decision={"as_of": "2026-11-11T07:05:00Z"})
    b = compose.no_decision_message(slot=SLOT, label="data", reason="x", failed_data=[], ledger_lines=[],
                                    clock=msg_clock)
    c = _message(msg_clock)
    assert [m.dedupe_key for m in (a, b, c)] == [f"run:{noon}", f"no_decision:{SLOT}", f"run:{SLOT}"]
    assert [m.text.splitlines()[0] for m in (a, b, c)] == [
        "WAIT · Wed 11 Nov, 12 PM · paper", "NO DECISION · Wed 11 Nov, 6 PM · data",
        "BUY 1 TOLA NOW · Wed 11 Nov, 6 PM · paper"]


@pytest.mark.parametrize("words", ["(Illustrative) World gold firmed. The rupee is the risk.",
                                   "(Illustrative) World gold https://example.org/chart firmed. The rupee is the risk.",
                                   "(Illustrative) World gold goldrates.pk/offer firmed. The rupee is the risk."])
def test_the_models_own_words_are_kept_whole_with_links_cut(msg_clock, words):
    t = _message(msg_clock, decision={"reason": words}).text
    assert "\nWhy: (Illustrative) World gold firmed. The rupee is the risk.\n" in t
    _common_checks(t)


def test_a_long_run_message_is_shortened_but_keeps_its_footer(msg_clock):
    levels = [_level("BUY", 1, 418200 - i, 426584) for i in range(200)]
    t = _message(msg_clock, levels=levels).text
    assert len(t) <= MAX_CHARS and t.startswith("BUY 1 TOLA NOW · Wed 11 Nov, 6 PM · paper\n")
    assert t.endswith("\n(Message shortened to fit.)\n---\n" + "\n".join(_layout("", [], [], [], [], [])[-3:]))
    _common_checks(t)


def test_a_no_decision_data_message_line_by_line(msg_clock):
    n = compose.no_decision_message(slot=SLOT, label="data", reason="The price data was missing, failed or "
                                                                    "suspect, so no session was started.",
                                    failed_data=["TT-bar sell: failed, last read 15:40 PKT",
                                                 "TT-bar buy: suspect, 12% from parity"],
                                    ledger_lines=["Cash: Rs 1,000,000", "Tolas held: 0"], clock=msg_clock)
    assert n.kind == "no_decision" and n.dedupe_key == f"no_decision:{SLOT}"
    assert n.text.splitlines() == [
        "NO DECISION · Wed 11 Nov, 6 PM · data", "",           # the subject; the body as before
        "Wed 11 Nov 2026, 18:00 run: no decision (data).",
        "Why: The price data was missing, failed or suspect, so no session was started.",
        "", "Data that failed:", "- TT-bar sell: failed, last read 15:40 PKT", "- TT-bar buy: suspect, 12% from parity",
        "", "Balance sheet:", "- Cash: Rs 1,000,000", "- Tolas held: 0", "", DISCLAIMER]
    _common_checks(n.text)


@pytest.mark.parametrize("reason,why", [("The session ended\nwithout a decision.",
                                         "Why: The session ended without a decision."),
                                        ("", "Why: No reason was recorded.")])
def test_no_decision_reasons(msg_clock, reason, why):
    t = compose.no_decision_message(slot=SLOT, label="agent", reason=reason, failed_data=[], ledger_lines=[],
                                    clock=msg_clock).text
    assert t.splitlines()[:4] == ["NO DECISION · Wed 11 Nov, 6 PM · agent", "",
                                  "Wed 11 Nov 2026, 18:00 run: no decision (agent).", why]
    assert "Data that failed" not in t
    _common_checks(t)


DESK = "http://desk.example.org:8787/"


def test_short_style_is_the_subject_one_line_and_the_dashboard_link(msg_clock, tmp_path):
    """[notifier] style short (Stage 9): a run, a no-decision, an event check and an alert are one line plus the link
    and (but for an alert) the disclaimer; the subject stays whole; a test email or the Gate G report stays whole."""
    run = compose.short(_message(msg_clock), DESK)
    assert run.text.splitlines() == ["BUY 1 TOLA NOW · Wed 11 Nov, 6 PM · paper", "",
                                     "Do: buy 1 tola: Rs 426,584 + Rs 2,000 packing = Rs 428,584.", DESK, DISCLAIMER]
    held = compose.short(_message(msg_clock, "HOLD", 0, account=_account("1000000", 0, "0")), DESK)
    assert held.text.splitlines() == ["WAIT · Wed 11 Nov, 6 PM · paper", "", f"Do: {PLAN}", DESK, DISCLAIMER]
    none = compose.short(compose.no_decision_message(slot=SLOT, label="data", reason="The prices were suspect.",
                                                     failed_data=[], ledger_lines=[], clock=msg_clock), DESK)
    assert none.text.splitlines() == ["NO DECISION · Wed 11 Nov, 6 PM · data", "", "Why: The prices were suspect.",
                                      DESK, DISCLAIMER]
    fired = [{"kind": "move", "text": "The TT-bar buy moved +2.15%."}, {"kind": "wake_up", "text": "CPI came.",
                                                                       "reason": "a hot CPI hurts gold"}]
    event = compose.short(compose.event_alert(fired, None, clock=msg_clock, key="k"), DESK)
    assert event.text.splitlines() == ["Event check, 11 Nov 2026, 18:30 PKT: 2 new triggers.", "",
                                       "The TT-bar buy moved +2.15%. CPI came because a hot CPI hurts gold.", DESK,
                                       DISCLAIMER]
    alert = compose.short(compose.alert_message(key="k", text="The writer is down.", cleared=False, clock=msg_clock),
                          DESK)
    assert alert.text.splitlines() == ["Alert: The writer is down.", "", DESK] and alert.priority == "high"
    gate = compose.gate_report([("Views", True, "40 scored")], clock=msg_clock)
    assert compose.short(gate, DESK) is gate
    queued = nt.OutboxNotifier(tmp_path, msg_clock, functools.partial(compose.short, link=DESK))
    queued.send(_message(msg_clock))
    (text,) = [f.read_text() for f in (tmp_path / "queue").glob("*.txt")]
    assert text.endswith(f"{DESK}\n{DISCLAIMER}\n") and len(text.splitlines()) == 5


def test_alert_and_all_clear_share_the_key(msg_clock):
    a = compose.alert_message(key="tt_bar_age", text="TT-bar price is 50 minutes old (limit 35 minutes).",
                              cleared=False, clock=msg_clock)
    assert a.kind == "alert" and a.priority == "high" and a.dedupe_key == "tt_bar_age"
    assert a.text == ("Alert: TT-bar price is 50 minutes old (limit 35 minutes).\n"
                      "Since 11 Nov 2026, 18:30 PKT. You will get another message when it clears.")
    msg_clock.advance(minutes=15)
    c = compose.alert_message(key="tt_bar_age", text="TT-bar price is fresh again.", cleared=True, clock=msg_clock)
    assert c.kind == "alert_cleared" and c.priority == "normal" and c.dedupe_key == "tt_bar_age"
    assert c.text == "Cleared: TT-bar price is fresh again.\nAt 11 Nov 2026, 18:45 PKT."
    assert a.msg_id != c.msg_id


UNIT = "goldpaper-collect.service"


@pytest.mark.parametrize("text,body", [
    (f"The job {UNIT} failed. Its log: journalctl -u {UNIT}", f"The job {UNIT} failed. Its log: journalctl -u {UNIT}"),
    ("pakgold.net is paused: the site answered HTTP 403 to https://www.pakgold.net/ (blocked).",
     "pakgold.net is paused: the site answered HTTP 403 to (blocked)."),
    ("Run deploy/restore-test.sh again once backups/latest.tar.gz.age is there.",
     "Run deploy/restore-test.sh again once backups/latest.tar.gz.age is there."),
])
def test_alert_text_keeps_our_names_and_cuts_links(msg_clock, text, body):
    a = compose.alert_message(key="k", text=text, cleared=False, clock=msg_clock)
    assert a.text.splitlines()[0] == f"Alert: {body}" and not LINK.search(a.text)


# ---- from real records: the 27 Oct store, its write tools and the ledger
RIG_QUOTES = [_quote(side, value, "2026-10-27T12:50:28Z") for side, value in (("sell", "422156.0000"),
                                                                           ("buy", "420956.0000"))]


def _driver(title, channel, rupees, horizons, evidence=(WEB_URL,)):
    return {"title": title, "statement": "(Illustrative) It reaches the TT-bar within the horizon.",
            "channel": channel, "basis": "fundamental", "rupees_per_tola": rupees, "horizons": horizons,
            "evidence": list(evidence), "size_basis": f"(Illustrative) Rs {rupees.lstrip('-')} a tola from the page's "
                                                      "figure by convert_currency."}


def _final_view(rig, answers=(), evidence=(WEB_URL,), stage="final"):
    """The run's view: the rupee firms over days and weeks, the dollar weakens over weeks and months; a BUY and a SELL
    level."""
    chances = {"days": ("0.2", "0.25", "0.55"), "weeks": ("0.6", "0.2", "0.2"), "months": ("0.7", "0.2", "0.1")}
    rig.state.numbers.add("3000")   # convert_currency's answer sizing the rupee driver
    costed(rig, 1, chances["weeks"], "weeks")
    return ok(rig.tools.write_view(view(stage, answers=list(answers), evidence=evidence, drivers=[
        _driver("(Illustrative) The dollar weakens", "world_gold", "2500", ["weeks", "months"], evidence),
        _driver("(Illustrative) The rupee firms", "usd_pkr", "-3000", ["days", "weeks"], evidence)], views=[
        {"horizon": h, "chances": dict(zip(("up", "flat", "down"), c)), "what_would_change": [f"(Illustrative) {h}."]}
        for h, c in chances.items()], levels=[
        level("BUY", 1, "430000", evidence, reason="(Illustrative) a rise past it confirms the trend"),
        level("SELL", "all", "415000", evidence,
              reason="(Illustrative) the fall comes with a firmer rupee and looks bigger than a recovery")])))


def _bodies(rig, kind):
    return [rig.store.reader.record(w["record_id"]).body for w in rig.state.writes if w["tool"] == kind]


def _email(rig, msg_clock, decision=None):
    st = rig.state
    ok(rig.tools.write_decision(decision or decide()))
    return compose.run_message(slot=RUN_AT, decision=rig.store.reader.record(st.decision_id).body,
                               views=_bodies(rig, "write_view"), critiques=_bodies(rig, "write_critique"),
                               prices=RIG_QUOTES, account=ledger.summary(st, rig.store.reader, RULES), web=st.web,
                               clock=msg_clock).text


def _objections(rig, *objections):
    c = rig.store.reader.record(ok(as_critic(rig, critique(*objections))).record_id).body
    return [f["finding_id"] for f in c["findings"]]


def _reject(oid, evidence=WEB_URL):
    return answer(oid, "reject", [evidence]) | {"reason": "(Illustrative) The dollar driver already covers it."}


REAL_PLAN = "(Illustrative) Buy now while the dollar slides; buy more on a dip if the case holds."   # kfixtures'
REAL_CALL = ("Our call: (Illustrative) The dollar's slide lifts world gold over the coming weeks (60% by 22 Jan 2027; "
             "wrong if (Illustrative) The dollar firms again).")


def test_from_real_records_levels_outlook_account_and_a_contested_critic_line(rig, msg_clock):
    reasoned(rig)
    _final_view(rig, stage="draft")
    c1, c3, c9 = _objections(rig, objection("C1", "blocking", WEB_URL), objection("C3"), objection("C9", "minor"))
    _final_view(rig, [answer(c1), _reject(c3), _reject(c9)])
    assert _email(rig, msg_clock).splitlines() == [
        "BUY 1 TOLA NOW · Tue 27 Oct, 6 PM · paper", "",
        "Do: buy 1 tola: Rs 422,156 + Rs 2,000 packing = Rs 424,156.", f"Plan: {REAL_PLAN}",
        "At Rs 430,000 (TT-bar sell, now Rs 422,156): we re-decide; we'd buy 1 tola more only if (Illustrative) a rise "
        "past it confirms the trend. Reached if world gold rises to about $4,137 (+1.9%) with today's −0.8% premium; "
        "at today's world price the premium would have to rise to 1.0% (this week −0.8% to −0.8%).",
        "At Rs 415,000 (TT-bar buy, now Rs 420,956): we re-decide; we'd sell all only if (Illustrative) the fall comes "
        "with a firmer rupee and looks bigger than a recovery. Reached if world gold falls to about $4,004 (−1.4%) "
        "with today's −0.8% premium; at today's world price the premium would have to drop to −2.2% (this week −0.8% "
        "to −0.8%).",
        "Why: (Illustrative) World strength usually reaches the local rate late.",
        "Risk: (Illustrative) The dollar firms again.", REAL_CALL,
        "Changed since the last run: (Illustrative) Nothing material.", "",
        "Next few days: more likely down (55%) — (Illustrative) The rupee firms.",   # weeks: up beside a bigger push
        "Next few weeks: more likely up (60%) — (Illustrative) The dollar weakens.",  # down, so the push up is named
        "Next few months: much more likely up (70%) — (Illustrative) The dollar weakens.", "",
        "Would act differently if:", "- (Illustrative) weeks.", "- (Illustrative) months.", "",
        "Watching for: no wake-ups set.", "",
        "If you sell at Rs 415,000: -Rs 9,156 on your 1 tola. Break-even: Rs 424,156 (TT-bar buy).", "",
        "ACCOUNT", "  Cash          Rs 575,844", "  Gold          1 tola (cost Rs 424,156)",
        "  Net worth     Rs 996,800   (P&L -Rs 3,200)", "  vs holding    +Rs 3,200 ahead of simply holding 2 tolas", "",
        "---", "Prices: pakgold.net, 5:50 PM PKT (sell 422,156 / buy 420,956).",
        "Sources: example.org (dollar weakens).",
        f"Critic: 3 objections, 1 accepted; rejected: a missed driver (major). {DISCLAIMER}"], \
        "the accepted blocking and the minor C9 are settled"


def test_after_round_two_a_struck_blocking_objection_and_an_earlier_major_stay_named(rig, msg_clock):
    other = "https://example.org/illustrative/rupee-firms"
    reasoned(rig)
    fetched(rig.state, other)
    _final_view(rig, stage="draft")
    c1, c3 = _objections(rig, objection("C1", "blocking", WEB_URL), objection("C3"))
    _final_view(rig, [_reject(c1), _reject(c3)])                  # a rejected blocking objection: round 2
    (again,) = _objections(rig, objection("C1", "blocking", WEB_URL))
    _final_view(rig, [_reject(again, other)], evidence=(other,))   # rejected at the cap: its target is struck
    assert _email(rig, msg_clock).splitlines()[-1] == (
        "Critic: 3 objections, 0 accepted; rejected: a missed driver (major), a source that does not say this "
        f"(blocking). {DISCLAIMER}"), "the first round's blocking was checked again: named once; checks in plain words"


def test_from_real_records_a_settled_critique_and_a_hold_in_cash_with_its_buy_level(rig, msg_clock):
    reasoned(rig, 0)
    ok(rig.tools.write_view(view(action="HOLD")))
    (c3,) = _objections(rig, objection("C3"))
    ok(rig.tools.write_view(view("final", action="HOLD", answers=[answer(c3)])))
    t = _email(rig, msg_clock, decide("HOLD", None)).splitlines()
    assert t[:4] == ["WAIT · Tue 27 Oct, 6 PM · paper", "", f"Do: {REAL_PLAN}",
                     "At Rs 410,000 (TT-bar sell, now Rs 422,156): we re-decide; we'd buy 1 tola only if "
                     "(Illustrative) A move this far changes the case. Reached if world gold falls to about $3,944 "
                     "(−2.9%) with today's −0.8% premium; at today's world price the premium would have to drop to "
                     "−3.7% (this week −0.8% to −0.8%)."]
    assert not [x for x in t if x.startswith(("If you sell", "No buy level"))], "nothing held; a buy level is set"
    assert t[-1] == f"Critic: 1 objection, 1 accepted. {DISCLAIMER}"


@pytest.mark.parametrize("up, flat, down, call, words", [
    ("0.41", "0.15", "0.44", "down", "about even"), ("0.30", "0.20", "0.50", "down", "slightly more likely down"),
    ("0.60", "0.20", "0.20", "up", "more likely up"), ("0.85", "0.10", "0.05", "up", "much more likely up"),
    ("0.30", "0.40", "0.30", "flat", "probably little change")])
def test_a_calls_words_are_one_rule_for_the_email_and_the_dashboard(up, flat, down, call, words):
    assert compose.likely({"chances": {"up": up, "flat": flat, "down": down}, "call": call}) == words


@pytest.mark.parametrize("support, resistance, words", [
    (None, "432497", "no support found below; resistance Rs 432,000"),
    ("399600", None, "support Rs 400,000; no resistance found above"),
    ("399600", "432497", "support Rs 400,000; resistance Rs 432,000"), (None, None, "no chart levels found")])
def test_the_chart_levels_in_plain_words_to_rs_1000(support, resistance, words):
    assert compose.chart_levels({"support": support, "resistance": resistance}) == words


def test_a_levels_history_odds_follow_its_reason_in_whole_percents():
    lv = {"action": "SELL", "tolas": "all", "price": "396000", "reason": "(Illustrative) The case breaks there.",
          "board": {"series": TT, "side": "buy"}, "board_now": "405000"}
    odds = [{"days": 7, "reached": {"share": "0.31"}}, {"days": 28, "reached": {"share": "0.524"}}]
    line = compose._levels([lv | {"history_odds": odds}], 1, None)[0]
    assert line.endswith("only if (Illustrative) The case breaks there. In the past, the price got this far within a "
                         "week 31% of the time, and within 4 weeks 52%.")
    assert compose._levels([lv], 1, None)[0].endswith("breaks there."), "no odds: no sentence"


def test_the_open_cases_follow_the_points_of_view_one_line_each(msg_clock):
    line = ("GEO-1 (news): (Illustrative) Haven demand firms. Expected +0.4%, +1.0% has happened, about nothing left "
            "after costs; 0 of 10 days used.")
    t = _message(msg_clock, cases=[line]).text
    assert f"\n\nOpen cases (the specialists' files on big stories; code's numbers):\n- {line}\n" in t
    assert "Open cases" not in _message(msg_clock).text, "none open: no section"
