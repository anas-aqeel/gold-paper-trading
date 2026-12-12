"""The scoreboard on the real store against hand-scored views: the 27 Oct run (a draft, a critique with one major
objection the final rejects, so the decision is contested, BUY 1) scored once its 7 days end, the base rate's skill,
an unresolved view, the critic's line, the first level hit and the rule benchmarks beside buy-and-hold. Stage 6: each
specialist's views, technicals' level hits, the trimmed-mean baseline, Phase 3 against Phase 2, the keep-or-drop lines
and Gate G's conditions."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from goldpaper.config import RULES
from goldpaper.contracts import validate
from goldpaper.decision import scoreboard as sb
from goldpaper.knowledge import analysis as an, strategy
from goldpaper.types import Run

from kfixtures import (PREV_RUN_ID, RUN_AT, RUN_ID, WEB_URL, answer, as_critic, brief, critique, decide,
                       full_run, goal_rig, level, make_rig, make_state, objection, ok, reasoned, shift, view, waited)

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
    tool = make_rig(kstore, settings, state=make_state(as_of=shift(ENDS, minutes=30))).readers.scoreboard()
    assert tool == {k: out[k] for k in ("as_of", "scored", "open", "unresolved", "lines")}, "the tool's whole answer"
    lines = out["lines"]
    # up happened: (0.5 - 1)² + 0.3² + 0.2² = 0.38; ln 0.5
    assert "days, draft: mean Brier 0.380, log score -0.693 (1 scored); skill over the base rate n/a" in lines
    assert not any(x.startswith("days, final") for x in lines), "the contested final is kept apart"
    assert "Contested decisions, kept apart: 1 final calls, mean Brier 0.380." in lines
    assert ("Critic: 1 scored 7-day draft and final pairs (the rule needs 40); final mean Brier 0.380 against the "
            "draft's 0.380; 0 of 1 objections accepted (0%).") in lines
    assert ("Levels: 1 of 1 final views with levels had one hit before the next one; last: buy 1 tola if the case "
            "holds on 30 Oct 2026, 15:00 PKT.") in lines
    # buy-and-hold: 2 tolas at 422,156 + 2,000 packing, the cash left plus 2 × 425,000; the rules held no state yet
    assert lines[-1] == ("Rule benchmarks from the first decision with Rs 1,000,000, cash added left out (parity "
                         "rules, our TT-bar fills and costs): "
                         f"S1 ({strategy.RULES['S1']}): Rs 1,000,000, 0 trades; S4 ({strategy.RULES['S4']}): "
                         f"Rs 1,000,000, 0 trades; DJ ({strategy.RULES['DJ']}): Rs 1,000,000, 0 trades; "
                         "buy-and-hold: Rs 1,001,688 (2 tolas).")


def flat_days(kstore):
    for day in range(40):                     # 40 flat days before the run: every 7-day window ends flat
        kstore.obs(TT, "buy", "420956", shift("2026-09-17T10:00:00Z", days=day))


def test_the_level_line_counts_only_final_views_with_levels(kstore, settings, calendar):
    kstore.prices()
    rig = make_rig(kstore, settings)
    brief(rig)
    reasoned(rig, 0)
    ok(rig.tools.write_view(view(action="HOLD", levels=[])))
    ok(as_critic(rig, critique()))
    ok(rig.tools.write_view(view("final", action="HOLD", levels=[])))
    assert "Levels: 0 of 0 final views with levels had one hit before the next one." in scores(
        kstore, settings, calendar, shift(ENDS, minutes=30))["lines"]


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
LEVELS = {"basis": "tt_bar_buy", "support": "415000.00", "resistance": "424000.00", "evidence": []}


def specialist(rig, name, question=None):
    """name's pass in the rig's run (a follow-up when asked a question): a Report with CHANCES[name] on every
    horizon, no findings or watch; technicals' levels as its question showed them."""
    rig.state.role, rig.state.passes = name, [{
        "specialist": name, "pass": "deep", "reason": "first_run", "kind": "followup" if question else "first",
        "question": question, "model": "fast-placeholder", "status": "running", "report_id": None, "levels": LEVELS}]
    chances = dict(zip(("up", "flat", "down"), CHANCES[name]))
    ok(rig.tools.write_report({
        "summary": "(Illustrative) What the stored items say.", "view_status": "new", "findings": [], "watch": [],
        "views": [{"horizon": h, "chances": chances, "what_would_change": ["(Illustrative) A ceasefire."]}
                  for h in ("days", "weeks", "months")]} | ({"digest": DIGEST} if name == "voices" else {})))
    rig.state.role = "predictor"


