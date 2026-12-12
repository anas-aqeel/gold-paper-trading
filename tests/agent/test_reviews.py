"""Stage 17 step 2, reviews (plan §3.18): code's triggers and the owner's requests queued as state rows that are never
deleted; the night's reviews (up to 3 of the owner's, 1 automatic); pass A at the decided run's own cutoff (nothing
stored later exists for it, no web), pass B after the outcome; the checks on what each pass may claim; the models'
comparison in test mode only."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from goldpaper.agent.fake_model import FakeCycle, FakeModel, FakeStep
from goldpaper.agent.review import Reviews
from goldpaper.agent.runner import allowed_tools
from goldpaper.config import RULES
from goldpaper.data import db
from goldpaper.decision import reviews as rq
from goldpaper.ids import new_id
from goldpaper.knowledge.gate import readable, record_gate
from goldpaper.knowledge.readers import Readers
from goldpaper.output import dashboard
from goldpaper.timeutil import parse_utc
from goldpaper.types import Cutoff, RunState

from kfixtures import (PREV_RUN_ID, RUN_AT, as_critic, brief, critique, decide, full_run, goal_rig, level, make_rig,
                       must, ok, reasoned, shift, view)

MODEL = "reviewer-model-for-tests"
TT = "gold.pk.rwp.tt_bar.tola_24k"
NIGHT = "2026-10-27T17:30:00Z"   # 22:30 PKT
accepted = must(lambda a: a.get("status") == "accepted")
gone = must(lambda a: a["problems"][0]["code"] == "NOT_AVAILABLE_AT_CUTOFF")


def judge(**kw):
    return {"judgement": "unsound", "would_have": {"action": "HOLD", "tolas": None},
            "why": "(Illustrative) A dip was likely before the print."} | kw


def conclude(**kw):
    return {"conclusion": "cause_uncertain", "what_changed": "(Illustrative) The outcome does not settle why."} | kw


def refused(words):
    return must(lambda a: a.get("status") == "rejected" and words in json.dumps(a))


def decided(make_cycle, scripts):
    """The 27 Oct 18:00 run: BUY 2."""
    cycle, ns = make_cycle(FakeCycle(predictor_1=FakeModel(scripts.predictor_1()),
                                     critic=FakeModel(scripts.critic()), predictor_2=FakeModel(scripts.predictor_2())))
    assert cycle.run().status == "decided"
    return cycle, ns, ns.store.records("decision")[-1]


def reviewer(cycle, ns, a, b=(FakeStep("write_review", conclude(), expect=accepted),), **settings):
    """A night's reviews over the cycle's store, each pass scripted (a list of scripts: one per review)."""
    def models(x):
        return [FakeModel(s) for s in x] if x and isinstance(x[0], (list, tuple)) else FakeModel(list(x))
    fake = FakeCycle(reviewer_a=models(a), reviewer_b=models(b))
    s = replace(ns.settings, **{"roles": {"reviewer": {"model": MODEL}}} | settings)
    return Reviews(settings=s, clock=cycle.clock, backend=fake, environ=cycle.environ, store=ns.store,
                   writer=cycle.writer, registries=cycle.registries, calendar=cycle.calendar, notifier=ns.notifier,
                   governor=ns.governor, euid=cycle.euid), fake


def owner_row(d):
    return {"status": "queued", "kind": "owner", "decision_id": d.record_id, "text": "You asked for this review.",
            "ids": [], "queued_at": RUN_AT}


def review_records(store, n=None):
    return [r.body for r in store.records("review")][n:] if n else [r.body for r in store.records("review")]


# --- pass A: hindsight and the web

def test_pass_a_reads_nothing_stored_after_the_decided_cutoff(make_cycle, scripts, day):
    """The core risk (lead, 12 Dec): at the decided run's cutoff pass A reads that run's own records, and never a
    later news item, reading, run's Report or review of the same decision."""
    cycle, ns, d = decided(make_cycle, scripts)
    first, _ = reviewer(cycle, ns, [FakeStep("write_judgement", judge(), expect=accepted)])
    cycle.clock.set(NIGHT)
    a1, b1 = first.review("owner:1", owner_row(d))
    later = day.news("(Illustrative) Gold jumps after the print", stored_at="2026-10-28T08:00:00Z")
    obs = day.obs(TT, "buy", "445000", "2026-10-28T08:05:00Z")
    st = RunState(cutoff=Cutoff(run_id=(rid := new_id("run", parse_utc("2026-10-28T08:10:00Z"))), root_run_id=rid,
                                mode="live", as_of="2026-10-28T08:10:00Z", slot="2026-10-28T08:10:00Z"))
    day.at("2026-10-28T08:10:00Z")
    report = Readers(state=st, store=ns.store, writer=cycle.writer, registries=cycle.registries, clock=cycle.clock,
                     rules=RULES).ask("prices", {})["digest"]["report_id"]   # a later run's Report
    never = lambda *ids: must(lambda a: not set(ids) & set(json.dumps(a).split('"')))  # noqa: E731
    second, fake = reviewer(cycle, ns, [
        FakeStep("news_history", {"days": 30}, expect=never(later.item_id)),
        FakeStep("read_news", {"item_id": later.item_id}, expect=gone),
        FakeStep("price_history", {"series": TT, "days": 30}, expect=never(obs.observation_id)),
        FakeStep("get_report", {"report_id": report}, expect=gone),
        *[FakeStep("get_report", {"report_id": x["review_id"]}, expect=must(lambda a: a.get("problems")))
          for x in (a1, b1)],   # a review is no Report: get_report refuses its id
        FakeStep("get_report", {"report_id": d.body["view_ref"]}, expect=must(lambda a: "report" in a)),
        FakeStep("write_judgement", judge(missed=[{"id": later.item_id, "why": "x"}]), expect=refused("not shown")),
        FakeStep("write_judgement", judge(), expect=accepted)])
    a2, b2 = second.review("owner:2", owner_row(d))
    gate = {"run_id": d.run.run_id, "root_run_id": d.run.root_run_id, "mode": "live", "as_of": d.as_of}
    assert not any(readable(record_gate(ns.store.record(x["review_id"])), gate) for x in (a1, b1)), "its own run"
    assert a2["reviewed"]["as_of"] == d.as_of and b2["a_ref"] == a2["review_id"] and not fake.sessions["reviewer_a"][
        0].expect_failures


