"""Contracts: registries, schema validation, canonical bytes and hashes, decimal formats. Implemented by the scaffolder.

Every rule here matches tests/contract/reference.py exactly and is tested against it (tests/test_scaffold.py):
``canonical_bytes``, ``content_hash``, ``chain_hash``, ``lenient`` and ``render_llm_schema`` must give the same
bytes as the reference for the same input. Production code imports these, never the reference.

Schemas are the JSON files under contracts/<name>/<major.minor>/. A record says which one it follows with
``contract`` and ``schema_version``. Producers are strict (``validate``); readers are lenient (``read_lenient``):
unknown fields, longer text, more items and unknown enum values are readable; a new major is not (SCHEMA §7).
"""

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
REGISTRY_FILES = ("categories", "vocabularies", "metrics", "producers", "resolution_rules", "problems", "sources",
                  "forecasters", "extensions", "calendar", "feeds", "keywords")


class ContractError(ValueError):
    """A record failed its strict schema, or a reader met a major version it does not know."""


# ------------------------------------------------------------------ canonical bytes and hashes (reference.py)

def canonical_bytes(obj: Any) -> bytes:
    """Sorted keys, no spaces, UTF-8. The bytes that get hashed and chained (reference.canonical_bytes)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def content_hash(obj: Any) -> str:
    """'sha256:' + hex SHA-256 of canonical_bytes (reference.content_hash)."""
    return "sha256:" + hashlib.sha256(canonical_bytes(obj)).hexdigest()


def bytes_hash(data: bytes) -> str:
    """'sha256:' + hex SHA-256 of raw bytes (a prompt pack, a raw response, an article text)."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


def chain_hash(prev_hash: str | None, record: Mapping[str, Any]) -> str:
    """DESIGN §3: SHA-256(prev_hash ‖ canonical bytes of the record without its 'hash' field). prev_hash is its UTF-8
    text ('' for the first record). Identical to reference.chain_hash."""
    body = {k: v for k, v in record.items() if k != "hash"}
    return "sha256:" + hashlib.sha256((prev_hash or "").encode("utf-8") + canonical_bytes(body)).hexdigest()


# ------------------------------------------------------------------ decimals (money is never a float)

def dec(x: Any) -> Decimal:
    """A Decimal from a decimal string, int or Decimal. Floats are refused: money and prices are never floats."""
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
    """A decimal string with exactly `scale` places, rounded half-even once (reference._q4 for scale 4)."""
    q = Decimal(1).scaleb(-scale) if scale else Decimal(1)
    return str(dec(x).quantize(q, rounding=ROUND_HALF_EVEN))


def q4(x: Any) -> str:
    return dec_str(x, 4)


# ------------------------------------------------------------------ schemas

def schema_key(contract: str, version: str, part: str | None = None) -> str:
    return f"{contract}/{version}/{(part or contract)}.schema.json"


@lru_cache(maxsize=None)
def load_schema(contract: str, version: str, part: str | None = None, contracts_dir: Path = CONTRACTS_DIR) -> dict:
    """The JSON schema contracts/<contract>/<version>/<part or contract>.schema.json. part: e.g. 'llm-output' or
    'tool-input'. Raises ContractError for an unknown contract or version."""
    p = Path(contracts_dir) / schema_key(contract, version, part)
    if not p.is_file():
        raise ContractError(f"no schema {p.relative_to(contracts_dir) if p.is_relative_to(contracts_dir) else p}")
    return json.loads(p.read_text(encoding="utf-8"))


def known_versions(contract: str, contracts_dir: Path = CONTRACTS_DIR) -> list[str]:
    """The schema versions on disk for a contract, oldest first ('1.0', '1.1', ...)."""
    d = Path(contracts_dir) / contract
    vs = [p.name for p in d.iterdir() if p.is_dir() and re.fullmatch(r"[0-9]+\.[0-9]+", p.name)] if d.is_dir() else []
    return sorted(vs, key=lambda v: tuple(int(x) for x in v.split(".")))


@lru_cache(maxsize=None)
def _validator(contract: str, version: str, part: str | None, contracts_dir: Path, lenient_view: bool) -> Draft7Validator:
    schema = load_schema(contract, version, part, contracts_dir)
    if lenient_view:
        schema = lenient(schema)
    Draft7Validator.check_schema(schema)
    return Draft7Validator(schema)


