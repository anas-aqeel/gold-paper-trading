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
from goldpaper.agent.cycle import Cycle
from goldpaper.agent.fake_model import FakeCycle, FakeModel, FakeStep
from goldpaper.config import EXAMPLE_MODEL_ID
from goldpaper.contracts import bytes_hash
from goldpaper.data import backfill
from goldpaper.data.collectors import news, prices
from goldpaper.data.collectors.base import CollectContext, run_collector
from goldpaper.data.db import connect_rw
from goldpaper.data.http import HostThrottle
from goldpaper.data.writer import LocalWriter
from goldpaper.decision import ledger
from goldpaper.knowledge.reports import fmt_rs, news_feed, news_item, publisher
from goldpaper.output.notifier import OutboxNotifier
from goldpaper.records import write_tools as wt
from goldpaper.records.chain import verify_chain
from goldpaper.timeutil import UTC, FrozenClock, karachi_date, parse_utc, to_utc_str
from goldpaper.types import RunState
from kfixtures import answer, decide, must, objection, reasoning, scenarios, shift, stage_events, view

FAKE_TOKEN = "oat-test-" + "y" * 24      # a stand-in login token: never a real one, never an API-key shape
SAMPLE_READ_AT = "2026-10-27T17:50:28Z"  # when the live_gold_rate sample was read (its retrieved_at)
SARAFA_READ_AT = "2026-10-27T16:37:30Z"  # when the sarafa.pk sample was read
TT = "gold.pk.rwp.tt_bar.tola_24k"
WORLD = "gold.world.spot.usd_oz"
APP_INTERBANK = "https://www.app.com.pk/wp-json/wp/v2/posts?search=interbank"
SESSIONS = ["predictor_1", "critic", "predictor_2"]

# The timeline (UTC; PKT = UTC+5): Tue 27 to Thu 29 Oct 2026 (the samples were read on the 27th), runs at 12:00 and
# 18:00 PKT. The one-off backfill runs first. Each run first collects (cli collect all: the live gold rate reader,
# gold-api.com, the sarafa.pk card, then the news feeds), then decides at its cutoff, 5 minutes after its slot:
# predictor session 1, the critic, predictor session 2 (round 2 by rule).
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
        "result": "(Illustrative) The Fed held rates and signalled cuts next year: world gold +$25 an ounce, about "
                  "Rs 2,500 a tola."}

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
        pub = re.search(r"<pubDate>([^<]+)</pubDate>|<dc:date>([^<]+)</dc:date>", m.group(0))
        when = pub and (parsedate_to_datetime(pub[1]) if pub[1] else datetime.fromisoformat(pub[2]))
        return m.group(0) if when is None or when <= at else ""
    return re.sub(r"\s*<item[ >].*?</item>", keep, text, flags=re.S).encode("utf-8")


def _dated_at(body: bytes, at: datetime) -> bytes:
    """NBP's JSON or the Bundesbank's CSV as it stood at `at`: days from at's day on are left out."""
    day = karachi_date(to_utc_str(at)).isoformat()
    if body.lstrip(b"\xef\xbb\xbf").startswith(b'"'):
        return b"\n".join(x for x in body.split(b"\n") if not re.match(rb"\d{4}-", x) or x[:10].decode() < day)
    doc = json.loads(body)
    early = [r for r in (doc["rates"] if isinstance(doc, dict) else doc) if (r.get("data") or r["effectiveDate"]) < day]
    return json.dumps({**doc, "rates": early} if isinstance(doc, dict) else early).encode("utf-8")


def _wp_at(body: bytes, at: datetime) -> bytes:
    posts = [p for p in json.loads(body) if datetime.fromisoformat(p["date_gmt"]).replace(tzinfo=UTC) <= at]
    return json.dumps(posts).encode("utf-8")


def _gdelt_at(body: bytes, at: datetime) -> bytes:
    doc = json.loads(body)
    doc["articles"] = [a for a in doc.get("articles", [])
                       if datetime.strptime(a["seendate"], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC) <= at]
    return json.dumps(doc).encode("utf-8")


