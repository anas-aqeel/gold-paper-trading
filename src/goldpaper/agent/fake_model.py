"""A scripted stand-in for the model (DEV rule 6): plays steps through the same gateway a real session uses, with the
CLI's init event, 'No such tool' handling and the web hooks (a web step answers with its scripted response)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from goldpaper.agent.gateway import SERVER_NAME, WEB_TOOLS, Gateway, tool_id
from goldpaper.agent.runner import (PERMISSION_MODE, PINNED_CLI_VERSION, SKILL_NAMES, SessionSpec, Transcript,
                                    make_posttool_hook, make_pretool_hook)
from goldpaper.knowledge.registries import PREDICTOR_TOOLS
from goldpaper.types import RunState, SessionResult


@dataclass(frozen=True, slots=True)
class FakeStep:
    """A gold tool, a web tool or any other name (to test the guardrail), its input (or a function of the run state,
    for an input that cites this run's ids), a web tool's response (None: the call fails), an optional check of the
    answer."""
    tool: str
    tool_input: Mapping[str, Any] | Callable[[RunState], Mapping[str, Any]] = field(default_factory=dict)
    expect: Callable[[dict], None] | None = None
    response: Mapping[str, Any] | None = None


def default_init(spec: SessionSpec, session_id: str) -> dict:
    return {"type": "system", "subtype": "init", "uuid": f"init-{session_id}", "session_id": session_id,
            "apiKeySource": "none", "claude_code_version": PINNED_CLI_VERSION, "cwd": str(spec.agent_home),
            "tools": list(spec.allowed_tools),
            "mcp_servers": [{"name": "gold", "status": "connected", "source": "sdk"}],
            "model": spec.model, "permissionMode": PERMISSION_MODE, "slash_commands": [], "output_style": "default",
            "skills": list(SKILL_NAMES), "plugins": []}


class FakeModel:

    def __init__(self, steps: Sequence[FakeStep], *, error_class: str | None = None, resets_at: str | None = None,
                 init: Mapping[str, Any] | None = None):
        self.steps, self.error_class, self.resets_at = list(steps), error_class, resets_at
        self.init_overrides = dict(init or {})
        self.answers: list[dict] = []
        self.expect_failures: list[str] = []
        self.denied: list[str] = []
        self.sessions = 0

    async def run_session(self, spec: SessionSpec, gateway: Gateway) -> SessionResult:
        self.sessions += 1
        self.answers = []
        sid = f"fake-session-{spec.run_id}"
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
                    transcript: Transcript) -> tuple[dict, bool]:
        tool_input = dict(step.tool_input(gateway.state) if callable(step.tool_input) else step.tool_input)
        wire, use_id = tool_id(step.tool) if step.tool in PREDICTOR_TOOLS else step.tool, f"toolu_fake_{n:03d}"
        transcript.add("AssistantMessage", {"content": [{"type": "tool_use", "id": use_id, "name": wire,
                                                         "input": tool_input}], "model": spec.model})
        if spec.on_message is not None:
            spec.on_message("assistant", {"tools": [wire], "text_chars": 0, "error": None})
        if wire != "Skill" and wire not in spec.allowed_tools:   # the CLI's 'No such tool', counted by the backend
            stop = gateway.record_block(wire) >= spec.blocked_tool_limit
            answer: dict = {"denied": True, "reason": f"No such tool available: {wire[:80]}"}
        else:
            base = {"tool_name": wire, "tool_input": tool_input, "tool_use_id": use_id, "session_id": "fake",
                    "transcript_path": "", "cwd": str(spec.agent_home)}
            out = await hooks[0](base | {"hook_event_name": "PreToolUse"}, use_id, {"signal": None})
            stop = out.get("continue_") is False
            denied = (out.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny"
            answer = ({"denied": True, "reason": out["hookSpecificOutput"]["permissionDecisionReason"]} if denied
                      else self._skill(spec, tool_input) if wire == "Skill"
                      else await self._web(step, base, hooks[1], use_id) if wire in WEB_TOOLS
                      else gateway.dispatch(wire.removeprefix(f"mcp__{SERVER_NAME}__"), tool_input))
        if answer.get("denied"):
            self.denied.append(wire)
        self.answers.append(answer)
        transcript.add("UserMessage", {"content": [{"type": "tool_result", "tool_use_id": use_id, "content": answer}]})
        return answer, stop

    def _result(self, gateway: Gateway, sid: str, init: Mapping[str, Any], error: str | None, turns: int,
                transcript: Transcript) -> SessionResult:
        transcript.add("ResultMessage", {"subtype": "success" if error is None else f"error_{error}",
                                         "is_error": error is not None, "num_turns": turns, "session_id": sid})
        return SessionResult(session_id=sid, ok=error is None, error_class=error, num_turns=turns,
                             usage={"input_tokens": 0, "output_tokens": 0}, model=str(init["model"]),
                             claude_code_version=str(init["claude_code_version"]), tools_seen=tuple(init["tools"]),
                             blocked_tool_attempts=gateway.state.blocked_tools, transcript_path=str(transcript.path),
                             resets_at=self.resets_at)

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
