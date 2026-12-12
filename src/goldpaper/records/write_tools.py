"""The write tools, in the order a run writes them (next_stage, the twin of reference.next_stage): write_reasoning
(scenarios argued for and against, a pre-mortem), write_view (the predictor's draft, then its final view answering
the critique), write_critique (the critic's objections and checklist) and write_decision (BUY n or HOLD as the final
view proposes, SELL n too before the buying goal, with its decision snapshot); their Receipts. Outside that order,
write_report: a specialist's one Report a pass (a failed one when the pass ends without it). The model writes only
judgement and the ids or URLs it cites; code fills every other id, time and price."""

from __future__ import annotations

import json
import re
from bisect import bisect_left, bisect_right
from datetime import date, timedelta
from decimal import ROUND_CEILING, Decimal
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import urlsplit

from goldpaper.config import Rules, Settings
from goldpaper.contracts import Registries, assert_valid, bytes_hash, content_hash, covers, dec, dec_str
from goldpaper.data.collectors.voices import VOICES, is_voice
from goldpaper.data.db import SqliteStoreReader, read_article
from goldpaper.data.writer import StoreWriter
from goldpaper.decision import ledger
from goldpaper.ids import new_id
from goldpaper.knowledge import analysis, cases, reports as rp
from goldpaper.knowledge.gate import news_gate, observation_gate, readable, record_gate
from goldpaper.records.runlog import RunLog
from goldpaper.timeutil import Clock, FrozenClock, fmt_pkt, karachi_date, parse_utc, pkt_at, slot_at, to_utc_str
from goldpaper.types import (Cutoff, NewsItem, Observation, PendingRecord, Problem, Receipt, RecordId, RunRef,
                             RunState, StoredRecord, to_dict)

INVALID = "LLM_OUTPUT_INVALID"
MARKET_SERIES = ((rp.TT_SERIES, "sell"), (rp.TT_SERIES, "buy"), (rp.WORLD_SERIES, "spot"), (rp.FX_SERIES, "buy"),
                 (rp.FX_SERIES, "sell"))
PLACEHOLDER_HASH = "sha256:" + "0" * 64   # a hash the writer fills (a link or the chain)
PROVENANCE_KEYS = ("session_id", "model", "claude_code_version", "policy_hash", "release_tag")
HORIZON_DAYS = {"days": 7, "weeks": 28, "months": 91}
CALL_DAYS = HORIZON_DAYS["months"]          # a call's by: at most this many days ahead
CHAIN_ROUNDS = 3   # a written chain of numbers: at most this many steps after the shown ones
SEED_FIGURES = 4   # a worked number seeds a further step only when written to this many significant figures
TRAIL_BAND = Decimal("0.03")              # a new level carries an old one within 3% of its price (Stage 15)
LEVEL_RANGE_DAYS = 30                     # technicals' level candidates: at least the average daily range away
LONG_SWING_DAYS = 1095                    # at its lows: a support from parity's swings of up to 3 years
CHECKS = tuple(f"C{i}" for i in range(1, 15))
BLOCKING_CHECKS = ("C1", "C2", "C8", "C10", "C12")
CATEGORY = {"world_gold": "gold.world", "usd_pkr": "local.pk.fx", "local_premium": "local.pk.gold_market"}
DRIVER, SIGNALS, OBJECTION, CHECKLIST = ("predictor/driver@1", "predictor/signals@1", "critic/objection@1",
                                         "critic/checklist@1")
FINDING, CALL, DIGEST, LEVELS = "specialist/finding@1", "voice/call@1", "voices/digest@1", "technicals/levels@1"
TOOL_REQUEST = "specialist/tool_request@1"
WATCH_DAYS = 14                           # a new watch item's life
WAKE_DAYS = 7                             # a wake-up's longest life
WAKE = {"time": ("at",), "price": ("test",), "news": ("categories", "words"), "voice": ("forecaster_id",),
        "calendar": ("event",)}           # each wake-up kind's condition
MAX_CRITIQUES = 2
AFTER = {"reasoning": "draft", "draft": "critique", "critique": "final", "final": "decision"}
WRITER = {"write_reasoning": "predictor", "write_view": "predictor", "write_decision": "predictor",
          "write_critique": "critic", "write_judgement": "reviewer", "write_review": "reviewer"}
FORCED = ("deadline_buy", "cash_short", "no_edge_step", "board_closed")   # tags only a code rule sets (a paced wait
# may also be a HOLD with an edge)
NEXT_TEXT = {
    "reasoning": "Write your reasoning first (write_reasoning): competing scenarios argued for and against, then a "
                 "pre-mortem.",
    "draft": "Your reasoning is stored; write your draft view next (write_view with stage draft).",
    "critique": "The critic reviews your latest view next: stop here; a fresh session continues from it.",
    "final": "The critique is stored; answer it in your final view next (write_view with stage final).",
    "decision": "Your final view is stored; write the decision next (write_decision), as it proposes.",
    None: "This run's decision is already stored; there is one decision per run.",
}
UNREAD = ("open a news item with read_news, and a page with WebFetch (a search result is not the page), before citing "
          "it; or leave it out.")
_SENTENCE = re.compile(r"(?<=[a-z0-9%)][.!?])\s+(?=[A-Z\"])")
_NUMBER = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_CLAIM = re.compile(rf"(?<![\w.,])(Rs\.?\s*|PKR\s*|\$\s*|USD\s*)?({_NUMBER})(\s*%)?")
# digits that are part of a name, not a claim: after 'letter-' (KSE-100, G-7, COVID-19) or an index name (S&P 500)
_NAMED = re.compile(r"(?<=[A-Za-z])-\d+|\b(?:S&P|FTSE|Nikkei|Russell|Hang Seng|Stoxx|STOXX|CAC|DAX|ASX|Nifty|Sensex"
                    r"|KSE|KMI|MSCI|G)\s?\d+\b")


def _fe(message: str, field: str | None) -> Problem:
    return Problem(code=INVALID, message=message, field=field, level="error")


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def sentences(text: str) -> list[str]:
    """A sentence ends at '.', '!' or '?' after a small letter, digit, % or ')' and before a capital: 'U.S.', 'vs.',
    'Rs.' do not end one."""
    return [p for p in _SENTENCE.split(text.strip()) if p.strip()]


def write_stage(write: Mapping[str, Any]) -> str:
    """reference.write_stage: reasoning, draft, critique, final or decision."""
    return write.get("stage") or write["tool"].removeprefix("write_")


def next_stage(done: Sequence[Mapping[str, Any]], cap: int = MAX_CRITIQUES) -> str | None:
    """reference.next_stage: reasoning → draft → critique → final → decision; a final that calls for round 2 is
    followed by a critique while fewer than cap are stored, then another final; at the cap (round 2 cut) by the
    final again."""
    if not done:
        return "reasoning"
    last = write_stage(done[-1])
    if last == "final" and done[-1].get("round2"):
        return "critique" if sum(write_stage(w) == "critique" for w in done) < min(cap, MAX_CRITIQUES) else "final"
    return AFTER.get(last)


def numbers_in(obj: Any) -> set[str]:
    """Every number in a brief, tool answer or web result, as decimal strings: what the run has shown the model."""
    text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, default=str)
    return {n.replace(",", "") for n in re.findall(_NUMBER, text)}


def ids_in(obj: Any) -> set[str]:
    """Every record id in a tool answer, nested ones too (a finding's extensions' evidence)."""
    return set(re.findall(r"\b[a-z]{3}_[0-9A-HJKMNP-TV-Z]{26}\b", json.dumps(obj, ensure_ascii=False, default=str)))


def claims(texts: Sequence[str]) -> list[tuple[str, Decimal, bool]]:
    """The numbers a text claims (written, value, percent?): money (Rs, PKR, $, USD), percentages, decimals and
    anything of 100 or more; small whole counts ('3 days', 'C4') and bare years ('end-2027') are not claims."""
    out = []
    for t in texts:
        for m in _CLAIM.finditer(_NAMED.sub(lambda n: re.sub(r"[-\s\d]", "", n.group(0)), t)):
            cur, num, pct = m.groups()
            x = Decimal(num.replace(",", ""))
            if cur or pct or "." in num or (x >= 100 and not (num.isdigit() and 1900 <= x <= 2100)):   # a year
                out.append((m.group(0).strip(), x, bool(pct)))
    return out


def found(claim: tuple[str, Decimal, bool], seen: Sequence[Decimal]) -> bool:
    """A claim matches a seen number within one unit of its last written place (rounded or cut), a percentage also
    a seen fraction ('22%' for 0.2183). seen: sorted."""
    _, x, pct = claim
    ulp = Decimal(1).scaleb(x.as_tuple().exponent)

    def near(v: Decimal, u: Decimal) -> bool:
        i = bisect_right(seen, v - u)
        return i < len(seen) and seen[i] < v + u
    return near(x, ulp) or (pct and near(x / 100, ulp / 100))


def chained(cls: Sequence[tuple[str, Decimal, bool]], seen: Sequence[Decimal]) -> list[tuple[str, Decimal, bool]]:
    """The claims found among `seen` (sorted), then, round by round to a fixed point (at most CHAIN_ROUNDS), each one
    step (derived()) from the found ones and the worked ones written to SEED_FIGURES or more significant figures (a
    rough '2.1%' carries no price worked from it): each step written, never an unwritten one."""
    shown = [cl for cl in cls if found(cl, seen)]
    ok = list(shown)
    for _ in range(CHAIN_ROUNDS):
        seeds = shown + [cl for cl in ok[len(shown):] if len(cl[1].as_tuple().digits) >= SEED_FIGURES]
        more = [cl for cl in cls if cl not in ok and derived(cl, sorted({c[1] for c in seeds}),
                                                              {c[1] / 100 for c in seeds if c[2]})]
        if not more:
            break
        ok += more
    return ok


def derived(claim: tuple[str, Decimal, bool], operands: Sequence[Decimal], rates: Iterable[Decimal] = ()) -> bool:
    """A claim that is the sum, difference, midpoint, product or ratio of two operands, a percentage the % change from
    one to the other or one as a share of the other, or an operand times a rate written with it (p%: a × p/100,
    a × (1 ± p/100)), exact at its written places: one step.
    operands (sorted) and rates: numbers written alongside it, each shown or itself such a step (chained()), never
    all the run has seen (price_history's closes alone give nearly every difference and % change)."""
    _, x, pct = claim
    h = Decimal(1).scaleb(x.as_tuple().exponent) / 2

    def within(lo: Decimal, hi: Decimal) -> bool:
        i = bisect_left(operands, lo)   # [lo, hi): a tie rounds up, as written places are read
        return i < len(operands) and operands[i] < hi
    return any(within(a + x - h, a + x + h) or within(x - a - h, x - a + h) or within(2 * (x - h) - a, 2 * (x + h) - a)
               or (pct and a > 0 and any(
        within(a + a * (s * x - h) / 100, a + a * (s * x + h) / 100) for s in (1, -1))) for a in operands) or any(
        x - h <= a * m < x + h for a in operands for r in rates for m in (r, 1 + r, 1 - r)) or any(
        x - h <= v < x + h for a in operands for b in operands
        for v in ((a * b, a / b) if b else (a * b,)) + ((a / b * 100,) if pct and b else ()))


def _watch_texts(w: Mapping[str, Any]) -> list[str]:
    """A watch item's text and its threshold as written claims (a % change test's threshold is a percentage)."""
    return [w["text"], w["test"]["threshold"] + "%" * (w["test"]["measure"] == "pct_change")]


def call(chances: Mapping[str, Any]) -> str:
    """The largest chance; a tie goes to flat, and so does up tied with down: neither direction wins."""
    up, flat, down = (dec(chances[k]) for k in ("up", "flat", "down"))
    return "flat" if flat >= max(up, down) or up == down else "up" if up > down else "down"


def level_act(lv: Mapping[str, Any]) -> str:
    """'buy 1 tola', 'sell 2 tolas', 'sell all'."""
    n = lv["tolas"]
    return f"{lv['action'].lower()} " + ("all" if n == "all" else f"{n} tola{'s' * (n != 1)}")


def trade(p: Mapping[str, Any]) -> str:
    """'BUY 2', 'HOLD'."""
    return p["action"] + (f" {p['tolas']}" if p["action"] != "HOLD" else "")


def horizons_line(view: Mapping[str, Any]) -> str:
    """'days down 55% · weeks up 60% · months up 70%'."""
    return " · ".join(f"{v['horizon']} {v['call']} {rp.fmt_pct(v['chances'][v['call']])}" for v in view["views"])


def cited(view: Mapping[str, Any]) -> list[str]:
    """Every id or URL a stored view cites: its drivers', long view's, answers', levels', wake-ups' and voices rows'
    evidence."""
    s = view["extensions"][SIGNALS]
    return list(dict.fromkeys([h for f in view["findings"] for h in f["extensions"][DRIVER]["evidence"]]
                              + s["long_view"]["evidence"] + [h for a in s["answers"] for h in a["evidence"]]
                              + [h for x in s["levels"] + s.get("wake_ups", []) for h in x.get("evidence", ())]
                              + [h for x in s["levels"] for h in x.get("reach_because", {}).get("evidence", ())]
                              + list(s.get("thesis", {}).get("evidence", ()))
                              + [h for k in ("lowered_because", "fallback_skipped", "why_before")
                                 for h in s.get(k, {}).get("evidence", ())]
                              + [h for x in s.get("playbook", ()) for h in x["evidence"]]
                              + [h for r in s.get("voices", ()) for h in r["evidence"]]))


REASONING_TEXTS = ("premise", "why_it_could_happen", "what_we_would_see", "counter_argument", "verdict_reason")


def level_history(n: int, lv: Mapping[str, Any]) -> str:
    """'Level 1 (sell all at Rs 396,000, 2.2% below the TT-bar buy): in history it was reached within 7 days 31% of the
    time (28-34%), within 28 days 52% (49-55%); parity 2013-01-15 to 2026-11-18.'"""
    gap, odds = dec(lv["distance"]) / dec(lv["board_now"]) * 100, lv["history_odds"]
    pct = lambda x: (dec(x) * 100).quantize(Decimal(1))   # noqa: E731
    return (f"Level {n} ({level_act(lv)} at {rp.fmt_rs(dec(lv['price']))}, {abs(gap).quantize(Decimal('0.1'))}% "
            f"{'above' if gap > 0 else 'below'} the TT-bar {lv['board']['side']}): in history it was reached "
            + ", ".join(f"within {r['days']} days {pct(r['reached']['share'])}%" + " of the time" * (not i)
                        + f" ({pct(r['reached']['low'])}-{pct(r['reached']['high'])}%)" for i, r in enumerate(odds))
            + "; " + "; ".join(dict.fromkeys(f"{r['series'].replace('tt_bar_', 'the TT-bar ')} {r['from']} to "
                                              f"{r['to']}" for r in odds)) + ".")


