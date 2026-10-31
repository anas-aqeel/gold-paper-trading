"""The checks engine: resolves due calls and views from stored TT-bar readings (PHASE1 Checks engine, flow 13).

- A usable reading is verified or unverified; a fill (entry or exit) also needs counter hours and no market_closed flag.
- Entry: the first fillable TT-bar sell after written_at while the market order is valid (entry.valid_for sessions,
  up to that session's counter close); > rules.fill_guard_pct above the sell the call saw → not_filled.
- BUY exit: the first fillable TT-bar buy at or past target or stop, filled at that reading; else the time exit at the
  last fillable buy by the deadline. Came true ⇔ target AND net > 0. AVOID: shadow buy at entry, sell at the deadline;
  came true ⇔ net ≤ 0. net = (exit − entry) × 2 tola − Rs 2,000 packing.
- Views (blind and final): res.view.dir3.v1 and its 80% range at ends_at on the last usable sell stored by then;
  res.std_e12.v1 (P(E)) is a 12-session round trip, came true ⇔ net > 0.
- No usable reading in the last unresolved_window_sessions sessions before a deadline → unresolved, never guessed.
- Deadlines are the ones fixed when written (write_tools.deadline_of; the view's P(E) one in its 'report' run event).
  Every outcome reads the store as it stood at min(now, deadline), so it never changes; outcomes are write-once records.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Mapping, Sequence

from goldpaper.config import RULES, Rules
from goldpaper.contracts import Registries, dec, q4
from goldpaper.ids import new_id
from goldpaper.knowledge.reports import deadline_day, stored_baseline
from goldpaper.records.write_tools import deadline_of
from goldpaper.timeutil import Clock, MarketCalendar, fmt_pkt, karachi_date, parse_utc, to_utc_str
from goldpaper.types import Observation, Outcome, PendingRecord, RunRef, StoredRecord, to_dict

CALL_RULES = {"BUY": "res.call.buy.v1", "AVOID": "res.call.avoid.v1"}
VIEW_RULE = "res.view.dir3.v1"
EVENT_RULE = "res.std_e12.v1"
USABLE_STATUSES = ("verified", "unverified")

ExitHow = Literal["target", "stop", "deadline", "pending", "unresolved"]


@dataclass(frozen=True, slots=True)
class Fill:
    observation_id: str
    value: Decimal
    observed_at: str

    @classmethod
    def of(cls, obs: Observation) -> "Fill":
        return cls(observation_id=obs.observation_id, value=dec(obs.value), observed_at=obs.observed_at)


# ------------------------------------------------------------------ pure rules

def _key(obs: Observation) -> tuple[str, str, str]:
    """reference.latest_observation's order (stored times are canonical UTC text, so they sort as text)."""
    return obs.observed_at, obs.stored_at or "", obs.observation_id


def entry_fill(called_price: Decimal, sells_after_call: Sequence[Observation], rules: Rules
               ) -> tuple[Fill | None, Literal["filled", "not_filled", "pending"]]:
    """The first fillable sell after the call: filled, or not_filled when > fill_guard_pct above the called price."""
    if not sells_after_call:
        return None, "pending"
    fill = Fill.of(min(sells_after_call, key=_key))
    return fill, "not_filled" if fill.value > dec(called_price) * (1 + rules.fill_guard_pct / 100) else "filled"


def _deadline_exit(readings: Sequence[Observation], deadline_at: str, calendar: MarketCalendar, window: int
                   ) -> tuple[Fill | None, Literal["deadline", "unresolved"]]:
    """The last reading by the deadline; unresolved without one in the last `window` sessions (reference.end_value)."""
    last = max((o for o in readings if o.observed_at <= deadline_at), key=_key, default=None)
    if last is None or calendar.sessions_between(last.observed_at, deadline_day(deadline_at)) >= window:
        return None, "unresolved"
    return Fill.of(last), "deadline"


