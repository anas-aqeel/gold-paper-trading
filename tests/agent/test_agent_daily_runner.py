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

from kfixtures import RUN_AT, decide, reasoning, shift, stage_events, view


def fresh(store, at):
    """The collection at the start of the run at `at`: prices read and stored then; the clock goes back to RUN_AT."""
    store.prices(at, world_at=at)
    store.at(RUN_AT)


def events(ns, run):
    return [e.type for e in ns.store.run_events(run.run_id)]


def statuses(ns):
    return [r.status for r in ns.store.runs()]


def run_of(ns, run_id):
    return next(r for r in ns.store.runs() if r.run_id == run_id)


def test_a_decided_day(make_runner, agent, reference, settings):
    fake = FakeModel(agent.steps())
    runner, ns = make_runner(fake, max_turns=25, session_timeout_seconds=900)
    runner.settings = replace(runner.settings, effort="max")
    (old := Path(settings.packs_dir) / "sha256-old").write_text("a brief quoting news")
    os.utime(old, (t := parse_utc(RUN_AT).timestamp() - 91 * 86400, t))
    run = runner.run()
    assert fake.expect_failures == [] and run.status == "decided" and (run.attempt, run.kind) == (1, "daily")
    spec = runner.last_spec
    assert (spec.max_turns, spec.timeout_seconds, spec.effort) == (25, 900, "max"), "Rules and Settings"
    assert run.session_id == f"fake-session-{run.run_id}" and run.model == "example-model-id"
    assert run.as_of == RUN_AT == run.scheduled_for and run.registry_stamp is not None
    t = events(ns, run)
    assert t[:5] == ["trigger", "precheck", "precheck", "precheck", "context"]
    assert t.index("session_start") < t.index("blind_view") < t.index("reveal") < t.index("reasoning") < \
        t.index("decision") < t.index("session_end")
    g = runner.last_gateway
    assert reference.stage_problems(stage_events(g.runlog), g.state.gate_run()) == []
    assert ns.governor.sessions_today() == 1 and ns.notifier.kinds() == ["run"]
    d = ns.store.record(g.state.decision_id).body   # provenance as the runtime reported it at write time
    assert d["provenance"]["session_id"] == run.session_id and d["provenance"]["model"] == "example-model-id"
    assert d["provenance"]["policy_hash"].startswith("sha256:")
    assert "- Cash: Rs 1,000,000\n- Tolas held: 0\n" in g.stage2_text, "stage 2: the portfolio before this decision"
    assert "- Cash: Rs 151,688\n- Tolas held: 2 (average cost Rs 424,156 a tola)" in ns.notifier.sent[0].text
    assert "\nReasoning:\n- up, kept: (Illustrative) The TT-bar ends up as world gold moves.\n" in \
        ns.notifier.sent[0].text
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
        "ask", "ask", "write_opinion", "write_reasoning", "write_decision"]
    manifest = json.loads((folder / "manifest.json").read_text())
    assert all(bytes_hash((folder / n).read_bytes()) == h for n, h in manifest.items())


def test_an_archive_failure_is_alerted(make_runner, agent):
    runner, ns = make_runner(FakeModel(agent.steps()))
    shutil.rmtree(ns.settings.runs_dir)
    Path(ns.settings.runs_dir).write_text("not a folder")
    run = runner.run()
    assert run.status == "decided"
    assert [m.dedupe_key for m in ns.notifier.sent if m.kind == "alert"] == ["archive-failed"]


