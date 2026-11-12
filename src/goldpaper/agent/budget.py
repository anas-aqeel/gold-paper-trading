"""The budget governor keeps Claude usage inside your Max plan: at most 3 runs a day (retries not counted). Weekly use
is our own count, each session's use per role and model over the last 7 days against the admin config's weekly budget
per model, or the plan's own weekly reading when that is higher: from 60% a run gets one critique, above 80% runs are
skipped (Q9). A usage limit skips the run, never waits; a login, billing or unknown error stops all runs until you
clear it."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal, Mapping

from goldpaper.config import Rules
from goldpaper.data.db import SqliteStoreReader
from goldpaper.data.writer import StoreWriter
from goldpaper.timeutil import Clock, fmt_pkt, karachi_date, parse_utc, to_utc_str
from goldpaper.types import BudgetDecision, SessionResult

KIND = "budget"
RETRY_CLASSES = ("crash", "timeout", "max_turns", "overloaded")
CUT_OFF = ("crash", "timeout", "guardrail", "rate_limit")   # a session that may end before its ResultMessage
STOP_REASONS = {
    "auth": "Claude login failed: the login token may have expired or been revoked. Create a new one with "
            "`claude setup-token` on your own device and store it on the VPS.",
    "billing": "Claude reported a billing or plan problem with your account.",
    "model_not_found": "The configured model was not found. Check [agent] model in the admin config on the VPS.",
    "unknown": "Claude stopped with an error the runner does not recognise.",
    "startup_check": "The session's startup check found a mismatch (version, model, effort, tools or permissions).",
}


def _utc_from_unix(value: Any) -> str | None:
    if value in (None, ""):
        return None
    return to_utc_str(datetime.fromtimestamp(int(value), tz=timezone.utc))


class BudgetGovernor:
    def __init__(self, *, store: SqliteStoreReader, writer: StoreWriter, rules: Rules, clock: Clock,
                 weekly_budget: Mapping[str, Decimal] | None = None):
        self.store, self.writer, self.rules, self.clock = store, writer, rules, clock
        self.weekly_budget = dict(weekly_budget or {})

    def _state(self, key: str) -> dict:
        return dict(self.store.state(KIND, key) or {})

    def runs_today(self) -> int:
        s = self._state("runs")
        return len(s.get("run_ids", [])) if s.get("date") == karachi_date(self.clock.now()).isoformat() else 0

    def _week(self) -> list[dict]:
        """Each session's use in the last 7 days: {at, run_id, session, model, usd}."""
        since = self.clock.now() - timedelta(days=7)
        return [u for u in self._state("use").get("sessions", []) if parse_utc(u["at"]) > since]

    def week_use(self) -> dict[str, Decimal]:
        """Our own count per model over the last 7 days: Claude Code's API-price estimate in US dollars."""
        out: dict[str, Decimal] = {}
        for u in self._week():
            out[u["model"]] = out.get(u["model"], Decimal(0)) + Decimal(u["usd"])
        return out

    def stop_all_in_force(self) -> dict | None:
        s = self._state("stop_all")
        return s if s.get("active") else None

    def weekly_utilization_pct(self) -> float | None:
        """The higher of our own count (the model nearest its weekly budget) and the plan's weekly reading."""
        own = [float(v / self.weekly_budget[m] * 100) for m, v in self.week_use().items()
               if self.weekly_budget.get(m)]
        return max([*own, *filter(None, [self.plan_weekly_pct()])], default=None)

    def own_weekly_pct(self) -> float | None:
        """Our own count against [budget.weekly] (Gate G): the budgeted model nearest its budget, in percent; None
        without a budget line."""
        use = self.week_use()
        return max((float(use.get(m, 0) / b * 100) for m, b in self.weekly_budget.items() if b), default=None)

    def plan_weekly_pct(self) -> float | None:
        """The highest weekly-window use the plan reported this week, in percent, else None."""
        now, pcts = self.clock.now(), []
        for wtype, w in (self._state("usage").get("windows") or {}).items():
            if not str(wtype).startswith("seven_day") or w.get("utilization") is None:
                continue
            end = parse_utc(w["resets_at"]) if w.get("resets_at") else parse_utc(w["seen_at"]) + timedelta(days=7)
            if end <= now:
                continue  # that week is over (no reset given: a week after it was seen); its number says nothing now
            pcts.append(float(w["utilization"]) * 100)
        return max(pcts, default=None)

    def usage_limit_until(self) -> str | None:
        """The latest reset of a usage limit in force ('unknown' without one), else None."""
        now, lim = self.clock.now(), self._state("limit")
        until = [w["resets_at"] for w in (self._state("usage").get("windows") or {}).values()
                 if w.get("status") == "rejected" and w.get("resets_at") and parse_utc(w["resets_at"]) > now]
        if lim.get("active") and lim.get("until") and parse_utc(lim["until"]) > now:
            until.append(lim["until"])
        # no reset time given: it holds for the rest of that Karachi day only
        unknown = lim.get("active") and not lim.get("until") and lim.get("set_at") \
            and karachi_date(lim["set_at"]) == karachi_date(now)
        if until:
            return max(until)
        return "unknown" if unknown else None

    def allow(self) -> BudgetDecision:
        """Refused for a stop-all, the daily run cap, weekly use over the limit or a usage limit; degraded (one
        critique) from the degrade level."""
        n, pct, stop, r = self.runs_today(), self.weekly_utilization_pct(), self.stop_all_in_force(), self.rules

        def no(reason: str) -> BudgetDecision:
            return BudgetDecision(allowed=False, runs_today=n, weekly_utilization_pct=pct, reason=reason)
        if stop:
            return no(f"Claude runs are stopped since {fmt_pkt(stop['since'])}: {stop['reason']} Fix it, then clear "
                      "the stop.")
        if n >= r.runs_per_day:
            return no(f"{n} runs have already started today; the limit is {r.runs_per_day} (retries not counted).")
        until = self.usage_limit_until()
        if until == "unknown":
            return no("A Claude usage limit is in force with no reset time, so runs are skipped for the rest of today.")
        if until:
            return no(f"The Claude usage limit is reached until {fmt_pkt(until)}, so this run is skipped.")
        if pct is not None and pct > r.weekly_usage_skip_pct:
            return no(f"Weekly Max use is at {pct:.0f}%, above the {r.weekly_usage_skip_pct}% limit, so the "
                      "run is skipped to keep your own Claude use from running short.")
        degrade = pct is not None and pct >= r.weekly_usage_degrade_pct
        return BudgetDecision(allowed=True, runs_today=n, weekly_utilization_pct=pct, degrade=degrade,
                              reason=f"Allowed: {n} of {r.runs_per_day} runs started today" + (
                                  f"; weekly use is at {pct:.0f}%, so this run gets one critique." if degrade else "."))

    def record_start(self, run_id: str, attempt: int) -> None:
        """A run's first session starts; a retry is not counted."""
        today, s = karachi_date(self.clock.now()).isoformat(), self._state("runs")
        if attempt == 1:
            runs = list(s.get("run_ids", [])) if s.get("date") == today else []
            self.writer.append_state(KIND, "runs", {"date": today, "run_ids": runs + [run_id]})

    def record_use(self, result: SessionResult, *, run_id: str, session: str, model: str) -> None:
        """Our own count: the session's use per model, from the result's model_usage; a session cut off before its
        result counts as the costliest session of its model this week (an estimate)."""
        now, week = to_utc_str(self.clock.now()), self._week()
        new = [{"at": now, "run_id": run_id, "session": session, "model": str(m),
                "usd": str(Decimal(str(u.get("costUSD") or 0)))} for m, u in (result.model_usage or {}).items()]
        if not new and result.error_class in CUT_OFF and (seen := [Decimal(u["usd"]) for u in week
                                                                   if u["model"] == model]):
            new = [{"at": now, "run_id": run_id, "session": session, "model": model, "usd": str(max(seen)),
                    "estimate": True}]
        if new:
            self.writer.append_state(KIND, "use", {"sessions": week + new, "updated_at": now})

    def record_rate_limit(self, info: Any) -> None:
        now, status, overage_status = to_utc_str(self.clock.now()), info.status, info.overage_status
        wtype, resets_at = str(info.rate_limit_type or "unknown"), _utc_from_unix(info.resets_at)
        windows = dict(self._state("usage").get("windows") or {})
        windows[wtype] = {"status": status, "utilization": info.utilization, "resets_at": resets_at, "seen_at": now,
                          "overage_status": overage_status}
        self.writer.append_state(KIND, "usage", {"windows": windows, "updated_at": now})
        extra_usage = (wtype == "overage" and status in ("allowed", "allowed_warning")) or \
            (status == "rejected" and overage_status in ("allowed", "allowed_warning"))
        if status == "rejected" or extra_usage:
            # Pay-as-you-go extra usage stays off: extra usage in use counts as a limit reached.
            until = resets_at or _utc_from_unix(info.overage_resets_at)
            reason = "extra (paid) usage would be used" if extra_usage else f"the {wtype} limit is reached"
            self.writer.append_state(KIND, "limit", {"active": True, "until": until, "reason": reason, "set_at": now})

    def record_result(self, result: SessionResult) -> Literal["ok", "retry", "stop_all"]:
        """ok (a usage limit is recorded: no retry); crash, timeout, max_turns or overloaded → retry; anything else →
        stop_all."""
        ec = result.error_class
        now = to_utc_str(self.clock.now())
        if result.ok or ec is None or ec == "guardrail":
            return "ok"
        if ec in RETRY_CLASSES:
            return "retry"
        if ec == "rate_limit":
            self.writer.append_state(KIND, "limit", {"active": True, "until": result.resets_at,
                                                     "reason": "a Claude usage limit was reached", "set_at": now})
            return "ok"
        cls = ec if ec in STOP_REASONS else "unknown"
        self.writer.append_state(KIND, "stop_all", {"active": True, "error_class": cls, "reason": STOP_REASONS[cls],
                                                    "since": now, "session_id": result.session_id})
        return "stop_all"

    def clear_stop_all(self, note: str = "cleared by the admin") -> None:
        self.writer.append_state(KIND, "stop_all", {"active": False, "cleared_at": to_utc_str(self.clock.now()),
                                                    "note": note[:200]})
