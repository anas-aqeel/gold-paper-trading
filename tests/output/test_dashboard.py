"""The dashboard (Stage 9): each API view built by code from the fixture store and from an empty one, the page's
views rendered by node when it is installed (plain words, every model string escaped), and the server's handlers
in-process over a Unix socket (rule 2): routes, the host check, the control's token and origin, 404s."""
from __future__ import annotations

import http.client
import json
import re
import shutil
import socket
import socketserver
import subprocess
import threading
from dataclasses import replace
from decimal import Decimal
from html import unescape
from pathlib import Path
from types import SimpleNamespace

import pytest

from goldpaper.agent import gateway
from goldpaper.config import EXAMPLE_MODEL_ID, REPO_ROOT
from goldpaper.output import compose, dashboard
from goldpaper.records import write_tools
from goldpaper.records.write_tools import LEVELS
from goldpaper.records.runlog import RunLog
from goldpaper.timeutil import FrozenClock
from goldpaper.types import Run

from kfixtures import (PREV_RUN_ID, RUN_AT, THESIS, WEB_URL, as_critic, board, critique, decide, fetched, full_run,
                       goal_rig, level, ok, shift, view, waited)

NEW = "https://example.org/illustrative/new"

LATER = shift(RUN_AT, hours=2)                       # Tue 27 Oct, 8 PM PKT
TIMERS = {"goldpaper-run-daily.timer": "2026-10-28T07:00:00Z", "other.timer": "2026-10-28T07:00:00Z"}
NODE = shutil.which("node")
UNSOURCED = write_tools.WriteTools._unsourced(["(Illustrative) Gold rose 4.57%."], [])[0].message


def plain(x):
    return json.loads(json.dumps(x, default=str))


def desk(kstore, settings, at=LATER):
    return dashboard.Desk(settings=settings, store=kstore.reader, clock=FrozenClock(at), registries=kstore.registries,
                          calendar=kstore.calendar, timers=lambda: TIMERS)


@pytest.fixture
def decided(kstore, settings):
    """The 27 Oct run: BUY 1, its run row, its checks, one 21-minute session (70 allowed) that opened an article,
    a web page and had four writes refused (one of each kind), the critic's that opened an article and a page (under
    the roles' own names, as live), a run the owner skipped, the last hourly check and the week's use."""
    rig = full_run(kstore, settings, decision=decide("BUY", 1))
    c = rig.state.cutoff
    kstore.writer.append_run(Run(run_id=c.run_id, root_run_id=c.root_run_id, mode="live", kind="daily",
                                 scheduled_for=c.slot, as_of=RUN_AT, started_at=RUN_AT,
                                 finished_at=shift(RUN_AT, minutes=14), status="decided"))
    log = RunLog(run_id=c.run_id, writer=kstore.writer, clock=kstore.clock,
                 start_seq=len(kstore.reader.run_events(c.run_id)))
    kstore.at(shift(RUN_AT, minutes=1))
    log.log("precheck", "runner", data={"check": "preflight", "ok": True, "problems": []})   # no reason: the live shape
    log.log("precheck", "runner", data={"check": "data", "ok": True, "reasons": []})
    log.log("precheck", "runner", data={"check": "budget", "ok": True, "reason": "Allowed: 0 runs started today."})
    log.log("precheck", "runner", data={"check": "specialists", "picks": {}, "asks": 0})
    log.log("session_start", "runner", data={"session": "predictor_1", "n": 1})
    log.log_tool_call("read_news", {"item_id": "nws_x"})
    log.log("web", "predictor", data={"tool": "WebFetch", "url": "https://example.org/a"})
    log.log("refusal", "write_tools", data={"tool": "write_view", "errors": [
        {"message": UNSOURCED}, {"message": f"Driver 1 cites nws_y, which you have not read: {write_tools.UNREAD}"}]})
    log.log("refusal", "guardrail", data={"tool": "mcp__x__guess", "reason": "not a tool of this session"})
    log.log("refusal", "write_tools", data={"tool": "write_view", "errors": [{"message": "(Illustrative) No basis."}]})
    kstore.at(shift(RUN_AT, minutes=22))
    log.log("session_end", "runner", data={"session": "predictor_1", "n": 1, "ok": True, "minutes": 70,
                                           "total_cost_usd_estimate": 1.25})
    log.log("session_start", "runner", data={"session": "critic", "n": 1})   # the same second: told apart by order
    log.log_tool_call("read_news", {"item_id": "nws_x"})
    log.log("web", "critic", data={"tool": "WebSearch", "input": "gold"})
    log.log("session_end", "runner", data={"session": "critic", "n": 1, "ok": True, "minutes": 12})
    kstore.writer.append_state("event", "check", {"at": shift(LATER, minutes=-5), "triggers": []})   # no run row
    kstore.writer.append_state("budget", "use", {"sessions": [
        {"at": RUN_AT, "run_id": c.run_id, "session": s, "model": EXAMPLE_MODEL_ID, "usd": usd}
        for s, usd in (("quick_check", "0.05"), ("predictor_1", "1.25"), ("critic", "0.5"))]})
    kstore.writer.append_run(Run(run_id="run_01M5Z80K90E4M2JBPP4EF0ZKA3", root_run_id="run_01M5Z80K90E4M2JBPP4EF0ZKA3",
                                 mode="live", kind="daily", scheduled_for=shift(RUN_AT, hours=1), as_of=LATER,
                                 started_at=LATER, finished_at=LATER, status="skipped_owner"))
    return desk(kstore, settings), c.run_id


