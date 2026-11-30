"""The real-store test rig: the production LocalWriter and SqliteStoreReader on a temporary SQLite file, rows from the
27 Oct 2026 samples. The run's cutoff is 18:00 PKT on Tue 27 Oct 2026 (RUN_AT) and its collection began 15 minutes
before (make_state's slot); `kstore.at(...)` sets each row's stored_at."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal
from functools import cached_property
from pathlib import Path
from typing import Any, Callable, Sequence

import pytest

from goldpaper.config import EXAMPLE_MODEL_ID, RULES, Settings
from goldpaper.contracts import Registries, bytes_hash, validate
from goldpaper.data.collectors import macro, news, voices
from goldpaper.data.collectors.base import CollectContext, run_collector
from goldpaper.data.db import SqliteStoreReader, connect_rw
from goldpaper.data.dedupe import fingerprint
from goldpaper.data.http import HostThrottle
from goldpaper.data.writer import LocalWriter, stage_article_text
from goldpaper.ids import new_id
from goldpaper.knowledge.context import build_brief
from goldpaper.knowledge.reports import last_final
from goldpaper.knowledge.readers import Readers
from goldpaper.knowledge.registries import session_tools
from goldpaper.records.runlog import RunLog
from goldpaper.records.write_tools import CHECKS, SIGNALS, WriteTools, numbers_in
from goldpaper.timeutil import FrozenClock, MarketCalendar, karachi_date, parse_utc, to_utc_str
from goldpaper.types import Cutoff, FetchLog, NewsItem, Observation, Receipt, Run, RunEvent, RunState

RUN_AT = "2026-10-27T13:00:00Z"          # 18:00 PKT, Tuesday 27 Oct 2026
SEED_AT = "2026-10-27T12:50:00Z"         # 17:50 PKT: the 17:55 price read, world spot a minute later
RUN_ID = "run_01M5Z80K90E4M2JBPP4EF0ZKYE"
PREV_RUN_ID = "run_01M5WKAE00E4M2JBPP4EF0ZKYE"  # yesterday's cycle (26 Oct)
NEXT_RUN_ID = "run_01M62ZMR00E4M2JBPP4EF0ZKYE"  # tomorrow's cycle (28 Oct)
WEB_URL = "https://example.org/illustrative/dollar-weakens"
PAGE_TEXT = "(Illustrative) The dollar weakens: world gold +$25 an ounce, about Rs 2,500 a tola."   # WEB_URL's page
SIZE_BASIS = "(Illustrative) World gold +$25 an ounce on the page: Rs 2,500 a tola by convert_units, convert_currency."

SOURCE_OF = {
    "gold.pk.rwp.tt_bar.tola_24k": ("src_pakgold", "live_gold_rate"),
    "gold.pk.rwp.rawa.tola_24k": ("src_pakgold", "live_gold_rate"),
    "fx.usdpkr.open_market": ("src_pakgold", "live_gold_rate"),
    "gold.world.spot.usd_oz": ("src_livepriceofgold", "live_gold_rate"),
    "gold.world.spot.usd_oz.kitco": ("src_kitco", "kitco_spot"),
    "gold.pk.khi.sarafa_card.tola_24k": ("src_sarafa_pk", "association_rate"),
    "silver.world.spot.usd_oz": ("src_gold_api", "gold_api"),
    "silver.pk.rwp.tt_bar.tola": ("src_pakgold", "pakgold_silver"),
}
SAMPLE = {  # 27 Oct 2026 (the page readers' sample outputs)
    ("gold.world.spot.usd_oz", "spot"): "4061.16",
    ("fx.usdpkr.open_market", "buy"): "277.50",
    ("fx.usdpkr.open_market", "sell"): "280.00",
    ("gold.pk.rwp.tt_bar.tola_24k", "sell"): "422156",
    ("gold.pk.rwp.tt_bar.tola_24k", "buy"): "420956",
    ("gold.pk.rwp.rawa.tola_24k", "sell"): "418656",
    ("gold.pk.rwp.rawa.tola_24k", "buy"): "417456",
    ("gold.pk.khi.sarafa_card.tola_24k", "level"): "418800",
}
NEWS_FEEDS = ("feed_brecorder_latest", "feed_brecorder_markets", "feed_brecorder_print", "feed_app_business",
              "feed_fed_monetary", "feed_dawn_business", "feed_tribune_business", "feed_bbc_world", "feed_gdelt")
FEED_OF = {"src_brecorder": "feed_brecorder_latest", "src_app": "feed_app_business", "src_fed": "feed_fed_monetary",
           "src_gdelt": "feed_gdelt", "src_kitco": "feed_kitco_podcast", "src_ing": "feed_ing_think"}


def shift(ts: str, **delta: float) -> str:
    from datetime import timedelta
    return to_utc_str(parse_utc(ts) + timedelta(**delta))


def registries_with(tmp_path: Path, registries: Registries, *cards: dict, drop: Sequence[str] = ()) -> Registries:
    """The registries copied to a new folder under tmp_path, with these producer cards added and the specialist cards
    named in `drop` taken out."""
    root = tmp_path / f"r{len(list(tmp_path.iterdir()))}"
    root.mkdir()
    for file, data in registries.raw.items():
        d = copy.deepcopy(data)
        if file == "producers":
            d["producers"] = [p for p in d["producers"] if p["kind"] != "agent" or p["name"] not in drop] + list(cards)
        (root / f"{file}.json").write_text(json.dumps(d))
    return Registries(root)


def must(pred: Callable[[dict], bool]) -> Callable[[dict], None]:
    """A FakeStep expectation: the tool's answer must satisfy pred."""
    def check(answer: dict) -> None:
        assert pred(answer), json.dumps(answer, default=str)[:2000]
    return check


