"""The hourly check on the real store: each trigger (a 2% move once per run, a level crossed once per crossing, a
breaking story only through a valid quick check, each wake-up kind once while live), each gate rule, the alert and the
hand-over to the event run, the 19:00 light run on US CPI and jobs days, and the scheduled brief carrying the
triggers."""
from __future__ import annotations

import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

from goldpaper.agent import cycle
from goldpaper.agent.specialists import trigger_categories
from goldpaper.agent.budget import BudgetGovernor
from goldpaper.config import EXAMPLE_MODEL_ID
from goldpaper.decision import events as ev
from goldpaper.knowledge import reports as rp
from goldpaper.ids import new_id
from goldpaper.timeutil import parse_utc
from goldpaper.types import Run, SessionResult

from kfixtures import (RUN_AT, RUN_ID, WEB_URL, as_critic, brief, critique, decide, full_run, level, make_rig,
                       make_state, ok, reasoned, shift, view, waited)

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
    assert ("TT-bar (Rawalpindi/Islamabad) sell is Rs 410,000, below the level Rs 410,000 (buy 1 tola if the case "
            "holds)") in found[0]["text"] and found[0]["text"].endswith(" (read it after your reasoning).")


def test_a_level_waiting_for_an_event_is_crossed_only_by_a_reading_after_it(kstore, settings, check):
    """Stage 16 review (4): as write_tools.levels_since, a level's after holds off the hourly check's crossing."""
    waited(kstore, settings, [level(after="2026-10-28T15:00+05:00")])   # 10:00 UTC
    for at, n in (("2026-10-28T09:00:00Z", 0), ("2026-10-28T11:00:00Z", 1)):
        kstore.obs(TT, "sell", "409000", shift(at, minutes=-5))
        assert [t["kind"] for t in check.run(at)["triggers"]] == ["level"] * n, at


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
     "an event run has already run today, and no wake-up gave why_another"),
    (lambda k, g: None, "2026-10-28T11:31:00Z", "the next scheduled run starts in 89 minutes (28 Oct 2026, 18:00 PKT)"),
    (lambda k, g: k.writer.append_run(Run(run_id=RUN_ID, root_run_id=RUN_ID, mode="live", kind="daily",
                                          scheduled_for="2026-10-28T07:00:00Z", status="failed", attempt=1,
                                          finished_at="2026-10-28T09:40:00Z")), WED_3PM,
     "a failed run's retry is still due"),
    (lambda k, g: k.writer.append_state("budget", "stop_all", {"active": True, "error_class": "owner",
                                                               "since": WED_3PM}), WED_3PM, "you paused the runs"),
    (lambda k, g: k.writer.append_state("budget", "stop_all", {"active": True, "error_class": "auth",
                                                               "since": WED_3PM}), WED_3PM, "Claude runs are stopped"),
    (lambda k, g: None, "2026-10-28T07:30:00Z", "a scheduled run started at 28 Oct 2026, 12:00 PKT"),
    (lambda k, g: None, "2026-11-10T14:00:00Z", "a scheduled run started at 10 Nov 2026, 19:00 PKT"),   # moved: CPI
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


def test_a_spent_budget_starts_no_event_run(kstore, settings, calendar, check, monkeypatch):
    """3 Dec: with the cash under one tola every run could only hold, so a trigger alerts but starts no run."""
    from goldpaper.decision import ledger
    why = "the cash left buys no tola, so a run could only hold"
    assert ev.gate(kstore.reader, check.gov, calendar, kstore.registries, settings.rules, WED_3PM, False,
                   short=True) == why
    monkeypatch.setattr(ledger, "book", lambda *a: ledger.Book(Decimal(200000), 2, Decimal(800000)))
    kstore.prices(shift(WED_3PM, minutes=-10))   # a tola at about Rs 424,000
    story(kstore, "https://www.reuters.example/a", 30)
    story(kstore, "https://www.dawn.example/b", 20, STORY + " overnight")
    out = check.run(answer=json.dumps(YES))
    assert out["triggers"] and (out["event_run"], out["why_not"]) == (False, why)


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


# ---- wake-ups the last final view set (Stage 7)

MON = "2026-11-02T13:00:00Z"               # Mon 2 Nov, 18:00 PKT: the run that sets them
TUE = "2026-11-03T10:00:00Z"               # Tue 3 Nov, 15:00 PKT: a check
BELOW = {"series": TT, "side": "buy", "measure": "level", "window": None, "op": "lt", "threshold": "415000"}


