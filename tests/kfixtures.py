"""The real-store test rig for the knowledge, records and agent tests. Owner: 'knowledge'.

LocalWriter over a temporary SQLite file and a SqliteStoreReader on the same connection: the same writer rules
(stored_at, the chain, links, contract validation, append-only triggers) the runner uses. Rows are hand-made from the
27 Oct 2026 sample values; invented news says "(Illustrative)". The run is at 18:00 PKT on Tue 27 Oct 2026 (RUN_AT);
the writer has its own frozen clock (`kstore.at(...)`), so each row's stored_at is set exactly.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Sequence

import pytest

from goldpaper.agent.gateway import Gateway
from goldpaper.config import EXAMPLE_MODEL_ID, RULES, Settings
from goldpaper.contracts import Registries, bytes_hash
from goldpaper.data.db import SqliteStoreReader, connect_rw
from goldpaper.data.dedupe import fingerprint
from goldpaper.data.writer import LocalWriter, stage_article_text
from goldpaper.ids import new_id
from goldpaper.knowledge.context import build_stage1, build_stage2
from goldpaper.knowledge.readers import Readers
from goldpaper.knowledge.registries import predictor_tools
from goldpaper.records.runlog import RunLog
from goldpaper.records.write_tools import WriteTools
from goldpaper.timeutil import FrozenClock, MarketCalendar, parse_utc, to_utc_str
from goldpaper.types import Cutoff, FetchLog, NewsItem, Observation, Run, RunEvent, RunState

RUN_AT = "2026-10-27T13:00:00Z"          # 18:00 PKT, Tuesday 27 Oct 2026
SEED_AT = "2026-10-27T12:50:00Z"         # 17:50 PKT: the 17:55 price read, world spot a minute later
RUN_ID = "run_01M5Z80K90E4M2JBPP4EF0ZKYE"
PREV_RUN_ID = "run_01M5WKAE00E4M2JBPP4EF0ZKYE"  # yesterday's cycle (26 Oct)
NEXT_RUN_ID = "run_01M62ZMR00E4M2JBPP4EF0ZKYE"  # tomorrow's cycle (28 Oct)

SOURCE_OF = {
    "gold.pk.rwp.tt_bar.tola_24k": ("src_pakgold", "live_gold_rate"),
    "gold.pk.rwp.rawa.tola_24k": ("src_pakgold", "live_gold_rate"),
    "fx.usdpkr.open_market": ("src_pakgold", "live_gold_rate"),
    "gold.world.spot.usd_oz": ("src_livepriceofgold", "live_gold_rate"),
    "gold.pk.khi.sarafa_card.tola_24k": ("src_sarafa_pk", "association_rate"),
    "gold.pk.khi.association.tola_24k": ("src_brecorder", "association_press"),
    "gold.pk.khi.association.g10_24k": ("src_brecorder", "association_press"),
}
SAMPLE = {  # 27 Oct 2026 (your sample outputs; the association rate as Business Recorder published it)
    ("gold.world.spot.usd_oz", "spot"): "4061.16",
    ("fx.usdpkr.open_market", "buy"): "277.50",
    ("fx.usdpkr.open_market", "sell"): "280.00",
    ("gold.pk.rwp.tt_bar.tola_24k", "sell"): "422156",
    ("gold.pk.rwp.tt_bar.tola_24k", "buy"): "420956",
    ("gold.pk.rwp.rawa.tola_24k", "sell"): "418656",
    ("gold.pk.rwp.rawa.tola_24k", "buy"): "417456",
    ("gold.pk.khi.sarafa_card.tola_24k", "level"): "418800",
}
NEWS_FEEDS = ("feed_brecorder_latest", "feed_brecorder_markets", "feed_app_business", "feed_app_gold_prices",
              "feed_app_wp_tola", "feed_fed_monetary", "feed_gdelt_gold", "feed_gdelt_fed", "feed_gdelt_dollar",
              "feed_gdelt_central_banks", "feed_gdelt_conflict", "feed_gdelt_pakistan_economy")
FEED_OF = {"src_brecorder": "feed_brecorder_latest", "src_app": "feed_app_business", "src_fed": "feed_fed_monetary",
           "src_gdelt": "feed_gdelt_gold"}


def shift(ts: str, **delta: float) -> str:
    from datetime import timedelta
    return to_utc_str(parse_utc(ts) + timedelta(**delta))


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
    made: list = field(default_factory=list)

    def at(self, ts: str) -> "KStore":
        self.clock.set(ts)
        return self

    # --- prices
    def obs(self, name: str, side: str, value: str, observed_at: str, *, stored_at: str | None = None,
            source_ts: str | None = "same", session_date: str | None = None, flags: Sequence[str] = (),
            source_id: str | None = None) -> Observation:
        src, tool = SOURCE_OF[name]
        m = self.registries.metric(name)
        o = Observation(observation_id=new_id("obs", parse_utc(observed_at)), asset="gold.pk.24k", name=name,
                        side=side, value=value, unit=m["unit"], source_id=source_id or src, source_tool=tool,
                        source_ts=observed_at if source_ts == "same" else source_ts, observed_at=observed_at,
                        fetched_at=observed_at, available_at=observed_at, session_date=session_date,
                        flags=tuple(flags), fetch_id=new_id("fch", parse_utc(observed_at)),
                        raw_sha256=bytes_hash(f"{name}{side}{value}{observed_at}".encode()))
        self.at(stored_at or observed_at)
        ack = self.writer.append_observations([o])[0]
        assert ack.action == "stored", ack
        return self.reader.latest_observation(name, side, stored_by=ack.stored_at)

    def prices(self, observed_at: str = SEED_AT, *, world_at: str | None = None, overrides: dict | None = None,
               skip: Sequence[tuple[str, str]] = (), association: str | None = "422136",
               association_day: str = "2026-10-27") -> dict:
        """The 27 Oct sample set: world and dollar first (parity), then the local prices; the association rate as a
        daily fixing for `association_day` (published 17:24 PKT)."""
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
        if association and ("gold.pk.khi.association.tola_24k", "level") not in skip:
            at = f"{association_day}T12:24:00Z"
            out[("gold.pk.khi.association.tola_24k", "level")] = self.obs(
                "gold.pk.khi.association.tola_24k", "level", association, at, session_date=association_day)
        return out

    # --- news
    def news(self, title: str, *, source_id: str = "src_brecorder", categories: Sequence[str] = ("gold",),
             stored_at: str = "2026-10-27T10:50:00Z", published_at: str | None = "same", fixed_id: str | None = None,
             text: str | None = None, url: str | None = None, feed_id: str | None = None) -> NewsItem:
        text_ref = text_sha = None
        if text is not None:
            text_ref, text_sha = stage_article_text(self.articles_dir, text)
        fid = fixed_id or bytes_hash(title.encode())[7:17]
        item = NewsItem(item_id=new_id("nws", parse_utc(stored_at)), source_id=source_id,
                        feed_id=feed_id or FEED_OF[source_id], fixed_id=fid, version=1,
                        fingerprint=fingerprint(title, text), title=title,
                        url=url or f"https://example.org/illustrative/{fid}",
                        published_at=shift(stored_at, minutes=-9) if published_at == "same" else published_at,
                        modified_at=None, fetched_at=stored_at, available_at=stored_at, text_ref=text_ref,
                        text_sha256=text_sha, categories=tuple(categories), keywords_version="1.0",
                        fetch_id=new_id("fch", parse_utc(stored_at)))
        self.at(stored_at)
        ack = self.writer.append_news([item])[0]
        assert ack.action == "stored", ack
        return self.reader.news_item(item.item_id)

    def fetches(self, at: str = SEED_AT, *, failed: Sequence[str] = (), outcome: str = "http_error") -> None:
        """One fetch-log row per active news feed at `at`; feeds in `failed` failed (HTTP 503)."""
        self.at(at)
        logs = [FetchLog(fetch_id=new_id("fch", parse_utc(at)), feed_id=f,
                         source_id=self.registries.feed(f)["source_id"], collector="news", url=None, started_at=at,
                         finished_at=at, outcome=outcome if f in failed else "ok",
                         http_status=503 if f in failed else 200) for f in NEWS_FEEDS]
        acks = self.writer.append_fetch_logs(logs)
        assert all(a.action == "stored" for a in acks), acks

    # --- runs
    def shown_run(self, run_id: str, as_of: str) -> None:
        """A past run that showed its stage-1 brief (session_start) and decided: news before it is used up."""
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
    """A run log's events in reference.stage_problems() shape."""
    out: list[dict] = []
    for e in runlog.events:
        d = e.data
        if e.type == "blind_view":
            out.append({"seq": e.seq, "type": e.type, "receipt_id": d.get("receipt_id")})
        elif e.type == "tool_call" and (d.get("reads") or d.get("write")):
            out += [{"seq": e.seq, "type": e.type, "read": r["read"], "answer": r["answer"]}
                    for r in d.get("reads", [])]
            out += [{"seq": e.seq, "type": e.type, "write": d["write"]}] if d.get("write") else []
        else:
            out.append({"seq": e.seq, "type": e.type})
    return out


