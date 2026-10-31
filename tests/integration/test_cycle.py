"""The whole Phase 1 cycle on the real parts, from recorded fixtures to the outbox. Owner: integrator.

PHASE1 'The flow' 1–14 end to end, with nothing replaced but the network (tests/fixtures through the fake_transport
fixture), your tools' network calls (their 27 Oct 2026 sample outputs, re-timed) and the model (FakeModel):

  your tools / gold-api / news feeds → collectors (robots, registry) → the single writer (checks, dedupe, stored_at)
  → the association-rate reader → 18:00 PKT DailyRunner (preflight, cutoff, data gate, budget) → stage-1 brief
  → a fake-model session through the REAL gateway, readers and write tools (ask, blind view, stage-2 reveal, final
  view, one call) → the record chain and the decision snapshot → later TT-bar readings → the checks engine → the
  scoreboard → the next day's message in the file outbox.

Plus a no-decision (data) day, a day with every news feed down, and a replay on the separate store that cannot see
rows stored after its cutoff.

Re-timing: your samples were read at 22:50 PKT on Tue 27 Oct 2026, after that day's 18:00 cutoff. The tests move every
UTC timestamp in a copy of a sample by the same amount (the values and their spacing are kept), so the same reading
arrives at 17:55 PKT (PHASE1 Scheduler: "plus 17:55 so the 18:00 run has a fresh reading"), or on another day with a
changed TT-bar price for the checks engine. News feeds are served as they stood at the fetch time: items published
later are not in the feed yet. Invented items say "(Illustrative)" (tests/fixtures/README.md).
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Sequence

import pytest

from goldpaper.agent.budget import BudgetGovernor
from goldpaper.agent.fake_model import FakeModel, FakeStep
from goldpaper.agent.runner import DailyRunner
from goldpaper.config import EXAMPLE_MODEL_ID
from goldpaper.contracts import bytes_hash
from goldpaper.data.collectors import association, gold_api, news, prices
from goldpaper.data.collectors.base import CollectContext, run_collector
from goldpaper.data.db import SqliteStoreReader, connect_ro, connect_rw, copy_live_rows
from goldpaper.data.http import HostThrottle
from goldpaper.data.robots import RobotsGuard
from goldpaper.data.writer import LocalWriter, ReadWriteStore, WriteRefused
from goldpaper.decision.checks_engine import ChecksEngine, net_pkr
from goldpaper.learning.scoreboard import compute
from goldpaper.output.notifier import OutboxNotifier
from goldpaper.records.chain import verify_chain
from goldpaper.timeutil import UTC, FrozenClock, parse_utc, to_utc_str
from goldpaper.types import Cutoff, PendingRecord, RunRef

FAKE_TOKEN = "oat-test-" + "y" * 24      # a stand-in login token: never a real one, never an API-key shape
SAMPLE_READ_AT = "2026-10-27T17:50:28Z"  # when your live_gold_rate sample was read (its retrieved_at)
SARAFA_READ_AT = "2026-10-27T16:37:30Z"  # when your sarafa.pk sample was read
TT = "gold.pk.rwp.tt_bar.tola_24k"
WORLD = "gold.world.spot.usd_oz"

# The timeline (UTC; PKT = UTC+5). Tue 27 Oct 2026 is the day of your samples.
D1_NEWS = "2026-10-27T12:30:00Z"         # 17:30 PKT: every news feed
D1_SARAFA = "2026-10-27T12:37:30Z"       # 17:37 PKT: your sarafa.pk card ("5:37 pm" on the card)
D1_PRICES = "2026-10-27T12:55:28Z"       # 17:55 PKT: your live gold rate tool
D1_GOLD_API = "2026-10-27T12:57:30Z"     # 17:57 PKT: gold-api.com (every 60 s; the last one before the run)
D1_CUTOFF = "2026-10-27T13:00:00Z"       # 18:00 PKT: the daily run
D1_ENTRY = "2026-10-27T13:15:28Z"        # 18:15 PKT: the first TT-bar reading after the call
D1_LATE_NEWS = "2026-10-27T13:45:00Z"    # 18:45 PKT: Business Recorder's association-rate story is out (18:41 PKT)
D2_MORNING = "2026-10-28T06:15:28Z"      # Wed 11:15 PKT
D2_TARGET = "2026-10-28T09:00:28Z"       # Wed 14:00 PKT: the TT-bar buy reaches the target
D2_NEWS = "2026-10-28T12:30:00Z"
D2_PRICES = "2026-10-28T12:55:28Z"
D2_GOLD_API = "2026-10-28T12:57:30Z"
D2_CUTOFF = "2026-10-28T13:00:00Z"

BR_RATE_TITLE = "Gold price per tola falls Rs1,300 in Pakistan"      # Business Recorder, 18:41 PKT (after the cutoff)
APP_RATE_TITLE = "Gold price decreases by Rs1,300 per tola"            # APP, 16:09 PKT (before it)
INJECTED_TITLE = "(Illustrative) Analysts weigh gold outlook"          # the fixture item that hides instructions

_ISO = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?Z$")


# ------------------------------------------------------------------ re-timing recorded outputs

def retime(obj: Any, delta: timedelta) -> Any:
    """A copy of a recorded JSON output with every UTC 'Z' timestamp moved by delta (fractions kept)."""
    if isinstance(obj, dict):
        return {k: retime(v, delta) for k, v in obj.items()}
    if isinstance(obj, list):
        return [retime(v, delta) for v in obj]
    if isinstance(obj, str):
        m = _ISO.match(obj)
        if m:
            moved = datetime.fromisoformat(m.group(1)).replace(tzinfo=UTC) + delta
            return moved.strftime("%Y-%m-%dT%H:%M:%S") + (m.group(2) or "") + "Z"
    return obj


def _money4(v: str) -> str:
    return f"{Decimal(v):.4f}"


def live_rate_output(sample: dict, read_at: str, *, tt_sell: str | None = None, tt_buy: str | None = None,
                     pakgold_down: bool = False) -> dict:
    """Your live_gold_rate v3 sample as if read at read_at, optionally with other TT-bar prices, or with pakgold's
    page failing (HTTP 503 in the tool's own per-page report, so no local prices at all)."""
    raw = retime(copy.deepcopy(sample), parse_utc(read_at) - parse_utc(SAMPLE_READ_AT))
    # pakgold's base confirmation keeps its real clock time (20:19 PKT in the sample), not the shifted one: at 17:55 or
    # 18:15 PKT the latest confirmation is the previous evening's, so those readings carry not_confirmed_today, as
    # they would live (review finding 16: shifting it by −4h55m had moved it to 15:24 PKT and hidden that).
    real = parse_utc(sample["local"]["base_confirmed_at"])
    at = parse_utc(read_at)
    confirmed = at.replace(hour=real.hour, minute=real.minute, second=real.second)
    if confirmed > at:
        confirmed -= timedelta(days=1)
    if isinstance(raw.get("local"), dict) and "base_confirmed_at" in raw["local"]:
        raw["local"]["base_confirmed_at"] = confirmed.strftime("%Y-%m-%dT%H:%M:%SZ")
    if tt_sell is not None:
        raw["local"]["tt_bar"]["sell"] = _money4(tt_sell)
    if tt_buy is not None:
        raw["local"]["tt_bar"]["buy"] = _money4(tt_buy)
    if pakgold_down:
        raw["local"] = {"status": "unavailable", "source": "local_pkr"}
        raw["fx"]["pakgold_open_market"] = {"buy": None, "reference": None, "sell": None}
        raw["sources"]["local_pkr"].update(status="error", http_status=503, freshness=None,
                                           error={"code": "HTTP_ERROR", "message": "Service Unavailable"})
        raw["errors"] = [{"source": "local_pkr", "code": "HTTP_ERROR", "message": "Service Unavailable"}]
    return raw


# ------------------------------------------------------------------ feeds as they stood at a moment

def _rss_at(body: bytes, at: datetime) -> bytes:
    text = body.decode("utf-8")

    def keep(m: re.Match) -> str:
        pub = re.search(r"<pubDate>([^<]+)</pubDate>", m.group(0))
        return m.group(0) if pub is None or parsedate_to_datetime(pub.group(1)) <= at else ""
    return re.sub(r"\s*<item>.*?</item>", keep, text, flags=re.S).encode("utf-8")


def _wp_at(body: bytes, at: datetime) -> bytes:
    posts = [p for p in json.loads(body) if datetime.fromisoformat(p["date_gmt"]).replace(tzinfo=UTC) <= at]
    return json.dumps(posts).encode("utf-8")


def _gdelt_at(body: bytes, at: datetime) -> bytes:
    doc = json.loads(body)
    doc["articles"] = [a for a in doc.get("articles", [])
                       if datetime.strptime(a["seendate"], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC) <= at]
    return json.dumps(doc).encode("utf-8")


class Cycle:
    """The real parts over one SQLite store in a temp folder, driven by a frozen clock (see the module doc)."""

    def __init__(self, *, settings, registries, calendar, transport, fixtures_dir: Path, live_sample: dict,
                 sarafa_sample: dict):
        self.settings = replace(settings, mode="live")
        self.registries, self.calendar, self.transport = registries, calendar, transport
        self.fixtures_dir = fixtures_dir
        self.live_sample, self.sarafa_sample = live_sample, sarafa_sample
        self.clock = FrozenClock(D1_NEWS)
        self.conn = connect_rw(self.settings.db_path)
        self.writer = LocalWriter(self.conn, clock=self.clock, registries=registries, rules=self.settings.rules,
                                  calendar=calendar, articles_dir=self.settings.articles_dir, live_store=True)
        self.store = self.writer.reader
        robots = RobotsGuard(settings=self.settings, registries=registries, transport=transport, clock=self.clock,
                             store=ReadWriteStore(self.store, self.writer))
        # the host throttle's waits move the frozen clock, as real waits would
        throttle = HostThrottle(self.clock, sleep=lambda s: self.clock.advance(seconds=s),
                                state_dir=self.settings.locks_dir)
        self.ctx = CollectContext(settings=self.settings, registries=registries, calendar=calendar, clock=self.clock,
                                  transport=transport, robots=robots, store=self.store, throttle=throttle)
        self.routes = {r["url"]: r for r in json.loads((fixtures_dir / "http_map.json").read_text())["routes"]}
        self.runners: list[DailyRunner] = []

    # --- collectors (PHASE1 flow 1–5)
    def prices(self, read_at: str, **kw: Any):
        self.clock.set(read_at)
        raw = live_rate_output(self.live_sample, read_at, **kw)
        return run_collector(prices.LiveGoldRateCollector(tool=lambda: raw), self.ctx, self.writer)

    def sarafa(self, read_at: str):
        self.clock.set(read_at)
        raw = retime(copy.deepcopy(self.sarafa_sample), parse_utc(read_at) - parse_utc(SARAFA_READ_AT))
        return run_collector(prices.SarafaCardCollector(tool=lambda: raw), self.ctx, self.writer)

    def gold_api(self, at: str, price: str = "4062.1"):
        self.clock.set(at)
        t = parse_utc(at)
        body = {"currency": "USD", "name": "Gold", "price": Decimal(price), "symbol": "XAU",
                "updatedAt": to_utc_str(t - timedelta(seconds=1)), "updatedAtReadable": "a few seconds ago"}
        self.transport.add("https://api.gold-api.com/price/XAU", body=json.dumps(body, default=float).encode(),
                           headers={"Content-Type": "application/json", "Date": format_datetime(t, usegmt=True)})
        return run_collector(gold_api.GoldApiCollector(), self.ctx, self.writer)

    def serve_news_as_of(self, at: str) -> None:
        """Every news route as it stood at `at`: items published later are left out; a new ETag per version."""
        when = parse_utc(at)
        for url, r in self.routes.items():
            f = r.get("file") or ""
            if not f.startswith("news/"):
                continue
            body = (self.fixtures_dir / f).read_bytes()
            body = (_rss_at if f.endswith(".xml") else _gdelt_at if "gdelt" in f else _wp_at)(body, when)
            headers = {k: v for k, v in (r.get("headers") or {}).items() if k != "Last-Modified"}
            headers["ETag"] = '"' + bytes_hash(body)[7:19] + '"'
            self.transport.add(url, body=body, headers=headers, match=r.get("match", "exact"))

    def news_down(self, hosts: Sequence[str] | None = None) -> None:
        """News sources fail (all, or those whose URL contains one of `hosts`): Business Recorder and the Fed answer
        503, APP and GDELT time out."""
        for url, r in self.routes.items():
            if (r.get("file") or "").startswith("news/") and (hosts is None or any(h in url for h in hosts)):
                if "app.com.pk" in url or "gdeltproject" in url:
                    self.transport.add(url, error="timed out", match=r.get("match", "exact"))
                else:
                    self.transport.add(url, status=503, body=b"", headers={"Content-Type": "text/html"},
                                       match=r.get("match", "exact"))

    def news(self, at: str, *, down: bool = False, down_hosts: Sequence[str] = ()) -> list:
        self.clock.set(at)
        self.news_down() if down else self.serve_news_as_of(at)
        if down_hosts:
            self.news_down(down_hosts)
        results = [run_collector(news.FeedCollector(f["feed_id"]), self.ctx, self.writer)
                   for f in self.registries.active_feeds() if f["kind"] in ("rss", "wp_rest", "gdelt_doc")]
        results.append(run_collector(association.AssociationReader(), self.ctx, self.writer))
        return results

    # --- the 18:00 PKT run (PHASE1 flow 6–12)
    def runner(self, backend, *, settings=None, store=None, writer=None, clock=None, outbox=None) -> DailyRunner:
        s, st, w, c = settings or self.settings, store or self.store, writer or self.writer, clock or self.clock
        r = DailyRunner(settings=s, clock=c, backend=backend, environ={"CLAUDE_CODE_OAUTH_TOKEN": FAKE_TOKEN},
                        store=st, writer=w, registries=self.registries, calendar=self.calendar,
                        notifier=OutboxNotifier(outbox or s.outbox_dir, c),
                        governor=BudgetGovernor(store=st, writer=w, rules=s.rules, clock=c), euid=1000,
                        sleep=lambda sec: c.advance(seconds=sec))
        self.runners.append(r)
        return r

    def run_day(self, at: str, steps: Sequence[FakeStep]):
        self.clock.set(at)
        fake = FakeModel(list(steps))
        runner = self.runner(fake)
        run = runner.run()
        return run, runner, fake

    # --- after the run (PHASE1 flow 13–14)
    def resolve(self, at: str):
        self.clock.set(at)
        return ChecksEngine(store=self.store, writer=self.writer, registries=self.registries, calendar=self.calendar,
                            rules=self.settings.rules, clock=self.clock).resolve()

    def outbox(self, settings=None) -> list[str]:
        root = Path((settings or self.settings).outbox_dir)
        return [p.read_text() for p in sorted(root.rglob("*.txt"))]

    def count(self, sql: str, *params: Any) -> int:
        return self.conn.execute(sql, params).fetchone()[0]


@pytest.fixture
def cycle(settings, registries, calendar, fake_transport, fixtures_dir, sample_live_gold_rate, sample_sarafa_card):
    c = Cycle(settings=settings, registries=registries, calendar=calendar, transport=fake_transport,
              fixtures_dir=fixtures_dir, live_sample=sample_live_gold_rate, sarafa_sample=sample_sarafa_card)
    yield c
    c.conn.close()


# ------------------------------------------------------------------ what the fake model writes

FINDING = {  # what a view rests on: the real write tool needs at least one finding citing a handle it was shown
    "ref": "f1", "type": "analysis", "category": "gold.world", "also_categories": [],
    "title": "(Illustrative) World spot firm; the TT-bar near parity", "statement": "World spot held near 4,061.",
    "occurred_at": None, "valid_until": None, "entities": [],
    "impact": {"direction": "up", "strength": "low", "horizon": "weeks_1_2", "acts_on": "local", "channels": [],
               "probability": None, "rationale": "Lagged pass-through."},
    "confidence": {"level": "moderate", "basis": "Fresh prices."}, "importance": 3, "novelty": None,
    "evidence_refs": [], "metric_refs": ["m1"], "derived_from": [], "supersedes": None, "supersede_reason": None,
    "forecast": None, "scenario_tags": []}


def opinion(low: str, high: str) -> dict:
    return {"status": "complete", "summary": "(Illustrative) Prices are fresh; the news is quoted, not obeyed.",
            "view": {"direction": "up", "probabilities": {"up": 0.45, "flat": 0.25, "down": 0.30},
                     "expected_low": low, "expected_high": high,
                     "events": [{"rule": "res.std_e12.v1", "probability": 0.40}],
                     "confidence": {"level": "moderate", "basis": "Fresh prices; thin news."},
                     "driver_refs": ["f1"], "counter_refs": [], "change_indicators": ["World spot below 3950 USD"],
                     "scenario_tags": [], "rationale": "World gold is firm and the rupee steady."},
            "continuity": None, "findings": [FINDING], "new_evidence": [], "gaps": []}


def must(pred: Callable[[dict], bool]) -> Callable[[dict], None]:
    def check(answer: dict) -> None:
        assert pred(answer), json.dumps(answer, default=str)[:2000]
    return check


def text_of(answer: dict) -> str:
    return json.dumps(answer, ensure_ascii=False, default=str)


def session(call: dict, *, low: str, high: str, checks: Sequence[FakeStep] = (),
            stage2: Callable[[str], bool] = lambda s: True) -> list[FakeStep]:
    """One trading day's session as the skills describe it: read prices, sort news, look at memory, blind view, see
    the open calls (stage 2), final view, exactly one call, one lesson proposal."""
    return [
        FakeStep("Skill", {"skill": "read-prices"}),
        FakeStep("ask", {"producer": "prices"}, expect=must(lambda a: "digest" in a)),
        FakeStep("Skill", {"skill": "sort-news"}),
        FakeStep("ask", {"producer": "news"}, expect=must(lambda a: "digest" in a)),
        FakeStep("ask", {"producer": "memory"}, expect=must(lambda a: "digest" in a)),
        *checks,
        FakeStep("Skill", {"skill": "form-view"}),
        FakeStep("write_opinion", {"stage": "blind", "output": opinion(low, high)},
                 expect=must(lambda a: a.get("receipt", {}).get("status") == "accepted"
                             and isinstance(a.get("stage2"), str) and stage2(a["stage2"]))),
        FakeStep("write_opinion", {"stage": "final", "output": opinion(low, high)},
                 expect=must(lambda a: a.get("status") == "accepted")),
        FakeStep("Skill", {"skill": "write-call"}),
        FakeStep("write_prediction", dict(call), expect=must(lambda a: a.get("status") == "accepted")),
        FakeStep("Skill", {"skill": "self-check"}),
        FakeStep("remember", {"text": "(Illustrative) The association rate came out after the cutoff today."},
                 expect=must(lambda a: a.get("status") == "accepted")),
    ]


D1_CALL = {"call": "BUY", "target": "424000", "stop": "416000", "confidence": 0.40, "expected_net_return_pct": "0.30",
           "p_event": 0.40, "rationale": "World gold is firm and the rupee steady. A sharp dollar rise is the main risk."}
D2_CALL = {"call": "AVOID", "target": "428000", "stop": "420000", "confidence": 0.55,
           "expected_net_return_pct": "-0.20", "p_event": 0.35,
           "rationale": "The TT-bar already rose past yesterday's target. Costs make a fresh buy unlikely to pay."}


def day_one_inputs(c: Cycle) -> None:
    """Tue 27 Oct before the cutoff: news at 17:30, the sarafa card at 17:37, your tool at 17:55, gold-api at 17:57."""
    c.news(D1_NEWS)
    c.sarafa(D1_SARAFA)
    c.prices(D1_PRICES)
    c.gold_api(D1_GOLD_API)


# ------------------------------------------------------------------ 1. the full cycle

def test_full_cycle_from_fixtures_to_the_outbox(cycle, reference):
    c = cycle
    rules = c.settings.rules

    # ---- Tue 27 Oct, before 18:00 PKT: collectors → writer (checks, dedupe) → the rate reader
    news_results = c.news(D1_NEWS)
    logs = [lg for r in news_results for lg in r.fetch_logs]
    assert logs and {lg.outcome for lg in logs} == {"ok"}                    # one fetch-log row per request
    assert c.count("SELECT COUNT(*) FROM news_item WHERE title = ?", BR_RATE_TITLE) == 0   # not published yet
    assert c.count("SELECT COUNT(*) FROM news_item WHERE title = ?", APP_RATE_TITLE) >= 1
    # one story at several outlets: GDELT's six searches return the same links; each is stored once
    gdelt_rows = c.count("SELECT COUNT(*) FROM news_item WHERE source_id = 'src_gdelt'")
    assert gdelt_rows == 3
    # the association rate, read from APP's stored article (one source by 18:00, Q2), formula checked
    assoc = c.store.latest_observation("gold.pk.khi.association.tola_24k", "level")
    assert assoc is not None and Decimal(assoc.value) == Decimal("422136") and assoc.source_id == "src_app"
    assert assoc.status == "unverified" and "formula_break" not in assoc.flags

    c.sarafa(D1_SARAFA)
    card = c.store.latest_observation("gold.pk.khi.sarafa_card.tola_24k", "level")
    assert Decimal(card.value) == Decimal("418800") and card.source_ts is None and "no_timezone" in card.flags

    got = c.prices(D1_PRICES)
    assert len(got.observations) == 7 and {lg.outcome for lg in got.fetch_logs} == {"ok"}
    c.gold_api(D1_GOLD_API)
    tt = c.store.latest_observation(TT, "sell")
    assert (tt.value, tt.status, tt.observed_at) == ("422156.0000", "unverified", "2026-10-27T12:55:27Z")
    assert tt.stored_at == D1_PRICES and "market_closed" not in tt.flags
    world = c.store.latest_observation(WORLD, "spot")
    assert world.source_id == "src_gold_api" and world.status == "verified"          # two sources within 0.5%
    assert c.store.state("clock", "offset")["offset_seconds"] == 0.0

    # ---- 18:00 PKT: the daily run on the real runner, gateway, readers and write tools
    brief_checks = [FakeStep("ask", {"producer": "news"}, expect=must(
        lambda a: APP_RATE_TITLE in text_of(a) and BR_RATE_TITLE not in text_of(a)))]
    run, runner, fake = c.run_day(D1_CUTOFF, session(D1_CALL, low="412000", high="434000", checks=brief_checks,
                                                     stage2=lambda s: "Call of" not in s))
    assert fake.expect_failures == [] and fake.sessions == 1
    assert run.status == "decided", run.reason
    assert run.mode == "live" and run.as_of == D1_CUTOFF and run.registry_stamp is not None
    assert run.registry_stamp.versions["calendar"] == c.calendar.version
    brief = runner.last_spec.prompt
    assert "Round trip for one 2-tola bar: Rs 4,400 (0.52% of the outlay)" in brief            # the 27 Oct cost line
    assert "QUOTED NEWS" in brief and INJECTED_TITLE in brief and BR_RATE_TITLE not in brief
    g = runner.last_gateway
    assert reference.stage_problems(g.runlog.stage_events(), g.state.gate_run()) == []

    # the call: every id, time and price filled in by code from the store; the snapshot pinned to it
    pred = c.store.record(g.state.prediction_id)
    body = pred.body
    assert body["call"] == "BUY" and body["exit_rules"]["target"] in ("424000", "424000.0000")
    seen = {(m["name"], m["side"]): m for m in body["market_conditions"]}
    assert seen[(TT, "sell")]["value"] == "422156.0000" and seen[(TT, "sell")]["observed_at"] == tt.observed_at
    assert body["provenance"]["model"] == EXAMPLE_MODEL_ID and body["provenance"]["session_id"] == run.session_id
    assert "deadline_at=2026-11-11T19:00:00Z" in body["note"]   # 12 sessions (Iqbal Day 9 Nov is off), fixed now
    assert "baseline=not_yet_available" in body["note"]                 # fewer than 20 trading days stored
    snaps = c.store.records("snapshot")
    assert len(snaps) == 1 and snaps[0].body["decision_hash"] == pred.hash
    snap = snaps[0].body
    packs = json.dumps(snap["packs"])
    assert g.state.stage1_pack_hash in packs and g.state.stage2_pack_hash in packs   # both stages of the pack
    assert snap["blind_view_ref"] == g.state.blind_report_id and snap["decision_id"] == pred.record_id
    injected = next(n for n in c.store.news_search(None, stored_by=D1_CUTOFF) if n.title == INJECTED_TITLE)
    assert injected.item_id in snap["read_ids"]                          # what it saw, by id (and fingerprint)
    reports = c.store.records("report", root_run_id=run.root_run_id)
    stages = sorted(r.body.get("opinion_stage") for r in reports if r.body.get("producer", {}).get("name") ==
                    "predictor")
    assert stages == ["blind", "final"]
    assert verify_chain(c.store).ok
    assert len(c.store.records("lesson_proposal")) == 1
    folder = Path(c.settings.runs_dir) / run.run_id
    archived = "\n".join(p.read_text() for p in folder.iterdir())
    assert INJECTED_TITLE not in archived and FAKE_TOKEN not in archived    # quoted news cut to id + fingerprint
    from goldpaper.knowledge.context import fence_nonce
    nonce = fence_nonce(run.run_id)                                       # this run's fence code (finding 14)
    assert f"<<<END QUOTED NEWS {nonce}>>>" in runner.last_spec.prompt
    assert f"QUOTED NEWS {nonce}" not in (folder / "pack-stage1.txt").read_text()   # fenced blocks became markers
    day1 = c.outbox()
    assert len(day1) == 1 and "Call: BUY one 2-tola bar" in day1[0] and "Paper test, not advice." in day1[0]
    assert "Rs 424,000" in day1[0] and "not yet available" in day1[0] and "11 Nov" in day1[0]
    assert "http" not in day1[0]

    # ---- after the cutoff: the entry reading, then Business Recorder's story (stored after the cutoff)
    c.prices(D1_ENTRY)
    c.news(D1_LATE_NEWS)
    late = [n for n in c.store.news_first_stored_between(D1_CUTOFF, D1_LATE_NEWS) if n.title == BR_RATE_TITLE]
    assert late and late[0].first_stored_at > D1_CUTOFF
    assoc = c.store.latest_observation("gold.pk.khi.association.tola_24k", "level")
    assert assoc.status == "verified"                                   # two outlets agree exactly
    assert c.resolve("2026-10-27T13:16:00Z") == []                       # filled, still open

    # ---- Wed 28 Oct: TT-bar readings; the target is reached at 14:00 PKT; the checks engine resolves the call
    c.prices(D2_MORNING, tt_sell="423000", tt_buy="421800")
    assert c.resolve("2026-10-28T06:16:00Z") == []
    c.prices(D2_TARGET, tt_sell="425200", tt_buy="424100")
    outs = c.resolve("2026-10-28T09:01:00Z")
    assert [(o.component, o.result) for o in outs] == [("call", "came_true")]     # the views wait for 14 days
    out = outs[0]
    expected_net = net_pkr(Decimal("422156"), Decimal("424100"), rules)
    assert expected_net == Decimal("1888") and Decimal(out.net_pkr) == expected_net
    assert out.baseline is None and out.target_id == pred.record_id
    entry_row = c.store.observations(TT, "sell", observed_from="2026-10-27T13:15:00Z")[0]
    assert out.entry_observation_id == entry_row.observation_id
    assert "not_confirmed_today" in entry_row.flags                      # 18:15 PKT, before the day's confirmation
    assert c.resolve("2026-10-28T09:02:00Z") == []                       # outcomes are written once
    assert verify_chain(c.store).ok

    # ---- the scoreboard, recomputed from the records
    board = compute(c.store, Cutoff(run_id=run.run_id, root_run_id=run.run_id, mode="live",
                                    as_of="2026-10-28T09:05:00Z"), rules)
    assert (board.calls_made, board.calls_resolved, board.buy.came_true, board.buy.n) == (1, 1, 1, 1)
    assert board.buy.baseline is None and board.too_few_to_judge
    assert "BUY came true 1 of 1 (100%; baseline not yet available) – too few to judge" in board.lines

    # ---- Wed 18:00 PKT: the next run sees the resolved call in memory, no open calls, and Tuesday's late story
    c.news(D2_NEWS)
    c.prices(D2_PRICES, tt_sell="425200", tt_buy="424100")
    c.gold_api(D2_GOLD_API)
    d2_checks = [
        FakeStep("ask", {"producer": "memory"}, expect=must(lambda a: pred.record_id in text_of(a))),
        FakeStep("ask", {"producer": "news"}, expect=must(lambda a: BR_RATE_TITLE in text_of(a))),
    ]
    run2, runner2, fake2 = c.run_day(D2_CUTOFF, session(D2_CALL, low="415000", high="436000", checks=d2_checks,
                                                        stage2=lambda s: "Call of" not in s))
    assert fake2.expect_failures == [] and run2.status == "decided", run2.reason
    assert BR_RATE_TITLE in runner2.last_spec.prompt and APP_RATE_TITLE not in runner2.last_spec.prompt
    assert len(c.store.records("prediction")) == 2 and verify_chain(c.store).ok

    # ---- the notifier: Wednesday's message carries the resolved call and the scoreboard (file outbox)
    msgs = c.outbox()
    assert len(msgs) == 2
    wed = next(m for m in msgs if "Call: AVOID" in m)
    assert "Resolved today:\n- Call of Tue 27 Oct (BUY): came true, net +Rs 1,888 for the bar after costs" in wed
    assert "(no-skill baseline: not yet available)" in wed and "last session Thu 12 Nov" in wed
    assert "BUY came true 1 of 1" in wed and "too few to judge" in wed and "Paper test, not advice." in wed


# ------------------------------------------------------------------ 2. a no-decision (data) day

def test_no_decision_data_day(cycle):
    c = cycle
    # Mon 26 Oct: a good reading at 17:55 PKT.
    c.news("2026-10-26T12:30:00Z")
    c.prices("2026-10-26T12:55:28Z")
    # Tue 27 Oct: pakgold's page fails inside your tool (503); world spot still arrives from both sources.
    c.news(D1_NEWS)
    got = c.prices(D1_PRICES, pakgold_down=True)
    pak = [lg for lg in got.fetch_logs if lg.source_id == "src_pakgold"]
    assert [(lg.outcome, lg.http_status) for lg in pak] == [("http_error", 503)]          # logged, never guessed
    assert not [o for o in got.observations if o.name == TT]
    assert c.store.state("source", "src_pakgold") is None                 # a 503 is a failure, not a block
    c.gold_api(D1_GOLD_API)

    run, runner, fake = c.run_day(D1_CUTOFF, [FakeStep("ask", {"producer": "prices"})])
    assert run.status == "no_decision_data" and fake.sessions == 0       # no session at all
    assert "TT-bar" in run.reason and "stale" in run.reason
    assert c.store.records("prediction") == [] and c.store.records("report") == []
    events = [e.type for e in c.store.run_events(run.run_id)]
    assert "session_start" not in events and events.count("precheck") >= 2
    msgs = c.outbox()
    assert len(msgs) == 1 and msgs[0].startswith("No decision today, Tue 27 Oct 2026 (data).")
    assert "- TT-bar (Rawalpindi/Islamabad) sell is stale: last read 26 Oct 2026, 17:55 PKT" in msgs[0]
    assert ".;" not in msgs[0]
    assert "Paper test, not advice." in msgs[0]
    # a run that never showed its brief doesn't use up news: the next run still starts from the last 24 h
    assert c.store.last_shown_cutoff("2026-10-28T13:00:00Z") is None


# ------------------------------------------------------------------ 3. a day with every news feed down

def test_all_news_feeds_down_day_then_partial_news(cycle):
    c = cycle
    results = c.news(D1_NEWS, down=True)
    outcomes = sorted({lg.outcome for r in results for lg in r.fetch_logs if lg.source_id != "association"})
    assert set(outcomes) <= {"http_error", "network_error"} and "http_error" in outcomes
    assert c.count("SELECT COUNT(*) FROM news_item") == 0
    assert c.store.states("source") == {}                                # failures never pause a source
    c.prices(D1_PRICES)
    c.gold_api(D1_GOLD_API)

    news_failed = [FakeStep("ask", {"producer": "news"},
                            expect=must(lambda a: a["digest"]["status"] == "failed"))]
    run, runner, fake = c.run_day(D1_CUTOFF, session(D1_CALL, low="412000", high="434000", checks=news_failed))
    assert fake.expect_failures == [] and run.status == "decided", run.reason      # the run continues
    brief = runner.last_spec.prompt
    assert "every news source failed at its last fetch" in brief and "not the same as 'no news'" in brief
    gate = [e for e in c.store.run_events(run.run_id) if e.type == "precheck" and e.data.get("check") == "data"]
    assert gate and gate[0].data["ok"] is True and gate[0].data["news_failed"] is True
    assert len(c.outbox()) == 1 and "Call: BUY" in c.outbox()[0]
    tuesday_call = runner.last_gateway.state.prediction_id

    # Wednesday: only Business Recorder is back. News is partial, never 'no news'; the open call is locked until the
    # blind view, then shown in stage 2 as a fact ("Call of ..."), never as "your view".
    c.news(D2_NEWS, down_hosts=("app.com.pk", "federalreserve.gov", "gdeltproject.org"))
    assert c.count("SELECT COUNT(*) FROM news_item WHERE source_id = 'src_brecorder'") >= 2
    c.prices(D2_PRICES, tt_sell="423000", tt_buy="421800")
    c.gold_api(D2_GOLD_API)
    locked = [FakeStep("get_prediction", {"decision_id": tuesday_call}, expect=must(
                  lambda a: a.get("problems", [{}])[0].get("code") == "RECORD_LOCKED_UNTIL_BLIND")),
              FakeStep("ask", {"producer": "news"}, expect=must(lambda a: a["digest"]["status"] == "partial"))]
    wed_call = dict(D1_CALL, target="425500", stop="417000")
    run2, runner2, fake2 = c.run_day(D2_CUTOFF, session(
        wed_call, low="413000", high="435000", checks=locked,
        stage2=lambda s: "Call of" in s and "Rs 424,000" in s and "your view" not in s.lower()))
    assert fake2.expect_failures == [] and run2.status == "decided", run2.reason
    brief2 = runner2.last_spec.prompt
    assert "News is partial" in brief2 and "every news source failed" not in brief2
    g2 = runner2.last_gateway
    after_blind = g2.dispatch("get_prediction", {"decision_id": tuesday_call})    # unlocked once the blind is in
    assert "problems" not in after_blind and tuesday_call in text_of(after_blind)
    assert len(c.outbox()) == 2 and all("Call: BUY" in m for m in c.outbox())

    # the Sunday summary lists the failed fetches as data gaps
    from goldpaper.cli import weekly_inputs
    gaps = weekly_inputs(c.store, parse_utc("2026-11-01T14:00:00Z"), c.settings.rules)["data_gaps"]
    assert any(g.startswith("feed_brecorder_latest:") for g in gaps)
    assert any(g.startswith("feed_gdelt_gold:") for g in gaps)


# ------------------------------------------------------------------ 4. a replay on the separate store

def test_replay_on_the_separate_store_cannot_see_post_cutoff_rows(cycle):
    c = cycle
    day_one_inputs(c)
    run, runner, fake = c.run_day(D1_CUTOFF, session(D1_CALL, low="412000", high="434000"))
    assert run.status == "decided", run.reason
    live_call = runner.last_gateway.state.prediction_id
    # rows stored after Tuesday's cutoff: a sharp TT-bar move, Business Recorder's story, Wednesday's readings
    c.prices(D1_ENTRY, tt_sell="431000", tt_buy="429800")
    c.news(D1_LATE_NEWS)
    c.prices(D2_TARGET, tt_sell="431500", tt_buy="430300")
    live_records = c.count("SELECT COUNT(*) FROM record")
    live_outbox = c.outbox()

    # the replay store: a separate file, seeded with the live store's source rows (stored_at kept), never records
    rs = c.settings.for_replay()
    assert rs.db_path != c.settings.db_path and rs.mode == "replay" and rs.outbox_dir != c.settings.outbox_dir
    rconn = connect_rw(rs.db_path)
    with pytest.raises(ValueError):
        copy_live_rows(rs.db_path, rconn)                                # never a store into itself
    copied = copy_live_rows(c.settings.db_path, rconn)
    assert copied["observation"] == c.count("SELECT COUNT(*) FROM observation") and copied["news_item"] > 0
    assert copied["shown_cutoff"] == 1                                 # Tuesday's live run showed its brief
    assert copy_live_rows(c.settings.db_path, rconn) == {"fetch_log": 0, "observation": 0, "news_item": 0,
                                                         "shown_cutoff": 0}
    rclock = FrozenClock(D1_CUTOFF)                                      # the replay re-enacts Tuesday's cutoff
    rwriter = LocalWriter(rconn, clock=rclock, registries=c.registries, rules=rs.rules, calendar=c.calendar,
                          articles_dir=rs.articles_dir, live_store=False)
    rstore = SqliteStoreReader(rconn, articles_dir=rs.articles_dir)
    assert rconn.execute("SELECT COUNT(*) FROM observation WHERE stored_at > ?", (D1_CUTOFF,)).fetchone()[0] > 0
    assert rconn.execute("SELECT COUNT(*) FROM news_item WHERE title = ?", (BR_RATE_TITLE,)).fetchone()[0] >= 1

    def nothing_after_the_cutoff(a: dict) -> bool:
        t = text_of(a)
        return "422156" in t.replace(",", "") and "431000" not in t.replace(",", "") \
            and "431500" not in t.replace(",", "")
    checks = [
        FakeStep("ask", {"producer": "prices"}, expect=must(nothing_after_the_cutoff)),
        FakeStep("ask", {"producer": "news"}, expect=must(
            lambda a: APP_RATE_TITLE in text_of(a) and BR_RATE_TITLE not in text_of(a))),
        FakeStep("ask", {"producer": "news", "query": "per tola falls"}, expect=must(
            lambda a: BR_RATE_TITLE not in text_of(a))),
        FakeStep("get_prediction", {"decision_id": live_call}, expect=must(
            lambda a: a.get("problems", [{}])[0].get("code") == "NOT_AVAILABLE_AT_CUTOFF")),
    ]
    fake_r = FakeModel(session(D1_CALL, low="412000", high="434000", checks=checks))
    replay_runner = c.runner(fake_r, settings=rs, store=rstore, writer=rwriter, clock=rclock)
    rrun = replay_runner.run()
    assert fake_r.expect_failures == [] and rrun.status == "decided", rrun.reason
    assert rrun.mode == "replay" and rrun.as_of == D1_CUTOFF
    prompt = replay_runner.last_spec.prompt
    assert BR_RATE_TITLE not in prompt and "431,000" not in prompt and "Rs 4,400" in prompt
    rpred = rstore.record(replay_runner.last_gateway.state.prediction_id)
    assert rpred.run.mode == "replay" and "422156.0000" in text_of(rpred.body)
    assert {r[0] for r in rconn.execute("SELECT DISTINCT mode FROM record")} == {"replay"}
    assert verify_chain(rstore).ok

    # nothing of the replay reaches the live store or the live outbox, and the live writer refuses replay records
    assert c.count("SELECT COUNT(*) FROM record") == live_records
    assert c.count("SELECT COUNT(*) FROM record WHERE mode != 'live'") == 0
    assert c.count("SELECT COUNT(*) FROM run WHERE mode != 'live'") == 0
    assert c.outbox() == live_outbox and len(c.outbox(rs)) == 1
    with pytest.raises(WriteRefused):
        c.writer.append_records([PendingRecord(record_type="report", record_id="rpt_01MEEWA980ST6MBRB9FNXR9C49",
                                               body={"x": 1}, run=RunRef(run_id=rrun.run_id,
                                                                         root_run_id=rrun.run_id, mode="replay"),
                                               as_of=D1_CUTOFF)])
    # the live store's file was never written by the replay (read-only check of the same file)
    ro = connect_ro(c.settings.db_path)
    assert ro.execute("SELECT COUNT(*) FROM run").fetchone()[0] == c.count("SELECT COUNT(*) FROM run")
    ro.close()
    rconn.close()
