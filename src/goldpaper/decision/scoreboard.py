"""The scoreboard (plan §3.8), code only and folded from the records readable at the cutoff, like the ledger. Every
view (draft and final) is scored at each horizon once it ends, under res.view.dir3.v1: its frozen reference TT-bar buy
against the last stored one by its end (none in the 3 market sessions before it: unresolved), up or down beyond its
frozen flat band, else flat; the three-class Brier and log score, and skill over the move_odds base rate of the
stored days before its own. Contested decisions are kept apart. Also: which level of each final view was hit first and
when, the critic's keep-or-drop line (D9) and the rules' benchmark beside buy-and-hold. With specialists: each one's
views the same way (technicals' on which of its levels was reached first), their trimmed-mean baseline, a keep-or-drop
line for each and for Phase 3; Gate G's conditions; the voices' track records. dir3, brier, log_score, level_outcome
and score_call are the twins of reference.py."""

from __future__ import annotations

from bisect import bisect_left
from datetime import timedelta
from decimal import Decimal
from typing import Any, Mapping, Sequence

from goldpaper.config import Rules
from goldpaper.contracts import dec
from goldpaper.decision import ledger
from goldpaper.knowledge import analysis as an, reports as rp, strategy
from goldpaper.knowledge.gate import observation_gate, readable, record_gate
from goldpaper.records.write_tools import CALL, LEVELS, SIGNALS
from goldpaper.timeutil import MarketCalendar, fmt_pkt, karachi_date, parse_utc
from goldpaper.types import Cutoff, Observation, RunState

CLASSES = ("up", "flat", "down")
SESSIONS_BACK = 3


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


def _base(history: Mapping[str, list], view: Mapping[str, Any], days: int, band_pct: Decimal, cache: dict
          ) -> dict | None:
    """The move_odds shares from the days before the view's day, on the TT-bar buy, else parity; None while too
    short. history: each series' daily closes at the scoreboard's cutoff, read once."""
    day = karachi_date(view["as_of"])
    for series, pts in history.items():
        if (key := (series, day, days, band_pct.quantize(Decimal("0.01")))) not in cache:
            try:
                cache[key] = an.move_odds(pts[:bisect_left([p.day for p in pts], day)], days, key[3])
            except ValueError:
                cache[key] = None
        if cache[key] is not None:
            return cache[key]
    return None


