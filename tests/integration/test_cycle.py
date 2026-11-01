from __future__ import annotations

import copy
import json
import os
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
from goldpaper.data.collectors import news, prices
from goldpaper.data.collectors.base import CollectContext, run_collector
from goldpaper.data.db import connect_rw
from goldpaper.data.http import HostThrottle
from goldpaper.data.writer import LocalWriter
from goldpaper.output.notifier import OutboxNotifier
from goldpaper.records.chain import verify_chain
from goldpaper.timeutil import UTC, FrozenClock, parse_utc, to_utc_str
from kfixtures import decide, must, shift, stage_events, view

FAKE_TOKEN = "oat-test-" + "y" * 24      # a stand-in login token: never a real one, never an API-key shape
SAMPLE_READ_AT = "2026-10-27T17:50:28Z"  # when the live_gold_rate sample was read (its retrieved_at)
SARAFA_READ_AT = "2026-10-27T16:37:30Z"  # when the sarafa.pk sample was read
TT = "gold.pk.rwp.tt_bar.tola_24k"
WORLD = "gold.world.spot.usd_oz"

# The timeline (UTC; PKT = UTC+5). Tue 27 Oct 2026 is the day of the samples. Each run first collects (cli collect
# all: the live gold rate reader, gold-api.com, the sarafa.pk card, then the news feeds), then decides.
D1_SLOT = "2026-10-27T13:00:00Z"         # Tue 18:00 PKT
D1_PRICES = shift(D1_SLOT, seconds=28)   # the live gold rate reader
D1_CUTOFF = "2026-10-27T13:05:00Z"       # 18:05 PKT: the collection is done; the run's cutoff
D2_SLOT = "2026-10-28T07:00:00Z"         # Wed 12:00 PKT
D2_CUTOFF = "2026-10-28T07:05:00Z"

BR_RATE_TITLE = "Gold price per tola falls Rs1,300 in Pakistan"      # Business Recorder, 18:41 PKT (after the run)
APP_RATE_TITLE = "Gold price decreases by Rs1,300 per tola"            # APP, 16:09 PKT (before it)
INJECTED_TITLE = "(Illustrative) Analysts weigh gold outlook"          # the fixture item that hides instructions

_ISO = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?Z$")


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
    """The live_gold_rate v3 sample as if read at read_at, optionally with other TT-bar prices, or with pakgold's
    page failing (HTTP 503 in the reader's own per-page report, so no local prices at all)."""
    raw = retime(copy.deepcopy(sample), parse_utc(read_at) - parse_utc(SAMPLE_READ_AT))
    # pakgold's base confirmation keeps its real clock time (20:19 PKT in the sample), not the shifted one: at 17:55 or
    # 18:15 PKT the latest confirmation is the previous evening's, so those readings carry not_confirmed_today, as
    # they would live (shifted with the rest it would read 15:24 PKT and hide that).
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
        self.clock = FrozenClock(D1_SLOT)
        self.conn = connect_rw(self.settings.db_path)
        self.writer = LocalWriter(self.conn, clock=self.clock, registries=registries, rules=self.settings.rules,
                                  calendar=calendar, articles_dir=self.settings.articles_dir, live_store=True)
        self.store = self.writer.reader
        # the host throttle's waits move the frozen clock, as real waits would
        throttle = HostThrottle(self.clock, sleep=lambda s: self.clock.advance(seconds=s),
                                state_dir=self.settings.locks_dir)
        self.ctx = CollectContext(settings=self.settings, registries=registries, clock=self.clock,
                                  transport=transport, store=self.store, throttle=throttle)
        self.routes = {r["url"]: r for r in json.loads((fixtures_dir / "http_map.json").read_text())["routes"]}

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
        return run_collector(prices.GoldApiCollector(), self.ctx, self.writer)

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
        return [run_collector(news.FeedCollector(f["feed_id"]), self.ctx, self.writer)
                for f in self.registries.active_feeds() if f["kind"] in ("rss", "wp_rest", "gdelt_doc")]

    def collect(self, slot: str, *, down: bool = False, down_hosts: Sequence[str] = (), **prices: Any) -> list:
        """`collect all` at the start of the run of `slot`: the live gold rate, world spot, the sarafa.pk card, news."""
        self.prices(shift(slot, seconds=28), **prices)
        self.gold_api(shift(slot, seconds=35))
        self.sarafa(shift(slot, seconds=40))
        return self.news(shift(slot, minutes=1), down=down, down_hosts=down_hosts)

    # --- the run (PHASE1 flow 6–12)
    def run_day(self, at: str, steps: Sequence[FakeStep]):
        s, c, st, w = self.settings, self.clock, self.store, self.writer
        c.set(at)
        fake = FakeModel(list(steps))
        runner = DailyRunner(settings=s, clock=c, backend=fake, environ={"CLAUDE_CODE_OAUTH_TOKEN": FAKE_TOKEN},
                             store=st, writer=w, registries=self.registries, calendar=self.calendar,
                             notifier=OutboxNotifier(s.outbox_dir, c),
                             governor=BudgetGovernor(store=st, writer=w, rules=s.rules, clock=c),
                             euid=os.stat(s.agent_home).st_uid + 4242, sleep=lambda sec: c.advance(seconds=sec))
        return runner.run(), runner, fake

    def outbox(self) -> list[str]:
        return [p.read_text() for p in sorted(Path(self.settings.outbox_dir).rglob("*.txt"))]

    def count(self, sql: str, *params: Any) -> int:
        return self.conn.execute(sql, params).fetchone()[0]


