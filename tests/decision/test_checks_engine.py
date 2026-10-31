"""The checks engine (PHASE1 Checks engine): every resolution path, exact costs, deadlines and the write-once outcome.

Timeline (tests/decision/conftest.py): the call's cutoff is 18:00 PKT Tue 27 Oct 2026 and it is written at 18:08 PKT.
Counter hours are 11:00-21:00 PKT (06:00-16:00Z). Twelve sessions after 27 Oct, skipping Iqbal Day (Mon 9 Nov, active
in calendar.json), end on Wed 11 Nov: the deadline is 2026-11-11T19:00:00Z (midnight in Karachi). Prices after your
27 Oct sample are invented (Illustrative).
"""

from __future__ import annotations

import json
import shutil
from decimal import Decimal

import pytest

from goldpaper.config import RULES
from goldpaper.contracts import Registries, chain_hash, validate
from goldpaper.decision.checks_engine import (CALL_RULES, EVENT_RULE, TT_SERIES, VIEW_RULE, ChecksEngine, Fill,
                                              classify_dir3, deadline_session, entry_fill, exit_fill, net_pkr,
                                              view_from_report)
from goldpaper.ids import is_id
from goldpaper.timeutil import MarketCalendar
from goldpaper.types import Observation, Outcome, RegistryStamp, Run, to_dict

ENTRY_AT = "2026-10-27T13:15:00Z"   # 18:15 PKT: the first TT-bar reading after the call


def ob(at: str, value: str, *, side: str = "buy", oid: str | None = None) -> Observation:
    """A bare TT-bar observation for the pure functions."""
    return Observation(observation_id=oid or f"obs_{at}", asset="gold.pk.24k", name=TT_SERIES, side=side, value=value,
                       unit="PKR/tola", source_id="src_pakgold", source_tool="live_gold_rate", source_ts=None,
                       observed_at=at, fetched_at=at, available_at=at, stored_at=at)


def entered(desk, sell: str = "422300.0000", buy: str = "421100.0000") -> None:
    """The entry reading: 18:15 PKT on the call's day, within 1% of the 422,156 the call saw."""
    desk.tt(ENTRY_AT, sell=sell, buy=buy)


def only(outcomes, component="call"):
    hits = [o for o in outcomes if o.component == component]
    assert len(hits) == 1, outcomes
    return hits[0]


# ------------------------------------------------------------------ costs and classes

def test_net_pkr_is_exact():
    assert net_pkr(Decimal("422156"), Decimal("430000"), RULES) == Decimal("13688")      # 7,844 × 2 − 2,000
    # Selling straight back on 27 Oct costs Rs 4,400: 2 × the Rs 1,200 gap + Rs 2,000 packing (PHASE1 cost line).
    assert net_pkr(Decimal("422156"), Decimal("420956"), RULES) == Decimal("-4400")
    assert net_pkr("422300.0000", "428200.0000", RULES) == Decimal("9800")
    assert net_pkr("422300.5000", "423300.5000", RULES) == 0                              # Rs 1,000 a tola: break-even
    assert net_pkr("422300.1234", "422301.0000", RULES) == Decimal("-1998.2468")          # no rounding inside
    with pytest.raises(TypeError):
        net_pkr(422156.0, Decimal("430000"), RULES)                                         # money is never a float


@pytest.mark.parametrize("end,expected", [
    ("425000", "up"), ("424266.78", "flat"), ("424266.79", "up"),          # band edge: 422,156 × 1.005 = 424,266.78
    ("420045.22", "flat"), ("420045.21", "down"), ("422156", "flat"), ("400000", "down"),
])
def test_classify_dir3_flat_band(end, expected):
    assert classify_dir3(Decimal("422156"), Decimal(end), Decimal("0.5")) == expected


# ------------------------------------------------------------------ entry_fill

def test_entry_fill_pending_without_a_reading():
    assert entry_fill(Decimal("422156"), [], RULES) == (None, "pending")


def test_entry_fill_takes_the_first_sell_after_the_call():
    late, first = ob("2026-10-28T07:00:00Z", "430000", side="sell"), ob(ENTRY_AT, "422300", side="sell")
    fill, status = entry_fill(Decimal("422156"), [late, first], RULES)
    assert status == "filled" and fill == Fill(first.observation_id, Decimal("422300"), ENTRY_AT)


def test_entry_fill_one_percent_guard():
    # 422,156 × 1.01 = 426,377.56: exactly 1% above still fills, a paisa more does not.
    assert entry_fill(Decimal("422156"), [ob(ENTRY_AT, "426377.56", side="sell")], RULES)[1] == "filled"
    fill, status = entry_fill(Decimal("422156"), [ob(ENTRY_AT, "426377.57", side="sell")], RULES)
    assert status == "not_filled" and fill.value == Decimal("426377.57")