def test_every_view_builds_from_the_store(decided):
    d, run_id = decided
    now = plain(dashboard.now(d))
    assert (now["decision"]["head"], now["decision"]["trade"], now["view"]["stage"]) == ("BUY 1 TOLA NOW", "BUY 1",
                                                                                        "final")
    assert [h["horizon"] for h in now["view"]["horizons"]] == ["days", "weeks", "months"]
    assert [h["likely"] for h in now["view"]["horizons"]] == [compose.likely(h) for h in now["view"]["horizons"]]
    assert now["critic"]["objections"] == 0
    a = plain(dashboard.account(d))   # bought at the TT-bar sell 422,156 + 2,000; worth at the buy 420,956
    assert [Decimal(a[k]) for k in ("cash", "net_worth", "pnl", "pnl_pct")] == [575844, 996800, -3200, Decimal("-0.32")]
    assert a["tolas"] == 1 and a["trades"][0]["trade"] == "BUY 1" and Decimal(a["series"][-1]["net_worth"]) == 996800
    p = plain(dashboard.prices(d))
    assert p["tt_buy"][-1] == {"day": "2026-10-27", "value": "420956"} and p["world"]
    tt = next(q for q in p["now"] if q["name"].endswith("tt_bar.tola_24k") and q["side"] == "buy")
    assert tt["premium_pct"] is not None and "<" not in json.dumps(p)
    skipped, r = plain(dashboard.runs(d))
    assert (r["decision"], r["minutes"], r["cost_usd"], r["status"]) == ("Buy 1 tola now", "14.0", "1.25", "done")
    assert skipped["status"] == "skipped by you", "the email's words"
    inside = plain(dashboard.run(d, run_id))
    assert [(c["check"], c["reasons"]) for c in inside["checks"]] == [
        ("Ready to start", []), ("Prices and news", []), ("Claude use", ["Allowed: 0 runs started today."]),
        ("Specialists chosen", [])]
    s, critic = inside["sessions"]
    assert (s["minutes"], s["articles"], s["web"], s["problems"], s["cost_usd"]) == ("21.0", 1, 1, 3, "1.25"), \
        "the time it took, not its allowance; a Decimal string"
    assert (critic["minutes"], critic["articles"], critic["web"], critic["problems"]) == ("0.0", 1, 1, 0)
    assert inside["problems"] == {"number without a source": 1, "citation not read": 1, "made-up tool": 1, "other": 1}
    assert inside["decision"]["said"] == "Buy 1 tola now" and inside["objections"] == []
    assert dashboard.run(d, "run_01M5Z80K90E4M2JBPP4EF0ZKYF") is None
    assert plain(dashboard.scores(d))["keep_after"] == 40
    h = plain(dashboard.health_view(d))
    assert [f["name"] for f in h["feeds"]] == [dashboard.FEEDS[f["feed_id"].removeprefix("feed_")]
                                               for f in d.registries.feeds if f["status"] == "active"]
    assert {f["status"] for f in h["feeds"]} <= {"working", "paused by the site", "error", "not read this week"}
    assert h["timers"] == {"Next run": "2026-10-28T07:00:00Z"} and {c["name"] for c in h["checks"]} == set(
        dashboard.HEALTH.values())
    assert h["last_check"] == shift(LATER, minutes=-5), "every hourly check, a run row or not"
    assert h["week_use_usd"] == {"Hourly quick checks": "0.05", "Runs": "1.75"}, "by session, specialists' in runs"
    sch = plain(dashboard.schedule(d))
    assert sch["slots"] == ["12:00", "18:00"] and sch["next"][0] == {"at": "2026-10-28T07:00:00Z", "skipped": False}
    assert len(sch["next"]) == 4 and sch["paused"] is None and sch["controls"] == []


def test_added_cash_counts_as_put_in_from_its_day_in_both_lines_of_the_series(kstore, settings):
    """The owner, 12 Dec: Rs 500,000 added on 27 Oct, after 26 Oct's BUY 2 and before 27 Oct's BUY 1: cash put in
    (P&L against Rs 1,500,000), in neither line on 26 Oct, in both on 27 Oct, and named beside the period."""
    full_run(kstore, settings, run_id=PREV_RUN_ID, as_of="2026-10-26T13:00:00Z", decision=decide("BUY", 2))
    at = "2026-10-27T00:00:00Z"
    kstore.writer.append_state("deposit", at, {"period": "1", "at": at, "amount": "500000", "release": "x"})
    c = full_run(kstore, settings, decision=decide("BUY", 1)).state.cutoff   # both days: sell 422,156, buy 420,956
    kstore.writer.append_run(Run(run_id=c.run_id, root_run_id=c.root_run_id, mode="live", kind="daily",
                                 scheduled_for=c.slot, as_of=RUN_AT, started_at=RUN_AT, finished_at=RUN_AT,
                                 status="decided"))   # prices as that run saw them
    a = plain(dashboard.account(desk(kstore, settings)))
    assert [Decimal(a[k]) for k in ("start", "cash", "pnl", "pnl_pct")] == [1500000, 227532, -9600, Decimal("-0.64")]
    assert [(x["day"], Decimal(x["net_worth"]), Decimal(x["hold"])) for x in a["series"]] == [
        ("2026-10-26", 151688 + 2 * 420956, 151688 + 2 * 420956),
        ("2026-10-27", 227532 + 3 * 420956, 227532 + 3 * 420956)]
    assert a["scorecard"]["periods"][0]["added"] == [{"period": "1", "at": at, "amount": "500000", "release": "x"}]


