"""Review requests (Stage 17 step 2, plan §3.18), code only: one state row (kind 'review') per trigger, keyed by it,
never deleted (queued, then done, skipped or expired). Code's triggers: a 5% move of the TT-bar buy from a decision's
within 10 run days (one review per move: later decisions inside it share it), a call scored false, one good wait or buy
a week (a fixed pick, not the best), and a view's review_if (the hourly check); the owner's come first, are never
dropped and never expire. A night runs up to 3 of the owner's and 1 automatic (agent.review)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Sequence

from goldpaper.config import Rules
from goldpaper.contracts import bytes_hash, dec
from goldpaper.decision import ledger, scoreboard
from goldpaper.ids import new_id
from goldpaper.knowledge import analysis as an, cases, reports as rp
from goldpaper.records.write_tools import SIGNALS
from goldpaper.timeutil import MarketCalendar, fmt_pkt, karachi_date, parse_utc, to_utc_str
from goldpaper.types import Cutoff, RunState, StoredRecord

KIND = "review"
PRIORITY = ("owner", "review_if", "call_false", "move", "sample")
Trigger = tuple[str, StoredRecord, str, str, list[str]]   # key, decision, kind, text, ids


def at(now: str) -> Cutoff:
    """A cutoff at `now` for code's reads (live, its own run)."""
    rid = new_id("run", parse_utc(now))
    return Cutoff(run_id=rid, root_run_id=rid, mode="live", as_of=now, slot=now)


def queue(store: Any, writer: Any, found: Sequence[Trigger], now: str) -> list[str]:
    """Each trigger not queued before (by its key); the keys queued."""
    rows, out = store.states(KIND), []
    for key, d, kind, text, ids in found:
        if key not in rows:
            writer.append_state(KIND, key, {"status": "queued", "kind": kind, "decision_id": d.record_id,
                                            "text": text[:300], "ids": ids[:6], "queued_at": now})
            out.append(key)
    return out


def requested(store: Any, writer: Any, now: str, *, run_id: str | None = None,
              days: tuple[date, date] | None = None) -> list[str]:
    """The owner's: the decision of one run (its id or its root's) or of each Karachi day from days[0] to days[1];
    each once while one of his for it is queued."""
    waiting = {r["decision_id"] for r in store.states(KIND).values()
               if r["status"] == "queued" and r["kind"] == "owner"}
    ds = ledger.decisions(store, at(now))
    return queue(store, writer, [(f"owner:{now}:{d.record_id}", d, "owner", "You asked for this review.", [])
                                 for d in ds if d.record_id not in waiting and (
        run_id in (d.run.run_id, d.run.root_run_id) if run_id else days[0] <= karachi_date(d.as_of) <= days[1])], now)


def mark(writer: Any, key: str, row: dict, status: str, now: str, **extra: Any) -> None:
    writer.append_state(KIND, key, {**row, "status": status, "at": now, **extra})


