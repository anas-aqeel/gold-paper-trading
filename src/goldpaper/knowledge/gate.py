"""The time gate and the blind lock: twins of reference.py (readable, gate_view, blind_locked, gateway)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

from goldpaper.types import NewsItem, Observation, StoredRecord

NOT_AVAILABLE = "NOT_AVAILABLE_AT_CUTOFF"
LOCKED = "RECORD_LOCKED_UNTIL_BLIND"
DECISION_RECORD_TYPES = ("prediction", "snapshot")


def _utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def gate_view(record_type: str, body: Mapping[str, Any]) -> dict:
    """reference.gate_view."""
    if record_type == "report":
        return {"root_run_id": body["run"]["root_run_id"], "mode": body["run"]["mode"], "as_of": body["as_of"],
                "stored_at": body.get("stored_at") or body["created_at"], "available_at": None}
    run = body.get("run") or {}
    return {"root_run_id": run.get("root_run_id"), "mode": run.get("mode", body.get("mode")),
            "as_of": body.get("as_of") or body["stored_at"], "stored_at": body["stored_at"],
            "available_at": body.get("available_at")}


def readable(record: Mapping[str, Any], run: Mapping[str, Any]) -> bool:
    """reference.readable: same root and as_of ≤ T; live and stored_at ≤ T; or backfill with available_at ≤ T."""
    t = _utc(run["as_of"])
    if record.get("root_run_id") and record["root_run_id"] == run["root_run_id"] and _utc(record["as_of"]) <= t:
        return True
    if record["mode"] == "live" and _utc(record["stored_at"]) <= t:
        return True
    if (run["mode"] == "backfill" and record["mode"] in ("live", "backfill") and record.get("available_at")
            and _utc(record["available_at"]) <= t):
        return True
    return False


def blind_locked(read: Mapping[str, Any], run: Mapping[str, Any]) -> bool:
    """reference.blind_locked: open calls and other runs' predictor Reports until the blind receipt."""
    if run.get("blind_receipt_id"):
        return False
    rt = read.get("record_type")
    return ((rt in DECISION_RECORD_TYPES and read.get("status") == "open")
            or (rt in ("report", "digest") and read.get("producer") == "predictor"
                and read.get("root_run_id") != run["root_run_id"]))


def gateway(read: Mapping[str, Any], run: Mapping[str, Any]) -> str | None:
    """reference.gateway: the gate first, so a lock answer can't reveal that a later record exists."""
    if read.get("gate") is not None and not readable(read["gate"], run):
        return NOT_AVAILABLE
    if blind_locked(read, run):
        return LOCKED
    return None


def observation_gate(obs: Observation) -> dict:
    return {"root_run_id": None, "mode": obs.mode, "as_of": obs.observed_at, "stored_at": obs.stored_at,
            "available_at": obs.available_at}


def news_gate(item: NewsItem) -> dict:
    return {"root_run_id": None, "mode": item.mode, "as_of": item.first_stored_at, "stored_at": item.stored_at,
            "available_at": item.available_at}


def record_gate(stored: StoredRecord) -> dict:
    """gate_view of the body when it carries the gate fields, else the row's own."""
    if stored.record_type == "report" or "stored_at" in stored.body:
        return gate_view(stored.record_type, stored.body)
    r = stored.run
    return {"root_run_id": r.root_run_id if r else None, "mode": r.mode if r else "live",
            "as_of": stored.as_of or stored.stored_at, "stored_at": stored.stored_at,
            "available_at": stored.available_at}