@pytest.fixture
def cycle(settings, agent_home, registries, calendar, fake_transport, fixtures_dir, sample_live_gold_rate,
          sample_sarafa_card):
    c = Cycle(settings=replace(settings, agent_home=agent_home), registries=registries, calendar=calendar,
              transport=fake_transport, fixtures_dir=fixtures_dir, live_sample=sample_live_gold_rate,
              sarafa_sample=sample_sarafa_card)
    yield c
    c.conn.close()


def text_of(answer: dict) -> str:
    return json.dumps(answer, ensure_ascii=False, default=str)


def session(decision: dict, *, checks: Sequence[FakeStep] = (),
            stage2: Callable[[str], bool] = lambda s: True) -> list[FakeStep]:
    """One run's session as the skills describe it: read prices, sort news, blind view, see the portfolio (stage 2),
    exactly one decision."""
    return [
        FakeStep("Skill", {"skill": "read-prices"}),
        FakeStep("ask", {"producer": "prices"}, expect=must(lambda a: "digest" in a)),
        FakeStep("convert_units", {"value": "1", "from_unit": "troy_ounce", "to_unit": "tola", "kind": "amount"},
                 expect=must(lambda a: a["result"] == "2.6666666667")),
        FakeStep("convert_currency", {"amount": "1000", "from": "USD", "to": "PKR"},
                 expect=must(lambda a: a["source"] == "pakgold.net" and a["buy"]["status"] == "unverified")),
        FakeStep("Skill", {"skill": "sort-news"}),
        FakeStep("ask", {"producer": "news"}, expect=must(lambda a: "digest" in a)),
        *checks,
        FakeStep("Skill", {"skill": "form-view"}),
        FakeStep("write_opinion", view(), expect=must(lambda a: a.get("receipt", {}).get("status") == "accepted"
                                                      and isinstance(a.get("stage2"), str) and stage2(a["stage2"]))),
        FakeStep("Skill", {"skill": "decide-trade"}),
        FakeStep("write_decision", decision, expect=must(lambda a: a.get("status") == "accepted")),
        FakeStep("Skill", {"skill": "self-check"}),
    ]


