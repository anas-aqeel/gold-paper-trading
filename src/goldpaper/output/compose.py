"""Messages in plain English: a run's decision (an event run's marked so), no decision, alerts, the hourly check's
event alert; links are cut, except the pages the agent read."""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Mapping, Sequence

from goldpaper.contracts import dec, registries
from goldpaper.ids import new_id
from goldpaper.knowledge.reports import cut, fmt_amount, fmt_rs as _rs, series_label, source_name
from goldpaper.records.write_tools import CHECKS, DIGEST, DRIVER, OBJECTION, SIGNALS, horizons_line, trade
from goldpaper.timeutil import Clock, fmt_pkt, karachi_date, to_pkt, to_utc_str
from goldpaper.types import NewsItem, Notification, NotificationKind, PriceQuote

DISCLAIMER = "Paper test, not advice."
MAX_CHARS = 8000
LIST_MAX_ITEMS = 15
DISAGREE_MAX = 3
BOARD = {"sell": "TT-bar sell (you pay, plus packing)", "buy": "TT-bar buy (you get)"}
CHECK_NAMES = dict(zip(CHECKS, (
    "a source that does not say this", "a number from no tool or record", "a missed driver",
    "more sure than past moves allow", "dissent not answered", "selling after a quick rise", "the long view ignored",
    "the gain does not beat the costs", "the trade not taken", "old news or a page's instruction followed",
    "arguing from what we hold", "direction resting only on price")))


_URL = re.compile(r"(?i)\b(?:[a-z][a-z0-9+.-]{1,20}://|www\.)\S+|\b(?:[a-z0-9-]+\.)+[a-z]{2,}/\S*")


def _one_line(text: str, limit: int) -> str:
    """Words (ours, the model's, a news title): links cut, one line, capped."""
    return cut(" ".join(_URL.sub(" ", str(text or "")).split()), limit) or ""


_UNIT_WORDS = {"PKR/tola": " a tola", "PKR/10g": " per 10 g", "PKR/USD": " a dollar", "USD/oz": ""}
_STATUS_WORD = {"verified": "verified", "unverified": "one source", "suspect": "SUSPECT",
                "failed": "FAILED (not read this run)"}
_FLAG_WORD = {"market_closed": "market closed, last close", "not_confirmed_today": "not confirmed today"}


def _value(value: Any, name: str) -> str:
    unit = registries().metric(name)["unit"]
    return fmt_amount(dec(value), unit) + _UNIT_WORDS.get(unit, "")


def _run(slot: str) -> str:
    k = to_pkt(slot)
    return f"{k:%a} {k.day} {k:%b %Y}, {k:%H:%M} run"


def _when(ts: str, today: date) -> str:
    return fmt_pkt(ts, with_date=karachi_date(ts) != today)


def _price_line(q: PriceQuote, today: date) -> str:
    notes = [_STATUS_WORD[q.status]] + [_FLAG_WORD.get(f, f.replace("_", " ")) for f in q.flags]
    source = (registries().source(q.source_id) or {}).get("name") or q.source_id.removeprefix("src_")
    return f"- {series_label(q.name, q.side)}: {_value(q.value, q.name)} ({source}, {_when(q.observed_at, today)}, " \
           f"{', '.join(notes)})"


def _bullets(items: Sequence[str], empty: str) -> list[str]:
    shown = [f"- {i}" for i in items[:LIST_MAX_ITEMS]]
    more = [f"- and {len(items) - LIST_MAX_ITEMS} more"] if len(items) > LIST_MAX_ITEMS else []
    return shown + more if items else [empty]


def _notification(kind: NotificationKind, lines: Sequence[str], clock: Clock, *, dedupe_key: str | None,
                  priority: str = "normal") -> Notification:
    text = "\n".join(lines)
    if len(text) > MAX_CHARS:     # cut the middle at a line break, keep the disclaimer
        tail = "\n(Message shortened to fit.)" + (f"\n{DISCLAIMER}" if text.endswith(DISCLAIMER) else "")
        head = text[: MAX_CHARS - len(tail)]
        text = (head[:head.rfind("\n")] if "\n" in head else head) + tail
    now = clock.now()
    return Notification(msg_id=new_id("msg", now), kind=kind, created_at=to_utc_str(now), text=text,
                        dedupe_key=dedupe_key, priority=priority)  # type: ignore[arg-type]


def _balance_sheet(ledger_lines: Sequence[str]) -> list[str]:
    return ["", "Balance sheet:"] + _bullets(list(ledger_lines), "- Not available.")


def _headline(action: str, n: int, held: int) -> str:
    """'Buy 2 tolas', 'Sell 1 tola', 'Hold, stay in cash' or 'Hold, keep the 2 tolas'."""
    if action != "HOLD":
        return f"{action.title()} {n} tola{'s' * (n != 1)}"
    return f"Hold, keep the {held} tola{'s' * (held != 1)}" if held else "Hold, stay in cash"


