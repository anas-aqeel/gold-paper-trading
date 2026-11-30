"""Contracts: schemas, registries, canonical bytes and hashes, decimals (twins of reference.py)."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from decimal import ROUND_HALF_EVEN, Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Mapping

from jsonschema import Draft7Validator

from goldpaper.config import REPO_ROOT
from goldpaper.types import Problem, RegistryStamp

CONTRACTS_DIR = REPO_ROOT / "contracts"
REGISTRY_FILES = ("calendar", "categories", "feeds", "forecasters", "metrics", "problems", "producers", "sources",
                  "vocabularies")


class ContractError(ValueError):
    pass


def canonical_bytes(obj: Any) -> bytes:
    """Sorted keys, no spaces, UTF-8 (reference.canonical_bytes)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def content_hash(obj: Any) -> str:
    """reference.content_hash."""
    return "sha256:" + hashlib.sha256(canonical_bytes(obj)).hexdigest()


def bytes_hash(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def chain_hash(prev_hash: str | None, record: Mapping[str, Any]) -> str:
    """reference.chain_hash: SHA-256(prev_hash ‖ canonical bytes without 'hash')."""
    body = {k: v for k, v in record.items() if k != "hash"}
    return "sha256:" + hashlib.sha256((prev_hash or "").encode("utf-8") + canonical_bytes(body)).hexdigest()


def dec(x: Any) -> Decimal:
    """Floats are refused: money and prices are never floats (rule 8)."""
    if isinstance(x, Decimal):
        return x
    if isinstance(x, (bool, float)):
        raise TypeError(f"refusing {type(x).__name__} {x!r}: use a decimal string")
    if isinstance(x, int):
        return Decimal(x)
    if isinstance(x, str) and re.fullmatch(r"-?[0-9]+(\.[0-9]+)?", x.strip()):
        return Decimal(x.strip())
    raise ValueError(f"not a decimal string: {x!r}")


def dec_str(x: Any, scale: int = 4) -> str:
    """Exactly `scale` places, rounded half-even once."""
    q = Decimal(1).scaleb(-scale)
    return str(dec(x).quantize(q, rounding=ROUND_HALF_EVEN))


@lru_cache(maxsize=None)
def load_schema(name: str) -> dict:
    p = CONTRACTS_DIR / f"{name}.schema.json"
    if not re.fullmatch(r"[a-z]+(\.[a-z-]+)?", name) or not p.is_file():
        raise ContractError(f"no schema {name!r} in contracts/")
    return json.loads(p.read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def _validator(name: str) -> Draft7Validator:
    schema = load_schema(name)
    Draft7Validator.check_schema(schema)
    return Draft7Validator(schema)


def validate(doc: Mapping[str, Any], contract: str | None = None) -> list[str]:
    """Strict validation against `contract`, default the record's own; error strings, empty when valid."""
    if not (contract := contract or doc.get("contract")):
        return ["record has no contract"]
    return [f"{'/'.join(map(str, e.path)) or '<root>'}: {e.message[:300]}"
            for e in sorted(_validator(contract).iter_errors(doc), key=lambda e: list(map(str, e.path)))]


def assert_valid(doc: Mapping[str, Any], contract: str | None = None) -> None:
    if errors := validate(doc, contract):
        raise ContractError("; ".join(errors[:5]))


def lenient(schema: Mapping[str, Any]) -> dict:
    """The reader's view of a strict schema (reference.lenient)."""
    s = copy.deepcopy(dict(schema))

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("additionalProperties") is False:
                del node["additionalProperties"]
            for k in ("maxLength", "maxItems", "enum"):
                node.pop(k, None)
            c = node.get("const")
            if isinstance(c, str) and re.fullmatch(r"[0-9]+\.[0-9]+", c):
                del node["const"]
                node["type"] = "string"
                node["pattern"] = "^" + c.split(".")[0] + "\\.[0-9]+$"
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(s)
    return s


def covers(scope: str, code: str) -> bool:
    """reference.covers: code == scope or code starts with scope + '.'."""
    return code == scope or code.startswith(scope + ".")


class Registries:
    """The registry files in contracts/."""

    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else CONTRACTS_DIR
        self.raw = {n: json.loads((self.root / f"{n}.json").read_text(encoding="utf-8")) for n in REGISTRY_FILES}
        self.categories = self.raw["categories"]["items"]
        self.keywords = [{"category": c["code"], "any": c["keywords"], "status": c["status"]}
                         for c in self.categories if "keywords" in c]
        self.feeds = self.raw["feeds"]["items"]
        self.metrics = self.raw["metrics"]["items"]
        self.problems = self.raw["problems"]
        self.producers = self.raw["producers"]
        self.sources = self.raw["sources"]["items"]
        self.vocab = self.raw["vocabularies"]

    def active(self, items: Iterable[Mapping[str, Any]], key: str) -> list:
        return [i[key] for i in items if i.get("status") == "active"]

    def card(self, name: str, kind: str | None = None) -> dict | None:
        """A producer card by name (and kind: a tool and the specialist it became share a name)."""
        return next((p for p in self.producers["producers"] if p["name"] == name and kind in (None, p["kind"])), None)

    def source(self, source_id: str) -> dict | None:
        return next((s for s in self.sources if s["source_id"] == source_id), None)

    def source_active(self, source_id: str) -> bool:
        s = self.source(source_id)
        return bool(s and s["status"] == "active")

    def feed(self, feed_id: str) -> dict | None:
        return next((f for f in self.feeds if f["feed_id"] == feed_id), None)

    def active_feeds(self, kind: str | None = None) -> list[dict]:
        return [f for f in self.feeds if f["status"] == "active" and self.source_active(f["source_id"])
                and (kind is None or f["kind"] == kind)]

    def metric(self, name: str) -> dict | None:
        return next((m for m in self.metrics if m["name"] == name), None)

    def watchable(self) -> dict[str, list[str]]:
        """The series the agents may name (a watch test, price_history), each with its sides: the active metrics but
        the dashboard's own (display_only: silver)."""
        return {m["name"]: m["sides"] for m in self.metrics if m["status"] == "active" and not m.get("display_only")}

    def watchable_words(self) -> str:
        return "; ".join(f"{n} ({' or '.join(s)})" for n, s in self.watchable().items())

    def problem_level(self, code: str) -> str | None:
        p = next((i for i in self.problems["items"] if i["code"] == code), None)
        return p["level"] if p else None

    def stamp(self) -> RegistryStamp:
        """Every registry's version and one hash over all of them."""
        versions = {name: str(self.raw[name]["version"]) for name in REGISTRY_FILES}
        return RegistryStamp(versions=versions, hash=content_hash(self.raw))


@lru_cache(maxsize=None)
def registries() -> Registries:
    return Registries()


def problem(code: str, message: str, *, field: str | None = None, source: str | None = None,
            reg: Registries | None = None) -> Problem:
    """A Problem with its registered level; an unregistered code raises KeyError."""
    reg = reg or registries()
    level = reg.problem_level(code)
    if level is None:
        if source in reg.problems.get("passthrough_sources", []):
            level = "warning"
        else:
            raise KeyError(f"problem code {code} is not in contracts/problems.json")
    return Problem(code=code, message=message[:500], field=field, source=source, level=level)  # type: ignore[arg-type]