@dataclass
class KStore:
    """The real store for one test, with helpers that write rows at an exact stored time."""
    conn: Any
    writer: LocalWriter
    reader: SqliteStoreReader
    clock: FrozenClock
    registries: Registries
    calendar: MarketCalendar
    articles_dir: Path

    def at(self, ts: str) -> "KStore":
        self.clock.set(ts)
        return self

    # --- prices
    def obs(self, name: str, side: str, value: str, observed_at: str, *, stored_at: str | None = None,
            source_ts: str | None = "same", flags: Sequence[str] = ()) -> Observation:
        src, tool = SOURCE_OF[name]
        m = self.registries.metric(name)
        o = Observation(observation_id=new_id("obs", parse_utc(observed_at)), asset="gold.pk.24k", name=name,
                        side=side, value=value, unit=m["unit"], source_id=src, source_tool=tool,
                        source_ts=observed_at if source_ts == "same" else source_ts, observed_at=observed_at,
                        fetched_at=observed_at, available_at=observed_at,
                        flags=tuple(flags), fetch_id=new_id("fch", parse_utc(observed_at)),
                        raw_sha256=bytes_hash(f"{name}{side}{value}{observed_at}".encode()))
        self.at(stored_at or observed_at)
        ack = self.writer.append_observations([o])[0]
        assert ack.action == "stored", ack
        return self.reader.latest_observation(name, side, stored_by=ack.stored_at)

    def prices(self, observed_at: str = SEED_AT, *, world_at: str | None = None, overrides: dict | None = None,
               skip: Sequence[tuple[str, str]] = ()) -> dict:
        """The 27 Oct sample set: world and dollar first (parity), then the local prices."""
        vals = dict(SAMPLE) | dict(overrides or {})
        out = {}
        world = ("gold.world.spot.usd_oz", "spot")
        if world not in skip:   # world spot read every 60 s: one read just before the local prices (parity) too
            self.obs(*world, vals[world], shift(observed_at, minutes=-1))
        for (name, side), v in vals.items():
            if (name, side) in skip:
                continue
            at = (world_at or shift(observed_at, minutes=6)) if name == "gold.world.spot.usd_oz" else observed_at
            out[(name, side)] = self.obs(name, side, v, at)
        return out

    # --- news
    def news(self, title: str, *, source_id: str = "src_brecorder", categories: Sequence[str] = ("gold",),
             stored_at: str = "2026-10-27T10:50:00Z", published_at: str | None = "same",
             text: str | None = None, url: str | None = None) -> NewsItem:
        text_ref = text_sha = None
        if text is not None:
            text_ref, text_sha = stage_article_text(self.articles_dir, text)
        fid = bytes_hash(title.encode())[7:17]
        item = NewsItem(item_id=new_id("nws", parse_utc(stored_at)), source_id=source_id,
                        feed_id=FEED_OF[source_id], fixed_id=fid, version=1,
                        fingerprint=fingerprint(title, text), title=title,
                        url=url or f"https://example.org/illustrative/{fid}",
                        published_at=shift(stored_at, minutes=-9) if published_at == "same" else published_at,
                        modified_at=None, fetched_at=stored_at, available_at=stored_at, text_ref=text_ref,
                        text_sha256=text_sha, categories=tuple(categories), keywords_version="1.0",
                        fetch_id=new_id("fch", parse_utc(stored_at)))
        self.at(stored_at)
        ack = self.writer.append_news([item])[0]
        assert ack.action == "stored", ack
        return self.reader.news_versions(item.source_id, item.fixed_id)[-1]

    def fetches(self, at: str = SEED_AT, *, failed: Sequence[str] = ()) -> None:
        """One fetch-log row per active news feed at `at`; feeds in `failed` failed (HTTP 503)."""
        self.at(at)
        logs = [FetchLog(fetch_id=new_id("fch", parse_utc(at)), feed_id=f,
                         source_id=self.registries.feed(f)["source_id"], collector="news", url=None, started_at=at,
                         finished_at=at, outcome="http_error" if f in failed else "ok",
                         http_status=503 if f in failed else 200) for f in NEWS_FEEDS]
        acks = self.writer.append_fetch_logs(logs)
        assert all(a.action == "stored" for a in acks), acks

    # --- runs
    def shown_run(self, run_id: str, as_of: str) -> None:
        """A past run that showed its brief (session_start) and decided: news before it is used up."""
        self.at(as_of)
        run = Run(run_id=run_id, root_run_id=run_id, mode="live", kind="daily", scheduled_for=as_of, as_of=as_of,
                  started_at=as_of)
        self.writer.append_run(run)
        self.writer.append_run_event(RunEvent(run_id=run_id, seq=1, ts=as_of, actor="runner", type="session_start"))
        self.writer.append_run(replace(run, status="decided", finished_at=as_of))


