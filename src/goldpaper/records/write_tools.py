"""The write tools: write_reasoning (scenarios argued for and against, a pre-mortem) and write_decision (BUY n, SELL n
or HOLD, with its decision snapshot); their Receipts. The model writes only judgement and the ids or URLs it cites as
evidence; code fills every other id, time and price."""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence

from goldpaper.config import Rules, Settings
from goldpaper.contracts import Registries, assert_valid, bytes_hash, content_hash, dec, dec_str
from goldpaper.data.db import SqliteStoreReader
from goldpaper.data.writer import StoreWriter
from goldpaper.decision import ledger
from goldpaper.ids import new_id
from goldpaper.knowledge import reports as rp
from goldpaper.records.runlog import RunLog
from goldpaper.timeutil import Clock, slot_at, to_utc_str
from goldpaper.types import Observation, PendingRecord, Problem, Receipt, RecordId, RunState, StoredRecord, to_dict

INVALID = "LLM_OUTPUT_INVALID"
MARKET_SERIES = ((rp.TT_SERIES, "sell"), (rp.TT_SERIES, "buy"), (rp.WORLD_SERIES, "spot"), (rp.FX_SERIES, "buy"),
                 (rp.FX_SERIES, "sell"))
PLACEHOLDER_HASH = "sha256:" + "0" * 64   # a hash the writer fills (a link or the chain)
PROVENANCE_KEYS = ("session_id", "model", "claude_code_version", "policy_hash", "release_tag")
_SENTENCE = re.compile(r"(?<=[a-z0-9%)][.!?])\s+(?=[A-Z\"])")


def _fe(message: str, field: str | None) -> Problem:
    return Problem(code=INVALID, message=message, field=field, level="error")


def sentences(text: str) -> int:
    """A sentence ends at '.', '!' or '?' after a small letter, digit, % or ')' and before a capital: 'U.S.', 'vs.',
    'Rs.' do not end one."""
    return len([p for p in _SENTENCE.split(text.strip()) if p.strip()])


def decisions_on(store: SqliteStoreReader, as_of: str, slots: Sequence[str]) -> list[StoredRecord]:
    """One decision per run slot (Q13), whatever the attempt."""
    slot = slot_at(as_of, slots)
    return [d for d in store.records("decision") if slot_at(d.as_of, slots) == slot]


def receipt(action: str, record_type: str, *, run_id: RecordId, clock: Clock, stored: StoredRecord | None = None,
            errors: Sequence[Problem] = (), warnings: Sequence[Problem] = ()) -> Receipt:
    """Accepted when a record was stored, else rejected with its errors."""
    now = clock.now()
    r = Receipt(receipt_id=new_id("rcp", now), action=action, record_type=record_type,
                record_id=stored and stored.record_id, status="accepted" if stored else "rejected",
                hash=stored and stored.hash, prev_hash=stored and stored.prev_hash, created_at=to_utc_str(now),
                run_id=run_id, errors=tuple(errors), warnings=tuple(warnings))
    assert_valid(r.contract(), "receipt")
    return r


def agent_file_hashes(agent_home: Path) -> list[dict]:
    """{path, hash} of CLAUDE.md, GOAL.md and every skill file, by path relative to agent_home."""
    home = Path(agent_home).resolve()
    files = [home / "CLAUDE.md", home / "GOAL.md", *(home / ".claude" / "skills").rglob("*")]
    return sorted(({"path": p.resolve().relative_to(home).as_posix(), "hash": bytes_hash(p.read_bytes())}
                   for p in files if p.is_file()), key=lambda d: d["path"])


def named_file_hashes(files: Sequence[Mapping[str, str]]) -> dict:
    entries = sorted(({"path": f["path"], "hash": f["hash"]} for f in files), key=lambda d: d["path"])
    skills = [e for e in entries if ".claude" in PurePosixPath(e["path"]).parts]
    top = {PurePosixPath(e["path"]).name: e["hash"] for e in entries if e not in skills}
    if "CLAUDE.md" not in top or "GOAL.md" not in top:
        raise ValueError("a decision snapshot needs the hashes of CLAUDE.md and GOAL.md")
    return {"prompt": top["CLAUDE.md"], "agent_files": content_hash(entries), "goal": top["GOAL.md"],
            "playbooks": content_hash(skills)}