def test_two_runs_a_day_one_per_slot_and_holidays_skipped(make_runner, agent, day):
    day.clock.set("2026-11-01T07:00:00Z")                                # Sunday 1 Nov 2026, 12:00 PKT
    runner, ns = make_runner(FakeModel([]))
    skipped = runner.run()
    assert skipped.status == "skipped_holiday" and skipped.scheduled_for == "2026-11-01T07:00:00Z"
    assert ns.notifier.sent == [] and runner.run().run_id == skipped.run_id
    runner.backend = fake = agent.Sequence(FakeModel(agent.steps()), FakeModel(agent.steps(decide("HOLD"))))
    runs = []
    for slot in ("2026-10-28T07:00:00Z", "2026-10-28T13:00:00Z"):         # Wed 12:00 and 18:00 PKT
        fresh(day, slot)
        day.clock.set(shift(slot, minutes=4))
        runs.append(runner.run())
        assert runs[-1].status == "decided" and runs[-1].scheduled_for == slot and runner.run() == runs[-1]
    day.clock.set("2026-10-28T18:59:00Z")                                # a stray start at 23:59 PKT: the same slot
    assert runner.run() == runs[-1] and fake.used == 2 and ns.governor.sessions_today() == 2
    assert [m.dedupe_key for m in ns.notifier.sent] == [f"run:{r.scheduled_for}" for r in runs]
    day.clock.set("2026-10-29T06:00:00Z")                                # 11:00 PKT: still Wednesday's 18:00 slot
    assert runner.run() == runs[-1]


def test_preflight_refusal_aborts_and_alerts_without_a_session(make_runner, agent, day):
    fake = FakeModel([])
    runner, ns = make_runner(fake, environ={"CLAUDE_CODE_OAUTH_TOKEN": agent.FAKE_TOKEN, "ANTHROPIC_API_KEY": "nope-k"})
    run = runner.run()
    assert run.status == "aborted" and "ANTHROPIC_API_KEY" in run.reason and fake.sessions == 0
    assert "nope-k" not in json.dumps([e.data for e in ns.store.run_events(run.run_id)])
    assert [m.dedupe_key for m in ns.notifier.sent] == ["agent-preflight"] and ns.governor.sessions_today() == 0
    assert make_runner(FakeModel([]), euid=0)[0].run().status == "aborted", "root is refused"


def test_a_broken_record_chain_pauses_new_decisions(make_runner, day):
    day.writer.append_state("chain", "verify", {"ok": False, "checked": 10})
    runner, ns = make_runner(FakeModel([]))
    run = runner.run()
    assert run.status == "aborted" and "chain" in run.reason and ns.notifier.sent[0].dedupe_key == "chain-paused"


def test_prices_this_runs_collection_did_not_read_mean_no_decision_data(make_runner, day):
    day.clock.set("2026-10-28T07:05:00Z")          # Wed 12:05 PKT: the last TT-bar reading is Tuesday's 18:00
    fake = FakeModel([])
    runner, ns = make_runner(fake)
    run = runner.run()
    assert run.status == "no_decision_data" and "not read by this run's collection" in run.reason
    assert fake.sessions == 0 and ns.notifier.kinds() == ["no_decision"]


def test_the_budget_weekly_use_and_a_usage_limit_skip_the_run_without_waiting(make_runner, agent, day):
    day.writer.append_state("budget", "usage", {"windows": {"seven_day": {
        "status": "allowed_warning", "utilization": 0.9, "resets_at": "2026-10-30T00:00:00Z"}}})
    runner, ns = make_runner(FakeModel([]))
    run = runner.run()
    assert run.status == "no_decision_budget" and "90%" in run.reason and ns.sleeps == []
    day.writer.append_state("budget", "usage", {"windows": {}})
    day.writer.append_state("budget", "limit", {"active": True, "until": "2026-10-28T07:40:00Z", "reason": "x",
                                                "set_at": "2026-10-28T06:00:00Z"})
    runner.backend = fake = FakeModel(agent.steps())
    for slot in ("2026-10-28T07:00:00Z", "2026-10-28T13:00:00Z"):       # the limit resets at 12:40 PKT
        fresh(day, slot)
        day.clock.set(slot)
        run = runner.run()
    assert statuses(ns) == ["no_decision_budget", "no_decision_budget", "decided"]
    assert ns.sleeps == [] and fake.sessions == 1 and ns.notifier.kinds() == ["no_decision", "no_decision", "run"]


class BrokenReads(FakeModel):
    """A session whose every ask fails inside the system (a store hiccup)."""

    async def run_session(self, spec, gateway):
        gateway.readers.ask = lambda *a, **k: {}["store hiccup"]
        return await super().run_session(spec, gateway)


