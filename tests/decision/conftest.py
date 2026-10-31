"""Fixtures for the checks engine and scoreboard tests (builder 'decision').

An in-memory store and writer with the StoreReader/StoreWriter methods the engine and the scoreboard use, so these
tests don't depend on the data builder's SQLite store. The writer behaves as PendingRecord describes: one chain, it
fills stored_at, prev_hash and hash when the body has those keys. Prices are TT-bar readings around your 27 Oct 2026
sample (sell 422,156 / buy 420,956); every later price is invented for the tests (Illustrative).
"""

from __future__ import annotations

import itertools
from datetime import timedelta
from typing import Any, Iterator, Mapping, Sequence

import pytest

from goldpaper.config import RULES, Rules
from goldpaper.contracts import Registries, chain_hash, content_hash
from goldpaper.decision.checks_engine import TT_SERIES, ChecksEngine
from goldpaper.ids import new_id
from goldpaper.timeutil import FrozenClock, MarketCalendar, parse_utc, to_utc_str
from goldpaper.types import Observation, PendingRecord, Run, RunRef, StoredRecord, to_dict

CALL_AS_OF = "2026-10-27T13:00:00Z"        # 18:00 PKT Tue 27 Oct 2026: the run's cutoff
CALL_WRITTEN = "2026-10-27T13:08:00Z"      # the call is written 8 minutes later
DEADLINE = "2026-11-11T19:00:00Z"          # 12th session after 27 Oct, Iqbal Day (Mon 9 Nov) skipped
DEADLINE_NO_HOLIDAY = "2026-11-10T19:00:00Z"
VIEW_ENDS = "2026-11-10T13:00:00Z"         # as_of + 14 calendar days
SEEN_SELL = "422156.0000"                  # your sample's TT-bar sell, as the call saw it
SEEN_BUY = "420956.0000"

_seq = itertools.count(1)


def _rand() -> bytes:
    return next(_seq).to_bytes(10, "big")


def obs_id(at: str) -> str:
    return new_id("obs", parse_utc(at), _rand())


class FakeStore:
    """The StoreReader methods the checks engine and the scoreboard call."""

    def __init__(self) -> None:
        self.obs: list[Observation] = []
        self.recs: list[StoredRecord] = []
        self.runs: dict[str, Run] = {}
        self.events: dict[str, list] = {}
        self.observation_calls: list[dict] = []

    def observations(self, name: str, side: str, *, observed_from: str | None = None, observed_to: str | None = None,
                     stored_by: str | None = None, mode: str = "live") -> list[Observation]:
        self.observation_calls.append(dict(name=name, side=side, observed_from=observed_from, observed_to=observed_to,
                                           stored_by=stored_by, mode=mode))
        rows = [o for o in self.obs if (o.name, o.side, o.mode) == (name, side, mode)
                and (observed_from is None or o.observed_at >= observed_from)
                and (observed_to is None or o.observed_at <= observed_to)
                and (stored_by is None or (o.stored_at or o.observed_at) <= stored_by)]
        return sorted(rows, key=lambda o: (o.observed_at, o.stored_at or "", o.observation_id))

    def records(self, record_type: str, *, stored_by: str | None = None, root_run_id: str | None = None,
                where: Mapping[str, Any] | None = None) -> list[StoredRecord]:
        return [r for r in self.recs if r.record_type == record_type
                and (stored_by is None or r.stored_at <= stored_by)
                and (root_run_id is None or (r.run and r.run.root_run_id == root_run_id))
                and all(r.body.get(k) == v for k, v in (where or {}).items())]

    def record(self, record_id: str) -> StoredRecord | None:
        return next((r for r in self.recs if r.record_id == record_id), None)

    def chain(self, after_seq: int = 0) -> Iterator[StoredRecord]:
        return iter([r for r in self.recs if r.seq > after_seq])

    def chain_head(self) -> StoredRecord | None:
        return self.recs[-1] if self.recs else None

    def run(self, run_id: str) -> Run | None:
        return self.runs.get(run_id)

    def run_events(self, run_id: str) -> list:
        return list(self.events.get(run_id, []))