def test_each_specialists_first_passes_their_plain_average_and_phase_3_against_phase_2(kstore, settings, calendar):
    """26 Oct is a Phase 2 run; 27 Oct a Phase 3 run (its specialists precheck) with first passes of news, voices,
    macro and local, and a follow-up answer of news that never counts. Every 7-day view ends up (Rs 425,000 against
    420,956 and a Rs 3,200 band); the base rate said flat for sure, a Brier of 2, so skill is 1 - Brier / 2."""
    flat_days(kstore)
    full_run(kstore, settings, run_id=PREV_RUN_ID, as_of=shift(RUN_AT, days=-1))
    rig = full_run(kstore, settings)
    rig.runlog.log("precheck", "runner", data={"check": "specialists", "picks": {}, "asks": 2})
    for name in ("news", "voices", "macro", "local"):
        specialist(rig, name)
    specialist(rig, "news", question="(Illustrative) Why up?")
    board(kstore, "2026-11-02T10:00:00Z", buy="425000")
    out = scores(kstore, settings, calendar, shift(ENDS, minutes=30))
    # news (0.6 - 1)² + 0.2² + 0.2² = 0.24, ln 0.6; voices 1.34; macro 0.38; local 0.56. The plain average drops each
    # chance's highest and lowest: up (0.4 + 0.5) / 2, flat (0.2 + 0.3) / 2, down 0.2, scaled to 0.5, 0.2778, 0.2222.
    assert out["lines"][-11:] == [
        "news, days: mean Brier 0.240, log score -0.511 (1 scored); skill over the base rate 0.88 (1 with one)",
        "voices, days: mean Brier 1.340, log score -2.303 (1 scored); skill over the base rate 0.33 (1 with one)",
        "macro, days: mean Brier 0.380, log score -0.693 (1 scored); skill over the base rate 0.81 (1 with one)",
        "local, days: mean Brier 0.560, log score -0.916 (1 scored); skill over the base rate 0.72 (1 with one)",
        "plain average, days: mean Brier 0.377, log score -0.693 (1 scored); skill over the base rate 0.81 (1 with "
        "one)",
        "news: 1 scored 7-day view; skill over the base rate 0.88; rule: needs 40.",
        "voices: 1 scored 7-day view; skill over the base rate 0.33; rule: needs 40.",
        "macro: 1 scored 7-day view; skill over the base rate 0.81; rule: needs 40.",
        "local: 1 scored 7-day view; skill over the base rate 0.72; rule: needs 40.",
        "Phase 3 vs Phase 2 and the specialists' plain average (7-day): skill 0.81 vs 0.81; Brier 0.380 vs 0.377, "
        "lower is better; rule: fall back (needs 40, has 1).",
        "40 views detect only large differences."], "weeks and months are still open"
    assert out["weekly"] == ["Specialists: 1 of 40 scored 7-day views before keep-or-drop."]
    assert len(out["phase2"]) == 1 and out["score"] == out["lines"][1]
    one = sb.compute(kstore.reader, make_state(as_of=shift(ENDS, minutes=30)).cutoff,
                     replace(settings.rules, keep_min_pairs=1), calendar)
    assert one["lines"][-6].endswith("; rule: keep it.") and one["lines"][-2].endswith(
        "0.377, lower is better; rule: fall back."), "as good as Phase 2 but no better than the plain average"
    assert one["weekly"] == one["lines"][-6:], "from 40 views, the keep-or-drop lines"


