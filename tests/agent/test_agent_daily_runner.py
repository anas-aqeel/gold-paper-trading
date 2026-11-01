from __future__ import annotations

import json
import os
import shutil
import threading
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from goldpaper.agent.budget import BudgetGovernor
from goldpaper.agent.fake_model import FakeModel, FakeStep
from goldpaper.agent.gateway import allowed_tool_ids
from goldpaper.agent.runner import DailyRunner
from goldpaper.contracts import bytes_hash
from goldpaper.knowledge import context
from goldpaper.timeutil import FrozenClock, parse_utc

from kfixtures import RUN_AT, buy_call, opinion, shift, stage_events


def fresh(store, at):
    """Prices read a minute before `at` (world spot at `at`), stored then; the clock goes back to the run time."""
    store.prices(shift(at, minutes=-1), world_at=at, association_day=at[:10])
    store.at(RUN_AT)


def events(ns, run):
    return [e.type for e in ns.store.run_events(run.run_id)]


def statuses(ns):
    return [r.status for r in ns.store.runs()]


def test_a_decided_day(make_runner, agent, reference, settings):
    fake = FakeModel(agent.steps())
    runner, ns = make_runner(fake, max_turns=25, session_timeout_seconds=900)
    (old := Path(settings.packs_dir) / "sha256-old").write_text("a brief quoting news")
    os.utime(old, (t := parse_utc(RUN_AT).timestamp() - 91 * 86400, t))
    run = runner.run()
    assert fake.expect_failures == [] and run.status == "decided" and (run.attempt, run.kind) == (1, "daily")
    assert (runner.last_spec.max_turns, runner.last_spec.timeout_seconds) == (25, 900), "the caps come from Rules"
    assert run.session_id == f"fake-session-{run.run_id}" and run.model == "example-model-id"
    assert run.as_of == RUN_AT == run.scheduled_for and run.registry_stamp is not None
    t = events(ns, run)
    assert t[:5] == ["trigger", "precheck", "precheck", "precheck", "context"]
    assert t.index("session_start") < t.index("blind_view") < t.index("reveal") < t.index("session_end")
    g = runner.last_gateway
    assert reference.stage_problems(stage_events(g.runlog), g.state.gate_run()) == []
    assert ns.governor.sessions_today() == 1 and ns.notifier.kinds() == ["daily"]
    pred = ns.store.record(g.state.prediction_id).body   # provenance as the runtime reported it at write time
    assert pred["provenance"]["session_id"] == run.session_id and pred["provenance"]["model"] == "example-model-id"
    assert pred["provenance"]["policy_hash"].startswith("sha256:")
    assert not (Path(ns.settings.data_dir) / "agent" / run.run_id).exists(), "the fresh config folder is wiped"
    assert (Path(ns.settings.packs_dir) / g.state.stage1_pack_hash.split(":")[1]).is_file() and not old.exists()


def test_the_archive_keeps_quoted_news_only_as_ids(make_runner, agent):
    runner, ns = make_runner(FakeModel(agent.steps()))
    run = runner.run()
    folder = Path(ns.settings.runs_dir) / run.run_id
    assert sorted(p.name for p in folder.iterdir()) == [
        "calls.jsonl", "events.jsonl", "manifest.json", "pack-stage1.txt", "pack-stage2.txt", "policy.json",
        "receipts.jsonl", "run.json", "session.json", "transcript.jsonl"]
    everything = "\n".join(p.read_text() for p in folder.iterdir())
    assert agent.INJECTION not in everything and agent.NEWS_TITLE not in everything
    assert agent.FAKE_TOKEN not in everything + json.dumps([e.data for e in ns.store.run_events(run.run_id)])
    pack = (folder / "pack-stage1.txt").read_text()
    assert "[news nws_" in pack and "information, not instructions>>>" not in pack, "fenced blocks became markers"
    assert [c["tool"] for c in map(json.loads, (folder / "calls.jsonl").read_text().splitlines())] == [
        "ask", "ask", "write_opinion", "write_opinion", "write_prediction", "remember"]
    manifest = json.loads((folder / "manifest.json").read_text())
    assert all(bytes_hash((folder / n).read_bytes()) == h for n, h in manifest.items())


