from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from goldpaper import cli
from goldpaper.ops import health
from goldpaper.cli import JobBusy, job_lock
from goldpaper.output.notifier import NotConfigured, Outbox, OutboxNotifier
from goldpaper.records.chain import ChainVerdict
from goldpaper.types import CollectResult, FetchLog, Run

from kfixtures import full_run

AGE, AGE_KEYGEN = shutil.which("age"), shutil.which("age-keygen")


@pytest.fixture
def env(cli_env, settings, monkeypatch, frozen_clock, kstore):
    """cli_env plus the test store."""
    monkeypatch.setenv("GOLDPAPER_DB", str(settings.db_path))
    monkeypatch.setattr(cli, "_store", lambda s: kstore.reader)
    monkeypatch.setattr(cli, "_writer", lambda s: kstore.writer)
    monkeypatch.setattr(health, "_disk_usage", lambda p: SimpleNamespace(total=100, used=50, free=50))
    kstore.at(frozen_clock.now())
    return SimpleNamespace(settings=settings, store=kstore.reader, writer=kstore.writer, clock=frozen_clock, k=kstore)


def _queued(settings) -> list[str]:
    return [p.read_text() for p in sorted((settings.outbox_dir / "queue").glob("*.txt"))]


def test_exit_codes_and_a_busy_job(env, monkeypatch, capsys):
    monkeypatch.setitem(cli.COMMANDS, "resolve", lambda a, s: (_ for _ in ()).throw(NotConfigured("y")))
    assert cli.main(["resolve"]) == 2 and "Not configured: y" in capsys.readouterr().err
    monkeypatch.setitem(cli.COMMANDS, "resolve", lambda a, s: 1 / 0)
    assert cli.main(["resolve"]) == 1 and "Failed: ZeroDivisionError" in capsys.readouterr().err
    monkeypatch.setitem(cli.COMMANDS, "resolve", cli.cmd_resolve)
    with job_lock("resolve", env.settings.locks_dir):
        assert cli.main(["resolve"]) == 3
    assert "already running, so this start was skipped" in capsys.readouterr().err


@pytest.fixture
def collected(env, monkeypatch):
    ran = []

    def fake_run(collector, ctx, writer):
        ran.append(collector.feed_id if type(collector).__name__ == "FeedCollector" else collector.name)
        if ran[-1] == "feed_app_business" and ctx == "boom":
            raise RuntimeError("parser crashed")
        return CollectResult(fetch_logs=(FetchLog(fetch_id="fch_1", feed_id="f", source_id="s", collector="c",
                                                  url=None, started_at="x", finished_at="x", outcome="ok"),))
    monkeypatch.setattr("goldpaper.data.collectors.base.run_collector", fake_run)
    monkeypatch.setattr(cli, "_collect_context", lambda *a: "ctx")
    return ran


@pytest.mark.parametrize("what,expected", [
    ("live-gold-rate", ["live_gold_rate"]), ("sarafa", ["association_rate"]), ("gold-api", ["gold_api"]),
    ("association", ["association_reader"]),
    # a source runs each of its active news feeds in turn, then the rate reader if one carries the rate (flow 5)
    ("src_brecorder", ["feed_brecorder_latest", "feed_brecorder_markets", "association_reader"]),
    ("src_app", ["feed_app_business", "feed_app_gold_prices", "feed_app_wp_tola", "association_reader"]),
    ("src_fed", ["feed_fed_monetary"]),
    ("src_gdelt", ["feed_gdelt_gold", "feed_gdelt_fed", "feed_gdelt_dollar", "feed_gdelt_central_banks",
                   "feed_gdelt_conflict", "feed_gdelt_pakistan_economy"]),
])
def test_collect_wiring(collected, what, expected, settings, capsys):
    assert cli.main(["collect", what]) == 0 and collected == expected
    assert (settings.locks_dir / f"collect-{what}.lock").is_file(), "each target has its own lock"
    assert "fetches (ok 1)" in capsys.readouterr().err


def test_collect_refusals_and_a_crash(collected, monkeypatch, capsys):
    assert cli.main(["collect", "feed_nope"]) == 2 and "Unknown source or tool" in capsys.readouterr().err
    assert cli.main(["collect", "src_ary"]) == 3 and "not active" in capsys.readouterr().err   # a retired source
    assert collected == []
    monkeypatch.setattr(cli, "_collect_context", lambda *a: "boom")
    assert cli.main(["collect", "src_app"]) == 1 and collected[-1] == "association_reader" and len(collected) == 4
    assert "feed_app_business: crashed (RuntimeError: parser crashed); the next one still runs." in \
        capsys.readouterr().err


