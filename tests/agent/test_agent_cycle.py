from __future__ import annotations

import json
import os
import shutil
import threading
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from goldpaper.agent.budget import BudgetGovernor
from goldpaper import cli
from goldpaper.agent import cycle as cy
from goldpaper.agent.cycle import Cycle
from goldpaper.agent.fake_model import FakeCycle, FakeModel, FakeStep
from goldpaper.agent.runner import allowed_tools, run_session
from goldpaper.contracts import bytes_hash
from goldpaper.knowledge import context
from goldpaper.records import write_tools as wt
from goldpaper.timeutil import FrozenClock, parse_utc

from kfixtures import RUN_AT, WEB_URL, decide, must, objection, reasoning, shift, stage_events, view

CALL = decide("BUY", 2)

accepted = must(lambda a: a.get("status") == "accepted")

SESSIONS = ["predictor_1", "critic", "predictor_2"]


def fresh(store, at):
    """The collection at the start of the run at `at`: prices read and stored then; the clock goes back to RUN_AT."""
    store.prices(at, world_at=at)
    store.at(RUN_AT)


def events(ns, run):
    return [e.type for e in ns.store.run_events(run.run_id)]


def statuses(ns):
    return [r.status for r in ns.store.runs()]


def run_of(ns, run_id):
    return next(r for r in ns.store.runs() if r.run_id == run_id)


def reports(ns, run, producer):
    return [r.body for r in ns.store.records("report", root_run_id=run.root_run_id)
            if r.body["producer"]["name"] == producer]


def blocking_on_the_driver(draft):
    return [objection("C12", "blocking", target=draft["findings"][0]["finding_id"])]


