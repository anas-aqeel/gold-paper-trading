"""Fakes for builder 'ops' tests: a StoreReader/StoreWriter pair holding just what health and alerts read and write.
They follow goldpaper.data.db.StoreReader and goldpaper.data.writer.StoreWriter (the protocols), so these tests do
not depend on the data builder's SQLite implementation."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any, Mapping

import pytest

from goldpaper.types import FetchLog, Observation, Run, StoredRecord


class FakeStore:
    def __init__(self) -> None:
        self.obs: dict[tuple[str, str], Observation] = {}
        self.fetches: dict[str, FetchLog] = {}
        self.state_rows: dict[tuple[str, str], dict] = {}
        self.calls: list[tuple] = []
        self.record_rows: dict[str, list[StoredRecord]] = {}
        self.fetch_rows: list[FetchLog] = []
        self.run_rows: list[Run] = []

    def latest_observation(self, name: str, side: str, *, stored_by: str | None = None,
                           observed_by: str | None = None, mode: str = "live") -> Observation | None:
        self.calls.append(("latest_observation", name, side, stored_by, mode))
        return self.obs.get((name, side))

    def last_good_fetch(self, feed_id: str) -> FetchLog | None:
        return self.fetches.get(feed_id)

    def records(self, record_type: str, *, stored_by: str | None = None, root_run_id: str | None = None,
                where: Mapping[str, Any] | None = None) -> list[StoredRecord]:
        return [r for r in self.record_rows.get(record_type, []) if stored_by is None or r.stored_at <= stored_by]

    def fetch_logs(self, *, feed_id: str | None = None, since: str | None = None,
                   until: str | None = None) -> list[FetchLog]:
        return [f for f in self.fetch_rows if (since is None or f.started_at >= since)
                and (until is None or f.started_at <= until) and (feed_id is None or f.feed_id == feed_id)]

    def runs(self, *, kind: str | None = None, since: str | None = None) -> list[Run]:
        return [r for r in self.run_rows if since is None or r.scheduled_for >= since]

    def state(self, kind: str, key: str) -> Mapping[str, Any] | None:
        return self.state_rows.get((kind, key))

    def states(self, kind: str) -> dict[str, Mapping[str, Any]]:
        return {k: v for (kd, k), v in self.state_rows.items() if kd == kind}

    # helpers for tests
    def put_obs(self, name: str, side: str, observed_at: str, value: str = "1.0000", status: str = "unverified"):
        self.obs[(name, side)] = Observation(
            observation_id="obs_01M5Z7ZZZZ0000000000000001", asset=None, name=name, side=side, value=value,
            unit="x", source_id="src_test", source_tool="test", source_ts=observed_at, observed_at=observed_at,
            fetched_at=observed_at, available_at=observed_at, stored_at=observed_at, status=status)

    def put_record(self, record_type: str, body: Mapping[str, Any], stored_at: str):
        rows = self.record_rows.setdefault(record_type, [])
        rows.append(StoredRecord(seq=len(rows) + 1, record_type=record_type, record_id=f"x_{len(rows)}",
                                 body=dict(body), stored_at=stored_at, content_hash="sha256:0", prev_hash=None,
                                 hash="sha256:0", run=None, as_of=body.get("as_of")))

    def put_fetch(self, feed_id: str, finished_at: str):
        self.fetches[feed_id] = FetchLog(fetch_id="fch_01M5Z7ZZZZ0000000000000001", feed_id=feed_id,
                                         source_id="src_test", collector="test", url=None, started_at=finished_at,
                                         finished_at=finished_at, outcome="ok")


class FakeWriter:
    def __init__(self, store: FakeStore, clock) -> None:
        self.store, self.clock, self.states = store, clock, []

    def append_state(self, kind: str, key: str, data: Mapping[str, Any]) -> str:
        self.store.state_rows[(kind, key)] = dict(data)
        self.states.append((kind, key, dict(data)))
        return self.clock.now().strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def store() -> FakeStore:
    return FakeStore()


@pytest.fixture
def writer(store, frozen_clock) -> FakeWriter:
    return FakeWriter(store, frozen_clock)


@pytest.fixture
def writer_socket(settings):
    """A listening Unix socket at settings.writer_socket (the writer service stand-in)."""
    path = Path(settings.writer_socket)
    path.parent.mkdir(parents=True, exist_ok=True)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(str(path))
    s.listen(4)
    yield s
    s.close()
    path.unlink(missing_ok=True)
