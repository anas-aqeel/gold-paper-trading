"""A scripted stand-in for the model (DEV rule 6): plays steps through the same gateway a real session uses, with the
CLI's init event, 'No such tool' handling and the web hooks (a web step answers with its scripted response). An Agent
step plays its sub-agent's steps between the hooks, each call's hook input carrying agent_id and agent_type, as the CLI
sends them. FakeCycle plays one script per session of a cycle."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from goldpaper.agent.gateway import WEB_TOOLS, Gateway
from goldpaper.agent.runner import (PERMISSION_MODE, PINNED_CLI_VERSION, SessionSpec, Transcript, make_posttool_hook,
                                    make_pretool_hook)
from goldpaper.agent.specialists import BUILTIN_AGENTS, SUB_AGENT_TOOLS
from goldpaper.knowledge.registries import TOOL_NAMES
from goldpaper.types import RunState, SessionResult


@dataclass(frozen=True, slots=True)
class FakeStep:
    """A gold tool by its bare name (sent as the session's mcp__<role>__<name>), a web tool or any other name (to test
    the guardrail), its input (or a function of the run state, for an input that cites this run's ids), a web tool's
    response (None: the call fails; an Agent step's {'error': ...}: the sub-agent fails), an optional check of the
    answer, an Agent step's sub-agent steps; 'batch': Agent steps sent in one message."""
    tool: str
    tool_input: Mapping[str, Any] | Callable[[RunState], Mapping[str, Any]] = field(default_factory=dict)
    expect: Callable[[dict], None] | None = None
    response: Mapping[str, Any] | None = None
    steps: Sequence["FakeStep"] = ()


def default_init(spec: SessionSpec, session_id: str) -> dict:
    return {"type": "system", "subtype": "init", "uuid": f"init-{session_id}", "session_id": session_id,
            "apiKeySource": "none", "claude_code_version": PINNED_CLI_VERSION, "cwd": str(spec.agent_home),
            "tools": list(spec.allowed_tools),
            "mcp_servers": [{"name": spec.role, "status": "connected", "source": "sdk"}],
            "model": spec.model, "permissionMode": PERMISSION_MODE, "slash_commands": [], "output_style": "default",
            "skills": list(spec.skills), "plugins": []} | (
        {"tools": [{"Agent": "Task"}.get(t, t) for t in spec.allowed_tools],
         "agents": [*spec.agents, *BUILTIN_AGENTS]}
        if spec.agents else {})


class FakeModel:
    """One scripted session; cost_usd is the session's use as the CLI reports it (model_usage costUSD)."""

    def __init__(self, steps: Sequence[FakeStep], *, error_class: str | None = None, resets_at: str | None = None,
                 init: Mapping[str, Any] | None = None, cost_usd: float | None = None,
                 model_usage: Mapping[str, Any] | None = None):
        self.steps, self.error_class, self.resets_at, self.cost_usd = list(steps), error_class, resets_at, cost_usd
        self.model_usage = model_usage
        self.init_overrides = dict(init or {})
        self.answers: list[dict] = []
        self.expect_failures: list[str] = []
        self.denied: list[str] = []
        self.sessions = 0

    async def run_session(self, spec: SessionSpec, gateway: Gateway) -> SessionResult:
        self.sessions += 1
        self.answers, self.n = [], 0
        sid = f"fake-{spec.config_dir.name}-{spec.run_id}"
        init = default_init(spec, sid) | self.init_overrides
        transcript = Transcript(spec.transcript_file())
        transcript.add("SystemMessage", {"subtype": "init", "data": init})
        if spec.on_init is not None and spec.on_init(init):
            return self._result(gateway, sid, init, "startup_check", 0, transcript)
        hooks = make_pretool_hook(spec, gateway.record_block), make_posttool_hook(gateway.log_web)
        error, turns = None, 0
        for n, step in enumerate(self.steps, start=1):
            if turns >= spec.max_turns:
                error = "max_turns"
                break
            turns += 1
            answer, stop = await self._step(n, step, spec, gateway, hooks, transcript)
            if step.expect is not None:
                try:
                    step.expect(answer)
                except AssertionError as exc:
                    self.expect_failures.append(f"step {n} ({step.tool}): {exc}")
                    raise
            if stop:
                error = "guardrail"
                break
        if error is None and self.error_class == "crash":
            raise RuntimeError("fake model: the CLI process died")
        if error is None and self.error_class == "hang":
            await asyncio.sleep(10 ** 6)
        return self._result(gateway, sid, init, error or self.error_class, turns, transcript)

    async def _step(self, n: int, step: FakeStep, spec: SessionSpec, gateway: Gateway, hooks: Any,
                    transcript: Transcript, agent: str | None = None) -> tuple[dict, bool]:
        if step.tool == "batch":
            answer, stop = await self._batch(step, spec, gateway, hooks, transcript)
            self.answers.append(answer)
            return answer, stop
        st = gateway.frame.parts(agent)[0].state if agent in spec.agents else gateway.state   # what the caller saw
        tool_input = dict(step.tool_input(st) if callable(step.tool_input) else step.tool_input)
        wire = f"mcp__{spec.role}__{step.tool}" if step.tool in TOOL_NAMES else step.tool
        self.n += 1
        use_id = f"toolu_fake_{self.n:03d}"
        transcript.add("AssistantMessage", {"content": [{"type": "tool_use", "id": use_id, "name": wire,
                                                         "input": tool_input}], "model": spec.model})
        if spec.on_message is not None:
            spec.on_message("assistant", {"tools": [wire], "text_chars": 0, "error": None})
        if wire not in spec.allowed_tools:   # the CLI's 'No such tool', counted by the backend
            stop = gateway.record_block(wire) >= spec.blocked_tool_limit
            answer: dict = {"denied": True, "reason": f"No such tool available: {wire[:80]}"}
        elif agent in spec.agents and wire not in spec.agents[agent]["tools"]:   # off its definition: the CLI
            stop, answer = False, {"denied": True, "reason": f"No such tool available: {wire[:80]}"}
        else:
            base = {"tool_name": wire, "tool_input": tool_input, "tool_use_id": use_id, "session_id": "fake",
                    "transcript_path": "", "cwd": str(spec.agent_home)} | (
                {"agent_id": f"agent-{agent}", "agent_type": agent} if agent else {})
            out = await hooks[0](base | {"hook_event_name": "PreToolUse"}, use_id, {"signal": None})
            stop = out.get("continue_") is False
            denied = (out.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny"
            tool_input = (out.get("hookSpecificOutput") or {}).get("updatedInput") or tool_input
            answer = ({"denied": True, "reason": out["hookSpecificOutput"]["permissionDecisionReason"]} if denied
                      else self._skill(spec, tool_input) if wire == "Skill"
                      else await self._web(step, base, hooks[1], use_id) if wire in WEB_TOOLS
                      else await self._agent(step, spec, gateway, hooks, transcript, base | {"tool_input": tool_input})
                      if wire in SUB_AGENT_TOOLS
                      else gateway.dispatch(step.tool, tool_input, use_id))
        if answer.get("denied"):
            self.denied.append(wire)
        self.answers.append(answer)
        transcript.add("UserMessage", {"content": [{"type": "tool_result", "tool_use_id": use_id, "content": answer}]})
        return answer, stop

    def _result(self, gateway: Gateway, sid: str, init: Mapping[str, Any], error: str | None, turns: int,
                transcript: Transcript) -> SessionResult:
        transcript.add("ResultMessage", {"subtype": "success" if error is None else f"error_{error}",
                                         "is_error": error is not None, "num_turns": turns, "session_id": sid})
        usage = self.model_usage or ({} if self.cost_usd is None else {init["model"]: {"costUSD": self.cost_usd}})
        return SessionResult(session_id=sid, ok=error is None, error_class=error, num_turns=turns,
                             usage={"input_tokens": 0, "output_tokens": 0}, model=str(init["model"]),
                             model_usage=dict(usage),
                             claude_code_version=str(init["claude_code_version"]), tools_seen=tuple(init["tools"]),
                             blocked_tool_attempts=gateway.state.blocked_tools, transcript_path=str(transcript.path),
                             resets_at=self.resets_at)

    async def _batch(self, step: FakeStep, spec: SessionSpec, gateway: Gateway, hooks: Any,
                     transcript: Transcript) -> tuple[dict, bool]:
        """Agent calls sent in one message: the CLI asks PreToolUse for each first (so at most two may start), then
        runs the allowed sub-agents (here one after another), each ended by its PostToolUse."""
        answers: list[dict] = []
        runs, stop = [], False
        for s in step.steps:
            self.n += 1
            use_id = f"toolu_fake_{self.n:03d}"
            base = {"tool_name": "Agent", "tool_input": dict(s.tool_input), "tool_use_id": use_id, "session_id": "fake",
                    "transcript_path": "", "cwd": str(spec.agent_home)}
            transcript.add("AssistantMessage", {"content": [{"type": "tool_use", "id": use_id, "name": "Agent",
                                                             "input": base["tool_input"]}], "model": spec.model})
            out = await hooks[0](base | {"hook_event_name": "PreToolUse"}, use_id, {"signal": None})
            h, stop = out.get("hookSpecificOutput") or {}, stop or out.get("continue_") is False
            answers.append({"denied": True, "reason": h["permissionDecisionReason"]}
                           if h.get("permissionDecision") == "deny" else {})
            runs += [(len(answers) - 1, s, base | {"tool_input": h.get("updatedInput") or base["tool_input"]})] * (
                not answers[-1])
        for i, s, base in runs:
            answers[i] = await self._agent(s, spec, gateway, hooks, transcript, base)
        return {"answers": answers}, stop

    async def _agent(self, step: FakeStep, spec: SessionSpec, gateway: Gateway, hooks: Any, transcript: Transcript,
                     base: dict) -> dict:
        """The CLI runs the sub-agent (its steps, each as its agent type), then calls the PostToolUse (or
        PostToolUseFailure) hook on Agent with the Agent call's tool_use_id."""
        agent, answers = str(base["tool_input"].get("subagent_type")), []
        for n, s in enumerate(step.steps, start=1):
            answers.append((await self._step(n, s, spec, gateway, hooks, transcript, agent))[0])
            try:
                if s.expect is not None:
                    s.expect(answers[-1])
            except AssertionError as exc:
                self.expect_failures.append(f"{agent} step {n} ({s.tool}): {exc}")
                raise
        error = (step.response or {}).get("error")
        if spec.frame is not None:
            await spec.frame.posttool(base | ({"hook_event_name": "PostToolUseFailure", "error": error} if error else
                                              {"hook_event_name": "PostToolUse", "tool_response": {}}),
                                      base["tool_use_id"], {})
        return {"agent": agent, "prompt": base["tool_input"].get("prompt"), "answers": answers} | (
            {"error": error} if error else {})

    @staticmethod
    async def _web(step: FakeStep, base: dict, post: Any, use_id: str) -> dict:
        """The CLI runs the web tool itself, then calls the PostToolUse (or PostToolUseFailure) hook."""
        if step.response is None:
            await post(base | {"hook_event_name": "PostToolUseFailure", "error": "fetch failed"}, use_id, {})
            return {"error": "fetch failed"}
        await post(base | {"hook_event_name": "PostToolUse", "tool_response": dict(step.response)}, use_id, {})
        return dict(step.response)

    @staticmethod
    def _skill(spec: SessionSpec, tool_input: Mapping[str, Any]) -> dict:
        name = str(tool_input.get("skill") or tool_input.get("name") or "").lstrip("/")
        path = Path(spec.agent_home) / ".claude" / "skills" / name / "SKILL.md"
        return {"skill": name, "loaded": path.is_file(), "chars": len(path.read_text("utf-8")) if path.is_file() else 0}


class FakeCycle:
    """A backend for a whole cycle: per session name, a FakeModel or a list of them played in order (the last one
    repeats); played lists the sessions as they ran."""

    def __init__(self, **sessions: FakeModel | Sequence[FakeModel]):
        self.sessions = {k: list(v) if isinstance(v, (list, tuple)) else [v] for k, v in sessions.items()}
        self.played: list[str] = []

    async def run_session(self, spec: SessionSpec, gateway: Gateway) -> SessionResult:
        queue = self.sessions[spec.session]
        self.played.append(spec.session)
        return await (queue.pop(0) if len(queue) > 1 else queue[0]).run_session(spec, gateway)