# ------------------------------------------------------------------ exit_fill

def test_exit_fill_target_first(calendar):
    buys = [ob("2026-10-29T08:00:00Z", "424800"), ob("2026-10-30T09:00:00Z", "428200"),
            ob("2026-11-02T08:00:00Z", "415000")]
    fill, how = exit_fill(Decimal("428000"), Decimal("416000"), buys, "2026-11-11T19:00:00Z", calendar)
    assert how == "target" and fill.value == Decimal("428200") and fill.observed_at == "2026-10-30T09:00:00Z"


def test_exit_fill_stop_first_fills_through_the_level(calendar):
    buys = [ob("2026-10-29T08:00:00Z", "415900"), ob("2026-10-30T09:00:00Z", "428200")]
    fill, how = exit_fill(Decimal("428000"), Decimal("416000"), buys, "2026-11-11T19:00:00Z", calendar)
    assert how == "stop" and fill.value == Decimal("415900")       # a gap through the stop fills at the reading


def test_exit_fill_levels_are_inclusive(calendar):
    assert exit_fill(Decimal("428000"), Decimal("416000"), [ob("2026-10-29T08:00:00Z", "428000")],
                     "2026-11-11T19:00:00Z", calendar)[1] == "target"
    assert exit_fill(Decimal("428000"), Decimal("416000"), [ob("2026-10-29T08:00:00Z", "416000")],
                     "2026-11-11T19:00:00Z", calendar)[1] == "stop"


def test_exit_fill_ignores_closed_counter_and_after_deadline(calendar):
    buys = [ob("2026-10-29T16:30:00Z", "430000"),     # 21:30 PKT: the counter is shut
            ob("2026-11-01T08:00:00Z", "430000"),     # a Sunday
            ob("2026-11-09T08:00:00Z", "430000"),     # Iqbal Day
            ob("2026-11-11T15:45:00Z", "425000"),     # 20:45 PKT on the deadline day
            ob("2026-11-12T07:00:00Z", "440000")]     # after the deadline
    fill, how = exit_fill(Decimal("428000"), Decimal("416000"), buys, "2026-11-11T19:00:00Z", calendar)
    assert how == "deadline" and fill.value == Decimal("425000")


def test_exit_fill_pending_until_the_deadline(calendar):
    buys = [ob("2026-11-11T15:45:00Z", "425000")]
    assert exit_fill(Decimal("428000"), Decimal("416000"), buys, "2026-11-11T19:00:00Z", calendar,
                     now="2026-11-11T18:59:59Z") == (None, "pending")
    assert exit_fill(Decimal("428000"), Decimal("416000"), buys, "2026-11-11T19:00:00Z", calendar,
                     now="2026-11-11T19:00:00Z")[1] == "deadline"
    # Without `now`, a list that stops before the deadline is never taken for a time exit...
    assert exit_fill(Decimal("428000"), Decimal("416000"), buys, "2026-11-11T19:00:00Z", calendar)[1] == "pending"
    # ...but a reading after the deadline shows it has passed.
    late = buys + [ob("2026-11-12T07:00:00Z", "425500")]
    assert exit_fill(Decimal("428000"), Decimal("416000"), late, "2026-11-11T19:00:00Z", calendar)[1] == "deadline"


@pytest.mark.parametrize("last_day,expected", [("2026-11-07", "deadline"), ("2026-11-06", "unresolved"),
                                               ("2026-11-10", "deadline"), ("2026-11-05", "unresolved")])
def test_exit_fill_three_session_window_across_a_holiday(calendar, last_day, expected):
    # Sessions after Fri 6 Nov up to Wed 11 Nov: Sat 7, Tue 10, Wed 11 = 3 (Iqbal Day skipped) → unresolved.
    buys = [ob(f"{last_day}T08:00:00Z", "425000")]
    assert exit_fill(Decimal("428000"), Decimal("416000"), buys, "2026-11-11T19:00:00Z", calendar,
                     now="2026-11-12T00:00:00Z")[1] == expected


def test_window_and_deadline_session_match_the_reference(reference, calendar):
    holidays = sorted(calendar.holidays)
    deadline = "2026-11-11T19:00:00Z"
    for ts in ("2026-11-11T19:00:00Z", "2026-11-10T13:00:00Z", "2026-11-14T19:00:00Z", "2026-11-15T13:00:00Z"):
        assert deadline_session(ts) == reference.deadline_session(ts)
    days = [f"2026-10-{d}" for d in range(28, 32)] + [f"2026-11-{d:02d}" for d in range(1, 12)]
    for day in days:
        at = f"{day}T08:00:00Z"
        ref_obs = [{"observation_id": "obs_x", "name": TT_SERIES, "side": "buy", "value": "425000", "observed_at": at,
                    "run": {"root_run_id": None, "mode": "live"}, "stored_at": at}]
        ref = reference.end_value(ref_obs, {"name": TT_SERIES, "side": "buy"}, deadline,
                                  {"root_run_id": None, "mode": "live", "as_of": "2026-11-12T00:00:00Z"}, holidays)
        # The reference has no counter-hours rule: compare only on session days, where 13:00 PKT is in hours.
        if calendar.is_session(day):
            mine = exit_fill(Decimal("999999"), Decimal("1"), [ob(at, "425000")], deadline, calendar,
                             now="2026-11-12T00:00:00Z")
            assert (mine[1] == "unresolved") == (ref is None), day


