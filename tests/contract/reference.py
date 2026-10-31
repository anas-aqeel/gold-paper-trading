"""Reference functions the contract depends on, used by the contract checks.

These pin down behaviour every implementation must match: canonical bytes and
hashes, the lenient reader's view of a schema, rendering the model-facing
schema from the registries, and building the digest a model reads. The real
system will import or re-implement them; the checks compare against these.

From Idea 8 (docs/SCHEMA.md §16) they also pin down runtime rules, so the
future runtime has a tested spec: the time gate, the blind lock and the order
of a run's stages, the chain hash, lessons in force, independent windows and
shrinkage, and the evaluation of structured watch tests.

From Idea 7 (docs/SCHEMA.md §17, research 11) they pin down open cases: who owns
a case, market sessions and the fixed deadline, the expected move, folding a
case's events, the move since a case or call opened (move_since), the
remaining move after costs, the association gap, the text-leak rule, the case
prior from the event study and size scoring.
"""

import copy
import hashlib
import json
import operator
import re
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"
STATEMENT_DIGEST_CHARS = 300
DIGEST_CONTINUITY_FIELDS = ("pass", "pass_reason", "view_status", "change_size", "deep_age_hours", "new_items_seen")
BUILD_DIGEST_VERSION = "1.2.0"   # bump whenever build_digest's output changes; digest 1.1 records it
MEMORY_SCOPES = ("none", "self")  # agent spec memory_scope (ARCHITECTURE §3); there is no agent-spec schema file yet


def load(path):
    return json.loads(Path(path).read_text())


def canonical_bytes(obj):
    """Sorted keys, no spaces, UTF-8. The bytes that get hashed and chained."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def content_hash(obj):
    return "sha256:" + hashlib.sha256(canonical_bytes(obj)).hexdigest()


def utc(s):
    """Parse a stored time. Stored times are always ...Z; anything else is a bug."""
    if s is None:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def lenient(schema):
    """The reader's view of a strict schema (SCHEMA §5): unknown fields, longer text,
    more items and unknown enum values are all readable; a new major is not."""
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
    def __init__(self, root=CONTRACTS / "registry"):
        self.categories = load(root / "categories.json")["items"]
        self.vocab = load(root / "vocabularies.json")
        self.metrics = load(root / "metrics.json")["items"]
        self.producers = load(root / "producers.json")
        self.rules = load(root / "resolution_rules.json")["items"]
        self.problems = load(root / "problems.json")
        self.sources = load(root / "sources.json")["items"]
        self.forecasters = load(root / "forecasters.json")["items"]
        self.extensions = load(root / "extensions.json")["items"]

    def active(self, items, key="value"):
        return [i[key] for i in items if i.get("status") == "active"]

    def card(self, name):
        return next((p for p in self.producers["producers"] if p["name"] == name), None)

    def asset(self, code):
        return next((a for a in self.vocab["assets"] if a["value"] == code), None)

    def values_for(self, binding, card):
        if binding == "categories":
            codes = self.active(self.categories, "code")
            scope = card.get("categories") or []
            if scope:
                codes = [c for c in codes if any(c == s or c.startswith(s + ".") for s in scope)] + ["other"]
            return codes
        if binding == "finding_types":
            types = self.active(self.vocab["finding_types"])
            if card["name"] != "memory":
                types = [t for t in types if t not in ("lesson", "record")]
            if card["name"] != "memory_analyst":
                types = [t for t in types if t != "pattern"]
            return types
        if binding == "metrics":
            return self.active(self.metrics, "name")
        if binding == "resolution_rules.event":
            return [r["code"] for r in self.rules if r["status"] == "active" and r["kind"] == "event"]
        if binding in ("impact_channels", "evidence_kinds", "forecaster_kinds", "scenario_tags", "units",
                       "opinion_stage", "view_status", "pass", "change_size", "case_status"):
            return self.active(self.vocab[binding])
        raise KeyError(binding)


def render_llm_schema(template, reg, card, max_findings=None):
    """The schema handed to `claude -p --json-schema` for one run.

    Every node carrying '$comment': 'enum-from-registry:<list>' becomes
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

# remaining_move_after_costs's metrics that rest on a specialist's judgement (signal_class specialist in metrics.json):
# hidden with the other signals when the Report answers a case (builder 1.2.0)
CASE_SIGNAL_METRICS = ("move.expected_pct", "move.share_done_pct", "move.remaining_pct", "move.remaining_net_pct")


def build_digest(report, signals="shown", top_n=12, schema_version="1.1"):
    """What a model consumer reads instead of the full Report. Digest 1.1 adds builder_version and the continuity
    line (which pass ran and why, carried or revised, change_size; shown whatever the signals setting, since it is
    not directional); schema_version="1.0" rebuilds a stored 1.0 Digest exactly.
    Builder 1.2.0 (Idea 7): with signals hidden, a Report whose request.params.case_id is set drops the metrics in
    CASE_SIGNAL_METRICS (the specialist's expected move and what follows from it). A 1.2 Report's case_actions are
    never shown: cases are locked until the blind view, and Digests feed stage 1."""
    show = signals == "shown"
    hide_case = not show and bool((report["request"].get("params") or {}).get("case_id"))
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
    readable = [f for f in report["findings"] if show or f["type"] != "forecast"]
    top = []
    for f in readable[:top_n]:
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
    head = {"contract": "digest", "schema_version": schema_version}
    if schema_version != "1.0":
        head["builder_version"] = BUILD_DIGEST_VERSION
    body = {
        "report_id": report["report_id"], "asset": report["asset"],
        "producer": {k: report["producer"][k] for k in ("name", "kind", "version")},
        "status": report["status"], "status_reason": report["status_reason"], "as_of": report["as_of"],
        "signals": signals, "summary": report["summary"], "view": view,
    }
    if schema_version != "1.0":
        c = report.get("continuity")
        body["continuity"] = {k: c[k] for k in DIGEST_CONTINUITY_FIELDS} if c else None
    return head | body | {
        "metrics": [{k: m[k] for k in ("metric_id", "name", "side", "value", "unit", "session_date", "observed_at", "status")}
                    for m in report["metrics"] if not (hide_case and m["name"] in CASE_SIGNAL_METRICS)],
        "top": top,
        "counts": {"findings": len(report["findings"]), "metrics": len(report["metrics"]), "evidence": len(report["evidence"])},
        "omitted": len(report["findings"]) - len(top),
        "problems": problems,
        "children": [{"report_id": c["report_id"], "producer": c["producer"], "status": c["status"]} for c in report["children"]],
    }


