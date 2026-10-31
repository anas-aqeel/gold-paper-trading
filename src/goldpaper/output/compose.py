"""Messages in plain English (PHASE1 Notifier): daily (about 18:30), no decision, weekly (Sunday 19:00) and alerts.

Times in Karachi time; money as 'Rs 422,136'; no links or markup. Text written by code is used as is; text from
outside (the model's reason, lesson proposals, alert text quoting a source) always goes through ``sanitise``. A
message never exceeds MAX_CHARS: a long one is cut in the middle and keeps the disclaimer.
"""

from __future__ import annotations

import html
import re
import unicodedata
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Mapping, Sequence

from goldpaper.config import Rules
from goldpaper.contracts import dec, registries
from goldpaper.ids import new_id
from goldpaper.knowledge.reports import SERIES_LABELS, cut, deadline_day, fmt_amount, resolved_calls, stored_baseline
from goldpaper.records.write_tools import deadline_of
from goldpaper.timeutil import PKT, UTC, Clock, fmt_pkt, karachi_date, to_utc_str
from goldpaper.types import Cutoff, Notification, NotificationKind, PriceQuote, RunState

DISCLAIMER = "Paper test, not advice."
MAX_CHARS = 4000
REMOVED = "[text removed]"
"""What replaces a sentence that sanitise cut, so you can see something was left out."""
LIST_MAX_ITEMS = 15
FAILED_FETCH = ("http_error", "network_error", "bad_content", "robots_disallowed", "source_paused", "rate_limited")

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
    """Links, markup and invisible characters out; whitespace collapsed (lines kept). For text written by code."""
    t = "".join(ch for ch in html.unescape(str(text))
                if ch in "\n\t" or unicodedata.category(ch) not in ("Cc", "Cf", "Co", "Cs"))
    for pattern, repl in ((_SCRIPT, " "), (_TAG, " "), (_MD_IMAGE, r"\1"), (_MD_LINK, r"\1"), (_URL, " "),
                          (_EMAIL, " "), (_BARE_DOMAIN, " "), (_LINE_MARKUP, ""), (_EMPHASIS, "")):
        t = pattern.sub(repl, t)
    lines = [re.sub(r"\s+([.,;:!?])", r"\1", re.sub(r"[ \t ]+", " ", ln)).strip() for ln in t.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def sanitise(text: str) -> str:
    """Links and markup out, and every sentence that addresses an AI or gives orders replaced by '[text removed]'
    (one marker for a run of them), so nothing hidden in a news item or the model's reason reaches you as an order."""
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


# ------------------------------------------------------------------ numbers, prices and times

_UNIT_WORDS = {"PKR/tola": " a tola", "PKR/10g": " per 10 g", "PKR/USD": " a dollar", "USD/oz": ""}
_STATUS_WORD = {"verified": "verified", "unverified": "one source", "stale": "STALE", "suspect": "SUSPECT"}
_FLAG_WORD = {"market_closed": "market closed, last close", "previous_day": "yesterday's rate",
              "not_confirmed_today": "not confirmed today", "late": "fetched late"}
_RESULT_WORD = {"came_true": "came true", "false": "did not come true", "void": "void",
                "not_filled": "not filled (the price ran more than 1% above the call)",
                "unresolved": "unresolved (no TT-bar price near the deadline; never guessed)"}


def _rs(value: Any, signed: bool = False) -> str:
    """'Rs 422,136', '-Rs 2,000' (or '+Rs 6,200' when signed); floats are refused (contracts.dec)."""
    d = dec(value)
    return ("-" if d < 0 else "+" if signed and d > 0 else "") + fmt_amount(abs(d), "PKR")


def _value(value: Any, name: str) -> str:
    unit = registries().metric(name)["unit"]
    return fmt_amount(dec(value), unit) + _UNIT_WORDS.get(unit, "")


def _label(name: str, side: str | None) -> str:
    return f"{SERIES_LABELS.get(name, name)} {side}" if side in ("buy", "sell") else SERIES_LABELS.get(name, name)


def _day(value: str | datetime | date, year: bool = True) -> str:
    k = karachi_date(value)
    return f"{k:%a} {k.day} {k:%b}" + (f" {k:%Y}" if year else "")


def _when(ts: str, today: date) -> str:
    """'17:50 PKT' on the message's own Karachi date, else '26 Oct 2026, 21:00 PKT'."""
    return fmt_pkt(ts, with_date=karachi_date(ts) != today)


def _pct(p: Any) -> str:
    return f"{(Decimal(str(p)) * 100).quantize(Decimal(1))}%"


def _price_line(q: PriceQuote, today: date) -> str:
    notes = [_STATUS_WORD[q.status]] + [_FLAG_WORD.get(f, f.replace("_", " ")) for f in q.flags]
    source = (registries().source(q.source_id) or {}).get("name") or q.source_id.removeprefix("src_")
    return f"- {_label(q.name, q.side)}: {_value(q.value, q.name)} ({source}, {_when(q.observed_at, today)}, " \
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


def _scoreboard(lines: Sequence[str]) -> list[str]:
    kept = [_clean(s) for s in lines if _clean(s)]
    return ["Scoreboard:"] + (_bullets(kept, "") if kept else ["- No resolved calls yet."])


# ------------------------------------------------------------------ the daily message

def daily_message(*, prediction: Mapping[str, Any], prices: Sequence[PriceQuote], resolved: Sequence[Mapping[str, Any]],
                  scoreboard_lines: Sequence[str], clock: Clock) -> Notification:
    """The day's call (a stored prediction@1 body), the prices it used with source and time, the calls resolved
    (call outcome dicts, each with its 'call'), the scoreboard. dedupe_key 'daily:<Karachi date of the cutoff>'."""
    p, today = prediction, karachi_date(prediction["as_of"])
    exits, bar = p["exit_rules"], f"one {p['size']['tola']}-tola bar"
    sessions = exits["deadline_sessions"]
    d = deadline_day(deadline_of(p))
    deadline = f"{sessions} trading days (last session {d:%a} {d.day} {d:%b})"
    seen = next(m for m in p["market_conditions"] if (m["name"], m["side"]) == (p["entry"]["series"], "sell"))
    seen_text = f"{_value(seen['value'], seen['name'])} at {_when(seen['observed_at'], today)}"
    target, stop = _rs(exits["target"]), _rs(exits["stop"])
    lines = [f"Gold paper call, {_day(p['as_of'])} (cutoff {_when(p['as_of'], today)})", ""]
    if p["call"] == "BUY":
        lines += [f"Call: BUY {bar} at market (paper only).", f"Entry: the next TT-bar sell price; it was {seen_text}.",
                  f"Target: {target} a tola on the TT-bar buy.", f"Stop: {stop} a tola on the TT-bar buy.",
                  f"Deadline: {deadline}; if neither level is reached it sells at the TT-bar buy then."]
    else:
        lines += [f"Call: AVOID. Do not buy {bar} now (paper only).",
                  f"It comes true if buying now (TT-bar sell, {seen_text}) and selling {sessions} trading days later "
                  f"nets zero or less after costs.",
                  f"Levels of the paper buy it turned down: target {target}, stop {stop} a tola on the TT-bar buy; "
                  f"deadline {deadline}."]
    baseline = stored_baseline(p)        # None while 'not yet available' (a fixed fallback is stored)
    lines += [f"Confidence: {_pct(p['confidence'])} that it comes true (no-skill baseline: "
              f"{_pct(baseline) if baseline is not None else 'not yet available'}).",
              f"Expected net return after costs: {p['expected_net_return_pct']}%.",
              f"Why: {_one_line(p['rationale'], 600)}", "", "Prices used:"]
    lines += [_price_line(q, today) for q in prices] or _bullets(
        [f"{_label(m['name'], m['side'])}: {_value(m['value'], m['name'])} ({_when(m['observed_at'], today)})"
         for m in p["market_conditions"]], "- Not recorded.")
    calls = [f"Call of {_day(o['target_as_of'], year=False)} ({o['call']}): {_RESULT_WORD[o['result']]}"
             + (f", net {_rs(o['net_pkr'], signed=True)} for the bar after costs" if o.get("net_pkr") else "")
             for o in resolved]
    lines += ["", "Resolved today:"] + _bullets(calls, "- No call resolved today.")
    lines += [""] + _scoreboard(scoreboard_lines) + ["", DISCLAIMER]
    return _notification("daily", lines, clock, dedupe_key=f"daily:{today.isoformat()}")


# ------------------------------------------------------------------ the no-decision message

_SAID = re.compile(r"^\s*no decision today(?:\s*\(([^)]{1,40})\))?\s*[:.]?\s*(.*)$", re.I | re.S)


def no_decision_message(*, reason: str, failed_data: Sequence[str], scoreboard_lines: Sequence[str],
                        clock: Clock) -> Notification:
    """'No decision today, <day> (<label>).' from the runner's 'No decision today (<label>): <detail>' (or any plain
    sentence: label 'other'), the data that failed, the scoreboard. dedupe_key 'no_decision:<Karachi date>'."""
    today = karachi_date(clock.now())
    said = _SAID.match(reason or "")
    label = _one_line(said.group(1) or "other", 40) if said else "other"
    why = _one_line(said.group(2) if said else reason, 400) or "No reason was recorded."
    lines = [f"No decision today, {_day(today)} ({label}).", f"Why: {why}"]
    if failed_data:
        lines += ["", "Data that failed:"] + _bullets([_one_line(f, 200) for f in failed_data], "")
    lines += ["", "Open calls are still checked against new prices as usual.", ""]
    lines += _scoreboard(scoreboard_lines) + ["", DISCLAIMER]
    return _notification("no_decision", lines, clock, dedupe_key=f"no_decision:{today.isoformat()}")


# ------------------------------------------------------------------ the weekly summary

def week_start(now: datetime) -> datetime:
    """Monday 00:00 Karachi time of the week that `now` (a Sunday evening, normally) closes, as UTC."""
    monday = now.astimezone(PKT).date() - timedelta(days=now.astimezone(PKT).weekday())
    return datetime(monday.year, monday.month, monday.day, tzinfo=PKT).astimezone(UTC)


def weekly_inputs(store: Any, now: datetime, rules: Rules) -> dict:
    """What weekly_message needs, from the store as of now: the week's calls with their result, the scoreboard lines,
    data gaps (failed fetches per feed, runs without a decision) and the week's lesson proposals."""
    from goldpaper.decision.scoreboard import compute
    since, until = to_utc_str(week_start(now)), to_utc_str(now)
    rid = new_id("run", now)
    state = RunState(cutoff=Cutoff(run_id=rid, root_run_id=rid, mode="live", as_of=until))
    results = {p.record_id: o.body["result"] for p, o in resolved_calls(store, state)}
    calls = [dict(r.body, result=results.get(r.record_id)) for r in store.records("prediction", stored_by=until)
             if since <= r.body["as_of"] <= until]
    failed: dict[str, Counter] = {}
    for f in store.fetch_logs(since=since, until=until):
        if f.outcome in FAILED_FETCH:
            failed.setdefault(f.feed_id, Counter())[f.outcome] += 1
    gaps = [f"{feed}: {sum(c.values())} failed fetches ({', '.join(f'{k} {v}' for k, v in sorted(c.items()))})"
            for feed, c in sorted(failed.items())]
    gaps += [f"{_day(r.scheduled_for, year=False)}: run {r.kind} ended '{r.status.replace('_', ' ')}'"
             + (f" ({r.reason})" if r.reason else "") for r in store.runs(since=since)
             if r.status not in ("decided", "started", "skipped_holiday")]
    proposals = [r.body["text"] for r in store.records("lesson_proposal", stored_by=until) if r.stored_at >= since]
    return {"calls": calls, "scoreboard_lines": list(compute(store, state.cutoff, rules).lines), "data_gaps": gaps,
            "lesson_proposals": proposals}


def weekly_message(*, calls: Sequence[Mapping[str, Any]], scoreboard_lines: Sequence[str], data_gaps: Sequence[str],
                   lesson_proposals: Sequence[str], clock: Clock) -> Notification:
    """Sunday 19:00 (kind 'weekly'): the week's calls (prediction@1 bodies, each with its 'result' or None while open),
    the came-true rates, data gaps and lesson proposals (model-written: sanitised). dedupe_key 'weekly:<Saturday>'."""
    today = karachi_date(clock.now())
    start = today - timedelta(days=today.weekday())
    end = start + timedelta(days=5) if today.weekday() == 6 else today
    lines = [f"Weekly summary, {start.day} {start:%b} to {end.day} {end:%b %Y}", "",
             f"Calls this week: {len(calls)} ({sum(c['call'] == 'BUY' for c in calls)} BUY, "
             f"{sum(c['call'] == 'AVOID' for c in calls)} AVOID)"]
    lines += _bullets([f"{_day(c['as_of'], year=False)}: {c['call']}, target {_rs(c['exit_rules']['target'])}, stop "
                       f"{_rs(c['exit_rules']['stop'])}; {_RESULT_WORD.get(c.get('result') or '', 'open')}"
                       for c in sorted(calls, key=lambda c: c["as_of"])], "- None.")
    rates = [f"- {_clean(s)}" for s in scoreboard_lines if _clean(s)]
    lines += ["", "Came-true rates:" if rates else "Came-true rates: none yet."] + rates
    lines += ["", "Data gaps:"] + _bullets([_one_line(g, 300) for g in data_gaps], "- None recorded.")
    lines += ["", "Lesson proposals (stored only; the predictor does not see them until Phase 2):"]
    lines += _bullets([_one_line(p, 300) for p in lesson_proposals], "- None.") + ["", DISCLAIMER]
    return _notification("weekly", lines, clock, dedupe_key=f"weekly:{end.isoformat()}")


# ------------------------------------------------------------------ alerts

def alert_message(*, key: str, text: str, cleared: bool, clock: Clock) -> Notification:
    """An alert (kind 'alert', priority high) or its all-clear (kind 'alert_cleared'), sharing dedupe_key = key."""
    body, now = _one_line(text, 600) or "No details were recorded.", fmt_pkt(clock.now())
    if cleared:
        return _notification("alert_cleared", [f"Cleared: {body}", f"At {now}."], clock, dedupe_key=key)
    return _notification("alert", [f"Alert: {body}", f"Since {now}. You will get another message when it clears."],
                         clock, dedupe_key=key, priority="high")
