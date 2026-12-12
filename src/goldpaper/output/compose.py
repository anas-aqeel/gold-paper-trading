"""Messages in plain English: a run's decision email (an event run's marked EVENT), no decision, alerts, the hourly
check's event alert, a control's confirmation; links are cut. A run's and a no-decision's first line is its email
subject. [notifier] style short (short()) keeps the subject and one line, then the dashboard link and the disclaimer."""

from __future__ import annotations

import re
from dataclasses import replace
from decimal import Decimal
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

from goldpaper.config import RULES
from goldpaper.contracts import dec, registries
from goldpaper.decision import events
from goldpaper.decision.ledger import Book
from goldpaper.decision.scoreboard import CAVEAT
from goldpaper.ids import new_id
from goldpaper.knowledge.reports import TT_SERIES, call_day, cut, fmt_pct, fmt_rs as _rs, publisher, source_name
from goldpaper.records.write_tools import (CHECKS, DIGEST, DRIVER, LEVELS, OBJECTION, SIGNALS, TOOL_REQUEST,
                                           horizons_line, level_act, premium_words, sentences)
from goldpaper.timeutil import Clock, fmt_day, fmt_pkt, karachi_date, to_pkt, to_utc_str
from goldpaper.types import NewsItem, Notification, NotificationKind, PriceQuote

DISCLAIMER = "Paper test, not advice."
FOOTER = "---"     # a cut keeps the footer from here on
MAX_CHARS = 8000
LIST_MAX_ITEMS = 15
SOURCES_MAX = 4
CHECK_NAMES = dict(zip(CHECKS, (
    "a source that does not say this", "a number from no tool or record", "a missed driver",
    "more sure than past moves allow", "dissent not answered", "a sell under a buying goal", "the long view ignored",
    "the waiting cost miscounted", "the trade not taken", "old news or a page's instruction followed",
    "arguing from what we hold", "direction resting only on price",
    "a level or wake-up without its case", "the call or the plan")))
# C6 and C8 as named in critiques stored before the buying goal (Rules.goal_since)
BEFORE_GOAL = {"C6": "selling after a quick rise", "C8": "the gain does not beat the costs"}


_URL = re.compile(r"(?i)\b(?:[a-z][a-z0-9+.-]{1,20}://|www\.)\S+|\b(?:[a-z0-9-]+\.)+[a-z]{2,}/\S*")


def _one_line(text: str, limit: int) -> str:
    """Words (ours, the model's, a news title): links cut, one line, capped."""
    return cut(" ".join(_URL.sub(" ", str(text or "")).split()), limit) or ""


def _tolas(n: int) -> str:
    return f"{n} tola{'s' * (n != 1)}"


def _at(ts: str, exact: bool = False) -> str:
    """'Wed 11 Nov, 6 PM' ('6:03 PM' off the hour); exact: '6:00 PM PKT'."""
    k = to_pkt(ts)
    hm = f"{k.hour % 12 or 12}{f':{k:%M}' * (exact or k.minute > 0)} {'AM' if k.hour < 12 else 'PM'}"
    return f"{hm} PKT" if exact else f"{k:%a} {k.day} {k:%b}, {hm}"


def _run(slot: str) -> str:
    k = to_pkt(slot)
    return f"{k:%a} {k.day} {k:%b %Y}, {k:%H:%M} run"


def _bullets(items: Sequence[str], empty: str) -> list[str]:
    shown = [f"- {i}" for i in items[:LIST_MAX_ITEMS]]
    more = [f"- and {len(items) - LIST_MAX_ITEMS} more"] if len(items) > LIST_MAX_ITEMS else []
    return shown + more if items else [empty]


