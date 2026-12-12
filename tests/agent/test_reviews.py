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

import pytest

from goldpaper.agent import review as review_mod
from goldpaper.agent.budget import BudgetGovernor
from goldpaper.agent.fake_model import FakeCycle, FakeModel, FakeStep
from goldpaper.agent.review import Reviews
from goldpaper.agent.runner import allowed_tools, run_session, tool_allowed
from goldpaper.config import RULES
from goldpaper.contracts import validate
from goldpaper.data import db
from goldpaper.decision import reviews as rq
from goldpaper.ids import new_id
from goldpaper.knowledge.readers import Readers
from goldpaper.output import dashboard
from goldpaper.records.write_tools import SIGNALS
from goldpaper.timeutil import parse_utc, to_utc_str
from goldpaper.types import Cutoff, RunState

from kfixtures import (PREV_RUN_ID, RUN_AT, as_critic, brief, critique, decide, full_run, goal_rig, level, make_rig,
                       must, ok, reasoned, shift, view)

MODEL = "reviewer-model-for-tests"
TT = "gold.pk.rwp.tt_bar.tola_24k"
NIGHT = "2026-10-27T17:30:00Z"   # 22:30 PKT
accepted = must(lambda a: a.get("status") == "accepted")
gone = must(lambda a: [p["code"] for p in a.get("problems", ())][:1] == ["NOT_AVAILABLE_AT_CUTOFF"])


@pytest.fixture(autouse=True)
def expectations_hold(monkeypatch):
    """A failed FakeStep expect ends its session (the runner records a crash), not the test: each must hold."""
    made, init = [], FakeModel.__init__
    monkeypatch.setattr(FakeModel, "__init__", lambda self, *a, **k: made.append(self) or init(self, *a, **k))
    yield
    assert not [f for m in made for f in m.expect_failures]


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


def over(kstore, settings):
    """(cycle, ns) for reviewer() over a store with no cycle."""
    gov = BudgetGovernor(store=kstore.reader, writer=kstore.writer, rules=RULES, clock=kstore.clock)
    return (SimpleNamespace(clock=kstore.clock, environ={"CLAUDE_CODE_OAUTH_TOKEN": "oat-test-" + "x" * 24},
                            writer=kstore.writer, registries=kstore.registries, calendar=kstore.calendar, euid=None),
            SimpleNamespace(store=kstore.reader, settings=settings, notifier=SimpleNamespace(send=lambda m: None),
                            governor=gov))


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


def prompts(ns, a):
    """Each pass's prompt, as stored in packs: {session: text}."""
    return {e.data["session"]: (Path(ns.settings.packs_dir) / e.data["pack_hash"].split(":")[1]).read_text()
            for e in ns.store.run_events(a["run"]["run_id"]) if e.type == "context"}


def blind(kstore, settings, trigger, *later):
    """The trigger as code queues it, reviewed: pass A's prompt holds neither why it was chosen nor what came after
    (`later`: prices, outcome words), pass B's holds why; neither holds model-written text (the decision's reason,
    pass A's why)."""
    (key, d), (cycle, ns) = trigger[:2], over(kstore, settings)
    rq.queue(ns.store, cycle.writer, [trigger], to_utc_str(cycle.clock.now()))
    row = dict(ns.store.states(rq.KIND)[key])
    rv, _ = reviewer(cycle, ns, [FakeStep("write_judgement", judge(), expect=accepted)])
    a, b = rv.review(key, row)
    pa, pb = (p := prompts(ns, a))["reviewer_a"], p["reviewer_b"]
    assert "Code or the owner chose it for a review." in pa and row["text"] in pb and b
    assert not [w for w in (row["text"], *later) if w in pa], "hindsight"
    assert d.body["reason"] not in pa + pb and a["why"] not in pb, "model-written text in a brief"
    return pa, pb


# --- pass A: hindsight and the web

def test_pass_a_reads_nothing_stored_after_the_decided_cutoff(make_cycle, scripts, day, reference):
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
        *[FakeStep("get_report", {"report_id": x["review_id"]}, expect=gone) for x in (a1, b1)],
        FakeStep("get_report", {"report_id": d.body["view_ref"]}, expect=must(lambda a: "report" in a)),
        FakeStep("write_judgement", judge(missed=[{"id": later.item_id, "why": "x"}]), expect=refused("not shown")),
        FakeStep("write_judgement", judge(), expect=accepted)])
    a2, b2 = second.review("owner:2", owner_row(d))
    gate = {"run_id": d.run.run_id, "root_run_id": d.run.root_run_id, "mode": "live", "as_of": d.as_of}
    assert not any(reference.readable(reference.gate_view("review", x), gate) for x in (a1, b1)), "its own run"
    assert a2["reviewed"]["as_of"] == d.as_of and b2["a_ref"] == a2["review_id"]