def test_an_archive_failure_is_alerted(make_runner, agent):
    runner, ns = make_runner(FakeModel(agent.steps()))
    shutil.rmtree(ns.settings.runs_dir)
    Path(ns.settings.runs_dir).write_text("not a folder")
    run = runner.run()
    assert run.status == "decided"
    assert [m.dedupe_key for m in ns.notifier.sent if m.kind == "alert"] == ["archive-failed"]


def test_holidays_missed_runs_and_a_second_start_the_same_day(make_runner, agent, day):
    day.clock.set("2026-11-01T13:00:00Z")                                # Sunday 1 Nov 2026
    runner, ns = make_runner(FakeModel([]))
    assert runner.run().status == "skipped_holiday" and ns.notifier.sent == []
    day.clock.set("2026-10-27T16:00:00Z")                                # Tue 21:00 PKT
    missed = runner.run()
    assert missed.status == "missed" and "backdated" in missed.reason and runner.run().run_id == missed.run_id
    fake = FakeModel(agent.steps())
    runner.backend = fake
    day.clock.set("2026-10-28T13:00:00Z")
    fresh(day, "2026-10-28T13:00:00Z")
    day.clock.set("2026-10-28T13:00:00Z")
    first = runner.run()
    assert first.status == "decided" and runner.run().run_id == first.run_id == runner.run(kind="retry").run_id
    day.clock.set("2026-10-28T16:30:00Z")                                # a stray timer start at 21:30 PKT
    assert runner.run().run_id == first.run_id and fake.sessions == 1


def test_preflight_refusal_aborts_and_alerts_without_a_session(make_runner, agent, day):
    fake = FakeModel([])
    runner, ns = make_runner(fake, environ={"CLAUDE_CODE_OAUTH_TOKEN": agent.FAKE_TOKEN, "ANTHROPIC_API_KEY": "nope-k"})
    run = runner.run()
    assert run.status == "aborted" and "ANTHROPIC_API_KEY" in run.reason and fake.sessions == 0
    assert "nope-k" not in json.dumps([e.data for e in ns.store.run_events(run.run_id)])
    assert [m.dedupe_key for m in ns.notifier.sent] == ["agent-preflight"] and ns.governor.sessions_today() == 0
    assert make_runner(FakeModel([]), euid=0)[0].run().status == "aborted", "root is refused"


def test_a_broken_record_chain_pauses_new_calls(make_runner, day):
    day.writer.append_state("chain", "verify", {"ok": False, "checked": 10})
    runner, ns = make_runner(FakeModel([]))
    run = runner.run()
    assert run.status == "aborted" and "chain" in run.reason and ns.notifier.sent[0].dedupe_key == "chain-paused"


def test_stale_data_means_no_decision_data(make_runner, day):
    day.clock.set("2026-10-27T14:00:00Z")          # 19:00 PKT: the TT-bar read is 70 min old in counter hours
    fake = FakeModel([])
    runner, ns = make_runner(fake)
    run = runner.run()
    assert run.status == "no_decision_data" and "stale" in run.reason and fake.sessions == 0
    assert ns.notifier.kinds() == ["no_decision"]


def test_the_budget_weekly_use_and_usage_limits(make_runner, agent, day):
    day.writer.append_state("budget", "usage", {"windows": {"seven_day": {
        "status": "allowed_warning", "utilization": 0.9, "resets_at": "2026-10-30T00:00:00Z"}}})
    runner, ns = make_runner(FakeModel([]))
    run = runner.run()
    assert run.status == "no_decision_budget" and "90%" in run.reason and ns.sleeps == []
    day.writer.append_state("budget", "usage", {"windows": {}})
    day.writer.append_state("budget", "limit", {"active": True, "until": "2026-10-28T13:40:00Z", "reason": "x",
                                                "set_at": "2026-10-28T12:00:00Z"})
    fresh(day, "2026-10-28T13:00:00Z")
    fresh(day, "2026-10-28T13:40:00Z")
    day.clock.set("2026-10-28T13:00:00Z")
    runner.backend = fake = FakeModel(agent.steps())
    run = runner.run()                              # Wednesday: the limit resets at 18:40 PKT, so the run waits
    assert ns.sleeps and run.status == "decided" and fake.sessions == 1 and run.as_of > "2026-10-28T13:40:00Z"
    assert statuses(ns)[-2:] == ["no_decision_budget", "decided"]


