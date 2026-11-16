from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from goldpaper.agent.budget import BudgetGovernor
from goldpaper.timeutil import parse_utc
from goldpaper.types import SessionResult

from kfixtures import RUN_AT


@pytest.fixture
def frozen_clock(kstore):
    return kstore.at(RUN_AT).clock


@pytest.fixture
def gov(kstore, frozen_clock, settings):
    return BudgetGovernor(store=kstore.reader, writer=kstore.writer, rules=settings.rules, clock=frozen_clock)


def unix(utc: str) -> int:
    return int(parse_utc(utc).timestamp())


def info(status, wtype, *, resets="2026-10-30T00:00:00Z", utilization=None, overage_status=None):
    from claude_agent_sdk import RateLimitInfo
    return RateLimitInfo(status=status, rate_limit_type=wtype, resets_at=unix(resets) if resets else None,
                         utilization=utilization, overage_status=overage_status)


def test_fresh_day_is_allowed(gov):
    d = gov.allow()
    assert d.allowed and d.runs_today == 0 and d.weekly_utilization_pct is None and not d.degrade


def test_runs_a_day_are_counted_retries_not_with_no_cap_and_a_new_day_resets(gov, frozen_clock):
    for run in "ABCDE":                               # the 2 scheduled runs and extra runs: no daily cap (Stage 7)
        gov.record_start(f"run_{run}", 1)
        gov.record_start(f"run_{run}2", 2)            # its retry
    d = gov.allow()
    assert d.allowed and d.runs_today == 5 and d.reason == "Allowed: 5 runs started today."
    frozen_clock.advance(days=1)
    assert gov.allow().allowed and gov.runs_today() == 0


def test_survives_a_restart(gov, kstore, frozen_clock, settings):
    for run in "ABC":
        gov.record_start(f"run_{run}", 1)
    again = BudgetGovernor(store=kstore.reader, writer=kstore.writer, rules=settings.rules, clock=frozen_clock)
    assert again.runs_today() == 3
    assert kstore.reader.state("budget", "runs")["run_ids"] == ["run_A", "run_B", "run_C"]


def used(gov, usd, model="m-top", session="critic"):
    gov.record_use(SessionResult(session_id="s", ok=True, model_usage={model: {"costUSD": usd, "inputTokens": 9}}),
                   run_id="run_A", session=session, model=model)


def test_a_session_cut_off_before_its_result_counts_as_the_costliest_of_its_model_this_week(kstore, frozen_clock,
                                                                                            settings):
    gov = BudgetGovernor(store=kstore.reader, writer=kstore.writer, rules=settings.rules, clock=frozen_clock,
                         weekly_budget={"m-top": Decimal("10")})
    cut = SessionResult(session_id=None, ok=False, error_class="timeout")
    gov.record_use(cut, run_id="run_A", session="predictor_1", model="m-top")
    assert gov.week_use() == {}, "nothing to estimate from yet"
    used(gov, 1.5)
    used(gov, 2.5)
    for ec in ("timeout", "crash", "guardrail", "rate_limit", "startup_check"):
        gov.record_use(replace(cut, error_class=ec), run_id="run_A", session="predictor_1", model="m-top")
    assert gov.week_use() == {"m-top": Decimal("14.0")}, "four estimates of 2.5; a failed startup used nothing"
    assert kstore.reader.state("budget", "use")["sessions"][-1]["estimate"] is True


def test_our_own_count_per_model_over_a_rolling_week_degrades_at_60_and_skips_above_80(kstore, frozen_clock,
                                                                                         settings):
    gov = BudgetGovernor(store=kstore.reader, writer=kstore.writer, rules=settings.rules, clock=frozen_clock,
                         weekly_budget={"m-top": Decimal("10"), "m-fast": Decimal("100")})
    used(gov, 3.5)
    used(gov, 40.0, "m-fast", "predictor_1")
    d = gov.allow()
    assert d.allowed and not d.degrade and d.weekly_utilization_pct == 40 and gov.week_use() == {
        "m-top": Decimal("3.5"), "m-fast": Decimal("40.0")}
    used(gov, 2.5)                                    # m-top at 60%: one critique
    d = gov.allow()
    assert d.allowed and d.degrade and "one critique" in d.reason
    used(gov, 2.1)                                    # 81%
    assert not gov.allow().allowed and "81%" in gov.allow().reason
    frozen_clock.advance(days=7)                      # a week on, every session has rolled off
    assert gov.allow().allowed and gov.week_use() == {}
    used(gov, 99.0, "m-unbudgeted")                   # a model with no budget counts only in the plan's reading
    assert gov.weekly_utilization_pct() is None
    assert gov.own_weekly_pct() == 0.0, "Gate G's own count: a budget line and no use is 0%"
    gov.weekly_budget = {}
    assert gov.own_weekly_pct() is None, "no [budget.weekly] line: not known"


