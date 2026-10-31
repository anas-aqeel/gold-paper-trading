"""Receipts (receipt@1): what every write tool returns, 'saved' or what's wrong. Owner: 'knowledge'.

An accepted Receipt carries the stored record's chain hash. Receipts are stored as records too; the writer fills a
body's top-level 'hash' and 'prev_hash', so the stored body wraps the receipt: {receipt, receipt_id, record_id, action,
status} (the top-level copies let readers find a Receipt with records(where=...)).
"""

from __future__ import annotations

from typing import Sequence

from goldpaper.contracts import assert_valid
from goldpaper.ids import new_id
from goldpaper.timeutil import Clock, to_utc_str
from goldpaper.types import PendingRecord, Problem, Receipt, RecordId, RunRef, StoredRecord


def accepted(action: str, stored: StoredRecord, *, run_id: RecordId, clock: Clock,
             warnings: Sequence[Problem] = ()) -> Receipt:
    now = clock.now()
    r = Receipt(receipt_id=new_id("rcp", now), action=action, record_type=stored.record_type,
                record_id=stored.record_id, status="accepted", hash=stored.hash, prev_hash=stored.prev_hash,
                created_at=to_utc_str(now), run_id=run_id, errors=(), warnings=tuple(warnings))
    assert_valid(r.contract(), "receipt", "1.0")
    return r


def rejected(action: str, record_type: str, errors: Sequence[Problem], *, run_id: RecordId, clock: Clock) -> Receipt:
    """At least one error, each naming the field to fix in plain English."""
    if not errors:
        raise ValueError("a rejected Receipt needs at least one error saying what to fix")
    now = clock.now()
    r = Receipt(receipt_id=new_id("rcp", now), action=action, record_type=record_type, record_id=None,
                status="rejected", hash=None, prev_hash=None, created_at=to_utc_str(now), run_id=run_id,
                errors=tuple(errors), warnings=())
    assert_valid(r.contract(), "receipt", "1.0")
    return r


def receipt_record(receipt: Receipt, run: RunRef, as_of: str | None) -> PendingRecord:
    body = {"receipt": receipt.contract(), "receipt_id": receipt.receipt_id, "record_id": receipt.record_id,
            "action": receipt.action, "status": receipt.status}
    return PendingRecord(record_type="receipt", record_id=receipt.receipt_id, body=body, run=run, as_of=as_of)