class Day:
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
    def backfill(self, at: str) -> list:
        """cli backfill without a gold-api key: NBP's gold, APP's interbank posts and the Bundesbank's rupee as of
        `at`."""
        self.clock.set(at)
        for url, r in self.routes.items():
            if "nbp.pl" in url or "bundesbank" in url:
                self.transport.add(url, body=_dated_at((self.fixtures_dir / r["file"]).read_bytes(), parse_utc(at)),
                                   headers=r["headers"], match="prefix")
        r = self.routes[APP_INTERBANK]
        self.transport.add(APP_INTERBANK, body=_wp_at((self.fixtures_dir / r["file"]).read_bytes(), parse_utc(at)),
                           headers=r["headers"], match="prefix")
        return [run_collector(b, self.ctx, self.writer) for b in backfill.collectors(None)]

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
                for f in self.registries.active_feeds() if news_feed(f)]

    def collect(self, slot: str, *, down: bool = False, down_hosts: Sequence[str] = (), **prices: Any) -> list:
        """`collect all` at the start of the run of `slot`: the live gold rate, world spot, the sarafa.pk card, news."""
        self.prices(shift(slot, seconds=28), **prices)
        self.gold_api(shift(slot, seconds=35))
        self.sarafa(shift(slot, seconds=40))
        return self.news(shift(slot, minutes=1), down=down, down_hosts=down_hosts)

    # --- the run (PHASE1 flow 6–12): cli run daily
    def run(self, at: str, **sessions: FakeModel | Sequence[FakeModel]) -> tuple[Any, Cycle, FakeCycle]:
        s, c, st, w = self.settings, self.clock, self.store, self.writer
        c.set(at)
        fake = FakeCycle(**sessions)
        cycle = Cycle(settings=s, clock=c, backend=fake, environ={"CLAUDE_CODE_OAUTH_TOKEN": FAKE_TOKEN},
                      store=st, writer=w, registries=self.registries, calendar=self.calendar,
                      notifier=OutboxNotifier(s.outbox_dir, c),
                      governor=BudgetGovernor(store=st, writer=w, rules=s.rules, clock=c),
                      euid=os.stat(s.agent_home).st_uid + 4242, sleep=lambda sec: c.advance(seconds=sec))
        return cycle.run(), cycle, fake

    def reports(self, run: Any, producer: str) -> list[dict]:
        return [r.body for r in self.store.records("report", root_run_id=run.root_run_id)
                if r.body["producer"]["name"] == producer]

    def last(self, st: RunState, tool: str) -> dict:
        return self.store.record([x["record_id"] for x in st.writes if x["tool"] == tool][-1]).body

    def outbox(self) -> list[str]:
        return [p.read_text() for p in sorted(Path(self.settings.outbox_dir).rglob("*.txt"))]

    def count(self, sql: str, *params: Any) -> int:
        return self.conn.execute(sql, params).fetchone()[0]


@pytest.fixture
def day(settings, agent_home, registries, calendar, fake_transport, fixtures_dir, sample_live_gold_rate,
        sample_sarafa_card):
    d = Day(settings=replace(settings, agent_home=agent_home), registries=registries, calendar=calendar,
            transport=fake_transport, fixtures_dir=fixtures_dir, live_sample=sample_live_gold_rate,
            sarafa_sample=sample_sarafa_card)
    yield d
    d.conn.close()


def text_of(answer: dict) -> str:
    return json.dumps(answer, ensure_ascii=False, default=str)


accepted = must(lambda a: a.get("status") == "accepted")
refused = must(lambda a: a.get("status") == "rejected" or "problems" in a)


def news_id(st: RunState) -> str:
    return next(i for i in st.read_ids if i.startswith("nws_"))


COMMIT = {"deadline": "2026-11-10", "reach_chance": "0.3", "fallback": {"action": "buy", "tolas": 1}}   # Stage 15
LEVELS = [{"action": "BUY", "tolas": 1, "price": "430000", "reason": "(Illustrative) A rise through the recent high "
           "confirms the dollar's slide."} | COMMIT,
          {"action": "SELL", "tolas": "all", "price": "412000", "reason": "(Illustrative) A fall this deep breaks the "
           "case for holding."} | COMMIT]


def opinion(st: RunState, costs: dict, stage: str, action: str, tolas: int, *, evidence: Sequence[str],
            answers: Sequence[dict] = (), levels: Sequence[dict] = ()) -> dict:
    """A write_view input: kfixtures.view with `levels` (if any), a months call of up 60%, the asymmetry from this
    run's remaining_move_after_costs and a long view citing the brief's first price."""
    side = costs["if_bought_now"] if action == "BUY" else costs["if_held"]
    v = view(stage, action=action, tolas=tolas, answers=answers, evidence=evidence)
    v["levels"] = [lv | {"evidence": list(evidence)} for lv in levels] or v["levels"]
    v["views"][2]["chances"] = {"up": "0.6", "flat": "0.25", "down": "0.15"}
    v["proposed"]["asymmetry"] = (f"(Illustrative) After costs: expected {fmt_rs(side['expected_pkr'], True)}, "
                                  f"worst case {fmt_rs(side['worst_pkr'], True)}.")
    v["long_view"] = {"text": "(Illustrative) The TT-bar sits below its high, with room to recover.",
                      "evidence": [st.read_ids[0]]}
    return v


def session_1(action: str, tolas: int, costs: dict, *, levels: Sequence[dict] = (), read: bool = True,
              checks: Sequence[FakeStep] = (), refused_views: Sequence[FakeStep] = (), buy: str = "420956"
              ) -> FakeModel:
    """Session 1 as the agent might choose it: prices and conversions, the price history, news and its history, the
    first news item's article, the analysis tools, a web search and a fetch, the reasoning citing what it read (a
    brief price, the first news item, the fetched page), then the draft view (after any `refused_views`)."""
    cited = (lambda st: [st.read_ids[0], news_id(st), FED_URL]) if read else (lambda st: [st.read_ids[0], FED_URL])
    return FakeModel([
        FakeStep("ask", {"producer": "prices"}, expect=must(lambda a: "digest" in a)),
        FakeStep("convert_units", {"value": "1", "from_unit": "troy_ounce", "to_unit": "tola", "kind": "amount"},
                 expect=must(lambda a: a["result"] == "2.6666666667")),
        FakeStep("convert_currency", {"amount": "1000", "from": "USD", "to": "PKR"},
                 expect=must(lambda a: a["source"] == "pakgold.net" and a["buy"]["status"] == "unverified")),
        FakeStep("price_history", {"series": TT, "days": 90}, expect=must(lambda a: a["rows"])),
        FakeStep("ask", {"producer": "news"}, expect=must(lambda a: "digest" in a)),
        FakeStep("news_history", {"days": 30}, expect=must(lambda a: all("excerpt" in i for i in a["items"]))),
        *checks,
        *([FakeStep("read_news", lambda st: {"item_id": news_id(st)},
                    expect=must(lambda a: a["item_id"].startswith("nws_") and "text" in a and a["title"]))] * read),
        FakeStep("move_odds", {"series": "world", "days": 91, "move_pct": "3"}, expect=must(   # history too short
            lambda a: "a base rate needs at least 20" in text_of(a))),
        FakeStep("daily_range", {"series": "tt_bar_buy", "days": 30}, expect=must(
            lambda a: "day-to-day changes" in text_of(a))),
        FakeStep("remaining_move_after_costs", {"tolas": max(tolas, 1), "scenarios": scenarios(buy), "horizon": "days"},
                 expect=costs.update),
        FakeStep("WebSearch", {"query": SEARCH["query"]}, response=SEARCH),
        FakeStep("WebFetch", {"url": FED_URL, "prompt": "What did the Fed decide?"}, response=PAGE),
        FakeStep("write_reasoning", lambda st: reasoning(st, evidence=cited(st)), expect=accepted),
        *refused_views,
        FakeStep("write_view", lambda st: opinion(st, costs, "draft", action, tolas, evidence=[FED_URL],
                                                  levels=levels), expect=accepted),
    ])


