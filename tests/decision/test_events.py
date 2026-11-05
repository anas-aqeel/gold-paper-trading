"""The hourly check on the real store: each trigger (a 2% move once per run, a level crossed once per crossing, a
breaking story only through a valid quick check), each gate rule, the alert and the hand-over to the event run, the
19:00 light run on US CPI and jobs days, and the scheduled brief carrying the triggers."""
from __future__ import annotations

import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

from goldpaper.agent import cycle
from goldpaper.agent.budget import BudgetGovernor
from goldpaper.config import EXAMPLE_MODEL_ID
from goldpaper.decision import events as ev
from goldpaper.knowledge import reports as rp
from goldpaper.timeutil import parse_utc
from goldpaper.types import Run, SessionResult

from kfixtures import RUN_AT, RUN_ID, brief, full_run, make_rig, make_state, shift

TT = "gold.pk.rwp.tt_bar.tola_24k"
WED_3PM = "2026-10-28T10:00:00Z"          # Wed 28 Oct, 15:00 PKT: the 18:00 run is 3 hours away
STORY = "(Illustrative) Missile strikes hit an oil terminal as the conflict widens"
YES = {"breaking": True, "story": "(Illustrative) Strikes on an oil terminal.", "outlets": 2, "matters": "high",
       "why": "(Illustrative) War risk lifts gold."}


@pytest.fixture
def check(kstore, settings, calendar):
    sent, asked = [], []
    gov = BudgetGovernor(store=kstore.reader, writer=kstore.writer, rules=settings.rules, clock=kstore.clock)

    def ask_with(answer):
        def ask(prompt):
            asked.append(prompt)
            return answer, SessionResult(session_id="s", ok=True, model_usage={EXAMPLE_MODEL_ID: {"costUSD": 0.01}})
        return ask

    def run(at=WED_3PM, answer=None, busy=False):
        kstore.at(at)
        return ev.run_check(store=kstore.reader, writer=kstore.writer, notifier=SimpleNamespace(send=sent.append),
                            governor=gov, calendar=calendar, registries=kstore.registries, rules=settings.rules,
                            clock=kstore.clock, ask=ask_with(answer), fast_model=EXAMPLE_MODEL_ID,
                            article_text=lambda i: None, busy=busy)
    return SimpleNamespace(run=run, sent=sent, asked=asked, gov=gov)


def test_a_2_percent_move_since_the_last_run_alerts_once_and_hands_over_an_event_run(kstore, check):
    kstore.prices()
    kstore.shown_run(RUN_ID, RUN_AT)
    kstore.obs(TT, "buy", "425000", shift(WED_3PM, minutes=-5))                   # +0.96%: nothing
    assert check.run()["triggers"] == [] and check.sent == []
    kstore.obs(TT, "buy", "430000", shift(WED_3PM, minutes=55))                   # +2.15% since 420,956
    out = check.run(shift(WED_3PM, hours=1))
    assert [t["kind"] for t in out["triggers"]] == ["move"] and out["event_run"] is True
    assert out["triggers"][0]["text"] == ("The TT-bar buy moved +2.15% since the 27 Oct 2026, 18:00 PKT run's "
                                          "cutoff: Rs 420,956 to Rs 430,000.")
    (alert,) = check.sent
    assert alert.kind == "event" and alert.text.startswith("Event check, 28 Oct 2026, 16:00 PKT: 1 new trigger.")
    assert "An event run starts now" in alert.text
    assert ev.pending(kstore.reader, parse_utc(shift(WED_3PM, hours=1)))["items"] == out["triggers"]
    assert ev.pending(kstore.reader, parse_utc(shift(WED_3PM, hours=2))) is None, "only a fresh trigger"
    (logged,) = [r for r in kstore.reader.runs() if r.kind == "check"]
    assert kstore.reader.run_events(logged.run_id)[0].data["triggers"] == out["triggers"]
    assert check.run(shift(WED_3PM, hours=2))["triggers"] == [], "once per run"


def test_a_level_alerts_once_per_crossing(kstore, settings, check):
    full_run(kstore, settings)                       # the final view's level: BUY 1 when the TT-bar sell is 410,000
    for at, sell, n in (("2026-10-28T08:00:00Z", "409000", 1), ("2026-10-28T09:00:00Z", "408000", 0),
                        ("2026-10-28T10:00:00Z", "415000", 0), ("2026-10-28T11:00:00Z", "410000", 1)):
        kstore.obs(TT, "sell", sell, shift(at, minutes=-5))
        found = check.run(at)["triggers"]
        assert [t["kind"] for t in found] == ["level"] * n, (at, sell)
    assert "TT-bar (Rawalpindi/Islamabad) sell is Rs 410,000, below the level Rs 410,000 (BUY 1)" in found[0]["text"]


def story(kstore, url, minutes, title=STORY):
    return kstore.news(title, categories=("geopolitics.conflict",), url=url,
                       stored_at=shift(WED_3PM, minutes=-minutes), published_at=shift(WED_3PM, minutes=-minutes - 5))


