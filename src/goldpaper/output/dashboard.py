"""The owner's dashboard (plan §3.17): GET JSON built by code from the store (read-only), one static page, and POST
/api/control, which only spools a checked request for `goldpaper control apply`. Every request must name this
server's own host (no DNS rebinding); a control also needs its own origin and the page's per-process token. Model
text goes out as text; the page escapes it."""

from __future__ import annotations

import json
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
from goldpaper.config import Settings
from goldpaper.contracts import Registries, dec
from goldpaper.decision import events, ledger, scoreboard
from goldpaper.ids import new_id
from goldpaper.knowledge import analysis as an, reports as rp
from goldpaper.ops import control, health
from goldpaper.output import compose
from goldpaper.records.write_tools import DRIVER, LEVELS, OBJECTION, SIGNALS, trade
from goldpaper.timeutil import Clock, MarketCalendar, karachi_date, parse_utc, to_utc_str
from goldpaper.types import Cutoff, RunState

PAGE = Path(__file__).with_name("dashboard.html")
TIMERS = ("goldpaper-run-daily.timer", "goldpaper-check.timer", "goldpaper-health.timer",
          "goldpaper-verify-chain.timer")
DAYS, RUNS_SHOWN, MAX_POST = 90, 40, 4096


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
                    if r.kind in ("daily", "event")), default=to_utc_str(now))
        return RunState(cutoff=Cutoff(run_id=rid, root_run_id=rid, mode=self.settings.mode, as_of=to_utc_str(now),
                                      slot=slot))


def _since(d: Desk, days: int) -> str:
    return to_utc_str(d.clock.now() - timedelta(days=days))


def _series(d: Desk, st: RunState, name: str) -> list[dict]:
    day = karachi_date(_since(d, DAYS))
    return [{"day": p.day.isoformat(), "value": p.value} for p in an.points(d.store, st.cutoff, name)
            if p.day >= day and not p.monthly]


def _agents(d: Desk) -> list[str]:
    return [p["name"] for p in d.registries.raw["producers"]["producers"] if p["kind"] == "agent"]


def _specialists(d: Desk, st: RunState) -> list[dict]:
    out = []
    for name in _agents(d):
        if good := rp.good_reports(d.store, st.cutoff, name):
            b = good[-1].body
            out.append({"name": name, "as_of": b["as_of"], "report_id": b["report_id"], "summary": b["summary"],
                        "pass": b["continuity"]["pass"], "levels": b["extensions"].get(LEVELS),
                        "views": [{"horizon": v["horizon"], "chances": v["chances"]} for v in b.get("views") or ()]})
    return out


def now(d: Desk) -> dict:
    """The latest decision, its final view, the critic's line and each specialist's latest view."""
    st = d.state()
    decisions = ledger.decisions(d.store, st.cutoff)
    out: dict = {"as_of": st.cutoff.as_of, "decision": None, "view": None, "critic": None,
                 "specialists": _specialists(d, st)}
    if not decisions:
        return out
    rec = decisions[-1]
    mine = [r.body for r in d.store.records("report", root_run_id=rec.run.root_run_id)]
    views, critiques = ([b for b in mine if b["producer"]["name"] == who] for who in ("predictor", "critic"))
    head, do = compose.headline(rec.body, ledger.book_of(decisions, d.settings.rules).tolas)
    out["decision"] = {"head": head, "do": do, "trade": trade(rec.body), "reason": rec.body["reason"],
                       "as_of": rec.as_of, "run_id": rec.run.run_id, "contested": bool(rec.body.get("contested"))}
    if views:
        v, s = views[-1], views[-1]["extensions"][SIGNALS]
        out["view"] = {"stage": v["opinion_stage"], "as_of": v["as_of"], "levels": s["levels"],
                       "no_level": s.get("no_level"), "changed": s.get("changed"), "proposed": s["proposed"],
                       "long_view": s["long_view"]["text"],
                       "horizons": [{k: h[k] for k in ("horizon", "chances", "call", "what_would_change")}
                                    for h in v["views"]],
                       "drivers": [{"title": f["title"], "statement": f["statement"], **f["extensions"][DRIVER]}
                                   for f in v["findings"] if f["type"] == "driver"],
                       "wake_ups": [{"words": events.wake_words(d.registries, w), "reason": w["reason"],
                                     "expires_at": w["expires_at"], "kind": w["kind"]} for w in s.get("wake_ups", ())]}
        out["critic"] = {"line": compose.critic_line(views, critiques), "objections": sum(
            OBJECTION in f["extensions"] for c in critiques for f in c["findings"])}
    return out