def _notification(kind: NotificationKind, lines: Sequence[str], clock: Clock, *, dedupe_key: str | None,
                  priority: str = "normal") -> Notification:
    text = "\n".join(lines)
    if len(text) > MAX_CHARS:     # cut the middle at a line break, keep the footer (or the disclaimer)
        at = text.rfind(f"\n{FOOTER}\n")
        tail = "\n(Message shortened to fit.)" + (text[at:] if at >= 0 else f"\n{DISCLAIMER}" * text.endswith(
            DISCLAIMER))
        head = text[: MAX_CHARS - len(tail)]
        text = (head[:head.rfind("\n")] if "\n" in head else head) + tail
    now = clock.now()
    return Notification(msg_id=new_id("msg", now), kind=kind, created_at=to_utc_str(now), text=text,
                        dedupe_key=dedupe_key, priority=priority)  # type: ignore[arg-type]


def _balance_sheet(ledger_lines: Sequence[str]) -> list[str]:
    return ["", "Balance sheet:"] + _bullets(list(ledger_lines), "- Not available.")


def _levels(levels: Sequence[Mapping[str, Any]], held: int, no_level: str | None) -> list[str]:
    """'At Rs 392,000 (TT-bar sell, now Rs 413,440): we re-decide; we'd buy 1 tola only if <its reason>.', then
    history's odds and the premium's path to it. Without a BUY level (we only buy): 'No buy level: <why>.'"""
    rows = [f"At {_rs(lv['price'])} (TT-bar {lv['board']['side']}, now {_rs(lv['board_now'])}): we re-decide; we'd "
            + level_act(lv) + " more" * bool(held and lv["action"] == "BUY")
            + f" only if {_one_line(lv['reason'], 300).rstrip('.')}." + _history(lv)
            + (f" {premium_words(lv['premium_check'])}" if lv.get("premium_check") else "") for lv in levels]
    if not any(lv["action"] == "BUY" for lv in levels):
        rows.append("No buy level" + f": {_one_line(no_level, 300).rstrip('.')}" * bool(no_level) + ".")
    return rows


def _history(lv: Mapping[str, Any]) -> str:
    """' In the past, the price got this far within a week 31% of the time, and within 4 weeks 52%.' (code's
    history_odds); nothing without them."""
    rows = [f"within {'a week' if r['days'] == 7 else '4 weeks'} {fmt_pct(r['reached']['share'])}"
            for r in lv.get("history_odds", ())]
    return f" In the past, the price got this far {rows[0]} of the time" + "".join(
        f", and {x}" for x in rows[1:]) + "." if rows else ""


def likely(v: Mapping[str, Any]) -> str:
    """A view's call in words ('slightly more likely down'): the call's share of up and down sets them, 'about even'
    up to 55% (an up/down tie, though called flat); 'probably little change' only when flat is the largest."""
    ch = {k: dec(x) for k, x in v["chances"].items()}
    if ch["flat"] >= max(ch["up"], ch["down"]):
        return "probably little change"
    share = ch["down" if v["call"] == "down" else "up"] / (ch["up"] + ch["down"])
    if share <= Decimal("0.55"):
        return "about even"
    return ("slightly more likely" if share <= Decimal("0.65") else "more likely" if share <= Decimal("0.8") else
            "much more likely") + f" {v['call']}"


def _chances(v: Mapping[str, Any]) -> str:
    """'slightly more likely down (48%)', 'about even (up 40%, down 41%)', 'probably little change (50%)'."""
    words, ch = likely(v), v["chances"]
    return f"{words} (up {fmt_pct(ch['up'])}, down {fmt_pct(ch['down'])})" if words == "about even" else \
        f"{words} ({fmt_pct(ch['flat' if words.startswith('probably') else v['call']])})"


def _outlook(view: Mapping[str, Any]) -> list[str]:
    """'Next few days: slightly more likely down (48%) — <main reason>.' The main reason is the biggest driver
    pushing the call's way (flat: the biggest either way)."""
    drivers = {f["finding_id"]: (f["title"], dec(f["extensions"][DRIVER]["rupees_per_tola"])) for f in view["findings"]}
    rows = []
    for v in view["views"]:
        way = {"up": 1, "down": -1}.get(v["call"])
        top = max((i for i in v["drivers"] if way is None or drivers[i][1] * way > 0),
                  key=lambda i: abs(drivers[i][1]), default=None)
        rows.append(f"Next few {v['horizon']}: {_chances(v)}"
                    + (f" — {_one_line(drivers[top][0], 100).rstrip('.')}" if top else "") + ".")
    return rows


