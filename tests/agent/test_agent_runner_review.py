"""Regression tests for the review findings on the daily runner: exactly one call per trading day after a wrap-up
failure (2, 18), a run left 'started' by a dead runner (17), the cutoff barrier against the writer (20) and no session
after 21:00 PKT after a usage-reset wait (30)."""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta

from goldpaper.agent.fake_model import FakeModel, FakeStep
from goldpaper.timeutil import FrozenClock, parse_utc


def runs_of(store):
    return store.runs()


# ------------------------------------------------------------------ findings 2 and 18: one call per trading day

def test_a_failure_after_the_call_is_stored_still_decides_the_day(make_runner, steps, mem_store, doubles):
    """record_result raises once after the call is stored: the run is 'decided' (never 'failed'), the daily message
    goes out, and a later retry starts no second session (no second call)."""
    backend = doubles.SequenceBackend([FakeModel(steps()), FakeModel(steps())])
    runner, ns = make_runner(backend)
    real = ns.governor.record_result
    calls = {"n": 0}

    def flaky(result):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("writer socket hiccup")
        return real(result)

    ns.governor.record_result = flaky
    run = runner.run()
    assert run.status == "decided" and "wrap-up" in run.reason and backend.used == 1
    assert "daily" in ns.compose.kinds() and "alert" in ns.compose.kinds()
    assert len(mem_store.records("prediction")) == 1
    again = runner.run(kind="retry")
    assert again.run_id == run.run_id and backend.used == 1
    assert len(mem_store.records("prediction")) == 1


def test_a_retry_never_starts_when_a_call_is_stored_for_the_day(make_runner, steps, mem_store, doubles,
                                                                 frozen_clock):
    """Even if the latest run of the day says 'failed', a stored call for that Karachi date blocks a new session."""
    runner, ns = make_runner(doubles.SequenceBackend([FakeModel(steps()), FakeModel(steps())]))
    first = runner.run()
    assert first.status == "decided"
    mem_store.append_run(dataclasses.replace(first, status="failed", reason="hand-made"))
    frozen_clock.advance(minutes=40)
    again = runner.run(kind="retry")
    assert again.run_id == first.run_id and len(mem_store.records("prediction")) == 1


# ------------------------------------------------------------------ finding 17: a run left 'started'

def test_a_run_left_started_is_closed_and_the_retry_rule_applies(make_runner, steps, mem_store, frozen_clock,
                                                                 doubles):
    runner, ns = make_runner(doubles.SequenceBackend([FakeModel(steps())]))
    stuck = runner._new_run("daily", 1, frozen_clock.now())
    mem_store.append_run(stuck)                     # the 18:00 process died mid-run (OOM, timeout, reboot)
    frozen_clock.advance(minutes=40)
    run = runner.run(kind="retry")
    assert run.status == "decided" and run.attempt == 2 and run.kind == "retry"
    closed = mem_store.run(stuck.run_id)
    assert closed.status == "failed" and "stopped without finishing" in closed.reason
    assert ns.compose.kinds()[0] == "alert" and "daily" in ns.compose.kinds()
    assert ns.governor.sessions_today() == 1


def test_a_run_left_started_after_its_call_is_closed_as_decided(make_runner, steps, mem_store, frozen_clock,
                                                                doubles):
    runner, ns = make_runner(doubles.SequenceBackend([FakeModel(steps()), FakeModel(steps())]))
    first = runner.run()
    assert first.status == "decided"
    mem_store.append_run(dataclasses.replace(first, status="started", reason=None, finished_at=None))
    frozen_clock.advance(minutes=40)
    run = runner.run(kind="retry")
    assert run.run_id == first.run_id and run.status == "decided"
    assert len(mem_store.records("prediction")) == 1


# ------------------------------------------------------------------ finding 20: the cutoff barrier

class SubSecondClock(FrozenClock):
    """A frozen clock with a fraction of a second, like the system clock."""

    def __init__(self, at: str, fraction: float):
        super().__init__(at)
        self.fraction = fraction

    def precise_now(self) -> datetime:
        return self.now() + timedelta(seconds=self.fraction)


def test_the_runner_waits_out_the_cutoff_second_before_reading(settings, registries, calendar, doubles, steps):
    from goldpaper.agent.budget import BudgetGovernor
    from goldpaper.agent.runner import DailyRunner, RunnerParts
    from goldpaper.knowledge.context import store_pack
    clock = SubSecondClock("2026-10-27T13:00:00Z", 0.3)
    store = doubles.MemoryStore(clock)
    order: list[str] = []
    briefs = doubles.BriefDoubles()
    gate = briefs.data_gate

    def data_gate(*a, **k):
        order.append("read")
        return gate(*a, **k)

    real_event = store.append_run_event

    def append_run_event(event):
        order.append(f"event:{event.type}")
        return real_event(event)

    store.append_run_event = append_run_event

    def sleep(seconds):
        order.append(f"sleep:{seconds:.2f}")
        clock.advance(seconds=seconds)

    parts = RunnerParts(data_gate=data_gate, build_stage1=briefs.build_stage1, build_stage2=briefs.build_stage2,
                        store_pack=store_pack, readers=doubles.DoubleReaders, write_tools=doubles.DoubleWriteTools,
                        compose=doubles.ComposeDouble(), scoreboard_lines=lambda *a: [], resolved=lambda *a: [])
    runner = DailyRunner(settings=settings, clock=clock, backend=FakeModel(steps()),
                         environ={"CLAUDE_CODE_OAUTH_TOKEN": doubles.FAKE_TOKEN}, store=store, writer=store,
                         registries=registries, calendar=calendar, notifier=doubles.CollectingNotifier(),
                         governor=BudgetGovernor(store=store, writer=store, rules=settings.rules, clock=clock),
                         parts=parts, sleep=sleep, euid=1000)
    run = runner.run()
    assert run.as_of == "2026-10-27T13:00:00Z"
    # 1 s past the cutoff second, minus the 0.3 s already gone, plus 50 ms; then a writer round trip; then reads
    assert order[0] == "sleep:0.75" and order[1] == "event:trigger" and order.index("read") > 1


def test_a_test_clock_never_waits(make_runner, steps):
    runner, ns = make_runner(FakeModel(steps()))
    assert runner.run().status == "decided" and ns.sleeps == []


# ------------------------------------------------------------------ finding 30: no session after 21:00 PKT

def test_a_reset_just_before_2100_starts_no_session_after_2100(make_runner, steps, mem_store, frozen_clock):
    frozen_clock.set("2026-10-27T15:55:00Z")         # 20:55 PKT
    mem_store.append_state("budget", "limit", {"active": True, "until": "2026-10-27T15:59:45Z", "reason": "x",
                                               "set_at": "2026-10-27T12:00:00Z"})
    fake = FakeModel(steps())
    runner, ns = make_runner(fake)
    run = runner.run()
    assert fake.sessions == 0 and ns.sleeps                        # it waited for the reset at 20:59:45 ...
    assert frozen_clock.now() >= parse_utc("2026-10-27T16:00:00Z")  # ... which ended after 21:00 PKT
    assert run.status == "no_decision_budget" and "21:00" in run.reason
    assert ns.compose.kinds() == ["no_decision"]
    assert [r.status for r in runs_of(mem_store)] == ["no_decision_budget"]
