from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import timedelta
from types import SimpleNamespace

import pytest

import kfixtures
from goldpaper import RELEASE_TAG, cli
from goldpaper.decision import events
from goldpaper.ops import health
from goldpaper.cli import JobBusy, job_lock
from goldpaper.output.notifier import NotConfigured, Outbox, OutboxNotifier
from goldpaper.records.chain import ChainVerdict
from goldpaper.timeutil import to_utc_str
from goldpaper.types import CollectResult, FetchLog, Run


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
    monkeypatch.setitem(cli.COMMANDS, "verify-chain", lambda a, s: (_ for _ in ()).throw(NotConfigured("y")))
    assert cli.main(["verify-chain"]) == 2 and "Not configured: y" in capsys.readouterr().err
    monkeypatch.setitem(cli.COMMANDS, "verify-chain", lambda a, s: 1 / 0)
    assert cli.main(["verify-chain"]) == 1 and "Failed: ZeroDivisionError" in capsys.readouterr().err
    monkeypatch.setitem(cli.COMMANDS, "verify-chain", cli.cmd_verify_chain)
    with job_lock("verify-chain", env.settings.locks_dir):
        assert cli.main(["verify-chain"]) == 3
    assert "already running, so this start was skipped" in capsys.readouterr().err


@pytest.fixture
def collected(env, monkeypatch):
    ran = []

    def fake_run(collector, ctx, writer):
        ran.append(collector.feed_id if isinstance(collector, (cli.news.FeedCollector, cli.macro.MacroCollector,
                                                               cli.prices.GoldApiCollector)) else collector.name)
        if ran[-1] == "feed_app_business" and ctx == "boom":
            raise RuntimeError("parser crashed")
        return CollectResult(fetch_logs=(FetchLog(fetch_id="fch_1", feed_id="f", source_id="s", collector="c",
                                                  url=None, started_at="x", finished_at="x", outcome="ok"),))
    monkeypatch.setattr("goldpaper.data.collectors.base.run_collector", fake_run)
    monkeypatch.setattr(cli, "_collect_context", lambda *a: "ctx")
    return ran


APP = ["feed_app_business"]
BR = ["feed_brecorder_latest", "feed_brecorder_markets", "feed_brecorder_print"]
STAGE_2 = ["feed_dawn_business", "feed_tribune_business", "feed_bbc_world", "feed_ing_think", "feed_treasury_nominal",
           "feed_treasury_real", "feed_ecb_rates", "feed_cftc_gold"]
VOICES = ["feed_saxo_hansen", "feed_cpm_substack", "feed_marc_to_market", "feed_robin_brooks", "feed_zeal_essays",
          "feed_kitco_podcast", "feed_kitco_news", "feed_kalshi_gold", "feed_kalshi_fed", "feed_lbma_survey"]