def _would_change(view: Mapping[str, Any], action: str) -> list[str]:
    """The first two distinct what_would_change items, from the horizon the trade leans on (BUY: the first called up,
    SELL: down; else days)."""
    vs = view["views"]
    i = next((k for k, v in enumerate(vs) if v["call"] == {"BUY": "up", "SELL": "down"}.get(action)), 0)
    return list(dict.fromkeys(_one_line(w, 300) for v in vs[i:] + vs[:i] for w in v["what_would_change"]))[:2]


def _watching(wake_ups: Sequence[Mapping[str, Any]]) -> list[str]:
    """'- <condition>, until <time> — <reason>' for each wake-up, or the routine runs only."""
    if not wake_ups:
        return ["Watching for: no wake-ups set."]
    return ["Watching for:"] + [f"- {events.wake_words(registries(), w)}, until {_at(w['expires_at'])} — "
                                f"{_one_line(w['reason'], 200).rstrip('.')}." for w in wake_ups]


def _if_sold(book: Book, levels: Sequence[Mapping[str, Any]], buy: Any) -> list[str]:
    """While tolas are held: what selling them at the highest SELL level below the TT-bar buy (else at the TT-bar buy
    now) would gain or lose, and the break-even."""
    exits = [dec(lv["price"]) for lv in levels if lv["action"] == "SELL" and lv["crosses"] == "below"]
    at = max(exits) if exits else buy and dec(buy.value)
    sold = f"If you sell at {_rs(at)}{' (now)' * (not exits)}: {_rs(book.unrealised(at), signed=True)} on your " \
        f"{_tolas(book.tolas)}. " if at else ""
    return ["", f"{sold}Break-even: {_rs(book.average_cost())} (TT-bar buy)."]


def _account(a: Mapping[str, Any]) -> list[str]:
    """ledger.summary() as rows; no net worth without a sound TT-bar buy."""
    book = a["book"]
    rows = [("Cash", _rs(book.cash)), ("Gold", _tolas(book.tolas) + f" (cost {_rs(book.cost)})" * bool(book.tolas)),
            ("Net worth", "not available (the TT-bar buy at the cutoff is missing, failed or suspect)"
             if a["tt_buy"] is None else f"{_rs(a['net_worth'])}   (P&L {_rs(a['pnl'], signed=True)})")]
    if a.get("hold"):
        n, value = a["hold"][:2]
        ahead = a["net_worth"] - value
        rows.append(("vs holding", f"{_rs(ahead, signed=True)} {'ahead of' if ahead >= 0 else 'behind'} simply "
                                   f"holding {_tolas(n)}"))
    return ["", "ACCOUNT"] + [f"  {k:<14}{v}" for k, v in rows]


def _page(url: str) -> tuple[str, str]:
    """('example.org', 'fed statement') for https://www.example.org/x/fed-statement.html (or 12345-fed-statement)."""
    u = urlsplit(url)
    slug = re.sub(r"\.\w{1,5}$|^\d{5,}[-_]+|[-_]+\d{5,}$", "", u.path.rstrip("/").rsplit("/", 1)[-1])
    return (u.hostname or url).removeprefix("www."), re.sub(r"[-_+]+", " ", slug).strip()


def _sources(web: Sequence[Mapping[str, Any]], news: Sequence[NewsItem]) -> str:
    """The first outlets with a short topic: cited news, then the pages fetched; one each, no links or searches."""
    outlets: dict[str, str] = {}
    for outlet, topic in [(publisher(n, registries()), n.title) for n in news] + [
            _page(w["input"]) for w in web if w["tool"] == "WebFetch" and not w.get("error")]:
        outlets.setdefault(outlet, _one_line(topic, 50))
    return "; ".join(f"{o} ({t})" if t else o for o, t in list(outlets.items())[:SOURCES_MAX]) or \
        "only the stored prices and news"