def test_a_reviewer_has_no_web(make_cycle, scripts):
    """Today's web knows the outcome: neither pass has WebSearch or WebFetch, and a try is denied, never run."""
    assert not {"WebSearch", "WebFetch"} & {*allowed_tools("reviewer_a"), *allowed_tools("reviewer_b")}
    cycle, ns, d = decided(make_cycle, scripts)
    rv, fake = reviewer(cycle, ns, [FakeStep("WebSearch", {"query": "gold price 28 Oct"}, response={"results": []}),
                                    FakeStep("write_judgement", judge(), expect=accepted)])
    a, _ = rv.review("owner:1", owner_row(d))
    assert fake.sessions["reviewer_a"][0].denied == ["WebSearch"]
    assert not [e for e in ns.store.run_events(a["run"]["run_id"]) if e.type == "web"]


# --- what each pass may claim

def test_missed_evidence_was_stored_before_the_cutoff_and_unread_misread_was_read(make_cycle, scripts, day):
    """An item stored 10 days before the run and not in its brief is missed evidence; the brief's own item was read
    by the run (misread may name it; missed may not)."""
    cycle, ns, d = decided(make_cycle, scripts)
    old = day.news("(Illustrative) Central banks keep buying", stored_at="2026-10-17T09:00:00Z")
    run_read = next(i for i in ns.store.records("snapshot")[-1].body["read_ids"] if i.startswith("nws_"))
    rv, _ = reviewer(cycle, ns, [
        FakeStep("news_history", {"days": 30}),
        FakeStep("write_judgement", judge(missed=[{"id": run_read, "why": "x"}]),
                 expect=refused("was read by the run")),
        FakeStep("write_judgement", judge(misread=[{"id": old.item_id, "why": "x"}]), expect=refused("was not read")),
        FakeStep("write_judgement", judge(missed=[{"id": old.item_id, "why": "(Illustrative) Steady demand."}],
                                          misread=[{"id": run_read, "why": "(Illustrative) A dip, not a turn."}]),
                 expect=accepted)])
    a, _ = rv.review("owner:1", owner_row(d))
    assert [x["id"] for x in a["missed"]] == [old.item_id] and [x["id"] for x in a["misread"]] == [run_read]