def set_wake_ups(kstore, settings, *wake_ups, at=MON):
    """A run's draft and final views (HOLD, in cash) setting `wake_ups`, and its decision: Monday 18:00's unless `at`."""
    kstore.prices(shift(at, minutes=-10))
    rig = make_rig(kstore, settings, state=make_state(run_id=new_id("run", parse_utc(at)), as_of=at))
    brief(rig)
    reasoned(rig, 0)
    ok(rig.tools.write_view(view(action="HOLD", wake_ups=list(wake_ups))))
    ok(as_critic(rig, critique()))
    ok(rig.tools.write_view(view("final", action="HOLD", wake_ups=list(wake_ups))))
    ok(rig.tools.write_decision(decide("HOLD", None)))
    return rig.tools.latest_view()["report_id"]


def wake(kind, condition, expires="2026-11-07", **kw):
    return {"kind": kind, "condition": condition, "reason": "(Illustrative) The rupee is unsettled.",
            "evidence": [WEB_URL], "expires_at": expires} | kw


def kinds(out):
    return [t["kind"] for t in out["triggers"]]


def test_a_time_and_a_calendar_wake_up_fire_once_when_their_time_comes(kstore, settings, check):
    """A woken run sends no alert: its email says what woke it. A calendar one asks its event's owner."""
    view_id = set_wake_ups(kstore, settings, wake("time", {"at": "2026-11-03T15:00+05:00"}),
                           wake("calendar", {"event": "US jobs report for October"}))
    assert check.run(shift(TUE, minutes=-1))["triggers"] == []
    out = check.run(TUE)
    assert kinds(out) == ["wake_up"] and out["event_run"] is True and check.sent == []
    (t,) = out["triggers"]
    assert t == {"kind": "wake_up", "text": "It is past 3 Nov 2026, 15:00 PKT; set at 2 Nov 2026, 18:00 PKT.",
                 "ids": [view_id], "reason": "(Illustrative) The rupee is unsettled."}, "a time wake-up asks no one"
    assert check.run(shift(TUE, hours=1))["triggers"] == [], "once"
    (jobs,) = check.run("2026-11-06T14:00:00Z")["triggers"]
    assert (jobs["text"], jobs["categories"]) == ("US jobs report for October is out (6 Nov 2026, 18:30 PKT); set at "
                                                  "2 Nov 2026, 18:00 PKT.", ["macro.us.labour"])
    assert trigger_categories(kstore.reader, {"items": [t, jobs]}) == ["macro.us.labour"], "its owner is asked"


def test_a_price_wake_up_fires_on_its_test_and_never_once_expired(kstore, settings, check):
    set_wake_ups(kstore, settings, wake("price", {"test": BELOW}),
                 wake("price", {"test": BELOW | {"threshold": "414000"}}, "2026-11-03"))
    kstore.obs(TT, "buy", "416000", shift(TUE, minutes=-5))
    assert check.run(TUE)["triggers"] == []
    kstore.obs(TT, "buy", "413000", "2026-11-04T05:55:00Z")      # Wed 11:00: both tests true; the second has expired
    (t,) = check.run("2026-11-04T06:00:00Z")["triggers"]
    assert t["text"] == ("TT-bar (Rawalpindi/Islamabad) buy below Rs 415,000 (now Rs 413,000); set at 2 Nov 2026, "
                         "18:00 PKT.") and t["ids"][1].startswith("obs_")
    assert t["categories"] == ["local.pk.gold_market", "technicals"], "the move's specialists"


def test_a_news_wake_up_needs_its_words_and_the_quick_checks_confirmation(kstore, settings, check):
    set_wake_ups(kstore, settings, wake("news", {"categories": ["geopolitics"], "words": ["Hormuz"]}))
    kstore.news("(Illustrative) Talks resume in Geneva", categories=("geopolitics.conflict",),
                stored_at=shift(TUE, minutes=-20))
    assert check.run(TUE, answer=json.dumps(YES))["triggers"] == [] and check.asked == [], "no word: no AI call"
    kstore.news("(Illustrative) Tankers turn back at Hormuz", categories=("geopolitics.conflict",),
                stored_at=shift(TUE, minutes=40))
    low = dict(YES, matters="low")
    assert check.run(shift(TUE, hours=1), answer=json.dumps(low))["triggers"] == [], "the quick check says low"
    kstore.news("(Illustrative) Iran shuts the Strait of Hormuz", categories=("geopolitics.conflict",),
                stored_at=shift(TUE, minutes=100))
    (t,) = check.run(shift(TUE, hours=2), answer=json.dumps(YES))["triggers"]
    assert t["text"] == ("a new story in geopolitics came, and the quick check confirms it; set at 2 Nov 2026, "
                         "18:00 PKT.") and "Hormuz" not in t["text"], "a wake-up's words stay out of a brief"


