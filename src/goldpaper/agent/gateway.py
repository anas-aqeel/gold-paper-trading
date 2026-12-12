"""One Gateway per session, its in-process MCP server named by the session's role ('predictor' or 'critic'): both
backends call Gateway.dispatch (tool on the session's list, input checked against its schema once, refusals counted,
reads gated); a fake-model test runs exactly the code a session runs. log_web records each built-in web search and
fetch (the PostToolUse hook). Every number a read's answer or a web result shows goes into the run's numbers; never one
from a write's receipt or refusal, a critique, or an answer's echo of its own input. With specialists on (a Frame), one
server serves the predictor and its sub-agents: each call's caller is the one the hook recorded for the call's
toolUseId (none: refused), and it gets only its own tools, readers and state."""

from __future__ import annotations

import contextvars
import json
import re
from typing import Any, Callable, Mapping, Sequence

from jsonschema import Draft7Validator

from goldpaper.config import RULES, Rules
from goldpaper.contracts import bytes_hash
from goldpaper.knowledge.readers import Readers
from goldpaper.knowledge.registries import SESSION_TOOLS, ToolSpec, strict
from goldpaper.records.runlog import RunLog
from goldpaper.records.write_tools import WriteTools, ids_in, numbers_in
from goldpaper.timeutil import Clock, to_utc_str
from goldpaper.types import Problem, Receipt, RunState

WEB_TOOLS = ("WebSearch", "WebFetch")   # Claude Code's own web tools, allowed and logged
MAX_RESULT_CHARS = 100_000   # every answer stays inline: no session has a Read tool
UNKNOWN_TOOL, INVALID_INPUT, INTERNAL_FAILURE = "UNKNOWN_VALUE", "LLM_OUTPUT_INVALID", "SOURCE_FAILED"
_ID_OR_HASH = re.compile(r"^(?:[a-z]{3}_[0-9A-HJKMNP-TV-Z]{26}|sha256:[0-9a-f]{64}|\d{4}-\d{2}-\d{2}T[\d:]+Z?)$")
_QUOTED_FIELDS = ("title", "statement", "excerpt", "text", "wording")
_ID_FIELDS = ("finding_id", "evidence_id", "item_id", "record_id", "report_id")
OWN_PRICES = ("remaining_move_after_costs", "bracket_odds")   # their inputs are the analyst's own prices, like levels


def typed(tool_input: Mapping[str, Any]) -> set[str]:
    """The numbers a call's input typed (not an id's, days, since or a URL's): their echo in its answer is no source."""
    return numbers_in({k: v for k, v in tool_input.items()
                       if not k.endswith("_id") and k not in ("days", "since", "url")})
USE_ID = contextvars.ContextVar("tool_use_id", default=None)   # the tools/call's _meta["claudecode/toolUseId"]


def role_of(session: str) -> str:
    """predictor_1 and predictor_2 → predictor; critic → critic."""
    return session.split("_")[0]


def gold_tool_ids(session: str) -> tuple[str, ...]:
    """The session's own tools as the CLI names them: mcp__<role>__<tool>."""
    return tuple(f"mcp__{role_of(session)}__{n}" for n in SESSION_TOOLS[session])


def is_refusal(answer: Mapping[str, Any]) -> bool:
    return bool(answer.get("problems")) and set(answer) <= {"problems"}


def answer_code(answer: Mapping[str, Any]) -> str:
    receipt = answer.get("receipt") or answer
    if receipt.get("contract") == "receipt":
        return "ok" if receipt["status"] == "accepted" else str(receipt["errors"][0]["code"])
    return str(answer["problems"][0]["code"]) if is_refusal(answer) else "ok"


def tool_result(answer: Mapping[str, Any]) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(answer, ensure_ascii=False, default=str)}],
            "is_error": is_refusal(answer)}