def test_one_association_reader_at_a_time(collected, settings, capsys):
    with job_lock("association-reader", settings.locks_dir):                # the other news job is reading
        assert cli.main(["collect", "src_brecorder"]) == 0
    assert collected == ["feed_brecorder_latest", "feed_brecorder_markets"]
    assert "association_reader: another job is reading association rates" in capsys.readouterr().err


class FakeRunner:
    made: dict = {}

    def __init__(self, **kw):
        FakeRunner.made = kw

    def run(self, *, kind):
        status = os.environ["FAKE_RUN_STATUS"]
        return Run(run_id="run_1", root_run_id="run_1", mode="live", kind=kind, scheduled_for="2026-10-27T13:00:00Z",
                   status=status, reason=None if status == "decided" else "because")


@pytest.mark.parametrize("status,code", [("decided", 0), ("no_decision_data", 0), ("no_decision_agent", 0),
                                         ("skipped_holiday", 3), ("no_decision_budget", 3), ("missed", 3),
                                         ("aborted", 1), ("failed", 1)])
def test_run_wiring_and_exit_codes(env, monkeypatch, capsys, status, code):
    from goldpaper.agent import runner
    monkeypatch.setattr(runner, "DailyRunner", FakeRunner)
    monkeypatch.setenv("FAKE_RUN_STATUS", status)
    assert cli.main(["run", "daily"]) == code
    assert json.loads(capsys.readouterr().out)["status"] == status
    kw = FakeRunner.made
    assert isinstance(kw["backend"], runner.SdkBackend) and isinstance(kw["notifier"], OutboxNotifier)
    assert kw["store"] is env.store and kw["writer"] is env.writer and kw["clock"] is env.clock


def test_resolve_scoreboard_and_weekly_on_a_stored_call(env, settings, capsys):
    """A real call (kfixtures.full_run), resolved through the CLI, scored and summed up on Sunday."""
    full_run(env.k, settings)
    env.k.obs("gold.pk.rwp.tt_bar.tola_24k", "sell", "422300", "2026-10-27T13:15:00Z")
    env.k.obs("gold.pk.rwp.tt_bar.tola_24k", "buy", "431200", "2026-10-29T08:00:00Z")   # past the 430,000 target
    env.clock.set("2026-10-29T09:00:00Z")
    env.k.at("2026-10-29T09:00:00Z")
    assert cli.main(["resolve"]) == 0
    assert json.loads(capsys.readouterr().out)["outcomes"][0]["result"] == "came_true"
    assert cli.main(["scoreboard"]) == 0 and "BUY came true 1 of 1" in capsys.readouterr().out
    assert cli.main(["scoreboard", "--json"]) == 0 and json.loads(capsys.readouterr().out)["calls_resolved"] == 1
    env.k.fetches("2026-10-29T21:00:00Z", failed=("feed_brecorder_latest",))
    env.k.fetches("2026-10-25T18:59:59Z", failed=("feed_fed_monetary",))    # the week starts Monday 00:00 PKT
    env.k.fetches("2026-10-25T19:00:00Z", failed=("feed_app_business",))
    env.clock.set("2026-11-01T14:00:00Z")                              # Sunday 19:00 PKT
    assert cli.main(["weekly"]) == 0 and cli.main(["weekly"]) == 0     # a second start is not sent twice
    [text] = _queued(settings)
    assert text.startswith("Weekly summary, 26 Oct to 31 Oct 2026") and "Calls this week: 1 (1 BUY, 0 AVOID)" in text
    assert "BUY, target Rs 430,000, stop Rs 415,000; came true" in text and "BUY came true 1 of 1" in text
    assert "- feed_brecorder_latest: 1 failed fetches (http_error 1)" in text
    assert "- feed_app_business: 1 failed fetches" in text and "feed_fed_monetary" not in text


def test_notify_list_retry_and_unit_failed(env, capsys):
    assert cli.main(["notify", "unit-failed", "goldpaper-backup.service"]) == 0
    assert cli.main(["notify", "unit-failed", "goldpaper-backup.service"]) == 0   # once a day
    assert cli.main(["notify", "unit-failed", "bad;rm -rf /"]) == 2
    [text] = _queued(env.settings)
    assert text.startswith("Alert: The job goldpaper-backup.service failed. Its log: journalctl -u ")
    capsys.readouterr()
    assert cli.main(["notify", "list"]) == 0
    out = capsys.readouterr()
    assert "Alert: The job goldpaper-backup.service failed" in out.out and "1 message(s) waiting" in out.err
    assert cli.main(["notify", "retry"]) == 0 and "No sender is configured yet" in capsys.readouterr().err
    assert len(_queued(env.settings)) == 1                             # the outbox is the destination