def test_a_levels_trail_shows_its_first_price_moves_reaches_and_reasons(kstore, settings):
    """Stage 15: yesterday's Rs 415,000 level, reached this morning; today's run buys a tola and moves it down to
    Rs 405,000 (it keeps its first price and date); tomorrow's waits and lowers it to Rs 400,000 on new evidence, which
    the owner reads."""
    waited(kstore, settings, [level(price="415000")])
    kstore.prices("2026-10-27T06:00:00Z", overrides=board("414500"))
    for at, run_id, act, price, kw in ((RUN_AT, "run_01M5Z80K90E4M2JBPP4EF0ZKYE", "BUY", "405000", {}), (
            shift(RUN_AT, days=1), "run_01M62ZMR00E4M2JBPP4EF0ZKYE", "HOLD", "400000", {"lowered_because": {
                "text": "<b>(Illustrative)</b> The dollar turned.", "evidence": [NEW]}})):
        rig = goal_rig(kstore, settings, as_of=at, run_id=run_id)
        fetched(rig.state, NEW)
        moved = view(action=act, levels=[level(price=price, reach_chance="0.5")], **kw)
        ok(rig.tools.write_view(moved))
        ok(as_critic(rig, critique()))
        ok(rig.tools.write_view(moved | {"stage": "final", "answers": []}))
        ok(rig.tools.write_decision(decide(act, None if act == "HOLD" else 1)))
    assert dashboard._trail(desk(kstore, settings), rig.tools.latest_view()) == [
        "Rs 415,000 set 26 Oct; moved to Rs 405,000 on 27 Oct, Rs 400,000 on 28 Oct; reached on 27 Oct.",
        "Lowered on 28 Oct because: <b>(Illustrative)</b> The dollar turned."]   # the page escapes it


PCE = {"event": {"name": "US PCE inflation", "at": "2026-10-28T10:00+05:00"}, "evidence": [NEW], "branches": [
    {"when": "Hotter", "gold": "down", "we_do": "We buy the 2nd tola at our buy point.", "chance": "0.4"},
    {"when": "Cooler", "gold": "up", "we_do": "We hold our 1 tola and don't chase.", "chance": "0.6"}]}


def test_the_now_page_is_what_we_did_the_dates_to_watch_and_our_view_in_plain_words(kstore, settings):
    """Stage 16 (the owner's mockup): yesterday's buy of 1 tola under the goal, today a wait with one 2nd-tola level
    and a news-dated print in the playbook; the plan's progress counts the buys since the goal began and the open
    levels; each horizon in words; the account in plain words; the level's deadline as the last date. 30 Nov: each
    event's more likely branch first; the deadline's row has no chance."""
    waited(kstore, settings, [level(reach_chance="0.5")], buy=1)
    rig = goal_rig(kstore, settings)
    fetched(rig.state, NEW)
    wait = view(action="HOLD", levels=[level(price="412000", reach_chance="0.5")], playbook=[PCE],
                why_lines=["(Illustrative) We bought our 1st tola yesterday.",
                           "(Illustrative) Tonight's print decides."],
                biggest_risk="(Illustrative) A hot print pushes gold lower first.",
                wake_ups=[{"kind": "price", "reason": "(Illustrative) Our buy point.", "evidence": [WEB_URL],
                           "expires_at": "2026-10-30", "condition": {"test": {
                               "series": "gold.pk.rwp.tt_bar.tola_24k", "side": "sell", "measure": "level",
                               "window": None, "op": "le", "threshold": "412000"}}}])
    ok(rig.tools.write_view(wait))
    ok(as_critic(rig, critique()))
    ok(rig.tools.write_view(wait | {"stage": "final", "answers": []}))
    ok(rig.tools.write_decision(decide("HOLD", None)))
    goal = replace(settings, rules=replace(settings.rules, goal_since="2026-10-01"))
    now = plain(dashboard.now(desk(kstore, goal)))
    assert (now["did"]["action"], now["did"]["plan"], now["progress"]) == ("HOLD", view()["plan_summary"], {
        "bought": 1, "to_go": 1})
    assert (now["why_lines"], now["biggest_risk"]) == (wait["why_lines"], wait["biggest_risk"])
    hotter, cooler = (b | {"chance": f"{b['chance']}0"} for b in PCE["branches"])   # stored to 2 places
    assert now["dates"] == [{"at": "2026-10-28T05:00:00Z", "name": "US PCE inflation", "branches": [cooler, hotter]},
                            {"day": "2026-11-10", "name": "Our deadline", "branches": [{
                                "when": "Not bought yet", "gold": None, "we_do": "If Rs 412,000 isn't reached: we buy "
                                "1 tola at the market price. No more waiting."}]}]
    assert {k: now["outlook"][k] for k in ("days", "weeks", "months", "by")} == {
        "days": "more likely up", "weeks": "more likely up", "months": "more likely up", "by": THESIS["by"]}, \
        "the email's words (compose.likely)"
    assert now["price"] == {"pay": "422156", "get": "420956", "world": "4061.16", "usual_pct": "-0.84",
                            "premium_pct": "-0.8391"}   # the price check's gap at the latest read
    assert now["money"] == {"tolas": 1, "cash": "575844.00", "worth": "996800.00", "line": (
        "Rs 3,200 below the start: buying cost Rs 3,200 (packing and the dealer's gap), and the price has since not "
        "moved."), "period": "Test period 1 (from 26 Oct 2026); every period together: -Rs 3,200"}   # Stage 17
    assert now["watch"] == [{"dir": "down", "words": "The price drops to Rs 412,000 (our buy point)"}], \
        "a wake-up at the buy point is listed once"
    assert [dashboard._gap_words(Decimal(g), Decimal("3200")).split(", and the price ")[-1] for g in (
        "2300", "4000", "-500")] == ["has since gained Rs 900.", "has since lost Rs 800.", "Rs 500 above the start."]
    assert plain(dashboard.now(desk(kstore, settings)))["progress"] == {"bought": 0, "to_go": 1}, "before the goal"
    kstore.writer.append_state("period", "2", {"label": "2", "start": "2026-10-27T13:30:00Z", "release": "x",
                                               "cash": "1000000"})
    assert plain(dashboard.now(desk(kstore, goal)))["progress"] == {"bought": 0, "to_go": 1}, "a new period's own buys"

    later = plain(dashboard.now(desk(kstore, goal, at="2026-10-28T05:00:00Z")))
    assert [x["name"] for x in later["dates"]] == ["Our deadline"], "the print at its time is past: left out"
    gone = plain(dashboard.now(desk(kstore, goal, at="2026-11-11T05:00:00Z")))
    assert gone["dates"] == [], "the deadline of 10 Nov too, a day later"


