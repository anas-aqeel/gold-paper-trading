"""Shared fixtures for every builder's tests. Owner: scaffolder (builders add their own conftest.py in their folder).

Rules enforced here for every test:
- no network: any socket connect other than a Unix socket raises (``_no_network``, autouse);
- no credentials or model names leak in from the developer's shell: GOLDPAPER_*, CLAUDE_CODE_OAUTH_TOKEN and the
  forbidden agent variables are removed from the environment (``_clean_env``, autouse);
- time is frozen: use ``frozen_clock`` (or ``FrozenClock``), never datetime.now().
"""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path
from typing import Any, Mapping

import pytest

from goldpaper.config import EXAMPLE_MODEL_ID, FORBIDDEN_AGENT_ENV, Settings, is_forbidden_agent_env, load_settings
from goldpaper.contracts import Registries
from goldpaper.timeutil import FrozenClock, MarketCalendar
from goldpaper.types import Cutoff, RunState

from kfixtures import kclock, kstate, kstore  # noqa: F401  (pytest fixtures for tests/knowledge and tests/records)

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = REPO_ROOT / "tests" / "fixtures"
CONTRACT_TESTS = REPO_ROOT / "tests" / "contract"

RUN_AT = "2026-10-27T13:00:00Z"
"""18:00 PKT on Tuesday 27 Oct 2026, the day of the sample outputs: the default frozen time (the daily run time)."""
SAMPLE_READ_AT = "2026-10-27T17:50:28Z"
"""When your live_gold_rate sample was read (its retrieved_at)."""
TEST_RUN_ID = "run_01M5Z80K90E4M2JBPP4EF0ZKYE"
"""A fixed run id (from contracts/examples) for tests that need a stable one."""


# ------------------------------------------------------------------ guards (autouse)

@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def guard(sock: socket.socket, address: Any, real: Any) -> Any:
        if sock.family == getattr(socket, "AF_UNIX", None):
            return real(sock, address)
        raise RuntimeError(f"network disabled in tests (tried {address!r}); use the fake_transport fixture")

    monkeypatch.setattr(socket.socket, "connect", lambda s, a: guard(s, a, real_connect))
    monkeypatch.setattr(socket.socket, "connect_ex", lambda s, a: guard(s, a, real_connect_ex))


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    for k in list(os.environ):
        if k.startswith("GOLDPAPER_") or k in FORBIDDEN_AGENT_ENV or is_forbidden_agent_env(k) or k in ("CLAUDE_CODE_OAUTH_TOKEN",
                                                                            "CREDENTIALS_DIRECTORY"):
            monkeypatch.delenv(k, raising=False)


# ------------------------------------------------------------------ paths, settings, registries, clock

@pytest.fixture
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture
def fixtures_dir() -> Path:
    return FIXTURES


@pytest.fixture
def tmp_data_dir(tmp_path: Path) -> Path:
    d = tmp_path / "var"
    d.mkdir()
    return d


@pytest.fixture
def db_path(tmp_data_dir: Path) -> Path:
    """A path for a temporary SQLite store (not created)."""
    return tmp_data_dir / "store" / "test.sqlite3"


@pytest.fixture
def settings(tmp_data_dir: Path, db_path: Path) -> Settings:
    """Settings with every data path under a temp dir, mode 'test', the placeholder model id and the outbox notifier.
    The repo paths (contracts, registries, your tools, agent_home) point into the real repo, read-only."""
    s = load_settings({"GOLDPAPER_DATA_DIR": str(tmp_data_dir), "GOLDPAPER_DB": str(db_path),
                       "GOLDPAPER_MODE": "test", "GOLDPAPER_MODEL": EXAMPLE_MODEL_ID,
                       "GOLDPAPER_CONFIG": str(tmp_data_dir / "no-admin-config.toml")}, repo_root=REPO_ROOT)
    s.ensure_dirs()
    return s


