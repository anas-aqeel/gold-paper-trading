"""The record chain: verification. Owner: builder 'knowledge'.

PHASE1 Write tools and record chain: "Each record carries the hash of the one before; if the daily re-check fails, new
calls pause and you're alerted." DESIGN §3: hash = SHA-256(prev_hash ‖ canonical bytes); seq and prev_hash UNIQUE so
the chain can't fork; verify re-hashes the stored bytes. The hash rule itself is goldpaper.contracts.chain_hash
(identical to reference.chain_hash); the writer applies it on append (goldpaper.data.writer).
"""

from __future__ import annotations

from dataclasses import dataclass

from goldpaper.contracts import chain_hash, content_hash
from goldpaper.data.db import StoreReader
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
    """contracts.chain_hash(record.prev_hash, record.body) — for records whose body has no 'hash' field the body is
    hashed as stored; for prediction@1 the body's own 'hash' field is left out (reference.chain_hash)."""
    return chain_hash(record.prev_hash, record.body)


ID_FIELDS = RECORD_ID_FIELDS
"""The body field that names a record of each type: it must equal the row's record_id (and so ties the row's
record_type to its hashed body)."""


def metadata_problem(rec: StoredRecord) -> str | None:
    """The row columns the time gate and the readers use are not inside the hash, so each is checked against the
    hashed body where the body carries it (review finding 29): the record's own id (which also pins record_type),
    stored_at, as_of, and the run (run_id, root_run_id, mode). None when they agree."""
    body = rec.body if isinstance(rec.body, dict) else {}
    field = ID_FIELDS.get(rec.record_type)
    if field is not None and body.get(field) != rec.record_id:
        return (f"its body names {field} {body.get(field)!r}, not the row's record id; the row's record type or id "
                "was changed.")
    if body.get("stored_at") is not None and body["stored_at"] != rec.stored_at:
        return "its stored time differs from the one inside the record (the row's stored_at was changed)."
    if body.get("as_of") is not None and rec.as_of is not None and body["as_of"] != rec.as_of:
        return "its cutoff differs from the one inside the record (the row's as_of was changed)."
    run = body.get("run")
    if isinstance(run, dict):
        row = {"run_id": rec.run.run_id if rec.run else None, "root_run_id": rec.run.root_run_id if rec.run else None,
               "mode": rec.run.mode if rec.run else "live"}
        for k in ("run_id", "root_run_id", "mode"):
            if k in run and run[k] != row[k]:
                return f"its run {k} differs from the one inside the record (the row's {k} was changed)."
    return None


def verify_chain(store: StoreReader) -> ChainVerdict:
    """Walk the chain in seq order: seq 1 has prev_hash None; each prev_hash equals the previous record's hash; each
    hash equals expected_hash; a body's own prev_hash/hash fields (prediction@1) equal the row's. Stops at the first
    break. Also checked: seq has no gaps (a deleted row) and content_hash matches the stored body (the body as
    stored, or without its own 'hash' field, which is how the writer's column is computed), and the row columns the gate
    reads agree with the hashed body (metadata_problem). Messages are plain English (they go into the alert)."""
    prev: StoredRecord | None = None
    checked = 0

    def bad(rec: StoredRecord, why: str) -> ChainVerdict:
        return ChainVerdict(ok=False, checked=checked, head_hash=prev.hash if prev else None,
                            first_bad_seq=rec.seq, message=f"Record chain broken at seq {rec.seq} "
                                                           f"({rec.record_type} {rec.record_id}): {why}")

    for rec in store.chain():
        expected_seq = prev.seq + 1 if prev else 1
        if rec.seq != expected_seq:
            return bad(rec, f"expected seq {expected_seq}; a record is missing or out of order.")
        expected_prev = prev.hash if prev else None
        if rec.prev_hash != expected_prev:
            return bad(rec, "its prev_hash is not the hash of the record before it.")
        if rec.hash != expected_hash(rec):
            return bad(rec, "its stored bytes no longer give its hash (the record was changed).")
        if rec.content_hash not in (content_hash(rec.body),
                                    content_hash({k: v for k, v in rec.body.items() if k != "hash"})):
            return bad(rec, "its content_hash does not match its stored body.")
        if "prev_hash" in rec.body and rec.body["prev_hash"] != rec.prev_hash:
            return bad(rec, "the prev_hash inside the record differs from the chain's.")
        if "hash" in rec.body and rec.body["hash"] != rec.hash:
            return bad(rec, "the hash inside the record differs from the chain's.")
        why = metadata_problem(rec)
        if why:
            return bad(rec, why)
        prev = rec
        checked += 1
    return ChainVerdict(ok=True, checked=checked, head_hash=prev.hash if prev else None, first_bad_seq=None,
                        message=f"Record chain intact: {checked} records checked.")