# ------------------------------------------------------------------ the time gate (SCHEMA §16.2)

def gate_view(record_type, body):
    """The fields the time gate reads, from any stored record. A 1.0 Report has no stored_at: read it as created_at.
    Records without an as_of (lessons, invalidations, outcomes) count from stored_at."""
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
    Only a study labelled backfill may gate on publish time: (c) X is live or backfill and X.available_at ≤ T.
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


# ------------------------------------------------------------------ the blind lock and stage order (SCHEMA §16.3)

BLIND_LOCKED_TOOLS = ("open_items", "remaining_move_after_costs")
BLIND_LOCKED_RECORD_TYPES = ("account", "position", "exit", "case", "case_event")
DECISION_RECORD_TYPES = ("prediction", "snapshot", "decision")


def blind_locked(read, run):
    """Does RECORD_LOCKED_UNTIL_BLIND apply? read: {tool, record_type?, status?, producer?, root_run_id?, reader?}.
    run: {root_run_id, blind_receipt_id}. Nothing is locked once the run's blind Receipt exists.
    reader: who reads (default the predictor). Cases and case events are locked like the account until the blind
    view, with one exception: a specialist reads its own open cases through last_run (SCHEMA §17). No other tool
    returns another owner's case, so open_items, store_as_of and remaining_move_after_costs stay locked for every
    reader. The other rules are unchanged for every other read."""
    if run.get("blind_receipt_id"):
        return False
    if read.get("record_type") in ("case", "case_event") and read.get("tool") == "last_run" \
            and read.get("reader", "predictor") != "predictor":
        return False
    rt = read.get("record_type")
    return (read.get("tool") in BLIND_LOCKED_TOOLS
            or rt in BLIND_LOCKED_RECORD_TYPES
            or (rt in DECISION_RECORD_TYPES and read.get("status") == "open")
            or read.get("producer") == "memory_analyst"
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
    """Order rules for one run's event log (run events: blind_view, reveal; ARCHITECTURE §3).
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


def step1_problems(events, run, written_at):
    """Post-mortem step 1 (SCHEMA §16.7): one request per decision with as_of = that decision's written_at, so the
    time gate itself hides the outcome; the step-1 note is stored (event 'note_stored', with its Receipt) before
    any outcome is read."""
    out = []
    if run["as_of"] != written_at:
        out.append("step 1 must run as of the decision's written_at")
    note = next((e for e in events if e["type"] == "note_stored" and e.get("receipt_id")), None)
    for e in events:
        r = e.get("read")
        if not r:
            continue
        if r.get("gate") and e.get("answer", "ok") == "ok" and not readable(r["gate"], run):
            out.append(f"seq {e['seq']}: read a record stored after written_at")
        if r.get("record_type") == "outcome" and e.get("answer", "ok") == "ok" and (not note or e["seq"] < note["seq"]):
            out.append(f"seq {e['seq']}: outcome read before the step-1 note's Receipt")
    return out


# ------------------------------------------------------------------ records: chain hash, lessons in force

def chain_hash(prev_hash, record):
    """DESIGN §3: hash = SHA-256(prev_hash ‖ canonical bytes). prev_hash is its UTF-8 text ('' for the first
    record); the record's own 'hash' field is left out of the bytes. Decision hashes never change."""
    body = {k: v for k, v in record.items() if k != "hash"}
    return "sha256:" + hashlib.sha256((prev_hash or "").encode("utf-8") + canonical_bytes(body)).hexdigest()


def lessons_in_force(lessons, invalidations, run):
    """Approved lessons a run may use: readable at its cutoff, valid_from ≤ T < valid_until, approved by T,
    and not withdrawn by an invalidation that is itself readable at T."""
    t = utc(run["as_of"])
    gone = {i["target_id"] for i in invalidations if readable(gate_view("invalidation", i), run)}
    return sorted(l["lesson_id"] for l in lessons
                  if readable(gate_view("lesson", l), run) and l["lesson_id"] not in gone
                  and utc(l["approval"]["approved_at"]) <= t and utc(l["valid_from"]) <= t < utc(l["valid_until"]))


# ------------------------------------------------------------------ small samples (DESIGN §5)

KARACHI = timezone(timedelta(hours=5))
SESSION_EPOCH = date(2026, 1, 5)   # a Monday
SESSIONS_PER_BLOCK = 12


def session_index(ts):
    """Market sessions (Monday to Saturday, Karachi date) from SESSION_EPOCH to ts. A Sunday counts with Saturday.
    TODO: subtract Pakistan holidays once the stored market calendar exists (DESIGN §1.3)."""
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


def shrink(raw, n_ind, k, prior):
    """memory/sample@1's shrunk rate and interval from raw, n_ind, k and prior (DESIGN §5: a beta prior of strength k
    centred on the base rate as of the cutoff). shrunk = (raw × n_ind + k × prior) / (n_ind + k);
    interval95 = shrunk ± 1.96 × sqrt(shrunk × (1 − shrunk) / (n_ind + k + 1)), clipped to [0, 1]:
    the normal approximation to that beta posterior. Returns 4-decimal strings."""
    raw, prior = Decimal(str(raw)), Decimal(str(prior))
    m = (raw * n_ind + k * prior) / (n_ind + k)
    half = Decimal("1.96") * (m * (1 - m) / (n_ind + k + 1)).sqrt()
    return _q4(m), [_q4(max(Decimal(0), m - half)), _q4(min(Decimal(1), m + half))]


def record(outcomes, run):
    """The one record() function (DESIGN §5): counts of outcomes readable at the run's cutoff, so a score as of T
    never changes when later outcomes are added. Outcomes: {outcome_id, target_as_of, result, run, stored_at}."""
    seen = [o for o in outcomes if readable(gate_view("outcome", o), run)]
    hits = sum(1 for o in seen if o["result"] == "came_true")
    return {"n": len(seen), "n_ind": count_independent([o["target_as_of"] for o in seen]), "hits": hits,
            "raw": rate(hits, len(seen)) if seen else None, "record_ids": sorted(o["outcome_id"] for o in seen)}


# ------------------------------------------------------------------ continuity (SCHEMA §16.1)

DEEP_AFTER_CHANGES = 3   # surface passes marked minor or major since the last deep pass


def deep_pass_due(chain):
    """Have changes built up enough that this pass must be deep (pass_reason changes_built_up)? research 10 §5.

    chain: the continuity blocks of the specialist's own earlier Reports, newest first (builds_on's block, then
    the one it built on, ...). None stands for a Report from before 1.1, which counts as a deep pass. Code counts
    the surface passes since the last deep pass whose change_size is minor or major: 3 of them make a deep pass
    due, and so does a single major (the next pass is deep at once).
    Returns True or False, or None when the chain ends before reaching a deep pass and the count is still short."""
    count = 0
    for c in chain:
        if c is None or c["pass"] == "deep":
            return False
        if c["change_size"] == "major":
            return True
        if c["change_size"] == "minor":
            count += 1
            if count >= DEEP_AFTER_CHANGES:
                return True
    return None


def move_pct(start, end):
    """Signed % move from start to end, 4 decimals: the continuity block's reference_move_pct."""
    return _q4((Decimal(end) / Decimal(start) - 1) * 100)


_OPS = {"gt": operator.gt, "ge": operator.ge, "lt": operator.lt, "le": operator.le}
_DECIMAL = re.compile(r"^-?[0-9]+(\.[0-9]+)?$")


def watch_test_tripped(test, latest, earlier=None):
    """Evaluate a structured watch test or signpost. It is data: the operator comes from a fixed table and every
    number is parsed as a decimal, so no string is ever evaluated as code. latest: the latest value; earlier: the
    value in force `window` days before (pct_change only). Returns True, False, or None when a value is missing.
    Raises ValueError on anything that isn't a well-formed test."""
    if test.get("op") not in _OPS or test.get("measure") not in ("level", "pct_change"):
        raise ValueError("not a watch test")
    for s in (test.get("threshold"), latest, earlier):
        if s is not None and not (isinstance(s, str) and _DECIMAL.match(s)):
            raise ValueError("numbers in a watch test are decimal strings")
    if test.get("threshold") is None:
        raise ValueError("a watch test needs a threshold")
    if latest is None or (test["measure"] == "pct_change" and earlier is None):
        return None
    x = Decimal(latest) if test["measure"] == "level" else (Decimal(latest) / Decimal(earlier) - 1) * 100
    return _OPS[test["op"]](x, Decimal(test["threshold"]))


# ------------------------------------------------------------------ open cases (Idea 7: SCHEMA §17, research 11)
#
# Every number has 4 decimals, rounded half-even, computed from unrounded inputs and rounded once.

CASE_SERIES = {"name": "gold.pk.rwp.tt_bar.tola_24k", "side": "sell"}   # moves are stated and scored on the TT-bar sell
WORLD_SERIES = {"name": "gold.world.spot.usd_oz", "side": "spot"}
CASE_STATUSES = ("developing", "escalating", "fading", "resolved")   # vocabularies.case_status; the fold knows these
CASE_OPEN_STATUSES = ("developing", "escalating")                    # status_at_open
CASE_EVENT_KINDS = ("update", "expire", "void")
CASE_WINDOW_MAX = 24
MAX_OPEN_CASES = 5
CASE_DEADLINE_UTC_TIME = "19:00:00Z"   # midnight in Karachi: the end of the deadline session
CASE_REFUSALS = ("CASE_NOT_OWNED", "CASE_CLOSED", "CASE_LIMIT")   # a refused action is dropped, the Report is stored
MIN_PRIOR_N_IND = 10                   # DESIGN §6.4: no prior from a study below n_ind 10 (NO_PRIOR)
END_VALUE_SESSIONS = 3                 # res.case.v1: no end value in the 3 sessions up to the deadline → unresolved
PACKING_PER_BAR = Decimal(2000)        # Rs 2,000 packing per bar on the round trip (PLAN D4)
ASSOCIATION_OFFSET = Decimal(22536)    # research 08: association rate = 100 × quoted $/oz + Rs 22,536
REMAINING_MOVE_METRICS = ("move.since.world_pct", "move.since.local_pct", "move.since.sessions_used",
                          "move.since.window_used_pct", "move.expected_pct", "move.share_done_pct", "move.remaining_pct",
                          "move.round_trip_cost_pct", "move.remaining_net_pct")
CASE_ID_PATTERN = re.compile(r"\b(cas|cev)_[0-9A-HJKMNP-TV-Z]{26}\b")


def _dec(x):
    return x if isinstance(x, Decimal) else Decimal(str(x))


def covers(scope, code):
    """Category matching (categories.json): code == scope or code starts with scope + '.'."""
    return code == scope or code.startswith(scope + ".")


def case_owner(category, producers, active_names):
    """Who opens and updates a case in this category: the active producer whose card categories cover it; if several
    do, the deepest in the name tree (news.geopolitics rather than news). None for 'other' and memory.*: nobody opens
    a case there. Update rights follow the category, not the name. producers: the producer cards."""
    if category == "other" or covers("memory", category):
        return None
    hits = []
    for p in producers:
        scopes = [c for c in p.get("categories", []) if covers(c, category)]
        if p["name"] in active_names and scopes:
            hits.append((-p["name"].count("."), -max(len(c) for c in scopes), p["name"]))
    return min(hits)[2] if hits else None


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
    Saturday, minus the holidays given (Karachi dates, from the latest pakistan_calendar readable at the cutoff).
    0 when end is not on a later date."""
    hol = _holidays(holidays)
    d, last, n = _kdate(start), _kdate(end), 0
    while d < last:
        d += timedelta(days=1)
        if d.weekday() < 6 and d not in hol:
            n += 1
    return n


def case_deadline(as_of, window_sessions, holidays=()):
    """19:00:00Z (midnight in Karachi) on the window_sessions-th session after the Karachi date of as_of, counting
    holidays in the calendar readable at as_of. Stored once and never recomputed: a holiday added later doesn't move it."""
    if not isinstance(window_sessions, int) or not 1 <= window_sessions <= CASE_WINDOW_MAX:
        raise ValueError(f"a case window is 1 to {CASE_WINDOW_MAX} sessions")
    hol = _holidays(holidays)
    d, n = _kdate(as_of), 0
    while n < window_sessions:
        d += timedelta(days=1)
        if d.weekday() < 6 and d not in hol:
            n += 1
    return f"{d.isoformat()}T{CASE_DEADLINE_UTC_TIME}"


def deadline_session(deadline_at):
    """The Karachi date of the deadline session (deadline_at itself is midnight in Karachi, the next date)."""
    return (utc(deadline_at) - timedelta(seconds=1)).astimezone(KARACHI).date()


def expected_move(scenarios):
    """A case's expected move in %: Σ p × (low + high) / 2, from the scenarios' signed % moves on the TT-bar sell."""
    return _q4(sum((_dec(s["probability"]) * (_dec(s["move_low_pct"]) + _dec(s["move_high_pct"])) / 2
                    for s in scenarios), Decimal(0)))


PROBABILITY_TOLERANCE = Decimal("0.02")   # within 0.02 of 1 is rescaled (PROBABILITIES_RENORMALISED); further off is refused


def _renormalise(scenarios):
    """Scenario probabilities must sum to 1: a sum within 0.02 of 1 is rescaled (PROBABILITIES_RENORMALISED); any
    other sum raises ValueError (invalid output: a retry). The same rule for opens, reweights and restatements."""
    total = sum((_dec(s["probability"]) for s in scenarios), Decimal(0))
    if abs(total - 1) > PROBABILITY_TOLERANCE:
        raise ValueError(f"scenario probabilities sum to {total}, not 1")
    if total == 1:
        return [dict(s) for s in scenarios], []
    return [dict(s, probability=float(_q4(_dec(s["probability"]) / total))) for s in scenarios], ["PROBABILITIES_RENORMALISED"]


def scenarios_from_model(scenarios):
    """The wrapper's step from the model's case scenarios to stored ones: 2 to 4 scenarios, unique labels, low ≤ high,
    probabilities that sum to 1 (rescaled when within 0.02 of 1: PROBABILITIES_RENORMALISED), ranges as 4-decimal
    strings. Returns (scenarios, warnings). Raises ValueError on anything else (invalid output: a retry)."""
    if not 2 <= len(scenarios) <= 4 or len({s["label"] for s in scenarios}) != len(scenarios):
        raise ValueError("2 to 4 scenarios with unique labels")
    if any(_dec(s["move_low_pct"]) > _dec(s["move_high_pct"]) for s in scenarios):
        raise ValueError("a scenario's low move is above its high move")
    scaled, warnings = _renormalise(scenarios)
    out = [{"label": s["label"], "probability": s["probability"],
            "move_low_pct": _q4(_dec(s["move_low_pct"])), "move_high_pct": _q4(_dec(s["move_high_pct"]))}
           for s in scaled]
    return out, warnings


def reweight(scenarios, weights):
    """An update that reweights: the labels must be exactly the current labels, and the ranges stay byte-identical.
    The new probabilities follow the open's rule (_renormalise). Returns (scenarios, warnings); raises ValueError
    otherwise (invalid output: a retry)."""
    new = {w["label"]: w["probability"] for w in weights}
    if len(new) != len(weights) or sorted(new) != sorted(s["label"] for s in scenarios):
        raise ValueError("a reweight names exactly the current labels")
    return _renormalise([dict(s, probability=new[s["label"]]) for s in scenarios])


def restate_from_today(scenarios_from_today, local_open, local_now):
    """An update that restates its scenarios from today's price: checked like an open (scenarios_from_model: 2 to 4,
    unique labels, low ≤ high, probabilities rescaled within 0.02 of 1, else ValueError), then converted to from-open
    terms with to_open_terms. Returns (scenarios, warnings). The event stores the model's form unchanged in
    scenarios_from_today and this result in scenarios."""
    checked, warnings = scenarios_from_model(scenarios_from_today)
    return to_open_terms(checked, local_open, local_now), warnings


def to_open_terms(scenarios_from_today, local_open, local_now):
    """An update that restates its scenarios from today's price, converted to from-open terms:
    (1 + m_open/100) = (1 + m_today/100)(1 + R_local/100), where R_local is the TT-bar move since the case opened
    at the event's as_of (local_now / local_open − 1, unrounded). Labels and probabilities are unchanged."""
    k = _dec(local_now) / _dec(local_open)
    conv = lambda m: _q4(((1 + _dec(m) / 100) * k - 1) * 100)  # noqa: E731
    return [{"label": s["label"], "probability": s["probability"],
             "move_low_pct": conv(s["move_low_pct"]), "move_high_pct": conv(s["move_high_pct"])}
            for s in scenarios_from_today]


def fold_case(case, events, run):
    """A case as it stands for a run: its case_event records that pass the gate at the run, ordered by (stored_at,
    event_id), applied in turn. The fold stops at expire, at void or at status resolved; an update after a close (or
    at or after the deadline) is not applied (CASE_CLOSED). An unknown kind or status stops the fold too: open false,
    closed_reason unreadable_event, problem UNKNOWN_VALUE (it fails closed). If the case is still open and the run's
    as_of is at or after deadline_at, it closes with deadline_passed."""
    deadline = utc(case["deadline_at"])
    seen = sorted((e for e in events if e.get("case_id") == case["case_id"] and readable(gate_view("case_event", e), run)),
                  key=lambda e: (utc(e["stored_at"]), e["event_id"]))
    st = {"status": case["status_at_open"], "open": True, "closed_reason": None, "scenarios": case["scenarios"],
          "expected_move_pct": case["expected_move_pct"], "deadline_at": case["deadline_at"], "event_ids": [],
          "problems": []}
    for e in seen:
        kind = e.get("kind")
        if kind not in CASE_EVENT_KINDS or (kind == "update" and e.get("status") not in CASE_STATUSES):
            if st["open"]:
                st.update(open=False, closed_reason="unreadable_event")
                st["problems"].append("UNKNOWN_VALUE")
            break
        if not st["open"] or (kind == "update" and utc(e["as_of"]) >= deadline):
            if kind == "update":
                st["problems"].append("CASE_CLOSED")
            continue
        st["event_ids"].append(e["event_id"])
        if kind == "update":
            st["status"] = e["status"]
            if e.get("scenarios") is not None:
                st["scenarios"], st["expected_move_pct"] = e["scenarios"], e["expected_move_pct"]
            if e["status"] == "resolved":
                st.update(open=False, closed_reason="resolved")
        else:
            st.update(open=False, closed_reason="expired" if kind == "expire" else "void")
    if st["open"] and utc(run["as_of"]) >= deadline:
        st.update(open=False, closed_reason="deadline_passed")
    return st


def case_record_status(state):
    """records@1 item.status for a case: open → open; closed as resolved, expired or deadline_passed → resolved;
    void → void. A fold that stopped on an unreadable event has no status (null)."""
    if state["open"]:
        return "open"
    return {"resolved": "resolved", "expired": "resolved", "deadline_passed": "resolved", "void": "void"}.get(
        state["closed_reason"])


def case_refusals(report, opens, updates, open_before, producers, active_names):
    """What the case writer flags in one Report, as (code, field, case_id) warnings. A refused action (CASE_REFUSALS)
    is dropped, with field case_opens[i] or case_updates[i]; the Report is still stored. report: {producer, kind, pass, pass_reason, thread, as_of}; thread is true for a follow-up thread
    answer. opens: the opening findings' categories, in case_opens order. updates: in case_updates order, the case
    each handle names and its fold at the Report's run, as {case, state}. open_before: the open cases in the categories
    it owns (case_owner), whoever opened them, before this Report, as {case_id: state}.
    - CASE_NOT_OWNED: a writer that isn't the category's owner; an open on a surface pass; any case output on a blind
      audit or in a follow-up thread answer; any case output from tools, the predictor or composites.
    - CASE_CLOSED: an update to a closed case, or with as_of at or after its deadline.
    - CASE_LIMIT: at most 5 open cases per owner, counted after this Report's updates; opens beyond are refused in order.
    - CASE_NOT_RESTATED: a deep pass (not a blind audit) lists every open case it owns in case_updates."""
    out = []
    may_write = report["kind"] == "agent" and report["pass_reason"] != "blind_audit" and not report.get("thread")
    still_open = set(open_before)
    for i, u in enumerate(updates):
        f = f"case_updates[{i}]"
        cid = u["case"]["case_id"]
        if not may_write or case_owner(u["case"]["category"], producers, active_names) != report["producer"]:
            out.append(("CASE_NOT_OWNED", f, cid))
        elif not u["state"]["open"] or utc(report["as_of"]) >= utc(u["case"]["deadline_at"]):
            out.append(("CASE_CLOSED", f, cid))
        elif u.get("status") == "resolved":
            still_open.discard(u["case"]["case_id"])
    count = len(still_open)
    for i, category in enumerate(opens):
        f = f"case_opens[{i}]"
        if not may_write or report["pass"] != "deep" or case_owner(category, producers, active_names) != report["producer"]:
            out.append(("CASE_NOT_OWNED", f, None))
        elif count >= MAX_OPEN_CASES:
            out.append(("CASE_LIMIT", f, None))
        else:
            count += 1
    if may_write and report["pass"] == "deep":
        named = {u["case"]["case_id"] for u in updates}
        out += [("CASE_NOT_RESTATED", "case_updates", cid) for cid in sorted(set(open_before) - named)]
    return out


# ------------------------------------------------------------------ measuring the move (research 11 §4)

def _pct(start, end):
    return (_dec(end) / _dec(start) - 1) * 100


def latest_observation(observations, name, side, run, at_or_before=None):
    """The latest stored observation of a series that passes the gate at the run (by observed_at, else stored_at),
    optionally at or before a time. observations: {observation_id, name, side, value, observed_at, run, stored_at}."""
    cap = utc(at_or_before) if at_or_before else None
    seen = [o for o in observations if (o["name"], o["side"]) == (name, side)
            and readable(gate_view("observation", o), run)
            and (cap is None or utc(o["observed_at"] or o["stored_at"]) <= cap)]
    return max(seen, key=lambda o: (utc(o["observed_at"] or o["stored_at"]), utc(o["stored_at"]), o["observation_id"]),
               default=None)


def prediction_anchor(prediction, fill=None):
    """The anchor of a call: the TT-bar sell at the fill if the call filled (fill: {value, observed_at,
    observation_id}), otherwise the TT-bar sell in its market_conditions; world spot from market_conditions."""
    mc = {(m["name"], m["side"]): m for m in prediction["market_conditions"]}
    ref = fill or mc.get((CASE_SERIES["name"], CASE_SERIES["side"])) or {}
    world = mc.get((WORLD_SERIES["name"], WORLD_SERIES["side"])) or {}
    return [{"role": "reference", **CASE_SERIES, "value": ref.get("value"), "observed_at": ref.get("observed_at"),
             "observation_id": ref.get("observation_id")},
            {"role": "world", **WORLD_SERIES, "value": world.get("value"), "observed_at": world.get("observed_at"),
             "observation_id": world.get("observation_id")}]


def move_since(anchor, since, observations, run, holidays=(), window_sessions=None):
    """The move since a case or call opened. A platform code function (phase 3): no agent's toolbox holds it and no
    model calls it. It fills the owner's pack, the stage-2 open-cases table, remaining_move_after_costs's first four
    metrics and the case scores.
    anchor: a case's anchor, or prediction_anchor(). since: the anchor's time (a case's as_of; a call's fill or as_of):
    sessions count after its Karachi date, up to the run's as_of, with the latest calendar readable then (holidays).
    observations: stored price observations; the latest readable at the run (the time gate) wins.
    A missing price gives null, never 0: the caller's Report goes partial with a coverage.gaps entry."""
    out = {"world_pct": None, "local_pct": None}
    ids = []
    for a in anchor:
        now = latest_observation(observations, a["name"], a["side"], run)
        ids += [x for x in (a.get("observation_id"), now and now["observation_id"]) if x]
        if now is not None and a.get("value") is not None:
            out["local_pct" if a["role"] == "reference" else "world_pct"] = _q4(_pct(a["value"], now["value"]))
    used = sessions_between(since, run["as_of"], holidays)
    return {"world_pct": out["world_pct"], "local_pct": out["local_pct"], "sessions_used": used,
            "window_used_pct": _q4(Decimal(used) / window_sessions * 100) if window_sessions else None,
            "observation_ids": ids}


OPEN_CASES_TABLE_ROWS = 8   # research 11 §5: at most 8 rows, then "and N more"


def _q2_signed(d):
    q = d.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    return ("+" if q >= 0 else "") + str(q)


def open_cases_table(cases, events, observations, run, holidays=(), signals="shown"):
    """The stage-2 open-cases table (research 11 §5). The context builder adds it after the blind view, after the open
    calls and the account and outside the memory section; it is never in a Digest (Digests feed stage 1, and cases are
    locked until the blind view). Rows: the cases open at the run's cutoff (fold_case), ordered by deadline_at, then
    as_of, then case_id; at most 8, then "and N more". Columns: the case (label, the Karachi date it opened, its
    opener), its status only when signals are shown, sessions used of the window, and world gold's and the TT-bar
    sell's move since open with 2 decimals (rounded once, from unrounded prices). No expected, remaining or gap
    column. read_ids: every cas_, cev_ and obs_ id behind the rows, for the decision snapshot."""
    rows = []
    for cs in cases:
        if not readable(gate_view("case", cs), run):
            continue
        st = fold_case(cs, events, run)
        if not st["open"]:
            continue
        moves, ids = {}, [cs["case_id"]] + st["event_ids"]
        for a in cs["anchor"]:
            now = latest_observation(observations, a["name"], a["side"], run)
            ids += [x for x in (a.get("observation_id"), now and now["observation_id"]) if x]
            moves[a["role"]] = _q2_signed(_pct(a["value"], now["value"])) + "%" if now else "n/a"
        used = sessions_between(cs["as_of"], run["as_of"], holidays)
        opened = _kdate(cs["as_of"])
        cells = [f"{cs['label']} · opened {opened.day} {opened.strftime('%b')} · {cs['opened_by']['producer']}"]
        cells += [st["status"]] if signals == "shown" else []
        cells += [f"{used} of {cs['window_sessions']} sessions", f"world {moves.get('world', 'n/a')}",
                  f"TT {moves.get('reference', 'n/a')}"]
        rows.append(((utc(st["deadline_at"]), utc(cs["as_of"]), cs["case_id"]), " · ".join(cells), ids))
    rows.sort(key=lambda x: x[0])
    shown = rows[:OPEN_CASES_TABLE_ROWS]
    return {"rows": [text for _, text, _ in shown], "more": len(rows) - len(shown),
            "read_ids": [i for _, _, ids in shown for i in ids]}


def _round_trip_cost(size_tola, n_bars, tt_sell, tt_buy):
    size, sell = _dec(size_tola), _dec(tt_sell)
    return (n_bars * PACKING_PER_BAR + size * (sell - _dec(tt_buy))) / (size * sell) * 100


def round_trip_cost_pct(size_tola, n_bars, tt_sell, tt_buy):
    """B9 cost_calculator's round trip in % of the outlay: (n_bars × 2,000 + size × (sell − buy)) ÷ (size × sell) × 100,
    at today's TT-bar sell and buy. 1 tola and 1 bar for a case; the call's own size and bars for a prediction."""
    return _q4(_round_trip_cost(size_tola, n_bars, tt_sell, tt_buy))


def prediction_expected_move(prediction, tt_sell, tt_buy):
    """A call's expected move from its anchor, unrounded: expected_net_return_pct plus its round-trip cost % at the
    anchor (L_0), with its own size and bars."""
    size = prediction["size"]
    return _dec(prediction["expected_net_return_pct"]) + _round_trip_cost(size["tola"], len(size["bars"]), tt_sell, tt_buy)


def remaining_move(w0, w_t, l0, l_t, sessions_used, window_sessions, expected, cost):
    """The 9 metrics of remaining_move_after_costs (research 11 §4), in REMAINING_MOVE_METRICS order, as 4-decimal
    strings (sessions_used a whole number). w: world $/oz, l: TT-bar sell, at the anchor (0) and now (t).
    expected: the expected move from the anchor in % (a case's folded expected_move_pct, or prediction_expected_move);
    cost: the round trip in % at today's prices (_round_trip_cost). A missing price gives None for every metric that
    needs it, and share_done is None when the expected move is 0. The pass-through gap, P(net gain) and event-study
    numbers are not metrics of this tool."""
    world = _pct(w0, w_t) if w0 is not None and w_t is not None else None
    r = _pct(l0, l_t) if l0 is not None and l_t is not None else None
    e = _dec(expected) if expected is not None else None
    c = _dec(cost) if cost is not None else None
    rem = ((1 + e / 100) / (1 + r / 100) - 1) * 100 if r is not None and e is not None else None
    vals = [world, r, None, Decimal(sessions_used) / window_sessions * 100 if window_sessions else None, e,
            r / e * 100 if r is not None and e else None, rem, c, rem - c if rem is not None and c is not None else None]
    out = {n: (_q4(v) if v is not None else None) for n, v in zip(REMAINING_MOVE_METRICS, vals)}
    out["move.since.sessions_used"] = str(sessions_used)
    return out


def association_gap(rate, live_usd_oz, quoted_usd_oz=None, offset=ASSOCIATION_OFFSET):
    """DESIGN §2.1's Δ, for your dashboard only (no model sees it until the lag signal passes DESIGN §6.3):
    association_gap_rs = 100 × (live world $/oz − the $/oz behind the association rate in force). That $/oz is the
    figure quoted with the rate, or (rate − offset) / 100 (research 08's rule)."""
    behind = _dec(quoted_usd_oz) if quoted_usd_oz is not None else (_dec(rate) - _dec(offset)) / 100
    return _q4(100 * (_dec(live_usd_oz) - behind))


CASE_LABEL_DASHES = "-\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe63\uff0d"   # hyphen-minus and the Unicode hyphens and dashes


def case_label_pattern(prefixes):
    return re.compile(r"\b(" + "|".join(re.escape(p) for p in prefixes) + r")[" + CASE_LABEL_DASHES + r"][0-9]+\b")


def case_text_leak(text, prefixes):
    """Does model-written Report text name a case: a label (prefix-number, e.g. GEO-17) or a cas_/cev_ id? Case
    content goes only in case_opens and case_updates. A hit is invalid output: warning CASE_TEXT_LEAK, then a retry;
    LLM_OUTPUT_INVALID when retries run out."""
    return bool(text) and bool(case_label_pattern(prefixes).search(text) or CASE_ID_PATTERN.search(text))


def report_model_text(report):
    """The model-written text of an agent Report the leak rule covers: the summary; finding titles, statements, impact
    rationales and confidence bases; the view's rationale, change indicators and confidence basis; and watch text.
    (Research 11 §6 names the summary, finding titles and statements and watch text; the rest is model-written text a
    stage-1 reader also sees, so it is covered too.)"""
    watch = (report.get("continuity") or {}).get("watch", [])
    v = report.get("view") or {}
    found = [x for f in report["findings"]
             for x in (f["title"], f["statement"], (f.get("impact") or {}).get("rationale"), (f.get("confidence") or {}).get("basis"))]
    viewed = [v.get("rationale"), (v.get("confidence") or {}).get("basis")] + list(v.get("change_indicators") or [])
    return [x for x in [report["summary"]] + found + viewed + [w["text"] for w in watch] if x]


# ------------------------------------------------------------------ the case prior and size scoring (research 11 §7, §8)

def case_prior(category, window_sessions, run, studies, event_types):
    """case.prior: from the latest event_study Report readable at the case's cutoff (live, stored_at ≤ as_of), the
    finding for the event type whose categories cover the case's category (the most specific one), with
    move_at_window_pct its by_session row k = window_sessions. None (warning NO_PRIOR) when there is no such study,
    its n_ind is below 10, or that row is empty. studies: stored event_study Reports. event_types:
    vocabularies.event_types items."""
    types = sorted(((max(len(c) for c in t["categories"] if covers(c, category)), t["value"]) for t in event_types
                    if t.get("status") == "active" and any(covers(c, category) for c in t["categories"])), reverse=True)
    if not types:
        return None
    etype = types[0][1]
    readable_studies = [s for s in studies if s["producer"]["name"] == "event_study"
                        and readable(gate_view("report", s), run)]
    if not readable_studies:
        return None
    study = max(readable_studies, key=lambda s: (utc(s.get("stored_at") or s["created_at"]), s["report_id"]))
    prof = next((f["extensions"]["study/event_profile@1"] for f in study["findings"]
                 if (f["extensions"].get("study/event_profile@1") or {}).get("event_type") == etype), None)
    if prof is None or prof["n_ind"] < MIN_PRIOR_N_IND:
        return None
    row = next((b for b in prof["by_session"] if b["k"] == window_sessions), None)
    if row is None or row["median_move_pct"] is None:
        return None
    return {"report_id": study["report_id"], "content_hash": content_hash(study), "event_type": etype,
            "event_rule_hash": prof["event_rule_hash"], "series": prof["series"], "proxy": prof["proxy"],
            "n_ind": prof["n_ind"], "move_at_window_pct": row["median_move_pct"]}


def at_deadline(deadline_at):
    """The reading side of the gate at a case's deadline: live records stored by deadline_at. Size scoring reads only
    this, so an outcome is the same whenever the checks engine computes it (a late feed or a backfill can't change it)."""
    return {"root_run_id": None, "mode": "live", "as_of": deadline_at}


def end_value(observations, series, deadline_at, run, holidays=()):
    """res.case.v1's end value: the last value of the case's series observed at or before deadline_at and stored by
    deadline_at (at_deadline), whatever the run's later cutoff; None before the deadline, or if there is none in the
    3 sessions up to the deadline session (then the case is unresolved)."""
    if utc(run["as_of"]) < utc(deadline_at):
        return None
    last = latest_observation(observations, series["name"], series["side"], at_deadline(deadline_at), at_or_before=deadline_at)
    if last is None:
        return None
    if sessions_between(utc(last["observed_at"] or last["stored_at"]), deadline_session(deadline_at), holidays) >= END_VALUE_SESSIONS:
        return None
    return last


def case_size_error(case, events, observations, run, holidays=()):
    """res.case.v1 (phase 3, size only): one live case's size outcome as the checks engine stores it, or None before
    resolves_at (= deadline_at): no size outcome exists yet. e = R_deadline − E_open, with E_open the at-open
    expected_move_pct: revisions are shown but never counted, and an early 'resolved' doesn't stop the clock.
    A void case is counted, not scored; with no end value in the 3 sessions up to the deadline it is unresolved.
    Both read the store as it stood at the deadline (at_deadline): the fold and the end value never depend on when
    the outcome is computed. b (the baseline for the skill score) is the prior's move at the window, or 0 without a
    prior."""
    if case["run"]["mode"] != "live" or utc(run["as_of"]) < utc(case["deadline_at"]):
        return None
    out = {"component": "size", "rule": "res.case.v1", "target_id": case["case_id"],
           "opener": case["opened_by"]["producer"], "target_as_of": case["as_of"], "resolves_at": case["deadline_at"],
           "result": None, "end_value": None, "realised_pct": None, "expected_pct": case["expected_move_pct"],
           "error_pct": None, "baseline_pct": (case["prior"] or {}).get("move_at_window_pct") or "0.0000"}
    if fold_case(case, events, at_deadline(case["deadline_at"]))["closed_reason"] == "void":
        return out | {"result": "void"}
    end = end_value(observations, case["series"], case["deadline_at"], run, holidays)
    if end is None:
        return out | {"result": "unresolved"}
    ref = next(a for a in case["anchor"] if a["role"] == "reference")
    r = _pct(ref["value"], end["value"])
    return out | {"result": "scored", "end_value": end["value"], "realised_pct": _q4(r),
                  "error_pct": _q4(r - _dec(case["expected_move_pct"]))}


def case_scores(outcomes, run):
    """The scoreboard's line for record: cases, per opener, computed on demand from the size outcomes readable at the
    run's cutoff (record() semantics: a score at T never changes when later outcomes are added). n: scored cases;
    n_ind: their 12-session blocks of the open as_of; n_void: void cases (counted, not scored);
    case_size_bias = mean e; case_size_skill = 1 − Σ|e| ÷ Σ|R − b|. outcomes: stored outcome records, i.e.
    case_size_error() results plus outcome_id, run and stored_at."""
    seen = [o for o in outcomes if o.get("component") == "size" and readable(gate_view("outcome", o), run)]
    out = {}
    for opener in sorted({o["opener"] for o in seen}):
        mine = [o for o in seen if o["opener"] == opener]
        scored = [o for o in mine if o["result"] == "scored"]
        errs = [_dec(o["error_pct"]) for o in scored]
        base = sum((abs(_dec(o["realised_pct"]) - _dec(o["baseline_pct"])) for o in scored), Decimal(0))
        out[opener] = {"n": len(scored), "n_ind": count_independent([o["target_as_of"] for o in scored]),
                       "n_void": sum(1 for o in mine if o["result"] == "void"),
                       "case_size_bias": _q4(sum(errs, Decimal(0)) / len(errs)) if errs else None,
                       "case_size_skill": _q4(1 - sum((abs(e) for e in errs), Decimal(0)) / base) if errs and base else None,
                       "record_ids": sorted(o["outcome_id"] for o in mine)}
    return out