@pytest.fixture(scope="session")
def registries() -> Registries:
    return Registries(REPO_ROOT / "contracts" / "registry")


@pytest.fixture(scope="session")
def calendar(registries: Registries) -> MarketCalendar:
    return MarketCalendar.from_registry(registries.root)


@pytest.fixture
def frozen_clock() -> FrozenClock:
    """FrozenClock at RUN_AT (18:00 PKT, 27 Oct 2026). Move it with .set(...) or .advance(minutes=...)."""
    return FrozenClock(RUN_AT)


@pytest.fixture
def cutoff() -> Cutoff:
    """A live cutoff at RUN_AT for TEST_RUN_ID (root = itself)."""
    return Cutoff(run_id=TEST_RUN_ID, root_run_id=TEST_RUN_ID, mode="live", as_of=RUN_AT)


@pytest.fixture
def run_state(cutoff: Cutoff) -> RunState:
    return RunState(cutoff=cutoff)


@pytest.fixture(scope="session")
def reference():
    """tests/contract/reference.py, the reference implementations production code is tested against."""
    if str(CONTRACT_TESTS) not in sys.path:
        sys.path.insert(0, str(CONTRACT_TESTS))
    import reference as ref  # noqa: PLC0415
    return ref


# ------------------------------------------------------------------ recorded inputs

def load_fixture_json(rel: str) -> Any:
    return json.loads((FIXTURES / rel).read_text(encoding="utf-8"))


@pytest.fixture
def sample_live_gold_rate() -> dict:
    """Your live_gold_rate v3 output of 27 Oct 2026 (TT-bar sell 422,156 / buy 420,956; world spot 4,061.16)."""
    return load_fixture_json("prices/live_gold_rate-v3-2026-10-27.json")


@pytest.fixture
def sample_sarafa_card() -> dict:
    """Your sarafa.pk card (association_rate v2) output of 27 Oct 2026 (Rs 418,800)."""
    return load_fixture_json("prices/association_rate-v2-2026-10-27.json")


class FixtureTransport:
    """A goldpaper.data.http.Transport that serves tests/fixtures/http_map.json. Records every request in .requests.
    add() overrides or adds a route: add(url, status=503, body=b'') or add(url, file='news/gdelt-empty.json') or
    add(url, error='timed out') (raises OSError)."""

    def __init__(self, routes: list[Mapping[str, Any]], root: Path):
        self.root = root
        self.routes: list[dict] = [dict(r) for r in routes]
        self.requests: list[tuple[str, dict]] = []

    def add(self, url: str, *, status: int = 200, headers: Mapping[str, str] | None = None, body: bytes | None = None,
            file: str | None = None, match: str = "exact", error: str | None = None) -> None:
        self.routes.insert(0, {"url": url, "status": status, "headers": dict(headers or {}), "body": body,
                               "file": file, "match": match, "error": error})

    def _route(self, url: str) -> dict | None:
        for r in self.routes:
            if url == r["url"] or (r.get("match") == "prefix" and url.startswith(r["url"])):
                return r
        return None

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, Mapping[str, str], bytes]:
        self.requests.append((url, dict(headers)))
        r = self._route(url)
        if r is None:
            raise OSError(f"no fixture for {url}: tests never use the network (add it to tests/fixtures/http_map.json)")
        if r.get("error"):
            raise OSError(r["error"])
        resp_headers = dict(r.get("headers") or {})
        etag = resp_headers.get("ETag")
        sent = {k.lower(): v for k, v in headers.items()}
        if etag and sent.get("if-none-match") == etag:
            return 304, resp_headers, b""
        body = r.get("body")
        if body is None and r.get("file"):
            body = (self.root / r["file"]).read_bytes()
        return int(r.get("status", 200)), resp_headers, body or b""


@pytest.fixture
def fake_transport() -> FixtureTransport:
    doc = load_fixture_json("http_map.json")
    return FixtureTransport(doc["routes"], FIXTURES)