def test_the_now_page_stacks_its_two_columns_at_phone_width():
    """The mockup's columns wrap (flex) below about 900 px; each column may shrink; the page keeps its viewport."""
    page = (REPO_ROOT / "src/goldpaper/output/dashboard.html").read_text()
    assert 'name="viewport" content="width=device-width' in page
    assert ".n-cols { display: flex; flex-wrap: wrap;" in page and ".n-left { flex: 999 1 560px; min-width: 0;" in page
    assert ".n-right { flex: 1 1 330px; min-width: 0;" in page


def test_every_view_builds_from_an_empty_store(kstore, settings):
    d = desk(kstore, settings)
    assert plain(dashboard.now(d)) == {"as_of": LATER, "decision": None, "view": None, "critic": None,
                                       "specialists": [], "cases": []}
    a = plain(dashboard.account(d))
    assert (a["cash"], a["net_worth"], a["hold"], a["series"], a["trades"]) == ("1000000", None, None, [], [])
    assert plain(dashboard.prices(d)) == {"tt_buy": [], "tt_sell": [], "world": [], "parity": [], "now": [],
                                          "usd_pkr": [], "silver": {   # 30 Nov: nothing stored is None, never 0
        "world": None, "at": None, "boards": {k: {"sell": None, "buy": None} for k in ("tt_bar", "999")},
        "premium_pct": None, "ratio": None, "history": []}}
    assert dashboard.runs(d) == [] and dashboard.scores(d)["scored"] == 0
    assert plain(dashboard.health_view(d))["last_check"] is None and plain(dashboard.schedule(d))["wake_ups"] == []


def silver(kstore):
    """World silver on 26 and 27 Oct and the TT-bar board at 17:50 PKT; no 999 board."""
    for at, v in (("2026-10-26T12:00:00Z", "48.10"), ("2026-10-27T12:00:00Z", "48.25")):
        kstore.obs("silver.world.spot.usd_oz", "spot", v, at)
    for side, v in (("sell", "5180"), ("buy", "5120")):
        kstore.obs("silver.pk.rwp.tt_bar.tola", side, v, "2026-10-27T12:50:00Z")


def test_the_prices_page_has_silver(decided, kstore):
    """30 Nov: world silver, each board a tola and a kg (1,000 g ÷ 11.6638038 g), the TT-bar sell's premium over parity
    (48.25 × 0.375 × the dollar mid 278.75: Rs 5,043.63), the gold/silver ratio and world silver by day; a board not
    stored is None, never 0."""
    silver(kstore)
    assert plain(dashboard.prices(decided[0])["silver"]) == {
        "world": "48.25", "at": "2026-10-27T12:50:00Z",
        "boards": {"tt_bar": {"sell": {"tola": "5180", "kg": "444109"}, "buy": {"tola": "5120", "kg": "438965"}},
                   "999": {"sell": None, "buy": None}},
        "premium_pct": "2.7", "ratio": "84.2", "history": [{"day": "2026-10-26", "value": "48.10"},
                                                           {"day": "2026-10-27", "value": "48.25"}]}


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_the_silver_card_says_not_available_never_0(decided, kstore, tmp_path):
    silver(kstore)
    prices = unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", _render(tmp_path, _api(*decided))["prices"])))
    assert ("Silver shown only: we buy gold · Tue 27 Oct, 5:50 PM World silver $48.25 an ounce Pakistan Sell a tola Buy "
            "a tola Sell a kg Buy a kg TT-bar Rs 5,180 Rs 5,120 Rs 444,109 Rs 438,965 999 (chandi) not available not "
            "available not available not available TT-bar over the world price 2.7% above Gold/silver ratio 84.2 ounces "
            "of silver to one of gold") in prices and "World silver, last 90 days $ an ounce" in prices