def test_full_cycle_from_fixtures_to_the_outbox(cycle, reference):
    c = cycle
    # ---- Tue 27 Oct, 18:00 PKT: the run's collection → writer (checks, dedupe)
    news_results = c.collect(D1_SLOT)
    logs = [lg for r in news_results for lg in r.fetch_logs]
    assert logs and {lg.outcome for lg in logs} == {"ok"}                    # one fetch-log row per request
    assert c.count("SELECT COUNT(*) FROM news_item WHERE title = ?", BR_RATE_TITLE) == 0   # not published yet
    assert c.count("SELECT COUNT(*) FROM news_item WHERE title = ?", APP_RATE_TITLE) >= 1
    # one story at several outlets: GDELT's six searches return the same links; each is stored once
    gdelt_rows = c.count("SELECT COUNT(*) FROM news_item WHERE source_id = 'src_gdelt'")
    assert gdelt_rows == 3
    card = c.store.latest_observation("gold.pk.khi.sarafa_card.tola_24k", "level")
    assert Decimal(card.value) == Decimal("418800") and card.source_ts is None and "no_timezone" in card.flags
    tt = c.store.latest_observation(TT, "sell")
    assert (tt.value, tt.status, tt.observed_at) == ("422156.0000", "unverified", "2026-10-27T13:00:27Z")
    assert tt.stored_at == D1_PRICES and "market_closed" not in tt.flags
    assert tt.extra["checks"]["parity_gap_pct"] == "-0.5564"     # within 10% of $4,061.16 × 0.375 × the dollar mid
    world = c.store.latest_observation(WORLD, "spot")
    assert world.source_id == "src_gold_api" and world.status == "verified"          # two sources within 0.5%
    assert c.store.state("clock", "offset")["offset_seconds"] == 0.0

    # ---- then the run on the real runner, gateway, readers and write tools
    brief_checks = [FakeStep("ask", {"producer": "news"}, expect=must(
        lambda a: APP_RATE_TITLE in text_of(a) and BR_RATE_TITLE not in text_of(a)))]
    run, runner, fake = c.run_day(D1_CUTOFF, session(decide("BUY", 2), checks=brief_checks,
                                                     stage2=lambda s: "- Cash: Rs 1,000,000\n- Tolas held: 0" in s))
    assert fake.expect_failures == [] and fake.sessions == 1
    assert run.status == "decided", run.reason
    assert run.mode == "live" and run.as_of == D1_CUTOFF and run.scheduled_for == D1_SLOT
    assert run.registry_stamp is not None and run.registry_stamp.versions["calendar"] == c.calendar.version
    brief = runner.last_spec.prompt
    assert "BUY n costs n × (TT-bar sell Rs 422,156 + Rs 2,000 packing) = n × Rs 424,156" in brief   # 27 Oct costs
    assert "QUOTED NEWS" in brief and INJECTED_TITLE in brief and BR_RATE_TITLE not in brief
    g = runner.last_gateway
    assert reference.stage_problems(stage_events(g.runlog), g.state.gate_run()) == []

    # the decision: every id, time and price filled in by code from the store; the snapshot pinned to it
    pred = c.store.record(g.state.decision_id)
    body = pred.body
    assert (body["action"], body["tolas"], body["fill"]["price"], body["fill"]["amount"]) == \
        ("BUY", 2, "422156.00", "848312.00") and body["fill"]["observation_id"] == tt.observation_id
    seen = {(m["name"], m["side"]): m for m in body["market_conditions"]}
    assert seen[(TT, "sell")]["value"] == "422156.0000" and seen[(TT, "sell")]["observed_at"] == tt.observed_at
    assert body["provenance"]["model"] == EXAMPLE_MODEL_ID and body["provenance"]["session_id"] == run.session_id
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
    assert stages == ["blind"] and verify_chain(c.store).ok
    evs = c.store.run_events(run.run_id)                                  # the run log, hash-chained per run
    assert [e.seq for e in evs] == list(range(1, len(evs) + 1))
    assert all(b.prev_hash == a.hash for a, b in zip(evs, evs[1:]))
    folder = Path(c.settings.runs_dir) / run.run_id
    archived = "\n".join(p.read_text() for p in folder.iterdir())
    assert INJECTED_TITLE not in archived and FAKE_TOKEN not in archived    # quoted news cut to id + fingerprint
    from goldpaper.knowledge.context import fence_nonce
    nonce = fence_nonce(run.run_id)                                       # this run's fence code
    assert f"<<<END QUOTED NEWS {nonce}>>>" in runner.last_spec.prompt
    assert f"QUOTED NEWS {nonce}" not in (folder / "pack-stage1.txt").read_text()   # fenced blocks became markers
    day1 = c.outbox()
    assert len(day1) == 1 and "Decision: BUY 2 tolas (paper only)." in day1[0] and "Paper test, not advice." in day1[0]
    assert "Fill: 2 × (Rs 422,156 TT-bar sell + Rs 2,000 packing) = Rs 848,312." in day1[0]
    assert "- Cash: Rs 151,688\n- Tolas held: 2 (average cost Rs 424,156 a tola)" in day1[0]
    assert "http" not in day1[0]

    # ---- Wed 12:00 PKT: the next run collects Tuesday evening's story (published after Tuesday's run) and sees
    # Tuesday's purchase in its portfolio, after its blind view
    c.collect(D2_SLOT, tt_sell="425200", tt_buy="424100")
    late = [n for n in c.store.news_first_stored_between(D1_CUTOFF, D2_CUTOFF) if n.title == BR_RATE_TITLE]
    assert late and late[0].first_stored_at > D1_CUTOFF
    d2_checks = [FakeStep("ask", {"producer": "news"}, expect=must(lambda a: BR_RATE_TITLE in text_of(a)))]
    run2, runner2, fake2 = c.run_day(D2_CUTOFF, session(decide("SELL", 1), checks=d2_checks,
                                                        stage2=lambda s: "Tolas held: 2" in s))
    assert fake2.expect_failures == [] and run2.status == "decided", run2.reason
    assert run2.scheduled_for == D2_SLOT
    assert BR_RATE_TITLE in runner2.last_spec.prompt and APP_RATE_TITLE not in runner2.last_spec.prompt
    assert len(c.store.records("decision")) == 2 and verify_chain(c.store).ok
    # Tuesday's run cannot read anything stored after its cutoff, such as Wednesday's blind view
    later = g.dispatch("get_report", {"report_id": runner2.last_gateway.state.blind_report_id})
    assert later["problems"][0]["code"] == "NOT_AVAILABLE_AT_CUTOFF"

    # ---- the notifier: one message per run (file outbox)
    msgs = c.outbox()
    assert len(msgs) == 2
    wed = next(m for m in msgs if "Decision: SELL 1 tola" in m)
    assert "Fill: 1 × Rs 424,100 TT-bar buy = Rs 424,100." in wed and "Realised P&L: -Rs 56" in wed
    assert "Paper test, not advice." in wed


