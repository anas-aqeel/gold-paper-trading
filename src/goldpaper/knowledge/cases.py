"""Open cases (plan §3.12): a news, macro or local specialist's file on one big ongoing story, kept across runs to a
deadline fixed at open. A case lives in its owner's Reports (specialist/cases@1: opens and updates); code fills the
label, ids, anchors, expected move and deadline. Its state is a fold over the owners' Reports readable at the cutoff;
it closes when resolved or once its deadline has passed. Code measures the move since it opened (no model calls it)
and scores the at-open expected move at the deadline. Twins: tests/contract/reference.py (rule 10)."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal, ROUND_HALF_EVEN
from functools import cache, lru_cache
from typing import Any, Mapping, Sequence

from goldpaper.contracts import CONTRACTS_DIR, dec
from goldpaper.knowledge import reports as rp
from goldpaper.knowledge.gate import readable, record_gate
from goldpaper.timeutil import MarketCalendar, fmt_day, karachi_date
from goldpaper.types import RunState, StoredRecord

CASES = "specialist/cases@1"
OWNERS = ("news", "macro", "local")
WORLD = ("gold.world.spot.usd_oz", "spot")
MAX_OPEN, ROWS, END_SESSIONS, TOLERANCE = 5, 8, 3, Decimal("0.02")
Q4 = Decimal("0.0001")


def q4(x: Decimal) -> str:
    return str(x.quantize(Q4, ROUND_HALF_EVEN))


def deadline(as_of: str, window: int, calendar: MarketCalendar) -> str:
    """18:59:59Z (23:59:59 in Karachi) on the window-th run day after the Karachi date of as_of; it never moves."""
    d, n = karachi_date(as_of), 0
    while n < window:
        d += timedelta(days=1)
        n += calendar.is_session(d)
    return f"{d.isoformat()}T18:59:59Z"


def run_days(start: str, end: str, calendar: MarketCalendar) -> int:
    """Run days after the Karachi date of start, up to that of end."""
    a, b = karachi_date(start), karachi_date(end)
    return sum(calendar.is_session(a + timedelta(days=i)) for i in range(1, (b - a).days + 1))


def expected(scenarios: Sequence[Mapping[str, Any]]) -> str:
    """Σ p × (low + high) / 2, in % of the TT-bar sell from the anchor, 4 places."""
    return q4(sum((dec(s["probability"]) * (dec(s["move_low_pct"]) + dec(s["move_high_pct"])) / 2
                    for s in scenarios), Decimal(0)))


def checked(scenarios: Sequence[Mapping[str, Any]]) -> list[dict]:
    """2 to 4 scenarios, labels unique, low ≤ high, probabilities summing to 1 within 0.02 (then rescaled), 4 places;
    else ValueError in plain words."""
    total = sum((dec(s["probability"]) for s in scenarios), Decimal(0))
    if not 2 <= len(scenarios) <= 4 or len({s["label"] for s in scenarios}) != len(scenarios):
        raise ValueError("2 to 4 scenarios, each with its own label")
    if any(dec(s["move_low_pct"]) > dec(s["move_high_pct"]) for s in scenarios):
        raise ValueError("a scenario's move_low_pct is above its move_high_pct")
    if abs(total - 1) > TOLERANCE:
        raise ValueError(f"the scenario probabilities sum to {total}, not 1")
    return [{"label": s["label"], "probability": q4(dec(s["probability"]) / total),
             "move_low_pct": q4(dec(s["move_low_pct"])), "move_high_pct": q4(dec(s["move_high_pct"]))}
            for s in scenarios]


def to_open(scenarios: Sequence[Mapping[str, Any]], local_pct: Decimal, back: bool = False) -> list[dict]:
    """Scenarios stated from today, in from-open terms: (1 + m_open) = (1 + m_today)(1 + R_local), in %; back: from
    open to today."""
    k = (1 + local_pct / 100) ** (-1 if back else 1)
    conv = lambda m: q4(((1 + dec(m) / 100) * k - 1) * 100)   # noqa: E731
    return [s | {"move_low_pct": conv(s["move_low_pct"]), "move_high_pct": conv(s["move_high_pct"])}
            for s in scenarios]


def fold(store: Any, cutoff: Any) -> dict[str, dict]:
    """Every case as it stands at the cutoff, from its owners' Reports readable then (the gate): one pass over the
    Reports that hold cases, not repeated while the chain head and the cutoff stay the same. Shared: read only."""
    head = store.chain_head()
    return _fold(store, head and head.hash, tuple(cutoff.gate_run().items()))


@lru_cache(maxsize=1)
def _fold(store: Any, head: str | None, run: tuple) -> dict[str, dict]:
    gate = dict(run)
    return folded([(r.body["producer"]["name"], r.body) for r in store.select(StoredRecord, "record", [
        ("record_type = ?", "report"), ("body LIKE ?", f'%"{CASES}"%')], "seq")
        if r.body["producer"]["name"] in OWNERS and r.body["status"] != "failed" and CASES in r.body["extensions"]
        and readable(record_gate(r), gate)], gate["as_of"])


def folded(reports: Sequence[tuple[str, Mapping[str, Any]]], as_of: str) -> dict[str, dict]:
    """The cases of (owner, Report) pairs, each owner's oldest first: opened, then updated in turn; closed when
    resolved, or once its deadline has passed at as_of. report_id: the Report holding its current scenarios."""
    out: dict[str, dict] = {}
    for name, body in reports:
        x, rid = body["extensions"].get(CASES) or {}, body["report_id"]
        for o in x.get("opens", ()):
            out[o["case_id"]] = o | {"owner": name, "report_id": rid, "opened_at": body["as_of"], "reports": [rid],
                                     "open": True, "expected_at_open": o["expected_move_pct"]}
        for u in x.get("updates", ()):
            if (c := out.get(u["case_id"])) and c["open"]:
                c.update(status=u["status"], note=u["note"] or c["note"], reports=c["reports"] + [rid],
                         open=u["status"] != "resolved")
                if u["scenarios"]:
                    c.update(scenarios=u["scenarios"], expected_move_pct=u["expected_move_pct"], report_id=rid)
    for c in out.values():
        c["open"] = c["open"] and as_of < c["deadline_at"]
    return out


@cache
def calendar() -> MarketCalendar:
    """calendar.json's, read once."""
    return MarketCalendar.from_registry(CONTRACTS_DIR)