def premium_words(pc: Mapping[str, Any]) -> str:
    """'Reached if world gold falls to about $3,431 (-5.3%) with today's 4.0% premium; at today's world price the
    premium would have to drop to 1.0% (this week 2.0% to 5.1%).' (a level's premium_check)"""
    w, now, need = pc["world_needed"], dec(pc["now_pct"]), dec(pc["needs_pct"])

    def pct(x: Any, sign: str = "") -> str:
        d = dec(x).quantize(Decimal("0.1"))
        return f"{sign * (d > 0)}{d}%".replace("-", "−")
    return (f"Reached if world gold {'rises' if dec(w['pct']) > 0 else 'falls'} to about ${dec(w['usd']):,.0f} "
            f"({pct(w['pct'], '+')}) with today's {pct(now)} premium; at today's world price the premium would have "
            f"to {'rise' if need > now else 'drop'} to {pct(need)}"
            + (f" (this week {pct(pc['week']['min'])} to {pct(pc['week']['max'])})" if pc["week"] else "") + ".")


def _date(value: str) -> date | None:
    """A model's YYYY-MM-DD as a date; None if it is no date."""
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def short_day(day: str) -> str:
    """'2 Dec'."""
    d = date.fromisoformat(day)
    return f"{d.day} {d:%b}"


def trail(lv: Mapping[str, Any], view: Mapping[str, Any]) -> dict:
    """A stored level's set_on and first_price (Stage 15): its own, else its view's date and its price."""
    return {"set_on": lv.get("set_on") or karachi_date(view["as_of"]).isoformat(),
            "first_price": lv.get("first_price") or lv["price"]}


def levels_since(store: SqliteStoreReader, cutoff: Cutoff, view: Mapping[str, Any] | None
                 ) -> tuple[list[dict], list[dict]]:
    """A final view's BUY levels the TT-bar sell readable at the cutoff reached after the view's cutoff (each with its
    trail and the first reading that did: sell, at; a reading with the counter shut never counts), and those unreached
    whose deadline has come (due: from the first run on or after the deadline day, Stage 15)."""
    if view is None:
        return [], []
    sells = [o for o in analysis.readings(store, cutoff, rp.TT_SERIES, "sell", view["as_of"], usable=True)
             if o.observed_at > view["as_of"] and "market_closed" not in o.flags]
    reached, expired = [], []
    for lv in (x for x in view["extensions"][SIGNALS]["levels"] if x["action"] == "BUY"):
        p = dec(lv["price"])   # a level that waits for an event (after, Stage 16) counts only readings after it
        if hit := next((o for o in sells if o.observed_at > lv.get("after_at", "") and (
                dec(o.value) <= p if lv["crosses"] == "below" else dec(o.value) >= p)), None):
            reached.append(lv | trail(lv, view) | {"sell": dec_str(dec(hit.value), 2), "at": hit.observed_at})
        elif due(lv, cutoff.as_of):
            expired.append(lv)
    return reached, expired


def due(lv: Mapping[str, Any], as_of: str) -> bool:
    """A level whose deadline has come: its deadline day or later, and after the event it waits for (after_at)."""
    return bool(lv.get("deadline")) and lv["deadline"] <= karachi_date(as_of).isoformat() and lv.get(
        "after_at", "") < as_of


def carried(new: Sequence[Mapping[str, Any]], old: Sequence[Mapping[str, Any]], as_of: str) -> dict[int, dict]:
    """Which last-view level each new level carries (Stage 15): the same action, within TRAIL_BAND of the old price,
    nearest first; each old level at most once, and never one whose deadline has come."""
    pairs = sorted((abs(dec(n["price"]) - dec(o["price"])), i, j) for i, n in enumerate(new) for j, o in enumerate(old)
                   if n["action"] == o["action"] and not due(o, as_of)
                   and abs(dec(n["price"]) - dec(o["price"])) <= TRAIL_BAND * dec(o["price"]))
    out, used = {}, set()
    for _, i, j in pairs:
        if i not in out and j not in used:
            out[i], _ = dict(old[j]), used.add(j)
    return out


def _entry(price: Decimal, sell: Decimal, rc: Decimal, wait: Decimal) -> Decimal:
    """A level's expected entry by its chance: rc × price + (1 − rc) × (the sell now + the waiting cost if above 0)."""
    return rc * price + (1 - rc) * (sell + max(wait, Decimal(0)))


def history_at(lv: Mapping[str, Any], today: date) -> tuple[Decimal, int] | None:
    """History's chance of reaching a level by its deadline, and the days to it (fix 0.9.4): its 7-day share for 7
    days or less, its 28-day share for 28 or more, linear in days between (one window alone stands for both)."""
    odds, end = {r["days"]: dec(r["reached"]["share"]) for r in lv.get("history_odds", ())}, _date(lv["deadline"])
    if not odds or not end:
        return None
    n = (end - today).days
    lo, hi = odds.get(7, odds.get(28)), odds.get(28, odds.get(7))
    return lo + (hi - lo) * min(max(n - 7, 0), 21) / 21, n


def _after(lv: Mapping[str, Any], when: Mapping[str, str | None]) -> dict:
    """A level's `after` (Stage 16) with its time in UTC: a playbook event's, else the zoned date-time given; without
    a time it is stored as written and refused."""
    if "after" not in lv:
        return {}
    at = when.get(lv["after"])
    if not at and "T" in lv["after"]:
        try:
            at = rp.model_time(lv["after"])
        except ValueError:
            pass
    return {"after": lv["after"]} | ({"after_at": at} if at else {})


def stale_words(stale: Sequence[str]) -> str:
    """' Not new: x, y (cite only news opened with read_news or pages fetched with WebFetch in this run that the last
    view did not cite).' for the handles of a reason that are not new evidence; '' for none."""
    return (f" Not new: {', '.join(stale)} (cite only news opened with read_news or pages fetched with WebFetch in "
            "this run that the last view did not cite).") if stale else ""


def fallback_words(lv: Mapping[str, Any]) -> str:
    """'buy 1 tola at market', 'no buy'."""
    f = lv["fallback"]
    return f"buy {f['tolas']} tola{'s' * (f['tolas'] != 1)} at market" if f["action"] == "buy" else "no buy"


def edge_words(n: int, lv: Mapping[str, Any]) -> str:
    """write_view's answer: 'Level 1 (buy 1 tola at Rs 386,000 by 2 Dec): your 30% chance gives an expected entry of
    Rs 391,500 (waiting cost Rs 3,000 over a few days) against Rs 393,226 now: Rs 1,726 (0.44%) cheaper. History gives
    22% for the week.'"""
    e, h = lv["edge"], lv.get("history_chance")
    gain, w = dec(e["edge_rs"]), e.get("waiting_cost")
    return (f"Level {n} ({level_act(lv)} at {rp.fmt_rs(lv['price'])} by {short_day(lv['deadline'])}): your "
            f"{rp.fmt_pct(lv['reach_chance'])} chance gives an expected entry of {rp.fmt_rs(e['expected_entry'])}"
            + (f" (waiting cost {rp.fmt_rs(dec(w['rs_per_tola']).quantize(Decimal(1)))} over a few {w['horizon']})"
               if w else "")
            + f" against {rp.fmt_rs(lv['board_now'])} now: {rp.fmt_rs(abs(gain))} ({abs(dec(e['edge_pct']))}%) "
            f"{'cheaper' if gain >= 0 else 'dearer'}."
            + (f" History gives {rp.fmt_pct(h['share'])} for {h['days']} days." if h
               else ""))


def plan_words(lv: Mapping[str, Any]) -> str | None:
    """A level's plan for the owner (Stage 15): 'Our chance by 2 Dec: 30% (history 22%) · if not reached: buy 1 tola
    at market · this plan's expected cost vs buying now: Rs 1,726 cheaper.' None for a level stored before."""
    if "edge" not in lv:
        return None
    h, gain = lv.get("history_chance"), dec(lv["edge"]["edge_rs"])
    return (f"Our chance by {short_day(lv['deadline'])}: {rp.fmt_pct(lv['reach_chance'])}"
            + (f" (history {rp.fmt_pct(h['share'])})" if h else "") + f" · if not reached: {fallback_words(lv)} · "
            f"this plan's expected cost vs buying now: {rp.fmt_rs(abs(gain))} {'cheaper' if gain >= 0 else 'dearer'}.")


def view_texts(view: Mapping[str, Any]) -> list[str]:
    """Every text the model wrote in a stored view."""
    s = view["extensions"][SIGNALS]
    return ([t for f in view["findings"] for t in (f["title"], f["statement"],
                                                   f["extensions"][DRIVER].get("size_basis", ""))]
            + [t for v in view["views"] for t in v["counterpoints"] + v["what_would_change"]]
            + [lv[k] for lv in s["levels"] for k in ("reason", "fallback_why") if lv.get(k)]
            + [lv["reach_because"]["text"] for lv in s["levels"] if lv.get("reach_because")]
            + [s["proposed"]["asymmetry"], s["long_view"]["text"]]
            + [s[k]["text"] for k in ("lowered_because", "fallback_skipped", "why_before") if s.get(k)]
            + list(s.get("why_lines", ()))
            + [b[k] for x in s.get("playbook", ()) for b in x["branches"] for k in ("when", "we_do")]
            + [x["event"]["name"] for x in s.get("playbook", ()) if isinstance(x["event"], dict)]
            + [a["reason"] for a in s["answers"]] + [r["why"] for r in s.get("voices", ())]
            + [s[k] for k in ("changed", "no_level", "plan_summary", "biggest_risk") if s.get(k)]
            + [s["thesis"][k] for k in ("call", "why", "expect", "wrong_if") if "thesis" in s]
            + [w[k] for w in s.get("wake_ups", ()) for k in ("reason", "why_another") if w.get(k)])


def _own_numbers(view: Mapping[str, Any]) -> set[Decimal]:
    """The view's own judgement: its chances, rupee effects, level prices and tolas, its call's confidence and test."""
    s = view["extensions"][SIGNALS]
    return ({dec(x) for v in view["views"] for x in v["chances"].values()}
            | {abs(dec(f["extensions"][DRIVER]["rupees_per_tola"])) for f in view["findings"]}
            | {dec(lv["price"]) for lv in s["levels"]} | {Decimal(s["proposed"]["tolas"])}
            | {dec(x) for lv in s["levels"] for x in (lv.get("reach_chance"), lv.get("fallback", {}).get("tolas"))
               if x is not None}
            | {dec(w["condition"]["test"]["threshold"]) for w in s.get("wake_ups", ()) if w["kind"] == "price"}
            | {dec(x) for t in [s.get("thesis")] if t for x in (t["confidence"], t["test"]["threshold"])})


def decisions_on(store: SqliteStoreReader, as_of: str, slots: Sequence[str], event: bool = False) -> list[StoredRecord]:
    """One decision per run slot (Q13), whatever the attempt; event: the event runs' decisions of that Karachi day
    (each event run decides once: callers keep its own root's)."""
    if event:
        return [d for d in store.records("decision") if d.body.get("slot") == "event"
                and karachi_date(d.as_of) == karachi_date(as_of)]
    slot = slot_at(as_of, slots)
    return [d for d in store.records("decision") if d.body.get("slot") != "event" and slot_at(d.as_of, slots) == slot]


def receipt(action: str, record_type: str, *, run_id: RecordId, clock: Clock, stored: StoredRecord | None = None,
            errors: Sequence[Problem] = (), warnings: Sequence[Problem] = ()) -> Receipt:
    """Accepted when a record was stored, else rejected with its errors."""
    now = clock.now()
    r = Receipt(receipt_id=new_id("rcp", now), action=action, record_type=record_type,
                record_id=stored and stored.record_id, status="accepted" if stored else "rejected",
                hash=stored and stored.hash, prev_hash=stored and stored.prev_hash, created_at=to_utc_str(now),
                run_id=run_id, errors=tuple(errors), warnings=tuple(warnings))
    assert_valid(r.contract(), "receipt")
    return r


def agent_file_hashes(agent_home: Path) -> list[dict]:
    """{path, hash} of every file in the agent home (predictor/, critic/, each specialist's), by path relative to it."""
    home = Path(agent_home).resolve()
    return sorted(({"path": p.resolve().relative_to(home).as_posix(), "hash": bytes_hash(p.read_bytes())}
                   for p in home.rglob("*") if p.is_file()), key=lambda d: d["path"])


def named_file_hashes(files: Sequence[Mapping[str, str]]) -> dict:
    """prompt and goal: the predictor's CLAUDE.md and GOAL.md; agent_files: every home; playbooks: the predictor's
    skills."""
    entries = sorted(({"path": f["path"], "hash": f["hash"]} for f in files), key=lambda d: d["path"])
    top = {e["path"]: e["hash"] for e in entries}
    if "predictor/CLAUDE.md" not in top or "predictor/GOAL.md" not in top:
        raise ValueError("a decision snapshot needs the hashes of predictor/CLAUDE.md and predictor/GOAL.md")
    return {"prompt": top["predictor/CLAUDE.md"], "agent_files": content_hash(entries),
            "goal": top["predictor/GOAL.md"],
            "playbooks": content_hash([e for e in entries if PurePosixPath(e["path"]).parts[:2] == ("predictor",
                                                                                                     ".claude")])}


def build_snapshot(state: RunState, *, snapshot_id: RecordId, decision_id: RecordId,
                   decision_kind: str, market_values: Sequence[Mapping[str, Any]],
                   provenance: Mapping[str, Any], files: Sequence[Mapping[str, str]]) -> PendingRecord:
    """What the model saw, from the run state; decision_hash is linked to the decision in the batch."""
    c = state.cutoff
    if state.reasoning_id is None or not state.brief_hash:
        raise ValueError("a decision snapshot needs this run's brief and reasoning")
    seen = [{k: s[k] for k in ("report_id", "content_hash", "signals", "digest_builder_version")} for s in state.seen]
    body = {
        "contract": "snapshot", "schema_version": "1.0", "snapshot_id": snapshot_id, "decision_id": decision_id,
        "decision_kind": decision_kind, "decision_hash": PLACEHOLDER_HASH,
        "run": to_dict(c.ref()), "as_of": c.as_of, "stored_at": c.as_of, "signals": c.signals,
        "brief": state.brief_hash, "seen": [s for i, s in enumerate(seen) if s not in seen[:i]][:200],
        "read_ids": list(dict.fromkeys(state.read_ids))[:10000], "web": [dict(w) for w in state.web[:200]],
        "reasoning_ref": state.reasoning_id,
        "market_values": [dict(m) for m in market_values],
        "provenance": {k: provenance[k] for k in PROVENANCE_KEYS} | {"file_hashes": named_file_hashes(files)},
    } | ({"trigger": state.trigger} if state.trigger else {})
    assert_valid(body, "snapshot")
    return PendingRecord(record_type="snapshot", record_id=snapshot_id, body=body, run=c.ref(), as_of=c.as_of,
                         links={"decision_hash": (0, "hash")})


