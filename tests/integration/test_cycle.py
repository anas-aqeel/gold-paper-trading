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
from typing import Any, Sequence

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
from goldpaper.decision import ledger
from goldpaper.output.notifier import OutboxNotifier
from goldpaper.records.chain import verify_chain
from goldpaper.timeutil import UTC, FrozenClock, parse_utc, to_utc_str
from kfixtures import decide, must, reasoning, shift, stage_events

FAKE_TOKEN = "oat-test-" + "y" * 24      # a stand-in login token: never a real one, never an API-key shape
SAMPLE_READ_AT = "2026-10-27T17:50:28Z"  # when the live_gold_rate sample was read (its retrieved_at)
SARAFA_READ_AT = "2026-10-27T16:37:30Z"  # when the sarafa.pk sample was read
TT = "gold.pk.rwp.tt_bar.tola_24k"
WORLD = "gold.world.spot.usd_oz"

# The timeline (UTC; PKT = UTC+5): Tue 27 to Thu 29 Oct 2026 (the samples were read on the 27th), runs at 12:00 and
# 18:00 PKT. Each run first collects (cli collect all: the live gold rate reader, gold-api.com, the sarafa.pk card,
# then the news feeds), then decides at its cutoff, 5 minutes after its slot.
D1_NOON, D1_EVE = "2026-10-27T07:00:00Z", "2026-10-27T13:00:00Z"
D2_NOON, D2_EVE = "2026-10-28T07:00:00Z", "2026-10-28T13:00:00Z"
D3_NOON, D3_EVE = "2026-10-29T07:00:00Z", "2026-10-29T13:00:00Z"


def cutoff(slot: str) -> str:
    return shift(slot, minutes=5)


BR_RATE_TITLE = "Gold price per tola falls Rs1,300 in Pakistan"      # Business Recorder, 18:41 PKT (after the run)
APP_RATE_TITLE = "Gold price decreases by Rs1,300 per tola"            # APP, 16:09 PKT (before it)
INJECTED_TITLE = "(Illustrative) Analysts weigh gold outlook"          # the fixture item that hides instructions
WEEKLY_URL = "https://example.org/illustrative/gold-weekly"             # a web search result
FED_URL = "https://example.org/illustrative/fed-statement"              # a page the agent fetches
SEARCH = {"query": "gold price trend last three months", "durationSeconds": 1.2, "results": [
    {"tool_use_id": "srvtoolu_01", "content": [{"title": "(Illustrative) Gold weekly outlook", "url": WEEKLY_URL}]},
    "(Illustrative) Gold rose about 4% over three months as the dollar eased."]}
PAGE = {"bytes": 1200, "code": 200, "codeText": "OK", "durationMs": 310, "url": FED_URL,
        "result": "(Illustrative) The Fed held rates and signalled cuts next year."}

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
        self.clock = FrozenClock(D1_NOON)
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
    def run(self, at: str, steps: Sequence[FakeStep], *, error_class: str | None = None):
        s, c, st, w = self.settings, self.clock, self.store, self.writer
        c.set(at)
        fake = FakeModel(list(steps), error_class=error_class)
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