def test_a_reviewer_has_no_web_is_told_of_none_and_has_its_minutes(make_cycle, scripts, monkeypatch):
    """Today's web knows the outcome: neither pass has WebSearch or WebFetch, a try is denied, never run, and nothing
    it is told (brief, tool answers, the deny text) names the web; pass B reads pass A's words with get_report; pass A
    has 15 minutes, pass B 10."""
    assert not {"WebSearch", "WebFetch"} & {*allowed_tools("reviewer_a"), *allowed_tools("reviewer_b")}
    cycle, ns, d = decided(make_cycle, scripts)
    specs = []
    monkeypatch.setattr(review_mod, "run_session", lambda backend, spec, gw: specs.append(spec) or run_session(
        backend, spec, gw))
    no_web = must(lambda a: not {"Web", "URL"} & set(json.dumps(a).replace('"', " ").split()) and "WebSearch" not in
                  json.dumps(a))
    rv, fake = reviewer(cycle, ns, [FakeStep("WebSearch", {"query": "gold price 28 Oct"}, response={"results": []}),
                                    FakeStep("price_history", {"series": TT, "days": 30}, expect=no_web),
                                    FakeStep("write_judgement", judge(), expect=accepted)], [
        FakeStep("get_report", lambda st: {"report_id": st.review["a"]["review_id"]},   # pass A's words: a tool answer
                 expect=must(lambda a: a.get("review", {}).get("why") == judge()["why"])),
        FakeStep("write_review", conclude(), expect=accepted)])
    a, b = rv.review("owner:1", owner_row(d))
    assert fake.sessions["reviewer_a"][0].denied == ["WebSearch"] and b
    assert not [e for e in ns.store.run_events(a["run"]["run_id"]) if e.type == "web"]
    assert [(s.session, s.timeout_seconds) for s in specs] == [("reviewer_a", 15 * 60), ("reviewer_b", 10 * 60)]
    told = [*prompts(ns, a).values(), *(tool_allowed("Bash", {}, s)[1] for s in specs)]
    assert len(told) == 4 and not [t for t in told if "Web" in t or "URL" in t or "web result" in t]


def test_a_pass_stores_nothing_under_the_reviewed_run(make_cycle, scripts):
    """Pass A's refusals and its review go under the review's own run and time: the reviewed root gets no record."""
    cycle, ns, d = decided(make_cycle, scripts)
    cycle.clock.set(NIGHT)
    mine = lambda: [r.record_id for r in ns.store.chain() if r.run.root_run_id == d.run.root_run_id]  # noqa: E731
    before = mine()
    rv, _ = reviewer(cycle, ns, [FakeStep("write_judgement", judge(misread=[{"id": "nws_01M5Z80K90E4M2JBPP4EF0ZKYE",
                                                                             "why": "x"}]), expect=refused("not read")),
                                 FakeStep("write_judgement", judge(), expect=accepted)])
    a, b = rv.review("owner:1", owner_row(d))
    receipts = ns.store.records("receipt", root_run_id=a["run"]["run_id"])
    assert mine() == before and b and len(receipts) == 3 and {r.as_of for r in receipts} == {NIGHT}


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