def test_technicals_is_judged_on_which_of_its_levels_the_tt_bar_buy_reached_first(kstore, settings, calendar):
    """Its resistance (Rs 424,000) is reached on 29 Oct, before its support (415,000) on 2 Nov: up, though the 7 days
    end down. Over the flat history neither level is ever reached first: the base rate says neither for sure."""
    flat_days(kstore)
    kstore.prices()
    rig = make_rig(kstore, settings)
    brief(rig)
    specialist(rig, "technicals")
    board(kstore, "2026-10-29T10:00:00Z", buy="424500")
    board(kstore, "2026-11-02T10:00:00Z", buy="414000")
    out = scores(kstore, settings, calendar, shift(ENDS, minutes=30))
    assert out["lines"][-4:-1] == [
        "technicals, days: mean Brier 0.240, log score -0.511 (1 scored); skill over the base rate 0.88 (1 with one)",
        "technicals: 1 scored 7-day level call (judged on level hits); skill over the base rate 0.88; rule: needs 40.",
        "Phase 3 vs Phase 2 and the specialists' plain average (7-day): skill n/a vs n/a; Brier n/a vs n/a, lower is "
        "better; rule: no base rate to judge against yet (needs 40, has 0)."], "technicals is no part of the average"


def test_a_level_reached_after_the_horizons_end_never_counts(kstore, settings, calendar):
    """The 7-day view ends 3 Nov at 18:00 PKT; its resistance is first reached two hours later."""
    flat_days(kstore)
    kstore.prices()
    brief(rig := make_rig(kstore, settings))
    specialist(rig, "technicals")
    board(kstore, "2026-11-03T10:00:00Z", buy="423000")
    board(kstore, "2026-11-03T15:00:00Z", buy="424500")
    special = [r.body for r in kstore.reader.records("report") if r.body["producer"]["name"] == "technicals"]
    for at in (shift(ENDS, minutes=30), shift(ENDS, days=1)):
        cutoff = make_state(as_of=at).cutoff
        history = {s: an.points(kstore.reader, cutoff, s) for s in ("tt_bar_buy", "parity")}
        (days, *_), _, _ = sb._scored(kstore.reader, cutoff, calendar, special, settings.rules, history, {})
        assert (days["horizon"], days["outcome"]) == ("days", "flat"), at


def test_the_level_base_rate_is_kept_for_its_own_reference_price():
    """A path rising 0.4% three days in five and falling 0.5% on the others: from 420,000 the resistance at 424,000
    is nearer than from 416,000, so the two base rates differ, cache or not."""
    pts, v = [], Decimal(400000)
    for i in range(200):
        v *= Decimal("1.004") if (i * 7) % 5 < 3 else Decimal("0.995")
        pts.append(an.Point(date(2026, 3, 1) + timedelta(days=i), v, ("x",)))
    history, day, cache = {"tt_bar_buy": pts, "parity": []}, date(2026, 9, 26), {}
    near, far = (sb.level_base(history, day, 7, Decimal(now), Decimal(415000), Decimal(424000), cache)
                 for now in (420000, 416000))
    assert near != far and far == sb.level_base(history, day, 7, Decimal(416000), Decimal(415000), Decimal(424000), {})


def test_keep_or_drop_waits_for_40_views_then_keeps_skill_and_rewrites_once_before_retiring(settings):
    def line(n, brier, rewritten=False, base=Decimal(2), name="news"):
        return sb._keep_line(name, [{"brier": Decimal(brier), "base": base}] * n, rewritten, settings.rules)
    assert line(39, "0.24") == "news: 39 scored 7-day views; skill over the base rate 0.88; rule: needs 40."
    assert line(40, "0.24") == "news: 40 scored 7-day views; skill over the base rate 0.88; rule: keep it."
    assert line(40, "2") == ("news: 40 scored 7-day views; skill over the base rate 0.00; rule: no skill: rewrite it "
                             "once, then retire it if it still has none.")
    assert line(40, "2", rewritten=True).endswith("; rule: retire it: no skill after its rewrite.")
    assert line(40, "0.2", base=None) == ("news: 40 scored 7-day views; skill over the base rate n/a; rule: no base "
                                          "rate to judge against yet."), "unknown skill is not no skill"
    assert line(1, "0.24", name="technicals") == ("technicals: 1 scored 7-day level call (judged on level hits); skill "
                                                  "over the base rate 0.88; rule: needs 40.")


