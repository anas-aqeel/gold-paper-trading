"""Fixtures for tests/data: a scratch store, its writer and reader, a robots guard and a collect context."""

from __future__ import annotations

import copy

import pytest

from goldpaper.config import RULES
from goldpaper.contracts import registries as repo_registries
from goldpaper.data import db
from goldpaper.data.collectors.base import CollectContext
from goldpaper.data.http import HostThrottle
from goldpaper.data.robots import RobotsGuard
from goldpaper.data.writer import LocalWriter
from goldpaper.ids import new_id
from goldpaper.timeutil import parse_utc
from goldpaper.types import Observation

TT, WORLD, FX = "gold.pk.rwp.tt_bar.tola_24k", "gold.world.spot.usd_oz", "fx.usdpkr.open_market"


@pytest.fixture
def conn(settings):
    c = db.connect_rw(settings.db_path)
    yield c
    c.close()


@pytest.fixture
def writer(conn, frozen_clock, registries, calendar, settings) -> LocalWriter:
    """A writer on a scratch store that takes every mode (live and test rows)."""
    return LocalWriter(conn, clock=frozen_clock, registries=registries, rules=RULES, calendar=calendar,
                       articles_dir=settings.articles_dir, live_store=False)


@pytest.fixture
def live_writer(writer) -> LocalWriter:
    """The same store treated as the live store (refuses replay/test/backfill rows and records)."""
    live = copy.copy(writer)
    live.live_store = True
    return live


@pytest.fixture
def reader(writer) -> db.SqliteStoreReader:
    return writer.reader


@pytest.fixture
def robots(settings, registries, fake_transport, frozen_clock, reader, writer) -> RobotsGuard:
    return RobotsGuard(settings=settings, registries=registries, transport=fake_transport, clock=frozen_clock,
                       store=reader, writer=writer)


@pytest.fixture
def sleeps() -> list:
    return []


@pytest.fixture
def ctx(settings, registries, calendar, frozen_clock, fake_transport, robots, reader, sleeps) -> CollectContext:
    return CollectContext(settings=settings, registries=registries, calendar=calendar, clock=frozen_clock,
                          transport=fake_transport, robots=robots, store=reader,
                          throttle=HostThrottle(frozen_clock, sleep=sleeps.append, state_dir=settings.locks_dir))


def _make_obs(name: str, side: str, value: str, at: str, *, source_id: str = "src_pakgold",
              source_tool: str = "live_gold_rate", source_ts: str | None = "same", **kw) -> Observation:
    """A hand-made observation observed (and fetched) at `at`."""
    return Observation(observation_id=new_id("obs", parse_utc(at)), asset=None, name=name, side=side, value=value,
                       unit=kw.pop("unit", repo_registries().metric(name)["unit"]), source_id=source_id, source_tool=source_tool,
                       source_ts=at if source_ts == "same" else source_ts, observed_at=at, fetched_at=at,
                       available_at=at, **kw)


@pytest.fixture
def make_obs():
    """make_obs(name, side, value, at, **fields) → a hand-made Observation."""
    return _make_obs


@pytest.fixture
def market(writer, frozen_clock):
    """market(at, world=..., fx=..., tt_sell=...) stores world spot and the dollar (and a TT-bar sell) seen at `at`."""
    def put(at: str, *, world: str = "4061.16", fx: str = "280.0000", tt_sell: str | None = None, **kw) -> list:
        frozen_clock.set(at)
        rows = [_make_obs(WORLD, "spot", world, at, source_id="src_livepriceofgold"), _make_obs(FX, "sell", fx, at)]
        return writer.append_observations(rows + ([_make_obs(TT, "sell", tt_sell, at, **kw)] if tt_sell else []))
    return put
