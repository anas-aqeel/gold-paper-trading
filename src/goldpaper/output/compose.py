"""Messages in plain English: a run's decision email (an event run's marked EVENT), no decision, alerts, the hourly
check's event alert; links are cut. A run's and a no-decision's first line is its email subject."""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

from goldpaper.contracts import dec, registries
from goldpaper.decision import events
from goldpaper.decision.ledger import Book
from goldpaper.decision.scoreboard import CAVEAT
from goldpaper.ids import new_id
from goldpaper.knowledge.reports import TT_SERIES, cut, fmt_pct, fmt_rs as _rs, publisher, source_name
from goldpaper.records.write_tools import (CHECKS, DIGEST, DRIVER, LEVELS, OBJECTION, SIGNALS, TOOL_REQUEST,
                                           horizons_line, sentences)
from goldpaper.timeutil import Clock, fmt_pkt, to_pkt, to_utc_str
from goldpaper.types import NewsItem, Notification, NotificationKind, PriceQuote

DISCLAIMER = "Paper test, not advice."
FOOTER = "---"     # a cut keeps the footer from here on
MAX_CHARS = 8000
LIST_MAX_ITEMS = 15
SOURCES_MAX = 4
CHECK_NAMES = dict(zip(CHECKS, (
    "a source that does not say this", "a number from no tool or record", "a missed driver",
    "more sure than past moves allow", "dissent not answered", "selling after a quick rise", "the long view ignored",
    "the gain does not beat the costs", "the trade not taken", "old news or a page's instruction followed",
    "arguing from what we hold", "direction resting only on price")))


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


def _level(lv: Mapping[str, Any], held: int) -> str:
    """'  TT-bar sell below Rs 418,200  ->  BUY 1 more   (Rs 8,384 away)'."""
    act = (f"BUY {lv['tolas']}{' more' * bool(held)}" if lv["action"] == "BUY" else
           "SELL ALL" if lv["tolas"] == "all" else f"SELL {lv['tolas']}")
    board = "TT-bar sell" if lv["board"]["side"] == "sell" else "TT-bar buy "
    return f"  {board} {lv['crosses']} {_rs(lv['price'])}  ->  {act:<10}   ({_rs(abs(dec(lv['distance'])))} away)"


def _outlook(view: Mapping[str, Any]) -> list[str]:
    """Each horizon's call, its chance and main reason: the biggest driver pushing the call's way (flat: the biggest
    either way); 'same' as the row above, '—' for none."""
    drivers = {f["finding_id"]: (f["title"], dec(f["extensions"][DRIVER]["rupees_per_tola"])) for f in view["findings"]}
    rows, above = [f"{'OUTLOOK':<21}main reason"], None
    for v in view["views"]:
        way = {"up": 1, "down": -1}.get(v["call"])
        top = max((i for i in v["drivers"] if way is None or drivers[i][1] * way > 0),
                  key=lambda i: abs(drivers[i][1]), default=None)
        why = "—" if top is None else (f"{'same' if top == above else _one_line(drivers[top][0], 60):<62}"
                                       f"{_rs(drivers[top][1], signed=True)}/tola")
        rows.append(f"  {v['horizon'].title():<8}{v['call']:<5}{fmt_pct(v['chances'][v['call']]):<6}{why}")
        above = top
    return rows


def _would_change(view: Mapping[str, Any], action: str) -> list[str]:
    """The first two distinct what_would_change items, from the horizon the trade leans on (BUY: the first called up,
    SELL: down; else days)."""
    vs = view["views"]
    i = next((k for k, v in enumerate(vs) if v["call"] == {"BUY": "up", "SELL": "down"}.get(action)), 0)
    return list(dict.fromkeys(_one_line(w, 300) for v in vs[i:] + vs[:i] for w in v["what_would_change"]))[:2]