@pytest.fixture
def kstore(tmp_path: Path, registries: Registries, calendar: MarketCalendar) -> KStore:
    conn = connect_rw(tmp_path / "store.sqlite3")
    clock = FrozenClock("2026-10-20T00:00:00Z")
    articles = tmp_path / "articles"
    articles.mkdir()
    writer = LocalWriter(conn, clock=clock, registries=registries, rules=RULES, calendar=calendar,
                         articles_dir=articles, live_store=True)
    yield KStore(conn=conn, writer=writer, reader=SqliteStoreReader(conn, articles_dir=articles), clock=clock,
                 registries=registries, calendar=calendar, articles_dir=articles)
    conn.close()


def stage_events(runlog: RunLog) -> list[dict]:
    """A run log's events in reference.stage_problems() shape: the gateway's checked reads, the write tools' stored
    writes."""
    out: list[dict] = []
    for e in runlog.events:
        d = e.data
        if e.type == "tool_call" and d.get("reads"):
            out += [{"seq": e.seq, "type": e.type, "read": r["read"], "answer": r["answer"]} for r in d["reads"]]
        elif e.actor == "write_tools" and e.type in ("reasoning", "report", "decision"):
            out.append({"seq": e.seq, "type": e.type, "write": {k: d[k] for k in ("tool", "stage", "round2")
                                                                 if k in d}})
        else:
            out.append({"seq": e.seq, "type": e.type})
    return out