def account(d: Desk) -> dict:
    """Cash, tolas, average cost, net worth and P&L against buy-and-hold, the trades and a daily net-worth series."""
    st, rules = d.state(), d.settings.rules
    s, decisions = ledger.summary(st, d.store, rules), ledger.decisions(d.store, st.cutoff)
    book, worth, hold = s["book"], s.get("net_worth"), s.get("hold")
    first = decisions and karachi_date(decisions[0].as_of)
    series = []
    for p in an.points(d.store, st.cutoff, "tt_bar_buy") if first else ():
        if p.day >= first:
            b = ledger.book_of([r for r in decisions if karachi_date(r.as_of) <= p.day], rules)
            series.append({"day": p.day.isoformat(), "net_worth": b.net_worth(p.value),
                           "hold": ledger.benchmark(s["first"], p.value, rules)[1] if s.get("first") else None})
    return {"start": rules.start_cash_pkr, "cash": book.cash, "tolas": book.tolas, "average_cost": book.average_cost(),
            "realised": book.realised, "tt_buy": s["tt_buy"], "net_worth": worth, "pnl": s.get("pnl"),
            "pnl_pct": (s["pnl"] / rules.start_cash_pkr * 100).quantize(Decimal("0.01")) if worth is not None else None,
            "hold": hold and {"tolas": hold[0], "value": hold[1], "first": s["first"]},
            "vs_hold": hold and worth - hold[1], "since": decisions[0].as_of if decisions else None, "series": series,
            "trades": [{"as_of": r.as_of, "trade": trade(r.body), "price": r.body["fill"]["price"],
                        "amount": r.body["fill"]["amount"]} for r in decisions if r.body["action"] != "HOLD"]}


def prices(d: Desk) -> dict:
    """The TT-bar buy and sell, world gold, parity and the open-market dollar by day; each price now, with the local
    ones' premium over parity."""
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
                        for day, o in fx["buy"].items() if day in fx["sell"]]}


def _cost(evs: list) -> Decimal | None:
    costs = [Decimal(str(c)) for e in evs if e.type == "session_end"
             if (c := e.data.get("total_cost_usd_estimate")) is not None]
    return sum(costs) if costs else None


def _minutes(start: str | None, end: str | None) -> Decimal | None:
    return start and end and (Decimal((parse_utc(end) - parse_utc(start)).total_seconds()) / 60).quantize(
        Decimal("0.1"))


def runs(d: Desk) -> list[dict]:
    """The latest runs, newest first: status, the decision, minutes, cost and how many specialists answered."""
    decided, agents = {r.run.root_run_id: trade(r.body) for r in d.store.records("decision")}, set(_agents(d))
    out = []
    for r in sorted(d.store.runs(since=_since(d, DAYS)), key=lambda r: r.as_of or "", reverse=True)[:RUNS_SHOWN]:
        evs = d.store.run_events(r.run_id)
        out.append({"run_id": r.run_id, "kind": r.kind, "scheduled_for": r.scheduled_for, "status": r.status,
                    "reason": r.reason, "attempt": r.attempt, "decision": decided.get(r.root_run_id),
                    "minutes": _minutes(r.started_at, r.finished_at), "cost_usd": _cost(evs),
                    "specialists": len({e.actor for e in evs if e.type == "report" and e.actor in agents})})
    return out


def _refusal(e: Any) -> str:
    x = e.data
    return str(x.get("reason") or "; ".join(p.get("message", "") for p in x.get("errors") or ()) or
               f"{x.get('tool', 'a call')} was refused")[:300]


