"""Record ids: '<prefix>_<ULID>' (26 Crockford base-32 characters: 48-bit milliseconds + 80 random bits).

The contracts require this exact shape (pattern ``^[a-z]{3}_[0-9A-HJKMNP-TV-Z]{26}$``). The model never types or copies
an id: it uses short handles, and code maps them (SCHEMA §7.5). Prefixes already used by the contracts are kept.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
ID_PATTERN = re.compile(r"^([a-z]{3})_([0-9A-HJKMNP-TV-Z]{26})$")

PREFIXES = {
    # from the contracts
    "run": "run (one cycle, retry, replay or test)",
    "rpt": "Report",
    "req": "Request",
    "rcp": "Receipt",
    "prd": "prediction (a BUY or AVOID call)",
    "snp": "decision snapshot",
    "obs": "observation (one price or side)",
    "out": "outcome",
    "lsn": "lesson",
    "inv": "invalidation",
    "fnd": "finding",
    "evd": "evidence",
    "met": "metric",
    "viw": "view",
    "wch": "watch item",
    "fct": "forecast",
    "cas": "case (phase 3)",
    "cev": "case event (phase 3)",
    # new in Phase 1 code (no contract field pins them yet)
    "nws": "news item version",
    "fch": "fetch log row",
    "evt": "run event",
    "msg": "notification",
    "prp": "lesson proposal (remember)",
    "alr": "alert",
}


def _encode(n: int, length: int) -> str:
    out = []
    for _ in range(length):
        n, r = divmod(n, 32)
        out.append(CROCKFORD[r])
    return "".join(reversed(out))


def new_id(prefix: str, at: datetime | None = None, randomness: bytes | None = None) -> str:
    """A new id with a registered prefix. `at` (aware datetime, default now UTC) sets the time part, so ids sort by
    creation time; `randomness` (10 bytes) is for deterministic tests only."""
    if prefix not in PREFIXES:
        raise ValueError(f"unknown id prefix {prefix!r}; add it to goldpaper.ids.PREFIXES")
    at = at or datetime.now(timezone.utc)
    if at.tzinfo is None:
        raise ValueError("new_id needs an aware datetime")
    ms = int(at.timestamp() * 1000)
    if not 0 <= ms < 2 ** 48:
        raise ValueError("time out of ULID range")
    rnd = randomness if randomness is not None else os.urandom(10)
    if len(rnd) != 10:
        raise ValueError("randomness must be 10 bytes")
    return f"{prefix}_{_encode(ms, 10)}{_encode(int.from_bytes(rnd, 'big'), 16)}"


def is_id(value: object, prefix: str | None = None) -> bool:
    """True when value is a well-formed id (with the given prefix, if any)."""
    if not isinstance(value, str):
        return False
    m = ID_PATTERN.match(value)
    return bool(m) and (prefix is None or m.group(1) == prefix)


def id_time(value: str) -> datetime:
    """The creation time encoded in an id (UTC, millisecond precision)."""
    m = ID_PATTERN.match(value)
    if not m:
        raise ValueError(f"not an id: {value!r}")
    ms = 0
    for ch in m.group(2)[:10]:
        ms = ms * 32 + CROCKFORD.index(ch)
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