def make_state(run_id: str = RUN_ID, as_of: str = RUN_AT, signals: str = "shown", slot: str | None = None) -> RunState:
    """slot: when the run's collection began (default 15 minutes before the cutoff)."""
    return RunState(cutoff=Cutoff(run_id=run_id, root_run_id=run_id, mode="live", as_of=as_of, signals=signals,
                                  slot=slot or shift(as_of, minutes=-15)))


@dataclass
class Rig:
    """One run's readers, write tools and run log over the same store; a gateway per session on first use."""
    state: RunState
    store: KStore
    readers: Readers
    tools: WriteTools
    runlog: RunLog
    clock: FrozenClock

    def gateway_for(self, session: str) -> Any:
        from goldpaper.agent.gateway import Gateway   # the agent layer, only for the tests that dispatch
        return Gateway(session=session, state=self.state, readers=self.readers, write_tools=self.tools,
                       runlog=self.runlog, tool_specs=session_tools(self.store.registries, session), clock=self.clock)

    @cached_property
    def gateway(self) -> Any:
        """Session 1's gateway."""
        return self.gateway_for("predictor_1")


def make_rig(kstore: KStore, settings: Settings, *, state: RunState | None = None, article_text: Any = None) -> Rig:
    st = state or make_state()
    clk = FrozenClock(st.cutoff.as_of)
    kstore.at(st.cutoff.as_of)
    runlog = RunLog(run_id=st.cutoff.run_id, writer=kstore.writer, clock=clk)
    prov = {"session_id": "session-test-0001", "model": EXAMPLE_MODEL_ID, "claude_code_version": "2.1.316",
            "policy_hash": "sha256:" + "a" * 64, "release_tag": "p1-test"}
    readers = Readers(state=st, store=kstore.reader, writer=kstore.writer, registries=kstore.registries, clock=clk,
                      article_text=article_text)
    tools = WriteTools(state=st, store=kstore.reader, writer=kstore.writer, registries=kstore.registries, rules=RULES,
                       settings=settings, clock=clk, provenance=prov, runlog=runlog)
    return Rig(state=st, store=kstore, readers=readers, tools=tools, runlog=runlog, clock=clk)


def collect_feeds(kstore: KStore, settings: Settings, transport: Any, feeds: Sequence[str]) -> None:
    """The feeds collected from the fixtures at the store's clock, each by its kind's collector."""
    ctx = CollectContext(settings=replace(settings, mode="live", articles_dir=kstore.articles_dir),
                         registries=kstore.registries, clock=kstore.clock, transport=transport, store=kstore.reader,
                         throttle=HostThrottle(kstore.clock, sleep=lambda s: None, state_dir=settings.locks_dir))
    for f in feeds:
        kind = kstore.registries.feed(f)["kind"]
        collector = (voices.VoicesCollector if kind in voices.KINDS else macro.MacroCollector if kind in macro.KINDS
                     else news.FeedCollector)(f)
        assert run_collector(collector, ctx, kstore.writer).problems == (), f


def ask(rig: Rig, producer: str, **tool_input: Any) -> tuple[dict, dict]:
    """ask's answer and its stored Report, valid and requested by the rig's role."""
    out = rig.readers.ask(producer, tool_input)
    body = rig.store.reader.record(out["digest"]["report_id"]).body
    assert validate(body, "report") == [] and body["request"]["requested_by"] == rig.state.role
    return out, body


def reasoning(state: RunState, *, directions: Sequence[str] = ("up", "down", "flat"), **scenario: Any) -> dict:
    """A write_reasoning input citing the run's first read: one scenario per direction (the first kept, the rest
    rejected), each with `scenario` merged in, and a pre-mortem."""
    return {"scenarios": [{
        "direction": d, "premise": f"(Illustrative) The TT-bar ends {d} as world gold moves.",
        "why_it_could_happen": "(Illustrative) World moves reach the TT-bar within a day or two.",
        "what_we_would_see": "(Illustrative) World spot and the TT-bar moving the same way.",
        "evidence": [state.read_ids[0]], "counter_argument": "(Illustrative) The rupee could offset it.",
        "verdict": "keep" if i == 0 else "reject", "verdict_reason": "(Illustrative) The stored prices say so."}
        | scenario for i, d in enumerate(directions)],
        "premortem": {"assume_it_lost_because": "(Illustrative) The rupee firmed and the TT-bar fell.",
                      "would_reverse_if": "(Illustrative) World spot falls 2% by the next run."}}