def make_state(run_id: str = RUN_ID, as_of: str = RUN_AT, mode: str = "live", signals: str = "shown") -> RunState:
    return RunState(cutoff=Cutoff(run_id=run_id, root_run_id=run_id, mode=mode, as_of=as_of, signals=signals))


@dataclass
class Rig:
    """One run's readers, write tools, run log and gateway over the same store."""
    state: RunState
    store: KStore
    readers: Readers
    tools: WriteTools
    runlog: RunLog
    clock: FrozenClock
    gateway: Gateway


def make_rig(kstore: KStore, settings: Settings, *, state: RunState | None = None, clock: FrozenClock | None = None,
             article_text: Any = None) -> Rig:
    st = state or make_state()
    clk = clock or FrozenClock(st.cutoff.as_of)
    kstore.at(st.cutoff.as_of)
    runlog = RunLog(run_id=st.cutoff.run_id, writer=kstore.writer, clock=clk)
    prov = {"session_id": "session-test-0001", "model": EXAMPLE_MODEL_ID, "claude_code_version": "2.1.316",
            "policy_hash": "sha256:" + "a" * 64, "release_tag": "p1-test"}
    readers = Readers(state=st, store=kstore.reader, writer=kstore.writer, registries=kstore.registries,
                      calendar=kstore.calendar, clock=clk, article_text=article_text)
    tools = WriteTools(state=st, store=kstore.reader, writer=kstore.writer, registries=kstore.registries,
                       calendar=kstore.calendar, rules=RULES, settings=settings, clock=clk, provenance=prov,
                       runlog=runlog)
    gateway = Gateway(state=st, readers=readers, write_tools=tools, runlog=runlog,
                      tool_specs=predictor_tools(kstore.registries),
                      reveal=lambda s: build_stage2(s, kstore.reader))
    return Rig(state=st, store=kstore, readers=readers, tools=tools, runlog=runlog, clock=clk, gateway=gateway)