def critique_of(objections: Sequence[dict]) -> dict:
    """The objections, their checks failed; C4 n_a (no base rate yet); every other check passed."""
    failed = {o["check"] for o in objections}
    return {"objections": list(objections), "checks": [
        {"check": c, "result": "fail" if c in failed else "n_a" if c == "C4" else "pass",
         "checked": "(Illustrative) Checked the view against its sources."} for c in wt.CHECKS]}


def critic(d: Day, objections: Any = lambda st, view: []) -> FakeModel:
    """Reads the view to check and the reasoning by id, then writes its critique (objections: of the run state and
    the view)."""
    return FakeModel([
        FakeStep("get_report", lambda st: {"report_id": d.last(st, "write_view")["report_id"]},
                 expect=must(lambda a: a["report"]["producer"]["name"] == "predictor")),
        FakeStep("get_report", lambda st: {"report_id": st.reasoning_id}, expect=must(lambda a: "reasoning" in a)),
        FakeStep("write_critique", lambda st: critique_of(objections(st, d.last(st, "write_view"))),
                 expect=accepted)])


def session_2(d: Day, decision: dict, costs: dict, *, evidence: Any = lambda st: [FED_URL],
              verdicts: dict | None = None, levels: Sequence[dict] = (), decide_too: bool = True,
              refused_views: Sequence[Any] = (), refused_decisions: Sequence[FakeStep] = (), buy: str = "420956"
              ) -> FakeModel:
    """A fresh session: reads the critique by id, answers each objection that needs it (verdicts by check, default
    accept; a reject cites the first news item), checks the cost of a BUY or SELL, writes the final view (after any
    refused ones, each a function of the state giving the evidence) and, unless round 2, the decision."""
    act, n = decision["action"], decision.get("tolas") or 0

    def answers(st: RunState) -> list[dict]:
        out = []
        for f in d.last(st, "write_critique")["findings"]:
            o = f["extensions"][wt.OBJECTION]
            if o["severity"] != "minor" or o["check"] == "C9":
                v = (verdicts or {}).get(o["check"], "accept")
                out.append(answer(f["finding_id"]) if v == "accept" else answer(f["finding_id"], v, [news_id(st)]) | {
                    "reason": "(Illustrative) The news item shows the dollar weakening."})
        return out

    def final(cite: Any, expect: Any) -> FakeStep:
        return FakeStep("write_view", lambda st: opinion(st, costs, "final", act, n, evidence=cite(st),
                                                         answers=answers(st), levels=levels), expect=expect)
    return FakeModel([
        FakeStep("get_report", lambda st: {"report_id": d.last(st, "write_critique")["report_id"]},
                 expect=must(lambda a: a["report"]["producer"]["name"] == "critic")),
        *[FakeStep("remaining_move_after_costs", {"tolas": n, "scenarios": scenarios(buy), "horizon": "days"},
                   expect=costs.update)
          ] * (n > 0),
        *[final(cite, must(lambda a: "is struck" in text_of(a))) for cite in refused_views],
        final(evidence, accepted),
        *refused_decisions,
        *([FakeStep("write_decision", decision, expect=accepted)] * decide_too)])


def cycle_of(d: Day, decision: dict, **kw: Any) -> dict:
    """The sessions of a good run with no objection, deciding `decision`."""
    costs: dict = {}
    n = decision.get("tolas") or 0
    return {"predictor_1": session_1(decision["action"], n, costs, **kw), "critic": critic(d),
            "predictor_2": session_2(d, decision, costs, buy=kw.get("buy", "420956"))}


def email(text: str) -> tuple[str, str, list[str]]:
    """A run's email: its subject, what to do, its account; a no-decision's: its subject, its why, its balance
    sheet."""
    lines = text.splitlines()
    books = lines[lines.index("ACCOUNT" if "ACCOUNT" in lines else "Balance sheet:") + 1:]
    return lines[0], next(x for x in lines if x.startswith(("Do: ", "Why: "))), books[:books.index("")]


AVG2, AVG1 = "2 (average cost Rs 424,156 a tola)", "1 (average cost Rs 424,156 a tola)"


def account(cash: str, gold: str, worth: str, vs: str = "Rs 0 ahead of simply holding 2 tolas") -> list[str]:
    return [f"  Cash          Rs {cash}", f"  Gold          {gold}", f"  Net worth     {worth}",
            f"  vs holding    {vs}"]