def web_urls(tool: str, tool_input: Mapping[str, Any], response: Any) -> list[str]:
    """The URLs a web call names: a fetch's page (asked and final), a search's results."""
    r = response if isinstance(response, Mapping) else {}
    if tool == "WebFetch":
        found = [tool_input.get("url"), r.get("url")]
    else:
        found = [c.get("url") for x in r.get("results") or () if isinstance(x, Mapping)
                 for c in x.get("content") or () if isinstance(c, Mapping)]
    return list(dict.fromkeys(u[:2000] for u in found if isinstance(u, str) and u))[:20]


def _rule(e: Any) -> str:
    """jsonschema's message, with a list's copy replaced by the rule it broke: 'the list is too short (minItems 3)'."""
    if isinstance(e.instance, list):
        return e.message.replace(repr(e.instance), "the list") + f" ({e.validator} {e.validator_value})"
    if list(e.relative_schema_path)[-2:] == ["additionalProperties", "type"]:   # an unknown key passes only as null
        return f"{e.path[-1]!r} is not a field of this tool: leave it out"
    if isinstance(e.instance, str) and e.validator in ("maxLength", "minLength"):
        too = "long" if e.validator == "maxLength" else "short"
        return f"the text is too {too} ({len(e.instance)} characters; the limit is {e.validator_value})"
    return e.message


def _problem(code: str, message: str, field: str | None = None) -> dict:
    level = "error" if code in (INVALID_INPUT, INTERNAL_FAILURE) else "warning"
    return Problem(code=code, message=message, field=field, source="gateway", level=level).contract() | {"level": level}