def test_a_conclusion_fits_the_decision_and_its_evidence_and_each_pass_writes_once(make_cycle, scripts, day):
    """BUY 2 with no code rule's tag: too patient (a HOLD's) and rule-forced are refused, rushed (a BUY's) accepted,
    once a pass; missed evidence names an id stored by the cutoff, misread cites what its run read, evidence was shown;
    a paced wait is no code rule's, a deadline's fallback is; each pass's record keeps to its schema (its evidence:
    ids, no URL)."""
    cycle, ns, d = decided(make_cycle, scripts)
    old = day.news("(Illustrative) Central banks keep buying", stored_at="2026-10-17T09:00:00Z")
    later = day.news("(Illustrative) Gold jumps after the print", stored_at="2026-10-27T15:00:00Z")
    cycle.clock.set(NIGHT)
    history, never = FakeStep("news_history", {"days": 30}), "nws_01M5Z80K90E4M2JBPP4EF0ZKYE"
    rv, _ = reviewer(cycle, ns, [FakeStep("write_judgement", judge(), expect=accepted)], [
        [FakeStep("write_review", conclude(conclusion="too_patient"), expect=refused("only a HOLD")),
         FakeStep("write_review", conclude(conclusion="rule_forced"), expect=refused("no code rule")),
         FakeStep("write_review", conclude(conclusion="rushed"), expect=accepted),
         FakeStep("write_review", conclude(conclusion="rushed"), expect=refused("stored already"))],
        [history, FakeStep("write_review", conclude(conclusion="missed_evidence"), expect=refused("name the evidence")),
         FakeStep("write_review", conclude(conclusion="missed_evidence", missed=[{"id": later.item_id, "why": "x"}]),
                  expect=refused(f"{later.item_id} was not stored by its cutoff")),
         FakeStep("write_review", conclude(conclusion="sound_unlucky"), expect=accepted)],
        [history, FakeStep("write_review", conclude(conclusion="misread", evidence=[old.item_id]),
                           expect=refused("cite in evidence what its run read")),
         FakeStep("write_review", conclude(evidence=[never]), expect=refused(f"Evidence {never} was not shown to you")),
         FakeStep("write_review", conclude(conclusion="misread", evidence=[d.body["view_ref"]]), expect=accepted)],
        [FakeStep("write_review", conclude(conclusion="rule_forced"), expect=refused("(paced_wait) is no code")),
         FakeStep("write_review", conclude(), expect=accepted)],
        [FakeStep("write_review", conclude(conclusion="rule_forced"), expect=accepted)]])
    got = [rv.review(f"owner:{i}", owner_row(d))[1] for i in range(3)] + [rv._run(
        replace(d, body=d.body | {"tag": tag}), owner_row(d), MODEL, cycle.writer, "live", ("reviewer_a", "reviewer_b")
    )[1] for tag in ("paced_wait", "deadline_buy")]
    assert [b["conclusion"] for b in got] == ["rushed", "sound_unlucky", "misread", "cause_uncertain", "rule_forced"]
    a, b = ns.store.record(got[0]["a_ref"]).body, got[0]
    assert validate(a, "review") == validate(b, "review") == [] and validate(b | {"evidence": ["https://x.pk/a"]},
                                                                             "review"), "ids only: no web"
    assert all(validate({k: v for k, v in x.items() if k != drop}, "review") for x, drops in (
        (a, ("judgement", "would_have", "why")), (b, ("a_ref", "conclusion", "what_changed"))) for drop in drops)


# --- triggers and the queue

def test_a_5_percent_move_either_way_within_10_run_days_queues_one_review_per_move(kstore, settings, calendar):
    """From each decision's own TT-bar buy (Rs 420,956), up or down: 6% up on Sat 7 Nov is the 11th run day after the
    26 Oct decision (9 Nov is a holiday), too late, and the 10th after the 27 Oct one, a move; 6% down on 28 Oct is a
    move, queued once for the earliest decision that faced it (the next one shares it). Its pass A is never told."""
    full_run(kstore, settings, run_id=PREV_RUN_ID, as_of="2026-10-26T13:00:00Z", decision=decide("HOLD", None))
    full_run(kstore, settings)
    moves = lambda: [t for t in rq.automatic(kstore.reader, rq.at("2026-11-20T00:00:00Z"), RULES,  # noqa: E731
                                             calendar) if t[2] == "move"]
    up = kstore.obs(TT, "buy", "446300", "2026-11-07T07:00:00Z")
    assert [(t[0], t[1].as_of) for t in moves()] == [(f"move:{up.observation_id}", RUN_AT)]
    down = kstore.obs(TT, "buy", "395000", "2026-10-28T07:00:00Z")
    (found,) = moves()
    assert (found[0], found[1].as_of) == (f"move:{down.observation_id}", "2026-10-26T13:00:00Z") and found[3] == (
        "The TT-bar buy moved -6.2% within 10 run days: Rs 420,956 at the decision, Rs 395,000 on 28 Oct 2026, 12:00 "
        "PKT.")
    blind(kstore.at("2026-11-20T00:00:00Z"), settings, found, "395,000", "6.2%", "moved")