def retry_later(runner, day, minutes=30):
    """The unit starts the run again 30 min after a failed first attempt (exit 75)."""
    day.clock.advance(minutes=minutes)
    return runner.run()


@pytest.mark.parametrize("first", [FakeModel([FakeStep("ask", {"producer": "prices"})], error_class="crash"),
                                   FakeModel([FakeStep("ask", {"producer": "prices"})], error_class="overloaded",
                                             resets_at="2026-10-30T00:00:00Z"),   # a weekly warning's reset
                                   BrokenReads([FakeStep("ask", {"producer": "prices"})])])
def test_a_failed_first_attempt_is_retried_once_when_started_again(make_runner, agent, day, first):
    backend = agent.Sequence(first, FakeModel(agent.steps()))
    runner, ns = make_runner(backend)
    failed = runner.run()
    assert (failed.status, failed.attempt, backend.used, ns.notifier.kinds(), ns.sleeps) == ("failed", 1, 1, [], [])
    run = retry_later(runner, day)
    assert run.status == "decided" and (run.attempt, run.kind, run.scheduled_for) == (2, "daily", RUN_AT)
    assert run.root_run_id != failed.root_run_id, "a retry never shares a root"
    assert ns.governor.sessions_today() == 2 and ns.notifier.kinds() == ["run"]
    assert retry_later(runner, day) == run and backend.used == 2


def test_two_failed_attempts_end_the_run_with_a_message_and_an_alert(make_runner, agent, day):
    backend = agent.Sequence(FakeModel([], error_class="crash"), FakeModel([], error_class="hang"))
    runner, ns = make_runner(backend, session_timeout_seconds=1)
    assert runner.run().attempt == 1
    day.clock.advance(minutes=30)
    done: list = []
    worker = threading.Thread(target=lambda: done.append(runner.run()), daemon=True)
    worker.start()
    worker.join(10)
    assert not worker.is_alive(), "the session timeout ends a hung session"
    run = done[0]
    assert run.status == "failed" and run.attempt == 2 and "No retry is left" in run.reason
    assert ns.notifier.kinds() == ["no_decision", "alert"] and "run: no decision (failed)." in ns.notifier.sent[0].text
    assert retry_later(runner, day) == run and backend.used == 2   # no third session


@pytest.mark.parametrize("resets_at,words", [("2026-10-27T16:30:00Z", "until 27 Oct 2026, 21:30 PKT"),
                                             (None, "Claude usage limit reached; this run is skipped")])
def test_a_usage_limit_hit_in_session_ends_the_run_with_no_retry(make_runner, day, resets_at, words):
    fake = FakeModel([FakeStep("ask", {"producer": "prices"})], error_class="rate_limit", resets_at=resets_at)
    runner, ns = make_runner(fake)
    run = runner.run()
    assert run.status == "no_decision_budget" and words in run.reason and ns.notifier.kinds() == ["no_decision"]
    assert ns.notifier.sent[0].text.startswith("Tue 27 Oct 2026, 18:00 run: no decision (usage budget).")
    assert ns.sleeps == [] and retry_later(runner, day) == run and fake.sessions == 1


def test_a_login_error_stops_all_runs_until_cleared(make_runner, agent, day):
    fake = FakeModel([], error_class="auth")
    runner, ns = make_runner(fake)
    run = runner.run()
    assert run.status == "aborted" and "setup-token" in run.reason and ns.notifier.kinds() == ["alert"]
    for d in ("2026-10-28", "2026-10-29"):
        fresh(day, f"{d}T13:00:00Z")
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
    ([FakeStep("write_opinion", view()), FakeStep("write_reasoning", reasoning)]
     + [FakeStep("write_decision", decide("BUY", 3))] * 3, "two resends (write_decision)"),   # more than the cash
    ([FakeStep("write_opinion", view())] + [FakeStep("write_reasoning", lambda st: reasoning(st, directions=(
        "up", "flat", "up")))] * 3, "two resends (write_reasoning)"),   # no down scenario
    ([FakeStep("ask", {"producer": "prices"})], "ended without a decision"),
])
def test_no_decision_agent(make_runner, steps, why):
    runner, ns = make_runner(FakeModel(steps))
    run = runner.run()
    assert run.status == "no_decision_agent" and why in run.reason and ns.notifier.kinds() == ["no_decision"]


