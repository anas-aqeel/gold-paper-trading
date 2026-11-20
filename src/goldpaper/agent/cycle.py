"""The cycle runner (plan §3.5, Phase 2 shape): one run per slot (Mon–Sat 12:00 and 18:00 PKT, the 18:00 one at 19:00
on a winter US CPI or jobs day; the unit collects first), and an event run (kind 'event': its trigger from the hourly
check, one critique, its own time cap, its own slot, no retry). Code fixes the cutoff, runs the checks and the
governor, then the sessions, each a fresh one that is never resumed: predictor session 1 (research, reasoning,
draft) → the critic → predictor session 2 (answers, final view,
decision); round 2 (the critic again, then a fresh predictor session) only when the final calls for it. Each session
gets its part of the time budget; round 2 goes first when time runs short, in degrade mode or when its critic writes
nothing (a fresh predictor session then writes the final again): open blocking objections are then struck and open
major ones tag the decision contested. Then the email and the archive. A failed first
attempt is retried once when the unit restarts it 30 min later; nothing waits and nothing is backdated. With
[agent] specialists on, code picks each one's pass before session 1, which asks them as sub-agents (its time and the
cap grow by their minutes), and every predictor session's readers leave their categories to them."""

from __future__ import annotations

import json
import os
import shutil
import time
import traceback
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping

from goldpaper import RELEASE_TAG
from goldpaper.agent.budget import BudgetGovernor
from goldpaper.agent.gateway import Gateway, role_of
from goldpaper.agent.runner import (ORCHESTRATOR_FILE, P_SPECIALISTS, PINNED_CLI_VERSION, ModelBackend, SessionSpec,
                                    agent_env, allowed_tools, archive_session, jsonl, manifest, policy_document,
                                    preflight, run_session, startup_check)
from goldpaper.agent.specialists import Frame, pick_passes
from goldpaper.config import Settings
from goldpaper.contracts import Registries, bytes_hash, content_hash
from goldpaper.data.db import SqliteStoreReader
from goldpaper.data.writer import StoreWriter, prune_article_texts
from goldpaper.decision import events, ledger, scoreboard
from goldpaper.ids import new_id
from goldpaper.knowledge import cases, context
from goldpaper.knowledge import reports as rp
from goldpaper.knowledge.readers import Readers
from goldpaper.knowledge.registries import session_tools, specialist_cards
from goldpaper.output import compose
from goldpaper.records.runlog import RunLog
from goldpaper.records.write_tools import (DIGEST, FINDING, MAX_CRITIQUES, TOOL_REQUEST, WriteTools, cited,
                                           decisions_on, next_stage)
from goldpaper.timeutil import Clock, MarketCalendar, fmt_pkt, karachi_date, parse_utc, slot_at, to_pkt, to_utc_str
from goldpaper.types import (Brief, BudgetDecision, Cutoff, DataGate, NewsItem, Problem, Run, RunState, SessionResult,
                             to_dict)

NO_DECISION = {"no_decision_data": "data", "no_decision_budget": "usage budget", "no_decision_agent": "agent",
               "failed": "failed"}   # run status → the label in its email
AFTER = {"predictor_1": "critic", "critic": "predictor_2"}           # predictor_2 → the critic only for round 2
DONE = {"predictor_1": ("critique",), "critic": ("final",), "predictor_2": (None, "critique")}   # next_stage after it
MISSING = {"predictor_1": "its draft view", "critic": "a critique", "predictor_2": "a decision"}
FIRST_START_MINUTES = events.FIRST_START_MINUTES   # a later first attempt is never a late start


def due(store: SqliteStoreReader, registries: Registries, rules: Any, now: datetime) -> bool:
    """Whether `run daily` starts an attempt now (its collection runs only then): the slot has started (the light
    one maybe moved to 19:00) and it is its first half hour, or its first attempt failed (the retry)."""
    slot = rp.run_start(slot_at(now, rules.run_slots_pkt), registries, rules)
    mine = [r for r in store.runs(since=slot) if r.kind == "daily" and r.scheduled_for == slot]
    if to_utc_str(now) < slot or not mine:
        return slot <= to_utc_str(now) <= to_utc_str(parse_utc(slot) + timedelta(minutes=FIRST_START_MINUTES))
    return mine[-1].status in ("failed", "started") and mine[-1].attempt == 1


