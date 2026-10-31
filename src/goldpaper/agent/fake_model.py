"""A scripted stand-in for the model, for tests: no credential, no network, no CLI (DEV rule 6). Owner: 'agent'.

FakeModel is a ModelBackend that plays steps through the same gateway a real session uses. Like the CLI: the init event
goes to spec.on_init (the startup check); a tool the session does not offer is answered 'No such tool' and counted by
the backend; everything else passes the deny-by-default hook; 'Skill' reads the SKILL.md from the agent home; a gold
tool goes to dispatch. The hook's continue_=False ends the session ('guardrail'); more steps than max_turns end it with
'max_turns'. error_class ends it that way after the steps; 'crash' raises and 'hang' never returns.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from goldpaper.agent.gateway import Gateway, bare_name, tool_id
from goldpaper.agent.runner import (PERMISSION_MODE, PINNED_CLI_VERSION, SessionSpec, ToolDispatch, Transcript,
                                    make_pretool_hook)
from goldpaper.knowledge.registries import PREDICTOR_TOOLS
from goldpaper.types import SessionResult


@dataclass(frozen=True, slots=True)
class FakeStep:
    """One scripted move: a bare gold tool name or any other tool name (to test the guardrail), what the 'model'
    typed, an optional check on the answer (raises AssertionError), or an input built from earlier answers."""
    tool: str
    tool_input: Mapping[str, Any] = field(default_factory=dict)
    expect: Callable[[dict], None] | None = None
    input_from: Callable[[list[dict]], Mapping[str, Any]] | None = None


def default_init(spec: SessionSpec, session_id: str) -> dict:
    """The init event a correctly configured session reports (claude_agent_sdk.SystemInitData)."""
    return {"type": "system", "subtype": "init", "uuid": f"init-{session_id}", "session_id": session_id,
            "apiKeySource": "none", "claude_code_version": PINNED_CLI_VERSION, "cwd": str(spec.agent_home),
            "tools": list(spec.allowed_tools),
            "mcp_servers": [{"name": "gold", "status": "connected", "source": "sdk"}],
            "model": spec.model, "permissionMode": PERMISSION_MODE, "slash_commands": [], "output_style": "default",
            "skills": list(spec.skills), "plugins": []}


class FakeModel:
    """init: fields overriding the default init event; rate_limits: RateLimitInfo objects or dicts sent first;
    resets_at: for a 'rate_limit' ending."""

    def __init__(self, steps: Sequence[FakeStep], *, error_class: str | None = None, resets_at: str | None = None,
                 init: Mapping[str, Any] | None = None, rate_limits: Sequence[Any] = ()):
        self.steps, self.error_class, self.resets_at = list(steps), error_class, resets_at
        self.init_overrides, self.rate_limits = dict(init or {}), list(rate_limits)
        self.answers: list[dict] = []
        self.expect_failures: list[str] = []
        self.denied: list[str] = []
        self.sessions = 0

    async def run_session(self, spec: SessionSpec, dispatch: ToolDispatch, gateway: Gateway) -> SessionResult:
        self.sessions += 1
        self.answers = []
        sid = f"fake-session-{spec.run_id}"
        init = default_init(spec, sid) | self.init_overrides
        transcript = Transcript(spec.transcript_file())
        transcript.add("SystemMessage", {"subtype": "init", "data": init})
        if spec.on_init is not None and spec.on_init(init):
            return self._result(gateway, sid, init, "startup_check", 0, transcript)
        for info in self.rate_limits:
            transcript.add("RateLimitEvent", {"rate_limit_info": info})
            if spec.on_rate_limit is not None:
                spec.on_rate_limit(info)
        hook = make_pretool_hook(spec.allowed_tools, gateway.record_block, skills=spec.skills,
                                 limit=spec.blocked_tool_limit)
        error, turns = None, 0
        for n, step in enumerate(self.steps, start=1):
            if turns >= spec.max_turns:
                error = "max_turns"
                break
            turns += 1
            answer, stop = await self._step(n, step, spec, dispatch, gateway, hook, transcript)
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

    async def _step(self, n: int, step: FakeStep, spec: SessionSpec, dispatch: ToolDispatch, gateway: Gateway,
                    hook: Any, transcript: Transcript) -> tuple[dict, bool]:
        """(the answer, whether the session ends)."""
        tool_input = dict(step.input_from(self.answers) if step.input_from else step.tool_input)
        wire, use_id = tool_id(step.tool) if step.tool in PREDICTOR_TOOLS else step.tool, f"toolu_fake_{n:03d}"
        transcript.add("AssistantMessage", {"content": [{"type": "tool_use", "id": use_id, "name": wire,
                                                         "input": tool_input}], "model": spec.model})
        if spec.on_message is not None:
            spec.on_message("assistant", {"tools": [wire], "text_chars": 0, "error": None})
        out: dict = {}
        if wire != "Skill" and wire not in spec.allowed_tools:   # the CLI's 'No such tool', counted by the backend
            stop = gateway.record_block(wire) >= spec.blocked_tool_limit
            answer: dict = {"denied": True, "reason": f"No such tool available: {wire[:80]}"}
        else:
            out = await hook({"hook_event_name": "PreToolUse", "tool_name": wire, "tool_input": tool_input,
                              "tool_use_id": use_id, "session_id": "fake", "transcript_path": "",
                              "cwd": str(spec.agent_home)}, use_id, {"signal": None})
            stop = out.get("continue_") is False
            denied = (out.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny"
            answer = ({"denied": True, "reason": out["hookSpecificOutput"]["permissionDecisionReason"]} if denied
                      else self._skill(spec, tool_input) if wire == "Skill" else dispatch(bare_name(wire), tool_input))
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
                             blocked_tool_attempts=gateway.state.blocked_tools,
                             transcript_path=str(transcript.path) if transcript.path else None,
                             resets_at=self.resets_at if error == "rate_limit" else None)

    @staticmethod
    def _skill(spec: SessionSpec, tool_input: Mapping[str, Any]) -> dict:
        name = str(tool_input.get("skill") or tool_input.get("name") or "").lstrip("/")
        path = Path(spec.agent_home) / ".claude" / "skills" / name / "SKILL.md"
        return {"skill": name, "loaded": path.is_file(), "chars": len(path.read_text("utf-8")) if path.is_file() else 0}
