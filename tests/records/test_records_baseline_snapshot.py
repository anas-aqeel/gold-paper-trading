"""The no-skill baseline (PHASE1: fixed before the first call; 'not yet available' until 20 trading days) and the
decision snapshot (snapshot@1: everything the model saw, complete)."""

from __future__ import annotations

import math
from datetime import date, timedelta
from decimal import Decimal
from statistics import NormalDist

import pytest

from goldpaper.config import RULES
from goldpaper.contracts import bytes_hash, content_hash, validate
from goldpaper.records import baseline as bl
from goldpaper.records import snapshot as sn
from goldpaper.types import Cutoff

from kfixtures import RUN_AT, full_run, make_state

TT = "gold.pk.rwp.tt_bar.tola_24k"


# ------------------------------------------------------------------ the barrier probability (pure)

def test_infinite_horizon_is_the_gamblers_ruin_share():
    p = bl.barrier_probability(Decimal(420000), Decimal(430000), Decimal(410000), 0.01, 100_000)
    x, w = math.log(420000 / 410000), math.log(430000 / 410000)
    assert p == pytest.approx(x / w, abs=1e-9)


def test_far_lower_barrier_matches_the_reflection_principle():
    """With the stop far away, P(target within H) = 2(1 − Φ(a / (σ√H))) for a driftless walk."""
    sigma, h = 0.006, 12
    start, target = Decimal(420000), Decimal(426000)
    p = bl.barrier_probability(start, target, Decimal(1), sigma, h)
    a = math.log(426000 / 420000)
    assert p == pytest.approx(2 * (1 - NormalDist().cdf(a / (sigma * math.sqrt(h)))), abs=2e-4)


def test_barrier_probability_edges_and_monotone_in_horizon():
    assert bl.barrier_probability(Decimal(430000), Decimal(430000), Decimal(410000), 0.01, 12) == 1.0
    assert bl.barrier_probability(Decimal(410000), Decimal(430000), Decimal(410000), 0.01, 12) == 0.0
    assert bl.barrier_probability(Decimal(420000), Decimal(430000), Decimal(410000), 0.0, 12) == 0.0
    ps = [bl.barrier_probability(Decimal(420000), Decimal(430000), Decimal(410000), 0.008, h) for h in (1, 6, 12, 60)]
    assert ps == sorted(ps) and 0 < ps[0] < ps[-1] < 1


def test_up_and_down_exits_never_exceed_one():
    s, t, l = Decimal(420000), Decimal(428000), Decimal(414000)
    up = bl.barrier_probability(s, t, l, 0.007, 12)
    down = bl.barrier_probability(Decimal(1) / s, Decimal(1) / l, Decimal(1) / t, 0.007, 12)   # mirror the walk
    assert 0 < up + down <= 1 + 1e-9


# ------------------------------------------------------------------ daily closes and the stored baselines