def opinion(*, direction: str = "up", probs: tuple[float, float, float] = (0.45, 0.35, 0.2), low: str = "418000",
            high: str = "432000", p_event: float = 0.48, findings: list | None = None, status: str = "complete",
            gaps: list | None = None, drivers: list | None = None) -> dict:
    """A schema-valid write_opinion output (the llm-output schema)."""
    fs = findings if findings is not None else [{
        "ref": "f1", "type": "analysis", "category": "gold.world", "also_categories": [],
        "title": "(Illustrative) World up; local rates only partly followed",
        "statement": "World spot rose while the TT-bar sell lagged.", "occurred_at": None, "valid_until": None,
        "entities": [], "impact": {"direction": "up", "strength": "medium", "horizon": "weeks_1_2", "acts_on": "local",
                                   "channels": [], "probability": None, "rationale": "Lagged pass-through."},
        "confidence": {"level": "moderate", "basis": "Fresh prices."}, "importance": 4,
        "evidence_refs": [], "metric_refs": ["m1"], "derived_from": [], "scenario_tags": []}]
    return {"status": status, "summary": "(Illustrative) World gold rose; the TT-bar lagged.",
            "view": {"direction": direction, "probabilities": {"up": probs[0], "flat": probs[1], "down": probs[2]},
                     "expected_low": low, "expected_high": high,
                     "events": [{"rule": "res.std_e12.v1", "probability": p_event}],
                     "confidence": {"level": "moderate", "basis": "Fresh prices; thin news."},
                     "driver_refs": drivers if drivers is not None else ["f1"], "counter_refs": [],
                     "change_indicators": ["world gold gives back today's rise"], "scenario_tags": [],
                     "rationale": "A catch-up is more likely than not."},
            "findings": fs, "gaps": gaps or []}


