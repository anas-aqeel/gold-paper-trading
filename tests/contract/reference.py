"""Reference functions for the Phase 1 rules: canonical bytes and hashes, the lenient reader's view of a schema, the
Digest, the time gate, the blind lock, the order of a run's stages and the latest observation. Production code gives
the same answer for the same input and is tested against these (docs/DEV.md rule 10); tests/contract/test_contracts.py
pins them down.
"""

import copy
import hashlib
import json
import re
from datetime import datetime, timezone

STATEMENT_DIGEST_CHARS = 300
BUILD_DIGEST_VERSION = "2.0.0"   # bump whenever build_digest's output changes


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
    """What a model consumer reads instead of the full Report. With signals hidden: no view or impact."""
    show = signals == "shown"
    v = report["view"]
    view = None
    if show and v:
        view = {k: v[k] for k in ("probabilities", "reference_series", "reference_side", "reference_unit",
                                  "reference_value", "ends_at")}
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
        "signals": signals, "summary": report["summary"], "view": view,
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


# ------------------------------------------------------------------ the blind lock and stage order

DECISION_RECORD_TYPES = ("decision", "snapshot")


def blind_locked(read, run):
    """Does RECORD_LOCKED_UNTIL_BLIND apply? read: {tool, record_type?, producer?, root_run_id?}.
    run: {root_run_id, blind_receipt_id}. Until the run's blind Receipt exists, past decisions and their snapshots
    and other runs' predictor Reports and Digests are locked."""
    if run.get("blind_receipt_id"):
        return False
    rt = read.get("record_type")
    return (rt in DECISION_RECORD_TYPES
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
    The blind_view (with its accepted Receipt) comes before the reveal, the reasoning after the reveal, and the decision
    after the reasoning."""
    out = []
    blind = next((e for e in events if e["type"] == "blind_view"), None)
    reveal = next((e for e in events if e["type"] == "reveal"), None)
    reasoning = next((e for e in events if (e.get("write") or {}).get("tool") == "write_reasoning"), None)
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
        tool = (e.get("write") or {}).get("tool")
        if tool == "write_reasoning" and (not reveal or e["seq"] < reveal["seq"]):
            out.append(f"seq {e['seq']}: reasoning before the reveal")
        if tool == "write_decision" and (not reasoning or e["seq"] < reasoning["seq"]):
            out.append(f"seq {e['seq']}: decision before the reasoning")
        if tool == "write_opinion" and reveal and e["seq"] > reveal["seq"]:
            out.append(f"seq {e['seq']}: blind opinion after the reveal")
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