def test_a_call_scored_false_queues_its_first_decision(kstore, settings, calendar):
    """In code's words (not the call's own); its pass A is never told."""
    full_run(kstore, settings)
    kstore.obs("gold.world.spot.usd_oz", "spot", "3850.00", "2027-01-22T12:00:00Z")
    (found,) = [t for t in rq.automatic(kstore.reader, rq.at("2027-01-23T00:00:00Z"), RULES, calendar)
                if t[2] == "call_false"]
    assert found[1].as_of == RUN_AT and found[3] == "Its call (by 2027-01-22, confidence 0.6) came false."
    pa, pb = blind(kstore.at("2027-01-23T00:00:00Z"), settings, found, "3,850", "came false")
    view_ = kstore.reader.record(found[1].body["view_ref"]).body
    assert view_["extensions"][SIGNALS]["thesis"]["call"] not in pa + pb


def test_a_good_wait_is_sampled_once_a_week(kstore, settings, calendar):
    """Waited at Rs 422,156, bought two days later at Rs 415,000: a good wait, the week's one sample (a fixed
    pick); its buy's alternative is still open. Its pass A is never told."""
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
    blind(kstore.at("2026-10-29T14:00:00Z"), settings, found, "415,000", "7,156", "cheaper", "good")


def test_review_if_is_optional_checked_and_queued_once_by_the_hourly_check_while_its_by_lasts(kstore, settings,
                                                                                               calendar):
    """Optional; its by after today and at most 30 days on, its test not already true when written; the hourly check
    queues it once, the first time it is true on or before its by; its pass A is never told."""
    from goldpaper.decision import events as ev
    kstore.prices(shift(RUN_AT, minutes=-10))
    rig = make_rig(kstore, settings)
    brief(rig)
    reasoned(rig)
    test = {"series": TT, "side": "buy", "measure": "level", "window": None, "op": "lt", "threshold": "410000"}
    ask = {"test": test, "by": "2026-11-10", "why": "(Illustrative) A fall that far says the buy came too early."}
    for bad, words in ((ask | {"by": "2026-12-31"}, "its by is a real Karachi date after today, by 2026-11-26"),
                       (ask | {"by": "2026-10-27"}, "its by is a real Karachi date after today"),
                       (ask | {"test": test | {"op": "gt"}}, "its test is already true at the cutoff")):
        assert f"review_if 1: {words}" in json.dumps(rig.tools.write_view(view(review_if=[bad])).contract())
    low = test | {"threshold": "400000"}
    asks = [ask, ask | {"test": low, "by": "2026-11-04"}, ask | {"test": low, "by": "2026-11-05"}]
    ok(rig.tools.write_view(view(review_if=asks)))
    ok(as_critic(rig, critique()))
    final = ok(rig.tools.write_view(view("final", review_if=asks)))
    ok(rig.tools.write_decision(decide()))
    gov = BudgetGovernor(store=kstore.reader, writer=kstore.writer, rules=RULES, clock=kstore.clock)

    def check(at):
        kstore.at(at)
        ev.run_check(store=kstore.reader, writer=kstore.writer, notifier=SimpleNamespace(send=lambda m: None),
                     governor=gov, calendar=calendar, registries=kstore.registries, rules=RULES, clock=kstore.clock,
                     ask=None, fast_model=None, article_text=lambda i: None, busy=False)
        return {k: r["kind"] for k, r in kstore.reader.states(rq.KIND).items()}
    first, third = (f"review_if:{final.record_id}:{i}" for i in (0, 2))
    assert check("2026-10-28T06:00:00Z") == {}
    kstore.obs(TT, "buy", "405000", "2026-10-28T06:30:00Z")
    assert check("2026-10-28T07:00:00Z") == {first: "review_if"}
    kstore.obs(TT, "buy", "399000", "2026-11-05T06:30:00Z")
    assert check("2026-11-05T07:00:00Z") == {first: "review_if", third: "review_if"}, "the 2nd's by is past"
    assert len(kstore.reader.state_rows(rq.KIND, first, None)) == 1, "queued once"
    found = next(t for t in rq.review_ifs(kstore.reader, RunState(cutoff=rq.at("2026-11-05T07:00:00Z")))
                 if t[0] == first)
    pa, pb = blind(kstore.at("2026-11-05T17:30:00Z"), settings, found, "405,000", "399,000", "came true")
    assert ask["why"] not in pa + pb