# ------------------------------------------------------------------ BUY calls through the engine

def test_buy_target_first_came_true(desk):
    p = desk.call("BUY")
    entered(desk)
    desk.tt("2026-10-29T08:00:00Z", sell="426000.0000", buy="424800.0000")
    desk.tt("2026-10-30T09:00:00Z", sell="429400.0000", buy="428200.0000")     # buy ≥ 428,000: target
    desk.tt("2026-11-02T08:00:00Z", sell="416200.0000", buy="415000.0000")     # a later stop doesn't matter
    out = only(desk.resolve("2026-10-30T09:30:00Z"))
    assert (out.result, out.component, out.rule) == ("came_true", "call", CALL_RULES["BUY"])
    assert out.target_id == p["prediction_id"] and out.target_as_of == desk.CALL_AS_OF
    assert out.resolves_at == desk.DEADLINE and out.resolved_at == "2026-10-30T09:30:00Z"
    assert out.realized_value == "428200.0000" and out.net_pkr == "9800.0000"   # (428,200 − 422,300) × 2 − 2,000
    assert out.baseline == 0.35 and out.scenario_tags == ("scenario.fed_week",)
    entry = next(o for o in desk.store.obs if o.observed_at == ENTRY_AT and o.side == "sell")
    exit_ = next(o for o in desk.store.obs if o.observed_at == "2026-10-30T09:00:00Z" and o.side == "buy")
    assert (out.entry_observation_id, out.exit_observation_id) == (entry.observation_id, exit_.observation_id)
    assert "target reached" in out.notes and "Rs 9,800" in out.notes and "Rs 2,000 packing" in out.notes


def test_buy_target_reached_but_not_after_costs_is_false(desk):
    # Filled 0.9% above what the call saw; the target (just over seen + Rs 1,000 a tola) then nets a loss.
    desk.call("BUY", target="423200.0000", stop="416000.0000")
    entered(desk, sell="425900.0000", buy="424700.0000")
    desk.tt("2026-10-29T08:00:00Z", sell="424400.0000", buy="423200.0000")
    out = only(desk.resolve("2026-10-29T09:00:00Z"))
    assert out.result == "false" and out.net_pkr == "-7400.0000"               # (423,200 − 425,900) × 2 − 2,000
    assert "not after costs" in out.notes


def test_buy_target_at_exactly_zero_net_is_false(desk):
    # Target 423,300 is just over seen + Rs 1,000 a tola; filled at 422,300 it nets exactly zero: no money made.
    desk.call("BUY", target="423300.0000")
    entered(desk)
    desk.tt("2026-10-29T08:00:00Z", sell="424500.0000", buy="423300.0000")
    out = only(desk.resolve("2026-10-29T09:00:00Z"))
    assert (out.result, out.net_pkr) == ("false", "0.0000")


def test_buy_stop_first_is_false(desk):
    desk.call("BUY")
    entered(desk)
    desk.tt("2026-10-29T08:00:00Z", sell="417100.0000", buy="415900.0000")     # through the 416,000 stop
    desk.tt("2026-10-30T09:00:00Z", sell="429400.0000", buy="428200.0000")
    out = only(desk.resolve("2026-10-30T10:00:00Z"))
    assert out.result == "false" and out.realized_value == "415900.0000" and out.net_pkr == "-14800.0000"
    assert "stop reached" in out.notes


def test_buy_time_exit_at_the_deadline(desk):
    desk.call("BUY")
    entered(desk)
    desk.tt("2026-11-04T08:00:00Z", sell="426100.0000", buy="424900.0000")
    desk.tt("2026-11-11T15:45:00Z", sell="426200.0000", buy="425000.0000")     # 20:45 PKT, the last in hours
    desk.tt("2026-11-11T16:30:00Z", sell="429200.0000", buy="428000.0000")     # 21:30 PKT: shut, ignored
    assert desk.resolve("2026-11-11T18:59:59Z") == []                          # one second before: still open
    out = only(desk.resolve(desk.DEADLINE))
    assert out.result == "false" and out.realized_value == "425000.0000"
    assert out.net_pkr == "3400.0000" and "time exit" in out.notes             # in profit, but not the target


