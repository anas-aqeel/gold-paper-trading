"""Messages in plain English: a run's decision, no decision, alerts; links are cut."""

from __future__ import annotations

import html
import re
import unicodedata
from datetime import date
from typing import Any, Mapping, Sequence

from goldpaper.contracts import dec, registries
from goldpaper.ids import new_id
from goldpaper.knowledge.reports import cut, fmt_amount, fmt_rs as _rs, series_label
from goldpaper.timeutil import Clock, fmt_pkt, karachi_date, to_pkt, to_utc_str
from goldpaper.types import Notification, NotificationKind, PriceQuote

DISCLAIMER = "Paper test, not advice."
MAX_CHARS = 4000
LIST_MAX_ITEMS = 15


_SCRIPT = re.compile(r"(?is)<(script|style)\b.*?</\1\s*>")
_TAG = re.compile(r"(?s)<[^<>]{0,500}>")
_MD_IMAGE = re.compile(r"!\[([^\]]{0,300})\]\([^)]{0,500}\)")
_MD_LINK = re.compile(r"\[([^\]]{0,300})\]\([^)]{0,500}\)")
_URL = re.compile(r"(?i)\b(?:[a-z][a-z0-9+.-]{1,20}://|www\.)\S+")
_EMAIL = re.compile(r"(?i)\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_BARE_DOMAIN = re.compile(
    r"(?i)\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"(?:com|org|net|pk|io|co|info|biz|xyz|app|me|ly|gl|link|site|top|tv|online|live|shop|club|news|ai)\b(?:/\S*)?")
_LINE_MARKUP = re.compile(r"(?m)^\s{0,3}(?:#{1,6}\s+|>\s?|[-*+]\s+(?=\S))")
_EMPHASIS = re.compile(r"[*~`]+|(?<!\w)_+|_+(?!\w)")


def _clean(text: str) -> str:
    t = "".join(ch for ch in html.unescape(str(text))
                if ch in "\n\t" or unicodedata.category(ch) not in ("Cc", "Cf", "Co", "Cs"))
    for pattern, repl in ((_SCRIPT, " "), (_TAG, " "), (_MD_IMAGE, r"\1"), (_MD_LINK, r"\1"), (_URL, " "),
                          (_EMAIL, " "), (_BARE_DOMAIN, " "), (_LINE_MARKUP, ""), (_EMPHASIS, "")):
        t = pattern.sub(repl, t)
    lines = [re.sub(r"\s+([.,;:!?])", r"\1", re.sub(r"[ \t ]+", " ", ln)).strip() for ln in t.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _one_line(text: str, limit: int) -> str:
    """Our own or the model's words (no news is quoted in a message): links cut, one line, capped."""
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
    return ["", "Balance sheet:"] + _bullets([_clean(x) for x in ledger_lines], "- Not available.")


def _reasoning(r: Mapping[str, Any] | None) -> list[str]:
    """Each scenario on one line, then the pre-mortem in two."""
    if not r:
        return []
    pm = r["premortem"]
    lines = [f"- {s['direction']}, {'kept' if s['verdict'] == 'keep' else 'rejected'}: {_one_line(s['premise'], 200)}"
             for s in r["scenarios"]]
    return ["", "Reasoning:", *lines, f"If it loses, likely why: {_one_line(pm['assume_it_lost_because'], 300)}",
            f"Would reverse if: {_one_line(pm['would_reverse_if'], 300)}"]


def run_message(*, decision: Mapping[str, Any], reasoning: Mapping[str, Any] | None = None,
                prices: Sequence[PriceQuote], ledger_lines: Sequence[str], slot: str, clock: Clock) -> Notification:
    d, f, n = decision, decision["fill"], decision["tolas"]
    today, tolas = karachi_date(d["as_of"]), f"{n} tola{'s' * (n != 1)}"
    lines = [f"{_run(slot)}: {d['action']}" + (f" {tolas}" if n else "") + " (paper only).",
             f"Why: {_one_line(d['reason'], 600)}"]
    if f and d["action"] == "BUY":
        lines.append(f"Trade: {tolas} × ({_rs(f['price'])} TT-bar sell + {_rs(f['packing_per_tola'])} packing) = "
                     f"{_rs(f['amount'])} paid.")
    elif f:
        lines.append(f"Trade: {tolas} × {_rs(f['price'])} TT-bar buy = {_rs(f['amount'])} received.")
    lines += _reasoning(reasoning) + _balance_sheet(ledger_lines)
    lines += ["", f"Prices used (cutoff {_when(d['as_of'], today)}):"] + [_price_line(q, today) for q in prices]
    return _notification("run", lines + ["", DISCLAIMER], clock, dedupe_key=f"run:{slot}")


def no_decision_message(*, label: str, reason: str, failed_data: Sequence[str], ledger_lines: Sequence[str],
                        slot: str, clock: Clock) -> Notification:
    lines = [f"{_run(slot)}: no decision ({label}).", f"Why: {_one_line(reason, 400) or 'No reason was recorded.'}"]
    if failed_data:
        lines += ["", "Data that failed:"] + _bullets([_one_line(f, 200) for f in failed_data], "")
    lines += _balance_sheet(ledger_lines) + ["", DISCLAIMER]
    return _notification("no_decision", lines, clock, dedupe_key=f"no_decision:{slot}")


def alert_message(*, key: str, text: str, cleared: bool, clock: Clock) -> Notification:
    """An alert or its all-clear, sharing dedupe_key."""
    body = _one_line(text, 600) or "No details were recorded."
    now = fmt_pkt(clock.now())
    if cleared:
        return _notification("alert_cleared", [f"Cleared: {body}", f"At {now}."], clock, dedupe_key=key)
    return _notification("alert", [f"Alert: {body}", f"Since {now}. You will get another message when it clears."],
                         clock, dedupe_key=key, priority="high")