def automatic(store: Any, cutoff: Cutoff, rules: Rules, calendar: MarketCalendar) -> list[Trigger]:
    """Code's triggers at the cutoff: moves, calls scored false, one good wait or buy a week."""
    ds, out, after = ledger.decisions(store, cutoff), [], ""
    for d in ds:
        base = next((dec(m["value"]) for m in d.body["market_conditions"]
                     if (m["name"], m["side"]) == (rp.TT_SERIES, "buy")), None)
        if base is None or d.as_of < after:   # inside a move already queued
            continue
        end = min(cutoff.as_of, to_utc_str(parse_utc(d.as_of) + timedelta(days=21)))   # 10 run days, holidays too
        for o in an.readings(store, replace(cutoff, as_of=end), rp.TT_SERIES, "buy", d.as_of, usable=True):
            if cases.run_days(d.as_of, o.observed_at, calendar) > rules.review_move_days:   # the 10th counts
                break
            if abs(pct := (dec(o.value) / base - 1) * 100) >= rules.review_move_pct:
                out.append((f"move:{o.observation_id}", d, "move", f"The TT-bar buy moved {pct:+.1f}% within "
                            f"{rules.review_move_days} run days: {rp.fmt_rs(base)} at the decision, "
                            f"{rp.fmt_rs(o.value)} on {fmt_pkt(o.observed_at)}.", [o.observation_id]))
                after = o.observed_at
                break
    out += [(f"call:{x['decisions'][0]}", store.record(x["decisions"][0]), "call_false",
             f"Its call (by {x['thesis']['by']}, confidence {x['thesis']['confidence']}) came false.",
             [x["decisions"][0]])
            for x in scoreboard.call_scores(store, cutoff, ds) if x["outcome"] is False]
    weeks: dict[str, list[dict]] = {}
    for a in scoreboard.alternatives(store, cutoff, ds, rules):
        if isinstance(a["opp"], Decimal) and a["opp"] > 0:
            y, w, _ = karachi_date(a["as_of"]).isocalendar()
            weeks.setdefault(f"{y}-W{w:02d}", []).append(a)
    return out + [(f"sample:{week}", store.record(a["decision"]), "sample",
                   f"A good {'wait' if a['action'] == 'HOLD' else 'buy'}: our path was {rp.fmt_rs(a['opp'])} a tola "
                   "cheaper than its alternative.", [a["decision"]])
                  for week, xs in weeks.items() for a in [min(xs, key=lambda a: bytes_hash(a["decision"].encode()))]]


def review_ifs(store: Any, state: RunState, rules: Rules) -> list[Trigger]:
    """Each decision's final-view review_if true now, while its by lasts (the hourly check); a by is at most
    review_if_days on, so only decisions of the last review_if_days + 1 are opened."""
    today, out = karachi_date(state.cutoff.as_of).isoformat(), []
    since = to_utc_str(parse_utc(state.cutoff.as_of) - timedelta(days=rules.review_if_days + 1))
    for d in ledger.decisions(store, state.cutoff):
        v = d.as_of >= since and d.body.get("view_ref") and store.record(d.body["view_ref"])
        out += [(f"review_if:{v.record_id}:{i}", d, "review_if", f"Its view's review_if {i + 1} came true.",
                 [v.record_id]) for i, x in enumerate(v.body["extensions"][SIGNALS].get("review_if", ()) if v else ())
                if today <= x["by"] and rp.tripped(store, state, x["test"])]
    return out


def expire(store: Any, writer: Any, now: str, rules: Rules) -> None:
    """An automatic request not run within review_expiry_days is marked expired (the owner's never)."""
    old = parse_utc(now) - timedelta(days=rules.review_expiry_days)
    for k, r in store.states(KIND).items():
        if r["status"] == "queued" and r["kind"] not in ("owner", "compare") and parse_utc(r["queued_at"]) < old:
            mark(writer, k, dict(r), "expired", now)


def due(store: Any, now: str, rules: Rules) -> list[tuple[str, dict]]:
    """Tonight's: up to 3 of the owner's, oldest first (the rest wait), then 1 automatic by priority, oldest first;
    fewer by those done today."""
    rows, today = store.states(KIND), karachi_date(now)
    queued = sorted(((k, dict(r)) for k, r in rows.items() if r["status"] == "queued" and r["kind"] in PRIORITY),
                    key=lambda kr: (PRIORITY.index(kr[1]["kind"]), kr[1]["queued_at"], kr[0]))
    left = [n - sum(r["status"] == "done" and karachi_date(r["at"]) == today and (r["kind"] == "owner") == mine
                    for r in rows.values()) for n, mine in zip(rules.reviews_a_day, (True, False))]
    return [kr for kr in queued if kr[1]["kind"] == "owner"][:max(0, left[0])] + [
        kr for kr in queued if kr[1]["kind"] != "owner"][:max(0, left[1])]
