#!/usr/bin/env python3
"""Contract checks: every example must match its schema and the rules the schema can't express.

    python tests/contract/check_contracts.py [examples_dir] [registry_dir]

Needs the `jsonschema` package (MIT). It is pending your approval as a project
dependency; until then this script is a design check, not part of the system.
Exit code 0 = all checks pass.

Idea 8 (docs/SCHEMA.md §16, research 10 §10) adds: the time gate, the blind lock,
decision snapshots, records@1, lessons, the continuity block, memory_analyst's
rules and the digest builder version. Rules that are runtime behaviour are
tested on synthetic data against the reference functions in reference.py.

Idea 7 (docs/SCHEMA.md §17, research 11 §10) adds open cases: case@1 and
case_event@1, Report and llm-output 1.2 (case_actions, case_opens,
case_updates), the event study, remaining_move_after_costs, the case blind
lock, the text-leak rule and size scoring.
"""

import ast
import copy
import json
import sys
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

try:
    from jsonschema import Draft7Validator
    from jsonschema.exceptions import best_match
except ImportError:  # pragma: no cover
    sys.exit("jsonschema is not installed")

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reference import (BUILD_DIGEST_VERSION, CASE_OPEN_STATUSES, CASE_REFUSALS, CASE_SERIES,  # noqa: E402
                       CASE_SIGNAL_METRICS, CASE_STATUSES, CONTRACTS, KARACHI, MAX_OPEN_CASES, REMAINING_MOVE_METRICS,
                       WORLD_SERIES, Registries, _round_trip_cost, association_gap, blind_locked, build_digest,
                       case_deadline, case_owner, case_prior, case_record_status, case_refusals, case_scores,
                       case_size_error, case_text_leak, chain_hash, content_hash, count_independent, deep_pass_due,
                       expected_move, fold_case, gate_view, gateway, lenient, lessons_in_force, load, move_pct,
                       move_since, open_cases_table, prediction_anchor, prediction_expected_move, readable, record,
                       remaining_move, render_llm_schema, report_model_text, restate_from_today, reweight, round_trip_cost_pct,
                       scenarios_from_model, session_index, sessions_between, shrink, stage_problems, step1_problems,
                       to_open_terms, utc, watch_test_tripped)

C = CONTRACTS
SCHEMAS = {
    ("report", "1.0"): C / "report/1.0/report.schema.json",
    ("report", "1.1"): C / "report/1.1/report.schema.json",
    ("report", "1.2"): C / "report/1.2/report.schema.json",
    ("request", "1.0"): C / "request/1.0/request.schema.json",
    ("tool_input", "1.0"): C / "request/1.0/tool-input.schema.json",
    ("receipt", "1.0"): C / "receipt/1.0/receipt.schema.json",
    ("digest", "1.0"): C / "digest/1.0/digest.schema.json",
    ("digest", "1.1"): C / "digest/1.1/digest.schema.json",
    ("llm_output", "1.0"): C / "report/1.0/llm-output.schema.json",
    ("llm_output", "1.1"): C / "report/1.1/llm-output.schema.json",
    ("llm_output", "1.2"): C / "report/1.2/llm-output.schema.json",
    ("records", "1.0"): C / "records/1.0/records.schema.json",
    ("snapshot", "1.0"): C / "snapshot/1.0/snapshot.schema.json",
    ("prediction", "1.0"): C / "prediction/1.0/prediction.schema.json",
    ("lesson", "1.0"): C / "lesson/1.0/lesson.schema.json",
    ("invalidation", "1.0"): C / "invalidation/1.0/invalidation.schema.json",
    ("case", "1.0"): C / "case/1.0/case.schema.json",
    ("case_event", "1.0"): C / "case_event/1.0/case_event.schema.json",
}
LATEST = {}
for _k, _v in sorted(SCHEMAS):
    LATEST[_k] = _v
LEVELS = {"low": 0, "moderate": 1, "high": 2}
TOOL_DOCUMENT_KINDS_WITHOUT_COPY = {"data_feed", "memory_record", "tool_output"}
ID_FIELD = {"report": "report_id", "prediction": "prediction_id", "snapshot": "snapshot_id", "lesson": "lesson_id",
            "invalidation": "invalidation_id", "outcome": "outcome_id", "receipt": "receipt_id", "case": "case_id",
            "case_event": "event_id"}
MAX_LIVE_WATCH = 5
WATCH_DAYS = 14
DEEP_AGE_HOURS = 7 * 24
ANECDOTE_BELOW = 10

failures, notes = [], []


def fail(where, msg):
    failures.append(f"{where}: {msg}")


def validator(schema):
    Draft7Validator.check_schema(schema)
    return Draft7Validator(schema)


def schema_errors(v, doc):
    return sorted(v.iter_errors(doc), key=lambda e: list(e.path))


def deepest(e):
    """For a oneOf/anyOf error (e.g. a nullable block), the most specific error inside it."""
    return best_match([e]) or e


# ------------------------------------------------------------------ registries
EX_DIR = Path(sys.argv[1]) if len(sys.argv) > 1 else C / "examples"
REG_DIR = Path(sys.argv[2]) if len(sys.argv) > 2 else C / "registry"
reg = Registries(REG_DIR)
reg_validator = validator(load(C / "registry/registry.schema.json"))
for path in sorted(REG_DIR.glob("*.json")):
    if path.name == "registry.schema.json":
        continue
    for e in schema_errors(reg_validator, load(path))[:5]:
        fail(f"registry/{path.name}", f"{'/'.join(map(str, e.path))}: {e.message[:160]}")

cats = {c["code"]: c for c in reg.categories}
for code in cats:
    if "." in code and code.rsplit(".", 1)[0] not in cats:
        fail("registry/categories", f"{code} has no parent")
VOCAB_LISTS = ("finding_types", "impact_channels", "evidence_kinds", "forecaster_kinds", "sides", "units", "scenario_tags", "assets",
               "opinion_stage", "view_status", "pass", "change_size", "case_status", "case_prefixes", "event_types")
vocab = {k: {v["value"]: v for v in reg.vocab.get(k, [])} for k in VOCAB_LISTS}
metrics_reg = {m["name"]: m for m in reg.metrics}
for name, m in metrics_reg.items():
    if m["unit"] not in vocab["units"]:
        fail("registry/metrics", f"{name}: unit {m['unit']} not in units")
    for s in m["sides"]:
        if s not in vocab["sides"]:
            fail("registry/metrics", f"{name}: side {s} not in sides")
rules_reg = {r["code"]: r for r in reg.rules}
problems_reg = {p["code"] for p in reg.problems["items"]}
passthrough = set(reg.problems["passthrough_sources"])
sources_reg = {s["source_id"]: s for s in reg.sources}
forecasters_reg = {f["forecaster_id"]: f for f in reg.forecasters}
extensions_reg = {x["key"]: x for x in reg.extensions}
ext_validators = {k: validator(x["schema"]) for k, x in extensions_reg.items()}
producers_reg = {p["name"]: p for p in reg.producers["producers"]}
kids = {p["name"]: set(p["children"]) for p in reg.producers["producers"]}


def under(child, parent, seen=()):
    """True if child is commissioned by parent, directly or further down."""
    return child in kids.get(parent, ()) or any(under(child, k, seen + (parent,)) for k in kids.get(parent, ()) if k not in seen)


def owner_conflicts(names):
    """One owner per category, among the named producers."""
    owned = [(c, p["name"]) for p in reg.producers["producers"] if p["name"] in names for c in p["categories"]]
    out = []
    for i, (c1, n1) in enumerate(owned):
        for c2, n2 in owned[i + 1:]:
            if n1 == n2 or under(n1, n2) or under(n2, n1):
                continue  # a composite shares its categories with the sub-producers it commissions
            if c1 == c2 or c1.startswith(c2 + ".") or c2.startswith(c1 + "."):
                out.append(f"category {c1} / {c2} owned by both {n1} and {n2} (one owner per category)")
    return out


active_producers = {p["name"] for p in reg.producers["producers"] if p["status"] == "active"}
for msg in owner_conflicts(active_producers):
    fail("registry/producers", msg)
# research 10 test 14: the one-owner check must still pass once memory_analyst (memory.review) goes live
for msg in owner_conflicts(active_producers | {"memory_analyst"}):
    fail("registry/producers", f"once memory_analyst is active: {msg}")
for p in reg.producers["producers"]:
    for c in p["categories"]:
        if c not in cats:
            fail("registry/producers", f"{p['name']}: category {c} not in the category registry")
    for child in p["children"]:
        if child not in producers_reg:
            fail("registry/producers", f"{p['name']}: child {child} has no card")
    if p["status"] == "active":
        for mn in p["metrics"]:
            if mn not in metrics_reg:
                fail("registry/producers", f"{p['name']}: metric {mn} not in the metric registry")
for a in reg.vocab["assets"]:
    ref = a["view_reference"]
    if ref["series"] not in metrics_reg or (ref["side"] and ref["side"] not in metrics_reg[ref["series"]]["sides"]):
        fail("registry/vocabularies", f"asset {a['value']}: view reference not in metric registry")
    if a["view_resolution_rule"] not in rules_reg:
        fail("registry/vocabularies", f"asset {a['value']}: unknown resolution rule")
# open cases (Idea 7): the reference functions and the registries must agree
if tuple(v for v, x in vocab["case_status"].items() if x["status"] == "active") != CASE_STATUSES:
    fail("registry/vocabularies", f"case_status must be {CASE_STATUSES}: the fold reads only the statuses it knows")
prefix_of = {}
for v, x in vocab["case_prefixes"].items():
    if "." in x["category"] or x["category"] not in cats or x["category"] in ("other", "memory"):
        fail("registry/vocabularies", f"case prefix {v}: {x['category']} is not a top-level category that can have cases")
    if x["category"] in prefix_of:
        fail("registry/vocabularies", f"case prefix {v}: {x['category']} already has prefix {prefix_of[x['category']]}")
    prefix_of[x["category"]] = v
case_prefixes = list(vocab["case_prefixes"])
for v, x in vocab["event_types"].items():
    for c in x["categories"]:
        if c not in cats:
            fail("registry/vocabularies", f"event type {v}: category {c} not in the category registry")
specialist_metrics = {n for n, m in metrics_reg.items() if m.get("signal_class") == "specialist"}
if set(CASE_SIGNAL_METRICS) != specialist_metrics:
    fail("registry/metrics", f"CASE_SIGNAL_METRICS {sorted(CASE_SIGNAL_METRICS)} must equal the specialist-class metrics {sorted(specialist_metrics)}")
for n in REMAINING_MOVE_METRICS:
    if metrics_reg.get(n, {}).get("signal_class") not in ("fact", "specialist"):
        fail("registry/metrics", f"{n}: a remaining-move metric needs a signal_class")
rm_card = producers_reg.get("remaining_move_after_costs")
if rm_card is None or tuple(rm_card["metrics"]) != REMAINING_MOVE_METRICS or rm_card["owner"] != "agent" or rm_card["categories"] \
        or set(rm_card["params"]) != {"case_id", "prediction_id"}:
    fail("registry/producers", "remaining_move_after_costs: a tool owned by the orchestrator (owner agent), no categories, "
                               "params case_id and prediction_id, and the 9 move metrics in order")
elif rm_card["phase"] != 3:
    fail("registry/producers", "remaining_move_after_costs lands in phase 3")
elif "remaining_move_after_costs" not in producers_reg["predictor"]["children"]:
    fail("registry/producers", "remaining_move_after_costs must be one of the predictor's children")
# research 11 §4: remaining_move_after_costs is the only remaining-move tool, and move_since() is code with no card
card_names = [p["name"] for p in reg.producers["producers"]]
for dup in sorted({x for x in card_names if card_names.count(x) > 1}):
    fail("registry/producers", f"{dup} has more than one card (one card per producer)")
for p in reg.producers["producers"]:
    if p["name"] != "remaining_move_after_costs" and set(p["metrics"]) & set(REMAINING_MOVE_METRICS):
        fail("registry/producers", f"{p['name']} lists move metrics: remaining_move_after_costs is the only remaining-move tool")
    if p["name"] == "move_since":
        fail("registry/producers", "move_since is a code function no agent's toolbox holds: it has no card")
    if p["name"] != "predictor" and "remaining_move_after_costs" in p["children"]:
        fail("registry/producers", f"{p['name']} commissions remaining_move_after_costs, which only the orchestrator calls")
for n_ in REMAINING_MOVE_METRICS:
    if metrics_reg.get(n_, {}).get("source_tools") != ["remaining_move_after_costs"]:
        fail("registry/metrics", f"{n_}: its only source tool is remaining_move_after_costs")
es_card = producers_reg.get("event_study")
if es_card is None or (es_card["kind"], es_card["owner"], es_card["categories"], es_card["phase"]) != ("tool", "human", [], 2):
    fail("registry/producers", "event_study is a platform tool: kind tool, owner human, categories [], phase 2")
for code_ in ("CASE_NOT_OWNED", "CASE_CLOSED", "CASE_LIMIT", "CASE_NOT_RESTATED", "NO_PRIOR", "NO_CALENDAR", "CASE_TEXT_LEAK"):
    level_ = next((x["level"] for x in reg.problems["items"] if x["code"] == code_), None)
    if level_ != "warning":
        fail("registry/problems", f"{code_} must be registered as a warning (every case problem is a warning), not {level_}")
if (rules_reg.get("res.case.v1") or {}).get("kind") != "case":
    fail("registry/resolution_rules", "res.case.v1 must be a rule of kind case")


def check_code(where, kind, value, table):
    item = table.get(value)
    if item is None:
        fail(where, f"{kind} {value!r} not in registry")
    elif item.get("status") == "retired":
        fail(where, f"{kind} {value!r} is retired")
    elif item.get("status") in ("planned", "example"):
        notes.append(f"{where}: uses {item['status']} {kind} {value}")


# ------------------------------------------------------------------ schemas
schemas = {k: load(p) for k, p in SCHEMAS.items()}
strict = {k: validator(s) for k, s in schemas.items()}
reader = {k: validator(lenient(s)) for k, s in schemas.items()}


def kind_of(path, doc):
    """(contract, version). A model output carries no version: it is the one its paired Report was built with."""
    if path.name.endswith(".llm-output.json"):
        paired = path.with_name(path.name[: -len(".llm-output.json")] + ".report.json")
        version = load(paired).get("schema_version") if paired.exists() else LATEST["llm_output"]
        return "llm_output", version
    if path.name.endswith(".tool-input.json"):
        return "tool_input", "1.0"
    return doc.get("contract"), doc.get("schema_version")


docs, vers = {}, {}
for path in sorted(EX_DIR.glob("*.json")):
    doc = load(path)
    k, v = kind_of(path, doc)
    if (k, v) not in strict:
        fail(path.name, f"unknown contract {k!r} version {v!r}")
        continue
    errs = schema_errors(strict[(k, v)], doc)
    for e in errs[:5]:
        e = deepest(e)
        fail(path.name, f"schema: {'/'.join(map(str, e.absolute_path))}: {e.message[:200]}")
    if errs:
        continue  # the rules below assume a schema-valid record; its schema errors are already reported
    docs[path.name] = (k, doc)
    vers[path.name] = v

reports = {d["report_id"]: d for k, d in docs.values() if k == "report"}
report_files = {d["report_id"]: n for n, (k, d) in docs.items() if k == "report"}
of_kind = lambda kind: {n: d for n, (k, d) in docs.items() if k == kind}  # noqa: E731
predictions = {d["prediction_id"]: d for d in of_kind("prediction").values()}
snapshots = {d["snapshot_id"]: d for d in of_kind("snapshot").values()}
lessons = {d["lesson_id"]: d for d in of_kind("lesson").values()}
invalidations = {d["invalidation_id"]: d for d in of_kind("invalidation").values()}
receipts = {d["receipt_id"]: d for d in of_kind("receipt").values()}
cases = {d["case_id"]: d for d in of_kind("case").values()}
case_events = {d["event_id"]: d for d in of_kind("case_event").values()}

# every stored record among the examples, by id: (record_type, body). records@1 bodies count too.
store = {}


def remember(rid, rtype, body, where):
    if rid in store and store[rid][1] != body:
        fail(where, f"{rid} differs from the same record elsewhere (stored records never change)")
    store.setdefault(rid, (rtype, body))


# from each file, not from the id-keyed tables above (they keep one copy per id, so two versions would go unseen).
# Receipts are not stored records with a stored_at: they stay out.
for n, (k, d) in docs.items():
    if k in ID_FIELD and k != "receipt" and ID_FIELD[k] in d:
        remember(d[ID_FIELD[k]], k, d, n)
for n, d in of_kind("records").items():
    for it in d["items"]:
        if it["body"] is not None:
            remember(it["record_id"], it["record_type"], it["body"], n)


def run_view(r):
    """The reading side of the gate for a Report or a decision record."""
    run = r["run"]
    return {"root_run_id": run["root_run_id"], "mode": run["mode"], "as_of": r["as_of"]}


def same_root_read(e, r):
    """Evidence citing a record of r's own cycle with as_of at or before r's cutoff: the gate's same-root rule lets
    the cycle read it although it was stored after the cutoff (a case event written earlier in the same cycle)."""
    rec = store.get(e["document_ref"]) if e["kind"] == "memory_record" else None
    if rec is None:
        return False
    gv = gate_view(*rec)
    return gv["root_run_id"] == r["run"]["root_run_id"] and utc(gv["as_of"]) <= utc(r["as_of"])


def events_of(case_id, exclude_report=None):
    """The stored case events of a case, optionally leaving out those written through one Report."""
    return [e for e in case_events.values() if e["case_id"] == case_id
            and (exclude_report is None or e["by"]["report_id"] != exclude_report)]


def owned_open_cases(name, run, exclude_report=None):
    """The open cases a producer owns, as folded for a run: {case_id: state}. Ownership follows the category
    (case_owner), not the opener's name (research 11 §1); scores stay per opener (§7)."""
    out = {}
    for cid, cs in cases.items():
        if case_owner(cs["category"], reg.producers["producers"], active_producers) != name \
                or not readable(gate_view("case", cs), run):
            continue
        if exclude_report and cs["opened_by"]["report_id"] == exclude_report:
            continue
        st = fold_case(cs, events_of(cid, exclude_report), run)
        if st["open"]:
            out[cid] = st
    return out