@pytest.mark.parametrize("what,expected", [
    ("live-gold-rate", ["live_gold_rate"]), ("sarafa", ["association_rate"]), ("gold-api", ["feed_gold_api_xau"]),
    ("silver", ["pakgold_silver"]), ("gold-api-xag", ["feed_gold_api_xag"]),
    ("src_brecorder", BR),   # a source: its active feeds in turn
    ("src_app", [*APP, "feed_app_interbank"]), ("src_fed", ["feed_fed_monetary"]), ("src_gdelt", ["feed_gdelt"]),
    # a run's collection: the live gold rate, world spot, the sarafa.pk card, Kitco's quote, then every active news,
    # macro and voices feed; no silver (review, 30 Nov: a block on its page would pause pakgold's gold board)
    ("all", ["live_gold_rate", "feed_gold_api_xau", "association_rate", "feed_kitco_spot", *BR, *APP, "feed_fed_monetary",
             "feed_app_interbank", *STAGE_2, "feed_gdelt", *VOICES]),
    ("src_kalshi", ["feed_kalshi_gold", "feed_kalshi_fed"]),
    ("src_kitco", ["feed_kitco_spot", "feed_kitco_podcast", "feed_kitco_news"]),
    # the hourly check's: the live gold rate, world spot, the news RSS and WordPress feeds (no voices) and one GDELT
    # request, then world and pakgold silver
    ("hourly", ["live_gold_rate", "feed_gold_api_xau", *BR, *APP, "feed_fed_monetary", *STAGE_2[:3], "feed_gdelt",
                "feed_gold_api_xag", "pakgold_silver"]),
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
    assert cli.main(["collect", "all"]) == 1 and collected[-1] == "feed_lbma_survey" and len(collected) == 29
    assert "feed_app_business: crashed (RuntimeError: parser crashed); the next one still runs." in \
        capsys.readouterr().err


class FakeRunner:
    made: dict = {}

    def __init__(self, **kw):
        FakeRunner.made = kw

    def run(self):
        status, attempt = os.environ["FAKE_RUN_STATUS"].split(":")
        return Run(run_id="run_1", root_run_id="run_1", mode="live", kind=FakeRunner.made["kind"],
                   scheduled_for="2026-10-27T13:00:00Z",
                   status=status, attempt=int(attempt), reason=None if status == "decided" else "because")


@pytest.mark.parametrize("status,code", [("decided:1", 0), ("no_decision_data:1", 0), ("no_decision_agent:2", 0),
                                         ("skipped_holiday:1", 3), ("no_decision_budget:1", 3), ("aborted:1", 1),
                                         ("failed:1", 75), ("failed:2", 1)])   # 75: the unit retries in 30 min
def test_run_wiring_and_exit_codes(env, monkeypatch, capsys, status, code):
    from goldpaper.agent import cycle, runner
    monkeypatch.setattr(cycle, "Cycle", FakeRunner)
    monkeypatch.setenv("FAKE_RUN_STATUS", status)
    assert cli.main(["run", "daily"]) == code
    assert json.loads(capsys.readouterr().out)["status"] == status.split(":")[0]
    kw = FakeRunner.made
    assert isinstance(kw["backend"], runner.SdkBackend) and isinstance(kw["notifier"], OutboxNotifier)
    assert kw["store"] is env.store and kw["writer"] is env.writer and kw["clock"] is env.clock
    assert kw["governor"].weekly_budget == env.settings.weekly_budget


def test_run_event_needs_a_fresh_trigger_and_is_never_retried(env, monkeypatch, capsys):
    from goldpaper.agent import cycle
    monkeypatch.setattr(cycle, "Cycle", FakeRunner)
    assert cli.main(["run", "event"]) == cli.SKIPPED and "no fresh trigger" in capsys.readouterr().err
    env.writer.append_state("event", "check", {"pending": {"at": to_utc_str(env.clock.now()), "items": []}})
    monkeypatch.setenv("FAKE_RUN_STATUS", "failed:1")
    assert cli.main(["run", "event"]) == cli.FAILED and FakeRunner.made["kind"] == "event"
    assert cli.main(["run", "owner"]) == cli.FAILED and (FakeRunner.made["kind"], FakeRunner.made["trigger"]) == (
        "event", {"at": to_utc_str(env.clock.now()), "items": [events.OWNER]}), "the owner's run needs no check"


def test_check_then_run_starts_the_allowed_event_run_in_the_same_process(env, monkeypatch, capsys):
    """One ExecStart (systemd 249 drops LoadCredential for a second): --then-run starts the run the gate allowed."""
    ran = []
    monkeypatch.setattr(events, "run_check", lambda **kw: {"triggers": [1], "stories": [], "event_run": True,
                                                           "why_not": None})
    monkeypatch.setattr(cli, "cmd_run", lambda args, settings: ran.append(args.kind) or cli.SKIPPED)
    assert cli.main(["check"]) == cli.OK and ran == [], "without the flag the check only hands over"
    assert cli.main(["check", "--then-run"]) == cli.SKIPPED and ran == ["event"]
    monkeypatch.setattr(events, "run_check", lambda **kw: {"triggers": [], "stories": [], "event_run": False,
                                                           "why_not": None})
    assert cli.main(["check", "--then-run"]) == cli.OK and ran == ["event"], "no run when the gate allowed none"


def test_due_tells_the_collection_whether_a_run_starts_now(env, frozen_clock):
    frozen_clock.set("2026-10-27T13:00:00Z")                            # Tue 18:00 PKT
    assert cli.main(["due"]) == cli.OK
    frozen_clock.set("2026-10-27T14:00:00Z")                            # 19:00 PKT, no US release: idle
    assert cli.main(["due"]) == cli.FAILED


def test_no_unit_failed_alert_while_its_retry_is_pending(env, monkeypatch):
    monkeypatch.setattr(cli, "_unit_state", lambda unit: "auto-restart")
    assert cli.main(["notify", "unit-failed", "goldpaper-run@daily.service"]) == 0 and _queued(env.settings) == []
    monkeypatch.setattr(cli, "_unit_state", lambda unit: "failed")
    assert cli.main(["notify", "unit-failed", "goldpaper-run@daily.service"]) == 0 and len(_queued(env.settings)) == 1


def test_gate_report_emails_each_gate_g_condition_met_or_not(env, capsys):
    assert cli.main(["verify-chain"]) == 0
    capsys.readouterr()
    assert cli.main(["gate-report"]) == 0
    [text] = _queued(env.settings)
    assert text.splitlines()[:6] == [
        "Gate G: 1 of 4 conditions met (Tue 27 Oct, 6 PM)", "",
        "- The critic: not met. 0 scored 7-day draft and final pairs (the rule needs 40); final mean Brier n/a against "
        "the draft's n/a; 0 of 0 objections accepted.",
        "- Phase 2 baseline: not met. 0 uncontested scored 7-day final views (40 needed); skill n/a.",
        "- Weekly use: not met. Not known: no [budget.weekly] line in the admin config.",
        "- Chain and data gate: met. The record chain checks out (0 records, 27 Oct 2026, 18:00 PKT); 0 runs stopped "
        "by the data gate since the first Phase 2 view."]
    assert text in capsys.readouterr().err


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
    assert not checks["chain_verified"]["ok"] and "FAIL chain_verified" in out.err and pings == [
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


def test_a_test_period_starts_once_and_is_confirmed_by_email(env, capsys):
    """Stage 17: `goldpaper period start <label> [--cash N]` writes its row (label, start, release, cash) and an email
    confirms it; a label is used once (period 1 is the implicit first)."""
    assert cli.main(["period", "start", "2", "--cash", "500000"]) == 0
    assert env.store.states("period")["2"] == {"label": "2", "start": "2026-10-27T13:00:00Z",
                                               "release": RELEASE_TAG, "cash": "500000"}   # install.sh stamps it
    assert "Done: test period 2 starts 27 Oct 2026, 18:00 PKT with Rs 500,000 cash" in _queued(env.settings)[-1]
    assert cli.main(["period", "start", "2"]) != 0 and cli.main(["period", "start", "1"]) != 0
    assert "Test period 1 already exists." in capsys.readouterr().err
    for bad in ("-1", "0", "Infinity", "NaN", "Rs 5"):   # -1: a book no decision could be written to
        assert cli.main(["period", "start", "3", "--cash", bad]) != 0
        assert f"Not an amount above 0: --cash {bad!r}." in capsys.readouterr().err
    assert "3" not in env.store.states("period")


def test_cash_is_added_only_to_the_current_period_and_confirmed_by_email(env, capsys):
    """The owner, 12 Dec: `goldpaper period add-cash <current label> --cash N` writes a deposit row (period, time,
    amount, release) and an email confirms it; another period's label or no amount is refused."""
    assert cli.main(["period", "add-cash", "2", "--cash", "1000000"]) != 0
    assert "Test period 2 is not the current one (1)" in capsys.readouterr().err
    assert cli.main(["period", "add-cash", "1"]) != 0 and "Not an amount above 0: --cash None." in \
        capsys.readouterr().err
    assert cli.main(["period", "add-cash", "1", "--cash", "1000000"]) == 0
    assert list(env.store.states("deposit").values()) == [{"period": "1", "at": "2026-10-27T13:00:00Z",
                                                           "amount": "1000000", "release": RELEASE_TAG}]
    assert "Done: Rs 1,000,000 cash added to test period 1 at 27 Oct 2026, 18:00 PKT" in _queued(env.settings)[-1]
    assert cli.main(["period", "add-cash", "1", "--cash", "5"]) != 0, "the same second: it would replace the first"
    assert "Cash was added this second already" in capsys.readouterr().err
    assert [d["amount"] for d in env.store.states("deposit").values()] == ["1000000"]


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


@pytest.mark.parametrize("retired", [False, True])
@pytest.mark.parametrize("feed", ["feed_kitco_podcast", "feed_kitco_news"])
def test_kitco_text_goes_after_30_days(env, monkeypatch, retired, feed):
    """PLAN §3.6: Kitco's text is kept 30 days (its feed's text_days), any other feed's 90; a retired feed's too."""
    monkeypatch.setitem(kfixtures.FEED_OF, "src_kitco", feed)
    if retired:
        monkeypatch.setattr(cli.Registries, "active_feeds", lambda self, kind=None: [])
    items = [env.k.news(f"{src} {days}", source_id=src, text=f"{src} {days} days", stored_at=to_utc_str(
        env.clock.now() - timedelta(days=days))) for src, days in (("src_kitco", 31), ("src_kitco", 29),
                                                                    ("src_brecorder", 31))]
    for i in items:
        (env.settings.articles_dir / i.text_ref).parent.mkdir(exist_ok=True)
        shutil.copy(env.k.articles_dir / i.text_ref, env.settings.articles_dir / i.text_ref)
    assert cli.main(["prune-articles"]) == 0
    assert [(env.settings.articles_dir / i.text_ref).is_file() for i in items] == [False, True, True]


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
    # a missing user gets no role; root keeps `control` unless the writer itself is root
    assert {u: r.name for u, r in made["roles"].items()} == {0: "control", os.getuid(): "admin"}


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
    (settings.locks_dir / "backup.lock").write_text("123\n")

    def no_write(path, flags, *mode):
        if flags & os.O_RDWR:
            raise PermissionError(13, "Permission denied")
        return real_open(path, flags, *mode)
    monkeypatch.setattr(cli.os, "open", no_write)
    with job_lock("backup", settings.locks_dir):
        with pytest.raises(JobBusy):
            with job_lock("backup", settings.locks_dir):
                pass
    assert (settings.locks_dir / "backup.lock").read_text() == "123\n"


def test_review_queues_the_owners_and_the_comparison_needs_its_cases_and_tells_its_cost(env, capsys):
    """Stage 17: `review run RUN_ID` and `review dates FROM TO` queue his; `review compare` refuses without --models
    or 1 to 8 --cases and prints its cost before it is queued (it runs at night, in test mode); `review next` fails
    (OnFailure alerts) when its preflight does."""
    from goldpaper.decision import reviews
    from kfixtures import full_run
    rig = full_run(env.k, env.settings)
    assert cli.main(["review", "run", rig.state.cutoff.run_id]) == 0 and cli.main(["review", "dates", "2026-10-27",
                                                                                   "2026-10-27"]) == 2
    assert "Nothing queued: no decision there, or its review is queued already." in capsys.readouterr().err
    assert cli.main(["review", "dates", "2026-10-28", "2026-10-27"]) == 2
    assert "review dates: FROM (2026-10-28) is after TO (2026-10-27)." in capsys.readouterr().err
    for bad in (["--models", "a", "b"], ["--cases", "0", "--models", "a", "b"], ["--cases", "9", "--models", "a", "b"],
                ["--cases", "8"]):
        assert cli.main(["review", "compare", *bad]) == 2
        assert "compare runs only with --cases N (1 to 8) and --models FIRST SECOND given." in capsys.readouterr().err
    assert cli.main(["review", "next"]) == 1 and "No review: " in capsys.readouterr().err
    assert cli.main(["review", "compare", "--cases", "8", "--models", "a", "b"]) == 0
    assert "pass A of 8 past cases with each of the two models: 16 sessions of at most 15 minutes" in \
        capsys.readouterr().err
    assert sorted(r["kind"] for r in env.store.states(reviews.KIND).values()) == ["compare", "owner"]
