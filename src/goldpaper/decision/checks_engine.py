"""The checks engine: resolves due calls and views from stored TT-bar readings. Owner: builder 'decision'.

PHASE1 Checks engine (all bullets) and flow step 13:
- plain Python, no Claude; runs after every TT-bar reading; with no paper account until Phase 2, each BUY is one
  imaginary 2-tola bar;
- entry = the first TT-bar sell after the call; if that is more than 1% above the price the call saw → "not filled";
- exit = the first TT-bar buy in counter hours at or past the target or stop; if neither comes within 12 trading days,
  it sells at the TT-bar buy then;
- a BUY came true if the target was hit before the stop and the deadline, after costs (Q14);
- an AVOID came true if buying at entry and selling 12 trading days later nets zero or less;
- it also resolves every view, blind and final: up, flat or down on the TT-bar sell at 14 days, inside its 80% range
  or not, and the 12-trading-day round-trip chance (res.view.dir3.v1, res.std_e12.v1 in resolution_rules.json);
- each deadline is fixed when the call is written, from the holiday list in force then; later edits to the list don't
  move it (read the deadline stored in the prediction, never recompute it);
- no TT-bar price in the last 3 trading days before a deadline → unresolved, never guessed; outcomes are new records,
  and calls are never edited.
Costs: Rs 2,000 packing per 2-tola bar (Q14) plus the TT-bar buy–sell gap, which the sell/buy sides already carry.
Idempotent: a target that already has an outcome of a component is skipped. Reads only rows stored by `now`.

The exact rules this module applies (each one is tested in tests/decision/test_checks_engine.py):

Readings. Only usable readings count: status verified or unverified (a suspect or stale row is a wrong number, never a
price). A fill (an entry or an exit, for calls and for P(E)) also needs the counter to be open: the reading is in
counter hours on a session (calendar.json) and is not flagged market_closed (not_confirmed_today is a display flag
only: pakgold confirms its base in the evening, so most of each session's readings carry it). A view's end value
follows res.view.dir3.v1 literally: the last usable stored value at or before ends_at, whatever the hour.

Time. Every outcome reads the store as it stood at min(now, the target's deadline): a row stored after the deadline
can never change an outcome (reference.end_value's at_deadline rule), so an outcome is the same whenever it is
computed. Rows are ordered by (observed_at, stored_at, observation_id) as in reference.latest_observation.

Calls (component 'call').
- Entry: the first fillable TT-bar sell observed after written_at (a price can't be bought before the call existed),
  while its market order is valid: entry.valid_for sessions (1), counting the session in progress when the call was
  written, up to that session's counter close (entry_valid_until). None by then → not_filled ('the order expired'). More than rules.fill_guard_pct (1%) above the TT-bar sell in the call's
  market_conditions → not_filled, for BUY and for AVOID alike (the AVOID's shadow buys "at entry"). Exactly 1% above
  still fills.
- BUY exit: the first fillable TT-bar buy observed after the entry reading and at or before the deadline that is ≥ the
  target ('target') or ≤ the stop ('stop'); it fills at that reading's value, so a gap through a level fills beyond it
  (DESIGN §2.5). Neither by the deadline → it sells at the last fillable TT-bar buy at or before the deadline
  ('deadline', the time exit).
- AVOID: judged only at the deadline; its target and stop are ignored. Shadow = buy at entry, sell at the last fillable
  TT-bar buy at or before the deadline.
- net = (exit buy − entry sell) × 2 tola − Rs 2,000 packing (net_pkr). BUY came true ⇔ it exited at the target AND net
  > 0 (a target reached at a loss after costs is false; a time exit in profit is false). AVOID came true ⇔ net ≤ 0.
- Unresolved: no entry by the deadline, or the last fillable reading at or before the deadline is 3 or more sessions
  before the deadline's session (reference.end_value's rule with END_VALUE_SESSIONS = rules.unresolved_window_sessions).
- A call without a TT-bar sell in its market_conditions can't be checked for a fill: result 'void'.

Views (a stored Report with a view, blind or final).
- view_dir3 (res.view.dir3.v1), due at ends_at: classify_dir3(reference_value, end value, flat_band_pct). The result is
  came_true when the realised class is the one the view gave strictly the largest probability (the schema's
  'direction'), else false; realized_value is the end value, so Brier and log scores can be recomputed later.
- view_range (same rule, its 80% range part), due at ends_at: came_true ⇔ expected_low ≤ end ≤ expected_high. Skipped
  when the view gave no range.
- p_event (res.std_e12.v1), due at the 12th session after the view's as_of: buy at the first fillable TT-bar sell after
  as_of (no 1% guard: it is an event, not a call), sell at the last fillable TT-bar buy at or before that deadline.
  The result says whether the event E itself happened: came_true ⇔ net > 0. P(E) is scored against it in Phase 2.
- Both stages are resolved; the scoreboard counts only final views (Phase 2).

Deadlines are fixed when written, never recomputed from a later holiday list. A call: the deadline stored with the
record ('deadline_at' at the top level or in exit_rules), else the one write_prediction fixed in its note
('deadline_at=...', knowledge.reports.deadline_note). A view's P(E) round trip: the deadline write_opinion fixed in
its 'report' run event (data.p_event_deadline_at; report@1.1 has no field for it). Only a record with neither (older
records, hand-made tests) has its deadline counted with the current calendar. (Review finding 19: rebuilding "the
list in force then" from items' added_in missed status flips, e.g. a planned Eid made active, which moved deadlines;
that reconstruction is gone.) Counter hours and the 3-session window use the current calendar (the best knowledge of
when the counter was open).

Outcomes are new write-once records (record_type 'outcome', ids out_) written in one writer batch; their run is
{run_id: null, root_run_id: null, mode: live} for live targets as in contracts/examples, and carries the target's root
for replay or test targets so a replay can read its own outcomes.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, Mapping, Sequence

from goldpaper.config import Rules
from goldpaper.contracts import Registries, dec, q4
from goldpaper.ids import new_id
from goldpaper.knowledge.reports import DEADLINE_TAG, stored_baseline
from goldpaper.timeutil import Clock, MarketCalendar, fmt_pkt, karachi_date, parse_utc, to_utc_str
from goldpaper.types import Observation, Outcome, PendingRecord, RunRef, StoredRecord, View, to_dict

TT_SERIES = "gold.pk.rwp.tt_bar.tola_24k"
"""The TT-bar 24K rate per tola (Rawalpindi/Islamabad): calls buy at its sell side and exit at its buy side (D1)."""
TT_SELL, TT_BUY = "sell", "buy"
CALL_RULES = {"BUY": "res.call.buy.v1", "AVOID": "res.call.avoid.v1"}
"""Rule codes for call outcomes (the rules in this module's docstring). Not in resolution_rules.json yet: listed in the
builder report as an additive registry entry."""
VIEW_RULE = "res.view.dir3.v1"
EVENT_RULE = "res.std_e12.v1"
USABLE_STATUSES = ("verified", "unverified")
CLOSED_FLAGS = ("market_closed",)
"""Flags that mean the counter was not dealing. 'not_confirmed_today' is NOT one (review finding 16): pakgold confirms
its base late in the afternoon or evening (20:19 PKT in your sample, 16:03 PKT in research 07), so every reading before
that carries it, which would have closed most of every session. It stays a display flag; holidays are already excluded
by the calendar's counter hours."""
UNRESOLVED_WINDOW_SESSIONS = 3
"""Default of rules.unresolved_window_sessions (= reference.END_VALUE_SESSIONS)."""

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

def _reading_key(obs: Observation) -> tuple[str, str, str]:
    """reference.latest_observation's order. Stored times are canonical UTC strings, so they sort as text."""
    return obs.observed_at, obs.stored_at or "", obs.observation_id


def _utc(value: str | datetime) -> str:
    return to_utc_str(parse_utc(value))


def deadline_session(deadline_at: str) -> date:
    """The Karachi date of the deadline session: deadline_at is midnight in Karachi at its end (reference.
    deadline_session). For a view's ends_at (18:00 PKT) it is that day."""
    return karachi_date(to_utc_str(parse_utc(deadline_at) - timedelta(seconds=1)))


def entry_fill(called_price: Decimal, sells_after_call: Sequence[Observation], rules: Rules
               ) -> tuple[Fill | None, Literal["filled", "not_filled", "pending"]]:
    """The first TT-bar sell after the call: filled at it, or not_filled when it is > 1% above called_price; pending
    when there is no reading yet.

    The caller passes only fillable readings after the call (ChecksEngine does). not_filled also returns the reading
    that was too high, so the outcome can name it."""
    if not sells_after_call:
        return None, "pending"
    fill = Fill.of(min(sells_after_call, key=_reading_key))
    limit = dec(called_price) * (1 + rules.fill_guard_pct / 100)
    return fill, ("not_filled" if fill.value > limit else "filled")


def _deadline_exit(readings: Sequence[Observation], deadline_at: str, calendar: MarketCalendar, window_sessions: int
                   ) -> tuple[Fill | None, Literal["deadline", "unresolved"]]:
    """The last reading at or before the deadline, or unresolved when there is none in the last `window_sessions`
    sessions up to the deadline session (reference.end_value)."""
    cap = _utc(deadline_at)
    last = max((o for o in readings if o.observed_at <= cap), key=_reading_key, default=None)
    if last is None or calendar.sessions_between(last.observed_at, deadline_session(deadline_at)) >= window_sessions:
        return None, "unresolved"
    return Fill.of(last), "deadline"


def exit_fill(target: Decimal, stop: Decimal, buys_after_entry: Sequence[Observation], deadline_at: str,
              calendar: MarketCalendar, *, now: datetime | str | None = None,
              window_sessions: int = UNRESOLVED_WINDOW_SESSIONS) -> tuple[Fill | None, ExitHow]:
    """The first TT-bar buy in counter hours at or past the target (≥) or the stop (≤); else at the deadline the last
    TT-bar buy at or before it ('deadline'), unless no reading exists in the last 3 sessions before it ('unresolved').

    Readings outside counter hours or after the deadline are ignored here; the caller passes only usable readings
    stored by the time of the check. 'pending' while the deadline hasn't passed: at `now` when given, else when no
    reading after the deadline was passed in (so a list that stops mid-window is never taken for a time exit)."""
    cap = _utc(deadline_at)
    in_hours = sorted((o for o in buys_after_entry
                       if o.observed_at <= cap and calendar.in_counter_hours(o.observed_at)), key=_reading_key)
    t, s = dec(target), dec(stop)
    for o in in_hours:
        v = dec(o.value)
        if v >= t:
            return Fill.of(o), "target"
        if v <= s:
            return Fill.of(o), "stop"
    if now is not None:
        passed = parse_utc(now) >= parse_utc(cap)
    else:
        passed = any(o.observed_at > cap for o in buys_after_entry)
    if not passed:
        return None, "pending"
    return _deadline_exit(in_hours, deadline_at, calendar, window_sessions)


def net_pkr(entry_sell: Decimal, exit_buy: Decimal, rules: Rules) -> Decimal:
    """(exit_buy − entry_sell) × 2 tola − Rs 2,000 packing, for one 2-tola bar."""
    return (dec(exit_buy) - dec(entry_sell)) * rules.bar_tola - rules.packing_per_bar_pkr


def classify_dir3(start: Decimal, end: Decimal, flat_band_pct: Decimal) -> Literal["up", "flat", "down"]:
    """res.view.dir3.v1: up if end > start × (1 + band/100); down if end < start × (1 − band/100); else flat."""
    s, e, band = dec(start), dec(end), dec(flat_band_pct) / 100
    if e > s * (1 + band):
        return "up"
    if e < s * (1 - band):
        return "down"
    return "flat"


def stored_deadline(body: Mapping[str, Any]) -> str | None:
    """A deadline stored with the record, if its contract carries one ('deadline_at' at the top level or in
    exit_rules). prediction@1 has none yet; this is read first so an additive field takes over without a code change."""
    for v in (body.get("deadline_at"), (body.get("exit_rules") or {}).get("deadline_at")):
        if v:
            return _utc(v)
    return None


def noted_deadline(body: Mapping[str, Any]) -> str | None:
    """The deadline write_prediction fixed when the call was written and put in its note ('deadline_at=...';
    goldpaper.knowledge.reports.deadline_note), since prediction@1 has no deadline field yet. Reading it means a later
    edit to the holiday list (a new holiday, or a planned one made active) never moves the deadline."""
    m = DEADLINE_TAG.search(str(body.get("note") or ""))
    return _utc(m.group(1)) if m else None


def view_from_report(record: StoredRecord) -> View | None:
    """The View in a stored Report (the predictor's blind or final view), or None when the Report has no resolvable
    view (tool Reports, or a view without a reference value or end time). A 1.0 Report has no opinion_stage: final."""
    body = record.body
    v = body.get("view")
    if not isinstance(v, Mapping) or v.get("reference_value") is None or not v.get("ends_at"):
        return None
    run = body.get("run") or {}
    probs = v.get("probabilities") or {}
    p_event = next((e.get("probability") for e in v.get("events") or () if e.get("rule") == EVENT_RULE), None)
    return View(report_id=body.get("report_id") or record.record_id,
                run=RunRef(run_id=run.get("run_id"), root_run_id=run.get("root_run_id"), mode=run.get("mode", "live")),
                stage=body.get("opinion_stage") or "final", as_of=body["as_of"], ends_at=v["ends_at"],
                reference_series=v["reference_series"], reference_side=v.get("reference_side") or TT_SELL,
                reference_value=v["reference_value"], reference_observed_at=v.get("reference_observed_at"),
                p_up=float(probs.get("up", 0)), p_flat=float(probs.get("flat", 0)), p_down=float(probs.get("down", 0)),
                expected_low=v.get("expected_low"), expected_high=v.get("expected_high"), p_event=p_event,
                flat_band_pct=v.get("flat_band_pct") or "0.5", rule=v.get("resolution_rule") or VIEW_RULE,
                stored_at=body.get("stored_at") or record.stored_at, content_hash=record.content_hash)


# ------------------------------------------------------------------ plain-English pieces for outcome notes

def _rs(x: Decimal) -> str:
    """'Rs 13,688' (or '-Rs 4,400'); two decimals only when the amount has paise."""
    d = dec(x)
    body = f"{abs(d):,.0f}" if d == d.to_integral_value() else f"{abs(d):,.2f}"
    return f"{'-' if d < 0 else ''}Rs {body}"


def _pct(p: float) -> str:
    return f"{Decimal(str(p)) * 100:.0f}%"


def _at(fill: Fill) -> str:
    return fmt_pkt(fill.observed_at)


def _day(ts: str) -> str:
    d = deadline_session(ts)
    return f"{d.day} {d.strftime('%b %Y')}"


# ------------------------------------------------------------------ the engine

class ChecksEngine:
    def __init__(self, *, store: Any, writer: Any, registries: Registries, calendar: MarketCalendar, rules: Rules,
                 clock: Clock):
        """store: goldpaper.data.db.StoreReader; writer: goldpaper.data.writer.StoreWriter."""
        self.store = store
        self.writer = writer
        self.registries = registries
        self.calendar = calendar
        self.rules = rules
        self.clock = clock

    # --- the job
    def resolve(self, now: datetime | None = None) -> list[Outcome]:
        """Resolve every due call and view with the rows stored by now; write each Outcome as a record (record_type
        'outcome', ids out_) through the writer; return the new ones. ARCHITECTURE R2 resolve(now)."""
        at = self._now(now)
        cap = to_utc_str(at)
        # Every outcome ever stored counts for idempotency, even one stored after `now`: never write a second one.
        done = {(r.body.get("target_id"), r.body.get("component")) for r in self.store.records("outcome")}
        new: list[Outcome] = []
        for rec in self.store.records("prediction", stored_by=cap):
            if (rec.body.get("prediction_id") or rec.record_id, "call") in done:
                continue
            out = self.resolve_call(rec.body, at)
            if out is not None:
                new.append(out)
        for rec in self.store.records("report", stored_by=cap):
            view = view_from_report(rec)
            if view is not None:
                new += self._resolve_view(view, at, skip={c for t, c in done if t == view.report_id})
        if not new:
            return []
        stored = self.writer.append_records([self.outcome_record(o) for o in new])
        return [dataclasses.replace(o, stored_at=s.body.get("stored_at") or s.stored_at, prev_hash=s.prev_hash,
                                    hash=s.hash) for o, s in zip(new, stored)]

    # --- calls
    def call_deadline(self, prediction: Mapping[str, Any]) -> str:
        """The call's fixed deadline: the stored one, else as_of + exit_rules.deadline_sessions sessions with the
        holiday list in force when the call was written (module docstring, Deadlines)."""
        stored = stored_deadline(prediction) or noted_deadline(prediction)
        if stored:
            return stored
        exits = prediction.get("exit_rules") or {}
        sessions = int(exits.get("deadline_sessions") or self.rules.call_horizon_sessions)
        return self.calendar.session_deadline(prediction["as_of"], sessions)   # legacy: no fixed deadline stored

    def resolve_call(self, prediction: Mapping[str, Any], now: datetime) -> Outcome | None:
        """One prediction@1 body → its call Outcome (component 'call'), or None while it is still open."""
        p, at = prediction, self._now(now)
        kind = p["call"]
        deadline = self.call_deadline(p)
        cap = min(to_utc_str(at), deadline)
        entry, exits = p.get("entry") or {}, p.get("exit_rules") or {}
        series, side = entry.get("series") or TT_SERIES, entry.get("side") or TT_SELL
        mode = (p.get("run") or {}).get("mode", "live")
        out = dict(target_id=p["prediction_id"], target_as_of=p["as_of"], component="call", rule=CALL_RULES[kind],
                   resolves_at=deadline, at=at, run=p.get("run") or {}, baseline=stored_baseline(p),
                   tags=tuple(p.get("scenario_tags") or ()))

        seen = next((m for m in p.get("market_conditions") or () if (m.get("name"), m.get("side")) == (series, side)),
                    None)
        if seen is None or seen.get("value") is None:
            return self._outcome(**out, result="void",
                                 notes="The call has no TT-bar sell in its market conditions, so its fill can't be "
                                       "checked; it is void, not scored.")
        written = p.get("written_at") or p["as_of"]
        valid_until = min(self.entry_valid_until(written, entry.get("valid_for")), deadline)
        sells = self._readings(series, side, after=written, until=valid_until, stored_by=min(cap, valid_until),
                               mode=mode, fillable=True)
        fill, status = entry_fill(dec(seen["value"]), sells, self.rules)
        if status == "pending":
            if at < parse_utc(valid_until):
                return None
            if valid_until < deadline:
                return self._outcome(**out, result="not_filled",
                                     notes=f"Not filled: no TT-bar sell in counter hours after the call before its "
                                           f"market order expired ({fmt_pkt(valid_until)}, valid for "
                                           f"{_valid_for_text(entry.get('valid_for'))}); it is never filled later "
                                           f"at a price it didn't see.")
            return self._outcome(**out, result="unresolved",
                                 notes=f"No TT-bar sell after the call before its deadline ({_day(deadline)}), so it "
                                       f"never filled; unresolved, never guessed.")
        assert fill is not None
        if status == "not_filled":
            return self._outcome(**out, result="not_filled", entry=fill,
                                 notes=f"Not filled: the first TT-bar sell after the call was {_rs(fill.value)} "
                                       f"({_at(fill)}), more than {self.rules.fill_guard_pct}% above the "
                                       f"{_rs(dec(seen['value']))} the call saw.")

        buys = self._readings(exits.get("series") or TT_SERIES, exits.get("side") or TT_BUY, after=fill.observed_at,
                              until=deadline, stored_by=cap, mode=mode, fillable=True)
        window = self.rules.unresolved_window_sessions
        if kind == "BUY":
            exit_, how = exit_fill(dec(exits["target"]), dec(exits["stop"]), buys, deadline, self.calendar, now=at,
                                   window_sessions=window)
        elif at < parse_utc(deadline):   # an AVOID is judged only at its deadline; its levels are ignored
            return None
        else:
            exit_, how = _deadline_exit(buys, deadline, self.calendar, window)
        if how == "pending":
            return None
        bought = f"Bought at {_rs(fill.value)} ({_at(fill)})"
        if how == "unresolved" or exit_ is None:
            return self._outcome(**out, result="unresolved", entry=fill,
                                 notes=f"{bought}; no TT-bar buy in the last {window} trading days before the "
                                       f"deadline ({_day(deadline)}), so the call is unresolved, never guessed.")
        net = net_pkr(fill.value, exit_.value, self.rules)
        cost = f"net {_rs(net)} for one 2-tola bar after {_rs(self.rules.packing_per_bar_pkr)} packing"
        if kind == "BUY":
            came_true = how == "target" and net > 0
            sold = {"target": "target reached", "stop": "stop reached",
                    "deadline": "time exit at the deadline"}[how]
            extra = " The target was reached, but not after costs." if how == "target" and not came_true else ""
            notes = f"{bought}; {sold}: sold at {_rs(exit_.value)} ({_at(exit_)}); {cost}.{extra}"
        else:
            came_true = net <= 0
            verdict = "Buying would not have made money" if came_true else "Buying would have made money"
            notes = (f"Shadow buy at {_rs(fill.value)} ({_at(fill)}), sold at {_rs(exit_.value)} ({_at(exit_)}) at the "
                     f"deadline; {cost}. {verdict}.")
        return self._outcome(**out, result="came_true" if came_true else "false", entry=fill, exit=exit_, net=net,
                             realized=exit_.value, notes=notes)

    def entry_valid_until(self, written_at: str, valid_for: Mapping[str, Any] | None) -> str:
        """When the call's market order expires: the counter's close on the last of its valid_for sessions, counting
        the session in progress when it was written (if written in counter hours) as the first. Review finding 23:
        every call says valid_for 1 session, but the entry used to be taken up to the 12-session deadline, so after
        an outage a call could fill days later at a price it never saw. Other units (or none) → no limit here."""
        vf = valid_for or {}
        if vf.get("unit") not in (None, "sessions"):
            return "9999-12-31T23:59:59Z"
        n = max(1, int(vf.get("value") or 1))
        k = parse_utc(written_at).astimezone(self.calendar.counter_close_at(karachi_date(written_at)).tzinfo)
        day = k.date()
        if self.calendar.is_session(day) and k < self.calendar.counter_close_at(day):
            first = day
        else:
            first = self.calendar.nth_session_after(written_at, 1)
        last = first if n == 1 else self.calendar.nth_session_after(first, n - 1)
        return to_utc_str(self.calendar.counter_close_at(last))

    # --- views
    def resolve_view(self, view: View, now: datetime) -> list[Outcome]:
        """One view (blind or final) → its Outcomes (view_dir3, view_range, p_event) once each is due."""
        return self._resolve_view(view, self._now(now), skip=set())

    def _resolve_view(self, view: View, at: datetime, skip: set[str]) -> list[Outcome]:
        out: list[Outcome] = []
        base = dict(target_id=view.report_id, target_as_of=view.as_of, at=at, run=to_dict(view.run), baseline=None,
                    tags=())
        window = self.rules.unresolved_window_sessions
        ends = _utc(view.ends_at)
        wants_range = view.expected_low is not None and view.expected_high is not None
        todo = {"view_dir3"} | ({"view_range"} if wants_range else set())
        if at >= parse_utc(ends) and todo - skip:
            end = self._end_value(view.reference_series, view.reference_side, ends, view.run.mode)
            start = dec(view.reference_value)
            if end is None:
                note = (f"No TT-bar sell in the last {window} trading days before {_day(ends)}, so the view is "
                        f"unresolved, never guessed.")
                for comp in sorted(todo - skip):
                    out.append(self._outcome(**base, component=comp, rule=view.rule, resolves_at=ends,
                                             result="unresolved", notes=note))
            else:
                e = Fill.of(end)
                cls = classify_dir3(start, e.value, dec(view.flat_band_pct))
                probs = {"up": view.p_up, "flat": view.p_flat, "down": view.p_down}
                top = max(probs.values())
                called = [k for k, p in probs.items() if p == top]
                move = (e.value / start - 1) * 100
                said = f"TT-bar sell {_rs(e.value)} ({_at(e)}) against {_rs(start)} at the cutoff: {move:+.2f}%"
                if "view_dir3" not in skip:
                    hit = called == [cls]
                    out.append(self._outcome(
                        **base, component="view_dir3", rule=view.rule, resolves_at=ends,
                        result="came_true" if hit else "false", exit=e, realized=e.value,
                        notes=f"{said}, {cls} (flat band ±{view.flat_band_pct}%). The {view.stage} view gave up "
                              f"{_pct(view.p_up)}, flat {_pct(view.p_flat)}, down {_pct(view.p_down)}."))
                if wants_range and "view_range" not in skip:
                    lo, hi = dec(view.expected_low), dec(view.expected_high)
                    inside = lo <= e.value <= hi
                    out.append(self._outcome(
                        **base, component="view_range", rule=view.rule, resolves_at=ends,
                        result="came_true" if inside else "false", exit=e, realized=e.value,
                        notes=f"{said}; {'inside' if inside else 'outside'} the {self.rules.view_range_pct}% range "
                              f"{_rs(lo)} to {_rs(hi)}."))
        if view.p_event is not None and "p_event" not in skip:
            deadline = self.view_event_deadline(view)
            if at >= parse_utc(deadline):
                out.append(self._event_outcome(view, deadline, base))
        return out

    def _event_outcome(self, view: View, deadline: str, base: Mapping[str, Any]) -> Outcome:
        """res.std_e12.v1: buy at the first TT-bar sell after as_of plus packing, sell at the TT-bar buy at the 12th
        session after it; came_true ⇔ E happened (net > 0)."""
        mode, window = view.run.mode, self.rules.unresolved_window_sessions
        sells = self._readings(view.reference_series, TT_SELL, after=view.as_of, until=deadline, stored_by=deadline,
                               mode=mode, fillable=True)
        entry = Fill.of(sells[0]) if sells else None
        exit_, how = None, "unresolved"
        if entry is not None:
            buys = self._readings(view.reference_series, TT_BUY, after=entry.observed_at, until=deadline,
                                  stored_by=deadline, mode=mode, fillable=True)
            exit_, how = _deadline_exit(buys, deadline, self.calendar, window)
        common = dict(base, component="p_event", rule=EVENT_RULE, resolves_at=deadline)
        if entry is None or exit_ is None:
            return self._outcome(**common, result="unresolved", entry=entry,
                                 notes=f"No TT-bar price for the round trip in the last {window} trading days before "
                                       f"{_day(deadline)}; unresolved, never guessed.")
        net = net_pkr(entry.value, exit_.value, self.rules)
        happened = net > 0
        return self._outcome(**common, result="came_true" if happened else "false", entry=entry, exit=exit_, net=net,
                             realized=exit_.value,
                             notes=f"The 12-trading-day round trip {'made' if happened else 'did not make'} money: "
                                   f"bought at {_rs(entry.value)} ({_at(entry)}), sold at {_rs(exit_.value)} "
                                   f"({_at(exit_)}), net {_rs(net)} after {_rs(self.rules.packing_per_bar_pkr)} "
                                   f"packing. The {view.stage} view gave P(E) {_pct(view.p_event or 0)}.")

    # --- records
    def outcome_record(self, outcome: Outcome) -> PendingRecord:
        """The PendingRecord for an Outcome (body = types.to_dict(outcome) without hash fields filled)."""
        body = to_dict(outcome)
        body.update(stored_at=None, prev_hash=None, hash=None)   # present, so the single writer fills them
        return PendingRecord(record_type="outcome", record_id=outcome.outcome_id, body=body, run=outcome.run,
                             as_of=None)

    # --- helpers
    def view_event_deadline(self, view: View) -> str:
        """The P(E) deadline of a view: the one write_opinion fixed in the view's 'report' run event when it was
        written (12 sessions after its cutoff, holiday list in force then); else (older records) counted now."""
        noted = self._noted_view_deadline(view)
        return noted or self.calendar.session_deadline(view.as_of, self.rules.call_horizon_sessions)

    def _noted_view_deadline(self, view: View) -> str | None:
        run_events = getattr(self.store, "run_events", None)
        if run_events is None or not view.run.run_id:
            return None
        try:
            events = run_events(view.run.run_id)
        except Exception:   # noqa: BLE001 - an unreadable log falls back to counting, never stops resolving
            return None
        for e in events:
            data = getattr(e, "data", None) or {}
            if getattr(e, "type", None) == "report" and data.get("report_id") == view.report_id \
                    and data.get("p_event_deadline_at"):
                return _utc(data["p_event_deadline_at"])
        return None

    def _readings(self, name: str, side: str, *, after: str, until: str, stored_by: str, mode: str,
                  fillable: bool) -> list[Observation]:
        """Usable readings observed in (after, until] and stored by stored_by, oldest first. fillable: also in counter
        hours and not flagged closed (a price the counter would have dealt at)."""
        after, until, stored_by = _utc(after), _utc(until), _utc(stored_by)
        rows = self.store.observations(name, side, observed_from=after, observed_to=until, stored_by=stored_by,
                                       mode=mode)
        keep = [o for o in rows if after < o.observed_at <= until and (o.stored_at or o.observed_at) <= stored_by
                and _usable(o) and (not fillable or self._fillable(o))]
        return sorted(keep, key=_reading_key)

    def _fillable(self, obs: Observation) -> bool:
        return self.calendar.in_counter_hours(obs.observed_at) and not set(obs.flags) & set(CLOSED_FLAGS)

    def _end_value(self, name: str, side: str, ends_at: str, mode: str) -> Observation | None:
        """res.view.dir3.v1's end value: the last usable value observed at or before ends_at and stored by it; None
        when there is none in the last 3 sessions up to its session (reference.end_value)."""
        rows = [o for o in self.store.observations(name, side, observed_to=ends_at, stored_by=ends_at, mode=mode)
                if o.observed_at <= ends_at and (o.stored_at or o.observed_at) <= ends_at and _usable(o)]
        last = max(rows, key=_reading_key, default=None)
        if last is None or self.calendar.sessions_between(last.observed_at, deadline_session(ends_at)) \
                >= self.rules.unresolved_window_sessions:
            return None
        return last

    def _now(self, now: datetime | str | None) -> datetime:
        return parse_utc(now) if now is not None else self.clock.now()

    def _outcome(self, *, target_id: str, target_as_of: str, component: str, rule: str, resolves_at: str,
                 at: datetime, run: Mapping[str, Any], result: str, baseline: float | None, tags: tuple[str, ...],
                 entry: Fill | None = None, exit: Fill | None = None, net: Decimal | None = None,
                 realized: Decimal | None = None, notes: str | None = None) -> Outcome:
        mode = run.get("mode", "live")
        return Outcome(outcome_id=new_id("out", at), target_id=target_id, target_as_of=target_as_of,
                       component=component, rule=rule, resolves_at=resolves_at,  # type: ignore[arg-type]
                       resolved_at=to_utc_str(at), result=result,  # type: ignore[arg-type]
                       realized_value=q4(realized) if realized is not None else None, baseline=baseline,
                       run=RunRef(run_id=None, root_run_id=None if mode == "live" else run.get("root_run_id"),
                                  mode=mode),
                       entry_observation_id=entry.observation_id if entry else None,
                       exit_observation_id=exit.observation_id if exit else None,
                       net_pkr=q4(net) if net is not None else None, scenario_tags=tags, notes=notes)


def _valid_for_text(valid_for: Mapping[str, Any] | None) -> str:
    vf = valid_for or {}
    n = int(vf.get("value") or 1)
    return f"{n} session{'s' if n != 1 else ''}"


def _usable(obs: Observation) -> bool:
    """A real number: verified or unverified (a suspect or stale row is never a price)."""
    return obs.status in USABLE_STATUSES