def test_buy_not_filled_more_than_one_percent_above(desk):
    desk.call("BUY")
    entered(desk, sell="426400.0000", buy="425200.0000")                       # > 426,377.56
    out = only(desk.resolve("2026-10-27T13:20:00Z"))
    assert out.result == "not_filled" and out.realized_value is None and out.net_pkr is None
    assert out.entry_observation_id is not None and out.exit_observation_id is None
    assert "Not filled" in out.notes and "Rs 426,400" in out.notes


def test_entry_is_the_first_sell_after_the_call_was_written(desk):
    desk.call("BUY")
    desk.tt("2026-10-27T13:05:00Z", sell="427000.0000", buy="425800.0000")     # after the cutoff, before the call
    entered(desk)
    desk.tt("2026-10-30T09:00:00Z", sell="429400.0000", buy="428200.0000")
    out = only(desk.resolve("2026-10-30T10:00:00Z"))
    assert out.result == "came_true" and out.net_pkr == "9800.0000"            # entry 422,300, not 427,000


def test_holiday_shifted_deadline(desk, make_desk, no_holidays):
    plain = make_desk(no_holidays)
    for d in (desk, plain):
        d.call("BUY")
        entered(d)
        d.tt("2026-11-10T15:45:00Z", sell="425200.0000", buy="424000.0000")
        d.tt("2026-11-11T15:45:00Z", sell="426200.0000", buy="425000.0000")
    # Without holidays the 12th session is Tue 10 Nov: the time exit sells at Tuesday's last buy.
    out = only(plain.resolve(desk.DEADLINE_NO_HOLIDAY))
    assert out.resolves_at == desk.DEADLINE_NO_HOLIDAY and out.realized_value == "424000.0000"
    # With Iqbal Day (Mon 9 Nov) it is Wed 11 Nov: still open on Tuesday night, then Wednesday's last buy.
    assert desk.resolve(desk.DEADLINE_NO_HOLIDAY) == []
    out = only(desk.resolve(desk.DEADLINE))
    assert out.resolves_at == desk.DEADLINE and out.realized_value == "425000.0000"


def test_deadline_is_fixed_by_the_calendar_in_force_when_written(desk, make_desk, tmp_path):
    """Review finding 19: calendar 1.1 confirms a planned closure on Thu 5 Nov (a status flip: added_in unchanged), as
    calendar.json's own rules do when Eid is confirmed. Rebuilding 'the list in force then' from added_in can't undo
    that, so deadlines are fixed when written: the call's in its note, the view's P(E) one in its report event."""
    from goldpaper.decision.checks_engine import view_from_report
    from goldpaper.knowledge.reports import deadline_note
    from goldpaper.types import RunEvent
    root = tmp_path / "registry"
    shutil.copytree(desk.registries.root, root)
    for f in [root, *root.iterdir()]:                     # the installed tree is read-only: the copy keeps its modes
        f.chmod(f.stat().st_mode | 0o200)
    cal = json.loads((root / "calendar.json").read_text())
    cal["version"] = "1.1"
    cal["items"].append({"date": "2026-11-05", "name": "(Illustrative) closure, confirmed", "kind": "public",
                         "estimated": False, "status": "active", "added_in": cal["items"][0].get("added_in", "1.0")})
    (root / "calendar.json").write_text(json.dumps(cal))
    later = make_desk(MarketCalendar.from_registry(root), Registries(root))
    moved = "2026-11-12T19:00:00Z"                         # what counting with calendar 1.1 gives
    # the call: the deadline fixed in its note holds; only a legacy call without one is counted now
    p = later.call("BUY", note=deadline_note(desk.DEADLINE, "1.0"))
    assert later.engine().call_deadline(p) == desk.DEADLINE
    legacy = later.call("BUY", store=False)
    assert later.engine().call_deadline(legacy) == moved
    # the view: the P(E) deadline fixed in its 'report' run event holds; without the event it is counted now
    rec = later.view()
    run_id = rec.body["run"]["run_id"]
    later.store.events[run_id] = [RunEvent(run_id=run_id, seq=1, ts=desk.CALL_AS_OF, actor="write_tools",
                                           type="report", data={"report_id": rec.record_id,
                                                                "p_event_deadline_at": desk.DEADLINE,
                                                                "calendar_version": "1.0"})]
    view = view_from_report(rec)
    assert later.engine().view_event_deadline(view) == desk.DEADLINE
    later.store.events.clear()
    assert later.engine().view_event_deadline(view) == moved
    later.store.events[run_id] = [RunEvent(run_id=run_id, seq=1, ts=desk.CALL_AS_OF, actor="write_tools",
                                           type="report", data={"report_id": rec.record_id,
                                                                "p_event_deadline_at": desk.DEADLINE})]
    later.tt("2026-10-27T13:15:00Z", sell="422156.0000", buy="420956.0000")
    later.tt("2026-11-11T11:00:00Z", sell="425200.0000", buy="424000.0000")
    outs = [o for o in later.resolve(desk.DEADLINE) if o.component == "p_event"]
    assert [o.resolves_at for o in outs] == [desk.DEADLINE]


