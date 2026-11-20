"""Reference functions for the rules: canonical bytes and hashes, the lenient reader's view of a schema, the Digest,
the time gate, the order of a run's writes, the latest observation and the scoring of a view (res.view.dir3.v1).
Production code gives the same answer for the same input and is tested against these (docs/DEV.md rule 10);
tests/contract/test_contracts.py pins them down.
"""

import copy
import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

STATEMENT_DIGEST_CHARS = 300
BUILD_DIGEST_VERSION = "3.0.0"   # bump whenever build_digest's output changes


def canonical_bytes(obj):
    """Sorted keys, no spaces, UTF-8. The bytes that get hashed and chained."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def content_hash(obj):
    return "sha256:" + hashlib.sha256(canonical_bytes(obj)).hexdigest()


def chain_hash(prev_hash, record):
    """hash = SHA-256(prev_hash ‖ canonical bytes). prev_hash is its UTF-8 text ('' for the first record); the record's
    own 'hash' field is left out of the bytes."""
    body = {k: v for k, v in record.items() if k != "hash"}
    return "sha256:" + hashlib.sha256((prev_hash or "").encode("utf-8") + canonical_bytes(body)).hexdigest()


def utc(s):
    """Parse a stored time. Stored times are always ...Z; anything else is a bug."""
    if s is None:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def lenient(schema):
    """The reader's view of a strict schema: unknown fields, longer text, more items and unknown enum values are all
    readable; a new major is not."""
    s = copy.deepcopy(schema)

    def walk(node):
        if isinstance(node, dict):
            if node.get("additionalProperties") is False:
                del node["additionalProperties"]
            for k in ("maxLength", "maxItems", "enum"):
                node.pop(k, None)
            c = node.get("const")
            if isinstance(c, str) and re.fullmatch(r"[0-9]+\.[0-9]+", c):
                del node["const"]
                node["type"] = "string"
                node["pattern"] = "^" + c.split(".")[0] + "\\.[0-9]+$"
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(s)
    return s


def covers(scope, code):
    """Category matching: code == scope or code starts with scope + '.'."""
    return code == scope or code.startswith(scope + ".")


# ------------------------------------------------------------------ digest

def build_digest(report, signals="shown", top_n=12):
    """What a model consumer reads instead of the full Report. With signals hidden: no impact."""
    show = signals == "shown"
    top = []
    for f in report["findings"][:top_n]:
        st = f["statement"]
        if len(st) > STATEMENT_DIGEST_CHARS:
            st = st[:STATEMENT_DIGEST_CHARS].rsplit(" ", 1)[0] + "…"
        imp = f["impact"]
        top.append({
            "finding_id": f["finding_id"], "type": f["type"], "category": f["category"],
            "importance": f["importance"], "title": f["title"], "statement": st,
            "published_at": f["published_at"], "assigned_by": f["assigned_by"],
            "quoted": f["assigned_by"] == "rules",
            "n_sources": len(f["evidence_ids"]),
            "impact": ({k: imp[k] for k in ("direction", "strength", "horizon", "acts_on")} if show and imp else None),
        })
    problems = ([{"level": "error", "code": p["code"], "message": p["message"][:200]} for p in report["errors"]]
                + [{"level": "warning", "code": p["code"], "message": p["message"][:200]} for p in report["warnings"]])
    return {
        "contract": "digest", "schema_version": "1.0", "builder_version": BUILD_DIGEST_VERSION,
        "report_id": report["report_id"], "asset": report["asset"],
        "producer": {k: report["producer"][k] for k in ("name", "kind", "version")},
        "status": report["status"], "status_reason": report["status_reason"], "as_of": report["as_of"],
        "signals": signals, "summary": report["summary"],
        "metrics": [{k: m[k] for k in ("metric_id", "name", "side", "value", "unit", "session_date", "observed_at", "status")}
                    for m in report["metrics"]],
        "top": top,
        "counts": {"findings": len(report["findings"]), "metrics": len(report["metrics"]), "evidence": len(report["evidence"])},
        "omitted": len(report["findings"]) - len(top),
        "problems": problems,
        "children": [{"report_id": c["report_id"], "producer": c["producer"], "status": c["status"]} for c in report["children"]],
    }


# ------------------------------------------------------------------ the time gate

def gate_view(record_type, body):
    """The fields the time gate reads, from any stored record. A Report without stored_at is read as created_at.
    Records without an as_of count from stored_at."""
    if record_type == "report":
        return {"root_run_id": body["run"]["root_run_id"], "mode": body["run"]["mode"], "as_of": body["as_of"],
                "stored_at": body.get("stored_at") or body["created_at"], "available_at": None}
    run = body.get("run") or {}
    return {"root_run_id": run.get("root_run_id"), "mode": run.get("mode", body.get("mode")),
            "as_of": body.get("as_of") or body["stored_at"], "stored_at": body["stored_at"],
            "available_at": body.get("available_at")}


def readable(record, run):
    """May a run read this record? record: a gate_view. run: {root_run_id, mode, as_of}.

    A run with cutoff T and root ρ may read record X only if
      (a) X has root ρ and X.as_of ≤ T (a cycle reads its own children, stored a second after the cutoff), or
      (b) X is live and X.stored_at ≤ T (stored_at is when our store received it).
    Replay, test and backfill records are never readable by another root, so they can't change a live run's reads.
    Only a run labelled backfill may gate on publish time: (c) X is live or backfill and X.available_at ≤ T.
    Anything else is answered NOT_AVAILABLE_AT_CUTOFF."""
    t = utc(run["as_of"])
    if record.get("root_run_id") and record["root_run_id"] == run["root_run_id"] and utc(record["as_of"]) <= t:
        return True
    if record["mode"] == "live" and utc(record["stored_at"]) <= t:
        return True
    if (run["mode"] == "backfill" and record["mode"] in ("live", "backfill") and record.get("available_at")
            and utc(record["available_at"]) <= t):
        return True
    return False


def gateway(read, run):
    """What the store gateway answers for one read: None (the data) or a problem code. read may carry 'gate' (a
    gate_view); a record past it does not exist for this run."""
    if read.get("gate") is not None and not readable(read["gate"], run):
        return "NOT_AVAILABLE_AT_CUTOFF"
    return None


# ------------------------------------------------------------------ the order of a run's writes

MAX_CRITIQUES = 2
AFTER = {"reasoning": "draft", "draft": "critique", "critique": "final", "final": "decision"}


def write_stage(write):
    """reasoning, draft, critique, final or decision. write: {tool, stage?, round2?}."""
    return write.get("stage") or write["tool"].removeprefix("write_")


def next_stage(done, cap=MAX_CRITIQUES):
    """The one write that may follow the accepted writes `done`: reasoning → draft → critique → final → decision. A
    final that calls for round 2 is followed by a critique while fewer than `cap` (at most MAX_CRITIQUES) are
    stored, then another final; at the cap (round 2 cut) by the final again. None after the decision."""
    if not done:
        return "reasoning"
    last = write_stage(done[-1])
    if last == "final" and done[-1].get("round2"):
        return "critique" if sum(write_stage(w) == "critique" for w in done) < min(cap, MAX_CRITIQUES) else "final"
    return AFTER.get(last)


def stage_problems(events, run, cap=MAX_CRITIQUES):
    """Order rules for one run's event log. events: [{seq, type, read?, answer?, write?}], in seq order. A read logs
    the gateway's answer ('ok' or a problem code); it must be what gateway() answers. Each write is the one
    next_stage() allows; cap: the critiques the run ended with."""
    out, done = [], []
    for e in events:
        if e.get("read"):
            expected = gateway(e["read"], run) or "ok"
            if e.get("answer", "ok") != expected:
                out.append(f"seq {e['seq']}: answered {e.get('answer', 'ok')}, the gateway must answer {expected}")
        if e.get("write"):
            stage, want = write_stage(e["write"]), next_stage(done, cap)
            if stage == want:
                done.append(e["write"])
            else:
                out.append(f"seq {e['seq']}: {stage} " + (f"before the {want}" if want else "after the decision"))
    return out


# ------------------------------------------------------------------ the latest observation

def latest_observation(observations, name, side, run, at_or_before=None):
    """The latest stored observation of a series that passes the gate at the run (by observed_at, else stored_at),
    optionally at or before a time. observations: {observation_id, name, side, value, observed_at, run, stored_at}."""
    cap = utc(at_or_before) if at_or_before else None
    seen = [o for o in observations if (o["name"], o["side"]) == (name, side)
            and readable(gate_view("observation", o), run)
            and (cap is None or utc(o["observed_at"] or o["stored_at"]) <= cap)]
    return max(seen, key=lambda o: (utc(o["observed_at"] or o["stored_at"]), utc(o["stored_at"]), o["observation_id"]),
               default=None)


# ------------------------------------------------------------------ scoring a view (res.view.dir3.v1)

def dir3(start, end, band):
    """Up beyond the flat band, down beyond it, else flat (Decimals: the reference value, the end value, the band)."""
    if end > start + band:
        return "up"
    return "down" if end < start - band else "flat"


def brier(chances, outcome):
    """The three-class Brier score of chances {up, flat, down} (decimal strings) against what happened: 0 to 2."""
    return sum((Decimal(chances[k]) - (1 if k == outcome else 0)) ** 2 for k in ("up", "flat", "down"))


def log_score(chances, outcome, floor):
    """The natural log of the chance given to what happened, the chance floored at `floor`."""
    return max(Decimal(chances[outcome]), Decimal(floor)).ln()


def level_outcome(closes, support, resistance):
    """Technicals judged on its levels: the first close at or above the resistance is up, at or below the support is
    down; neither by the end is flat. A missing level (None) is never reached."""
    for x in closes:
        if resistance is not None and x >= resistance:
            return "up"
        if support is not None and x <= support:
            return "down"
    return "flat"


def score_call(start, end, path, target, direction, band_pct):
    """A voice's dated call at its resolve_by (Decimals): right when dir3 from the price at the claim to the price at
    resolve_by, with a dead band of band_pct% of the first, is its direction; its target reached when a close on the
    way got there (up or down calls, a target given); its level error |end - target| / target in %."""
    happened = dir3(start, end, start * band_pct / 100)
    reached = None
    if target is not None and direction != "flat":
        reached = any(x >= target if direction == "up" else x <= target for x in path)
    error = None if target is None else abs(end - target) / target * 100
    return {"right": happened == direction, "target_reached": reached, "level_error_pct": error}


def trimmed_mean(views):
    """The baseline of all-things-considered views {up, flat, down} (decimal strings): each class averaged without its
    highest and lowest from 3 views on, then scaled to sum to 1, 4 places; None for no view."""
    if not views:
        return None
    mean = {}
    for k in ("up", "flat", "down"):
        xs = sorted(Decimal(v[k]) for v in views)
        if len(xs) >= 3:
            xs = xs[1:-1]
        mean[k] = sum(xs) / len(xs)
    total = sum(mean.values())
    return {k: str((v / total).quantize(Decimal("0.0001"))) for k, v in mean.items()}


# ------------------------------------------------------------------ open cases (knowledge.cases)

def case_deadline(as_of, window_sessions, holidays=()):
    """18:59:59Z on the window_sessions-th run day (Monday to Saturday, not a holiday) after the Karachi date of
    as_of. Stored once: it never moves."""
    hol = {date.fromisoformat(h) if isinstance(h, str) else h for h in holidays}
    d, n = (utc(as_of) + timedelta(hours=5)).date(), 0
    while n < window_sessions:
        d += timedelta(days=1)
        if d.weekday() < 6 and d not in hol:
            n += 1
    return f"{d.isoformat()}T18:59:59Z"


def expected_move(scenarios):
    """A case's expected move in %: Σ p × (low + high) / 2, 4 places."""
    return str(sum(Decimal(s["probability"]) * (Decimal(s["move_low_pct"]) + Decimal(s["move_high_pct"])) / 2
                   for s in scenarios).quantize(Decimal("0.0001")))