def test_no_decision_data_day(cycle):
    c = cycle
    c.collect("2026-10-26T13:00:00Z")                                       # Mon 26 Oct 18:00 PKT: a good collection
    # Tue 27 Oct 18:00 PKT: pakgold's page fails inside the reader (503); world spot still arrives from both sources.
    c.collect(D1_SLOT, pakgold_down=True)
    pak = [lg for lg in c.store.fetch_logs(feed_id="feed_live_gold_rate", since=D1_SLOT)
           if lg.source_id == "src_pakgold"]
    assert [(lg.outcome, lg.http_status) for lg in pak] == [("http_error", 503)]          # logged, never guessed
    assert c.store.latest_observation(TT, "sell").observed_at < D1_SLOT                     # Monday's is the latest
    assert c.store.state("source", "src_pakgold") is None                 # a 503 is a failure, not a block

    run, runner, fake = c.run_day(D1_CUTOFF, [FakeStep("ask", {"producer": "prices"})])
    assert run.status == "no_decision_data" and fake.sessions == 0       # no session at all
    assert "TT-bar" in run.reason and "not read by this run's collection" in run.reason
    assert c.store.records("decision") == [] and c.store.records("report") == []
    events = [e.type for e in c.store.run_events(run.run_id)]
    assert "session_start" not in events and events.count("precheck") >= 2
    msgs = c.outbox()
    assert len(msgs) == 1 and msgs[0].startswith("No decision today, Tue 27 Oct 2026 (data).")
    assert "- TT-bar (Rawalpindi/Islamabad) sell was not read by this run's collection: last read 26 Oct 2026, " \
           "18:00 PKT." in msgs[0]
    assert ".;" not in msgs[0]
    assert "Paper test, not advice." in msgs[0]
    # a run that never showed its brief doesn't use up news: the next run still starts from the last 24 h
    assert c.store.last_shown_cutoff("2026-10-28T13:00:00Z") is None


