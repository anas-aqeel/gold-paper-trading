from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest
from claude_agent_sdk import (AssistantMessage, CLINotFoundError, ProcessError, RateLimitEvent, RateLimitInfo,
                              ResultMessage, SystemMessage, TextBlock, ToolResultBlock, ToolUseBlock, UserMessage)
from claude_agent_sdk._internal.sdk_mcp_bridge import SdkMcpBridge

from goldpaper.agent.fake_model import default_init
from goldpaper.agent.runner import PINNED_CLI_VERSION, SdkBackend, SessionSpec, allowed_tools, startup_check
from goldpaper.config import EXAMPLE_MODEL_ID

from kfixtures import brief, make_rig

WARN = RateLimitEvent(rate_limit_info=RateLimitInfo(status="allowed_warning", rate_limit_type="seven_day",
                                                    utilization=0.82, resets_at=1793500000), uuid="u1", session_id="s")
MCP_INIT = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "cli", "version": "0"}}}


@pytest.fixture
def setup(kstore, settings, tmp_path):
    kstore.prices()
    kstore.fetches()
    rig = make_rig(kstore, settings)
    brief(rig)
    messages = []
    spec = SessionSpec(run_id=rig.state.cutoff.run_id, session="predictor_1", prompt="brief",
                       agent_home=settings.agent_home / "predictor",
                       model=EXAMPLE_MODEL_ID, allowed_tools=allowed_tools("predictor_1"), config_dir=tmp_path / "cfg",
                       on_message=lambda kind, summary: messages.append((kind, dict(summary))))
    return rig.gateway, spec, messages


def result(sid="sess-1", **kw):
    base = dict(subtype="success", duration_ms=10, duration_api_ms=5, is_error=False, num_turns=4, session_id=sid,
                total_cost_usd=0.12, usage={"input_tokens": 1000, "output_tokens": 200},
                model_usage={"m": {"inputTokens": 1000}})
    base.update(kw)
    return ResultMessage(**base)