def build_snapshot(state: RunState, *, snapshot_id: RecordId, decision_id: RecordId,
                   decision_kind: str, market_values: Sequence[Mapping[str, Any]],
                   provenance: Mapping[str, Any], files: Sequence[Mapping[str, str]]) -> PendingRecord:
    """What the model saw, from the run state; decision_hash is linked to the decision in the batch."""
    c = state.cutoff
    if state.reasoning_id is None or not state.brief_hash:
        raise ValueError("a decision snapshot needs this run's brief and reasoning")
    seen = [{k: s[k] for k in ("report_id", "content_hash", "signals", "digest_builder_version")} for s in state.seen]
    body = {
        "contract": "snapshot", "schema_version": "1.0", "snapshot_id": snapshot_id, "decision_id": decision_id,
        "decision_kind": decision_kind, "decision_hash": PLACEHOLDER_HASH,
        "run": to_dict(c.ref()), "as_of": c.as_of, "stored_at": c.as_of, "signals": c.signals,
        "brief": state.brief_hash, "seen": [s for i, s in enumerate(seen) if s not in seen[:i]][:200],
        "read_ids": list(dict.fromkeys(state.read_ids))[:10000], "web": [dict(w) for w in state.web[:200]],
        "reasoning_ref": state.reasoning_id,
        "market_values": [dict(m) for m in market_values],
        "provenance": {k: provenance[k] for k in PROVENANCE_KEYS} | {"file_hashes": named_file_hashes(files)},
    }
    assert_valid(body, "snapshot")
    return PendingRecord(record_type="snapshot", record_id=snapshot_id, body=body, run=c.ref(), as_of=c.as_of,
                         links={"decision_hash": (0, "hash")})