def test_gate_g_names_each_condition_met_or_not_with_its_numbers(kstore, settings, calendar, monkeypatch):
    """Since the first Phase 2 view (27 Oct): a failed chain check and a data-gate stop before it do not count."""
    cutoff = make_state(as_of=shift(ENDS, minutes=30)).cutoff
    kstore.at("2026-06-02T00:00:00Z").writer.append_state("chain", "verify", {"ok": False, "checked": 1,
                                                                              "checked_at": "2026-06-02T00:00:00Z"})
    kstore.writer.append_run(Run(run_id="run_01JZ0000000000000000000000", root_run_id="run_01JZ0000000000000000000000",
                                 mode="live", kind="daily", scheduled_for="2026-06-01T07:00:00Z",
                                 status="no_decision_data"))
    kstore.at(ENDS).writer.append_state("chain", "verify", {"ok": True, "checked": 120, "checked_at": ENDS})
    real = sb.compute
    monkeypatch.setattr(sb, "compute", lambda *a: {"critic": "Critic: (its line).", "critic_keep": None,
                                                   "critic_rewritten": True, "first_view": RUN_AT,
                                                   "phase2": [{"brier": Decimal("0.38"), "base": Decimal(2)}] * 40})
    assert sb.gate_g(kstore.reader, cutoff, settings.rules, calendar, 20.0, 31.5) == [
        ("The critic", True, "Critic: (its line). It was rewritten."),
        ("Phase 2 baseline", True, "40 uncontested scored 7-day final views (40 needed); skill 0.81."),
        ("Weekly use", True, "Phase 2 uses 20.0% of the weekly budget; the specialists need about 2.5× that, 50.0%; "
                             "it must stay under 60%, where runs start cutting back. The plan's reading, which "
                             "includes your own Claude use: 31.5%."),
        ("Chain and data gate", True, "The record chain checks out (120 records, 3 Nov 2026, 18:00 PKT); 0 runs "
                                      "stopped by the data gate since the first Phase 2 view.")]
    assert sb.gate_g(kstore.reader, cutoff, settings.rules, calendar, 23.9, None)[2] == (
        "Weekly use", True, "Phase 2 uses 23.9% of the weekly budget; the specialists need about 2.5× that, 59.8%; it "
                            "must stay under 60%, where runs start cutting back."), "59.75% is under 60%"
    monkeypatch.setattr(sb, "compute", real)   # no view yet: everything counts
    conditions = sb.gate_g(kstore.reader, cutoff, settings.rules, calendar, None, None)
    assert [(name, met) for name, met, _ in conditions] == [("The critic", False), ("Phase 2 baseline", False),
                                                            ("Weekly use", False), ("Chain and data gate", False)]
    assert [why for _, _, why in conditions][1:] == [
        "0 uncontested scored 7-day final views (40 needed); skill n/a.",
        "Not known: no [budget.weekly] line in the admin config.",
        "The record chain failed 1 check, the last 2 Jun 2026, 05:00 PKT; 1 run stopped by the data gate since the "
        "first Phase 2 view."]


def test_a_contested_final_never_counts_toward_the_phase_2_baseline(kstore, settings, calendar):
    contested_run(kstore, settings)
    board(kstore, "2026-11-03T10:00:00Z", sell="426200", buy="425000")
    (_, (_, met, why), _, _) = sb.gate_g(kstore.reader, make_state(as_of=shift(ENDS, minutes=30)).cutoff,
                                         settings.rules, calendar, None, None)
    assert (met, why) == (False, "0 uncontested scored 7-day final views (40 needed); skill n/a.")