TWO = "2 tolas (cost Rs 848,312)"
PLAN = view()["plan_summary"]
EMAILS = [   # every run's email over the three days, in order
    ("BUY 2 TOLAS NOW · Tue 27 Oct, 12 PM · paper",
     "Do: buy 2 tolas: 2 × (Rs 422,156 + Rs 2,000 packing) = Rs 848,312.",
     account("151,688", TWO, "Rs 993,600   (P&L -Rs 6,400)")),
    ("WAIT · Tue 27 Oct, 6 PM · paper", f"Do: {PLAN}",
     account("151,688", TWO, "Rs 993,600   (P&L -Rs 6,400)")),
    ("WAIT · Wed 28 Oct, 12 PM · paper", f"Do: {PLAN}",   # the retry; BUY 1
     account("151,688", TWO, "Rs 999,888   (P&L -Rs 112)")),                                     # refused for cash
    ("NO DECISION · Wed 28 Oct, 6 PM · data", "Why: The data below failed its checks, so no session was started.",
     ["- Cash: Rs 151,688", f"- Tolas held: {AVG2}", "- Realised P&L: Rs 0", "- Unrealised P&L and net worth: not "
      "available (the TT-bar buy at the cutoff is missing, failed or suspect)."]),
    ("SELL 1 TOLA · Thu 29 Oct, 12 PM · paper", "Do: sell 1 tola at Rs 430,000 = Rs 430,000.",
     account("581,688", "1 tola (cost Rs 424,156)", "Rs 1,011,688   (P&L +Rs 11,688)")),
    ("SELL 1 TOLA · Thu 29 Oct, 6 PM · paper", "Do: sell 1 tola at Rs 432,500 = Rs 432,500.",
     account("1,014,188", "0 tolas", "Rs 1,014,188   (P&L +Rs 14,188)", "-Rs 2,500 behind simply holding 2 tolas")),
]
FED_PAGE = "example.org (fed statement)"