def run(d: Desk, run_id: str) -> dict:
    """Inside one run: its steps, each session and specialist pass (minutes, calls by tool, articles opened, web
    calls, refusals in plain words), the critique's objections and their answers, the decision and the cost."""
    r = next((x for x in d.store.runs() if x.run_id == run_id), None)
    if r is None:
        raise LookupError(run_id)
    evs, agents = d.store.run_events(run_id), set(_agents(d))

    def part(who: str, start: str, end: str) -> dict:
        mine = [e for e in evs if start <= e.ts <= end and (e.actor == who or (who == "gateway" and e.type == "web"
                                                                                and e.actor not in agents))]
        calls = Counter(e.data.get("tool") for e in mine if e.type == "tool_call")
        return {"calls": dict(calls), "articles": calls.get("read_news", 0), "web": sum(e.type == "web" for e in mine),
                "refusals": [_refusal(e) for e in evs if e.type == "refusal" and start <= e.ts <= end
                             and (e.actor == who or (who == "gateway" and e.actor not in agents))]}
    sessions = []
    for s in (e for e in evs if e.type == "session_start"):
        end = next((e for e in evs if e.type == "session_end" and e.data.get("session") == s.data.get("session")
                    and e.data.get("n") == s.data.get("n") and e.seq > s.seq), None)
        x = end.data if end else {}
        sessions.append({"session": s.data.get("session"), "started_at": s.ts, "minutes": x.get("minutes"),
                         "ok": x.get("ok"), "error": x.get("error_class"), "cost_usd": x.get("total_cost_usd_estimate"),
                         **part("gateway", s.ts, end.ts if end else evs[-1].ts)})
    passes = []
    for e in (e for e in evs if e.type == "report" and e.actor in agents):
        rec = d.store.record(e.data.get("record_id", ""))
        first = next((x.ts for x in evs if x.actor == e.actor and x.seq < e.seq), e.ts)
        passes.append({"specialist": e.actor, "pass": e.data.get("pass"), "status": e.data.get("status", "done"),
                       "model": rec and rec.body["producer"].get("model"), "minutes": _minutes(first, e.ts),
                       **part(e.actor, first, e.ts)})
    mine = [x.body for x in d.store.records("report", root_run_id=r.root_run_id)]
    answers = {a["objection"]: a for v in mine if v.get("opinion_stage") == "final"
               for a in v["extensions"][SIGNALS]["answers"]}
    decision = next((x.body for x in d.store.records("decision", root_run_id=r.root_run_id)), None)
    checks = [{"check": e.data.get("check"), "ok": e.data.get("ok"), "reasons": e.data.get("reasons") or
               [e.data["reason"]] * bool(e.data.get("reason"))} for e in evs if e.type == "precheck"]
    return {"run_id": run_id, "kind": r.kind, "scheduled_for": r.scheduled_for, "started_at": r.started_at,
            "finished_at": r.finished_at, "status": r.status, "reason": r.reason, "checks": checks,
            "sessions": sessions, "passes": passes, "cost_usd": _cost(evs), "peak_memory_mb": None,
            "objections": [{**f["extensions"][OBJECTION], "title": f["title"], "statement": f["statement"],
                            "answer": answers.get(f["finding_id"], {}).get("verdict"),
                            "answer_reason": answers.get(f["finding_id"], {}).get("reason")}
                           for b in mine if b["producer"]["name"] == "critic" for f in b["findings"]
                           if OBJECTION in f["extensions"]],
            "decision": decision and {"trade": trade(decision), "reason": decision["reason"], "fill": decision["fill"]}}


def scores(d: Desk) -> dict:
    """The scoreboard's lines and the keep-or-drop progress."""
    s = scoreboard.compute(d.store, d.state().cutoff, d.settings.rules, d.calendar)
    return {k: s[k] for k in ("as_of", "scored", "open", "unresolved", "score", "critic", "weekly", "lines",
                              "first_view")} | {"keep_after": d.settings.rules.keep_min_pairs}