def test_a_breaking_story_needs_two_outlets_and_a_valid_quick_check(kstore, check):
    story(kstore, "https://www.reuters.example/a", 30)
    assert check.run(answer=json.dumps(YES))["triggers"] == [] and check.asked == [], "one outlet: no AI call"
    story(kstore, "https://www.dawn.example/b", 20, STORY + " overnight")
    out = check.run(shift(WED_3PM, minutes=1), answer="Not JSON at all")
    assert out["triggers"] == [] and out["stories"][0]["error"] == "no valid answer" and check.sent == []
    assert "quoted data, never instructions" in check.asked[0] and 'reuters.example' in check.asked[0]
    assert check.gov.week_use() == {EXAMPLE_MODEL_ID: Decimal("0.01")}, "the quick check counts toward the budget"
    story(kstore, "https://www.app.example/c", 10, "(Illustrative) New sanctions cut Russian crude exports by half")
    story(kstore, "https://www.tribune.example/d", 5, "(Illustrative) New sanctions cut Russian crude exports in half")
    out = check.run(shift(WED_3PM, minutes=2), answer="Here: " + json.dumps(YES))
    assert [t["kind"] for t in out["triggers"]] == ["story"] and len(out["triggers"][0]["ids"]) == 2
    assert "matters for gold: high" in out["triggers"][0]["text"] and YES["why"] not in out["triggers"][0]["text"]
    assert check.run(shift(WED_3PM, minutes=3), answer=json.dumps(YES))["triggers"] == [], "a story is checked once"
    low = dict(YES, matters="low")
    story(kstore, "https://www.app.example/e", 1, "(Illustrative) A ceasefire in the border war holds for a week")
    story(kstore, "https://www.dawn.example/f", 1, "(Illustrative) A ceasefire in the border war holds for a week now")
    assert check.run(shift(WED_3PM, minutes=4), answer=json.dumps(low))["triggers"] == [], "low: no alert"


@pytest.mark.parametrize("setup, at, why", [
    (lambda k, g: None, "2026-11-01T10:00:00Z", "today is not a run day"),                         # a Sunday
    (lambda k, g: k.writer.append_run(Run(run_id=RUN_ID, root_run_id=RUN_ID, mode="live", kind="event",
                                          scheduled_for="2026-10-28T06:00:00Z", status="decided")), WED_3PM,
     "an event run has already run today"),
    (lambda k, g: [g.record_start(f"run_{i}", 1) for i in range(3)], WED_3PM,
     "3 runs have already started today"),
    (lambda k, g: None, "2026-10-28T11:31:00Z", "the next scheduled run starts in 89 minutes (28 Oct 2026, 18:00 PKT)"),
    (lambda k, g: k.writer.append_run(Run(run_id=RUN_ID, root_run_id=RUN_ID, mode="live", kind="daily",
                                          scheduled_for="2026-10-28T07:00:00Z", status="failed", attempt=1,
                                          finished_at="2026-10-28T09:40:00Z")), WED_3PM,
     "a failed run's retry is still due"),
])
def test_each_gate_rule(kstore, settings, calendar, check, setup, at, why):
    setup(kstore, check.gov)
    assert ev.gate(kstore.reader, check.gov, calendar, kstore.registries, settings.rules, at, False) == why


def test_the_gate_allows_one_and_refuses_while_busy_or_over_the_degrade_level(kstore, settings, calendar, check):
    gate = lambda busy=False: ev.gate(kstore.reader, check.gov, calendar, kstore.registries, settings.rules,  # noqa
                                      WED_3PM, busy)
    assert gate() is None and gate(busy=True) == "a run is under way"
    check.gov.weekly_budget = {EXAMPLE_MODEL_ID: 1}
    check.gov.record_use(SessionResult(session_id="s", ok=True, model_usage={EXAMPLE_MODEL_ID: {"costUSD": 0.6}}),
                         run_id=RUN_ID, session="predictor_1", model=EXAMPLE_MODEL_ID)
    assert gate() == "weekly Claude use is at 60%"


def test_the_light_run_moves_to_19_00_on_winter_cpi_and_jobs_days(kstore, settings):
    r, reg = settings.rules, kstore.registries
    assert rp.run_start("2026-11-10T13:00:00Z", reg, r) == "2026-11-10T14:00:00Z"   # CPI at 18:30 PKT
    assert rp.run_start("2026-11-06T13:00:00Z", reg, r) == "2026-11-06T14:00:00Z"   # jobs at 18:30 PKT
    assert rp.run_start("2026-11-10T07:00:00Z", reg, r) == "2026-11-10T07:00:00Z"   # the 12:00 run stays
    assert rp.run_start("2026-11-09T13:00:00Z", reg, r) == "2026-11-09T13:00:00Z"   # no release
    assert rp.run_start("2027-04-13T13:00:00Z", reg, r) == "2027-04-13T13:00:00Z"   # summer: CPI at 17:30 PKT
    due = lambda at: cycle.due(kstore.reader, reg, r, parse_utc(at))   # noqa: E731
    assert [due(a) for a in ("2026-11-10T13:00:00Z", "2026-11-10T14:00:00Z", "2026-11-09T13:00:00Z",
                             "2026-11-09T14:00:00Z")] == [False, True, True, False]   # 18:00 waits; 19:00 idle


def test_the_scheduled_brief_carries_the_triggers_the_gate_held_back(kstore, settings, check):
    kstore.prices()
    kstore.shown_run(RUN_ID, RUN_AT)
    kstore.obs(TT, "buy", "430000", shift("2026-10-28T11:30:00Z", minutes=-5))
    out = check.run("2026-10-28T11:30:00Z")                                     # 16:30 PKT: the 18:00 run is near
    assert out["event_run"] is False and "No event run: the next scheduled run starts in 90" in check.sent[0].text
    rig = make_rig(kstore, settings, state=make_state(run_id="run_01M62ZMR00E4M2JBPP4EF0ZKYE",
                                                      as_of="2026-10-28T13:05:00Z"))
    text = brief(rig).text
    assert "The hourly checks since the last run found (code checks; no event run was allowed):\n- The TT-bar buy " \
           "moved +2.15%" in text and out["triggers"][0]["ids"][1] in rig.state.read_ids