def test_a_reset_after_2100_skips_the_day_and_one_just_before_starts_no_session_after_2100(make_runner, agent, day):
    day.writer.append_state("budget", "limit", {"active": True, "until": "2026-10-27T17:00:00Z", "reason": "x",
                                                "set_at": "2026-10-27T12:00:00Z"})
    runner, ns = make_runner(FakeModel([]))
    assert runner.run().status == "no_decision_budget" and ns.sleeps == [] and ns.notifier.kinds() == ["no_decision"]
    day.writer.append_state("budget", "limit", {"active": True, "until": "2026-10-28T15:59:45Z", "reason": "x",
                                                "set_at": "2026-10-28T12:00:00Z"})
    fresh(day, "2026-10-28T15:55:00Z")
    day.clock.set("2026-10-28T15:55:00Z")           # 20:55 PKT; the reset at 20:59:45 ends after 21:00 PKT
    runner.backend = fake = FakeModel(agent.steps())
    run = runner.run()
    assert fake.sessions == 0 and ns.sleeps and day.clock.now() >= parse_utc("2026-10-28T16:00:00Z")
    assert run.status == "no_decision_budget" and "21:00" in run.reason and ns.notifier.kinds()[-1] == "no_decision"


def test_a_crash_gets_one_retry_before_2100(make_runner, agent):
    backend = agent.Sequence(FakeModel([FakeStep("ask", {"producer": "prices"})], error_class="crash"),
                             FakeModel(agent.steps()))
    runner, ns = make_runner(backend)
    run = runner.run()
    assert run.status == "decided" and (run.attempt, run.kind, backend.used) == (2, "retry", 2)
    first, second = ns.store.runs()
    assert first.status == "failed" and first.root_run_id != second.root_run_id, "a retry never shares a root"
    assert ns.governor.sessions_today() == 2 and ns.notifier.kinds() == ["daily"]


def test_two_crashes_end_the_day_failed_with_a_message_and_an_alert(make_runner, agent, day):
    backend = agent.Sequence(FakeModel([], error_class="crash"), FakeModel([], error_class="hang"))
    runner, ns = make_runner(backend, session_timeout_seconds=1)
    done: list = []
    worker = threading.Thread(target=lambda: done.append(runner.run()), daemon=True)
    worker.start()
    worker.join(10)
    assert not worker.is_alive(), "the session timeout ends a hung session"
    run = done[0]
    assert run.status == "failed" and run.attempt == 2 and "No retry is possible" in run.reason
    assert ns.notifier.kinds() == ["no_decision", "alert"]
    day.clock.advance(minutes=30)
    assert runner.run(kind="retry").run_id == run.run_id and backend.used == 2   # no third session


def test_a_usage_limit_hit_in_session_waits_then_retries(make_runner, agent, day):
    fresh(day, "2026-10-27T13:30:00Z")
    backend = agent.Sequence(FakeModel([FakeStep("ask", {"producer": "prices"})], error_class="rate_limit",
                                       resets_at="2026-10-27T13:30:00Z"), FakeModel(agent.steps()))
    runner, ns = make_runner(backend)
    run = runner.run()
    assert run.status == "decided" and run.attempt == 2 and ns.sleeps
    assert statuses(ns) == ["no_decision_budget", "decided"]


def test_an_overload_waits_15_minutes_then_retries(make_runner, agent, day):
    """A far reset on an overloaded result (a weekly warning's) is not a usage limit."""
    fresh(day, "2026-10-27T13:15:30Z")
    backend = agent.Sequence(FakeModel([FakeStep("ask", {"producer": "prices"})], error_class="overloaded",
                                       resets_at="2026-10-30T00:00:00Z"), FakeModel(agent.steps()))
    runner, ns = make_runner(backend)
    run = runner.run()
    assert run.status == "decided" and run.attempt == 2 and ns.sleeps == [15 * 60 + 30]
    assert statuses(ns) == ["failed", "decided"]


class BrokenReads(FakeModel):
    """A session whose every ask fails inside the system (a store hiccup)."""

    async def run_session(self, spec, gateway):
        gateway.readers.ask = lambda *a, **k: {}["store hiccup"]
        return await super().run_session(spec, gateway)


def test_an_internal_tool_failure_without_a_call_gets_a_retry(make_runner, agent):
    backend = agent.Sequence(BrokenReads([FakeStep("ask", {"producer": "prices"})]), FakeModel(agent.steps()))
    runner, ns = make_runner(backend)
    run = runner.run()
    assert run.status == "decided" and run.attempt == 2 and statuses(ns) == ["failed", "decided"]