class FakeWriter:
    """append_records as the single writer does it: one chain, keys present in the body are filled."""

    def __init__(self, store: FakeStore, clock: FrozenClock) -> None:
        self.store, self.clock = store, clock
        self.batches: list[list[PendingRecord]] = []

    def append_records(self, records: Sequence[PendingRecord]) -> list[StoredRecord]:
        self.batches.append(list(records))
        now = self.clock.now().strftime("%Y-%m-%dT%H:%M:%SZ")
        out: list[StoredRecord] = []
        for p in records:
            body = dict(p.body)
            for key, (i, src) in p.links.items():
                body[key] = out[i].body[src] if src in out[i].body else getattr(out[i], src)
            head = self.store.chain_head()
            prev = head.hash if head else None
            if "stored_at" in body:
                body["stored_at"] = now
            if "prev_hash" in body:
                body["prev_hash"] = prev
            h = chain_hash(prev, body)
            if "hash" in body:
                body["hash"] = h
            rec = StoredRecord(seq=len(self.store.recs) + 1, record_type=p.record_type, record_id=p.record_id,
                               body=body, stored_at=now, content_hash=content_hash({k: v for k, v in body.items()
                                                                                    if k != "hash"}),
                               prev_hash=prev, hash=h, run=p.run, as_of=p.as_of)
            self.store.recs.append(rec)
            out.append(rec)
        return out


