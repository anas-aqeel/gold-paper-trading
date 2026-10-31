"""Decision snapshots (snapshot@1, snp_): exactly what the model saw for a call. Owner: 'knowledge'.

Rebuilt from the run state, never by re-running queries: both pack hashes, the Digests seen, the ids read (news by id
and fingerprint), the blind view, the market values, provenance and the agent files' hashes (prompt = CLAUDE.md, goal
= GOAL.md, playbooks = the skills, agent_files = all of them; lessons = the hash of empty bytes in Phase 1).
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any, Literal, Mapping, Sequence

from goldpaper.contracts import assert_valid, bytes_hash, content_hash
from goldpaper.types import MarketValue, PendingRecord, RecordId, RunState, to_dict

PLACEHOLDER_HASH = "sha256:" + "0" * 64
"""Stands in for a hash the writer fills (a link or the chain), so a body can be validated before it is linked."""
PROVENANCE_KEYS = ("session_id", "model", "claude_code_version", "policy_hash", "release_tag")


def provenance(*, session_id: str | None, model: str, claude_code_version: str, policy_hash: str,
               release_tag: str) -> dict:
    """prediction@1 and snapshot@1 provenance; model is what the runtime reports, never a literal in code."""
    return {"session_id": session_id, "model": model, "claude_code_version": claude_code_version,
            "policy_hash": policy_hash, "release_tag": release_tag}


def agent_file_paths(agent_home: Path) -> list[str]:
    """CLAUDE.md, GOAL.md and every file under .claude/skills, as absolute paths."""
    home = Path(agent_home)
    return [str(p) for p in [home / "CLAUDE.md", home / "GOAL.md", *sorted((home / ".claude" / "skills").rglob("*"))]
            if p.is_file()]


def file_hashes(paths: Sequence[str], root: str) -> list[dict]:
    """[{path relative to root, hash}] sorted by path; a missing file raises FileNotFoundError."""
    base = Path(root).resolve()
    out = [{"path": (base / p).resolve().relative_to(base).as_posix(), "hash": bytes_hash((base / p).read_bytes())}
           for p in paths]
    return sorted(out, key=lambda d: d["path"])


def named_file_hashes(files: Sequence[Mapping[str, str]]) -> dict:
    """snapshot@1's provenance.file_hashes from file_hashes()'s list."""
    entries = sorted(({"path": f["path"], "hash": f["hash"]} for f in files), key=lambda d: d["path"])
    skills = [e for e in entries if ".claude" in PurePosixPath(e["path"]).parts]
    top = {PurePosixPath(e["path"]).name: e["hash"] for e in entries if e not in skills}
    if "CLAUDE.md" not in top or "GOAL.md" not in top:
        raise ValueError("a decision snapshot needs the hashes of CLAUDE.md and GOAL.md")
    return {"prompt": top["CLAUDE.md"], "agent_files": content_hash(entries), "goal": top["GOAL.md"],
            "lessons": bytes_hash(b""), "playbooks": content_hash(skills)}


def build_snapshot(state: RunState, *, snapshot_id: RecordId, decision_id: RecordId,
                   decision_kind: Literal["BUY", "AVOID"], market_values: Sequence[MarketValue],
                   provenance: Mapping[str, Any], files: Sequence[Mapping[str, str]]) -> PendingRecord:
    """The snapshot, its decision_hash linked to the prediction written first in the same writer batch. read_ids keeps
    the first read of each id, in order, at most 500 (the full list is in the run log)."""
    c = state.cutoff
    if state.blind_report_id is None:
        raise ValueError("no blind view in this run: a decision snapshot needs blind_view_ref")
    if not state.stage1_pack_hash or not state.stage2_pack_hash:
        raise ValueError("a decision snapshot needs both pack hashes (stage 1 and the stage-2 reveal)")
    seen = [{k: s[k] for k in ("report_id", "content_hash", "signals", "digest_builder_version")} for s in state.seen]
    body = {
        "contract": "snapshot", "schema_version": "1.0", "snapshot_id": snapshot_id, "decision_id": decision_id,
        "decision_kind": decision_kind, "decision_hash": PLACEHOLDER_HASH,
        "run": {"run_id": c.run_id, "root_run_id": c.root_run_id, "mode": c.mode},
        "as_of": c.as_of, "stored_at": c.as_of, "signals": c.signals,
        "packs": {"stage1": state.stage1_pack_hash, "stage2": state.stage2_pack_hash},
        "seen": [s for i, s in enumerate(seen) if s not in seen[:i]],
        "read_ids": list(dict.fromkeys(state.read_ids))[:500], "lessons_in_force": [],
        "blind_view_ref": state.blind_report_id, "market_values": [to_dict(m) for m in market_values],
        "provenance": {k: provenance[k] for k in PROVENANCE_KEYS} | {"file_hashes": named_file_hashes(files)},
    }
    assert_valid(body, "snapshot", "1.0")
    return PendingRecord(record_type="snapshot", record_id=snapshot_id, body=body, run=c.ref(), as_of=c.as_of,
                         links={"decision_hash": (0, "hash")})
