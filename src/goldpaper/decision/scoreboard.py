"""The scoreboard (plan §3.8), code only and folded from the records readable at the cutoff, like the ledger. Every
view (draft and final) is scored at each horizon once it ends, under res.view.dir3.v1: its frozen reference TT-bar buy
against the last stored one by its end (none in the 3 market sessions before it: unresolved), up or down beyond its
frozen flat band, else flat; the three-class Brier and log score, and skill over the move_odds base rate of the
stored days before its own. Contested decisions are kept apart. Also: which level of each final view was hit first and
when, the critic's keep-or-drop line (D9) and the rules' benchmark beside buy-and-hold. With specialists: each one's
first passes the same way (technicals' on which of its levels the TT-bar buy reached first by the end), their plain
average, a keep-or-drop line for each and for Phase 3; Gate G's conditions; the voices' track records. dir3, brier,
log_score, level_outcome and score_call are the twins of reference.py."""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Callable, Mapping, Sequence

from goldpaper.config import Rules
from goldpaper.contracts import dec
from goldpaper.decision import ledger
from goldpaper.knowledge import analysis as an, cases, reports as rp, strategy
from goldpaper.knowledge.gate import observation_gate, readable, record_gate
from goldpaper.records.write_tools import CALL, LEVELS, SIGNALS
from goldpaper.timeutil import MarketCalendar, fmt_pkt, karachi_date, parse_utc, to_utc_str
from goldpaper.types import Cutoff, Observation, RunEvent, RunState

CLASSES = ("up", "flat", "down")
SESSIONS_BACK = 3
PLAIN = ("news", "voices", "macro", "local")   # the plain average's specialists; technicals' chances are level-first
CAVEAT = "40 views detect only large differences."


def dir3(start: Decimal, end: Decimal, band: Decimal) -> str:
    """reference.dir3."""
    return "up" if end > start + band else "down" if end < start - band else "flat"


def brier(chances: Mapping[str, Any], outcome: str) -> Decimal:
    """reference.brier: the three-class Brier score, 0 (sure and right) to 2."""
    return sum((dec(chances[k]) - (k == outcome)) ** 2 for k in CLASSES)


def log_score(chances: Mapping[str, Any], outcome: str, floor: Decimal) -> Decimal:
    """reference.log_score: ln of the chance given to what happened, never below ln(floor)."""
    return max(dec(chances[outcome]), floor).ln()


def _mean(xs: Sequence[Decimal]) -> str:
    return an._num(sum(xs) / len(xs), 3) if xs else "n/a"


def _end(store: Any, cutoff: Cutoff, ref: Mapping[str, Any], ends_at: str, calendar: MarketCalendar) -> Decimal | None:
    """The last reading of the reference series stored by the cutoff and observed by ends_at, within the 3 market
    sessions before it."""
    o = store.latest_observation(ref["series"], ref["side"], stored_by=cutoff.as_of, observed_by=ends_at, usable=True)
    if o is None or not readable(observation_gate(o), cutoff.gate_run()):
        return None
    day, sessions = karachi_date(ends_at), 0
    while day > karachi_date(o.observed_at):
        sessions, day = sessions + calendar.is_session(day), day - timedelta(days=1)
    return dec(o.value) if sessions < SESSIONS_BACK else None


def _first(history: Mapping[str, list], key: tuple, rate: Callable[[list], dict | None], cache: dict
           ) -> dict | None:
    """rate over the TT-bar buy's closes, else parity's while it is None (too short); cached by series and key."""
    for series, pts in history.items():
        if (k := (series, *key)) not in cache:
            cache[k] = rate(pts)
        if cache[k] is not None:
            return cache[k]
    return None


def _base(history: Mapping[str, list], view: Mapping[str, Any], days: int, band_pct: Decimal, cache: dict
          ) -> dict | None:
    """The move_odds shares from the days before the view's day, on the TT-bar buy, else parity; None while too
    short. history: each series' daily closes at the scoreboard's cutoff, read once."""
    day, band = karachi_date(view["as_of"]), band_pct.quantize(Decimal("0.01"))

    def rate(pts: list) -> dict | None:
        try:
            return an.move_odds(pts[:bisect_left([p.day for p in pts], day)], days, band)
        except ValueError:
            return None
    return _first(history, ("move", day, days, band), rate, cache)