def move(store: Any, state: RunState, case: Mapping[str, Any], packing: Decimal) -> dict:
    """Since the case opened, to the latest prices readable at the cutoff: the TT-bar sell's and world spot's %
    moves, run days used, the expected move left ((1+E)/(1+R)-1) and that less the round trip on 1 tola ((sell - buy
    + packing) / sell), toward zero; a missing price gives None, never 0."""
    now = {k: rp.readable_latest(store, state, *s) for k, s in (("sell", (rp.TT_SERIES, "sell")),
                                                               ("buy", (rp.TT_SERIES, "buy")), ("world", WORLD))}
    pct = lambda a, o: (dec(o.value) / dec(a["value"]) - 1) * 100 if a and o else None   # noqa: E731
    local, world = pct(case["anchors"]["tt_bar_sell"], now["sell"]), pct(case["anchors"]["world"], now["world"])
    e = dec(case["expected_move_pct"])
    left = ((1 + e / 100) / (1 + local / 100) - 1) * 100 if local is not None else None
    cost = (dec(now["sell"].value) - dec(now["buy"].value) + packing) / dec(now["sell"].value) * 100 \
        if now["sell"] and now["buy"] else None
    net = None if left is None or cost is None else (abs(left) - cost).copy_sign(left) if abs(left) > cost else \
        Decimal(0)
    return {"local_pct": local, "world_pct": world, "used": run_days(case["opened_at"], state.cutoff.as_of, calendar()),
            "remaining_pct": left, "cost_pct": cost, "net_pct": net,
            "ids": [o.observation_id for o in now.values() if o]}


def _pc(x: Decimal | None, places: int = 2) -> str:
    return "n/a" if x is None else f"{x.quantize(Decimal(1).scaleb(-places), ROUND_HALF_EVEN):+}%"


def rows(store: Any, state: RunState, packing: Decimal, owner: str | None = None) -> list[dict]:
    """The open cases at the cutoff (an owner's only, if given), nearest deadline first, each with its move."""
    return [c | move(store, state, c, packing) for c in sorted(
        fold(store, state.cutoff).values(), key=lambda c: (c["deadline_at"], c["opened_at"], c["case_id"]))
        if c["open"] and owner in (None, c["owner"])]


def facts(r: Mapping[str, Any]) -> str:
    """A case's numbers in plain facts, as the briefs, the specialist's question and the dashboard show them."""
    return (f"opened {fmt_day(karachi_date(r['opened_at']))} · {r['used']} of {r['window_sessions']} run days used · "
            f"expected {_pc(dec(r['expected_move_pct']))} · since open: TT-bar sell {_pc(r['local_pct'])}, world "
            f"{_pc(r['world_pct'])} · remaining {_pc(r['remaining_pct'])}, {_pc(r['net_pct'])} after the round trip")


def line(r: Mapping[str, Any], title: bool = True) -> str:
    return f"{r['label']} · {r['owner']} · {r['title'] if title else 'finding ' + r['finding_id']} · {facts(r)}"


HEAD = "Open cases (the specialists' files on big stories; code's facts at the cutoff, their Reports by id):"


