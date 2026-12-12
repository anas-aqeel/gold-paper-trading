"""The night's reviews (Stage 17 step 2, plan §3.18; `review next`, 22:30 PKT): code's triggers queued, then up to 3
of the owner's requests and 1 automatic (none at the degrade level), each in its own run (kind 'review') of two fresh
reviewer sessions with no web: pass A reads through the reviewed run's own time gate (its root and cutoff: nothing
stored later exists for it, later reviews and runs included) and judges the decision; pass B, at the review's time,
sees the outcome and concludes. No review runs before [agent.reviewer] model is set. `review compare` (queued by the
owner) runs pass A of past cases with two models into a test-mode store and emails them side by side."""

from __future__ import annotations

import shutil
from dataclasses import replace
from decimal import Decimal
from itertools import product
from pathlib import Path
from typing import Any, Mapping

from goldpaper import RELEASE_TAG
from goldpaper.agent.budget import BudgetGovernor
from goldpaper.agent.gateway import Gateway
from goldpaper.agent.runner import (PINNED_CLI_VERSION, ModelBackend, SessionSpec, agent_env, allowed_tools,
                                    archive_session, policy_document, preflight, run_session, startup_check)
from goldpaper.config import Settings
from goldpaper.contracts import Registries, content_hash, dec
from goldpaper.data import db
from goldpaper.data.writer import LocalWriter
from goldpaper.decision import ledger, reviews, scoreboard
from goldpaper.ids import new_id
from goldpaper.knowledge import analysis as an, cases, context, reports as rp
from goldpaper.knowledge.readers import Readers
from goldpaper.knowledge.registries import session_tools
from goldpaper.output import compose
from goldpaper.records.runlog import RunLog
from goldpaper.records.write_tools import WriteTools, ids_in
from goldpaper.timeutil import Clock, MarketCalendar, fmt_pkt, to_utc_str
from goldpaper.types import Cutoff, Run, RunState, StoredRecord

def estimate(store: Any, rules: Any, cases: int) -> str:
    """The comparison's cost before it starts: 2 × cases pass-A sessions, at this week's average critic session."""
    use = [Decimal(u["usd"]) for u in (store.state("budget", "use") or {}).get("sessions", ())
           if u["session"] in ("critic", "reviewer_a")]
    avg, n = (sum(use) / len(use) if use else None), 2 * cases
    return (f"The comparison runs pass A of {cases} past cases with each of the two models: {n} sessions of at most "
            f"{rules.review_minutes[0]} minutes ({n * rules.review_minutes[0]} model-minutes at most); "
            + (f"about ${avg * n:.2f} at this week's average critic session (${avg:.2f})." if avg is not None else
               "no critic session ran this week, so its cost is not known.")
            + " It runs at the next nightly review, into a test-mode store: nothing reaches the live one.")