def level_base(history: Mapping[str, list], day: date, days: int, now: Decimal, support: Decimal | None,
               resistance: Decimal | None, cache: dict) -> dict | None:
    """Technicals' base rate, as its question shows it and its views are scored against: over the closes before
    `day` (the TT-bar buy's, else parity's), the share of `days`-day windows that first reach the resistance (up), the
    support (down) or neither (flat), at the levels' distances from `now`; None below MIN_WINDOWS windows."""
    def rate(pts: list) -> dict | None:
        _, hits, ends = an._first_hits([p for p in pts if p.day < day], days, now, resistance or Decimal("Infinity"),
                                       support or Decimal(0))
        n = len(hits) + len(ends)
        return {"up": Decimal(sum(hits)) / n, "flat": Decimal(len(ends)) / n,
                "down": Decimal(len(hits) - sum(hits)) / n} if n >= an.MIN_WINDOWS else None
    return _first(history, ("levels", day, days, now, support, resistance), rate, cache)


def _levels_hit(store: Any, cutoff: Cutoff, view: Mapping[str, Any], until: str) -> str | None:
    """'buy 1 tola if the case holds on 28 Oct 2026, 15:00 PKT': the first level crossed after the view and before `until`, else None."""
    first = None
    for lv in view["extensions"][SIGNALS]["levels"]:
        price, above = dec(lv["price"]), lv["crosses"] == "above"
        for o in store.select(Observation, "observation", [
                ("name = ?", lv["board"]["series"]), ("side = ?", lv["board"]["side"]), ("mode = ?", "live"),
                ("observed_at > ?", view["as_of"]), ("observed_at <= ?", until), ("stored_at <= ?", cutoff.as_of),
                ("status != ?", "suspect")], "observed_at"):
            if (dec(o.value) >= price if above else dec(o.value) <= price) and (not first or o.observed_at < first[0]):
                first = (o.observed_at, lv["label"])
                break
    return f"{first[1]} on {fmt_pkt(first[0])}" if first else None