def validate(doc: Mapping[str, Any], contract: str | None = None, version: str | None = None, *,
             part: str | None = None, contracts_dir: Path = CONTRACTS_DIR) -> list[str]:
    """Strict validation (producers). contract and version default to the record's own `contract` and
    `schema_version`. Returns error strings ('path: message'), empty when valid."""
    contract = contract or doc.get("contract")
    version = version or doc.get("schema_version")
    if not contract or not version:
        return ["record has no contract or schema_version"]
    v = _validator(contract, version, part, Path(contracts_dir), False)
    return [f"{'/'.join(map(str, e.path)) or '<root>'}: {e.message[:300]}"
            for e in sorted(v.iter_errors(doc), key=lambda e: list(map(str, e.path)))]


def assert_valid(doc: Mapping[str, Any], contract: str | None = None, version: str | None = None, *,
                 part: str | None = None, contracts_dir: Path = CONTRACTS_DIR) -> None:
    errors = validate(doc, contract, version, part=part, contracts_dir=contracts_dir)
    if errors:
        raise ContractError("; ".join(errors[:5]))


def lenient(schema: Mapping[str, Any]) -> dict:
    """The reader's view of a strict schema (SCHEMA §5): unknown fields, longer text, more items and unknown enum values
    are all readable; a new major is not. Identical to reference.lenient."""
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


def read_lenient(doc: Mapping[str, Any], *, contracts_dir: Path = CONTRACTS_DIR) -> list[str]:
    """Reader check: validate against the lenient view of the record's own schema version when this code knows it,
    else of the newest known version of the same major (a 1.9 record read by 1.2 code). Fields added after the
    record's version take their documented defaults in the reader (e.g. a 1.0 Report: stored_at = created_at,
    opinion_stage = final). Raises ContractError for a major version this code does not know (readers refuse a 2.0)."""
    contract, version = doc.get("contract"), str(doc.get("schema_version", ""))
    if not contract or not re.fullmatch(r"[0-9]+\.[0-9]+", version):
        raise ContractError("record has no contract or schema_version")
    major = version.split(".")[0]
    known = known_versions(contract, contracts_dir)
    same_major = [v for v in known if v.split(".")[0] == major]
    if not same_major:
        raise ContractError(f"unknown major version {contract} {version}: readers refuse it")
    v = _validator(contract, version if version in known else same_major[-1], None, Path(contracts_dir), True)
    return [f"{'/'.join(map(str, e.path)) or '<root>'}: {e.message[:300]}" for e in v.iter_errors(doc)]


# ------------------------------------------------------------------ registries

