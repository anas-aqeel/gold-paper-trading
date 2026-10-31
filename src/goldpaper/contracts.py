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
REGISTRY_FILES = ("calendar", "categories", "feeds", "metrics", "problems", "producers", "sources", "vocabularies")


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
    if isinstance(x, bool) or isinstance(x, float):
        raise TypeError(f"refusing {type(x).__name__} {x!r}: use a decimal string")
    if isinstance(x, int):
        return Decimal(x)
    if isinstance(x, str) and re.fullmatch(r"-?[0-9]+(\.[0-9]+)?", x.strip()):
        return Decimal(x.strip())
    raise ValueError(f"not a decimal string: {x!r}")


def dec_str(x: Any, scale: int = 4) -> str:
    """Exactly `scale` places, rounded half-even once (reference._q4)."""
    q = Decimal(1).scaleb(-scale) if scale else Decimal(1)
    return str(dec(x).quantize(q, rounding=ROUND_HALF_EVEN))


def q4(x: Any) -> str:
    return dec_str(x, 4)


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


def _load(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


class Registries:
    """The registry files in contracts/; the same accessors as reference.Registries."""

    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else CONTRACTS_DIR
        self.raw = {name: _load(self.root / f"{name}.json") for name in REGISTRY_FILES}
        self.calendar = self.raw["calendar"]
        self.categories = self.raw["categories"]["items"]
        self.keywords = [{"category": c["code"], "any": c["keywords"], "status": c["status"]}
                         for c in self.categories if "keywords" in c]
        self.feeds = self.raw["feeds"]["items"]
        self.metrics = self.raw["metrics"]["items"]
        self.problems = self.raw["problems"]
        self.producers = self.raw["producers"]
        self.sources = self.raw["sources"]["items"]
        self.vocab = self.raw["vocabularies"]
        self.rules = self.vocab["resolution_rules"]

    # --- reference.Registries parity
    def active(self, items: Iterable[Mapping[str, Any]], key: str) -> list:
        return [i[key] for i in items if i.get("status") == "active"]

    def card(self, name: str) -> dict | None:
        return next((p for p in self.producers["producers"] if p["name"] == name), None)

    def asset(self, code: str) -> dict | None:
        return next((a for a in self.vocab["assets"] if a["value"] == code), None)

    def values_for(self, binding: str, card: Mapping[str, Any]) -> list:
        """reference.values_for."""
        if binding == "categories":
            codes = self.active(self.categories, "code")
            if scope := card.get("categories"):
                return [c for c in codes if any(c == s or c.startswith(s + ".") for s in scope)] + ["other"]
            return codes
        if binding == "finding_types":
            return [t for t in self.vocab[binding] if t != "record" or card["name"] == "memory"]
        if binding == "metrics":
            return self.active(self.metrics, "name")
        if binding == "resolution_rules.event":
            return [r["code"] for r in self.rules if r["status"] == "active" and r["kind"] == "event"]
        if binding in ("impact_channels", "evidence_kinds", "forecaster_kinds", "scenario_tags", "units"):
            return list(self.vocab[binding])
        raise KeyError(binding)

    # --- lookups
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

    def problem_level(self, code: str) -> str | None:
        p = next((i for i in self.problems["items"] if i["code"] == code), None)
        return p["level"] if p else None

    def reference_series(self, asset: str = "gold.pk.24k") -> tuple[str, str, str, str]:
        """(series, side, flat_band_pct, resolution rule) of an asset's view reference."""
        a = self.asset(asset)
        if a is None:
            raise KeyError(asset)
        return a["view_reference"]["series"], a["view_reference"]["side"], a["flat_band_pct"], a["view_resolution_rule"]

    def stamp(self) -> RegistryStamp:
        """Every registry's version and one hash over all of them."""
        versions = {name: str(self.raw[name]["version"]) for name in REGISTRY_FILES}
        return RegistryStamp(versions=versions, hash=content_hash(self.raw))


@lru_cache(maxsize=4)
def registries(root: str | None = None) -> Registries:
    return Registries(Path(root) if root else None)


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


def render_llm_schema(template: Mapping[str, Any], reg: Registries, card: Mapping[str, Any],
                      max_findings: int | None = None) -> dict:
    """reference.render_llm_schema."""
    schema = copy.deepcopy(dict(template))

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            c = node.get("$comment", "")
            if isinstance(c, str) and c.startswith("enum-from-registry:"):
                values = reg.values_for(c.split(":", 1)[1], card)
                nullable = isinstance(node.get("type"), list) and "null" in node["type"]
                node.clear()
                node["type"] = ["string", "null"] if nullable else "string"
                node["enum"] = values + ([None] if nullable else [])
                return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    limit = min(max_findings or card.get("default_max_findings") or 25, 25)
    schema["properties"]["findings"]["maxItems"] = limit
    return schema