def _benchmark(store: Any, cutoff: Cutoff, decisions: Sequence[Any], tt_buy: Decimal, rules: Rules) -> list[str]:
    """Each rule's paper book from the first decision on: at each decision's TT-bar prices, all in (whole tolas, plus
    packing) when the rule held at the last close before that day, all out when it did not."""
    pts = [p for p in an.points(store, cutoff, "parity") if not p.monthly]
    held, days, out = strategy.states(pts), [p.day for p in pts], []
    for rule, st in held.items():
        book, trades = ledger.Book(rules.start_cash_pkr), 0
        for d in decisions:
            i = bisect_left(days, karachi_date(d.as_of)) - 1
            tt = {m["side"]: dec(m["value"]) for m in d.body["market_conditions"] if m["name"] == rp.TT_SERIES}
            each, now = tt["sell"] + rules.packing_per_tola_pkr, st[i] if i >= 0 else None
            if now and not book.tolas and (n := int(book.cash // each)):
                book, trades = ledger.apply(book, "BUY", n, n * each), trades + 1
            elif now is False and book.tolas:
                book, trades = ledger.apply(book, "SELL", book.tolas, book.tolas * tt["buy"]), trades + 1
        out.append(f"{rule} ({strategy.RULES[rule]}): {rp.fmt_rs(book.net_worth(tt_buy))}, {trades} trade"
                   f"{'s' * (trades != 1)}")
    n, value = ledger.benchmark(ledger.anchor(decisions), tt_buy, rules)
    return out + [f"buy-and-hold: {rp.fmt_rs(value)} ({n} tola{'s' * (n != 1)})"]


def _fresh(store: Any, cutoff: Cutoff, at: str, read: Callable[[RunState], Any]) -> Any:
    """read() at `at` when its reading was read within the last END_SESSIONS run days before it (cases' rule), else
    None: a reading in force then, never an old one."""
    w = read(RunState(cutoff=replace(cutoff, as_of=at)))
    o = w[0] if isinstance(w, tuple) else w
    return w if o is not None and cases.run_days(o.observed_at, at, cases.calendar()) < cases.END_SESSIONS else None


def call_scores(store: Any, cutoff: Cutoff, decisions: Sequence[Any]) -> list[dict]:
    """Each version of a call (a decision's final view's thesis: test, by, confidence; a revision is a new one) once,
    with the decisions that carried it; scored at the end of `by` (Stage 17): outcome True or False on the reading in
    force then, None (unresolved) without one, "open" before. A call whose `by` is no date is skipped (logged)."""
    out: dict = {}
    for d in decisions:
        v = d.body.get("view_ref") and store.record(d.body["view_ref"])
        if v and (t := v.body["extensions"][SIGNALS].get("thesis")) and rp.call_day(t):
            key = (tuple(sorted(t["test"].items())), t["by"], t["confidence"])
            out.setdefault(key, {"thesis": t, "decisions": []})["decisions"].append(d.record_id)
    for x in out.values():
        t, end = x["thesis"], rp.model_time(x["thesis"]["by"], end=True)
        w = _fresh(store, cutoff, end, lambda st: rp.watched(store, st, t["test"])) if end <= cutoff.as_of else 0
        x["outcome"] = "open" if w == 0 else w and rp.OPS[t["test"]["op"]](w[1], dec(t["test"]["threshold"]))
    return list(out.values())


def calls(xs: Sequence[dict]) -> str | None:
    """call_scores() as 'Calls: n scored, k came true, u unresolved, mean Brier …' (Brier over the resolved); None
    before a call."""
    done = [x for x in xs if x["outcome"] != "open"]
    known = [(dec(x["thesis"]["confidence"]), int(x["outcome"])) for x in done if x["outcome"] is not None]
    return (f"Calls: {len(done)} scored, {sum(o for _, o in known)} came true, {len(done) - len(known)} unresolved"
            + f", mean Brier {_mean([(p - o) ** 2 for p, o in known])}" * bool(known) + ".") if xs else None


def alternatives(store: Any, cutoff: Cutoff, decisions: Sequence[Any], rules: Rules) -> list[dict]:
    """Each decision's frozen alternative (Stage 17) against what happened, same tolas and packing: opp, the cost a
    tola it would have added (positive: our path was cheaper), None when a quote is missing, "open" before it can be
    told. A HOLD's path: the next BUY fills for those tolas within 28 days, else the day-28 quote; a BUY's alternative
    wait: its level if the sell reached it (counter open) by the deadline, else the quote then (no level: 7 days on)."""
    pack, out = rules.packing_per_tola_pkr, []
    quote = lambda at: _fresh(store, cutoff, at, lambda st: rp.readable_latest(  # noqa: E731
        store, st, rp.TT_SERIES, "sell")) if at <= cutoff.as_of else "open"
    for i, d in enumerate(decisions):
        if not (alt := d.body.get("alternative")):
            continue
        n, at = alt["tolas"], alt["at"]
        if alt["action"] == "BUY":   # we waited
            end, left, paid = to_utc_str(parse_utc(at) + timedelta(days=28)), n, Decimal(0)
            for x in (x for x in decisions[i + 1:] if x.body["action"] == "BUY" and x.as_of <= end and left):
                k = min(left, x.body["tolas"])
                paid, left = paid + k * dec(x.body["fill"]["amount"]) / x.body["tolas"], left - k
            q = quote(end) if left else None
            opp = q if left and (q == "open" or q is None) else dec(alt["price"]) + pack - (
                paid + (left * (dec(q.value) + pack) if left else 0)) / n
        else:   # we bought
            lv, ours = alt.get("level"), dec(d.body["fill"]["amount"]) / d.body["tolas"]
            end = rp.model_time(lv["deadline"], end=True) if lv else to_utc_str(parse_utc(at) + timedelta(days=7))
            hit = lv and any(dec(o.value) <= dec(lv["price"]) and o.observed_at > at and "market_closed" not in o.flags
                             for o in an.readings(store, replace(cutoff, as_of=min(end, cutoff.as_of)), rp.TT_SERIES,
                                                  "sell", at, usable=True))
            q = dec(lv["price"]) if hit else quote(end)
            opp = q if q == "open" or q is None else (q if hit else dec(q.value)) + pack - ours
        out.append({"decision": d.record_id, "as_of": d.as_of, "action": d.body["action"], "tag": d.body.get("tag"),
                    "tolas": n, "opp": opp})
    return out


def scorecard(store: Any, state: RunState, rules: Rules) -> dict:
    """The Account page's scorecard (Stage 17), code only: the calls true, false and unresolved with their Brier; each
    decision against its frozen alternative, in all (rupees) and by tag (n, mean a tola); steady weekly buying and
    everything on the first day beside ours, from the period's start; the periods and the headline."""
    cutoff, decisions = state.cutoff, ledger.decisions(store, state.cutoff)
    xs = [x for x in call_scores(store, cutoff, decisions) if x["outcome"] != "open"]
    known = [(dec(x["thesis"]["confidence"]), int(x["outcome"])) for x in xs if x["outcome"] is not None]
    alts = alternatives(store, cutoff, decisions, rules)
    done = [a for a in alts if isinstance(a["opp"], Decimal)]
    s, pack = ledger.summary(state, store, rules), rules.packing_per_tola_pkr
    tags = {a["tag"]: [b["opp"] for b in done if b["tag"] == a["tag"]] for a in done}
    return {"calls": {"true": sum(o for _, o in known), "false": sum(1 - o for _, o in known),
                      "unresolved": len(xs) - len(known), "brier": _mean([(p - o) ** 2 for p, o in known])},
            "decisions": {"rows": alts[-10:], "total": sum(a["opp"] * a["tolas"] for a in done), "scored": len(done),
                          "unresolved": sum(a["opp"] is None for a in alts),
                          "tags": [{"tag": t, "n": len(v), "mean": sum(v) / len(v)} for t, v in tags.items()]},
            "benchmarks": s.get("net_worth") is not None and {
                "ours": {"entry": s["book"].average_cost(), "worth": s["net_worth"]},
                "weekly": {"entry": s["weekly"][2], "worth": s["weekly"][1]},
                "first_day": s["hold"] and {"entry": s["first"] + pack, "worth": s["hold"][1]}},
            "periods": ledger.periods(store, rules, cutoff), "headline": ledger.headline(store, cutoff, rules)}


def level_outcome(closes: Sequence[Decimal], support: Decimal | None, resistance: Decimal | None) -> str:
    """reference.level_outcome: up when a close reaches the resistance before any reaches the support, down the other
    way, else flat (a missing level is never reached)."""
    for x in closes:
        if resistance is not None and x >= resistance:
            return "up"
        if support is not None and x <= support:
            return "down"
    return "flat"


def score_call(start: Decimal, end: Decimal, path: Sequence[Decimal], target: Decimal | None, direction: str,
               band_pct: Decimal) -> dict:
    """reference.score_call: a voice's call at its resolve_by. Right when what happened from the price at the claim to
    the price at resolve_by, beyond a dead band of band_pct% of the first, is its direction; its target reached when
    a close on the way got there (up or down calls only); its level error how far the end is from the target, in %."""
    happened = dir3(start, end, start * band_pct / 100)
    reached = None if target is None or direction == "flat" else any(
        x >= target if direction == "up" else x <= target for x in path)
    return {"right": happened == direction, "target_reached": reached,
            "level_error_pct": None if target is None else abs(end - target) / target * 100}


def _scored(store: Any, cutoff: Cutoff, calendar: MarketCalendar, views: Sequence[Mapping[str, Any]], rules: Rules,
            history: Mapping[str, list], cache: dict, contested: set = frozenset()) -> tuple[list[dict], int, int]:
    """(scored, still open, unresolved): each view's horizons once they end, on the frozen reference and band; a view
    with code's levels (technicals) on which level the TT-bar buy reached first by the end (its closes before the
    end's day, then the reading at the end), against the base rate of reaching it first, not on direction."""
    scored, open_, unresolved = [], 0, 0
    for v in views:
        lv, day = v["extensions"].get(LEVELS), karachi_date(v["as_of"])
        for h in v["views"]:
            if h["ends_at"] > cutoff.as_of:
                open_ += 1
                continue
            start, band = dec(h["reference"]["value"]), dec(h["flat_band"])
            if (end := _end(store, cutoff, h["reference"], h["ends_at"], calendar)) is None:
                unresolved += 1
                continue
            if lv is None:
                outcome, base = dir3(start, end, band), _base(history, v, h["days"], band / start * 100, cache)
            elif lv["support"] is None and lv["resistance"] is None:
                continue                                      # no level to reach: nothing to judge
            else:
                sup, res = (lv[k] and dec(lv[k]) for k in ("support", "resistance"))
                closes = [p.value for p in history["tt_bar_buy"] if day < p.day < karachi_date(h["ends_at"])]
                outcome = level_outcome([*closes, end], sup, res)
                base = level_base(history, day, h["days"], start, sup, res, cache)
            scored.append({"view": v["report_id"], "root": v["run"]["root_run_id"], "run": v["run"]["parent_run_id"],
                           "producer": v["producer"]["name"], "version": v["producer"]["version"],
                           "stage": v.get("opinion_stage"), "horizon": h["horizon"], "outcome": outcome,
                           "brier": brier(h["chances"], outcome),
                           "log": log_score(h["chances"], outcome, rules.log_score_floor),
                           "base": base and brier(base, outcome), "contested": v["report_id"] in contested})
    return scored, open_, unresolved


def _skill(xs: Sequence[dict]) -> Decimal | None:
    """Skill over the base rate: 1 - their Brier sum over the base rate's, on the views with a base rate."""
    pairs = [(x["brier"], x["base"]) for x in xs if x["base"] is not None]
    base = sum(b for _, b in pairs)
    return 1 - sum(b for b, _ in pairs) / base if base else None


def _two(s: Decimal | None) -> str:
    return "n/a" if s is None else an._num(s, 2)


def _line(label: str, xs: Sequence[dict]) -> str:
    """'days, final: mean Brier 0.380, log score -0.693 (1 scored); skill over the base rate 0.81 (1 with one)'."""
    s = _skill(xs)
    return (f"{label}: mean Brier {_mean([x['brier'] for x in xs])}, log score {_mean([x['log'] for x in xs])} "
            f"({len(xs)} scored); skill over the base rate {_two(s)}"
            + f" ({sum(x['base'] is not None for x in xs)} with one)" * (s is not None))


def _phase3(store: Any) -> set[str]:
    """The cycle runs that had specialists on: their precheck."""
    return {e.run_id for e in store.select(RunEvent, "run_event", [("type = ?", "precheck")], "run_id")
            if e.data.get("check") == "specialists"}


def compute(store: Any, cutoff: Cutoff, rules: Rules, calendar: MarketCalendar) -> dict:
    """The scored views and the report lines at the cutoff (the scoreboard tool shows as_of, scored, open, unresolved
    and lines); the email's score line; the critic's keep rule; Phase 2's uncontested 7-day finals; with specialists,
    their lines and the weekly email's (their count before 40 views, then their keep-or-drop lines)."""
    run = cutoff.gate_run()
    reports = [r.body for r in store.records("report") if readable(record_gate(r), run)]
    views = [b for b in reports if b["producer"]["name"] == "predictor" and b.get("opinion_stage")]
    decisions = ledger.decisions(store, cutoff)
    contested = {d.body.get("view_ref") for d in decisions if d.body.get("contested")}
    cache: dict = {}
    history = {s: an.points(store, cutoff, s) for s in ("tt_bar_buy", "parity")}
    scored, open_, unresolved = _scored(store, cutoff, calendar, views, rules, history, cache, contested)
    per = [_line(f"{h}, {stage}", s) for h, _ in rp.HORIZONS for stage in ("final", "draft")
           if (s := [x for x in scored if (x["horizon"], x["stage"]) == (h, stage) and not x["contested"]])]
    lines = [f"Views scored: {len(scored)} horizon calls ({open_} still open, {unresolved} unresolved).", *per]
    if c := [x for x in scored if x["contested"]]:
        lines.append(f"Contested decisions, kept apart: {len(c)} final calls, mean Brier "
                     f"{_mean([x['brier'] for x in c])}.")
    critic, critic_keep = _critic(scored, views, rules)
    lines.append(critic)
    finals = [v for v in views if v["opinion_stage"] == "final"]
    hits = [_levels_hit(store, cutoff, v, nxt["as_of"] if nxt else cutoff.as_of)
            for v, nxt in zip(finals, [*finals[1:], None])]
    n = sum(bool(v["extensions"][SIGNALS]["levels"]) for v in finals)
    lines.append(f"Levels: {sum(map(bool, hits))} of {n} final views with levels had one hit before the next one"
                 + "".join(f"; last: {h}" for h in [h for h in hits if h][-1:]) + ".")
    xs = call_scores(store, cutoff, decisions)
    call_line = calls(xs) if any(x["outcome"] != "open" for x in xs) else None   # the email's, once one is scored
    lines += [x for x in [cases.scores(store, cutoff), calls(xs)] if x]
    alts = alternatives(store, cutoff, decisions, rules)
    done = [a for a in alts if isinstance(a["opp"], Decimal)]
    lines += [f"Decisions against their alternatives: {len(done)} scored, {sum(a['opp'] is None for a in alts)} "
              f"unresolved; our path {rp.fmt_rs(sum(a['opp'] * a['tolas'] for a in done), signed=True)} in all "
              "(positive: cheaper than the alternative)."] * bool(alts)
    lines += [ledger.timing(store, cutoff, rules)] * bool(decisions)
    buy = rp.readable_latest(store, RunState(cutoff=cutoff), rp.TT_SERIES, "buy")
    if decisions and buy is not None:
        lines.append("Rule benchmarks from the first decision (parity rules, our TT-bar fills and costs): "
                     + "; ".join(_benchmark(store, cutoff, decisions, dec(buy.value), rules)) + ".")
    week = [x for x in scored if (x["horizon"], x["stage"], x["contested"]) == ("days", "final", False)]
    phase3 = _phase3(store)
    phase2 = [x for x in week if x["run"] not in phase3]
    critics = {b["producer"]["version"] for b in reports if b["producer"]["name"] == "critic"}
    out = {"as_of": cutoff.as_of, "scored": len(scored), "open": open_, "unresolved": unresolved,
           "score": "; ".join(x for x in (per[0] if per else None, call_line) if x) or None,   # with the unresolved
           "critic": critic, "critic_keep": critic_keep,
           "critic_rewritten": len(critics) > 1, "phase2": phase2, "first_view": views[0]["as_of"] if views else None,
           "weekly": []}
    if special := [b for b in reports if b["producer"]["kind"] == "agent" and "continuity" in b]:
        more, out["weekly"] = _specialists(store, cutoff, calendar, rules, history, cache, special, week, phase3,
                                           phase2)
        lines += more
    return out | {"lines": lines}


def gate_g(store: Any, cutoff: Cutoff, rules: Rules, calendar: MarketCalendar, own_pct: float | None,
           plan_pct: float | None) -> list[tuple[str, bool, str]]:
    """Gate G (plan §3.8, D16), each condition (name, met, its numbers): the critic's keep rule met or the critic
    rewritten; 40+ uncontested scored 7-day final views of Phase 2; Phase 2's weekly use (our own count against
    [budget.weekly]) × 2.5 under the share where runs start cutting back; since the first Phase 2 view, no failed
    record-chain check and no run stopped by the data gate."""
    s, need = compute(store, cutoff, rules, calendar), rules.keep_min_pairs
    n, skill, since = len(s["phase2"]), _skill(s["phase2"]), s["first_view"]
    use = None if own_pct is None else Decimal(str(own_pct)) * rules.gate_use_factor
    plan = "" if plan_pct is None else f" The plan's reading, which includes your own Claude use: {plan_pct:.1f}%."
    chain = store.state("chain", "verify")   # a failed check since the first view, or the latest one
    bad = [r for r in store.state_rows("chain", "verify", since) if not r["ok"]] or [chain] * bool(
        chain and not chain["ok"])
    stopped = sum(r.status == "no_decision_data" for r in store.runs(since=since))
    return [("The critic", bool(s["critic_keep"]) or s["critic_rewritten"],
             s["critic"] + " It was rewritten." * s["critic_rewritten"]),
            ("Phase 2 baseline", n >= need, f"{n} uncontested scored 7-day final view{'s' * (n != 1)} ({need} "
                                            f"needed); skill {_two(skill)}."),
            ("Weekly use", use is not None and use < rules.weekly_usage_degrade_pct,
             ("Not known: no [budget.weekly] line in the admin config." if use is None else
              f"Phase 2 uses {own_pct:.1f}% of the weekly budget; the specialists need about {rules.gate_use_factor}× "
              f"that, {use:.1f}%; it must stay under {rules.weekly_usage_degrade_pct}%, where runs start cutting "
              "back.") + plan),
            ("Chain and data gate", bool(chain) and not bad and not stopped,
             ("The record chain was never checked" if not chain else
              f"The record chain failed {len(bad)} check{'s' * (len(bad) != 1)}, the last "
              f"{fmt_pkt(bad[-1]['checked_at'])}" if bad else
              f"The record chain checks out ({chain['checked']} records, {fmt_pkt(chain['checked_at'])})")
             + f"; {stopped} run{'s' * (stopped != 1)} stopped by the data gate since the first Phase 2 view.")]


def _keep_line(name: str, xs: Sequence[dict], rewritten: bool, rules: Rules) -> str:
    """D9 for one specialist on its latest version's 7-day views: keep it with skill over the base rate, else rewrite
    it once, then retire it if it still has none (technicals judged on level hits)."""
    s, n, levels = _skill(xs), len(xs), name == rp.TECHNICALS
    rule = (f"needs {rules.keep_min_pairs}" if n < rules.keep_min_pairs else "no base rate to judge against yet"
            if s is None else "keep it" if s > 0 else "retire it: no skill after its rewrite" if rewritten
            else "no skill: rewrite it once, then retire it if it still has none")
    return (f"{name}: {n} scored 7-day {'level call' if levels else 'view'}{'s' * (n != 1)}"
            f"{' (judged on level hits)' * levels}; skill over the base rate {_two(s)}; rule: {rule}.")


def _specialists(store: Any, cutoff: Cutoff, calendar: MarketCalendar, rules: Rules, history: Mapping[str, list],
                 cache: dict, special: Sequence[Mapping[str, Any]], week: Sequence[dict], phase3: set,
                 phase2: Sequence[dict]) -> tuple[list[str], list[str]]:
    """Each specialist's scores by horizon on its first passes (code's question, one a run, never a follow-up's
    answer) and its keep-or-drop line on its latest version's 7-day views (versions from its stored Reports); the plain
    average (the trimmed mean of news, voices, macro and local, in the runs where all four gave a first pass); Phase 3
    against Phase 2 and the plain average on their common runs. And the weekly email's lines."""
    firsts = {(b["producer"]["name"], b["run"]["root_run_id"]): b for b in special
              if b["request"]["question"] is None and b.get("views")}
    scored = _scored(store, cutoff, calendar, list(firsts.values()), rules, history, cache)[0]
    lines, keep, counts = [], [], []
    for name in dict.fromkeys(b["producer"]["name"] for b in special):
        mine = [x for x in scored if x["producer"] == name]
        lines += [_line(f"{name}, {h}", s) for h, _ in rp.HORIZONS if (s := [x for x in mine if x["horizon"] == h])]
        versions = [b["producer"]["version"] for b in special if b["producer"]["name"] == name]
        latest = [x for x in mine if (x["horizon"], x["version"]) == ("days", versions[-1])]
        keep.append(_keep_line(name, latest, len(set(versions)) > 1, rules))
        counts.append(len(latest))
    runs: dict[str, dict] = {}
    for (name, root), b in firsts.items():
        if name in PLAIN:
            runs.setdefault(root, {})[name] = b
    plain = [dict(bs["news"], report_id=f"plain average {root}", extensions={},
                  producer={"name": "plain average", "version": ""},
                  views=[dict(h, chances=rp.trimmed_mean([v["chances"] for b in bs.values() for v in b["views"]
                                                          if v["horizon"] == h["horizon"]]))
                         for h in bs["news"]["views"]])
             for root, bs in runs.items() if len(bs) == len(PLAIN)]
    avg = _scored(store, cutoff, calendar, plain, rules, history, cache)[0]
    lines += [_line(f"plain average, {h}", s) for h, _ in rp.HORIZONS if (s := [x for x in avg if x["horizon"] == h])]
    days = [x for x in avg if x["horizon"] == "days"]
    common = {x["root"] for x in days} & {x["root"] for x in week if x["run"] in phase3}
    orch, avg = ([x for x in xs if x["root"] in common] for xs in (week, days))
    a, b = _skill(orch), _skill(phase2)
    rule = ("no base rate to judge against yet" if a is None or b is None else "keep Phase 3" if a >= b and sum(
        x["brier"] for x in orch) / len(orch) < sum(x["brier"] for x in avg) / len(avg) else "fall back")
    keep.append(f"Phase 3 vs Phase 2 and the specialists' plain average (7-day): skill {_two(a)} vs {_two(b)}; Brier "
                f"{_mean([x['brier'] for x in orch])} vs {_mean([x['brier'] for x in avg])}, lower is better; rule: "
                f"{rule}" + f" (needs {rules.keep_min_pairs}, has {len(orch)})" * (len(orch) < rules.keep_min_pairs)
                + ".")
    keep.append(CAVEAT)
    weekly = keep if max(counts) >= rules.keep_min_pairs else [
        f"Specialists: {max(counts)} of {rules.keep_min_pairs} scored 7-day views before keep-or-drop."]
    return lines + keep, weekly


def _critic(scored: Sequence[dict], views: Sequence[Mapping[str, Any]], rules: Rules) -> tuple[str, bool | None]:
    """D9: keep the critic if, after 40+ scored 7-day draft and final pairs, the final's mean Brier is no worse than
    the draft's and 20-80% of objections are accepted; else rewrite it once, then retire it. With whether it is kept
    (None before 40 pairs)."""
    days = {(x["root"], x["stage"]): x["brier"] for x in scored if x["horizon"] == "days"}
    pairs = [(days[r, "draft"], days[r, "final"]) for r, s in days if s == "final" and (r, "draft") in days]
    answers = [a for v in views if v["opinion_stage"] == "final" for a in v["extensions"][SIGNALS]["answers"]]
    took = sum(a["verdict"] == "accept" for a in answers)
    pct = Decimal(took * 100) / len(answers) if answers else None
    text = (f"Critic: {len(pairs)} scored 7-day draft and final pairs (the rule needs {rules.keep_min_pairs}); final "
            f"mean Brier {_mean([f for _, f in pairs])} against the draft's {_mean([d for d, _ in pairs])}; "
            f"{took} of {len(answers)} objections accepted" + (f" ({an._num(pct)}%)" if pct is not None else ""))
    if len(pairs) < rules.keep_min_pairs:
        return text + ".", None
    lo, hi = rules.critic_accept_pct
    keep = sum(f for _, f in pairs) <= sum(d for d, _ in pairs) and pct is not None and lo <= pct <= hi
    return text + (": keep it." if keep else ": rewrite it once, then retire it if it still fails."), keep


def track_records(store: Any, cutoff: Cutoff, rules: Rules, calendar: MarketCalendar
                  ) -> dict[str, dict[str, list[dict]]]:
    """Each listed forecaster's scorable calls (voice/call@1) scored at their resolve_by, by horizon (days, weeks,
    months by the time from said_at to resolve_by, else longer): the end is the last usable reading by resolve_by
    within 3 market sessions (else not scored yet); a call found again in a later pass counts once."""
    seen, out = set(), {}
    calls = [f["extensions"][CALL] for r in store.records("report") if readable(record_gate(r), cutoff.gate_run())
             for f in r.body["findings"] if CALL in f["extensions"]]
    for x in calls:
        p, key = x["price_at_claim"], (x["forecaster_id"], x["said_at"], x["series"], x["target"] and dec(x["target"]),
                                       x["direction"], x["resolve_by"])
        if not x["scorable"] or not p or x["resolve_by"] > cutoff.as_of or key in seen:
            continue
        if (end := _end(store, cutoff, p, x["resolve_by"], calendar)) is None:
            continue
        seen.add(key)
        path = [dec(o.value) for _, o in an.day_closes(store, cutoff, p["series"], p["side"], since=x["said_at"],
                                                       usable=True) if o.observed_at <= x["resolve_by"]]
        days = (parse_utc(x["resolve_by"]) - parse_utc(x["said_at"])).days
        horizon = next((h for h, d in rp.HORIZONS if days <= d), "longer")
        out.setdefault(x["forecaster_id"], {}).setdefault(horizon, []).append(score_call(
            dec(p["value"]), end, [*path, end], x["target"] and dec(x["target"]), x["direction"],
            rules.call_dead_band_pct))
    return out


def track_record(scores: Mapping[str, Sequence[dict]], least: int) -> str:
    """'days: 4 of 6 right, target reached 2 of 5, mean level error 3.1%' for each horizon with `least` scored calls;
    else 'no horizon has 5 scored calls yet'."""
    parts = []
    for h in [h for h, _ in rp.HORIZONS] + ["longer"]:
        if len(xs := scores.get(h, [])) >= least:
            t = [x["target_reached"] for x in xs if x["target_reached"] is not None]
            e = [x["level_error_pct"] for x in xs if x["level_error_pct"] is not None]
            parts.append(f"{h}: {sum(x['right'] for x in xs)} of {len(xs)} right, target reached {sum(t)} of "
                         f"{len(t)}, mean level error " + (f"{an._num(sum(e) / len(e), 1)}%" if e else "n/a"))
    return "; ".join(parts) or f"no horizon has {least} scored calls yet"