# ---------------------------------------------------------------- the server, in-process over a Unix socket
class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost")
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(self.path)


@pytest.fixture
def served(decided, tmp_path, settings):
    d, run_id = decided
    d.settings = replace(settings, dashboard_bind="100.64.0.7:8787", dashboard_url="http://desk.example.org:8787/")
    (spool := settings.data_dir / "control" / "spool").mkdir(parents=True)
    srv = UnixServer(str(tmp_path / "desk.sock"), dashboard.handler(d, "tok-test"))
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def call(method, path, body=None, **headers):
        conn = UnixConnection(str(tmp_path / "desk.sock"))
        conn.request(method, path, body=body, headers={"Host": "100.64.0.7:8787"} | headers)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, r.getheader("Content-Security-Policy"), data
    yield call, run_id, spool
    srv.shutdown()
    srv.server_close()


def test_get_routes_and_404s(served):
    call, run_id, _ = served
    code, csp, page = call("GET", "/")
    assert code == 200 and b"tok-test" in page and b"{{" not in page and "script-src 'nonce-" in csp
    for name in dashboard.API:
        code, _, body = call("GET", f"/api/{name}")
        assert code == 200, (name, body)
    assert json.loads(call("GET", f"/api/runs/{run_id}")[2])["run_id"] == run_id
    assert json.loads(call("GET", f"/api/runs/{run_id}/report")[2])["decision"]["said"] == "Buy 1 tola now"
    for path in ("/api/nope", "/nope", "/api/now/x", "/api/runs/run_01M5Z80K90E4M2JBPP4EF0ZKYF", "/api/now/report",
                 "/api/runs/run_01M5Z80K90E4M2JBPP4EF0ZKYF/report", "/api/runs//report"):
        assert call("GET", path)[0] == 404, path
    assert json.loads(call("GET", "/api/runs/run_01M5Z80K90E4M2JBPP4EF0ZKA3")[2])["status"] == "skipped by you"
    assert call("GET", "/api/now", Host="evil.example.org")[0] == 403, "no DNS rebinding"
    assert call("GET", "/", Host="desk.example.org:8787")[0] == 200, "the url's own host"


def test_a_control_needs_its_origin_and_the_token_and_only_spools(served):
    call, _, spool = served
    ok = {"Origin": "http://desk.example.org:8787", "X-Goldpaper-Token": "tok-test",
          "Content-Type": "application/json"}
    body = json.dumps({"action": "set_times", "review": "11:30", "evening": "17:00"})
    for bad in ({"X-Goldpaper-Token": "nope"}, {"Origin": "http://evil.example.org"}, {"Host": "evil.example.org"}):
        assert call("POST", "/api/control", body, **(ok | bad))[0] == 403, bad
    assert call("POST", "/api/control", body, **{k: v for k, v in ok.items() if k != "Origin"})[0] == 403
    assert list(spool.iterdir()) == []
    code, _, out = call("POST", "/api/control", body, **ok)
    (f,) = spool.glob("*.json")
    assert code == 202 and json.loads(out)["request_id"] == f.stem
    assert json.loads(f.read_text()) | {"requested_at": "x"} == {"action": "set_times", "review": "11:30",
                                                                  "evening": "17:00", "requested_at": "x"}
    code, _, out = call("POST", "/api/control", json.dumps({"action": "reboot"}), **ok)
    assert code == 400 and "one of run_now, pause, resume, skip_next, set_times" in json.loads(out)["error"]
    code, _, out = call("POST", "/api/control", json.dumps({"action": ["run_now"]}), **ok)
    assert code == 400 and "one of" in json.loads(out)["error"]
    assert call("POST", "/api/control", None, **(ok | {"Content-Length": "5000"}))[0] == 413   # no body sent
    assert call("POST", "/api/other", body, **ok)[0] == 404
    assert call("POST", "/api/control", "[" * 4000, **ok)[0] == 400
    assert len(list(spool.glob("*.json"))) == 1, "nothing else was spooled"
    shutil.rmtree(spool)
    assert call("POST", "/api/control", body, **ok)[0] == 500, "a spool it cannot write: said, never a crash"


def test_the_page_loads_nothing_but_google_fonts_from_elsewhere():
    page = dashboard.PAGE.read_text(encoding="utf-8")
    assert "<script src" not in page and page.count("<script") == 1
    assert set(re.findall(r"https://[a-z.]+", page)) == {"https://fonts.googleapis.com", "https://fonts.gstatic.com"}