def test_a_conclusion_fits_the_decision_and_its_evidence(make_cycle, scripts):
    """BUY 2 with no code rule's tag: too patient (a HOLD's) and rule-forced are refused; missed evidence needs a
    missed id; rushed (a BUY's) is accepted."""
    cycle, ns, d = decided(make_cycle, scripts)
    rv, _ = reviewer(cycle, ns, [FakeStep("write_judgement", judge(), expect=accepted)], [
        [FakeStep("write_review", conclude(conclusion="too_patient"), expect=refused("only a HOLD")),
         FakeStep("write_review", conclude(conclusion="rule_forced"), expect=refused("no code rule")),
         FakeStep("write_review", conclude(conclusion="rushed"), expect=accepted)],
        [FakeStep("write_review", conclude(conclusion="missed_evidence"), expect=refused("name the evidence")),
         FakeStep("write_review", conclude(conclusion="sound_unlucky"), expect=accepted)]])
    assert rv.review("owner:1", owner_row(d))[1]["conclusion"] == "rushed"
    assert rv.review("owner:2", owner_row(d))[1]["conclusion"] == "sound_unlucky"


# --- triggers and the queue

def test_a_5_percent_move_within_10_run_days_queues_one_review_per_move(kstore, settings, calendar):
    """From each decision's own TT-bar buy (Rs 420,956): a reading 6% up on the 12th run day is too late; one on
    the 2nd is a move, queued once for the earliest decision that faced it (the next one shares it)."""
    full_run(kstore, settings, run_id=PREV_RUN_ID, as_of="2026-10-26T13:00:00Z", decision=decide("HOLD", None))
    full_run(kstore, settings)
    moves = lambda: [(t[0], t[1].as_of) for t in rq.automatic(kstore.reader, rq.at("2026-11-20T00:00:00Z"),  # noqa
                                                                  RULES, calendar) if t[2] == "move"]
    kstore.obs(TT, "buy", "446300", "2026-11-11T07:00:00Z")
    assert moves() == []
    reading = kstore.obs(TT, "buy", "446300", "2026-10-28T07:00:00Z")
    assert moves() == [(f"move:{reading.observation_id}", "2026-10-26T13:00:00Z")]


def test_a_call_scored_false_queues_its_first_decision(kstore, settings, calendar):
    full_run(kstore, settings)
    kstore.obs("gold.world.spot.usd_oz", "spot", "3850.00", "2027-01-22T12:00:00Z")
    (found,) = [t for t in rq.automatic(kstore.reader, rq.at("2027-01-23T00:00:00Z"), RULES, calendar)
                if t[2] == "call_false"]
    assert found[1].as_of == RUN_AT and "came false by 2027-01-22" in found[3]


def test_a_good_wait_is_sampled_once_a_week(kstore, settings, calendar):
    """Waited at Rs 422,156, bought two days later at Rs 415,000: a good wait, the week's one sample (a fixed
    pick); its buy's alternative is still open."""
    for rig, made, d in ((goal_rig(kstore, settings), view(action="HOLD", levels=[level(reach_chance="0.5")]),
                          decide("HOLD", None)),
                         (goal_rig(kstore, settings, as_of="2026-10-29T13:00:00Z", sell="415000",
                                   run_id="run_01M62ZMR00E4M2JBPP4EF0ZKYE"), view(), decide())):
        ok(rig.tools.write_view(made))
        ok(as_critic(rig, critique()))
        ok(rig.tools.write_view(made | {"stage": "final", "answers": []}))
        ok(rig.tools.write_decision(d))
    (found,) = [t for t in rq.automatic(kstore.reader, rq.at("2026-10-29T14:00:00Z"), RULES, calendar)
                if t[2] == "sample"]
    assert (found[0], found[1].as_of) == ("sample:2026-W44", RUN_AT) and "Rs 7,156 a tola cheaper" in found[3]