def test_three_days_of_two_runs_from_fixtures_to_the_outbox(day, reference):
    d = day
    # ---- the one-off backfill (no gold-api key): NBP's price of 26 Oct is 23 Oct's market, which the fixture lacks, and
    # 26 Oct's market waits for NBP's price of 27 Oct, so NBP gives nothing yet (a year a query); APP's interbank posts
    # are all later; the Bundesbank's rupee of 30 Sep and 15 Oct
    nbp, app, bbk = d.backfill(shift(D1_NOON, minutes=-30))
    assert {f.outcome for f in nbp.fetch_logs + app.fetch_logs + bbk.fetch_logs} == {"ok"} and len(nbp.fetch_logs) == 28
    assert [(o.source_id, o.observed_at, o.value) for o in nbp.observations + bbk.observations] == [
        ("src_bundesbank", "2026-09-30T07:00:00Z", "277.2500"), ("src_bundesbank", "2026-10-15T07:00:00Z", "277.1000")]
    # ---- Tue 12:00 PKT: the run's collection → writer (checks)
    d.collect(D1_NOON)
    tt = d.store.latest_observation(TT, "sell")
    assert (tt.value, tt.status, tt.observed_at) == ("422156.0000", "unverified", "2026-10-27T07:00:27Z")
    assert tt.stored_at == shift(D1_NOON, seconds=28) and "market_closed" not in tt.flags
    assert tt.extra["checks"]["parity_gap_pct"] == "-0.5564"     # within 10% of $4,061.16 × 0.375 × the dollar mid
    world = d.store.latest_observation(WORLD, "spot")
    assert world.source_id == "src_gold_api" and world.status == "verified"          # two sources within 0.5%
    card = d.store.latest_observation("gold.pk.khi.sarafa_card.tola_24k", "level")
    assert Decimal(card.value) == Decimal("418800") and card.source_ts is None and "no_timezone" in card.flags
    assert d.store.state("clock", "offset")["offset_seconds"] == 0.0
    # session 1 reads an article and the analysis tools and drafts BUY 2 with two levels; the critic objects that the
    # Fed page does not say what the driver claims (C1, blocking); session 2 accepts, cites the news item instead
    costs: dict = {}
    c1 = objection("C1", "blocking", target=FED_URL, statement="(Illustrative) The Fed page says rates were held, "
                   "not that the dollar weakens.")
    run, cycle, fake = d.run(cutoff(D1_NOON), predictor_1=session_1("BUY", 2, costs, levels=LEVELS),
                             critic=critic(d, lambda st, v: [c1]),
                             predictor_2=session_2(d, decide("BUY", 2), costs, evidence=lambda st: [news_id(st)],
                                                   levels=LEVELS))
    assert all(m.expect_failures == [] for q in fake.sessions.values() for m in q)
    assert run.status == "decided" and fake.played == SESSIONS, run.reason
    assert run.mode == "live" and run.as_of == cutoff(D1_NOON) and run.scheduled_for == D1_NOON
    assert run.registry_stamp is not None and run.registry_stamp.versions["calendar"] == d.calendar.version
    one, crit, two = (x.prompt for x in cycle.specs)
    assert [x.agent_home for x in cycle.specs] == [d.settings.agent_home / r for r in ("predictor", "critic",
                                                                                        "predictor")]
    assert "- Cash: Rs 1,000,000\n- Tolas held: 0" in one, "the portfolio is in the brief"
    assert "BUY n costs n × (TT-bar sell Rs 422,156 + Rs 2,000 packing) = n × Rs 424,156" in one
    assert "\n- TT-bar buy (what you get), Rs a tola: now Rs 420,956 (27 Oct 2026);" in one, "the long view"
    assert "- C1, existence, and C2: code refused the view until" in crit and "- 1 of 1 cited URLs were opened" in crit
    assert "(Illustrative)" not in crit + two, "model-written text reaches a session only as a tool result"
    odds = next(x["answer"] for x in cycle.gateways[0].calls if x["tool"] == "move_odds")
    assert "Only 0 windows of 91 days fit the stored daily history (2026-10-27 to 2026-10-27)" in text_of(odds)
    st = cycle.gateways[0].state
    assert reference.stage_problems(stage_events(cycle.gateways[0].runlog), st.gate_run()) == []
    draft, final = d.reports(run, "predictor")
    (critique,) = d.reports(run, "critic")
    assert (draft["opinion_stage"], final["opinion_stage"]) == ("draft", "final")
    assert [lv["label"] for lv in final["extensions"][wt.SIGNALS]["levels"]] == [
        "buy 1 tola if the case holds", "sell all if the case holds"]
    assert [(f["extensions"][wt.OBJECTION]["check"], f["extensions"][wt.OBJECTION]["target"])
            for f in critique["findings"]] == [("C1", FED_URL)]
    checks = {c["check"]: c["result"] for c in critique["extensions"][wt.CHECKLIST]["checks"]}
    assert (checks["C1"], checks["C4"], checks["C2"]) == ("fail", "n_a", "pass")
    s = final["extensions"][wt.SIGNALS]
    assert [a["verdict"] for a in s["answers"]] == ["accept"] and (s["round2"], s["struck"]) == (False, [])
    assert FED_URL not in wt.cited(final) and s["critique_ref"] == critique["report_id"]
    # the decision: every id, time and price filled in by code from the store; the snapshot pinned to it
    pred = d.store.record(st.decision_id)
    body = pred.body
    assert (body["action"], body["tolas"], body["fill"]["price"], body["fill"]["amount"]) == \
        ("BUY", 2, "422156.00", "848312.00") and body["fill"]["observation_id"] == tt.observation_id
    assert (body["view_ref"], body["contested"]) == (final["report_id"], False)
    seen = {(m["name"], m["side"]): m for m in body["market_conditions"]}
    assert seen[(TT, "sell")]["value"] == "422156.0000" and seen[(TT, "sell")]["observed_at"] == tt.observed_at
    assert body["provenance"]["model"] == EXAMPLE_MODEL_ID and body["provenance"]["session_id"] == run.session_id
    (snap,) = [x.body for x in d.store.records("snapshot")]
    assert snap["decision_hash"] == pred.hash and snap["decision_id"] == pred.record_id
    assert snap["brief"] == st.brief_hash == bytes_hash(one.encode()) and (Path(d.settings.packs_dir) /
                                                                          snap["brief"][7:]).is_file()
    assert snap["provenance"]["file_hashes"] == wt.named_file_hashes(wt.agent_file_hashes(d.settings.agent_home))
    (rsn,) = [x.body for x in d.store.records("reasoning")]          # written before the draft
    assert snap["reasoning_ref"] == rsn["reasoning_id"] == st.reasoning_id
    *ids, url = rsn["scenarios"][0]["evidence"]                      # its evidence: what the run read, and a page
    assert set(ids) <= set(snap["read_ids"]) and url == FED_URL
    assert [(w["tool"], w["input"], w["urls"]) for w in snap["web"]] == [
        ("WebSearch", SEARCH["query"], [WEEKLY_URL]), ("WebFetch", FED_URL, [FED_URL])]   # what it read on the web
    assert all(w["result_hash"].startswith("sha256:") for w in snap["web"])
    assert [e.data["input"] for e in d.store.run_events(run.run_id) if e.type == "web"] == [SEARCH["query"], FED_URL]
    evs = d.store.run_events(run.run_id)                                  # the run log, hash-chained per run
    assert [e.seq for e in evs] == list(range(1, len(evs) + 1))
    assert all(b.prev_hash == a.hash for a, b in zip(evs, evs[1:]))

    # ---- Tue 18:00 PKT: the afternoon's news (APP's rate story, the item hiding instructions; not Business
    # Recorder's, published at 18:41); HOLD
    news_results = d.collect(D1_EVE)
    logs = [lg for r in news_results for lg in r.fetch_logs]
    assert {lg.outcome for lg in logs} == {"ok", "not_modified"}    # a fetch-log row per request; some unchanged
    assert d.count("SELECT COUNT(*) FROM news_item WHERE title = ?", BR_RATE_TITLE) == 0
    assert d.count("SELECT COUNT(*) FROM news_item WHERE title = ?", APP_RATE_TITLE) >= 1
    # GDELT's one search: each of its links stored once
    assert d.count("SELECT COUNT(*) FROM news_item WHERE source_id = 'src_gdelt'") == 3
    brief_checks = [FakeStep("ask", {"producer": "news"}, expect=must(
        lambda a: APP_RATE_TITLE in text_of(a) and BR_RATE_TITLE not in text_of(a)))]
    run, cycle, fake = d.run(cutoff(D1_EVE), **cycle_of(d, decide("HOLD"), checks=brief_checks))
    assert run.status == "decided" and fake.played == SESSIONS, run.reason
    one = cycle.specs[0].prompt
    assert f"Tolas held: {AVG2}" in one and INJECTED_TITLE not in one
    assert f"; decision {pred.record_id}, final view {final['report_id']}\n" in one, "the last decision, by id"
    injected = next(n for n in d.store.news_search(None, stored_by=cutoff(D1_EVE)) if n.title == INJECTED_TITLE)
    assert injected.item_id in d.store.records("snapshot")[-1].body["read_ids"]   # what it saw, by id
    folder = Path(d.settings.runs_dir) / run.run_id
    archived = "\n".join(p.read_text() for p in folder.rglob("*") if p.is_file())
    assert INJECTED_TITLE not in archived and FAKE_TOKEN not in archived    # quoted news cut to its id marker
    assert "[quoted news cut: " in archived and (folder / "1-predictor_1" / "brief.txt").read_text() == one
    tuesday = cycle.gateways[0]
    eve_read = publisher(news_item(d.store, news_id(tuesday.state)), d.registries)   # the brief's first story

    # ---- Wed 12:00 PKT: session 1 crashes; the unit starts the run again 30 min later (collect, then decide). The
    # retry sees Tuesday evening's story; a draft of BUY 1 is refused for cash (Rs 427,200 > Rs 151,688), then HOLD;
    # in session 2 a decision that is not the final view's (BUY 1, not HOLD) is refused, then HOLD
    d.collect(D2_NOON, tt_sell="425200", tt_buy="424100")
    crashed, _, fake = d.run(cutoff(D2_NOON), predictor_1=FakeModel(session_1("HOLD", 0, {}).steps[:2],
                                                                    error_class="crash"))
    assert (crashed.status, crashed.attempt, fake.played, len(d.outbox())) == ("failed", 1, ["predictor_1"], 2)
    retry_at = shift(D2_NOON, minutes=30)
    d.collect(retry_at, tt_sell="425200", tt_buy="424100")
    late = [n for n in d.store.news_first_stored_between(cutoff(D1_EVE), retry_at) if n.title == BR_RATE_TITLE]
    assert late and late[0].first_stored_at > cutoff(D1_EVE)
    costs = {}
    cash = FakeStep("write_view", lambda st: opinion(st, costs, "draft", "BUY", 1, evidence=[FED_URL]), expect=must(
        lambda a: a["status"] == "rejected" and "BUY 1 costs Rs 427,200" in text_of(a)
        and "more than the cash of Rs 151,688. The most you can buy is 0." in text_of(a)))
    mismatch = FakeStep("write_decision", decide("BUY", 1), expect=must(
        lambda a: a["status"] == "rejected" and "proposes HOLD; the decision must match it." in text_of(a)))
    d2_checks = [FakeStep("ask", {"producer": "news"}, expect=must(      # news since the last run that saw news
        lambda a: BR_RATE_TITLE in text_of(a) and APP_RATE_TITLE not in text_of(a)))]
    run, cycle, fake = d.run(cutoff(retry_at), predictor_1=session_1("HOLD", 0, costs, checks=d2_checks,
                                                                     refused_views=[cash], buy="424100"),
                             critic=critic(d), predictor_2=session_2(d, decide("HOLD"), costs,
                                                                     refused_decisions=[mismatch]))
    assert all(m.expect_failures == [] for q in fake.sessions.values() for m in q)
    assert run.status == "decided", run.reason
    assert (run.attempt, run.scheduled_for, run.as_of) == (2, D2_NOON, cutoff(retry_at))   # never backdated
    assert d.store.record(cycle.gateways[0].state.decision_id).body["action"] == "HOLD"
    # Tuesday's run cannot read anything stored after its cutoff, such as Wednesday's prices Report
    later = tuesday.dispatch("get_report", {"report_id": cycle.gateways[0].state.seen[0]["report_id"]})
    assert later["problems"][0]["code"] == "NOT_AVAILABLE_AT_CUTOFF"

    # ---- Wed 18:00 PKT: the TT-bar reads more than 10% above parity → suspect → no session, no decision (data)
    d.collect(D2_EVE, tt_sell="470000", tt_buy="468800")
    run, _, fake = d.run(cutoff(D2_EVE), **cycle_of(d, decide("HOLD")))
    assert (run.status, fake.played) == ("no_decision_data", []) and "is suspect" in run.reason

    # ---- Thu 12:00 PKT: SELL 1. The critic blocks on the Fed page (C1) and calls it greedy selling (C6, major);
    # session 2 rejects both, so the critic checks again (round 2) and blocks again; session 3 rejects it at the cap:
    # the page is struck (a final citing it is refused) and the rejected major tags the decision contested
    d.collect(D3_NOON, tt_sell="431200", tt_buy="430000")
    costs = {}
    c6 = objection("C6", "major", statement="(Illustrative) Selling after a short rise while months is up.")
    sell = decide("SELL", 1)
    reject = {"C1": "reject", "C6": "reject"}
    run, cycle, fake = d.run(
        cutoff(D3_NOON), predictor_1=session_1("SELL", 1, costs, buy="430000"),
        critic=[critic(d, lambda st, v: [c1, c6]), critic(d, lambda st, v: [c1])],
        predictor_2=[session_2(d, sell, costs, verdicts=reject, decide_too=False, buy="430000"),
                     session_2(d, sell, costs, verdicts=reject, evidence=lambda st: [news_id(st)],
                               refused_views=[lambda st: [FED_URL]], buy="430000")])
    assert all(m.expect_failures == [] for q in fake.sessions.values() for m in q)
    assert run.status == "decided" and fake.played == SESSIONS + ["critic", "predictor_2"], run.reason
    assert [x.timeout_seconds // 60 for x in cycle.specs] == [25, 12, 12, 8, 8]
    assert "Round 2: check only these: the answers to blocking objections " in cycle.specs[3].prompt
    st = cycle.gateways[0].state
    assert reference.stage_problems(stage_events(cycle.gateways[0].runlog), st.gate_run()) == []
    views = d.reports(run, "predictor")
    assert [(v["opinion_stage"], v["extensions"][wt.SIGNALS]["round2"], v["extensions"][wt.SIGNALS]["struck"])
            for v in views] == [("draft", False, []), ("final", True, []), ("final", False, [FED_URL])]
    assert [c["extensions"][wt.CHECKLIST]["round"] for c in d.reports(run, "critic")] == [1, 2]
    thursday = d.store.record(st.decision_id).body
    assert (thursday["action"], thursday["contested"], thursday["view_ref"]) == ("SELL", True, views[-1]["report_id"])

    # ---- Thu 18:00 PKT: SELL the last tola
    d.collect(D3_EVE, tt_sell="433700", tt_buy="432500")
    run, cycle, fake = d.run(cutoff(D3_EVE), **cycle_of(d, decide("SELL", 1), buy="432500"))
    assert run.status == "decided" and f"Tolas held: {AVG1}" in cycle.specs[0].prompt, run.reason

    # ---- the record chain and the final books; one email per run
    assert [r.body["action"] for r in d.store.records("decision")] == ["BUY", "HOLD", "HOLD", "SELL", "SELL"]
    assert len(d.store.records("snapshot")) == len(d.store.records("reasoning")) == 5 and verify_chain(d.store).ok
    final_book = ledger.book_of(ledger.decisions(d.store, cycle.gateways[0].state.cutoff), d.settings.rules)
    assert final_book == ledger.Book(Decimal("1014188.00"), 0, Decimal("0.00"), Decimal("14188.00"))
    msgs = d.outbox()
    assert [email(m) for m in msgs] == EMAILS
    assert all(m.endswith("Paper test, not advice.\n") for m in msgs)
    assert not [x for m in msgs for x in m.splitlines() if "http" in x or SEARCH["query"] in x], "no links or searches"
    assert msgs[0].splitlines() == [   # the whole email: plain instructions, the view's levels and outlook, the books
        EMAILS[0][0], "", EMAILS[0][1], f"Plan: {PLAN}",
        "At Rs 430,000 (TT-bar sell, now Rs 422,156): we re-decide; we'd buy 1 tola more only if (Illustrative) A "
        "rise through the recent high confirms the dollar's slide. Reached if world gold rises to about $4,138 (+1.9%) "
        "with today's −0.9% premium; at today's world price the premium would have to rise to 1.0% (this week −0.8% to "
        "−0.8%).",
        "At Rs 412,000 (TT-bar buy, now Rs 420,956): we re-decide; we'd sell all only if (Illustrative) A fall this "
        "deep breaks the case for holding. Reached if world gold falls to about $3,976 (−2.1%) with today's −0.9% "
        "premium; at today's world price the premium would have to drop to −3.0% (this week −0.8% to −0.8%).",
        "Why: (Illustrative) World strength usually reaches the local rate late.",
        "Risk: (Illustrative) The dollar firms again.",   # the view's biggest_risk (fix 0.9.4)
        "Our call: (Illustrative) The dollar's slide lifts world gold over the coming weeks (60% by 22 Jan 2027; "
        "wrong if (Illustrative) The dollar firms again).",
        "Changed since the last run: (Illustrative) Nothing material.", "",
        "Next few days: more likely up (50%) — (Illustrative) The dollar weakens.",
        "Next few weeks: more likely up (50%) — (Illustrative) The dollar weakens.",
        "Next few months: more likely up (60%) — (Illustrative) The dollar weakens.", "",
        "Would act differently if:", "- (Illustrative) A stronger dollar.", "",
        "Watching for: no wake-ups set.", "",
        "If you sell at Rs 412,000: -Rs 24,312 on your 2 tolas. Break-even: Rs 424,156 (TT-bar buy).", "",
        "ACCOUNT", *EMAILS[0][2], "",
        "---", "Prices: pakgold.net, 12:00 PM PKT (sell 422,156 / buy 420,956).",
        f"Sources: Associated Press of Pakistan ((Illustrative) Remittances rise in September); {FED_PAGE}.",
        "Critic: 1 objection, 1 accepted. Paper test, not advice."], "the one objection was accepted"
    assert msgs[1].splitlines()[-2].startswith(f"Sources: {eve_read} (") and eve_read in (
        "example.net", "example.org", "Associated Press of Pakistan"), \
        "the story read by its publisher, GDELT's by its site (three stored in the same second)"
    assert [m.splitlines()[-2] for m in msgs[2:]] == [   # cited news first, then the pages fetched
        f"Sources: Business Recorder (Gold price per tola falls Rs1,300 in Pakistan); {FED_PAGE}.", "",
        *[f"Sources: Federal Reserve Board press releases ((Illustrative) Federal Reserve issues FOMC…); "
          f"{FED_PAGE}."] * 2]
    assert msgs[4].splitlines()[-1] == ("Critic: 3 objections, 0 accepted; rejected: selling after a quick rise "
                                        "(major), a source that does not say this (blocking). Paper test, not advice.")
    assert "If you sell at" not in msgs[5], "nothing is held after the last SELL"
    assert msgs[3].splitlines()[3:8] == [
        "Why: The data below failed its checks, so no session was started.", "", "Data that failed:",
        "- TT-bar (Rawalpindi/Islamabad) sell is suspect: 10.71% from parity (Rs 424,518): more than 10%, maybe a "
        "wrong unit such as a per-10 g price read as per tola.",
        "- TT-bar (Rawalpindi/Islamabad) buy is suspect: 10.43% from parity (Rs 424,518): more than 10%, maybe a "
        "wrong unit such as a per-10 g price read as per tola."]


def test_no_decision_data_day(day):
    d = day
    d.collect("2026-10-26T13:00:00Z")                                       # Mon 26 Oct 18:00 PKT: a good collection
    # Tue 27 Oct 18:00 PKT: pakgold's page fails inside the reader (503); world spot still arrives from both sources.
    d.collect(D1_EVE, pakgold_down=True)
    pak = [lg for lg in d.store.fetch_logs(feed_id="feed_live_gold_rate", since=D1_EVE)
           if lg.source_id == "src_pakgold"]
    assert [(lg.outcome, lg.http_status) for lg in pak] == [("http_error", 503)]          # logged, never guessed
    assert d.store.latest_observation(TT, "sell").observed_at < D1_EVE                      # Monday's is the latest
    assert d.store.state("source", "src_pakgold") is None                 # a 503 is a failure, not a block

    run, _, fake = d.run(cutoff(D1_EVE), **cycle_of(d, decide("HOLD")))
    assert run.status == "no_decision_data" and fake.played == []       # no session at all
    assert "TT-bar" in run.reason and "not read by this run's collection" in run.reason
    assert d.store.records("decision") == [] and d.store.records("report") == []
    events = [e.type for e in d.store.run_events(run.run_id)]
    assert "session_start" not in events and events.count("precheck") >= 2
    msgs = d.outbox()
    assert len(msgs) == 1 and msgs[0].startswith("NO DECISION · Tue 27 Oct, 6 PM · data\n\n"
                                                 "Tue 27 Oct 2026, 18:00 run: no decision (data).")
    assert "- TT-bar (Rawalpindi/Islamabad) sell was not read by this run's collection: last read 26 Oct 2026, " \
           "18:00 PKT." in msgs[0]
    assert ".;" not in msgs[0]
    assert "Paper test, not advice." in msgs[0]
    # a run that never showed its brief doesn't use up news: the next run still starts from the last 24 h
    assert d.store.last_shown_cutoff("2026-10-28T13:00:00Z") is None


def test_all_news_feeds_down_day_then_partial_news(day):
    d = day
    results = d.collect(D1_EVE, down=True)
    outcomes = sorted({lg.outcome for r in results for lg in r.fetch_logs})
    assert set(outcomes) <= {"http_error", "network_error"} and "http_error" in outcomes
    assert d.count("SELECT COUNT(*) FROM news_item") == 0
    assert d.store.states("source") == {}                                # failures never pause a source

    news_failed = [FakeStep("ask", {"producer": "news"}, expect=must(lambda a: a["digest"]["status"] == "failed")),
                   FakeStep("news_history", {"days": 120}, expect=must(lambda a: a == {"items": [], "count": 0}))]
    run, cycle, fake = d.run(cutoff(D1_EVE), **cycle_of(d, decide("BUY", 2), checks=news_failed, read=False))
    assert run.status == "decided" and fake.played == SESSIONS, run.reason      # the run continues
    gate = [e for e in d.store.run_events(run.run_id) if e.type == "precheck" and e.data.get("check") == "data"]
    assert gate and gate[0].data["ok"] is True and gate[0].data["news_failed"] is True
    assert len(d.outbox()) == 1 and d.outbox()[0].startswith("BUY 2 TOLAS NOW · Tue 27 Oct, 6 PM · paper")
    tuesday_report = cycle.gateways[0].state.seen[0]["report_id"]
    tuesday = cycle.gateways[0].state.decision_id

    # Wednesday: only Business Recorder is back. News is partial, never 'no news'; Tuesday's Report is readable and
    # Tuesday's decision is in the brief by id.
    d.collect(D2_NOON, down_hosts=("app.com.pk", "federalreserve.gov", "gdeltproject.org"), tt_sell="423000",
              tt_buy="421800")
    assert d.count("SELECT COUNT(*) FROM news_item WHERE source_id = 'src_brecorder'") >= 2
    checks = [FakeStep("get_report", {"report_id": tuesday_report}, expect=must(
                  lambda a: a["report"]["report_id"] == tuesday_report)),
              FakeStep("ask", {"producer": "news"}, expect=must(lambda a: a["digest"]["status"] == "partial"))]
    run2, cycle2, fake2 = d.run(cutoff(D2_NOON), **cycle_of(d, decide("HOLD"), checks=checks))
    assert run2.status == "decided" and fake2.played == SESSIONS, run2.reason
    brief2 = cycle2.specs[0].prompt
    assert "Tolas held: 2 (average cost Rs 424,156 a tola)" in brief2
    assert (f"- 27 Oct 2026, 18:05 PKT: BUY 2, paid Rs 848,312 (TT-bar sell Rs 422,156, buy Rs 420,956); decision "
            f"{tuesday}, final view ") in brief2
    assert [m.splitlines()[0] for m in d.outbox()] == ["BUY 2 TOLAS NOW · Tue 27 Oct, 6 PM · paper",
                                                        "WAIT · Wed 28 Oct, 12 PM · paper"]