def test_the_deadline_fixed_in_the_note_wins_over_a_later_calendar(desk):
    """write_prediction fixes the deadline in the call's note (prediction@1 has no deadline field yet); the engine
    reads it back, so even a planned holiday made active later can't move it (integrator, 31 Oct 2026)."""
    p = desk.call("BUY", store=False)
    p["note"] = "Deadline: end of 13 Nov 2026 (deadline_at=2026-11-13T19:00:00Z, calendar 1.0)."
    assert desk.engine().call_deadline(p) == "2026-11-13T19:00:00Z"
    p["exit_rules"]["deadline_at"] = "2026-11-20T19:00:00Z"            # an explicit field (a later contract) first
    assert desk.engine().call_deadline(p) == "2026-11-20T19:00:00Z"


def test_a_fallback_baseline_is_never_carried_into_the_outcome(desk):
    """Fewer than 20 trading days stored: prediction@1 still needs a number, so write_prediction stores a fixed
    fallback and marks the note; the outcome carries no baseline then (PHASE1: 'not yet available')."""
    desk.call("BUY", baseline=0.42, note="Baseline not yet available (baseline=not_yet_available).")
    entered(desk)
    desk.tt("2026-11-11T15:45:00Z", sell="425200.0000", buy="424000.0000")
    out = only(desk.resolve(desk.DEADLINE))
    assert out.baseline is None


def test_a_stored_deadline_is_used_as_is(desk):
    p = desk.call("BUY", store=False)
    p["exit_rules"]["deadline_at"] = "2026-11-20T19:00:00Z"
    assert desk.engine().call_deadline(p) == "2026-11-20T19:00:00Z"
    p.pop("exit_rules")
    p["deadline_at"] = "2026-11-21T19:00:00Z"
    assert desk.engine().call_deadline(p) == "2026-11-21T19:00:00Z"


@pytest.mark.parametrize("last_day,expected", [("2026-11-07", "false"), ("2026-11-06", "unresolved")])
def test_unresolved_without_a_price_in_the_last_three_sessions(desk, last_day, expected):
    desk.call("BUY")
    entered(desk)
    desk.tt(f"{last_day}T10:00:00Z", sell="425200.0000", buy="424000.0000")
    out = only(desk.resolve(desk.DEADLINE))
    assert out.result == expected
    if expected == "unresolved":
        assert out.realized_value is None and out.net_pkr is None and out.entry_observation_id is not None
        assert "never guessed" in out.notes


def test_the_market_order_expires_after_its_one_session(desk):
    """Review finding 23: entry.valid_for is 1 session, so a call written at 18:08 PKT fills only until that
    session's counter close (21:00 PKT); with no reading by then it is not filled, never filled days later."""
    desk.call("BUY")
    assert desk.resolve("2026-10-27T15:59:00Z") == []                           # 20:59 PKT: still valid
    out = only(desk.resolve("2026-10-27T16:00:00Z"))                             # 21:00 PKT: the order expired
    assert out.result == "not_filled" and out.entry_observation_id is None and "expired" in out.notes
    assert "27 Oct 2026, 21:00 PKT" in out.notes


def test_a_reading_days_later_never_fills_a_call(desk):
    desk.call("BUY")
    desk.tt("2026-10-29T08:00:00Z", sell="422300.0000", buy="421100.0000")      # two days later (after an outage)
    out = only(desk.resolve("2026-10-29T09:00:00Z"))
    assert out.result == "not_filled" and out.entry_observation_id is None


def test_a_call_written_after_the_close_is_valid_for_the_next_session(desk):
    desk.call("BUY", written_at="2026-10-27T16:30:00Z")                        # 21:30 PKT, after the close
    assert desk.engine().entry_valid_until("2026-10-27T16:30:00Z", {"value": 1, "unit": "sessions"}) == \
        "2026-10-28T16:00:00Z"
    desk.tt("2026-10-28T06:00:00Z", sell="422156.0000", buy="420956.0000")      # 11:00 PKT next day: fills
    desk.tt("2026-10-29T08:00:00Z", sell="429400.0000", buy="428200.0000")
    out = only(desk.resolve("2026-10-29T09:00:00Z"))
    assert out.result == "came_true"