def test_a_voice_wake_up_fires_on_a_new_item_from_the_forecasters_own_feed(kstore, settings, check):
    set_wake_ups(kstore, settings, wake("voice", {"forecaster_id": "fcr_ing"}))
    kstore.news("(Illustrative) Kitco: gold steady", source_id="src_kitco", categories=("sentiment.voices",),
                stored_at=shift(TUE, minutes=-20))
    assert check.run(TUE)["triggers"] == []
    kstore.news("(Illustrative) ING: gold outlook revised", source_id="src_ing", categories=("sentiment.voices",),
                stored_at=shift(TUE, minutes=30))
    (t,) = check.run(shift(TUE, hours=1))["triggers"]
    assert t["text"] == "a new item from ING came; set at 2 Nov 2026, 18:00 PKT." and len(t["ids"]) == 2


def test_after_the_days_first_event_run_only_a_wake_up_with_why_another_starts_one(kstore, settings, check):
    """The day's first extra run needs no case. After it, a wake-up set before it (its run wrote no final view) or a
    move starts none; a view written after it sets one with its case for another run, which starts a second."""
    why = "(Illustrative) The 15:00 run found the rupee still sliding; 18:00 is too late."
    set_wake_ups(kstore, settings, wake("time", {"at": "2026-11-03T15:00+05:00"}),
                 wake("time", {"at": "2026-11-03T15:30+05:00"}))
    early = wake("time", {"at": "2026-11-03T16:00+05:00"}, why_another=why)
    rig = make_rig(kstore, settings, state=make_state(run_id=new_id("run", parse_utc(MON)), as_of=MON))
    brief(rig)
    reasoned(rig, 0)
    assert "why_another is only for a day that has had an extra run" in str(rig.tools.write_view(
        view(action="HOLD", wake_ups=[early])).errors), "a case for another run before any extra run is refused"
    out = check.run(TUE)
    assert kinds(out) == ["wake_up"] and out["event_run"] is True
    kstore.writer.append_run(Run(run_id=new_id("run", parse_utc(TUE)), root_run_id=new_id("run", parse_utc(TUE)),
                                 mode="live", kind="event", scheduled_for=TUE, as_of=TUE, status="failed"))
    kstore.obs(TT, "buy", "430000", shift(TUE, minutes=25))   # +2.15% since the last run's cutoff
    out = check.run(shift(TUE, minutes=30))
    assert kinds(out) == ["wake_up", "move"] and out["why_not"] == ("an event run has already run today, and no "
                                                                    "wake-up gave why_another")
    assert "No event run: an event run has already run today" in check.sent[-1].text, "a blocked firing alerts"
    set_wake_ups(kstore, settings, early, at=shift(TUE, minutes=40))
    out = check.run(shift(TUE, hours=1))
    assert out["event_run"] is True and out["triggers"][0]["why_another"] == why, "its email shows the case"


def test_a_level_crossed_beside_a_wake_up_that_starts_a_run_still_alerts(kstore, settings, check):
    """Only a run woken by wake-ups alone goes without an alert: the safety net always alerts."""
    set_wake_ups(kstore, settings, wake("time", {"at": "2026-11-03T15:00+05:00"}))   # its level: BUY 1 at 410,000
    kstore.obs(TT, "sell", "409000", shift(TUE, minutes=-5))
    out = check.run(TUE)
    assert kinds(out) == ["wake_up", "level"] and out["event_run"] is True and len(check.sent) == 1

def test_an_overnight_wake_up_is_checked_at_the_11_00_check_and_the_noon_brief_carries_it(kstore, settings, check):
    """Nothing runs at night: due at 02:00 and expired at 03:00, it fires at the 11:00 check."""
    set_wake_ups(kstore, settings, wake("time", {"at": "2026-11-04T02:00+05:00"}, "2026-11-04T03:00+05:00"))
    out = check.run("2026-11-04T06:00:00Z")                            # Wed 11:00 PKT, the first check
    assert kinds(out) == ["wake_up"] and out["why_not"] == ("the next scheduled run starts in 60 minutes (4 Nov "
                                                            "2026, 12:00 PKT)")
    assert "set at 2 Nov 2026, 18:00 PKT because (Illustrative) The rupee is unsettled." in check.sent[-1].text, \
        "a blocked firing alerts, with its reason"
    noon = make_state(run_id=new_id("run", parse_utc("2026-11-04T07:00:00Z")), as_of="2026-11-04T07:00:00Z")
    assert [i["text"] for t in ev.recent(kstore.reader, noon.cutoff, MON) for i in t["items"]] == [
        "It is past 4 Nov 2026, 02:00 PKT; set at 2 Nov 2026, 18:00 PKT."]