def fetched(state: RunState, url: str = WEB_URL) -> None:
    """A page this run fetched, as the web-log hook records it."""
    state.web.append({"at": state.cutoff.as_of, "tool": "WebFetch", "input": url, "result_hash": "sha256:" + "0" * 64,
                      "urls": [url]})
    state.numbers |= numbers_in(PAGE_TEXT)


DEADLINE = "2026-11-10"   # two weeks after 27 Oct


def level(action: str = "BUY", tolas: int | str = 1, price: str = "410000", evidence: Sequence[str] = (WEB_URL,),
          **kw: Any) -> dict:
    """One write_view level; by default BUY 1 on a dip, Rs 12,156 below the 27 Oct TT-bar sell, citing the fetched
    page, standing two weeks at our 30% chance, then a fallback buy of 1 tola (Stage 15)."""
    return {"action": action, "tolas": tolas, "price": price, "reason": "(Illustrative) A move this far changes the "
                                                                       "case.", "evidence": list(evidence),
            "deadline": DEADLINE, "reach_chance": "0.3", "fallback": {"action": "buy", "tolas": 1}} | kw


def view(stage: str = "draft", *, action: str = "BUY", tolas: int = 1, answers: Sequence[dict] = (),
         evidence: Sequence[str] = (WEB_URL,), **kw: Any) -> dict:
    """A write_view input: one fundamental world-gold driver on every horizon citing `evidence` (default the fetched
    page), each horizon up at 0.5, one level (SELL all for a SELL, else BUY 1), proposing `action` `tolas`; a final
    carries `answers`; nothing changed since the last run."""
    return {"stage": stage, "levels": [level("SELL", "all", evidence=evidence) if action == "SELL" else
                                       level(evidence=evidence)], "changed": "(Illustrative) Nothing material.",
            "no_level": "(Illustrative) The evidence favours holding through dips.",
            "drivers": [{
        "title": "(Illustrative) The dollar weakens", "statement": "(Illustrative) A softer dollar lifts world gold, "
        "and the TT-bar follows within days.", "channel": "world_gold", "basis": "fundamental",
        "rupees_per_tola": "2500", "size_basis": SIZE_BASIS, "horizons": ["days", "weeks", "months"],
        "evidence": list(evidence)}],
        "views": [{"horizon": h, "chances": {"up": "0.5", "flat": "0.3", "down": "0.2"},
                   "counterpoints": ["(Illustrative) The rupee could firm."],
                   "what_would_change": ["(Illustrative) A stronger dollar."]} for h in ("days", "weeks", "months")],
        "proposed": {"action": action, "tolas": 0 if action == "HOLD" else tolas,
                     "asymmetry": "(Illustrative) More to gain than to lose after costs."},
        "thesis": THESIS | {"evidence": list(evidence)},
        "plan_summary": "(Illustrative) Buy now while the dollar slides; buy more on a dip if the case holds.",
        "playbook": [], "why_lines": ["(Illustrative) The dollar slides, and the bar follows within days."],
        "biggest_risk": "(Illustrative) The dollar firms again.",
        "long_view": {"text": "(Illustrative) Gold sits below its high, with room to recover.",
                      "evidence": list(evidence)}} | ({"answers": list(answers)} if stage == "final" else {}) | kw


THESIS = {"call": "(Illustrative) The dollar's slide lifts world gold over the coming weeks.",
          "why": "(Illustrative) A softer dollar lifts world gold, and the TT-bar follows within days.",
          "expect": "(Illustrative) World gold stays above its recent floor.", "by": "2027-01-22",
          "confidence": "0.6", "wrong_if": "(Illustrative) The dollar firms again.",
          "test": {"series": "gold.world.spot.usd_oz", "side": "spot", "measure": "level", "window": None, "op": "gt",
                   "threshold": "3900"}}