def swing_levels(store: Any, cutoff: Cutoff, buy: Observation) -> dict:
    """Technicals' level candidates, code's, filled once a pass (its question shows them, its Report stores them): the
    nearest swing low below the TT-bar buy and swing high above it (the technicals reader's swings), each at least the
    average daily range away. While the TT-bar's own closes give neither (too few for a swing), parity's (PKR a tola),
    scaled to the TT-bar buy by today's premium ratio: a parity proxy. With no support so near (the price at its
    lows), the nearest swing low below in parity's last 3 years, scaled by that ratio, with its day."""
    now, today = dec(buy.value), karachi_date(cutoff.as_of)
    closes = {s: [p for p in analysis.points(store, cutoff, s) if not p.monthly] for s in ("tt_bar_buy", "parity")}
    proxy = now / closes["parity"][-1].value if closes["parity"] else Decimal(1)   # today's premium ratio
    for series, pts in closes.items():
        ratio = proxy if series == "parity" else Decimal(1)
        try:
            rng = max(dec(analysis.daily_range(pts, LEVEL_RANGE_DAYS, today)["average"]) * ratio, Decimal("0.01"))
        except ValueError:
            rng = Decimal("0.01")
        highs, lows = analysis.swings(pts, today)
        support = max((p for p in lows if now - p.value * ratio >= rng), key=lambda p: p.value, default=None)
        resistance = min((p for p in highs if p.value * ratio - now >= rng), key=lambda p: p.value, default=None)
        if support or resistance:
            break
    out = {"basis": "parity proxy" if series == "parity" else series,
           **{k: p and dec_str(p.value * ratio, 2) for k, p in (("support", support), ("resistance", resistance))},
           "evidence": list(dict.fromkeys(i for p in (support, resistance) if p for i in p.ids))}
    if support is None and (low := max((p for p in analysis.swings(closes["parity"], today, LONG_SWING_DAYS)[1]
                                        if now - p.value * proxy >= rng), key=lambda p: p.value, default=None)):
        out |= {"support": dec_str(low.value * proxy, 2), "support_day": low.day.isoformat(),   # at its lows
                "evidence": out["evidence"] + list(low.ids)}
    return out


