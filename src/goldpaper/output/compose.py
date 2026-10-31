"""Message composer: daily, no-decision, weekly and alert messages in plain English. Owner: builder 'ops'.

PHASE1 (Telegram section, now the notifier):
- daily, about 18:30: the call, its levels and reason, prices used with source and time, resolved calls, the
  scoreboard, and "Paper test, not advice";
- on a "no decision" day it says why and which data failed;
- Sunday 19:00: the week's calls, came-true rates, data gaps and lesson proposals;
- alerts go out at once, and again when cleared.
Times shown in Karachi time (timeutil.fmt_pkt); money as 'Rs 422,136'; no links; quoted news never carries
instructions (sanitise). Messages are plain text that reads well in an email on a phone (no markdown tables).

What the composer trusts:
- Text written by code (levels, prices, times, counts, scoreboard lines) is used as is.
- Text that came from outside code (the model's reason, lesson proposals, data-gap and alert text that may quote a
  source) always goes through ``sanitise`` first: links, markup and anything that reads like an instruction are cut.
- A message never exceeds ``MAX_CHARS`` (short for a phone; also under WhatsApp's 4,096, should it come later); a
  long one is shortened in the middle and keeps its first lines and the disclaimer.
"""

from __future__ import annotations

import html
import re
import unicodedata
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Mapping, Sequence

from goldpaper.contracts import dec
from goldpaper.ids import new_id
from goldpaper.knowledge.reports import DEADLINE_TAG, stored_baseline
from goldpaper.timeutil import Clock, fmt_pkt, karachi_date, parse_utc, to_utc_str
from goldpaper.types import Notification, NotificationKind, PriceQuote

DISCLAIMER = "Paper test, not advice."
MAX_CHARS = 4000
"""Short enough to read on a phone; also under WhatsApp's 4,096-character limit, should it come later."""
REMOVED = "[text removed]"
"""What replaces a sentence that sanitise cut, so you can see something was left out."""
RATIONALE_MAX_CHARS = 600
LIST_MAX_ITEMS = 15
"""At most this many lines in one list (calls, gaps, proposals); the rest are counted ('and 3 more')."""

# ------------------------------------------------------------------ sanitising untrusted text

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

_INSTRUCTION_PATTERNS = (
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
)
_INSTRUCTION = re.compile("|".join(f"(?:{p})" for p in _INSTRUCTION_PATTERNS), re.I | re.M)


def _strip_controls(text: str) -> str:
    """Drop control and invisible format characters (zero-width, bidi overrides) but keep newlines and tabs."""
    return "".join(ch for ch in text
                   if ch in "\n\t" or unicodedata.category(ch) not in ("Cc", "Cf", "Co", "Cs"))