def exit_fill(target: Decimal, stop: Decimal, buys_after_entry: Sequence[Observation], deadline_at: str,
              calendar: MarketCalendar, *, now: datetime | str | None = None,
              window_sessions: int = RULES.unresolved_window_sessions) -> tuple[Fill | None, ExitHow]:
    """The first buy in counter hours at or past the target (≥) or the stop (≤); else, once the deadline has passed
    (at `now`, or a reading after it was passed in), the time exit or unresolved."""
    in_hours = sorted((o for o in buys_after_entry
                       if o.observed_at <= deadline_at and calendar.in_counter_hours(o.observed_at)), key=_key)
    for o in in_hours:
        if dec(o.value) >= dec(target):
            return Fill.of(o), "target"
        if dec(o.value) <= dec(stop):
            return Fill.of(o), "stop"
    passed = parse_utc(now) >= parse_utc(deadline_at) if now is not None else \
        any(o.observed_at > deadline_at for o in buys_after_entry)
    return _deadline_exit(in_hours, deadline_at, calendar, window_sessions) if passed else (None, "pending")


def net_pkr(entry_sell: Decimal, exit_buy: Decimal, rules: Rules) -> Decimal:
    """(exit_buy − entry_sell) × 2 tola − Rs 2,000 packing, for one 2-tola bar."""
    return (dec(exit_buy) - dec(entry_sell)) * rules.bar_tola - rules.packing_per_bar_pkr


def classify_dir3(start: Decimal, end: Decimal, flat_band_pct: Decimal) -> Literal["up", "flat", "down"]:
    """res.view.dir3.v1: up above start × (1 + band/100), down below start × (1 − band/100), else flat."""
    s, e, band = dec(start), dec(end), dec(flat_band_pct) / 100
    return "up" if e > s * (1 + band) else "down" if e < s * (1 - band) else "flat"


def _rs(x: Decimal) -> str:
    d = dec(x)
    return f"{'-' if d < 0 else ''}Rs {abs(d):,.0f}" if d == d.to_integral_value() else \
        f"{'-' if d < 0 else ''}Rs {abs(d):,.2f}"


def _pct(p: float) -> str:
    return f"{Decimal(str(p)) * 100:.0f}%"


def _at(fill: Fill) -> str:
    return fmt_pkt(fill.observed_at)


def _day(ts: str) -> str:
    d = deadline_day(ts)
    return f"{d.day} {d:%b %Y}"


# ------------------------------------------------------------------ the engine