@pytest.mark.parametrize("where", ["data_gate", "build_stage1"])   # a store read error before or around the session
def test_an_internal_error_before_or_around_the_session_is_recorded_and_retried(make_runner, agent, day, monkeypatch,
                                                                                where):
    real = getattr(context, where)
    monkeypatch.setattr(context, where, lambda *a, **k: {}["boom"])
    runner, ns = make_runner(FakeModel(agent.steps()))
    run = runner.run()
    assert (run.status, run.attempt) == ("failed", 1) and "KeyError" in run.reason
    assert ns.notifier.sent[-1].dedupe_key == "agent-internal"
    monkeypatch.setattr(context, where, real)
    assert (retry_later(runner, day).status, runner.run().attempt) == ("decided", 2)


def test_a_failing_notifier_never_breaks_the_run(make_runner, agent):
    runner, ns = make_runner(FakeModel(agent.steps()))
    ns.notifier.send = lambda msg: {}["outbox full"]
    run = runner.run()
    assert run.status == "decided" and any(e.type == "error" and e.actor == "notifier"
                                           for e in ns.store.run_events(run.run_id))


def test_a_failure_after_the_decision_is_stored_still_decides_the_run(make_runner, agent):
    backend = agent.Sequence(FakeModel(agent.steps()), FakeModel(agent.steps()))
    runner, ns = make_runner(backend)
    real, ns.governor.record_result = ns.governor.record_result, lambda result: {}["writer socket hiccup"]
    run = runner.run()
    assert run.status == "decided" and "wrap-up" in run.reason and backend.used == 1
    assert ns.notifier.kinds() == ["alert", "run"]
    assert (Path(ns.settings.runs_dir) / run.run_id / "transcript.jsonl").is_file(), "archived before the wrap-up"
    ns.governor.record_result = real
    assert runner.run() == run and backend.used == 1
    assert len(ns.store.records("decision")) == 1


def test_a_stored_decision_blocks_a_retry_and_a_run_left_started_is_closed(make_runner, agent, day):
    backend = agent.Sequence(FakeModel(agent.steps()), FakeModel(agent.steps()))
    runner, ns = make_runner(backend)
    first = runner.run()
    day.writer.append_run(replace(first, status="failed", reason="hand-made"))
    day.clock.advance(minutes=40)
    assert runner.run().run_id == first.run_id, "a stored decision is never followed by a session"
    day.writer.append_run(replace(first, status="started", reason=None, finished_at=None))
    assert runner.run().status == "decided" and run_of(ns, first.run_id).status == "decided"
    assert backend.used == 1 and len(ns.store.records("decision")) == 1


def test_a_run_left_started_without_a_decision_is_closed_and_the_retry_rule_applies(make_runner, agent, day):
    runner, ns = make_runner(FakeModel(agent.steps()))
    noon = runner._new_run("2026-10-27T07:00:00Z", 2, parse_utc("2026-10-27T07:30:00Z"))
    stuck = runner._new_run(RUN_AT, 1, day.clock.now())
    day.writer.append_run(noon)                     # the 12:00 retry died (OOM, timeout): no retry is left
    day.writer.append_run(stuck)                    # the 18:00 process died mid-run (OOM, timeout): restarted later
    day.clock.set("2026-10-27T13:40:00Z")
    run = runner.run()
    assert run.status == "decided" and (run.attempt, run.kind, run.scheduled_for) == (2, "daily", RUN_AT)
    for r in (noon, stuck):
        closed = run_of(ns, r.run_id)
        assert closed.status == "failed" and "stopped without finishing" in closed.reason
    assert [m.dedupe_key for m in ns.notifier.sent] == ["agent-crashed", "no_decision:2026-10-27T07:00:00Z",
                                                        "agent-crashed", f"run:{RUN_AT}"]
    assert ns.notifier.sent[1].text.startswith("Tue 27 Oct 2026, 12:00 run: no decision (failed).\nWhy: The runner")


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
