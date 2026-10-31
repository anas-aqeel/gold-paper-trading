"""Reference functions for the Phase 1 rules: canonical bytes and hashes, the lenient reader's view of a schema, the
model-facing schema rendered from the registries, the Digest, the time gate, the blind lock and the order of a run's
stages, market sessions and deadlines, n_ind and the scoreboard's record(). Production code gives the same answer for
the same input and is tested against these (docs/DEV.md rule 10); tests/contract/test_contracts.py pins them down.
"""

import copy
import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"
STATEMENT_DIGEST_CHARS = 300
BUILD_DIGEST_VERSION = "1.2.0"   # bump whenever build_digest's output changes


def load(path):
    return json.loads(Path(path).read_text())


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


# ------------------------------------------------------------------ registries

class Registries:
    def __init__(self, root=CONTRACTS):
        self.categories = load(root / "categories.json")["items"]
        self.vocab = load(root / "vocabularies.json")
        self.metrics = load(root / "metrics.json")["items"]
        self.producers = load(root / "producers.json")
        self.rules = self.vocab["resolution_rules"]

    def active(self, items, key):
        return [i[key] for i in items if i.get("status") == "active"]

    def card(self, name):
        return next((p for p in self.producers["producers"] if p["name"] == name), None)

    def values_for(self, binding, card):
        if binding == "categories":
            codes = self.active(self.categories, "code")
            scope = card.get("categories") or []
            if scope:
                codes = [c for c in codes if any(covers(s, c) for s in scope)] + ["other"]
            return codes
        if binding == "finding_types":
            return [t for t in self.vocab[binding] if t != "record" or card["name"] == "memory"]
        if binding == "metrics":
            return self.active(self.metrics, "name")
        if binding == "resolution_rules.event":
            return [r["code"] for r in self.rules if r["status"] == "active" and r["kind"] == "event"]
        if binding in ("impact_channels", "evidence_kinds", "forecaster_kinds", "scenario_tags", "units"):
            return list(self.vocab[binding])
        raise KeyError(binding)


def covers(scope, code):
    """Category matching: code == scope or code starts with scope + '.'."""
    return code == scope or code.startswith(scope + ".")


def render_llm_schema(template, reg, card, max_findings=None):
    """The schema handed to the model for one run: every node carrying '$comment': 'enum-from-registry:<list>' becomes
    {type: string, enum: [...]}, nullable if it was; nothing non-standard is left."""
    schema = copy.deepcopy(template)

    def walk(node):
        if isinstance(node, dict):
            c = node.get("$comment", "")
            if isinstance(c, str) and c.startswith("enum-from-registry:"):
                values = reg.values_for(c.split(":", 1)[1], card)
                nullable = isinstance(node.get("type"), list) and "null" in node["type"]
                node.clear()
                node["type"] = ["string", "null"] if nullable else "string"
                node["enum"] = values + ([None] if nullable else [])
                return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    limit = min(max_findings or card.get("default_max_findings") or 25, 25)
    schema["properties"]["findings"]["maxItems"] = limit
    return schema


# ------------------------------------------------------------------ digest

