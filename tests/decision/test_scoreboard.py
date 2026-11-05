"""The scoreboard on the real store against hand-scored views: the 27 Oct run (a draft, a critique with one major
objection the final rejects, so the decision is contested, BUY 1) scored once its 7 days end, the base rate's skill,
an unresolved view, the critic's line, the first level hit and the rule benchmarks beside buy-and-hold."""
from __future__ import annotations

from goldpaper.decision import scoreboard as sb
from goldpaper.knowledge import strategy

from kfixtures import (WEB_URL, answer, as_critic, brief, critique, decide, make_rig, make_state, objection, ok,
                       reasoned, shift, view)

TT = "gold.pk.rwp.tt_bar.tola_24k"
ENDS = "2026-11-03T13:00:00Z"            # the days view of the 18:00 run of 27 Oct


def contested_run(kstore, settings):
    kstore.prices()
    rig = make_rig(kstore, settings)
    brief(rig)
    reasoned(rig)
    ok(rig.tools.write_view(view()))
    c = kstore.reader.record(ok(as_critic(rig, critique(objection("C6")))).record_id).body
    ok(rig.tools.write_view(view("final", answers=[answer(c["findings"][0]["finding_id"], "reject", [WEB_URL])])))
    ok(rig.tools.write_decision(decide()))
    return rig


def board(kstore, at, **day):
    for side, value in day.items():
        kstore.obs(TT, side, value, at)


def scores(kstore, settings, calendar, as_of):
    return sb.compute(kstore.reader, make_state(as_of=as_of).cutoff, settings.rules, calendar)


def test_a_view_is_scored_once_its_horizon_ends_and_contested_ones_stand_apart(kstore, settings, calendar):
    contested_run(kstore, settings)
    board(kstore, "2026-10-30T10:00:00Z", sell="409000", buy="407800")          # the BUY 1 level (410,000) is hit
    board(kstore, "2026-11-03T10:00:00Z", sell="426200", buy="425000")          # up: beyond 420,956 + 3,200
    before = scores(kstore, settings, calendar, shift(ENDS, seconds=-1))
    assert (before["scored"], before["open"]) == (0, 6), "no score before the horizon ends"
    out = scores(kstore, settings, calendar, shift(ENDS, minutes=30))
    assert (out["scored"], out["open"], out["unresolved"]) == (2, 4, 0)
    lines = out["lines"]
    # up happened: (0.5 - 1)² + 0.3² + 0.2² = 0.38; ln 0.5
    assert "days, draft: mean Brier 0.380, log score -0.693 (1 scored); skill over the base rate n/a" in lines
    assert not any(x.startswith("days, final") for x in lines), "the contested final is kept apart"
    assert "Contested decisions, kept apart: 1 final calls, mean Brier 0.380." in lines
    assert ("Critic: 1 scored 7-day draft and final pairs (the rule needs 40); final mean Brier 0.380 against the "
            "draft's 0.380; 0 of 1 objections accepted (0%).") in lines
    assert "Levels: 1 of 1 final views had a level hit before the next one; last: BUY 1 on 30 Oct 2026, 15:00 PKT." \
        in lines
    # buy-and-hold: 2 tolas at 422,156 + 2,000 packing, the cash left plus 2 × 425,000; the rules held no state yet
    assert lines[-1] == ("Rule benchmarks from the first decision (parity rules, our TT-bar fills and costs): "
                         f"S1 ({strategy.RULES['S1']}): Rs 1,000,000, 0 trades; S4 ({strategy.RULES['S4']}): "
                         f"Rs 1,000,000, 0 trades; DJ ({strategy.RULES['DJ']}): Rs 1,000,000, 0 trades; "
                         "buy-and-hold: Rs 1,001,688 (2 tolas).")


def test_skill_over_the_base_rate_and_an_unresolved_view(kstore, settings, calendar):
    for day in range(40):                     # 40 flat days before the run: every 7-day window ends flat
        kstore.obs(TT, "buy", "420956", shift("2026-09-17T10:00:00Z", days=day))
    contested_run(kstore, settings)
    out = scores(kstore, settings, calendar, shift(ENDS, minutes=30))
    assert (out["scored"], out["unresolved"]) == (0, 2), "the last reading is 5 sessions before the end"
    board(kstore, "2026-11-02T10:00:00Z", buy="425000")
    lines = scores(kstore, settings, calendar, shift(ENDS, minutes=30))["lines"]
    # the base rate said flat for sure (Brier 2 when it went up): skill 1 - 0.38 / 2
    assert "days, draft: mean Brier 0.380, log score -0.693 (1 scored); skill over the base rate 0.81 (1 with one)" \
        in lines


def test_a_rule_buys_whole_tolas_when_it_held_the_day_before(kstore, settings, calendar, monkeypatch):
    kstore.prices("2026-10-26T07:00:00Z")
    contested_run(kstore, settings)
    board(kstore, "2026-11-03T10:00:00Z", sell="426200", buy="425000")
    monkeypatch.setattr(strategy, "states", lambda pts: {"S1": [True] * len(pts), "S4": [False] * len(pts),
                                                         "DJ": [None] * len(pts)})
    line = scores(kstore, settings, calendar, shift(ENDS, minutes=30))["lines"][-1]
    assert f"S1 ({strategy.RULES['S1']}): Rs 1,001,688, 1 trade;" in line            # BUY 2 at 424,156 each
    assert f"S4 ({strategy.RULES['S4']}): Rs 1,000,000, 0 trades" in line
