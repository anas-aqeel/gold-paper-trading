"""Decision snapshots (snapshot@1, ids snp_): exactly what the model saw for a scored decision. Owner: 'knowledge'.

PHASE1 Write tools: "Code attaches the prices at the moment of the call, a no-skill baseline and a snapshot of
everything the model saw (news by id and fingerprint)." SCHEMA §16.4 / research 10 §8: both pack hashes, seen[]
(report id, content hash, signals, digest builder version), read_ids, lessons in force (none in Phase 1),
blind_view_ref, market_values, provenance (session id, model, Claude Code version, policy hash, release tag) and file
hashes. Example: contracts/examples/p3-decision.snapshot.json. "What it saw" is rebuilt from the logged ids, never by
re-running queries. News is seen by id (read_ids) and fingerprint (the item's stored version and the stage-1 pack).

File hashes: snapshot@1 holds five named hashes (provenance.file_hashes: prompt, agent_files, goal, lessons,
playbooks). build_snapshot derives them from file_hashes()'s list of {path, hash}: prompt = CLAUDE.md, goal = GOAL.md,
lessons = LESSONS.md (none in Phase 1: the hash of empty bytes), playbooks = content_hash of the skills' entries
(.claude/skills/*), agent_files = content_hash of every entry.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any, Literal, Mapping, Sequence

from goldpaper.contracts import assert_valid, bytes_hash, content_hash
from goldpaper.types import MarketValue, PendingRecord, RecordId, RunState, to_dict

PLACEHOLDER_HASH = "sha256:" + "0" * 64
"""Stands in for a hash the writer fills (a link or the chain) so the body can be validated before it is linked."""
MAX_READ_IDS = 500
EMPTY_HASH = bytes_hash(b"")
PROVENANCE_KEYS = ("session_id", "model", "claude_code_version", "policy_hash", "release_tag")


def provenance(*, session_id: str | None, model: str, claude_code_version: str, policy_hash: str,
               release_tag: str) -> dict:
    """The contracts' provenance object (prediction@1 and snapshot@1). model is what the runtime reports (from admin
    config), never a literal in code."""
    return {"session_id": session_id, "model": model, "claude_code_version": claude_code_version,
            "policy_hash": policy_hash, "release_tag": release_tag}


def agent_file_paths(agent_home: Path) -> list[str]:
    """The agent's files in force under agent_home: CLAUDE.md, GOAL.md, LESSONS.md (if any) and every file under
    .claude/skills, as absolute paths (for file_hashes)."""
    home = Path(agent_home)
    paths = [home / n for n in ("CLAUDE.md", "GOAL.md", "LESSONS.md") if (home / n).is_file()]
    skills = home / ".claude" / "skills"
    if skills.is_dir():
        paths += sorted(p for p in skills.rglob("*") if p.is_file())
    return [str(p) for p in paths]


def file_hashes(paths: Sequence[str], root: str) -> list[dict]:
    """[{path, hash}] for the agent's files in force (agent_home/CLAUDE.md, skills, GOAL.md, the policy file), path
    relative to root, hash = contracts.bytes_hash(file bytes). Sorted by path; a missing file raises
    FileNotFoundError (a snapshot never hashes a file it could not read)."""
    base = Path(root).resolve()
    out = []
    for p in paths:
        fp = Path(p) if Path(p).is_absolute() else base / p
        rel = fp.resolve().relative_to(base).as_posix()
        out.append({"path": rel, "hash": bytes_hash(fp.read_bytes())})
    return sorted(out, key=lambda d: d["path"])


def named_file_hashes(files: Sequence[Mapping[str, str]]) -> dict:
    """snapshot@1's provenance.file_hashes from file_hashes()'s list (see module doc)."""
    entries = sorted(({"path": f["path"], "hash": f["hash"]} for f in files), key=lambda d: d["path"])

    def one(name: str) -> str | None:
        return next((e["hash"] for e in entries if PurePosixPath(e["path"]).name == name
                     and ".claude" not in PurePosixPath(e["path"]).parts), None)

    prompt, goal = one("CLAUDE.md"), one("GOAL.md")
    if prompt is None or goal is None:
        raise ValueError("a decision snapshot needs the hashes of CLAUDE.md and GOAL.md")
    skills = [e for e in entries if ".claude" in PurePosixPath(e["path"]).parts]
    return {"prompt": prompt, "agent_files": content_hash(entries), "goal": goal,
            "lessons": one("LESSONS.md") or EMPTY_HASH, "playbooks": content_hash(skills)}


def _dedupe(ids: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    return [i for i in ids if not (i in seen or seen.add(i))]  # type: ignore[func-returns-value]


def build_snapshot(state: RunState, *, snapshot_id: RecordId, decision_id: RecordId,
                   decision_kind: Literal["BUY", "AVOID"], market_values: Sequence[MarketValue],
                   provenance: Mapping[str, Any], files: Sequence[Mapping[str, str]]) -> PendingRecord:
    """The snapshot as a PendingRecord whose decision_hash is linked to the prediction written in the same batch
    (links={'decision_hash': (0, 'hash')}), with stored_at filled by the writer. read_ids and seen come from state;
    blind_view_ref = state.blind_report_id; packs = {stage1, stage2} hashes; lessons_in_force = []. Validates against
    contracts/snapshot/1.0 once linked (here with a placeholder decision_hash, so a bad body fails before writing).
    read_ids keeps the first read of each id, in order, at most 500 (the full list is in the run log)."""
    c = state.cutoff
    if state.blind_report_id is None:
        raise ValueError("no blind view in this run: a decision snapshot needs blind_view_ref")
    if not state.stage1_pack_hash or not state.stage2_pack_hash:
        raise ValueError("a decision snapshot needs both pack hashes (stage 1 and the stage-2 reveal)")
    seen: list[dict] = []
    for s in state.seen:
        item = {k: s[k] for k in ("report_id", "content_hash", "signals", "digest_builder_version")}
        if item not in seen:
            seen.append(item)
    body = {
        "contract": "snapshot", "schema_version": "1.0", "snapshot_id": snapshot_id, "decision_id": decision_id,
        "decision_kind": decision_kind, "decision_hash": PLACEHOLDER_HASH,
        "run": {"run_id": c.run_id, "root_run_id": c.root_run_id, "mode": c.mode},
        "as_of": c.as_of, "stored_at": c.as_of, "signals": c.signals,
        "packs": {"stage1": state.stage1_pack_hash, "stage2": state.stage2_pack_hash},
        "seen": seen, "read_ids": _dedupe(state.read_ids)[:MAX_READ_IDS], "lessons_in_force": [],
        "blind_view_ref": state.blind_report_id,
        "market_values": [to_dict(m) for m in market_values],
        "provenance": {k: provenance[k] for k in PROVENANCE_KEYS} | {"file_hashes": named_file_hashes(files)},
    }
    assert_valid(body, "snapshot", "1.0")
    return PendingRecord(record_type="snapshot", record_id=snapshot_id, body=body, run=c.ref(), as_of=c.as_of,
                         links={"decision_hash": (0, "hash")})