class Desk:
    """Builds a store for one test: TT-bar readings, calls, views and the engine over them. The timeline constants
    are attributes too, since test modules can't import this conftest."""

    CALL_AS_OF, CALL_WRITTEN, DEADLINE, DEADLINE_NO_HOLIDAY = CALL_AS_OF, CALL_WRITTEN, DEADLINE, DEADLINE_NO_HOLIDAY
    VIEW_ENDS, SEEN_SELL, SEEN_BUY = VIEW_ENDS, SEEN_SELL, SEEN_BUY
    plus = staticmethod(lambda at, seconds: _plus(at, seconds))

    def __init__(self, calendar: MarketCalendar, registries: Registries, rules: Rules = RULES) -> None:
        self.store = FakeStore()
        self.clock = FrozenClock(CALL_WRITTEN)
        self.writer = FakeWriter(self.store, self.clock)
        self.calendar, self.registries, self.rules = calendar, registries, rules

    # --- prices
    def tt(self, at: str, *, sell: str | None = None, buy: str | None = None, status: str = "unverified",
           flags: Sequence[str] = (), stored_at: str | None = None, mode: str = "live") -> list[Observation]:
        """One TT-bar reading (sell and/or buy sides) observed at `at` (UTC), stored 3 s later unless given."""
        stored = stored_at or _plus(at, 3)
        rows = [Observation(observation_id=obs_id(at), asset="gold.pk.24k", name=TT_SERIES, side=side, value=value,
                            unit="PKR/tola", source_id="src_pakgold", source_tool="live_gold_rate", source_ts=None,
                            observed_at=at, fetched_at=at, available_at=at, stored_at=stored, status=status,  # type: ignore[arg-type]
                            flags=tuple(flags), mode=mode)  # type: ignore[arg-type]
                for side, value in (("sell", sell), ("buy", buy)) if value is not None]
        self.store.obs += rows
        return rows

    # --- records
    def add(self, record_type: str, record_id: str, body: Mapping[str, Any], *, stored_at: str) -> StoredRecord:
        """Store a record as the writer would, at `stored_at`."""
        keep = self.clock.now()
        self.clock.set(stored_at)
        run = body.get("run") or {}
        ref = RunRef(run_id=run.get("run_id"), root_run_id=run.get("root_run_id"), mode=run.get("mode", "live"))
        rec = self.writer.append_records([PendingRecord(record_type=record_type, record_id=record_id, body=body,
                                                        run=ref, as_of=body.get("as_of"))])[0]
        self.clock.set(keep)
        self.writer.batches.pop()      # setup writes are not the engine's
        return rec

    def call(self, kind: str = "BUY", *, target: str = "428000.0000", stop: str = "416000.0000",
             seen_sell: str = SEEN_SELL, as_of: str = CALL_AS_OF, written_at: str = CALL_WRITTEN,
             baseline: float | None = 0.35, mode: str = "live", run_id: str | None = None,
             scenario_tags: Sequence[str] = ("scenario.fed_week",), store: bool = True, **extra: Any) -> dict:
        body = prediction_body(kind, target=target, stop=stop, seen_sell=seen_sell, as_of=as_of, written_at=written_at,
                               baseline=baseline, mode=mode, run_id=run_id, scenario_tags=scenario_tags)
        body.update(extra)
        if store:
            rec = self.add("prediction", body["prediction_id"], body, stored_at=written_at)
            return dict(rec.body)
        return body

    def view(self, *, stage: str = "final", as_of: str = CALL_AS_OF, ends_at: str = VIEW_ENDS,
             ref: str = SEEN_SELL, probs: tuple[float, float, float] = (0.45, 0.35, 0.2),
             low: str | None = "418000", high: str | None = "432000", p_event: float | None = 0.48,
             mode: str = "live", run_id: str | None = None, schema_version: str = "1.1",
             stored_at: str | None = None) -> StoredRecord:
        body = report_body(stage=stage, as_of=as_of, ends_at=ends_at, ref=ref, probs=probs, low=low, high=high,
                           p_event=p_event, mode=mode, run_id=run_id, schema_version=schema_version)
        return self.add("report", body["report_id"], body, stored_at=stored_at or _plus(as_of, 300))

    def engine(self, calendar: MarketCalendar | None = None, registries: Registries | None = None) -> ChecksEngine:
        return ChecksEngine(store=self.store, writer=self.writer, registries=registries or self.registries,
                            calendar=calendar or self.calendar, rules=self.rules, clock=self.clock)

    def resolve(self, at: str, **kw: Any) -> list:
        """Run the engine at `at` (the clock moves there, as the job would run then)."""
        self.clock.set(at)
        return self.engine(**kw).resolve()

    def outcomes(self) -> list[dict]:
        return [dict(r.body) for r in self.store.recs if r.record_type == "outcome"]


def _plus(at: str, seconds: int) -> str:
    return to_utc_str(parse_utc(at) + timedelta(seconds=seconds))


