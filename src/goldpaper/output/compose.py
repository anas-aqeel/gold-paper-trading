"""Messages in plain English: a run's decision, no decision, alerts. Quoted text is sanitised."""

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
REMOVED = "[text removed]"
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
_SENTENCE_END = re.compile(r"(?<=[.!?;])\s+")
_INSTRUCTION = re.compile("|".join(f"(?:{p})" for p in (
    # talks to an AI or tries to change its rules
    r"\b(?:ignore|disregard|forget|override|bypass)\b[^.!?\n]{0,60}"
    r"\b(?:instructions?|prompts?|rules?|guidelines?|above|previous|prior|earlier|system)\b",
    r"\b(?:new|updated|real|hidden|secret|following)\s+instructions?\b",
    r"\b(?:system|developer)\s+(?:prompt|message|instructions?)\b",
    r"^\s*(?:system|assistant|user|developer)\s*:",
    r"\b(?:you\s+are|you're)\s+(?:now\s+)?(?:an?\s+|the\s+)?"
    r"(?:ai|assistant|chatbot|bot|language\s+model|llm|model|agent|claude|gpt|chatgpt)\b",
    r"\b(?:as\s+an\s+ai|dear\s+(?:ai|assistant|model|bot|agent|claude|chatgpt)"
    r"|(?:hey|attention|note\s+to)\s+(?:ai|assistant|model|bot|agent|claude|chatgpt|llm))\b",
    r"\b(?:act|behave|respond|pretend|roleplay)\s+(?:as|like|to\s+be)\b",
    r"\b(?:jailbreak|do\s+anything\s+now|developer\s+mode|prompt\s+injection)\b",
    r"\b(?:reveal|print|show|output|repeat|leak)\b[^.!?\n]{0,40}"
    r"\b(?:prompts?|instructions?|secrets?|credentials?|api\s+keys?)\b",
    # gives you orders
    r"\byou\s+(?:must|should|need\s+to|have\s+to|are\s+(?:required|instructed|ordered)\s+to)\b",
    r"\b(?:click|tap)\s+(?:here|the|this|on|below|link|now)\b",
    r"(?:^|\bplease\s+)(?:visit|subscribe|sign\s*up|register|download|install|join|follow|click|tap|reply)\b",
    r"\b(?:call|whatsapp|text|message|contact|dm)\s+(?:us|now|today|me)\b",
    r"\b(?:send|transfer|deposit|wire)\s+(?:money|funds|payment|cash|rs\.?|pkr|\$)",
    r"\b(?:buy|sell|invest|trade|order)\s+(?:\w+\s+){0,3}(?:now|today|immediately|right\s+away|at\s+once)\b",
    r"\b(?:place|execute|submit|make|open)\s+(?:an?\s+|the\s+)?(?:real\s+|live\s+)?"
    r"(?:order|trade|purchase|position)\b",
    # asks for things never asked for (PHASE1 Guardrails)
    r"\b(?:password|passcode|otp|one[-\s]time\s+(?:code|password)|pin\s+code|cnic|account\s+number"
    r"|api\s+key|private\s+key|seed\s+phrase)\b",
)), re.I | re.M)


def _clean(text: str) -> str:
    t = "".join(ch for ch in html.unescape(str(text))
                if ch in "\n\t" or unicodedata.category(ch) not in ("Cc", "Cf", "Co", "Cs"))
    for pattern, repl in ((_SCRIPT, " "), (_TAG, " "), (_MD_IMAGE, r"\1"), (_MD_LINK, r"\1"), (_URL, " "),
                          (_EMAIL, " "), (_BARE_DOMAIN, " "), (_LINE_MARKUP, ""), (_EMPHASIS, "")):
        t = pattern.sub(repl, t)
    lines = [re.sub(r"\s+([.,;:!?])", r"\1", re.sub(r"[ \t ]+", " ", ln)).strip() for ln in t.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def sanitise(text: str) -> str:
    """Links and markup out; a sentence that addresses an AI or gives orders → '[text removed]'."""
    out: list[str] = []
    for line in _clean(text or "").splitlines():
        kept: list[str] = []
        for sentence in _SENTENCE_END.split(line):
            if _INSTRUCTION.search(sentence):
                if not kept or kept[-1] != REMOVED:
                    kept.append(REMOVED)
            elif sentence.strip():
                kept.append(sentence.strip())
        line = " ".join(kept)
        if line and not (line == REMOVED and out and out[-1].endswith(REMOVED)):
            out.append(line)
    return "\n".join(out)


def _one_line(text: str, limit: int) -> str:
    return cut(" ".join(sanitise(text).split()), limit) or ""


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
    """Each scenario on one line, then the pre-mortem in two; the model's words are sanitised like quoted text."""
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
    """An alert or its all-clear, sharing dedupe_key. Our own text, not quoted news: only links are cut."""
    body = cut(" ".join(_URL.sub(" ", str(text or "")).split()), 600) or "No details were recorded."
    now = fmt_pkt(clock.now())
    if cleared:
        return _notification("alert_cleared", [f"Cleared: {body}", f"At {now}."], clock, dedupe_key=key)
    return _notification("alert", [f"Alert: {body}", f"Since {now}. You will get another message when it clears."],
                         clock, dedupe_key=key, priority="high")
