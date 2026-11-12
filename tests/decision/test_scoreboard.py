"""The scoreboard on the real store against hand-scored views: the 27 Oct run (a draft, a critique with one major
objection the final rejects, so the decision is contested, BUY 1) scored once its 7 days end, the base rate's skill,
an unresolved view, the critic's line, the first level hit and the rule benchmarks beside buy-and-hold. Stage 6: each
specialist's views, technicals' level hits, the trimmed-mean baseline, Phase 3 against Phase 2, the keep-or-drop lines
and Gate G's conditions."""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from goldpaper.decision import scoreboard as sb
from goldpaper.knowledge import strategy
from goldpaper.types import Run

from kfixtures import (PREV_RUN_ID, RUN_AT, WEB_URL, answer, as_critic, brief, critique, decide, full_run, make_rig,
                       make_state, objection, ok, reasoned, shift, view)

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


def flat_days(kstore):
    for day in range(40):                     # 40 flat days before the run: every 7-day window ends flat
        kstore.obs(TT, "buy", "420956", shift("2026-09-17T10:00:00Z", days=day))


def test_skill_over_the_base_rate_and_an_unresolved_view(kstore, settings, calendar):
    flat_days(kstore)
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


# --- Stage 6: the specialists

CHANCES = {"news": ("0.6", "0.2", "0.2"), "voices": ("0.1", "0.2", "0.7"), "macro": ("0.5", "0.3", "0.2"),
           "local": ("0.4", "0.4", "0.2"), "technicals": ("0.6", "0.2", "0.2")}
DIGEST = dict.fromkeys(("consensus", "bank_range", "local_voices", "positioning", "highest_target", "lowest_target"))


def specialist(rig, name):
    """name's first pass in the rig's run: a Report with CHANCES[name] on every horizon, no findings or watch."""
    rig.state.role, rig.state.passes = name, [{"specialist": name, "pass": "deep", "reason": "first_run",
                                               "kind": "first", "question": None, "model": "fast-placeholder",
                                               "status": "running", "report_id": None}]
    chances = dict(zip(("up", "flat", "down"), CHANCES[name]))
    ok(rig.tools.write_report({
        "summary": "(Illustrative) What the stored items say.", "view_status": "new", "findings": [], "watch": [],
        "views": [{"horizon": h, "chances": chances, "what_would_change": ["(Illustrative) A ceasefire."]}
                  for h in ("days", "weeks", "months")]} | ({"digest": DIGEST} if name == "voices" else {})))
    rig.state.role = "predictor"


def test_each_specialists_7_day_view_its_trimmed_mean_and_phase_3_against_phase_2(kstore, settings, calendar):
    """26 Oct is a Phase 2 run; 27 Oct a Phase 3 run (its specialists precheck) with news, voices, macro and local.
    Every 7-day view ends up (Rs 425,000 against 420,956 and a Rs 3,200 band); the base rate said flat for sure, a
    Brier of 2, so skill is 1 - Brier / 2."""
    flat_days(kstore)
    full_run(kstore, settings, run_id=PREV_RUN_ID, as_of=shift(RUN_AT, days=-1))
    rig = full_run(kstore, settings)
    rig.runlog.log("precheck", "runner", data={"check": "specialists", "picks": {}, "asks": 2})
    for name in ("news", "voices", "macro", "local"):
        specialist(rig, name)
    board(kstore, "2026-11-02T10:00:00Z", buy="425000")
    out = scores(kstore, settings, calendar, shift(ENDS, minutes=30))
    # news (0.6 - 1)² + 0.2² + 0.2² = 0.24, ln 0.6; voices 1.34; macro 0.38; local 0.56. The trimmed mean drops each
    # chance's highest and lowest: up (0.4 + 0.5) / 2, flat (0.2 + 0.3) / 2, down 0.2, scaled to 0.5, 0.2778, 0.2222.
    assert out["lines"][-10:-6] == [
        "news, days: mean Brier 0.240, log score -0.511 (1 scored); skill over base rate 0.88 [0.88, 0.88].",
        "voices, days: mean Brier 1.340, log score -2.303 (1 scored); skill over base rate 0.33 [0.33, 0.33].",
        "macro, days: mean Brier 0.380, log score -0.693 (1 scored); skill over base rate 0.81 [0.81, 0.81].",
        "local, days: mean Brier 0.560, log score -0.916 (1 scored); skill over base rate 0.72 [0.72, 0.72]."], \
        "by specialist and horizon; weeks and months are still open"
    assert out["lines"][-6:] == [
        "news: 1 scored 7-day views; skill over base rate 0.88 [0.88, 0.88]; the rule needs 40.",
        "voices: 1 scored 7-day views; skill over base rate 0.33 [0.33, 0.33]; the rule needs 40.",
        "macro: 1 scored 7-day views; skill over base rate 0.81 [0.81, 0.81]; the rule needs 40.",
        "local: 1 scored 7-day views; skill over base rate 0.72 [0.72, 0.72]; the rule needs 40.",
        "The specialists' trimmed mean: 1 scored 7-day views, mean Brier 0.377; skill over base rate 0.81 "
        "[0.81, 0.81].",
        "Phase 3, 7-day finals: the orchestrator's mean Brier 0.380, skill over base rate 0.81 [0.81, 0.81] (1); "
        "the Phase 2 predictor's skill 0.81 [0.81, 0.81] (1); against the trimmed mean's mean Brier 0.377: the rule "
        "needs 40."]
    assert out["specialists"] == ("Specialists' 7-day skill over base rate: news 0.88 (1), voices 0.33 (1), "
                                  "macro 0.81 (1), local 0.72 (1).")
    assert out["phase2_finals"] == 1 and out["keep_lines"][1:] == out["lines"][-6:]
    one = sb.compute(kstore.reader, make_state(as_of=shift(ENDS, minutes=30)).cutoff,
                     replace(settings.rules, keep_min_pairs=1), calendar)["lines"]
    assert one[-6].endswith("; keep it.") and one[-1].endswith(
        "0.377: fall back to the Phase 2 shape."), "as good as Phase 2 but no better than the trimmed mean"


