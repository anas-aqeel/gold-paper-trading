"""The fake model: plays scripted tool calls through the same hook and Gateway.dispatch a real session uses, so tests
drive full sessions without a credential, a network or the CLI."""

from __future__ import annotations

import asyncio
import json

import pytest

from goldpaper.agent.fake_model import FakeModel, FakeStep, default_init
from goldpaper.agent.gateway import Gateway, allowed_tool_ids
from goldpaper.agent.runner import PINNED_CLI_VERSION, SessionSpec
from goldpaper.config import EXAMPLE_MODEL_ID
from goldpaper.knowledge.registries import predictor_tools
from goldpaper.records.runlog import RunLog


@pytest.fixture
def setup(run_state, mem_store, frozen_clock, registries, calendar, settings, doubles, tmp_path):
    log = RunLog(run_id=run_state.cutoff.run_id, writer=mem_store, clock=frozen_clock)
    rd = doubles.DoubleReaders(state=run_state, store=mem_store, writer=mem_store, registries=registries,
                               calendar=calendar, clock=frozen_clock)
    wt = doubles.DoubleWriteTools(state=run_state, store=mem_store, writer=mem_store, registries=registries,
                                  calendar=calendar, rules=settings.rules, settings=settings, clock=frozen_clock,
                                  provenance={}, runlog=log)
    briefs = doubles.BriefDoubles()
    g = Gateway(state=run_state, readers=rd, write_tools=wt, runlog=log, tool_specs=predictor_tools(registries),
                reveal=lambda st: briefs.build_stage2(st, mem_store, calendar=calendar, rules=settings.rules,
                                                      clock=frozen_clock))
    spec = SessionSpec(run_id=run_state.cutoff.run_id, prompt="brief", agent_home=settings.agent_home,
                       model=EXAMPLE_MODEL_ID, allowed_tools=allowed_tool_ids(), config_dir=tmp_path / "cfg")
    return g, spec


def play(fake, spec, g):
    return asyncio.run(fake.run_session(spec, g.dispatch, g))


def test_a_full_session_through_the_real_dispatch(setup, steps, run_state, mem_store):
    g, spec = setup
    fake = FakeModel(steps())
    res = play(fake, spec, g)
    assert res.ok and res.error_class is None and res.num_turns == 11 and res.model == EXAMPLE_MODEL_ID
    assert res.claude_code_version == PINNED_CLI_VERSION and res.session_id.startswith("fake-session-")
    assert run_state.prediction_id and run_state.final_report_id and run_state.blind_receipt_id
    skills = [a for a in fake.answers if "skill" in a]
    assert [s["skill"] for s in skills] == ["read-prices", "sort-news", "form-view", "self-check", "write-call"]
    assert all(s["loaded"] and s["chars"] > 200 for s in skills)
    assert len(g.calls) == 6 and fake.denied == [] and fake.expect_failures == []
    lines = [json.loads(x) for x in (spec.config_dir / "goldpaper-transcript.jsonl").read_text().splitlines()]
    assert lines[0]["kind"] == "SystemMessage" and lines[-1]["kind"] == "ResultMessage"
    assert res.transcript_path == str(spec.config_dir / "goldpaper-transcript.jsonl")


def test_input_from_builds_inputs_from_earlier_answers(setup):
    g, spec = setup
    fake = FakeModel([FakeStep("ask", {"producer": "news"}),
                      FakeStep("get_report", input_from=lambda ans: {"report_id": ans[0]["digest"]["report_id"]})])
    play(fake, spec, g)
    assert g.readers.calls[-1][0] == "get_report" and g.readers.calls[-1][1] == fake.answers[0]["digest"]["report_id"]


def test_disallowed_tools_go_through_the_hook_and_three_end_the_session(setup, run_state):
    g, spec = setup
    fake = FakeModel([FakeStep("Bash", {"command": "ls"}), FakeStep("ask", {"producer": "prices"}),
                      FakeStep("WebFetch", {"url": "x"}), FakeStep("mcp__evil__order", {}),
                      FakeStep("ask", {"producer": "news"})])
    res = play(fake, spec, g)
    assert res.error_class == "guardrail" and not res.ok and res.blocked_tool_attempts == 3
    assert fake.denied == ["Bash", "WebFetch", "mcp__evil__order"]
    assert run_state.blocked_tools == 3 and len(g.calls) == 1          # the last step never ran


def test_max_turns_ends_the_session(setup, settings):
    g, spec = setup
    from dataclasses import replace
    fake = FakeModel([FakeStep("ask", {"producer": "prices"})] * 5)
    res = play(fake, replace(spec, max_turns=3), g)
    assert res.error_class == "max_turns" and res.num_turns == 3 and len(g.calls) == 3


def test_startup_check_failure_stops_before_any_tool(setup, run_state):
    g, spec = setup
    from dataclasses import replace
    seen = []

    def on_init(init):
        seen.append(init)
        return ["mismatch"] if "Bash" in init["tools"] else []
    fake = FakeModel([FakeStep("ask", {"producer": "prices"})], init={"tools": list(allowed_tool_ids()) + ["Bash"]})
    res = play(fake, replace(spec, on_init=on_init), g)
    assert res.error_class == "startup_check" and g.calls == [] and seen[0]["apiKeySource"] == "none"


def test_error_classes_crash_and_rate_limits(setup):
    g, spec = setup
    from dataclasses import replace
    assert play(FakeModel([], error_class="auth"), spec, g).error_class == "auth"
    r = play(FakeModel([], error_class="rate_limit", resets_at="2026-10-27T14:10:00Z"), spec, g)
    assert r.resets_at == "2026-10-27T14:10:00Z"
    with pytest.raises(RuntimeError):
        play(FakeModel([], error_class="crash"), spec, g)
    got = []
    play(FakeModel([], rate_limits=[{"status": "allowed_warning"}]), replace(spec, on_rate_limit=got.append), g)
    assert got == [{"status": "allowed_warning"}]


def test_failed_expectations_are_recorded_and_raised(setup):
    g, spec = setup

    def never(answer):
        raise AssertionError("nope")
    fake = FakeModel([FakeStep("ask", {"producer": "prices"}, expect=never)])
    with pytest.raises(AssertionError):
        play(fake, spec, g)
    assert fake.expect_failures == ["step 1 (ask): nope"]


def test_default_init_matches_the_sdk_init_shape(setup):
    _, spec = setup
    init = default_init(spec, "s")
    from claude_agent_sdk import SystemInitData
    assert set(SystemInitData.__required_keys__) <= set(init)