class FakeCli:
    """Plays a script the way the CLI would: messages on the stream, PreToolUse through the SDK hook, gold tools
    through the in-process MCP server, web tools answered then PostToolUse. Records what happened, and whether the
    stream was closed early."""

    def __init__(self, script, *, init=None, effort=None):
        self.script = script
        self.init = init
        self.effort = effort      # the effort the CLI reports in each hook input
        self.closed = False
        self.options = None
        self.tool_results = []
        self.hook_outputs = []

    def __call__(self, *, prompt, options):
        self.options = options
        return self._run(prompt, options)

    async def _run(self, prompt, options):
        hook = options.hooks["PreToolUse"][0].hooks[0]
        (role,) = options.mcp_servers
        bridge = SdkMcpBridge(role, options.mcp_servers[role]["instance"])
        await bridge.handle(MCP_INIT)
        n = 0
        try:
            for step in self.script:
                kind = step[0]
                if kind == "init":
                    yield SystemMessage(subtype="init", data=self.init)
                elif kind == "tool":
                    n += 1
                    _, name, tool_input = step
                    yield AssistantMessage(content=[ToolUseBlock(id=f"t{n}", name=name, input=tool_input)],
                                           model=EXAMPLE_MODEL_ID)
                    if name != "Skill" and name not in (self.init or {}).get("tools", ()):
                        # the real CLI: a tool the session does not offer is answered before any hook runs
                        yield UserMessage(content=[ToolResultBlock(tool_use_id=f"t{n}", is_error=True,
                                                                   content=f"No such tool available: {name}")])
                        continue
                    out = await hook({"hook_event_name": "PreToolUse", "tool_name": name, "tool_input": tool_input,
                                      "tool_use_id": f"t{n}", "session_id": "sess-1", "transcript_path": "",
                                      "cwd": options.cwd} | ({"effort": {"level": self.effort}} if self.effort else {}),
                                     f"t{n}", {"signal": None})
                    self.hook_outputs.append(out)
                    if (out.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny":
                        yield UserMessage(content=[ToolResultBlock(tool_use_id=f"t{n}", content="denied",
                                                                   is_error=True)])
                        if out.get("continue_") is False:
                            yield result(subtype="success", num_turns=n, stop_reason="hook_stopped")
                            return
                        continue
                    if name in ("WebSearch", "WebFetch"):    # the CLI runs it, then the post hook sees it
                        response = {"query": tool_input.get("query"), "results": [], "durationSeconds": 1}
                        await options.hooks["PostToolUse"][0].hooks[0](
                            {"hook_event_name": "PostToolUse", "tool_name": name, "tool_input": tool_input,
                             "tool_response": response, "tool_use_id": f"t{n}"}, f"t{n}", {"signal": None})
                        yield UserMessage(content=[ToolResultBlock(tool_use_id=f"t{n}", content=str(response))])
                        continue
                    if not name.startswith("mcp__"):   # a built-in (Skill): the CLI runs it itself
                        yield UserMessage(content=[ToolResultBlock(tool_use_id=f"t{n}", content="skill loaded")])
                        continue
                    r = await bridge.handle({"jsonrpc": "2.0", "id": n, "method": "tools/call",
                                             "params": {"name": name.split("__")[-1], "arguments": tool_input}})
                    self.tool_results.append(r["result"])
                    yield UserMessage(content=[ToolResultBlock(tool_use_id=f"t{n}", content=r["result"]["content"],
                                                               is_error=r["result"]["isError"])])
                elif kind == "say":
                    yield AssistantMessage(content=[TextBlock(text=step[1])], model=EXAMPLE_MODEL_ID)
                elif kind == "msg":
                    yield step[1]
                elif kind == "raise":
                    raise step[1]
        finally:
            self.closed = True
            await bridge.aclose()


def run(backend, spec, g):
    return asyncio.run(backend.run_session(spec, g))


def test_the_init_event_has_the_sdk_shape(setup):
    from claude_agent_sdk import SystemInitData
    assert set(SystemInitData.__required_keys__) <= set(default_init(setup[1], "s"))


def test_a_clean_session(setup):
    g, spec, messages = setup
    cli = FakeCli([("init",), ("tool", "Skill", {"skill": "research"}),
                   ("tool", "mcp__predictor__ask", {"producer": "prices"}),
                   ("tool", "WebSearch", {"query": "gold price trend"}),
                   ("say", "Done."), ("msg", result())], init=default_init(spec, "sess-1"))
    b = SdkBackend(query_fn=cli)
    res = run(b, spec, g)
    assert res.ok and res.error_class is None and res.session_id == "sess-1" and res.num_turns == 4
    assert res.claude_code_version == PINNED_CLI_VERSION and res.model == EXAMPLE_MODEL_ID
    assert res.usage == {"input_tokens": 1000, "output_tokens": 200} and res.total_cost_usd == 0.12
    assert set(res.tools_seen) == set(allowed_tools("predictor_1"))
    assert [(w["tool"], w["input"]) for w in g.state.web] == [("WebSearch", "gold price trend")]
    assert [e.data["input"] for e in g.runlog.events if e.type == "web"] == ["gold price trend"]
    assert [k for k, _ in messages] == ["system", "assistant", "user", "assistant", "user", "assistant", "user",
                                        "assistant", "result"]
    assert messages[3][1]["tools"] == ["mcp__predictor__ask"]
    lines = [json.loads(x) for x in (spec.config_dir / "goldpaper-transcript.jsonl").read_text().splitlines()]
    assert lines[0]["kind"] == "SystemMessage" and lines[-1]["kind"] == "ResultMessage"
    assert cli.options.verbatim_prompts is True and cli.options.permission_mode == "dontAsk"


def test_a_call_the_cli_refused_for_its_input_reaches_the_gateway_with_its_agent_call(setup, monkeypatch):
    """The CLI answers an input that fails the tool's schema with InputValidationError before any hook runs: the
    message stream is the one place it shows, with the sub-agent's Agent call as the parent."""
    g, spec, messages = setup
    refused = []
    monkeypatch.setattr(g, "input_refused", lambda tool, parent: refused.append((tool, parent)))
    use = ToolUseBlock(id="s1", name="mcp__predictor__write_report", input={"summary": 1})
    cli = FakeCli([("init",), ("msg", AssistantMessage(content=[use], model=EXAMPLE_MODEL_ID, parent_tool_use_id="a1")),
                   ("msg", UserMessage(content=[ToolResultBlock(tool_use_id="s1", is_error=True, content=(
                       "<tool_use_error>InputValidationError: summary: expected string</tool_use_error>"))],
                                       parent_tool_use_id="a1")), ("msg", result())],
                  init=default_init(spec, "sess-1"))
    assert run(SdkBackend(query_fn=cli), spec, g).ok
    assert refused == [("mcp__predictor__write_report", "a1")]
    assert [s.get("parent") for k, s in messages if k in ("assistant", "user")] == ["a1", "a1"], "under its pass"


def test_on_init_replaces_the_default_check_and_a_mismatch_ends_the_session(setup):
    g, spec, _ = setup
    init = default_init(spec, "sess-1") | {"tools": list(allowed_tools("predictor_1")) + ["Bash"]}
    cli = FakeCli([("init",), ("tool", "mcp__predictor__ask", {"producer": "prices"}), ("msg", result())], init=init)
    res = run(SdkBackend(query_fn=cli), spec, g)
    assert res.error_class == "startup_check" and cli.closed and cli.tool_results == [] and g.calls == []
    seen = []
    spec2 = replace(spec, on_init=lambda i: seen.append(i) or startup_check(i, spec))
    cli = FakeCli([("init",), ("msg", result())], init=default_init(spec, "sess-2"))
    assert run(SdkBackend(query_fn=cli), spec2, g).ok and seen[0]["session_id"] == "sess-2"


@pytest.mark.parametrize("effort, ok", [("high", True), ("medium", False)])
def test_the_effort_the_cli_reports_must_be_the_pinned_one(setup, effort, ok):
    """The init event does not carry the effort; each tool call's hook input does (after any downgrade)."""
    g, spec, _ = setup
    cli = FakeCli([("init",), ("tool", "mcp__predictor__ask", {"producer": "prices"}), ("msg", result())],
                  init=default_init(spec, "sess-1"), effort=effort)
    res = run(SdkBackend(query_fn=cli), spec, g)
    assert res.ok is ok and (len(g.calls), res.error_class) == ((1, None) if ok else (0, "startup_check"))
    assert ok or cli.hook_outputs[0]["continue_"] is False and [e.data for e in g.runlog.events if e.type == "error"] \
        == [{"where": "effort", "reported": "medium", "pinned": "high"}]


def test_no_tool_runs_before_the_startup_check(setup):
    g, spec, _ = setup
    cli = FakeCli([("tool", "mcp__predictor__ask", {"producer": "prices"}), ("init",), ("msg", result())],
                  init=default_init(spec, "sess-1"))
    res = run(SdkBackend(query_fn=cli, init_wait_seconds=0.05), spec, g)
    out = cli.hook_outputs[0]
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny" and out["continue_"] is False
    assert g.calls == [] and not res.ok


def test_three_blocked_attempts_end_the_session(setup):
    g, spec, _ = setup
    cli = FakeCli([("init",), ("tool", "Bash", {"command": "env"}), ("tool", "Read", {"file_path": "/etc/shadow"}),
                   ("tool", "Grep", {"pattern": "TOKEN"}),
                   ("tool", "mcp__predictor__ask", {"producer": "prices"}), ("msg", result())],
                  init=default_init(spec, "sess-1"))
    res = run(SdkBackend(query_fn=cli), spec, g)
    assert res.error_class == "guardrail" and res.blocked_tool_attempts == 3 == g.state.blocked_tools
    # the CLI answers removed tools 'No such tool' and never calls the hook; the backend counted them
    assert cli.hook_outputs == [] and g.calls == [] and cli.closed


def test_unlisted_skills_are_denied_and_counted_by_the_hook(setup):
    g, spec, _ = setup
    cli = FakeCli([("init",), ("tool", "Skill", {"skill": "evil"}), ("tool", "Skill", {"skill": "../x"}),
                   ("tool", "Skill", {"skill": "keybindings-help"}),
                   ("tool", "mcp__predictor__ask", {"producer": "prices"}), ("msg", result())],
                  init=default_init(spec, "sess-1"))
    res = run(SdkBackend(query_fn=cli), spec, g)
    assert res.error_class == "guardrail" and g.state.blocked_tools == 3
    assert cli.hook_outputs[-1]["continue_"] is False and g.calls == []


def test_a_mixed_run_counts_each_blocked_attempt_once(setup):
    g, spec, _ = setup
    cli = FakeCli([("init",), ("tool", "Bash", {"command": "env"}), ("tool", "Skill", {"skill": "evil"}),
                   ("tool", "mcp__predictor__ask", {"producer": "prices"}), ("msg", result())],
                  init=default_init(spec, "sess-1"))
    res = run(SdkBackend(query_fn=cli), spec, g)
    assert res.ok and g.state.blocked_tools == 2 and len(cli.hook_outputs) == 2   # Skill denied + ask allowed


def test_rate_limit_events_feed_the_governor_and_a_rejection_stops(setup):
    g, spec, _ = setup
    got = []
    reject = RateLimitEvent(rate_limit_info=RateLimitInfo(status="rejected", rate_limit_type="five_hour",
                                                          resets_at=1793451000), uuid="u2", session_id="sess-1")
    cli = FakeCli([("init",), ("msg", WARN), ("msg", reject), ("tool", "mcp__predictor__ask", {"producer": "prices"})],
                  init=default_init(spec, "sess-1"))
    res = run(SdkBackend(query_fn=cli), replace(spec, on_rate_limit=got.append), g)
    assert [i.status for i in got] == ["allowed_warning", "rejected"]
    from datetime import datetime, timezone
    from goldpaper.timeutil import to_utc_str
    assert res.resets_at == to_utc_str(datetime.fromtimestamp(1793451000, tz=timezone.utc))
    assert res.error_class == "rate_limit" and cli.closed and g.calls == []


@pytest.mark.parametrize("status,cls", [(529, "overloaded"), (429, "rate_limit")])
def test_a_warnings_reset_time_is_not_a_limits(setup, status, cls):
    """A weekly warning carries a reset days away: an overload or a 429 after it keeps no reset time."""
    g, spec, _ = setup
    cli = FakeCli([("init",), ("msg", WARN), ("msg", result(is_error=True, api_error_status=status))],
                  init=default_init(spec, "sess-1"))
    res = run(SdkBackend(query_fn=cli), spec, g)
    assert (res.error_class, res.resets_at) == (cls, None)


def test_paid_extra_usage_stops_the_session(setup):
    g, spec, _ = setup
    over = RateLimitEvent(rate_limit_info=RateLimitInfo(status="allowed", rate_limit_type="overage",
                                                        overage_resets_at=1793451000), uuid="u", session_id="s")
    cli = FakeCli([("init",), ("msg", over), ("tool", "mcp__predictor__ask", {"producer": "prices"})],
                  init=default_init(spec, "sess-1"))
    res = run(SdkBackend(query_fn=cli), spec, g)
    assert (res.error_class, res.resets_at, g.calls) == ("rate_limit", "2026-10-31T12:50:00Z", [])


@pytest.mark.parametrize("msg,cls", [
    (AssistantMessage(content=[], model="m", error="authentication_failed"), "auth"),
    (AssistantMessage(content=[], model="m", error="billing_error"), "billing"),
    (AssistantMessage(content=[], model="m", error="server_error"), "overloaded"),
    (AssistantMessage(content=[], model="m", error="rate_limit"), "rate_limit"),
    (AssistantMessage(content=[], model="m", error="oauth_org_not_allowed"), "auth"),
    (AssistantMessage(content=[], model="m", error="account_on_hold"), "billing"),
    (AssistantMessage(content=[], model="m", error="overloaded"), "overloaded"),
    (AssistantMessage(content=[], model="m", error="model_not_found"), "model_not_found"),
    (AssistantMessage(content=[], model="m", error="max_output_tokens"), "max_turns"),   # reply or context too long
    (AssistantMessage(content=[], model="m", error="invalid_request"), "unknown"),
    (result(subtype="error_max_turns", is_error=True), "max_turns"),
    (result(is_error=True, api_error_status=529), "overloaded"),
    (result(is_error=True, api_error_status=404, result="model not found"), "model_not_found"),
])
def test_error_classes_from_the_stream(setup, msg, cls):
    g, spec, _ = setup
    script = [("init",), ("msg", msg)] + ([] if isinstance(msg, ResultMessage) else [("msg", result(is_error=True))])
    cli = FakeCli(script, init=default_init(spec, "sess-1"))
    assert run(SdkBackend(query_fn=cli), spec, g).error_class == cls


@pytest.mark.parametrize("exc,cls", [
    (ProcessError("exit", exit_code=1, stderr="segfault"), "crash"),
    (ProcessError("exit", exit_code=1, stderr="Invalid API key · Please run /login"), "auth"),
    (CLINotFoundError("Claude Code not found"), "unknown"),
    (RuntimeError("boom"), "crash"),
])
def test_exceptions_are_classified_never_raised(setup, exc, cls):
    g, spec, _ = setup
    cli = FakeCli([("init",), ("raise", exc)], init=default_init(spec, "sess-1"))
    res = run(SdkBackend(query_fn=cli), spec, g)
    assert res.error_class == cls and not res.ok


def test_a_stream_without_a_result_is_a_crash(setup):
    g, spec, _ = setup
    cli = FakeCli([("init",)], init=default_init(spec, "sess-1"))
    assert run(SdkBackend(query_fn=cli), spec, g).error_class == "crash"


def test_a_later_init_is_checked_again_but_reported_once(setup):
    g, spec, _ = setup
    calls = []
    spec2 = replace(spec, on_init=lambda i: calls.append(i) or [])
    drifted = default_init(spec, "sess-1") | {"tools": list(allowed_tools("predictor_1")) + ["Bash"]}
    script = [("init",), ("tool", "mcp__predictor__ask", {"producer": "prices"}), ("msg", SystemMessage(
        subtype="init", data=drifted)), ("tool", "mcp__predictor__ask", {"producer": "news"}), ("msg", result())]
    res = run(SdkBackend(query_fn=FakeCli(script, init=default_init(spec, "sess-1"))), spec2, g)
    assert len(calls) == 1 and res.error_class == "startup_check" and len(g.calls) == 1


def test_a_critic_session_serves_only_its_tools_and_has_no_skills(setup, kstore, settings):
    """The critic's server is named critic; Skill, write_view and write_decision are not offered: the CLI answers them
    'No such tool' and the backend counts each."""
    g, spec, _ = setup
    critic = make_rig(kstore, settings, state=g.state).gateway_for("critic")
    cspec = replace(spec, session="critic", agent_home=settings.agent_home / "critic",
                    allowed_tools=allowed_tools("critic"))
    assert "Skill" not in cspec.allowed_tools and cspec.builtin_tools() == ["WebSearch", "WebFetch"]
    cli = FakeCli([("init",), ("tool", "mcp__critic__get_report", {"report_id": "rpt_01M5Z870BGQJYZE13Y23CC08KX"}),
                   ("tool", "Skill", {"skill": "research"}), ("tool", "mcp__critic__write_view", {}),
                   ("tool", "mcp__predictor__write_decision", {}), ("msg", result())],
                  init=default_init(cspec, "sess-c"))
    res = run(SdkBackend(query_fn=cli), cspec, critic)
    assert list(cli.options.mcp_servers) == ["critic"] and cli.options.skills == []
    assert res.error_class == "guardrail" and critic.state.blocked_tools == 3 and len(critic.calls) == 1