def test_each_call_is_scored_at_the_end_of_its_by(kstore, settings, calendar):
    """Stage 14, 17: the decided run's call (world spot above $3,900 by 22 Jan 2027, 60%) is checked by code at the end
    of `by` on the reading in force then: true or false, or unresolved without one read in the last 3 run days (the
    October reading is not one); Brier over the resolved."""
    full_run(kstore, settings)
    line = lambda at: next(x for x in scores(kstore, settings, calendar, at)["lines"]  # noqa: E731
                           if x.startswith("Calls:"))
    assert line(shift(ENDS, minutes=30)) == "Calls: 0 scored, 0 came true, 0 unresolved."
    assert line("2027-01-22T18:00:00Z") == "Calls: 0 scored, 0 came true, 0 unresolved.", "22 Jan ends 18:59:59 UTC"
    assert line("2027-01-22T19:00:00Z") == "Calls: 1 scored, 0 came true, 1 unresolved.", "never false for want of one"
    kstore.obs("gold.world.spot.usd_oz", "spot", "4061.16", "2027-01-21T12:00:00Z")
    assert line("2027-01-22T19:00:00Z") == "Calls: 1 scored, 1 came true, 0 unresolved, mean Brier 0.160."
    assert kstore.obs("gold.world.spot.usd_oz", "spot", "3850.00", "2027-01-22T10:00:00Z",
                      source_ts="2027-01-23T10:00:00Z").status == "suspect"
    assert line("2027-01-22T19:00:00Z") == "Calls: 1 scored, 1 came true, 0 unresolved, mean Brier 0.160.", "usable"
    kstore.obs("gold.world.spot.usd_oz", "spot", "3850.00", "2027-01-22T12:00:00Z")
    assert line("2027-02-01T07:00:00Z") == "Calls: 1 scored, 0 came true, 0 unresolved, mean Brier 0.360."


def test_each_version_of_a_call_is_scored_once_with_the_decisions_that_carried_it(kstore, settings, calendar,
                                                                                    monkeypatch):
    """Stage 17: two runs keep the call at 60%, a third revises it to 90%: two versions, each scored once."""
    import kfixtures
    from goldpaper.decision import ledger
    for i, (at, run_id) in enumerate(((shift(RUN_AT, days=-1), PREV_RUN_ID), (RUN_AT, RUN_ID),
                                      (shift(RUN_AT, days=1), "run_01M62ZMR00E4M2JBPP4EF0ZKYE"))):
        monkeypatch.setitem(kfixtures.THESIS, "confidence", "0.9" if i == 2 else "0.6")
        full_run(kstore, settings, run_id=run_id, as_of=at, decision=decide("HOLD", None))
    kstore.obs("gold.world.spot.usd_oz", "spot", "4061.16", "2027-01-21T12:00:00Z")
    cutoff = make_state(as_of="2027-01-22T19:00:00Z").cutoff
    xs = sb.call_scores(kstore.reader, cutoff, ledger.decisions(kstore.reader, cutoff))
    assert [(x["thesis"]["confidence"], len(x["decisions"]), x["outcome"]) for x in xs] == [("0.6", 2, True),
                                                                                             ("0.9", 1, True)]
    assert sb.calls(xs) == {"true": 2, "false": 0, "unresolved": 0, "brier": "0.085", "line": (
        "Calls: 2 scored, 2 came true, 0 unresolved, mean Brier 0.085.")}, "(0.16 + 0.01) / 2"


def test_a_stored_call_whose_by_is_no_date_is_skipped_not_fatal(kstore, settings, calendar, monkeypatch, caplog):
    """Review (Stage 14): a `by` like 31 Nov stored before code refused it: every later scoreboard still builds."""
    import kfixtures
    from goldpaper.records import write_tools as wt
    errors = wt.WriteTools._view_errors
    monkeypatch.setattr(wt.WriteTools, "_view_errors", lambda self, *a: [e for e in errors(self, *a)
                                                                       if e.field != "thesis/by"])
    monkeypatch.setitem(kfixtures.THESIS, "by", "2026-11-31")
    full_run(kstore, settings)
    out = scores(kstore, settings, calendar, "2027-01-22T19:00:00Z")
    assert not [x for x in out["lines"] if x.startswith("Calls:")] and (
        "the call's by '2026-11-31' is no date" in caplog.text), "skipped, logged, and every other line built"