def test_every_run_opens_and_views_read_while_the_writer_writes(served, kstore):
    """A failed, an event, an unfinished run each open; two devices refreshing while the writer appends: one SQLite
    connection, one view at a time."""
    call, *_ = served
    for n, (kind, status) in enumerate((("daily", "failed"), ("event", "no_decision_budget"), ("daily", "started"))):
        rid = f"run_01M5Z80K90E4M2JBPP4EF0ZKB{n}"
        kstore.writer.append_run(Run(run_id=rid, root_run_id=rid, mode="live", kind=kind, status=status,
                                     scheduled_for=shift(RUN_AT, hours=1), as_of=LATER, started_at=LATER))
        assert call("GET", f"/api/runs/{rid}")[0] == 200, status
        full = json.loads(call("GET", f"/api/runs/{rid}/report")[2])
        assert (full["view"], full["why"], full["specialists"], full["sources"]) == (
            None, "The run stored no final view.", [], []), "what exists, and why there is no report"
    stop, codes = threading.Event(), []

    def write():
        while not stop.is_set():
            kstore.writer.append_state("probe", "k", {"at": LATER})
    readers = [threading.Thread(target=lambda: codes.extend(call("GET", f"/api/{n}")[0] for _ in range(3)
                                                            for n in dashboard.API)) for _ in range(2)]
    writer = threading.Thread(target=write)
    for t in (writer, *readers):
        t.start()
    for t in readers:
        t.join()
    stop.set()
    writer.join()
    assert set(codes) == {200} and len(codes) == 6 * len(dashboard.API)


def test_a_broken_view_reads_as_one_not_as_no_such_run(served, monkeypatch, capsys):
    call, *_ = served
    monkeypatch.setitem(dashboard.API, "now", lambda d: {}["boom"])
    code, _, body = call("GET", "/api/now")
    assert (code, json.loads(body)["error"]) == (500, "This view could not be built; the journal has the details.")
    assert "KeyError" in capsys.readouterr().err


def test_the_hourly_check_wording_follows_the_check_timer():
    """The page names the check timer's hours: one change to the timer fails here until the words follow it."""
    cal = next(x for x in (REPO_ROOT / "deploy" / "systemd" / "goldpaper-check.timer").read_text().splitlines()
               if x.startswith("OnCalendar="))
    hour = lambda h: f"{h - 12 if h > 12 else h} {'PM' if h >= 12 else 'AM'}"   # noqa: E731
    first, last = map(int, re.search(r" (\d+)\.\.(\d+):00:00 ", cal).groups())
    assert f'const CHECKS = "every hour from {hour(first)} to {hour(last)}";' in dashboard.PAGE.read_text(
        encoding="utf-8"), "hourly, whatever the run times: the check's gate keeps clear of them (23 Nov)"


@pytest.mark.parametrize("text, group", [
    (UNSOURCED, "number without a source"),
    ("4.57%: is not in your brief or question, nor in any tool answer, web page or record you read this run.",
     "number without a source"),                                                                    # Stage 8's
    ("4.57% is in no brief, tool answer or web result of this run: take numbers from a tool.",
     "number without a source"),                                                                    # before it
    (f"Driver 1 cites nws_y, which you have not read: {write_tools.UNREAD}", "citation not read"),
    ("Finding 2 cites fnd_x, which this pass did not show you: cite only ids a tool showed you.", "citation not read"),
    ("Watch item 1 carries fnd_x from your last Report, which this pass has not seen.", "citation not read"),
    ("not a tool of this session (answered 'No such tool')", "made-up tool"),
    ("The days chances sum to 1.1, not 1.", "other")])
def test_refusals_old_and_new_fall_in_their_plain_group(text, group):
    """Each group's words are in a refusal its producer writes today, so a reworded refusal fails here, not on
    screen; earlier wordings, still in older runs, count too."""
    said = UNSOURCED + Path(write_tools.__file__).read_text() + Path(gateway.__file__).read_text()
    assert all(re.search(words, said) for _, words in dashboard.PROBLEMS)
    assert dashboard._problems([SimpleNamespace(data={"errors": [{"message": text}]})]) == {group: 1}