def objection(check: str = "C3", severity: str = "major", target: str | None = None, **kw: Any) -> dict:
    """One write_critique objection."""
    return {"title": f"(Illustrative) {check} objection", "statement": "(Illustrative) The rupee outlook is not "
            "weighed.", "check": check, "severity": severity, "fix": "(Illustrative) Weigh it.", "evidence": []} | \
        ({"target": target} if target else {}) | kw


def critique(*objections: dict) -> dict:
    """A write_critique input: the objections, their checks failed, every other check passed."""
    failed = {o["check"] for o in objections}
    return {"objections": list(objections), "checks": [
        {"check": c, "result": "fail" if c in failed else "pass", "checked": "(Illustrative) Checked the view."}
        for c in CHECKS]}


def as_critic(rig: Rig, tool_input: dict) -> Receipt:
    """write_critique in the critic's session, then back to the predictor."""
    rig.state.role = "critic"
    try:
        return rig.tools.write_critique(tool_input)
    finally:
        rig.state.role = "predictor"


def answer(objection_id: str, verdict: str = "accept", evidence: Sequence[str] = ()) -> dict:
    return {"objection": objection_id, "verdict": verdict, "reason": "(Illustrative) The critic is right.",
            "evidence": list(evidence)}


def ok(r: Receipt) -> Receipt:
    assert r.status == "accepted", r
    return r


def decide(action: str = "BUY", tolas: int | None = 1, **kw: Any) -> dict:
    """A write_decision input."""
    return {"action": action, "reason": "(Illustrative) World strength usually reaches the local rate late."} | \
        ({"tolas": tolas} if tolas is not None else {}) | kw


def scenarios(buy: Any = "420956", chances: Sequence[str] = ("0.5", "0.3", "0.2")) -> list[dict]:
    """remaining_move_after_costs scenarios around the TT-bar buy `buy` with a view's chances (view()'s by default): up
    Rs 10,000 above, flat at it and down Rs 10,000 below, as the flat band of Rs 3,200 classes them."""
    b = int(Decimal(str(buy)))
    return [{"price": str(b + d), "chance": c} for d, c in zip((10000, 0, -10000), chances)]


SCENARIOS = scenarios()


def costed(rig: Rig, tolas: int, chances: Sequence[str] = ("0.5", "0.3", "0.2"), horizon: str = "days") -> dict:
    """remaining_move_after_costs for `tolas` and `horizon`, as the predictor calls it before proposing a BUY of that
    size (1 tola for a wait)."""
    buy = rig.store.reader.latest_observation("gold.pk.rwp.tt_bar.tola_24k", "buy", stored_by=rig.state.cutoff.as_of)
    return rig.readers.remaining_move_after_costs(tolas, scenarios(buy.value, chances), horizon)


def reasoned(rig: Rig, tolas: int = 1) -> None:
    """What comes before a draft: the fetched page, the reasoning and remaining_move_after_costs for `tolas` (1 for a
    HOLD: the cost of waiting)."""
    fetched(rig.state)
    ok(rig.tools.write_reasoning(reasoning(rig.state)))
    costed(rig, tolas or 1)


def ready(rig: Rig, action: str = "BUY", tolas: int = 1) -> None:
    """Every write before the decision, all proposing `action` `tolas`: reasoned(), the draft, a critique with no
    objection and the final."""
    reasoned(rig, 0 if action == "HOLD" else tolas)
    today, prev = karachi_date(rig.state.cutoff.as_of).isoformat(), last_final(rig.store.reader, rig.state.cutoff)
    end = min((lv["deadline"] for lv in (prev["extensions"][SIGNALS]["levels"] if prev else ())
               if lv.get("deadline", "") > today), default=(karachi_date(rig.state.cutoff.as_of) + timedelta(days=14))
              .isoformat())   # a carried level keeps its deadline (Stage 15)
    on = lambda v: v | {"levels": [lv | {"deadline": end} for lv in v["levels"]]}  # noqa: E731
    ok(rig.tools.write_view(on(view(action=action, tolas=tolas))))
    ok(as_critic(rig, critique()))
    ok(rig.tools.write_view(on(view("final", action=action, tolas=tolas))))


