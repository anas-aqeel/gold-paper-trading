"""The owner's dashboard (plan §3.17): GET JSON built by code from the store (read-only), one static page, and POST
/api/control, which only spools a checked request for `goldpaper control apply`. Every request must name this
server's own host (no DNS rebinding); a control also needs its own origin and the page's per-process token. Model
text goes out as text; the page escapes it. What the owner reads is in plain words: no tool, check or model ids."""

from __future__ import annotations

import json
import re
import secrets
import subprocess
import sys
import threading
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from goldpaper import units
from goldpaper.agent.budget import BudgetGovernor
from goldpaper.config import ROLES, Settings
from goldpaper.contracts import Registries, dec
from goldpaper.data.checks import SILVER_LOCAL, SILVER_WORLD
from goldpaper.decision import events, ledger, scoreboard
from goldpaper.ids import new_id
from goldpaper.knowledge import analysis as an, cases, reports as rp
from goldpaper.knowledge.gate import readable, record_gate
from goldpaper.ops import control, health
from goldpaper.output import compose
from goldpaper.records.write_tools import (DIGEST, DRIVER, FINDING, LEVELS, OBJECTION, SIGNALS, cited, plan_words,
                                           premium_words, short_day, trade, trail)
from goldpaper.timeutil import Clock, MarketCalendar, karachi_date, parse_utc, to_utc_str
from goldpaper.types import Cutoff, RunState

PAGE = Path(__file__).with_name("dashboard.html")
TIMERS = {"goldpaper-run-daily.timer": "Next run", "goldpaper-check.timer": "Next hourly check",
          "goldpaper-health.timer": "Next health check", "goldpaper-verify-chain.timer": "Next records check"}
DAYS, RUNS_SHOWN = 90, 40
STATUS = {"decided": "done", "failed": "stopped", "aborted": "stopped", "skipped_owner": "skipped by you",
          "skipped_holiday": "not a run day", "started": "running", "checked": "checked",
          "reviewed": "reviewed"}   # else: no decision
CHECKS = {"preflight": "Ready to start", "chain": "Records intact", "data": "Prices and news",
          "budget": "Claude use", "specialists": "Specialists chosen"}
PROBLEMS = (   # each group's words in the refusals, earlier wordings too
    ("number without a source", r"no answer, page, record or brief|nor in any tool answer|in no brief, tool answer"),
    ("citation not read", r"which you have not read|did not show|has not seen"),
    ("made-up tool", r"not a tool of this session"))
USE = {"quick_check": "Hourly quick checks"}   # by session; every other session's: "Runs" (specialist passes too)
HEALTH = {"disk_free": "Disk space", "clock_offset": "Clock", "backup_age": "Last backup",
          "chain_verified": "Records verified", "token_expiry_days": "Claude login", "writer_alive": "Record keeper",
          "notify_delivery": "Email delivery", "stuck_runs": "Runs finishing"}
FEEDS = {"app_business": "APP business", "app_gold_history": "APP gold rate history",
         "app_interbank": "APP interbank USD/PKR", "bbc_world": "BBC World", "brecorder_latest": "Business Recorder",
         "brecorder_markets": "Business Recorder markets", "brecorder_print": "Business Recorder print",
         "bundesbank_usdpkr": "Bundesbank USD/PKR history", "cftc_gold": "CFTC positioning",
         "cpm_substack": "CPM Group", "dawn_business": "Dawn business", "ecb_rates": "ECB dollar rates",
         "fed_monetary": "Federal Reserve", "gdelt": "GDELT world news", "gold_api_xau": "World gold price",
         "gold_api_history": "World gold history", "gold_api_xag": "World silver price",
         "gold_api_xag_history": "World silver history", "ing_think": "ING Think", "kalshi_fed": "Kalshi Fed odds",
         "kalshi_gold": "Kalshi gold odds", "kitco_news": "Kitco news", "kitco_podcast": "Kitco podcast",
         "kitco_spot": "Kitco spot", "lbma_survey": "LBMA survey", "live_gold_rate": "TT-bar board (pakgold.net)",
         "marc_to_market": "Marc Chandler", "nbp_gold": "NBP gold history", "pakgold_silver": "Silver board "
         "(pakgold.net)", "robin_brooks": "Robin Brooks",
         "sarafa_card": "Karachi sarafa card", "saxo_hansen": "Saxo (Ole Hansen)",
         "treasury_nominal": "US Treasury yields", "treasury_real": "US real yields",
         "tribune_business": "Tribune business", "zeal_essays": "Adam Hamilton"}