def test_the_timing_score_weighs_our_buys_against_the_days_since_the_goal(kstore, settings, calendar):
    """Stage 14: what our buys since 24 Nov cost a tola, packing in, against the average TT-bar sell plus packing over
    the same days (daily closes)."""
    from goldpaper.decision import ledger
    cutoff = make_state(as_of="2026-11-27T13:00:00Z").cutoff
    assert ledger.timing(kstore.reader, cutoff, settings.rules) == "Buying since 24 Nov 2026: no purchase yet."
    full_run(kstore, settings, run_id="run_01M78Y5E004V1Z5A3QTQ9RFAD8", as_of="2026-11-25T07:00:00Z")
    full_run(kstore, settings, run_id="run_01M7BJMR8016G4GY1SKZP0BR4V", as_of="2026-11-26T07:00:00Z",
             overrides={(TT, "sell"): "430156", (TT, "buy"): "428956"})
    board(kstore, "2026-11-27T07:00:00Z", sell="440156", buy="438956")
    assert ledger.timing(kstore.reader, cutoff, settings.rules) == (
        "Bought 2 tolas at average Rs 428,156; the average TT-bar sell (+packing) over the same days was Rs 432,823.")
    assert ledger.timing(kstore.reader, cutoff, settings.rules) in scores(kstore, settings, calendar,
                                                                          cutoff.as_of)["lines"]


# --- Stage 17: each decision's frozen alternative and tag, scored against what happened

def _decided(rig, made, decision):
    """The draft, a critique with no objection, the final as drafted and the decision; its body."""
    ok(rig.tools.write_view(made))
    ok(as_critic(rig, critique()))
    ok(rig.tools.write_view(made | {"stage": "final", "answers": []}))
    ok(rig.tools.write_decision(decision))
    return rig.store.reader.record(rig.state.decision_id).body


LEVEL = {"price": "410000.00", "deadline": "2026-11-10", "crosses": "below"}


@pytest.mark.parametrize("made, decision, tag, alt", [
    (view(), decide(), "no_edge_step", {"action": "WAIT", "tolas": 1, "at": RUN_AT, "level": LEVEL}),   # 0.37% edge
    (view(action="HOLD", levels=[level(reach_chance="0.5")]), decide("HOLD", None), "wait_with_edge",
     {"action": "BUY", "tolas": 1, "at": RUN_AT, "price": "422156.00"}),
    (view(levels=[], no_level="(Illustrative) None."), decide(), "no_edge_step",
     {"action": "WAIT", "tolas": 1, "at": RUN_AT, "days": 7}),
])
def test_each_decision_stores_its_alternative_and_tag_when_made(kstore, settings, made, decision, tag, alt):
    body = _decided(goal_rig(kstore, settings), made, decision)
    assert (body["tag"], body["alternative"]) == (tag, alt)
    assert validate(body, "decision") == []


def test_a_wait_the_cash_cannot_act_on_has_no_alternative(kstore, settings):
    """Never a missed buy: after BUY 2 the cash buys no tola."""
    waited(kstore, settings, [level(reach_chance="0.5")], buy=2)
    body = _decided(goal_rig(kstore, settings), view(action="HOLD", levels=[], no_level="(Illustrative) Spent."),
                    decide("HOLD", None))
    assert (body["tag"], body["alternative"]) == ("cash_short", None)


def test_a_buy_is_scored_against_the_wait_it_weighed(kstore, settings):
    """Bought at Rs 424,156 a tola against waiting for Rs 410,000 by 10 Nov: open until the level or the deadline,
    unresolved with no price in force at the deadline, then the level the sell reached: Rs 12,156 dearer our way."""
    from goldpaper.decision import ledger
    _decided(goal_rig(kstore, settings), view(), decide())
    alt = lambda at: sb.alternatives(kstore.reader, make_state(as_of=at).cutoff,  # noqa: E731
                                     ledger.decisions(kstore.reader, make_state(as_of=at).cutoff), RULES)[0]["opp"]
    assert alt("2026-10-28T13:00:00Z") == "open"
    assert alt("2026-11-11T13:00:00Z") is None, "the October quote is no quote at the deadline"
    kstore.prices("2026-10-29T06:00:00Z", overrides={(TT, "sell"): "409000", (TT, "buy"): "407800"})   # 11:00 PKT
    assert alt("2026-10-30T13:00:00Z") == Decimal(410000) + 2000 - 424156


