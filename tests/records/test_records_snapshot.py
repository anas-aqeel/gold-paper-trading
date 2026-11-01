from __future__ import annotations

import pytest

from goldpaper.config import REPO_ROOT
from goldpaper.contracts import bytes_hash, content_hash, validate
from goldpaper.records import write_tools as sn

from kfixtures import RUN_AT, full_run, make_state


def test_file_hashes_of_the_agent_home():
    home = REPO_ROOT / "agent_home"
    files = sn.agent_file_hashes(home)
    paths = [f["path"] for f in files]
    assert paths == sorted(paths) and "CLAUDE.md" in paths and "GOAL.md" in paths
    assert sum(p.startswith(".claude/skills/") for p in paths) >= 5
    claude = next(f for f in files if f["path"] == "CLAUDE.md")
    assert claude["hash"] == bytes_hash((home / "CLAUDE.md").read_bytes())
    named = sn.named_file_hashes(files)
    assert named["prompt"] == claude["hash"] and set(named) == {"prompt", "agent_files", "goal", "playbooks"}
    assert named["agent_files"] == content_hash(files)
    with pytest.raises(ValueError):
        sn.named_file_hashes([f for f in files if f["path"] != "GOAL.md"])


def test_build_snapshot_needs_the_blind_view_the_reasoning_and_both_packs():
    st = make_state()
    kw = dict(snapshot_id="snp_01MEEWGPAGECJ6MZMX3BFKM0E0", decision_id="dcn_01MEEWGPAGZFES3MWWFGG2GTFK",
              decision_kind="BUY", market_values=[], provenance={
                  "session_id": None, "model": "example-model-id", "claude_code_version": "2.1.316",
                  "policy_hash": "sha256:" + "0" * 64, "release_tag": "p1-dev"},
              files=[{"path": "CLAUDE.md", "hash": "sha256:" + "1" * 64},
                     {"path": "GOAL.md", "hash": "sha256:" + "2" * 64}])
    with pytest.raises(ValueError):
        sn.build_snapshot(st, **kw)
    st.blind_report_id = "rpt_01MEM0WHR80F8ASSSYSK9K4Y6Z"
    with pytest.raises(ValueError, match="reasoning"):
        sn.build_snapshot(st, **kw)
    st.reasoning_id = "rsn_01MEM0WHR80F8ASSSYSK9K4Y6Z"
    st.stage1_pack_hash = "sha256:" + "3" * 64
    with pytest.raises(ValueError):
        sn.build_snapshot(st, **kw)
    st.stage2_pack_hash = "sha256:" + "4" * 64
    st.read_ids = ["rpt_01MEM0WHR80F8ASSSYSK9K4Y6Z"] * 3 + ["obs_01MEM0WHR80F8ASSSYSK9K4Y6Z"]
    st.seen = [{"report_id": "rpt_01MEM0WHR80F8ASSSYSK9K4Y6Z", "content_hash": "sha256:" + "5" * 64,
                "signals": "shown", "digest_builder_version": "1.0.0"}] * 2
    pr = sn.build_snapshot(st, **kw)
    assert pr.links == {"decision_hash": (0, "hash")} and pr.record_type == "snapshot"
    assert pr.body["read_ids"] == ["rpt_01MEM0WHR80F8ASSSYSK9K4Y6Z", "obs_01MEM0WHR80F8ASSSYSK9K4Y6Z"]
    assert len(pr.body["seen"]) == 1 and pr.body["reasoning_ref"] == st.reasoning_id
    assert validate(pr.body, "snapshot") == []


def test_snapshot_of_a_whole_run_is_complete(kstore, settings):
    rig = full_run(kstore, settings)
    st = rig.state
    dec = kstore.reader.record(st.decision_id)
    snap = kstore.reader.record(dec.body["snapshot_ref"]).body
    assert validate(snap, "snapshot") == []
    assert snap["decision_id"] == st.decision_id and snap["decision_kind"] == "BUY"
    assert snap["decision_hash"] == dec.hash == dec.body["hash"]
    assert snap["packs"] == {"stage1": st.stage1_pack_hash, "stage2": st.stage2_pack_hash}
    assert snap["seen"] == st.seen and snap["blind_view_ref"] == st.blind_report_id
    assert snap["reasoning_ref"] == st.reasoning_id and kstore.reader.record(st.reasoning_id).record_type == "reasoning"
    assert snap["read_ids"] == list(dict.fromkeys(st.read_ids))
    assert any(i.startswith("obs_") for i in snap["read_ids"]) and any(i.startswith("rpt_") for i in snap["read_ids"])
    assert snap["market_values"] == dec.body["market_conditions"] and snap["as_of"] == RUN_AT
    assert snap["signals"] == "shown" and snap["run"]["root_run_id"] == st.cutoff.root_run_id
    files = sn.agent_file_hashes(settings.agent_home)
    assert snap["provenance"]["file_hashes"] == sn.named_file_hashes(files)
    assert snap["provenance"]["model"] == "example-model-id"
    assert {k: v for k, v in snap["provenance"].items() if k != "file_hashes"} == dec.body["provenance"]