def next_fires() -> dict[str, str | None]:
    """Each timer's next start (UTC) as systemd has it; empty where systemctl cannot say."""
    try:
        out = subprocess.run(["systemctl", "show", "--timestamp=utc", "-p", "Id,NextElapseUSecRealtime", *TIMERS],
                             capture_output=True, text=True, timeout=5, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    shown = [dict(x.split("=", 1) for x in block.splitlines() if "=" in x) for block in out.strip().split("\n\n")]
    return {s["Id"]: to_utc_str(datetime.strptime(t, "%a %Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc))
            if (t := s.get("NextElapseUSecRealtime")) else None for s in shown if "Id" in s}


@dataclass
class Desk:
    """What every view reads: the store (read-only) at the clock's now."""
    settings: Settings
    store: Any
    clock: Clock
    registries: Registries
    calendar: MarketCalendar
    timers: Callable[[], dict] = field(default=next_fires)

    def state(self) -> RunState:
        """Now, as the latest run saw prices: one read before its collection began is old ('failed')."""
        now, rid = self.clock.now(), new_id("run", self.clock.now())
        slot = max((r.scheduled_for for r in self.store.runs(since=to_utc_str(now - timedelta(days=7)))
                    if r.kind in ("daily", "event") and not r.status.startswith("skipped")), default=to_utc_str(now))
        return RunState(cutoff=Cutoff(run_id=rid, root_run_id=rid, mode=self.settings.mode, as_of=to_utc_str(now),
                                      slot=slot))


def _since(d: Desk, days: int) -> str:
    return to_utc_str(d.clock.now() - timedelta(days=days))


def _series(d: Desk, st: RunState, name: str) -> list[dict]:
    day = karachi_date(_since(d, DAYS))
    return [{"day": p.day.isoformat(), "value": p.value} for p in an.points(d.store, st.cutoff, name)
            if p.day >= day and not p.monthly]


def _agents(d: Desk) -> list[str]:
    """The specialists (agent cards but the predictor's and the critic's)."""
    return [p["name"] for p in d.registries.raw["producers"]["producers"] if p["kind"] == "agent"
            and p["name"] not in ROLES]


def _specialists(d: Desk, st: RunState) -> list[dict]:
    out = []
    for name in _agents(d):
        if good := rp.good_reports(d.store, st.cutoff, name):
            b = good[-1].body
            lv = b["extensions"].get(LEVELS)
            out.append({"name": name, "as_of": b["as_of"], "report_id": b["report_id"], "summary": b["summary"],
                        "pass": b["continuity"]["pass"], "levels": lv and compose.chart_levels(lv),
                        "views": [{"horizon": v["horizon"], "chances": v["chances"], "likely": compose.likely(v)}
                                  for v in b.get("views") or ()]})
    return out


def _view(d: Desk, v: dict) -> dict:
    """A stored final view as the pages show it: the call (its test in words), the plan, levels, the trade weighed,
    horizons in words, drivers, wake-ups."""
    s = v["extensions"][SIGNALS]
    return {"stage": v["opinion_stage"], "as_of": v["as_of"], "no_level": s.get("no_level"),
            "biggest_risk": s.get("biggest_risk"),
            "thesis": (t := s.get("thesis")) and t | {"test_words": events.watch_words(d.registries, t["test"])},
            "plan_summary": s.get("plan_summary"),
            "levels": [lv | {"premium_line": (pc := lv.get("premium_check")) and premium_words(pc),
                             "plan_line": plan_words(lv)}
                       for lv in s["levels"]],
            "changed": s.get("changed"), "proposed": s["proposed"], "long_view": s["long_view"]["text"],
            "horizons": [{k: h.get(k, []) for k in ("horizon", "chances", "call", "what_would_change", "counterpoints")}
                         | {"likely": compose.likely(h)} for h in v["views"]],
            "drivers": [{"title": f["title"], "statement": f["statement"], **f["extensions"][DRIVER]}
                        for f in v["findings"] if f["type"] == "driver"],
            "wake_ups": [{"words": events.wake_words(d.registries, w), "reason": w["reason"],
                          "expires_at": w["expires_at"], "kind": w["kind"]} for w in s.get("wake_ups", ())]}


def now(d: Desk) -> dict:
    """The latest decision, its final view, the critic's line, each specialist's latest view and the open cases."""
    st = d.state()
    decisions = ledger.decisions(d.store, st.cutoff)
    out: dict = {"as_of": st.cutoff.as_of, "decision": None, "view": None, "critic": None,
                 "specialists": _specialists(d, st), "cases": [
                     {k: r[k] for k in ("label", "owner", "title", "status")} | {"facts": cases.facts(r)}
                     for r in cases.rows(d.store, st, d.settings.rules.packing_per_tola_pkr)]}
    if not decisions:
        return out
    rec = decisions[-1]
    mine = [r.body for r in d.store.records("report", root_run_id=rec.run.root_run_id)]
    views, critiques = ([b for b in mine if b["producer"]["name"] == who] for who in ("predictor", "critic"))
    head, do = compose.headline(rec.body, views[-1]["extensions"][SIGNALS].get("plan_summary") if views else None)
    out["decision"] = {"head": head, "do": do, "trade": trade(rec.body), "reason": rec.body["reason"],
                       "as_of": rec.as_of, "run_id": rec.run.run_id, "contested": bool(rec.body.get("contested"))}
    if views:
        out["view"] = _view(d, views[-1])
        out["critic"] = {"line": compose.critic_line(views, critiques), "objections": sum(
            OBJECTION in f["extensions"] for c in critiques for f in c["findings"])}
    return out | _plain(d, st, rec, views[-1] if views else None)


def _gap_words(gap: Decimal, costs: Decimal) -> str:
    """The account against the starting cash in plain words: the buying costs (packing and the TT-bar's gap at today's
    prices) and what the price has since gained or lost."""
    if gap <= 0:
        return f"{rp.fmt_rs(-gap)} above the start." if gap else "Just as at the start."
    move = costs - gap
    return (f"{rp.fmt_rs(gap)} below the start: buying cost {rp.fmt_rs(costs)} (packing and the dealer's gap), and the "
            "price has since " + (f"gained {rp.fmt_rs(move)}." if move > 0 else f"lost {rp.fmt_rs(-move)}." if move
                                  else "not moved."))


def _plain(d: Desk, st: RunState, rec: Any, view: dict | None) -> dict:
    """The simple Now page (Stage 16, the owner's mockup): what we did and the plan's progress, the reasons and the
    biggest risk, the dates to watch (the playbook, then each BUY level's deadline), our view in words, the prices,
    the account in plain words and what we watch, all from stored records; a date already past is left out."""
    rules, s, at = d.settings.rules, view["extensions"][SIGNALS] if view else {}, to_utc_str(d.clock.now())
    buys = [lv for lv in s.get("levels", ()) if lv["action"] == "BUY"]
    _, cur, mine = ledger.period(d.store, st.cutoff, rules)   # the current test period's book (Stage 17)
    bought = sum(r.body["tolas"] for r in mine if r.body["action"] == "BUY"   # in this period, under the goal
                 and karachi_date(r.as_of).isoformat() >= rules.goal_since)
    tt = {x: rp.readable_latest(d.store, st, rp.TT_SERIES, x) for x in ("sell", "buy")}
    world, week = rp.readable_latest(d.store, st, rp.WORLD_SERIES, "spot"), an.premium_week(d.store, st.cutoff)
    book = ledger.book_of(mine, cur)
    worth = tt["buy"] and book.cash + book.tolas * dec(tt["buy"].value)
    gap = worth is not None and cur.start_cash_pkr - worth
    costs = tt["buy"] and book.tolas * (dec(tt["sell"].value) - dec(tt["buy"].value) + rules.packing_per_tola_pkr)
    t = s.get("thesis")
    return {
        "next_run": next((n["at"] for n in schedule(d)["next"] if not n["skipped"]), None),
        "did": {k: rec.body[k] for k in ("action", "tolas", "fill")} | {"plan": s.get("plan_summary")},
        "progress": {"bought": bought, "to_go": sum(lv["tolas"] for lv in buys)},
        "why_lines": s.get("why_lines", []), "biggest_risk": s.get("biggest_risk"),
        "dates": [{"at": x["at"], "name": x["event"] if isinstance(x["event"], str) else x["event"]["name"],
                   "branches": sorted(x["branches"], key=lambda b: -dec(b.get("chance", 0)))}   # more likely first
                  for x in sorted(s.get("playbook", ()), key=lambda x: x["at"])
                  if x["at"] > at] + [
            {"day": lv["deadline"], "name": "Our deadline", "branches": [{"when": "Not bought yet", "gold": None,
             "we_do": f"If {rp.fmt_rs(lv['price'])} isn't reached: "
             + (f"we buy {lv['fallback']['tolas']} tola{'s' * (lv['fallback']['tolas'] != 1)} at the market price. "
                "No more waiting." if lv["fallback"]["action"] == "buy" else
                f"we don't buy then ({lv.get('fallback_why', '')}).")}]}
            for lv in sorted(buys, key=lambda lv: lv["deadline"])
            if lv.get("deadline", "") >= karachi_date(at).isoformat()],
        "outlook": t and {"call": t["call"], "confidence": t["confidence"], "wrong_if": t["wrong_if"], "by": t["by"],
                          **{h["horizon"]: compose.likely(h) for h in view["views"]}},   # as the email says
        "price": {"pay": tt["sell"] and tt["sell"].value, "get": tt["buy"] and tt["buy"].value,
                  "world": world and world.value, "usual_pct": week and week["median"],
                  "premium_pct": tt["buy"] and tt["buy"].extra.get("checks", {}).get("parity_gap_pct")},
        "money": {"tolas": book.tolas, "cash": book.cash, "worth": worth,
                  "line": None if worth is None else _gap_words(gap, costs), "period": ledger.period_words(
                      ledger.periods(d.store, rules, st.cutoff)[-1], ledger.headline(d.store, st.cutoff, rules))},
        "watch": [{"dir": "down" if lv["crosses"] == "below" else "up", "words": f"The price {'drops' if lv['crosses']
                   == 'below' else 'rises'} to {rp.fmt_rs(lv['price'])} (our buy point)"} for lv in buys] + [
            {"dir": {"lt": "down", "le": "down", "gt": "up", "ge": "up"}.get(w["condition"].get("test", {}).get("op")),
             "words": events.wake_words(d.registries, w)} for w in s.get("wake_ups", ())   # a buy point once
            if dec(w["condition"].get("test", {}).get("threshold", "-1")) not in {dec(lv["price"]) for lv in buys}]}


def account(d: Desk) -> dict:
    """Cash, tolas, average cost, net worth, P&L, buy-and-hold, the timing score, the trades and a daily series of
    gains, ours and buy-and-hold's (cash put in is never one)."""
    st = d.state()
    s = ledger.summary(st, d.store, d.settings.rules)
    cur, rules, decisions = ledger.period(d.store, st.cutoff, d.settings.rules)   # the current test period's
    book, worth, hold = s["book"], s.get("net_worth"), s.get("hold")
    first = decisions and karachi_date(decisions[0].as_of)
    series = []
    for p in an.points(d.store, st.cutoff, "tt_bar_buy") if first else ():
        if p.day >= first:   # cash added later is cash in both and put in: no gain
            mine = [r for r in decisions if karachi_date(r.as_of) <= p.day]
            b, h = ledger.book_of(mine, rules), ledger.hold(cur, mine, None, p.value, rules)
            series.append({"day": p.day.isoformat(), "gain": b.realised + b.unrealised(p.value),
                           "hold": h and h[1] - rules.start_cash_pkr})
    return {"start": rules.start_cash_pkr, "cash": book.cash, "tolas": book.tolas, "average_cost": book.average_cost(),
            "realised": book.realised, "tt_buy": s["tt_buy"], "net_worth": worth, "pnl": s.get("pnl"),
            "pnl_pct": (s["pnl"] / rules.start_cash_pkr * 100).quantize(Decimal("0.01")) if worth is not None else None,
            "hold": hold and {"tolas": hold[0], "value": hold[1]},
            "since": decisions[0].as_of if decisions else None, "series": series,
            "timing": ledger.timing(d.store, st.cutoff, rules),
            "scorecard": scoreboard.scorecard(d.store, st.cutoff, d.settings.rules, s),
            "trades": [{"as_of": r.as_of, "trade": trade(r.body), "price": r.body["fill"]["price"],
                        "amount": r.body["fill"]["amount"]} for r in decisions if r.body["action"] != "HOLD"]}


def prices(d: Desk) -> dict:
    """The TT-bar buy and sell, world gold, parity and the open-market dollar by day; each price now, with the local
    ones' premium over parity; silver."""
    st = d.state()
    fx = {side: dict(an.day_closes(d.store, st.cutoff, rp.FX_SERIES, side, _since(d, DAYS), usable=True))
          for side in ("buy", "sell")}
    parity = _series(d, st, "parity")
    par = parity[-1]["value"] if parity else None
    quotes = [{"label": rp.series_label(name, side), "name": name, "side": side, "value": q.value, "unit": q.unit,
               "observed_at": q.observed_at, "status": q.status,
               "premium_pct": (dec(q.value) / par * 100 - 100).quantize(Decimal("0.1"))
               if par and q.unit == "PKR/tola" else None}
              for name, side, _, q in rp.readable_quotes(st, d.store, registries=d.registries) if q]
    return {"tt_buy": _series(d, st, "tt_bar_buy"), "tt_sell": _series(d, st, "tt_bar_sell"),
            "world": _series(d, st, "world"), "parity": parity, "now": quotes,
            "usd_pkr": [{"day": day.isoformat(), "value": units.fx_mid(o.value, fx["sell"][day].value)}
                        for day, o in fx["buy"].items() if day in fx["sell"]], "silver": _silver(d, st)}


def _silver(d: Desk, st: RunState) -> dict:
    """Silver, the dashboard's only (30 Nov 2026): world silver, pakgold's TT-bar and 999 boards a tola and a kg, the
    TT-bar sell's premium over parity at the open-market dollar mid, the gold/silver ratio and world silver by day;
    None where nothing usable is stored."""
    def last(name: str, side: str) -> Any:
        return rp.readable_latest(d.store, st, name, side, usable=True)
    world, gold, buy, sell = last(*SILVER_WORLD), last(rp.WORLD_SERIES, "spot"), *(last(rp.FX_SERIES, s)
                                                                                    for s in ("buy", "sell"))
    par = world and buy and sell and units.parity(world.value, units.fx_mid(buy.value, sell.value))
    tt = last(SILVER_LOCAL[0], "sell")
    return {"world": world and world.value, "at": tt and tt.observed_at,
            "boards": {name.split(".")[3]: {side: o and {"tola": o.value, "kg": units.convert_units(
                o.value, "tola", "kg", "price_per_unit").quantize(Decimal(1))} for side in ("sell", "buy")
                for o in [last(name, side)]} for name in SILVER_LOCAL},
            "premium_pct": par and tt and (dec(tt.value) / par * 100 - 100).quantize(Decimal("0.1")),
            "ratio": gold and world and (dec(gold.value) / dec(world.value)).quantize(Decimal("0.1")),
            "history": [{"day": day.isoformat(), "value": o.value} for day, o in an.day_closes(
                d.store, st.cutoff, *SILVER_WORLD, _since(d, DAYS), usable=True)]}


def _cost(evs: list) -> Decimal | None:   # JSON: a Decimal string
    costs = [Decimal(str(c)) for e in evs if e.type == "session_end"
             if (c := e.data.get("total_cost_usd_estimate")) is not None]
    return sum(costs) if costs else None


def _minutes(start: str | None, end: str | None) -> Decimal | None:
    return start and end and (Decimal((parse_utc(end) - parse_utc(start)).total_seconds()) / 60).quantize(
        Decimal("0.1"))


def _said(d: Desk) -> dict[str, str]:
    """Each decision in the email's words (Wait, Buy 2 tolas now...), by its root run."""
    return {r.run.root_run_id: compose.headline(r.body)[0].capitalize()
            for r in ledger.decisions(d.store, d.state().cutoff)}


def runs(d: Desk) -> list[dict]:
    """The latest runs, newest first: done or not, the decision, minutes, cost and how many specialists answered."""
    said, agents = _said(d), set(_agents(d))
    out = []
    for r in sorted(d.store.runs(since=_since(d, DAYS)), key=lambda r: r.as_of or "", reverse=True)[:RUNS_SHOWN]:
        evs = d.store.run_events(r.run_id)
        out.append({"run_id": r.run_id, "kind": r.kind, "scheduled_for": r.scheduled_for,
                    "status": STATUS.get(r.status, "no decision"), "reason": r.reason, "attempt": r.attempt,
                    "decision": said.get(r.root_run_id), "minutes": _minutes(r.started_at, r.finished_at),
                    "cost_usd": _cost(evs),
                    "specialists": len({e.actor for e in evs if e.type == "report" and e.actor in agents})})
    return out


def _problems(refusals: list) -> dict[str, int]:
    """Refused items in plain groups: a number without a source, a citation not read, a made-up tool, other."""
    texts = [t for e in refusals for t in [p.get("message", "") for p in e.data.get("errors") or ()]
             or [str(e.data.get("reason", ""))]]
    return dict(Counter(next((k for k, words in PROBLEMS if re.search(words, t)), "other") for t in texts))


def run(d: Desk, run_id: str) -> dict | None:
    """Inside one run, in plain words: its checks, each session and specialist pass (minutes, articles and web pages
    read, problems refused), the problems by group, the critique's objections and their answers, the decision and the
    cost; None for no such run."""
    r = next((x for x in d.store.runs() if x.run_id == run_id), None)
    if r is None:
        return None
    evs, agents = d.store.run_events(run_id), set(_agents(d))

    def part(who: str | None, start: int, end: int) -> dict:   # a pass's events, or a session's but its passes'
        mine = [e for e in evs if start <= e.seq <= end and (e.actor == who if who else e.actor not in agents)]
        return {"articles": sum(e.type == "tool_call" and e.data.get("tool") == "read_news" for e in mine),
                "web": sum(e.type == "web" for e in mine), "problems": sum(e.type == "refusal" for e in mine)}
    sessions = []
    for s in (e for e in evs if e.type == "session_start"):
        end = next((e for e in evs if e.type == "session_end" and e.data.get("session") == s.data.get("session")
                    and e.data.get("n") == s.data.get("n") and e.seq > s.seq), None)
        x = end.data if end else {}
        last = end or evs[-1]   # the time it took, not its allowance
        sessions.append({"session": s.data.get("session"), "started_at": s.ts, "minutes": _minutes(s.ts, last.ts),
                         "ok": x.get("ok"), "cost_usd": _cost([end] if end else []), **part(None, s.seq, last.seq)})
    passes = []
    for e in (e for e in evs if e.type == "report" and e.actor in agents):
        first = next((x for x in evs if x.actor == e.actor and x.seq < e.seq), e)
        passes.append({"specialist": e.actor, "pass": e.data.get("pass"), "status": e.data.get("status", "done"),
                       "minutes": _minutes(first.ts, e.ts), **part(e.actor, first.seq, e.seq)})
    mine = [x.body for x in d.store.records("report", root_run_id=r.root_run_id)]
    answers = {a["objection"]: a for v in mine if v.get("opinion_stage") == "final"
               for a in v["extensions"][SIGNALS]["answers"]}
    decision = next((x.body for x in d.store.records("decision", root_run_id=r.root_run_id)), None)
    checks = [{"check": CHECKS.get(e.data.get("check"), "A check"), "ok": e.data.get("ok"),
               "reasons": e.data.get("reasons") or ([e.data["reason"]] if e.data.get("reason") else [])}
              for e in evs if e.type == "precheck"]
    return {"run_id": run_id, "kind": r.kind, "scheduled_for": r.scheduled_for, "started_at": r.started_at,
            "finished_at": r.finished_at, "status": STATUS.get(r.status, "no decision"), "reason": r.reason,
            "checks": checks, "sessions": sessions, "passes": passes, "cost_usd": _cost(evs),
            "problems": _problems([e for e in evs if e.type == "refusal"]),
            "objections": [{"severity": f["extensions"][OBJECTION].get("severity"), "title": f["title"],
                            "statement": f["statement"], "answer": answers.get(f["finding_id"], {}).get("verdict"),
                            "answer_reason": answers.get(f["finding_id"], {}).get("reason")}
                           for b in mine if b["producer"]["name"] == "critic" for f in b["findings"]
                           if OBJECTION in f["extensions"]],
            "decision": decision and {"said": _said(d).get(r.root_run_id), "reason": decision["reason"],
                                      "fill": decision["fill"]},
            "reviews": [{k: b.get(k) for k in ("pass", "as_of", "judgement", "why", "conclusion", "what_changed")}
                        | {"missed": [x["id"] for x in b.get("missed", ())]} for b in _reviews(d)
                        if b["reviewed"]["root_run_id"] == r.root_run_id]}


def _reviews(d: Desk) -> list[dict]:
    """Every review pass readable now (Stage 17), oldest first."""
    run = d.state().cutoff.gate_run()
    return [x.body for x in d.store.records("review") if readable(record_gate(x), run)]


def _prices_at(d: Desk, st: RunState) -> dict:
    """The brief's readings at the cutoff: world gold, its rupee price (parity's sum with the open-market mid), the
    TT-bar buy and sell, and the buy's premium over that price."""
    q = {(n, s): x for n, s, _, x in rp.readable_quotes(st, d.store, registries=d.registries) if x}
    world, tt, fx = q.get(an.SERIES["world"]), {s: q.get((rp.TT_SERIES, s)) for s in ("buy", "sell")}, [
        q.get((rp.FX_SERIES, s)) for s in ("buy", "sell")]
    mid = units.fx_mid(fx[0].value, fx[1].value) if all(fx) else None
    par = units.parity(world.value, mid).quantize(Decimal(1)) if world and mid else None
    gap = dec(tt["buy"].value) - par if par and tt["buy"] else None
    return {"world": world and {"value": world.value, "observed_at": world.observed_at,
                                "source": rp.source_name(d.registries, world.source_id)},
            "mid": mid and mid.quantize(Decimal("0.01")), "parity": par,
            "tt": {s: x and {"value": x.value, "observed_at": x.observed_at, "closed": "market_closed" in x.flags}
                   for s, x in tt.items()},
            "premium": gap, "premium_pct": None if gap is None else (gap / par * 100).quantize(Decimal("0.01"))}


def _trail(d: Desk, view: dict) -> list[str]:
    """Each level's trail (Stage 15) over the final views up to this one, by its set_on and first_price: 'Rs 397,200
    set 19 Nov; moved to Rs 381,000 on 20 Nov, Rs 374,000 on 21 Nov; reached on 20 Nov.'; then each reason given since
    the oldest was set for lowering a level or skipping a fallback: 'Lowered on 20 Nov because: ...'."""
    finals = [r.body for r in d.store.records("report") if r.body["producer"]["name"] == "predictor"
              and r.body.get("opinion_stage") == "final" and r.body["as_of"] <= view["as_of"]]
    day = lambda at: short_day(karachi_date(at).isoformat())  # noqa: E731
    out = []
    for lv in view["extensions"][SIGNALS]["levels"]:
        key = trail(lv, view)
        seen = [(f["as_of"], x["price"]) for f in finals for x in f["extensions"][SIGNALS]["levels"]
                if trail(x, f) == key]
        moves = [f"{rp.fmt_rs(p)} on {day(at)}" for i, (at, p) in enumerate(seen) if i and p != seen[i - 1][1]]
        hits = [day(r["at"]) for f in finals for r in f["extensions"][SIGNALS].get("reached_since_last", ())
                if {k: r[k] for k in key} == key]
        out.append(f"{rp.fmt_rs(key['first_price'])} set {short_day(key['set_on'])}"
                   + "; moved to " * bool(moves) + ", ".join(moves) + "; reached on " * bool(hits) + ", ".join(hits)
                   + ".")
    start = min((trail(lv, view)["set_on"] for lv in view["extensions"][SIGNALS]["levels"]),
                default=karachi_date(view["as_of"]).isoformat())
    return out + [f"{word} on {day(f['as_of'])} because: {s[k]['text']}" for f in finals
                  if karachi_date(f["as_of"]).isoformat() >= start for s in [f["extensions"][SIGNALS]]
                  for k, word in (("lowered_because", "Lowered"), ("fallback_skipped", "Fallback skipped")) if k in s]


def report(d: Desk, run_id: str) -> dict | None:
    """The run's full report from what it stored (no model call): run()'s parts, then whether you started it, the
    prices at its cutoff, its final view and the draft's changed chances, the critic's line, each specialist Report it
    used (rp.specialist_firsts) with its open cases, the reasoning, and the sources: news items opened (read_news) or
    cited, pages fetched. Without a final view, why."""
    out = run(d, run_id)
    if out is None:
        return None
    r, evs, agents = next(x for x in d.store.runs() if x.run_id == run_id), d.store.run_events(run_id), set(_agents(d))
    mine = [x.body for x in d.store.records("report", root_run_id=r.root_run_id)]
    views, critiques = ([b for b in mine if b["producer"]["name"] == who] for who in ("predictor", "critic"))
    final, draft = (next((v for v in views[::-1] if v.get("opinion_stage") == k), None) for k in ("final", "draft"))
    reasoning = next((x.body for x in d.store.records("reasoning", root_run_id=r.root_run_id)[::-1]), None)
    decision = next((x.body for x in d.store.records("decision", root_run_id=r.root_run_id)), None)
    snap = decision and d.store.record(decision["snapshot_ref"]).body
    st = RunState(cutoff=Cutoff(run_id=r.run_id, root_run_id=r.root_run_id, mode=r.mode, as_of=r.as_of or
                                r.scheduled_for, slot=r.scheduled_for),
                  picks=next((e.data["picks"] for e in evs if e.type == "precheck" and "picks" in e.data), {}),
                  passes=[{"specialist": b["producer"]["name"], "report_id": b["report_id"],
                           "kind": "followup" if b["request"].get("question") else "first"}
                          for b in mine if b["producer"]["name"] in agents])
    open_cases = cases.rows(d.store, st, d.settings.rules.packing_per_tola_pkr)
    ids = [x["read"].get("item_id") for e in evs if e.type == "tool_call" for x in e.data.get("reads", ())] + (
        cited(final) if final else []) + [h for s in (reasoning or {}).get("scenarios", ()) for h in s["evidence"]] + [
        h for b in mine for f in b["findings"] for h in f["extensions"].get(FINDING, {}).get("evidence", ())]
    items = sorted((i for x in dict.fromkeys(ids) if x and x.startswith("nws_") and (i := rp.news_item(d.store, x))),
                   key=lambda i: i.published_at or i.first_stored_at or "", reverse=True)
    pages = dict.fromkeys(e.data.get("input") for e in evs if e.type == "web" and e.data.get("tool") == "WebFetch"
                          and not e.data.get("error"))
    return out | {
        "as_of": st.cutoff.as_of, "minutes": _minutes(r.started_at, r.finished_at),
        "by_owner": bool(snap) and events.OWNER in (snap.get("trigger") or {}).get("items", ()),
        "why": None if final else r.reason or "The run stored no final view.", "prices": _prices_at(d, st),
        "view": final and _view(d, final), "trail": final and _trail(d, final),
        "critic": final and compose.critic_line(views, critiques),
        "draft_changes": final and draft and [
            {"horizon": f["horizon"], "draft": v["chances"], "final": f["chances"]}
            for f, v in zip(final["views"], draft["views"]) if any(dec(x) != dec(v["chances"][k])
                                                                   for k, x in f["chances"].items())],
        "reasoning": reasoning and {k: reasoning[k] for k in ("scenarios", "premortem")},
        "specialists": [{"name": n, "pass": st.picks[n]["pass"], "as_of": b["as_of"], "status": b["status"],
                         "summary": b["summary"], "views": [{k: v[k] for k in ("horizon", "chances", "call")}
                                                            for v in b.get("views") or ()],
                         "findings": [{k: f[k] for k in ("title", "statement", "impact")} for f in b["findings"]
                                      if f.get("impact")],
                         "digest": [{"name": k, "text": x["text"]} for k, x in (b["extensions"].get(DIGEST) or {})
                                    .items() if x],
                         "levels": (lv := b["extensions"].get(LEVELS)) and compose.chart_levels(lv),
                         "cases": [{k: c[k] for k in ("label", "title", "status")} | {"facts": cases.facts(c)}
                                   for c in open_cases if c["owner"] == n]}
                        for n, rec in rp.specialist_firsts(d.store, st).items() if rec for b in [rec.body]],
        "sources": [{"publisher": rp.publisher(i, d.registries), "title": i.title, "at": i.published_at, "url": i.url}
                    for i in items] + [{"publisher": (u := urlsplit(x)).hostname, "title": None, "path": u.path,
                                        "url": x} for x in pages if x]}


def scores(d: Desk) -> dict:
    """The scoreboard's lines and the keep-or-drop progress."""
    s = scoreboard.compute(d.store, d.state().cutoff, d.settings.rules, d.calendar)
    return {k: s[k] for k in ("as_of", "scored", "open", "unresolved", "score", "critic", "weekly", "lines",
                              "first_view")} | {"keep_after": d.settings.rules.keep_min_pairs, "reviews": dict(
        Counter(b["conclusion"].replace("_", " ") for b in _reviews(d) if b["pass"] == "B"))}


def health_view(d: Desk) -> dict:
    """The health checks (backup, records, login, disk...), each active source's last fetch (working, paused by the
    site, error), the last hourly check, the week's use and the jobs' next starts, all by plain names."""
    since, feeds = _since(d, 7), []
    for f in (f for f in d.registries.feeds if f["status"] == "active"):
        last = (d.store.fetch_logs(feed_id=f["feed_id"], since=since) or [None])[-1]
        paused = (d.store.state("source", f["source_id"]) or {}).get("paused") or last and last.outcome in (
            "source_paused", "rate_limited")
        feeds.append({"name": FEEDS.get(f["feed_id"].removeprefix("feed_"), rp.source_name(d.registries,
                                                                                          f["source_id"])),
                      "last": last and last.started_at,
                      "status": "paused by the site" if paused else "not read this week" if not last else
                      "working" if last.outcome in ("ok", "not_modified") else "error"})
    gov, use = BudgetGovernor(store=d.store, writer=None, rules=d.settings.rules, clock=d.clock), Counter()
    for session, usd in gov.week_use("session").items():
        use[USE.get(session, "Runs")] += usd
    return {"checks": [{"name": HEALTH.get(h.name, "A check"), "ok": h.ok, "message": h.message}
                       for h in health.run_health(d.settings, store=d.store, clock=d.clock)],
            "feeds": feeds, "last_check": (d.store.state("event", "check") or {}).get("at"), "week_use_usd": dict(use),
            "timers": {TIMERS[t]: at for t, at in d.timers().items() if t in TIMERS}}


def schedule(d: Desk) -> dict:
    """The run times (and new ones waiting for their day), the next runs (a skipped one marked), paused or not, the
    live wake-ups and the owner's latest controls."""
    st, now = d.state(), d.clock.now()
    rules = control.scheduled(d.settings, now).rules
    skip, t, upcoming = (d.store.state("schedule", "skip") or {}).get("slot"), st.cutoff.as_of, []
    for _ in range(4):
        t = events.next_run(t, d.calendar, d.registries, rules)
        upcoming.append({"at": t, "skipped": t == skip})
    view, woken = rp.last_final(d.store, st.cutoff), (d.store.state("event", "check") or {})
    pending = rules.slots_on(karachi_date(now) + timedelta(days=1))
    return {"slots": list(rules.run_slots_pkt), "from_tomorrow": list(pending) if pending != rules.run_slots_pkt
            else None, "next": upcoming, "paused": BudgetGovernor(
                store=d.store, writer=None, rules=rules, clock=d.clock).stop_all_in_force(),
            "wake_ups": [{"words": events.wake_words(d.registries, w), "reason": w["reason"],
                          "expires_at": w["expires_at"], "fired": i in (woken.get("woken") or ())
                          and woken.get("wake_view") == view["report_id"]}
                         for i, w in enumerate(view["extensions"][SIGNALS].get("wake_ups", ()) if view else ())
                         if w["expires_at"] > st.cutoff.as_of],
            "controls": sorted(d.store.states("control").values(), key=lambda c: c.get("done_at", ""),
                               reverse=True)[:10]}


API: dict[str, Callable[[Desk], Any]] = {"now": now, "account": account, "prices": prices, "runs": runs,
                                         "scores": scores, "health": health_view, "schedule": schedule}


def handler(d: Desk, token: str) -> type[BaseHTTPRequestHandler]:
    """Requests must name this server ([dashboard] bind or url's host); a control also its origin and the token."""
    hosts = {d.settings.dashboard_bind} | ({urlsplit(d.settings.dashboard_url).netloc} if d.settings.dashboard_url
                                           else set())
    origins = {f"http://{h}" for h in hosts} | ({f"{(u := urlsplit(d.settings.dashboard_url)).scheme}://{u.netloc}"}
                                                if d.settings.dashboard_url else set())
    nonce, store = secrets.token_urlsafe(16), threading.Lock()   # one SQLite connection: one view at a time
    page = PAGE.read_text(encoding="utf-8").replace("{{TOKEN}}", token).replace("{{NONCE}}", nonce).encode("utf-8")
    csp = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline' https://fonts.googleapis.com; "
           "font-src https://fonts.gstatic.com; connect-src 'self'; img-src 'self' data:; base-uri 'none'; "
           "form-action 'none'; frame-ancestors 'none'")

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "goldpaper", ""

        def log_message(self, *args: Any) -> None:   # no request log: the journal keeps errors only
            pass

        def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(code)
            for k, v in {"Content-Type": ctype, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                         "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                         "Content-Security-Policy": csp}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj: Any) -> None:
            self._send(code, json.dumps(obj, default=str).encode("utf-8"))

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            name, _, rid = path.removeprefix("/api/").partition("/")
            rid, full = rid.removesuffix("/report"), rid.endswith("/report")   # a run's full report
            if self.headers.get("Host") not in hosts:
                return self._json(403, {"error": "Open the dashboard at its own address."})
            if path == "/":
                return self._send(200, page, "text/html; charset=utf-8")
            if not path.startswith("/api/") or name not in API or (rid and name != "runs"):
                return self._json(404, {"error": "Not found."})
            try:
                with store:
                    body = (report if full else run)(d, rid) if rid or full else API[name](d)
                self._json(200, body) if body is not None else self._json(404, {"error": "No such run."})
            except Exception as e:  # noqa: BLE001 - one view failing never takes the dashboard down
                print(f"dashboard: {name}: {type(e).__name__}: {e}", file=sys.stderr)
                self._json(500, {"error": "This view could not be built; the journal has the details."})

        def do_POST(self) -> None:
            n = int(size) if (size := self.headers.get("Content-Length", "")).isdigit() else 0
            if not 0 < n <= control.MAX_BYTES:
                return self._json(413, {"error": "The request is too large."})
            body = self.rfile.read(n)   # before any answer: a socket closed on unread bytes resets the sender
            if urlsplit(self.path).path != "/api/control":
                return self._json(404, {"error": "Not found."})
            if self.headers.get("Host") not in hosts or self.headers.get("Origin") not in origins or \
                    not secrets.compare_digest(self.headers.get("X-Goldpaper-Token", ""), token):
                return self._json(403, {"error": "Refused: reload the dashboard and try again."})
            try:
                rid = control.spool(Path(d.settings.data_dir) / "control" / "spool", json.loads(body), d.clock.now())
            except (ValueError, RecursionError) as e:   # not JSON, or the whitelist's plain words
                return self._json(400, {"error": str(e)})
            except OSError as e:
                print(f"dashboard: control: {type(e).__name__}: {e}", file=sys.stderr)
                return self._json(500, {"error": "The request could not be queued; the journal has the details."})
            self._json(202, {"request_id": rid, "status": "queued"})
    return Handler


def serve(d: Desk) -> None:
    host, _, port = d.settings.dashboard_bind.rpartition(":")
    ThreadingHTTPServer((host, int(port)), handler(d, secrets.token_urlsafe(32))).serve_forever()
