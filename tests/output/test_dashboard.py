"""The dashboard (Stage 9): each API view built by code from the fixture store and from an empty one, and the server's
handlers in-process over a Unix socket (rule 2): routes, the host check, the control's token and origin, 404s."""
from __future__ import annotations

import http.client
import json
import re
import shutil
import socket
import socketserver
import threading
from dataclasses import replace
from decimal import Decimal

import pytest

from goldpaper.output import dashboard
from goldpaper.records.runlog import RunLog
from goldpaper.timeutil import FrozenClock
from goldpaper.types import Run

from kfixtures import RUN_AT, decide, full_run, shift

LATER = shift(RUN_AT, hours=2)                       # Tue 27 Oct, 8 PM PKT
TIMERS = {"goldpaper-run-daily.timer": "2026-10-28T07:00:00Z"}


def plain(x):
    return json.loads(json.dumps(x, default=str))


def desk(kstore, settings, at=LATER):
    return dashboard.Desk(settings=settings, store=kstore.reader, clock=FrozenClock(at), registries=kstore.registries,
                          calendar=kstore.calendar, timers=lambda: TIMERS)


@pytest.fixture
def decided(kstore, settings):
    """The 27 Oct run: BUY 1, its run row, one session that opened an article and a refused write."""
    rig = full_run(kstore, settings, decision=decide("BUY", 1))
    c = rig.state.cutoff
    kstore.writer.append_run(Run(run_id=c.run_id, root_run_id=c.root_run_id, mode="live", kind="daily",
                                 scheduled_for=c.slot, as_of=RUN_AT, started_at=RUN_AT,
                                 finished_at=shift(RUN_AT, minutes=14), status="decided"))
    log = RunLog(run_id=c.run_id, writer=kstore.writer, clock=kstore.clock,
                 start_seq=len(kstore.reader.run_events(c.run_id)))
    kstore.at(shift(RUN_AT, minutes=1))
    log.log("session_start", "runner", data={"session": "predictor_1", "n": 1})
    log.log_tool_call("read_news", {"item_id": "nws_x"})
    log.log("refusal", "write_tools", data={"tool": "write_view", "errors": [{"message": "(Illustrative) No basis."}]})
    log.log("session_end", "runner", data={"session": "predictor_1", "n": 1, "ok": True, "minutes": 9,
                                           "total_cost_usd_estimate": 1.25})
    return desk(kstore, settings), c.run_id


def test_every_view_builds_from_the_store(decided):
    d, run_id = decided
    now = plain(dashboard.now(d))
    assert (now["decision"]["head"], now["decision"]["trade"], now["view"]["stage"]) == ("BUY 1 TOLA", "BUY 1", "final")
    assert [h["horizon"] for h in now["view"]["horizons"]] == ["days", "weeks", "months"]
    assert now["view"]["drivers"][0]["size_basis"].startswith("(Illustrative)") and now["critic"]["objections"] == 0
    a = plain(dashboard.account(d))   # bought at the TT-bar sell 422,156 + 2,000; worth at the buy 420,956
    assert [Decimal(a[k]) for k in ("cash", "net_worth", "pnl", "pnl_pct")] == [575844, 996800, -3200, Decimal("-0.32")]
    assert a["tolas"] == 1 and a["trades"][0]["trade"] == "BUY 1" and Decimal(a["series"][-1]["net_worth"]) == 996800
    p = plain(dashboard.prices(d))
    assert p["tt_buy"][-1] == {"day": "2026-10-27", "value": "420956"} and p["world"]
    tt = next(q for q in p["now"] if q["name"].endswith("tt_bar.tola_24k") and q["side"] == "buy")
    assert tt["premium_pct"] is not None and "<" not in json.dumps(p)
    (r,) = plain(dashboard.runs(d))
    assert (r["decision"], r["minutes"], r["cost_usd"], r["status"]) == ("BUY 1", "14.0", "1.25", "decided")
    inside = plain(dashboard.run(d, run_id))
    (s,) = inside["sessions"]
    assert (s["calls"], s["articles"], s["cost_usd"]) == ({"read_news": 1}, 1, 1.25)
    assert s["refusals"] == ["(Illustrative) No basis."], "in plain words"
    assert inside["decision"]["trade"] == "BUY 1" and inside["objections"] == [] and inside["peak_memory_mb"] is None
    with pytest.raises(LookupError):
        dashboard.run(d, "run_01M5Z80K90E4M2JBPP4EF0ZKYF")
    assert plain(dashboard.scores(d))["keep_after"] == 40
    h = plain(dashboard.health_view(d))
    assert len(h["feeds"]) == len(d.registries.feeds) and h["timers"] == TIMERS and h["checks"]
    sch = plain(dashboard.schedule(d))
    assert sch["slots"] == ["12:00", "18:00"] and sch["next"][0] == {"at": "2026-10-28T07:00:00Z", "skipped": False}
    assert len(sch["next"]) == 4 and sch["paused"] is None and sch["controls"] == []


def test_every_view_builds_from_an_empty_store(kstore, settings):
    d = desk(kstore, settings)
    assert plain(dashboard.now(d)) == {"as_of": LATER, "decision": None, "view": None, "critic": None,
                                       "specialists": []}
    a = plain(dashboard.account(d))
    assert (a["cash"], a["net_worth"], a["hold"], a["series"], a["trades"]) == ("1000000", None, None, [], [])
    assert plain(dashboard.prices(d)) == {"tt_buy": [], "tt_sell": [], "world": [], "parity": [], "now": [],
                                          "usd_pkr": []}
    assert dashboard.runs(d) == [] and dashboard.scores(d)["scored"] == 0
    assert plain(dashboard.health_view(d))["last_check"] is None and plain(dashboard.schedule(d))["wake_ups"] == []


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
    for path in ("/api/nope", "/nope", "/api/now/x", "/api/runs/run_01M5Z80K90E4M2JBPP4EF0ZKYF"):
        assert call("GET", path)[0] == 404, path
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
    assert call("POST", "/api/control", "x" * 5000, **ok)[0] == 413
    assert call("POST", "/api/other", body, **ok)[0] == 404
    assert len(list(spool.glob("*.json"))) == 1, "nothing else was spooled"
    shutil.rmtree(spool)
    assert call("POST", "/api/control", body, **ok)[0] == 500, "a spool it cannot write: said, never a crash"


def test_the_page_loads_nothing_but_google_fonts_from_elsewhere():
    page = dashboard.PAGE.read_text(encoding="utf-8")
    assert "<script src" not in page and page.count("<script") == 1
    assert set(re.findall(r"https://[a-z.]+", page)) == {"https://fonts.googleapis.com", "https://fonts.gstatic.com"}