def build_digest(report, signals="shown", top_n=12):
    """What a model consumer reads instead of the full Report. With signals hidden: no view, impact, forecast or
    forecast finding."""
    show = signals == "shown"
    evidence = {e["evidence_id"]: e for e in report["evidence"]}
    v = report["view"]
    view = None
    if show and v:
        view = {
            "direction": v["direction"], "probabilities": v["probabilities"],
            "reference_series": v["reference_series"], "reference_side": v["reference_side"],
            "reference_unit": v["reference_unit"], "reference_value": v["reference_value"],
            "expected_low": v["expected_low"], "expected_high": v["expected_high"], "ends_at": v["ends_at"],
            "confidence_level": v["confidence"]["level"], "drivers": v["drivers"], "counterpoints": v["counterpoints"],
        }
    readable_findings = [f for f in report["findings"] if show or f["type"] != "forecast"]
    top = []
    for f in readable_findings[:top_n]:
        st = f["statement"]
        if len(st) > STATEMENT_DIGEST_CHARS:
            st = st[:STATEMENT_DIGEST_CHARS].rsplit(" ", 1)[0] + "…"
        imp = f["impact"]
        fc = f["forecast"]
        top.append({
            "finding_id": f["finding_id"], "type": f["type"], "category": f["category"],
            "importance": f["importance"], "title": f["title"], "statement": st,
            "published_at": f["published_at"], "assigned_by": f["assigned_by"],
            "quoted": f["assigned_by"] == "rules",
            "n_sources": len(f["evidence_ids"]),
            "agent_sourced": any(evidence[e]["captured_by"] == "agent" for e in f["evidence_ids"] if e in evidence),
            "impact": ({k: imp[k] for k in ("direction", "strength", "horizon", "acts_on")} if show and imp else None),
            "forecast": ({"forecaster": fc["forecaster"]["forecaster_id"] or fc["forecaster"]["name"],
                          "target_series": fc["target_series"], "direction": fc["direction"],
                          "point": fc["point"], "low": fc["low"], "high": fc["high"], "by": fc["by"]}
                         if show and fc else None),
        })
    problems = ([{"level": "error", "code": p["code"], "message": p["message"][:200]} for p in report["errors"]]
                + [{"level": "warning", "code": p["code"], "message": p["message"][:200]} for p in report["warnings"]])
    return {
        "contract": "digest", "schema_version": "1.1", "builder_version": BUILD_DIGEST_VERSION,
        "report_id": report["report_id"], "asset": report["asset"],
        "producer": {k: report["producer"][k] for k in ("name", "kind", "version")},
        "status": report["status"], "status_reason": report["status_reason"], "as_of": report["as_of"],
        "signals": signals, "summary": report["summary"], "view": view, "continuity": None,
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
    Records without an as_of (outcomes) count from stored_at."""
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


# ------------------------------------------------------------------ the blind lock and stage order

DECISION_RECORD_TYPES = ("prediction", "snapshot")


def blind_locked(read, run):
    """Does RECORD_LOCKED_UNTIL_BLIND apply? read: {tool, record_type?, status?, producer?, root_run_id?}.
    run: {root_run_id, blind_receipt_id}. Until the run's blind Receipt exists, open calls and their snapshots and
    other runs' predictor Reports and Digests are locked."""
    if run.get("blind_receipt_id"):
        return False
    rt = read.get("record_type")
    return ((rt in DECISION_RECORD_TYPES and read.get("status") == "open")
            or (rt in ("report", "digest") and read.get("producer") == "predictor"
                and read.get("root_run_id") != run["root_run_id"]))


def gateway(read, run):
    """What the store gateway answers for one read: None (the data) or a problem code.
    The gate comes first: a record past it does not exist for this run. read may carry 'gate' (a gate_view)."""
    if read.get("gate") is not None and not readable(read["gate"], run):
        return "NOT_AVAILABLE_AT_CUTOFF"
    if blind_locked(read, run):
        return "RECORD_LOCKED_UNTIL_BLIND"
    return None


def stage_problems(events, run):
    """Order rules for one run's event log (run events: blind_view, reveal).
    events: [{seq, type, read?, answer?, write?, receipt_id?}], in seq order. A read logs the gateway's answer
    ('ok' or a problem code); it must be what gateway() answers given whether the blind_view came first.
    The blind_view (with its accepted Receipt) comes before the reveal, and the final opinion after the reveal."""
    out = []
    blind = next((e for e in events if e["type"] == "blind_view"), None)
    reveal = next((e for e in events if e["type"] == "reveal"), None)
    if reveal and (not blind or blind["seq"] > reveal["seq"]):
        out.append("reveal before the blind view")
    if blind and not blind.get("receipt_id"):
        out.append("blind_view without its Receipt")
    for e in events:
        if e.get("read"):
            state = dict(run, blind_receipt_id=blind["receipt_id"] if blind and blind["seq"] < e["seq"] else None)
            expected = gateway(e["read"], state) or "ok"
            if e.get("answer", "ok") != expected:
                out.append(f"seq {e['seq']}: answered {e.get('answer', 'ok')}, the gateway must answer {expected}")
        w = e.get("write") or {}
        if w.get("tool") == "write_opinion" and w.get("stage") == "final" and (not reveal or e["seq"] < reveal["seq"]):
            out.append(f"seq {e['seq']}: final opinion before the reveal")
        if w.get("tool") == "write_opinion" and w.get("stage") == "blind" and reveal and e["seq"] > reveal["seq"]:
            out.append(f"seq {e['seq']}: blind opinion after the reveal")
    return out


# ------------------------------------------------------------------ sessions, n_ind and record()

KARACHI = timezone(timedelta(hours=5))
SESSION_EPOCH = date(2026, 1, 5)   # a Monday
SESSIONS_PER_BLOCK = 12
DEADLINE_UTC_TIME = "19:00:00Z"    # midnight in Karachi: the end of the deadline session
END_VALUE_SESSIONS = 3             # no end value in the 3 sessions up to the deadline → unresolved


def session_index(ts):
    """Market sessions (Monday to Saturday, Karachi date) from SESSION_EPOCH to ts. A Sunday counts with Saturday."""
    weeks, rest = divmod((utc(ts).astimezone(KARACHI).date() - SESSION_EPOCH).days, 7)
    return weeks * 6 + min(rest, 5)


def count_independent(times):
    """n_ind: the number of distinct 12-session blocks the decisions fall in."""
    return len({session_index(t) // SESSIONS_PER_BLOCK for t in times})


def _q4(d):
    return str(d.quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN))


def rate(hits, n):
    """A rate as a 4-decimal string."""
    return _q4(Decimal(hits) / Decimal(n))


def record(outcomes, run):
    """Counts of outcomes readable at the run's cutoff, so a score as of T never changes when later outcomes are added.
    Outcomes: {outcome_id, target_as_of, result, run, stored_at}."""
    seen = [o for o in outcomes if readable(gate_view("outcome", o), run)]
    hits = sum(1 for o in seen if o["result"] == "came_true")
    return {"n": len(seen), "n_ind": count_independent([o["target_as_of"] for o in seen]), "hits": hits,
            "raw": rate(hits, len(seen)) if seen else None, "record_ids": sorted(o["outcome_id"] for o in seen)}


def _kdate(x):
    """A Karachi calendar date from a UTC Z time; a date or 'YYYY-MM-DD' passes through."""
    if isinstance(x, date) and not isinstance(x, datetime):
        return x
    if isinstance(x, str) and len(x) == 10:
        return date.fromisoformat(x)
    return (x if isinstance(x, datetime) else utc(x)).astimezone(KARACHI).date()


def _holidays(holidays):
    return {_kdate(h) for h in holidays or ()}


def sessions_between(start, end, holidays=()):
    """Market sessions after the Karachi date of start, up to and including the Karachi date of end: Monday to
    Saturday, minus the holidays given (Karachi dates). 0 when end is not on a later date."""
    hol = _holidays(holidays)
    d, last, n = _kdate(start), _kdate(end), 0
    while d < last:
        d += timedelta(days=1)
        if d.weekday() < 6 and d not in hol:
            n += 1
    return n


def session_deadline(as_of, n_sessions, holidays=()):
    """19:00:00Z (midnight in Karachi) on the n-th session after the Karachi date of as_of, counting the holidays in
    force at as_of. Stored once and never recomputed: a holiday added later doesn't move it."""
    hol = _holidays(holidays)
    d, n = _kdate(as_of), 0
    while n < n_sessions:
        d += timedelta(days=1)
        if d.weekday() < 6 and d not in hol:
            n += 1
    return f"{d.isoformat()}T{DEADLINE_UTC_TIME}"


def deadline_session(deadline_at):
    """The Karachi date of the deadline session (deadline_at itself is midnight in Karachi, the next date)."""
    return (utc(deadline_at) - timedelta(seconds=1)).astimezone(KARACHI).date()


def latest_observation(observations, name, side, run, at_or_before=None):
    """The latest stored observation of a series that passes the gate at the run (by observed_at, else stored_at),
    optionally at or before a time. observations: {observation_id, name, side, value, observed_at, run, stored_at}."""
    cap = utc(at_or_before) if at_or_before else None
    seen = [o for o in observations if (o["name"], o["side"]) == (name, side)
            and readable(gate_view("observation", o), run)
            and (cap is None or utc(o["observed_at"] or o["stored_at"]) <= cap)]
    return max(seen, key=lambda o: (utc(o["observed_at"] or o["stored_at"]), utc(o["stored_at"]), o["observation_id"]),
               default=None)


def at_deadline(deadline_at):
    """The reading side of the gate at a deadline: live records stored by deadline_at, so an outcome is the same
    whenever the checks engine computes it (a late feed can't change it)."""
    return {"root_run_id": None, "mode": "live", "as_of": deadline_at}


def end_value(observations, series, deadline_at, run, holidays=()):
    """The end value at a deadline: the last value of the series observed at or before deadline_at and stored by
    deadline_at (at_deadline), whatever the run's later cutoff; None before the deadline, or if there is none in the
    3 sessions up to the deadline session (then the call is unresolved)."""
    if utc(run["as_of"]) < utc(deadline_at):
        return None
    last = latest_observation(observations, series["name"], series["side"], at_deadline(deadline_at),
                              at_or_before=deadline_at)
    if last is None:
        return None
    if sessions_between(utc(last["observed_at"] or last["stored_at"]), deadline_session(deadline_at),
                        holidays) >= END_VALUE_SESSIONS:
        return None
    return last