def block(store: Any, state: RunState, packing: Decimal, titles: bool = True) -> str:
    """The briefs' open-cases block: facts, at most ROWS cases; their Reports join the read ids. None open:
    nothing. titles=False: each by its finding's id (a review's pass A: a title is the specialist's text)."""
    found = rows(store, state, packing)
    state.read_ids.extend(i for r in found[:ROWS] for i in r["reports"] + r["ids"] + [r["finding_id"]])
    return (HEAD + "\n" + "\n".join(f"- {line(r, titles)} · Report {r['report_id']}." for r in found[:ROWS])
            + f"\n- and {len(found) - ROWS} more." * (len(found) > ROWS)) if found else ""


def question(store: Any, state: RunState, packing: Decimal, owner: str) -> str:
    """The owner's part of its question: its open cases to restate (a deep pass) or update (a surface pass); none:
    nothing."""
    mine = rows(store, state, packing, owner)

    def scenarios(r: Mapping[str, Any]) -> str:
        today = to_open(r["scenarios"], r["local_pct"], back=True) if r["local_pct"] is not None else r["scenarios"]
        return "; ".join(f"{s['label']} {s['probability']}, {s['move_low_pct']}% to {s['move_high_pct']}%"
                         + f" (from today {t['move_low_pct']}% to {t['move_high_pct']}%)" * (r["local_pct"] is not None)
                         for s, t in zip(r["scenarios"], today))
    return ("Your open cases (code's facts; update each by its label in write_report's cases.updates; a deep pass "
            "restates every one; unchanged: send reweight with the same probabilities, or leave it out on a surface "
            "pass):\n" + "\n".join(
                f"- {line(r)}; status {r['status']}; scenarios from open (TT-bar sell "
                f"{rp.fmt_rs(r['anchors']['tt_bar_sell']['value'])}): {scenarios(r)}" for r in mine)) if mine else ""


def email_line(r: Mapping[str, Any]) -> str:
    """'GEO-3 (news): US-Iran strikes. Expected -0.9%, -2.1% has happened, about nothing left after costs; 3 of 10
    days used.'"""
    left = "the move since is not known" if r["local_pct"] is None else "costs not known" if r["cost_pct"] is None \
        else "about nothing left after costs" if not r["net_pct"] else f"{_pc(r['net_pct'], 1)} left after costs"
    done = "" if r["local_pct"] is None else f", {_pc(r['local_pct'], 1)} has happened"
    return (f"{r['label']} ({r['owner']}): {rp.cut(r['title'], 120).rstrip('.')}. Expected "
            f"{_pc(dec(r['expected_move_pct']), 1)}{done}, {left}; {r['used']} of {r['window_sessions']} days used.")


def realised(store: Any, case: Mapping[str, Any]) -> Decimal | None:
    """At the deadline: the TT-bar sell's % move from the anchor to the last usable one stored by deadline_at; None
    (unscored) when none was read after the anchor and in the 3 run days to the deadline."""
    end, anchor = store.latest_observation(rp.TT_SERIES, "sell", stored_by=case["deadline_at"],
                                           observed_by=case["deadline_at"], usable=True), case["anchors"]["tt_bar_sell"]
    if end is None or end.observed_at <= anchor["observed_at"] or run_days(
            end.observed_at, case["deadline_at"], calendar()) >= END_SESSIONS:
        return None
    return (dec(end.value) / dec(anchor["value"]) - 1) * 100


def tally(rows: Sequence[tuple[str, Decimal, Decimal]]) -> dict[str, tuple[int, Decimal, Decimal | None]]:
    """Per owner, from (owner, R, E at open) at each scored deadline: n, the mean error R - E (bias, points) and size
    skill 1 - Σ|R - E| / Σ|R| (against no move; None when nothing moved)."""
    out = {}
    for name in dict.fromkeys(o for o, _, _ in rows):
        mine = [(r, r - e) for o, r, e in rows if o == name]
        moved = sum(abs(r) for r, _ in mine)
        out[name] = (len(mine), sum(e for _, e in mine) / len(mine),
                     1 - sum(abs(e) for _, e in mine) / moved if moved else None)
    return out


def scores(store: Any, cutoff: Any) -> str:
    """The scoreboard's line once a case was opened: per owner, its cases scored at their deadlines. Shown only;
    nothing feeds a decision."""
    every = fold(store, cutoff).values()
    done = tally([(c["owner"], r, dec(c["expected_at_open"])) for c in every if cutoff.as_of >= c["deadline_at"]
                  for r in [realised(store, c)] if r is not None])
    parts = [f"{o} {n} (bias {bias:+.2f} points, size skill {'n/a' if skill is None else f'{skill:.2f}'})"
             for o, (n, bias, skill) in done.items()]
    return f"Open cases scored at their deadlines (size, against no move): {'; '.join(parts) or 'none yet'}." * bool(
        every)