def test_all_news_feeds_down_day_then_partial_news(cycle):
    c = cycle
    results = c.collect(D1_SLOT, down=True)
    outcomes = sorted({lg.outcome for r in results for lg in r.fetch_logs})
    assert set(outcomes) <= {"http_error", "network_error"} and "http_error" in outcomes
    assert c.count("SELECT COUNT(*) FROM news_item") == 0
    assert c.store.states("source") == {}                                # failures never pause a source

    news_failed = [FakeStep("ask", {"producer": "news"},
                            expect=must(lambda a: a["digest"]["status"] == "failed"))]
    run, runner, fake = c.run_day(D1_CUTOFF, session(decide("BUY", 2), checks=news_failed))
    assert fake.expect_failures == [] and run.status == "decided", run.reason      # the run continues
    brief = runner.last_spec.prompt
    assert "every news source failed at its last fetch" in brief and "not the same as 'no news'" in brief
    gate = [e for e in c.store.run_events(run.run_id) if e.type == "precheck" and e.data.get("check") == "data"]
    assert gate and gate[0].data["ok"] is True and gate[0].data["news_failed"] is True
    assert len(c.outbox()) == 1 and "Decision: BUY 2 tolas" in c.outbox()[0]
    tuesday_view = runner.last_gateway.state.blind_report_id

    # Wednesday: only Business Recorder is back. News is partial, never 'no news'; Tuesday's view is locked until the
    # blind view, then the portfolio is shown in stage 2 as facts, never as "your view".
    c.collect(D2_SLOT, down_hosts=("app.com.pk", "federalreserve.gov", "gdeltproject.org"), tt_sell="423000",
              tt_buy="421800")
    assert c.count("SELECT COUNT(*) FROM news_item WHERE source_id = 'src_brecorder'") >= 2
    locked = [FakeStep("get_report", {"report_id": tuesday_view}, expect=must(
                  lambda a: a.get("problems", [{}])[0].get("code") == "RECORD_LOCKED_UNTIL_BLIND")),
              FakeStep("ask", {"producer": "news"}, expect=must(lambda a: a["digest"]["status"] == "partial"))]
    run2, runner2, fake2 = c.run_day(D2_CUTOFF, session(
        decide("HOLD"), checks=locked,
        stage2=lambda s: "Tolas held: 2 (average cost Rs 424,156 a tola)" in s and "your view" not in s.lower()))
    assert fake2.expect_failures == [] and run2.status == "decided", run2.reason
    brief2 = runner2.last_spec.prompt
    assert "News is partial" in brief2 and "every news source failed" not in brief2
    g2 = runner2.last_gateway
    after_blind = g2.dispatch("get_report", {"report_id": tuesday_view})    # unlocked once the blind is in
    assert "problems" not in after_blind and tuesday_view in text_of(after_blind)
    assert [m.splitlines()[2] for m in c.outbox()] == ["Decision: BUY 2 tolas (paper only).",
                                                        "Decision: HOLD (paper only)."]