def _risk(book: Book, levels: Sequence[Mapping[str, Any]]) -> list[str]:
    """While tolas are held: the result if the highest SELL level below the TT-bar buy is hit, and the break-even."""
    exits = [dec(lv["price"]) for lv in levels if lv["action"] == "SELL" and lv["crosses"] == "below"]
    worst = (f"Worst case {_rs(book.unrealised(max(exits)), signed=True)} (if the exit at {_rs(max(exits))} is hit)."
             if exits else "No exit level set; the loss is open.")
    return ["", "RISK ON THIS TRADE", worst, f"Break-even: TT-bar buy price {_rs(book.average_cost())}."]


def _account(a: Mapping[str, Any]) -> list[str]:
    """ledger.summary() as rows; no net worth without a sound TT-bar buy."""
    book = a["book"]
    rows = [("Cash", _rs(book.cash)), ("Gold", _tolas(book.tolas) + f" (cost {_rs(book.cost)})" * bool(book.tolas)),
            ("Net worth", "not available (the TT-bar buy at the cutoff is missing, failed or suspect)"
             if a["tt_buy"] is None else f"{_rs(a['net_worth'])}   (P&L {_rs(a['pnl'], signed=True)})")]
    if a.get("hold"):
        n, value = a["hold"]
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


LEVEL_FIRST = {"up": "resistance first", "flat": "neither", "down": "support first"}   # technicals' chances


def _calls(r: Mapping[str, Any]) -> str:
    """'days up 60% · weeks up 60% · months up 60%'; technicals' which of its levels comes first."""
    lv = r["extensions"].get(LEVELS)
    return horizons_line(r) if lv is None else "no chart levels found" if not (lv["support"] or lv["resistance"]) \
        else " · ".join(f"{v['horizon']} {LEVEL_FIRST[v['call']]} {fmt_pct(v['chances'][v['call']])}"
                        for v in r["views"])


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


def _critic(views: Sequence[Mapping[str, Any]], critiques: Sequence[Mapping[str, Any]]) -> str:
    """'Critic: 3 objections, 1 accepted; rejected: a missed driver (major).' By each objection's latest answer: a
    rejected major leaves the decision contested; a rejected blocking one counts in the last final only."""
    finals = [v["extensions"][SIGNALS]["answers"] for v in views if v.get("opinion_stage") == "final"]
    objections = {f["finding_id"]: f["extensions"][OBJECTION] for c in critiques for f in c["findings"]}
    verdict, last = {a["objection"]: a["verdict"] for f in finals for a in f}, {a["objection"] for a in finals[-1]}
    rejected = dict.fromkeys(f"{CHECK_NAMES[o['check']]} ({o['severity']})" for k, o in objections.items()
                             if verdict.get(k) == "reject" and (o["severity"] == "major" or
                                                                o["severity"] == "blocking" and k in last))
    return (f"Critic: {len(objections)} objection{'s' * (len(objections) != 1)}, "
            f"{sum(verdict.get(k) == 'accept' for k in objections)} accepted"
            + (f"; rejected: {', '.join(rejected)}" if rejected else "") + ".")


