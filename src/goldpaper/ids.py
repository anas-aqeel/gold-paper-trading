"""Record ids '<prefix>_<ULID>': 48-bit milliseconds + 80 random bits in Crockford base 32."""

from __future__ import annotations

import os
import re
from datetime import datetime

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
ID_PATTERN = re.compile(r"^([a-z]{3})_([0-9A-HJKMNP-TV-Z]{26})$")
PREFIXES = frozenset({"run", "rpt", "req", "rcp", "dcn", "snp", "rsn", "obs", "fnd", "evd", "met", "nws", "fch", "msg",
                      "wch", "cas", "rev"})


def _encode(n: int, length: int) -> str:
    return "".join(CROCKFORD[(n >> (5 * i)) & 31] for i in reversed(range(length)))


def new_id(prefix: str, at: datetime, randomness: bytes | None = None) -> str:
    """`at` comes from a Clock (rule 7), so ids sort by creation time; `randomness` is for tests."""
    if prefix not in PREFIXES:
        raise ValueError(f"unknown id prefix {prefix!r}; add it to goldpaper.ids.PREFIXES")
    if at.tzinfo is None:
        raise ValueError("new_id needs an aware datetime")
    rnd = os.urandom(10) if randomness is None else randomness
    if len(rnd) != 10:
        raise ValueError("randomness must be 10 bytes")
    return f"{prefix}_{_encode(int(at.timestamp() * 1000), 10)}{_encode(int.from_bytes(rnd, 'big'), 16)}"


def is_id(value: object, prefix: str | None = None) -> bool:
    m = ID_PATTERN.match(value) if isinstance(value, str) else None
    return bool(m) and (prefix is None or m.group(1) == prefix)