def test_health_alerts_relays_and_pings(env, monkeypatch, capsys):
    pings = []
    monkeypatch.setattr(cli, "_transport", lambda: lambda url, h, t: pings.append(url) or (200, {}, b""))
    monkeypatch.setenv("GOLDPAPER_HEALTHCHECKS_URL", "https://ping.example.org/cli-test")
    assert cli.main(["token", "expires-on", "2026-11-20"]) == 0        # 24 days: the 30-day band
    env.writer.append_state("source", "src_app", {"paused": True, "reason": "403", "since": "2026-10-27T12:00:00Z"})
    env.writer.append_state("alert", "source_paused:src_app", {"open": True, "opened_at": "2026-10-27T12:00:00Z",
                                                               "text": "APP is paused."})
    capsys.readouterr()
    assert cli.main(["health"]) == 0
    out = capsys.readouterr()
    checks = {c["name"]: c for c in json.loads(out.out)}
    assert not checks["tt_bar_age"]["ok"] and "FAIL tt_bar_age" in out.err and pings == [
        "https://ping.example.org/cli-test"]                           # a failing check alerts by email, not /fail
    texts = _queued(env.settings)
    assert any("expires in 24 days" in t for t in texts) and any(t.startswith("Alert: APP is paused.") for t in texts)
    assert cli.main(["health"]) == 0 and len(_queued(env.settings)) == len(texts)   # nothing new: no repeats
    assert cli.main(["source", "resume", "src_app"]) == 0 and env.store.state("source", "src_app")["paused"] is False
    assert cli.main(["health"]) == 0
    assert any(t.startswith("Cleared: src_app is resumed") for t in _queued(env.settings))
    assert cli.main(["source", "resume", "src_app"]) == 0 and "is not paused" in capsys.readouterr().err
    assert cli.main(["source", "resume", "src_nope"]) == 2
    assert cli.main(["health", "--no-alerts"]) == 0 and len(pings) == 3
    Outbox(env.settings.outbox_dir).hold_not_started("gmail", "Login refused.", "2026-10-27T12:00:00Z")
    assert cli.main(["health"]) == 0 and pings[-1] == "https://ping.example.org/cli-test/fail"   # email is broken


@pytest.mark.parametrize("ok,code", [(True, 0), (False, 1)])
def test_verify_chain_records_its_state(env, monkeypatch, capsys, ok, code):
    if ok:
        assert cli.main(["verify-chain"]) == 0 and env.store.state("chain", "verify")["ok"] is True   # an empty chain
    v = ChainVerdict(ok=ok, checked=12, head_hash="sha256:ab", first_bad_seq=None if ok else 7,
                     message="" if ok else "record 7 does not match its hash")
    monkeypatch.setattr("goldpaper.records.chain.verify_chain", lambda store: v)
    assert cli.main(["verify-chain"]) == code
    st = env.store.state("chain", "verify")
    assert st["ok"] is ok and st["checked"] == 12 and st["checked_at"] == "2026-10-27T13:00:00Z"


def test_token_budget_and_articles(env, capsys):
    assert cli.main(["token", "expires-on", "2027-10-30"]) == 0
    assert cli.main(["token", "expires-on", "2026-10-27"]) == 2 and cli.main(["token", "expires-on", "30/10/2027"]) == 2
    assert env.store.state("token", "claude")["expires_on"] == "2027-10-30"
    assert cli.main(["budget", "clear-stop"]) == 0 and "not stopped" in capsys.readouterr().err
    env.writer.append_state("budget", "stop_all", {"active": True, "reason": "Claude reported a login error.",
                                                   "error_class": "auth", "since": "2026-10-27T13:05:00Z"})
    assert cli.main(["budget", "show"]) == 0 and json.loads(capsys.readouterr().out)["stop_all"]["active"] is True
    assert cli.main(["budget", "clear-stop", "--note", "new token entered"]) == 0
    assert env.store.state("budget", "stop_all")["active"] is False
    d = env.settings.articles_dir / "ab"
    d.mkdir(parents=True)
    (d / "old.txt").write_text("x")
    (d / "new.txt").write_text("y")
    t = env.clock.now().timestamp() - 91 * 86400
    os.utime(d / "old.txt", (t, t))
    assert cli.main(["prune-articles"]) == 0 and not (d / "old.txt").exists() and (d / "new.txt").exists()
    with job_lock("prune-articles", env.settings.locks_dir):
        assert cli.main(["prune-articles"]) == 0                       # another collector prunes: not a failure