class ChecksEngine:
    def __init__(self, *, store: Any, writer: Any, registries: Registries, calendar: MarketCalendar, rules: Rules,
                 clock: Clock):
        """store: data.db.SqliteStoreReader; writer: data.writer.StoreWriter."""
        self.store, self.writer, self.registries = store, writer, registries
        self.calendar, self.rules, self.clock = calendar, rules, clock

    def resolve(self, now: datetime | None = None) -> list[Outcome]:
        """Resolve every due call and view with the rows stored by now; write the new Outcomes in one batch."""
        at = parse_utc(now) if now is not None else self.clock.now()
        cap = to_utc_str(at)
        done = {(r.body["target_id"], r.body["component"]) for r in self.store.records("outcome")}
        new: list[Outcome] = []
        for rec in self.store.records("prediction", stored_by=cap):
            if (rec.record_id, "call") not in done and (out := self.resolve_call(rec.body, at)) is not None:
                new.append(out)
        for rec in self.store.records("report", stored_by=cap):
            if rec.body.get("view"):
                new += self.resolve_view(rec, at, skip={c for t, c in done if t == rec.record_id})
        if not new:
            return []
        stored = self.writer.append_records([self.outcome_record(o) for o in new])
        return [dataclasses.replace(o, stored_at=s.stored_at, prev_hash=s.prev_hash, hash=s.hash)
                for o, s in zip(new, stored)]

    # --- calls
    def resolve_call(self, p: Mapping[str, Any], at: datetime) -> Outcome | None:
        """One prediction@1 body → its call Outcome, or None while it is still open."""
        deadline = deadline_of(p)
        out = dict(target_id=p["prediction_id"], target_as_of=p["as_of"], component="call", rule=CALL_RULES[p["call"]],
                   resolves_at=deadline, at=at, run=p["run"], baseline=stored_baseline(p),
                   tags=tuple(p["scenario_tags"]))
        entry = p["entry"]
        seen = next((m for m in p["market_conditions"] if (m["name"], m["side"]) == (entry["series"], entry["side"])),
                    None)
        if seen is None:
            return self._outcome(**out, result="void", notes="The call has no TT-bar sell in its market conditions, "
                                                             "so its fill can't be checked; it is void, not scored.")
        valid_until = min(self.entry_valid_until(p["written_at"], entry["valid_for"]), deadline)
        sells = self._readings(entry["series"], entry["side"], p["written_at"], valid_until,
                               min(to_utc_str(at), valid_until), p["run"]["mode"])
        fill, status = entry_fill(dec(seen["value"]), sells, self.rules)
        if status == "pending":
            return self._unfilled(out, at, valid_until, deadline)
        if status == "not_filled":
            return self._outcome(**out, result="not_filled", entry=fill,
                                 notes=f"Not filled: the first TT-bar sell after the call was {_rs(fill.value)} "
                                       f"({_at(fill)}), more than {self.rules.fill_guard_pct}% above the "
                                       f"{_rs(dec(seen['value']))} the call saw.")
        return self._settle(p, out, fill, at, deadline)

    def _unfilled(self, out: dict, at: datetime, valid_until: str, deadline: str) -> Outcome | None:
        if at < parse_utc(valid_until):
            return None
        if valid_until < deadline:
            return self._outcome(**out, result="not_filled",
                                 notes=f"Not filled: no TT-bar sell in counter hours after the call before its market "
                                       f"order expired ({fmt_pkt(valid_until)}); it is never filled later at a price "
                                       f"it didn't see.")
        return self._outcome(**out, result="unresolved", notes=f"No TT-bar sell after the call before its deadline "
                                                               f"({_day(deadline)}), so it never filled; unresolved, "
                                                               f"never guessed.")

    def _settle(self, p: Mapping[str, Any], out: dict, fill: Fill, at: datetime, deadline: str) -> Outcome | None:
        """The exit of a filled call: target, stop or time exit for a BUY; the deadline for an AVOID."""
        exits, window = p["exit_rules"], self.rules.unresolved_window_sessions
        buys = self._readings(exits["series"], exits["side"], fill.observed_at, deadline,
                              min(to_utc_str(at), deadline), p["run"]["mode"])
        if p["call"] == "BUY":
            exit_, how = exit_fill(dec(exits["target"]), dec(exits["stop"]), buys, deadline, self.calendar, now=at,
                                   window_sessions=window)
        elif at < parse_utc(deadline):   # an AVOID is judged only at its deadline; its levels are ignored
            return None
        else:
            exit_, how = _deadline_exit(buys, deadline, self.calendar, window)
        if how == "pending":
            return None
        bought = f"Bought at {_rs(fill.value)} ({_at(fill)})"
        if exit_ is None:
            return self._outcome(**out, result="unresolved", entry=fill,
                                 notes=f"{bought}; no TT-bar buy in the last {window} trading days before the "
                                       f"deadline ({_day(deadline)}), so the call is unresolved, never guessed.")
        net = net_pkr(fill.value, exit_.value, self.rules)
        cost = f"net {_rs(net)} for one 2-tola bar after {_rs(self.rules.packing_per_bar_pkr)} packing"
        if p["call"] == "BUY":
            came_true = how == "target" and net > 0
            sold = {"target": "target reached", "stop": "stop reached", "deadline": "time exit at the deadline"}[how]
            extra = " The target was reached, but not after costs." if how == "target" and not came_true else ""
            notes = f"{bought}; {sold}: sold at {_rs(exit_.value)} ({_at(exit_)}); {cost}.{extra}"
        else:
            came_true = net <= 0
            notes = (f"Shadow buy at {_rs(fill.value)} ({_at(fill)}), sold at {_rs(exit_.value)} ({_at(exit_)}) at the "
                     f"deadline; {cost}. Buying would {'not ' if came_true else ''}have made money.")
        return self._outcome(**out, result="came_true" if came_true else "false", entry=fill, exit=exit_, net=net,
                             realized=exit_.value, notes=notes)

    def entry_valid_until(self, written_at: str, valid_for: Mapping[str, Any]) -> str:
        """The counter's close on the last of the order's valid_for sessions; the session in progress when the call
        was written (in counter hours) counts as the first."""
        n = max(1, int(valid_for["value"]))
        k = parse_utc(written_at).astimezone(self.calendar.counter_close_at(karachi_date(written_at)).tzinfo)
        first = k.date() if self.calendar.is_session(k.date()) and k < self.calendar.counter_close_at(k.date()) \
            else self.calendar.nth_session_after(written_at, 1)
        last = first if n == 1 else self.calendar.nth_session_after(first, n - 1)
        return to_utc_str(self.calendar.counter_close_at(last))

    # --- views
    def resolve_view(self, rec: StoredRecord, at: datetime, skip: set[str] = frozenset()) -> list[Outcome]:
        """One stored predictor Report (blind or final) → its due view_dir3, view_range and p_event Outcomes."""
        body, v = rec.body, rec.body["view"]
        base = dict(target_id=rec.record_id, target_as_of=body["as_of"], at=at, run=body["run"], baseline=None,
                    tags=(), rule=v["resolution_rule"])
        out: list[Outcome] = []
        todo = {"view_dir3"} | ({"view_range"} if v.get("expected_low") and v.get("expected_high") else set())
        if at >= parse_utc(v["ends_at"]) and todo - skip:
            out += self._view_outcomes(body, v, sorted(todo - skip), base)
        event = next((e["probability"] for e in v.get("events") or () if e["rule"] == EVENT_RULE), None)
        deadline = self._event_deadline(body)
        if event is not None and "p_event" not in skip and deadline and at >= parse_utc(deadline):
            out.append(self._event_outcome(body, event, deadline, base))
        return out

    def _view_outcomes(self, body: Mapping[str, Any], v: Mapping[str, Any], todo: list[str], base: dict
                       ) -> list[Outcome]:
        ends, window = v["ends_at"], self.rules.unresolved_window_sessions
        common = dict(base, resolves_at=ends)
        end = self._end_value(v["reference_series"], v["reference_side"], ends, body["run"]["mode"])
        if end is None:
            note = (f"No TT-bar sell in the last {window} trading days before {_day(ends)}, so the view is "
                    f"unresolved, never guessed.")
            return [self._outcome(**common, component=c, result="unresolved", notes=note) for c in todo]
        e, start, probs = Fill.of(end), dec(v["reference_value"]), v["probabilities"]
        cls = classify_dir3(start, e.value, dec(v["flat_band_pct"]))
        said = (f"TT-bar sell {_rs(e.value)} ({_at(e)}) against {_rs(start)} at the cutoff: "
                f"{(e.value / start - 1) * 100:+.2f}%")
        out = []
        if "view_dir3" in todo:
            top = max(probs.values())
            hit = [k for k, p in probs.items() if p == top] == [cls]
            out.append(self._outcome(**common, component="view_dir3", result="came_true" if hit else "false", exit=e,
                                     realized=e.value,
                                     notes=f"{said}, {cls} (flat band ±{v['flat_band_pct']}%). The "
                                           f"{body['opinion_stage']} view gave up {_pct(probs['up'])}, flat "
                                           f"{_pct(probs['flat'])}, down {_pct(probs['down'])}."))
        if "view_range" in todo:
            lo, hi = dec(v["expected_low"]), dec(v["expected_high"])
            inside = lo <= e.value <= hi
            out.append(self._outcome(**common, component="view_range", result="came_true" if inside else "false",
                                     exit=e, realized=e.value,
                                     notes=f"{said}; {'inside' if inside else 'outside'} the "
                                           f"{self.rules.view_range_pct}% range {_rs(lo)} to {_rs(hi)}."))
        return out

    def _event_deadline(self, body: Mapping[str, Any]) -> str | None:
        """The P(E) deadline write_opinion fixed in the view's 'report' run event (report@1.1 has no field for it)."""
        return next((e.data["p_event_deadline_at"] for e in self.store.run_events(body["run"]["run_id"])
                     if e.type == "report" and e.data.get("report_id") == body["report_id"]), None)

    def _event_outcome(self, body: Mapping[str, Any], p_event: float, deadline: str, base: dict) -> Outcome:
        """res.std_e12.v1: buy at the first fillable sell after as_of, sell at the last fillable buy by the deadline."""
        v, mode, window = body["view"], body["run"]["mode"], self.rules.unresolved_window_sessions
        sells = self._readings(v["reference_series"], "sell", body["as_of"], deadline, deadline, mode)
        entry = Fill.of(sells[0]) if sells else None
        exit_ = None
        if entry is not None:
            buys = self._readings(v["reference_series"], "buy", entry.observed_at, deadline, deadline, mode)
            exit_ = _deadline_exit(buys, deadline, self.calendar, window)[0]
        common = dict(base, component="p_event", rule=EVENT_RULE, resolves_at=deadline)
        if entry is None or exit_ is None:
            return self._outcome(**common, result="unresolved", entry=entry,
                                 notes=f"No TT-bar price for the round trip in the last {window} trading days before "
                                       f"{_day(deadline)}; unresolved, never guessed.")
        net = net_pkr(entry.value, exit_.value, self.rules)
        return self._outcome(**common, result="came_true" if net > 0 else "false", entry=entry, exit=exit_, net=net,
                             realized=exit_.value,
                             notes=f"The 12-trading-day round trip {'made' if net > 0 else 'did not make'} money: "
                                   f"bought at {_rs(entry.value)} ({_at(entry)}), sold at {_rs(exit_.value)} "
                                   f"({_at(exit_)}), net {_rs(net)} after {_rs(self.rules.packing_per_bar_pkr)} "
                                   f"packing. The {body['opinion_stage']} view gave P(E) {_pct(p_event)}.")

    # --- records and readings
    def outcome_record(self, outcome: Outcome) -> PendingRecord:
        """The Outcome as a record; the single writer fills stored_at, prev_hash and hash."""
        body = to_dict(outcome) | {"stored_at": None, "prev_hash": None, "hash": None}
        return PendingRecord(record_type="outcome", record_id=outcome.outcome_id, body=body, run=outcome.run,
                             as_of=None)

    def _readings(self, name: str, side: str, after: str, until: str, stored_by: str, mode: str
                  ) -> list[Observation]:
        """Fillable readings observed in (after, until] and stored by stored_by, oldest first."""
        rows = self.store.observations(name, side, observed_from=after, observed_to=until, stored_by=stored_by,
                                       mode=mode)
        return sorted((o for o in rows if o.observed_at > after and o.status in USABLE_STATUSES
                       and self.calendar.in_counter_hours(o.observed_at) and "market_closed" not in o.flags), key=_key)

    def _end_value(self, name: str, side: str, ends_at: str, mode: str) -> Observation | None:
        """res.view.dir3.v1's end value: the last usable value observed and stored by ends_at; None without one in the
        last unresolved_window_sessions sessions (reference.end_value)."""
        rows = [o for o in self.store.observations(name, side, observed_to=ends_at, stored_by=ends_at, mode=mode)
                if o.status in USABLE_STATUSES]
        last = max(rows, key=_key, default=None)
        if last is None or self.calendar.sessions_between(last.observed_at, deadline_day(ends_at)) \
                >= self.rules.unresolved_window_sessions:
            return None
        return last

    def _outcome(self, *, target_id: str, target_as_of: str, component: str, rule: str, resolves_at: str,
                 at: datetime, run: Mapping[str, Any], result: str, baseline: float | None, tags: tuple[str, ...],
                 entry: Fill | None = None, exit: Fill | None = None, net: Decimal | None = None,
                 realized: Decimal | None = None, notes: str | None = None) -> Outcome:
        mode = run["mode"]
        return Outcome(outcome_id=new_id("out", at), target_id=target_id, target_as_of=target_as_of,
                       component=component, rule=rule, resolves_at=resolves_at,  # type: ignore[arg-type]
                       resolved_at=to_utc_str(at), result=result,  # type: ignore[arg-type]
                       realized_value=q4(realized) if realized is not None else None, baseline=baseline,
                       run=RunRef(run_id=None, root_run_id=None if mode == "live" else run["root_run_id"], mode=mode),
                       entry_observation_id=entry.observation_id if entry else None,
                       exit_observation_id=exit.observation_id if exit else None,
                       net_pkr=q4(net) if net is not None else None, scenario_tags=tags, notes=notes)