def descendants(r, seen=None):
    """Reports listed under r's children, recursively (those present among the examples)."""
    seen = seen or set()
    out = []
    for c in r["children"]:
        child = reports.get(c["report_id"])
        if child and child["report_id"] not in seen:
            seen.add(child["report_id"])
            out.append(child)
            out.extend(descendants(child, seen))
    return out


def own_chain(r):
    """r's own earlier Reports among the examples, newest first: builds_on, the Report it built on, and so on,
    back to and including the last deep pass (a Report before 1.1, with no continuity block, counts as one).
    Returns (reports, reached_deep)."""
    out, cur = [], r
    while True:
        b = (cur.get("continuity") or {}).get("builds_on")
        p = reports.get(b["report_id"]) if b else None
        if p is None or p in out:
            return out, False
        out.append(p)
        pc = p.get("continuity")
        if pc is None or pc["pass"] == "deep":
            return out, True
        cur = p


# store-wide identity: a finding/view lives in one report; evidence and metrics are the same record everywhere
seen_findings, seen_views, seen_records = {}, {}, {}
for rid, r in reports.items():
    for f in r["findings"]:
        if f["finding_id"] in seen_findings:
            fail(report_files[rid], f"finding id {f['finding_id']} also in {report_files[seen_findings[f['finding_id']]]}")
        seen_findings[f["finding_id"]] = rid
    if r["view"]:
        if r["view"]["view_id"] in seen_views:
            fail(report_files[rid], "view id reused")
        seen_views[r["view"]["view_id"]] = rid
    for rec in r["evidence"] + r["metrics"]:
        key = rec["metric_id"] if "metric_id" in rec else rec["evidence_id"]
        if key in seen_records and seen_records[key] != rec:
            fail(report_files[rid], f"{key} differs from the same id in another report")
        seen_records.setdefault(key, rec)
bodies = {}
for rid, r in reports.items():
    for idv in [rid, r["run"]["run_id"]] + [f["finding_id"] for f in r["findings"]] + [e["evidence_id"] for e in r["evidence"]]:
        body = idv.split("_", 1)[1]
        if bodies.setdefault(body, idv) != idv and bodies[body].split("_")[0] != idv.split("_")[0]:
            fail(report_files[rid], f"{idv} shares its id body with {bodies[body]} (ids must be minted, never derived)")