def _calls(r: Mapping[str, Any]) -> str:
    """'days up 60% · weeks up 60% · months up 60%'; technicals', on its chart levels: 'days stays between Rs 400,000
    and Rs 425,000 90% · months reaches Rs 425,000 first 55%'."""
    lv = r["extensions"].get(LEVELS)
    if lv is None:
        return horizons_line(r)
    if not (lv["support"] or lv["resistance"]):
        return "no chart levels found"
    s, t = _chart(lv)
    say = {"up": f"reaches {t} first", "down": f"reaches {s} first",
           "flat": f"stays between {s} and {t}" if s and t else f"stays {'above ' + s if s else 'below ' + t}"}
    return " · ".join(f"{v['horizon']} {say[v['call']]} {fmt_pct(v['chances'][v['call']])}" for v in r["views"])


def _chart(lv: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """The chart's support and resistance, to Rs 1,000."""
    s, t = (lv[k] and _rs(round(dec(lv[k]), -3)) for k in ("support", "resistance"))
    return s, t


def chart_levels(lv: Mapping[str, Any]) -> str:
    """'no support found below; resistance Rs 432,000', or 'no chart levels found'."""
    s, t = _chart(lv)
    return f"{'support ' + s if s else 'no support found below'}; " \
           f"{'resistance ' + t if t else 'no resistance found above'}" if s or t else "no chart levels found"


def _points_of_view(specialists: Sequence[tuple[str, Mapping | None]], cited: Sequence[NewsItem]) -> list[str]:
    """Each specialist's call and chance per horizon as of its Report's cutoff (or failed, or none yet; technicals'
    which of its levels comes first); the voices' highest and lowest dated target, with the outlet its first evidence
    is from."""
    items, rows = {i.item_id: i for i in cited}, ["", "POINTS OF VIEW (specialists)"]
    width = max(len(n) for n, _ in specialists) + 3
    for name, r in specialists:
        when = r and f"(as of {_at(r['as_of'])})"
        rows.append(f"  {name:<{width}}" + ("no Report yet" if r is None else f"failed {when}" if r["status"] ==
                                            "failed" else f"{_calls(r)}   {when}"))
    for _, r in specialists:
        digest = r and r["extensions"].get(DIGEST) or {}
        for k in ("highest", "lowest"):
            if x := digest.get(f"{k}_target"):
                h = x["evidence"][0]   # the outlet of its first evidence: a stored item's publisher or a page's host
                outlet = publisher(items[h], registries()) if h in items else "" if h.startswith("nws_") else \
                    _page(h)[0]
                rows.append(f"  {k.title()} target: {_one_line(x['text'], 120)}" + f" ({outlet})" * bool(outlet))
    return rows


def _check_name(check: str, as_of: str) -> str:
    """A check in plain words, as named when its critique was stored (before the buying goal: BEFORE_GOAL's)."""
    old = karachi_date(as_of).isoformat() < RULES.goal_since
    return (BEFORE_GOAL.get(check) if old else None) or CHECK_NAMES[check]


def critic_line(views: Sequence[Mapping[str, Any]], critiques: Sequence[Mapping[str, Any]]) -> str:
    """'Critic: 3 objections, 1 accepted; rejected: a missed driver (major).' By each objection's latest answer: a
    rejected major leaves the decision contested; a rejected blocking one counts in the last final only."""
    finals = [v["extensions"][SIGNALS]["answers"] for v in views if v.get("opinion_stage") == "final"]
    objections = {f["finding_id"]: f["extensions"][OBJECTION] | {"as_of": c["as_of"]}
                   for c in critiques for f in c["findings"]}
    verdict, last = {a["objection"]: a["verdict"] for f in finals for a in f}, {a["objection"] for a in finals[-1]}
    rejected = dict.fromkeys(f"{_check_name(o['check'], o['as_of'])} ({o['severity']})" for k, o in objections.items()
                             if verdict.get(k) == "reject" and (o["severity"] == "major" or
                                                                o["severity"] == "blocking" and k in last))
    return (f"Critic: {len(objections)} objection{'s' * (len(objections) != 1)}, "
            f"{sum(verdict.get(k) == 'accept' for k in objections)} accepted"
            + (f"; rejected: {', '.join(rejected)}" if rejected else "") + ".")


def headline(d: Mapping[str, Any], plan: str | None = None) -> tuple[str, str]:
    """What to do, as the email's subject says it and its Do: line spells it (a wait's: the view's plan in one line;
    a SELL only before Stage 14)."""
    f, n = d["fill"], d["tolas"]
    if d["action"] == "BUY":
        each = f"{_rs(f['price'])} + {_rs(f['packing_per_tola'])} packing"
        return f"BUY {_tolas(n).upper()} NOW", f"buy {_tolas(n)}: {each if n == 1 else f'{n} × ({each})'} = " \
                                               f"{_rs(f['amount'])}."
    if f:
        return f"SELL {_tolas(n).upper()}", f"sell {_tolas(n)} at {_rs(f['price'])}" + " each" * (n > 1) + \
            f" = {_rs(f['amount'])}."
    return "WAIT", _one_line(plan or "", 160) or "wait for a better entry."


def run_message(*, decision: Mapping[str, Any], views: Sequence[Mapping[str, Any]],
                critiques: Sequence[Mapping[str, Any]], prices: Sequence[PriceQuote], account: Mapping[str, Any],
                slot: str, clock: Clock, web: Sequence[Mapping[str, Any]] = (), news: Sequence[NewsItem] = (),
                trigger: Mapping | None = None, score: str | None = None,
                specialists: Sequence[tuple[str, Mapping | None]] = (), cited: Sequence[NewsItem] = (),
                weekly: Sequence[str] = (), tool_requests: Sequence[tuple[str, Mapping[str, Any]]] = (),
                cases: Sequence[str] = ()) -> Notification:
    """Plain instructions: the subject line (what to do), who woke the run, what to do, the levels to re-decide at (or
    why there is none), why, what changed since the last run, the outlook in words, what would change its mind, the
    wake-ups watched, what selling would gain or lose while tolas are held, the account, the score once views are
    scored, and the footer: prices, sources, critic. With specialists on, their points of view follow the outlook
    (cited: the stored items their target lines cite); the
    week's first review adds their keep-or-drop lines (weekly), the open cases follow them (cases: one line each), and
    a run's new tool requests (specialist, finding) come last.
    views and critiques: the run's, in order; account: ledger.summary() after the decision."""
    d, book = decision, account["book"]
    final, tt = views[-1], {q.side: q for q in prices if q.name == TT_SERIES}
    s, items = final["extensions"][SIGNALS], (trigger or {}).get("items", ())
    plan = _one_line(s.get("plan_summary") or "", 160)
    head, do = headline(d, plan)
    checks = [i["text"] for i in items if i["kind"] not in ("wake_up", "owner")]
    lines = [f"{'EVENT · ' * bool(trigger)}{head} · {_at(d['as_of'] if trigger else slot)} · paper", ""]
    lines += ["Started by you."] * (events.OWNER in items) + [
        f"Woken by: {i['text'].rstrip('.')} because {_one_line(i['reason'], 300).rstrip('.')}."
        + f" Why another run today: {_one_line(i['why_another'], 300)}" * bool(i.get("why_another"))
        for i in items if i["kind"] == "wake_up"] + ["Started by the hourly check: " + "; ".join(checks)] * bool(checks)
    lines += [f"Do: {do}"] + [f"Plan: {plan}"] * bool(d["action"] != "HOLD" and plan) + next_line(s) + _levels(
        s["levels"], book.tolas, s.get("no_level")) + [
        "Why: " + " ".join(_one_line(x, 300) for x in sentences(d["reason"])[:2]),
        *[f"Risk: {_one_line(r, 200)}" for r in [s.get("biggest_risk")] if r],
        *[f"Our call: {_one_line(t['call'], 300).rstrip('.')} ({fmt_pct(t['confidence'])} by {fmt_day(by)}; wrong "
          f"if {_one_line(t['wrong_if'], 300).rstrip('.')})." for t in [s.get("thesis")] if t
          for by in [call_day(t)] if by],
        f"Changed since the last run: {_one_line(s.get('changed') or 'Nothing material.', 300)}", ""]
    lines += _outlook(final) + (_points_of_view(specialists, cited) if specialists else [])
    lines += (["", "Open cases (the specialists' files on big stories; code's numbers):"] + [f"- {x}" for x in cases]
              ) * bool(cases)
    if change := _would_change(final, d["action"]):
        lines += ["", "Would act differently if:", *(f"- {c}" for c in change)]
    lines += [""] + _watching(s.get("wake_ups", ())) + (_if_sold(book, s["levels"], tt.get("buy")) if book.tolas
                                                        else []) + _account(account)
    scored = [f"Score: {score}"] * bool(score) + list(weekly)
    lines += ([""] + scored) * bool(scored)
    lines += (["", "TOOL REQUESTS (to have one built, send its id to your developer; nothing runs until then)"]
              + [f"  {n} asks for {x['name']} ({f['finding_id']}): {_one_line(x['purpose'], 160)}"
                 for n, f in tool_requests for x in [f["extensions"][TOOL_REQUEST]]]) * bool(tool_requests)
    sell, buy = tt["sell"], tt.get("buy")
    lines += ["", FOOTER, f"Prices: {source_name(registries(), sell.source_id)}, {_at(sell.observed_at, exact=True)} "
                          f"(sell {_rs(sell.value).removeprefix('Rs ')} / buy "
                          f"{_rs(buy.value).removeprefix('Rs ') if buy else 'not available'}).",
              f"Sources: {_sources(web, news)}.", f"{critic_line(views, critiques)} {DISCLAIMER}"]
    return _notification("run", lines, clock, dedupe_key=f"run:{slot}")


def no_decision_message(*, label: str, reason: str, failed_data: Sequence[str], ledger_lines: Sequence[str],
                        slot: str, clock: Clock) -> Notification:
    lines = [f"NO DECISION · {_at(slot)} · {label}", "", f"{_run(slot)}: no decision ({label}).",
             f"Why: {_one_line(reason, 400) or 'No reason was recorded.'}"]
    if failed_data:
        lines += ["", "Data that failed:"] + _bullets([_one_line(f, 200) for f in failed_data], "")
    lines += _balance_sheet(ledger_lines) + ["", DISCLAIMER]
    return _notification("no_decision", lines, clock, dedupe_key=f"no_decision:{slot}")


def event_alert(items: Sequence[Mapping[str, Any]], why_not: str | None, *, clock: Clock, key: str) -> Notification:
    """The hourly check's new triggers (code-built text; a wake-up's reason from the view that set it), at once; then
    whether an event run starts."""
    lines = [f"Event check, {fmt_pkt(clock.now())}: {len(items)} new trigger{'s' * (len(items) != 1)}."]
    lines += [f"- {i['text'].rstrip('.')} because {_one_line(i['reason'], 300).rstrip('.')}." if i.get("reason")
              else f"- {i['text']}" for i in items]
    lines += ["", "An event run starts now; its decision follows in its own email." if why_not is None else
              f"No event run: {why_not}. The next scheduled run's brief carries the triggers."]
    return _notification("event", lines + ["Levels are points to re-decide, never paper trades.", DISCLAIMER], clock,
                         dedupe_key=key, priority="high")


def review_message(decision: Mapping[str, Any], a: Mapping[str, Any], b: Mapping[str, Any], *, clock: Clock
                   ) -> Notification:
    """One finished review (Stage 17): the decision, pass B's conclusion and what changed, pass A's judgement."""
    w = a["would_have"]
    return _notification("report", [
        f"Review of the {fmt_pkt(decision['as_of'])} decision, {headline(decision)[0].capitalize()}: "
        f"{b['conclusion'].replace('_', ' ')}.", f"What changed: {_one_line(b['what_changed'], 600)}",
        f"Before the outcome (pass A): {a['judgement']}; it would have done {w['action'].lower()}"
        f"{' ' + str(w['tolas']) if w['tolas'] else ''}. {_one_line(a['why'], 600)}",
        *[f"Missed: {x['id']}: {_one_line(x['why'], 200)}" for x in [*a.get("missed", ()), *b.get("missed", ())]],
        "A review learns from a decision; it never undoes one.", DISCLAIMER], clock,
        dedupe_key=f"review:{b['review_id']}")


def review_compare_message(lines: Sequence[str], *, clock: Clock) -> Notification:
    """The reviewer models side by side (Stage 17): pass A of the same past cases, outcomes hidden."""
    return _notification("report", ["Reviewer comparison: pass A of the same past cases, outcomes hidden from both "
                                    "models (stored in test mode only).", *lines,
                                    "Set [agent.reviewer] model to the one you choose; reviews start then."], clock,
                         dedupe_key=None)


def alert_message(*, key: str, text: str, cleared: bool, clock: Clock) -> Notification:
    """An alert or its all-clear, sharing dedupe_key."""
    body = _one_line(text, 600) or "No details were recorded."
    now = fmt_pkt(clock.now())
    if cleared:
        return _notification("alert_cleared", [f"Cleared: {body}", f"At {now}."], clock, dedupe_key=key)
    return _notification("alert", [f"Alert: {body}", f"Since {now}. You will get another message when it clears."],
                         clock, dedupe_key=key, priority="high")


def control_message(text: str, *, clock: Clock) -> Notification:
    """One line confirming the owner's control from the dashboard."""
    return _notification("report", [_one_line(text, 300)], clock, dedupe_key=None)


def short(message: Notification, link: str) -> Notification:
    """[notifier] style short: the subject line, one line (a run's Do: or Why:, what an event check found) and a run's
    Next: line, the dashboard link and, but for an alert, the disclaimer."""
    if message.kind not in ("run", "no_decision", "alert", "alert_cleared", "event"):
        return message
    first, *rest = message.text.split("\n")
    one = " ".join(x[2:] for x in rest if x.startswith("- ")) if message.kind == "event" else next(
        (x for x in rest if x.startswith(("Do: ", "Why: "))), None)
    nxt = [x for x in rest if x.startswith("Next: ")][:1] * (message.kind == "run")
    return replace(message, text="\n".join([first, "", *[one] * bool(one), *nxt, link] + [DISCLAIMER] * (
        "alert" not in message.kind)))


def next_line(signals: Mapping[str, Any]) -> list[str]:
    """The playbook's first event (Stage 16): ['Next: 25 Nov 6:30 PM US inflation: Hotter than expected (30%) → we buy
    at Rs 374,000 | Cooler (70%) → we hold.'], or none; a branch's chance when it has one."""
    plays = sorted((x for x in signals.get("playbook", ()) if x.get("at")), key=lambda x: x["at"])
    if not plays:
        return []
    x, k = plays[0], to_pkt(plays[0]["at"])
    name = x["event"] if isinstance(x["event"], str) else x["event"]["name"]
    return [f"Next: {k.day} {k:%b} {_at(x['at']).rsplit(', ', 1)[1]} {_one_line(name, 80)}: " + " | ".join(
        f"{_one_line(b['when'], 60)}{' (' + fmt_pct(b['chance']) + ')' if 'chance' in b else ''} → "
        f"{_one_line(b['we_do'], 160).rstrip('.')}" for b in x["branches"]) + "."]


def gate_report(conditions: Sequence[tuple[str, bool, str]], *, clock: Clock) -> Notification:
    """Gate G (plan §3.8): each condition met or not, with its numbers; the owner decides go or no-go."""
    met = sum(ok for _, ok, _ in conditions)
    text = [f"Gate G: {met} of {len(conditions)} conditions met ({_at(to_utc_str(clock.now()))})", ""] + [
        f"- {name}: {'met' if ok else 'not met'}. {why.removeprefix('Critic: ')}" for name, ok, why in conditions] + [
        "", f"Brier: 0 perfect, 2 worst, lower is better. Skill: above 0 beats past frequencies alone. {CAVEAT}",
        "Go switches the specialists on (Stage 4: news and voices, 2 live weeks); no-go stays on Phase 2. Your call.",
        DISCLAIMER]
    return _notification("report", text, clock, dedupe_key=None)