class Gateway:

    def __init__(self, *, session: str, state: RunState, readers: Readers, write_tools: WriteTools, runlog: RunLog,
                 tool_specs: Sequence[ToolSpec], clock: Clock, rules: Rules = RULES, frame: Any = None):
        names, want = [s.name for s in tool_specs], frame.served if frame else SESSION_TOOLS[session]
        if sorted(names) != sorted(want):
            # Guardrails: the build fails if a session is given a tool not on its list.
            raise ValueError(f"the tools of {session} must be exactly {want}, not {names}")
        self.session, self.role, self.frame = session, role_of(session), frame
        self.state, self.readers, self.write_tools, self.runlog = state, readers, write_tools, runlog
        self.clock, self.rules = clock, rules
        self.specs = {s.name: s for s in tool_specs}
        self._validators = {s.name: Draft7Validator(s.input_schema) for s in tool_specs}
        self.calls: list[dict] = []        # every call {tool, input, answer_code, answer}, in order (the archive)
        self.receipts: list[dict] = []     # every receipt@1 returned
        self.failures = 0                  # internal failures (a reader, write tool or the run log raised)
        self.quoted: dict[str, str] = {}   # quoted news strings seen in answers → their id marker (archive cut)

    def resends_left(self, tool: str, state: RunState | None = None) -> int:
        """2 until the second refusal, then one fewer per refusal; 0 after the third (→ 'no decision (agent)')."""
        return max(0, self.rules.write_resends + 1 - max((state or self.state).rejected_writes.get(tool, 0), 1))

    def dispatch(self, name: str, tool_input: Mapping[str, Any], use_id: str | None = None) -> dict:
        """Run one tool call by bare name (use_id: the call's tool_use_id); synchronous, so one run's state sees one
        call at a time."""
        who = self.frame.callers.get(use_id) if self.frame else None
        if name not in self.specs or (self.frame and (who is None or name not in self.frame.tools(who))):
            why = (f"There is no tool called {name[:80]!r}. Your tools are: {', '.join(self.specs)}."
                   if name not in self.specs else "This call has no record of who made it, so it is refused."
                   if who is None else f"{name} is not one of your tools.")
            if self.frame and who in self.frame.agents:   # a sub-agent's: its pass's
                self.frame.block(who, name, why)
            else:
                self.record_block(name, reason=why if self.frame else f"not one of the tools of {self.session}")
            return self._done(name, tool_input, {"problems": [_problem(UNKNOWN_TOOL, why, "tool")]}, log=False,
                              caller=who)
        r, w = self.frame.parts(who) if self.frame else (self.readers, self.write_tools)
        write, rejected = self.specs[name].kind == "write", w.state.rejected_writes
        if write and rejected.get(name, 0) > self.rules.write_resends:
            return self._done(name, tool_input, {"problems": [_problem(INVALID_INPUT, (
                f"No resends left for {name}: it was refused {rejected[name]} times. " + (
                    "Your pass is over: its Report is recorded as failed and the run goes on." if self.frame and who
                    in self.frame.agents else "This run is recorded as no decision (agent).")))]}, caller=who)
        answer = self._checked_call(name, tool_input, r, w)
        if write and answer_code(answer) == "ok":
            rejected.pop(name, None)   # each write has its own two resends: the final after the draft
        elif write and answer_code(answer) != INTERNAL_FAILURE:
            rejected[name] = rejected.get(name, 0) + 1
            if is_refusal(answer):
                answer["problems"].append(_problem(INVALID_INPUT, f"Resends left for {name}: "
                                                                  f"{self.resends_left(name, w.state)}."))
        return self._done(name, tool_input, answer, reads=r.last_reads, caller=who)

    def _checked_call(self, name: str, tool_input: Any, r: Readers, w: WriteTools) -> dict:
        if not isinstance(tool_input, Mapping):
            return {"problems": [_problem(INVALID_INPUT, f"The input to {name} must be a JSON object.")]}
        errors = sorted(self._validators[name].iter_errors(tool_input), key=lambda e: list(map(str, e.path)))[:5]
        if errors:
            return {"problems": [_problem(INVALID_INPUT, f"Your input to {name} does not match its schema"
                                          + (f" at '{p}'" if (p := "/".join(map(str, e.path))) else "")
                                          + f": {_rule(e)[:300]}. Fix it and call again.", p or None)
                                 for e in errors]}
        r.last_reads = []
        try:
            return self._call(name, strict(tool_input, self.specs[name].input_schema), r, w)
        except Exception as exc:  # a bug or a store failure: the model is told plainly, the runner sees failures
            self.failures += 1
            r.state.failed_tools.append(name)
            self._log("error", data={"tool": name, "error": type(exc).__name__})
            return {"problems": [_problem(INTERNAL_FAILURE, "The system could not complete this call because of an "
                                          "internal error; this was not caused by your input. Do not invent the "
                                          "missing information: continue with what you have, or say what is missing.")]}

    def _call(self, name: str, d: dict, r: Readers, w: WriteTools) -> dict:
        answer = {
            "ask": lambda: r.ask(d["producer"], {k: v for k, v in d.items() if k != "producer"}),
            "price_history": lambda: r.price_history(d["series"], d["days"]),
            "news_history": lambda: r.news_history(d["days"], d.get("query")),
            "read_news": lambda: r.read_news(d["item_id"]),
            "get_report": lambda: r.get_report(d["report_id"], d.get("section")),
            "get_finding": lambda: r.get_finding(d["finding_id"]),
            "move_odds": lambda: r.move_odds(d["series"], d["days"], d.get("move_pct")),
            "daily_range": lambda: r.daily_range(d["series"], d["days"]),
            "bracket_odds": lambda: r.bracket_odds(d["target"], d["stop"], d.get("entry")),
            "remaining_move_after_costs": lambda: r.remaining_move_after_costs(d["tolas"], d["scenarios"],
                                                                               d["horizon"]),
            "strategy_signals": r.strategy_signals,
            "scoreboard": r.scoreboard,
            "convert_units": lambda: r.convert_units(d),
            "convert_currency": lambda: r.convert_currency(d),
            "write_reasoning": lambda: w.write_reasoning(d),
            "write_view": lambda: w.write_view(d),
            "write_critique": lambda: w.write_critique(d),
            "write_decision": lambda: w.write_decision(d),
            "disagreement_map": r.disagreement_map,
            "forecasters": r.forecasters,
            "write_report": lambda: w.write_report(d),
            "write_judgement": lambda: w.write_judgement(d),
            "write_review": lambda: w.write_review(d),
        }[name]()
        if isinstance(answer, Receipt):
            self.receipts.append(answer := answer.contract())
        body = answer.get("digest") or answer.get("report") or answer
        maker = body.get("producer") or {}
        if name in ("get_finding", "news_history", "read_news") or (maker.get("name"), maker.get("kind")) == (
                "news", "tool"):   # the news tool's quoted text, never a specialist's own
            self._collect_quoted(answer)
        rid = body.get("report_id")   # a record the model wrote passed this check; a critique did not (none runs)
        if self.specs[name].kind != "write":   # citable; never read for it (read_ids, opened)
            r.state.shown_ids |= ids_in(answer) - ids_in(d)
        if self.specs[name].kind != "write" and not (rid and r.store.record(rid).body["producer"]["name"] == "critic"):
            r.state.numbers |= numbers_in(answer) - (set() if name in OWN_PRICES else typed(d))
        return answer

    def _done(self, name: str, tool_input: Any, answer: dict, *, log: bool = True, reads: Sequence[dict] = (),
              caller: str | None = None) -> dict:
        code = answer_code(answer)
        self.calls.append({"tool": name, "input": tool_input, "answer_code": code, "answer": answer}
                          | ({"caller": caller} if self.frame else {}))
        if not log:
            return answer
        receipt_id = answer.get("receipt_id") if answer.get("contract") == "receipt" else None
        refs = [x for x in (receipt_id, answer.get("record_id") if receipt_id else None,
                            (answer.get("digest") or answer).get("report_id")) if isinstance(x, str)]
        write = {"tool": name} if self.specs[name].kind == "write" and code == "ok" else None   # a stored write
        try:
            self.runlog.log_tool_call(
                name, tool_input if isinstance(tool_input, Mapping) else {"input": repr(tool_input)}, answer=code,
                reads=reads if self.specs[name].kind != "write" else (), write=write, receipt_id=receipt_id, refs=refs,
                actor=self.frame.agents[caller]["specialist"] if self.frame and caller in self.frame.agents else
                "gateway")
        except Exception:
            self.failures += 1
        return answer

    def log_web(self, tool: str, tool_input: Mapping[str, Any], response: Any = None, error: str | None = None,
                agent: str | None = None) -> None:
        """One web search or fetch: when, what was asked, a hash of what came back, the URLs it named (none when it
        failed: a page never read is not evidence); a sub-agent's (agent: its type) on its own state."""
        mine = self.frame is not None and agent in self.frame.agents
        if mine and tool not in self.frame.agents[agent]["tools"]:   # its definition has no web: nothing is evidence
            self.frame.block(agent, tool, f"{agent} has no {tool}: its result is not kept")
            return
        state, actor = (self.frame.parts(agent)[0].state, self.frame.agents[agent]["specialist"]) if mine else (
            self.state, self.role)
        asked = tool_input.get("url" if tool == "WebFetch" else "query")
        entry = {"at": to_utc_str(self.clock.now()), "tool": tool, "input": str(asked or "")[:2000]} | (
            {"result_hash": None, "urls": [], "error": error[:300]} if error is not None else
            {"result_hash": bytes_hash(json.dumps(response, sort_keys=True, ensure_ascii=False, default=str).encode(
                "utf-8")), "urls": web_urls(tool, tool_input, response)})
        state.web.append(entry)
        if error is None:   # never the input's echo; a URL's digits are no figure
            shown = {k: v for k, v in response.items() if k != "url"} if isinstance(response, Mapping) else response
            state.numbers |= numbers_in(shown) - typed(tool_input)
        self._log("web", actor=actor, data=entry)

    def input_refused(self, tool: str, parent: str | None) -> None:
        """A call refused for its input before our handler ran (the CLI's InputValidationError or the SDK MCP server's
        'Input validation error:', seen on the message stream): a specialist pass's is logged under the pass and a
        write counts toward its resends; a session's own is logged under the write tools, as its other refusals are,
        and not counted."""
        p = next((p for p in self.frame.state.passes if parent and p["use_id"] == parent), None) if self.frame else None
        if p is None:
            return self._log("refusal", actor="write_tools", data={"tool": tool[:120],
                                                                   "reason": "its input failed the tool's schema"})
        bare, st = tool.removeprefix(f"mcp__{self.role}__"), self.frame.parts(p["agent_type"])[0].state
        if bare in self.specs and self.specs[bare].kind == "write":
            st.rejected_writes[bare] = st.rejected_writes.get(bare, 0) + 1
        self._log("refusal", actor=p["specialist"], data={"tool": tool[:120], "pass": p["agent_type"],
                                                          "reason": "its input failed the tool's schema"})

    def unknown_tool(self, tool: str, parent: str | None) -> None:
        """A tool name the session does not offer, answered 'No such tool' by the CLI before any hook: a specialist
        pass's slip counts against its pass (at the limit the pass ends), anything else against the session."""
        p = next((p for p in self.frame.state.passes if parent and p["use_id"] == parent), None) if self.frame else None
        why = "not a tool of this session (answered 'No such tool')"
        self.frame.block(p["agent_type"], tool, why) if p else self.record_block(tool, why)

    def record_block(self, tool_name: str, reason: str | None = None) -> int:
        """Count one blocked tool attempt and log a refusal; returns the run's total."""
        self.state.blocked_tools += 1
        self._log("refusal", actor="guardrail", data={"tool": str(tool_name)[:120], "blocked_total":
                                                      self.state.blocked_tools,
                                                      "reason": reason or "not on the allowlist"})
        return self.state.blocked_tools

    def _log(self, type_: str, *, actor: str = "gateway", data: Mapping[str, Any], refs: Sequence[str] = ()) -> None:
        try:
            self.runlog.log(type_, actor, data=data, refs=refs)  # type: ignore[arg-type]
        except Exception:   # the call still answers; the runner does not report a clean run
            self.failures += 1

    def _collect_quoted(self, answer: Any, marker: str | None = None) -> None:
        if isinstance(answer, Mapping):
            ident = next((answer[k] for k in _ID_FIELDS if isinstance(answer.get(k), str)), None)
            if ident:
                h = answer.get("content_hash")
                marker = f"[quoted news cut: {ident}" + (f" {h}" if isinstance(h, str) else "") + "]"
            for k, v in answer.items():
                if k in _QUOTED_FIELDS and isinstance(v, str) and len(v) >= 20 and not _ID_OR_HASH.match(v):
                    self.quoted.setdefault(v, marker or "[quoted news cut]")
                else:
                    self._collect_quoted(v, marker)
        elif isinstance(answer, list):
            for v in answer:
                self._collect_quoted(v, marker)

    def sdk_server(self) -> Any:
        """One @tool per tool of the session, each calling dispatch() inline; the server is named by the role. With a
        Frame, its tools/call handler first takes the call's toolUseId from params._meta (the SDK's own handler drops
        it), since a tool handler gets only the arguments."""
        from claude_agent_sdk import ToolAnnotations, create_sdk_mcp_server, tool

        def handler(name: str) -> Callable[[dict], Any]:
            async def handle(args: dict) -> dict:
                return tool_result(self.dispatch(name, args, USE_ID.get()))
            return handle
        tools = [tool(s.name, s.description, s.input_schema, annotations=ToolAnnotations(
            readOnlyHint=s.kind != "write", destructiveHint=False, openWorldHint=False,
            maxResultSizeChars=MAX_RESULT_CHARS))(handler(s.name)) for s in self.specs.values()]
        config = create_sdk_mcp_server(self.role, "1.0.0", tools=tools)
        if self.frame:   # mcp 2.3.0's Server, reached through the instance only (no import of the SDK's dependencies)
            server, entry = config["instance"], config["instance"].get_request_handler("tools/call")

            async def call(ctx: Any, params: Any) -> Any:
                token = USE_ID.set((params.meta or {}).get("claudecode/toolUseId"))
                try:
                    return await entry.handler(ctx, params)
                finally:
                    USE_ID.reset(token)
            server.add_request_handler("tools/call", entry.params_type, call)
        return config