def test_review_if_is_optional_checked_and_queued_by_the_hourly_check(kstore, settings, calendar):
    """Optional; at most 30 days on and not already true when written; the hourly check queues the decision the
    first time it comes true, while its by lasts."""
    from goldpaper.agent.budget import BudgetGovernor
    from goldpaper.decision import events as ev
    kstore.prices(shift(RUN_AT, minutes=-10))
    rig = make_rig(kstore, settings)
    brief(rig)
    reasoned(rig)
    test = {"series": TT, "side": "buy", "measure": "level", "window": None, "op": "lt", "threshold": "410000"}
    ask = {"test": test, "by": "2026-11-10", "why": "(Illustrative) A fall that far says the buy came too early."}
    for bad, words in ((ask | {"by": "2026-12-31"}, "its by is a real Karachi date after today, by 2026-11-26"),
                       (ask | {"test": test | {"op": "gt"}}, "its test is already true at the cutoff")):
        assert f"review_if 1: {words}" in json.dumps(rig.tools.write_view(view(review_if=[bad])).contract())
    ok(rig.tools.write_view(view(review_if=[ask])))
    ok(as_critic(rig, critique()))
    final = ok(rig.tools.write_view(view("final", review_if=[ask])))
    ok(rig.tools.write_decision(decide()))
    gov = BudgetGovernor(store=kstore.reader, writer=kstore.writer, rules=RULES, clock=kstore.clock)

    def check(at):
        kstore.at(at)
        ev.run_check(store=kstore.reader, writer=kstore.writer, notifier=SimpleNamespace(send=lambda m: None),
                     governor=gov, calendar=calendar, registries=kstore.registries, rules=RULES, clock=kstore.clock,
                     ask=None, fast_model=None, article_text=lambda i: None, busy=False)
        return {k: r["kind"] for k, r in kstore.reader.states(rq.KIND).items()}
    assert check("2026-10-28T06:00:00Z") == {}
    kstore.obs(TT, "buy", "405000", "2026-10-28T06:30:00Z")
    assert check("2026-10-28T07:00:00Z") == {f"review_if:{final.record_id}:0": "review_if"}


def test_the_owners_requests_come_first_never_dropped_and_no_row_is_deleted(kstore, settings):
    """4 of the owner's and 2 automatic: tonight 3 of his and 1 automatic (by priority); the 4th waits, never
    dropped; an automatic request 31 days old expires, his never; every status is a new row."""
    for i, day_ in enumerate(("26", "27", "28", "29")):
        full_run(kstore, settings, run_id=new_id("run", parse_utc(f"2026-10-{day_}T13:00:00Z")),
                 as_of=f"2026-10-{day_}T13:00:00Z", decision=decide("HOLD", None))
    now = "2026-10-29T17:30:00Z"
    keys = rq.requested(kstore.reader, kstore.writer, now, days=(date(2026, 10, 26), date(2026, 10, 29)))
    assert len(keys) == 4 and rq.requested(kstore.reader, kstore.writer, now, days=(date(2026, 10, 26),
                                                                                    date(2026, 10, 26))) == []
    d = kstore.reader.records("decision")[0]
    rq.queue(kstore.reader, kstore.writer, [("sample:w", d, "sample", "t", []), ("move:m", d, "move", "t", [])], now)
    tonight = rq.due(kstore.reader, now, RULES)
    assert [k for k, _ in tonight] == keys[:3] + ["move:m"]
    for k, r in tonight:
        rq.mark(kstore.writer, k, r, "done", now)
    assert rq.due(kstore.reader, now, RULES) == [], "the night's caps are spent"
    assert [k for k, _ in rq.due(kstore.reader, "2026-10-30T17:30:00Z", RULES)] == [keys[3], "sample:w"]
    rq.expire(kstore.reader, kstore.writer, "2026-12-01T17:30:00Z", RULES)
    rows = kstore.reader.states(rq.KIND)
    assert (rows["sample:w"]["status"], rows[keys[3]]["status"]) == ("expired", "queued")
    assert [r["status"] for r in kstore.reader.state_rows(rq.KIND, "sample:w", None)] == ["queued", "expired"]


