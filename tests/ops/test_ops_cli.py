"""The command line (goldpaper.cli): every job's wiring, locks and exit codes. Other builders' classes are replaced
with doubles at the CLI's factory functions, so these tests check the wiring, not their internals. Frozen clock, temp
data folder, no network."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from goldpaper import cli
from goldpaper.ops.locks import job_lock
from goldpaper.output.notifier import Outbox, OutboxNotifier
from goldpaper.records.chain import ChainVerdict
from goldpaper.types import CollectResult, FetchLog, Run

AGE, AGE_KEYGEN = shutil.which("age"), shutil.which("age-keygen")


@pytest.fixture
def env(settings, monkeypatch, frozen_clock, store, writer):
    """main() loads Settings from the environment: point it at the test folders and swap the factories."""
    monkeypatch.setenv("GOLDPAPER_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("GOLDPAPER_DB", str(settings.db_path))
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(settings.data_dir / "no-admin-config.toml"))
    monkeypatch.setattr(cli, "_clock", lambda: frozen_clock)
    monkeypatch.setattr(cli, "_store", lambda s: store)
    monkeypatch.setattr(cli, "_writer", lambda s: writer)
    return SimpleNamespace(settings=settings, store=store, writer=writer, clock=frozen_clock)


def _queued(settings) -> list[str]:
    q = settings.outbox_dir / "queue"
    return [p.read_text() for p in sorted(q.glob("*.txt"))] if q.is_dir() else []


# ------------------------------------------------------------------ the parser and main()

def test_every_command_has_a_parser_and_handler():
    p = cli.build_parser()
    sub = next(a for a in p._actions if a.dest == "command")
    assert set(sub.choices) == set(cli.COMMANDS)
    assert {"collect", "writer", "init-db", "run", "resolve", "scoreboard", "weekly", "notify", "health", "heartbeat",
            "backup", "restore-test", "verify-chain", "registries", "version"} <= set(cli.COMMANDS)
    for argv in (["collect", "gold-api"], ["collect", "feed", "feed_fed_monetary"], ["collect", "source", "src_app"],
                 ["writer", "serve"], ["init-db", "--replay"], ["run", "daily"], ["run", "retry"], ["resolve"],
                 ["scoreboard", "--json"], ["weekly"], ["notify", "retry"], ["notify", "unit-failed", "x.service"],
                 ["health", "--no-alerts"], ["heartbeat"], ["backup"], ["restore-test", "b.age", "--identity", "k"],
                 ["verify-chain"], ["prune-articles"], ["token", "expires-on", "2027-10-31"],
                 ["source", "resume", "src_app"], ["budget", "show"], ["budget", "clear-stop", "--note", "x"],
                 ["registries"], ["version"], ["notify-test"], ["notify-test", "--wait", "5"]):
        assert p.parse_args(argv).command == argv[0]
    with pytest.raises(SystemExit):                    # one test command only: notify-test (not `notify test`)
        p.parse_args(["notify", "test"])


def test_main_exit_codes(env, monkeypatch, capsys):
    def not_built(a, s):
        raise NotImplementedError("builder 'x': y")

    def crash(a, s):
        raise ValueError("bad thing")
    monkeypatch.setitem(cli.COMMANDS, "resolve", not_built)
    assert cli.main(["resolve"]) == 2
    assert "Not built yet: builder 'x': y" in capsys.readouterr().err
    monkeypatch.setitem(cli.COMMANDS, "resolve", crash)
    assert cli.main(["resolve"]) == 1
    assert "Failed: ValueError: bad thing" in capsys.readouterr().err


def test_version_and_registries_print_json(env, capsys):
    assert cli.main(["version"]) == 0
    assert json.loads(capsys.readouterr().out)["goldpaper"]
    assert cli.main(["registries"]) == 0
    assert "feeds" in json.loads(capsys.readouterr().out)["versions"]


def test_a_busy_job_is_skipped(env, capsys, monkeypatch):
    monkeypatch.setattr("goldpaper.decision.checks_engine.ChecksEngine", lambda **k: pytest.fail("must not run"))
    with job_lock("resolve", env.settings.locks_dir):
        assert cli.main(["resolve"]) == 3
    assert "already running, so this start was skipped" in capsys.readouterr().err


# ------------------------------------------------------------------ collect

@pytest.fixture
def collected(env, monkeypatch):
    ran = []

    def fake_run(collector, ctx, writer):
        ran.append(collector.feed_id if type(collector).__name__ == "FeedCollector" else collector.name)
        if getattr(collector, "feed_id", "") == "feed_app_business" and ctx == "boom-mode":
            raise RuntimeError("parser crashed")
        return CollectResult(fetch_logs=(FetchLog(fetch_id="fch_1", feed_id="f", source_id="s", collector="c",
                                                  url=None, started_at="x", finished_at="x", outcome="ok"),))
    monkeypatch.setattr("goldpaper.data.collectors.base.run_collector", fake_run)
    monkeypatch.setattr(cli, "_collect_context", lambda *a: "ctx")
    return ran


@pytest.mark.parametrize("argv,expected", [
    (["collect", "live-gold-rate"], ["live_gold_rate"]),
    (["collect", "sarafa"], ["association_rate"]),
    (["collect", "gold-api"], ["gold_api"]),
    (["collect", "association"], ["association_reader"]),
    (["collect", "feed", "feed_fed_monetary"], ["feed_fed_monetary"]),
    # a source runs each of its active news feeds in turn, then the rate reader if one carries the rate (flow 5)
    (["collect", "source", "src_brecorder"], ["feed_brecorder_latest", "feed_brecorder_markets", "association_reader"]),
    (["collect", "source", "src_app"], ["feed_app_business", "feed_app_gold_prices", "feed_app_wp_tola",
                                        "association_reader"]),
    (["collect", "source", "src_fed"], ["feed_fed_monetary"]),
    (["collect", "source", "src_gdelt"], ["feed_gdelt_gold", "feed_gdelt_fed", "feed_gdelt_dollar",
                                          "feed_gdelt_central_banks", "feed_gdelt_conflict",
                                          "feed_gdelt_pakistan_economy"]),
])
def test_collect_wiring(collected, argv, expected, capsys):
    assert cli.main(argv) == 0
    assert collected == expected
    assert "fetches (ok 1)" in capsys.readouterr().err


@pytest.mark.parametrize("argv,code,said", [
    (["collect", "feed"], 2, "needs a feed_id"),
    (["collect", "gold-api", "extra"], 2, "takes no extra argument"),
    (["collect", "feed", "feed_nope"], 2, "Unknown feed"),
    (["collect", "source", "src_ary"], 3, "not active"),          # a retired source: nothing fetched
])
def test_collect_refusals(collected, argv, code, said, capsys):
    assert cli.main(argv) == code
    assert said in capsys.readouterr().err and collected == []


def test_collect_one_feed_crash_does_not_stop_the_next(collected, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_collect_context", lambda *a: "boom-mode")
    assert cli.main(["collect", "source", "src_app"]) == 1
    assert collected[-1] == "association_reader" and len(collected) == 4
    assert "feed_app_business: crashed (RuntimeError: parser crashed); the next one still runs." in \
        capsys.readouterr().err


# ------------------------------------------------------------------ the run and the checks engine

class FakeRunner:
    made: dict = {}

    def __init__(self, **kw):
        FakeRunner.made = kw

    def run(self, *, kind):
        status = os.environ.get("FAKE_RUN_STATUS", "decided")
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
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == status and out["kind"] == "daily"
    kw = FakeRunner.made
    assert isinstance(kw["backend"], runner.SdkBackend)               # the real backend is built, never run here
    assert isinstance(kw["notifier"], OutboxNotifier)                   # the runner only queues messages
    assert kw["store"] is env.store and kw["writer"] is env.writer and kw["clock"] is env.clock


def test_resolve_wiring(env, monkeypatch, capsys):
    made = {}

    class Engine:
        def __init__(self, **kw):
            made.update(kw)

        def resolve(self, now):
            made["now"] = now
            return [SimpleNamespace(outcome_id="out_1", target_id="prd_1", component="call", result="came_true")]
    monkeypatch.setattr("goldpaper.decision.checks_engine.ChecksEngine", Engine)
    assert cli.main(["resolve"]) == 0
    assert json.loads(capsys.readouterr().out)["outcomes"][0]["result"] == "came_true"
    assert made["now"] == env.clock.now() and made["store"] is env.store


def test_scoreboard(env, monkeypatch, capsys):
    from goldpaper.learning import scoreboard
    board = scoreboard.Scoreboard(as_of="2026-10-27T13:00:00Z", calls_made=1, calls_resolved=0,
                                  buy=scoreboard.CallLine("BUY", 0, 0, 0, None, None),
                                  avoid=scoreboard.CallLine("AVOID", 0, 0, 0, None, None), too_few_to_judge=True,
                                  lines=("Calls made 1, resolved 0: too few to judge",))
    monkeypatch.setattr(scoreboard, "compute", lambda store, cutoff, rules: board)
    assert cli.main(["scoreboard"]) == 0
    assert capsys.readouterr().out.strip() == "Calls made 1, resolved 0: too few to judge"
    assert cli.main(["scoreboard", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["calls_made"] == 1


# ------------------------------------------------------------------ weekly

def test_weekly_reads_the_store_and_queues_one_summary(env, monkeypatch, capsys):
    from goldpaper.learning import scoreboard
    monkeypatch.setattr(scoreboard, "compute",
                        lambda store, cutoff, rules: SimpleNamespace(lines=("BUY came true 1 of 1",)))
    env.clock.set("2026-11-01T14:00:00Z")                              # Sunday 19:00 PKT
    s = env.store
    s.put_record("prediction", {"prediction_id": "prd_a", "call": "BUY", "as_of": "2026-10-27T13:00:00Z",
                                "exit_rules": {"target": "431000.0000", "stop": "415000.0000"}}, "2026-10-27T13:05:00Z")
    s.put_record("prediction", {"prediction_id": "prd_old", "call": "AVOID", "as_of": "2026-10-20T13:00:00Z",
                                "exit_rules": {"target": "1", "stop": "1"}}, "2026-10-20T13:05:00Z")
    s.put_record("outcome", {"target_id": "prd_a", "component": "call", "result": "came_true"}, "2026-10-30T09:00:00Z")
    s.put_record("lesson_proposal", {"text": "Wait a day after a dollar jump."}, "2026-10-28T13:10:00Z")
    s.put_record("lesson_proposal", {"text": "Last week's idea."}, "2026-10-21T13:10:00Z")
    for outcome in ("network_error", "network_error", "http_error", "ok"):
        s.fetch_rows.append(FetchLog(fetch_id="fch_1", feed_id="feed_brecorder_latest", source_id="src_brecorder",
                                     collector="rss", url=None, started_at="2026-10-29T21:00:00Z",
                                     finished_at="2026-10-29T21:00:05Z", outcome=outcome))
    s.run_rows.append(Run(run_id="run_x", root_run_id="run_x", mode="live", kind="daily",
                          scheduled_for="2026-10-29T13:00:00Z", status="no_decision_data", reason="TT-bar stale"))
    assert cli.main(["weekly"]) == 0
    [text] = _queued(env.settings)
    assert text.startswith("Weekly summary, 26 Oct to 31 Oct 2026")
    assert "Calls this week: 1 (1 BUY, 0 AVOID)" in text and "BUY, target Rs 431,000, stop Rs 415,000; came true" in text
    assert "- feed_brecorder_latest: 3 failed fetches (http_error 1, network_error 2)" in text
    assert "- Thu 29 Oct: run daily ended 'no decision data' (TT-bar stale)" in text
    assert "- Wait a day after a dollar jump." in text and "Last week's idea" not in text
    assert "- BUY came true 1 of 1" in text
    assert cli.main(["weekly"]) == 0                                   # a second start that day is not sent twice
    assert len(_queued(env.settings)) == 1


# ------------------------------------------------------------------ notify

def _queue_one(env) -> None:
    """One message waiting in the outbox, queued as every producer queues (the CLI's test message is notify-test)."""
    from goldpaper.ids import new_id
    from goldpaper.timeutil import to_utc_str
    from goldpaper.types import Notification
    now = env.clock.now()
    msg = Notification(msg_id=new_id("msg", now), kind="test", created_at=to_utc_str(now),
                       text="Test message from goldpaper, 27 Oct 2026, 18:00 PKT. Paper test, not advice.")
    assert OutboxNotifier(env.settings.outbox_dir, env.clock).send(msg).ok


def test_notify_list_and_retry_with_the_outbox(env, capsys):
    _queue_one(env)
    assert cli.main(["notify", "list"]) == 0
    out = capsys.readouterr()
    assert "Test message from goldpaper, 27 Oct 2026, 18:00 PKT. Paper test, not advice." in out.out
    assert "1 message(s) waiting in the outbox." in out.err
    assert cli.main(["notify", "retry"]) == 0
    assert "No sender is configured yet" in capsys.readouterr().err
    assert len(_queued(env.settings)) == 1                             # nothing moved: the outbox is the destination


def test_notify_retry_with_whatsapp_is_not_configured(env, monkeypatch, capsys):
    _queue_one(env)
    monkeypatch.setenv("GOLDPAPER_NOTIFIER", "whatsapp_cloud")
    assert cli.main(["notify", "retry"]) == 2
    assert "WhatsApp sender is not configured yet" in capsys.readouterr().err
    assert len(_queued(env.settings)) == 1                             # the message stays queued


def test_notify_retry_delivers_with_a_sender(env, monkeypatch, capsys):
    from goldpaper.output import notifier as nt
    from goldpaper.types import SendResult

    class Sender:
        name = "fake"

        def send(self, m):
            return SendResult(msg_id=m.msg_id, ok=True, adapter="fake", sent_at="2026-10-27T13:00:00Z")
    _queue_one(env)
    monkeypatch.setattr(nt, "get_notifier", lambda settings, clock: Sender())
    assert cli.main(["notify", "retry"]) == 0
    assert "Delivered 1 of 1 message(s) via fake" in capsys.readouterr().err
    assert _queued(env.settings) == [] and len(list((env.settings.outbox_dir / "sent").glob("*.txt"))) == 1


def test_notify_unit_failed_once_a_day(env, capsys):
    assert cli.main(["notify", "unit-failed", "goldpaper-backup.service"]) == 0
    assert cli.main(["notify", "unit-failed", "goldpaper-backup.service"]) == 0
    texts = _queued(env.settings)
    assert len(texts) == 1 and texts[0].startswith("Alert: The job goldpaper-backup.service failed. Its log: "
                                                   "journalctl -u goldpaper-backup.service")
    assert cli.main(["notify", "unit-failed", "bad;rm -rf /"]) == 2


# ------------------------------------------------------------------ health and heartbeat

def test_health_prints_checks_alerts_and_pings(env, monkeypatch, capsys):
    from goldpaper.ops import health
    pings = []
    monkeypatch.setattr(cli, "_transport", lambda: lambda url, h, t: pings.append(url) or (200, {}, b""))
    monkeypatch.setenv("GOLDPAPER_HEALTHCHECKS_URL", "https://ping.example.org/cli-test")
    monkeypatch.setattr(health, "_disk_usage", lambda p: SimpleNamespace(total=100, used=50, free=50))
    env.store.state_rows[("alert", "source_paused:src_app")] = {"open": True, "opened_at": "2026-10-27T12:00:00Z",
                                                                "text": "APP is paused: robots.txt disallows it."}
    assert cli.main(["health"]) == 0
    out = capsys.readouterr()
    checks = {c["name"]: c for c in json.loads(out.out)}
    assert not checks["tt_bar_age"]["ok"] and "FAIL tt_bar_age" in out.err
    assert pings == ["https://ping.example.org/cli-test/fail"]          # some checks fail → /fail
    texts = _queued(env.settings)
    assert any(t.startswith("Alert: APP is paused") for t in texts)    # relayed from the robots guard's row
    assert any(t.startswith("Alert: No TT-bar price has been stored yet") for t in texts)
    n = len(texts)
    assert cli.main(["health"]) == 0 and len(_queued(env.settings)) == n   # nothing new: no repeats
    assert cli.main(["health", "--no-alerts"]) == 0 and len(pings) == 2


def test_heartbeat_command(env, monkeypatch, capsys):
    assert cli.main(["heartbeat"]) == 2
    monkeypatch.setenv("GOLDPAPER_HEALTHCHECKS_URL", "https://ping.example.org/cli-test")
    monkeypatch.setattr(cli, "_transport", lambda: lambda url, h, t: (200, {}, b""))
    assert cli.main(["heartbeat"]) == 0


# ------------------------------------------------------------------ chain, token, source, articles

@pytest.mark.parametrize("ok,code", [(True, 0), (False, 1)])
def test_verify_chain_records_its_state(env, monkeypatch, capsys, ok, code):
    v = ChainVerdict(ok=ok, checked=12, head_hash="sha256:ab", first_bad_seq=None if ok else 7,
                     message="" if ok else "record 7 does not match its hash")
    monkeypatch.setattr("goldpaper.records.chain.verify_chain", lambda store: v)
    assert cli.main(["verify-chain"]) == code
    st = env.store.state("chain", "verify")
    assert st["ok"] is ok and st["checked"] == 12 and st["checked_at"] == "2026-10-27T13:00:00Z"
    assert json.loads(capsys.readouterr().out)["first_bad_seq"] == (None if ok else 7)


def test_token_expiry_entry(env, capsys):
    assert cli.main(["token", "expires-on", "2027-10-30"]) == 0
    assert env.store.state("token", "claude")["expires_on"] == "2027-10-30"
    assert cli.main(["token", "expires-on", "2026-10-27"]) == 2      # not in the future
    assert cli.main(["token", "expires-on", "30/10/2027"]) == 2
    assert env.store.state("token", "claude")["expires_on"] == "2027-10-30"


def test_source_resume(env, capsys):
    s = env.store
    assert cli.main(["source", "resume", "src_app"]) == 0
    assert "is not paused" in capsys.readouterr().err
    s.state_rows[("source", "src_app")] = {"paused": True, "reason": "403", "since": "2026-10-27T10:00:00Z"}
    s.state_rows[("alert", "source_paused:src_app")] = {"open": True, "opened_at": "2026-10-27T10:00:00Z",
                                                        "origin": "data.robots", "text": "APP is paused."}
    assert cli.main(["source", "resume", "src_app"]) == 0
    assert s.state("source", "src_app")["paused"] is False
    alert = s.state("alert", "source_paused:src_app")
    assert alert["open"] is False and alert["origin"] == "data.robots" and alert["cleared_at"]
    assert cli.main(["source", "resume", "src_nope"]) == 2


def test_budget_show_and_clear_stop(env, capsys):
    """The governor's stop-all (login, billing, unknown or startup errors) is cleared only by you (integrator)."""
    s = env.store
    assert cli.main(["budget", "clear-stop"]) == 0
    assert "not stopped" in capsys.readouterr().err
    s.state_rows[("budget", "stop_all")] = {"active": True, "reason": "Claude reported a login error.",
                                            "error_class": "auth", "since": "2026-10-27T13:05:00Z"}
    assert cli.main(["budget", "show"]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)["stop_all"]["active"] is True and "login error" in out.err
    assert cli.main(["budget", "clear-stop", "--note", "new token entered"]) == 0
    st = s.state("budget", "stop_all")
    assert st["active"] is False and "new token entered" in st["note"]


def test_prune_articles(env, capsys):
    from goldpaper.data.writer import prune_article_texts  # noqa: F401 - the data builder's function is wired
    d = env.settings.articles_dir / "ab"
    d.mkdir(parents=True)
    old, new = d / "old.txt", d / "new.txt"
    old.write_text("x")
    new.write_text("y")
    t = env.clock.now().timestamp() - 91 * 86400
    os.utime(old, (t, t))
    assert cli.main(["prune-articles"]) == 0
    assert not old.exists() and new.exists()


# ------------------------------------------------------------------ the writer and the store

def test_writer_serve_wiring(env, monkeypatch):
    made = {}

    class Server:
        def __init__(self, path, writer, allowed_uids=(), roles=None):
            made.update(path=path, writer=writer, uids=sorted(set(allowed_uids) | set(roles or {})), roles=roles)

        def serve_forever(self):
            made["served"] = True
    monkeypatch.setattr("goldpaper.data.writer.WriterServer", Server)
    monkeypatch.setattr("goldpaper.data.writer.LocalWriter", lambda conn, **kw: ("local", kw["live_store"]))
    monkeypatch.setattr("goldpaper.data.db.connect_rw", lambda path: "conn")
    monkeypatch.setenv("GOLDPAPER_WRITER_CLIENTS", "nobody,no-such-user-here")
    assert cli.main(["writer", "serve"]) == 0
    assert made["served"] and made["path"] == env.settings.writer_socket and made["writer"] == ("local", True)
    assert os.getuid() in made["uids"] and len(made["uids"]) <= 2
    # 'nobody' has no writer role, so only the writer's own user (admin) is served (review finding 4)
    assert {u: r.name for u, r in made["roles"].items()} == {os.getuid(): "admin"}


def test_init_db_live_and_replay(env, capsys):
    try:
        assert cli.main(["init-db"]) == 0
    except NotImplementedError:
        pytest.skip("the data builder's store is not built yet")
    first = json.loads(capsys.readouterr().out)
    assert first["db"] == str(env.settings.db_path) and env.settings.db_path.is_file()
    assert cli.main(["init-db", "--replay"]) == 0
    assert json.loads(capsys.readouterr().out)["db"] == str(env.settings.replay_db_path)


# ------------------------------------------------------------------ backup and restore through the CLI

@pytest.mark.skipif(not (AGE and AGE_KEYGEN), reason="age is not installed")
def test_backup_and_restore_test_commands(env, monkeypatch, capsys, tmp_path):
    import sqlite3
    from goldpaper.ops import backup
    env.settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    sqlite3.connect(env.settings.db_path).executescript("CREATE TABLE observation (observed_at TEXT);"
                                                        "INSERT INTO observation VALUES ('2026-10-27T12:50:28Z');")
    assert cli.main(["backup"]) == 1
    assert "never written unencrypted" in capsys.readouterr().err
    key = tmp_path / "id.key"
    subprocess.run([AGE_KEYGEN, "-o", str(key)], check=True, capture_output=True)
    rcpt = subprocess.run([AGE_KEYGEN, "-y", str(key)], check=True, capture_output=True, text=True).stdout.strip()
    monkeypatch.setenv("GOLDPAPER_BACKUP_RECIPIENT", rcpt)
    assert cli.main(["backup"]) == 0
    made = json.loads(capsys.readouterr().out)["backup"]
    monkeypatch.setattr(backup, "_verify_chain", lambda conn: (True, None, "0 records checked"))
    assert cli.main(["restore-test", made, "--identity", str(key)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] and report["newest_price_at"] == "2026-10-27T12:50:28Z"
    assert cli.main(["restore-test", made, "--identity", str(tmp_path / "missing.key")]) == 1


def test_outbox_helper_is_the_producer_notifier(settings, frozen_clock):
    n = cli._outbox(settings, frozen_clock)
    assert isinstance(n, OutboxNotifier) and Outbox(settings.outbox_dir).waiting() == []
