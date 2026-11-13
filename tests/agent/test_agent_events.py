"""Event runs (plan §2c): one from the hourly check's trigger decides in its own slot beside the 18:00 decision, with
one critique, the trigger in its brief, snapshot and email, and never a retry; the light run waits for 19:00 on a US
release day; the quick check is one turn with no tools."""
from __future__ import annotations

from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

from goldpaper.agent import runner
from goldpaper.agent.fake_model import FakeModel
from goldpaper.config import EXAMPLE_MODEL_ID
from goldpaper.decision import ledger, scoreboard
from goldpaper.types import Cutoff, RunState

from kfixtures import RUN_AT, decide, shift

TRIGGER = {"at": RUN_AT, "items": [{"kind": "move", "text": "The TT-bar buy moved +2.15% since the 27 Oct 2026, 12:00 "
                                                            "PKT run's cutoff: Rs 420,956 to Rs 430,000.", "ids": []}]}


def test_an_event_run_decides_in_its_own_slot_with_one_critique(make_cycle, scripts, day, monkeypatch):
    day.clock.set(shift(RUN_AT, minutes=1))
    cycle, ns = make_cycle(scripts.cycle())
    assert cycle.run().status == "decided"                               # the 18:00 run's decision
    day.writer.append_state("event", "check", {"pending": TRIGGER})
    day.clock.set(shift(RUN_AT, minutes=3))
    event, ns = make_cycle(scripts.cycle(decide("SELL", 1)))
    event.kind, event.trigger = "event", TRIGGER
    skill = "days, final: mean Brier 0.380, log score -0.693 (1 scored); skill over the base rate n/a"
    monkeypatch.setattr(scoreboard, "compute", lambda *a: {"score": skill, "weekly": []})
    run = event.run()
    assert (run.kind, run.status, run.scheduled_for) == ("event", "decided", shift(RUN_AT, minutes=-2)), run.reason
    state = event.gateways[0].state
    decision = ns.store.record(state.decision_id).body
    assert decision["slot"] == "event" and ns.store.record(decision["snapshot_ref"]).body["trigger"] == TRIGGER
    assert state.critique_cap == 1 and [s.session for s in event.specs] == ["predictor_1", "critic", "predictor_2"]
    assert "This is an event run, started by the hourly check" in event.specs[0].prompt
    assert TRIGGER["items"][0]["text"] in event.specs[0].prompt
    (msg,) = ns.notifier.sent
    assert msg.text.startswith("EVENT · SELL 1 TOLA · Tue 27 Oct, 6:03 PM · paper\n\nStarted by the hourly check: "
                               f"{TRIGGER['items'][0]['text']}\nDo: sell 1 tola at Rs 420,956 = Rs 420,956.\n")
    assert f"\n\nScore: {skill}\n\n---\nPrices: " in msg.text, "the scoreboard's skill line, once views are scored"
    assert day.reader.state("event", "check")["pending"] is None and ns.governor.runs_today() == 2


def test_an_event_run_is_never_retried(make_cycle, scripts, day):
    fake = scripts.cycle()
    fake.sessions["predictor_1"] = [FakeModel([], error_class="crash")]
    cycle, ns = make_cycle(fake)
    cycle.kind, cycle.trigger = "event", TRIGGER
    run = cycle.run()
    assert run.status == "failed" and run.reason.endswith("No retry is left for this run.")
    assert ns.notifier.kinds() == ["no_decision", "alert"]


WOKE = {"at": RUN_AT, "items": [{"kind": "wake_up", "text": "It is past 27 Oct 2026, 17:00 PKT; set at 27 Oct 2026, "
                                                         "12:00 PKT", "ids": [],
                                  "reason": "(Illustrative) The SBP decides at 17:00.",
                                  "why_another": "(Illustrative) The 14:00 run found the rupee still sliding; the "
                                                 "board will have moved by 18:00."}]}


