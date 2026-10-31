"""The gateway: the in-process MCP server 'gold' serving the predictor's tools (PHASE1 Readers, Guardrails). Owner:
'agent'.

Both backends call Gateway.dispatch, so tests of the fake model run exactly the code a real session runs. dispatch
checks the tool is on the list and its input against the tool's schema (the one validation), counts refused writes
(two resends, then 'no decision (agent)'), calls the reader or write tool, logs a 'tool_call' event, and after an
accepted blind view returns the stage-2 reveal in the same answer, so the session never has to be resumed. Refusals
and internal failures are plain answers, never exceptions, so no internal detail reaches the model.
SDK facts (0.2.176): ``tool(name, description, input_schema, annotations)`` decorates an async handler returning
{'content': [...], 'is_error'}; ``create_sdk_mcp_server`` gives the config for mcp_servers={'gold': ...}; the model sees
'mcp__gold__<name>'; ``ToolAnnotations(maxResultSizeChars=N)`` keeps answers up to N characters inline.
"""

from __future__ import annotations

import json
import re
import threading
from typing import Any, Callable, Mapping, Sequence

from jsonschema import Draft7Validator

from goldpaper.config import RULES, Rules
from goldpaper.knowledge.readers import Readers
from goldpaper.knowledge.registries import PREDICTION_PARTS, PREDICTOR_TOOLS, ToolSpec
from goldpaper.records.runlog import RunLog
from goldpaper.records.write_tools import WriteTools
from goldpaper.types import Brief, Problem, Receipt, RunState

SERVER_NAME = "gold"
MAX_RESULT_CHARS = 100_000
"""Every answer stays inline: the predictor has no Read tool to open a saved one."""
UNKNOWN_TOOL, INVALID_INPUT, INTERNAL_FAILURE = "UNKNOWN_VALUE", "LLM_OUTPUT_INVALID", "SOURCE_FAILED"
_ID_OR_HASH = re.compile(r"^(?:[a-z]{3}_[0-9A-HJKMNP-TV-Z]{26}|sha256:[0-9a-f]{64}|\d{4}-\d{2}-\d{2}T[\d:]+Z?)$")
_QUOTED_FIELDS = ("title", "statement", "excerpt", "text", "wording")
_ID_FIELDS = ("finding_id", "evidence_id", "item_id", "record_id", "report_id")


def tool_id(name: str) -> str:
    if name not in PREDICTOR_TOOLS:
        raise ValueError(f"{name!r} is not a predictor tool")
    return f"mcp__{SERVER_NAME}__{name}"


def allowed_tool_ids() -> tuple[str, ...]:
    """Every tool id the predictor may call: the gold tools plus 'Skill' (its SKILL.md files)."""
    return tuple(tool_id(n) for n in PREDICTOR_TOOLS) + ("Skill",)


def bare_name(name: str) -> str:
    return name.removeprefix(f"mcp__{SERVER_NAME}__")


def is_refusal(answer: Mapping[str, Any]) -> bool:
    """Problems only; a Digest may carry warnings in 'problems' next to its content, which is an answer."""
    return bool(answer.get("problems")) and set(answer) <= {"problems"}


def answer_code(answer: Mapping[str, Any]) -> str:
    """'ok', the code of a refusal, or the first error code of a rejected Receipt (for the run log)."""
    receipt = answer.get("receipt") or answer
    if receipt.get("contract") == "receipt":
        return "ok" if receipt["status"] == "accepted" else str(receipt["errors"][0]["code"])
    return str(answer["problems"][0]["code"]) if is_refusal(answer) else "ok"


def tool_result(answer: Mapping[str, Any]) -> dict:
    """The SDK tool result: the answer as JSON text; a stage-2 reveal as a second, plain-text block."""
    head = {k: v for k, v in answer.items() if k != "stage2"}
    content = [{"type": "text", "text": json.dumps(head, ensure_ascii=False, default=str)}]
    if isinstance(answer.get("stage2"), str):
        content.append({"type": "text", "text": answer["stage2"]})
    return {"content": content, "is_error": is_refusal(answer)}


def _problem(code: str, message: str, field: str | None = None) -> dict:
    level = "error" if code in (INVALID_INPUT, INTERNAL_FAILURE) else "warning"
    return Problem(code=code, message=message, field=field, source="gateway", level=level).contract() | {"level": level}