def test_writer_serve_wiring(env, monkeypatch):
    made = {}

    class Server:
        def __init__(self, path, writer, roles=None):
            made.update(path=path, writer=writer, roles=roles)

        def serve_forever(self):
            made["served"] = True
    monkeypatch.setattr("goldpaper.data.writer.WriterServer", Server)
    monkeypatch.setattr("goldpaper.data.writer.LocalWriter", lambda conn, **kw: ("local", kw["live_store"]))
    monkeypatch.setattr("goldpaper.data.db.connect_rw", lambda path: "conn")
    monkeypatch.setattr(cli, "WRITER_USER_ROLES", {"no-such-user-here": "agent"})
    assert cli.main(["writer", "serve"]) == 0 and made["served"] and made["writer"] == ("local", True)
    assert {u: r.name for u, r in made["roles"].items()} == {os.getuid(): "admin"}   # a missing user gets no role


def test_init_db(env, capsys):
    assert cli.main(["init-db"]) == 0 and json.loads(capsys.readouterr().out)["db"] == str(env.settings.db_path)


@pytest.mark.skipif(not (AGE and AGE_KEYGEN), reason="age is not installed")
def test_backup_and_restore_test_commands(env, monkeypatch, capsys, tmp_path):
    from goldpaper.ops import backup
    env.settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    sqlite3.connect(env.settings.db_path).executescript("CREATE TABLE observation (observed_at TEXT);"
                                                        "INSERT INTO observation VALUES ('2026-10-27T12:50:28Z');")
    assert cli.main(["backup"]) == 1 and "never written unencrypted" in capsys.readouterr().err
    key = tmp_path / "id.key"
    subprocess.run([AGE_KEYGEN, "-o", str(key)], check=True, capture_output=True)
    monkeypatch.setenv("GOLDPAPER_BACKUP_RECIPIENT", subprocess.run([AGE_KEYGEN, "-y", str(key)], check=True,
                                                                     capture_output=True, text=True).stdout.strip())
    assert cli.main(["backup"]) == 0
    made = json.loads(capsys.readouterr().out)["backup"]
    monkeypatch.setattr(backup, "_verify_chain", lambda conn: (True, None, "0 records checked"))
    assert cli.main(["restore-test", made, "--identity", str(key)]) == 0
    assert json.loads(capsys.readouterr().out)["newest_price_at"] == "2026-10-27T12:50:28Z"
    assert cli.main(["restore-test", made, "--identity", str(key), "--work-dir", str(tmp_path / "w")]) == 0
    assert (tmp_path / "w").is_dir(), "a given work folder is kept (deploy/restore-test.sh deletes it)"
    assert cli.main(["restore-test", made, "--identity", str(tmp_path / "missing.key")]) == 1


def test_second_start_is_refused_and_the_lock_is_released_even_after_a_crash(tmp_path):
    d = tmp_path / "new" / "locks"                         # the folder is created
    with job_lock("run", d):
        with pytest.raises(JobBusy, match="'run' is already running"):
            with job_lock("run", d):
                pass
        with job_lock("backup", d):                        # another job is independent
            pass
    with pytest.raises(RuntimeError):
        with job_lock("run", d):
            raise RuntimeError("job crashed")
    with job_lock("run", d):                               # released on exit
        pass


def test_lock_held_by_another_process(settings, tmp_path):
    script = ("import fcntl, os, sys, time\n"
              f"fd = os.open({str(settings.locks_dir / 'collect-gold-api.lock')!r}, os.O_RDWR | os.O_CREAT)\n"
              "fcntl.flock(fd, fcntl.LOCK_EX)\nprint('locked', flush=True)\ntime.sleep(30)\n")
    p = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "locked"
        with pytest.raises(JobBusy):
            with job_lock("collect-gold-api", settings.locks_dir):
                pass
    finally:
        p.kill()
        p.wait()
    with job_lock("collect-gold-api", settings.locks_dir):
        pass


@pytest.mark.parametrize("bad", ["", "../etc/passwd", "Daily", "a/b", "x" * 81, ".hidden"])
def test_job_names_are_checked(settings, bad):
    with pytest.raises(ValueError):
        with job_lock(bad, settings.locks_dir):
            pass


def test_lock_file_of_another_user_is_opened_read_only(settings, monkeypatch):
    real_open = os.open
    (settings.locks_dir / "weekly.lock").write_text("123\n")

    def no_write(path, flags, *mode):
        if flags & os.O_RDWR:
            raise PermissionError(13, "Permission denied")
        return real_open(path, flags, *mode)
    monkeypatch.setattr(cli.os, "open", no_write)
    with job_lock("weekly", settings.locks_dir):
        with pytest.raises(JobBusy):
            with job_lock("weekly", settings.locks_dir):
                pass
    assert (settings.locks_dir / "weekly.lock").read_text() == "123\n"
