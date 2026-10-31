"""Receipts (receipt@1): what every write tool returns. Owner: builder 'knowledge'.

PHASE1: "Each write returns 'saved' or a list of what's wrong; two resends are allowed, then the day is 'no decision
(agent)'." The Receipt's hash is the stored record's chain hash (check_contracts: receipt hash = chain_hash(prev_hash,
stored record)). Example: contracts/examples/p1-write-prediction.receipt.json. Receipts themselves are stored as
records (record_type 'receipt') so the run's blind Receipt can be found by id.

How a Receipt is stored: the writer fills a body's top-level 'hash', 'prev_hash' and 'stored_at' keys with the chain's
own values (PendingRecord), and a Receipt's 'hash' and 'prev_hash' are those of the record it acknowledges. So the
stored body wraps it: {'receipt': <receipt@1>, 'receipt_id', 'record_id', 'action', 'status'} (receipt_record);
stored_receipt() unwraps it. The top-level copies let readers find a Receipt with SqliteStoreReader.records(where=...).
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from goldpaper.contracts import assert_valid
from goldpaper.ids import new_id
from goldpaper.timeutil import Clock, to_utc_str
from goldpaper.types import PendingRecord, Problem, Receipt, RecordId, RunRef, StoredRecord

RECEIPT_RECORD_TYPE = "receipt"


def accepted(action: str, stored: StoredRecord, *, run_id: RecordId, clock: Clock,
             warnings: Sequence[Problem] = ()) -> Receipt:
    """status accepted; record_type, record_id, hash and prev_hash from the stored record; a new rcp_ id."""
    now = clock.now()
    r = Receipt(receipt_id=new_id("rcp", now), action=action, record_type=stored.record_type,
                record_id=stored.record_id, status="accepted", hash=stored.hash, prev_hash=stored.prev_hash,
                created_at=to_utc_str(now), run_id=run_id, errors=(), warnings=tuple(warnings))
    assert_valid(r.contract(), "receipt", "1.0")
    return r


def rejected(action: str, record_type: str, errors: Sequence[Problem], *, run_id: RecordId, clock: Clock) -> Receipt:
    """status rejected; record_id, hash, prev_hash null; at least one error, each naming the field to fix in plain
    English so the model can resend."""
    if not errors:
        raise ValueError("a rejected Receipt needs at least one error saying what to fix")
    now = clock.now()
    r = Receipt(receipt_id=new_id("rcp", now), action=action, record_type=record_type, record_id=None,
                status="rejected", hash=None, prev_hash=None, created_at=to_utc_str(now), run_id=run_id,
                errors=tuple(errors), warnings=())
    assert_valid(r.contract(), "receipt", "1.0")
    return r


def receipt_record(receipt: Receipt, run: RunRef, as_of: str | None) -> PendingRecord:
    """The Receipt as a PendingRecord for the chain (see module doc for why the body wraps it)."""
    body = {"receipt": receipt.contract(), "receipt_id": receipt.receipt_id, "record_id": receipt.record_id,
            "action": receipt.action, "status": receipt.status}
    return PendingRecord(record_type=RECEIPT_RECORD_TYPE, record_id=receipt.receipt_id, body=body, run=run,
                         as_of=as_of)


def stored_receipt(stored: StoredRecord) -> dict[str, Any]:
    """The receipt@1 dict held by a stored 'receipt' record."""
    if stored.record_type != RECEIPT_RECORD_TYPE:
        raise ValueError(f"{stored.record_id} is a {stored.record_type}, not a receipt")
    return dict(stored.body["receipt"])


def receipt_from_dict(d: Mapping[str, Any]) -> Receipt:
    """A Receipt dataclass from its receipt@1 dict (errors and warnings rebuilt as Problems)."""
    def probs(items: Sequence[Mapping[str, Any]], level: str) -> tuple[Problem, ...]:
        return tuple(Problem(code=p["code"], message=p["message"], field=p.get("field"), source=p.get("source"),
                             level=level) for p in items)  # type: ignore[arg-type]
    return Receipt(receipt_id=d["receipt_id"], action=d["action"], record_type=d["record_type"],
                   record_id=d["record_id"], status=d["status"], hash=d["hash"], prev_hash=d["prev_hash"],
                   created_at=d["created_at"], run_id=d["run_id"], errors=probs(d.get("errors", []), "error"),
                   warnings=probs(d.get("warnings", []), "warning"))