def test_unresolved_when_never_filled_before_the_deadline(desk):
    """A call whose order stays valid to the deadline (a longer valid_for) and never gets a reading: unresolved."""
    p = desk.call("BUY", store=False)
    p["entry"]["valid_for"] = {"value": 20, "unit": "sessions"}      # past the 12-session deadline
    desk.add("prediction", p["prediction_id"], p, stored_at=p["written_at"])
    assert desk.resolve("2026-11-10T00:00:00Z") == []                           # no reading yet: still open
    out = only(desk.resolve(desk.DEADLINE))
    assert out.result == "unresolved" and out.entry_observation_id is None and "never filled" in out.notes


def test_bad_readings_never_fill_or_exit(desk):
    desk.call("BUY")
    desk.tt("2026-10-27T13:10:00Z", sell="42230.0000", buy="42110.0000", status="suspect")   # per-10 g read as tola
    entered(desk)
    desk.tt("2026-10-29T08:00:00Z", sell="43000.0000", buy="42000.0000", status="suspect")   # would hit the stop
    desk.tt("2026-10-29T09:00:00Z", sell="415000.0000", buy="414000.0000", status="stale")
    desk.tt("2026-10-30T07:00:00Z", sell="430000.0000", buy="429000.0000", flags=("market_closed",))
    assert desk.resolve("2026-11-02T00:00:00Z") == []                           # nothing usable crossed a level
    desk.tt("2026-11-02T08:00:00Z", sell="429400.0000", buy="428200.0000")
    out = only(desk.resolve("2026-11-02T09:00:00Z"))
    assert out.result == "came_true" and out.net_pkr == "9800.0000"


def test_a_reading_before_the_days_base_confirmation_is_a_real_price(desk):
    """Review finding 16: pakgold confirms its base around 16:00–20:19 PKT, so readings earlier in the day carry
    not_confirmed_today. They are prices the counter dealt at (holidays are excluded by the calendar), so they fill
    the entry and hit levels."""
    desk.call("BUY")
    desk.tt("2026-10-27T13:15:00Z", sell="422156.0000", buy="420956.0000", flags=("not_confirmed_today",))  # 18:15
    desk.tt("2026-10-29T06:00:00Z", sell="429400.0000", buy="428200.0000", flags=("not_confirmed_today",))  # 11:00
    out = only(desk.resolve("2026-10-29T07:00:00Z"))
    assert out.result == "came_true" and out.entry_observation_id is not None


def test_an_unchanged_price_never_stops_a_call_out(desk):
    """Review finding 15: a stop below the TT-bar buy (write_prediction now refuses one above it) is never hit by
    readings that don't move."""
    desk.call("BUY")
    for day in ("27", "28", "29"):
        desk.tt(f"2026-10-{day}T13:15:00Z", sell="422156.0000", buy="420956.0000")
    assert desk.resolve("2026-10-29T14:00:00Z") == []


def test_reads_only_rows_stored_by_now(desk):
    desk.call("BUY")
    entered(desk)
    desk.tt("2026-10-29T08:00:00Z", sell="429400.0000", buy="428200.0000", stored_at="2026-10-29T10:00:00Z")
    assert desk.resolve("2026-10-29T09:00:00Z") == []
    assert only(desk.resolve("2026-10-29T10:00:00Z")).result == "came_true"


def test_a_row_stored_after_the_deadline_never_changes_the_outcome(desk):
    desk.call("BUY")
    entered(desk)
    desk.tt("2026-11-11T14:00:00Z", sell="426200.0000", buy="425000.0000")
    desk.tt("2026-11-11T15:00:00Z", sell="429400.0000", buy="428200.0000", stored_at="2026-11-12T03:00:00Z")
    out = only(desk.resolve("2026-11-13T00:00:00Z"))                            # computed late, same answer
    assert out.result == "false" and out.realized_value == "425000.0000"


def test_void_when_the_call_saw_no_tt_bar_sell(desk):
    p = desk.call("BUY", store=False)
    p["market_conditions"] = []
    out = desk.engine().resolve_call(p, desk.engine().clock.now())
    assert out.result == "void" and "can't be checked" in out.notes


# ------------------------------------------------------------------ AVOID calls

@pytest.mark.parametrize("exit_buy,result,net", [
    ("421000.0000", "came_true", "-4600.0000"),     # buying would have lost money
    ("423300.0000", "came_true", "0.0000"),         # nets exactly zero: still came true
    ("425000.0000", "false", "3400.0000"),          # buying would have made money
])
def test_avoid_is_judged_at_the_deadline(desk, exit_buy, result, net):
    desk.call("AVOID", target="428000.0000", stop="416000.0000", baseline=0.59)
    entered(desk)
    desk.tt("2026-10-30T09:00:00Z", sell="431400.0000", buy="430200.0000")     # past its target: ignored
    desk.tt("2026-11-03T09:00:00Z", sell="414000.0000", buy="412800.0000")     # past its stop: ignored
    desk.tt("2026-11-11T15:45:00Z", sell="430000.0000", buy=exit_buy)
    assert desk.resolve("2026-11-11T18:00:00Z") == []
    out = only(desk.resolve(desk.DEADLINE))
    assert (out.result, out.net_pkr, out.rule, out.baseline) == (result, net, CALL_RULES["AVOID"], 0.59)
    assert out.realized_value == exit_buy and "Shadow buy at Rs 422,300" in out.notes


