"""Fixtures for the data builder's tests: a temporary store, its writer and reader, a robots guard and a collect
context, all over recorded fixtures (no network) and the frozen clock."""

from __future__ import annotations

import pytest

from goldpaper.config import RULES
from goldpaper.data import db
from goldpaper.data.collectors.base import CollectContext
from goldpaper.data.http import HostThrottle
from goldpaper.data.robots import RobotsGuard
from goldpaper.data.writer import LocalWriter, ReadWriteStore
from goldpaper.ids import new_id
from goldpaper.timeutil import parse_utc
from goldpaper.types import Observation

TT = "gold.pk.rwp.tt_bar.tola_24k"
WORLD = "gold.world.spot.usd_oz"
FX = "fx.usdpkr.open_market"


@pytest.fixture
def conn(settings):
    c = db.connect_rw(settings.db_path)
    yield c
    c.close()


@pytest.fixture
def writer(conn, frozen_clock, registries, calendar, settings) -> LocalWriter:
    """A writer on a scratch store that accepts every mode (live and test rows)."""
    return LocalWriter(conn, clock=frozen_clock, registries=registries, rules=RULES, calendar=calendar,
                       articles_dir=settings.articles_dir, live_store=False)


@pytest.fixture
def live_writer(conn, frozen_clock, registries, calendar, settings) -> LocalWriter:
    """A writer that treats its store as the live store (refuses replay/test/backfill rows and records)."""
    return LocalWriter(conn, clock=frozen_clock, registries=registries, rules=RULES, calendar=calendar,
                       articles_dir=settings.articles_dir, live_store=True)


@pytest.fixture
def reader(conn, settings) -> db.SqliteStoreReader:
    return db.SqliteStoreReader(conn, articles_dir=settings.articles_dir)


@pytest.fixture
def store(reader, writer) -> ReadWriteStore:
    return ReadWriteStore(reader, writer)


@pytest.fixture
def robots(settings, registries, fake_transport, frozen_clock, store) -> RobotsGuard:
    return RobotsGuard(settings=settings, registries=registries, transport=fake_transport, clock=frozen_clock,
                       store=store)


class SleepRecorder(list):
    def __call__(self, seconds: float) -> None:
        self.append(seconds)


@pytest.fixture
def sleeps() -> SleepRecorder:
    return SleepRecorder()


@pytest.fixture
def ctx(settings, registries, calendar, frozen_clock, fake_transport, robots, reader, sleeps) -> CollectContext:
    return CollectContext(settings=settings, registries=registries, calendar=calendar, clock=frozen_clock,
                          transport=fake_transport, robots=robots, store=reader,
                          throttle=HostThrottle(frozen_clock, sleep=sleeps))


def _make_obs(name: str, side: str, value: str, at: str, *, source_id: str = "src_pakgold",
             source_tool: str = "live_gold_rate", unit: str | None = None, mode: str = "live",
             source_ts: str | None = "same", flags: tuple[str, ...] = (), extra: dict | None = None,
             session_date: str | None = None, **kw) -> Observation:
    """A hand-made observation observed (and fetched) at `at`."""
    units = {TT: "PKR/tola", WORLD: "USD/oz", FX: "PKR/USD", "gold.pk.rwp.rawa.tola_24k": "PKR/tola",
             "gold.pk.khi.sarafa_card.tola_24k": "PKR/tola", "gold.pk.khi.association.tola_24k": "PKR/tola",
             "gold.pk.khi.association.g10_24k": "PKR/10g"}
    return Observation(observation_id=new_id("obs", parse_utc(at)), asset=None, name=name, side=side, value=value,
                       unit=unit or units[name], source_id=source_id, source_tool=source_tool,
                       source_ts=at if source_ts == "same" else source_ts, observed_at=at, fetched_at=at,
                       available_at=at, mode=mode, flags=flags, extra=extra or {}, session_date=session_date, **kw)


def _market(writer: LocalWriter, clock, at: str, *, world: str = "4061.16", fx: str = "280.0000",
           tt_sell: str | None = None, **kw) -> list:
    """Store a world spot and an open-market sell (and optionally a TT-bar sell) observed at `at`."""
    clock.set(at)
    rows = [_make_obs(WORLD, "spot", world, at, source_id="src_livepriceofgold"), _make_obs(FX, "sell", fx, at)]
    if tt_sell is not None:
        rows.append(_make_obs(TT, "sell", tt_sell, at, **kw))
    acks = writer.append_observations(rows)
    return acks


@pytest.fixture
def make_obs():
    """make_obs(name, side, value, at, **fields) → a hand-made Observation (tests can't import conftest)."""
    return _make_obs


@pytest.fixture
def market(writer, frozen_clock):
    """market(at, world=..., fx=..., tt_sell=...) stores a world spot and dollar (and a TT-bar sell) at `at`."""
    return lambda at, **kw: _market(writer, frozen_clock, at, **kw)