def prediction_body(kind: str = "BUY", *, target: str = "428000.0000", stop: str = "416000.0000",
                    seen_sell: str = SEEN_SELL, as_of: str = CALL_AS_OF, written_at: str = CALL_WRITTEN,
                    baseline: float | None = 0.35, mode: str = "live", run_id: str | None = None,
                    scenario_tags: Sequence[str] = ()) -> dict:
    """A prediction@1 body as write_prediction stores it: market entry on the TT-bar sell, exits on the TT-bar buy,
    one 2-tola bar (hypothetical for AVOID), 12 sessions, 14 days. stored_at/prev_hash/hash are filled by the writer."""
    t = parse_utc(written_at)
    run_id = run_id or new_id("run", parse_utc(as_of), _rand())
    return {
        "contract": "prediction", "schema_version": "1.0",
        "prediction_id": new_id("prd", t, _rand()), "written_at": written_at, "as_of": as_of, "stored_at": None,
        "run": {"run_id": run_id, "root_run_id": run_id, "mode": mode},
        "asset": "gold.pk.24k", "call": kind,
        "entry": {"series": TT_SERIES, "side": "sell", "kind": "market", "limit": None,
                  "valid_for": {"value": 1, "unit": "sessions"}},
        "size": {"cash_pct": "100", "pkr": "844312.0000", "tola": "2", "bars": ["2-tola bar"],
                 "hypothetical": kind == "AVOID"},
        "exit_rules": {"series": TT_SERIES, "side": "buy", "target": target, "stop": stop, "trailing": None,
                       "deadline_sessions": 12, "check_times": [], "time_exit": "bid_at_deadline"},
        "horizon_days": 14, "expected_net_return_pct": "0.80", "confidence": 0.4, "baseline": baseline,
        "p_event": 0.45, "report_refs": [], "judge_call_refs": [],
        "observation_ids": [new_id("obs", t, _rand())], "source_ids": [], "strategy_tags": [],
        "scenario_tags": list(scenario_tags),
        "market_conditions": [{"name": TT_SERIES, "side": "sell", "value": seen_sell, "observed_at": "2026-10-27T12:50:00Z"},
                              {"name": TT_SERIES, "side": "buy", "value": SEEN_BUY, "observed_at": "2026-10-27T12:50:00Z"}],
        "rationale": "(Illustrative) World gold is firm. The local rate lags it.",
        "origin": "planned", "predictor_version": "1.0.0",
        "provenance": {"session_id": "session-example-0001", "model": "example-model-id",
                       "claude_code_version": "0.0.0-example",
                       "policy_hash": "sha256:" + "0" * 64, "release_tag": "example-release"},
        "snapshot_ref": new_id("snp", t, _rand()), "journal": None, "note": None, "prev_hash": None, "hash": None,
    }


def report_body(*, stage: str = "final", as_of: str = CALL_AS_OF, ends_at: str = VIEW_ENDS, ref: str = SEEN_SELL,
                probs: tuple[float, float, float] = (0.45, 0.35, 0.2), low: str | None = "418000",
                high: str | None = "432000", p_event: float | None = 0.48, mode: str = "live",
                run_id: str | None = None, schema_version: str = "1.1") -> dict:
    """The parts of a predictor Report (1.1, or 1.0 without opinion_stage) the checks engine reads."""
    t = parse_utc(as_of)
    run_id = run_id or new_id("run", t, _rand())
    body = {"contract": "report", "schema_version": schema_version, "report_id": new_id("rpt", t, _rand()),
            "asset": "gold.pk.24k", "producer": {"name": "predictor", "kind": "composite"},
            "run": {"run_id": run_id, "parent_run_id": None, "root_run_id": run_id, "mode": mode},
            "created_at": _plus(as_of, 300), "as_of": as_of, "stored_at": None,
            "view": {"view_id": new_id("viw", t, _rand()), "direction": "up",
                     "probabilities": {"up": probs[0], "flat": probs[1], "down": probs[2]},
                     "reference_series": TT_SERIES, "reference_side": "sell", "reference_value": ref,
                     "reference_unit": "PKR/tola", "reference_observed_at": "2026-10-27T12:50:00Z",
                     "reference_session_date": None, "flat_band_pct": "0.5", "horizon_days": 14, "ends_at": ends_at,
                     "resolution_rule": "res.view.dir3.v1", "expected_low": low, "expected_high": high,
                     "events": [] if p_event is None else [{"rule": "res.std_e12.v1", "probability": p_event}]},
            "prev_hash": None, "hash": None}
    if schema_version != "1.0":
        body["opinion_stage"] = stage
    return body


@pytest.fixture
def desk(calendar: MarketCalendar, registries: Registries) -> Desk:
    return Desk(calendar, registries)


@pytest.fixture
def no_holidays() -> MarketCalendar:
    return MarketCalendar(version="test")


@pytest.fixture
def make_desk(registries: Registries):
    """Desk over another calendar or registry folder: make_desk(calendar, registries=None)."""
    return lambda calendar, registries_=None: Desk(calendar, registries_ or registries)


@pytest.fixture
def bodies():
    """The body builders, for tests that need a record without storing it."""
    return {"prediction": prediction_body, "report": report_body, "to_dict": to_dict}