def sessions_from(cal, start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if cal.is_session(d):
            out.append(d)
        d += timedelta(days=1)
    return out


def seed_closes(kstore, days, sells, buys=None):
    for d, s, b in zip(days, sells, buys or [x - 1200 for x in sells]):
        at = f"{d.isoformat()}T12:00:00Z"   # 17:00 PKT, counter open
        kstore.obs(TT, "sell", str(s), at)
        kstore.obs(TT, "buy", str(b), at)


def cutoff_after(days) -> Cutoff:
    return Cutoff(run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYE", root_run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYE",
                  mode="live", as_of=f"{days[-1].isoformat()}T13:00:00Z")


def test_daily_closes_one_per_session_last_in_counter_hours(kstore, calendar):
    kstore.obs(TT, "sell", "420000", "2026-10-26T07:00:00Z")      # 12:00 PKT
    kstore.obs(TT, "sell", "421000", "2026-10-26T15:30:00Z")      # 20:30 PKT, the session's close
    kstore.obs(TT, "sell", "425000", "2026-10-26T17:00:00Z")      # 22:00 PKT: counter shut, not a close
    kstore.obs(TT, "sell", "422000", "2026-10-25T09:00:00Z")      # a Sunday: not a session
    kstore.obs(TT, "sell", "422156", "2026-10-27T12:50:00Z")
    kstore.obs(TT, "sell", "430000", "2026-10-27T12:55:00Z", stored_at="2026-10-27T13:00:01Z")  # after the cutoff
    closes = bl.daily_closes(kstore.reader, make_state().cutoff, calendar, "sell")
    assert closes == [("2026-10-26", Decimal("421000")), ("2026-10-27", Decimal("422156"))]


def test_baselines_are_not_yet_available_below_20_sessions(kstore, calendar):
    days = sessions_from(calendar, date(2026, 9, 28), 19)
    seed_closes(kstore, days, [420000 + 100 * i for i in range(19)])
    c = cutoff_after(days)
    assert bl.buy_baseline(Decimal(422000), Decimal(430000), Decimal(415000), store=kstore.reader, cutoff=c,
                           calendar=calendar, rules=RULES) is None
    assert bl.avoid_baseline(store=kstore.reader, cutoff=c, calendar=calendar, rules=RULES) is None


def test_buy_baseline_from_stored_volatility(kstore, calendar):
    days = sessions_from(calendar, date(2026, 9, 1), 25)
    sells = [round(422156 * (1.01 if i % 2 else 1.0)) for i in range(25)]   # ±1% every session
    seed_closes(kstore, days, sells)
    c = cutoff_after(days)
    closes = bl.daily_closes(kstore.reader, c, calendar, "buy")
    sigma = bl.session_sigma(closes, calendar)
    assert sigma == pytest.approx(math.log(1.01), rel=0.01)
    start = closes[-1][1]
    p = bl.buy_baseline(Decimal(sells[-1]), start * Decimal("1.02"), start * Decimal("0.98"), store=kstore.reader,
                        cutoff=c, calendar=calendar, rules=RULES)
    assert p == round(bl.barrier_probability(start, start * Decimal("1.02"), start * Decimal("0.98"), sigma, 12), 4)
    assert 0.3 < p < 0.5, "symmetric in log distance: a bit under one half within 12 sessions"


def test_avoid_baseline_is_the_share_of_losing_round_trips(kstore, calendar):
    days = sessions_from(calendar, date(2026, 9, 1), 30)
    seed_closes(kstore, days, [422156] * 30)
    c = cutoff_after(days)
    assert bl.avoid_baseline(store=kstore.reader, cutoff=c, calendar=calendar, rules=RULES) == 1.0, \
        "flat prices: every round trip loses its costs"


def test_avoid_baseline_counts_winning_round_trips(kstore, calendar):
    days = sessions_from(calendar, date(2026, 9, 1), 30)
    seed_closes(kstore, days, [400000 + 3000 * i for i in range(30)])   # rising Rs 3,000 a session
    c = cutoff_after(days)
    assert bl.avoid_baseline(store=kstore.reader, cutoff=c, calendar=calendar, rules=RULES) == 0.0


# ------------------------------------------------------------------ snapshot pieces

def test_provenance_holds_the_five_contract_fields():
    p = sn.provenance(session_id=None, model="example-model-id", claude_code_version="2.1.316",
                      policy_hash="sha256:" + "0" * 64, release_tag="p1-dev")
    assert list(p) == list(sn.PROVENANCE_KEYS)


def test_file_hashes_of_the_agent_home(repo_root):
    home = repo_root / "agent_home"
    files = sn.file_hashes(sn.agent_file_paths(home), str(home))
    paths = [f["path"] for f in files]
    assert paths == sorted(paths) and "CLAUDE.md" in paths and "GOAL.md" in paths
    assert sum(p.startswith(".claude/skills/") for p in paths) >= 5
    claude = next(f for f in files if f["path"] == "CLAUDE.md")
    assert claude["hash"] == bytes_hash((home / "CLAUDE.md").read_bytes())
    named = sn.named_file_hashes(files)
    assert named["prompt"] == claude["hash"] and named["lessons"] == bytes_hash(b"")
    assert named["agent_files"] == content_hash(files)
    with pytest.raises(FileNotFoundError):
        sn.file_hashes([str(home / "missing.md")], str(home))
    with pytest.raises(ValueError):
        sn.named_file_hashes([f for f in files if f["path"] != "GOAL.md"])


def test_build_snapshot_needs_the_blind_view_and_both_packs():
    st = make_state()
    kw = dict(snapshot_id="snp_01MEEWGPAGECJ6MZMX3BFKM0E0", decision_id="prd_01MEEWGPAGZFES3MWWFGG2GTFK",
              decision_kind="BUY", market_values=[], provenance=sn.provenance(
                  session_id=None, model="example-model-id", claude_code_version="2.1.316",
                  policy_hash="sha256:" + "0" * 64, release_tag="p1-dev"),
              files=[{"path": "CLAUDE.md", "hash": "sha256:" + "1" * 64},
                     {"path": "GOAL.md", "hash": "sha256:" + "2" * 64}])
    with pytest.raises(ValueError):
        sn.build_snapshot(st, **kw)
    st.blind_report_id = "rpt_01MEM0WHR80F8ASSSYSK9K4Y6Z"
    st.stage1_pack_hash = "sha256:" + "3" * 64
    with pytest.raises(ValueError):
        sn.build_snapshot(st, **kw)
    st.stage2_pack_hash = "sha256:" + "4" * 64
    st.read_ids = ["rpt_01MEM0WHR80F8ASSSYSK9K4Y6Z"] * 3 + ["obs_01MEM0WHR80F8ASSSYSK9K4Y6Z"]
    st.seen = [{"report_id": "rpt_01MEM0WHR80F8ASSSYSK9K4Y6Z", "content_hash": "sha256:" + "5" * 64,
                "signals": "shown", "digest_builder_version": "1.2.0"}] * 2
    pr = sn.build_snapshot(st, **kw)
    assert pr.links == {"decision_hash": (0, "hash")} and pr.record_type == "snapshot"
    assert pr.body["read_ids"] == ["rpt_01MEM0WHR80F8ASSSYSK9K4Y6Z", "obs_01MEM0WHR80F8ASSSYSK9K4Y6Z"]
    assert len(pr.body["seen"]) == 1 and pr.body["lessons_in_force"] == []
    assert validate(pr.body, "snapshot", "1.0") == []


def test_snapshot_of_a_whole_run_is_complete(kstore, settings):
    rig = full_run(kstore, settings)
    st = rig.state
    pred = kstore.reader.record(st.prediction_id)
    snap = kstore.reader.record(pred.body["snapshot_ref"]).body
    assert validate(snap, "snapshot", "1.0") == []
    assert snap["decision_id"] == st.prediction_id and snap["decision_kind"] == "BUY"
    assert snap["decision_hash"] == pred.hash == pred.body["hash"]
    assert snap["packs"] == {"stage1": st.stage1_pack_hash, "stage2": st.stage2_pack_hash}
    assert snap["seen"] == st.seen and snap["blind_view_ref"] == st.blind_report_id
    assert snap["read_ids"] == list(dict.fromkeys(st.read_ids))
    assert any(i.startswith("obs_") for i in snap["read_ids"]) and any(i.startswith("rpt_") for i in snap["read_ids"])
    assert snap["market_values"] == pred.body["market_conditions"] and snap["as_of"] == RUN_AT
    assert snap["signals"] == "shown" and snap["run"]["root_run_id"] == st.cutoff.root_run_id
    home = settings.agent_home
    files = sn.file_hashes(sn.agent_file_paths(home), str(home))
    assert snap["provenance"]["file_hashes"] == sn.named_file_hashes(files)
    assert snap["provenance"]["model"] == "example-model-id"
    assert {k: v for k, v in snap["provenance"].items() if k != "file_hashes"} == pred.body["provenance"]