def test_technicals_is_judged_on_which_of_its_levels_the_tt_bar_buy_reached_first(kstore, settings, calendar,
                                                                                 monkeypatch):
    """Its resistance (Rs 424,000) is reached on 29 Oct, before its support (415,000) on 2 Nov: up, though the 7 days
    end down. Over the flat history neither level is ever reached first: the base rate says neither for sure."""
    flat_days(kstore)
    kstore.prices()
    rig = make_rig(kstore, settings)
    brief(rig)
    monkeypatch.setattr(rig.tools, "_swing_levels", lambda buy: {"basis": "tt_bar_buy", "support": "415000.00",
                                                                 "resistance": "424000.00", "evidence": []})
    specialist(rig, "technicals")
    board(kstore, "2026-10-29T10:00:00Z", buy="424500")
    board(kstore, "2026-11-02T10:00:00Z", buy="414000")
    out = scores(kstore, settings, calendar, shift(ENDS, minutes=30))
    assert out["lines"][-3:-1] == [
        "technicals: 1 scored 7-day level calls (judged on level hits); skill over base rate 0.88 [0.88, 0.88]; the "
        "rule needs 40.",
        "The specialists' trimmed mean: 0 scored 7-day views, mean Brier n/a; skill over base rate n/a."]


def test_keep_or_drop_waits_for_40_views_then_keeps_skill_and_rewrites_once_before_retiring(settings):
    def line(n, brier, rewritten=False):
        return sb._keep_line("news", [{"brier": Decimal(brier), "base": Decimal(2)}] * n, rewritten, settings.rules,
                             False)
    assert line(39, "0.24") == "news: 39 scored 7-day views; skill over base rate 0.88 [0.88, 0.88]; the rule needs 40."
    assert line(40, "0.24") == "news: 40 scored 7-day views; skill over base rate 0.88 [0.88, 0.88]; keep it."
    assert line(40, "2") == ("news: 40 scored 7-day views; skill over base rate 0.00 [0.00, 0.00]; no skill: rewrite "
                             "it once, then retire it if it still has none.")
    assert line(40, "2", rewritten=True).endswith("; retire it: no skill after its rewrite.")
    # gains over the base rate 1.76 and 1.00, mean 1.38 ± 1.96 × 0.537 / √2, over the base rate's mean Brier 2
    assert sb._num(sb._skill([{"brier": Decimal(b), "base": Decimal(2)} for b in ("0.24", "1")])) == \
        "0.69 [0.32, 1.06]"


def test_gate_g_names_each_condition_met_or_not_with_its_numbers(kstore, settings, calendar, monkeypatch):
    cutoff = make_state(as_of=shift(ENDS, minutes=30)).cutoff
    kstore.writer.append_state("chain", "verify", {"ok": True, "checked": 120, "checked_at": ENDS})
    real = sb.compute
    monkeypatch.setattr(sb, "compute", lambda *a: {"critic_keep": None, "critic_rewritten": True,
                                                   "phase2_finals": 40, "keep_lines": ["Critic: (lines).", "news: x."]})
    assert sb.gate_g(kstore.reader, cutoff, settings.rules, calendar, 20.0) == ([
        ("The critic", True, "Critic: (lines). It was rewritten."),
        ("Phase 2 baseline", True, "40 scored 7-day final views; 40 are needed."),
        ("Weekly use", True, "20% of the weekly budget now, × 2.5 = 50%; under 60% is needed."),
        ("Chain and data gate", True, "The record chain checked out (120 records, 3 Nov 2026, 18:00 PKT); 0 runs "
                                      "stopped by the data gate.")], ["news: x."])
    monkeypatch.setattr(sb, "compute", real)
    kstore.writer.append_run(Run(run_id=PREV_RUN_ID, root_run_id=PREV_RUN_ID, mode="live", kind="daily",
                                 scheduled_for=RUN_AT, status="no_decision_data"))
    kstore.writer.append_state("chain", "verify", {"ok": False, "checked": 120, "checked_at": ENDS})
    conditions, lines = sb.gate_g(kstore.reader, cutoff, settings.rules, calendar, 24.0)
    assert [(name, met) for name, met, _ in conditions] == [("The critic", False), ("Phase 2 baseline", False),
                                                            ("Weekly use", False), ("Chain and data gate", False)]
    assert [why for _, _, why in conditions][1:] == [
        "0 scored 7-day final views; 40 are needed.",
        "24% of the weekly budget now, × 2.5 = 60%; under 60% is needed.",
        "The record chain did not check out or was never checked; 1 run stopped by the data gate."]
    assert lines == [] and sb.gate_g(kstore.reader, cutoff, settings.rules, calendar, None)[0][2][2] == \
        "No weekly use is known: no weekly budget or plan reading."
