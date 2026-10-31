"""The budget governor: keep Claude usage inside your Max plan. Owner: builder 'agent'.

PHASE1 Session runner and budget governor: at most 2 sessions a day (the run plus one retry); Claude Code reports only
total weekly use (yours plus the system's), so a run is skipped when that is above the Q9 limit (80%); usage limit →
wait for the reset if before 21:00, else skip the day; login, billing or unknown error → stop all runs and alert you.
ARCHITECTURE X2: allow(session_kind) → yes/no. Usage seen (RateLimitEvent utilization and resets_at, per window) and
sessions started are stored as state rows (kind 'budget'), so the governor survives restarts. Pay-as-you-go extra
usage stays off: an 'overage' window allowed is treated as refused.

What usage data the SDK actually gives (claude-agent-sdk 0.2.176, read in the installed package):
- RateLimitEvent.rate_limit_info (RateLimitInfo): status ('allowed' | 'allowed_warning' | 'rejected'), resets_at (Unix
  seconds), rate_limit_type ('five_hour' | 'seven_day' | 'seven_day_opus' | 'seven_day_sonnet' | 'overage'),
  utilization (fraction 0–1, may be None), overage_status, overage_resets_at, overage_disabled_reason, raw. The CLI
  sends one only when the rate-limit state CHANGES (for example allowed → allowed_warning), so utilization is sparse:
  there is no call that asks for the current weekly use. The governor therefore works from the latest event it has
  stored per window, and treats a window whose reset time has passed as unknown (not as a reason to skip).
- ResultMessage: usage (input/output/cache token counts), model_usage (per model: tokens, costUSD, context window),
  total_cost_usd (a client-side estimate, not billing; meaningless on a subscription), num_turns, duration_ms,
  api_error_status (429, 529, ...), errors, subtype ('success', 'error_max_turns', ...), terminal_reason.
- AssistantMessage.error: 'authentication_failed' | 'billing_error' | 'rate_limit' | 'invalid_request' |
  'server_error' | 'unknown'.
These are recorded per session (run events 'session_end' and 'message'); only the rate-limit windows drive decisions.

State rows (StoreWriter.append_state, latest row wins):
  ('budget', 'sessions')  {date (Karachi), count, run_ids}
  ('budget', 'usage')     {windows: {type: {status, utilization, resets_at, seen_at, overage_status}}, updated_at}
  ('budget', 'limit')     {until, reason, set_at}      a usage limit in force (rejected window, or extra usage in use)
  ('budget', 'stop_all')  {active, error_class, reason, since, cleared_at?, note?}
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Mapping

from goldpaper.config import Rules
from goldpaper.timeutil import Clock, fmt_pkt, karachi_date, parse_utc, pkt_at, to_utc_str
from goldpaper.types import BudgetDecision, SessionResult

KIND = "budget"
RETRY_CLASSES = ("crash", "timeout", "max_turns")
WAIT_CLASSES = ("rate_limit", "overloaded")
STOP_CLASSES = ("auth", "billing", "model_not_found", "unknown", "startup_check")
STOP_REASONS = {
    "auth": "Claude login failed: the login token may have expired or been revoked. Create a new one with "
            "`claude setup-token` on your own device and store it on the VPS.",
    "billing": "Claude reported a billing or plan problem with your account.",
    "model_not_found": "The configured model was not found. Check [agent] model in the admin config on the VPS.",
    "unknown": "Claude stopped with an error the runner does not recognise.",
    "startup_check": "The session's startup check found a mismatch (version, model, tools or permission rules).",
}


def _field(info: Any, name: str) -> Any:
    if isinstance(info, Mapping):
        raw = info.get("raw") if isinstance(info.get("raw"), Mapping) else {}
        camel = {"resets_at": "resetsAt", "rate_limit_type": "rateLimitType", "overage_status": "overageStatus"}
        return info.get(name, raw.get(camel.get(name, name)))
    return getattr(info, name, None)


def _utc_from_unix(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, str) and value.endswith("Z"):
        return value
    return to_utc_str(datetime.fromtimestamp(int(value), tz=timezone.utc))


class BudgetGovernor:
    def __init__(self, *, store: Any, writer: Any, rules: Rules, clock: Clock):
        """store: goldpaper.data.db.SqliteStoreReader; writer: goldpaper.data.writer.StoreWriter."""
        self.store = store
        self.writer = writer
        self.rules = rules
        self.clock = clock

    # ------------------------------------------------------------------ reading the stored state

    def _state(self, key: str) -> dict:
        return dict(self.store.state(KIND, key) or {})

    def _now(self) -> datetime:
        return self.clock.now()

    def _deadline(self) -> datetime:
        return pkt_at(karachi_date(self._now()), self.rules.rerun_until_pkt)

    def sessions_today(self) -> int:
        s = self._state("sessions")
        return int(s.get("count", 0)) if s.get("date") == karachi_date(self._now()).isoformat() else 0

    def stop_all_in_force(self) -> dict | None:
        """The stored stop-all (a login, billing, unknown or startup-check error) until you clear it, else None."""
        s = self._state("stop_all")
        return s if s.get("active") else None

    def weekly_utilization_pct(self) -> float | None:
        """The highest weekly-window use seen (seven_day and the per-model seven_day_* windows), in percent; None when
        no weekly window is known for the current week (no event yet, or its reset time has passed)."""
        now = self._now()
        best = None
        for wtype, w in (self._state("usage").get("windows") or {}).items():
            if not str(wtype).startswith("seven_day") or w.get("utilization") is None:
                continue
            if w.get("resets_at") and parse_utc(w["resets_at"]) <= now:
                continue  # that week is over; its number says nothing about this one
            u = float(w["utilization"])
            pct = u * 100 if u <= 1.0 else u
            best = pct if best is None else max(best, pct)
        return best

    def usage_limit_until(self) -> str | None:
        """The latest reset time of a usage limit still in force (a rejected window, or extra usage in use), or
        'unknown' when one is in force without a reset time; None when none is in force."""
        now = self._now()
        until: list[str] = []
        unknown = False
        lim = self._state("limit")
        if lim.get("active"):
            if lim.get("until") and parse_utc(lim["until"]) > now:
                until.append(lim["until"])
            elif not lim.get("until") and lim.get("set_at") and \
                    karachi_date(lim["set_at"]) == karachi_date(now):
                unknown = True  # no reset time given: it holds for the rest of that Karachi day only
        for w in (self._state("usage").get("windows") or {}).values():
            if w.get("status") == "rejected" and w.get("resets_at") and parse_utc(w["resets_at"]) > now:
                until.append(w["resets_at"])
        if until:
            return max(until)
        return "unknown" if unknown else None

    # ------------------------------------------------------------------ the decision

    def allow(self, kind: Literal["daily", "retry"] = "daily") -> BudgetDecision:
        """Refused when: a stop-all is in force (terminal error not yet cleared by you); sessions today (Karachi date)
        ≥ rules.sessions_per_day; the last seen seven-day utilization > rules.weekly_usage_skip_pct; a usage limit is in
        force (wait_until = its reset, or skip when the reset is after 21:00 PKT)."""
        n = self.sessions_today()
        pct = self.weekly_utilization_pct()
        stop = self.stop_all_in_force()
        if stop:
            return BudgetDecision(allowed=False, sessions_today=n, weekly_utilization_pct=pct,
                                  reason=f"Claude runs are stopped since {fmt_pkt(stop['since'])}: {stop['reason']} "
                                         "Fix it, then clear the stop.")
        if n >= self.rules.sessions_per_day:
            return BudgetDecision(allowed=False, sessions_today=n, weekly_utilization_pct=pct,
                                  reason=f"{n} Claude sessions have already run today; the limit is "
                                         f"{self.rules.sessions_per_day} (the run plus one retry).")
        until = self.usage_limit_until()
        if until == "unknown":
            return BudgetDecision(allowed=False, sessions_today=n, weekly_utilization_pct=pct,
                                  reason="A Claude usage limit is in force with no reset time, so today is skipped.")
        if until:
            reset = parse_utc(until)
            if reset < self._deadline():
                return BudgetDecision(allowed=False, sessions_today=n, weekly_utilization_pct=pct, wait_until=until,
                                      reason=f"The Claude usage limit is reached; it resets at "
                                             f"{fmt_pkt(reset, with_date=False)}, so the run waits for it.")
            return BudgetDecision(allowed=False, sessions_today=n, weekly_utilization_pct=pct,
                                  reason=f"The Claude usage limit is reached until {fmt_pkt(reset)}, after "
                                         f"{self.rules.rerun_until_pkt} PKT, so today is skipped.")
        if pct is not None and pct > self.rules.weekly_usage_skip_pct:
            return BudgetDecision(allowed=False, sessions_today=n, weekly_utilization_pct=pct,
                                  reason=f"Weekly Max use is at {pct:.0f}%, above the {self.rules.weekly_usage_skip_pct}% "
                                         "limit, so the run is skipped to keep your own Claude use from running short.")
        return BudgetDecision(allowed=True, sessions_today=n, weekly_utilization_pct=pct,
                              reason=f"Allowed: {n} of {self.rules.sessions_per_day} sessions used today.")

    # ------------------------------------------------------------------ recording

    def record_start(self, run_id: str) -> None:
        today = karachi_date(self._now()).isoformat()
        s = self._state("sessions")
        runs = list(s.get("run_ids", [])) if s.get("date") == today else []
        self.writer.append_state(KIND, "sessions", {"date": today, "count": len(runs) + 1, "run_ids": runs + [run_id]})

    def record_rate_limit(self, info: Any) -> None:
        """Store a claude_agent_sdk RateLimitInfo (status, resets_at, rate_limit_type, utilization)."""
        now = to_utc_str(self._now())
        status = _field(info, "status")
        wtype = str(_field(info, "rate_limit_type") or "unknown")
        resets_at = _utc_from_unix(_field(info, "resets_at"))
        overage_status = _field(info, "overage_status")
        usage = self._state("usage")
        windows = dict(usage.get("windows") or {})
        windows[wtype] = {"status": status, "utilization": _field(info, "utilization"), "resets_at": resets_at,
                          "seen_at": now, "overage_status": overage_status}
        self.writer.append_state(KIND, "usage", {"windows": windows, "updated_at": now})
        extra_usage = (wtype == "overage" and status in ("allowed", "allowed_warning")) or \
            (status == "rejected" and overage_status in ("allowed", "allowed_warning"))
        if status == "rejected" or extra_usage:
            # Pay-as-you-go extra usage stays off: extra usage in use counts as a limit reached.
            until = resets_at or _utc_from_unix(_field(info, "overage_resets_at"))
            reason = "extra (paid) usage would be used" if extra_usage else f"the {wtype} limit is reached"
            self.writer.append_state(KIND, "limit", {"active": True, "until": until, "reason": reason, "set_at": now})

    def record_result(self, result: SessionResult) -> Literal["ok", "retry", "wait_reset", "stop_all"]:
        """Classify a finished session: ok; crash/timeout/max_turns → retry (if before 21:00); rate_limit/overloaded →
        wait_reset; auth, billing, model_not_found or unknown → stop_all (stored; alert).

        Also: a guardrail stop is 'ok' for the budget (no retry: the run is 'no decision (agent)'); a startup-check
        mismatch is 'stop_all' (it needs you). A crash after 21:00 PKT is 'ok': the day ends."""
        ec = result.error_class
        now = to_utc_str(self._now())
        if result.ok or ec is None or ec == "guardrail":
            return "ok"
        if ec in RETRY_CLASSES:
            return "retry" if self._now() < self._deadline() else "ok"
        if ec in WAIT_CLASSES:
            if ec == "rate_limit":
                self.writer.append_state(KIND, "limit", {"active": True, "until": result.resets_at,
                                                         "reason": "a Claude usage limit was reached", "set_at": now})
            return "wait_reset"
        cls = ec if ec in STOP_CLASSES else "unknown"
        self.writer.append_state(KIND, "stop_all", {"active": True, "error_class": cls, "reason": STOP_REASONS[cls],
                                                    "since": now, "session_id": result.session_id})
        return "stop_all"

    def clear_stop_all(self, note: str = "cleared by the admin") -> None:
        """You clear a stop after fixing its cause (the ops CLI calls this). Additive to the agreed interface."""
        self.writer.append_state(KIND, "stop_all", {"active": False, "cleared_at": to_utc_str(self._now()),
                                                    "note": note[:200]})