def _levels_hit(store: Any, cutoff: Cutoff, view: Mapping[str, Any], until: str) -> str | None:
    """'BUY 1 on 28 Oct 2026, 15:00 PKT': the first level crossed after the view and before `until`, else None."""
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
    with code's levels (technicals) on which level the TT-bar buy's closes reached first, against the base rate of
    reaching them, not on direction."""
    scored, open_, unresolved = [], 0, 0
    for v in views:
        lv = v["extensions"].get(LEVELS)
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
            elif (lv["support"], lv["resistance"]) == (None, None):
                continue                                      # no level to reach: nothing to judge
            else:
                outcome, base = _levels(history, v, h, lv, cache)
            scored.append({"view": v["report_id"], "root": v["run"]["root_run_id"], "run": v["run"]["parent_run_id"],
                           "producer": v["producer"]["name"], "version": v["producer"]["version"],
                           "stage": v.get("opinion_stage"), "horizon": h["horizon"], "outcome": outcome,
                           "brier": brier(h["chances"], outcome),
                           "log": log_score(h["chances"], outcome, rules.log_score_floor),
                           "base": base and brier(base, outcome), "contested": v["report_id"] in contested})
    return scored, open_, unresolved


def _levels(history: Mapping[str, list], v: Mapping[str, Any], h: Mapping[str, Any], lv: Mapping[str, Any],
            cache: dict) -> tuple[str, dict | None]:
    """Which of the levels the TT-bar buy's closes reached first by the horizon's end, and the base rate of each first
    (the TT-bar buy's history before the view, else parity's, at the levels' distances)."""
    sup, res = (dec(lv[k]) if lv[k] else None for k in ("support", "resistance"))
    day, end, now = karachi_date(v["as_of"]), karachi_date(h["ends_at"]), dec(h["reference"]["value"])
    outcome = level_outcome([p.value for p in history["tt_bar_buy"] if day < p.day <= end], sup, res)
    for series, pts in history.items():
        if (key := (series, day, h["days"], sup, res)) not in cache:
            _, hits, ends = an._first_hits([p for p in pts if p.day < day], h["days"], now,
                                           res or Decimal("Infinity"), sup or Decimal(0))
            n = len(hits) + len(ends)
            cache[key] = {"up": Decimal(sum(hits)) / n, "down": Decimal(len(hits) - sum(hits)) / n,
                          "flat": Decimal(len(ends)) / n} if n >= an.MIN_WINDOWS else None
        if cache[key] is not None:
            return outcome, cache[key]
    return outcome, None


def compute(store: Any, cutoff: Cutoff, rules: Rules, calendar: MarketCalendar) -> dict:
    """The scored views and the report lines at the cutoff; with specialists' views, each one's scores by horizon, a
    keep-or-drop line for each, for their trimmed-mean baseline and for Phase 3 as a whole, and their skill in one line
    (the weekly email's)."""
    run = cutoff.gate_run()
    reports = [r.body for r in store.records("report") if readable(record_gate(r), run)]
    views = [b for b in reports if b["producer"]["name"] == "predictor" and b.get("opinion_stage")]
    decisions = ledger.decisions(store, cutoff)
    contested = {d.body.get("view_ref") for d in decisions if d.body.get("contested")}
    cache: dict = {}
    history = {s: an.points(store, cutoff, s) for s in ("tt_bar_buy", "parity")}
    scored, open_, unresolved = _scored(store, cutoff, calendar, views, rules, history, cache, contested)
    lines = [f"Views scored: {len(scored)} horizon calls ({open_} still open, {unresolved} unresolved)."]
    for horizon in ("days", "weeks", "months"):
        for stage in ("final", "draft"):
            s = [x for x in scored if (x["horizon"], x["stage"]) == (horizon, stage) and not x["contested"]]
            with_base = [x for x in s if x["base"] is not None]
            skill = (1 - sum(x["brier"] for x in with_base) / sum(x["base"] for x in with_base)
                     if with_base and sum(x["base"] for x in with_base) else None)
            if s:
                lines.append(f"{horizon}, {stage}: mean Brier {_mean([x['brier'] for x in s])}, log score "
                             f"{_mean([x['log'] for x in s])} ({len(s)} scored); skill over the base rate "
                             + (f"{an._num(skill, 2)} ({len(with_base)} with one)" if skill is not None else "n/a"))
    if c := [x for x in scored if x["contested"]]:
        lines.append(f"Contested decisions, kept apart: {len(c)} final calls, mean Brier "
                     f"{_mean([x['brier'] for x in c])}.")
    critic, critic_keep = _critic(scored, views, rules)
    lines.append(critic)
    finals = [v for v in views if v["opinion_stage"] == "final"]
    hits = [_levels_hit(store, cutoff, v, nxt["as_of"] if nxt else cutoff.as_of)
            for v, nxt in zip(finals, [*finals[1:], None])]
    lines.append(f"Levels: {sum(map(bool, hits))} of {len(finals)} final views had a level hit before the next one"
                 + "".join(f"; last: {h}" for h in [h for h in hits if h][-1:]) + ".")
    buy = rp.readable_latest(store, RunState(cutoff=cutoff), rp.TT_SERIES, "buy")
    if decisions and buy is not None:
        lines.append("Rule benchmarks from the first decision (parity rules, our TT-bar fills and costs): "
                     + "; ".join(_benchmark(store, cutoff, decisions, dec(buy.value), rules)) + ".")
    runs = {x["run"]: x["root"] for x in scored if x["stage"] == "final"}
    phase3 = {root for r, root in runs.items() if any(e.data.get("check") == "specialists"   # the cycle's run had
                                                      for e in store.run_events(r))}                # specialists on
    week = [x for x in scored if (x["horizon"], x["stage"], x["contested"]) == ("days", "final", False)]
    out = {"as_of": cutoff.as_of, "scored": len(scored), "open": open_, "unresolved": unresolved,
           "critic_keep": critic_keep, "critic_rewritten": len({b["producer"]["version"] for b in reports
                                                                 if b["producer"]["name"] == "critic"}) > 1,
           "phase2_finals": sum(x["root"] not in phase3 for x in week), "specialists": None, "keep_lines": [critic]}
    special = [b for b in reports if b["producer"]["kind"] == "agent" and "continuity" in b and b.get("views")]
    if special:
        scores, keep, out["specialists"] = _specialists(store, cutoff, calendar, rules, history, cache, special, week,
                                                        phase3)
        lines, out["keep_lines"] = lines + scores + keep, [critic, *keep]
    return out | {"lines": lines}


def gate_g(store: Any, cutoff: Cutoff, rules: Rules, calendar: MarketCalendar, weekly_pct: float | None
           ) -> tuple[list[tuple[str, bool, str]], list[str]]:
    """Gate G (plan §3.8, D16), each condition (name, met, its numbers): the critic's keep rule met or the critic
    rewritten; 40+ scored 7-day final views of Phase 2; Phase 2's weekly use × 2.5 under 60% of the weekly budget;
    the record chain checking out and no run stopped by the data gate. With the keep-or-drop lines."""
    s, chain = compute(store, cutoff, rules, calendar), store.state("chain", "verify") or {}
    stopped, n = sum(r.status == "no_decision_data" for r in store.runs()), s["phase2_finals"]
    use = None if weekly_pct is None else Decimal(str(weekly_pct)) * rules.gate_use_factor
    return [("The critic", bool(s["critic_keep"]) or s["critic_rewritten"],
             s["keep_lines"][0] + " It was rewritten." * s["critic_rewritten"]),
            ("Phase 2 baseline", n >= rules.keep_min_pairs, f"{n} scored 7-day final views; {rules.keep_min_pairs} "
                                                            "are needed."),
            ("Weekly use", use is not None and use < rules.gate_use_limit_pct,
             "No weekly use is known: no weekly budget or plan reading." if use is None else
             f"{weekly_pct:.0f}% of the weekly budget now, × {rules.gate_use_factor} = {use:.0f}%; under "
             f"{rules.gate_use_limit_pct}% is needed."),
            ("Chain and data gate", bool(chain.get("ok")) and not stopped,
             f"The record chain {'checked out' if chain.get('ok') else 'did not check out or was never checked'}"
             + (f" ({chain['checked']} records, {fmt_pkt(chain['checked_at'])})" if chain.get("ok") else "")
             + f"; {stopped} run{'s' * (stopped != 1)} stopped by the data gate.")], s["keep_lines"][1:]


def _skill(entries: Sequence[dict]) -> tuple[Decimal, Decimal, Decimal] | None:
    """Skill over the base rate (1 − Σ Brier / Σ base) and its 95% range from the per-view gains' spread."""
    pairs = [(x["base"], x["base"] - x["brier"]) for x in entries if x["base"] is not None]
    if not pairs or not (base := sum(b for b, _ in pairs) / len(pairs)):
        return None
    gains = [g for _, g in pairs]
    mean = sum(gains) / len(gains)
    half = Decimal("1.96") * (sum((g - mean) ** 2 for g in gains) / (len(gains) - 1)).sqrt() / Decimal(
        len(gains)).sqrt() if len(gains) > 1 else Decimal(0)
    return mean / base, (mean - half) / base, (mean + half) / base


def _keep_line(name: str, entries: Sequence[dict], rewritten: bool, rules: Rules, levels: bool) -> str:
    """D9 for one specialist: its 7-day views of its latest version; keep it with skill over the base rate, else
    rewrite it once, then retire it if it still has none (technicals on level hits)."""
    s, n = _skill(entries), len(entries)
    text = (f"{name}: {n} scored 7-day {'level calls (judged on level hits)' if levels else 'views'}; skill over base "
            f"rate {_num(s)}")
    if n < rules.keep_min_pairs:
        return f"{text}; the rule needs {rules.keep_min_pairs}."
    return text + ("; keep it." if s and s[0] > 0 else "; retire it: no skill after its rewrite." if rewritten
                   else "; no skill: rewrite it once, then retire it if it still has none.")


def _specialists(store: Any, cutoff: Cutoff, calendar: MarketCalendar, rules: Rules, history: Mapping[str, list],
                 cache: dict, special: Sequence[Mapping[str, Any]], finals: Sequence[dict], phase3: set
                 ) -> tuple[list[str], list[str], str]:
    """Each specialist's scores by horizon; the keep-or-drop lines: one for each specialist, its trimmed-mean baseline
    (each run's first passes of news, voices, macro and local) and Phase 3 (the orchestrator's 7-day finals against the
    Phase 2 predictor's and the baseline); and their skill in one line."""
    scored = _scored(store, cutoff, calendar, special, rules, history, cache)[0]
    scores, lines, short = [], [], []
    for name in dict.fromkeys(b["producer"]["name"] for b in special):
        mine = [x for x in scored if x["producer"] == name]
        scores += [f"{name}, {h}: mean Brier {_mean([x['brier'] for x in s])}, log score {_mean([x['log'] for x in s])}"
                   f" ({len(s)} scored); skill over base rate {_num(_skill(s))}."
                   for h, _ in rp.HORIZONS if (s := [x for x in mine if x["horizon"] == h])]
        week = [x for x in mine if x["horizon"] == "days"]
        latest = [x for x in week if x["version"] == week[-1]["version"]] if week else []
        lines.append(_keep_line(name, latest, len({x["version"] for x in mine}) > 1, rules,
                                any(LEVELS in b["extensions"] for b in special if b["producer"]["name"] == name)))
        short.append(f"{name} {an._num(s[0], 2) if (s := _skill(latest)) else 'n/a'} ({len(latest)})")
    roots: dict[str, list] = {}
    for b in special:   # first passes asked by code, all-things-considered
        if b["request"]["question"] is None and LEVELS not in b["extensions"]:
            roots.setdefault(b["run"]["root_run_id"], []).append(b)
    baseline = [dict(bs[0], report_id=f"baseline {root}", extensions={}, producer={"name": "baseline", "version": ""},
                     views=[dict(h, chances=rp.trimmed_mean([v["chances"] for b in bs for v in b["views"]
                                                             if v["horizon"] == h["horizon"]]))
                            for h in bs[0]["views"]]) for root, bs in roots.items()]
    base = [x for x in _scored(store, cutoff, calendar, baseline, rules, history, cache)[0] if x["horizon"] == "days"]
    orch, p2 = [x for x in finals if x["root"] in phase3], [x for x in finals if x["root"] not in phase3]
    a, b, c = (_skill(x) for x in (orch, p2, base))
    lines.append(f"The specialists' trimmed mean: {len(base)} scored 7-day views, mean Brier "
                 f"{_mean([x['brier'] for x in base])}; skill over base rate {_num(c)}.")
    beats = orch and base and sum(x["brier"] for x in orch) / len(orch) < sum(x["brier"] for x in base) / len(base)
    verdict = (f"the rule needs {rules.keep_min_pairs}" if len(orch) < rules.keep_min_pairs else "n/a"
               if not (a and b) else "keep Phase 3" if a[0] >= b[0] and beats else "fall back to the Phase 2 shape")
    lines.append(f"Phase 3, 7-day finals: the orchestrator's mean Brier {_mean([x['brier'] for x in orch])}, skill "
                 f"over base rate {_num(a)} ({len(orch)}); the Phase 2 predictor's skill {_num(b)} ({len(p2)}); "
                 f"against the trimmed mean's mean Brier {_mean([x['brier'] for x in base])}: {verdict}.")
    return scores, lines, "Specialists' 7-day skill over base rate: " + ", ".join(short) + "."


def _num(s: tuple[Decimal, Decimal, Decimal] | None) -> str:
    """A skill with its 95% range, or n/a."""
    return f"{an._num(s[0], 2)} [{an._num(s[1], 2)}, {an._num(s[2], 2)}]" if s else "n/a"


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


def track_records(store: Any, cutoff: Cutoff, rules: Rules) -> dict[str, dict[str, list[dict]]]:
    """Each listed forecaster's scorable calls (voice/call@1) scored at their resolve_by, by horizon (days, weeks,
    months by the time from said_at to resolve_by, else longer); a call found again in a later pass counts once."""
    st, run, seen, out = RunState(cutoff=cutoff), cutoff.gate_run(), set(), {}
    calls = [f["extensions"][CALL] for r in store.records("report") if readable(record_gate(r), run)
             for f in r.body["findings"] if CALL in f["extensions"]]
    for x in calls:
        key, p = tuple(x[k] for k in ("forecaster_id", "said_at", "series", "target", "direction", "resolve_by")), \
            x["price_at_claim"]
        if not x["scorable"] or not p or x["resolve_by"] > cutoff.as_of or key in seen:
            continue
        seen.add(key)
        if (end := rp.readable_latest(store, st, p["series"], p["side"], x["resolve_by"])) is None:
            continue
        path = [dec(o.value) for _, o in an.day_closes(store, cutoff, p["series"], p["side"], since=x["said_at"])
                if o.observed_at <= x["resolve_by"]]
        days = (parse_utc(x["resolve_by"]) - parse_utc(x["said_at"])).days
        horizon = next((h for h, d in rp.HORIZONS if days <= d), "longer")
        out.setdefault(x["forecaster_id"], {}).setdefault(horizon, []).append(score_call(
            dec(p["value"]), dec(end.value), path, x["target"] and dec(x["target"]), x["direction"],
            rules.call_dead_band_pct))
    return out


def track_record(scores: Mapping[str, Sequence[dict]], least: int) -> str:
    """'days: 4 of 6 right, target reached 2 of 5, mean level error 3.1%' for each horizon with `least` scored calls;
    else 'no record yet (n scored)'."""
    parts = []
    for h in [h for h, _ in rp.HORIZONS] + ["longer"]:
        if len(xs := scores.get(h, [])) >= least:
            t = [x["target_reached"] for x in xs if x["target_reached"] is not None]
            e = [x["level_error_pct"] for x in xs if x["level_error_pct"] is not None]
            parts.append(f"{h}: {sum(x['right'] for x in xs)} of {len(xs)} right, target reached {sum(t)} of "
                         f"{len(t)}, mean level error " + (f"{an._num(sum(e) / len(e), 1)}%" if e else "n/a"))
    return "; ".join(parts) or f"no record yet ({sum(map(len, scores.values()))} scored)"