def session(decision: dict, *, checks: Sequence[FakeStep] = (), refused: Sequence[FakeStep] = ()) -> list[FakeStep]:
    """One run's session as the agent might choose it: prices and conversions, the price history, news and its
    history, a web search and a fetch, the reasoning citing what it read (a brief price, the first news item, the
    fetched page), exactly one decision (after any `refused` writes)."""
    return [
        FakeStep("Skill", {"skill": "research"}),
        FakeStep("ask", {"producer": "prices"}, expect=must(lambda a: "digest" in a)),
        FakeStep("convert_units", {"value": "1", "from_unit": "troy_ounce", "to_unit": "tola", "kind": "amount"},
                 expect=must(lambda a: a["result"] == "2.6666666667")),
        FakeStep("convert_currency", {"amount": "1000", "from": "USD", "to": "PKR"},
                 expect=must(lambda a: a["source"] == "pakgold.net" and a["buy"]["status"] == "unverified")),
        FakeStep("price_history", {"series": TT, "days": 90}, expect=must(lambda a: a["rows"])),
        FakeStep("ask", {"producer": "news"}, expect=must(lambda a: "digest" in a)),
        FakeStep("news_history", {"days": 30}, expect=must(lambda a: "items" in a)),
        *checks,
        FakeStep("WebSearch", {"query": SEARCH["query"]}, response=SEARCH),
        FakeStep("WebFetch", {"url": FED_URL, "prompt": "What did the Fed decide?"}, response=PAGE),
        FakeStep("Skill", {"skill": "challenge-premises"}),
        FakeStep("write_reasoning", lambda st: reasoning(st, evidence=[
            st.read_ids[0], *[i for i in st.read_ids if i.startswith("nws_")][:1], FED_URL]),
                 expect=must(lambda a: a.get("status") == "accepted")),
        FakeStep("Skill", {"skill": "decide-trade"}),
        *refused,
        FakeStep("write_decision", decision, expect=must(lambda a: a.get("status") == "accepted")),
    ]


def email(text: str) -> tuple[str, str | None, list[str]]:
    """A run's email: its first line, its trade line, its balance sheet."""
    lines = text.splitlines()
    sheet = lines[lines.index("Balance sheet:") + 1:]
    return lines[0], next((x for x in lines if x.startswith("Trade: ")), None), [x[2:] for x in sheet[:sheet.index("")]]


def sheet(cash: str, held: str, realised: str, rest: Sequence[str]) -> list[str]:
    return [f"Cash: Rs {cash}", f"Tolas held: {held}", f"Realised P&L: {realised}", *rest]


AVG2, AVG1 = "2 (average cost Rs 424,156 a tola)", "1 (average cost Rs 424,156 a tola)"


def bh(value: str, vs: str = "Rs 0 (0.00%)") -> list[str]:
    return [f"Buy-and-hold: Rs {value} (2 tolas bought at the TT-bar sell Rs 422,156 plus packing)",
            f"Net worth vs buy-and-hold: {vs}"]


EMAILS = [   # every run's email over the three days, in order
    ("Buy 2 tolas (Tue 27 Oct 2026, 12:00 run, paper only).",
     "Trade: 2 tolas × (Rs 422,156 TT-bar sell + Rs 2,000 packing) = Rs 848,312 paid.",
     sheet("151,688", AVG2, "Rs 0", ["Unrealised P&L: -Rs 6,400 (at the TT-bar buy Rs 420,956)",
                                     "Net worth: Rs 993,600", *bh("993,600")])),
    ("Hold, keep the 2 tolas (Tue 27 Oct 2026, 18:00 run, paper only).", None,
     sheet("151,688", AVG2, "Rs 0", ["Unrealised P&L: -Rs 6,400 (at the TT-bar buy Rs 420,956)",
                                     "Net worth: Rs 993,600", *bh("993,600")])),
    ("Hold, keep the 2 tolas (Wed 28 Oct 2026, 12:00 run, paper only).", None,   # the retry; BUY 1 refused for cash
     sheet("151,688", AVG2, "Rs 0", ["Unrealised P&L: -Rs 112 (at the TT-bar buy Rs 424,100)",
                                     "Net worth: Rs 999,888", *bh("999,888")])),
    ("Wed 28 Oct 2026, 18:00 run: no decision (data).", None,
     sheet("151,688", AVG2, "Rs 0", ["Unrealised P&L and net worth: not available (the TT-bar buy at the cutoff is "
                                     "missing, failed or suspect)."])),
    ("Sell 1 tola (Thu 29 Oct 2026, 12:00 run, paper only).",
     "Trade: 1 tola × Rs 430,000 TT-bar buy = Rs 430,000 received.",
     sheet("581,688", AVG1, "+Rs 5,844", ["Unrealised P&L: +Rs 5,844 (at the TT-bar buy Rs 430,000)",
                                          "Net worth: Rs 1,011,688", *bh("1,011,688")])),
    ("Sell 1 tola (Thu 29 Oct 2026, 18:00 run, paper only).",
     "Trade: 1 tola × Rs 432,500 TT-bar buy = Rs 432,500 received.",
     sheet("1,014,188", "0", "+Rs 14,188", ["Unrealised P&L: Rs 0 (at the TT-bar buy Rs 432,500)",
                                            "Net worth: Rs 1,014,188", *bh("1,016,688", "-Rs 2,500 (-0.25%)")])),
]