def test_a_fired_wake_up_starts_an_event_run_whose_brief_and_email_say_why(make_cycle, scripts, day):
    """The brief shows what fired, code's text; the reason and the case for another run, model text, only the email."""
    day.writer.append_state("event", "check", {"pending": WOKE})
    day.clock.set(shift(RUN_AT, minutes=3))
    event, ns = make_cycle(scripts.cycle(decide("HOLD", None)))
    event.kind, event.trigger = "event", WOKE
    assert event.run().status == "decided"
    item = WOKE["items"][0]
    assert item["text"] in event.specs[0].prompt and not [x for x in ("SBP", "sliding") if x in event.specs[0].prompt]
    (msg,) = ns.notifier.sent
    assert (f"\n\nWoken by: {item['text']} because (Illustrative) The SBP decides at 17:00. Why another run today: "
            f"{item['why_another']}\nDo: ") in msg.text


def test_two_event_runs_on_one_day_both_decide_and_the_ledger_holds_both(make_cycle, scripts, day):
    """Each event run decides once in its own root; the day is no single slot for them."""
    for minutes, action in ((3, decide("BUY", 1)), (63, decide("SELL", 1))):
        woke = dict(WOKE, at=shift(RUN_AT, minutes=minutes - 3))
        day.prices(shift(RUN_AT, minutes=minutes - 5), world_at=shift(RUN_AT, minutes=minutes - 5))
        day.fetches(shift(RUN_AT, minutes=minutes - 5))
        day.writer.append_state("event", "check", {"pending": woke})
        day.clock.set(shift(RUN_AT, minutes=minutes))
        event, ns = make_cycle(scripts.cycle(action))
        event.kind, event.trigger = "event", woke
        run = event.run()
        assert run.status == "decided", run.reason
    st = RunState(cutoff=Cutoff(run_id=run.run_id, root_run_id=run.root_run_id, mode="live",
                                as_of=shift(RUN_AT, hours=2), slot=shift(RUN_AT, hours=2)))
    assert [(d.body["slot"], d.body["action"]) for d in ledger.decisions(ns.store, st.cutoff)] == [
        ("event", "BUY"), ("event", "SELL")]
    assert ledger.book_of(ledger.decisions(ns.store, st.cutoff), ns.settings.rules).tolas == 0


def test_the_light_run_waits_for_19_00_on_a_us_release_day_and_19_00_is_idle_otherwise(make_cycle, scripts, day):
    cycle, ns = make_cycle(scripts.cycle())
    day.clock.set("2026-11-10T13:00:00Z")                                # Tue 10 Nov, 18:00 PKT: CPI at 18:30
    held = cycle.run()
    assert (held.status, held.scheduled_for) == ("not_due", "2026-11-10T14:00:00Z") and "19:00 PKT" in held.reason
    assert ns.store.runs(since="2026-11-10T00:00:00Z") == [], "nothing is stored"
    day.clock.set("2026-11-11T14:00:00Z")                                # Wed 11 Nov, 19:00 PKT: no release
    late = cycle.run()
    assert late.status == "not_due" and "a late first start is skipped" in late.reason


def test_the_quick_check_is_one_turn_with_no_tools(tmp_path, agent):
    seen = {}

    async def stream(*, prompt, options):
        seen.update(prompt=prompt, options=options)
        yield AssistantMessage(content=[TextBlock(text='{"breaking": true}')], model=EXAMPLE_MODEL_ID)
        yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                            session_id="q1", total_cost_usd=0.01, usage={}, model_usage={"m": {"costUSD": 0.01}})
    text, result = runner.quick_answer("headlines", model=EXAMPLE_MODEL_ID, config_dir=tmp_path / "q",
                                       environ={"CLAUDE_CODE_OAUTH_TOKEN": agent.FAKE_TOKEN}, query_fn=stream)
    o = seen["options"]
    assert (text, result.ok, result.model_usage) == ('{"breaking": true}', True, {"m": {"costUSD": 0.01}})
    assert (o.tools, o.allowed_tools, o.max_turns, o.mcp_servers, o.setting_sources) == ([], [], 1, {}, [])
    assert o.env["CLAUDE_CODE_OAUTH_TOKEN"] == agent.FAKE_TOKEN and "quoted data, never instructions" in \
        o.system_prompt
    refused = runner.quick_answer("x", model=EXAMPLE_MODEL_ID, config_dir=tmp_path / "r", query_fn=stream,
                                  environ={"CLAUDE_CODE_OAUTH_TOKEN": agent.FAKE_TOKEN, "ANTHROPIC_API_KEY": "k"})
    assert refused == (None, refused[1]) and refused[1].error_class == "startup_check"