def to_open_terms(scenarios_from_today, local_pct):
    """Scenarios stated from today, from the case's open: (1 + m_open/100) = (1 + m_today/100)(1 + R_local/100)."""
    k = 1 + Decimal(local_pct) / 100
    return [dict(s, **{m: str((((1 + Decimal(s[m]) / 100) * k - 1) * 100).quantize(Decimal("0.0001")))
                       for m in ("move_low_pct", "move_high_pct")}) for s in scenarios_from_today]


def fold_cases(reports, as_of):
    """{case_id: {owner, status, open, scenarios, expected_move_pct, expected_at_open}} from (owner, Report body)
    pairs read in order: an open starts a case; an update to an open case sets its status, and its scenarios and
    expected move when it gives them; resolved closes it; so does as_of at or past its deadline."""
    out = {}
    for owner, body in reports:
        x = body["extensions"].get("specialist/cases@1") or {"opens": [], "updates": []}
        for o in x["opens"]:
            out[o["case_id"]] = {"owner": owner, "status": o["status"], "open": True, "scenarios": o["scenarios"],
                                 "expected_move_pct": o["expected_move_pct"], "deadline_at": o["deadline_at"],
                                 "expected_at_open": o["expected_move_pct"]}
        for u in x["updates"]:
            c = out.get(u["case_id"])
            if c is None or not c["open"]:
                continue
            c["status"], c["open"] = u["status"], u["status"] != "resolved"
            if u["scenarios"] is not None:
                c["scenarios"], c["expected_move_pct"] = u["scenarios"], u["expected_move_pct"]
    for c in out.values():
        if utc(as_of) >= utc(c["deadline_at"]):
            c["open"] = False
    return out


def case_scores(rows):
    """Per owner, from (owner, realised %, expected % at open) at each scored deadline: n, the mean error (bias) and
    size skill 1 - Σ|e| / Σ|R| against a zero move (None when nothing moved)."""
    out = {}
    for owner in sorted({r[0] for r in rows}):
        rs = [Decimal(r[1]) for r in rows if r[0] == owner]
        es = [Decimal(r[1]) - Decimal(r[2]) for r in rows if r[0] == owner]
        out[owner] = (len(es), sum(es) / len(es), 1 - sum(abs(e) for e in es) / sum(abs(r) for r in rs)
                      if any(rs) else None)
    return out