def test_three_days_of_two_runs_from_fixtures_to_the_outbox(cycle, reference):
    c = cycle
    # ---- Tue 12:00 PKT: the run's collection → writer (checks), then BUY 2 at the sample's TT-bar sell
    c.collect(D1_NOON)
    tt = c.store.latest_observation(TT, "sell")
    assert (tt.value, tt.status, tt.observed_at) == ("422156.0000", "unverified", "2026-10-27T07:00:27Z")
    assert tt.stored_at == shift(D1_NOON, seconds=28) and "market_closed" not in tt.flags
    assert tt.extra["checks"]["parity_gap_pct"] == "-0.5564"     # within 10% of $4,061.16 × 0.375 × the dollar mid
    world = c.store.latest_observation(WORLD, "spot")
    assert world.source_id == "src_gold_api" and world.status == "verified"          # two sources within 0.5%
    card = c.store.latest_observation("gold.pk.khi.sarafa_card.tola_24k", "level")
    assert Decimal(card.value) == Decimal("418800") and card.source_ts is None and "no_timezone" in card.flags
    assert c.store.state("clock", "offset")["offset_seconds"] == 0.0
    run, runner, fake = c.run(cutoff(D1_NOON), session(decide("BUY", 2)))
    assert fake.expect_failures == [] and run.status == "decided", run.reason
    assert "- Cash: Rs 1,000,000\n- Tolas held: 0" in runner.last_spec.prompt, "the portfolio is in the brief"
    assert run.mode == "live" and run.as_of == cutoff(D1_NOON) and run.scheduled_for == D1_NOON
    assert run.registry_stamp is not None and run.registry_stamp.versions["calendar"] == c.calendar.version
    assert "BUY n costs n × (TT-bar sell Rs 422,156 + Rs 2,000 packing) = n × Rs 424,156" in runner.last_spec.prompt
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
    (snap,) = [s.body for s in c.store.records("snapshot")]
    assert snap["decision_hash"] == pred.hash and snap["decision_id"] == pred.record_id
    assert snap["brief"] == g.state.brief_hash and (Path(c.settings.packs_dir) / snap["brief"][7:]).is_file()
    (rsn,) = [r.body for r in c.store.records("reasoning")]          # written before the decision
    assert snap["reasoning_ref"] == rsn["reasoning_id"] == g.state.reasoning_id
    *ids, url = rsn["scenarios"][0]["evidence"]                      # its evidence: what the run read, and a page
    assert set(ids) <= set(snap["read_ids"]) and url == FED_URL
    assert [(w["tool"], w["input"], w["urls"]) for w in snap["web"]] == [
        ("WebSearch", SEARCH["query"], [WEEKLY_URL]), ("WebFetch", FED_URL, [FED_URL])]   # what it read on the web
    assert all(w["result_hash"].startswith("sha256:") for w in snap["web"])
    assert [e.data["input"] for e in c.store.run_events(run.run_id) if e.type == "web"] == [SEARCH["query"], FED_URL]
    assert {r.body["producer"]["name"] for r in c.store.records("report", root_run_id=run.root_run_id)} == \
        {"prices", "news"}, "the agent writes no opinion Report: only its reasoning and decision"
    evs = c.store.run_events(run.run_id)                                  # the run log, hash-chained per run
    assert [e.seq for e in evs] == list(range(1, len(evs) + 1))
    assert all(b.prev_hash == a.hash for a, b in zip(evs, evs[1:]))

    # ---- Tue 18:00 PKT: the afternoon's news (APP's rate story, the item hiding instructions; not Business
    # Recorder's, published at 18:41); HOLD
    news_results = c.collect(D1_EVE)
    logs = [lg for r in news_results for lg in r.fetch_logs]
    assert {lg.outcome for lg in logs} == {"ok", "not_modified"}    # a fetch-log row per request; some unchanged
    assert c.count("SELECT COUNT(*) FROM news_item WHERE title = ?", BR_RATE_TITLE) == 0
    assert c.count("SELECT COUNT(*) FROM news_item WHERE title = ?", APP_RATE_TITLE) >= 1
    # GDELT's one search: each of its links stored once
    assert c.count("SELECT COUNT(*) FROM news_item WHERE source_id = 'src_gdelt'") == 3
    brief_checks = [FakeStep("ask", {"producer": "news"}, expect=must(
        lambda a: APP_RATE_TITLE in text_of(a) and BR_RATE_TITLE not in text_of(a)))]
    run, runner, fake = c.run(cutoff(D1_EVE), session(decide("HOLD"), checks=brief_checks))
    assert fake.expect_failures == [] and run.status == "decided", run.reason
    assert f"Tolas held: {AVG2}" in runner.last_spec.prompt and INJECTED_TITLE not in runner.last_spec.prompt
    g = runner.last_gateway
    injected = next(n for n in c.store.news_search(None, stored_by=cutoff(D1_EVE)) if n.title == INJECTED_TITLE)
    assert injected.item_id in c.store.records("snapshot")[-1].body["read_ids"]   # what it saw, by id (and fingerprint)
    folder = Path(c.settings.runs_dir) / run.run_id
    archived = "\n".join(p.read_text() for p in folder.iterdir())
    assert INJECTED_TITLE not in archived and FAKE_TOKEN not in archived    # quoted news cut to its id marker
    assert "[quoted news cut: " in archived and (folder / "brief.txt").read_text() == runner.last_spec.prompt

    # ---- Wed 12:00 PKT: the session crashes; the unit starts the run again 30 min later (collect, then decide). The
    # retry sees Tuesday evening's story; BUY 1 is refused for cash (Rs 427,200 > Rs 151,688), then HOLD
    c.collect(D2_NOON, tt_sell="425200", tt_buy="424100")
    crashed, _, fake = c.run(cutoff(D2_NOON), session(decide("HOLD"))[:2], error_class="crash")
    assert (crashed.status, crashed.attempt, fake.sessions, len(c.outbox())) == ("failed", 1, 1, 2)   # no email yet
    retry_at = shift(D2_NOON, minutes=30)
    c.collect(retry_at, tt_sell="425200", tt_buy="424100")
    late = [n for n in c.store.news_first_stored_between(cutoff(D1_EVE), retry_at) if n.title == BR_RATE_TITLE]
    assert late and late[0].first_stored_at > cutoff(D1_EVE)
    cash_refusal = FakeStep("write_decision", decide("BUY", 1), expect=must(
        lambda a: a["status"] == "rejected" and "BUY 1 costs Rs 427,200" in text_of(a)
        and "more than the cash of Rs 151,688. The most you can buy is 0." in text_of(a)))
    d2_checks = [FakeStep("ask", {"producer": "news"}, expect=must(      # news since the last run that saw news
        lambda a: BR_RATE_TITLE in text_of(a) and APP_RATE_TITLE not in text_of(a)))]
    run, runner, fake = c.run(cutoff(retry_at), session(decide("HOLD"), checks=d2_checks, refused=[cash_refusal]))
    assert fake.expect_failures == [] and run.status == "decided", run.reason
    assert (run.attempt, run.scheduled_for, run.as_of) == (2, D2_NOON, cutoff(retry_at))   # never backdated
    # Tuesday's run cannot read anything stored after its cutoff, such as Wednesday's prices Report
    later = g.dispatch("get_report", {"report_id": runner.last_gateway.state.seen[0]["report_id"]})
    assert later["problems"][0]["code"] == "NOT_AVAILABLE_AT_CUTOFF"

    # ---- Wed 18:00 PKT: the TT-bar reads more than 10% above parity → suspect → no session, no decision (data)
    c.collect(D2_EVE, tt_sell="470000", tt_buy="468800")
    run, _, fake = c.run(cutoff(D2_EVE), [FakeStep("ask", {"producer": "prices"})])
    assert (run.status, fake.sessions) == ("no_decision_data", 0) and "is suspect" in run.reason

    # ---- Thu 12:00 and 18:00 PKT: SELL 1, then SELL the last tola
    c.collect(D3_NOON, tt_sell="431200", tt_buy="430000")
    run, runner, fake = c.run(cutoff(D3_NOON), session(decide("SELL", 1)))
    assert fake.expect_failures == [] and run.status == "decided" and f"Tolas held: {AVG2}" in runner.last_spec.prompt
    c.collect(D3_EVE, tt_sell="433700", tt_buy="432500")
    run, runner, fake = c.run(cutoff(D3_EVE), session(decide("SELL", 1)))
    assert fake.expect_failures == [] and run.status == "decided" and f"Tolas held: {AVG1}" in runner.last_spec.prompt

    # ---- the record chain and the final books; one email per run
    assert [r.body["action"] for r in c.store.records("decision")] == ["BUY", "HOLD", "HOLD", "SELL", "SELL"]
    assert len(c.store.records("snapshot")) == len(c.store.records("reasoning")) == 5 and verify_chain(c.store).ok
    final = ledger.book_of(ledger.decisions(c.store, runner.last_gateway.state.cutoff), c.settings.rules)
    assert final == ledger.Book(Decimal("1014188.00"), 0, Decimal("0.00"), Decimal("14188.00"))
    msgs = c.outbox()
    assert [email(m) for m in msgs] == EMAILS
    assert all(m.endswith("Paper test, not advice.\n") for m in msgs)
    assert [x for m in msgs for x in m.splitlines() if "http" in x] == [f"- Read {FED_URL}"] * 5   # pages it read only
    assert ["\nScenarios weighed:\n- up, kept: " in m for m in msgs] == [True, True, True, False, True, True]
    assert msgs[0].splitlines()[1:3] == [
        "Why: (Illustrative) World strength usually reaches the local rate late.",
        "What would change its mind: (Illustrative) World spot falls 2% by the next run."]
    assert msgs[0].endswith(   # the details end with what it read: its search, the page, the news it cited
        "\nIf it loses, likely why: (Illustrative) The rupee firmed and the TT-bar fell.\n\nSources read:\n"
        f'- Searched "{SEARCH["query"]}"\n- Read {FED_URL}\n'
        "- News: (Illustrative) Central banks keep buying gold (GDELT)\n\nPaper test, not advice.\n")
    assert msgs[3].splitlines()[1:6] == [
        "Why: The data below failed its checks, so no session was started.", "", "Data that failed:",
        "- TT-bar (Rawalpindi/Islamabad) sell is suspect: 10.71% from parity (Rs 424,518): more than 10%, maybe a "
        "wrong unit such as a per-10 g price read as per tola.",
        "- TT-bar (Rawalpindi/Islamabad) buy is suspect: 10.43% from parity (Rs 424,518): more than 10%, maybe a "
        "wrong unit such as a per-10 g price read as per tola."]


