"""The CLI against the data builder's real store: a SQLite file, the in-process LocalWriter in place of the socket
client, and SqliteStoreReader. Checks the ops wiring (state rows, alerts, the chain check, the token entry, resuming a
source) end to end. Frozen clock, temp folder, no network."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from goldpaper import cli
from goldpaper.ops import health


@pytest.fixture
def real(settings, monkeypatch, frozen_clock, registries, calendar):
    try:
        from goldpaper.data.db import SqliteStoreReader, connect_rw
        from goldpaper.data.writer import LocalWriter
        conn = connect_rw(settings.db_path)
    except NotImplementedError:
        pytest.skip("the data builder's store is not built yet")
    writer = LocalWriter(conn, clock=frozen_clock, registries=registries, rules=settings.rules, calendar=calendar,
                         articles_dir=settings.articles_dir, live_store=False)
    store = SqliteStoreReader(conn)
    monkeypatch.setenv("GOLDPAPER_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("GOLDPAPER_DB", str(settings.db_path))
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(settings.data_dir / "no-admin-config.toml"))
    monkeypatch.setattr(cli, "_clock", lambda: frozen_clock)
    monkeypatch.setattr(cli, "_store", lambda s: store)
    monkeypatch.setattr(cli, "_writer", lambda s: writer)
    monkeypatch.setattr(health, "_disk_usage", lambda p: SimpleNamespace(total=100, used=50, free=50))
    yield SimpleNamespace(store=store, writer=writer, settings=settings, clock=frozen_clock)
    conn.close()


def test_token_chain_health_and_resume_on_the_real_store(real, capsys):
    assert cli.main(["token", "expires-on", "2026-11-20"]) == 0           # 24 days: the 30-day band
    assert real.store.state("token", "claude")["expires_on"] == "2026-11-20"
    assert cli.main(["verify-chain"]) == 0                                   # an empty chain is a good chain
    assert real.store.state("chain", "verify")["ok"] is True
    capsys.readouterr()
    real.writer.append_state("source", "src_app", {"paused": True, "reason": "403 Forbidden",
                                                   "since": "2026-10-27T12:00:00Z"})
    real.writer.append_state("alert", "source_paused:src_app", {"open": True, "opened_at": "2026-10-27T12:00:00Z",
                                                                "origin": "data.robots", "text": "APP is paused."})
    assert cli.main(["health"]) == 0
    checks = {c["name"]: c for c in json.loads(capsys.readouterr().out)}
    assert checks["chain_verified"]["ok"] and not checks["token_expiry_days"]["ok"]
    alerts = real.store.states("alert")
    assert alerts["health:token_expiry_days"]["open"] is True
    assert alerts["relay:source_paused:src_app"]["open"] is True
    queued = sorted((real.settings.outbox_dir / "queue").glob("*.txt"))
    texts = [p.read_text() for p in queued]
    assert any("expires in 24 days" in t for t in texts) and any(t.startswith("Alert: APP is paused.") for t in texts)
    assert cli.main(["health"]) == 0                                         # nothing new the second time
    assert len(list((real.settings.outbox_dir / "queue").glob("*.txt"))) == len(queued)
    assert cli.main(["source", "resume", "src_app"]) == 0
    assert real.store.state("source", "src_app")["paused"] is False
    assert cli.main(["health"]) == 0
    assert real.store.state("alert", "relay:source_paused:src_app")["open"] is False
    assert any(p.read_text().startswith("Cleared: src_app is resumed")
               for p in (real.settings.outbox_dir / "queue").glob("*.txt"))
