"""The time gate and the blind lock: production versions of tests/contract/reference.py's rules. Owner: 'knowledge'.

PHASE1 Readers: "Anything stored after the cutoff answers 'not available at cutoff'"; "Until the blind view is stored,
open calls and other runs' predictor reports answer 'locked'". SCHEMA §16.2 (the gate) and §16.3 (the lock); research
10 §8 (what Idea 8 puts in P1). Each function must give the same answer as its reference twin for every input; the
tests in tests/knowledge/ compare them on the contract examples and on synthetic data (reference.readable, gate_view,
blind_locked, gateway, stage_problems).

Besides the four reference twins this module holds the gate views of the Phase 1 data rows (observations and news
items have no contract record shape, so their gate view is built here from the row's own fields) and `gate_run_for`,
which turns a Cutoff into the dict the gate reads.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

from goldpaper.types import NewsItem, Observation, RunState, StoredRecord

NOT_AVAILABLE = "NOT_AVAILABLE_AT_CUTOFF"
LOCKED = "RECORD_LOCKED_UNTIL_BLIND"
BLIND_LOCKED_TOOLS = ("open_items", "remaining_move_after_costs")
BLIND_LOCKED_RECORD_TYPES = ("account", "position", "exit", "case", "case_event")
DECISION_RECORD_TYPES = ("prediction", "snapshot", "decision")


def _utc(s: str) -> datetime:
    """A stored time as an aware UTC datetime, parsed exactly as reference.utc does (so both accept the same inputs)."""
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


# ------------------------------------------------------------------ the time gate (SCHEMA §16.2)

def gate_view(record_type: str, body: Mapping[str, Any]) -> dict:
    """The fields the gate reads from any stored record (reference.gate_view): a 1.0 Report has no stored_at, read it
    as created_at; records without an as_of count from stored_at."""
    if record_type == "report":
        return {"root_run_id": body["run"]["root_run_id"], "mode": body["run"]["mode"], "as_of": body["as_of"],
                "stored_at": body.get("stored_at") or body["created_at"], "available_at": None}
    run = body.get("run") or {}
    return {"root_run_id": run.get("root_run_id"), "mode": run.get("mode", body.get("mode")),
            "as_of": body.get("as_of") or body["stored_at"], "stored_at": body["stored_at"],
            "available_at": body.get("available_at")}


def readable(record: Mapping[str, Any], run: Mapping[str, Any]) -> bool:
    """reference.readable: (a) same root and as_of ≤ T; or (b) live and stored_at ≤ T; or (c) a backfill run reading a
    live or backfill record with available_at ≤ T. Replay, test and backfill records are never readable by another
    root."""
    t = _utc(run["as_of"])
    if record.get("root_run_id") and record["root_run_id"] == run["root_run_id"] and _utc(record["as_of"]) <= t:
        return True
    if record["mode"] == "live" and _utc(record["stored_at"]) <= t:
        return True
    if (run["mode"] == "backfill" and record["mode"] in ("live", "backfill") and record.get("available_at")
            and _utc(record["available_at"]) <= t):
        return True
    return False


# ------------------------------------------------------------------ the blind lock (SCHEMA §16.3)

def blind_locked(read: Mapping[str, Any], run: Mapping[str, Any]) -> bool:
    """reference.blind_locked: nothing is locked once run['blind_receipt_id'] is set; before that, open decisions,
    the account, positions, exits, cases, open_items, remaining_move_after_costs, memory_analyst and other runs'
    predictor Reports and Digests are locked. A specialist (reader other than the predictor) reads its own cases
    through last_run."""
    if run.get("blind_receipt_id"):
        return False
    if read.get("record_type") in ("case", "case_event") and read.get("tool") == "last_run" \
            and read.get("reader", "predictor") != "predictor":
        return False
    rt = read.get("record_type")
    return (read.get("tool") in BLIND_LOCKED_TOOLS
            or rt in BLIND_LOCKED_RECORD_TYPES
            or (rt in DECISION_RECORD_TYPES and read.get("status") == "open")
            or read.get("producer") == "memory_analyst"
            or (rt in ("report", "digest") and read.get("producer") == "predictor"
                and read.get("root_run_id") != run["root_run_id"]))


def gateway(read: Mapping[str, Any], run: Mapping[str, Any]) -> str | None:
    """reference.gateway: None (the data may be returned) or the problem code. The gate comes first: a record past it
    does not exist for this run, so a lock answer can't reveal that a later record exists."""
    if read.get("gate") is not None and not readable(read["gate"], run):
        return NOT_AVAILABLE
    if blind_locked(read, run):
        return LOCKED
    return None


# ------------------------------------------------------------------ gate views of Phase 1 rows and records

def observation_gate(obs: Observation) -> dict:
    """An observation's gate view: data rows have no run, so only rule (b) (live, stored_at ≤ T) or, for a backfill
    study, rule (c) (available_at ≤ T) can make them readable. A row not yet stored is never readable."""
    return {"root_run_id": None, "mode": obs.mode, "as_of": obs.observed_at,
            "stored_at": obs.stored_at or "9999-12-31T23:59:59Z", "available_at": obs.available_at}


def news_gate(item: NewsItem) -> dict:
    """A news item version's gate view (same rules as an observation): its own stored_at, never the publish time."""
    return {"root_run_id": None, "mode": item.mode, "as_of": item.first_stored_at or item.stored_at
            or "9999-12-31T23:59:59Z", "stored_at": item.stored_at or "9999-12-31T23:59:59Z",
            "available_at": item.available_at}


def record_gate(stored: StoredRecord) -> dict:
    """The gate view of a stored record: reference.gate_view on its body when the body carries the fields (Reports,
    predictions, snapshots, outcomes), else the row's own run, as_of and stored_at (StoredRecord.gate_view)."""
    body = stored.body
    try:
        if stored.record_type == "report" or "stored_at" in body:
            gv = gate_view(stored.record_type, body)
            if gv["mode"] is not None:
                return gv
    except (KeyError, TypeError):
        pass
    return stored.gate_view()


def gate_run(state: RunState) -> dict:
    """The run dict gateway() takes for this run (RunState.gate_run(): cutoff fields plus blind_receipt_id)."""
    return state.gate_run()