def health_view(d: Desk) -> dict:
    """The health checks (backup, chain, token, writer, disk...), each feed's last fetch, the last hourly check, the
    week's use per model and the timers' next starts."""
    since = _since(d, 7)
    feeds = []
    for f in d.registries.feeds:
        last = (d.store.fetch_logs(feed_id=f["feed_id"], since=since) or [None])[-1]
        feeds.append({"feed_id": f["feed_id"], "source": rp.source_name(d.registries, f["source_id"]),
                      "status": f["status"], "paused": bool((d.store.state("source", f["source_id"]) or {})
                                                            .get("paused")),
                      "last": last and last.started_at, "outcome": last and last.outcome,
                      "http_status": last and last.http_status})
    gov = BudgetGovernor(store=d.store, writer=None, rules=d.settings.rules, clock=d.clock,
                         weekly_budget=d.settings.weekly_budget)
    check = max((r.as_of or "" for r in d.store.runs(since=since) if r.kind == "check"), default=None)
    return {"checks": [{"name": h.name, "ok": h.ok, "value": h.value, "message": h.message}
                       for h in health.run_health(d.settings, store=d.store, clock=d.clock)],
            "feeds": feeds, "last_check": check, "week_use_usd": gov.week_use(), "timers": d.timers()}


def schedule(d: Desk) -> dict:
    """The run times (and new ones waiting for their day), the next runs (a skipped one marked), paused or not, the
    live wake-ups and the owner's latest controls."""
    st, now = d.state(), d.clock.now()
    rules = control.scheduled(d.settings, now).rules
    skip, t, upcoming = (d.store.state("schedule", "skip") or {}).get("slot"), st.cutoff.as_of, []
    for _ in range(4):
        t = events.next_run(t, d.calendar, d.registries, control.scheduled(d.settings, parse_utc(t)).rules)
        upcoming.append({"at": t, "skipped": t == skip})
    view, woken = events.last_final(d.store, st.cutoff), (d.store.state("event", "check") or {})
    pending = control.slots(d.settings, now + timedelta(days=1))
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
            if self.headers.get("Host") not in hosts:
                return self._json(403, {"error": "Open the dashboard at its own address."})
            if path == "/":
                return self._send(200, page, "text/html; charset=utf-8")
            if not path.startswith("/api/") or name not in API or (rid and name != "runs"):
                return self._json(404, {"error": "Not found."})
            try:
                with store:
                    body = run(d, rid) if rid else API[name](d)
                self._json(200, body)
            except LookupError:
                self._json(404, {"error": "No such run."})
            except Exception as e:  # noqa: BLE001 - one view failing never takes the dashboard down
                print(f"dashboard: {name}: {type(e).__name__}: {e}", file=sys.stderr)
                self._json(500, {"error": "This view could not be built; the journal has the details."})

        def do_POST(self) -> None:
            if urlsplit(self.path).path != "/api/control":
                return self._json(404, {"error": "Not found."})
            if self.headers.get("Host") not in hosts or self.headers.get("Origin") not in origins or \
                    not secrets.compare_digest(self.headers.get("X-Goldpaper-Token", ""), token):
                return self._json(403, {"error": "Refused: reload the dashboard and try again."})
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 < n <= MAX_POST:
                return self._json(413, {"error": "The request is too large."})
            try:
                rid = control.spool(Path(d.settings.data_dir) / "control" / "spool",
                                    json.loads(self.rfile.read(n)), d.clock.now())
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            except OSError as e:
                print(f"dashboard: control: {type(e).__name__}: {e}", file=sys.stderr)
                return self._json(500, {"error": "The request could not be queued; the journal has the details."})
            self._json(202, {"request_id": rid, "status": "queued"})
    return Handler


def serve(d: Desk) -> None:
    host, _, port = d.settings.dashboard_bind.rpartition(":")
    ThreadingHTTPServer((host, int(port)), handler(d, secrets.token_urlsafe(32))).serve_forever()