def test_a_buys_wait_for_a_level_above_is_reached_only_at_or_above_it(kstore, settings):
    """Review (Stage 17): a level crossed above (Rs 430,000) is not reached while the sell sits below it."""
    from goldpaper.decision import ledger
    body = _decided(goal_rig(kstore, settings), view(levels=[level(price="430000")]), decide())
    assert body["alternative"]["level"]["crosses"] == "above"
    c = make_state(as_of="2026-10-30T13:00:00Z").cutoff
    alt = lambda: sb.alternatives(kstore.reader, c, ledger.decisions(kstore.reader, c), RULES)[0]["opp"]  # noqa: E731
    kstore.prices("2026-10-29T06:00:00Z", overrides={(TT, "sell"): "425000", (TT, "buy"): "423800"})
    assert alt() == "open"
    kstore.prices("2026-10-30T06:00:00Z", overrides={(TT, "sell"): "430500", (TT, "buy"): "429300"})
    assert alt() == Decimal(430000) + 2000 - 424156


def test_a_wait_is_scored_by_the_next_buy_and_the_scorecard_counts_it_by_tag(kstore, settings):
    """Waited at Rs 422,156 (+ Rs 2,000 packing) with an edge; bought two days later at Rs 415,000: Rs 7,156 a tola
    cheaper our way. The buy's own wait is still open."""
    from goldpaper.decision import ledger
    _decided(goal_rig(kstore, settings), view(action="HOLD", levels=[level(reach_chance="0.5")]), decide("HOLD", None))
    later = shift(RUN_AT, days=2)
    rig = goal_rig(kstore, settings, as_of=later, run_id="run_01M62ZMR00E4M2JBPP4EF0ZKYE", sell="415000")
    _decided(rig, view(), decide())
    c = make_state(as_of=shift(later, hours=1)).cutoff
    assert [(a["tag"], a["opp"]) for a in sb.alternatives(kstore.reader, c, ledger.decisions(kstore.reader, c),
                                                          RULES)] == [("wait_with_edge", Decimal(7156)),
                                                                      ("no_edge_step", "open")]
    card = sb.scorecard(kstore.reader, c, RULES, {})["decisions"]
    assert (card["total"], card["scored"], card["tags"]) == (Decimal(7156), 1, [
        {"tag": "wait_with_edge", "n": 1, "mean": Decimal(7156)}])


def test_a_suspect_quote_never_scores_a_wait(kstore, settings):
    """Review (Stage 17): a suspect sell of Rs 4,221 on day 28 is no quote; the wait is scored on the usable sell of
    the day before, Rs 430,000: Rs 7,844 a tola dearer our way."""
    from goldpaper.decision import ledger
    _decided(goal_rig(kstore, settings), view(action="HOLD", levels=[level(reach_chance="0.5")]), decide("HOLD", None))
    kstore.prices("2026-11-23T06:00:00Z", overrides={(TT, "sell"): "430000", (TT, "buy"): "428800"})
    kstore.prices("2026-11-24T06:00:00Z", overrides={(TT, "sell"): "4221", (TT, "buy"): "4200"})
    assert kstore.reader.latest_observation(TT, "sell").status == "suspect"
    c = make_state(as_of="2026-11-24T14:00:00Z").cutoff
    assert sb.alternatives(kstore.reader, c, ledger.decisions(kstore.reader, c), RULES)[0]["opp"] == Decimal(-7844)


def test_the_emails_score_carries_the_calls_with_the_unresolved(kstore, settings, calendar):
    full_run(kstore, settings)
    assert scores(kstore, settings, calendar, "2027-01-22T19:00:00Z")["score"].endswith(
        "Calls: 1 scored, 0 came true, 1 unresolved.")