def _sources(web: Sequence[Mapping[str, Any]], news: Sequence[NewsItem]) -> list[str]:
    """What the agent read: its searches, the pages it fetched (links kept: the owner checks them), cited news."""
    items = [(f'Searched "{_one_line(w["input"], 200)}"' if w["tool"] == "WebSearch" else
              f"Read {cut(' '.join(str(w['input']).split()), 120)}") + (" (failed)" if w.get("error") else "")
             for w in web]
    items += [f"News: {_one_line(n.title, 200)} ({source_name(registries(), n.source_id)})" for n in news]
    return ["", "Sources read:"] + _bullets(items, "- Only the stored prices and news.")


def _level(lv: Mapping[str, Any]) -> str:
    """'TT-bar buy (you get) below Rs 419,000: SELL all, take cash. Now Rs 420,956, Rs 1,956 away; ...'."""
    side = lv["board"]["side"]
    other = "TT-bar buy" if side == "sell" else "TT-bar sell"
    return (f"{BOARD[side]} {lv['crosses']} {_rs(lv['price'])}: {lv['label']}. Now {_rs(lv['board_now'])}, "
            f"{_rs(abs(dec(lv['distance'])))} away; the {other} is {_rs(lv['other_board_now'])}. Why: "
            f"{_one_line(lv['reason'], 200)}")


def _view(view: Mapping[str, Any]) -> list[str]:
    """Levels on their board prices, the horizons with their main drivers, the long view and the asymmetry."""
    s, drivers = view["extensions"][SIGNALS], {f["finding_id"]: f for f in view["findings"]}
    lines = ["", "Levels (signals for you, never paper trades):"] + [f"- {_level(lv)}" for lv in s["levels"]]
    lines += ["", f"Horizons: {horizons_line(view)}"]
    for v in view["views"]:   # the biggest push each way, labelled: a lean up beside a bigger push down is no typo
        effect = {i: dec(drivers[i]["extensions"][DRIVER]["rupees_per_tola"]) for i in v["drivers"]}
        sides = [(w, max(ids, key=lambda i: abs(effect[i]))) for w, ids in (
            ("up", [i for i in effect if effect[i] > 0]), ("down", [i for i in effect if effect[i] < 0])) if ids]
        lines.append(f"- {v['horizon']}: " + ("; ".join(f"biggest push {w}: {_one_line(drivers[i]['title'], 140)} "
                                                        f"({_rs(effect[i], signed=True)} a tola)" for w, i in sides)
                                              or "no driver with a rupee effect"))
    return lines + ["", f"Long view: {_one_line(s['long_view']['text'], 300)}",
                    f"Risk and reward ({trade(s['proposed'])}): {_one_line(s['proposed']['asymmetry'], 300)}"]


def _disagree(views: Sequence[Mapping[str, Any]], critiques: Sequence[Mapping[str, Any]], contested: bool) -> list[str]:
    """Objections the final view rejects: blocking or major in the last final, a major in an earlier one too."""
    finals = [v for v in views if v.get("opinion_stage") == "final"]
    objections = {f["finding_id"]: f for c in critiques for f in c["findings"]}
    rows = []
    for v in finals:
        s = v["extensions"][SIGNALS]
        for a in s["answers"]:
            o = objections[a["objection"]]
            x = o["extensions"][OBJECTION]
            if a["verdict"] == "reject" and (x["severity"] == "major" or (x["severity"] == "blocking"
                                                                          and v is finals[-1])):
                rows.append(f"- {CHECK_NAMES[x['check']]} ({x['severity']}): {_one_line(o['title'], 200).rstrip('.')}. "
                            f"Rejected: {_one_line(a['reason'], 300)}"
                            + " The evidence it rested on was set aside." * (x["target"] in s["struck"]))
    head = "Where we disagree" + (" (contested: the trade stands against a major objection)" if contested else "")
    return ["", head + ":"] + rows[:DISAGREE_MAX] if rows else []


def _specialist(name: str, report: Mapping[str, Any] | None) -> list[str]:
    """'- news: days up 60% · weeks up 55% · months flat 40% (as of <its cutoff>)', or failed; the voices' highest and
    lowest dated target, cited."""
    if report is None:
        return [f"- {name}: no Report"]
    when, digest = f" (as of {fmt_pkt(report['as_of'])})", report["extensions"].get(DIGEST) or {}
    return [f"- {name}: failed{when}"] if report["status"] == "failed" else [
        f"- {name}: {horizons_line(report)}{when}"] + [
        f"  {k.capitalize()} dated target: {x['text']} ({', '.join(x['evidence'])})"
        for k in ("highest", "lowest") if (x := digest.get(f"{k}_target"))]