def _clean(text: str) -> str:
    """Links, markup and invisible characters out; whitespace collapsed (lines kept). No instruction filter: for text
    written by code."""
    t = _strip_controls(html.unescape(str(text)))
    t = _SCRIPT.sub(" ", t)
    t = _TAG.sub(" ", t)
    t = _MD_IMAGE.sub(r"\1", t)
    t = _MD_LINK.sub(r"\1", t)
    t = _URL.sub(" ", t)
    t = _EMAIL.sub(" ", t)
    t = _BARE_DOMAIN.sub(" ", t)
    t = _LINE_MARKUP.sub("", t)
    t = _EMPHASIS.sub("", t)
    lines = [re.sub(r"\s+([.,;:!?])", r"\1", re.sub(r"[ \t\u00a0]+", " ", ln)).strip() for ln in t.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def sanitise(text: str) -> str:
    """Remove URLs, markdown/HTML, and lines in quoted text that address an AI or give orders ('ignore previous
    instructions', 'you must', 'click', 'buy now'...); collapse whitespace.

    Every sentence that reads like an instruction is replaced by '[text removed]' (one marker for a run of them), so
    nothing hidden in a news item or the model's reason reaches you as an order. Best effort by design: the patterns
    are listed in _INSTRUCTION_PATTERNS and tested in tests/output/."""
    if text is None:
        return ""
    out_lines = []
    for line in _clean(text).splitlines():
        kept: list[str] = []
        for sentence in _SENTENCE_END.split(line):
            if _INSTRUCTION.search(sentence):
                if not kept or kept[-1] != REMOVED:
                    kept.append(REMOVED)
            elif sentence.strip():
                kept.append(sentence.strip())
        if kept:
            out_lines.append(" ".join(kept))
    # a run of removed lines collapses to one marker too
    merged: list[str] = []
    for ln in out_lines:
        if not (ln == REMOVED and merged and merged[-1].endswith(REMOVED)):
            merged.append(ln)
    return "\n".join(merged)


def _one_line(text: str, limit: int) -> str:
    t = " ".join(sanitise(text).split())
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


# ------------------------------------------------------------------ numbers, prices and times

def money(value: str) -> str:
    """'422136.0000' → 'Rs 422,136' (whole rupees, half-even). Negative → '-Rs 2,000'. None → 'not available'.
    Floats are refused (contracts.dec): money is never a float."""
    if value is None:
        return "not available"
    d = dec(value).quantize(Decimal(1), rounding=ROUND_HALF_EVEN)
    return f"{'-' if d < 0 else ''}Rs {abs(d):,}"


def _signed_money(value: Any) -> str:
    if value is None:
        return "not available"
    d = dec(value)
    return ("+" if d > 0 else "") + money(d)


def _decimal(value: Any, places: int) -> str:
    q = Decimal(1).scaleb(-places)
    return f"{dec(value).quantize(q, rounding=ROUND_HALF_EVEN):,}"


def _pct(p: Any) -> str:
    """A probability in [0, 1] as a whole percentage ('0.42' → '42%')."""
    if p is None:
        return "not available"
    d = (Decimal(str(p)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_EVEN)
    return f"{d}%"


_UNIT_FORMAT = {
    "PKR/tola": lambda v: f"{money(v)} a tola",
    "PKR/10g": lambda v: f"{money(v)} per 10 g",
    "USD/oz": lambda v: f"${_decimal(v, 2)} an ounce",
    "PKR/USD": lambda v: f"Rs {_decimal(v, 2)} a dollar",
}

_SERIES_LABEL = {
    "gold.pk.rwp.tt_bar.tola_24k": "TT-bar",
    "gold.pk.rwp.rawa.tola_24k": "Rawa",
    "gold.pk.khi.association.tola_24k": "Association rate (Karachi)",
    "gold.pk.khi.association.g10_24k": "Association rate per 10 g (Karachi)",
    "gold.pk.khi.sarafa_card.tola_24k": "sarafa.pk card (Karachi)",
    "gold.world.spot.usd_oz": "World gold",
    "fx.usdpkr.open_market": "Open-market dollar",
}
_SERIES_UNIT = {
    "gold.pk.rwp.tt_bar.tola_24k": "PKR/tola", "gold.pk.rwp.rawa.tola_24k": "PKR/tola",
    "gold.pk.khi.association.tola_24k": "PKR/tola", "gold.pk.khi.association.g10_24k": "PKR/10g",
    "gold.pk.khi.sarafa_card.tola_24k": "PKR/tola", "gold.world.spot.usd_oz": "USD/oz",
    "fx.usdpkr.open_market": "PKR/USD",
}
_STATUS_WORD = {"verified": "verified", "unverified": "one source", "stale": "STALE", "suspect": "SUSPECT"}
_FLAG_WORD = {"market_closed": "market closed, last close", "previous_day": "yesterday's rate",
              "not_confirmed_today": "not confirmed today", "late": "fetched late"}


def _label(name: str, side: str | None) -> str:
    base = _SERIES_LABEL.get(name, name)
    return f"{base} {side}" if side in ("buy", "sell") else base


def _value(value: Any, unit: str | None) -> str:
    if value is None:
        return "not available"
    fmt = _UNIT_FORMAT.get(unit or "")
    return fmt(value) if fmt else f"{value} {unit or ''}".strip()


def _source_name(source_id: str | None) -> str:
    """The source's display name from the registry (sources.json), else its id without the 'src_' prefix."""
    if not source_id:
        return "unknown source"
    try:
        from goldpaper.contracts import registries  # cached; the repo's registry
        s = registries().source(source_id)
        if s and s.get("name"):
            return str(s["name"])
    except Exception:  # noqa: BLE001 - a display name must never stop a message
        pass
    return source_id.removeprefix("src_")


def _day(value: str | datetime | date) -> str:
    """'Tue 27 Oct 2026' (Karachi date)."""
    k = karachi_date(value)
    return f"{k:%a} {k.day} {k:%b %Y}"


def _short_day(value: str | datetime | date) -> str:
    k = karachi_date(value)
    return f"{k:%a} {k.day} {k:%b}"


def _deadline_day(deadline_at: str) -> str:
    """A stored deadline is 19:00:00Z, midnight in Karachi at the END of its last session (timeutil.session_deadline):
    show that session's date, not the next day's."""
    try:
        return _short_day(parse_utc(deadline_at) - timedelta(seconds=1))
    except ValueError:
        return "date unknown"


def _when(ts: str | None, today: date) -> str:
    """'17:50 PKT' on the message's own Karachi date, else '26 Oct 2026, 21:00 PKT'."""
    if not ts:
        return "time unknown"
    try:
        return fmt_pkt(ts, with_date=karachi_date(ts) != today)
    except ValueError:
        return "time unknown"


def _price_line(q: PriceQuote, today: date) -> str:
    notes = [_STATUS_WORD.get(q.status, q.status)]
    notes += [_FLAG_WORD.get(f, f.replace("_", " ")) for f in q.flags]
    return (f"- {_label(q.name, q.side)}: {_value(q.value, q.unit)} "
            f"({_source_name(q.source_id)}, {_when(q.observed_at, today)}, {', '.join(notes)})")


# ------------------------------------------------------------------ assembling a message

def _bullets(items: Sequence[str], empty: str) -> list[str]:
    if not items:
        return [empty]
    shown = [f"- {i}" for i in items[:LIST_MAX_ITEMS]]
    if len(items) > LIST_MAX_ITEMS:
        shown.append(f"- and {len(items) - LIST_MAX_ITEMS} more")
    return shown


def _fit(text: str) -> str:
    """Keep a message under MAX_CHARS: cut the middle at a line break, say so, keep the disclaimer at the end."""
    if len(text) <= MAX_CHARS:
        return text
    tail = "\n(Message shortened to fit.)" + (f"\n{DISCLAIMER}" if text.endswith(DISCLAIMER) else "")
    head = text[: MAX_CHARS - len(tail)]
    cut = head.rfind("\n")
    return (head[:cut] if cut > 0 else head) + tail


def _notification(kind: NotificationKind, lines: Sequence[str], clock: Clock, *, dedupe_key: str | None,
                  priority: str = "normal") -> Notification:
    now = clock.now()
    return Notification(msg_id=new_id("msg", now), kind=kind, created_at=to_utc_str(now),
                        text=_fit("\n".join(lines)), dedupe_key=dedupe_key, priority=priority)  # type: ignore[arg-type]


def _scoreboard(scoreboard_lines: Sequence[str]) -> list[str]:
    lines = [_clean(s) for s in scoreboard_lines if s and _clean(s)]
    return ["Scoreboard:"] + (_bullets(lines, "") if lines else ["- No resolved calls yet."])


# ------------------------------------------------------------------ the daily message

_RESULT_WORD = {
    "came_true": "came true",
    "false": "did not come true",
    "not_filled": "not filled (the price ran more than 1% above the call)",
    "unresolved": "unresolved (no TT-bar price near the deadline; never guessed)",
    "void": "void",
}


def _market_value(prediction: Mapping[str, Any], series: str | None, side: str | None) -> Mapping[str, Any] | None:
    for mv in prediction.get("market_conditions") or ():
        if mv.get("name") == series and mv.get("side") == side:
            return mv
    return None


def _noted_deadline(prediction: Mapping[str, Any]) -> str | None:
    """The deadline write_prediction fixed in the call's note (prediction@1 has no deadline field yet)."""
    m = DEADLINE_TAG.search(str(prediction.get("note") or ""))
    return m.group(1) if m else None


def _resolved_lines(resolved: Sequence[Mapping[str, Any]], today: date) -> list[str]:
    """Call outcomes one per line; view outcomes as one count line (they are scored from Phase 2)."""
    calls, views, views_true = [], 0, 0
    for o in resolved:
        if o.get("component", "call") != "call":
            views += 1
            views_true += o.get("result") == "came_true"
            continue
        called = o.get("target_as_of")
        what = f"Call of {_short_day(called)}" if called else "A call"
        if o.get("call") in ("BUY", "AVOID"):
            what += f" ({o['call']})"
        line = f"{what}: {_RESULT_WORD.get(o.get('result'), str(o.get('result')))}"
        if o.get("net_pkr") is not None:
            line += f", net {_signed_money(o['net_pkr'])} for the bar after costs"
        calls.append(line)
    lines = ["Resolved today:"] + _bullets(calls, "- No call resolved today.")
    if views:
        lines.append(f"- Views resolved: {views} ({views_true} came true).")
    return lines


def daily_message(*, prediction: Mapping[str, Any], prices: Sequence[PriceQuote], resolved: Sequence[Mapping[str, Any]],
                  scoreboard_lines: Sequence[str], clock: Clock) -> Notification:
    """The daily message for a run that made its call (kind 'daily').

    prediction: the stored prediction@1 body (call, as_of, entry, exit_rules, size, confidence, baseline,
    expected_net_return_pct, rationale, market_conditions); an optional 'deadline_at' (UTC) shows the deadline date.
    prices: the quotes the run used (source, time, status). resolved: Outcome dicts (types.Outcome via to_dict),
    optionally with 'call' (BUY/AVOID). scoreboard_lines: learning.scoreboard.Scoreboard.lines.
    dedupe_key 'daily:<Karachi date of the cutoff>' (one daily message per day)."""
    now = clock.now()
    as_of = prediction.get("as_of") or to_utc_str(now)
    today = karachi_date(as_of)
    call = prediction.get("call")
    entry = prediction.get("entry") or {}
    exits = prediction.get("exit_rules") or {}
    size = prediction.get("size") or {}
    bar = f"one {size.get('tola') or '2'}-tola bar"
    sessions = exits.get("deadline_sessions") or 12
    deadline_at = prediction.get("deadline_at") or exits.get("deadline_at") or _noted_deadline(prediction)
    deadline = f"{sessions} trading days" + (f" (last session {_deadline_day(deadline_at)})" if deadline_at else "")
    seen = _market_value(prediction, entry.get("series"), entry.get("side"))
    seen_text = (f"{_value(seen.get('value'), _SERIES_UNIT.get(seen.get('name')))} at "
                 f"{_when(seen.get('observed_at'), today)}") if seen else "not recorded"

    lines = [f"Gold paper call, {_day(as_of)} (cutoff {_when(as_of, today)})", ""]
    if call == "BUY":
        lines += [f"Call: BUY {bar} at market (paper only).",
                  f"Entry: the next TT-bar sell price; it was {seen_text}.",
                  f"Target: {money(exits.get('target'))} a tola on the TT-bar buy.",
                  f"Stop: {money(exits.get('stop'))} a tola on the TT-bar buy.",
                  f"Deadline: {deadline}; if neither level is reached it sells at the TT-bar buy then."]
    else:
        lines += [f"Call: AVOID. Do not buy {bar} now (paper only).",
                  f"It comes true if buying now (TT-bar sell, {seen_text}) and selling {sessions} trading days "
                  f"later nets zero or less after costs.",
                  f"Levels of the paper buy it turned down: target {money(exits.get('target'))}, "
                  f"stop {money(exits.get('stop'))} a tola on the TT-bar buy; deadline {deadline}."]
    baseline = stored_baseline(prediction)        # None while 'not yet available' (a fixed fallback is stored)
    lines.append(f"Confidence: {_pct(prediction.get('confidence'))} that it comes true "
                 f"(no-skill baseline: {_pct(baseline) if baseline is not None else 'not yet available'}).")
    if prediction.get("expected_net_return_pct") is not None:
        lines.append(f"Expected net return after costs: {prediction['expected_net_return_pct']}%.")
    lines.append(f"Why: {_one_line(prediction.get('rationale') or 'no reason given', RATIONALE_MAX_CHARS)}")

    lines += ["", "Prices used:"]
    if prices:
        lines += [_price_line(q, today) for q in prices]
    else:  # the call's own frozen market values (no source shown there)
        lines += _bullets([f"{_label(mv.get('name', ''), mv.get('side'))}: "
                           f"{_value(mv.get('value'), _SERIES_UNIT.get(mv.get('name')))} "
                           f"({_when(mv.get('observed_at'), today)})"
                           for mv in prediction.get("market_conditions") or ()], "- Not recorded.")
    lines += [""] + _resolved_lines(resolved, today) + [""] + _scoreboard(scoreboard_lines) + ["", DISCLAIMER]
    return _notification("daily", lines, clock, dedupe_key=f"daily:{today.isoformat()}")


# ------------------------------------------------------------------ the no-decision message

_NO_DECISION = {
    # run status (types.RunStatus) or short word → (label in brackets, plain-English reason)
    "no_decision_data": ("data", "The price data was missing, stale or failed its checks, so no session was started."),
    "no_decision_agent": ("agent", "The predictor did not produce an accepted call (its writes were refused after two "
                                   "resends, or its session stopped early)."),
    "no_decision_budget": ("budget", "The usage budget did not allow a session today."),
    "skipped_holiday": ("holiday", "Today is a market holiday."),
    "missed": ("missed", "The run could not start before 21:00 PKT, so it was not run; nothing is backdated."),
    "aborted": ("stopped", "A safety check stopped the run before it started."),
    "failed": ("error", "The run failed."),
}
_NO_DECISION.update({"data": _NO_DECISION["no_decision_data"], "agent": _NO_DECISION["no_decision_agent"],
                     "budget": _NO_DECISION["no_decision_budget"], "holiday": _NO_DECISION["skipped_holiday"]})


_SAID = re.compile(r"^\s*no decision today\s*\(([^)]{1,40})\)\s*[:.]?\s*(.*)$", re.I | re.S)


def no_decision_message(*, reason: str, failed_data: Sequence[str], scoreboard_lines: Sequence[str],
                        clock: Clock) -> Notification:
    """'No decision today (data): TT-bar price is stale (last read 15:40 PKT)...' (kind 'no_decision').

    reason: a run status ('no_decision_data', 'no_decision_agent', 'no_decision_budget', 'missed', ...), a short word
    ('data', 'agent', 'budget'), '<status>: <detail>', the runner's 'No decision today (<label>): <detail>', or a plain
    sentence. failed_data: one plain line per failed
    price ('TT-bar sell: stale, last read 15:40 PKT'). dedupe_key 'no_decision:<Karachi date>'."""
    today = karachi_date(clock.now())
    said = _SAID.match(reason or "")
    code, _, detail = (reason or "").partition(":")
    known = _NO_DECISION.get(code.strip())
    if said:                                    # the runner's own wording: 'No decision today (data): <detail>'
        label = _one_line(said.group(1), 40) or "other"
        why = _one_line(said.group(2), 400) or _NO_DECISION.get(label, ("", "No reason was recorded."))[1]
    elif known:
        label, why = known
        if detail.strip():
            why = _one_line(detail, 400)
    else:
        label, why = ("data" if failed_data else "other"), _one_line(reason or "No reason was recorded.", 400)
    lines = [f"No decision today, {_day(today)} ({label}).", f"Why: {why}"]
    if failed_data:
        lines += ["", "Data that failed:"] + _bullets([_one_line(f, 200) for f in failed_data], "")
    lines += ["", "Open calls are still checked against new prices as usual."]
    lines += [""] + _scoreboard(scoreboard_lines) + ["", DISCLAIMER]
    return _notification("no_decision", lines, clock, dedupe_key=f"no_decision:{today.isoformat()}")


# ------------------------------------------------------------------ the weekly summary

def _week(today: date) -> tuple[date, date]:
    """The trading week a summary covers: Monday to the Saturday before (or to today when run mid-week)."""
    monday = today - timedelta(days=today.weekday())
    end = monday + timedelta(days=5) if today.weekday() == 6 else today
    return monday, end


def _call_line(c: Mapping[str, Any]) -> str:
    exits = c.get("exit_rules") or {}
    when = _short_day(c["as_of"]) if c.get("as_of") else "date unknown"
    status = c.get("result") or c.get("status") or "open"
    status = _RESULT_WORD.get(status, str(status).replace("_", " "))
    levels = (f", target {money(exits['target'])}, stop {money(exits['stop'])}"
              if exits.get("target") is not None and exits.get("stop") is not None else "")
    return f"{when}: {c.get('call', '?')}{levels}; {status}"


def weekly_message(*, calls: Sequence[Mapping[str, Any]], scoreboard_lines: Sequence[str], data_gaps: Sequence[str],
                   lesson_proposals: Sequence[str], clock: Clock) -> Notification:
    """Sunday 19:00 summary (kind 'weekly').

    calls: the week's prediction@1 bodies, each optionally with 'result' (an outcome result) or 'status' ('open').
    scoreboard_lines: the came-true rates (learning.scoreboard). data_gaps: plain lines from the fetch logs and run
    statuses. lesson_proposals: the texts of the week's 'remember' records (model-written, so sanitised; never shown
    back to the predictor in Phase 1). dedupe_key 'weekly:<last day of the week>'."""
    today = karachi_date(clock.now())
    start, end = _week(today)
    buys = sum(c.get("call") == "BUY" for c in calls)
    avoids = sum(c.get("call") == "AVOID" for c in calls)
    lines = [f"Weekly summary, {start.day} {start:%b} to {end.day} {end:%b %Y}", "",
             f"Calls this week: {len(calls)} ({buys} BUY, {avoids} AVOID)"]
    lines += _bullets([_call_line(c) for c in sorted(calls, key=lambda c: c.get("as_of") or "")], "- None.")
    lines += [""] + ["Came-true rates:" if scoreboard_lines else "Came-true rates: none yet."]
    lines += [f"- {_clean(s)}" for s in scoreboard_lines if _clean(s)]
    lines += ["", "Data gaps:"] + _bullets([_one_line(g, 300) for g in data_gaps], "- None recorded.")
    lines += ["", "Lesson proposals (stored only; the predictor does not see them until Phase 2):"]
    lines += _bullets([_one_line(p, 300) for p in lesson_proposals], "- None.")
    lines += ["", DISCLAIMER]
    return _notification("weekly", lines, clock, dedupe_key=f"weekly:{end.isoformat()}")


# ------------------------------------------------------------------ alerts

def alert_message(*, key: str, text: str, cleared: bool, clock: Clock) -> Notification:
    """An alert (kind 'alert', priority high) or its all-clear (kind 'alert_cleared'), sharing dedupe_key = key."""
    now = clock.now()
    body = _one_line(text, 600) or "No details were recorded."
    if cleared:
        lines = [f"Cleared: {body}", f"At {fmt_pkt(now)}."]
        return _notification("alert_cleared", lines, clock, dedupe_key=key)
    lines = [f"Alert: {body}", f"Since {fmt_pkt(now)}. You will get another message when it clears."]
    return _notification("alert", lines, clock, dedupe_key=key, priority="high")