def board(sell: str) -> dict:
    """The TT-bar at `sell`, its buy Rs 1,200 under (the 27 Oct spread), as kstore.prices overrides."""
    tt = "gold.pk.rwp.tt_bar.tola_24k"
    return {(tt, "sell"): sell, (tt, "buy"): str(int(sell) - 1200)}


def waited(kstore: KStore, settings: Settings, levels: Sequence[dict], sell: str = "422156", buy: int = 0,
           as_of: str = shift(RUN_AT, days=-1), **kw: Any) -> Rig:
    """Yesterday's run (26 Oct, 18:00 PKT), the TT-bar sell at `sell`: a wait (or a BUY of `buy`) whose final view
    holds `levels` (and `kw`, e.g. a playbook)."""
    act = {"action": "BUY", "tolas": buy} if buy else {"action": "HOLD"}
    kstore.prices(shift(as_of, minutes=-10), overrides=board(sell))
    rig = make_rig(kstore, settings, state=make_state(run_id=PREV_RUN_ID, as_of=as_of))
    brief(rig)
    reasoned(rig, buy)
    ok(rig.tools.write_view(view(levels=list(levels), **act, **kw)))
    ok(as_critic(rig, critique()))
    ok(rig.tools.write_view(view("final", levels=list(levels), **act, **kw)))
    ok(rig.tools.write_decision(decide(act["action"], buy or None)))
    return rig


def goal_rig(kstore: KStore, settings: Settings, *, as_of: str = RUN_AT, run_id: str = RUN_ID,
             sell: str = "422156") -> Rig:
    """A run under the buying goal (its rules from 1 Oct, Stage 15), the TT-bar sell at `sell`: the brief, the
    reasoning and the cost of waiting (Rs 3,000 a tola) done."""
    kstore.prices(shift(as_of, minutes=-10), overrides=board(sell))
    rig = make_rig(kstore, settings, state=make_state(run_id=run_id, as_of=as_of))
    brief(rig)
    rig.tools.rules = replace(rig.tools.rules, goal_since="2026-10-01")
    reasoned(rig, 0)
    return rig


GOAL = "Goal: grow the paper portfolio with one well-reasoned decision a run (test goal)."


def brief(rig: Rig, rules: Any = RULES):
    s = rig.store
    return build_brief(rig.state, s.reader, registries=s.registries, rules=rules, goal_text=GOAL)


def seeded_rig(kstore: KStore, settings: Settings, *, shown: bool = True) -> Rig:
    """27 Oct prices, one news item, every feed fetched; then the brief, or (shown=False) the store's clock two
    seconds past the cutoff, where the cycle's children are stored."""
    kstore.prices()
    kstore.news("(Illustrative) Gold price falls by Rs1,300 per tola", categories=("local.pk.gold_market",))
    kstore.fetches()
    rig = make_rig(kstore, settings)
    if shown:
        brief(rig)
    else:
        kstore.at(shift(RUN_AT, seconds=2))
    return rig


@pytest.fixture
def rig(kstore: KStore, settings: Settings) -> Rig:
    """seeded_rig: the 27 Oct store with the brief shown."""
    return seeded_rig(kstore, settings)


def full_run(kstore: KStore, settings: Settings, *, run_id: str = RUN_ID, as_of: str = RUN_AT,
             decision: dict | None = None, overrides: dict | None = None) -> Rig:
    """One whole run at `as_of`: prices seeded 10 minutes before, the brief, ask prices, then ready() and one
    decision (default BUY 1). Returns the rig (state holds the ids)."""
    kstore.prices(shift(as_of, minutes=-10), overrides=overrides)
    rig = make_rig(kstore, settings, state=make_state(run_id=run_id, as_of=as_of))
    brief(rig)
    rig.readers.ask("prices", {})
    d = decision or decide()
    ready(rig, d["action"], d.get("tolas") or 0)
    ok(rig.tools.write_decision(d))
    return rig