class Gateway:
    """One per run. reveal: the runner's stage-2 builder, called once after the accepted blind view."""

    def __init__(self, *, state: RunState, readers: Readers, write_tools: WriteTools, runlog: RunLog,
                 tool_specs: Sequence[ToolSpec], reveal: Callable[[RunState], Brief], rules: Rules = RULES):
        names = [s.name for s in tool_specs]
        if sorted(names) != sorted(PREDICTOR_TOOLS):
            # PHASE1 Guardrails: the build fails if the predictor is given a tool not on its list.
            raise ValueError(f"the predictor's tools must be exactly {PREDICTOR_TOOLS}, not {names}")
        self.state, self.readers, self.write_tools, self.runlog = state, readers, write_tools, runlog
        self.reveal, self.rules = reveal, rules
        self.specs = {s.name: s for s in tool_specs}
        self._validators = {s.name: Draft7Validator(s.input_schema) for s in tool_specs}
        self._lock = threading.RLock()
        self.calls: list[dict] = []        # every call {tool, input, answer_code, answer}, in order (the archive)
        self.receipts: list[dict] = []     # every receipt@1 returned
        self.failures = 0                  # internal failures (a reader, write tool, reveal or the run log raised)
        self.stage2_text: str | None = None
        self._quoted: dict[str, str] = {}  # quoted news strings seen in answers → their id marker (archive cut)

    def resends_left(self, tool: str) -> int:
        """2 until the second refusal, then one fewer per refusal; 0 after the third (→ 'no decision (agent)')."""
        return max(0, self.rules.write_resends + 1 - max(self.state.rejected_writes.get(tool, 0), 1))

    def dispatch(self, name: str, tool_input: Mapping[str, Any]) -> dict:
        """Run one tool call by bare name. A lock keeps one run's state on one call at a time."""
        with self._lock:
            return self._dispatch(name, tool_input)

    def _dispatch(self, name: str, tool_input: Mapping[str, Any]) -> dict:
        if name not in self.specs:
            self.record_block(name, reason="not one of the predictor's tools")
            return self._done(name, tool_input, {"problems": [_problem(
                UNKNOWN_TOOL, f"There is no tool called {name[:80]!r}. Your tools are: {', '.join(PREDICTOR_TOOLS)}.",
                "tool")]}, log=False)
        write, refused = self.specs[name].kind == "write", self.state.rejected_writes.get(name, 0)
        if write and refused > self.rules.write_resends:
            return self._done(name, tool_input, {"problems": [_problem(INVALID_INPUT, (
                f"No resends left for {name}: it was refused {refused} times. Today is recorded as no decision "
                "(agent)."))]})
        answer = self._checked_call(name, tool_input)
        if write and answer_code(answer) not in ("ok", INTERNAL_FAILURE):
            self.state.rejected_writes[name] = refused + 1
            if is_refusal(answer):
                answer["problems"].append(_problem(INVALID_INPUT, f"Resends left for {name}: "
                                                                  f"{self.resends_left(name)}."))
        answer = self._done(name, tool_input, answer)
        if name == "write_opinion" and answer_code(answer) == "ok" and tool_input["stage"] == "blind":
            answer = self.calls[-1]["answer"] = self._after_blind(answer)   # logged after the write's tool_call
        return answer

    def _checked_call(self, name: str, tool_input: Any) -> dict:
        if not isinstance(tool_input, Mapping):
            return {"problems": [_problem(INVALID_INPUT, f"The input to {name} must be a JSON object.")]}
        errors = sorted(self._validators[name].iter_errors(tool_input), key=lambda e: list(map(str, e.path)))[:5]
        if errors:
            return {"problems": [_problem(INVALID_INPUT, f"Your input to {name} does not match its schema"
                                          + (f" at '{p}'" if (p := "/".join(map(str, e.path))) else "")
                                          + f": {e.message[:300]}. Fix it and call again.", p or None)
                                 for e in errors]}
        self.readers.last_reads = []
        try:
            return self._call(name, dict(tool_input))
        except Exception as exc:  # a bug or a store failure: the model is told plainly, the runner sees failures
            self.failures += 1
            self._log("error", data={"tool": name, "error": type(exc).__name__})
            return {"problems": [_problem(INTERNAL_FAILURE, "The system could not complete this call because of an "
                                          "internal error; this was not caused by your input. Do not invent the "
                                          "missing information: continue with what you have, or say what is missing.")]}

    def _call(self, name: str, d: dict) -> dict:
        r, w = self.readers, self.write_tools
        answer = {
            "ask": lambda: r.ask(d["producer"], {k: v for k, v in d.items() if k != "producer"}),
            "get_report": lambda: r.get_report(d["report_id"], d.get("section")),
            "get_finding": lambda: r.get_finding(d["finding_id"]),
            "get_prediction": lambda: r.get_prediction(d["decision_id"], tuple(d.get("parts") or PREDICTION_PARTS)),
            "write_opinion": lambda: w.write_opinion(d["stage"], d["output"]),
            "write_prediction": lambda: w.write_prediction(d),
            "remember": lambda: w.remember(d["text"], tuple(d.get("evidence_ids") or ())),
        }[name]()
        if isinstance(answer, Receipt):
            self.receipts.append(answer := answer.contract())
        body = answer.get("digest") or answer.get("report") or answer
        if name == "get_finding" or (body.get("producer") or {}).get("name") == "news":
            self._collect_quoted(answer)
        return answer

    def _done(self, name: str, tool_input: Any, answer: dict, *, log: bool = True) -> dict:
        """Record the call and log one 'tool_call' event (records.runlog conventions)."""
        code = answer_code(answer)
        self.calls.append({"tool": name, "input": tool_input, "answer_code": code, "answer": answer})
        if not log:
            return answer
        receipt_id = answer.get("receipt_id") if answer.get("contract") == "receipt" else None
        refs = [x for x in (receipt_id, answer.get("record_id") if receipt_id else None,
                            (answer.get("digest") or answer).get("report_id")) if isinstance(x, str)]
        write = None
        if self.specs[name].kind == "write" and code == "ok":   # only a stored write is a stage step
            write = {"tool": name} | ({"stage": tool_input["stage"]} if name == "write_opinion" else {})
        try:
            self.runlog.log_tool_call(
                name, tool_input if isinstance(tool_input, Mapping) else {"input": repr(tool_input)}, answer=code,
                reads=self.readers.last_reads if self.specs[name].kind != "write" else (), write=write,
                receipt_id=receipt_id, refs=refs)
        except Exception:
            self.failures += 1
        return answer

    def _after_blind(self, receipt: dict) -> dict:
        """The blind view is stored: log blind_view (once per run), then build, log and return the stage-2 reveal."""
        self._log("blind_view", data={"receipt_id": receipt["receipt_id"], "report_id": receipt["record_id"]},
                  refs=[receipt["receipt_id"], receipt["record_id"]])
        try:
            brief = self.reveal(self.state)
        except Exception as exc:
            self.failures += 1
            self._log("error", data={"tool": "reveal", "error": type(exc).__name__})
            return {"receipt": receipt, "stage2": None, "problems": [_problem(
                INTERNAL_FAILURE, "Your blind view is saved, but your open calls could not be shown because of an "
                                  "internal error. Do not write a final view or a call; say that the reveal failed.")]}
        self.stage2_text = brief.text
        self._log("reveal", data={"pack_hash": brief.pack_hash, "open_calls": len(brief.open_calls),
                                  "token_estimate": brief.token_estimate},
                  refs=[c.prediction_id for c in brief.open_calls])
        return {"receipt": receipt, "stage2": brief.text}

    def record_block(self, tool_name: str, reason: str | None = None) -> int:
        """Count one blocked tool attempt (3 in one run end the session), log a 'refusal'; returns the run's total."""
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
        """Remember each quoted news string with an id marker, so the archive keeps quoted news only as ids (Q6)."""
        if isinstance(answer, Mapping):
            ident = next((answer[k] for k in _ID_FIELDS if isinstance(answer.get(k), str)), None)
            if ident:
                h = answer.get("content_hash")
                marker = f"[quoted news cut: {ident}" + (f" {h}" if isinstance(h, str) else "") + "]"
            for k, v in answer.items():
                if k in _QUOTED_FIELDS and isinstance(v, str) and len(v) >= 20 and not _ID_OR_HASH.match(v):
                    self._quoted.setdefault(v, marker or "[quoted news cut]")
                else:
                    self._collect_quoted(v, marker)
        elif isinstance(answer, list):
            for v in answer:
                self._collect_quoted(v, marker)

    def quoted_news(self) -> dict[str, str]:
        return dict(self._quoted)

    def sdk_server(self) -> Any:
        """The SDK server config: one @tool per predictor tool, its handler calling dispatch() inline on the event
        loop's thread (each call is milliseconds of local SQLite)."""
        from claude_agent_sdk import ToolAnnotations, create_sdk_mcp_server, tool

        def handler(name: str) -> Callable[[dict], Any]:
            async def handle(args: dict) -> dict:
                return tool_result(self.dispatch(name, args))
            handle.__name__ = f"gold_{name}"
            return handle
        tools = [tool(s.name, s.description, s.input_schema, annotations=ToolAnnotations(
            readOnlyHint=s.kind != "write", destructiveHint=False, openWorldHint=False,
            maxResultSizeChars=MAX_RESULT_CHARS))(handler(s.name)) for s in self.specs.values()]
        return create_sdk_mcp_server(SERVER_NAME, "1.0.0", tools=tools)
