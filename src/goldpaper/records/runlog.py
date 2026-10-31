"""The run log: every step of a run, hash-chained (ARCHITECTURE P4 log_event(RunEvent)). Owner: builder 'knowledge'.

PHASE1 Logs: "Run log: every step, hash-chained; one archive folder per run, kept forever, with the full Claude
transcript copied in (quoted news cut to id and fingerprint) before its settings folder is wiped." Research 10 §8: the
run events blind_view and reveal mark the stages; reference.stage_problems() must find no problem in a run's log.

Event data conventions (so stage_events() can rebuild what reference.stage_problems() checks):
- tool_call: {tool, input_hash, answer: 'ok' | problem code, reads?: [{read, answer}], write?: {tool, stage?},
  receipt_id?}. `reads` holds the gateway descriptors a reader checked (goldpaper.knowledge.readers.Readers.last_reads);
  log_tool_call() builds this for the gateway.
- blind_view: {receipt_id, report_id}; reveal: {pack_hash}. Each stage marker is logged at most once per run: a second
  log('blind_view') or log('reveal') returns the first event unchanged, so the write tools and the gateway may both log
  the marker without doubling it.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from goldpaper.contracts import content_hash
from goldpaper.data.writer import StoreWriter
from goldpaper.timeutil import Clock, to_utc_str
from goldpaper.types import RecordId, RunEvent, RunEventType

ONCE_PER_RUN = ("blind_view", "reveal")


class RunLog:
    """Appends RunEvents for one run with consecutive seq (1, 2, ...) through the writer, which chains them."""

    def __init__(self, *, run_id: RecordId, writer: StoreWriter, clock: Clock, start_seq: int = 0):
        self.run_id = run_id
        self.writer = writer
        self.clock = clock
        self.seq = start_seq
        self.events: list[RunEvent] = []

    def log(self, type: RunEventType, actor: str, *, data: Mapping[str, Any] | None = None,
            refs: Sequence[str] = (), payload_ref: str | None = None) -> RunEvent:
        """Append one event and return it as stored (with prev_hash and hash). actor: 'system', 'runner', 'gateway',
        'predictor', or a tool name. A tool_call event's data holds {tool, input_hash, answer: 'ok' | problem code}."""
        if type in ONCE_PER_RUN:
            earlier = next((e for e in self.events if e.type == type), None)
            if earlier is not None:
                return earlier
        event = RunEvent(run_id=self.run_id, seq=self.seq + 1, ts=to_utc_str(self.clock.now()), actor=actor,
                         type=type, payload_ref=payload_ref, refs=tuple(refs), data=dict(data or {}))
        stored = self.writer.append_run_event(event)
        self.seq = stored.seq
        self.events.append(stored)
        return stored

    def log_tool_call(self, tool: str, tool_input: Mapping[str, Any], *, answer: str = "ok",
                      reads: Sequence[Mapping[str, Any]] = (), write: Mapping[str, Any] | None = None,
                      receipt_id: str | None = None, refs: Sequence[str] = (), actor: str = "gateway") -> RunEvent:
        """A 'tool_call' event in the shape stage_events() reads: the input is stored only as its hash; reads are the
        gateway descriptors with their answers; write is {tool, stage?} for write tools."""
        data: dict[str, Any] = {"tool": tool, "input_hash": content_hash(dict(tool_input)), "answer": answer}
        if reads:
            data["reads"] = [{"read": dict(r["read"]), "answer": r.get("answer", "ok")} for r in reads]
        if write is not None:
            data["write"] = dict(write)
        if receipt_id:
            data["receipt_id"] = receipt_id
        return self.log("tool_call", actor, data=data, refs=refs)

    def stage_events(self) -> list[dict]:
        """This run's events in the shape reference.stage_problems() takes ({seq, type, read?, answer?, write?,
        receipt_id?}), so tests and the runner's post-check can assert the stage order. A tool call that checked
        several reads (get_prediction: the call, its snapshot, its outcome) gives one entry per read, same seq."""
        out: list[dict] = []
        for e in self.events:
            d = e.data
            if e.type == "blind_view":
                rid = d.get("receipt_id") or next((r for r in e.refs if r.startswith("rcp_")), None)
                out.append({"seq": e.seq, "type": e.type, "receipt_id": rid})
            elif e.type == "tool_call" and d.get("reads"):
                for r in d["reads"]:
                    out.append({"seq": e.seq, "type": e.type, "read": r["read"], "answer": r.get("answer", "ok")})
                if d.get("write"):
                    out.append({"seq": e.seq, "type": e.type, "write": d["write"]})
            elif e.type == "tool_call" and d.get("read"):
                out.append({"seq": e.seq, "type": e.type, "read": d["read"], "answer": d.get("answer", "ok")})
            elif e.type == "tool_call" and d.get("write"):
                out.append({"seq": e.seq, "type": e.type, "write": d["write"]})
            else:
                out.append({"seq": e.seq, "type": e.type})
        return out