def test_the_owners_requests_come_first_never_dropped_and_no_row_is_deleted(kstore, settings):
    """4 of the owner's and 2 automatic: tonight 3 of his and 1 automatic (by priority); the 4th waits, never
    dropped; an automatic request expires after 30 days, his never; every status is a new row."""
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
    rq.expire(kstore.reader, kstore.writer, "2026-11-28T05:30:00Z", RULES)   # 29.5 days after it was queued
    assert kstore.reader.states(rq.KIND)["sample:w"]["status"] == "queued"
    rq.expire(kstore.reader, kstore.writer, "2026-11-29T05:30:00Z", RULES)   # 30.5 days
    rows = kstore.reader.states(rq.KIND)
    assert (rows["sample:w"]["status"], rows[keys[3]]["status"]) == ("expired", "queued")
    assert [r["status"] for r in kstore.reader.state_rows(rq.KIND, "sample:w", None)] == ["queued", "expired"]


# --- the night

def test_the_night_needs_the_reviewer_model_runs_the_owners_first_and_emails_each_review(make_cycle, scripts):
    """Old automatic requests expire first; before [agent.reviewer] model is set nothing runs (requests stay queued);
    then his first, then 1 automatic; at the degrade level only his; one email per review, pass B's conclusion first."""
    cycle, ns, d = decided(make_cycle, scripts)
    rq.queue(ns.store, cycle.writer, [("sample:old", d, "sample", "t", [])], "2026-09-26T13:00:00Z")
    rq.queue(ns.store, cycle.writer, [("move:m", d, "move", "The TT-bar buy moved +5.2%.", [])], RUN_AT)
    rq.requested(ns.store, cycle.writer, RUN_AT, run_id=d.run.run_id)
    cycle.clock.set(NIGHT)
    rv, _ = reviewer(cycle, ns, [FakeStep("write_judgement", judge(), expect=accepted)], roles={})
    assert rv.next() == ([], "No review runs before [agent.reviewer] model is set (after `review compare`).", False)
    assert ns.store.states(rq.KIND)["sample:old"]["status"] == "expired"
    rv, fake = reviewer(cycle, ns, [FakeStep("write_judgement", judge(), expect=accepted)])
    rv.governor = SimpleNamespace(allow=lambda: SimpleNamespace(allowed=True, degrade=True), record_use=lambda *a, **k:
                                  None, record_result=lambda r: "ok", record_rate_limit=lambda i: None,
                                  stop_all_in_force=lambda: None)
    done, _, failed = rv.next()
    assert [k.split(":")[0] for k in done] == ["owner"] and not failed, "at the degrade level: his only"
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


def test_the_budget_is_checked_before_every_pass_and_a_stop_ends_the_night(make_cycle, scripts):
    """Pass A of the first review writes, then ends in a login failure (a stop-all): its pass B and the next review
    never start, nothing counts as run and the night fails (OnFailure alerts); the owner's pause stops the next night
    with no failure."""
    cycle, ns, d = decided(make_cycle, scripts)
    cycle.clock.set(NIGHT)
    rq.requested(ns.store, cycle.writer, NIGHT, run_id=d.run.run_id)
    rq.queue(ns.store, cycle.writer, [("move:m", d, "move", "t", [])], NIGHT)
    rv, fake = reviewer(cycle, ns, [])
    fake.sessions["reviewer_a"] = [FakeModel([FakeStep("write_judgement", judge(), expect=accepted)],
                                             error_class="auth")]
    done, note, failed = rv.next()
    assert (done, fake.played, failed) == ([], ["reviewer_a"], True) and note.startswith("0 reviews ran; then: Claude "
                                                                                         "runs are stopped since")
    ns.governor.clear_stop_all()
    cycle.writer.append_state("budget", "stop_all", {"active": True, "error_class": "owner", "reason": "paused",
                                                     "since": NIGHT})
    assert rv.next() == ([], "0 reviews ran; then: Runs are paused (you paused them on 27 Oct 2026, 22:30 PKT).",
                         False) and fake.played == ["reviewer_a"]
    assert {r["status"] for r in ns.store.states(rq.KIND).values()} == {"queued"}