def test_no_decision_data_day(cycle):
    c = cycle
    c.collect("2026-10-26T13:00:00Z")                                       # Mon 26 Oct 18:00 PKT: a good collection
    # Tue 27 Oct 18:00 PKT: pakgold's page fails inside the reader (503); world spot still arrives from both sources.
    c.collect(D1_EVE, pakgold_down=True)
    pak = [lg for lg in c.store.fetch_logs(feed_id="feed_live_gold_rate", since=D1_EVE)
           if lg.source_id == "src_pakgold"]
    assert [(lg.outcome, lg.http_status) for lg in pak] == [("http_error", 503)]          # logged, never guessed
    assert c.store.latest_observation(TT, "sell").observed_at < D1_EVE                      # Monday's is the latest
    assert c.store.state("source", "src_pakgold") is None                 # a 503 is a failure, not a block

    run, runner, fake = c.run(cutoff(D1_EVE), [FakeStep("ask", {"producer": "prices"})])
    assert run.status == "no_decision_data" and fake.sessions == 0       # no session at all
    assert "TT-bar" in run.reason and "not read by this run's collection" in run.reason
    assert c.store.records("decision") == [] and c.store.records("report") == []
    events = [e.type for e in c.store.run_events(run.run_id)]
    assert "session_start" not in events and events.count("precheck") >= 2
    msgs = c.outbox()
    assert len(msgs) == 1 and msgs[0].startswith("Tue 27 Oct 2026, 18:00 run: no decision (data).")
    assert "- TT-bar (Rawalpindi/Islamabad) sell was not read by this run's collection: last read 26 Oct 2026, " \
           "18:00 PKT." in msgs[0]
    assert ".;" not in msgs[0]
    assert "Paper test, not advice." in msgs[0]
    # a run that never showed its brief doesn't use up news: the next run still starts from the last 24 h
    assert c.store.last_shown_cutoff("2026-10-28T13:00:00Z") is None