def _load(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


class Registries:
    """The fixed lists in contracts/registry (read-only on the VPS). Same accessors as reference.Registries, plus the
    Phase 1 lists: calendar (holidays, counter hours), feeds (the exact endpoints collectors may fetch) and keywords
    (news tagging). ``stamp()`` is the version record every stored record carries."""

    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else CONTRACTS_DIR / "registry"
        self.raw = {name: _load(self.root / f"{name}.json") for name in REGISTRY_FILES}
        self.categories = self.raw["categories"]["items"]
        self.vocab = self.raw["vocabularies"]
        self.metrics = self.raw["metrics"]["items"]
        self.producers = self.raw["producers"]
        self.rules = self.raw["resolution_rules"]["items"]
        self.problems = self.raw["problems"]
        self.sources = self.raw["sources"]["items"]
        self.forecasters = self.raw["forecasters"]["items"]
        self.extensions = self.raw["extensions"]["items"]
        self.calendar = self.raw["calendar"]
        self.feeds = self.raw["feeds"]["items"]
        self.keywords = self.raw["keywords"]["items"]

    # --- reference.Registries parity
    def active(self, items: Iterable[Mapping[str, Any]], key: str = "value") -> list:
        return [i[key] for i in items if i.get("status") == "active"]

    def card(self, name: str) -> dict | None:
        return next((p for p in self.producers["producers"] if p["name"] == name), None)

    def asset(self, code: str) -> dict | None:
        return next((a for a in self.vocab["assets"] if a["value"] == code), None)

    def values_for(self, binding: str, card: Mapping[str, Any]) -> list:
        """The active values a '$comment: enum-from-registry:<binding>' node renders to (reference.values_for)."""
        if binding == "categories":
            codes = self.active(self.categories, "code")
            scope = card.get("categories") or []
            if scope:
                codes = [c for c in codes if any(c == s or c.startswith(s + ".") for s in scope)] + ["other"]
            return codes
        if binding == "finding_types":
            types = self.active(self.vocab["finding_types"])
            if card["name"] != "memory":
                types = [t for t in types if t not in ("lesson", "record")]
            if card["name"] != "memory_analyst":
                types = [t for t in types if t != "pattern"]
            return types
        if binding == "metrics":
            return self.active(self.metrics, "name")
        if binding == "resolution_rules.event":
            return [r["code"] for r in self.rules if r["status"] == "active" and r["kind"] == "event"]
        if binding in ("impact_channels", "evidence_kinds", "forecaster_kinds", "scenario_tags", "units",
                       "opinion_stage", "view_status", "pass", "change_size", "case_status"):
            return self.active(self.vocab[binding])
        raise KeyError(binding)

    # --- Phase 1 accessors
    def source(self, source_id: str) -> dict | None:
        return next((s for s in self.sources if s["source_id"] == source_id), None)

    def source_active(self, source_id: str) -> bool:
        """Collectors refuse any source not marked active (PHASE1 Registries)."""
        s = self.source(source_id)
        return bool(s and s["status"] == "active")

    def feed(self, feed_id: str) -> dict | None:
        return next((f for f in self.feeds if f["feed_id"] == feed_id), None)

    def active_feeds(self, kind: str | None = None) -> list[dict]:
        """Feeds whose own status and whose source's status are both active (optionally of one kind)."""
        return [f for f in self.feeds if f["status"] == "active" and self.source_active(f["source_id"])
                and (kind is None or f["kind"] == kind)]

    def metric(self, name: str) -> dict | None:
        return next((m for m in self.metrics if m["name"] == name), None)

    def problem_level(self, code: str) -> str | None:
        p = next((i for i in self.problems["items"] if i["code"] == code), None)
        return p["level"] if p else None

    def reference_series(self, asset: str = "gold.pk.24k") -> tuple[str, str, str, str]:
        """(series, side, flat_band_pct, resolution rule) of an asset's view reference (vocabularies.assets)."""
        a = self.asset(asset)
        if a is None:
            raise KeyError(asset)
        return a["view_reference"]["series"], a["view_reference"]["side"], a["flat_band_pct"], a["view_resolution_rule"]

    def stamp(self) -> RegistryStamp:
        """Every registry's version and one hash over all their contents: stored with every record."""
        versions = {name: str(self.raw[name]["version"]) for name in REGISTRY_FILES}
        return RegistryStamp(versions=versions, hash=content_hash(self.raw))


@lru_cache(maxsize=4)
def registries(root: str | None = None) -> Registries:
    """A cached Registries for a registry folder (default contracts/registry). The files are read-only at run time."""
    return Registries(Path(root) if root else None)


def problem(code: str, message: str, *, field: str | None = None, source: str | None = None,
            reg: Registries | None = None) -> Problem:
    """A Problem with its level from problems.json. A code that is not registered is refused (KeyError), unless source
    names one of problems.passthrough_sources (your price tools' own codes pass through verbatim)."""
    reg = reg or registries()
    level = reg.problem_level(code)
    if level is None:
        if source in reg.problems.get("passthrough_sources", []):
            level = "warning"
        else:
            raise KeyError(f"problem code {code} is not in contracts/registry/problems.json")
    return Problem(code=code, message=message[:500], field=field, source=source, level=level)  # type: ignore[arg-type]


# ------------------------------------------------------------------ the model-facing schema (reference.py)

def render_llm_schema(template: Mapping[str, Any], reg: Registries, card: Mapping[str, Any],
                      max_findings: int | None = None) -> dict:
    """The schema handed to the model for one run (reference.render_llm_schema): every node carrying
    '$comment': 'enum-from-registry:<list>' becomes {type: string, enum: [...]}, nullable if it was; the findings cap
    is min(max_findings or the card's default_max_findings or 25, 25)."""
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
