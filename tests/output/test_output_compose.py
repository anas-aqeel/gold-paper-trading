from __future__ import annotations

import re

import pytest

from goldpaper.output import compose
from goldpaper.output.compose import DISCLAIMER, MAX_CHARS
from goldpaper.timeutil import FrozenClock
from goldpaper.types import NewsItem, PriceQuote

LINK = re.compile(r"https?://|www\.|example\.org", re.I)
SLOT = "2026-10-27T13:00:00Z"              # the 18:00 PKT run


@pytest.fixture
def msg_clock() -> FrozenClock:
    return FrozenClock("2026-10-27T13:30:00Z")   # 18:30 PKT, when the 18:00 run's message goes out


def _decision(action: str = "BUY", tolas: int = 2, **extra) -> dict:
    """A decision@1 body as write_decision stores it (BUY at the TT-bar sell plus packing, SELL at the TT-bar buy)."""
    fill = None if action == "HOLD" else {
        "series": "gold.pk.rwp.tt_bar.tola_24k", "side": "sell" if action == "BUY" else "buy",
        "price": "422156.00" if action == "BUY" else "420956.00",
        "packing_per_tola": "2000.00" if action == "BUY" else "0.00",
        "amount": f"{tolas * (424156 if action == 'BUY' else 420956)}.00",
        "observation_id": "obs_01M5Z7ZZZZ0000000000000001"}
    return {
        "contract": "decision", "schema_version": "1.0", "decision_id": "dcn_01M5Z80K90ZZZZZZZZZZZZZZZZ",
        "as_of": "2026-10-27T13:00:00Z", "action": action, "tolas": 0 if action == "HOLD" else tolas, "fill": fill,
        "market_conditions": [
            {"name": "gold.pk.rwp.tt_bar.tola_24k", "side": "sell", "value": "422156.0000",
             "observed_at": "2026-10-27T12:50:28Z"},
            {"name": "gold.world.spot.usd_oz", "side": "spot", "value": "4061.1600",
             "observed_at": "2026-10-27T12:50:28Z"}],
        "reason": "(Illustrative) World gold firmed while the open-market dollar held steady. "
                  "The payroll report on Friday is the main risk.",
    } | extra


LEDGER = ["Cash: Rs 151,688", "Tolas held: 2 (average cost Rs 424,156 a tola)", "Realised P&L: Rs 0",
          "Unrealised P&L: -Rs 6,400 (at the TT-bar buy Rs 420,956)", "Net worth: Rs 993,600",
          "Buy-and-hold: Rs 993,600 (2 tolas bought at the TT-bar sell Rs 422,156 plus packing)",
          "Net worth vs buy-and-hold: Rs 0 (0.00%)"]
BALANCE_SHEET = ["Balance sheet:"] + [f"- {x}" for x in LEDGER]


def _quotes() -> list[PriceQuote]:
    """The 27 Oct sample values (the live_gold_rate v3 output; gold-api fixture)."""
    return [
        PriceQuote(observation_id="obs_01M5Z7ZZZZ0000000000000001", name="gold.pk.rwp.tt_bar.tola_24k", side="sell",
                   value="422156.0000", unit="PKR/tola", source_id="src_pakgold",
                   observed_at="2026-10-27T12:50:28Z", status="unverified"),
        PriceQuote(observation_id="obs_01M5Z7ZZZZ0000000000000002", name="gold.pk.rwp.tt_bar.tola_24k", side="buy",
                   value="420956.0000", unit="PKR/tola", source_id="src_pakgold",
                   observed_at="2026-10-27T12:50:28Z", status="unverified"),
        PriceQuote(observation_id="obs_01M5Z7ZZZZ0000000000000003", name="gold.world.spot.usd_oz", side="spot",
                   value="4061.1600", unit="USD/oz", source_id="src_gold_api",
                   observed_at="2026-10-27T12:59:00Z", status="verified"),
        PriceQuote(observation_id="obs_01M5Z7ZZZZ0000000000000004", name="fx.usdpkr.open_market", side="sell",
                   value="283.4500", unit="PKR/USD", source_id="src_pakgold",
                   observed_at="2026-10-26T16:00:00Z", status="unverified", flags=("market_closed",)),
    ]