def run_message(*, decision: Mapping[str, Any], views: Sequence[Mapping[str, Any]],
                critiques: Sequence[Mapping[str, Any]], prices: Sequence[PriceQuote], account: Mapping[str, Any],
                slot: str, clock: Clock, web: Sequence[Mapping[str, Any]] = (), news: Sequence[NewsItem] = (),
                trigger: Mapping | None = None, score: str | None = None,
                specialists: Sequence[tuple[str, Mapping | None]] = (), cited: Sequence[NewsItem] = (),
                weekly: Sequence[str] = (), tool_requests: Sequence[tuple[str, Mapping[str, Any]]] = ()
                ) -> Notification:
    """The subject line, then the decision, why, the levels, the outlook, what would change its mind, the risk while
    tolas are held, the account, the score once views are scored, and the footer: prices, sources, critic. With
    specialists on, their points of view follow the outlook (cited: the stored items their target lines cite); the
    week's first review adds their keep-or-drop lines (weekly), and a run's new tool requests (specialist, finding)
    come last.
    views and critiques: the run's, in order; account: ledger.summary() after the decision."""
    d, f, n, book = decision, decision["fill"], decision["tolas"], account["book"]
    final, tt = views[-1], {q.side: q for q in prices if q.name == TT_SERIES}
    if d["action"] == "BUY":
        each = f"{_rs(f['price'])} + {_rs(f['packing_per_tola'])} packing"
        did = f"Bought {_tolas(n)}: {each if n == 1 else f'{n} × ({each})'} = {_rs(f['amount'])}."
    elif f:
        did = f"Sold {_tolas(n)} at {_rs(f['price'])} = {_rs(f['amount'])}."
    else:
        did = f"Hold {_tolas(book.tolas)}." if book.tolas else "Hold, stay in cash."
    head = f"{d['action']} {_tolas(n)} at {_rs(f['price'])}" if f else f"HOLD · TT-bar {_rs(tt['sell'].value)}"
    lines = [f"{'EVENT · ' * bool(trigger)}{head} · {_at(d['as_of'] if trigger else slot)} · paper", "", "DECISION",
             did] + (["Started by " + ("you." if events.OWNER in trigger["items"] else "the hourly check: " + "; ".join(
                         i["text"] for i in trigger["items"]))] if trigger else [])
    lines += ["", "WHY"] + [f"- {_one_line(x, 300)}" for x in sentences(d["reason"])[:2]]
    if levels := final["extensions"][SIGNALS]["levels"]:
        lines += ["", "YOUR PRICE LEVELS (signals for you; the system never acts on them)"] + [
            _level(lv, book.tolas) for lv in levels]
    lines += [""] + _outlook(final) + (_points_of_view(specialists, cited) if specialists else [])
    if change := _would_change(final, d["action"]):
        lines += ["", "WOULD CHANGE ITS MIND", *(f"- {c}" for c in change)]
    scored = [f"Score: {score}"] * bool(score) + list(weekly)
    lines += (_risk(book, levels) if book.tolas else []) + _account(account) + ([""] + scored) * bool(scored)
    lines += (["", "TOOL REQUESTS (to have one built, send its id to your developer; nothing runs until then)"]
              + [f"  {n} asks for {x['name']} ({f['finding_id']}): {_one_line(x['purpose'], 160)}"
                 for n, f in tool_requests for x in [f["extensions"][TOOL_REQUEST]]]) * bool(tool_requests)
    sell, buy = tt["sell"], tt.get("buy")
    lines += ["", FOOTER, f"Prices: {source_name(registries(), sell.source_id)}, {_at(sell.observed_at, exact=True)} "
                          f"(sell {_rs(sell.value).removeprefix('Rs ')} / buy "
                          f"{_rs(buy.value).removeprefix('Rs ') if buy else 'not available'}).",
              f"Sources: {_sources(web, news)}.", f"{_critic(views, critiques)} {DISCLAIMER}"]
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


def gate_report(conditions: Sequence[tuple[str, bool, str]], *, clock: Clock) -> Notification:
    """Gate G (plan §3.8): each condition met or not, with its numbers; the owner decides go or no-go."""
    met = sum(ok for _, ok, _ in conditions)
    text = [f"Gate G: {met} of {len(conditions)} conditions met ({_at(to_utc_str(clock.now()))})", ""] + [
        f"- {name}: {'met' if ok else 'not met'}. {why.removeprefix('Critic: ')}" for name, ok, why in conditions] + [
        "", f"Brier: 0 perfect, 2 worst, lower is better. Skill: above 0 beats past frequencies alone. {CAVEAT}",
        "Go switches the specialists on (Stage 4: news and voices, 2 live weeks); no-go stays on Phase 2. Your call.",
        DISCLAIMER]
    return _notification("report", text, clock, dedupe_key=None)
