"""The run log: every step of a run, hash-chained by the writer; blind_view and reveal at most once."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from goldpaper.contracts import content_hash
from goldpaper.data.writer import StoreWriter
from goldpaper.timeutil import Clock, to_utc_str
from goldpaper.types import RecordId, RunEvent, RunEventType


class RunLog:

    def __init__(self, *, run_id: RecordId, writer: StoreWriter, clock: Clock, start_seq: int = 0):
        self.run_id, self.writer, self.clock, self.seq = run_id, writer, clock, start_seq
        self.events: list[RunEvent] = []

    def log(self, type: RunEventType, actor: str, *, data: Mapping[str, Any] | None = None,
            refs: Sequence[str] = (), payload_ref: str | None = None) -> RunEvent:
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
        """A 'tool_call' event: the input only as its hash, with the reads the gateway checked."""
        data: dict[str, Any] = {"tool": tool, "input_hash": content_hash(dict(tool_input)), "answer": answer}
        if reads:
            data["reads"] = [{"read": dict(r["read"]), "answer": r["answer"]} for r in reads]
        if write is not None:
            data["write"] = dict(write)
        if receipt_id:
            data["receipt_id"] = receipt_id
        return self.log("tool_call", "gateway", data=data, refs=refs)

    def stage_events(self) -> list[dict]:
        """Events in reference.stage_problems() shape."""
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