def test_avoid_not_filled(desk):
    desk.call("AVOID")
    entered(desk, sell="426400.0000", buy="425200.0000")
    out = only(desk.resolve("2026-10-27T14:00:00Z"))
    assert out.result == "not_filled" and out.rule == CALL_RULES["AVOID"]


def test_avoid_unresolved(desk):
    desk.call("AVOID")
    entered(desk)
    desk.tt("2026-11-05T10:00:00Z", sell="425200.0000", buy="424000.0000")
    assert only(desk.resolve(desk.DEADLINE)).result == "unresolved"


# ------------------------------------------------------------------ records, idempotency, modes

def test_outcomes_are_new_chained_records(desk):
    desk.call("BUY")
    entered(desk)
    desk.tt("2026-10-30T09:00:00Z", sell="429400.0000", buy="428200.0000")
    [out] = desk.resolve("2026-10-30T09:30:00Z")
    [batch] = desk.writer.batches
    [pending] = batch
    assert pending.record_type == "outcome" and pending.record_id == out.outcome_id and is_id(out.outcome_id, "out")
    assert pending.as_of is None and pending.run == out.run and out.run.mode == "live"
    assert out.run.run_id is None and out.run.root_run_id is None                 # as in contracts/examples
    assert set(pending.body) == {f for f in to_dict(out)}
    assert pending.body["stored_at"] is None and pending.body["hash"] is None     # the writer fills them
    rec = desk.store.recs[-1]
    assert rec.body["stored_at"] == "2026-10-30T09:30:00Z" == out.stored_at
    assert rec.body["hash"] == out.hash == chain_hash(rec.prev_hash, rec.body)
    assert rec.prev_hash == desk.store.recs[-2].hash == out.prev_hash
    stored_call = next(r for r in desk.store.recs if r.record_type == "prediction")
    assert stored_call.body["hash"] == chain_hash(stored_call.prev_hash, stored_call.body)   # the call is untouched


def test_resolve_is_idempotent(desk):
    desk.call("BUY")
    entered(desk, sell="426400.0000", buy="425200.0000")
    assert len(desk.resolve("2026-10-27T14:00:00Z")) == 1
    assert desk.resolve("2026-10-28T14:00:00Z") == [] and len(desk.writer.batches) == 1
    assert len(desk.outcomes()) == 1


def test_open_calls_write_nothing(desk):
    desk.call("BUY")
    entered(desk)
    assert desk.resolve("2026-10-28T10:00:00Z") == [] and desk.writer.batches == []


def test_replay_outcomes_keep_their_root(desk):
    p = desk.call("BUY", mode="replay")
    desk.tt(ENTRY_AT, sell="426400.0000", buy="425200.0000", mode="replay")
    desk.tt(ENTRY_AT, sell="422300.0000", buy="421100.0000")                    # a live row: not this replay's
    out = only(desk.resolve("2026-10-27T14:00:00Z"))
    assert out.result == "not_filled"
    assert out.run.mode == "replay" and out.run.root_run_id == p["run"]["root_run_id"]


def test_prediction_fixture_is_a_valid_contract_record(desk):
    p = desk.call("BUY")
    assert validate(p, "prediction", "1.0") == []


# ------------------------------------------------------------------ views

def view_prices(desk, end_sell: str = "425000.0000", end_buy: str = "423800.0000") -> None:
    entered(desk)
    desk.tt("2026-11-10T12:45:00Z", sell=end_sell, buy=end_buy)     # 17:45 PKT on the view's last day


def test_view_dir3_and_range_resolve_at_ends_at(desk):
    rec = desk.view()
    view_prices(desk)
    assert desk.resolve("2026-11-10T12:59:59Z") == []
    outs = desk.resolve(desk.VIEW_ENDS)
    assert {o.component for o in outs} == {"view_dir3", "view_range"}
    d3, rng = only(outs, "view_dir3"), only(outs, "view_range")
    assert d3.target_id == rec.record_id and d3.rule == VIEW_RULE and d3.resolves_at == desk.VIEW_ENDS
    assert d3.result == "came_true" and d3.realized_value == "425000.0000" and d3.baseline is None
    assert "up" in d3.notes and "+0.67%" in d3.notes
    assert rng.result == "came_true" and "inside the 80% range" in rng.notes