class Reviews:

    def __init__(self, *, settings: Settings, clock: Clock, backend: ModelBackend, environ: Mapping[str, str],
                 store: Any, writer: Any, registries: Registries, calendar: MarketCalendar, notifier: Any,
                 governor: BudgetGovernor, euid: int | None = None):
        self.settings, self.rules, self.clock, self.backend = settings, settings.rules, clock, backend
        self.environ, self.store, self.writer, self.registries = dict(environ), store, writer, registries
        self.calendar, self.notifier, self.governor, self.euid = calendar, notifier, governor, euid
        self.ended: str | None = None   # the last session's error class

    def next(self) -> tuple[list[str], str, str]:
        """Code's triggers queued and old ones expired; then the night's comparison or reviews: the keys run, a note
        and how the night ended: failed (preflight, a due review that wrote nothing, or a stop not the owner's, a login
        or billing failure: OnFailure alerts), skipped (the budget stopped it) or ok."""
        now = to_utc_str(self.clock.now())
        reviews.queue(self.store, self.writer, reviews.automatic(self.store, reviews.at(now), self.rules,
                                                                 self.calendar), now)
        reviews.expire(self.store, self.writer, now, self.rules)
        if problems := preflight(self.settings, self.environ, euid=self.euid, roles=("reviewer",)):
            return [], "No review: " + " ".join(p.message for p in problems), "failed"
        done, note, end = self._night(now)
        stop = (self.governor.stop_all_in_force() or {}).get("error_class") not in (None, "owner")
        return done, note, "failed" if stop else end

    def _night(self, now: str) -> tuple[list[str], str, str]:
        rows, waits = self.store.states(reviews.KIND), ""
        if compare := next(((k, dict(r)) for k, r in rows.items() if r["status"] == "queued"
                            and r["kind"] == "compare"), None):
            keys, note, end = self.compare(*compare)
            if keys:   # it takes the night; one that waits blocks no review
                return keys, note, end
            waits = note + " "
        if not self.settings.roles.get("reviewer", {}).get("model"):
            return [], waits + "No review runs before [agent.reviewer] model is set (after `review compare`).", "ok"
        done, empty = [], 0
        for k, row in reviews.due(self.store, now, self.rules):   # the budget before each review: a stop ends the night
            if not (budget := self.governor.allow()).allowed:
                return done, f"{waits}{len(done)} reviews ran; then: {budget.reason}", "failed" if empty else "skipped"
            if row["kind"] == "owner" or not budget.degrade:   # at the degrade level: the owner's only
                b = self.review(k, row)[1]
                done += [k] * bool(b)
                empty += not b and self.governor.allow().allowed   # it wrote nothing, and not for the budget
        return done, f"{waits}{len(done)} reviews ran." + f" {empty} wrote nothing." * bool(empty), \
            "failed" if empty else "ok"

    def review(self, key: str, row: dict) -> tuple[dict | None, dict | None]:
        """Both passes of one request (pass B alone once its pass A is stored: never a second A), its state row
        marked; one email."""
        d, a = self.store.record(row["decision_id"]), row.get("a_ref") and self.store.record(row["a_ref"]).body
        a, b, stopped = self._run(d, row, str(self.settings.model_for("reviewer")), self.writer, "live",
                                  ("reviewer_a", "reviewer_b"), a)
        now, row = to_utc_str(self.clock.now()), row | ({"a_ref": a["review_id"]} if a else {})
        if b:
            reviews.mark(self.writer, key, row, "done", now, reviews=[a["review_id"], b["review_id"]])
            self.notifier.send(compose.review_message(d.body, a, b, clock=self.clock))
        elif stopped:   # not a try: its pass B runs the next night
            reviews.mark(self.writer, key, row, "queued", now, why="the budget stopped it before pass B")
        else:   # the owner's stays queued; an automatic one gets one more try the next night, then is skipped (kept)
            tries = row.get("tries", 0) + 1
            reviews.mark(self.writer, key, row | {"tries": tries}, "queued" if tries < 2 or row["kind"] == "owner"
                         else "skipped", now, why=f"pass {'B' if a else 'A'} wrote nothing")
        return a, b

    def compare(self, key: str, row: dict) -> tuple[list[str], str, str]:
        """Pass A of `cases` past cases (code's triggers first, then the latest) with each model, into a test-mode
        store; the table by email. Never at the degrade level (checked before each pass); marked running first, so it
        never runs twice."""
        if why := _halt(self.governor.allow()):
            return [], f"The reviewer comparison waits: {why}", "skipped"
        reviews.mark(self.writer, key, row, "running", to_utc_str(self.clock.now()))
        cut = reviews.at(to_utc_str(self.clock.now()))
        picked = [t[1] for t in reviews.automatic(self.store, cut, self.rules, self.calendar)][::-1] + \
            ledger.decisions(self.store, cut)[::-1]
        chosen = list({d.record_id: d for d in picked}.values())[:row["cases"]]
        path = Path(self.settings.data_dir) / "agent" / "compare.sqlite3"
        conn = db.connect_rw(path)
        db.migrate(conn)
        test = LocalWriter(conn, clock=self.clock, registries=self.registries, rules=self.rules,
                           calendar=self.calendar, articles_dir=Path(self.settings.articles_dir), live_store=False)
        alts = {a["decision"]: a["opp"] for a in scoreboard.alternatives(self.store, cut, ledger.decisions(
            self.store, cut), self.rules)}
        got: dict[str, list] = {}
        for d, m in product(chosen, row["models"]):
            if why := _halt(self.governor.allow()):
                break
            a = self._run(d, {"kind": "compare", "text": "Opus or Sonnet: the same case, outcome hidden.", "ids": []},
                          m, test, "test", ("reviewer_a",))[0]
            got.setdefault(d.record_id, []).append((m, a, self.ended))
        conn.close()
        lines = [f"- {context.decision_line(d.body)}; its alternative: {_opp(alts.get(d.record_id))}. " + " | ".join(
            f"{m}: " + (f"{a['judgement']}, would {_would(a)}, {len(a.get('missed', ()))} missed" if a else
                        f"wrote nothing ({err or 'no judgement'})") for m, a, err in got[d.record_id])
                 for d in chosen if d.record_id in got]
        stop = f" It stopped: {why}" if why else ""
        reviews.mark(self.writer, key, row, "done", to_utc_str(self.clock.now()), cases=len(got))
        self.notifier.send(compose.review_compare_message(lines + [stop.strip()] * bool(stop), clock=self.clock))
        return [key], "The reviewer comparison ran; its table is emailed." + stop, "skipped" if why else "ok"

    def _run(self, d: StoredRecord, row: Mapping[str, Any], model: str, writer: Any, mode: str,
             sessions: tuple[str, ...], a: dict | None = None) -> tuple[dict | None, dict | None, bool]:
        """One review run of `sessions`: pass A (unless `a`, its stored one), then B while A wrote and the budget
        allows; each pass's stored body, else None, and whether the budget stopped it before B."""
        now, rid = to_utc_str(self.clock.now()), new_id("run", self.clock.now())
        run = Run(run_id=rid, root_run_id=rid, mode=mode, kind="review", scheduled_for=now, as_of=now, started_at=now,
                  registry_stamp=self.registries.stamp())
        writer.append_run(run)
        log = RunLog(run_id=run.run_id, writer=writer, clock=self.clock)
        log.log("trigger", "runner", data={"review_of": d.record_id, "kind": row["kind"], "text": row["text"]})
        pack = Path(self.settings.packs_dir) / self.store.record(d.body["snapshot_ref"]).body["brief"].split(":", 1)[1]
        brief = pack.read_text(encoding="utf-8") if pack.is_file() else None
        mine = [r for t in ("reasoning", "report", "decision", "snapshot")
                for r in self.store.records(t, root_run_id=d.run.root_run_id)]
        opened = [r["read"] for e in self.store.run_events(d.run.run_id) if e.type == "tool_call"   # its specialists'
                  for r in e.data.get("reads", ()) if r["answer"] == "ok"]
        opened += [self.store.record(r["report_id"]).body for r in opened if r["tool"] == "get_report"
                   and r.get("report_id") and r.get("section") in (None, "findings")]   # a Report read in full
        rv = {"run": {"run_id": run.run_id, "root_run_id": run.run_id, "mode": mode}, "tag": d.body.get("tag"),
              "reviewed": {"decision_id": d.record_id, "root_run_id": d.run.root_run_id, "as_of": d.as_of,
                           "action": d.body["action"], "tolas": d.body["tolas"] or 0},
              "trigger": {"kind": row["kind"], "text": row["text"], "ids": list(row["ids"])},
              "gate": {"run_id": d.run.run_id, "root_run_id": d.run.root_run_id, "mode": "live", "as_of": d.as_of},
              "read": sorted(ids_in([r.body for r in mine]) | ids_in(brief or "") | ids_in(opened))}
        head = f"The decision under review: {context.decision_line(d.body)}; its tag: {rv['tag'] or 'none'}."   # enums
        records = "Its run's records (read them with get_report):\n" + "\n".join(
            f"- {r.record_id}: {r.body['producer']['name']}'s {r.body.get('opinion_stage') or 'Report'}"
            if r.record_type == "report" else f"- {r.record_id}: its reasoning" for r in mine
            if r.record_type in ("report", "reasoning"))
        a = a or self._pass("reviewer_a", rv, run, log, model, writer, head, records, self._given(brief, d))
        stopped = bool(a) and "reviewer_b" in sessions and not self.governor.allow().allowed   # the budget before B
        b = a and "reviewer_b" in sessions and not stopped and self._pass(
            "reviewer_b", rv | {"a": a}, run, log, model, writer, f"{head} Why it is reviewed: {row['text']}",
            records, _a_words(a), self._outcome(d)) or None
        done = replace(run, status="reviewed" if (b or a and len(sessions) == 1) else "failed",
                       finished_at=to_utc_str(self.clock.now()))
        writer.append_run(done)
        return a, b, stopped

    def _given(self, brief: str | None, d: StoredRecord) -> str:
        """Pass A's copy of session 1's brief, by its markers: after its rules (they end with the limits line), before
        its tools; its open cases rebuilt at its cutoff with ids, not titles (a title is the specialist's text)."""
        parts = (brief or "").partition(context.LIMITS)[2].partition("\n\n" + context.TOOLS_HEAD)[0].strip()
        ids = cases.block(self.store, RunState(cutoff=reviews.at(d.as_of)), self.rules.packing_per_tola_pkr, False)
        given = "\n\n".join(filter(None, (ids if p.startswith(cases.HEAD) else p for p in parts.split("\n\n"))))
        return (f"What its session 1 was given (its brief as stored, without its rules and tools: yours differ; its "
                f"open cases by id):\n---\n{given}\n---" if given else "Its session 1 brief is not available: read its "
                "records.")

    def _pass(self, session: str, rv: dict, run: Run, log: RunLog, model: str, writer: Any, *parts: str
              ) -> dict | None:
        """One fresh reviewer session; its stored review body, else None."""
        s, first = self.settings, session == "reviewer_a"
        d, now = rv["reviewed"], to_utc_str(self.clock.now())
        cut = Cutoff(run_id=run.run_id, root_run_id=d["root_run_id"], mode="live", as_of=d["as_of"],
                     slot=d["as_of"]) if first else Cutoff(run_id=run.run_id, root_run_id=run.run_id, mode="live",
                                                           as_of=now, slot=now)
        state = RunState(cutoff=cut, role="reviewer", review=rv | {
            "pass": "A" if first else "B", "tool": "write_judgement" if first else "write_review"})
        minutes = self.rules.review_minutes[0 if first else 1]
        brief = context.review_brief(state, session, minutes, self.rules, *parts)
        context.store_pack(brief, s)
        log.log("context", "runner", data={"session": session, "pack_hash": brief.pack_hash})
        config_dir = Path(s.data_dir) / "agent" / run.run_id / session
        (config_dir / "tmp").mkdir(parents=True, exist_ok=False)
        config_dir.chmod(0o700)
        prov = {"session_id": None, "model": model, "claude_code_version": PINNED_CLI_VERSION, "policy_hash": None,
                "release_tag": RELEASE_TAG}
        common = {"state": state, "store": self.store, "writer": writer, "registries": self.registries,
                  "clock": self.clock, "rules": self.rules}
        tools = WriteTools(**common, settings=s, provenance=prov, runlog=log)
        spec = SessionSpec(run_id=run.run_id, session=session, prompt=brief.text, agent_home=Path(s.agent_home) /
                           "reviewer", model=model, allowed_tools=allowed_tools(session),
                           effort=s.effort_for("reviewer"), max_turns=self.rules.max_turns,
                           timeout_seconds=minutes * 60, config_dir=config_dir,
                           env=agent_env(self.environ, config_dir=config_dir),
                           blocked_tool_limit=self.rules.blocked_tool_limit)
        prov["policy_hash"] = content_hash(policy_document(spec))

        def on_init(init: Mapping[str, Any]) -> list:
            problems = startup_check(init, spec)
            log.log("session_start", "runner", data={"session": session, "session_id": init.get("session_id"),
                                                     "startup_ok": not problems,
                                                     "problems": [p.contract() for p in problems]})
            if not problems:
                prov.update(session_id=init.get("session_id"), model=str(init.get("model")))
            return problems
        spec = replace(spec, on_init=on_init, on_rate_limit=self.governor.record_rate_limit)
        gateway = Gateway(session=session, state=state, runlog=log, readers=Readers(
            **common, article_text=rp.article_text_loader(Path(s.articles_dir))), write_tools=tools,
                          tool_specs=session_tools(self.registries, session), clock=self.clock, rules=self.rules)
        result = run_session(self.backend, spec, gateway)
        try:
            archive_session(Path(s.runs_dir) / run.run_id / session, spec, gateway, result)
        except Exception as exc:  # the review stands; only its transcript is lost
            log.log("error", "runner", data={"where": "archive", "session": session, "error": type(exc).__name__})
        shutil.rmtree(Path(s.data_dir) / "agent" / run.run_id, ignore_errors=True)
        self.governor.record_use(result, run_id=run.run_id, session=session, model=model)
        self.ended = result.error_class   # a comparison's model or startup error is that model's: never a stop of runs
        verdict = self.governor.record_result(result) if rv["run"]["mode"] != "test" or self.ended not in (
            "model_not_found", "startup_check") else "ok"   # a stop_all or usage limit: allow() refuses the next pass
        log.log("session_end", "runner", data={"session": session, "ok": result.ok, "error_class": result.error_class,
                                               "verdict": verdict, "minutes": minutes,
                                               "total_cost_usd_estimate": result.total_cost_usd})
        rid = next((w["record_id"] for w in state.writes if w["tool"] == state.review["tool"]), None)
        return rid and (getattr(writer, "reader", None) or self.store).record(rid).body

    def _outcome(self, d: StoredRecord) -> str:
        """What happened after the decision, by code: the TT-bar buy since, its call, its frozen alternative."""
        now = to_utc_str(self.clock.now())
        cut = reviews.at(now)
        days = an.day_closes(self.store, cut, rp.TT_SERIES, "buy", d.as_of, usable=True)
        ds = ledger.decisions(self.store, cut)
        call = next((x["outcome"] for x in scoreboard.call_scores(self.store, cut, ds)
                     if d.record_id in x["decisions"]), "none")
        alt = next((a["opp"] for a in scoreboard.alternatives(self.store, cut, ds, self.rules)
                    if a["decision"] == d.record_id), None)
        values = [dec(o.value) for _, o in days]
        path = (f"first close {rp.fmt_rs(values[0])} ({days[0][0]}), high {rp.fmt_rs(max(values))}, low "
                f"{rp.fmt_rs(min(values))}, last {rp.fmt_rs(values[-1])} ({days[-1][0]})" if days else
                "no close stored since")
        words = {True: "came true", False: "came false", None: "unresolved", "open": "still open"}
        return (f"What happened (code, to {fmt_pkt(now)}):\n- The TT-bar buy since the decision: {path}.\n"
                f"- Its call: {words.get(call, 'none')}.\n- Its frozen alternative: {_opp(alt)}.")


def _halt(budget: Any) -> str | None:
    """Why a comparison runs no pass now: the budget refuses it, or weekly use is at the degrade level."""
    return budget.reason if not budget.allowed else (
        f"weekly use is at {budget.weekly_utilization_pct:.0f}%, the degrade level." if budget.degrade else None)


def _opp(opp: Any) -> str:
    return ("still open" if opp == "open" else "unresolved" if opp is None else
            f"our path {rp.fmt_rs(abs(opp))} a tola {'cheaper' if opp > 0 else 'dearer'} than the alternative")


def _would(a: Mapping[str, Any]) -> str:
    w = a["would_have"]
    return w["action"] + (f" {w['tolas']}" if w["tolas"] else "")


def _a_words(a: Mapping[str, Any]) -> str:
    """Its enums and ids only: its words are read with get_report, as a quoted tool result."""
    return (f"Pass A ({a['review_id']}, read its why with get_report), with only what the run could see: "
            f"{a['judgement']}; it would have done {_would(a)}."
            + "".join(f" {k.capitalize()}: {', '.join(x['id'] for x in a[k])}." for k in ("missed", "misread")
                      if a.get(k)))
