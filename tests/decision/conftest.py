"""The checks engine and scoreboard on the real store (kfixtures.KStore). The call's cutoff is 18:00 PKT Tue 27 Oct
2026 and it is written at 18:08 PKT; twelve sessions later, skipping Iqbal Day (Mon 9 Nov), is Wed 11 Nov: the deadline
2026-11-11T19:00:00Z (midnight in Karachi). Prices after your 27 Oct sample are invented (Illustrative)."""

from __future__ import annotations

from typing import Any

import pytest

from goldpaper.config import RULES
from goldpaper.decision.checks_engine import ChecksEngine
from goldpaper.ids import new_id
from goldpaper.knowledge.reports import BASELINE_NOT_YET, TT_SERIES, deadline_note
from goldpaper.timeutil import FrozenClock, parse_utc
from goldpaper.types import Outcome, PendingRecord, RunRef, to_dict

from kfixtures import make_rig, opinion, shift, stage1, stage2

CALL_AS_OF = "2026-10-27T13:00:00Z"
CALL_WRITTEN = "2026-10-27T13:08:00Z"
DEADLINE = "2026-11-11T19:00:00Z"
VIEW_ENDS = "2026-11-10T13:00:00Z"         # as_of + 14 calendar days
SEEN_SELL, SEEN_BUY = "422156.0000", "420956.0000"


def prediction_body(kind: str, *, target: str, stop: str, as_of: str, written_at: str, baseline: float | None,
                    note: str, valid_for: int) -> dict:
    """A prediction@1 body as write_prediction stores it (market entry on the TT-bar sell, one 2-tola bar)."""
    t = parse_utc(written_at)
    run_id = new_id("run", parse_utc(as_of))
    return {
        "contract": "prediction", "schema_version": "1.0", "prediction_id": new_id("prd", t), "written_at": written_at,
        "as_of": as_of, "stored_at": None, "run": {"run_id": run_id, "root_run_id": run_id, "mode": "live"},
        "asset": "gold.pk.24k", "call": kind,
        "entry": {"series": TT_SERIES, "side": "sell", "kind": "market", "limit": None,
                  "valid_for": {"value": valid_for, "unit": "sessions"}},
        "size": {"cash_pct": "100", "pkr": "844312.0000", "tola": "2", "bars": ["2-tola bar"],
                 "hypothetical": kind == "AVOID"},
        "exit_rules": {"series": TT_SERIES, "side": "buy", "target": target, "stop": stop, "trailing": None,
                       "deadline_sessions": 12, "check_times": [], "time_exit": "bid_at_deadline"},
        "horizon_days": 14, "expected_net_return_pct": "0.80", "confidence": 0.4, "baseline": baseline,
        "p_event": 0.45, "report_refs": [], "judge_call_refs": [], "observation_ids": [new_id("obs", t)],
        "source_ids": [], "strategy_tags": [], "scenario_tags": ["scenario.fed_week"],
        "market_conditions": [{"name": TT_SERIES, "side": s, "value": v, "observed_at": "2026-10-27T12:50:00Z"}
                              for s, v in (("sell", SEEN_SELL), ("buy", SEEN_BUY))],
        "rationale": "(Illustrative) World gold is firm. The local rate lags it.", "origin": "planned",
        "predictor_version": "1.0.0",
        "provenance": {"session_id": "session-example-0001", "model": "example-model-id",
                       "claude_code_version": "0.0.0-example", "policy_hash": "sha256:" + "0" * 64,
                       "release_tag": "example-release"},
        "snapshot_ref": new_id("snp", t), "journal": None, "note": note, "prev_hash": None, "hash": None,
    }