@pytest.mark.parametrize("end_sell,dir3,in_range", [
    ("423000.0000", "false", "came_true"),          # flat, but the view called up
    ("433000.0000", "came_true", "false"),          # up, outside the 418,000–432,000 range
    ("417000.0000", "false", "false"),              # down and below the range
    ("432000.0000", "came_true", "came_true"),      # the range's ends are inside it
    ("418000.0000", "false", "came_true"),
])
def test_view_classes_and_range(desk, end_sell, dir3, in_range):
    desk.view()
    view_prices(desk, end_sell=end_sell)
    outs = desk.resolve(desk.VIEW_ENDS)
    assert (only(outs, "view_dir3").result, only(outs, "view_range").result) == (dir3, in_range)


def test_a_tied_top_class_is_false(desk):
    desk.view(probs=(0.4, 0.4, 0.2))
    view_prices(desk)
    assert only(desk.resolve(desk.VIEW_ENDS), "view_dir3").result == "false"


def test_view_unresolved_without_a_recent_price(desk):
    desk.view()
    entered(desk)
    desk.tt("2026-11-05T10:00:00Z", sell="425000.0000", buy="423800.0000")   # Fri 6, Sat 7, Tue 10 follow: 3
    outs = desk.resolve(desk.VIEW_ENDS)
    assert {o.result for o in outs} == {"unresolved"} and len(outs) == 2


def test_view_end_value_is_what_was_stored_by_ends_at(desk):
    desk.view()
    view_prices(desk)
    desk.tt("2026-11-10T12:59:58Z", sell="440000.0000", buy="438800.0000", stored_at="2026-11-10T13:00:05Z")
    out = only(desk.resolve("2026-11-10T14:00:00Z"), "view_dir3")
    assert out.realized_value == "425000.0000"


def test_view_p_event_at_twelve_sessions(desk):
    desk.view()
    view_prices(desk)
    desk.tt("2026-11-11T15:45:00Z", sell="425200.0000", buy="424000.0000")
    assert {o.component for o in desk.resolve(desk.VIEW_ENDS)} == {"view_dir3", "view_range"}
    assert desk.resolve("2026-11-11T18:59:59Z") == []
    ev = only(desk.resolve(desk.DEADLINE), "p_event")
    assert ev.rule == EVENT_RULE and ev.resolves_at == desk.DEADLINE
    assert ev.result == "came_true" and ev.net_pkr == "1400.0000"           # (424,000 − 422,300) × 2 − 2,000
    assert "P(E) 48%" in ev.notes


def test_view_p_event_did_not_happen(desk):
    desk.view()
    view_prices(desk)
    desk.tt("2026-11-11T15:45:00Z", sell="423000.0000", buy="421800.0000")
    ev = only(desk.resolve("2026-11-12T00:00:00Z"), "p_event")
    assert ev.result == "false" and ev.net_pkr == "-3000.0000"


def test_view_p_event_needs_more_than_zero(desk):
    desk.view()
    view_prices(desk)
    desk.tt("2026-11-11T15:45:00Z", sell="424500.0000", buy="423300.0000")
    ev = only(desk.resolve("2026-11-12T00:00:00Z"), "p_event")
    assert (ev.result, ev.net_pkr) == ("false", "0.0000")             # E is "nets more than zero"


def test_blind_and_final_views_are_both_resolved(desk):
    blind, final = desk.view(stage="blind"), desk.view(stage="final")
    view_prices(desk)
    desk.tt("2026-11-11T15:45:00Z", sell="425200.0000", buy="424000.0000")
    outs = desk.resolve("2026-11-12T00:00:00Z")
    assert sorted((o.target_id, o.component) for o in outs) == sorted(
        (r.record_id, c) for r in (blind, final) for c in ("view_dir3", "view_range", "p_event"))
    assert desk.resolve("2026-11-13T00:00:00Z") == []


def test_view_without_range_or_event(desk):
    desk.view(low=None, high=None, p_event=None)
    view_prices(desk)
    outs = desk.resolve("2026-11-12T00:00:00Z")
    assert [o.component for o in outs] == ["view_dir3"]


def test_view_from_report(desk, bodies):
    v = view_from_report(desk.view(schema_version="1.0"))
    assert v.stage == "final" and v.p_event == 0.48 and v.reference_value == desk.SEEN_SELL
    assert view_from_report(desk.view(stage="blind")).stage == "blind"
    tool = bodies["report"]()
    tool["view"] = None
    assert view_from_report(desk.add("report", tool["report_id"], tool, stored_at=desk.CALL_WRITTEN)) is None


def test_resolve_view_directly(desk):
    v = view_from_report(desk.view())
    view_prices(desk)
    outs = desk.engine().resolve_view(v, "2026-11-10T13:00:00Z")
    assert isinstance(outs[0], Outcome) and desk.writer.batches == []      # resolve_view computes, resolve writes
