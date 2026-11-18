"""Reference functions for the rules: canonical bytes and hashes, the lenient reader's view of a schema, the Digest,
the time gate, the order of a run's writes, the latest observation and the scoring of a view (res.view.dir3.v1).
Production code gives the same answer for the same input and is tested against these (docs/DEV.md rule 10);
tests/contract/test_contracts.py pins them down.
"""

import copy
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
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


# ------------------------------------------------------------------ price_range's analogs (knowledge.analogs)

def analog_features(days, values):
    """Each close's five features in percent, from it and earlier closes; None before 200 closes and a year: the close
    against the highest of the 365 days to it, against its 200- and 50-close averages, against the close 20 back, and
    the average absolute day-to-day change of its last 20."""
    out = []
    for i, v in enumerate(values):
        if i < 199 or days[i] - days[0] < timedelta(days=365):
            out.append(None)
            continue
        high = max(values[j] for j in range(i + 1) if days[i] - days[j] < timedelta(days=365))
        out.append(tuple(x * 100 for x in (
            v / high - 1, v * 200 / sum(values[i - 199:i + 1]) - 1, v * 50 / sum(values[i - 49:i + 1]) - 1,
            v / values[i - 20] - 1, sum(abs(values[k] / values[k - 1] - 1) for k in range(i - 19, i + 1)) / 20)))
    return out


def analog_order(feats, t):
    """The closes before t with features, nearest to t's first (ties: earlier): the sum over features of the squared
    difference over the feature's variance across every close to t with features (a zero variance left out)."""
    seen = [f for f in feats[:t + 1] if f is not None]
    dims = range(len(seen[0]))
    mean = [sum(f[k] for f in seen) / len(seen) for k in dims]
    var = [sum((f[k] - mean[k]) ** 2 for f in seen) / len(seen) for k in dims]
    scored = [(sum((feats[i][k] - feats[t][k]) ** 2 / var[k] for k in dims if var[k] > 0), i)
              for i in range(t) if feats[i] is not None]
    return [i for _, i in sorted(scored)]


def analog_pick(order, days, t, horizon, k):
    """The first k of order whose horizon ended by day t, none within horizon days of one taken before it."""
    taken = []
    for i in order:
        if len(taken) < k and days[i] + timedelta(days=horizon) <= days[t] and \
                not any(abs((days[i] - days[j]).days) < horizon for j in taken):
            taken.append(i)
    return taken


def forward_close(days, i, horizon):
    """The index of the last close on or before horizon days after close i."""
    return max(j for j in range(i, len(days)) if days[j] <= days[i] + timedelta(days=horizon))


def analog_chances(moves, now, band):
    """The shares (2 places) of moves that, applied to now, end up or down on the band (dir3); flat the rest of 1."""
    ends = [dir3(now, now * (1 + m), band) for m in moves]
    up, down = ((Decimal(ends.count(k)) / len(ends)).quantize(Decimal("0.01")) for k in ("up", "down"))
    return {"up": str(up), "flat": str(1 - up - down), "down": str(down)}


def percentile(xs, q):
    """Linear between the two sorted values around position q × (n - 1)."""
    s = sorted(xs)
    pos = Decimal(q) * (len(s) - 1)
    lo, hi = int(pos), min(int(pos) + 1, len(s) - 1)
    return s[lo] * (1 - (pos - lo)) + s[hi] * (pos - lo)


def level_outcomes(days, values, picked, t, horizon, now, target, cost):
    """For each picked close: its first close within horizon days at or past target / now times it (below for a target
    under now); bought at cost then, its TT-bar buy horizon days later less cost, when that ended by day t. Returns
    (reached count, outcomes)."""
    reached, outcomes = 0, []
    for i in picked:
        hit = next((j for j in range(i + 1, forward_close(days, i, horizon) + 1) if (
            now * values[j] <= target * values[i] if target < now else now * values[j] >= target * values[i])), None)
        if hit is None:
            continue
        reached += 1
        if days[hit] + timedelta(days=horizon) <= days[t]:
            outcomes.append(now * values[forward_close(days, hit, horizon)] / values[i] - cost)
    return reached, outcomes