def test_all_news_feeds_down_day_then_partial_news(cycle):
    c = cycle
    results = c.collect(D1_EVE, down=True)
    outcomes = sorted({lg.outcome for r in results for lg in r.fetch_logs})
    assert set(outcomes) <= {"http_error", "network_error"} and "http_error" in outcomes
    assert c.count("SELECT COUNT(*) FROM news_item") == 0
    assert c.store.states("source") == {}                                # failures never pause a source

    news_failed = [FakeStep("ask", {"producer": "news"}, expect=must(lambda a: a["digest"]["status"] == "failed")),
                   FakeStep("news_history", {"days": 120}, expect=must(lambda a: a == {"items": [], "count": 0}))]
    run, runner, fake = c.run(cutoff(D1_EVE), session(decide("BUY", 2), checks=news_failed))
    assert fake.expect_failures == [] and run.status == "decided", run.reason      # the run continues
    gate = [e for e in c.store.run_events(run.run_id) if e.type == "precheck" and e.data.get("check") == "data"]
    assert gate and gate[0].data["ok"] is True and gate[0].data["news_failed"] is True
    assert len(c.outbox()) == 1 and c.outbox()[0].startswith("Buy 2 tolas (Tue 27 Oct 2026, 18:00 run")
    tuesday_report = runner.last_gateway.state.seen[0]["report_id"]

    # Wednesday: only Business Recorder is back. News is partial, never 'no news'; Tuesday's Report is readable and
    # Tuesday's decision is in the brief as facts.
    c.collect(D2_NOON, down_hosts=("app.com.pk", "federalreserve.gov", "gdeltproject.org"), tt_sell="423000",
              tt_buy="421800")
    assert c.count("SELECT COUNT(*) FROM news_item WHERE source_id = 'src_brecorder'") >= 2
    checks = [FakeStep("get_report", {"report_id": tuesday_report}, expect=must(
                  lambda a: a["report"]["report_id"] == tuesday_report)),
              FakeStep("ask", {"producer": "news"}, expect=must(lambda a: a["digest"]["status"] == "partial"))]
    run2, runner2, fake2 = c.run(cutoff(D2_NOON), session(decide("HOLD"), checks=checks))
    assert fake2.expect_failures == [] and run2.status == "decided", run2.reason
    brief2 = runner2.last_spec.prompt
    assert "Tolas held: 2 (average cost Rs 424,156 a tola)" in brief2
    assert "27 Oct 2026, 18:05 PKT: BUY 2, paid Rs 848,312 (TT-bar sell Rs 422,156, buy Rs 420,956). Why: " in brief2
    assert [m.splitlines()[0] for m in c.outbox()] == [
        "Buy 2 tolas (Tue 27 Oct 2026, 18:00 run, paper only).",
        "Hold, keep the 2 tolas (Wed 28 Oct 2026, 12:00 run, paper only)."]