# ------------------------------------------------------------------ per-report rules
for name, (k, r) in docs.items():
    if k != "report":
        continue
    W = name
    P = r["producer"]
    kind = P["kind"]
    as_of = utc(r["as_of"])
    fset = {f["finding_id"] for f in r["findings"]}
    eset = {e["evidence_id"]: e for e in r["evidence"]}
    mset = {m["metric_id"]: m for m in r["metrics"]}
    for label, ids in (("finding", [f["finding_id"] for f in r["findings"]]), ("evidence", [e["evidence_id"] for e in r["evidence"]]),
                       ("metric", [m["metric_id"] for m in r["metrics"]])):
        if len(ids) != len(set(ids)):
            fail(W, f"duplicate {label} ids")

    # identity, asset, request, run
    check_code(W, "producer", P["name"], producers_reg)
    check_code(W, "asset", r["asset"], vocab["assets"])
    if r["request"]["asset"] != r["asset"]:
        fail(W, "report.asset differs from request.asset")
    if r["request"]["as_of"] and r["request"]["as_of"] != r["as_of"]:
        fail(W, "report.as_of must equal request.as_of when the request sets a cutoff")
    if as_of > utc(r["created_at"]):
        fail(W, "as_of is after created_at")
    if utc(r["run"]["started_at"]) > utc(r["run"]["finished_at"]):
        fail(W, "run started after it finished")
    if (kind == "tool") != (P["model"] is None):
        fail(W, "tools have no model; model-driven producers record their exact model id")
    card = producers_reg.get(P["name"])
    cap = r["request"]["max_findings"] if r["request"]["max_findings"] is not None else (card or {}).get("default_max_findings")
    if cap is not None and len(r["findings"]) > cap:
        fail(W, f"{len(r['findings'])} findings, more than the cap of {cap}")
    for p in r["warnings"] + r["errors"]:
        if p["code"] not in problems_reg and p["source"] not in passthrough:
            fail(W, f"problem code {p['code']} not registered (and not passed through from a raw tool)")
    for src in r["coverage"]["sources_ok"] + [s["source"] for s in r["coverage"]["sources_failed"]]:
        if src.startswith("src_"):
            check_code(W, "source", src, sources_reg)

    # evidence
    for e in r["evidence"]:
        ew = f"{W} {e['evidence_id'][-6:]}"
        if utc(e["available_at"]) > as_of and not same_root_read(e, r):
            fail(ew, "evidence available after as_of")
        if e["published_at"] and utc(e["published_at"]) > utc(e["available_at"]):
            fail(ew, "published after it was available")
        if e["kind"] not in vocab["evidence_kinds"]:
            fail(ew, f"unknown evidence kind {e['kind']}")
        if e["source_id"]:
            check_code(ew, "source", e["source_id"], sources_reg)
        if e["captured_by"] == "tool":
            if e["fetched_at"] and e["fetched_at"] != e["available_at"]:
                fail(ew, "tool evidence: available_at must be when it was stored (= fetched_at)")
            if e["credibility"] is not None:
                fail(ew, "tool-captured evidence carries no credibility judgement")
            if e["kind"] not in TOOL_DOCUMENT_KINDS_WITHOUT_COPY and not e["document_ref"]:
                fail(ew, "tool-captured documents need a stored copy (document_ref) so replays see the same text")
        else:
            if e["credibility"] not in (None, "6"):
                fail(ew, "agent-found evidence is rated 'cannot judge' until verified")
            if r["run"]["mode"] != "live":
                fail(ew, "agent-found evidence in a non-live run (no live web in replays)")
        # every read passes the gate: a cited record of our own must be readable at this report's cutoff
        if e["kind"] == "memory_record" and e["document_ref"] in store:
            rtype, body = store[e["document_ref"]]
            if not readable(gate_view(rtype, body), run_view(r)):
                fail(ew, f"cites {e['document_ref']}, which fails the time gate at this cutoff (NOT_AVAILABLE_AT_CUTOFF)")
            if e["content_hash"] and e["content_hash"] != content_hash(body):
                fail(ew, f"content_hash doesn't match the stored {rtype} {e['document_ref']}")
            if rtype == "lesson" and e["document_ref"] not in lessons_in_force(lessons.values(), invalidations.values(), run_view(r)):
                fail(ew, f"cites lesson {e['document_ref']}, which is not in force at this cutoff")

    # metrics
    for m in r["metrics"]:
        mw = f"{W} {m['name']}:{m['side']}"
        if m["evidence_id"] not in eset:
            fail(mw, "metric points to missing evidence")
        if utc(m["available_at"]) > as_of and not (m["evidence_id"] in eset and same_root_read(eset[m["evidence_id"]], r)):
            fail(mw, "metric available after as_of")
        if m["observed_at"] and utc(m["observed_at"]) > utc(m["available_at"]):
            fail(mw, "observed after it was available")
        if m["change"] and utc(m["change"]["since"]) > as_of:
            fail(mw, "change measured from after as_of")
        reg_m = metrics_reg.get(m["name"])
        if m["name"] in REMAINING_MOVE_METRICS and P["name"] != "remaining_move_after_costs":
            fail(mw, "a move metric comes only from remaining_move_after_costs (move_since() is code: no model states a "
                     "realised move, and last_run's move numbers are pack facts, never Report metrics)")
        check_code(mw, "metric", m["name"], metrics_reg)
        if reg_m:
            if m["unit"] != reg_m["unit"]:
                fail(mw, f"unit {m['unit']} != registry {reg_m['unit']}")
            if m["side"] not in reg_m["sides"]:
                fail(mw, f"side {m['side']} not allowed for this metric")
            if (reg_m["schedule"] == "daily_fixing") != (m["session_date"] is not None):
                fail(mw, "session_date is required exactly for daily fixings")
        check_extensions = m["extensions"]
        for key, payload in check_extensions.items():
            check_code(mw, "extension", key, extensions_reg)

    # findings
    for f in r["findings"]:
        fw = f"{W} {f['finding_id'][-6:]}"
        check_code(fw, "finding type", f["type"], vocab["finding_types"])
        for code in [f["category"], *f["also_categories"]]:
            check_code(fw, "category", code, cats)
        if utc(f["available_at"]) > as_of:
            fail(fw, "available after as_of")
        if f["published_at"] and utc(f["published_at"]) > utc(f["available_at"]):
            fail(fw, "published after available")
        if f["type"] == "scheduled":
            if not f["occurred_at"]:
                fail(fw, "a scheduled finding needs occurred_at (when it is due)")
        elif f["occurred_at"] and utc(f["occurred_at"]) > as_of:
            fail(fw, "occurred after as_of (only 'scheduled' findings may be in the future)")
        if (f["type"] == "forecast") != (f["forecast"] is not None):
            fail(fw, "forecast block must be present exactly when type is forecast")
        if (f["supersedes"] is None) != (f["supersede_reason"] is None):
            fail(fw, "supersedes and supersede_reason go together")
        if not (f["evidence_ids"] or f["derived_from"] or f["metric_ids"]):
            fail(fw, "a finding needs evidence, metrics or derived_from")
        for e in f["evidence_ids"]:
            if e not in eset:
                fail(fw, f"evidence {e} not in this report")
        for mid in f["metric_ids"]:
            if mid not in mset:
                fail(fw, f"metric {mid} not in this report")
        for tag in f["scenario_tags"]:
            check_code(fw, "scenario tag", tag, vocab["scenario_tags"])
        if f["impact"]:
            for ch in f["impact"]["channels"]:
                check_code(fw, "impact channel", ch, vocab["impact_channels"])
        for key, payload in f["extensions"].items():
            check_code(fw, "extension", key, extensions_reg)
            if key in ext_validators:
                for e in ext_validators[key].iter_errors(payload):
                    fail(fw, f"extension {key}: {e.message[:120]}")
        if kind == "tool":
            if f["assigned_by"] != "rules":
                fail(fw, "a tool's findings are assigned_by rules")
            if f["confidence"] is not None or f["importance"] is not None:
                fail(fw, "tools make no confidence or importance judgements")
        elif kind in ("agent", "composite") and f["assigned_by"] == "rules" and P["model"]:
            notes.append(f"{fw}: rules-assigned finding inside a model producer")
        if f["type"] == "pattern" and P["name"] != "memory_analyst":
            fail(fw, "only memory_analyst writes pattern findings")
        # research 10 test 10: a correction cites only evidence stored by the original Report's as_of. Evidence carried
        # forward from the original is early by definition, so every cited item must be early, not just one.
        if f["supersede_reason"] == "correction":
            orig = reports.get(seen_findings.get(f["supersedes"]))
            if orig is None:
                notes.append(f"{fw}: corrected finding {f['supersedes']} not among examples")
            elif not f["evidence_ids"] or any(e not in eset or utc(eset[e]["available_at"]) > utc(orig["as_of"])
                                              for e in f["evidence_ids"]):
                fail(fw, "a correction must cite only evidence stored before the original Report's as_of (otherwise it is an update)")
        fc = f["forecast"]
        if fc:
            check_code(fw, "forecaster kind", fc["forecaster"]["kind"], vocab["forecaster_kinds"])
            if fc["forecaster"]["forecaster_id"]:
                check_code(fw, "forecaster", fc["forecaster"]["forecaster_id"], forecasters_reg)
            elif not any(p["code"] == "FORECASTER_UNMAPPED" for p in r["warnings"]):
                fail(fw, "an unmapped forecaster needs a FORECASTER_UNMAPPED warning")
            series = metrics_reg.get(fc["target_series"])
            check_code(fw, "forecast target", fc["target_series"], metrics_reg)
            if series:
                if fc["target_unit"] != series["unit"]:
                    fail(fw, "forecast target_unit must be the registry unit (code converts)")
                if fc["target_side"] not in series["sides"] + ([None] if len(series["sides"]) == 1 else []):
                    fail(fw, "forecast target_side must be one of the series' sides")
            if (fc["deadline_kind"] == "none") != (fc["by"] is None):
                fail(fw, "deadline_kind is 'none' exactly when by is null")
            if fc["by"] and fc["stated_at"] and utc(fc["by"]) <= utc(fc["stated_at"]):
                fail(fw, "deadline is not after the forecast was made")
            if fc["stated_at"] and utc(fc["stated_at"]) > as_of:
                fail(fw, "forecast stated after as_of")
            if utc(fc["first_seen_at"]) > as_of:
                fail(fw, "forecast first seen after as_of")
            rule = rules_reg.get(fc["resolution_rule"])
            if not rule or rule["kind"] != "forecast":
                fail(fw, f"forecast resolution rule {fc['resolution_rule']} is not a forecast rule")
            if fc["point"] is None and fc["low"] is None and fc["high"] is None and fc["direction"] and not fc["reference_value"]:
                fail(fw, "a direction-only forecast needs reference_value to be scored")

    # view
    v = r["view"]
    if v:
        if kind == "tool":
            fail(W, "tools make no view")
        asset = vocab["assets"].get(r["asset"])
        for ref in v["drivers"] + v["counterpoints"]:
            if ref not in fset:
                fail(W, f"view refers to missing finding {ref}")
        if asset:
            if v["reference_series"] != asset["view_reference"]["series"] or v["reference_side"] != asset["view_reference"]["side"]:
                fail(W, "view must use the asset's reference series and side, so producers are comparable")
            if v["flat_band_pct"] != asset["flat_band_pct"]:
                fail(W, "view flat band differs from the asset's")
            if v["resolution_rule"] != asset["view_resolution_rule"]:
                fail(W, "view resolution rule differs from the asset's")
        series = metrics_reg.get(v["reference_series"])
        if series and v["reference_unit"] != series["unit"]:
            fail(W, "view reference unit doesn't match the registry")
        probs = v["probabilities"]
        if abs(sum(probs.values()) - 1) > 0.001:
            fail(W, f"view probabilities sum to {sum(probs.values()):.3f}, not 1")
        if v["direction"] in probs and probs[v["direction"]] < max(probs.values()):
            fail(W, f"direction '{v['direction']}' is not the most likely class")
        if utc(v["ends_at"]) != as_of + timedelta(days=v["horizon_days"]):
            fail(W, "ends_at must be as_of + horizon_days")
        if r["request"]["horizon_days"] and r["request"]["horizon_days"] != v["horizon_days"]:
            fail(W, "view horizon differs from the request's")
        if v["expected_low"] and v["expected_high"] and Decimal(v["expected_low"]) > Decimal(v["expected_high"]):
            fail(W, "expected_low is above expected_high")
        for ev in v["events"]:
            rule = rules_reg.get(ev["rule"])
            if not rule or rule["kind"] != "event":
                fail(W, f"view event {ev['rule']} is not an event rule")
        for tag in v["scenario_tags"]:
            check_code(W, "scenario tag", tag, vocab["scenario_tags"])

    # status means what it says: absent is not empty
    st = r["status"]
    if st in ("failed", "empty") and (r["findings"] or r["metrics"] or v):
        fail(W, f"status {st} but findings, metrics or a view are present")
    if st == "failed" and not r["errors"]:
        fail(W, "failed report without errors")
    if st == "complete":
        if not (r["findings"] or r["metrics"]):
            fail(W, "complete report with nothing in it (use empty)")
        if kind == "tool" and card:
            missing = {mn for mn in card["metrics"] if mn not in {m["name"] for m in r["metrics"]}}
            if missing:
                fail(W, f"complete, but card metrics missing: {sorted(missing)} (use partial)")
    if st == "partial" and not (r["coverage"]["sources_failed"] or r["warnings"] or r["coverage"]["gaps"]
                                or any(c["status"] in ("partial", "failed") for c in r["children"])):
        fail(W, "partial report doesn't say what was missing")

    # nesting: children are pinned by hash, linked by run, never newer, same asset; composites carry sources forward
    if kind != "composite" and r["children"]:
        fail(W, "only composites have children")
    if kind == "composite":
        if not r["children"]:
            fail(W, "composite without children")
        for c in r["children"]:
            child = reports.get(c["report_id"])
            if child is None:
                notes.append(f"{W}: child {c['report_id']} not among examples")
                continue
            if content_hash(child) != c["content_hash"]:
                fail(W, f"child {c['producer']}: content_hash doesn't match the stored report")
            if child["run"]["parent_run_id"] != r["run"]["run_id"] or child["run"]["root_run_id"] != r["run"]["root_run_id"]:
                fail(W, f"child {c['producer']} is not linked to this run")
            if (child["status"], child["producer"]["name"], child["producer"]["kind"]) != (c["status"], c["producer"], c["kind"]):
                fail(W, f"child_ref for {c['producer']} doesn't match the child report")
        desc = descendants(r)
        for d in desc:
            if utc(d["as_of"]) > as_of:
                fail(W, f"descendant {d['producer']['name']} has a later as_of than its parent (look-ahead)")
            if d["asset"] != r["asset"]:
                fail(W, f"descendant {d['producer']['name']} is about another asset")
        below = {f["finding_id"]: f for d in desc for f in d["findings"]}
        for f in r["findings"]:
            for src in f["derived_from"]:
                if src in fset:
                    continue
                if src not in below:
                    fail(W, f"finding derives from {src[-6:]}, found neither here nor below")
                    continue
                s = below[src]
                if not set(s["evidence_ids"]) <= set(f["evidence_ids"]):
                    fail(W, f"finding {f['finding_id'][-6:]} doesn't carry forward the evidence of {src[-6:]}")
                if not set(s["metric_ids"]) <= set(f["metric_ids"]):
                    fail(W, f"finding {f['finding_id'][-6:]} doesn't carry forward the metrics of {src[-6:]}")
                if not set(s["extensions"]) <= set(f["extensions"]):
                    fail(W, f"finding {f['finding_id'][-6:]} drops extensions of {src[-6:]}")
        if v:
            child_levels = [LEVELS[d["view"]["confidence"]["level"]] for d in desc if d["view"]]
            if child_levels and LEVELS[v["confidence"]["level"]] > max(child_levels):
                fail(W, "a composite may not be more confident than its most confident descendant")

    # ---------------------------------------------------------------- report 1.1: stored_at, opinion_stage, continuity
    c = r.get("continuity")
    prev = reports.get(c["builds_on"]["report_id"]) if c and c["builds_on"] else None
    if kind != "composite":
        # research 10 test 9: an agent's derived_from stays inside this Report or points into builds_on, carrying its sources
        prev_findings = {f["finding_id"]: f for f in (prev or {}).get("findings", [])}
        for f in r["findings"]:
            for src in f["derived_from"]:
                if src in fset:
                    continue
                s = prev_findings.get(src)
                if s is None:
                    if c and c["builds_on"] and prev is None:
                        notes.append(f"{W}: derived_from {src[-6:]} into builds_on, not among examples")
                    else:
                        fail(W, f"finding derives from {src[-6:]}, found neither here nor in builds_on")
                    continue
                if not set(s["evidence_ids"]) <= set(f["evidence_ids"]):
                    fail(W, f"finding {f['finding_id'][-6:]} doesn't carry forward the evidence of builds_on's {src[-6:]}")
                if not set(s["metric_ids"]) <= set(f["metric_ids"]):
                    fail(W, f"finding {f['finding_id'][-6:]} doesn't carry forward the metrics of builds_on's {src[-6:]}")
                if not set(s["extensions"]) <= set(f["extensions"]):
                    fail(W, f"finding {f['finding_id'][-6:]} drops extensions of builds_on's {src[-6:]}")
    if r["schema_version"] != "1.0":
        if utc(r["stored_at"]) < utc(r["created_at"]):
            fail(W, "stored_at is before created_at")
        check_code(W, "opinion stage", r["opinion_stage"], vocab["opinion_stage"])
        if r["opinion_stage"] == "blind":
            if P["name"] != "predictor":
                fail(W, "only the predictor writes a blind view")
            for e in r["evidence"]:
                if e["kind"] == "memory_record" and not (e["document_ref"] or "").startswith("lsn_"):
                    fail(W, f"a blind view read {e['document_ref']}: stage 1 holds only prices, Digests, up to 3 lessons and the goal file")
            if sum(1 for e in r["evidence"] if (e["document_ref"] or "").startswith("lsn_")) > 3:
                fail(W, "stage 1 holds at most 3 lessons")
            for ch in r["children"]:
                if ch["producer"] in ("predictor", "memory_analyst", "remaining_move_after_costs"):
                    fail(W, f"a blind view read {ch['producer']} (RECORD_LOCKED_UNTIL_BLIND)")
        if c is None:
            pass
        elif kind == "tool":
            fail(W, "tools have no continuity block")
        elif P["name"] in ("predictor", "memory_analyst"):
            fail(W, f"{P['name']} has no continuity block (memory_scope none; the predictor's memory is its decision snapshots)")
        else:
            check_code(W, "view status", c["view_status"], vocab["view_status"])
            check_code(W, "pass", c["pass"], vocab["pass"])
            if c["change_size"] is not None:
                check_code(W, "change size", c["change_size"], vocab["change_size"])
            deep = c["pass"] == "deep"
            if deep != (r["request"]["depth"] == "deep"):
                fail(W, "pass is deep exactly when request.depth is deep (the runtime chooses it before the session)")
            if deep and c["change_size"] is not None:
                fail(W, "change_size is null on a deep pass")
            if c["new_items_seen"] == 0 and c["change_size"] in ("minor", "major"):
                fail(W, f"change_size {c['change_size']} says something new, but new_items_seen is 0")
            chain, reached_deep = own_chain(r)
            due = deep_pass_due([x.get("continuity") for x in chain])
            if reached_deep:
                hours = int((as_of - utc(chain[-1]["as_of"])).total_seconds() // 3600)
                if c["deep_age_hours"] != hours:
                    fail(W, f"deep_age_hours {c['deep_age_hours']} doesn't recompute: the last deep pass was {hours} hours before this as_of")
            if not deep and due:
                fail(W, "changes have built up since the last deep pass (3 surface passes marked minor or major, or one major), "
                        "so this pass must be deep (changes_built_up)")
            if deep and c["pass_reason"] == "changes_built_up" and due is False:
                fail(W, "pass_reason changes_built_up, but since the last deep pass there are fewer than 3 minor or major surface passes and no major")
            if not deep:
                if c["change_size"] is None:
                    fail(W, "a surface pass records change_size")
                if c["pass_reason"] != "no_trigger":
                    fail(W, f"a surface pass has pass_reason no_trigger, not {c['pass_reason']}")
                if c["builds_on"] is None:
                    fail(W, "a surface pass re-issues the view of builds_on, so it needs one")
                if c["deep_age_hours"] is None or c["deep_age_hours"] >= DEEP_AGE_HOURS:
                    fail(W, "the last deep pass is 7 days old (or there was none): this pass must be deep")
            else:
                if c["pass_reason"] == "no_trigger":
                    fail(W, "a deep pass needs a reason")
                if c["pass_reason"] == "deep_age" and (c["deep_age_hours"] is None or c["deep_age_hours"] < DEEP_AGE_HOURS):
                    fail(W, "pass_reason deep_age needs deep_age_hours of 168 or more")
            if (c["pass_reason"] in ("first_run", "blind_audit")) != (c["builds_on"] is None):
                fail(W, "builds_on is null exactly on a first run or a blind audit")
            if c["builds_on"] is None:
                if c["view_status"] != "new" or c["reference_move_pct"] is not None:
                    fail(W, "with no builds_on the view is new and there is no reference move")
                if any(w["disposition"] != "new" for w in c["watch"]):
                    fail(W, "with no builds_on every watch item is new")
            if c["view_status"] == "carried":
                band = Decimal(vocab["assets"][r["asset"]]["flat_band_pct"]) if r["asset"] in vocab["assets"] else Decimal("0")
                if c["reference_move_pct"] is None or abs(Decimal(c["reference_move_pct"])) >= band:
                    fail(W, f"view carried, but the reference moved {c['reference_move_pct']}% (the flat band is {band}%): code forces revised")
            if c["builds_on"]:
                bid = c["builds_on"]["report_id"]
                if bid in {ch["report_id"] for ch in r["children"]}:
                    fail(W, "builds_on is never a child Report")
                if prev is None:
                    notes.append(f"{W}: builds_on {bid} not among examples")
                else:
                    if content_hash(prev) != c["builds_on"]["content_hash"]:
                        fail(W, "builds_on content_hash doesn't match the stored report")
                    if prev["producer"]["name"] != P["name"]:
                        fail(W, "builds_on must be the producer's own Report")
                    if prev["run"]["mode"] != "live":
                        fail(W, "builds_on must be a live Report")
                    if utc(prev.get("stored_at") or prev["created_at"]) > as_of or not readable(gate_view("report", prev), run_view(r)):
                        fail(W, "builds_on was stored after this as_of (it fails the time gate)")
                    if prev["view"] and v:
                        if move_pct(prev["view"]["reference_value"], v["reference_value"]) != c["reference_move_pct"]:
                            fail(W, "reference_move_pct doesn't recompute from builds_on's and this view's reference values")
                        if c["view_status"] == "carried" and (prev["view"]["probabilities"] != v["probabilities"]
                                                              or prev["view"]["direction"] != v["direction"]):
                            fail(W, "a carried view re-issues builds_on's probabilities and direction unchanged")
                        if c["view_status"] == "new":
                            fail(W, "builds_on had a view, so this one is carried or revised, not new")
                    prev_watch = (prev.get("continuity") or {}).get("watch", [])
                    prev_live = {w["watch_id"]: w for w in prev_watch if w["disposition"] in ("new", "carried")}
                    prev_all = {w["watch_id"] for w in prev_watch}
                    listed = {w["watch_id"] for w in c["watch"]}
                    for w in c["watch"]:
                        if w["disposition"] == "new" and w["watch_id"] in prev_all:
                            fail(W, f"watch {w['watch_id'][-6:]} is new but was already in builds_on")
                        if w["disposition"] != "new" and w["watch_id"] not in prev_live:
                            fail(W, f"watch {w['watch_id'][-6:]} is {w['disposition']} but was not live in builds_on")
                        if w["disposition"] == "carried" and w["watch_id"] in prev_live:
                            pw = prev_live[w["watch_id"]]
                            if (pw["test"], pw["until"], pw["text"], pw["refs"]) != (w["test"], w["until"], w["text"], w["refs"]):
                                fail(W, f"carried watch {w['watch_id'][-6:]} changed its text, end date, refs or test (a new test is a new item)")
                    for wid, pw in prev_live.items():
                        if wid not in listed and (deep or utc(pw["until"]) > as_of):
                            fail(W, f"watch {wid[-6:]} of builds_on has no disposition (each deep pass sets one; a surface pass carries live items)")
            live = [w for w in c["watch"] if w["disposition"] in ("new", "carried")]
            if len(live) > MAX_LIVE_WATCH:
                fail(W, f"{len(live)} live watch items, more than {MAX_LIVE_WATCH}")
            prev_ids = set()
            if prev:
                prev_ids = {x["finding_id"] for x in prev["findings"]} | {x["evidence_id"] for x in prev["evidence"]} | {x["metric_id"] for x in prev["metrics"]}
            for w in c["watch"]:
                ww = f"{W} watch {w['watch_id'][-6:]}"
                for ref in (w["refs"] if w["disposition"] == "new" else []):
                    if ref not in fset | set(eset) | set(mset) | prev_ids:
                        if prev is None and c["builds_on"]:
                            notes.append(f"{ww}: ref {ref[-6:]} may be in builds_on, not among examples")
                        else:
                            fail(ww, f"ref {ref[-6:]} is in neither this Report nor builds_on")
                t = w["test"]
                if not isinstance(t, dict):
                    continue  # the schema check already failed it
                series = metrics_reg.get(t["series"])
                check_code(ww, "watch series", t["series"], metrics_reg)
                if series and t["side"] not in series["sides"] + ([None] if len(series["sides"]) == 1 else []):
                    fail(ww, f"side {t['side']} is not one of {t['series']}'s sides")
                try:
                    watch_test_tripped(t, None)
                except ValueError as err:
                    fail(ww, f"malformed test: {err}")
                if w["disposition"] in ("new", "carried") and utc(w["until"]) <= as_of:
                    fail(ww, "a live watch item has expired (code drops expired items)")
                if w["disposition"] == "new" and utc(w["until"]) > as_of + timedelta(days=WATCH_DAYS):
                    fail(ww, f"until is more than {WATCH_DAYS} days after as_of")
                # a surface pass runs only if no live test tripped: check level tests on this Report's own numbers
                if not deep and w["disposition"] in ("new", "carried") and t["measure"] == "level":
                    value = None
                    if v and (t["series"], t["side"]) == (v["reference_series"], v["reference_side"]):
                        value = v["reference_value"]
                    value = next((m["value"] for m in r["metrics"] if (m["name"], m["side"]) == (t["series"], t["side"])), value)
                    if value is not None and watch_test_tripped(t, value):
                        fail(ww, "this watch test has tripped, so the runtime must run a deep pass (pass_reason watch_tripped)")

    # ---------------------------------------------------------------- memory_analyst (research 10 §4, test 8)
    if P["name"] == "memory_analyst":
        if v is not None:
            fail(W, "memory_analyst makes no view")
        warned = {p["field"] for p in r["warnings"] if p["code"] == "ANECDOTE"}
        for e in r["evidence"]:
            ew = f"{W} {e['evidence_id'][-6:]}"
            if e["kind"] != "memory_record":
                fail(ew, "memory_analyst's evidence is of kind memory_record")
                continue
            if not e["content_hash"]:
                fail(ew, "memory_analyst cites each record with its content_hash")
            doc_ref = e["document_ref"]
            if doc_ref not in store:
                fail(ew, f"cited record {doc_ref} doesn't resolve (CITATION_MISMATCH)")
            elif store[doc_ref][0] == "report" and store[doc_ref][1]["producer"]["name"] == "memory_analyst":
                fail(ew, "memory_analyst never cites its own Reports as evidence")
        for f in r["findings"]:
            fw = f"{W} {f['finding_id'][-6:]}"
            if f["type"] not in ("pattern", "analysis"):
                fail(fw, f"memory_analyst's findings are pattern or analysis, not {f['type']}")
            if not (f["category"] == "memory.review" or f["category"].startswith("memory.review.")):
                fail(fw, "memory_analyst's findings are in memory.review")
            if f["impact"] is not None:
                fail(fw, "memory_analyst makes no directional judgement (impact is null)")
            if f["type"] != "pattern":
                continue
            s = f["extensions"].get("memory/sample@1")
            if s is None:
                fail(fw, "a pattern must carry memory/sample@1")
                continue
            cited = {eset[e]["document_ref"] for e in f["evidence_ids"] if e in eset}
            if set(s["record_ids"]) - cited:
                fail(fw, "every record in the sample must be cited in the finding's evidence")
            if s["n"] != len(s["record_ids"]):
                fail(fw, "sample n must equal the number of record ids")
            if not 1 <= s["n_ind"] <= s["n"]:
                fail(fw, "sample n_ind must be between 1 and n (independent windows can't outnumber calls)")
            missing = [x for x in s["record_ids"] if x not in store]
            if missing:
                fail(fw, f"sample record ids don't resolve: {[x[-6:] for x in missing]} (CITATION_MISMATCH)")
            elif any(store[x][0] != "outcome" for x in s["record_ids"]):
                fail(fw, "a sample counts outcome records, so code can recompute n, n_ind and raw with record() (CITATION_MISMATCH)")
            else:
                rec = record([store[x][1] for x in s["record_ids"]], run_view(r))
                if rec["n"] != s["n"]:
                    fail(fw, "some sample records fail the time gate at this cutoff")
                if (rec["n_ind"], rec["raw"]) != (s["n_ind"], s["raw"]):
                    fail(fw, f"n_ind and raw don't recompute from the records: code gives {rec['n_ind']}, {rec['raw']}")
            if [*shrink(s["raw"], s["n_ind"], s["k"], s["prior"])] != [s["shrunk"], s["interval95"]]:
                fail(fw, f"shrunk and interval95 don't recompute from raw, n_ind, k and prior: code gives {shrink(s['raw'], s['n_ind'], s['k'], s['prior'])}")
            if s["n_ind"] < ANECDOTE_BELOW and f["finding_id"] not in warned:
                fail(fw, f"a pattern below n_ind {ANECDOTE_BELOW} needs an ANECDOTE warning naming the finding")

    # ---------------------------------------------------------------- open cases (Idea 7): case_actions, text, the tools
    acts = r.get("case_actions") or []   # a reader treats it as [] on a 1.0 or 1.1 Report
    blind_audit = bool(c and c["pass_reason"] == "blind_audit")
    deep_pass = c["pass"] == "deep" if c else r["request"]["depth"] == "deep"
    if acts and kind != "agent":
        fail(W, "only an agent's Report carries case_actions: they are [] for tools, the predictor and composites (CASE_NOT_OWNED)")
    if acts and blind_audit:
        fail(W, "no case actions on a blind audit (CASE_NOT_OWNED)")
    for a in acts:
        aw = f"{W} {a['label']}"
        rec = store.get(a["record_id"])
        cs = cases.get(a["case_id"])
        if rec is None or cs is None:
            notes.append(f"{aw}: {a['record_id']} not among examples")
            continue
        if rec[0] != a["record_type"] or content_hash(rec[1]) != a["content_hash"]:
            fail(aw, f"case_actions pins {a['record_id'][-6:]} with a content_hash that doesn't match the stored {rec[0]}")
        if cs["label"] != a["label"] or (rec[0] == "case_event" and rec[1]["case_id"] != a["case_id"]):
            fail(aw, "case_actions names another case's label or id")
        if case_owner(cs["category"], reg.producers["producers"], active_producers) != P["name"]:
            fail(aw, f"{cs['category']} is not in {P['name']}'s own categories: only the category's owner opens or updates a case (CASE_NOT_OWNED)")
        if a["action"] == "open" and not deep_pass:
            fail(aw, "a case opens only on a deep pass (CASE_NOT_OWNED)")
        if a["action"] == "open" and cs["opened_by"]["report_id"] != r["report_id"]:
            fail(aw, "an open action names a case this Report didn't open")
        if a["action"] == "update" and rec[1]["by"]["report_id"] != r["report_id"]:
            fail(aw, "an update action names a case event written through another Report")
    if kind == "agent" and r["schema_version"] not in ("1.0", "1.1"):
        after = owned_open_cases(P["name"], run_view(r))
        if len(after) > MAX_OPEN_CASES:
            fail(W, f"{P['name']} has {len(after)} open cases after this Report, more than {MAX_OPEN_CASES} (CASE_LIMIT)")
        if deep_pass and not blind_audit:
            restated = {a["case_id"] for a in acts if a["action"] == "update"}
            flagged = " ".join(p["message"] for p in r["warnings"] if p["code"] == "CASE_NOT_RESTATED")
            for cid in owned_open_cases(P["name"], run_view(r), exclude_report=r["report_id"]):
                if cid not in restated and cid not in flagged:
                    fail(W, f"a deep pass restates every open case it owns: {cases[cid]['label']} is neither updated nor flagged CASE_NOT_RESTATED")
    if kind == "agent":
        for text in report_model_text(r):
            if case_text_leak(text, case_prefixes):
                fail(W, f"model-written text names a case (CASE_TEXT_LEAK): {text[:80]!r}")

    if P["name"] == "remaining_move_after_costs":
        if kind != "tool" or v is not None or r["findings"]:
            fail(W, "remaining_move_after_costs is a tool: view null, metrics only")
        params = r["request"]["params"]
        if sum(1 for k in ("case_id", "prediction_id") if params.get(k)) != 1:
            fail(W, "remaining_move_after_costs takes exactly one of case_id and prediction_id")
        got = {m["name"]: m["value"] for m in r["metrics"] if m["name"] in REMAINING_MOVE_METRICS}

        def quotes(s_):
            """The Report's quotes of one price series, oldest first (by observed_at)."""
            return sorted((m for m in r["metrics"] if (m["name"], m["side"]) == s_), key=lambda m: utc(m["observed_at"] or m["available_at"]))

        price = lambda s_: (quotes(s_)[-1]["value"] if quotes(s_) else None)  # noqa: E731  today's: the latest quote
        l_t, b_t, w_t = price((CASE_SERIES["name"], "sell")), price((CASE_SERIES["name"], "buy")), \
            price((WORLD_SERIES["name"], WORLD_SERIES["side"]))
        cs = cases.get(params.get("case_id"))
        cl = predictions.get(params.get("prediction_id"))
        if params.get("prediction_id"):
            sells, buys = quotes((CASE_SERIES["name"], "sell")), quotes((CASE_SERIES["name"], "buy"))
            if cl is None:
                notes.append(f"{W}: call {params.get('prediction_id')} not among examples")
            elif not readable(gate_view("prediction", cl), run_view(r)):
                fail(W, "the call fails the time gate at this cutoff (NOT_AVAILABLE_AT_CUTOFF)")
            elif cl["prediction_id"] not in {e["document_ref"] for e in r["evidence"] if e["kind"] == "memory_record"}:
                fail(W, "a call-mode Report cites the call it measures (memory_record evidence)")
            elif len(sells) != 2 or len(buys) != 2 or w_t is None or sells[0]["observed_at"] != buys[0]["observed_at"]:
                fail(W, "a call-mode Report carries the TT-bar sell and buy at the anchor (the fill, or the call's market_conditions) "
                        "and at the cutoff, and world spot at the cutoff, so the 9 values recompute")
            else:
                mc_tt = next((m for m in cl["market_conditions"] if (m["name"], m["side"]) == (CASE_SERIES["name"], CASE_SERIES["side"])), {})
                s0, b0 = sells[0], buys[0]
                filled = (s0["value"], s0["observed_at"]) != (mc_tt.get("value"), mc_tt.get("observed_at"))
                if filled and (utc(s0["observed_at"]) < utc(cl["stored_at"]) or (cl["call"] == "BUY" and cl["entry"]["kind"] == "limit"
                                                                                 and Decimal(s0["value"]) > Decimal(cl["entry"]["limit"]))):
                    fail(W, "a call's anchor is the TT-bar sell at its fill (after the call was stored, at or inside its limit) "
                            "or the one in its market_conditions")
                anc = prediction_anchor(cl, {"value": s0["value"], "observed_at": s0["observed_at"], "observation_id": None} if filled else None)
                if anc[1]["value"] is None:
                    fail(W, "the call's market_conditions carry no world spot: the world anchor comes from there")
                else:
                    want = remaining_move(anc[1]["value"], w_t, anc[0]["value"], l_t, sessions_between(anc[0]["observed_at"], r["as_of"]),
                                          cl["exit_rules"]["deadline_sessions"], prediction_expected_move(cl, s0["value"], b0["value"]),
                                          _round_trip_cost(cl["size"]["tola"], len(cl["size"]["bars"]), l_t, b_t))
                    if got != {k: x for k, x in want.items() if x is not None}:
                        fail(W, f"the move metrics don't recompute with reference.remaining_move for the call: code gives {want}")
        elif cs is None:
            notes.append(f"{W}: case {params.get('case_id')} not among examples")
        elif not readable(gate_view("case", cs), run_view(r)):
            fail(W, "the case fails the time gate at this cutoff (NOT_AVAILABLE_AT_CUTOFF)")
        elif None in (l_t, b_t, w_t):
            fail(W, "the TT-bar sell and buy and world spot it used at the cutoff are among its metrics, so the 9 values recompute")
        elif cs["calendar_ref"] is not None:
            notes.append(f"{W}: the case's calendar is not among examples; values not recomputed")
        else:
            folded = fold_case(cs, events_of(cs["case_id"]), run_view(r))
            a0 = {a["role"]: a["value"] for a in cs["anchor"]}
            want = remaining_move(a0["world"], w_t, a0["reference"], l_t, sessions_between(cs["as_of"], r["as_of"]),
                                  cs["window_sessions"], folded["expected_move_pct"], _round_trip_cost(1, 1, l_t, b_t))
            if got != {k: x for k, x in want.items() if x is not None}:
                fail(W, f"the move metrics don't recompute with reference.remaining_move: code gives {want}")

    if P["name"] == "event_study":
        if kind != "tool" or v is not None or r["run"]["mode"] != "live":
            fail(W, "event_study is a tool run by code in mode live, with no view")
        seen_types = []
        for f in r["findings"]:
            fw = f"{W} {f['finding_id'][-6:]}"
            prof = f["extensions"].get("study/event_profile@1")
            if prof is None:
                fail(fw, "every event_study finding carries study/event_profile@1")
                continue
            seen_types.append(prof["event_type"])
            et = vocab["event_types"].get(prof["event_type"])
            check_code(fw, "event type", prof["event_type"], vocab["event_types"])
            check_code(fw, "study series", prof["series"], metrics_reg)
            if et and f["category"] not in et["categories"]:
                fail(fw, f"the finding's category is one of {prof['event_type']}'s categories {et['categories']}")
            if prof["proxy"] != (prof["series"] != CASE_SERIES["name"]):
                fail(fw, "proxy is true exactly when the study's series is not the TT-bar sell")
            if prof["n"] != len(prof["event_ids"]) or len(set(prof["event_ids"])) != prof["n"] or prof["n_ind"] > prof["n"]:
                fail(fw, "n counts the distinct event ids, and n_ind is at most n")
            if prof["event_rule_hash"] not in {eset[e]["content_hash"] for e in f["evidence_ids"] if e in eset}:
                fail(fw, "event_rule_hash must be the hash of the pre-registered rule the finding cites")
            if prof["last_complete_session"] > as_of.astimezone(KARACHI).date().isoformat():
                fail(fw, "last_complete_session is after the cutoff")
            rows = prof["by_session"]
            if [b["k"] for b in rows] != list(range(1, 25)):
                fail(fw, "by_session has one row for each session k = 1..24, in order")
            for b, prev in zip(rows, [{"n": prof["n"]}] + rows):
                if b["n"] > prev["n"]:
                    fail(fw, f"row k={b['k']} counts more events than row k-1: an event leaves the rows once session + k is past the last complete session")
                if (b["n"] == 0) != (b["median_move_pct"] is None) or (b["n"] == 0) != (b["share_faded_pct"] is None):
                    fail(fw, f"row k={b['k']}: median and share are null exactly when no event is complete (absent is not empty)")
        if len(seen_types) != len(set(seen_types)) or (st == "complete" and sorted(seen_types) != sorted(
                v_ for v_, x in vocab["event_types"].items() if x["status"] == "active")):
            fail(W, "an event_study Report has exactly one finding per registered event type")

# ------------------------------------------------------------------ blind and final views in one run (research 10 test 5)
by_root = {}
for r in reports.values():
    if r["producer"]["name"] == "predictor" and r["schema_version"] != "1.0":
        by_root.setdefault(r["run"]["root_run_id"], []).append(r)
for root, rs in by_root.items():
    blinds = [r for r in rs if r["opinion_stage"] == "blind"]
    for r in rs:
        if r["opinion_stage"] != "final":
            continue
        reads_calls = [e["document_ref"] for e in r["evidence"] if e["kind"] == "memory_record"
                       and store.get(e["document_ref"], ("",))[0] in ("prediction", "snapshot")]
        earlier = [b for b in blinds if utc(b["stored_at"]) < utc(r["stored_at"])]
        if reads_calls and not earlier:
            fail(report_files[r["report_id"]], "a final view that read a past call needs a blind view stored before it in the same run")
        for b in blinds:
            if utc(b["stored_at"]) >= utc(r["stored_at"]):
                fail(report_files[b["report_id"]], "the blind view must be stored before the final view")

# ------------------------------------------------------------------ receipts: the hash is SHA-256(prev_hash ‖ the stored record)
write_tool_names = {w["name"] for w in reg.producers["write_tools"]}
for n, rc in of_kind("receipt").items():
    if rc["action"] not in write_tool_names:
        fail(n, f"action {rc['action']} is not a registered write tool (producers.json write_tools)")
    target = store.get(rc["record_id"])
    if target and rc["status"] == "accepted" and rc["hash"] != chain_hash(rc["prev_hash"], target[1]):
        fail(n, f"receipt hash doesn't match the stored {target[0]} (decision hashes never change)")
    if target and target[0] == "prediction" and (rc["hash"], rc["prev_hash"]) != (target[1]["hash"], target[1]["prev_hash"]):
        fail(n, "receipt and prediction disagree on the hash")

# ------------------------------------------------------------------ open cases (Idea 7: case@1 and case_event@1, research 11 §2-3)
studies = [r for r in reports.values() if r["producer"]["name"] == "event_study"]
labels = {}
for cid, cs in cases.items():
    W = f"case {cs['label']}"
    if cs["label"] in labels:
        fail(W, f"label also used by {labels[cs['label']][-6:]}")
    labels[cs["label"]] = cid
    owner = case_owner(cs["category"], reg.producers["producers"], active_producers)
    if cs["opened_by"]["producer"] != owner:
        fail(W, f"opened by {cs['opened_by']['producer']}, but {cs['category']}'s owner is {owner} (CASE_NOT_OWNED)")
    top = cs["category"].split(".")[0]
    if top not in prefix_of or not cs["label"].startswith(prefix_of[top] + "-"):
        fail(W, f"the label's prefix must be case_prefixes' {prefix_of.get(top)} for {top}")
    check_code(W, "case status", cs["status_at_open"], vocab["case_status"])
    if cs["status_at_open"] not in CASE_OPEN_STATUSES:
        fail(W, f"a case opens as {' or '.join(CASE_OPEN_STATUSES)}, not {cs['status_at_open']}")
    if cs["series"] != CASE_SERIES:
        fail(W, "moves are stated and scored on the TT-bar sell (series gold.pk.rwp.tt_bar.tola_24k, sell)")
    roles = {a["role"]: a for a in cs["anchor"]}
    if set(roles) != {"reference", "world"} or (roles["reference"]["name"], roles["reference"]["side"]) != (CASE_SERIES["name"], CASE_SERIES["side"]) \
            or (roles["world"]["name"], roles["world"]["side"]) != (WORLD_SERIES["name"], WORLD_SERIES["side"]):
        fail(W, "the anchor is the reference series (TT-bar sell) and world spot, one each")
    labs = [x["label"] for x in cs["scenarios"]]
    if len(set(labs)) != len(labs) or any(Decimal(x["move_low_pct"]) > Decimal(x["move_high_pct"]) for x in cs["scenarios"]):
        fail(W, "scenario labels are unique and each low move is at most its high move")
    if abs(sum(x["probability"] for x in cs["scenarios"]) - 1) > 0.001:
        fail(W, "scenario probabilities must sum to 1 (code rescales a sum within 0.02 of 1)")
    if cs["expected_move_pct"] != expected_move(cs["scenarios"]):
        fail(W, f"expected_move_pct doesn't recompute: code gives {expected_move(cs['scenarios'])}")
    if (rules_reg.get(cs["resolution_rule"]) or {}).get("kind") != "case":
        fail(W, f"resolution rule {cs['resolution_rule']} is not a case rule")
    rep_ = reports.get(cs["opened_by"]["report_id"])
    if rep_ is None:
        notes.append(f"{W}: opening Report {cs['opened_by']['report_id']} not among examples")
        continue
    if (rep_["producer"]["name"], rep_["producer"]["version"]) != (cs["opened_by"]["producer"], cs["opened_by"]["producer_version"]):
        fail(W, "opened_by doesn't match the opening Report's producer and version")
    fnd = next((f for f in rep_["findings"] if f["finding_id"] == cs["opened_by"]["finding_id"]), None)
    if fnd is None:
        fail(W, "opened_by.finding_id is not a finding of the opening Report")
    elif (cs["category"], cs["title"], cs["event_occurred_at"], cs["asset"]) != (fnd["category"], fnd["title"], fnd["occurred_at"], rep_["asset"]):
        fail(W, "asset, category, title and event_occurred_at are copied from the opening finding")
    act = next((a for a in rep_.get("case_actions") or [] if a["action"] == "open" and a["record_id"] == cid), None)
    if act is None or act["content_hash"] != content_hash(cs):
        fail(W, "the opening Report's case_actions must pin this case by its content_hash")
    if (cs["as_of"], cs["stored_at"]) != (rep_["as_of"], rep_["stored_at"]) or \
            cs["run"] != {k: rep_["run"][k] for k in ("run_id", "root_run_id", "mode")}:
        fail(W, "as_of, run and stored_at equal the opening Report's (same transaction)")
    rv = rep_["view"]
    if rv is None or (rv["reference_series"], rv["reference_side"], rv["reference_value"]) != \
            (roles["reference"]["name"], roles["reference"]["side"], roles["reference"]["value"]):
        fail(W, "the reference anchor equals the opening Report's view.reference_value (the price in force at as_of)")
    w_rep = next((m["value"] for m in rep_["metrics"] if (m["name"], m["side"]) == (WORLD_SERIES["name"], WORLD_SERIES["side"])), None)
    if w_rep is not None and Decimal(w_rep) != Decimal(roles["world"]["value"]):
        fail(W, "the world anchor equals the opening Report's world spot (the price in force at as_of)")
    warned = {p["code"] for p in rep_["warnings"]}
    if cs["calendar_ref"] is None:
        if "NO_CALENDAR" not in warned:
            fail(W, "no calendar was readable: the opening Report needs a NO_CALENDAR warning")
        if cs["deadline_at"] != case_deadline(cs["as_of"], cs["window_sessions"], ()):
            fail(W, f"deadline_at doesn't recompute: code gives {case_deadline(cs['as_of'], cs['window_sessions'], ())}")
    else:
        notes.append(f"{W}: calendar {cs['calendar_ref']['report_id']} not among examples; deadline not recomputed")
        if not cs["deadline_at"].endswith("T19:00:00Z") or utc(cs["deadline_at"]) < utc(case_deadline(cs["as_of"], cs["window_sessions"], ())):
            fail(W, "deadline_at is 19:00:00Z on a session no earlier than the no-holiday deadline (holidays only push it later)")
    want_prior = case_prior(cs["category"], cs["window_sessions"], run_view(cs), studies, reg.vocab.get("event_types", []))
    if cs["prior"] != want_prior:
        fail(W, f"prior doesn't recompute from the latest event study stored by as_of: code gives {want_prior}")
    if cs["prior"] is None and "NO_PRIOR" not in warned:
        fail(W, "no prior: the opening Report needs a NO_PRIOR warning")

ALLOWED_WRITERS = {"producer": ("update",), "code": ("expire", "void"), "user": ("void",)}
for eid, ev in case_events.items():
    W = f"case event {eid[-6:]}"
    cs = cases.get(ev["case_id"])
    if ev["kind"] not in ALLOWED_WRITERS.get(ev["by"]["kind"], ()):
        fail(W, f"a {ev['by']['kind']} writes {' or '.join(ALLOWED_WRITERS.get(ev['by']['kind'], ()))}, not {ev['kind']}")
    if cs is None:
        notes.append(f"{W}: case {ev['case_id']} not among examples")
        continue
    W = f"case {cs['label']} event {eid[-6:]}"
    if utc(ev["stored_at"]) < utc(cs["stored_at"]) or utc(ev["as_of"]) < utc(cs["as_of"]):
        fail(W, "stored or dated before its case")
    if utc(ev["as_of"]) > utc(ev["stored_at"]):
        fail(W, "as_of is after stored_at (an expiry is stored at or after the deadline it records)")
    earlier = [e for e in events_of(cs["case_id"]) if (utc(e["stored_at"]), e["event_id"]) < (utc(ev["stored_at"]), eid)]
    before = fold_case(cs, earlier, {"root_run_id": ev["run"]["root_run_id"], "mode": "live", "as_of": ev["stored_at"]})
    if before["closed_reason"] in ("resolved", "expired", "void", "unreadable_event"):
        fail(W, f"nothing follows a close: the case closed earlier ({before['closed_reason']})")
    if ev["kind"] == "expire" and ev["as_of"] != cs["deadline_at"]:
        fail(W, "code expires a case at its deadline_at")
    if ev["kind"] != "update":
        continue
    check_code(W, "case status", ev["status"], vocab["case_status"])
    if utc(ev["as_of"]) >= utc(cs["deadline_at"]):
        fail(W, "an update at or after the deadline is refused (CASE_CLOSED)")
    if ev["by"]["producer"] != case_owner(cs["category"], reg.producers["producers"], active_producers):
        fail(W, f"written by {ev['by']['producer']}, who doesn't own {cs['category']} (CASE_NOT_OWNED)")
    roles = {a["role"]: a for a in ev["anchor"]}
    if set(roles) != {"reference", "world"} or (roles["reference"]["name"], roles["reference"]["side"]) != (CASE_SERIES["name"], CASE_SERIES["side"]):
        fail(W, "an update is stamped with the reference series and world spot at its as_of")
        continue
    if ev["scenarios"] is not None:
        if abs(sum(x["probability"] for x in ev["scenarios"]) - 1) > 0.001:
            fail(W, "scenario probabilities must sum to 1 (a reweight or restatement is rescaled within 0.02 of 1, else refused)")
        if ev["expected_move_pct"] != expected_move(ev["scenarios"]):
            fail(W, f"expected_move_pct doesn't recompute: code gives {expected_move(ev['scenarios'])}")
        if ev["scenarios_from_today"] is None:
            prev_s = before["scenarios"]
            if [x["label"] for x in ev["scenarios"]] != [x["label"] for x in prev_s] or \
                    [(x["move_low_pct"], x["move_high_pct"]) for x in ev["scenarios"]] != [(x["move_low_pct"], x["move_high_pct"]) for x in prev_s]:
                fail(W, "a reweight keeps exactly the current labels and byte-identical ranges")
        else:
            a0 = next(a for a in cs["anchor"] if a["role"] == "reference")
            try:
                want, _ = restate_from_today(ev["scenarios_from_today"], a0["value"], roles["reference"]["value"])
            except ValueError as err:
                fail(W, f"scenarios_from_today is not a valid restatement: {err} (the wrapper refuses it as invalid output)")
                want = None
            if want is not None and [(x["label"], x["probability"], x["move_low_pct"], x["move_high_pct"]) for x in ev["scenarios"]] != \
                    [(x["label"], x["probability"], x["move_low_pct"], x["move_high_pct"]) for x in want]:
                fail(W, f"scenarios don't convert from scenarios_from_today with the move since open: code gives {want}")
    rep_ = reports.get(ev["by"]["report_id"])
    if rep_ is None:
        notes.append(f"{W}: Report {ev['by']['report_id']} not among examples")
        continue
    if rep_["producer"]["name"] != ev["by"]["producer"]:
        fail(W, "by.producer is not the writing Report's producer")
    act = next((a for a in rep_.get("case_actions") or [] if a["action"] == "update" and a["record_id"] == eid), None)
    if act is None or act["content_hash"] != content_hash(ev):
        fail(W, "the writing Report's case_actions must pin this event by its content_hash")
    if (ev["as_of"], ev["stored_at"]) != (rep_["as_of"], rep_["stored_at"]) or \
            ev["run"] != {k: rep_["run"][k] for k in ("run_id", "root_run_id", "mode")}:
        fail(W, "as_of, run and stored_at equal the writing Report's (same transaction)")
    rv = rep_["view"]
    w_rep = next((m["value"] for m in rep_["metrics"] if (m["name"], m["side"]) == (WORLD_SERIES["name"], WORLD_SERIES["side"])), None)
    if w_rep is not None and "world" in roles and Decimal(w_rep) != Decimal(roles["world"]["value"]):
        fail(W, "the world anchor of an update equals its Report's world spot (the price in force at as_of)")
    if rv and rv["reference_value"] != roles["reference"]["value"]:
        fail(W, "the reference anchor of an update equals its Report's view.reference_value (the price in force at as_of)")

# ------------------------------------------------------------------ decisions and snapshots (research 10 test 6)
for pid, p in predictions.items():
    W = f"prediction {pid[-6:]}"
    if p["hash"] != chain_hash(p["prev_hash"], p):
        fail(W, "hash doesn't match the record's bytes (decision hashes never change)")
    snp = snapshots.get(p["snapshot_ref"])
    if snp is None:
        fail(W, f"every scored decision has a matching snapshot: {p['snapshot_ref']} not among examples")
    else:
        if (snp["decision_id"], snp["decision_hash"], snp["decision_kind"]) != (pid, p["hash"], p["call"]):
            fail(W, "its snapshot doesn't point back to it (decision_id, decision_hash, decision_kind)")
        if (snp["as_of"], snp["run"]) != (p["as_of"], p["run"]) or snp["market_values"] != p["market_conditions"]:
            fail(W, "snapshot and prediction disagree on cutoff, run or frozen market values")
    for side_of in ("entry", "exit_rules"):
        series = metrics_reg.get(p[side_of]["series"])
        check_code(W, "series", p[side_of]["series"], metrics_reg)
        if series and p[side_of]["side"] not in series["sides"]:
            fail(W, f"{side_of} side {p[side_of]['side']} not one of the series' sides")
    if p["call"] == "BUY" and Decimal(p["exit_rules"]["stop"]) >= Decimal(p["exit_rules"]["target"]):
        fail(W, "a BUY's stop must be below its target")
    if (p["call"] == "AVOID") != p["size"]["hypothetical"]:
        fail(W, "size is hypothetical exactly for AVOID")
    for ref in p["report_refs"]:
        if ref["report_id"] in reports and content_hash(reports[ref["report_id"]]) != ref["content_hash"]:
            fail(W, f"report_ref {ref['report_id'][-6:]}: content_hash doesn't match")
    for tag in p["scenario_tags"]:
        check_code(W, "scenario tag", tag, vocab["scenario_tags"])
    for sp in (p["journal"] or {}).get("signposts", []):
        check_code(W, "signpost series", sp["test"]["series"], metrics_reg)
        try:
            watch_test_tripped(sp["test"], None)
        except ValueError as err:
            fail(W, f"malformed signpost test: {err}")
    if utc(p["as_of"]) > utc(p["written_at"]) or utc(p["written_at"]) > utc(p["stored_at"]):
        fail(W, "as_of ≤ written_at ≤ stored_at")
for sid, s in snapshots.items():
    W = f"snapshot {sid[-6:]}"
    if s["decision_id"] not in store:
        notes.append(f"{W}: decision {s['decision_id']} not among examples")
    for seen in s["seen"]:
        if seen["signals"] != s["signals"]:
            fail(W, f"seen {seen['report_id'][-6:]} was built with signals {seen['signals']}, but the run's setting is {s['signals']}")
        rep = reports.get(seen["report_id"])
        if rep is None:
            notes.append(f"{W}: seen report {seen['report_id']} not among examples")
            continue
        if content_hash(rep) != seen["content_hash"]:
            fail(W, f"seen {seen['report_id'][-6:]}: content_hash doesn't match the stored report")
        if not readable(gate_view("report", rep), run_view(s)):
            fail(W, f"seen {seen['report_id'][-6:]} fails the time gate at the decision's cutoff")
    for rid in s["read_ids"]:
        if rid in store and not readable(gate_view(*store[rid]), run_view(s)):
            fail(W, f"read {rid[-6:]}, which fails the time gate at the decision's cutoff")
    if lessons and sorted(s["lessons_in_force"]) != lessons_in_force(lessons.values(), invalidations.values(), run_view(s)):
        fail(W, f"lessons_in_force should be {lessons_in_force(lessons.values(), invalidations.values(), run_view(s))}")
    blind = reports.get(s["blind_view_ref"])
    if blind is None:
        notes.append(f"{W}: blind view {s['blind_view_ref']} not among examples")
    elif (blind["producer"]["name"], blind.get("opinion_stage"), blind["run"]["root_run_id"]) != ("predictor", "blind", s["run"]["root_run_id"]):
        fail(W, "blind_view_ref must be the predictor's blind Report in the same run")
    if s["packs"]["stage1"] == s["packs"]["stage2"]:
        fail(W, "the stage-1 and stage-2 packs are different packs")

# ------------------------------------------------------------------ lessons and invalidations (lesson@1, invalidation@1)
for lid, l in lessons.items():
    W = f"lesson {lid[-6:]}"
    ap = l["approval"]
    if not (utc(l["proposed_at"]) <= utc(ap["approved_at"]) <= utc(l["stored_at"])):
        fail(W, "proposed_at ≤ approved_at ≤ stored_at (a lesson counts from its approval)")
    if utc(l["valid_from"]) >= utc(l["valid_until"]):
        fail(W, "valid_from must be before valid_until")
    if ap["by"] == "grader" and ap["veto_until"] != (utc(ap["approved_at"]) + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ"):
        fail(W, "a grader's approval leaves you a 3-day veto (veto_until = approved_at + 3 days)")
    if ap["by"] == "user" and ap["veto_until"] is not None:
        fail(W, "your own approval has no veto window")
    for name_ in l["applies_to"]:
        check_code(W, "producer", name_, producers_reg)
    for tag in l["scenario_tags"]:
        check_code(W, "scenario tag", tag, vocab["scenario_tags"])
for iid, i in invalidations.items():
    W = f"invalidation {iid[-6:]}"
    if utc(i["decided_at"]) > utc(i["stored_at"]):
        fail(W, "decided_at is after stored_at")
    target = lessons.get(i["target_id"])
    if target is None:
        notes.append(f"{W}: lesson {i['target_id']} not among examples")
        continue
    if utc(i["decided_at"]) < utc(target["stored_at"]):
        fail(W, "a lesson can't be withdrawn before it was stored")
    if i["reason"] == "vetoed" and (target["approval"]["by"] != "grader"
                                    or utc(i["decided_at"]) > utc(target["approval"]["veto_until"] or target["stored_at"])):
        fail(W, "a veto applies only to a grader's approval, within its 3 days")

# ------------------------------------------------------------------ records@1: every read passes the gate and the blind lock
for n, g in of_kind("records").items():
    run = g["run"]
    if utc(g["as_of"]) > utc(run["as_of"]):
        fail(n, "as_of is after the reading run's cutoff")
    gate_root = run["root_run_id"]
    snap = None
    if g["tool"] == "store_as_of":
        dec = store.get(g["params"].get("decision_id"))
        if dec is None:
            gate_root = None
            notes.append(f"{n}: store_as_of decision not among examples")
        else:
            gate_root = dec[1]["run"]["root_run_id"]
            if g["as_of"] != dec[1]["as_of"]:
                fail(n, "store_as_of gates its items at the decision's as_of")
            snap = dec[1] if dec[0] == "snapshot" else snapshots.get(dec[1].get("snapshot_ref"))
            if snap is None:
                notes.append(f"{n}: the decision's snapshot is not among examples, so seen flags aren't checked")
    if g["tool"] == "similar_calls" and run["run_id"] != run["root_run_id"] and g["blind_receipt_id"] is None:
        fail(n, "similar_calls answered inside a cycle before its blind Receipt: the memory analyst is asked only in stage 2 "
                "(RECORD_LOCKED_UNTIL_BLIND)")
    gate_run = {"root_run_id": gate_root, "mode": run["mode"], "as_of": g["as_of"]}
    lock_run = {"root_run_id": run["root_run_id"], "blind_receipt_id": g["blind_receipt_id"]}
    if blind_locked({"tool": g["tool"]}, lock_run):
        fail(n, f"{g['tool']} answered before the run's blind Receipt (RECORD_LOCKED_UNTIL_BLIND)")
    br = receipts.get(g["blind_receipt_id"])
    if br:
        blind = reports.get(br["record_id"])
        if utc(br["created_at"]) > utc(g["created_at"]) or br["run_id"] != run["root_run_id"]:
            fail(n, "blind_receipt_id must be this run's blind Receipt, written before the read")
        if (br["action"], br["record_type"]) != ("write_opinion", "report"):
            fail(n, f"blind_receipt_id names a {br['action']} Receipt, not the blind view's write_opinion Receipt")
        if blind and blind.get("opinion_stage") != "blind":
            fail(n, "blind_receipt_id points to a Report that isn't a blind view")
    for it in g["items"]:
        iw = f"{n} {it['record_id'][-6:]}"
        if g["tool"] != "store_as_of" and it["seen"] is not None:
            fail(iw, "seen is set only by store_as_of")
        if g["tool"] == "store_as_of" and snap is not None and it["seen"] != (it["record_id"] in snap["read_ids"]):
            fail(iw, f"seen is {it['seen']}, but the decision's snapshot {'lists' if it['record_id'] in snap['read_ids'] else 'does not list'} it in read_ids")
        if it["record_type"] == "case" and it["record_id"] in cases:
            st_ = case_record_status(fold_case(cases[it["record_id"]], events_of(it["record_id"]), gate_run))
            if it["status"] != st_:
                fail(iw, f"a case's status is its fold at as_of: {st_}, not {it['status']}")
            if it["content_hash"] != content_hash(cases[it["record_id"]]):
                fail(iw, "content_hash doesn't match the stored case")
        body = it["body"]
        # the reader: a specialist through last_run (its own cases), the orchestrator otherwise
        item_read = {"tool": g["tool"], "record_type": it["record_type"], "status": it["status"],
                     "reader": "specialist" if g["tool"] == "last_run" else "predictor"}
        if g["tool"] == "open_items" and (body is not None or it["status"] != "open"):
            fail(iw, "open_items returns ids of open items only: status open, body null")
        if body is None and it["record_type"] != "report" and blind_locked(item_read, lock_run):
            fail(iw, "returned before the run's blind Receipt (RECORD_LOCKED_UNTIL_BLIND)")
        if body is None:
            if utc(it["stored_at"]) > utc(g["as_of"]):
                fail(iw, "item stored after as_of (NOT_AVAILABLE_AT_CUTOFF)")
            continue
        if content_hash(body) != it["content_hash"]:
            fail(iw, "content_hash doesn't match the body")
        idf = ID_FIELD.get(it["record_type"])
        if idf and body.get(idf) != it["record_id"]:
            fail(iw, "record_id doesn't match the body")
        gv = gate_view(it["record_type"], body)
        if gv["stored_at"] != it["stored_at"]:
            fail(iw, "stored_at doesn't match the body")
        if not readable(gv, gate_run):
            fail(iw, "item fails the time gate at as_of: the read must answer NOT_AVAILABLE_AT_CUTOFF")
        read = dict(item_read)
        if it["record_type"] == "report":
            read |= {"producer": body["producer"]["name"], "root_run_id": body["run"]["root_run_id"]}
        if blind_locked(read, lock_run):
            fail(iw, "returned before the run's blind Receipt (RECORD_LOCKED_UNTIL_BLIND)")
        if it["record_type"] == "prediction" and body["hash"] != chain_hash(body["prev_hash"], body):
            fail(iw, "prediction hash doesn't match its bytes")
        rc = receipts.get(it["receipt_id"])
        if rc and (rc["record_id"] != it["record_id"] or (it["record_type"] == "prediction" and rc["hash"] != body["hash"])):
            fail(iw, "receipt_id names a Receipt for another record or hash")

# ------------------------------------------------------------------ digests: what a model reader actually sees
for name, (k, d) in docs.items():
    if k == "digest":
        src = reports.get(d["report_id"])
        if src is None:
            fail(name, "digest of a report not among the examples")
        elif src["schema_version"] != "1.0" and d["schema_version"] == "1.0":
            fail(name, "a Digest of a 1.1 Report is digest 1.1 and carries builder_version and the continuity line")
        elif build_digest(src, signals=d["signals"], schema_version=d["schema_version"]) != d:
            fail(name, "digest differs from build_digest(report)")
        if d["schema_version"] != "1.0" and d.get("builder_version") != BUILD_DIGEST_VERSION:
            fail(name, f"digest builder_version {d.get('builder_version')} isn't BUILD_DIGEST_VERSION {BUILD_DIGEST_VERSION}")
for rid, r in reports.items():
    for signals in ("shown", "hidden"):
        dg = build_digest(r, signals=signals)
        for e in schema_errors(strict[("digest", LATEST["digest"])], dg)[:3]:
            fail(report_files[rid], f"digest({signals}): {e.message[:160]}")
        if signals == "hidden" and (dg["view"] or any(t["impact"] or t["forecast"] or t["type"] == "forecast" for t in dg["top"])):
            fail(report_files[rid], "hidden-signals digest still shows a signal")
        if dg.get("builder_version") != BUILD_DIGEST_VERSION:
            fail(report_files[rid], "build_digest must stamp BUILD_DIGEST_VERSION")
        c = r.get("continuity")
        if dg["continuity"] != ({k: c[k] for k in ("pass", "pass_reason", "view_status", "change_size", "deep_age_hours", "new_items_seen")}
                                if c else None):
            fail(report_files[rid], f"digest({signals}) must carry the Report's continuity line")
for sid, s in snapshots.items():
    for seen in s["seen"]:
        if seen["digest_builder_version"] != BUILD_DIGEST_VERSION:
            notes.append(f"snapshot {sid[-6:]}: saw a Digest from builder {seen['digest_builder_version']}")

# ------------------------------------------------------------------ the model-facing schema
for version in sorted({v for (k, v) in SCHEMAS if k == "llm_output"}):
    template = schemas[("llm_output", version)]
    where = f"report/{version}/llm-output.schema.json"
    if '"x-' in json.dumps(template):
        fail(where, "non-standard x- keywords (Claude Code's validator rejects unknown keywords)")

    def bindings_ok(node, path="#"):
        if isinstance(node, dict):
            c = node.get("$comment")
            if isinstance(c, str) and c.startswith("enum-from-registry:"):
                if "$ref" in node or node.get("type") == "array" or "properties" in node:
                    fail(where, f"{path}: a registry binding must sit on a scalar node without $ref")
            for kk, vv in node.items():
                bindings_ok(vv, f"{path}/{kk}")
        elif isinstance(node, list):
            for n, vv in enumerate(node):
                bindings_ok(vv, f"{path}/{n}")

    bindings_ok(template)
for name, (k, doc) in docs.items():
    if k != "llm_output":
        continue
    template = schemas[("llm_output", vers[name])]
    try:
        rendered = render_llm_schema(template, reg, producers_reg.get("news") | {"name": "news", "categories": []}, 20)
    except KeyError as err:
        fail(name, f"can't render the model schema: registry list {err} is missing")
        continue
    if '"$comment": "enum-from-registry' in json.dumps(rendered):
        fail(name, "rendered schema still has registry bindings")
    for e in schema_errors(validator(rendered), doc)[:5]:
        e = deepest(e)
        fail(name, f"rendered schema: {'/'.join(map(str, e.absolute_path))}: {e.message[:160]}")
    bad = copy.deepcopy(doc)
    bad["findings"][0]["category"] = "geopolitics.made_up_code"
    if not schema_errors(validator(rendered), bad):
        fail(name, "rendered schema accepted a category that isn't in the registry")
    refs = {f["ref"] for f in doc["findings"]}
    for f in doc["findings"]:
        for d in f["derived_from"]:
            if d.startswith("f") and d not in refs:
                fail(name, f"{f['ref']} derives from unknown {d}")
    for ref in (doc["view"] or {}).get("driver_refs", []) + (doc["view"] or {}).get("counter_refs", []):
        if ref not in refs:
            fail(name, f"view cites unknown {ref}")
    new_refs = {n["ref"] for n in doc["new_evidence"]}
    for f in doc["findings"]:
        for e in f["evidence_refs"]:
            if e.startswith("n") and e not in new_refs:
                fail(name, f"{f['ref']} cites {e}, not in new_evidence")
    cont = doc.get("continuity")
    if cont:
        for w in cont["watch"]:
            for ref in w["refs"]:
                if ref.startswith("f") and ref not in refs:
                    fail(name, f"watch item cites unknown {ref}")
            if (w["ref"] is None) != (w["disposition"] == "new"):
                fail(name, "a new watch item has no handle; a carried, resolved or dropped one names its w-handle")
        for mutate, what in ((lambda w: w.update(test="world gold < 4000"), "a watch test written as a formula"),
                             (lambda w: w["test"].update(op="__import__('os')"), "an operator outside the fixed table"),
                             (lambda w: w["test"].update(threshold="1+1"), "a threshold that isn't a number")):
            if cont["watch"]:
                bad = copy.deepcopy(doc)
                mutate(bad["continuity"]["watch"][0])
                if not schema_errors(validator(rendered), bad):
                    fail(name, f"rendered schema accepted {what}")
        bad = copy.deepcopy(doc)
        bad["continuity"]["view_status"] = "sticky"
        if not schema_errors(validator(rendered), bad):
            fail(name, "rendered schema accepted a view_status that isn't in the registry")
        paired = reports.get(next((d["report_id"] for n2, (k2, d) in docs.items()
                                   if n2 == name.replace(".llm-output.json", ".report.json")), None))
        if paired and paired.get("continuity"):
            if [w["disposition"] for w in cont["watch"]] != [w["disposition"] for w in paired["continuity"]["watch"]]:
                fail(name, "watch dispositions differ from the Report built from this output")
            if cont["change_size"] != paired["continuity"]["change_size"]:
                fail(name, "change_size differs from the Report built from this output")
    if "case_opens" not in doc:
        continue
    # open cases (llm-output 1.2): the model's case arrays and the Report built from them
    for u in doc["case_updates"]:
        if u["reweight"] is not None and u["scenarios_from_today"] is not None:
            fail(name, f"{u['ref']}: at most one of reweight and scenarios_from_today (the wrapper checks this)")
    for o in doc["case_opens"]:
        if o["finding_ref"] not in refs:
            fail(name, f"a case opens on unknown {o['finding_ref']}")
    for what, mutate in (("a window on an update (the window is fixed at open)", lambda d: d["case_updates"][0].update(window_sessions=12)),
                         ("an update status that isn't in the registry", lambda d: d["case_updates"][0].update(status="reopened")),
                         ("a 25-session window", lambda d: d["case_opens"][0].update(window_sessions=25)),
                         ("a sixth case open", lambda d: d["case_opens"].extend([d["case_opens"][0]] * 5))):
        bad = copy.deepcopy(doc)
        try:
            mutate(bad)
        except IndexError:
            continue
        if not schema_errors(validator(rendered), bad):
            fail(name, f"rendered schema accepted {what}")
    paired = reports.get(next((d["report_id"] for n2, (k2, d) in docs.items()
                               if n2 == name.replace(".llm-output.json", ".report.json")), None))
    if paired is None:
        notes.append(f"{name}: its Report is not among examples")
        continue
    if paired["producer"]["kind"] != "agent" and (doc["case_opens"] or doc["case_updates"]):
        fail(name, "case_opens and case_updates are always empty for tools, the predictor and composites")
    refused = {p["field"] for p in paired["warnings"] if p["code"] in CASE_REFUSALS}
    acts = paired.get("case_actions") or []
    for arr, action in (("case_opens", "open"), ("case_updates", "update")):
        kept = [x for n_, x in enumerate(doc[arr]) if f"{arr}[{n_}]" not in refused]
        done = [a for a in acts if a["action"] == action]
        if len(kept) != len(done):
            fail(name, f"{len(kept)} {arr} kept (not refused in the Report's warnings), but the Report has {len(done)} {action} actions")
            continue
        for x, a in zip(kept, done):
            rec = store.get(a["record_id"])
            if rec is None:
                continue
            body = rec[1]
            if action == "open":
                try:
                    stored, _ = scenarios_from_model(x["scenarios"])
                except ValueError as err:
                    fail(name, f"case_opens entry for {a['label']}: {err} (the wrapper refuses it as invalid output)")
                    continue
                f_ix = [f["ref"] for f in doc["findings"]].index(x["finding_ref"]) if x["finding_ref"] in refs else None
                if (body["status_at_open"], body["window_sessions"], body["scenarios"], body["note"]) != (x["status"], x["window_sessions"], stored, x["note"]) \
                        or f_ix is None or paired["findings"][f_ix]["finding_id"] != body["opened_by"]["finding_id"]:
                    fail(name, f"case {a['label']} doesn't match the case_opens entry it was built from")
            else:
                prev_ = fold_case(cases[body["case_id"]], [e for e in events_of(body["case_id"]) if e["event_id"] != body["event_id"]],
                                  run_view(paired)) if body["case_id"] in cases else None
                want = None
                if x["reweight"] is not None and prev_:
                    try:
                        want, _ = reweight(prev_["scenarios"], x["reweight"])
                    except ValueError as err:
                        fail(name, f"{x['ref']}: {err} (the wrapper refuses it as invalid output)")
                if (body["status"], body["note"]) != (x["status"], x["note"]) or body["scenarios_from_today"] != x["scenarios_from_today"] \
                        or (x["reweight"] is None and x["scenarios_from_today"] is None and body["scenarios"] is not None) \
                        or (want is not None and body["scenarios"] != want):
                    fail(name, f"case event {a['record_id'][-6:]} doesn't match the case_updates entry it was built from")

# ------------------------------------------------------------------ the version promise
PROMISED = ("report", "request", "receipt", "records", "snapshot", "prediction", "lesson", "invalidation", "case", "case_event")
for name, (k, doc) in docs.items():
    if k not in PROMISED:
        continue
    v = vers[name]
    newer = copy.deepcopy(doc)
    newer["schema_version"] = "1.9"
    newer["field_added_in_1_9"] = {"anything": True}
    if k == "report":
        newer["status"] = "status_added_in_1_9"
        for f in newer["findings"]:
            f["another_new_field"] = "x"
            f["type"] = "type_added_in_1_9"
            f["title"] = f["title"] + " " + "x" * 400
        for m in newer["metrics"]:
            m["side"] = "side_added_in_1_9"
    if schema_errors(reader[(k, v)], newer):
        fail(name, f"a {v} reader can't read a 1.9 {k}: {schema_errors(reader[(k, v)], newer)[0].message[:120]}")
    if not schema_errors(strict[(k, v)], newer):
        fail(name, "the strict schema accepted unknown fields and values")
    future = copy.deepcopy(doc)
    future["schema_version"] = "2.0"
    if not schema_errors(reader[(k, v)], future):
        fail(name, f"a 1.x reader accepted a 2.0 {k} (majors must be refused)")
# 1.x readers read every 1.y: the 1.0 and 1.1 readers read every newer Report and Digest
for name, (k, doc) in docs.items():
    if k in ("report", "digest"):
        for older in sorted(v_ for (k_, v_) in SCHEMAS if k_ == k and tuple(map(int, v_.split("."))) < tuple(map(int, vers[name].split(".")))):
            for e in schema_errors(reader[(k, older)], doc)[:2]:
                fail(name, f"a {older} reader can't read this {vers[name]} {k}: {e.message[:120]}")

# ------------------------------------------------------------------ runtime rules on synthetic data (research 10 §10)
# These pin the behaviour of reference.py, so the future runtime has a tested spec. Each check names its test.
#
# TODO (runtime only, no contract to check yet):
#  - test 12: no session is resumed across root_run_id; autoMemoryEnabled is false at start; agent files with
#    `memory:` frontmatter are rejected (agent spec memory_scope is none or self: reference.MEMORY_SCOPES).
#  - test 13: scheduled-review Requests match the fixed template; text naming an open call's id or exit levels
#    raises LEAK_SUSPECTED.
#  - the pack's memory section (≤1,500 tokens, stage 2 only) obeys signals: checked here only through the
#    snapshot's seen[].signals.
#  - open cases (research 11): the stage-2 table's place in the pack (after the open calls and the account, outside
#    the memory section, about 400 tokens) and its pack bytes at packs/<hash>; the CASE_TEXT_LEAK retry loop; code's
#    void when the opening finding is superseded with reason correction; your void command (with E2, phase 5).


def gate(root, mode, as_of, stored_at, available_at=None):
    return {"root_run_id": root, "mode": mode, "as_of": as_of, "stored_at": stored_at, "available_at": available_at}


def synthetic(where, ok, msg):
    if not ok:
        fail(f"synthetic {where}", msg)


T = "2027-03-10T05:30:00Z"
LIVE = {"root_run_id": "run_live", "mode": "live", "as_of": T}
REPLAY = {"root_run_id": "run_replay", "mode": "replay", "as_of": T}
child_same_root = gate("run_live", "live", T, "2027-03-10T05:30:02Z")
later_cycle = gate("run_next", "live", "2027-03-11T05:30:00Z", "2027-03-11T05:31:00Z")
earlier_cycle = gate("run_prev", "live", "2027-03-09T05:30:00Z", "2027-03-09T05:31:00Z")
replay_child = gate("run_replay", "replay", T, "2027-06-01T12:00:00Z")
# test 1: a same-root child is readable; a later cycle's Report is refused by id; a replay reads its own children
synthetic("test 1", readable(child_same_root, LIVE), "a same-root child stored after the cutoff must be readable")
synthetic("test 1", gateway({"tool": "get_report", "record_type": "report", "producer": "news", "gate": later_cycle}, LIVE)
          == "NOT_AVAILABLE_AT_CUTOFF", "a later cycle's Report must be refused by id")
synthetic("test 1", readable(replay_child, REPLAY) and not readable(replay_child, LIVE),
          "a replay reads its own children; a live run never reads them")
synthetic("test 1", readable(earlier_cycle, REPLAY) and not readable(later_cycle, REPLAY),
          "a replay reads live records stored by its cutoff, and nothing stored after it")
synthetic("test 1", not readable(gate("run_live", "live", "2027-03-11T05:30:00Z", "2027-03-11T05:30:05Z"), LIVE),
          "a same-root record with a later as_of must not be readable")
synthetic("test 1", readable(gate("run_other", "live", "2027-03-09T05:30:00Z", T), LIVE)
          and not readable(gate("run_other", "live", "2027-03-09T05:30:00Z", "2027-03-10T05:30:01Z"), LIVE),
          "stored_at = T must be readable, and T + 1 s must not")
synthetic("test 1", not readable(gate_view("report", {"run": {"root_run_id": "run_old", "mode": "live"}, "as_of": "2027-03-09T05:30:00Z",
                                                       "created_at": "2027-03-10T06:00:00Z"}), LIVE),
          "a 1.0 Report (no stored_at) must count from created_at, not as_of")
if "p1-predictor.report.json" in docs and "p1-prices.report.json" in docs and "p1-news-failed.report.json" in docs:
    pred = docs["p1-predictor.report.json"][1]
    synthetic("test 1", readable(gate_view("report", docs["p1-prices.report.json"][1]), run_view(pred)),
              "p1-predictor must read its child p1-prices (stored a second after the cutoff)")
    synthetic("test 1", not readable(gate_view("report", docs["p1-news-failed.report.json"][1]), run_view(pred)),
              "p1-predictor must not read the next day's p1-news-failed")
# test 2: a live run's read set is unchanged whether or not a replay or test ran first
live_store = [child_same_root, later_cycle, earlier_cycle] + [gate_view(*rec) for rec in store.values()]
noise = [replay_child, gate("run_test", "test", "2027-03-01T00:00:00Z", "2027-03-01T00:00:05Z"),
         gate("run_replay2", "replay", "2027-03-05T00:00:00Z", "2027-03-05T00:00:09Z")]
for run_ in [LIVE] + [run_view(r) for r in reports.values() if r["run"]["mode"] == "live"]:
    before = [i for i, x in enumerate(live_store) if readable(x, run_)]
    after = [i for i, x in enumerate(live_store + noise) if readable(x, run_)]
    synthetic("test 2", before == after, f"a live run at {run_['as_of']} reads a replay or test record")
# test 3: a backfilled row with available_at < T < stored_at is invisible at T (only a backfill study may use available_at)
backfilled = gate("run_backfill", "backfill", "2027-03-08T00:00:00Z", "2027-03-20T00:00:00Z", available_at="2027-03-08T00:00:00Z")
late_live = gate("run_late", "live", "2027-03-08T00:00:00Z", "2027-03-20T00:00:00Z", available_at="2027-03-08T00:00:00Z")
synthetic("test 3", not readable(backfilled, LIVE) and not readable(late_live, LIVE),
          "a row stored after T must be invisible at T, whatever its available_at")
synthetic("test 3", readable(backfilled, {"root_run_id": "run_study", "mode": "backfill", "as_of": T}),
          "a study labelled backfill may gate on available_at")
# test 4: a score at T is unchanged when later outcomes are added
def outcome(i, target_as_of, result, stored_at):
    return {"outcome_id": f"out_{i}", "target_as_of": target_as_of, "result": result,
            "run": {"run_id": None, "root_run_id": None, "mode": "live"}, "stored_at": stored_at}


known = [outcome(i, f"2026-{m:02d}-03T05:30:00Z", res, f"2026-{m:02d}-20T05:30:00Z")
         for i, (m, res) in enumerate([(4, "came_true"), (5, "false"), (6, "came_true"), (7, "came_true"), (8, "false")])]
later = [outcome(9, "2027-03-01T05:30:00Z", "false", "2027-03-15T05:30:00Z"),
         outcome(10, "2027-03-05T05:30:00Z", "came_true", "2027-03-19T05:30:00Z")]
synthetic("test 4", record(known, LIVE) == record(known + later, LIVE), "the score at T changed when later outcomes were added")
synthetic("test 4", record(known + later, dict(LIVE, as_of="2027-04-01T00:00:00Z"))["n"] == len(known) + len(later),
          "later outcomes must count once they are stored")
# test 5: stage 1 reads no open decision, account, case or other-run predictor record; the blind Receipt comes before reveal
R5 = {"root_run_id": "run_cycle", "mode": "live", "as_of": T}
locked_reads = [{"tool": "get_prediction", "record_type": "prediction", "status": "open"},
                {"tool": "get_prediction", "record_type": "snapshot", "status": "open"},
                {"tool": "account", "record_type": "account"}, {"tool": "positions", "record_type": "position"},
                {"tool": "exits", "record_type": "exit"}, {"tool": "store_as_of", "record_type": "case"},
                {"tool": "store_as_of", "record_type": "case_event"},
                {"tool": "open_items"}, {"tool": "remaining_move_after_costs"},
                {"tool": "get_report", "record_type": "report", "producer": "predictor", "root_run_id": "run_other"},
                {"tool": "ask", "record_type": "digest", "producer": "predictor", "root_run_id": "run_other"},
                {"tool": "ask", "producer": "memory_analyst"}]
open_reads = [{"tool": "ask", "record_type": "digest", "producer": "news", "root_run_id": "run_cycle"},
              {"tool": "prices"}, {"tool": "get_prediction", "record_type": "prediction", "status": "resolved"},
              {"tool": "get_report", "record_type": "report", "producer": "predictor", "root_run_id": "run_cycle"}]
for rd in locked_reads:
    synthetic("test 5", gateway(rd, R5 | {"blind_receipt_id": None}) == "RECORD_LOCKED_UNTIL_BLIND", f"stage 1 must not read {rd}")
    synthetic("test 5", gateway(rd, R5 | {"blind_receipt_id": "rcp_x"}) is None, f"stage 2 may read {rd}")
for rd in open_reads:
    synthetic("test 5", gateway(rd, R5 | {"blind_receipt_id": None}) is None, f"stage 1 may read {rd}")
# research 11 test 8: a specialist reads its own cases through last_run; every other case read stays locked (as applied, §6)
synthetic("test 5", gateway({"tool": "last_run", "record_type": "case", "reader": "news"}, R5 | {"blind_receipt_id": None}) is None,
          "a specialist reads its own open cases through last_run before the orchestrator's blind view")
synthetic("test 5", gateway({"tool": "get_prediction", "record_type": "prediction", "status": "open", "reader": "news"},
                            R5 | {"blind_receipt_id": None}) == "RECORD_LOCKED_UNTIL_BLIND",
          "the case exemption must not open other locked reads: an open call stays locked")
for rd in ({"tool": "open_items", "record_type": "case", "reader": "news"},
           {"tool": "remaining_move_after_costs", "record_type": "case", "reader": "news"},
           {"tool": "store_as_of", "record_type": "case_event", "reader": "market_voices"},
           {"tool": "store_as_of", "record_type": "case", "reader": "memory_analyst"}):
    synthetic("test 5", gateway(rd, R5 | {"blind_receipt_id": None}) == "RECORD_LOCKED_UNTIL_BLIND",
              f"only last_run returns a specialist its own cases before the blind view; {rd} stays locked")
synthetic("test 5", gateway({"tool": "get_prediction", "record_type": "prediction", "status": "open", "gate": later_cycle},
                            R5 | {"blind_receipt_id": None}) == "NOT_AVAILABLE_AT_CUTOFF",
          "the gate must answer before the blind lock (a lock answer would reveal that a later record exists)")
good_log = [{"seq": 1, "type": "tool_call", "read": open_reads[0], "answer": "ok"},
            {"seq": 2, "type": "tool_call", "read": locked_reads[0], "answer": "RECORD_LOCKED_UNTIL_BLIND"},
            {"seq": 3, "type": "tool_call", "write": {"tool": "write_opinion", "stage": "blind"}},
            {"seq": 4, "type": "blind_view", "receipt_id": "rcp_blind"},
            {"seq": 5, "type": "reveal"},
            {"seq": 6, "type": "tool_call", "read": locked_reads[0], "answer": "ok"},
            {"seq": 7, "type": "tool_call", "read": locked_reads[-1], "answer": "ok"},
            {"seq": 8, "type": "tool_call", "write": {"tool": "write_opinion", "stage": "final"}}]
synthetic("test 5", stage_problems(good_log, R5) == [], f"a correct run log was flagged: {stage_problems(good_log, R5)}")
for what, log, expect in (
        ("an open call answered in stage 1", [dict(e, answer="ok") if e["seq"] == 2 else e for e in good_log],
         "the gateway must answer RECORD_LOCKED_UNTIL_BLIND"),
        ("reveal before the blind view", [dict(e, seq=5) if e["type"] == "blind_view" else dict(e, seq=4) if e["type"] == "reveal" else e
                                          for e in good_log], "reveal before the blind view"),
        ("final opinion before the reveal", [dict(e, seq=4.5) if e.get("write", {}).get("stage") == "final" else e for e in good_log],
         "final opinion before the reveal"),
        ("a blind view without its Receipt", [dict(e, receipt_id=None) if e["type"] == "blind_view" else e for e in good_log],
         "blind_view without its Receipt"),
        ("a blind opinion after the reveal", good_log + [{"seq": 9, "type": "tool_call", "write": {"tool": "write_opinion", "stage": "blind"}}],
         "blind opinion after the reveal")):
    found = stage_problems(sorted(log, key=lambda e: e["seq"]), R5)
    synthetic("test 5", any(expect in m for m in found), f"the stage check missed {what} (it said {found})")
# test 7: post-mortem step 1 reads nothing stored after written_at; its Receipt comes before any outcome read
WRITTEN = "2027-02-10T05:47:30Z"
PM = {"root_run_id": "run_postmortem", "mode": "live", "as_of": WRITTEN}
decision_g = gate("run_cycle10", "live", "2027-02-10T05:42:00Z", WRITTEN)
next_day_g = gate("run_cycle11", "live", "2027-02-11T05:30:00Z", "2027-02-11T05:44:11Z")
outcome_g = gate(None, "live", "2027-02-22T09:10:00Z", "2027-02-22T09:10:00Z")
pm_log = [{"seq": 1, "type": "tool_call", "read": {"tool": "get_prediction", "record_type": "prediction", "gate": decision_g}, "answer": "ok"},
          {"seq": 2, "type": "tool_call", "read": {"tool": "get_report", "record_type": "report", "gate": next_day_g}, "answer": "NOT_AVAILABLE_AT_CUTOFF"},
          {"seq": 3, "type": "note_stored", "receipt_id": "rcp_note"},
          {"seq": 4, "type": "tool_call", "read": {"tool": "get_prediction", "record_type": "outcome"}, "answer": "ok"}]
synthetic("test 7", not readable(outcome_g, PM), "the outcome must be hidden from step 1 by the time gate itself")
synthetic("test 7", step1_problems(pm_log, PM, WRITTEN) == [], f"a correct step 1 was flagged: {step1_problems(pm_log, PM, WRITTEN)}")
for what, log, run_ in (("a read past written_at", [dict(e, answer="ok") if e["seq"] == 2 else e for e in pm_log], PM),
                        ("an outcome read before the note's Receipt", [dict(e, seq=5) if e["seq"] == 3 else e for e in pm_log], PM),
                        ("step 1 run after written_at", pm_log, dict(PM, as_of="2027-02-23T00:00:00Z"))):
    synthetic("test 7", step1_problems(sorted(log, key=lambda e: e["seq"]), run_, WRITTEN) != [], f"step 1 check missed {what}")
# n_ind (research 10 §7, DESIGN §5): overlapping daily calls in one 12-session block count once; Sundays are not sessions
synthetic("n_ind", count_independent(["2027-03-01T05:30:00Z", "2027-03-03T05:30:00Z", "2027-03-13T05:30:00Z", "2027-03-15T05:30:00Z"]) == 2,
          "four calls over two 12-session blocks must give n_ind 2")
synthetic("n_ind", session_index("2027-03-07T05:30:00Z") == session_index("2027-03-06T05:30:00Z")
          and session_index("2027-03-08T05:30:00Z") == session_index("2027-03-06T05:30:00Z") + 1,
          "a Sunday is not a session: it counts with Saturday, and Monday is the next session")
six = [outcome(20 + i, t, "came_true" if i % 2 else "false", "2027-02-01T00:00:00Z")
       for i, t in enumerate(["2026-11-02T05:42:00Z", "2026-11-04T05:42:00Z", "2026-11-23T05:42:00Z",
                              "2026-11-25T05:42:00Z", "2026-12-07T05:42:00Z", "2026-12-09T05:42:00Z"])]
synthetic("n_ind", (record(six, LIVE)["n"], record(six, LIVE)["n_ind"], record(six, LIVE)["raw"]) == (6, 3, "0.5000"),
          f"six calls in three blocks must give n 6, n_ind 3, raw 0.5000 (got {record(six, LIVE)})")
# deep passes (research 10 §5): 3 surface passes marked minor or major since the last deep pass, or one major, make the next pass deep
surf = lambda size: {"pass": "surface", "change_size": size}  # noqa: E731
deep_c = {"pass": "deep", "change_size": None}
synthetic("deep pass", deep_pass_due([surf("minor"), surf("none"), surf("minor"), surf("minor"), deep_c]) is True,
          "3 minor surface passes since the last deep pass must make a deep pass due")
synthetic("deep pass", deep_pass_due([surf("minor"), surf("minor"), deep_c, surf("minor")]) is False,
          "2 minor surface passes since the last deep pass must not")
synthetic("deep pass", deep_pass_due([surf("major"), deep_c]) is True and deep_pass_due([surf("none"), surf("major"), None]) is True,
          "one major must make a deep pass due")
synthetic("deep pass", deep_pass_due([surf("none"), None]) is False and deep_pass_due([surf("minor")]) is None,
          "a Report before 1.1 counts as a deep pass; a chain that ends early is unknown")
# lessons in force: an invalidation readable at the cutoff withdraws its lesson (research 10 test 7 of §10)
for lid, l in lessons.items():
    for inv in (i for i in invalidations.values() if i["target_id"] == lid):
        before = {"root_run_id": "run_x", "mode": "live", "as_of": max(l["stored_at"], l["valid_from"])}
        after = {"root_run_id": "run_x", "mode": "live", "as_of": inv["stored_at"]}
        if utc(after["as_of"]) < utc(l["valid_until"]):
            synthetic("lessons", lid in lessons_in_force(lessons.values(), invalidations.values(), before)
                      and lid not in lessons_in_force(lessons.values(), invalidations.values(), after),
                      f"invalidation {inv['invalidation_id'][-6:]} must withdraw lesson {lid[-6:]} from its stored_at on")
# test 11: watch tests are data, evaluated with a fixed table; no string is ever evaluated
level = {"series": "gold.pk.rwp.tt_bar.tola_24k", "side": "sell", "measure": "level", "window": None, "op": "gt", "threshold": "432000"}
pct = {"series": "gold.world.spot.usd_oz", "side": "spot", "measure": "pct_change", "window": 2, "op": "lt", "threshold": "-1.5"}
synthetic("test 11", watch_test_tripped(level, "432000.0001") is True and watch_test_tripped(level, "432000") is False,
          "level test evaluated wrongly")
synthetic("test 11", watch_test_tripped(pct, "4000", "4100") is True and watch_test_tripped(pct, "4090", "4100") is False
          and watch_test_tripped(pct, "4000") is None, "pct_change test evaluated wrongly")
for bad in (level | {"op": "__import__('os').system('true')"}, level | {"threshold": "1+1"}, level | {"threshold": 432000},
            level | {"measure": "expr"}, {"expr": "price > 432000"}):
    try:
        watch_test_tripped(bad, "1")
        synthetic("test 11", False, f"a malformed test was evaluated: {bad}")
    except ValueError:
        pass
watch_schema = copy.deepcopy(schemas[("report", "1.1")]["definitions"]["watch_test"]) | {"definitions": schemas[("report", "1.1")]["definitions"]}
wv = validator(watch_schema)
synthetic("test 11", not schema_errors(wv, level) and not schema_errors(wv, pct), "valid watch tests rejected by the schema")
for bad in ("price > 432000", level | {"op": ">"}, level | {"threshold": "1e9"}, level | {"window": 3}, pct | {"window": None}, level | {"code": "x"}):
    synthetic("test 11", bool(schema_errors(wv, bad)), f"the schema accepted a malformed watch test: {bad}")
# ------------------------------------------------------------------ open cases on synthetic data (research 11 §10, tests 1-12)
# The GEO-17 story of the pipeline walkthrough (opened by News on Day 1, 29 Oct 2026; 9 Nov a holiday) and GEO-21 of the
# examples. Each check names its test in research 11 §10.
OPEN17 = "2026-10-29T17:20:00Z"
DAY3 = "2026-10-31T05:30:00Z"
HOL17 = {"2026-11-09"}
GEO17_SCEN = [{"label": "disruption", "probability": 0.2, "move_low_pct": "4.0000", "move_high_pct": "7.0000"},
              {"label": "contained", "probability": 0.6, "move_low_pct": "1.5000", "move_high_pct": "3.5000"},
              {"label": "de-escalation", "probability": 0.2, "move_low_pct": "-1.5000", "move_high_pct": "0.5000"}]
W17 = [{"label": "disruption", "probability": 0.1}, {"label": "contained", "probability": 0.7}, {"label": "de-escalation", "probability": 0.2}]
OBS = lambda oid, name, side, value, observed, stored, mode="live": {  # noqa: E731
    "observation_id": oid, "name": name, "side": side, "value": value, "observed_at": observed,
    "run": {"run_id": None, "root_run_id": None, "mode": mode}, "stored_at": stored}
TTS, WSP = (CASE_SERIES["name"], CASE_SERIES["side"]), (WORLD_SERIES["name"], WORLD_SERIES["side"])
case17 = {"case_id": "cas_SYNTHETIC17", "label": "GEO-17", "category": "geopolitics.conflict", "as_of": OPEN17,
          "stored_at": "2026-10-29T17:35:00Z", "run": {"run_id": "run_day1", "root_run_id": "run_day1", "mode": "live"},
          "opened_by": {"producer": "news"}, "series": dict(CASE_SERIES), "status_at_open": "developing",
          "anchor": [{"role": "reference", "name": TTS[0], "side": TTS[1], "value": "422690.0000", "observation_id": "obs_tt_day1"},
                     {"role": "world", "name": WSP[0], "side": WSP[1], "value": "4022.2500", "observation_id": "obs_w_day1"}],
          "scenarios": GEO17_SCEN, "expected_move_pct": expected_move(GEO17_SCEN), "window_sessions": 12,
          "deadline_at": case_deadline(OPEN17, 12, HOL17), "prior": {"move_at_window_pct": "0.9000"}}


def cev(n, kind, stored, as_of=None, status=None, scenarios=None, by="producer", root="run_x"):
    return {"event_id": f"cev_{n}", "case_id": case17["case_id"], "kind": kind, "by": {"kind": by},
            "run": {"run_id": None, "root_run_id": root if by == "producer" else None, "mode": "live"},
            "as_of": as_of or stored, "stored_at": stored, "status": status, "scenarios": scenarios,
            "expected_move_pct": expected_move(scenarios) if scenarios else None}


def at(as_of, root="run_reader"):
    return {"root_run_id": root, "mode": "live", "as_of": as_of}


fading = cev(1, "update", "2026-10-31T05:40:00Z", DAY3, "fading", reweight(GEO17_SCEN, W17)[0], root="run_day3")
# test 1: the expected move is computed by code
synthetic("case test 1", expected_move(GEO17_SCEN) == "2.5000", f"GEO-17's scenarios must give 2.5000, not {expected_move(GEO17_SCEN)}")
renorm, warned_ = scenarios_from_model([dict(x, probability=p_) for x, p_ in zip(GEO17_SCEN, (0.2, 0.6, 0.19))])
synthetic("case test 1", warned_ == ["PROBABILITIES_RENORMALISED"] and abs(sum(x["probability"] for x in renorm) - 1) <= 0.001,
          "probabilities within 0.02 of 1 are rescaled, with PROBABILITIES_RENORMALISED")
for bad_s in ([dict(x, probability=0.1) for x in GEO17_SCEN], [GEO17_SCEN[0], dict(GEO17_SCEN[1], move_low_pct="4", move_high_pct="3")],
              [GEO17_SCEN[0], dict(GEO17_SCEN[1], label="disruption")], GEO17_SCEN[:1]):
    try:
        scenarios_from_model(bad_s)
        synthetic("case test 1", False, f"invalid scenarios were accepted: {bad_s}")
    except ValueError:
        pass
for total_, ok_ in ((0.98, True), (1.02, True), (0.97, False), (1.03, False)):
    sc_ = [dict(GEO17_SCEN[0], probability=0.2), dict(GEO17_SCEN[1], probability=round(total_ - 0.4, 2)), dict(GEO17_SCEN[2], probability=0.2)]
    for what_, fn_ in (("an open", lambda: scenarios_from_model(sc_)),
                       ("a reweight", lambda: reweight(GEO17_SCEN, [{"label": x["label"], "probability": x["probability"]} for x in sc_])),
                       ("a restatement", lambda: restate_from_today(sc_, "422690", "431250"))):
        try:
            out_, warn_ = fn_()
            synthetic("case test 1", ok_ and warn_ == ["PROBABILITIES_RENORMALISED"] and abs(sum(x["probability"] for x in out_) - 1) <= 0.001,
                      f"{what_} with probabilities summing to {total_} must be {'rescaled' if ok_ else 'refused'}")
        except ValueError:
            synthetic("case test 1", not ok_, f"{what_} with probabilities summing to {total_} must be rescaled, not refused")
# test 2: the deadline counts holidays, is stored once and never moves
synthetic("case test 2", case17["deadline_at"] == "2026-11-13T19:00:00Z",
          f"12 sessions after 29 Oct with 9 Nov a holiday end on 13 Nov, not {case17['deadline_at']}")
synthetic("case test 2", case_deadline("2027-02-13T05:30:00Z", 10) == "2027-02-25T19:00:00Z", "GEO-21's deadline must be 25 Feb 19:00Z")
later_hol = case_deadline(OPEN17, 12, HOL17 | {"2026-11-12"})
synthetic("case test 2", later_hol != case17["deadline_at"]
          and fold_case(case17, [], at("2026-11-13T19:00:00Z"))["closed_reason"] == "deadline_passed",
          "a holiday added later must not move a stored deadline: the fold reads the stored deadline_at")
synthetic("case test 2", sessions_between("2026-10-31T05:30:00Z", "2026-11-02T05:30:00Z") == 1
          and sessions_between(OPEN17, DAY3) == 2 and sessions_between("2026-11-06T05:30:00Z", "2026-11-10T05:30:00Z", HOL17) == 2,
          "sessions are Monday to Saturday, minus the calendar's holidays")
for bad_w in (0, 25):
    try:
        case_deadline(OPEN17, bad_w)
        synthetic("case test 2", False, f"a window of {bad_w} sessions was accepted")
    except ValueError:
        pass
# test 3: the fold
synthetic("case test 3", fold_case(case17, [fading], at(DAY3))["expected_move_pct"] == "2.5000"
          and fold_case(case17, [fading], at("2026-10-31T05:40:00Z"))["expected_move_pct"] == "2.2000"
          and fold_case(case17, [fading], at(DAY3, root="run_day3"))["status"] == "fading",
          "an event stored after the cutoff is invisible (its own cycle reads it by the same-root rule)")
st17 = fold_case(case17, [fading], at("2026-11-14T05:30:00Z"))
synthetic("case test 3", (st17["open"], st17["closed_reason"], st17["status"]) == (False, "deadline_passed", "fading"),
          f"a passed deadline must close the case: {st17}")
resolved = cev(2, "update", "2026-11-02T05:40:00Z", status="resolved")
after_close = cev(3, "update", "2026-11-03T05:40:00Z", status="escalating", scenarios=GEO17_SCEN)
st17 = fold_case(case17, [fading, resolved, after_close], at("2026-11-04T05:30:00Z"))
synthetic("case test 3", (st17["closed_reason"], st17["status"], st17["problems"], st17["expected_move_pct"])
          == ("resolved", "resolved", ["CASE_CLOSED"], "2.2000"), f"an update after a close must give CASE_CLOSED and not apply: {st17}")
late = cev(4, "update", "2026-11-14T05:40:00Z", "2026-11-14T05:30:00Z", status="fading")
synthetic("case test 3", fold_case(case17, [late], at("2026-11-12T05:30:00Z", root="run_x"))["problems"] == []
          and "CASE_CLOSED" in fold_case(case17, [late], at("2026-11-15T05:30:00Z"))["problems"],
          "an update at or after the deadline is refused (CASE_CLOSED)")
for odd in (cev(5, "reopen", "2026-11-02T05:40:00Z"), cev(6, "update", "2026-11-02T05:40:00Z", status="paused")):
    st17 = fold_case(case17, [fading, odd, after_close], at("2026-11-04T05:30:00Z"))
    synthetic("case test 3", (st17["open"], st17["closed_reason"], st17["problems"]) == (False, "unreadable_event", ["UNKNOWN_VALUE"])
              and case_record_status(st17) is None, f"an unknown kind or status must stop the fold, failing closed: {st17}")
voided = cev(7, "void", "2026-11-03T08:00:00Z", by="code")
synthetic("case test 3", fold_case(case17, [fading, voided], at("2026-11-04T05:30:00Z"))["closed_reason"] == "void"
          and case_record_status(fold_case(case17, [fading, voided], at("2026-11-04T05:30:00Z"))) == "void"
          and case_record_status(fold_case(case17, [fading], at("2026-11-14T05:30:00Z"))) == "resolved"
          and case_record_status(fold_case(case17, [fading], at(DAY3))) == "open", "records@1 status of a case must follow its fold")
# test 4: move_since, from stored observations through the gate
obs17 = [OBS("obs_tt_day3", *TTS, "431250.0000", "2026-10-31T05:26:00Z", "2026-10-31T05:26:30Z"),
         OBS("obs_w_day3", *WSP, "4105.6000", "2026-10-30T20:58:00Z", "2026-10-30T21:00:00Z"),
         OBS("obs_tt_later", *TTS, "445000.0000", "2026-10-31T05:31:00Z", "2026-10-31T05:31:30Z"),
         OBS("obs_tt_replay", *TTS, "400000.0000", "2026-10-31T05:20:00Z", "2026-10-31T05:20:30Z", mode="replay")]
ms = move_since(case17["anchor"], case17["as_of"], obs17, at(DAY3), HOL17, 12)
synthetic("case test 4", (ms["world_pct"], ms["local_pct"], ms["sessions_used"], ms["window_used_pct"]) == ("2.0722", "2.0251", 2, "16.6667")
          and ms["observation_ids"] == ["obs_tt_day1", "obs_tt_day3", "obs_w_day1", "obs_w_day3"],
          f"move_since must give GEO-17's Day 3 numbers from the observations readable at the cutoff: {ms}")
ms = move_since(case17["anchor"], case17["as_of"], obs17[:1], at(DAY3), HOL17, 12)
synthetic("case test 4", ms["world_pct"] is None and ms["local_pct"] == "2.0251", f"a missing price must give null, never 0: {ms}")
# the stage-2 open-cases table (research 11 §5): facts only, status only when signals are shown, at most 8 rows
tbl = open_cases_table([case17], [fading], obs17, at(DAY3, root="run_day3"), HOL17)
synthetic("case table", tbl["rows"] == ["GEO-17 · opened 29 Oct · news · fading · 2 of 12 sessions · world +2.07% · TT +2.03%"]
          and tbl["more"] == 0 and tbl["read_ids"] == ["cas_SYNTHETIC17", "cev_1", "obs_tt_day1", "obs_tt_day3", "obs_w_day1", "obs_w_day3"],
          f"GEO-17's Day 3 row, with every cas_, cev_ and obs_ id behind it logged: {tbl}")
synthetic("case table", open_cases_table([case17], [fading], obs17, at(DAY3, root="run_day3"), HOL17, signals="hidden")["rows"]
          == ["GEO-17 · opened 29 Oct · news · 2 of 12 sessions · world +2.07% · TT +2.03%"], "with signals hidden the table shows no status")
many = [dict(case17, case_id=f"cas_{n:02d}", label=f"GEO-{30 + n}", deadline_at=case_deadline(OPEN17, 12 - n, HOL17)) for n in range(10)]
closed = dict(case17, case_id="cas_closed", label="GEO-99", deadline_at=case_deadline(OPEN17, 2, HOL17))
tbl = open_cases_table(many + [closed], [dict(voided, case_id="cas_closed", as_of="2026-10-30T08:00:00Z", stored_at="2026-10-30T08:00:00Z")],
                       obs17, at(DAY3), HOL17)
synthetic("case table", len(tbl["rows"]) == 8 and tbl["more"] == 2 and tbl["rows"][0].startswith("GEO-39 ")
          and not any(r_.startswith("GEO-99") for r_ in tbl["rows"]),
          "the table lists open cases by deadline, at most 8 rows, then 'and N more'; a closed case leaves it")
# test 5: the remaining move after costs, every pinned value
want17 = {"move.since.world_pct": "2.0722", "move.since.local_pct": "2.0251", "move.since.sessions_used": "2",
          "move.since.window_used_pct": "16.6667", "move.expected_pct": "2.2000", "move.share_done_pct": "92.0511",
          "move.remaining_pct": "0.1714", "move.round_trip_cost_pct": "0.7420", "move.remaining_net_pct": "-0.5706"}
got17 = remaining_move("4022.25", "4105.60", "422690", "431250", 2, 12, fold_case(case17, [fading], at("2026-10-31T05:41:00Z"))["expected_move_pct"],
                       _round_trip_cost(1, 1, "431250", "430050"))
synthetic("case test 5", got17 == want17, f"GEO-17 Day 3: {got17}")
want21 = {"move.since.world_pct": "2.0621", "move.since.local_pct": "2.0111", "move.since.sessions_used": "1",
          "move.since.window_used_pct": "10.0000", "move.expected_pct": "2.2000", "move.share_done_pct": "91.4134",
          "move.remaining_pct": "0.1852", "move.round_trip_cost_pct": "0.7251", "move.remaining_net_pct": "-0.5400"}
got21 = remaining_move("4151.20", "4236.80", "432600", "441300", 1, 10, "2.2000", _round_trip_cost(1, 1, "441300", "440100"))
synthetic("case test 5", got21 == want21, f"GEO-21, 15 Feb: {got21}")
synthetic("case test 5", round_trip_cost_pct(1, 1, "431250", "430050") == "0.7420" and round_trip_cost_pct(1, 1, "441300", "440100") == "0.7251"
          and round_trip_cost_pct(2, 1, "432000", "430800") == "0.5093", "round_trip_cost_pct: (bars × 2,000 + size × spread) ÷ (size × sell)")
call = predictions.get("prd_01MEEWGPAGZFES3MWWFGG2GTFK") or {"expected_net_return_pct": "0.90", "size": {"tola": "2", "bars": ["2-tola bar"]},
                                                             "market_conditions": [], "exit_rules": {"deadline_sessions": 12}}
e_call = prediction_expected_move(call, "432000", "430800")
synthetic("case test 5", remaining_move(None, None, None, None, 0, 12, e_call, None)["move.expected_pct"] == "1.4093",
          f"p3-decision (one 2-tola bar filled at 432,000, spread 1,200) must give E = 1.4093, not {e_call}")
anchor_call = prediction_anchor(call, {"value": "432000.0000", "observed_at": "2027-02-10T06:10:00Z", "observation_id": "obs_fill"})
synthetic("case test 5", anchor_call[0]["value"] == "432000.0000" and (prediction_anchor(call)[0]["value"] in (None, "431500.0000")),
          "a call's anchor is the TT-bar sell at the fill if it filled, else the one in its market_conditions")
partial = remaining_move("4022.25", None, "422690", None, 2, 12, "0", "0.7420")
synthetic("case test 5", partial["move.since.world_pct"] is None and partial["move.remaining_net_pct"] is None
          and remaining_move("1", "1", "1", "1", 0, 12, "0", "0")["move.share_done_pct"] is None,
          "missing prices give null metrics (never 0), and share_done is null when the expected move is 0")
# test 6: an update from today's price is converted to from-open terms; a reweight keeps the ranges byte-identical
conv = to_open_terms([{"label": "x", "probability": 1, "move_low_pct": "0.5", "move_high_pct": "1.0"}], "422690", "431250")
synthetic("case test 6", (conv[0]["move_low_pct"], conv[0]["move_high_pct"]) == ("2.5353", "3.0454"),
          f"+0.5 to +1.0 from today on GEO-17's Day 3 must be 2.5353 to 3.0454 from open, not {conv}")
synthetic("case test 6", [(x["move_low_pct"], x["move_high_pct"]) for x in fading["scenarios"]]
          == [(x["move_low_pct"], x["move_high_pct"]) for x in GEO17_SCEN], "a reweight must leave the ranges byte-identical")
try:
    reweight(GEO17_SCEN, W17[:2] + [{"label": "ceasefire", "probability": 0.2}])
    synthetic("case test 6", False, "a reweight with a new label was accepted")
except ValueError:
    pass
restated, _ = restate_from_today([{"label": "x", "probability": 0.5, "move_low_pct": "0.5", "move_high_pct": "1.0"},
                                  {"label": "y", "probability": 0.5, "move_low_pct": "-1", "move_high_pct": "0"}], "422690", "431250")
synthetic("case test 6", [(x["move_low_pct"], x["move_high_pct"]) for x in restated] == [("2.5353", "3.0454"), ("1.0049", "2.0251")],
          f"a restatement from today is stored in from-open terms: {restated}")
# test 7: size scoring (res.case.v1)
end_obs = obs17 + [OBS("obs_tt_1113", *TTS, "433000.0000", "2026-11-13T10:26:00Z", "2026-11-13T10:26:30Z")]
after_end = [OBS("obs_tt_1114", *TTS, "445000.0000", "2026-11-14T05:26:00Z", "2026-11-14T05:26:30Z"),
             OBS("obs_tt_1113b", *TTS, "460000.0000", "2026-11-13T12:00:00Z", "2026-11-16T09:00:00Z")]
T7 = at("2026-11-14T06:00:00Z")
o17 = case_size_error(case17, [fading], end_obs, T7, HOL17)
synthetic("case test 7", case_size_error(case17, [fading], end_obs, at("2026-11-12T19:00:00Z"), HOL17) is None,
          "one session before deadline_at no size outcome exists")
synthetic("case test 7", o17 and (o17["result"], o17["realised_pct"], o17["error_pct"], o17["baseline_pct"]) == ("scored", "2.4391", "-0.0609", "0.9000"),
          f"e = R_deadline − E_open from the last stored value by the deadline: {o17}")
synthetic("case test 7", case_size_error(case17, [fading], end_obs + after_end, T7, HOL17) == o17,
          "adding later prices (after the deadline, or stored after T) must not change the score at T")
synthetic("case test 7", case_size_error(case17, [fading, resolved], end_obs, T7, HOL17) == o17
          and case_size_error(case17, [], end_obs, T7, HOL17) == o17, "a revision or an early 'resolved' must not change e")
synthetic("case test 7", (case_size_error(case17, [fading], obs17[:2], T7, HOL17) or {}).get("result") == "unresolved",
          "no end value in the 3 sessions up to the deadline leaves the case unresolved")
late_obs = end_obs + [OBS("obs_tt_1113c", *TTS, "460000.0000", "2026-11-13T12:00:00Z", "2026-11-16T09:00:00Z")]
synthetic("case test 7", case_size_error(case17, [fading], late_obs, at("2026-11-20T00:00:00Z"), HOL17) == o17,
          "a price observed before the deadline but stored after it must not change the size outcome, whenever it is computed")
late_void = cev(8, "void", "2026-11-16T08:00:00Z", by="code")
synthetic("case test 7", case_size_error(case17, [fading, late_void], end_obs, at("2026-11-20T00:00:00Z"), HOL17) == o17,
          "an event stored after the deadline must not change the size outcome (the fold is read at the deadline)")
synthetic("case test 7", case_size_error(dict(case17, run=dict(case17["run"], mode="replay")), [fading], end_obs, T7, HOL17) is None,
          "only live cases are scored")
o_void = case_size_error(case17, [fading, voided], end_obs, T7, HOL17)
outs = [dict(o17, outcome_id="out_17", run={"run_id": None, "root_run_id": None, "mode": "live"}, stored_at="2026-11-14T06:00:00Z"),
        dict(o_void, target_id="cas_SYNTHETIC18", outcome_id="out_18", run={"run_id": None, "root_run_id": None, "mode": "live"},
             stored_at="2026-11-14T06:00:00Z"),
        dict(o17, target_id="cas_SYNTHETIC19", target_as_of="2026-12-01T05:30:00Z", realised_pct="1.0000", error_pct="-1.5000",
             outcome_id="out_19", run={"run_id": None, "root_run_id": None, "mode": "live"}, stored_at="2026-12-20T06:00:00Z")]
sc = case_scores(outs, at("2026-11-20T00:00:00Z"))
synthetic("case test 7", o_void["result"] == "void" and sc == case_scores(outs[:2], at("2026-11-20T00:00:00Z"))
          and (sc["news"]["n"], sc["news"]["n_ind"], sc["news"]["n_void"], sc["news"]["case_size_bias"], sc["news"]["case_size_skill"])
          == (1, 1, 1, "-0.0609", "0.9604"),
          f"a void case is counted, not scored; a later outcome doesn't change the score at T: {sc}")
sc = case_scores(outs, at("2027-01-01T00:00:00Z"))["news"]
synthetic("case test 7", (sc["n"], sc["n_ind"], sc["case_size_bias"], sc["case_size_skill"]) == (2, 2, "-0.7804", "0.0477"),
          f"case_size_bias = mean e, case_size_skill = 1 − Σ|e| ÷ Σ|R − b|: {sc}")
# test 9: who owns a case
cards = reg.producers["producers"]
synthetic("case test 9", case_owner("geopolitics.conflict", cards, {"news", "news.geopolitics"}) == "news.geopolitics"
          and case_owner("geopolitics.conflict", cards, {"news"}) == "news" and case_owner("other", cards, {"news"}) is None
          and case_owner("memory.review", cards, {"memory", "memory_analyst"}) is None
          and case_owner("geopolitics.conflict", cards, {"predictor", "remaining_move_after_costs"}) is None,
          "case_owner: the deepest active producer covering the category; nobody for other and memory.*")
# the writer's refusals (research 11 §1): each is a warning, and the Report is still stored
REP = {"producer": "news", "kind": "agent", "pass": "deep", "pass_reason": "watch_tripped", "thread": False, "as_of": DAY3}
open_st = {"open": True}
upd = lambda cs_, st_=None: {"case": cs_, "state": st_ or open_st}  # noqa: E731
others = [dict(case17, case_id=f"cas_{n}") for n in range(4)]
others_open = {x["case_id"]: open_st for x in others}
for what, rep_, opens, ups, before_, want in (
        ("a clean deep pass", REP, ["geopolitics.conflict"], [upd(case17)], {case17["case_id"]: open_st}, []),
        ("an open on a surface pass", REP | {"pass": "surface", "pass_reason": "no_trigger"}, ["geopolitics.conflict"], [], {},
         [("CASE_NOT_OWNED", "case_opens[0]", None)]),
        ("a writer that isn't the owner", REP | {"producer": "market_voices"}, [], [upd(case17)], {},
         [("CASE_NOT_OWNED", "case_updates[0]", case17["case_id"])]),
        ("case output on a blind audit", REP | {"pass_reason": "blind_audit"}, ["geopolitics"], [], {}, [("CASE_NOT_OWNED", "case_opens[0]", None)]),
        ("case output in a follow-up thread", REP | {"thread": True}, [], [upd(case17)], {}, [("CASE_NOT_OWNED", "case_updates[0]", case17["case_id"])]),
        ("case output from a tool", REP | {"kind": "tool"}, ["geopolitics"], [], {}, [("CASE_NOT_OWNED", "case_opens[0]", None)]),
        ("an update to a closed case", REP, [], [upd(case17, {"open": False})], {}, [("CASE_CLOSED", "case_updates[0]", case17["case_id"])]),
        ("a sixth open case", REP, ["geopolitics", "geopolitics.sanctions"], [upd(x) for x in others], others_open,
         [("CASE_LIMIT", "case_opens[1]", None)]),
        ("a deep pass that doesn't restate", REP, [], [], {case17["case_id"]: open_st}, [("CASE_NOT_RESTATED", "case_updates", case17["case_id"])])):
    got_ = case_refusals(rep_, opens, ups, before_, cards, {"news"})
    synthetic("case writer", got_ == want, f"{what}: expected {want}, got {got_}")
synthetic("case writer", case_refusals(REP, ["geopolitics"], [upd(x) for x in others] + [dict(upd(case17), status="resolved")],
                                       dict(others_open, **{case17["case_id"]: open_st}), cards, {"news"}) == [],
          "the case limit is counted after the same Report's updates (a resolved case frees a place)")
# test 10: the Digest hides the specialist's move under hidden signals (builder 1.2.0) and ignores case_actions
rm_reports = [r for r in reports.values() if r["producer"]["name"] == "remaining_move_after_costs" and r["request"]["params"].get("case_id")]
synthetic("case test 10", bool(rm_reports), "p3-remaining-move.report.json must be among the examples")
for r in rm_reports:
    hidden = {m["name"] for m in build_digest(r, signals="hidden")["metrics"]}
    shown = {m["name"] for m in build_digest(r, signals="shown")["metrics"]}
    synthetic("case test 10", not hidden & set(CASE_SIGNAL_METRICS) and set(REMAINING_MOVE_METRICS) - set(CASE_SIGNAL_METRICS) <= hidden
              and set(REMAINING_MOVE_METRICS) <= shown, f"{report_files[r['report_id']]}: hidden {sorted(hidden)}, shown {sorted(shown)}")
    as_call = copy.deepcopy(r)
    as_call["request"]["params"] = {"case_id": None, "prediction_id": "prd_01MEEWGPAGZFES3MWWFGG2GTFK"}
    synthetic("case test 10", set(REMAINING_MOVE_METRICS) <= {m["name"] for m in build_digest(as_call, signals="hidden")["metrics"]},
              "only a Report answering a case drops the specialist-class metrics")
for r in reports.values():
    if r.get("case_actions"):
        synthetic("case test 10", build_digest(r) == build_digest({k: x for k, x in r.items() if k != "case_actions"}),
                  "build_digest must ignore case_actions")
# test 11: model-written Report text never names a case
synthetic("case test 11", case_text_leak("GEO-21 expected +2.5%", case_prefixes)
          and case_text_leak("see cas_01MEPZ4QWNC0V7JZ0M9C9Q1R2S", case_prefixes) and case_text_leak("(MAC-3)", case_prefixes)
          and not case_text_leak("Talks collapse: TT-bar sell back above Rs 432,000", case_prefixes)
          and case_text_leak("GEO\u201121 is fading", case_prefixes) and case_text_leak("GEO\u201321 is fading", case_prefixes)
          and case_text_leak("GEO\u221221 is fading", case_prefixes)
          and not case_text_leak("GEOX-21, ageo-21 and GEO 21 aren't labels", case_prefixes),
          "case_text_leak must catch labels (with any hyphen or dash) and cas_/cev_ ids, and nothing else")
leaky = copy.deepcopy(next((r for r in reports.values() if r.get("case_actions")), {"summary": "", "findings": []}))
if leaky["findings"]:
    leaky["findings"][0]["statement"] = "GEO-21 expected +2.5%"
    synthetic("case test 11", any(case_text_leak(t, case_prefixes) for t in report_model_text(leaky)),
              "a finding saying 'GEO-21 expected +2.5%' must be refused (CASE_TEXT_LEAK)")
    for where_, put_ in (("an impact rationale", lambda d: d["findings"][0]["impact"].update(rationale="GEO-21 is fading.")),
                         ("a confidence basis", lambda d: d["findings"][0]["confidence"].update(basis="As in GEO-21.")),
                         ("the view's rationale", lambda d: d["view"].update(rationale="cas_01MEPKH2R8C75BGZ0R7APSA1DB is fading.")),
                         ("a change indicator", lambda d: d["view"]["change_indicators"].append("GEO-21 resolves"))):
        leaky = copy.deepcopy(next(r for r in reports.values() if r.get("case_actions")))
        if leaky["view"] is None or leaky["findings"][0]["impact"] is None or leaky["findings"][0]["confidence"] is None:
            continue
        put_(leaky)
        synthetic("case test 11", any(case_text_leak(t, case_prefixes) for t in report_model_text(leaky)),
                  f"a case label in {where_} must be refused (CASE_TEXT_LEAK)")
# test 12: the association gap, for your dashboard only
synthetic("case test 12", association_gap("422136", "4022.25") == "2625.0000" and Decimal(association_gap("422136", "4022.25")) == 2625
          and association_gap("422136", "4022.25", quoted_usd_oz="3996") == "2625.0000",
          f"association_gap(422,136, 4,022.25) must be 2,625, not {association_gap('422136', '4022.25')}")

ref_src = (Path(__file__).resolve().parent / "reference.py").read_text()
# eval, exec and __import__ are refused however they are reached (a call, an attribute, a string); so are the ways to look a
# name up at run time (getattr, builtins, globals, importlib). compile is refused as a builtin; re.compile is fine.
EVALUATORS = ("eval", "exec", "__import__", "getattr", "__builtins__", "builtins", "globals", "locals", "vars", "importlib")
for node in ast.walk(ast.parse(ref_src)):
    names = [a.name.split(".")[0] for a in node.names] if isinstance(node, (ast.Import, ast.ImportFrom)) else []
    if isinstance(node, ast.ImportFrom) and node.module:
        names.append(node.module.split(".")[0])
    names.append(node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute)
                 else node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None)
    for name in names:
        if name in EVALUATORS or (name == "compile" and isinstance(node, ast.Name)):
            fail("reference.py", f"line {node.lineno}: uses {name} (no string is ever evaluated)")

# ------------------------------------------------------------------ result
print(f"{len(docs)} examples, {len(reports)} reports, {len(seen_findings)} findings checked")
for n in sorted(set(notes)):
    print("note:", n)
if failures:
    print(f"\n{len(failures)} FAILED:")
    for f in failures:
        print(" -", f)
    sys.exit(1)
print("all contract checks passed")