def _common_checks(text: str) -> None:
    assert text.endswith(DISCLAIMER)
    assert len(text) <= MAX_CHARS
    assert [x for x in text.splitlines() if LINK.search(x) and not x.startswith("- Read https://")] == [], \
        "only the pages the agent read keep their links"
    assert not re.search(r"[*_`~]{2}|^#", text, re.M), "plain text: no markdown"


PREMORTEM = ("If I buy now and lose, it is because the downtrend simply continued: world gold slid below $3,800 "
             "and the TT-bar fell under Rs 400,000 within the week.")     # the live run's, 1 Nov 2026
REASONING = {   # a reasoning@1 body as write_reasoning stores it: only what the email shows
    "scenarios": [
        {"direction": "up", "verdict": "keep", "premise": "(Illustrative) World gold keeps rising; the TT-bar follows."},
        {"direction": "down", "verdict": "reject",
         "premise": "(Illustrative) The rupee firms before https://example.org/fx the IMF review."},
        {"direction": "flat", "verdict": "reject", "premise": "(Illustrative) Nothing moves before the Fed."}],
    "premortem": {"assume_it_lost_because": PREMORTEM,
                  "would_reverse_if": "(Illustrative) World spot falls 2% by the next run."}}
FED_URL = "https://example.org/illustrative/fed-statement"
WEB = [   # snapshot.web entries as the web log writes them
    {"at": "2026-10-27T13:01:00Z", "tool": "WebSearch", "input": "gold trend https://example.org/q three months",
     "result_hash": "sha256:" + "0" * 64, "urls": ["https://example.org/illustrative/gold-weekly"]},
    {"at": "2026-10-27T13:02:00Z", "tool": "WebFetch", "input": FED_URL, "result_hash": "sha256:" + "1" * 64,
     "urls": [FED_URL]},
    {"at": "2026-10-27T13:03:00Z", "tool": "WebFetch", "input": "https://example.org/illustrative/blocked",
     "result_hash": None, "urls": ["https://example.org/illustrative/blocked"], "error": "HTTP 403"}]
NEWS = [NewsItem(item_id="nws_01M5Z80K90E4M2JBPP4EF0ZKYE", source_id="src_brecorder", feed_id="feed_brecorder_markets",
                 fixed_id="1", version=1, fingerprint="sha256:" + "2" * 64,
                 title="(Illustrative) Gold price falls by Rs1,300 per tola https://example.org/x",
                 url="https://example.org/illustrative/news", published_at=None, modified_at=None,
                 fetched_at="2026-10-27T11:00:00Z", available_at="2026-10-27T11:00:00Z")]


