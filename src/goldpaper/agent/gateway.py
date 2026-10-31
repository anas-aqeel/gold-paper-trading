"""The gateway: the in-process MCP server 'gold' exposing the predictor's tools. Owner: builder 'agent'.

ARCHITECTURE T2: carries every call, checks the contract, permissions and budget, applies the time gate and the blind
lock, logs the call. PHASE1 Readers ("every read goes through the local tool server, which applies the run's
cutoff") and Guardrails (paper only: no order tool; the build fails if the predictor is given a tool not on its list).

SDK facts (claude-agent-sdk 0.2.176, checked in the installed package): ``tool(name, description, input_schema,
annotations=None)`` decorates an async handler returning {'content': [{'type': 'text', 'text': ...}], 'is_error'?:
bool}; ``create_sdk_mcp_server(name, version, tools=[...])`` returns the config passed as ``mcp_servers={'gold':
server}``; the model sees ids 'mcp__gold__<name>'. The SDK validates every input against the tool's schema before the
handler runs (an invalid input goes back to the model as an error result) and turns a handler exception into an error
result carrying the exception text; our handler never raises, so no internal detail reaches the model.
``ToolAnnotations(maxResultSizeChars=N)`` keeps answers up to N characters inline: above that Claude Code would save
the answer to a file and show a preview the predictor could not open (it has no Read tool).

One code path for both backends: the SDK handlers and the fake model both call ``Gateway.dispatch``, so tests of the
fake model exercise exactly the code the real session runs. The gateway is thin on purpose: the time gate and the
blind lock live in goldpaper.knowledge.readers (knowledge.gate), the write rules in goldpaper.records.write_tools.
The gateway adds the tool allowlist, the input schemas, the run log of every call, the guardrail count and the
stage-2 reveal.

Stage 2 delivery: when write_opinion(stage='blind') is accepted, dispatch logs 'blind_view' (unless the write tool
already did), builds the stage-2 brief through the ``reveal`` callable the runner passes (knowledge.context.
build_stage2 + store_pack), logs 'reveal' and returns {'receipt': ..., 'stage2': <pack text>} in the same tool result,
so the session continues without being resumed.

Thread note: dispatch runs inline on the event loop's thread, not in a worker thread: each call is a few
milliseconds of local SQLite, and keeping every store call of a run on one thread means the run's state (RunState,
the run log's seq) is never touched by two threads at once. A lock still serialises calls in case a backend calls
from several threads.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import is_dataclass
from typing import Any, Callable, Mapping, Sequence

from goldpaper.contracts import content_hash
from goldpaper.knowledge.readers import Readers
from goldpaper.records.runlog import RunLog
from goldpaper.records.write_tools import WriteTools
from goldpaper.types import Brief, Problem, Receipt, RunState, to_dict

SERVER_NAME = "gold"
SERVER_VERSION = "1.0.0"
TOOL_NAMES = ("ask", "get_report", "get_finding", "get_prediction", "write_opinion", "write_prediction", "remember")
"""Must equal goldpaper.knowledge.registries.PREDICTOR_TOOLS (a test pins it)."""
READ_TOOLS = ("ask", "get_report", "get_finding", "get_prediction")
WRITE_TOOLS = ("write_opinion", "write_prediction", "remember")
COUNTED_WRITES = ("write_opinion", "write_prediction")
"""Writes whose refusals count against the two resends (records.write_tools; the runner checks both)."""
MAX_RESULT_CHARS = 100_000
"""Keep every answer inline (the stage-1 brief is under ~12,000 tokens, so every Digest and pack fits well inside)."""

# Problem codes the gateway answers with (all registered in contracts/registry/problems.json).
UNKNOWN_TOOL = "UNKNOWN_VALUE"          # a tool name not on the list (also counted as a blocked attempt)
INVALID_INPUT = "LLM_OUTPUT_INVALID"    # the input does not match the tool's schema; nothing was run or kept
INTERNAL_FAILURE = "SOURCE_FAILED"      # the reader or write tool failed inside the system; the model is not at fault

_ID_OR_HASH = re.compile(r"^(?:[a-z]{3}_[0-9A-HJKMNP-TV-Z]{26}|sha256:[0-9a-f]{64}|\d{4}-\d{2}-\d{2}T[\d:]+Z?)$")
_QUOTED_FIELDS = ("title", "statement", "excerpt", "text", "wording")
_ID_FIELDS = ("finding_id", "evidence_id", "item_id", "record_id", "report_id")


def tool_id(name: str) -> str:
    """'mcp__gold__<name>' for a name in TOOL_NAMES (ValueError otherwise)."""
    if name not in TOOL_NAMES:
        raise ValueError(f"{name!r} is not a predictor tool")
    return f"mcp__{SERVER_NAME}__{name}"


def allowed_tool_ids() -> tuple[str, ...]:
    """Every tool id the predictor may call: the gold tools plus 'Skill' (its SKILL.md files)."""
    return tuple(tool_id(n) for n in TOOL_NAMES) + ("Skill",)


def bare_name(name: str) -> str:
    """'mcp__gold__ask' → 'ask'; any other name is returned unchanged."""
    prefix = f"mcp__{SERVER_NAME}__"
    return name[len(prefix):] if name.startswith(prefix) else name


def is_refusal(answer: Mapping[str, Any]) -> bool:
    """A refused call answers with problems only (NOT_AVAILABLE_AT_CUTOFF, RECORD_LOCKED_UNTIL_BLIND, ...). A Digest
    may also carry warnings in 'problems', next to its content: that is an answer, not a refusal."""
    return bool(answer.get("problems")) and set(answer) <= {"problems"}


def answer_code(answer: Mapping[str, Any]) -> str:
    """'ok', or the problem code of a refusal, or the first error code of a rejected Receipt (for the run log)."""
    receipt = answer.get("receipt") if isinstance(answer.get("receipt"), Mapping) else answer
    if receipt.get("contract") == "receipt":
        if receipt.get("status") == "accepted":
            return "ok"
        errors = receipt.get("errors") or []
        return str(errors[0].get("code")) if errors else "rejected"
    if is_refusal(answer):
        return str(answer["problems"][0].get("code"))
    return "ok"


def tool_result(answer: Mapping[str, Any]) -> dict:
    """The SDK tool result for one answer: the JSON answer as text; a stage-2 reveal comes as a second, plain-text
    block so the predictor reads its open calls as written. is_error marks a refusal (problems only)."""
    if isinstance(answer.get("stage2"), str):
        head = {k: v for k, v in answer.items() if k != "stage2"}
        content = [{"type": "text", "text": _json(head)}, {"type": "text", "text": answer["stage2"]}]
    else:
        content = [{"type": "text", "text": _json(answer)}]
    return {"content": content, "is_error": is_refusal(answer)}


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _plain(obj: Any) -> Any:
    """JSON-ready form of what a reader or write tool returned (Receipt → receipt@1; other dataclasses → dict)."""
    if isinstance(obj, Receipt):
        return obj.contract()
    if is_dataclass(obj) and not isinstance(obj, type):
        return to_dict(obj)
    if isinstance(obj, Mapping):
        return {str(k): _plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_plain(v) for v in obj]
    return obj


def normalise_schema(schema: Mapping[str, Any]) -> dict:
    """A tool input schema the SDK, the CLI and jsonschema all read the same way: every nested 'definitions' block is
    hoisted to the root (a '$ref': '#/definitions/x' always resolves against the ROOT of the tool's schema, so a
    nested llm-output schema's own definitions would otherwise point nowhere), nested '$schema' keys are dropped, and
    the root has 'type' and 'properties'. Two different definitions under one name → ValueError (never guess)."""
    import copy

    root = copy.deepcopy(dict(schema))
    defs: dict[str, Any] = dict(root.get("definitions") or {})

    def walk(node: Any, top: bool) -> None:
        if isinstance(node, dict):
            if not top:
                node.pop("$schema", None)
                for name, d in (node.pop("definitions", None) or {}).items():
                    if name in defs and defs[name] != d:
                        raise ValueError(f"two different schema definitions named {name!r}")
                    defs[name] = d
            for k, v in list(node.items()):
                if not (top and k == "definitions"):
                    walk(v, False)
        elif isinstance(node, list):
            for v in node:
                walk(v, False)

    walk(root, True)
    for d in list(defs.values()):
        walk(d, False)
    if defs:
        root["definitions"] = defs
    root.setdefault("type", "object")
    root.setdefault("properties", {})  # the SDK reads a dict without 'properties' as {param: type}
    return root


def _resends_left(write_tools: Any, tool: str) -> int | None:
    try:
        return int(write_tools.resends_left(tool))
    except Exception:
        return None


def _input_hash(tool_input: Any) -> str:
    try:
        return content_hash(_plain(tool_input))
    except (TypeError, ValueError):
        return content_hash(repr(tool_input))


def _problem(code: str, message: str, *, field: str | None = None) -> dict:
    """The contracts' problem object (same shape as types.Problem.contract(), plus its level for the model)."""
    level = "error" if code in (INVALID_INPUT, INTERNAL_FAILURE) else "warning"
    return Problem(code=code, message=message, field=field, source="gateway", level=level).contract() | {"level": level}


class Gateway:
    """One per run. dispatch() validates the input against the tool's ToolSpec schema, calls the reader or write tool,
    logs a 'tool_call' run event (input hash and answer code), and returns a JSON-ready dict. A refused read returns
    {'problems': [...]} (NOT_AVAILABLE_AT_CUTOFF, RECORD_LOCKED_UNTIL_BLIND, ...), never an exception.

    reveal: the runner's stage-2 builder, called once after the accepted blind view: (state) → Brief (stored pack).
    Additive to the agreed signature; without it the blind Receipt is returned with a SOURCE_FAILED problem."""

    def __init__(self, *, state: RunState, readers: Readers, write_tools: WriteTools, runlog: RunLog,
                 tool_specs: Any, reveal: Callable[[RunState], Brief] | None = None):
        """tool_specs: goldpaper.knowledge.registries.predictor_tools(...) for this run."""
        self.state = state
        self.readers = readers
        self.write_tools = write_tools
        self.runlog = runlog
        self.reveal = reveal
        specs = {s.name: s for s in tool_specs}
        extra = sorted(set(specs) - set(TOOL_NAMES))
        missing = sorted(set(TOOL_NAMES) - set(specs))
        if extra or missing or len(specs) != len(list(tool_specs)):
            # PHASE1 Guardrails: "the build fails if the predictor is given a tool not on its list".
            raise ValueError(f"the predictor's tools must be exactly {TOOL_NAMES}: extra {extra}, missing {missing}")
        self.specs = specs
        self.schemas = {name: normalise_schema(spec.input_schema) for name, spec in specs.items()}
        self._validators = {name: self._validator(schema) for name, schema in self.schemas.items()}
        self._lock = threading.RLock()
        self.calls: list[dict] = []        # every call: {tool, input, answer_code, answer}, in order (archive, tests)
        self.receipts: list[dict] = []     # every receipt@1 returned
        self.failures = 0                  # internal failures (a reader or write tool raised)
        self.stage2_text: str | None = None
        self.stage2_brief: Brief | None = None
        self._quoted: dict[str, str] = {}  # quoted news strings seen in answers → their id marker (archive cut)

    @staticmethod
    def _validator(schema: Mapping[str, Any]) -> Any:
        from jsonschema.validators import Draft7Validator, validator_for
        cls = validator_for(schema, default=Draft7Validator)
        cls.check_schema(schema)
        return cls(schema)

    # ------------------------------------------------------------------ the one entry point

    def dispatch(self, name: str, tool_input: Mapping[str, Any]) -> dict:
        """Run one tool call by bare name (see TOOL_NAMES). Unknown name → {'problems': [UNKNOWN_VALUE]} and a
        guardrail count (state.blocked_tools)."""
        with self._lock:
            return self._dispatch(name, tool_input)

    def _dispatch(self, name: str, tool_input: Mapping[str, Any]) -> dict:
        ih = _input_hash(tool_input)
        if name not in self.specs:
            self.record_block(name, reason="not one of the predictor's tools")
            answer = {"problems": [_problem(UNKNOWN_TOOL, f"There is no tool called {name[:80]!r}. Your tools are: "
                                                          f"{', '.join(TOOL_NAMES)}.", field="tool")]}
            return self._done(name, tool_input, ih, answer, log=False)
        data = dict(tool_input) if isinstance(tool_input, Mapping) else None
        try:
            errors = self._input_errors(name, data)
        except Exception as exc:  # a broken tool schema: never crash the session over it, but count it
            self.failures += 1
            self._log("error", data={"tool": name, "error": type(exc).__name__, "where": "input schema"})
            errors = [_problem(INTERNAL_FAILURE, f"The input of {name} could not be checked (an internal error); "
                                                 "nothing was run.")]
        if errors:
            if name in COUNTED_WRITES and not any(e["code"] == INTERNAL_FAILURE for e in errors):
                # A write refused for its shape counts like one the write tools refuse (PHASE1: two resends, then
                # 'no decision (agent)'), so a model can't loop on malformed writes past the limit.
                rejected = self.state.rejected_writes
                rejected[name] = rejected.get(name, 0) + 1
                left = _resends_left(self.write_tools, name)
                if left is not None:
                    errors = errors + [_problem(INVALID_INPUT, f"Resends left for {name}: {left}.", field=None)]
            return self._done(name, tool_input, ih, {"problems": errors})
        data = data or {}
        if hasattr(self.readers, "last_reads"):
            self.readers.last_reads = []
        try:
            answer = self._call(name, data)
        except Exception as exc:  # a bug or a store failure: the model is told plainly, the runner sees failures
            self.failures += 1
            self._log("error", data={"tool": name, "error": type(exc).__name__})
            answer = {"problems": [_problem(INTERNAL_FAILURE, "The system could not complete this call because of an "
                                            "internal error; this was not caused by your input. Do not invent the "
                                            "missing information: continue with what you have, or say what is missing.")]}
        answer = self._done(name, tool_input, ih, answer)
        if name == "write_opinion" and data.get("stage") == "blind" and answer.get("contract") == "receipt" \
                and answer.get("status") == "accepted":
            # The write's own tool_call event is logged first, so the run log reads: blind write, blind_view, reveal.
            answer = self._after_blind(answer)
            self.calls[-1]["answer"] = answer
        return answer

    def _input_errors(self, name: str, data: dict | None) -> list[dict]:
        if data is None:
            return [_problem(INVALID_INPUT, f"The input to {name} must be a JSON object.")]
        out = []
        for e in sorted(self._validators[name].iter_errors(data), key=lambda e: list(map(str, e.path)))[:5]:
            path = "/".join(map(str, e.path)) or None
            where = f" at '{path}'" if path else ""
            out.append(_problem(INVALID_INPUT, f"Your input to {name} does not match its schema{where}: "
                                               f"{e.message[:300]}. Fix it and call again.", field=path))
        return out

    def _call(self, name: str, data: dict) -> dict:
        if name == "ask":
            producer = data.get("producer")
            rest = {k: v for k, v in data.items() if k != "producer"}
            answer = _plain(self.readers.ask(producer, rest))
            if producer == "news":
                self._collect_quoted(answer)
            return answer
        if name == "get_report":
            answer = _plain(self.readers.get_report(data["report_id"], data.get("section")))
            self._collect_quoted_if_news(answer)
            return answer
        if name == "get_finding":
            answer = _plain(self.readers.get_finding(data["finding_id"]))
            self._collect_quoted_if_news(answer)
            return answer
        if name == "get_prediction":
            parts = tuple(data.get("parts") or ("call", "snapshot", "outcome"))
            return _plain(self.readers.get_prediction(data["decision_id"], parts))
        if name == "write_opinion":
            receipt = _plain(self.write_tools.write_opinion(data["stage"], data["output"]))
            self.receipts.append(receipt)
            return receipt
        if name == "write_prediction":
            receipt = _plain(self.write_tools.write_prediction(data))
            self.receipts.append(receipt)
            return receipt
        if name == "remember":
            receipt = _plain(self.write_tools.remember(data["text"], tuple(data.get("evidence_ids") or ())))
            self.receipts.append(receipt)
            return receipt
        raise AssertionError(name)  # unreachable: names are checked against TOOL_NAMES first

    def _done(self, name: str, tool_input: Any, ih: str, answer: dict, *, log: bool = True) -> dict:
        """Record the call and log one 'tool_call' event: {tool, input_hash, answer, reads?, write?, receipt_id?}
        (records.runlog conventions, so RunLog.stage_events() can rebuild the stage order)."""
        code = answer_code(answer)
        self.calls.append({"tool": name, "input": _plain(tool_input), "answer_code": code, "answer": answer})
        if not log:
            return answer
        refs: list[str] = []
        write: dict | None = None
        receipt_id = None
        if answer.get("contract") == "receipt":
            receipt_id = answer.get("receipt_id")
            refs += [r for r in (answer.get("receipt_id"), answer.get("record_id")) if r]
        if name in WRITE_TOOLS and answer.get("contract") == "receipt" and answer.get("status") == "accepted":
            # only a stored write is a stage step (a refused attempt changes nothing; its answer code says why)
            write = {"tool": name}
            if name == "write_opinion" and isinstance(tool_input, Mapping):
                write["stage"] = tool_input.get("stage")
        digest = answer.get("digest") if isinstance(answer.get("digest"), Mapping) else answer
        if isinstance(digest.get("report_id"), str):
            refs.append(digest["report_id"])
        reads = [r for r in getattr(self.readers, "last_reads", []) or [] if isinstance(r, Mapping)] \
            if name in READ_TOOLS else []
        log_call = getattr(self.runlog, "log_tool_call", None)
        try:
            if log_call is not None:
                log_call(name, _plain(tool_input) if isinstance(tool_input, Mapping) else {"input": repr(tool_input)},
                         answer=code, reads=reads, write=write, receipt_id=receipt_id, refs=refs)
            else:
                data: dict[str, Any] = {"tool": name, "input_hash": ih, "answer": code}
                if write:
                    data["write"] = write
                if receipt_id:
                    data["receipt_id"] = receipt_id
                self.runlog.log("tool_call", "gateway", data=data, refs=tuple(refs))
        except Exception:
            self.failures += 1
        return answer

    # ------------------------------------------------------------------ the blind view and the reveal

    def _after_blind(self, receipt: dict) -> dict:
        """The blind view is stored: unlock (state), log blind_view, build and log the stage-2 reveal."""
        if not self.state.blind_receipt_id:  # the write tool sets these; set them here too if it did not
            self.state.blind_receipt_id = receipt.get("receipt_id")
        if not self.state.blind_report_id:
            self.state.blind_report_id = receipt.get("record_id")
        if not self._has_event("blind_view"):
            self._log("blind_view", data={"receipt_id": receipt.get("receipt_id"), "report_id": receipt.get("record_id")},
                      refs=[r for r in (receipt.get("receipt_id"), receipt.get("record_id")) if r])
        if self.reveal is None:
            self.failures += 1
            self._log("error", data={"tool": "write_opinion", "error": "no stage-2 builder"})
            return {"receipt": receipt, "stage2": None, "problems": [_problem(
                INTERNAL_FAILURE, "Your blind view is saved, but your open calls could not be shown. Do not write a "
                                  "final view or a call; say that the reveal failed.")]}
        try:
            brief = self.reveal(self.state)
        except Exception as exc:
            self.failures += 1
            self._log("error", data={"tool": "reveal", "error": type(exc).__name__})
            return {"receipt": receipt, "stage2": None, "problems": [_problem(
                INTERNAL_FAILURE, "Your blind view is saved, but your open calls could not be shown because of an "
                                  "internal error. Do not write a final view or a call; say that the reveal failed.")]}
        self.state.revealed = True
        self.stage2_text, self.stage2_brief = brief.text, brief
        self._log("reveal", data={"pack_hash": brief.pack_hash, "open_calls": len(brief.open_calls),
                                  "token_estimate": brief.token_estimate},
                  refs=[c.prediction_id for c in brief.open_calls])
        return {"receipt": receipt, "stage2": brief.text}

    def _has_event(self, type_: str) -> bool:
        try:
            return any(e.get("type") == type_ for e in self.runlog.stage_events())
        except Exception:
            return False

    # ------------------------------------------------------------------ guardrail and logging

    def record_block(self, tool_name: str, reason: str | None = None) -> int:
        """Count one blocked tool attempt (PHASE1 Guardrails: 3 in one run end the session) and log a 'refusal'
        event. Returns the run's total. The PreToolUse hook of both backends calls this."""
        self.state.blocked_tools += 1
        self._log("refusal", actor="guardrail",
                  data={"tool": str(tool_name)[:120], "reason": reason or "not on the allowlist",
                        "blocked_total": self.state.blocked_tools})
        return self.state.blocked_tools

    def _log(self, type_: str, *, actor: str = "gateway", data: Mapping[str, Any] | None = None,
             refs: Sequence[str] = ()) -> None:
        try:
            self.runlog.log(type_, actor, data=data or {}, refs=tuple(refs))  # type: ignore[arg-type]
        except Exception:
            # The run log is written through the single writer; if it fails the call still answers, and the
            # failure is counted so the runner does not report a clean run.
            self.failures += 1

    # ------------------------------------------------------------------ quoted news (for the run archive)

    def _collect_quoted_if_news(self, answer: Mapping[str, Any]) -> None:
        for part in (answer, answer.get("report"), answer.get("digest")):
            if not isinstance(part, Mapping):
                continue
            producer = part.get("producer")
            name = producer.get("name") if isinstance(producer, Mapping) else producer
            if name == "news":
                self._collect_quoted(answer)
                return
        if answer.get("report_id") and isinstance(answer.get("finding"), Mapping):
            self._collect_quoted(answer)  # get_finding: quoted text of any producer's finding is cut the same way

    def _collect_quoted(self, answer: Any, marker: str | None = None) -> None:
        """Remember the quoted news strings in a news answer, each with an id marker, so the run archive keeps
        quoted news only as ids and hashes (PHASE1 Logs; Q6)."""
        if isinstance(answer, Mapping):
            ident = next((answer[k] for k in _ID_FIELDS if isinstance(answer.get(k), str)), None)
            here = marker
            if ident:
                here = f"[quoted news cut: {ident}" + (f" {answer['content_hash']}" if isinstance(
                    answer.get("content_hash"), str) else "") + "]"
            for k, v in answer.items():
                if k in _QUOTED_FIELDS and isinstance(v, str) and len(v) >= 20 and not _ID_OR_HASH.match(v):
                    self._quoted.setdefault(v, here or "[quoted news cut]")
                else:
                    self._collect_quoted(v, here)
        elif isinstance(answer, list):
            for v in answer:
                self._collect_quoted(v, marker)

    def quoted_news(self) -> dict[str, str]:
        """{quoted string: marker} for every news string this run's answers carried."""
        return dict(self._quoted)

    # ------------------------------------------------------------------ the SDK server

    def sdk_server(self) -> Any:
        """The claude_agent_sdk McpSdkServerConfig for mcp_servers={'gold': ...}: one @tool per TOOL_NAMES entry whose
        handler calls dispatch() inline (see the module note on threads) and returns its JSON as text."""
        from claude_agent_sdk import ToolAnnotations, create_sdk_mcp_server, tool

        tools = []
        for name in TOOL_NAMES:
            spec = self.specs[name]
            schema = self.schemas[name]   # the same schema dispatch validates against (normalise_schema)
            annotations = ToolAnnotations(readOnlyHint=name in READ_TOOLS, destructiveHint=False, openWorldHint=False,
                                          maxResultSizeChars=MAX_RESULT_CHARS)
            tools.append(tool(name, spec.description, schema, annotations=annotations)(self._handler(name)))
        return create_sdk_mcp_server(SERVER_NAME, SERVER_VERSION, tools=tools)

    def _handler(self, name: str) -> Callable[[dict], Any]:
        async def handle(args: dict) -> dict:
            return tool_result(self.dispatch(name, args))
        handle.__name__ = f"gold_{name}"
        return handle