def failed_at(exc: BaseException) -> str:
    """Where `exc` was raised: its innermost frame in our package (file:line function), else its innermost frame."""
    tb = traceback.extract_tb(exc.__traceback__)
    f = next((f for f in reversed(tb) if "goldpaper" in Path(f.filename).parts[-3:-1]), tb[-1])
    return f"{'/'.join(Path(f.filename).parts[-2:])}:{f.lineno} {f.name}"


class Cycle:

    def __init__(self, *, settings: Settings, clock: Clock, backend: ModelBackend, environ: Mapping[str, str],
                 store: SqliteStoreReader, writer: StoreWriter, registries: Registries, calendar: MarketCalendar,
                 notifier: Any, governor: BudgetGovernor, sleep: Callable[[float], None] | None = None,
                 euid: int | None = None, kind: str = "daily", trigger: dict | None = None):
        self.settings, self.rules, self.clock, self.backend = settings, settings.rules, clock, backend
        self.environ, self.store, self.writer, self.registries = dict(environ), store, writer, registries
        self.calendar, self.notifier, self.governor = calendar, notifier, governor
        self.sleep, self.euid, self.kind, self.trigger = sleep or time.sleep, euid, kind, trigger
        self.specs: list[SessionSpec] = []       # the attempt's sessions, in order
        self.gateways: list[Gateway] = []
        self.cards: dict[str, dict] = {}         # the specialists' cards ([agent] specialists)
        self.asks = 0                            # follow-up questions allowed in this run
        self.reserve = 0                         # session 1's own minutes, after its specialists' (§3.5)

    def run(self) -> Run:
        """Runs left 'started' are closed first; a slot with a run returns it, unless its attempt 1 failed with no
        decision (then attempt 2 runs); a holiday is skipped; the light run waits for its moved time. An event run
        starts once, its slot from its collection on. A slot the owner skipped, or one while he paused the runs, is
        recorded as skipped, with no email."""
        now = self.clock.now()
        if self.kind == "event":
            self.writer.append_state("event", "check", {**(self.store.state("event", "check") or {}), "pending": None})
            return self._attempt(to_utc_str(now - timedelta(minutes=self.rules.collect_minutes)), 1)
        slot = rp.run_start(slot_at(now, self.rules.run_slots_pkt), self.registries, self.rules)
        if to_utc_str(now) < slot:      # the 18:00 timer on a moved day: the 19:00 one runs it
            return replace(self._new_run(slot, 1, now), status="not_due", reason=(
                f"The light run moves to {fmt_pkt(slot)} for a US release at 18:30 PKT."))
        runs = [r if r.status != "started" else self._recover_stuck(r) for r in self._recent_runs(slot)]
        attempt = 1
        if not (mine := [r for r in runs if r.scheduled_for == slot and r.kind == "daily"]) and \
                now > parse_utc(slot) + timedelta(minutes=FIRST_START_MINUTES):   # the 19:00 timer on a normal day
            return replace(self._new_run(slot, 1, now), status="not_due", reason=(
                f"No run started at {fmt_pkt(slot)}; a late first start is skipped, never backdated."))
        if mine:
            last = mine[-1]
            if last.status != "failed" or last.attempt > 1 or decisions_on(self.store, slot, self.rules.run_slots_pkt):
                return last     # a stored decision is never followed by a session (Q13)
            attempt = 2
        if attempt == 1 and (self.store.state("schedule", "skip") or {}).get("slot") == slot:
            return self._closed_run(slot, "skipped_owner", "Skipped by the owner from the dashboard.")
        if (self.governor.stop_all_in_force() or {}).get("error_class") == "owner":   # no email: he paused them
            return self._closed_run(slot, "skipped_owner", self.governor.allow().reason)
        if not self.calendar.is_session(karachi_date(slot)):
            return self._closed_run(slot, "skipped_holiday", f"{karachi_date(slot):%a %d %b %Y} is not a run day "
                                                             "(Sunday or a listed holiday).")
        return self._attempt(slot, attempt)

    def _config_dir(self, run_id: str) -> Path:
        return Path(self.settings.data_dir) / "agent" / run_id

    def _log_of(self, run_id: str) -> RunLog:
        return RunLog(run_id=run_id, writer=self.writer, clock=self.clock, start_seq=len(self.store.run_events(run_id)))

    def _recover_stuck(self, run: Run) -> Run:
        shutil.rmtree(self._config_dir(run.run_id), ignore_errors=True)
        log = self._log_of(run.run_id)
        if done := [d for d in decisions_on(self.store, run.scheduled_for, self.rules.run_slots_pkt,
                                             run.kind == "event") if d.run.root_run_id == run.root_run_id]:
            self._run_message(log, RunState(cutoff=self._cutoff(run), decision_id=done[-1].record_id), None)
            return self._finish(run, "decided", "The decision was stored; the runner stopped before its wrap-up "
                                                "(process ended), so the message was sent late.")
        text = (f"The runner stopped without finishing the run started at {fmt_pkt(run.started_at or run.as_of)} "
                "(the process ended: out of memory, the service timeout or a restart); nothing was decided.")
        self._alert(log, "agent-crashed", text)
        if run.attempt > 1:   # no retry is left: the slot's email says why
            self._no_decision_message(log, RunState(cutoff=self._cutoff(run)), "failed", text, [])
        return self._finish(run, "failed", text)

    def _recent_runs(self, slot: str) -> list[Run]:
        runs = [r for r in self.store.runs(since=to_utc_str(parse_utc(slot) - timedelta(days=3)))
                if r.kind in ("daily", "event")]
        return sorted(runs, key=lambda r: (r.scheduled_for, r.attempt, r.started_at or r.scheduled_for))

    def _new_run(self, slot: str, attempt: int, now: datetime) -> Run:
        run_id = new_id("run", now)
        return Run(run_id=run_id, root_run_id=run_id, mode=self.settings.mode, kind=self.kind, scheduled_for=slot,
                   as_of=to_utc_str(now), started_at=to_utc_str(now), status="started", attempt=attempt,
                   registry_stamp=self.registries.stamp())

    @staticmethod
    def _cutoff(run: Run) -> Cutoff:
        return Cutoff(run_id=run.run_id, root_run_id=run.root_run_id, mode=run.mode, as_of=str(run.as_of),
                      slot=run.scheduled_for)

    def _closed_run(self, slot: str, status: str, reason: str) -> Run:
        now = self.clock.now()
        run = replace(self._new_run(slot, 1, now), status=status, reason=reason, finished_at=to_utc_str(now))
        self.writer.append_run(run)
        RunLog(run_id=run.run_id, writer=self.writer, clock=self.clock).log(
            "trigger", "runner", data={"slot": slot, "status": status, "reason": reason})
        return run

    def _finish(self, run: Run, status: str, reason: str) -> Run:
        done = replace(run, status=status, reason=reason[:1000], finished_at=to_utc_str(self.clock.now()))
        self.writer.append_run(done)
        return done

    def _attempt(self, slot: str, attempt: int) -> Run:
        run = self._new_run(slot, attempt, self.clock.now())
        self.writer.append_run(run)
        self._settle_cutoff(run.as_of)
        log = RunLog(run_id=run.run_id, writer=self.writer, clock=self.clock)
        log.log("trigger", "runner", data={"slot": slot, "attempt": attempt, "cutoff": run.as_of})
        state, checked = RunState(cutoff=self._cutoff(run), trigger=self.trigger), None
        self.specs, self.gateways = [], []
        try:
            checked = self._prechecks(run, log, state)
            return checked if isinstance(checked, Run) else self._sessions(run, attempt, log, state, *checked)
        except Exception as exc:  # our own code failed around a session: record it, alert, never leave 'started'
            traceback.print_exc()   # the whole traceback goes to the journal
            shutil.rmtree(self._config_dir(run.run_id), ignore_errors=True)
            log.log("error", "runner", data={"where": "prechecks, session setup or wrap-up",
                                             "error": type(exc).__name__, "at": failed_at(exc),
                                             "path": getattr(exc, "filename", None)})
            if state.decision_id:   # stored: the run is decided, never 'failed' (no second decision)
                text = (f"The decision was stored; the wrap-up after it failed inside the system "
                        f"({type(exc).__name__}). The message was still sent.")
                self._alert(log, "agent-internal", text)
                self._run_message(log, state, checked[0] if isinstance(checked, tuple) else None)
                done = self._finish(run, "decided", text)
            else:
                text = f"The run failed inside the system ({type(exc).__name__}); no decision was made."
                self._alert(log, "agent-internal", text)
                done = self._finish(run, "failed", text)
            self._archive_run(done, log)
            return done

    def _prechecks(self, run: Run, log: RunLog, state: RunState) -> Run | tuple[DataGate, BudgetDecision]:
        problems = preflight(self.settings, self.environ, euid=self.euid)
        try:
            self.cards = specialist_cards(self.registries, self.settings.specialists) if self.settings.specialists \
                else {}
        except ValueError as exc:
            problems.append(Problem(code=P_SPECIALISTS, message=f"The specialists are misconfigured: {exc}.",
                                    field="specialists", source="runner", level="error"))
        log.log("precheck", "runner", data={"check": "preflight", "ok": not problems,
                                            "problems": [p.contract() for p in problems]})
        if problems:
            text = "The Claude run did not start: " + " ".join(p.message for p in problems)
            self._alert(log, "agent-preflight", text)
            return self._finish(run, "aborted", text)
        if (self.store.state("chain", "verify") or {}).get("ok") is False:
            log.log("precheck", "runner", data={"check": "chain", "ok": False})
            text = ("The record chain check failed, so new decisions are paused until it is fixed (collectors and "
                    "checks keep running).")
            self._alert(log, "chain-paused", text)
            return self._finish(run, "aborted", text)
        gate = context.data_gate(state, self.store, rules=self.rules, registries=self.registries)
        log.log("precheck", "runner", data={"check": "data", "ok": gate.ok, "reasons": list(gate.reasons),
                                            "news_failed": gate.news_failed})
        if not gate.ok:
            self._no_decision_message(log, state, "no_decision_data", "The data below failed its checks, so no "
                                                                      "session was started.", list(gate.reasons))
            return self._finish(run, "no_decision_data", " ".join(gate.reasons))
        budget = self.governor.allow()
        log.log("precheck", "runner", data={"check": "budget", "ok": budget.allowed, "reason": budget.reason,
                                            "runs_today": budget.runs_today, "degrade": budget.degrade,
                                            "weekly_utilization_pct": budget.weekly_utilization_pct})
        if budget.allowed:
            return gate, budget
        if self.governor.stop_all_in_force():
            self._alert(log, "agent-stopped", budget.reason)
            return self._finish(run, "aborted", budget.reason)
        self._no_decision_message(log, state, "no_decision_budget", budget.reason, [])
        return self._finish(run, "no_decision_budget", budget.reason)

    def _settle_cutoff(self, as_of: str) -> None:
        # stored_at ≤ as_of is whole seconds: wait past the cutoff second so every row stamped by then is visible
        if (precise := getattr(self.clock, "precise_now", None)) is None:
            return
        if (wait := (parse_utc(as_of) + timedelta(seconds=1) - precise()).total_seconds() + 0.05) > 0:
            self.sleep(min(wait, 2.0))

    def _left(self, deadline: datetime) -> int:
        return int((deadline - self.clock.now()).total_seconds() // 60)

    def _sessions(self, run: Run, attempt: int, log: RunLog, state: RunState, gate: DataGate,
                  budget: BudgetDecision) -> Run:
        r, owner = self.rules, events.OWNER in (self.trigger or {}).get("items", ())   # the owner's run: a review
        event = self.kind == "event" and not owner
        review = owner or not event and f"{to_pkt(run.scheduled_for):%H:%M}" == r.run_slots_pkt[0]
        light = bool(self.cards) and not (event or review)   # with specialists, a light run has its own minutes (§3.5)
        if self.cards:
            earlier = [x.root_run_id for x in self._recent_runs(run.scheduled_for)
                       if x.scheduled_for == run.scheduled_for and x.run_id != run.run_id]
            state.picks = pick_passes(self.store, state, self.cards, registries=self.registries, review=review,
                                      degrade=budget.degrade, rules=r, reuse=earlier)
            self.asks = r.asks_per_run if review and not budget.degrade else 0
            log.log("precheck", "runner", data={"check": "specialists", "picks": state.picks, "asks": self.asks})
        extra = r.specialist_minutes[0 if review else 2 if event else 1] * any(
            k["pass"] for k in state.picks.values())
        cap = (r.event_cap_minutes if event else r.light_cap_minutes - r.specialist_minutes[1] + extra if light
               else min(r.cycle_cap_minutes + extra, r.review_cap_minutes))
        deadline = parse_utc(run.as_of) + timedelta(minutes=cap - r.collect_minutes)
        state.critique_cap = 1 if budget.degrade or event else MAX_CRITIQUES
        self.governor.record_start(run.run_id, attempt)
        session = "predictor_1"
        part = dict(zip(("predictor_1", "critic", "predictor_2"), r.event_session_minutes if event else
                        r.light_session_minutes if light else
                        (r.predictor_1_minutes, r.critic_minutes, r.predictor_2_minutes)))
        self.reserve = part["predictor_1"]   # session 1's own minutes: no specialist pass starts later (§3.5)
        part["predictor_1"] += extra
        while session:
            n = len(self.specs) + 1
            if n == 3 and self._left(deadline) < part["predictor_2"] + r.round2_left_minutes:
                state.critique_cap = 1    # no time for round 2: it is cut first
            minutes = max(1, min(r.round2_minutes // 2 if n > 3 else part[session], self._left(deadline)))
            result, verdict = self._session(run, log, state, session, n, minutes)
            want = next_stage(state.writes, state.critique_cap)
            if session == "critic" and n > 2 and want == "critique" and (result.ok or verdict == "retry"):
                state.critique_cap = 1    # the round-2 critic wrote nothing: round 2 is cut, the final rewritten
                want = next_stage(state.writes, 1)
            if want not in DONE[session] or not (result.ok or verdict == "retry"):
                break
            session = AFTER.get(session) or ("critic" if want == "critique" else None)
        run = replace(run, session_id=result.session_id, model=result.model,
                      claude_code_version=result.claude_code_version)
        shutil.rmtree(self._config_dir(run.run_id), ignore_errors=True)
        prune_article_texts(self.settings.packs_dir, clock=self.clock, days=r.article_text_days, pattern="*")
        status, reason = self._outcome(state, session, result, verdict)
        retry = status == "failed" and attempt == 1 and self.kind == "daily"   # the unit retries in 30 min (75)
        reason += " No retry is left for this run." if status == "failed" and not retry else ""
        if status == "decided":
            self._run_message(log, state, gate)
        elif status == "aborted" or result.error_class == "guardrail":
            self._alert(log, f"agent-{result.error_class or status}", reason)
        if status not in ("decided", "aborted") and not retry:
            self._no_decision_message(log, state, status, reason, [])
            if status == "failed":
                self._alert(log, "agent-failed", reason)
        done = self._finish(run, status, reason)
        self._archive_run(done, log)
        return done

    def _brief(self, state: RunState, session: str, minutes: int) -> Brief:
        s, kw = self.settings, {"rules": self.rules, "minutes": minutes}
        goal = (Path(s.agent_home) / "predictor" / "GOAL.md").read_text(encoding="utf-8")
        if session == "critic":
            return context.critic_brief(state, self.store, registries=self.registries, **kw)
        if session == "predictor_2":
            return context.answer_brief(state, self.store, goal_text=goal, **kw)
        return context.build_brief(state, self.store, registries=self.registries, goal_text=goal, asks=self.asks, **kw)

    def _session(self, run: Run, log: RunLog, state: RunState, session: str, n: int,
                 minutes: int) -> tuple[SessionResult, str]:
        """One fresh session: its brief, spec and gateway; run, archived, its config folder wiped, its use counted."""
        s, role = self.settings, role_of(session)
        state.role, state.rejected_writes, state.blocked_tools = role, {}, 0   # resends and the guardrail: per session
        brief = self._brief(state, session, minutes)
        context.store_pack(brief, s)
        log.log("context", "runner", data={"session": session, "pack_hash": brief.pack_hash,
                                           "token_estimate": brief.token_estimate},
                payload_ref=f"packs/{brief.pack_hash.split(':')[-1]}")
        config_dir = self._config_dir(run.run_id) / f"{n}-{session}"
        (config_dir / "tmp").mkdir(parents=True, exist_ok=False)
        os.chmod(config_dir, 0o700)
        prov = {"session_id": None, "model": str(s.model_for(role)), "claude_code_version": PINNED_CLI_VERSION,
                "policy_hash": None, "release_tag": RELEASE_TAG}
        common = {"state": state, "store": self.store, "writer": self.writer, "registries": self.registries,
                  "clock": self.clock, "rules": self.rules}
        readers = Readers(**common, article_text=rp.article_text_loader(Path(s.articles_dir)))
        tools = WriteTools(**common, settings=s, provenance=prov, runlog=log)
        frame, on = None, role == "predictor" and bool(state.picks)
        if on:   # every predictor session leaves the specialists' categories to them, and answers them in the view
            readers.scope = context.orchestrator_scope(state, self.registries)
        if session == "predictor_1" and state.picks:
            book = ledger.book_of(ledger.decisions(self.store, state.cutoff), self.rules)
            frame = Frame(settings=s, cards=self.cards, state=state, readers=readers, write_tools=tools, runlog=log,
                          clock=self.clock, rules=self.rules, asks=self.asks,
                          held=(book.tolas, book.average_cost(), book.cash),
                          deadline=self.clock.now() + timedelta(minutes=minutes),
                          reserve=timedelta(minutes=self.reserve))
        spec = SessionSpec(run_id=run.run_id, session=session, prompt=brief.text, agent_home=Path(s.agent_home) / role,
                           model=str(s.model_for(role)), allowed_tools=allowed_tools(
                               session, frame.served if frame else (), bool(frame and frame.agents)),
                           effort=s.effort_for(role), max_turns=self.rules.max_turns, timeout_seconds=minutes * 60,
                           config_dir=config_dir, env=agent_env(self.environ, config_dir=config_dir),
                           blocked_tool_limit=self.rules.blocked_tool_limit, agents=frame.agents if frame else {},
                           frame=frame, system_prompt=("CLAUDE.md", ORCHESTRATOR_FILE) if on else ("CLAUDE.md",))
        prov["policy_hash"] = content_hash(policy_document(spec))
        gateway = Gateway(session=session, state=state, runlog=log, readers=readers, write_tools=tools,
                          tool_specs=session_tools(self.registries, session, frame and frame.served, voices=on),
                          clock=self.clock, rules=self.rules, frame=frame)

        def on_init(init: Mapping[str, Any]) -> list[Problem]:
            problems = startup_check(init, spec)
            log.log("session_start", "runner", data={
                "session": session, "n": n, "session_id": init.get("session_id"),
                "claude_code_version": init.get("claude_code_version"),
                "tools": sorted(map(str, init.get("tools") or ())), "permission_mode": init.get("permissionMode"),
                "api_key_source": init.get("apiKeySource"), "startup_ok": not problems,
                "extra_skills": sorted(map(str, init.get("skills") or ())),
                "problems": [p.contract() for p in problems]})
            if not problems:   # provenance is read at write time: fill in what the runtime reports
                prov.update(session_id=init.get("session_id"), model=str(init.get("model")),
                            claude_code_version=str(init.get("claude_code_version")))
            return problems

        spec = replace(spec, on_init=on_init, on_rate_limit=self.governor.record_rate_limit,
                       on_message=lambda k, summary: log.log("message", (frame and frame.actor(summary.get("parent")))
                                                             or (role if k == "assistant" else "system"),
                                                             data={"kind": k, "session": session, **summary}))
        self.specs.append(spec)
        self.gateways.append(gateway)
        result = run_session(self.backend, spec, gateway)
        if frame:
            frame.close()
        try:
            archive_session(Path(s.runs_dir) / run.run_id / config_dir.name, spec, gateway, result)
        except Exception as exc:
            log.log("error", "runner", data={"where": "archive", "session": session, "error": type(exc).__name__})
            self._alert(log, "archive-failed", f"Session {config_dir.name} of run {run.run_id} could not be archived "
                                               f"({type(exc).__name__}); its transcript is lost.")
        shutil.rmtree(config_dir, ignore_errors=True)
        self.governor.record_use(result, run_id=run.run_id, session=session, model=spec.model)
        verdict = self.governor.record_result(result)
        log.log("session_end", "runner", data={
            "session": session, "n": n, "ok": result.ok, "error_class": result.error_class,
            "num_turns": result.num_turns, "minutes": minutes, "blocked_tool_attempts": state.blocked_tools,
            "gateway_failures": gateway.failures, "verdict": verdict, "usage": dict(result.usage),
            "model_usage": dict(result.model_usage), "total_cost_usd_estimate": result.total_cost_usd})
        return result, verdict

    def _outcome(self, state: RunState, session: str | None, result: SessionResult, verdict: str) -> tuple[str, str]:
        """(status, reason); 'failed' is the one status that is retried."""
        if state.decision_id:
            return "decided", "The decision was made and stored."
        ec, who = result.error_class, f"The {role_of(session)} session" if session else "The session"
        if ec == "guardrail":
            return "no_decision_agent", f"{who} was ended after {state.blocked_tools} blocked tool attempts."
        if ec == "startup_check" or verdict == "stop_all":
            stop = self.governor.stop_all_in_force() or {}
            return "aborted", stop.get("reason") or f"Claude stopped with a {ec} error; runs are stopped."
        if ec == "rate_limit":
            until = f" until {fmt_pkt(result.resets_at)}" if result.resets_at else ""
            return "no_decision_budget", f"Claude usage limit reached{until}; this run is skipped, with no retry."
        if exhausted := [t for t in self.gateways[-1].specs if self.gateways[-1].specs[t].kind == "write"
                         and self.gateways[-1].resends_left(t) == 0]:
            return "no_decision_agent", f"The writes were refused after two resends ({', '.join(exhausted)})."
        if verdict == "retry":
            return "failed", f"{who} ended without {MISSING[session]} ({ec})."
        if self.gateways[-1].failures:
            return "failed", f"{who} hit an internal tool failure and ended without {MISSING[session]}."
        return "no_decision_agent", f"{who} ended without {MISSING[session]}."

    def _archive_run(self, run: Run, log: RunLog) -> None:
        """runs/<run_id>/: run.json, events.jsonl and a manifest over them and each session's manifest."""
        folder = Path(self.settings.runs_dir) / run.run_id
        try:
            folder.mkdir(parents=True, exist_ok=True)
            files = {"run.json": json.dumps(to_dict(run), indent=2, default=str).encode("utf-8"),
                     "events.jsonl": jsonl(to_dict(e) for e in self.store.run_events(run.run_id))}
            files |= {f"{d.name}/manifest.json": (d / "manifest.json").read_bytes()
                      for d in sorted(folder.iterdir()) if (d / "manifest.json").is_file()}
            files["manifest.json"] = manifest(files)
            for name in ("run.json", "events.jsonl", "manifest.json"):
                (folder / name).write_bytes(files[name])
            log.log("archive", "runner", data={"folder": f"runs/{run.run_id}", "files": sorted(files),
                                               "manifest_hash": bytes_hash(files["manifest.json"])})
        except Exception as exc:
            log.log("error", "runner", data={"where": "archive", "error": type(exc).__name__})
            self._alert(log, "archive-failed", f"Run {run.run_id} could not be archived ({type(exc).__name__}).")

    def _send(self, log: RunLog, make: Callable[[], Any]) -> None:
        try:
            msg = make()
            res = self.notifier.send(msg)
            log.log("message", "notifier", data={"kind": msg.kind, "msg_id": msg.msg_id, "ok": res.ok,
                                                 "queued": res.queued})
        except Exception as exc:
            log.log("error", "notifier", data={"error": type(exc).__name__})

    def _score(self, state: RunState) -> tuple[str | None, list[str]]:
        """The scoreboard's score line, once a view is scored, and with specialists on, in the week's first 12:00
        review (a Monday holiday moves it on), their weekly lines; a broken scoreboard never stops the message."""
        try:
            s = scoreboard.compute(self.store, state.cutoff, self.rules, self.calendar)
        except Exception:
            return None, []
        slot, review = to_pkt(state.cutoff.slot), self.rules.run_slots_pkt[0]
        monday = to_utc_str(slot.replace(hour=0, minute=0, second=0) - timedelta(days=slot.weekday()))
        first = bool(self.cards) and not state.trigger and f"{slot:%H:%M}" == review and not any(
            r.kind == "daily" and r.status == "decided" and r.scheduled_for < state.cutoff.slot
            and f"{to_pkt(r.scheduled_for):%H:%M}" == review for r in self.store.runs(since=monday))
        return s["score"], s["weekly"] if first else []

    def _ledger(self, state: RunState) -> list[str]:
        try:
            return ledger.lines(state, self.store, self.rules)
        except Exception:   # a broken ledger view never stops the message
            return ["Not available (the ledger could not be read)."]

    def _run_message(self, log: RunLog, state: RunState, gate: DataGate | None) -> None:
        def make() -> Any:
            quotes = (gate or context.data_gate(state, self.store, rules=self.rules, registries=self.registries)).quotes
            decision = dict(self.store.record(state.decision_id).body)
            snap = self.store.record(decision["snapshot_ref"]).body
            reasoning = dict(self.store.record(snap["reasoning_ref"]).body)
            mine = [x.body for x in self.store.records("report", root_run_id=state.cutoff.root_run_id)]
            views = [b for b in mine if b["producer"]["name"] == "predictor"]
            ids = cited(views[-1]) + [e for s in reasoning["scenarios"] for e in s["evidence"]] + [   # the final's
                e for b in mine for f in b["findings"] for e in f["extensions"].get(FINDING, {}).get("evidence", ())]
            news = tuple(dict.fromkeys(e for e in ids if e.startswith("nws_")))
            items = self.store.select(NewsItem, "news_item", [(f"item_id IN ({','.join('?' * len(news))})", news)],
                                      "item_id") if news else []
            pov = [(n, rec and rec.body) for n, rec in rp.specialist_firsts(self.store, state).items()]
            score, weekly = self._score(state)
            return compose.run_message(decision=decision, views=views,
                                       critiques=[b for b in mine if b["producer"]["name"] == "critic"],
                                       prices=list(quotes), account=ledger.summary(state, self.store, self.rules),
                                       slot=state.cutoff.slot, clock=self.clock, web=snap["web"] + [
                                           {"tool": "WebFetch", "input": e} for e in ids if e.startswith("http")],
                                       news=sorted(items, key=lambda i: news.index(i.item_id)),
                                       trigger=state.trigger, score=score, weekly=weekly, specialists=pov,
                                       tool_requests=[(b["producer"]["name"], f) for b in mine for f in b["findings"]
                                                      if TOOL_REQUEST in f["extensions"]],
                                       cases=[cases.email_line(r) for r in cases.rows(
                                           self.store, state, self.rules.packing_per_tola_pkr)],
                                       cited=[i for _, b in pov if b for x in (b["extensions"].get(DIGEST) or {})
                                              .values() if x and (i := rp.news_item(self.store, x["evidence"][0]))])
        self._send(log, make)

    def _no_decision_message(self, log: RunLog, state: RunState, status: str, reason: str, failed: list[str]) -> None:
        self._send(log, lambda: compose.no_decision_message(
            label=NO_DECISION[status], reason=reason, failed_data=failed, slot=state.cutoff.slot,
            ledger_lines=self._ledger(state), clock=self.clock))

    def _alert(self, log: RunLog, key: str, text: str) -> None:
        self._send(log, lambda: compose.alert_message(key=key, text=text, cleared=False, clock=self.clock))
