"""The run log: every step of a run, hash-chained by the writer (PHASE1 Logs). Owner: 'knowledge'.

A tool_call event's data is {tool, input_hash, answer: 'ok' | problem code, reads?: [{read, answer}], write?: {tool,
stage?}, receipt_id?}; blind_view is {receipt_id, report_id}; reveal is {pack_hash}. blind_view and reveal are logged at
most once per run. stage_events() rebuilds what reference.stage_problems() checks.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from goldpaper.contracts import content_hash
from goldpaper.data.writer import StoreWriter
from goldpaper.timeutil import Clock, to_utc_str
from goldpaper.types import RecordId, RunEvent, RunEventType


class RunLog:
    """Appends one run's events with consecutive seq through the writer; start_seq continues an earlier log."""

    def __init__(self, *, run_id: RecordId, writer: StoreWriter, clock: Clock, start_seq: int = 0):
        self.run_id, self.writer, self.clock, self.seq = run_id, writer, clock, start_seq
        self.events: list[RunEvent] = []

    def log(self, type: RunEventType, actor: str, *, data: Mapping[str, Any] | None = None,
            refs: Sequence[str] = (), payload_ref: str | None = None) -> RunEvent:
        """Append one event and return it as stored. actor: 'runner', 'gateway', 'predictor', 'write_tools', ..."""
        earlier = next((e for e in self.events if e.type == type), None)
        if type in ("blind_view", "reveal") and earlier is not None:
            return earlier
        stored = self.writer.append_run_event(RunEvent(
            run_id=self.run_id, seq=self.seq + 1, ts=to_utc_str(self.clock.now()), actor=actor, type=type,
            payload_ref=payload_ref, refs=tuple(refs), data=dict(data or {})))
        self.seq = stored.seq
        self.events.append(stored)
        return stored

    def log_tool_call(self, tool: str, tool_input: Mapping[str, Any], *, answer: str = "ok",
                      reads: Sequence[Mapping[str, Any]] = (), write: Mapping[str, Any] | None = None,
                      receipt_id: str | None = None, refs: Sequence[str] = ()) -> RunEvent:
        """A 'tool_call' event: the input only as its hash; reads are the gateway descriptors with their answers."""
        data: dict[str, Any] = {"tool": tool, "input_hash": content_hash(dict(tool_input)), "answer": answer}
        if reads:
            data["reads"] = [{"read": dict(r["read"]), "answer": r["answer"]} for r in reads]
        if write is not None:
            data["write"] = dict(write)
        if receipt_id:
            data["receipt_id"] = receipt_id
        return self.log("tool_call", "gateway", data=data, refs=refs)

    def stage_events(self) -> list[dict]:
        """Events in reference.stage_problems() shape: one entry per read a tool call checked (same seq), one per
        stored write, the blind_view with its receipt id, every other event by type."""
        out: list[dict] = []
        for e in self.events:
            d = e.data
            if e.type == "blind_view":
                out.append({"seq": e.seq, "type": e.type, "receipt_id": d.get("receipt_id")})
            elif e.type == "tool_call" and (d.get("reads") or d.get("write")):
                out += [{"seq": e.seq, "type": e.type, "read": r["read"], "answer": r["answer"]}
                        for r in d.get("reads", [])]
                out += [{"seq": e.seq, "type": e.type, "write": d["write"]}] if d.get("write") else []
            else:
                out.append({"seq": e.seq, "type": e.type})
        return out