def buy_call(target: str = "430000", stop: str = "415000", **kw: Any) -> dict:
    return {"call": "BUY", "target": target, "stop": stop, "confidence": 0.42, "expected_net_return_pct": "0.90",
            "p_event": 0.48, "rationale": "(Illustrative) World strength usually reaches the local rate late. The "
                                          "stop sits below last week's low."} | kw


GOAL = "Goal: one well-reasoned paper call a day (test goal)."


def stage1(rig: Rig, *, article_text: Any = None):
    s = rig.store
    return build_stage1(rig.state, s.reader, registries=s.registries, calendar=s.calendar, rules=RULES, goal_text=GOAL,
                        article_text=article_text)


def stage2(rig: Rig):
    return build_stage2(rig.state, rig.store.reader)


def seeded_rig(kstore: KStore, settings: Settings, *, brief: bool = True) -> Rig:
    """27 Oct prices, one news item, every feed fetched; then the stage-1 brief, or (brief=False) the store's clock two
    seconds past the cutoff, where the cycle's children are stored."""
    kstore.prices()
    kstore.news("(Illustrative) Gold price falls by Rs1,300 per tola", categories=("local.pk.gold_market",))
    kstore.fetches()
    rig = make_rig(kstore, settings)
    if brief:
        stage1(rig)
    else:
        kstore.at(shift(RUN_AT, seconds=2))
    return rig


def full_run(kstore: KStore, settings: Settings, *, run_id: str = RUN_ID, as_of: str = RUN_AT,
             call: dict | None = None, seed: bool = True) -> Rig:
    """One whole cycle at `as_of`: prices seeded 10 minutes before (unless seed=False), stage 1, ask prices, blind
    view, stage 2, final view, one call. Returns the rig (state holds the ids)."""
    if seed:
        kstore.prices(shift(as_of, minutes=-10), association_day=as_of[:10])
    rig = make_rig(kstore, settings, state=make_state(run_id=run_id, as_of=as_of))
    stage1(rig)
    rig.readers.ask("prices", {})
    r = rig.tools.write_opinion("blind", opinion())
    assert r.status == "accepted", r
    stage2(rig)
    r = rig.tools.write_opinion("final", opinion())
    assert r.status == "accepted", r
    r = rig.tools.write_prediction(call or buy_call())
    assert r.status == "accepted", r
    return rig


def add_outcome(kstore: KStore, prediction_id: str, *, result: str = "came_true", stored_at: str,
                net_pkr: str | None = "6000.0000", component: str = "call"):
    """An outcome record as the checks engine writes it (goldpaper.types.Outcome, write-once, its own record)."""
    from goldpaper.types import Outcome, PendingRecord, RunRef, to_dict
    pred = kstore.reader.record(prediction_id)
    o = Outcome(outcome_id=new_id("out", parse_utc(stored_at)), target_id=prediction_id,
                target_as_of=pred.body["as_of"], component=component, rule="res.call.p1", resolves_at=stored_at,
                resolved_at=stored_at, result=result, realized_value=None, baseline=pred.body["baseline"],
                run=RunRef(run_id=None, root_run_id=None, mode="live"), net_pkr=net_pkr, stored_at=stored_at)
    kstore.at(stored_at)
    return kstore.writer.append_records([PendingRecord(record_type="outcome", record_id=o.outcome_id,
                                                       body=to_dict(o), run=o.run, as_of=None)])[0]
