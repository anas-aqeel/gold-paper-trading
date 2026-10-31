"""The daily job end to end with the fake model and the doubles: every path PHASE1 names (decided, holiday, missed,
idempotent, preflight refusal, chain pause, no decision for data / budget / agent, the one retry on a crash before
21:00, waiting for a usage reset, stop-all on login errors, the startup check, the guardrail), the run log in stage
order, the archive with quoted news cut to ids, the fresh config folder wiped, and the messages queued."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from goldpaper.agent.fake_model import FakeModel, FakeStep
from goldpaper.agent.gateway import allowed_tool_ids


def types(store, run):
    return [e.type for e in store.run_events(run.run_id)]


def runs_of(store):
    return store.runs()


# ------------------------------------------------------------------ the good day

def test_a_decided_day(make_runner, steps, mem_store, settings, doubles, reference, frozen_clock):
    fake = FakeModel(steps())
    runner, ns = make_runner(fake)
    run = runner.run()
    assert run.status == "decided" and run.attempt == 1 and run.kind == "daily"
    assert run.session_id == f"fake-session-{run.run_id}" and run.model == "example-model-id"
    assert run.as_of == "2026-10-27T13:00:00Z" and run.scheduled_for == "2026-10-27T13:00:00Z"
    assert run.registry_stamp is not None and fake.expect_failures == []
    t = types(mem_store, run)
    assert t[:5] == ["trigger", "precheck", "precheck", "precheck", "context"]
    assert t.index("session_start") < t.index("blind_view") < t.index("reveal") < t.index("session_end")
    assert t[-2:] == ["session_end", "archive"] or t[-3:-1] == ["session_end", "archive"]
    # the stage order holds by the reference rule
    g = runner.last_gateway
    assert reference.stage_problems(g.runlog.stage_events(), g.state.gate_run()) == []
    # the governor counted one session; the daily message went out with the stored call
    assert ns.governor.sessions_today() == 1
    assert ns.compose.kinds() == ["daily"] and ns.notifier.sent[0].kind == "daily"
    assert ns.compose.made[0][1]["prediction"]["call"] == "BUY"
    # the provenance the write tool saw at write time carries the session id the runtime reported
    wt = ns.made["write_tools"][0]
    assert wt.provenance_at_write[0]["session_id"] == run.session_id
    assert wt.provenance_at_write[0]["model"] == "example-model-id"
    assert wt.provenance_at_write[0]["policy_hash"].startswith("sha256:")
    # the fresh config folder is gone; the pack is stored by hash
    assert not (Path(settings.data_dir) / "agent" / run.run_id).exists()
    assert (Path(settings.packs_dir) / g.state.stage1_pack_hash.split(":")[1]).is_file()


def test_the_archive_keeps_quoted_news_only_as_ids(make_runner, steps, mem_store, settings, doubles):
    runner, _ = make_runner(FakeModel(steps()))
    run = runner.run()
    folder = Path(settings.runs_dir) / run.run_id
    names = sorted(p.name for p in folder.iterdir())
    assert names == ["calls.jsonl", "events.jsonl", "manifest.json", "pack-stage1.txt", "pack-stage2.txt",
                     "policy.json", "receipts.jsonl", "run.json", "session.json", "transcript.jsonl"]
    everything = "\n".join(p.read_text() for p in folder.iterdir())
    assert doubles.NEWS_TITLE not in everything and doubles.INJECTION not in everything
    assert doubles.FAKE_TOKEN not in everything
    pack = (folder / "pack-stage1.txt").read_text()
    assert "[news nws_" in pack and "sha256:" + "ab" * 32 in pack and doubles.QUOTE_OPEN not in pack
    calls = [json.loads(x) for x in (folder / "calls.jsonl").read_text().splitlines()]
    assert [c["tool"] for c in calls] == ["ask", "ask", "write_opinion", "write_opinion", "write_prediction",
                                          "remember"]
    news_answer = json.dumps(calls[1])
    assert "[news nws_" in news_answer or "[quoted news cut: fnd_" in news_answer
    manifest = json.loads((folder / "manifest.json").read_text())
    from goldpaper.contracts import bytes_hash
    assert all(bytes_hash((folder / n).read_bytes()) == h for n, h in manifest.items())
    archive = [e for e in mem_store.run_events(run.run_id) if e.type == "archive"][0]
    assert archive.data["folder"] == f"runs/{run.run_id}"


def test_no_secret_reaches_the_run_log(make_runner, steps, mem_store, doubles):
    runner, _ = make_runner(FakeModel(steps()))
    run = runner.run()
    blob = json.dumps([e.data for e in mem_store.run_events(run.run_id)])
    assert doubles.FAKE_TOKEN not in blob and doubles.INJECTION not in blob


# ------------------------------------------------------------------ days without a session

def test_sunday_and_holidays_are_skipped(make_runner, frozen_clock, mem_store):
    frozen_clock.set("2026-11-01T13:00:00Z")                         # Sunday 1 Nov 2026
    runner, ns = make_runner(FakeModel([]))
    run = runner.run()
    assert run.status == "skipped_holiday" and types(mem_store, run) == ["trigger"] and ns.notifier.sent == []


def test_after_2100_a_run_is_missed_never_backdated(make_runner, frozen_clock, mem_store):
    frozen_clock.set("2026-10-27T16:00:00Z")                         # 21:00 PKT
    runner, _ = make_runner(FakeModel([]))
    run = runner.run()
    assert run.status == "missed" and run.as_of == "2026-10-27T16:00:00Z" and "backdated" in run.reason
    assert runner.run().run_id == run.run_id and len(runs_of(mem_store)) == 1      # recorded once


def test_a_late_start_after_a_decided_run_is_not_a_miss(make_runner, steps, frozen_clock, mem_store):
    runner, _ = make_runner(FakeModel(steps()))
    first = runner.run()
    frozen_clock.set("2026-10-27T16:30:00Z")                         # 21:30 PKT: a stray timer start
    assert runner.run().run_id == first.run_id and runner.run(kind="retry").run_id == first.run_id
    assert [r.status for r in runs_of(mem_store)] == ["decided"]


def test_a_second_daily_start_returns_the_days_run(make_runner, steps, mem_store):
    fake = FakeModel(steps())
    runner, ns = make_runner(fake)
    first = runner.run()
    again = runner.run()
    assert again.run_id == first.run_id and fake.sessions == 1 and len(runs_of(mem_store)) == 1
    assert runner.run(kind="retry").run_id == first.run_id          # decided: no retry either


def test_preflight_refusal_aborts_and_alerts_without_a_session(make_runner, mem_store, doubles):
    fake = FakeModel([])
    runner, ns = make_runner(fake, environ={"CLAUDE_CODE_OAUTH_TOKEN": doubles.FAKE_TOKEN,
                                            "ANTHROPIC_API_KEY": "should-never-be-used"})
    run = runner.run()
    assert run.status == "aborted" and "ANTHROPIC_API_KEY" in run.reason and fake.sessions == 0
    assert "should-never-be-used" not in json.dumps([e.data for e in mem_store.run_events(run.run_id)])
    assert ns.compose.kinds() == ["alert"] and ns.compose.made[0][1]["key"] == "agent-preflight"
    assert ns.governor.sessions_today() == 0


def test_root_is_refused(make_runner):
    runner, _ = make_runner(FakeModel([]), euid=0)
    assert runner.run().status == "aborted"


def test_a_broken_record_chain_pauses_new_calls(make_runner, mem_store):
    mem_store.append_state("chain", "verify", {"ok": False, "checked": 10})
    fake = FakeModel([])
    runner, ns = make_runner(fake)
    run = runner.run()
    assert run.status == "aborted" and "chain" in run.reason and fake.sessions == 0
    assert ns.compose.made[0][1]["key"] == "chain-paused"


def test_stale_data_means_no_decision_data(make_runner, doubles):
    fake = FakeModel([])
    briefs = doubles.BriefDoubles(gate_ok=False, reasons=["TT-bar sell is stale: last read 27 Oct 2026, 15:40 PKT."])
    runner, ns = make_runner(fake, briefs=briefs)
    run = runner.run()
    assert run.status == "no_decision_data" and "stale" in run.reason and fake.sessions == 0
    assert ns.compose.kinds() == ["no_decision"] and ns.compose.made[0][1]["failed"] == list(briefs.reasons)


def test_weekly_use_above_the_limit_means_no_decision_budget(make_runner, mem_store):
    mem_store.append_state("budget", "usage", {"windows": {"seven_day": {
        "status": "allowed_warning", "utilization": 0.9, "resets_at": "2026-10-30T00:00:00Z"}}})
    fake = FakeModel([])
    runner, ns = make_runner(fake)
    run = runner.run()
    assert run.status == "no_decision_budget" and "90%" in run.reason and fake.sessions == 0
    assert ns.compose.kinds() == ["no_decision"] and ns.sleeps == []


def test_a_usage_limit_before_2100_is_waited_out(make_runner, steps, mem_store, frozen_clock):
    mem_store.append_state("budget", "limit", {"active": True, "until": "2026-10-27T13:40:00Z", "reason": "x",
                                               "set_at": "2026-10-27T12:00:00Z"})
    fake = FakeModel(steps())
    runner, ns = make_runner(fake)
    run = runner.run()
    assert ns.sleeps and run.status == "decided" and fake.sessions == 1
    assert run.as_of > "2026-10-27T13:40:00Z"                         # the cutoff is set after the wait
    statuses = [r.status for r in runs_of(mem_store)]
    assert statuses == ["no_decision_budget", "decided"]


def test_a_usage_limit_past_2100_skips_the_day(make_runner, mem_store):
    mem_store.append_state("budget", "limit", {"active": True, "until": "2026-10-27T17:00:00Z", "reason": "x",
                                               "set_at": "2026-10-27T12:00:00Z"})
    runner, ns = make_runner(FakeModel([]))
    run = runner.run()
    assert run.status == "no_decision_budget" and ns.sleeps == [] and ns.compose.kinds() == ["no_decision"]


# ------------------------------------------------------------------ sessions that go wrong

def test_a_crash_gets_one_retry_before_2100(make_runner, steps, mem_store, doubles):
    crash = FakeModel([FakeStep("ask", {"producer": "prices"})], error_class="crash")
    good = FakeModel(steps())
    backend = doubles.SequenceBackend([crash, good])
    runner, ns = make_runner(backend)
    run = runner.run()
    assert run.status == "decided" and run.attempt == 2 and run.kind == "retry" and backend.used == 2
    first, second = runs_of(mem_store)
    assert first.status == "failed" and first.root_run_id != second.root_run_id   # a retry never shares a root
    assert ns.governor.sessions_today() == 2 and ns.compose.kinds() == ["daily"]


def test_two_crashes_end_the_day_failed_with_a_message_and_an_alert(make_runner, doubles, mem_store):
    backend = doubles.SequenceBackend([FakeModel([], error_class="crash"), FakeModel([], error_class="crash")])
    runner, ns = make_runner(backend)
    run = runner.run()
    assert run.status == "failed" and run.attempt == 2 and backend.used == 2
    assert "No retry is possible" in run.reason
    assert ns.compose.kinds() == ["no_decision", "alert"]
    assert runner.run(kind="retry").run_id == run.run_id              # no third session


def test_a_timeout_is_retried(make_runner, steps, doubles, settings):
    s = replace(settings, rules=replace(settings.rules, session_timeout_seconds=1))
    backend = doubles.SequenceBackend([FakeModel([], error_class="hang"), FakeModel(steps())])
    runner, _ = make_runner(backend, settings_=s)
    run = runner.run()
    assert run.status == "decided" and run.attempt == 2


def test_a_retry_command_after_a_failed_run(make_runner, steps, doubles, mem_store, frozen_clock):
    runner, _ = make_runner(doubles.SequenceBackend([FakeModel([], error_class="crash"),
                                                     FakeModel([], error_class="crash")]))
    first = runner.run()
    assert first.status == "failed"
    # a separate 'run retry' later the same evening: both sessions are used, so nothing new starts
    frozen_clock.advance(minutes=30)
    assert runner.run(kind="retry").run_id == first.run_id


def test_a_usage_limit_hit_in_session_waits_then_retries(make_runner, steps, doubles, mem_store):
    limited = FakeModel([FakeStep("ask", {"producer": "prices"})], error_class="rate_limit",
                        resets_at="2026-10-27T13:30:00Z")
    backend = doubles.SequenceBackend([limited, FakeModel(steps())])
    runner, ns = make_runner(backend)
    run = runner.run()
    assert run.status == "decided" and run.attempt == 2 and ns.sleeps
    assert [r.status for r in runs_of(mem_store)] == ["no_decision_budget", "decided"]


def test_a_login_error_stops_all_runs_until_cleared(make_runner, mem_store, frozen_clock, steps):
    fake = FakeModel([], error_class="auth")
    runner, ns = make_runner(fake)
    run = runner.run()
    assert run.status == "aborted" and "setup-token" in run.reason
    assert ns.compose.kinds() == ["alert"] and ns.governor.stop_all_in_force()
    frozen_clock.advance(days=1)                                     # Wednesday: still stopped
    nxt = runner.run()
    assert nxt.status == "aborted" and fake.sessions == 1
    ns.governor.clear_stop_all("token renewed")
    frozen_clock.advance(days=1)
    runner.backend = FakeModel(steps())
    assert runner.run().status == "decided"


def test_a_startup_mismatch_ends_the_run_before_any_tool(make_runner, mem_store):
    fake = FakeModel([FakeStep("ask", {"producer": "prices"})],
                     init={"tools": list(allowed_tool_ids()) + ["Bash"], "apiKeySource": "ANTHROPIC_API_KEY"})
    runner, ns = make_runner(fake)
    run = runner.run()
    assert run.status == "aborted" and runner.last_gateway.calls == []
    start = [e for e in mem_store.run_events(run.run_id) if e.type == "session_start"][0]
    assert start.data["startup_ok"] is False and {p["field"] for p in start.data["problems"]} == {"tools",
                                                                                                  "apiKeySource"}
    assert ns.compose.kinds() == ["alert"] and ns.governor.stop_all_in_force()["error_class"] == "startup_check"


def test_three_blocked_tools_end_the_session_no_decision_agent(make_runner, mem_store):
    fake = FakeModel([FakeStep("Bash", {"command": "ls"}), FakeStep("Read", {"file_path": "/etc/passwd"}),
                      FakeStep("WebSearch", {"query": "gold"}), FakeStep("ask", {"producer": "prices"})])
    runner, ns = make_runner(fake)
    run = runner.run()
    assert run.status == "no_decision_agent" and "3 blocked" in run.reason
    assert runner.last_gateway.calls == [] and runner.last_gateway.state.blocked_tools == 3
    assert [e.data["tool"] for e in mem_store.run_events(run.run_id) if e.type == "refusal"] == ["Bash", "Read",
                                                                                                 "WebSearch"]
    assert ns.compose.kinds() == ["alert", "no_decision"]


def test_writes_refused_after_two_resends_are_no_decision_agent(make_runner, doubles):
    bad = dict(doubles.VALID_CALL, target="422500")              # BUY target must clear entry + Rs 1,000
    steps_ = [FakeStep("write_opinion", {"stage": "blind", "output": doubles.VALID_OUTPUT}),
              FakeStep("write_opinion", {"stage": "final", "output": doubles.VALID_OUTPUT})] + \
             [FakeStep("write_prediction", bad)] * 3
    runner, ns = make_runner(FakeModel(steps_))
    run = runner.run()
    assert run.status == "no_decision_agent" and "two resends" in run.reason
    assert ns.compose.kinds() == ["no_decision"]


def test_a_session_that_ends_without_a_call(make_runner):
    runner, ns = make_runner(FakeModel([FakeStep("ask", {"producer": "prices"})]))
    run = runner.run()
    assert run.status == "no_decision_agent" and ns.compose.kinds() == ["no_decision"]


def test_an_internal_error_around_the_session_is_recorded(make_runner, doubles):
    class Broken(doubles.BriefDoubles):
        def build_stage1(self, *a, **kw):
            raise KeyError("boom")
    runner, ns = make_runner(FakeModel([]), briefs=Broken())
    run = runner.run()
    assert run.status == "failed" and "KeyError" in run.reason and ns.compose.made[-1][1]["key"] == "agent-internal"


def test_a_failing_notifier_never_breaks_the_run(make_runner, steps, mem_store):
    runner, ns = make_runner(FakeModel(steps()))

    def boom(msg):
        raise OSError("outbox full")
    ns.notifier.send = boom
    run = runner.run()
    assert run.status == "decided"
    assert any(e.type == "error" and e.actor == "notifier" for e in mem_store.run_events(run.run_id))


def test_run_kind_must_be_daily_or_retry(make_runner):
    runner, _ = make_runner(FakeModel([]))
    with pytest.raises(ValueError):
        runner.run(kind="weekly")
