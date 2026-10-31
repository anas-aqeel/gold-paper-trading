"""The shared fixtures (tests/conftest.py): no network but Unix sockets, a clean environment, the recorded HTTP
answers, your tools' samples (exact copies), the frozen clock and test settings."""

from __future__ import annotations

import socket

import pytest


def test_network_is_blocked_but_unix_sockets_work(tmp_path):
    with pytest.raises(RuntimeError, match="network disabled"):
        socket.create_connection(("127.0.0.1", 9), timeout=1)
    path = str(tmp_path / "s.sock")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(1)
    cli = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    cli.connect(path)
    cli.close()
    srv.close()
    import os
    assert not [k for k in os.environ if k.startswith("GOLDPAPER_") or k in ("ANTHROPIC_API_KEY",
                                                                           "CLAUDE_CODE_OAUTH_TOKEN")]


def test_fake_transport(fake_transport):
    url = "https://www.brecorder.com/feeds/latest-news"
    status, headers, body = fake_transport(url, {"User-Agent": "t"}, 10)
    assert status == 200 and body.startswith(b"<?xml") and b"Rs422,136" in body
    status, _, body = fake_transport(url, {"If-None-Match": headers["ETag"]}, 10)
    assert (status, body) == (304, b"")
    status, _, body = fake_transport("https://api.gdeltproject.org/api/v2/doc/doc?query=gold&format=json", {}, 10)
    assert status == 200 and b"articles" in body
    with pytest.raises(OSError, match="tests never use the network"):
        fake_transport("https://example.org/", {}, 10)
    fake_transport.add(url, status=503, body=b"down")
    assert fake_transport(url, {}, 10)[0] == 503
    assert len(fake_transport.requests) == 5


def test_samples_are_your_tool_outputs(repo_root, fixtures_dir, sample_live_gold_rate, sample_sarafa_card):
    assert (fixtures_dir / "prices/live_gold_rate-v3-2026-10-27.json").read_bytes() == \
        (repo_root / "src/prices/sample-output-v3-2026-10-27.json").read_bytes()
    assert sample_live_gold_rate["local"]["tt_bar"]["sell"] == "422156.0000"
    assert sample_live_gold_rate["local"]["tt_bar"]["buy"] == "420956.0000"
    assert sample_sarafa_card["status"] == "success"


def test_frozen_clock_settings_and_mapped_fixtures(frozen_clock, settings, tmp_data_dir, fixtures_dir):
    import json
    for r in json.loads((fixtures_dir / "http_map.json").read_text())["routes"]:
        assert (fixtures_dir / r["file"]).is_file(), r["file"]
    from goldpaper.config import EXAMPLE_MODEL_ID
    from goldpaper.timeutil import fmt_pkt
    assert fmt_pkt(frozen_clock.now()) == "27 Oct 2026, 18:00 PKT"
    assert settings.model == EXAMPLE_MODEL_ID and settings.mode == "test"
    assert settings.db_path.is_relative_to(tmp_data_dir) and settings.outbox_dir.is_dir()