# --- the night

def test_the_night_needs_the_reviewer_model_runs_the_owners_first_and_emails_each_review(make_cycle, scripts):
    """Before [agent.reviewer] model is set nothing runs (requests stay queued); then his first, then 1 automatic;
    at the degrade level only his; one email per review, pass B's conclusion first."""
    cycle, ns, d = decided(make_cycle, scripts)
    rq.queue(ns.store, cycle.writer, [("move:m", d, "move", "The TT-bar buy moved +5.2%.", [])], RUN_AT)
    rq.requested(ns.store, cycle.writer, RUN_AT, run_id=d.run.run_id)
    cycle.clock.set(NIGHT)
    rv, _ = reviewer(cycle, ns, [FakeStep("write_judgement", judge(), expect=accepted)], roles={})
    assert rv.next() == ([], "No review runs before [agent.reviewer] model is set (after `review compare`).")
    rv, fake = reviewer(cycle, ns, [FakeStep("write_judgement", judge(), expect=accepted)])
    rv.governor = SimpleNamespace(allow=lambda: SimpleNamespace(allowed=True, degrade=True), record_use=lambda *a, **k:
                                  None, record_result=lambda r: "ok", record_rate_limit=lambda i: None)
    done, _ = rv.next()
    assert [k.split(":")[0] for k in done] == ["owner"], "at the degrade level: his only"
    rv.governor = ns.governor
    assert rv.next()[0] == ["move:m"]
    mails = [m for m in ns.notifier.sent if (m.dedupe_key or "").startswith("review:")]
    assert len(mails) == 2 and mails[0].text.startswith("Review of the 27 Oct 2026, 18:00 PKT decision, Buy 2 tolas "
                                                         "now: cause uncertain.")
    desk = dashboard.Desk(settings=ns.settings, store=ns.store, clock=cycle.clock, registries=cycle.registries,
                          calendar=cycle.calendar, timers=lambda: {})
    run = dashboard.run(desk, d.run.run_id)
    assert [x["pass"] for x in run["reviews"]] == ["A", "B", "A", "B"]
    assert dashboard.scores(desk)["reviews"] == {"cause uncertain": 2}


def test_the_comparison_runs_only_with_cases_given_prints_its_cost_and_stores_in_test_mode(make_cycle, scripts,
                                                                                          capsys):
    """Pass A of the same case with both models into compare.sqlite3 (test mode); the live store keeps no review."""
    cycle, ns, d = decided(make_cycle, scripts)
    rq.queue(ns.store, cycle.writer, [("compare:1", d, "compare", "x", [])], RUN_AT)
    rows = ns.store.states(rq.KIND)
    cycle.writer.append_state(rq.KIND, "compare:1", {**rows["compare:1"], "cases": 1, "models": ["m-one", "m-two"]})
    rv, fake = reviewer(cycle, ns, [FakeStep("write_judgement", judge(), expect=accepted)])
    assert rv.next()[0] == ["compare:1"] and fake.played == ["reviewer_a", "reviewer_a"]
    assert ns.store.records("review") == [] and ns.store.states(rq.KIND)["compare:1"]["status"] == "done"
    conn = db.connect_ro(Path(ns.settings.data_dir) / "agent" / "compare.sqlite3")
    bodies = [json.loads(r[0]) for r in conn.execute("SELECT body FROM record WHERE record_type = 'review'")]
    assert [(b["model"], b["run"]["mode"]) for b in bodies] == [("m-one", "test"), ("m-two", "test")]
    assert "m-one: unsound, would HOLD, 0 missed | m-two: unsound" in ns.notifier.sent[-1].text