class WriteTools:
    """One per session, over the run's shared RunState: provenance is the session's."""

    def __init__(self, *, state: RunState, store: SqliteStoreReader, writer: StoreWriter, registries: Registries,
                 rules: Rules, settings: Settings, clock: Clock, provenance: Mapping[str, Any], runlog: RunLog):
        self.state, self.store, self.writer, self.registries = state, store, writer, registries
        self.rules, self.settings, self.clock = rules, settings, clock
        self.provenance, self.runlog = provenance, runlog

    def _log(self, type_: str, data: Mapping[str, Any], refs: Sequence[str]) -> None:
        """Under the write tools; a specialist pass's under its specialist, as its web calls are."""
        self.runlog.log(type_, self.state.role if self.state.role in self.state.picks else "write_tools", data=data,
                        refs=refs)

    def _store_receipt(self, receipt: Receipt) -> Receipt:
        """Under the run's cutoff; a review's under its own run and time, never the reviewed run's."""
        c, rv = self.state.cutoff, self.state.review
        run, at = (RunRef(**rv["run"]), to_utc_str(self.clock.now())) if rv else (c.ref(), c.as_of)
        body = {"receipt": receipt.contract(), "receipt_id": receipt.receipt_id, "record_id": receipt.record_id,
                "action": receipt.action, "status": receipt.status}
        self.writer.append_records([PendingRecord(record_type="receipt", record_id=receipt.receipt_id, body=body,
                                                  run=run, as_of=at)])
        return receipt

    def _shown_clock(self) -> Clock:
        """A receipt's clock: a review's pass A sees its cutoff, never now (nothing after it exists for that pass)."""
        return FrozenClock(self.state.cutoff.as_of) if (self.state.review or {}).get("pass") == "A" else self.clock

    def _refuse(self, tool: str, record_type: str, errors: Sequence[Problem]) -> Receipt:
        r = receipt(tool, record_type, run_id=self.state.cutoff.run_id, clock=self._shown_clock(), errors=errors)
        self._log("refusal", {"tool": tool, "receipt_id": r.receipt_id, "errors": [p.contract() for p in r.errors]},
                  [r.receipt_id])
        return self._store_receipt(r)

    def _accept(self, tool: str, pending: PendingRecord, log_type: str, warnings: Sequence[Problem] = (),
                **write: Any) -> Receipt:
        """Store one record, its receipt and the write's place in the run's order."""
        (stored,) = self.writer.append_records([pending])
        r = self._store_receipt(receipt(tool, stored.record_type, run_id=self.state.cutoff.run_id,
                                        clock=self._shown_clock(), stored=stored, warnings=warnings))
        entry = {"tool": tool, "record_id": stored.record_id, **write}
        self.state.writes.append(entry)
        self._log(log_type, entry | {"receipt_id": r.receipt_id, "hash": stored.hash}, [stored.record_id, r.receipt_id])
        return r

    def _gate(self, tool: str, stage: str) -> list[Problem]:
        """The session's role may use the tool, and the write is the one the run's order allows next."""
        st, want = self.state, next_stage(self.state.writes, self.state.critique_cap)
        if st.role != WRITER[tool]:
            return [_fe(f"The {st.role} cannot use {tool}.", None)]
        if stage != want:
            return [_fe("There is no view waiting for a critique." if tool == "write_critique" else NEXT_TEXT[want],
                        "stage" if tool == "write_view" else None)]
        return []

    def _bodies(self, stage: str) -> list[Mapping[str, Any]]:
        return [self.store.record(w["record_id"]).body for w in self.state.writes if write_stage(w) == stage]

    def latest_view(self) -> Mapping[str, Any] | None:
        views = [w for w in self.state.writes if w["tool"] == "write_view"]
        return self.store.record(views[-1]["record_id"]).body if views else None

    def _shown(self) -> dict[str, str | None]:
        """Ids this run showed the model, each with the producer of the Report it came from (None outside one): what
        it read (the snapshot's read_ids: the brief's prices, reports, history rows, news items, rates), the
        findings, metrics and evidence inside the reports it read, and any other id a reader's answer held (cited,
        never read for it)."""
        read = dict.fromkeys(self.state.read_ids)
        out: dict[str, str | None] = dict.fromkeys(self.state.shown_ids) | read
        for r in [self.store.record(i).body for i in read if i.startswith("rpt_")]:
            p = r["producer"]["name"]
            out |= {r["report_id"]: p} | {x[k]: p for part, k in (("findings", "finding_id"), ("metrics", "metric_id"),
                                                                  ("evidence", "evidence_id")) for x in r[part]}
        return out

    def _seen(self, shown: Mapping[str, str | None] | None = None) -> set[str]:
        """The ids this run showed and the URLs it searched or fetched: what may be cited."""
        return set(self._shown() if shown is None else shown) | {u for w in self.state.web for u in w["urls"]}

    def _unread(self, evidence: Sequence[str]) -> list[str]:
        """Cited news items not opened with read_news and URLs not fetched with WebFetch (a search result lists a page,
        it does not read it), in this pass or the run's sessions."""
        fetched = {u for w in self.state.web if w["tool"] == "WebFetch" for u in w["urls"]}
        return [h for h in dict.fromkeys(evidence) if (h.startswith("nws_") and h not in self.state.opened)
                or (h.startswith("http") and h not in fetched)]

    def _numbers(self, view: Mapping[str, Any]) -> list[Decimal]:
        """The numbers a view's text may claim: the run's (briefs, tool answers, web results) and its own."""
        return sorted({Decimal(n) for n in self.state.numbers} | _own_numbers(view))

    @staticmethod
    def _unsourced(texts: Sequence[str], numbers: Sequence[Decimal], before: set[Decimal] | None = None
                   ) -> list[Problem]:
        """One refusal per number the texts claim that is not among `numbers` (sorted), nor a written chain from them
        (chained()); one refused before in this run, only re-rounded, is told so (live 9 Dec: a pass lost its last
        resend on Rs 7,735 → Rs 7,734)."""
        cls = claims(texts)
        ok, before = chained(cls, numbers), set() if before is None else before

        def again(x: Decimal) -> str:
            return (" You wrote this figure before: re-rounding it does not show it, so write the step that makes it "
                    "or leave it out.") if any(abs(x - b) <= abs(b) / 200 for b in before) else ""
        bad = {cl[0]: cl[1] for cl in cls if cl not in ok}
        out = [_fe(f"{w}: no answer, page, record or brief of this run shows it (your tool input does not count), nor "
                   "is it one step (sum, difference, midpoint, product, ratio or %) from two numbers written with it, "
                   "each shown or itself such a step. Take it from a tool (convert_currency and convert_units for "
                   "longer sums), write each step, or leave it out." + again(x), None) for w, x in bad.items()]
        before |= set(bad.values())
        return out

    def _refused(self, texts: Sequence[str], numbers: Sequence[Decimal]) -> list[Problem]:
        return self._unsourced(texts, numbers, self.state.refused_claims)

    def _tt(self) -> dict[str, Observation | None]:
        return {s: rp.readable_latest(self.store, self.state, rp.TT_SERIES, s) for s in ("sell", "buy")}

    def _report(self, producer: str, findings: list[dict], summary: str, kind: str | None = None, **fields: Any
                ) -> dict:
        """A Report from the predictor, the critic or a specialist (kind agent), in this run, by this session's
        model."""
        c, now = self.state.cutoff, self.clock.now()
        request = {"request_id": new_id("req", now), "requested_by": "cycle", "asset": rp.ASSET, "question": None,
                   "categories": [], "since": None, "as_of": c.as_of, "max_findings": None, "params": {}}
        r = rp.report_shell(self.registries.card(producer, kind), request, self.state, self.clock)
        r["producer"]["model"], r["run"]["session_id"] = self.provenance["model"], self.provenance["session_id"]
        return r | {"status": "complete", "summary": summary, "findings": findings} | fields

    def _finding(self, type_: str, category: str, item: Mapping[str, Any], ext_key: str, ext: Mapping) -> dict:
        return {"finding_id": new_id("fnd", self.clock.now()), "type": type_, "category": category,
                "also_categories": [], "title": item["title"], "statement": item["statement"], "occurred_at": None,
                "published_at": None, "available_at": self.state.cutoff.as_of, "valid_until": None, "entities": [],
                "impact": None, "confidence": None, "importance": None, "assigned_by": "model", "evidence_ids": [],
                "metric_ids": [], "derived_from": [], "scenario_tags": [], "extensions": {ext_key: dict(ext)}}

    def _pending(self, body: dict) -> PendingRecord:
        r = body["run"]
        return PendingRecord(record_type="report", record_id=body["report_id"], body=body, as_of=body["as_of"],
                             run=RunRef(run_id=r["run_id"], root_run_id=r["root_run_id"], mode=r["mode"]))

    # --- write_reasoning
    def write_reasoning(self, tool_input: Mapping[str, Any]) -> Receipt:
        """Once per run, before the draft view: competing scenarios, at least one up and one down, each citing ids
        this run showed or URLs it searched or fetched; then a pre-mortem."""
        st, tool = self.state, "write_reasoning"
        if errors := self._gate(tool, "reasoning"):
            return self._refuse(tool, "reasoning", errors)
        if waiting := [f"{n} (subagent_type {n}_{k['pass']})" for n, k in st.picks.items() if k["pass"] and not any(
                p["specialist"] == n and p["kind"] == "first" and (p["report_id"] or p["status"] == "failed")
                for p in st.passes)]:
            return self._refuse(tool, "reasoning", [_fe("Your specialists have not all answered: ask " + ", ".join(
                waiting) + " with the Agent tool first; write_reasoning comes after their Reports.", None)])
        scenarios, seen = tool_input["scenarios"], self._seen()
        errors = [_fe(f"No scenario has the TT-bar going {d}: argue at least one way up and one way down.",
                      "scenarios") for d in ("up", "down") if d not in {s["direction"] for s in scenarios}]
        errors += [_fe(f"Scenario {i + 1} cites {h[:200]}, which this run did not show you: cite only ids from the "
                       "brief or a tool answer, or URLs you searched or fetched in this run.",
                       f"scenarios/{i}/evidence")
                   for i, s in enumerate(scenarios) for h in s["evidence"] if h not in seen]
        errors += self._refused([s[k] for s in scenarios for k in REASONING_TEXTS]
                                  + list(tool_input["premortem"].values()), sorted(Decimal(n) for n in st.numbers))
        if errors:
            return self._refuse(tool, "reasoning", errors)
        c, now = st.cutoff, self.clock.now()
        rid = new_id("rsn", now)
        body = {"contract": "reasoning", "schema_version": "1.0", "reasoning_id": rid, "written_at": to_utc_str(now),
                "as_of": c.as_of, "stored_at": to_utc_str(now), "run": to_dict(c.ref()), "scenarios": scenarios,
                "premortem": tool_input["premortem"]}
        held = [Problem(code="LAST_VIEW", level="warning", message=st.held_back)] if st.held_back else []
        st.numbers |= numbers_in(st.held_back or "")   # shown now: the view may quote them (Stage 17: fresh view first)
        r = self._accept(tool, PendingRecord(record_type="reasoning", record_id=rid, body=body, run=c.ref(),
                                             as_of=c.as_of), "reasoning", held)
        st.reasoning_id = rid
        return r

    # --- write_view
    def write_view(self, d: Mapping[str, Any]) -> Receipt:
        """The draft after the reasoning; the final after a critique, answering it. Code checks the chances, the
        drivers, the evidence, the numbers, the levels and the proposed trade, and for a final the answers, the
        strike rule and whether the critic checks it again (round 2)."""
        tool, stage = "write_view", d["stage"]
        if errors := self._gate(tool, stage):
            return self._refuse(tool, "report", errors)
        tt = self._tt()
        if tt["sell"] is None or tt["buy"] is None:
            return self._refuse(tool, "report", [_fe("No TT-bar buy and sell were stored by the cutoff, so no view "
                                                     "can be priced in this run.", "stage")])
        wakes, errors = self._wake_ups(d)
        plays, bad = self._playbook(d)
        errors += bad
        prev = rp.last_final(self.store, self.state.cutoff)
        since = (prev, *levels_since(self.store, self.state.cutoff, prev))
        body = self._view_body(d, tt, wakes, since, plays)
        errors += self._view_errors(body, d, dec(tt["sell"].value), since) + (
            self._answers(body) if stage == "final" else [])
        unread = dict.fromkeys(p["report_id"] for p in self.state.passes if stage == "draft" and p["report_id"]
                               and p["status"] != "failed" and p["report_id"] not in self.state.opened)
        errors += [_fe("Read every specialist Report of this run with get_report before the draft; not read yet: "
                       f"{', '.join(unread)}.", None)] * bool(unread)
        if errors:
            return self._refuse(tool, "report", errors)
        body["extensions"][SIGNALS]["prechecks"] = self._prechecks(body)
        round2 = body["extensions"][SIGNALS]["round2"]
        facts = [Problem(code=code, message=words, level="warning")
                for i, lv in enumerate(body["extensions"][SIGNALS]["levels"], 1) for code, words in (
                    ("LEVEL_HISTORY", lv.get("history_odds") and level_history(i, lv)),
                    ("LEVEL_PREMIUM", lv.get("premium_check") and f"Level {i} ({level_act(lv)} at "
                     f"{rp.fmt_rs(dec(lv['price']))}): r{premium_words(lv['premium_check'])[1:]}"),
                    ("LEVEL_EDGE", lv.get("edge") and edge_words(i, lv))) if words]
        each = dec(tt["sell"].value) + self.rules.packing_per_tola_pkr
        cash = ledger.book(self.store, self.state.cutoff, self.rules).cash
        facts += [Problem(code="BUDGET", level="warning", message=f"The cash ({rp.fmt_rs(cash)}) buys no tola at "
                          f"{rp.fmt_rs(each)} (TT-bar sell + packing): a wait needs no edge, no level is owed, and "
                          "no_level may say the budget is spent.")] * (
            cash < each and karachi_date(self.state.cutoff.as_of).isoformat() >= self.rules.goal_since)
        self.state.numbers |= numbers_in([p.message for p in facts])   # shown by code: the text may quote them
        warn = facts + [Problem(code="ROUND_TWO", message="Stored. The critic checks this final view again (round 2): "
                               "stop here; a fresh session writes the decision.", level="warning")] * round2
        return self._accept(tool, self._pending(body), "report", warn, stage=stage, round2=round2)

    def _stored(self, test: Mapping[str, Any]) -> bool:
        """A watch test's series is an active metric and its side one of the metric's."""
        return test["side"] in self.registries.watchable().get(test["series"], ())

    def _costed(self, d: Mapping[str, Any], horizon: str | None = None) -> dict | None:
        """The newest of the predictor's remaining_move_after_costs answers this run whose chances are its horizon's
        in this view (within 0.01): for `horizon` (any size) when given, else for a BUY one for its tolas."""
        p, chances = d["proposed"], {v["horizon"]: v["chances"] for v in d["views"]}
        fits = (lambda x: x["horizon"] == horizon) if horizon else (
            lambda x: p["action"] != "BUY" or x["tolas"] == p["tolas"])
        return next((x for x in reversed(self.state.after_costs) if fits(x) and (c := chances.get(x["horizon"]))
                     and all(abs(x[k] - dec(c[k])) <= Decimal("0.01") for k in ("up", "flat", "down"))), None)

    def _horizons(self, d: Mapping[str, Any], tt: Mapping[str, Observation], drivers: Any) -> list[dict]:
        """The views as stored: scored on the TT-bar buy at the cutoff; drivers(view) gives each one's finding ids."""
        c, now, buy = self.state.cutoff, {s: dec(o.value) for s, o in tt.items()}, tt["buy"]
        return [{"horizon": v["horizon"], "days": HORIZON_DAYS[v["horizon"]],
                 "ends_at": to_utc_str(parse_utc(c.as_of) + timedelta(days=HORIZON_DAYS[v["horizon"]])),
                 "reference": {"series": rp.TT_SERIES, "side": "buy", "value": dec_str(buy.value, 2),
                               "observation_id": buy.observation_id},
                 "flat_band": dec_str(rp.flat_band(now["sell"], now["buy"], self.rules.packing_per_tola_pkr)[0], 2),
                 "chances": dict(v["chances"]), "call": call(v["chances"]), "drivers": drivers(v),
                 "counterpoints": list(v.get("counterpoints", [])), "what_would_change": list(v["what_would_change"])}
                for v in sorted(d["views"], key=lambda v: HORIZON_DAYS.get(v["horizon"], 0))]

    def _view_body(self, d: Mapping[str, Any], tt: Mapping[str, Observation], wakes: list[dict],
                   since: tuple[Mapping[str, Any] | None, list[dict], list[dict]], plays: list[dict]) -> dict:
        stage, now = d["stage"], {s: dec(o.value) for s, o in tt.items()}
        drivers = [self._finding("driver", CATEGORY[x["channel"]], x, DRIVER, {k: x[k] for k in (
            "channel", "basis", "rupees_per_tola", "horizons", "evidence", "size_basis")}) for x in d["drivers"]]
        views = self._horizons(d, tt, lambda v: [f["finding_id"] for f in drivers
                                                 if v["horizon"] in f["extensions"][DRIVER]["horizons"]])
        draft, critique = (self._bodies("draft") or [None])[0], (self._bodies("critique") or [None])[-1]
        pts = {s: analysis.points(self.store, self.state.cutoff, s) for s in ("tt_bar_sell", "tt_bar_buy", "parity",
                                                                              "world") if d.get("levels")}
        week = d.get("levels") and analysis.premium_week(self.store, self.state.cutoff)
        costed, (prev, reached, _) = self._costed(d), since
        old = carried(d.get("levels", []), prev["extensions"][SIGNALS]["levels"] if prev else [],
                      self.state.cutoff.as_of)
        when = {n: x.get("at") for raw, x in zip(d.get("playbook", ()), plays)   # a matched event by either name
                for n in {e if isinstance(e, str) else e["name"] for e in (raw["event"], x["event"])}}
        signals = {"levels": [self._commit(self._level(lv, now, pts, week), lv, d, costed,
                                           old.get(i) and (old[i], prev)) | _after(lv, when)
                              for i, lv in enumerate(d.get("levels", []))],
                   "changed": d["changed"], **({"playbook": plays} if "playbook" in d else {}),
                   **{k: d[k] for k in ("no_level", "lowered_because", "fallback_skipped", "why_before", "why_lines",
                                        "biggest_risk") if d.get(k)},
                   **({"review_if": [dict(x) for x in d["review_if"]]} if d.get("review_if") else {}),
                   "wake_ups": wakes, "reached_since_last": [{k: x[k] for k in (
                       "price", "tolas", "set_on", "first_price", "sell", "at")} for x in reached],
                   "proposed": dict(d["proposed"]) | ({"waiting_cost": {"horizon": costed["horizon"], "rs_per_tola":
                                                                        dec_str(costed["waiting_cost"], 2)}}
                                                       if costed else {}),
                   "thesis": dict(d["thesis"]), "plan_summary": d["plan_summary"],
                   "long_view": dict(d["long_view"]), "answers": [dict(a) for a in d.get("answers", [])],
                   "draft_ref": draft and draft["report_id"], "critique_ref": critique and critique["report_id"],
                   "round2": False, "struck": [], "prechecks": {}} | (
            {"voices": [dict(r) for r in d["voices"]]} if "voices" in d else {})
        summary = f"{stage.capitalize()} view: {horizons_line({'views': views})}. Proposed: {trade(d['proposed'])}."
        return self._report("predictor", drivers, summary, opinion_stage=stage, views=views,
                            extensions={SIGNALS: signals})

    def _level(self, lv: Mapping[str, Any], now: Mapping[str, Decimal], pts: Mapping[str, Sequence[Any]],
               week: dict | None) -> dict:
        """A BUY level on the TT-bar sell (what you pay), a SELL level on the TT-bar buy (what you get); code stamps
        history's odds of reaching it within 7 and 28 days (its own board's daily closes, else parity's) and its
        premium facts (analysis.premium_check)."""
        side, other = ("sell", "buy") if lv["action"] == "BUY" else ("buy", "sell")
        price, board = dec(lv["price"]), f"tt_bar_{side}"
        odds = [r for days in (7, 28) if (r := analysis.reach_odds({board: pts[board], "parity": pts["parity"]},
                                                                   now=now[side], price=price, days=days))]
        return {"action": lv["action"], "tolas": lv["tolas"], "price": dec_str(price, 2), "reason": lv["reason"],
                "evidence": list(lv["evidence"]),
                "label": f"{level_act(lv)} if the case holds",
                "board": {"series": rp.TT_SERIES, "side": side}, "crosses": "above" if price > now[side] else "below",
                "board_now": dec_str(now[side], 2), "distance": dec_str(price - now[side], 2),
                "other_board_now": dec_str(now[other], 2)} | ({"history_odds": odds} if odds else {}) | (
            {"premium_check": pc} if (pc := analysis.premium_check(lv["action"], price, now["sell"] - now["buy"], pts,
                                                                   week)) else {})

    def _commit(self, x: dict, lv: Mapping[str, Any], d: Mapping[str, Any], costed: dict | None,
                carries: tuple[dict, Mapping[str, Any]] | None) -> dict:
        """Stage 15: a level's deadline, own odds and fallback as written; history's chance for the window nearest
        its deadline; a BUY's edge of waiting by its odds (expected_entry = reach_chance × price + (1 − reach_chance)
        × (TT-bar sell now + the waiting cost if above 0), the waiting cost of the horizon nearest its deadline when
        this run priced it, else the view's); its trail: the last final view's level it carries, else today, its
        price and its deadline."""
        today, end = karachi_date(self.state.cutoff.as_of), _date(lv["deadline"])
        out = {k: lv[k] for k in ("deadline", "reach_chance", "fallback", "fallback_why", "reach_because") if k in lv}
        if h := history_at(x | {"deadline": lv["deadline"]}, today):   # the figure the reach rule uses (0.9.5)
            out["history_chance"] = {"days": h[1], "share": dec_str(h[0], 2)}
        if lv["action"] == "BUY":
            days = (end - today).days if end else 0
            w = self._costed(d, "days" if days <= 7 else "weeks" if days <= 28 else "months") or costed
            rc, sell = dec(lv["reach_chance"]), dec(x["board_now"])
            entry = _entry(dec(x["price"]), sell, rc, w["waiting_cost"] if w else Decimal(0))
            out["edge"] = {"expected_entry": dec_str(entry, 0), "edge_rs": dec_str(sell - entry, 0),
                           "edge_pct": dec_str((sell - entry) / sell * 100, 2)} | ({"waiting_cost": {
                               "horizon": w["horizon"], "rs_per_tola": dec_str(w["waiting_cost"], 2)}} if w else {})
        m, prev = carries or (None, None)
        return x | out | (trail(m, prev) | {"first_deadline": m.get("first_deadline") or m.get("deadline")
                                            or lv["deadline"]} if m else
                          {"set_on": today.isoformat(), "first_price": x["price"], "first_deadline": lv["deadline"]})

    def _commitments(self, s: Mapping[str, Any], since: tuple[Mapping[str, Any] | None, list[dict], list[dict]],
                     can: int, tt_sell: Decimal) -> list[Problem]:
        """Stage 15, from the goal's start, while the cash buys a tola (`can`: how many): a wait needs an edge by its
        own odds; a level of the last final view reached since, or not yet due, is bought, kept (or moved toward the
        price), or dropped or lowered on new evidence (lowered_because); a due level's fallback buy, up to what the
        cash buys, is taken or skipped on new evidence (fallback_skipped)."""
        (prev, reached, expired), p, bar, errors = since, s["proposed"], self.rules.wait_edge_pct, []
        if not can:
            self.state.tag = "cash_short"
            return []
        buys = [lv for lv in s["levels"] if lv["action"] == "BUY"]
        gap = self.rules.reach_gap
        far = {}   # fix 0.9.4: a chance more than reach_gap above history's, no reason opened: capped there, refused
        for i, lv in enumerate(s["levels"]):
            h, rb = lv.get("history_chance") if lv["action"] == "BUY" else None, lv.get("reach_because")
            bad = self._unopened(rb["evidence"]) if rb else []
            if h and dec(lv["reach_chance"]) > dec(h["share"]) + gap and (not rb or bad):
                far[i] = (dec(h["share"]), h["days"], bad)

        def edge(i: int, lv: Mapping[str, Any]) -> Decimal:   # its edge %, at its capped chance where refused
            sell, rc = dec(lv["board_now"]), min(dec(lv["reach_chance"]), far[i][0] + gap if i in far else Decimal(1))
            w = dec(lv["edge"].get("waiting_cost", {}).get("rs_per_tola", "0"))
            return ((sell - _entry(dec(lv["price"]), sell, rc, w)) / sell * 100).quantize(Decimal("0.01"))
        best = max((edge(i, lv) for i, lv in enumerate(s["levels"]) if lv["action"] == "BUY"), default=None)
        wait = dec(p["waiting_cost"]["rs_per_tola"]) if "waiting_cost" in p else None
        paced = to_utc_str(parse_utc(self.state.cutoff.as_of) - timedelta(days=self.rules.step_gap_days))
        stepped = max((x.as_of for x in ledger.decisions(self.store, self.state.cutoff)
                       if x.body["action"] == "BUY" and x.as_of >= paced), default=None)   # a step bought lately
        quiet = to_utc_str(parse_utc(self.state.cutoff.as_of) + timedelta(hours=self.rules.event_quiet_hours))
        soon = next((x for x in s.get("playbook", ()) if isinstance(x["event"], str)   # calendar events only
                     and self.state.cutoff.as_of < x.get("at", "") <= quiet), None)
        why = s.get("why_before")
        bad = self._unopened(why["evidence"]) if why else []
        if p["action"] == "BUY" and soon and (not why or bad):
            errors.append(_fe(f"{soon['event']} comes at {fmt_pkt(soon['at'])}, within "
                              f"{self.rules.event_quiet_hours} hours: "
                              "a BUY before it needs why_before: why waiting those hours costs more, on news you "
                              "opened with read_news or pages you fetched this run"
                              + (f" (not opened: {', '.join(bad)})" if bad else "") + ".", "why_before"))
        no_edge = wait is not None and wait > -bar * tt_sell / 100 and (best is None or best < bar)
        closed = "market_closed" in self._tt()["sell"].flags   # a shut board fills nothing: what is owed waits for it
        if p["action"] == "HOLD" and not stepped and not soon and not closed and no_edge:   # a print's wait (Stage 16)
            errors.append(_fe(f"By your own odds, waiting isn't cheaper than buying now (waiting cost "
                              f"{rp.fmt_rs(wait)}; best level edge {'none' if best is None else f'{best}%'}): buy a "
                              "step now (1 tola is fine), or show a level nearer the price, or new evidence "
                              "(reach_because) that a level's odds beat history's.", "proposed/action"))
        for i, (h, n, bad) in far.items() if p["action"] == "HOLD" else ():
            lv, top = s["levels"][i], int((h + gap) * 100)   # never a limit above what passes, nor 10 points shown
            errors.append(_fe(f"Level {i + 1} ({rp.fmt_rs(lv['price'])}): your chance {rp.fmt_pct(lv['reach_chance'])} "
                              f"is {((dec(lv['reach_chance']) - h) * 100).to_integral_value(ROUND_CEILING)} points "
                              "above history's "
                              f"{rp.fmt_pct(h)} for {n} days: at most {top}% without reach_because. Say why in "
                              "reach_because, on news you opened with read_news or pages you fetched this run"
                              + (f" (not opened: {', '.join(bad)})" if bad else "")
                              + f", or use a chance of at most {top}%.", f"levels/{i}/reach_because"))
        hit = {(r["set_on"], r["first_price"]): r for r in reached}
        kept = {(lv["set_on"], lv["first_price"]): lv for lv in buys}
        olds = [lv for lv in (prev["extensions"][SIGNALS]["levels"] if prev else ()) if lv["action"] == "BUY"
                and (tuple(trail(lv, prev).values()) in hit or not due(lv, self.state.cutoff.as_of))]
        stale = self._stale(s.get("lowered_because"), prev)
        for lv in olds if p["action"] != "BUY" and stale is not None else ():
            key = tuple(trail(lv, prev).values())
            new, old = kept.get(key), dec(lv["price"])
            if new and (dec(new["price"]) >= old if lv["crosses"] == "below" else dec(new["price"]) <= old):
                continue
            r = hit.get(key)
            errors.append(_fe((f"Level {rp.fmt_rs(old)} was reached since the last run (sell {rp.fmt_rs(r['sell'])} "
                               f"at {fmt_pkt(r['at'])})" if r else f"Level {rp.fmt_rs(old)} (set "
                               f"{short_day(key[0])}) is {'lowered' if new else 'dropped'}")
                              + ": buy now, keep it, or say what new evidence (opened this run) changed the call in "
                              f"lowered_because.{stale_words(stale)}", "lowered_because"))
        owed = [lv for lv in expired if lv.get("fallback", {}).get("action") == "buy"] * (not soon and not closed)
        total = sum(lv["fallback"]["tolas"] for lv in owed)
        need = min(total, can)
        stale = self._stale(s.get("fallback_skipped"), prev)
        if need > (p["tolas"] if p["action"] == "BUY" else 0) and stale is not None:
            errors += [_fe(f"Level {rp.fmt_rs(lv['price'])}'s deadline ({short_day(lv['deadline'])}) has come "
                           f"unreached: its fallback is {fallback_words(lv)}. Propose BUY {need} tola"
                           f"{'s' * (need != 1)} or more" + (f" (the cash buys {can})" if total > can else "")
                           + ", or say what new evidence (opened this run) changed the call in fallback_skipped."
                           f"{stale_words(stale)}", "fallback_skipped") for lv in owed]
        if p["action"] == "BUY" and stepped and no_edge and not reached and not owed:   # paced, never rushed (owner)
            errors.append(_fe(f"Steps are paced: we bought {fmt_pkt(stepped)}, and within {self.rules.step_gap_days} "
                              "days of a buy a step needs a reason: a level reached, a fallback due, or waiting that "
                              f"costs more than {bar}% (yours: {rp.fmt_rs(wait) if wait is not None else 'none'}). "
                              "Hold for now: a wait needs no edge inside these days.", "proposed/action"))
        self.state.tag = (("level_reached" if reached else "deadline_buy" if owed else "no_edge_step" if no_edge
                           else "evidence_buy") if p["action"] == "BUY" else
                          "board_closed" if closed else "event_wait" if soon else "paced_wait" if stepped
                          else "wait_with_edge")   # Stage 17
        return errors

    def _stale(self, because: Mapping[str, Any] | None, prev: Mapping[str, Any] | None) -> list[str] | None:
        """A lowered_because or fallback_skipped's handles that are not new evidence (news opened this run with
        read_news, or pages fetched this run with WebFetch, that the last final view did not cite); None when it rests
        on new evidence only; [] when it is missing."""
        if not because:
            return []
        old, unopened = set(cited(prev)) if prev else set(), set(self._unopened(because["evidence"]))
        bad = [h for h in because["evidence"] if h in old or h in unopened]
        return bad or (None if because["evidence"] else [])

    def _unopened(self, evidence: Sequence[str]) -> list[str]:
        """The handles that are not news opened with read_news or pages fetched with WebFetch in this run."""
        fetched = {u for w in self.state.web if w["tool"] == "WebFetch" for u in w["urls"]}
        return [h for h in evidence if not ((h.startswith("nws_") and h in self.state.opened)
                                            or (h.startswith("http") and h in fetched))]

    def _playbook(self, d: Mapping[str, Any]) -> tuple[list[dict], list[Problem]]:
        """The playbook as stored (each event's time in UTC) and what is wrong with it: each event a calendar event by
        its name, or by its time ({name, at}: stored under the calendar name sharing the most words), or one from the
        news ({name, at} with a zoned time) citing a news item or page opened this run; each after the cutoff and within
        Rules.playbook_days; its branches' chances summing to 1 within cases.TOLERANCE, rescaled to exactly 1 (2
        places)."""
        c, out, errors = self.state.cutoff, [], []
        until = to_utc_str(parse_utc(c.as_of) + timedelta(days=self.rules.playbook_days))
        cal: dict[str, str] = {}   # each name's next time (a name recurs each year)
        for e in rp.calendar_events(self.registries):
            if e["status"] == "active" and e["kind"] != "holiday" and e["at"] > c.as_of:
                cal.setdefault(e["name"], e["at"])
        for i, x in enumerate(d.get("playbook", ())):
            ev, at, why = x["event"], None, None
            if isinstance(ev, str):
                at = cal.get(ev)
                names = "; ".join(n for n, t in cal.items() if c.as_of < t <= until)
                why = None if at else (f"Event {i + 1}: {ev[:80]} is not a calendar event: "
                                       + f"name one ({names}), or " * bool(names)
                                       + "give {name, at} from a news item or page opened this run.")
            else:
                try:
                    at = rp.model_time(ev["at"]) if "T" in ev["at"] else None
                except ValueError:
                    pass
                words = set(ev["name"].lower().split())
                if same := sorted((-len(words & set(n.lower().split())), n) for n, t in cal.items() if t == at):
                    ev, x = same[0][1], dict(x) | {"event": same[0][1]}   # at a calendar event's time: it (0.9.5)
                elif not at:
                    why = f"Event {i + 1} ({ev['name']}): at is a date-time with its zone."
                elif set(shut := self._unopened(x["evidence"])) == set(x["evidence"]):
                    why = (f"Event {i + 1} ({ev['name']}) is not on the calendar: cite the news item you opened or the "
                           f"page you fetched this run that dates it (not opened: {', '.join(shut)}; open it with "
                           "read_news this run).")
            name, total = ev if isinstance(ev, str) else ev["name"], sum(dec(b["chance"]) for b in x["branches"])
            if at and not why and not c.as_of < at <= until:
                why = (f"Event {i + 1} ({name}) is at {fmt_pkt(at)}: only events after the cutoff and within "
                       f"{self.rules.playbook_days} days; drop it.")
            errors += [_fe(why, f"playbook/{i}/event")] * bool(why) + [_fe(
                f"Event {i + 1} ({name}): its branches' chances sum to {total}: make them sum to 1 (each how likely "
                "that outcome is).", f"playbook/{i}/branches")] * (abs(total - 1) > cases.TOLERANCE)
            first = dec_str(dec(x["branches"][0]["chance"]) / (total or 1), 2)   # the two sum to exactly 1
            out.append(dict(x) | {"branches": [b | {"chance": p} for b, p in zip(x["branches"], (
                first, dec_str(1 - dec(first), 2)))]} | ({"at": at} if at and not why else {}))   # refused: no after
        return out, errors

    def _wake_ups(self, d: Mapping[str, Any]) -> tuple[list[dict], list[Problem]]:
        """The view's wake-ups as stored (times in UTC; a calendar event's time filled in) and what is wrong with each:
        its kind's condition only, checkable by code (a known series and side not already true, active categories, a
        forecaster with its own feed, a calendar event before it expires), expiring after the cutoff and within 7
        days; once the day has had an extra run, each needs why_another."""
        c, out, errors = self.state.cutoff, [], []
        day = to_utc_str(pkt_at(karachi_date(c.as_of), "00:00"))
        extra = any(r.kind == "event" and r.scheduled_for <= c.as_of for r in self.store.runs(since=day))
        fed = {f["forecaster_id"] for f in self.registries.raw["forecasters"]["items"]
               if f["status"] == "active" and f.get("feeds")}
        codes = self.registries.active(self.registries.categories, "code")
        for i, w in enumerate(d.get("wake_ups", ())):
            cond, why = dict(w["condition"]), []
            try:
                until, at = rp.model_time(w["expires_at"], end=True), rp.model_time(cond.get("at"))
            except ValueError:
                errors.append(_fe(f"Wake-up {i + 1}: times are a date-time with its zone, or YYYY-MM-DD (Karachi).",
                                  f"wake_ups/{i}"))
                continue
            kind, test, event = w["kind"], cond.get("test"), cond.get("event")
            match = [e for e in rp.calendar_events(self.registries) if e["name"] == event and e["status"] == "active"
                     and c.as_of < e["at"] <= until] if event else []
            why += [f"a {kind} wake-up's condition has {', '.join(WAKE[kind])} only"] * bool(
                set(cond) - {*WAKE[kind]} - ({"at"} if kind == "calendar" else set()))   # a calendar time: code's
            why += ["it expires after the cutoff, at most 7 days on"] * (
                not c.as_of < until <= to_utc_str(parse_utc(c.as_of) + timedelta(days=WAKE_DAYS)))
            if kind == "time" and not (at and c.as_of < at <= until):
                why.append("its time comes after the cutoff and by its expiry")
            elif kind == "price" and not (test and self._stored(test)):
                why.append("its test needs a stored series and side")
            elif kind == "price" and rp.tripped(self.store, self.state, test):
                why.append("its test is already true at the cutoff")
            elif kind == "news" and not (cond.get("categories") or cond.get("words")):
                why.append("it needs categories or words")
            elif kind == "voice" and cond.get("forecaster_id") not in fed:
                why.append(f"{cond.get('forecaster_id')} has no feed of its own: watch for it with a news wake-up's "
                           "words")
            elif kind == "calendar" and not match:
                why.append(f"no calendar event named {event!r} comes before it expires")
            why += [f"{x} is not a category" for x in cond.get("categories", ()) if x not in codes]
            why += ["the day has had an extra run: why_another says what is still unstable, what that run found and "
                    "why the next routine run is too late"] * (extra and not w.get("why_another"))
            why += ["why_another is only for a day that has had an extra run: leave it out"] * (
                not extra and bool(w.get("why_another")))
            errors += [_fe(f"Wake-up {i + 1}: {x}.", f"wake_ups/{i}") for x in why]
            cond |= {"at": match[0]["at"]} if match else {"at": at} if at else {}
            out.append({k: w[k] for k in ("kind", "reason", "why_another", "evidence") if k in w}
                       | {"condition": cond, "expires_at": until})
        return out, errors

    def _view_errors(self, body: Mapping[str, Any], d: Mapping[str, Any], tt_sell: Decimal,
                     since: tuple[Mapping[str, Any] | None, list[dict], list[dict]]) -> list[Problem]:
        shown, s = self._shown(), body["extensions"][SIGNALS]
        seen = self._seen(shown)
        errors = [] if sorted(v["horizon"] for v in d["views"]) == sorted(HORIZON_DAYS) else [
            _fe("views must hold one each for days, weeks and months.", "views")]
        hosts = {_host(u) for f in self.registries.feeds if is_voice(f)     # a voice's or an odds source's pages
                 for u in (f["url"], self.registries.source(f["source_id"])["url"])}
        voice = {h for x in d["drivers"] for h in x["evidence"] if (h.startswith("http") and _host(h) in hosts) or (
            h.startswith(("nws_", "http")) and any(VOICES in i.categories for i in self.store.select(
                NewsItem, "news_item", [("url = ?" if h.startswith("http") else "item_id = ?", h)], "version")))}
        for i, v in enumerate(body["views"]):
            if (total := sum(dec(x) for x in v["chances"].values())) != 1:
                errors.append(_fe(f"The {v['horizon']} chances sum to {total}, not 1.", f"views/{i}/chances"))
            if v["call"] != "flat" and not any(
                    x["basis"] == "fundamental" and v["horizon"] in x["horizons"]
                    and any((h.startswith(("nws_", "http")) and h not in voice) or shown.get(h) in ("news", "macro",
                                                                                                  "local")
                            for h in x["evidence"]) for x in d["drivers"]):
                errors.append(_fe(f"The {v['horizon']} view is called {v['call']}, but no fundamental driver acts on "
                                  "it with a news item, a news, macro or local Report or a web page as evidence: "
                                  "direction rests on news, policy, macro or local factors; prices, voices' notes and "
                                  "our own records only time the entry and check levels.", f"views/{i}"))
        errors += [_fe(f"{h[:200]} is cited, but this run did not show it: cite only ids from the brief or a tool "
                       "answer, or URLs you searched or fetched in this run.", "evidence")
                   for h in cited(body) if h not in seen]
        errors += [_fe(f"Driver {i + 1} cites {h[:200]}, which you have not read: {UNREAD}", f"drivers/{i}/evidence")
                   for i, x in enumerate(d["drivers"]) for h in self._unread(x["evidence"]) if h in seen]
        own = {dec(b["chance"]) for x in d.get("playbook", ()) for b in x["branches"]}   # its own, as written
        errors += self._refused(view_texts(body), sorted({*self._numbers(body), *own}))
        run = sorted(Decimal(n) for n in self.state.numbers)
        for i, x in enumerate(d["drivers"]):   # a size from a figure read and a conversion, not the view's own guess
            size, ok = ("", abs(dec(x["rupees_per_tola"])), False), chained(claims([x["size_basis"]]), run)
            ops, rates = sorted({c[1] for c in ok}), {c[1] / 100 for c in ok if c[2]}
            if size[1] and not (ops and (found(size, run) or derived(size, ops, rates))):
                errors.append(_fe(f"Driver {i + 1}'s {rp.fmt_rs(size[1])} a tola has no basis: write in size_basis the "
                                  "figure from its evidence that gives these rupees (with convert_units and "
                                  "convert_currency where units differ), or give 0 and say no source sizes it.",
                                  f"drivers/{i}/size_basis"))
        gaps = {abs(dec(lv["distance"])) for lv in s["levels"]}   # a live view gave a level's distance as an effect
        errors += [_fe(f"Driver {i + 1}'s {rp.fmt_rs(dec(f['extensions'][DRIVER]['rupees_per_tola']))} a tola is a "
                       "level's distance from the price now, not this driver's own effect: work it from its evidence "
                       "(a world-gold or rupee move on today's price), or 0 if no source sizes it.", f"drivers/{i}")
                   for i, f in enumerate(body["findings"]) if f["type"] == "driver"
                   and abs(dec(f["extensions"][DRIVER]["rupees_per_tola"])) in gaps - {0}]
        for i, lv in enumerate(s["levels"]):   # how close a level may be is the critic's judgment (C4, C13)
            if lv["action"] == "BUY" and lv["tolas"] == "all":
                errors.append(_fe(f"Level {i + 1}: a BUY level needs whole tolas.", f"levels/{i}/tolas"))
            elif not dec(lv["distance"]):
                errors.append(_fe(f"Level {i + 1} ({lv['label']}) is the TT-bar {lv['board']['side']} now: a level "
                                  "is a price to re-decide at, away from it.", f"levels/{i}/price"))
        p, book = s["proposed"], ledger.book(self.store, self.state.cutoff, self.rules)
        errors += [_fe("No BUY level: say why in no_level, what the evidence favours instead (we only buy: buy now, "
                       "or a level or event to buy at).", "no_level")] * (
            not s.get("no_level") and all(lv["action"] != "BUY" for lv in s["levels"]))
        today = karachi_date(self.state.cutoff.as_of)
        buying = today.isoformat() >= self.rules.goal_since   # the buying goal never sells, nor sets a level to
        errors += [_fe("This goal only buys: a level is a price to buy at.", f"levels/{i}/action")
                   for i, lv in enumerate(s["levels"]) if buying and lv["action"] == "SELL"]
        if p["action"] == "SELL" and buying:
            errors.append(_fe("This goal only buys: propose BUY n tolas now, or HOLD (wait) with a plan.",
                              "proposed/action"))
        elif (p["action"] == "HOLD") != (p["tolas"] == 0):
            errors.append(_fe("HOLD proposes 0 tolas; BUY at least 1.", "proposed/tolas"))
        elif why := ledger.refusal(book, p["action"], p["tolas"], tt_sell, self.rules):
            errors.append(_fe(why, "proposed/tolas"))
        elif p["action"] == "BUY" and "market_closed" in (sell := self._tt()["sell"]).flags:   # no fill at a shut board
            errors.append(_fe(f"The local market is closed: the TT-bar sell read at {fmt_pkt(sell.observed_at)} is "
                              "marked closed, so no one can buy at it. Propose HOLD; a run with an open board can "
                              "buy.", "proposed/action"))
        elif "waiting_cost" not in p:
            errors.append(_fe(f"Call remaining_move_after_costs for {p['tolas'] or 'any number of'} tolas and a "
                              "horizon, with scenarios whose chances of up, flat and down (its chances_by_flat_band) "
                              "are that horizon's chances in this view, within 0.01: the trade and the cost of waiting "
                              "rest on its rupees after costs for that view.", "proposed/tolas"))
        span = timedelta(days=self.rules.level_deadline_max_days)
        for i, lv in enumerate(s["levels"]):
            end, f = _date(lv["deadline"]), lv["fallback"]
            last = min(today, date.fromisoformat(lv["set_on"])) + span
            last = min(last, _date(lv["first_deadline"]) or last) if lv["set_on"] < today.isoformat() else last
            errors += [_fe(f"Level {i + 1}: its deadline is a real Karachi date after today, by {last} at the latest"
                           + (f" (it carries the level first set at {rp.fmt_rs(lv['first_price'])} on "
                              f"{short_day(lv['set_on'])})" if lv["set_on"] < today.isoformat() else "") + ".",
                           f"levels/{i}/deadline")] * (not (end and today < end <= last))
            errors += [_fe(f"Level {i + 1}: a fallback buy needs its tolas.", f"levels/{i}/fallback")] * (
                f["action"] == "buy" and "tolas" not in f)
            errors += [_fe(f"Level {i + 1}: a fallback of none needs fallback_why: why not buy at market if the level "
                           "is not reached by its deadline.", f"levels/{i}/fallback_why")] * (
                f["action"] == "none" and not lv.get("fallback_why"))
        errors += [_fe(f"Level {i + 1}: after is a playbook event's name or a date-time with its zone.",
                       f"levels/{i}/after") for i, lv in enumerate(s["levels"])
                   if "after" in lv and "after_at" not in lv]
        errors += [_fe(f"Level {i + 1}: its after ({fmt_pkt(lv['after_at'])}) is past its deadline day: wait for an "
                       "earlier event, or set a later deadline.", f"levels/{i}/after")
                   for i, lv in enumerate(s["levels"]) if lv.get("after_at") and _date(lv["deadline"])
                   and lv["after_at"] > rp.model_time(lv["deadline"], end=True)]
        can = int(book.cash // (tt_sell + self.rules.packing_per_tola_pkr))   # the tolas the cash buys
        errors += self._commitments(s, since, can, tt_sell) if buying else []
        t, by = d["thesis"], _date(d["thesis"]["by"])
        errors += [_fe("The call's test needs a stored series and one of its sides: "
                       f"{self.registries.watchable_words()}.", "thesis/test")] * (not self._stored(t["test"]))
        errors += [_fe(f"The call's by is a real Karachi date after today, by {today + timedelta(days=CALL_DAYS)} "
                       "at the latest.", "thesis/by")] * (not (by and today < by <= today + timedelta(days=CALL_DAYS)))
        last = today + timedelta(days=self.rules.review_if_days)
        for i, x in enumerate(d.get("review_if", ())):   # Stage 17, optional: a test still to come, within 30 days
            why = ("its test needs a stored series and one of its sides" if not self._stored(x["test"]) else
                   "its test is already true at the cutoff" if rp.tripped(self.store, self.state, x["test"]) else
                   None if (end := _date(x["by"])) and today < end <= last else
                   f"its by is a real Karachi date after today, by {last} at the latest")
            errors += [_fe(f"review_if {i + 1}: {why}.", f"review_if/{i}")] * bool(why)
        if d["stage"] == "draft" and s["answers"]:
            errors.append(_fe("A draft has no answers: they come in the final view, after the critique.", "answers"))
        # with specialists on, the voices table answers each one at 0.6 or above against a call, citing its Report
        firsts = {n: rec for n, rec in rp.specialist_firsts(self.store, self.state).items() if rec}
        rows, mine = {(r["voice"], r["horizon"]) for r in s.get("voices", ())}, {v["horizon"]: v["call"]
                                                                                 for v in body["views"]}
        return errors + [
            _fe(f"{name} gives the {v['horizon']} {x} {rp.fmt_pct(v['chances'][x])}, against your "
                f"{mine[v['horizon']]}: add a voices row for it (agree or not, why, its Report id).", "voices")
            for name, rec in firsts.items() if name != rp.TECHNICALS   # its chances: which level first
            for v in rec.body.get("views", ()) for x in ("up", "flat", "down")
            if dec(v["chances"][x]) >= rp.OPPOSING and mine[v["horizon"]] != x and (name, v["horizon"]) not in rows
        ] + [_fe(f"Voices row {i + 1} ({r['voice']}) does not cite its Report {firsts[r['voice']].record_id}.",
                 f"voices/{i}/evidence") for i, r in enumerate(s.get("voices", ()))
             if r["voice"] in firsts and firsts[r["voice"]].record_id not in r["evidence"]]

    def _answers(self, body: dict) -> list[Problem]:
        """A final's answers: every blocking, major or C9 objection of the critique answered (a reject with evidence).
        Sets round2 and struck: a rejected blocking objection, or a trade changed since the draft, sends the final
        back to the critic while critiques are left; at the cap a rejected blocking objection strikes its target (a
        driver: with the evidence it rests on), which the final may not cite."""
        st, s = self.state, body["extensions"][SIGNALS]
        critique, draft = self._bodies("critique")[-1], self._bodies("draft")[0]
        objections = {f["finding_id"]: f["extensions"][OBJECTION] for f in critique["findings"]}
        answers = {a["objection"]: a for a in s["answers"]}
        errors = [_fe(f"{a['objection']} is not an objection of critique {critique['report_id']}.", "answers")
                  for a in s["answers"] if a["objection"] not in objections]
        errors += [_fe("Answer each objection once.", "answers")] if len(answers) < len(s["answers"]) else []
        errors += [_fe(f"Answer objection {oid} ({o['check']}, {o['severity']}): accept it, or reject it with a reason "
                       "and evidence.", "answers") for oid, o in objections.items()
                   if (o["severity"] != "minor" or o["check"] == "C9") and oid not in answers]
        errors += [_fe(f"Your reject of {a['objection']} needs evidence: an id or URL this run showed.", "answers")
                   for a in s["answers"] if a["verdict"] == "reject" and not a["evidence"]]
        rejected = [objections[k] for k, a in answers.items() if a["verdict"] == "reject" and k in objections
                    and objections[k]["severity"] == "blocking"]
        p, dp = s["proposed"], draft["extensions"][SIGNALS]["proposed"]
        left = sum(write_stage(w) == "critique" for w in st.writes) < min(st.critique_cap, MAX_CRITIQUES)
        s["round2"] = left and bool(rejected or (p["action"], p["tolas"]) != (dp["action"], dp["tolas"]))
        rested = {f["finding_id"]: f["extensions"][DRIVER]["evidence"]
                  for f in self.store.record(critique["extensions"][CHECKLIST]["reviews"]).body["findings"]}
        s["struck"] = [] if s["round2"] else list(dict.fromkeys(
            h for o in rejected if o["target"] for h in [o["target"], *rested.get(o["target"], [])]))
        return errors + [_fe(f"{t[:200]} is struck: you rejected a blocking objection against it at the critique "
                             "cap, so leave it out of your evidence, or accept the objection.", "evidence")
                         for t in s["struck"] if t in cited(body)]

    def _prechecks(self, view: Mapping[str, Any]) -> dict:
        """The part of C1's existence check write_view does not refuse, before the critic starts: how many URLs the
        view cites and how many were opened (not only a search result)."""
        opened = {u for w in self.state.web if w["tool"] == "WebFetch" for u in w["urls"]}
        urls = [h for h in cited(view) if h.startswith("http")]
        return {"urls_cited": len(urls), "urls_opened": sum(u in opened for u in urls)}

    # --- write_critique
    # --- a review (Stage 17 step 2): pass A's judgement, pass B's conclusion
    def write_judgement(self, d: Mapping[str, Any]) -> Receipt:
        """Pass A, at the reviewed run's cutoff: misread ids were read by that run; would_have's tolas for a BUY."""
        rv, w = self.state.review or {}, d["would_have"]
        errors = self._review_errors("write_judgement", d) + [
            _fe(f"Misread {i + 1}: {x['id']} was not read by the run under review.", f"misread/{i}")
            for i, x in enumerate(d.get("misread", ())) if x["id"] not in rv.get("read", ())]
        errors += [_fe("would_have: whole tolas for a BUY, null for a HOLD.", "would_have/tolas")] * (
            (w["action"] == "BUY") != (w["tolas"] is not None))
        return self._review("write_judgement", d, errors)

    def write_review(self, d: Mapping[str, Any]) -> Receipt:
        """Pass B, after the outcome: the conclusion must fit the decision and the evidence (missed: named; misread:
        read by its run; rule-forced: a code rule's tag; rushed: a BUY; too patient: a HOLD)."""
        rv, c = self.state.review or {}, d["conclusion"]
        a, action, seen = rv.get("a") or {}, (rv.get("reviewed") or {}).get("action"), self._seen()
        why = {"missed_evidence": not (d.get("missed") or a.get("missed")) and "name the evidence it missed in missed",
               "misread": not (a.get("misread") or set(rv.get("read", ())) & set(d.get("evidence", ())))
               and "cite in evidence what its run read and misjudged",
               "rule_forced": rv.get("tag") not in FORCED and f"its tag ({rv.get('tag')}) is no code rule's",
               "rushed": action != "BUY" and "only a BUY is rushed",
               "too_patient": action != "HOLD" and "only a HOLD is too patient"}.get(c)
        errors = self._review_errors("write_review", d) + [_fe(f"{c}: {why}.", "conclusion")] * bool(why) + [
            _fe(f"Evidence {h} was not shown to you.", "evidence") for h in d.get("evidence", ())
            if h not in seen]
        return self._review("write_review", d, errors)

    def _review_errors(self, tool: str, d: Mapping[str, Any]) -> list[Problem]:
        """This session's one write; each missed id shown to it, stored by the reviewed cutoff, unread by that run;
        each number its texts claim shown in this pass (ARCHITECTURE §4)."""
        rv, seen = self.state.review, self._seen()
        if self.state.role != WRITER[tool] or not rv or tool != rv["tool"] or any(w["tool"] == tool
                                                                               for w in self.state.writes):
            return [_fe(f"{tool} is not this session's write, or it is stored already.", None)]
        texts = [d[k] for k in ("why", "what_changed") if k in d] + [x["why"] for k in ("missed", "misread")
                                                                     for x in d.get(k, ())]
        return [_fe(f"Missed {i + 1}: {x['id']} {why}.", f"missed/{i}") for i, x in enumerate(d.get("missed", ()))
                if (why := "was not shown to you" if x["id"] not in seen else
                    "was read by the run under review" if x["id"] in rv["read"] else
                    self._not_stored_by(x["id"], rv["gate"]))
                ] + self._refused(texts, sorted(Decimal(n) for n in self.state.numbers))

    def _not_stored_by(self, h: str, gate: Mapping[str, Any]) -> str | None:
        """Why `h` is no evidence stored by `gate`, else None: a news item, a reading or a record readable at it; a
        finding, evidence or metric by the Report this pass read it in."""
        if h[:4] in ("fnd_", "evd_", "met_"):
            if not (rs := [r for i in dict.fromkeys(self.state.read_ids) if i.startswith("rpt_")
                           and h in ids_in((r := self.store.record(i)).body)]):
                return "is in no Report you have read: read its Report first"
            ok = any(readable(record_gate(r), gate) for r in rs)
        elif h.startswith("nws_"):
            ok = any(readable(news_gate(i), gate) for i in self.store.select(NewsItem, "news_item", [
                ("item_id = ?", h)], "version"))
        elif h.startswith("obs_"):
            ok = any(readable(observation_gate(o), gate) for o in self.store.select(Observation, "observation", [
                ("observation_id = ?", h)], "observed_at"))
        else:
            ok = bool(r := self.store.record(h)) and readable(record_gate(r), gate)
        return None if ok else "was not stored by its cutoff"

    def _review(self, tool: str, d: Mapping[str, Any], errors: list[Problem]) -> Receipt:
        """The pass's record: its own run and time (never the reviewed run's, so no later pass A reads it)."""
        if errors:
            return self._refuse(tool, "review", errors)
        rv, now = self.state.review, self.clock.now()
        rid, at = new_id("rev", now), to_utc_str(now)
        body = {"contract": "review", "schema_version": "1.0", "review_id": rid, "pass": rv["pass"], "run": rv["run"],
                "as_of": at, "stored_at": at, "reviewed": rv["reviewed"], "trigger": rv["trigger"],
                "model": self.provenance["model"], **({"a_ref": rv["a"]["review_id"]} if rv.get("a") else {}), **d}
        return self._accept(tool, PendingRecord(record_type="review", record_id=rid, body=body,
                                                run=RunRef(**rv["run"]), as_of=at), "review")

    def write_critique(self, d: Mapping[str, Any]) -> Receipt:
        """The critic's objections to the latest view and its checklist (pass, fail or n_a per check)."""
        tool = "write_critique"
        if errors := self._gate(tool, "critique"):
            return self._refuse(tool, "report", errors)
        view, seen = self.latest_view(), self._seen()
        reasoning = self.store.record(self.state.reasoning_id).body
        targets = {f["finding_id"] for f in view["findings"]} | set(cited(view)) | {
            h for sc in reasoning["scenarios"] for h in sc["evidence"]}
        checks = {c["check"]: c["result"] for c in d["checks"]}
        failed = {o["check"] for o in d["objections"]}
        errors = [] if len(checks) == len(d["checks"]) == len(CHECKS) else [
            _fe(f"checks must hold each of C1 to C{len(CHECKS)} once.", "checks")]
        for i, o in enumerate(d["objections"]):
            where, t = f"Objection {i + 1} ({o['check']})", o.get("target")
            bad = [(o["severity"] == "blocking" and o["check"] not in BLOCKING_CHECKS,
                    f"{where} can be major or minor, not blocking: blocking is for C1, C2, C8, C10 and C12."),
                   (o["severity"] == "blocking" and not t, f"{where} is blocking, so it names its target: a driver id "
                    "of the view, or an id or URL it or the reasoning cites."),
                   (bool(t) and t not in targets, f"{where} targets {str(t)[:200]}, which is not a driver of view "
                    f"{view['report_id']} nor anything it or the reasoning cites."),
                   (checks.get(o["check"]) != "fail", f"{where}: mark {o['check']} fail in the checklist.")]
            errors += [_fe(m, f"objections/{i}") for b, m in bad if b]
            errors += [_fe(f"{where} cites {h[:200]}, which this run did not show you.", f"objections/{i}/evidence")
                       for h in o.get("evidence", []) if h not in seen]
        errors += [_fe(f"{c} is marked fail but has no objection: add one, or mark it pass or n_a.", "checks")
                   for c, r in checks.items() if r == "fail" and c not in failed]
        if errors:
            return self._refuse(tool, "report", errors)
        objections = [self._finding("objection", "other", o, OBJECTION, {
            "check": o["check"], "severity": o["severity"], "target": o.get("target"), "fix": o["fix"],
            "evidence": list(o.get("evidence", []))}) for o in d["objections"]]
        n = {s: sum(o["severity"] == s for o in d["objections"]) for s in ("blocking", "major", "minor")}
        checklist = {"reviews": view["report_id"], "reasoning": self.state.reasoning_id,
                     "round": sum(write_stage(w) == "critique" for w in self.state.writes) + 1,
                     "checks": [dict(c) for c in d["checks"]]}
        body = self._report("critic", objections, f"Critique of view {view['report_id']}: "
                            f"{n['blocking']} blocking, {n['major']} major, {n['minor']} minor objections.",
                            extensions={CHECKLIST: checklist})
        return self._accept(tool, self._pending(body), "report")

    # --- write_report
    def write_report(self, d: Mapping[str, Any]) -> Receipt:
        """A specialist's one Report for its running pass: views, findings in its own categories citing what this
        pass was shown, watch items on known series (an item of its last Report carried by id); code fills the rest."""
        st, tool, tt = self.state, "write_report", self._tt()
        p = next((p for p in st.passes if p["specialist"] == st.role and p["status"] == "running"
                  and not p["report_id"]), None)
        if p is None or tt["sell"] is None or tt["buy"] is None:
            return self._refuse(tool, "report", [_fe(
                "No TT-bar buy and sell were stored by the cutoff, so no view can be priced in this run." if p else
                "No pass of yours is waiting for a Report: it is stored, or its time is up. Stop now.", None)])
        card, seen, c = self.registries.card(st.role, "agent"), self._seen(), st.cutoff
        own, good = rp.card_scope(card), rp.good_reports(self.store, c, st.role)
        live = {w["watch_id"]: w for w in (rp.live_watch(good[-1].body, c.as_of) if good else [])}
        carry = [w["carry"] for w in d["watch"] if w.get("carry")]
        errors = [] if sorted(v["horizon"] for v in d["views"]) == sorted(HORIZON_DAYS) else [
            _fe("views must hold one each for days, weeks and months.", "views")]
        errors += [_fe(f"The {v['horizon']} chances sum to {t}, not 1.", f"views/{i}/chances")
                   for i, v in enumerate(d["views"]) if (t := sum(dec(x) for x in v["chances"].values())) != 1]
        errors += [_fe(f"Finding {i + 1} is in {f['category']}, not one of your categories: "
                       f"{', '.join(card['categories'])}.", f"findings/{i}/category")
                   for i, f in enumerate(d["findings"])
                   if f["category"] not in self.registries.active(self.registries.categories, "code")
                   or not own.keeps(f["category"])]
        errors += [_fe(f"Finding {i + 1} cites {h[:200]}, which this pass did not show you: cite only ids a tool "
                       "answer showed you, or URLs you read.", f"findings/{i}/evidence")
                   for i, f in enumerate(d["findings"]) for h in f["evidence"] if h not in seen]
        errors += [_fe(f"Finding {i + 1} cites {h[:200]}, which you have not read: {UNREAD}", f"findings/{i}/evidence")
                   for i, f in enumerate(d["findings"]) for h in self._unread(f["evidence"]) if h in seen]
        errors += [_fe(f"Watch item {i + 1}: {w['test']['series']} {w['test']['side']} is not a stored series and "
                       "side.", f"watch/{i}/test") for i, w in enumerate(d["watch"])
                   if not w.get("carry") and w.get("test") and not self._stored(w["test"])]
        errors += [_fe(f"Watch item {i + 1} is already true at the cutoff: watch for what would prove your view "
                       "wrong, not what is.", f"watch/{i}/test") for i, w in enumerate(d["watch"])
                   if not w.get("carry") and w.get("test") and rp.tripped(self.store, st, w["test"])]
        errors += [_fe(f"{w} is not an open watch item of your last Report (carry each once).", "watch")
                   for w in dict.fromkeys(carry) if w not in live or carry.count(w) > 1]
        errors += [_fe(f"Watch item {i + 1}: a new item needs its text and test (an item you keep: carry alone).",
                       f"watch/{i}") for i, w in enumerate(d["watch"]) if not w.get("carry")
                   and not (w.get("text") and w.get("test"))]
        errors += [_fe("A surface pass says how much is new: change_size none, minor or major.", "change_size")
                   ] * (p["pass"] == "surface" and not d.get("change_size"))
        voices = own.keeps(VOICES)
        errors += [_fe("Only the voices specialist writes calls and a digest.", "calls")] * (
            not voices and bool(d.get("calls") or d.get("digest")))
        errors += [_fe("Write your digest: the consensus, the bank range, local voices, positioning, the highest "
                       "and lowest dated target.", "digest")] * (voices and not d.get("digest"))
        errors += [_fe(f"The digest's {k} cites {h[:200]}, which this pass did not show you.", f"digest/{k}")
                   for k, line in (d.get("digest") or {}).items() if line for h in line["evidence"] if h not in seen]
        errors += self._case_errors(d, p)
        calls, problems = self._calls(d.get("calls", ()), own, seen)
        asks = d.get("tool_requests", ())   # a tool it lacks: stored for the owner, never built or run here
        errors += [_fe(f"Tool request {x['name']}'s test {k + 1} cites {h[:200]}, which this pass did not show you.",
                       f"tool_requests/{i}/tests/{k}/evidence")
                   for i, x in enumerate(asks) for k, t in enumerate(x["tests"]) for h in t["evidence"]
                   if h not in seen]
        errors += [_fe(f"Tool request {x['name']}'s test {k + 1} cites no stored id: a test case comes from stored "
                       "data.", f"tool_requests/{i}/tests/{k}/evidence")
                   for i, x in enumerate(asks) for k, t in enumerate(x["tests"])
                   if all(h.startswith(("http://", "https://")) for h in t["evidence"])]
        texts = [x["purpose"] for x in asks] + [s for x in asks for t in x["tests"] for s in (t["given"], t["expect"])]
        texts += [d["summary"]] + [t for f in d["findings"] for t in (f["title"], f["statement"],
                                                                     f["impact"]["rationale"])] + [
            t for v in d["views"] for t in v.get("counterpoints", []) + v["what_would_change"]] + [
            x["text"] for x in (d.get("digest") or {}).values() if x] + [x["claim"] for x in d.get("calls", ())]
        own_numbers = {dec(x) for v in d["views"] for x in v["chances"].values()} | {
            dec(lv) for x in d.get("calls", ()) for lv in (x.get("target"), x.get("invalidation")) if lv is not None}
        shown = sorted({Decimal(n) for n in st.numbers} | own_numbers)
        problems += self._refused(texts + [t for x in d["watch"] if not x.get("carry") and x.get("text")
                                           and x.get("test") for t in _watch_texts(x)],
                                    shown)
        acts = [x for k in ("opens", "updates") for x in (d.get("cases") or {}).get(k, ())]   # a case's own numbers
        scen = [s for x in acts for k in ("scenarios", "scenarios_from_today", "reweight") for s in x.get(k) or ()]
        problems += self._refused([x["note"] for x in acts if x.get("note")] + [s["label"] for s in scen
                                                                                  if "move_low_pct" in s],
                                    sorted(set(shown) | {abs(dec(s[k])) for s in scen for k in (
                                        "probability", "move_low_pct", "move_high_pct") if k in s}))
        problems += [_fe(f"Watch item {i + 1} carries {c[0]} from your last Report, which this pass has not seen: "
                         "restate it with a number from a tool, or drop it.", f"watch/{i}")
                     for i, x in enumerate(d["watch"]) if x.get("carry") in live
                     for c in claims(_watch_texts(live[x["carry"]])) if not found(c, shown)]
        if errors := errors + problems:
            return self._refuse(tool, "report", errors)
        findings = [self._finding("analysis", f["category"], f, FINDING, {"evidence": list(f["evidence"])})
                    | {"impact": dict(f["impact"])} for f in d["findings"]]
        if asks:   # asked in this run, or in a decided run whose email listed it: emailed once
            sent = {x.body["run"]["root_run_id"] for x in ledger.decisions(self.store, c)} | {c.root_run_id}
            known = {f["extensions"][TOOL_REQUEST]["name"] for r in self.store.records("report")
                     if r.body["run"]["root_run_id"] in sent and readable(record_gate(r), c.gate_run())
                     for f in r.body["findings"] if TOOL_REQUEST in f["extensions"]}
            asks = [x for x in asks if x["name"] not in known]
        requests = [self._finding("tool_request", card["categories"][0], {"title": f"Tool request: {x['name']}",
                                                                          "statement": x["purpose"]},
                                  TOOL_REQUEST, x) for x in asks]
        views = self._horizons(d, tt, lambda v: [f["finding_id"] for f in findings
                                                 if f["impact"]["direction"] == call(v["chances"])])
        until = to_utc_str(parse_utc(c.as_of) + timedelta(days=WATCH_DAYS))
        watch = [live.pop(w["carry"]) | {"disposition": "carried"} if w.get("carry") else {
            "watch_id": new_id("wch", self.clock.now()), "text": w["text"], "until": until, "refs": [],
            "disposition": "new", "test": dict(w["test"])} for w in d["watch"]]
        extra = {DIGEST: dict(d["digest"])} if voices else {LEVELS: p["levels"]} if st.role == rp.TECHNICALS else {}
        if (d.get("cases") or {}).get("opens") or (d.get("cases") or {}).get("updates"):
            extra[cases.CASES] = self._cases(d["cases"], findings, tt["sell"])
        failed = ", ".join(dict.fromkeys(st.failed_tools))   # a tool that failed inside leaves the Report partial
        dropped = [{"watch_id": w["watch_id"], "disposition": "dropped"} for w in live.values()]   # its id only
        body = self._specialist_report(p, d["summary"], findings=findings + calls + requests, views=views,
                                       extensions=extra,
                                       **({"status": "partial", "status_reason": f"These tools failed in this pass: "
                                                                                 f"{failed}."} if failed else {}),
                                       continuity=self._continuity(p, good, views, d["view_status"], watch + dropped,
                                                                   d.get("change_size")))
        (stored,) = self.writer.append_records([self._pending(body)])
        r = self._store_receipt(receipt(tool, "report", run_id=c.run_id, clock=self.clock, stored=stored))
        p.update(report_id=stored.record_id, receipt_id=r.receipt_id)
        self.runlog.log("report", st.role, data={"tool": tool, "record_id": stored.record_id, "pass": p["pass"],
                                                 "receipt_id": r.receipt_id, "hash": stored.hash},
                        refs=[stored.record_id, r.receipt_id])
        return r

    def _case_errors(self, d: Mapping[str, Any], p: Mapping[str, Any]) -> list[Problem]:
        """News, macro and local only: an open on a deep pass, on one of its findings, at most 5 open after this
        Report's updates; an update to an open case of its own, once, with a reweight of the same labels or new
        scenarios, not both; a deep pass restates every open case. Scenarios: 2 to 4, low to high, chances near 1."""
        x, role = d.get("cases") or {}, self.state.role
        opens, updates = x.get("opens", ()), x.get("updates", ())
        if role not in cases.OWNERS:
            return [_fe("Only the news, macro and local specialists keep cases.", "cases")] * bool(opens or updates)
        mine = {c["label"]: c for c in cases.fold(self.store, self.state.cutoff).values()
                if c["owner"] == role and c["open"]}
        named = [u["case"] for u in updates]
        errors = [_fe("A case opens only on a deep pass.", "cases/opens")] * bool(opens and p["pass"] != "deep")
        errors += [_fe(f"{n} is not an open case of yours; yours: {', '.join(mine) or 'none'}.", f"cases/updates/{i}")
                   for i, n in enumerate(named) if n not in mine]
        errors += [_fe("Update each case once.", "cases/updates")] * (len(set(named)) < len(named))
        left = [n for n in mine if n not in named] if p["pass"] == "deep" else []
        errors += [_fe(f"A deep pass restates each open case of yours: add {', '.join(left)} to cases.updates.",
                       "cases/updates")] * bool(left)
        for i, u in enumerate(updates):
            try:
                if u.get("reweight") and u.get("scenarios_from_today"):
                    raise ValueError("give reweight or scenarios_from_today, not both")
                if u.get("reweight") and u["case"] in mine:
                    new = {w["label"]: w["probability"] for w in u["reweight"]}
                    if sorted(new) != sorted(s["label"] for s in mine[u["case"]]["scenarios"]) or len(new) < len(
                            u["reweight"]):
                        raise ValueError("a reweight gives each of its scenarios' labels once, no other")
                    cases.checked([s | {"probability": new[s["label"]]} for s in mine[u["case"]]["scenarios"]])
                if u.get("scenarios_from_today"):
                    cases.checked(u["scenarios_from_today"])
            except ValueError as e:
                errors.append(_fe(f"Case {u['case']}: {e}.", f"cases/updates/{i}"))
        for i, o in enumerate(opens):
            try:
                if not 1 <= o["finding_ref"] <= len(d["findings"]):
                    raise ValueError(f"finding_ref {o['finding_ref']} is not one of this Report's findings")
                if self._prefix(d["findings"][o["finding_ref"] - 1]["category"]) is None:
                    raise ValueError("a case opens on a finding in a named category of yours, not other")
                cases.checked(o["scenarios"])
            except ValueError as e:
                errors.append(_fe(f"Case open {i + 1}: {e}.", f"cases/opens/{i}"))
        n = len(mine) - sum(u["status"] == "resolved" for u in updates if u["case"] in mine) + len(opens)
        return errors + [_fe(f"At most {cases.MAX_OPEN} cases open at once; this would leave {n}: resolve one or "
                             "open fewer.", "cases/opens")] * (n > cases.MAX_OPEN)

    def _prefix(self, category: str) -> str | None:
        return next((x["value"] for x in self.registries.vocab["case_prefixes"]
                     if covers(x["category"], category)), None)

    def _cases(self, x: Mapping[str, Any], findings: Sequence[dict], sell: Observation) -> dict:
        """specialist/cases@1 with code's part: an open's id, label (its prefix's next number), the finding's title,
        the TT-bar sell and world spot in force at the cutoff, the expected move and the deadline; an update's
        scenarios from the anchor (new probabilities, or scenarios from today converted) and their expected move."""
        c, known = self.state.cutoff, cases.fold(self.store, self.state.cutoff)
        world = rp.readable_latest(self.store, self.state, *cases.WORLD)
        anchor = lambda o: o and {"value": o.value, "observation_id": o.observation_id,   # noqa: E731
                                  "observed_at": o.observed_at}
        used, opens = [k["label"] for k in known.values()], []
        for o in x.get("opens", ()):
            f, sc = findings[o["finding_ref"] - 1], cases.checked(o["scenarios"])
            pre = self._prefix(f["category"])
            n = 1 + max((int(k.split("-")[1]) for k in used if k.startswith(f"{pre}-")), default=0)
            used.append(f"{pre}-{n}")
            opens.append({"case_id": new_id("cas", self.clock.now()), "label": f"{pre}-{n}",
                          "finding_id": f["finding_id"], "title": f["title"], "status": o["status"],
                          "window_sessions": o["window_sessions"], "scenarios": sc, "note": o.get("note"),
                          "anchors": {"tt_bar_sell": anchor(sell), "world": anchor(world)},
                          "expected_move_pct": cases.expected(sc),
                          "deadline_at": cases.deadline(c.as_of, o["window_sessions"], cases.calendar())})
        mine, updates = {k["label"]: k for k in known.values()}, []
        for u in x.get("updates", ()):
            k, today, sc, local = mine[u["case"]], u.get("scenarios_from_today"), None, None
            if u.get("reweight"):
                new = {w["label"]: w["probability"] for w in u["reweight"]}
                sc = cases.checked([s | {"probability": new[s["label"]]} for s in k["scenarios"]])
            elif today:
                local = (dec(sell.value) / dec(k["anchors"]["tt_bar_sell"]["value"]) - 1) * 100
                sc = cases.to_open(cases.checked(today), local)
            updates.append({"case_id": k["case_id"], "label": u["case"], "status": u["status"],
                            "note": u.get("note"), "reweight": [dict(w) for w in u.get("reweight") or ()] or None,
                            "scenarios_from_today": [dict(s) for s in today] if today else None, "scenarios": sc,
                            "expected_move_pct": sc and cases.expected(sc),
                            "local_pct": None if local is None else cases.q4(local)})
        return {"opens": opens, "updates": updates}

    def fail_report(self, p: dict, why: str) -> str:
        """A failed Report for a pass that ended without one (an error, its time cap, the session's end); the run goes
        on. Returns its id."""
        body = self._specialist_report(p, "", status="failed", status_reason=why[:500], continuity=self._continuity(
            p, rp.good_reports(self.store, self.state.cutoff, p["specialist"])))
        (stored,) = self.writer.append_records([self._pending(body)])
        p.update(report_id=stored.record_id, status="failed")
        self.runlog.log("report", p["specialist"], data={"tool": "write_report", "record_id": stored.record_id,
                                                         "pass": p["pass"], "status": "failed", "why": why[:300]},
                        refs=[stored.record_id])
        return stored.record_id

    def _calls(self, calls: Sequence[Mapping[str, Any]], own: rp.Scope, seen: set[str]
               ) -> tuple[list[dict], list[Problem]]:
        """The voices specialist's calls as voice/call@1 findings: a listed forecaster (or none: unlisted), said by
        the cutoff, evidence this pass was shown, one of its sentiment categories. Code stamps the price at the claim
        and whether it can be scored: a listed forecaster, a stored news item said by its publication, a target and
        resolve_by, the excerpt an exact substring of the item's stored title or of its text, and each level in the
        excerpt; anything else is mood only."""
        ids = {f["forecaster_id"] for f in self.registries.raw["forecasters"]["items"] if f["status"] == "active"}
        out, errors = [], []
        for i, x in enumerate(calls):
            try:
                said, by = rp.model_time(x["said_at"]), rp.model_time(x.get("resolve_by"), end=True)
            except ValueError:
                errors.append(_fe(f"Call {i + 1}: said_at and resolve_by are YYYY-MM-DD (Karachi time) or a date-time "
                                  "with its zone.", f"calls/{i}"))
                continue
            bad = [(x.get("forecaster_id") not in (None, *ids), f"names {x.get('forecaster_id')}, which is not in "
                    "forecasters.json: leave forecaster_id out for a voice not listed."),
                   (said > self.state.cutoff.as_of, "was said after the cutoff: said_at is when the source says it."),
                   (by is not None and by <= said, "resolves before it was said."),
                   (x["evidence"] not in seen, f"cites {x['evidence'][:200]}, which this pass did not show you."),
                   (not (own.keeps(x["category"]) and covers("sentiment", x["category"])), f"is in "
                    f"{x['category']}, not one of your sentiment categories.")]
            errors += [_fe(f"Call {i + 1} {m}", f"calls/{i}") for b, m in bad if b]
            item = rp.news_item(self.store, x["evidence"]) if x["evidence"].startswith("nws_") else None
            text = item and read_article(Path(self.settings.articles_dir), item.text_ref) or ""
            levels = [lv for lv in (x.get("target"), x.get("invalidation")) if lv is not None]
            why = ("not in forecasters.json" if not x.get("forecaster_id") else "not a stored news item" if not item
                   else "said after the stored item was published" if said > min(
                       t for t in (item.published_at, item.first_stored_at) if t)
                   else "no target or no resolve_by" if x.get("target") is None or by is None
                   else "the excerpt is not in the stored title or text" if x["excerpt"] not in item.title
                   and x["excerpt"] not in text
                   else next((f"level {lv} is not in the excerpt" for lv in levels
                              if dec(lv) not in {Decimal(n) for n in numbers_in(x["excerpt"])}), None))
            side = "spot" if x["series"] == rp.WORLD_SERIES else "buy"
            o = rp.readable_latest(self.store, self.state, x["series"], side, said)
            price = o and {"series": x["series"], "side": side, "value": dec_str(o.value, 2),
                           "observation_id": o.observation_id}
            out.append(self._finding("call", x["category"], {"title": rp.cut(f"{x['name']}: {x['claim']}", 160),
                                                             "statement": x["claim"]}, CALL, {
                "forecaster_id": x.get("forecaster_id"), "name": x["name"], "said_at": said, "claim": x["claim"],
                "excerpt": x["excerpt"], "direction": x["direction"], "series": x["series"], "target": x.get("target"),
                "invalidation": x.get("invalidation"), "conditions": x.get("conditions"), "resolve_by": by,
                "evidence": x["evidence"], "price_at_claim": price, "scorable": why is None,
                "unscorable_because": why}))
        return out, errors

    def _specialist_report(self, p: Mapping[str, Any], summary: str, **fields: Any) -> dict:
        body = self._report(p["specialist"], fields.pop("findings", []), summary, "agent", **fields)
        body["producer"]["model"] = p["model"]
        if p["question"]:
            body["request"] |= {"requested_by": "predictor", "question": p["question"]}
        return body

    def _continuity(self, p: Mapping[str, Any], good: Sequence[StoredRecord], views: Sequence[Mapping] = (),
                    status: str = "none", watch: Sequence[Mapping] = (), change: str | None = None) -> dict:
        """Code's part: what it builds on (its latest Report not failed, by hash), the move since, the view status as
        checked (new with nothing to build on; revised when the price moved by the flat band), the pass and why, its
        last deep pass's age, the items new in its categories."""
        c, last, move = self.state.cutoff, good[-1] if good else None, None
        if views and last is None:
            status = "new"
        elif views and last.body.get("views"):
            then, now = dec(last.body["views"][0]["reference"]["value"]), dec(views[0]["reference"]["value"])
            move = dec_str((now / then - 1) * 100)
            status = "revised" if status == "new" or abs(now - then) >= dec(views[0]["flat_band"]) else status
        deep = [r.body["as_of"] for r in good if r.body["continuity"]["pass"] == "deep"]
        since = last.body["as_of"] if last else to_utc_str(parse_utc(c.as_of)
                                                           - timedelta(hours=self.rules.first_run_news_hours))
        return {"builds_on": last and {"report_id": last.record_id, "content_hash": rp.body_hash(last)},
                "view_status": status, "reference_move_pct": move, "watch": list(watch), "pass": p["pass"],
                "pass_reason": p["reason"], "new_items_seen": len(rp.items_in(
                    self.store, self.state, rp.card_scope(self.registries.card(p["specialist"], "agent")), since)),
                "deep_age_hours": int((parse_utc(c.as_of) - parse_utc(deep[-1])).total_seconds() // 3600)
                if deep else None, "change_size": change if p["pass"] == "surface" else None}

    # --- write_decision
    def write_decision(self, tool_input: Mapping[str, Any]) -> Receipt:
        """One decision per run slot, after the final view and as it proposes (the view checked the TT-bar prices
        and the cash or tolas at this cutoff): the decision and its snapshot in one batch."""
        st, tool = self.state, "write_decision"
        action, k = tool_input["action"], len(sentences(tool_input["reason"]))
        n = 0 if action == "HOLD" else tool_input.get("tolas")
        if done := [d for d in decisions_on(self.store, st.cutoff.as_of, self.rules.run_slots_pkt, bool(st.trigger))
                    if not st.trigger or d.run.root_run_id == st.cutoff.root_run_id]:
            return self._refuse(tool, "decision", [_fe(
                f"This slot's decision is already stored: {done[0].record_id}, by run {done[0].run.run_id} at "
                f"{fmt_pkt(done[0].as_of)}; there is one decision per run slot.", "action")])
        if errors := self._gate(tool, "decision"):
            return self._refuse(tool, "decision", errors)
        final = self.latest_view()
        p = final["extensions"][SIGNALS]["proposed"]
        errors = [_fe(m, f) for bad, m, f in (
            (n is None, f"{action} needs tolas: a whole number of at least 1.", "tolas"),
            (k not in (1, 2, 3), f"reason must be one to three short sentences; yours has {k}.", "reason")) if bad]
        if not errors and (action, n) != (p["action"], p["tolas"]):
            errors = [_fe(f"Your final view {final['report_id']} proposes {trade(p)}; the decision must match it.",
                          "action")]
        if errors:
            return self._refuse(tool, "decision", errors)
        rows = {key: rp.readable_latest(self.store, st, *key) for key in MARKET_SERIES}   # as the final view saw them
        majors = {f["finding_id"] for c in self._bodies("critique") for f in c["findings"]
                  if f["extensions"][OBJECTION]["severity"] == "major"}
        contested = any(a["verdict"] == "reject" and a["objection"] in majors
                        for v in self._bodies("final") for a in v["extensions"][SIGNALS]["answers"])
        goal = karachi_date(st.cutoff.as_of).isoformat() >= self.rules.goal_since
        return self._store_decision(action, n, tool_input["reason"].strip(), rows, final["report_id"], contested, {
            "tag": st.tag, "alternative": self._alternative(action, n, final, rows[(rp.TT_SERIES, "sell")])} if goal
            else {})

    def _alternative(self, action: str, n: int, final: Mapping[str, Any], sell: Observation | None) -> dict | None:
        """Stage 17, frozen when made: a BUY's wait for its view's nearest BUY level by that level's deadline (else 7
        days); a HOLD's buy of that level's tolas (else 1, capped by the cash) at this run's TT-bar sell; none for a
        HOLD the cash can't act on."""
        levels = [lv for lv in final["extensions"][SIGNALS]["levels"] if lv["action"] == "BUY" and lv.get("deadline")]
        near = min(levels, key=lambda lv: abs(dec(lv["price"]) - dec(sell.value)), default=None) if sell else None
        at = self.state.cutoff.as_of
        if action == "BUY":
            return {"action": "WAIT", "tolas": n, "at": at} | ({"level": {
                k: near[k] for k in ("price", "deadline", "crosses")}} if near else {"days": 7})
        can = int(ledger.book(self.store, self.state.cutoff, self.rules).cash // (
            dec(sell.value) + self.rules.packing_per_tola_pkr)) if sell else 0
        return {"action": "BUY", "tolas": min(near["tolas"] if near else 1, can), "at": at,
                "price": dec_str(dec(sell.value), 2)} if can and action == "HOLD" else None

    def _fill(self, action: str, n: int, obs: Observation) -> dict | None:
        if action == "HOLD":
            return None
        price, packing = dec(obs.value), self.rules.packing_per_tola_pkr if action == "BUY" else Decimal(0)
        return {"series": obs.name, "side": obs.side, "price": dec_str(price, 2),
                "packing_per_tola": dec_str(packing, 2), "amount": dec_str(n * (price + packing), 2),
                "observation_id": obs.observation_id}

    def _store_decision(self, action: str, n: int, reason: str, rows: Mapping[tuple[str, str], Observation | None],
                        view_ref: RecordId, contested: bool, scored: Mapping[str, Any] | None = None) -> Receipt:
        st, c, now = self.state, self.state.cutoff, self.clock.now()
        ids = (new_id("dcn", now), new_id("snp", now))
        side = "sell" if action == "BUY" else "buy"
        body = {
            "contract": "decision", "schema_version": "1.0", "decision_id": ids[0], "written_at": to_utc_str(now),
            "as_of": c.as_of, "stored_at": to_utc_str(now), "run": to_dict(c.ref()), "asset": rp.ASSET,
            "action": action, "tolas": n, "reason": reason, "fill": self._fill(action, n, rows[(rp.TT_SERIES, side)]),
            "market_conditions": [{"name": k, "side": s, "value": dec_str(o.value, 4), "observed_at": o.observed_at}
                                  for (k, s), o in rows.items() if o is not None],
            "provenance": {k: self.provenance[k] for k in PROVENANCE_KEYS}, "snapshot_ref": ids[1], "prev_hash": None,
            "hash": PLACEHOLDER_HASH, "view_ref": view_ref, "contested": contested,
        } | ({"slot": "event"} if st.trigger else {}) | {k: x for k, x in (scored or {}).items() if k == "alternative"
                                                         or x is not None}
        snap = build_snapshot(st, snapshot_id=ids[1], decision_id=ids[0], decision_kind=action,
                              market_values=body["market_conditions"], provenance=body["provenance"],
                              files=agent_file_hashes(Path(self.settings.agent_home)))
        stored, _ = self.writer.append_records([PendingRecord(
            record_type="decision", record_id=ids[0], body=body, run=c.ref(), as_of=c.as_of), snap])
        st.decision_id = ids[0]   # the decision is stored; a failed receipt write below must not hide it
        st.writes.append({"tool": "write_decision", "record_id": ids[0]})
        r = self._store_receipt(receipt("write_decision", "decision", run_id=c.run_id, clock=self.clock,
                                        stored=stored))
        self._log("decision", {"tool": "write_decision", "decision_id": ids[0], "snapshot_id": ids[1],
                               "receipt_id": r.receipt_id, "hash": stored.hash, "action": action, "tolas": n,
                               "contested": contested}, [ids[0], ids[1], r.receipt_id])
        return r
