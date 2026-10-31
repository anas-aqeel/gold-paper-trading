"""The budget governor: 2 sessions a day, the weekly-use skip (Q9, 80%), usage limits (wait for the reset before 21:00
PKT, else skip the day), paid extra usage counted as refused, and stop-all on login, billing or unknown errors, all
stored as state rows so it survives restarts (PHASE1 Session runner and budget governor)."""

from __future__ import annotations

import pytest

from goldpaper.agent.budget import BudgetGovernor
from goldpaper.timeutil import parse_utc
from goldpaper.types import SessionResult

from kfixtures import RUN_AT


@pytest.fixture
def frozen_clock(kstore):
    return kstore.at(RUN_AT).clock


@pytest.fixture
def mem_store(kstore):
    return kstore.reader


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
    d = gov.allow("daily")
    assert d.allowed and d.sessions_today == 0 and d.weekly_utilization_pct is None and d.wait_until is None


def test_two_sessions_a_day_then_refused_and_a_new_day_resets(gov, frozen_clock):
    gov.record_start("run_A")
    assert gov.allow("retry").allowed
    gov.record_start("run_B")
    d = gov.allow("retry")
    assert not d.allowed and d.sessions_today == 2 and "limit is 2" in d.reason
    frozen_clock.advance(days=1)
    assert gov.allow("daily").allowed and gov.sessions_today() == 0


def test_survives_a_restart(gov, kstore, mem_store, frozen_clock, settings):
    gov.record_start("run_A")
    gov.record_start("run_B")
    again = BudgetGovernor(store=mem_store, writer=kstore.writer, rules=settings.rules, clock=frozen_clock)
    assert not again.allow().allowed
    assert mem_store.state("budget", "sessions")["run_ids"] == ["run_A", "run_B"]


@pytest.mark.parametrize("util,allowed", [(0.85, False), (0.81, False), (0.80, True), (0.5, True)])
def test_weekly_use_above_80_percent_skips_the_run(gov, util, allowed):
    gov.record_rate_limit(info("allowed_warning", "seven_day", utilization=util))
    d = gov.allow()
    assert d.allowed is allowed and d.weekly_utilization_pct == pytest.approx(util * 100)
    if not allowed:
        assert "80%" in d.reason and d.wait_until is None


def test_per_model_weekly_windows_count_too_and_a_past_week_is_ignored(gov, frozen_clock):
    gov.record_rate_limit(info("allowed_warning", "seven_day_opus", utilization=0.9))
    assert not gov.allow().allowed
    frozen_clock.set("2026-10-30T06:00:00Z")       # that window has reset: its number says nothing now
    assert gov.allow().allowed and gov.weekly_utilization_pct() is None


def test_usage_limit_before_2100_waits_for_the_reset(gov):
    gov.record_rate_limit(info("rejected", "five_hour", resets="2026-10-27T14:10:00Z"))   # 19:10 PKT
    d = gov.allow()
    assert not d.allowed and d.wait_until == "2026-10-27T14:10:00Z" and "19:10 PKT" in d.reason


def test_usage_limit_after_2100_skips_the_day(gov, frozen_clock):
    gov.record_rate_limit(info("rejected", "five_hour", resets="2026-10-27T16:30:00Z"))   # 21:30 PKT
    d = gov.allow()
    assert not d.allowed and d.wait_until is None and "skipped" in d.reason
    frozen_clock.set("2026-10-28T13:00:00Z")
    assert gov.allow().allowed                        # next day the limit has reset


@pytest.mark.parametrize("event", [info("allowed", "overage", resets="2026-10-27T15:00:00Z"),
                                   info("rejected", "five_hour", resets="2026-10-27T15:00:00Z",
                                        overage_status="allowed")])
def test_paid_extra_usage_counts_as_refused(gov, mem_store, event):
    gov.record_rate_limit(event)
    assert mem_store.state("budget", "limit")["reason"].startswith("extra (paid) usage") and not gov.allow().allowed


def test_rate_limit_info_as_a_raw_dict(gov):
    gov.record_rate_limit({"status": "allowed_warning", "raw": {"rateLimitType": "seven_day", "resetsAt":
                                                                 unix("2026-10-30T00:00:00Z")}, "utilization": 0.95})
    assert not gov.allow().allowed and gov.weekly_utilization_pct() == pytest.approx(95.0)


def result(ec=None, **kw):
    return SessionResult(session_id="s", ok=ec is None, error_class=ec, **kw)


def test_record_result_verdicts(gov, frozen_clock, mem_store):
    assert gov.record_result(result()) == "ok"
    assert gov.record_result(result("guardrail")) == "ok"          # no retry: the day is 'no decision (agent)'
    for ec in ("crash", "timeout", "max_turns"):
        assert gov.record_result(result(ec)) == "retry"
    assert gov.record_result(result("overloaded")) == "wait_reset"
    assert gov.record_result(result("rate_limit", resets_at="2026-10-27T14:30:00Z")) == "wait_reset"
    assert gov.allow().wait_until == "2026-10-27T14:30:00Z"
    frozen_clock.set("2026-10-27T16:05:00Z")                         # 21:05 PKT: too late to retry today
    assert gov.record_result(result("crash")) == "ok"


def test_a_rate_limit_without_reset_time_holds_for_the_rest_of_the_day_only(gov, frozen_clock):
    assert gov.record_result(result("rate_limit")) == "wait_reset"
    assert not gov.allow().allowed and gov.allow().wait_until is None
    frozen_clock.advance(days=1)
    assert gov.allow().allowed


@pytest.mark.parametrize("ec", ["auth", "billing", "model_not_found", "unknown", "startup_check", "weird"])
def test_terminal_errors_stop_all_runs_until_cleared(gov, mem_store, frozen_clock, ec):
    assert gov.record_result(result(ec)) == "stop_all"
    stop = gov.stop_all_in_force()
    assert stop and stop["error_class"] == (ec if ec != "weird" else "unknown")
    frozen_clock.advance(days=3)
    d = gov.allow()
    assert not d.allowed and "stopped since 27 Oct 2026" in d.reason and "clear the stop" in d.reason
    gov.clear_stop_all("token renewed")
    assert gov.stop_all_in_force() is None and gov.allow().allowed
    assert mem_store.state("budget", "stop_all")["note"] == "token renewed"


def test_auth_message_says_how_to_fix_it(gov):
    gov.record_result(result("auth"))
    assert "claude setup-token" in gov.stop_all_in_force()["reason"]