class Desk:
    """One test's store: TT-bar readings, calls, views, outcomes and the engine over them."""
    CALL_AS_OF, CALL_WRITTEN, DEADLINE, VIEW_ENDS = CALL_AS_OF, CALL_WRITTEN, DEADLINE, VIEW_ENDS

    def __init__(self, kstore: Any, settings: Any) -> None:
        self.k, self.settings, self.clock = kstore, settings, FrozenClock(CALL_WRITTEN)
        self.store = kstore.reader

    def tt(self, at: str, *, sell: str | None = None, buy: str | None = None, stored_at: str | None = None,
           flags: tuple[str, ...] = ()) -> None:
        """One TT-bar reading observed at `at`, stored 3 s later unless given."""
        for side, value in (("sell", sell), ("buy", buy)):
            if value is not None:
                self.k.obs(TT_SERIES, side, value, at, stored_at=stored_at or shift(at, seconds=3), flags=flags)

    def call(self, kind: str = "BUY", *, target: str = "428000.0000", stop: str = "416000.0000",
             as_of: str = CALL_AS_OF, written_at: str = CALL_WRITTEN, baseline: float | None = 0.35,
             fallback_baseline: bool = False, valid_for: int = 1, store: bool = True) -> dict:
        deadline = self.k.calendar.session_deadline(as_of, 12)
        note = deadline_note(deadline, self.k.calendar.version) + \
            (f" ({BASELINE_NOT_YET})" if fallback_baseline else "")
        body = prediction_body(kind, target=target, stop=stop, as_of=as_of, written_at=written_at, baseline=baseline,
                               note=note, valid_for=valid_for)
        if not store:
            return body
        rec = self.k.at(written_at).writer.append_records([PendingRecord(
            record_type="prediction", record_id=body["prediction_id"], body=body,
            run=RunRef(run_id=body["run"]["run_id"], root_run_id=body["run"]["root_run_id"], mode="live"),
            as_of=as_of)])[0]
        return dict(rec.body)

    def views(self, **kw: Any) -> tuple[Any, Any]:
        """The predictor's blind and final views of the 18:00 run on 27 Oct (write_opinion, the same opinion twice)."""
        self.k.prices()
        rig = make_rig(self.k, self.settings)
        stage1(rig)
        blind = rig.tools.write_opinion("blind", opinion(**kw))
        stage2(rig)
        final = rig.tools.write_opinion("final", opinion(**kw))
        assert blind.status == final.status == "accepted", (blind, final)
        return self.store.record(blind.record_id), self.store.record(final.record_id)

    def settle(self, p: dict, result: str, *, days: int = 15, component: str = "call",
               baseline: Any = "call") -> dict:
        """An outcome for a call `days` after its cutoff, as the checks engine writes it."""
        at = shift(p["as_of"], days=days)
        out = Outcome(outcome_id=new_id("out", parse_utc(at)), target_id=p["prediction_id"], target_as_of=p["as_of"],
                      component=component, rule="res.call.buy.v1", resolves_at=at, resolved_at=at,  # type: ignore
                      result=result, realized_value=None,  # type: ignore[arg-type]
                      baseline=p["baseline"] if baseline == "call" else baseline,
                      run=RunRef(run_id=None, root_run_id=None, mode="live"))
        body = to_dict(out) | {"stored_at": None, "prev_hash": None, "hash": None}
        return dict(self.k.at(at).writer.append_records([PendingRecord(record_type="outcome", record_id=out.outcome_id,
                                                                       body=body, run=out.run, as_of=None)])[0].body)

    def engine(self, calendar: Any = None) -> ChecksEngine:
        return ChecksEngine(store=self.store, writer=self.k.writer, registries=self.k.registries,
                            calendar=calendar or self.k.calendar, rules=RULES, clock=self.clock)

    def resolve(self, at: str, **kw: Any) -> list:
        """Run the engine at `at` (its writes are stored then)."""
        self.clock.set(at)
        self.k.at(at)
        return self.engine(**kw).resolve()

    def outcomes(self) -> list[dict]:
        return [dict(r.body) for r in self.store.records("outcome")]


@pytest.fixture
def desk(kstore, settings) -> Desk:
    return Desk(kstore, settings)