def _render(tmp_path: Path, data: dict) -> dict:
    (tmp_path / "data.json").write_text(json.dumps(data, default=str))
    r = subprocess.run([NODE, str(Path(__file__).with_name("dashboard_views.js")), str(dashboard.PAGE),
                        str(tmp_path / "data.json")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    views = json.loads(r.stdout)
    assert "ERR" not in json.dumps(views), views
    return views


def _api(d, run_id) -> dict:
    """Every view's body; the full report with a specialist's Report and two sources besides the fixture's; Now with a
    playbook row besides its deadline row."""
    full = plain(dashboard.report(d, run_id)) | {"sources": [
        {"publisher": "Business Recorder", "title": "(Illustrative) Gold steadies", "at": RUN_AT,
         "url": "https://example.org/a"}, {"publisher": "example.org", "title": None, "path": "/b", "url": "ftp://b"}],
        "specialists": [{"name": "news", "pass": "deep", "as_of": RUN_AT, "status": "complete",
                         "summary": "(Illustrative) Tension lifts haven demand.",
                         "views": [{"horizon": "days", "chances": {"up": "0.6", "flat": "0.2", "down": "0.2"},
                                    "call": "up"}],
                         "findings": [{"title": "(Illustrative) Haven demand firms", "statement": "(Illustrative) x",
                                       "impact": {"direction": "up", "acts_on": "world", "horizon": "days",
                                                  "strength": "medium"}}],
                         "digest": [{"name": "highest_target", "text": "(Illustrative) $4,500 by March, ING"}],
                         "levels": None, "cases": [{"label": "GEO-1", "title": "(Illustrative) Haven demand firms",
                                                    "status": "escalating", "facts": "opened 27 Oct 2026"}]}]}
    out = {f"/api/{n}": plain(f(d)) for n, f in dashboard.API.items()} | {
        f"/api/runs/{run_id}": plain(dashboard.run(d, run_id)), f"/api/runs/{run_id}/report": full}
    out["/api/now"]["dates"].insert(0, {"at": "2026-11-06T13:30:00Z", "name": "US jobs report for October",
                                        "branches": [{"when": "Strong", "gold": "down", "chance": "0.70",
                                                      "we_do": "we buy 1 tola at Rs 410,000."},
                                                     {"when": "Weak", "gold": "up", "we_do": "we hold.",
                                                      "chance": "0.30"}]})
    return out


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_the_page_shows_plain_words_only(decided, tmp_path):
    """Every view as the browser builds it from the API: no tool, check, status, feed, job or model id on screen,
    times as the emails write them; the minute's refresh leaves a run time being edited alone."""
    d, run_id = decided
    data = _api(d, run_id)
    data[f"/api/runs/{run_id}/report"]["view"]["levels"][0] |= {"history_odds": [
        {"days": 7, "reached": {"share": "0.31"}}, {"days": 28, "reached": {"share": "0.52"}}], "reach_because": {
        "text": "(Illustrative) Funds turned buyers this week.", "evidence": ["https://example.org/a"]}}
    data["/api/now"]["cases"] = [{"label": "GEO-1", "owner": "news", "title": "(Illustrative) Haven demand firms",
                                  "status": "escalating",
                                  "facts": "opened 27 Oct 2026 · 0 of 10 run days used · expected +0.43%"}]
    views = _render(tmp_path, data)
    assert "History: reached in 1 week 31% · in 4 weeks 52%" in views["report"]
    reach = ("Reached if world gold falls to about $3,944 (−2.9%) with today&#39;s −0.8% premium; at today&#39;s world "
             "price the premium would have to drop to −3.7% (this week −0.8% to −0.8%).")   # the level's premium_check
    assert reach in views["report"]
    assert re.sub(r"<[^>]*>", "", views["specialists"]).count(
        "GEO-1 · News · (Illustrative) Haven demand firmsescalating · opened 27 Oct 2026 · 0 of 10 run days used") == 1
    assert views.pop("refresh") == {"edited": False, "idle": True}, "the minute's refresh never undoes an edit"
    for name, html in views.items():
        text = re.sub(r"<[^>]*>", " ", html)
        assert not re.search(rf"_|\.timer|undefined|NaN|{EXAMPLE_MODEL_ID}", text), (name, text)
    assert "Buy 1 tola" in views["runs"] and "skipped by you" in views["runs"] and "5:45 PM" in views["runs"]
    assert "read 1 article, 1 web page; 3 problems fixed" in views["run"] and "Number without a source" in views["run"]
    assert f'href="#report/{run_id}"' in views["now"] and f'href="#report/{run_id}"' in views["run"]
    full = re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", views["report"]))
    for words in ("scheduled · 14 min · $1.25 · 1 specialist deep, 0 quick", "Sources (2)", "Buy 1 tola",
                  "The trade, weighed (Illustrative) More to gain than to lose after costs.", "× 0.375 × Rs 278.75",
                  "From the draft: the chances are unchanged.", "News deep ▲ 60%", "Final view after the critic",
                  "The reasoning: 3 scenarios weighed, 1 kept", "highest target (Illustrative) $4,500 by March, ING",
                  "GEO-1 · escalating", "Sources: 1 article and 1 web page read", "example.org/b"):
        assert words in full, words
    # Stage 16: the simple Now page, top to bottom, as the owner's mockup
    now, full = (unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", views[k]))) for k in ("now", "report"))
    for words in ("Tue 27 Oct · from the 6 PM run · paper test, not advice Next run: ",
                  "What we did Bought 1 tola for Rs 424,156 (Rs 422,156 + Rs 2,000 packing) "
                  "Plan: 1 tola · 0 bought · 1 to go Why 1 (Illustrative) The dollar slides, and the bar follows "
                  "within days. Biggest risk: (Illustrative) The dollar firms again.",
                  "Dates to watch what each one means for gold, and what we do 6 Nov · 6:30 PM US jobs report for "
                  "October 70% · More likely Strong ▼ Gold likely falls → we buy 1 tola at Rs 410,000. 30% Weak ▲ "
                  "Gold likely rises → we hold. 10 Nov Our deadline Not bought yet If Rs 410,000 isn't reached: we "
                  "buy 1 tola at the market price. No more waiting.",
                  f"Our view {THESIS['call']} How sure 60% Next few days More likely up Next few weeks More likely "
                  f"up We're wrong if {THESIS['wrong_if']} Code checks this on 22 Jan and keeps score.",
                  "Prices now You pay for 1 tola Rs 422,156 You get back for 1 tola Rs 420,956 World gold $4,061 / oz "
                  "Local extra over world −0.8% Usually about −0.8% this week. Rawalpindi/Islamabad bar.",
                  "Your paper account Gold 1 tola Cash left Rs 575,844 Worth now Rs 996,800 Rs 3,200 below the start: "
                  "buying cost Rs 3,200 (packing and the dealer's gap), and the price has since not moved.",
                  "We'll look again earlier if ▼ The price drops to Rs 410,000 (our buy point) Checked by code every "
                  "hour from 11 AM to 9 PM. Read the full report →"):
        assert words in now, words
    assert "Which way next?" not in now, "the chances stay in the full report"
    account = unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", views["account"])))
    assert ("Scorecard Calls 0 came true, 0 didn't, 0 not known Against what we weighed Rs 0 in all over 0 decisions "
            "Ours Rs 424,156 a tola · worth Rs 996,800 Buying 1 tola each week Rs 424,156 a tola · worth Rs 996,800 "
            "Everything on the first day Rs 424,156 a tola · worth Rs 993,600 Test period 1 from Tue 27 Oct · "
            "Rs 1,000,000 Every period together −Rs 3,200") in account, "Stage 17: the scorecard in plain words"
    data["/api/now"]["progress"] = {"bought": 2, "to_go": 0}
    data["/api/account"]["scorecard"]["periods"][0]["start"] = None
    for b in data["/api/now"]["dates"][0]["branches"]:
        b["chance"] = "0.50"
    again = _render(tmp_path, data)
    assert "Plan:" not in again["now"], "no open level: no plan bar (review 9)"
    assert again["now"].count('<span class="chip g n-ch">50%</span>') == 2, "30 Nov: a 50/50 split marks neither"
    assert "Test period 1</span><b class=\"n-w\">no decision yet · Rs 1,000,000" in again["account"]
    assert full.index("Our call") < full.index("Decision"), "the call at the top"
    plan = ("Our chance by 10 Nov: 30% · if not reached: buy 1 tola at market · this plan's expected cost vs buying "
            "now: Rs 1,547 cheaper.")   # Stage 15: each level's own odds, fallback and edge
    assert plan in full and "Level trail first price, moves, reached Rs 410,000 set 27 Oct." in full
    assert f"{plan} Why our chance: (Illustrative) Funds turned buyers this week." in full, "fix 0.9.4"
    assert "Biggest risk: (Illustrative) The dollar firms again." in full.split("Prices at the cutoff")[0], \
        "fix 0.9.4: on the report's decision card"
    for words in (f"Our call 60% by 22 Jan {THESIS['call']} Why {THESIS['why']} We expect {THESIS['expect']} "
                  f"Wrong if {THESIS['wrong_if']} Code checks it at the end of 22 Jan World spot above $3,900.00/oz",
                  "Cost of waiting (few days): +Rs 3,000 a tola"):
        assert words in full, words
    assert '<a href="https://example.org/a" target="_blank" rel="noopener noreferrer">' in views["report"]
    assert 'href="ftp' not in views["report"], "a link only to http(s)"
    assert "<details class=\"card\" open>" in views["report"], "the reasoning open, the rest folded"


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_the_page_escapes_every_string_the_api_gives(decided, tmp_path):
    """Every free text and name the API gives (model text, the store's, the owner's) set to markup: none of it
    reaches the page as markup. Times, numbers and the fixed words the page looks up stay as they are."""
    d, run_id = decided
    x = "<img src=x onerror=alert(1)>\"'<script>alert(2)</script>"
    keep = {"horizon", "action", "side", "stage", "unit", "answer", "call", "dir", "gold"}   # enums the page compares

    def taint(v, key=""):
        if isinstance(v, dict):
            return {(x + k if key in ("week_use_usd", "timers", "problems") else k): taint(w, k) for k, w in v.items()}
        if isinstance(v, list):
            return [taint(w, key) for w in v]
        return v if not isinstance(v, str) or (key in keep and " " not in v) or re.fullmatch(r"[-\d.:TZ]*", v) else x
    data = taint(_api(d, run_id)) | {"/api/schedule": taint(_api(d, run_id)["/api/schedule"] | {
        "paused": {"reason": "r"}, "from_tomorrow": ["a", "b"], "controls": [{"action": "pause", "result": "r",
                                                                              "done_at": LATER, "ok": False}],
        "wake_ups": [{"words": "w", "reason": "r", "expires_at": LATER, "fired": False}]})}
    views = _render(tmp_path, data)
    for name, html in views.items():
        assert "<img" not in html and "<script" not in html, name



def test_a_refused_control_is_answered_only_after_its_body_is_read(served, tmp_path):
    """Answered before its body arrived, a request's sender would meet a closed socket (a broken pipe, a reset)."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(str(tmp_path / "desk.sock"))
        s.sendall(b"POST /api/control HTTP/1.1\r\nHost: 100.64.0.7:8787\r\nContent-Length: 2\r\n\r\n")
        s.settimeout(0.3)
        with pytest.raises(TimeoutError):
            s.recv(100)
        s.settimeout(5)
        s.sendall(b"{}")
        assert s.recv(100).startswith(b"HTTP/1.0 403")


def test_the_outlook_and_the_chart_levels_read_as_the_email_says_them(decided, monkeypatch):
    d, _ = decided
    tech = SimpleNamespace(body={
        "as_of": RUN_AT, "report_id": "rpt_x", "summary": "(Illustrative) Down on every measure.",
        "continuity": {"pass": "deep"}, "extensions": {LEVELS: {"support": None, "resistance": "432497"}},
        "views": [{"horizon": "weeks", "chances": {"up": "0.41", "flat": "0.15", "down": "0.44"}, "call": "down"}]})
    monkeypatch.setattr(dashboard.rp, "good_reports", lambda store, cutoff, name: [tech] * (name == "technicals"))
    (s,) = plain(dashboard.now(d))["specialists"]
    assert (s["levels"], s["views"][0]["likely"]) == ("no support found below; resistance Rs 432,000", "about even")
