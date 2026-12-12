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
from goldpaper.knowledge import analysis as an, context, reports as rp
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

    def next(self) -> tuple[list[str], str, bool]:
        """Code's triggers queued and old ones expired; then the night's reviews or the comparison: the keys run, a
        note, and whether the night failed (preflight, or runs stopped other than by the owner: OnFailure alerts)."""
        now = to_utc_str(self.clock.now())
        reviews.queue(self.store, self.writer, reviews.automatic(self.store, reviews.at(now), self.rules,
                                                                 self.calendar), now)
        reviews.expire(self.store, self.writer, now, self.rules)
        if problems := preflight(self.settings, self.environ, euid=self.euid, roles=("reviewer",)):
            return [], "No review: " + " ".join(p.message for p in problems), True
        done, note = self._night(now)
        return done, note, (self.governor.stop_all_in_force() or {}).get("error_class") not in (None, "owner")

    def _night(self, now: str) -> tuple[list[str], str]:
        rows = self.store.states(reviews.KIND)
        if compare := next(((k, dict(r)) for k, r in rows.items() if r["status"] == "queued"
                            and r["kind"] == "compare"), None):
            return self.compare(*compare)
        if not self.settings.roles.get("reviewer", {}).get("model"):
            return [], "No review runs before [agent.reviewer] model is set (after `review compare`)."
        done = []
        for k, row in reviews.due(self.store, now, self.rules):   # the budget before each review: a stop ends the night
            if not (budget := self.governor.allow()).allowed:
                return done, f"{len(done)} reviews ran; then: {budget.reason}"
            if (row["kind"] == "owner" or not budget.degrade) and self.review(k, row)[1]:   # degrade: the owner's only
                done.append(k)
        return done, f"{len(done)} reviews ran."

    def review(self, key: str, row: dict) -> tuple[dict | None, dict | None]:
        """Both passes of one request, its state row marked; one email. b: the request was run."""
        d = self.store.record(row["decision_id"])
        model = str(self.settings.model_for("reviewer"))
        a, b = self._run(d, row, model, self.writer, "live", ("reviewer_a", "reviewer_b"))
        now = to_utc_str(self.clock.now())
        tries = row.get("tries", 0) + 1
        if b:
            reviews.mark(self.writer, key, row, "done", now, reviews=[a["review_id"], b["review_id"]])
            self.notifier.send(compose.review_message(d.body, a, b, clock=self.clock))
        else:   # the owner's stays queued; an automatic one gets one more try the next night, then is skipped (kept)
            reviews.mark(self.writer, key, row | {"tries": tries}, "queued" if tries < 2 or row["kind"] == "owner"
                         else "skipped", now, why="a pass wrote nothing")
        return a, b

    def compare(self, key: str, row: dict) -> tuple[list[str], str]:
        """Pass A of `cases` past cases (code's triggers first, then the latest) with each model, into a test-mode
        store; the table by email. Not at the degrade level; marked running first, so it never runs twice."""
        if not (budget := self.governor.allow()).allowed or budget.degrade:
            return [], f"The reviewer comparison waits: {budget.reason}"
        reviews.mark(self.writer, key, row, "running", to_utc_str(self.clock.now()))
        cut = reviews.at(to_utc_str(self.clock.now()))
        picked = [t[1] for t in reviews.automatic(self.store, cut, self.rules, self.calendar)][::-1] + \
            ledger.decisions(self.store, cut)[::-1]
        cases = list({d.record_id: d for d in picked}.values())[:row["cases"]]
        path = Path(self.settings.data_dir) / "agent" / "compare.sqlite3"
        conn = db.connect_rw(path)
        db.migrate(conn)
        test = LocalWriter(conn, clock=self.clock, registries=self.registries, rules=self.rules,
                           calendar=self.calendar, articles_dir=Path(self.settings.articles_dir), live_store=False)
        alts = {a["decision"]: a["opp"] for a in scoreboard.alternatives(self.store, cut, ledger.decisions(
            self.store, cut), self.rules)}
        got: dict[str, list] = {}
        for d, m in product(cases, row["models"]):   # the budget before each pass: a stop ends the comparison
            if not (budget := self.governor.allow()).allowed:
                break
            got.setdefault(d.record_id, []).append((m, self._run(d, {"kind": "compare", "text": "Opus or Sonnet: the "
                                                                     "same case, outcome hidden.", "ids": []}, m, test,
                                                                    "test", ("reviewer_a",))[0]))
        conn.close()
        lines = [f"- {context.decision_line(d.body)}; its alternative: {_opp(alts.get(d.record_id))}. " + " | ".join(
            f"{m}: " + (f"{a['judgement']}, would {_would(a)}, {len(a.get('missed', ()))} missed" if a else
                        "wrote nothing") for m, a in got[d.record_id]) for d in cases if d.record_id in got]
        stop = "" if budget.allowed else f" It stopped: {budget.reason}"
        reviews.mark(self.writer, key, row, "done", to_utc_str(self.clock.now()), cases=len(got))
        self.notifier.send(compose.review_compare_message(lines + [stop.strip()] * bool(stop), clock=self.clock))
        return [key], "The reviewer comparison ran; its table is emailed." + stop

    def _run(self, d: StoredRecord, row: Mapping[str, Any], model: str, writer: Any, mode: str,
             sessions: tuple[str, ...]) -> tuple[dict | None, dict | None]:
        """One review run of `sessions` (pass A, then B while A wrote); each pass's stored body, else None."""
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
        rv = {"run": {"run_id": run.run_id, "root_run_id": run.run_id, "mode": mode}, "tag": d.body.get("tag"),
              "reviewed": {"decision_id": d.record_id, "root_run_id": d.run.root_run_id, "as_of": d.as_of,
                           "action": d.body["action"], "tolas": d.body["tolas"] or 0},
              "trigger": {"kind": row["kind"], "text": row["text"], "ids": list(row["ids"])},
              "gate": {"run_id": d.run.run_id, "root_run_id": d.run.root_run_id, "mode": "live", "as_of": d.as_of},
              "read": sorted(ids_in([r.body for r in mine]) | ids_in(brief or ""))}
        head = f"The decision under review: {context.decision_line(d.body)}; its tag: {rv['tag'] or 'none'}."   # enums
        records = "Its run's records (read them with get_report):\n" + "\n".join(
            f"- {r.record_id}: {r.body['producer']['name']}'s {r.body.get('opinion_stage') or 'Report'}"
            if r.record_type == "report" else f"- {r.record_id}: its reasoning" for r in mine
            if r.record_type in ("report", "reasoning"))
        a = self._pass("reviewer_a", rv, run, log, model, writer, head + " Code or the owner chose it for a review.",
                       records, ("What its session 1 was given (its brief as stored, without its rules and tools: "
                                 "yours differ):\n---\n" + "\n\n".join(brief.split("\n\n")[2:-1]) + "\n---" if brief
                                 else "Its session 1 brief is no longer stored: read its records."))
        b = a and "reviewer_b" in sessions and self.governor.allow().allowed and self._pass(   # the budget before B
            "reviewer_b", rv | {"a": a}, run, log, model, writer, f"{head} Why it is reviewed: {row['text']}",
            records, _a_words(a), self._outcome(d))
        done = replace(run, status="reviewed" if (b or a and len(sessions) == 1) else "failed",
                       finished_at=to_utc_str(self.clock.now()))
        writer.append_run(done)
        return a, b or None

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
        verdict = self.governor.record_result(result)   # a stop_all or usage limit: allow() refuses the next pass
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