class WriteTools:

    def __init__(self, *, state: RunState, store: SqliteStoreReader, writer: StoreWriter, registries: Registries,
                 rules: Rules, settings: Settings, clock: Clock, provenance: Mapping[str, Any], runlog: RunLog):
        self.state, self.store, self.writer, self.registries = state, store, writer, registries
        self.rules, self.settings, self.clock = rules, settings, clock
        self.provenance, self.runlog = provenance, runlog

    def _log(self, type_: str, data: Mapping[str, Any], refs: Sequence[str]) -> None:
        self.runlog.log(type_, "write_tools", data=data, refs=refs)

    def _store_receipt(self, receipt: Receipt) -> Receipt:
        c = self.state.cutoff
        body = {"receipt": receipt.contract(), "receipt_id": receipt.receipt_id, "record_id": receipt.record_id,
                "action": receipt.action, "status": receipt.status}
        self.writer.append_records([PendingRecord(record_type="receipt", record_id=receipt.receipt_id, body=body,
                                                  run=c.ref(), as_of=c.as_of)])
        return receipt

    def _refuse(self, tool: str, record_type: str, errors: Sequence[Problem]) -> Receipt:
        r = receipt(tool, record_type, run_id=self.state.cutoff.run_id, clock=self.clock, errors=errors)
        self._log("refusal", {"tool": tool, "receipt_id": r.receipt_id, "errors": [p.contract() for p in r.errors]},
                  [r.receipt_id])
        return self._store_receipt(r)

    def _accept(self, tool: str, pending: Sequence[PendingRecord]) -> tuple[list[StoredRecord], Receipt]:
        stored = self.writer.append_records(pending)
        return stored, self._store_receipt(receipt(tool, stored[0].record_type, run_id=self.state.cutoff.run_id,
                                                   clock=self.clock, stored=stored[0]))

    def _shown_ids(self) -> set[str]:
        """Ids this run showed the model: what it read (the snapshot's read_ids: the brief's prices, reports, history
        rows, news items, rates) and the findings, metrics and evidence inside the reports it read."""
        ids = set(self.state.read_ids)
        reports = [self.store.record(i).body for i in ids if i.startswith("rpt_")]
        return ids | {x[k] for r in reports for part, k in (("findings", "finding_id"), ("metrics", "metric_id"),
                                                             ("evidence", "evidence_id")) for x in r[part]}

    def write_reasoning(self, tool_input: Mapping[str, Any]) -> Receipt:
        """Once per run, before the decision: competing scenarios, at least one up and one down, each citing ids this
        run showed or URLs it searched or fetched; then a pre-mortem."""
        st, tool = self.state, "write_reasoning"
        if st.reasoning_id:
            return self._refuse(tool, "reasoning", [_fe("Your reasoning is already stored; now write your decision "
                                                        "with write_decision.", None)])
        scenarios, shown = tool_input["scenarios"], self._shown_ids() | {u for w in st.web for u in w["urls"]}
        errors = [_fe(f"No scenario has the TT-bar going {d}: argue at least one way up and one way down.",
                      "scenarios") for d in ("up", "down") if d not in {s["direction"] for s in scenarios}]
        errors += [_fe(f"Scenario {i + 1} cites {h[:200]}, which this run did not show you: cite only ids from the "
                       "brief or a tool answer, or URLs you searched or fetched in this run.",
                       f"scenarios/{i}/evidence")
                   for i, s in enumerate(scenarios) for h in s["evidence"] if h not in shown]
        if errors:
            return self._refuse(tool, "reasoning", errors)
        c, now = st.cutoff, self.clock.now()
        rid = new_id("rsn", now)
        body = {"contract": "reasoning", "schema_version": "1.0", "reasoning_id": rid, "written_at": to_utc_str(now),
                "as_of": c.as_of, "stored_at": to_utc_str(now), "run": to_dict(c.ref()), "scenarios": scenarios,
                "premortem": tool_input["premortem"]}
        (stored,), r = self._accept(tool, [PendingRecord(record_type="reasoning", record_id=rid, body=body,
                                                         run=c.ref(), as_of=c.as_of)])
        st.reasoning_id = rid
        self._log("reasoning", {"tool": tool, "reasoning_id": rid, "receipt_id": r.receipt_id, "hash": stored.hash},
                  [rid, r.receipt_id])
        return r

    def write_decision(self, tool_input: Mapping[str, Any]) -> Receipt:
        """One decision per run slot, after the reasoning: the decision and its snapshot in one batch."""
        st, tool = self.state, "write_decision"
        action, k = tool_input["action"], sentences(tool_input["reason"])
        n = 0 if action == "HOLD" else tool_input.get("tolas")
        order = ("This run's decision is already stored; there is one decision per run."
                 if decisions_on(self.store, st.cutoff.as_of, self.rules.run_slots_pkt) else
                 "Write your reasoning first (write_reasoning): competing scenarios argued for and against, then a "
                 "pre-mortem." if not st.reasoning_id else None)
        if order:
            return self._refuse(tool, "decision", [_fe(order, "action")])
        errors = [_fe(m, f) for bad, m, f in (
            (n is None, f"{action} needs tolas: a whole number of at least 1.", "tolas"),
            (k not in (1, 2), f"reason must be one or two sentences; yours has {k}.", "reason")) if bad]
        rows = {key: rp.readable_latest(self.store, st, *key) for key in MARKET_SERIES}
        sell, buy = rows[(rp.TT_SERIES, "sell")], rows[(rp.TT_SERIES, "buy")]
        if not errors and (sell is None or buy is None):
            errors = [_fe("No TT-bar buy and sell were stored by the cutoff, so nothing can be filled in this run.",
                          "action")]
        if not errors and (why := ledger.refusal(ledger.book_of(ledger.decisions(self.store, st.cutoff), self.rules),
                                                 action, n, dec(sell.value), self.rules)):
            errors = [_fe(why, "tolas")]
        if errors:
            return self._refuse(tool, "decision", errors)
        return self._store_decision(action, n, tool_input["reason"].strip(), rows)

    def _fill(self, action: str, n: int, obs: Observation) -> dict | None:
        if action == "HOLD":
            return None
        price, packing = dec(obs.value), self.rules.packing_per_tola_pkr if action == "BUY" else Decimal(0)
        return {"series": obs.name, "side": obs.side, "price": dec_str(price, 2),
                "packing_per_tola": dec_str(packing, 2), "amount": dec_str(n * (price + packing), 2),
                "observation_id": obs.observation_id}

    def _store_decision(self, action: str, n: int, reason: str, rows: Mapping[tuple[str, str], Observation | None]
                        ) -> Receipt:
        st, c, now = self.state, self.state.cutoff, self.clock.now()
        ids = (new_id("dcn", now), new_id("snp", now))
        side = "sell" if action == "BUY" else "buy"
        body = {
            "contract": "decision", "schema_version": "1.0", "decision_id": ids[0], "written_at": to_utc_str(now),
            "as_of": c.as_of, "stored_at": to_utc_str(now), "run": to_dict(c.ref()), "asset": rp.ASSET,
            "action": action, "tolas": n, "reason": reason, "fill": self._fill(action, n, rows[(rp.TT_SERIES, side)]),
            "market_conditions": [{"name": k, "side": s, "value": dec_str(o.value, 4), "observed_at": o.observed_at}
                                  for (k, s), o in rows.items() if o is not None],
            "provenance": {k: self.provenance[k] for k in PROVENANCE_KEYS}, "snapshot_ref": ids[1], "prev_hash": None,
            "hash": PLACEHOLDER_HASH,
        }
        snap = build_snapshot(st, snapshot_id=ids[1], decision_id=ids[0], decision_kind=action,
                              market_values=body["market_conditions"], provenance=body["provenance"],
                              files=agent_file_hashes(self.settings.agent_home))
        stored, _ = self.writer.append_records([PendingRecord(
            record_type="decision", record_id=ids[0], body=body, run=c.ref(), as_of=c.as_of), snap])
        st.decision_id = ids[0]   # the decision is stored; a failed receipt write below must not hide it
        r = self._store_receipt(receipt("write_decision", "decision", run_id=c.run_id, clock=self.clock,
                                        stored=stored))
        self._log("decision", {"tool": "write_decision", "decision_id": ids[0], "snapshot_id": ids[1],
                               "receipt_id": r.receipt_id, "hash": stored.hash, "action": action, "tolas": n},
                  [ids[0], ids[1], r.receipt_id])
        return r