def test_a_buy_run_message_line_by_line(msg_clock):
    """Three plain lines first, then the trade and the books, then the details and what the agent read."""
    n = compose.run_message(slot=SLOT, decision=_decision("BUY"), reasoning=REASONING, prices=_quotes(),
                            ledger_lines=LEDGER, held=2, web=WEB, news=NEWS, clock=msg_clock)
    assert n.kind == "run" and n.priority == "normal" and n.dedupe_key == f"run:{SLOT}"
    assert n.created_at == "2026-10-27T13:30:00Z" and n.msg_id.startswith("msg_")
    assert n.text.splitlines() == [
        "Buy 2 tolas (Tue 27 Oct 2026, 18:00 run, paper only).",
        "Why: (Illustrative) World gold firmed while the open-market dollar held steady. The payroll report on Friday "
        "is the main risk.",
        "What would change its mind: (Illustrative) World spot falls 2% by the next run.",
        "", "Trade: 2 tolas × (Rs 422,156 TT-bar sell + Rs 2,000 packing) = Rs 848,312 paid.",
        "", *BALANCE_SHEET, "",
        "Prices used (cutoff 18:00 PKT):",       # each with source, Karachi time and status
        "- TT-bar (Rawalpindi/Islamabad) sell: Rs 422,156 a tola (pakgold.net, 17:50 PKT, one source)",
        "- TT-bar (Rawalpindi/Islamabad) buy: Rs 420,956 a tola (pakgold.net, 17:50 PKT, one source)",
        "- World spot: $4,061.16/oz (gold-api.com, 17:59 PKT, verified)",
        "- Open-market dollar sell: Rs 283.45 a dollar (pakgold.net, 26 Oct 2026, 21:00 PKT, one source, market "
        "closed, last close)",
        "", "Scenarios weighed:",
        "- up, kept: (Illustrative) World gold keeps rising; the TT-bar follows.",
        "- down, rejected: (Illustrative) The rupee firms before the IMF review.",     # links are cut
        "- flat, rejected: (Illustrative) Nothing moves before the Fed.",
        f"If it loses, likely why: {PREMORTEM}",
        "", "Sources read:",
        '- Searched "gold trend three months"',
        f"- Read {FED_URL}",
        "- Read https://example.org/illustrative/blocked (failed)",
        "- News: (Illustrative) Gold price falls by Rs1,300 per tola (Business Recorder)",
        "", DISCLAIMER]
    _common_checks(n.text)


@pytest.mark.parametrize("action, tolas, held, head", [
    ("SELL", 1, 1, ["Sell 1 tola (Tue 27 Oct 2026, 18:00 run, paper only).", "",
                    "Trade: 1 tola × Rs 420,956 TT-bar buy = Rs 420,956 received."]),
    ("HOLD", 0, 0, ["Hold, stay in cash (Tue 27 Oct 2026, 18:00 run, paper only).", "", "Balance sheet:"]),
    ("HOLD", 0, 1, ["Hold, keep the 1 tola (Tue 27 Oct 2026, 18:00 run, paper only).", "", "Balance sheet:"]),
    ("HOLD", 0, 3, ["Hold, keep the 3 tolas (Tue 27 Oct 2026, 18:00 run, paper only).", "", "Balance sheet:"]),
])
def test_sell_and_hold_start_with_the_three_plain_lines(msg_clock, action, tolas, held, head):
    t = compose.run_message(slot=SLOT, decision=_decision(action, tolas), reasoning=REASONING, prices=_quotes()[:2],
                            ledger_lines=[], held=held, clock=msg_clock).text
    lines = t.splitlines()
    assert [lines[0], *lines[3:5]] == head and lines[1].startswith("Why: (Illustrative) World gold firmed")
    assert lines[2] == "What would change its mind: (Illustrative) World spot falls 2% by the next run."
    assert "- TT-bar (Rawalpindi/Islamabad) buy: Rs 420,956 a tola (pakgold.net, 17:50 PKT, one source)" in t
    assert t.endswith("\nSources read:\n- Only the stored prices and news.\n\n" + DISCLAIMER)
    _common_checks(t)


def test_two_runs_a_day_are_two_messages(msg_clock):
    noon = "2026-10-27T07:00:00Z"
    a = compose.run_message(slot=noon, decision=_decision("HOLD", 0, as_of="2026-10-27T07:05:00Z"),
                            prices=_quotes()[:2], ledger_lines=LEDGER, clock=msg_clock)
    b = compose.no_decision_message(slot=SLOT, label="data", reason="x", failed_data=[], ledger_lines=LEDGER,
                                    clock=msg_clock)
    c = compose.run_message(slot=SLOT, decision=_decision("BUY"), prices=_quotes()[:2], ledger_lines=LEDGER,
                            clock=msg_clock)
    assert [m.dedupe_key for m in (a, b, c)] == [f"run:{noon}", f"no_decision:{SLOT}", f"run:{SLOT}"]
    assert a.text.startswith("Hold, stay in cash (Tue 27 Oct 2026, 12:00 run") and "(cutoff 12:05 PKT)" in a.text
    assert b.text.startswith("Tue 27 Oct 2026, 18:00 run: no decision (data).")