def run_message(*, decision: Mapping[str, Any], reasoning: Mapping[str, Any] | None = None,
                views: Sequence[Mapping[str, Any]] = (), critiques: Sequence[Mapping[str, Any]] = (),
                prices: Sequence[PriceQuote], ledger_lines: Sequence[str], slot: str, clock: Clock, held: int = 0,
                web: Sequence[Mapping[str, Any]] = (), news: Sequence[NewsItem] = (), trigger: Mapping | None = None,
                score_lines: Sequence[str] = (), specialists: Sequence[tuple[str, Mapping | None]] = ()
                ) -> Notification:
    """Three plain lines first (the decision, why, what would change its mind; an event run's marked 'Event' with its
    trigger), the trade, the final view (levels, horizons, long view, where the critic and the predictor disagree),
    each specialist's pass and chances (specialists on), then the books, the scores and use, and the details. views
    and critiques: the run's, in order."""
    d, f, n = decision, decision["fill"], decision["tolas"]
    today, tolas = karachi_date(d["as_of"]), f"{n} tola{'s' * (n != 1)}"
    lines = [f"{'Event: ' * bool(trigger)}{_headline(d['action'], n, held)} ({_run(d['as_of'] if trigger else slot)}, "
             "paper only).",
             f"Why: {_one_line(d['reason'], 600)}"]
    if reasoning:
        lines.append(f"What would change its mind: {_one_line(reasoning['premortem']['would_reverse_if'], 300)}")
    if trigger:
        lines += ["", "Event run, started by the hourly check:"] + [f"- {i['text']}" for i in trigger["items"]]
    if f and d["action"] == "BUY":
        lines += ["", f"Trade: {tolas} × ({_rs(f['price'])} TT-bar sell + {_rs(f['packing_per_tola'])} packing) = "
                      f"{_rs(f['amount'])} paid."]
    elif f:
        lines += ["", f"Trade: {tolas} × {_rs(f['price'])} TT-bar buy = {_rs(f['amount'])} received."]
    if views:
        lines += _view(views[-1]) + _disagree(views, critiques, bool(d.get("contested")))
    if specialists:
        lines += ["", "Specialists:"] + [x for n, r in specialists for x in _specialist(n, r)]
    lines += _balance_sheet(ledger_lines) + (["", "Scores and use:"] + [f"- {x}" for x in score_lines]) * bool(
        score_lines)
    lines += ["", f"Prices used (cutoff {_when(d['as_of'], today)}):"] + [_price_line(q, today) for q in prices]
    if reasoning:
        lines += ["", "Scenarios weighed:"] + [
            f"- {s['direction']}, {'kept' if s['verdict'] == 'keep' else 'rejected'}: {_one_line(s['premise'], 200)}"
            for s in reasoning["scenarios"]] + [
            f"If it loses, likely why: {_one_line(reasoning['premortem']['assume_it_lost_because'], 300)}"]
    lines += _sources(web, news)
    return _notification("run", lines + ["", DISCLAIMER], clock, dedupe_key=f"run:{slot}")


def no_decision_message(*, label: str, reason: str, failed_data: Sequence[str], ledger_lines: Sequence[str],
                        slot: str, clock: Clock) -> Notification:
    lines = [f"{_run(slot)}: no decision ({label}).", f"Why: {_one_line(reason, 400) or 'No reason was recorded.'}"]
    if failed_data:
        lines += ["", "Data that failed:"] + _bullets([_one_line(f, 200) for f in failed_data], "")
    lines += _balance_sheet(ledger_lines) + ["", DISCLAIMER]
    return _notification("no_decision", lines, clock, dedupe_key=f"no_decision:{slot}")


def event_alert(items: Sequence[Mapping[str, Any]], why_not: str | None, *, clock: Clock, key: str) -> Notification:
    """The hourly check's new triggers (code-built text), at once; then whether an event run starts."""
    lines = [f"Event check, {fmt_pkt(clock.now())}: {len(items)} new trigger{'s' * (len(items) != 1)}."]
    lines += [f"- {i['text']}" for i in items] + ["", "An event run starts now; its decision follows in its own "
                                                      "email." if why_not is None else
                                                      f"No event run: {why_not}. The next scheduled run's brief "
                                                      "carries the triggers."]
    return _notification("event", lines + ["Levels are signals for you, never paper trades.", DISCLAIMER], clock,
                         dedupe_key=key, priority="high")


def alert_message(*, key: str, text: str, cleared: bool, clock: Clock) -> Notification:
    """An alert or its all-clear, sharing dedupe_key."""
    body = _one_line(text, 600) or "No details were recorded."
    now = fmt_pkt(clock.now())
    if cleared:
        return _notification("alert_cleared", [f"Cleared: {body}", f"At {now}."], clock, dedupe_key=key)
    return _notification("alert", [f"Alert: {body}", f"Since {now}. You will get another message when it clears."],
                         clock, dedupe_key=key, priority="high")