def test_a_review_that_wrote_nothing_is_tried_once_more_and_the_owners_is_never_dropped(make_cycle, scripts):
    """Three nights where pass A writes nothing: none counts as run; the automatic request is skipped after its second
    try (kept), his stays queued."""
    cycle, ns, d = decided(make_cycle, scripts)
    rq.requested(ns.store, cycle.writer, RUN_AT, run_id=d.run.run_id)
    rq.queue(ns.store, cycle.writer, [("move:m", d, "move", "t", [])], RUN_AT)
    rv, fake = reviewer(cycle, ns, [FakeStep("price_history", {"series": TT, "days": 3})])
    for night in (NIGHT, "2026-10-28T17:30:00Z", "2026-10-29T17:30:00Z"):
        cycle.clock.set(night)
        assert rv.next() == ([], "0 reviews ran.", False)
    assert sorted((r["kind"], r["status"], r["tries"]) for r in ns.store.states(rq.KIND).values()) == [
        ("move", "skipped", 2), ("owner", "queued", 3)] and fake.played == ["reviewer_a"] * 5


def test_the_comparison_runs_only_with_cases_given_prints_its_cost_and_stores_in_test_mode(make_cycle, scripts):
    """Pass A of the same case with both models into compare.sqlite3 (test mode); the live store keeps no review;
    marked running before its first session, then done."""
    cycle, ns, d = decided(make_cycle, scripts)
    compare(ns, cycle, d, "compare:1")
    rv, fake = reviewer(cycle, ns, [FakeStep("write_judgement", judge(), expect=accepted)])
    assert rv.next()[0] == ["compare:1"] and fake.played == ["reviewer_a", "reviewer_a"]
    assert ns.store.records("review") == [] and [r["status"] for r in ns.store.state_rows(rq.KIND, "compare:1", None)
                                                 ] == ["queued", "queued", "running", "done"]
    conn = db.connect_ro(Path(ns.settings.data_dir) / "agent" / "compare.sqlite3")
    bodies = [json.loads(r[0]) for r in conn.execute("SELECT body FROM record WHERE record_type = 'review'")]
    assert [(b["model"], b["run"]["mode"]) for b in bodies] == [("m-one", "test"), ("m-two", "test")]
    assert "m-one: unsound, would HOLD, 0 missed | m-two: unsound" in ns.notifier.sent[-1].text


def test_the_comparison_waits_for_the_budget_never_runs_twice_and_a_stop_ends_it(make_cycle, scripts):
    """At the degrade level or paused it waits, queued; a stop after its first session ends it (done, never run
    again); one left running (killed) is never picked again and blocks no review."""
    cycle, ns, d = decided(make_cycle, scripts)
    compare(ns, cycle, d, "compare:1")
    rv, fake = reviewer(cycle, ns, [])
    rv.governor = SimpleNamespace(allow=lambda: SimpleNamespace(allowed=True, degrade=True, reason="Allowed."),
                                  stop_all_in_force=lambda: None)
    assert rv.next() == ([], "The reviewer comparison waits: Allowed.", False)
    rv.governor = ns.governor
    cycle.writer.append_state("budget", "stop_all", {"active": True, "error_class": "owner", "reason": "paused",
                                                     "since": RUN_AT})
    assert rv.next()[0] == [] and fake.played == [] and ns.store.states(rq.KIND)["compare:1"]["status"] == "queued"
    ns.governor.clear_stop_all()
    fake.sessions["reviewer_a"] = [FakeModel([], error_class="auth")]
    done, note, failed = rv.next()
    assert (done, fake.played, failed) == (["compare:1"], ["reviewer_a"], True) and "It stopped: " in note
    assert ns.store.states(rq.KIND)["compare:1"]["status"] == "done" and "It stopped: " in ns.notifier.sent[-1].text
    ns.governor.clear_stop_all()
    compare(ns, cycle, d, "compare:2", status="running")
    assert rv.next() == ([], "0 reviews ran.", False) and fake.played == ["reviewer_a"]


def compare(ns, cycle, d, key, **row):
    """The owner's `review compare --cases 1 --models m-one m-two`, as a queued row."""
    rq.queue(ns.store, cycle.writer, [(key, d, "compare", "x", [])], RUN_AT)
    cycle.writer.append_state(rq.KIND, key, {**ns.store.states(rq.KIND)[key], "cases": 1,
                                             "models": ["m-one", "m-two"]} | row)