def test_the_higher_of_our_count_and_the_plans_reading_wins(kstore, frozen_clock, settings):
    gov = BudgetGovernor(store=kstore.reader, writer=kstore.writer, rules=settings.rules, clock=frozen_clock,
                         weekly_budget={"m-top": Decimal("10")})
    used(gov, 7.0)
    gov.record_rate_limit(info("allowed_warning", "seven_day", utilization=0.5))
    assert gov.weekly_utilization_pct() == 70 and gov.allow().degrade
    gov.record_rate_limit(info("allowed_warning", "seven_day", utilization=0.85))
    assert gov.weekly_utilization_pct() == pytest.approx(85) and not gov.allow().allowed


@pytest.mark.parametrize("util,allowed", [(1.05, False), (0.85, False), (0.81, False), (0.80, True), (0.5, True)])
def test_weekly_use_above_80_percent_skips_the_run(gov, util, allowed):
    gov.record_rate_limit(info("allowed_warning", "seven_day", utilization=util))
    d = gov.allow()
    assert d.allowed is allowed and d.weekly_utilization_pct == pytest.approx(util * 100)
    if not allowed:
        assert "80%" in d.reason


def test_per_model_weekly_windows_count_too_and_a_past_week_is_ignored(gov, frozen_clock):
    gov.record_rate_limit(info("allowed_warning", "seven_day_opus", utilization=0.9))
    assert not gov.allow().allowed
    frozen_clock.set("2026-10-30T06:00:00Z")       # that window has reset: its number says nothing now
    assert gov.allow().allowed and gov.weekly_utilization_pct() is None


def test_a_weekly_number_without_a_reset_time_lasts_a_week(gov, frozen_clock):
    gov.record_rate_limit(info("allowed_warning", "seven_day", resets=None, utilization=0.85))
    frozen_clock.advance(days=6, hours=23)
    assert not gov.allow().allowed
    frozen_clock.advance(hours=1)
    assert gov.allow().allowed and gov.weekly_utilization_pct() is None


def test_a_usage_limit_skips_the_run_never_waits(gov, frozen_clock):
    gov.record_rate_limit(info("rejected", "five_hour", resets="2026-10-27T14:10:00Z"))   # 19:10 PKT
    d = gov.allow()
    assert not d.allowed and d.reason == ("The Claude usage limit is reached until 27 Oct 2026, 19:10 PKT, so this "
                                          "run is skipped.")
    frozen_clock.set("2026-10-27T14:10:01Z")
    assert gov.allow().allowed                        # a later run starts once the limit has reset


@pytest.mark.parametrize("event", [info("allowed", "overage", resets="2026-10-27T15:00:00Z"),
                                   info("rejected", "five_hour", resets="2026-10-27T15:00:00Z",
                                        overage_status="allowed")])
def test_paid_extra_usage_counts_as_refused(gov, kstore, event):
    gov.record_rate_limit(event)
    assert kstore.reader.state("budget", "limit")["reason"].startswith("extra (paid) usage") and not gov.allow().allowed


def result(ec=None, **kw):
    return SessionResult(session_id="s", ok=ec is None, error_class=ec, **kw)


def test_record_result_verdicts(gov, frozen_clock):
    assert gov.record_result(result()) == "ok"
    assert gov.record_result(result("guardrail")) == "ok"          # no retry: the run is 'no decision (agent)'
    for ec in ("crash", "timeout", "max_turns", "overloaded"):
        assert gov.record_result(result(ec)) == "retry"
    assert gov.record_result(result("rate_limit", resets_at="2026-10-27T14:30:00Z")) == "ok"   # no retry, no wait
    assert "until 27 Oct 2026, 19:30 PKT" in gov.allow().reason


def test_a_rate_limit_without_reset_time_holds_for_the_rest_of_the_day_only(gov, frozen_clock):
    assert gov.record_result(result("rate_limit")) == "ok"
    assert "rest of today" in gov.allow().reason
    frozen_clock.advance(days=1)
    assert gov.allow().allowed


@pytest.mark.parametrize("ec", ["auth", "billing", "model_not_found", "unknown", "startup_check", "weird"])
def test_terminal_errors_stop_all_runs_until_cleared(gov, kstore, frozen_clock, ec):
    assert gov.record_result(result(ec)) == "stop_all"
    stop = gov.stop_all_in_force()
    assert stop and stop["error_class"] == (ec if ec != "weird" else "unknown")
    frozen_clock.advance(days=3)
    d = gov.allow()
    assert not d.allowed and "stopped since 27 Oct 2026" in d.reason and "clear the stop" in d.reason
    gov.clear_stop_all("token renewed")
    assert gov.stop_all_in_force() is None and gov.allow().allowed
    assert kstore.reader.state("budget", "stop_all")["note"] == "token renewed"


def test_the_owners_pause_reads_as_his_not_as_a_fault(gov, kstore):
    kstore.writer.append_state("budget", "stop_all", {"active": True, "error_class": "owner",
                                                      "since": "2026-10-27T10:00:00Z", "reason": "Paused by you."})
    assert gov.allow().reason == "Runs are paused (you paused them on 27 Oct 2026, 15:00 PKT)."