@pytest.mark.parametrize("words", [PREMORTEM, PREMORTEM.replace(" world", " https://example.org/chart world"),
                                   PREMORTEM.replace(" world", " goldrates.pk/offer world")])
def test_the_models_own_words_are_kept_whole_with_links_cut(msg_clock, words):
    r = REASONING | {"premortem": {**REASONING["premortem"], "assume_it_lost_because": words}}
    t = compose.run_message(slot=SLOT, decision=_decision(reason=words), reasoning=r, prices=_quotes(),
                            ledger_lines=[], clock=msg_clock).text
    assert f"Why: {PREMORTEM}\n" in t and f"If it loses, likely why: {PREMORTEM}\n" in t
    _common_checks(t)


def test_a_long_run_message_is_shortened_but_keeps_disclaimer(msg_clock):
    lines = [f"Line {i} " + "x" * 300 for i in range(15)]
    t = compose.run_message(slot=SLOT, decision=_decision(), prices=_quotes(), ledger_lines=lines,
                            clock=msg_clock).text
    assert len(t) <= MAX_CHARS
    assert "(Message shortened to fit.)" in t
    _common_checks(t)


def test_a_no_decision_data_message_line_by_line(msg_clock):
    n = compose.no_decision_message(slot=SLOT, label="data", reason="The price data was missing, failed or "
                                                                    "suspect, so no session was started.",
                                    failed_data=["TT-bar sell: failed, last read 15:40 PKT",
                                                 "TT-bar buy: suspect, 12% from parity"],
                                    ledger_lines=LEDGER, clock=msg_clock)
    assert n.kind == "no_decision" and n.dedupe_key == f"no_decision:{SLOT}"
    assert n.text.splitlines() == [
        "Tue 27 Oct 2026, 18:00 run: no decision (data).",
        "Why: The price data was missing, failed or suspect, so no session was started.",
        "", "Data that failed:", "- TT-bar sell: failed, last read 15:40 PKT", "- TT-bar buy: suspect, 12% from parity",
        "", *BALANCE_SHEET, "", DISCLAIMER]
    _common_checks(n.text)


@pytest.mark.parametrize("reason,why", [("The session ended\nwithout a decision.",
                                         "Why: The session ended without a decision."),
                                        ("", "Why: No reason was recorded.")])
def test_no_decision_reasons(msg_clock, reason, why):
    t = compose.no_decision_message(slot=SLOT, label="agent", reason=reason, failed_data=[], ledger_lines=[],
                                    clock=msg_clock).text
    assert t.splitlines()[:2] == ["Tue 27 Oct 2026, 18:00 run: no decision (agent).", why]
    assert "Data that failed" not in t
    _common_checks(t)


def test_alert_and_all_clear_share_the_key(msg_clock):
    a = compose.alert_message(key="tt_bar_age", text="TT-bar price is 50 minutes old (limit 35 minutes).",
                              cleared=False, clock=msg_clock)
    assert a.kind == "alert" and a.priority == "high" and a.dedupe_key == "tt_bar_age"
    assert a.text == ("Alert: TT-bar price is 50 minutes old (limit 35 minutes).\n"
                      "Since 27 Oct 2026, 18:30 PKT. You will get another message when it clears.")
    msg_clock.advance(minutes=15)
    c = compose.alert_message(key="tt_bar_age", text="TT-bar price is fresh again.", cleared=True, clock=msg_clock)
    assert c.kind == "alert_cleared" and c.priority == "normal" and c.dedupe_key == "tt_bar_age"
    assert c.text == "Cleared: TT-bar price is fresh again.\nAt 27 Oct 2026, 18:45 PKT."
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
