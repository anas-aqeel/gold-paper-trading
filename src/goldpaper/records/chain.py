"""The record chain's daily re-check (PHASE1 Write tools and record chain: a failed check pauses new calls). Owner:
'knowledge'. hash = contracts.chain_hash(prev_hash, body), applied by the writer on append; this re-hashes what is
stored.
"""

from __future__ import annotations

from dataclasses import dataclass

from goldpaper.contracts import chain_hash, content_hash
from goldpaper.data.db import SqliteStoreReader
from goldpaper.data.writer import RECORD_ID_FIELDS
from goldpaper.types import StoredRecord


@dataclass(frozen=True, slots=True)
class ChainVerdict:
    ok: bool
    checked: int
    head_hash: str | None
    first_bad_seq: int | None = None
    message: str = ""


def expected_hash(record: StoredRecord) -> str:
    return chain_hash(record.prev_hash, record.body)


def metadata_problem(rec: StoredRecord) -> str | None:
    """The row columns the gate reads are outside the hash, so each is checked against the hashed body where the body
    carries it: the record's own id (which pins record_type), stored_at, as_of and the run."""
    body = rec.body
    field = RECORD_ID_FIELDS.get(rec.record_type)
    if field is not None and body.get(field) != rec.record_id:
        return (f"its body names {field} {body.get(field)!r}, not the row's record id; the row's record type or id "
                "was changed.")
    if body.get("stored_at") is not None and body["stored_at"] != rec.stored_at:
        return "its stored time differs from the one inside the record (the row's stored_at was changed)."
    if body.get("as_of") is not None and rec.as_of is not None and body["as_of"] != rec.as_of:
        return "its cutoff differs from the one inside the record (the row's as_of was changed)."
    run = body.get("run")
    if isinstance(run, dict):
        row = {"run_id": rec.run.run_id, "root_run_id": rec.run.root_run_id, "mode": rec.run.mode} if rec.run else \
            {"run_id": None, "root_run_id": None, "mode": "live"}
        for k in ("run_id", "root_run_id", "mode"):
            if k in run and run[k] != row[k]:
                return f"its run {k} differs from the one inside the record (the row's {k} was changed)."
    return None


def verify_chain(store: SqliteStoreReader) -> ChainVerdict:
    """Walk the chain in seq order and stop at the first break: a gap in seq, a prev_hash or hash that doesn't match,
    a content_hash that doesn't match the body, a body's own prev_hash/hash (prediction@1) that differs from the row's,
    or a gate column that differs from the body. Messages are plain English (they go into the alert)."""
    prev: StoredRecord | None = None
    checked = 0
    for rec in store.chain():
        why = None
        if rec.seq != (prev.seq + 1 if prev else 1):
            why = f"expected seq {prev.seq + 1 if prev else 1}; a record is missing or out of order."
        elif rec.prev_hash != (prev.hash if prev else None):
            why = "its prev_hash is not the hash of the record before it."
        elif rec.hash != expected_hash(rec):
            why = "its stored bytes no longer give its hash (the record was changed)."
        elif rec.content_hash not in (content_hash(rec.body),
                                      content_hash({k: v for k, v in rec.body.items() if k != "hash"})):
            why = "its content_hash does not match its stored body."
        elif rec.body.get("prev_hash", rec.prev_hash) != rec.prev_hash:
            why = "the prev_hash inside the record differs from the chain's."
        elif rec.body.get("hash", rec.hash) != rec.hash:
            why = "the hash inside the record differs from the chain's."
        else:
            why = metadata_problem(rec)
        if why:
            return ChainVerdict(ok=False, checked=checked, head_hash=prev.hash if prev else None, first_bad_seq=rec.seq,
                                message=f"Record chain broken at seq {rec.seq} ({rec.record_type} {rec.record_id}): "
                                        f"{why}")
        prev, checked = rec, checked + 1
    return ChainVerdict(ok=True, checked=checked, head_hash=prev.hash if prev else None,
                        message=f"Record chain intact: {checked} records checked.")