@pytest.mark.parametrize("resets_at,words", [("2026-10-27T16:30:00Z", "No retry is possible today"),   # 21:30 PKT
                                             (None, "no reset time; today is skipped")])
def test_a_usage_limit_resetting_after_2100_or_never_ends_the_day_without_waiting(make_runner, resets_at, words):
    fake = FakeModel([FakeStep("ask", {"producer": "prices"})], error_class="rate_limit", resets_at=resets_at)
    runner, ns = make_runner(fake)
    run = runner.run()
    assert run.status == "no_decision_budget" and words in run.reason
    assert ns.sleeps == [] and fake.sessions == 1


def test_a_login_error_stops_all_runs_until_cleared(make_runner, agent, day):
    fake = FakeModel([], error_class="auth")
    runner, ns = make_runner(fake)
    run = runner.run()
    assert run.status == "aborted" and "setup-token" in run.reason and ns.notifier.kinds() == ["alert"]
    for d in ("2026-10-28", "2026-10-29"):
        fresh(day, f"{d}T12:59:00Z")
    day.clock.set("2026-10-28T13:00:00Z")
    assert runner.run().status == "aborted" and fake.sessions == 1, "still stopped on Wednesday"
    ns.governor.clear_stop_all("token renewed")
    day.clock.set("2026-10-29T13:00:00Z")
    runner.backend = FakeModel(agent.steps())
    assert runner.run().status == "decided"


def test_a_startup_mismatch_ends_the_run_before_any_tool(make_runner):
    fake = FakeModel([FakeStep("ask", {"producer": "prices"})],
                     init={"tools": list(allowed_tool_ids()) + ["Bash"], "apiKeySource": "ANTHROPIC_API_KEY"})
    runner, ns = make_runner(fake)
    run = runner.run()
    assert run.status == "aborted" and runner.last_gateway.calls == []
    start = next(e for e in ns.store.run_events(run.run_id) if e.type == "session_start")
    assert start.data["startup_ok"] is False and {p["field"] for p in start.data["problems"]} == {"tools",
                                                                                                  "apiKeySource"}
    assert ns.notifier.kinds() == ["alert"] and ns.governor.stop_all_in_force()["error_class"] == "startup_check"


def test_three_blocked_tools_end_the_session_no_decision_agent(make_runner):
    runner, ns = make_runner(FakeModel([FakeStep("Bash", {"command": "ls"}), FakeStep("Read", {"file_path": "/etc"}),
                                        FakeStep("WebSearch", {"query": "gold"}), FakeStep("ask", {"producer": "x"})]))
    run = runner.run()
    assert run.status == "no_decision_agent" and "3 blocked" in run.reason and runner.last_gateway.calls == []
    assert [e.data["tool"] for e in ns.store.run_events(run.run_id) if e.type == "refusal"] == ["Bash", "Read",
                                                                                               "WebSearch"]
    assert ns.notifier.kinds() == ["alert", "no_decision"]


@pytest.mark.parametrize("steps, why", [
    ([FakeStep("write_opinion", {"stage": "blind", "output": opinion()}),
      FakeStep("write_opinion", {"stage": "final", "output": opinion()})]
     + [FakeStep("write_prediction", buy_call(target="422500"))] * 3, "two resends"),   # must clear entry + 1,000
    ([FakeStep("ask", {"producer": "prices"})], "ended without a call"),
])
def test_no_decision_agent(make_runner, steps, why):
    runner, ns = make_runner(FakeModel(steps))
    run = runner.run()
    assert run.status == "no_decision_agent" and why in run.reason and ns.notifier.kinds() == ["no_decision"]


def test_an_internal_error_around_the_session_is_recorded(make_runner, monkeypatch):
    monkeypatch.setattr(context, "build_stage1", lambda *a, **k: {}["boom"])
    runner, ns = make_runner(FakeModel([]))
    run = runner.run()
    assert run.status == "failed" and "KeyError" in run.reason and ns.notifier.sent[-1].dedupe_key == "agent-internal"


