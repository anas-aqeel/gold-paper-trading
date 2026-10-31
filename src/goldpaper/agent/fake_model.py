"""A scripted stand-in for the model, for tests (no credential, no network, no CLI). Owner: builder 'agent'.

The computed task: "Do not run the live Claude agent (no credential here): the runner must accept an injectable fake
model for tests." FakeModel implements goldpaper.agent.runner.ModelBackend: it plays a list of steps by calling the
same Gateway.dispatch the real SDK handlers call. Like the CLI, a tool the session does not offer (Bash, Read, another
MCP server's tool) is answered 'No such tool' without reaching the hook, and counted by the backend; 'Skill' with an
unlisted skill goes through the PreToolUse hook, which denies and counts it. The model name it reports is the spec's (config.EXAMPLE_MODEL_ID in tests).

What it imitates of a real session, in order: the init event (checked by spec.on_init, the runner's startup check),
rate-limit events (spec.on_rate_limit), then one turn per step: the tool call goes through the same deny-by-default
hook (runner.make_pretool_hook with gateway.record_block), a 'Skill' call reads the SKILL.md from the agent home, a
gold tool goes to dispatch; the hook's continue_=False ends the session ('guardrail'); more steps than max_turns end
it with 'max_turns'. error_class makes the session end that way after the steps; 'crash' raises and 'hang' never
returns (for the runner's crash and timeout paths). It writes the same JSONL transcript the SDK backend writes.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from goldpaper.agent.gateway import TOOL_NAMES, bare_name, tool_id
from goldpaper.agent.runner import (PERMISSION_MODE, PINNED_CLI_VERSION, SessionSpec, ToolDispatch, Transcript,
                                    make_pretool_hook)
from goldpaper.types import SessionResult


@dataclass(frozen=True, slots=True)
class FakeStep:
    """One scripted move. tool: a bare gold tool name ('ask', 'write_opinion', ...) or any other tool name to test the
    guardrail ('Bash', 'WebFetch', 'mcp__evil__order'). tool_input: what the 'model' typed. expect: optional check on
    the answer (raises AssertionError in tests). input_from: build the input from earlier answers (e.g. a handle)."""
    tool: str
    tool_input: Mapping[str, Any] = field(default_factory=dict)
    expect: Callable[[dict], None] | None = None
    input_from: Callable[[list[dict]], Mapping[str, Any]] | None = None


def default_init(spec: SessionSpec, session_id: str) -> dict:
    """The init event a correctly configured session reports (the shape of claude_agent_sdk.SystemInitData)."""
    return {"type": "system", "subtype": "init", "uuid": f"init-{session_id}", "session_id": session_id,
            "apiKeySource": "none", "claude_code_version": PINNED_CLI_VERSION, "cwd": str(spec.agent_home),
            "tools": list(spec.allowed_tools), "mcp_servers": [{"name": "gold", "status": "connected", "source": "sdk"}],
            "model": spec.model, "permissionMode": PERMISSION_MODE, "slash_commands": [], "output_style": "default",
            "skills": list(spec.skills), "plugins": []}


class FakeModel:
    """ModelBackend for tests. error_class: make the session end with that error (e.g. 'rate_limit', 'auth').

    Additive keyword arguments: resets_at (for a 'rate_limit' ending), init (fields that override the default init
    event, to test the startup check), rate_limits (RateLimitInfo objects or dicts sent before the first step),
    session_id, usage."""

    def __init__(self, steps: Sequence[FakeStep], *, error_class: str | None = None, num_turns: int | None = None,
                 resets_at: str | None = None, init: Mapping[str, Any] | None = None,
                 rate_limits: Sequence[Any] = (), session_id: str | None = None,
                 usage: Mapping[str, Any] | None = None):
        self.steps = list(steps)
        self.error_class = error_class
        self.num_turns = num_turns
        self.resets_at = resets_at
        self.init_overrides = dict(init or {})
        self.rate_limits = list(rate_limits)
        self.session_id = session_id
        self.usage = dict(usage or {"input_tokens": 0, "output_tokens": 0})
        self._answers: list[dict] = []
        self.expect_failures: list[str] = []
        self.sessions = 0
        self.denied: list[str] = []

    @property
    def answers(self) -> list[dict]:
        """Every dispatch answer, in order (for assertions)."""
        return list(self._answers)

    async def run_session(self, spec: SessionSpec, dispatch: ToolDispatch, gateway: Any) -> SessionResult:
        self.sessions += 1
        self._answers = []
        session_id = self.session_id or f"fake-session-{spec.run_id}"
        init = default_init(spec, session_id) | self.init_overrides
        transcript = Transcript(spec.transcript_file())
        transcript.add("SystemMessage", {"subtype": "init", "data": init})
        self._note(spec, "system", {"subtype": "init"})
        if spec.on_init is not None:
            problems = spec.on_init(init)
            if problems:
                return self._result(spec, gateway, session_id, init, "startup_check", 0, transcript)
        for info in self.rate_limits:
            transcript.add("RateLimitEvent", {"rate_limit_info": info})
            if spec.on_rate_limit is not None:
                spec.on_rate_limit(info)
        if self.error_class == "crash" and not self.steps:
            raise RuntimeError("fake model: the CLI process died")

        on_block = gateway.record_block if gateway is not None else (lambda name: None)
        hook = make_pretool_hook(spec.allowed_tools, on_block, skills=spec.skills, limit=spec.blocked_tool_limit)
        error: str | None = None
        turns = 0
        for n, step in enumerate(self.steps, start=1):
            if turns >= spec.max_turns:
                error = "max_turns"
                break
            turns += 1
            tool_input = dict(step.input_from(self.answers) if step.input_from else step.tool_input)
            wire = tool_id(step.tool) if step.tool in TOOL_NAMES else step.tool
            use_id = f"toolu_fake_{n:03d}"
            transcript.add("AssistantMessage", {"content": [{"type": "tool_use", "id": use_id, "name": wire,
                                                             "input": tool_input}], "model": spec.model})
            self._note(spec, "assistant", {"tools": [wire], "text_chars": 0, "error": None})
            if wire != "Skill" and wire not in spec.allowed_tools:
                # Like the CLI: a tool the session does not offer is answered 'No such tool' and never reaches the
                # hook; the backend counts it (runner.unlisted_tool_uses), as SdkBackend does.
                self.denied.append(wire)
                total = on_block(wire)
                answer = {"denied": True, "reason": f"No such tool available: {wire[:80]}"}
                self._answers.append(answer)
                transcript.add("UserMessage", {"content": [{"type": "tool_result", "tool_use_id": use_id,
                                                            "content": answer, "is_error": True}]})
                self._note(spec, "user", {"tool_results": 1, "errors": 1})
                if step.expect is not None:
                    try:
                        step.expect(answer)
                    except AssertionError as exc:
                        self.expect_failures.append(f"step {n} ({step.tool}): {exc}")
                        raise
                blocked = gateway.state.blocked_tools if gateway is not None else len(self.denied)
                if (total if isinstance(total, int) else blocked) >= spec.blocked_tool_limit:
                    error = "guardrail"
                    break
                continue
            out = await hook({"hook_event_name": "PreToolUse", "tool_name": wire, "tool_input": tool_input,
                              "tool_use_id": use_id, "session_id": session_id, "transcript_path": "",
                              "cwd": str(spec.agent_home)}, use_id, {"signal": None})
            hso = out.get("hookSpecificOutput") or {}
            if hso.get("permissionDecision") == "deny":
                self.denied.append(wire)
                answer: dict = {"denied": True, "reason": hso.get("permissionDecisionReason")}
            elif wire == "Skill":
                answer = self._skill(spec, tool_input)
            else:
                answer = dispatch(bare_name(wire), tool_input)
            self._answers.append(answer)
            transcript.add("UserMessage", {"content": [{"type": "tool_result", "tool_use_id": use_id,
                                                        "content": answer}]})
            self._note(spec, "user", {"tool_results": 1, "errors": int(bool(answer.get("denied")))})
            if step.expect is not None:
                try:
                    step.expect(answer)
                except AssertionError as exc:
                    self.expect_failures.append(f"step {n} ({step.tool}): {exc}")
                    raise
            if out.get("continue_") is False:
                error = "guardrail"
                break
        if error is None and self.error_class == "crash":
            raise RuntimeError("fake model: the CLI process died")
        if error is None and self.error_class == "hang":
            await asyncio.sleep(10 ** 6)
        if error is None:
            error = self.error_class
        return self._result(spec, gateway, session_id, init, error, turns, transcript)

    def _result(self, spec: SessionSpec, gateway: Any, session_id: str, init: Mapping[str, Any], error: str | None,
                turns: int, transcript: Transcript) -> SessionResult:
        transcript.add("ResultMessage", {"subtype": "success" if error is None else f"error_{error}",
                                         "is_error": error is not None, "num_turns": turns, "session_id": session_id})
        self._note(spec, "result", {"subtype": "success" if error is None else error, "num_turns": turns})
        return SessionResult(
            session_id=session_id, ok=error is None, error_class=error,
            num_turns=self.num_turns if self.num_turns is not None else turns, usage=dict(self.usage),
            model_usage={}, total_cost_usd=None, model=str(init.get("model")),
            claude_code_version=str(init.get("claude_code_version")), tools_seen=tuple(init.get("tools") or ()),
            blocked_tool_attempts=gateway.state.blocked_tools if gateway is not None else len(self.denied),
            transcript_path=str(transcript.path) if transcript.path else None,
            resets_at=self.resets_at if error == "rate_limit" else None)

    @staticmethod
    def _note(spec: SessionSpec, kind: str, summary: Mapping[str, Any]) -> None:
        if spec.on_message is not None:
            spec.on_message(kind, summary)

    @staticmethod
    def _skill(spec: SessionSpec, tool_input: Mapping[str, Any]) -> dict:
        name = str(tool_input.get("skill") or tool_input.get("name") or "").lstrip("/")
        path = Path(spec.agent_home) / ".claude" / "skills" / name / "SKILL.md"
        if not path.is_file():
            return {"skill": name, "loaded": False}
        return {"skill": name, "loaded": True, "chars": len(path.read_text(encoding="utf-8"))}