def test_a_decided_run_drafts_is_critiqued_then_decides_in_a_fresh_session(make_cycle, scripts, reference, settings):
    fake = scripts.cycle()
    cycle, ns = make_cycle(fake, max_turns=25)
    s = replace(cycle.settings, effort="max", roles={"critic": {"model": "top-placeholder", "effort": "high"}})
    cycle.settings = s
    (old := Path(settings.packs_dir) / "sha256-old").write_text("a brief quoting news")
    os.utime(old, (t := parse_utc(RUN_AT).timestamp() - 91 * 86400, t))
    run = cycle.run()
    assert run.status == "decided" and (run.attempt, run.kind) == (1, "daily") and fake.played == SESSIONS
    assert [(x.session, x.model, x.effort, x.max_turns, x.timeout_seconds // 60) for x in cycle.specs] == [
        ("predictor_1", "example-model-id", "max", 25, 25), ("critic", "top-placeholder", "high", 25, 12),
        ("predictor_2", "example-model-id", "max", 25, 12)], "per-role models and efforts, the time budget"
    assert [x.agent_home.name for x in cycle.specs] == ["predictor", "critic", "predictor"]
    assert cycle.specs[1].allowed_tools == allowed_tools("critic") and "Skill" not in cycle.specs[1].allowed_tools
    t = events(ns, run)
    assert t[:5] == ["trigger", "precheck", "precheck", "precheck", "context"]
    stages = [(e.type, e.data.get("stage")) for e in ns.store.run_events(run.run_id) if e.actor == "write_tools"
              and e.type in ("reasoning", "report", "decision")]
    assert stages == [("reasoning", None), ("report", "draft"), ("report", None), ("report", "final"),
                      ("decision", None)]
    assert [e.data["session"] for e in ns.store.run_events(run.run_id) if e.type == "session_start"] == SESSIONS
    assert reference.stage_problems(stage_events(cycle.gateways[0].runlog), cycle.gateways[0].state.gate_run()) == []
    assert ns.governor.runs_today() == 1 and ns.notifier.kinds() == ["run"]
    st = cycle.gateways[0].state
    d = ns.store.record(st.decision_id).body
    (draft, final), (crit,) = reports(ns, run, "predictor"), reports(ns, run, "critic")
    assert d["view_ref"] == final["report_id"] and d["contested"] is False
    (lv,) = final["extensions"]["predictor/signals@1"]["levels"]   # Stage 15: a deadline, its odds, its edge
    assert (lv["deadline"], lv["reach_chance"], lv["edge"]["edge_pct"], lv["set_on"]) == ("2026-11-10", "0.3",
                                                                                         "0.37", "2026-10-27")
    assert (draft["run"]["session_id"], crit["run"]["session_id"], d["provenance"]["session_id"]) == tuple(
        f"fake-{n}-{x}-{run.run_id}" for n, x in enumerate(SESSIONS, 1)), "each session's own provenance"
    assert crit["producer"]["model"] == "top-placeholder" and run.session_id == d["provenance"]["session_id"]
    assert "- Cash: Rs 1,000,000\n- Tolas held: 0\n" in cycle.specs[0].prompt, "the portfolio before this decision"
    two = cycle.specs[2].prompt
    assert draft["report_id"] in two and crit["report_id"] in two and st.reasoning_id in two, "ids only"
    assert "(Illustrative)" not in two and "(Illustrative)" not in cycle.specs[1].prompt, "no model-written text"
    assert "Goal: build a gold holding at the best prices the evidence allows." in cycle.specs[0].prompt, "GOAL.md"
    text = ns.notifier.sent[0].text
    assert text.startswith("BUY 2 TOLAS NOW · Tue 27 Oct, 6 PM · paper\n\nDo: buy 2 tolas: 2 × (Rs 422,156 + Rs 2,000 "
                           "packing) = Rs 848,312.\nPlan: (Illustrative) Buy now while the dollar slides; buy more on "
                           "a dip if the case holds.\nAt Rs 410,000 (TT-bar sell, now Rs 422,156): we re-decide; we'd "
                           "buy 1 tola more only if (Illustrative) A move this far changes the case. Reached if world "
                           "gold falls to about $3,944 (−2.9%) with today's −0.8% premium; at today's world price the "
                           "premium would have to drop to −3.7% (this week −0.8% to −0.8%).\nWhy: (Illustrative) "
                           "World strength ")
    assert "\nACCOUNT\n  Cash          Rs 151,688\n  Gold          2 tolas (cost Rs 848,312)\n" in text, "after it"
    assert not (Path(ns.settings.data_dir) / "agent" / run.run_id).exists(), "the fresh config folders are wiped"
    assert (Path(ns.settings.packs_dir) / st.brief_hash.split(":")[1]).is_file() and not old.exists()


def test_the_archive_keeps_each_session_and_quoted_news_only_as_ids(make_cycle, scripts, agent):
    cycle, ns = make_cycle(scripts.cycle())
    run = cycle.run()
    folder = Path(ns.settings.runs_dir) / run.run_id
    assert sorted(p.name for p in folder.iterdir()) == ["1-predictor_1", "2-critic", "3-predictor_2", "events.jsonl",
                                                        "manifest.json", "run.json"]
    for n, name in enumerate(SESSIONS, 1):
        sub = folder / f"{n}-{name}"
        assert sorted(p.name for p in sub.iterdir()) == ["brief.txt", "calls.jsonl", "manifest.json", "policy.json",
                                                         "receipts.jsonl", "session.json", "transcript.jsonl"]
        assert (sub / "brief.txt").read_text() == cycle.specs[n - 1].prompt
        assert json.loads((sub / "policy.json").read_text())["session"] == name
        sums = json.loads((sub / "manifest.json").read_text())
        assert all(bytes_hash((sub / f).read_bytes()) == h for f, h in sums.items())
    everything = "\n".join(p.read_text() for p in folder.rglob("*") if p.is_file())
    assert agent.INJECTION not in everything and agent.NEWS_TITLE not in everything
    assert agent.FAKE_TOKEN not in everything + json.dumps([e.data for e in ns.store.run_events(run.run_id)])
    assert "[quoted news cut: " in (folder / "1-predictor_1" / "calls.jsonl").read_text()
    top = json.loads((folder / "manifest.json").read_text())
    assert sorted(top) == ["1-predictor_1/manifest.json", "2-critic/manifest.json", "3-predictor_2/manifest.json",
                           "events.jsonl", "run.json"]
    assert all(bytes_hash((folder / f).read_bytes()) == h for f, h in top.items())
    assert json.loads((folder / "run.json").read_text())["status"] == "decided"


def test_an_archive_failure_is_alerted(make_cycle, scripts):
    cycle, ns = make_cycle(scripts.cycle())
    shutil.rmtree(ns.settings.runs_dir)
    Path(ns.settings.runs_dir).write_text("not a folder")
    run = cycle.run()
    assert run.status == "decided"
    assert [m.dedupe_key for m in ns.notifier.sent if m.kind == "alert"] == ["archive-failed"] * 4


def test_round_2_when_a_blocking_objection_is_rejected_then_the_decision(make_cycle, scripts, reference):
    p2 = scripts.predictor_2(verdicts={"C12": "reject"}, decide_too=False)
    fake = FakeCycle(predictor_1=FakeModel(scripts.predictor_1()),
                     critic=[FakeModel(scripts.critic(blocking_on_the_driver)), FakeModel(scripts.critic())],
                     predictor_2=[FakeModel(p2), FakeModel(scripts.predictor_2())])
    cycle, ns = make_cycle(fake)
    run = cycle.run()
    assert run.status == "decided" and fake.played == SESSIONS + ["critic", "predictor_2"]
    assert [x.timeout_seconds // 60 for x in cycle.specs] == [25, 12, 12, 8, 8], "round 2: 16 minutes, half each"
    views = reports(ns, run, "predictor")
    assert [(v["opinion_stage"], v["extensions"][wt.SIGNALS]["round2"]) for v in views] == [
        ("draft", False), ("final", True), ("final", False)]
    assert [c["extensions"][wt.CHECKLIST]["round"] for c in reports(ns, run, "critic")] == [1, 2]
    assert "Round 2" in cycle.specs[3].prompt and "ROUND_TWO" in json.dumps(cycle.gateways[2].calls[-1]["answer"])
    st = cycle.gateways[0].state
    assert reference.stage_problems(stage_events(cycle.gateways[0].runlog), st.gate_run()) == []
    assert ns.store.record(st.decision_id).body["view_ref"] == views[-1]["report_id"]


def news_id(st):
    return next(i for i in st.read_ids if i.startswith("nws_"))


@pytest.mark.parametrize("error_class", ["crash", None])
def test_a_round_2_critic_that_writes_nothing_cuts_round_2_and_the_final_is_written_again(make_cycle, scripts,
                                                                                         reference, error_class):
    """The cut strikes the rejected blocking objection's driver with its evidence; session 2's decisions refused
    after ROUND_TWO leave the next session its own resends."""
    p2 = scripts.predictor_2(verdicts={"C12": "reject"}, decide_too=False) + [FakeStep("write_decision", CALL)] * 3

    def final(st, evidence):
        return view("final", tolas=2, evidence=evidence(st), answers=[
            dict(a, evidence=evidence(st)) for a in scripts.answers(st, {"C12": "reject"})])
    p3 = [FakeStep("write_view", lambda st: final(st, lambda st: [WEB_URL]),
                   expect=lambda a: "is struck" in json.dumps(a) or {}["not struck"]),
          FakeStep("read_news", lambda st: {"item_id": news_id(st)}),
          FakeStep("write_view", lambda st: final(st, lambda st: [news_id(st)]), expect=accepted),
          FakeStep("write_decision", CALL, expect=accepted)]
    fake = FakeCycle(predictor_1=FakeModel(scripts.predictor_1()),
                     critic=[FakeModel(scripts.critic(blocking_on_the_driver)), FakeModel([], error_class=error_class)],
                     predictor_2=[FakeModel(p2), FakeModel(p3)])
    cycle, ns = make_cycle(fake)
    run = cycle.run()
    assert run.status == "decided" and fake.played == SESSIONS + ["critic", "predictor_2"], run.reason
    assert [c["answer_code"] for c in cycle.gateways[2].calls[-3:]] == ["LLM_OUTPUT_INVALID"] * 3
    views = reports(ns, run, "predictor")
    driver = views[0]["findings"][0]["finding_id"]
    assert [(v["opinion_stage"], v["extensions"][wt.SIGNALS]["round2"], v["extensions"][wt.SIGNALS]["struck"])
            for v in views] == [("draft", False, []), ("final", True, []), ("final", False, [driver, WEB_URL])]
    assert "round 2 was cut" in cycle.specs[4].prompt and len(reports(ns, run, "critic")) == 1
    st = cycle.gateways[0].state
    assert reference.stage_problems(stage_events(cycle.gateways[0].runlog), st.gate_run(), cap=1) == []


@pytest.mark.parametrize("why", ["degrade", "time"])
def test_no_round_2_in_degrade_mode_or_when_time_is_short_the_target_is_struck(make_cycle, scripts, day, why):
    """A rejected blocking objection at the cap strikes its target: the final may not cite it. Round 2 is cut first:
    in degrade mode (60% weekly use), or when less than session 2 plus 20 minutes is left of the cap."""
    p1 = scripts.predictor_1()
    if why == "time":   # session 1 and the critic take 34 minutes: 31 are left of the 65 after the collection
        p1.append(FakeStep("WebSearch", {"query": "gold"}, response={"query": "gold", "results": []},
                           expect=lambda a: day.clock.advance(minutes=22)))
    critic = scripts.critic(lambda draft: [objection("C1", "blocking", target=WEB_URL)])
    critic.insert(0, FakeStep("WebSearch", {"query": "gold"}, response={"query": "gold", "results": []},
                              expect=lambda a: day.clock.advance(minutes=12)))

    def final(st, evidence):
        return view("final", tolas=2, evidence=evidence(st), answers=[
            dict(a, evidence=evidence(st)) for a in scripts.answers(st, {"C1": "reject"})])
    p2 = [FakeStep("write_view", lambda st: final(st, lambda st: [WEB_URL]),
                   expect=lambda a: "is struck" in json.dumps(a) or {}["not struck"]),
          FakeStep("read_news", lambda st: {"item_id": news_id(st)}),
          FakeStep("write_view", lambda st: final(st, lambda st: [news_id(st)]), expect=accepted),
          FakeStep("write_decision", decide("BUY", 2), expect=accepted)]
    fake = FakeCycle(predictor_1=FakeModel(p1), critic=FakeModel(critic), predictor_2=FakeModel(p2))
    cycle, ns = make_cycle(fake)
    if why == "degrade":
        day.writer.append_state("budget", "usage", {"windows": {"seven_day": {
            "status": "allowed_warning", "utilization": 0.65, "resets_at": "2026-10-30T00:00:00Z",
            "seen_at": RUN_AT}}})
    run = cycle.run()
    assert run.status == "decided" and fake.played == SESSIONS and cycle.gateways[0].state.critique_cap == 1
    final_view = reports(ns, run, "predictor")[-1]["extensions"][wt.SIGNALS]
    assert (final_view["round2"], final_view["struck"]) == (False, [WEB_URL])


def test_a_rejected_major_objection_tags_the_decision_contested(make_cycle, scripts):
    fake = FakeCycle(predictor_1=FakeModel(scripts.predictor_1()),
                     critic=FakeModel(scripts.critic(lambda draft: [objection("C6", "major")])),
                     predictor_2=FakeModel(scripts.predictor_2(verdicts={"C6": "reject"})))
    cycle, ns = make_cycle(fake)
    run = cycle.run()
    assert run.status == "decided" and fake.played == SESSIONS, "a major objection never sends it back"
    assert ns.store.record(cycle.gateways[0].state.decision_id).body["contested"] is True
    assert ns.notifier.sent[0].text.endswith("; rejected: selling after a quick rise (major). Paper test, not advice.")


def test_a_changed_trade_goes_back_to_the_critic(make_cycle, scripts):
    hold = decide("HOLD")
    fake = FakeCycle(predictor_1=FakeModel(scripts.predictor_1()), critic=FakeModel(scripts.critic()),
                     predictor_2=[FakeModel(scripts.predictor_2(hold, decide_too=False)),
                                  FakeModel(scripts.predictor_2(hold))])
    cycle, ns = make_cycle(fake)
    run = cycle.run()
    assert run.status == "decided" and fake.played == SESSIONS + ["critic", "predictor_2"]
    assert ns.store.record(cycle.gateways[0].state.decision_id).body["action"] == "HOLD"


@pytest.mark.parametrize("broken, why", [
    ("predictor_1", "The predictor session ended without its draft view."),
    ("critic", "The critic session ended without a critique."),
    ("predictor_2", "The predictor session ended without a decision.")])
def test_a_session_without_its_write_ends_the_run(make_cycle, scripts, broken, why):
    fake = scripts.cycle()
    fake.sessions[broken] = [FakeModel([FakeStep("ask", {"producer": "prices"})])]
    cycle, ns = make_cycle(fake)
    run = cycle.run()
    assert (run.status, run.reason) == ("no_decision_agent", why) and fake.played[-1] == broken
    assert ns.notifier.kinds() == ["no_decision"]


def test_a_slot_the_owner_skipped_is_recorded_as_skipped(make_cycle, day):
    day.writer.append_state("schedule", "skip", {"slot": "2026-10-27T13:00:00Z", "at": "2026-10-27T10:00:00Z"})
    cycle, ns = make_cycle(FakeCycle())
    run = cycle.run()
    assert (run.status, run.reason, run.scheduled_for) == ("skipped_owner", "Skipped by the owner from the dashboard.",
                                                           "2026-10-27T13:00:00Z")
    assert cycle.run().run_id == run.run_id and ns.notifier.sent == [], "once, and no email: the owner asked"


def test_a_slot_while_the_owner_paused_the_runs_is_skipped_without_an_email(make_cycle, day):
    day.writer.append_state("budget", "stop_all", {"active": True, "error_class": "owner",
                                                   "since": "2026-10-27T10:00:00Z", "reason": "Paused by you."})
    cycle, ns = make_cycle(FakeCycle())
    run = cycle.run()
    assert (run.status, run.reason) == ("skipped_owner", "Runs are paused (you paused them on 27 Oct 2026, 15:00 PKT).")
    assert ns.notifier.sent == [] and cli.RUN_EXIT[run.status] == cli.SKIPPED, "no fault: no email, no OnFailure"


def test_two_runs_a_day_one_per_slot_and_holidays_skipped(make_cycle, scripts, day):
    day.clock.set("2026-11-01T07:00:00Z")                                # Sunday 1 Nov 2026, 12:00 PKT
    cycle, ns = make_cycle(FakeCycle())
    skipped = cycle.run()
    assert skipped.status == "skipped_holiday" and skipped.scheduled_for == "2026-11-01T07:00:00Z"
    assert ns.notifier.sent == [] and cycle.run().run_id == skipped.run_id
    runs = []
    for slot, call in (("2026-10-28T07:00:00Z", decide("BUY", 2)), ("2026-10-28T13:00:00Z", decide("HOLD"))):
        cycle.backend = scripts.cycle(call)                              # Wed 12:00 and 18:00 PKT
        fresh(day, slot)
        day.clock.set(shift(slot, minutes=4))
        runs.append(cycle.run())
        assert runs[-1].status == "decided" and runs[-1].scheduled_for == slot and cycle.run() == runs[-1]
    day.clock.set("2026-10-28T18:59:00Z")                                # a stray start at 23:59 PKT: the same slot
    assert cycle.run() == runs[-1] and cycle.backend.played == SESSIONS and ns.governor.runs_today() == 2
    assert [m.dedupe_key for m in ns.notifier.sent] == [f"run:{r.scheduled_for}" for r in runs]
    day.clock.set("2026-10-29T06:00:00Z")                                # 11:00 PKT: still Wednesday's 18:00 slot
    assert cycle.run() == runs[-1]


@pytest.mark.parametrize("change, environ, words", [
    ({}, {"ANTHROPIC_API_KEY": "nope-k"}, "ANTHROPIC_API_KEY"),
    ({"model": None, "roles": {"predictor": {"model": "p-placeholder"}}}, {}, "No model is configured for the critic"),
])
def test_preflight_refusal_aborts_and_alerts_without_a_session(make_cycle, agent, change, environ, words):
    fake = FakeCycle()
    cycle, ns = make_cycle(fake, environ={"CLAUDE_CODE_OAUTH_TOKEN": agent.FAKE_TOKEN} | environ)
    cycle.settings = replace(cycle.settings, **change)
    run = cycle.run()
    assert run.status == "aborted" and words in run.reason and fake.played == []
    assert "nope-k" not in json.dumps([e.data for e in ns.store.run_events(run.run_id)])
    assert [m.dedupe_key for m in ns.notifier.sent] == ["agent-preflight"] and ns.governor.runs_today() == 0
    assert make_cycle(FakeCycle(), euid=0)[0].run().status == "aborted", "root is refused"


def test_a_broken_record_chain_pauses_new_decisions(make_cycle, day):
    day.writer.append_state("chain", "verify", {"ok": False, "checked": 10})
    cycle, ns = make_cycle(FakeCycle())
    run = cycle.run()
    assert run.status == "aborted" and "chain" in run.reason and ns.notifier.sent[0].dedupe_key == "chain-paused"


def test_prices_this_runs_collection_did_not_read_mean_no_decision_data(make_cycle, day):
    day.clock.set("2026-10-28T07:05:00Z")          # Wed 12:05 PKT: the last TT-bar reading is Tuesday's 18:00
    fake = FakeCycle()
    cycle, ns = make_cycle(fake)
    run = cycle.run()
    assert run.status == "no_decision_data" and "not read by this run's collection" in run.reason
    assert fake.played == [] and ns.notifier.kinds() == ["no_decision"]


def test_the_budget_weekly_use_and_a_usage_limit_skip_the_run_without_waiting(make_cycle, scripts, day):
    day.writer.append_state("budget", "usage", {"windows": {"seven_day": {
        "status": "allowed_warning", "utilization": 0.9, "resets_at": "2026-10-30T00:00:00Z"}}})
    cycle, ns = make_cycle(FakeCycle())
    run = cycle.run()
    assert run.status == "no_decision_budget" and "90%" in run.reason and ns.sleeps == []
    day.writer.append_state("budget", "usage", {"windows": {}})
    day.writer.append_state("budget", "limit", {"active": True, "until": "2026-10-28T07:40:00Z", "reason": "x",
                                                "set_at": "2026-10-28T06:00:00Z"})
    cycle.backend = fake = scripts.cycle()
    for slot in ("2026-10-28T07:00:00Z", "2026-10-28T13:00:00Z"):       # the limit resets at 12:40 PKT
        fresh(day, slot)
        day.clock.set(slot)
        run = cycle.run()
    assert statuses(ns) == ["no_decision_budget", "no_decision_budget", "decided"]
    assert ns.sleeps == [] and fake.played == SESSIONS and ns.notifier.kinds() == ["no_decision", "no_decision", "run"]


def test_our_own_usage_count_degrades_then_skips_with_no_plan_reading(make_cycle, scripts, day):
    """Each session reports its cost estimate per model; against a weekly budget of $10 for the model, $2.50 a session
    is 75% after one run (degrade: one critique), 150% after two (skipped). No RateLimitEvent ever arrives."""
    def costed(call):
        fake = scripts.cycle(call)
        for models in fake.sessions.values():
            models[0].cost_usd = 2.5
        return fake
    cycle, ns = make_cycle(costed(decide("BUY", 2)), weekly_budget={"example-model-id": Decimal("10")})
    assert cycle.run().status == "decided" and ns.governor.week_use() == {"example-model-id": 7.5}
    assert ns.store.state("budget", "usage") is None, "no plan reading at all"
    assert ns.governor.allow().degrade and ns.governor.weekly_utilization_pct() == 75
    fresh(day, "2026-10-28T07:00:00Z")
    day.clock.set("2026-10-28T07:00:00Z")
    cycle.backend = costed(decide("HOLD"))
    assert cycle.run().status == "decided" and cycle.gateways[0].state.critique_cap == 1
    fresh(day, "2026-10-28T13:00:00Z")
    day.clock.set("2026-10-28T13:00:00Z")
    run = cycle.run()
    assert run.status == "no_decision_budget" and "150%" in run.reason
    day.clock.set("2026-11-03T14:00:00Z")                   # a week later the first run's use has rolled off
    assert ns.governor.week_use() == {"example-model-id": 7.5}


class BrokenReads(FakeModel):
    """A session whose every ask fails inside the system (a store hiccup)."""

    async def run_session(self, spec, gateway):
        gateway.readers.ask = lambda *a, **k: {}["store hiccup"]
        return await super().run_session(spec, gateway)


def retry_later(cycle, day, minutes=30):
    """The unit starts the run again 30 min after a failed first attempt (exit 75)."""
    day.clock.advance(minutes=minutes)
    return cycle.run()


ASK = [FakeStep("ask", {"producer": "prices"})]


@pytest.mark.parametrize("where, first", [
    ("predictor_1", FakeModel(ASK, error_class="crash")),
    ("predictor_1", FakeModel(ASK, error_class="overloaded", resets_at="2026-10-30T00:00:00Z")),  # a weekly reset
    ("predictor_1", BrokenReads(ASK)),
    ("critic", FakeModel([], error_class="hang")),
    ("predictor_2", FakeModel([], error_class="crash"))])
def test_a_failed_first_attempt_is_retried_once_with_every_session_again(make_cycle, scripts, day, monkeypatch,
                                                                         where, first):
    fake = scripts.cycle()
    fake.sessions[where].insert(0, first)
    cycle, ns = make_cycle(fake)
    seconds = []   # the session's timeout in seconds, cut to 1 so a hung session ends at once

    def short(backend, spec, gateway):
        seconds.append(spec.timeout_seconds)
        return run_session(backend, replace(spec, timeout_seconds=1), gateway)
    monkeypatch.setattr(cy, "run_session", short)
    worker = threading.Thread(target=lambda: setattr(ns, "failed", cycle.run()), daemon=True)
    worker.start()
    worker.join(10)
    assert not worker.is_alive(), "the session timeout ends a hung session"
    assert seconds[0] == 25 * 60, "session 1's part of the time budget"
    failed = ns.failed
    assert (failed.status, failed.attempt, ns.notifier.kinds(), ns.sleeps) == ("failed", 1, [], [])
    run = retry_later(cycle, day)
    assert run.status == "decided" and (run.attempt, run.kind, run.scheduled_for) == (2, "daily", RUN_AT)
    assert run.root_run_id != failed.root_run_id, "a retry never shares a root"
    assert fake.played[-3:] == SESSIONS and ns.governor.runs_today() == 1, "a retry is not counted"
    assert ns.notifier.kinds() == ["run"] and retry_later(cycle, day) == run


def test_two_failed_attempts_end_the_run_with_a_message_and_an_alert(make_cycle, day):
    fake = FakeCycle(predictor_1=[FakeModel([], error_class="crash"), FakeModel([], error_class="crash")])
    cycle, ns = make_cycle(fake)
    assert cycle.run().attempt == 1
    run = retry_later(cycle, day)
    assert run.status == "failed" and run.attempt == 2 and "No retry is left" in run.reason
    assert ns.notifier.kinds() == ["no_decision", "alert"] and "run: no decision (failed)." in ns.notifier.sent[0].text
    assert retry_later(cycle, day) == run and len(fake.played) == 2   # no third attempt


@pytest.mark.parametrize("resets_at,words", [("2026-10-27T16:30:00Z", "until 27 Oct 2026, 21:30 PKT"),
                                             (None, "Claude usage limit reached; this run is skipped")])
def test_a_usage_limit_hit_in_a_session_ends_the_run_with_no_retry(make_cycle, scripts, day, resets_at, words):
    fake = scripts.cycle()
    fake.sessions["critic"] = [FakeModel(ASK, error_class="rate_limit", resets_at=resets_at)]
    cycle, ns = make_cycle(fake)
    run = cycle.run()
    assert run.status == "no_decision_budget" and words in run.reason and ns.notifier.kinds() == ["no_decision"]
    assert ns.notifier.sent[0].text.startswith("NO DECISION · Tue 27 Oct, 6 PM · usage budget\n\n"
                                               "Tue 27 Oct 2026, 18:00 run: no decision (usage budget).")
    assert ns.sleeps == [] and retry_later(cycle, day) == run and fake.played == ["predictor_1", "critic"]


def test_a_login_error_stops_all_runs_until_cleared(make_cycle, scripts, day):
    fake = FakeCycle(predictor_1=FakeModel([], error_class="auth"))
    cycle, ns = make_cycle(fake)
    run = cycle.run()
    assert run.status == "aborted" and "setup-token" in run.reason and ns.notifier.kinds() == ["alert"]
    for d in ("2026-10-28", "2026-10-29"):
        fresh(day, f"{d}T13:00:00Z")
    day.clock.set("2026-10-28T13:00:00Z")
    assert cycle.run().status == "aborted" and fake.played == ["predictor_1"], "still stopped on Wednesday"
    ns.governor.clear_stop_all("token renewed")
    day.clock.set("2026-10-29T13:00:00Z")
    cycle.backend = scripts.cycle()
    assert cycle.run().status == "decided"


def test_a_startup_mismatch_in_any_session_ends_the_run_before_any_tool(make_cycle, scripts):
    fake = scripts.cycle()
    fake.sessions["critic"] = [FakeModel(ASK, init={"tools": list(allowed_tools("critic")) + ["Bash"],
                                                    "apiKeySource": "ANTHROPIC_API_KEY"})]
    cycle, ns = make_cycle(fake)
    run = cycle.run()
    assert run.status == "aborted" and cycle.gateways[1].calls == []
    start = [e for e in ns.store.run_events(run.run_id) if e.type == "session_start"][-1]
    assert start.data["startup_ok"] is False and {p["field"] for p in start.data["problems"]} == {"tools",
                                                                                                  "apiKeySource"}
    assert ns.notifier.kinds() == ["alert"] and ns.governor.stop_all_in_force()["error_class"] == "startup_check"


def test_three_blocked_tools_end_the_session_no_decision_agent(make_cycle):
    cycle, ns = make_cycle(FakeCycle(predictor_1=FakeModel([
        FakeStep("Bash", {"command": "ls"}), FakeStep("Read", {"file_path": "/etc"}),
        FakeStep("Write", {"file_path": "x"}), FakeStep("ask", {"producer": "x"})])))
    run = cycle.run()
    assert run.status == "no_decision_agent" and "3 blocked" in run.reason and cycle.gateways[0].calls == []
    assert [e.data["tool"] for e in ns.store.run_events(run.run_id) if e.type == "refusal"] == ["Bash", "Read",
                                                                                               "Write"]
    assert ns.notifier.kinds() == ["alert", "no_decision"]


@pytest.mark.parametrize("steps, why", [
    ([FakeStep("write_reasoning", reasoning)] + [FakeStep("write_view", view(tolas=3))] * 3,
     "two resends (write_view)"),   # more than the cash
    ([FakeStep("write_reasoning", lambda st: reasoning(st, directions=("up", "flat", "up")))] * 3,
     "two resends (write_reasoning)"),   # no down scenario
])
def test_no_decision_agent_after_two_resends(make_cycle, steps, why):
    cycle, ns = make_cycle(FakeCycle(predictor_1=FakeModel(steps)))
    run = cycle.run()
    assert run.status == "no_decision_agent" and why in run.reason and ns.notifier.kinds() == ["no_decision"]


def test_the_final_gets_its_own_two_resends_after_the_draft_used_them(make_cycle, scripts):
    p1 = scripts.predictor_1()
    p1[-1:-1] = [FakeStep("write_view", view(tolas=3))] * 2       # two refused drafts, then the good one
    fake = scripts.cycle()
    fake.sessions["predictor_1"] = [FakeModel(p1)]
    fake.sessions["predictor_2"][0].steps.insert(1, FakeStep("write_view", lambda st: view("final", tolas=3)))
    cycle, ns = make_cycle(fake)
    assert cycle.run().status == "decided"


@pytest.mark.parametrize("where", ["data_gate", "build_brief", "critic_brief"])   # a store read error around a session
def test_an_internal_error_before_or_around_a_session_is_recorded_and_retried(make_cycle, scripts, day, monkeypatch,
                                                                              where):
    real = getattr(context, where)
    monkeypatch.setattr(context, where, lambda *a, **k: {}["boom"])
    cycle, ns = make_cycle(scripts.cycle())
    run = cycle.run()
    assert (run.status, run.attempt) == ("failed", 1) and "KeyError" in run.reason
    assert ns.notifier.sent[-1].dedupe_key == "agent-internal"
    assert (Path(ns.settings.runs_dir) / run.run_id / "run.json").is_file()
    error = next(e.data for e in ns.store.run_events(run.run_id) if e.type == "error")
    assert error["at"].startswith("agent/cycle.py:") and error["path"] is None
    monkeypatch.setattr(context, where, real)
    assert (retry_later(cycle, day).status, cycle.run().attempt) == ("decided", 2)


def test_a_permission_error_names_its_file_and_the_traceback_goes_to_stderr(make_cycle, scripts, monkeypatch, capsys):
    def denied(*a, **k):
        raise PermissionError(13, "Permission denied", "/var/lib/goldpaper/x")
    monkeypatch.setattr(context, "data_gate", denied)
    cycle, ns = make_cycle(scripts.cycle())
    run = cycle.run()
    error = next(e.data for e in ns.store.run_events(run.run_id) if e.type == "error")
    assert (run.status, error["error"], error["path"]) == ("failed", "PermissionError", "/var/lib/goldpaper/x")
    assert error["at"].startswith("agent/cycle.py:") and "PermissionError" in capsys.readouterr().err

def test_a_failing_notifier_never_breaks_the_run(make_cycle, scripts):
    cycle, ns = make_cycle(scripts.cycle())
    ns.notifier.send = lambda msg: {}["outbox full"]
    run = cycle.run()
    assert run.status == "decided" and any(e.type == "error" and e.actor == "notifier"
                                           for e in ns.store.run_events(run.run_id))


def test_a_failure_after_the_decision_is_stored_still_decides_the_run(make_cycle, scripts):
    cycle, ns = make_cycle(scripts.cycle())
    real, calls = ns.governor.record_result, []
    ns.governor.record_result = lambda r: real(r) if len(calls.append(r) or calls) < 3 else {}["writer socket hiccup"]
    run = cycle.run()
    assert run.status == "decided" and "wrap-up" in run.reason and ns.notifier.kinds() == ["alert", "run"]
    assert (Path(ns.settings.runs_dir) / run.run_id / "3-predictor_2" / "transcript.jsonl").is_file(), \
        "archived before the wrap-up"
    ns.governor.record_result = real
    assert cycle.run() == run and len(ns.store.records("decision")) == 1


def test_a_stored_decision_blocks_a_retry_and_a_run_left_started_is_closed(make_cycle, scripts, day):
    fake = scripts.cycle()
    cycle, ns = make_cycle(fake)
    first = cycle.run()
    day.writer.append_run(replace(first, status="failed", reason="hand-made"))
    day.clock.advance(minutes=40)
    assert cycle.run().run_id == first.run_id, "a stored decision is never followed by a session"
    day.writer.append_run(replace(first, status="started", reason=None, finished_at=None))
    assert cycle.run().status == "decided" and run_of(ns, first.run_id).status == "decided"
    assert fake.played == SESSIONS and len(ns.store.records("decision")) == 1
    late = ns.notifier.sent[-1]
    assert late.kind == "run" and "\nNext few days: more likely up (50%)" in late.text, \
        "the late message still shows the view"


def test_a_run_left_started_without_a_decision_is_closed_and_the_retry_rule_applies(make_cycle, scripts, day):
    cycle, ns = make_cycle(scripts.cycle())
    noon = cycle._new_run("2026-10-27T07:00:00Z", 2, parse_utc("2026-10-27T07:30:00Z"))
    stuck = cycle._new_run(RUN_AT, 1, day.clock.now())
    day.writer.append_run(noon)                     # the 12:00 retry died (OOM, timeout): no retry is left
    day.writer.append_run(stuck)                    # the 18:00 process died mid-run (OOM, timeout): restarted later
    day.clock.set("2026-10-27T13:40:00Z")
    run = cycle.run()
    assert run.status == "decided" and (run.attempt, run.kind, run.scheduled_for) == (2, "daily", RUN_AT)
    for r in (noon, stuck):
        closed = run_of(ns, r.run_id)
        assert closed.status == "failed" and "stopped without finishing" in closed.reason
    assert [m.dedupe_key for m in ns.notifier.sent] == ["agent-crashed", "no_decision:2026-10-27T07:00:00Z",
                                                        "agent-crashed", f"run:{RUN_AT}"]
    assert ns.notifier.sent[1].text.startswith("NO DECISION · Tue 27 Oct, 12 PM · failed\n\n"
                                               "Tue 27 Oct 2026, 12:00 run: no decision (failed).\nWhy: The runner")


class SubSecondClock(FrozenClock):
    """A frozen clock with a fraction of a second, like the system clock."""

    def precise_now(self) -> datetime:
        return self.now() + timedelta(seconds=0.3)


def test_the_cycle_waits_out_the_cutoff_second_before_reading(make_cycle, day, monkeypatch):
    cycle, ns = make_cycle(FakeCycle(predictor_1=FakeModel([])))
    assert cycle.run().status == "no_decision_agent" and ns.sleeps == [], "a test clock never waits"
    clock, order = SubSecondClock("2026-10-28T13:00:00Z"), []
    fresh(day, "2026-10-28T13:00:00Z")
    gate, append = context.data_gate, day.writer.append_run_event
    monkeypatch.setattr(context, "data_gate", lambda *a, **k: order.append("read") or gate(*a, **k))
    monkeypatch.setattr(day.writer, "append_run_event", lambda e: order.append(f"event:{e.type}") or append(e))
    c2 = Cycle(settings=ns.settings, clock=clock, backend=FakeCycle(predictor_1=FakeModel([])),
               environ=cycle.environ, store=day.reader, writer=day.writer, registries=day.registries,
               calendar=day.calendar, notifier=ns.notifier, euid=cycle.euid,
               sleep=lambda s: order.append(f"sleep:{s:.2f}") or clock.advance(seconds=s),
               governor=BudgetGovernor(store=day.reader, writer=day.writer, rules=ns.settings.rules, clock=clock))
    assert c2.run().as_of == "2026-10-28T13:00:00Z"
    # 1 s past the cutoff second, minus the 0.3 s already gone, plus 50 ms; then a writer round trip; then reads
    assert order[0] == "sleep:0.75" and order[1] == "event:trigger" and order.index("read") > 1