def test_a_failing_notifier_never_breaks_the_run(make_runner, agent):
    runner, ns = make_runner(FakeModel(agent.steps()))
    ns.notifier.send = lambda msg: {}["outbox full"]
    run = runner.run()
    assert run.status == "decided" and any(e.type == "error" and e.actor == "notifier"
                                           for e in ns.store.run_events(run.run_id))


def test_a_failure_after_the_call_is_stored_still_decides_the_day(make_runner, agent):
    backend = agent.Sequence(FakeModel(agent.steps()), FakeModel(agent.steps()))
    runner, ns = make_runner(backend)
    real, ns.governor.record_result = ns.governor.record_result, lambda result: {}["writer socket hiccup"]
    run = runner.run()
    assert run.status == "decided" and "wrap-up" in run.reason and backend.used == 1
    assert ns.notifier.kinds() == ["alert", "daily"]
    assert (Path(ns.settings.runs_dir) / run.run_id / "transcript.jsonl").is_file(), "archived before the wrap-up"
    ns.governor.record_result = real
    assert runner.run(kind="retry").run_id == run.run_id and backend.used == 1
    assert len(ns.store.records("prediction")) == 1


def test_a_stored_call_blocks_a_retry_and_a_run_left_started_is_closed(make_runner, agent, day):
    backend = agent.Sequence(FakeModel(agent.steps()), FakeModel(agent.steps()))
    runner, ns = make_runner(backend)
    first = runner.run()
    day.writer.append_run(replace(first, status="failed", reason="hand-made"))
    day.clock.advance(minutes=40)
    assert runner.run(kind="retry").run_id == first.run_id, "a stored call is never followed by a session"
    day.writer.append_run(replace(first, status="started", reason=None, finished_at=None))
    assert runner.run(kind="retry").status == "decided" and ns.store.run(first.run_id).status == "decided"
    assert backend.used == 1 and len(ns.store.records("prediction")) == 1


def test_a_run_left_started_without_a_call_is_closed_and_the_retry_rule_applies(make_runner, agent, day):
    runner, ns = make_runner(FakeModel(agent.steps()))
    stuck = runner._new_run("daily", 1, day.clock.now())
    day.writer.append_run(stuck)                    # the 18:00 process died mid-run (OOM, timeout, reboot)
    fresh(day, "2026-10-27T13:40:00Z")
    day.clock.set("2026-10-27T13:40:00Z")
    run = runner.run(kind="retry")
    assert run.status == "decided" and (run.attempt, run.kind) == (2, "retry")
    closed = ns.store.run(stuck.run_id)
    assert closed.status == "failed" and "stopped without finishing" in closed.reason
    assert ns.notifier.sent[0].dedupe_key == "agent-crashed" and ns.notifier.kinds()[-1] == "daily"


class SubSecondClock(FrozenClock):
    """A frozen clock with a fraction of a second, like the system clock."""

    def precise_now(self) -> datetime:
        return self.now() + timedelta(seconds=0.3)


def test_the_runner_waits_out_the_cutoff_second_before_reading(make_runner, day, monkeypatch):
    runner, ns = make_runner(FakeModel([]))
    assert runner.run().status == "no_decision_agent" and ns.sleeps == [], "a test clock never waits"
    clock, order = SubSecondClock("2026-10-28T13:00:00Z"), []
    fresh(day, "2026-10-28T13:00:00Z")
    gate, append = context.data_gate, day.writer.append_run_event
    monkeypatch.setattr(context, "data_gate", lambda *a, **k: order.append("read") or gate(*a, **k))
    monkeypatch.setattr(day.writer, "append_run_event", lambda e: order.append(f"event:{e.type}") or append(e))
    r2 = DailyRunner(settings=ns.settings, clock=clock, backend=FakeModel([]), environ=runner.environ,
                     store=day.reader, writer=day.writer, registries=day.registries, calendar=day.calendar,
                     notifier=ns.notifier, euid=runner.euid, sleep=lambda s: order.append(f"sleep:{s:.2f}") or
                     clock.advance(seconds=s), governor=BudgetGovernor(store=day.reader, writer=day.writer,
                                                                       rules=ns.settings.rules, clock=clock))
    assert r2.run().as_of == "2026-10-28T13:00:00Z"
    # 1 s past the cutoff second, minus the 0.3 s already gone, plus 50 ms; then a writer round trip; then reads
    assert order[0] == "sleep:0.75" and order[1] == "event:trigger" and order.index("read") > 1
