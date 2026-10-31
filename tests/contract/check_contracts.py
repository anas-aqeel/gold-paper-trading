#!/usr/bin/env python3
"""Every contract example matches its schema and the Phase 1 rules a schema cannot express.

    python tests/contract/check_contracts.py [examples_dir] [registry_dir]
"""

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
from reference import (BUILD_DIGEST_VERSION, CONTRACTS, Registries, blind_locked, build_digest,  # noqa: E402
                       chain_hash, content_hash, count_independent, deep_pass_due, gate_view, gateway, lenient, load,
                       move_pct, readable, record, render_llm_schema, session_index, stage_problems, utc,
                       watch_test_tripped)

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
}
LATER = ("lesson", "invalidation", "case", "case_event")
"""Records of later phases; they and the Reports of later-phase producers are checked on the design-history branch."""
LATEST = {}
for _k, _v in sorted(SCHEMAS):
    LATEST[_k] = _v
LEVELS = {"low": 0, "moderate": 1, "high": 2}
TOOL_DOCUMENT_KINDS_WITHOUT_COPY = {"data_feed", "memory_record", "tool_output"}
ID_FIELD = {"report": "report_id", "prediction": "prediction_id", "snapshot": "snapshot_id", "outcome": "outcome_id",
            "receipt": "receipt_id"}
MAX_LIVE_WATCH = 5
WATCH_DAYS = 14
DEEP_AGE_HOURS = 7 * 24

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
               "opinion_stage", "view_status", "pass", "change_size")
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
    if k in LATER or (k == "report" and producers_reg.get(doc["producer"]["name"], {}).get("phase", 1) > 1):
        continue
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
receipts = {d["receipt_id"]: d for d in of_kind("receipt").values()}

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
    the cycle read it although it was stored after the cutoff."""
    rec = store.get(e["document_ref"]) if e["kind"] == "memory_record" else None
    if rec is None:
        return False
    gv = gate_view(*rec)
    return gv["root_run_id"] == r["run"]["root_run_id"] and utc(gv["as_of"]) <= utc(r["as_of"])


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
        # a correction cites only evidence stored by the original Report's as_of. Evidence carried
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
                if src not in below and any(c["report_id"] not in reports for c in r["children"]):
                    notes.append(f"{W}: derived_from {src[-6:]} may be in a child not among examples")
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
        # an agent's derived_from stays inside this Report or points into builds_on, carrying its sources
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

# ------------------------------------------------------------------ blind and final views in one run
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

# ------------------------------------------------------------------ decisions and snapshots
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
    blind = reports.get(s["blind_view_ref"])
    if blind is None:
        notes.append(f"{W}: blind view {s['blind_view_ref']} not among examples")
    elif (blind["producer"]["name"], blind.get("opinion_stage"), blind["run"]["root_run_id"]) != ("predictor", "blind", s["run"]["root_run_id"]):
        fail(W, "blind_view_ref must be the predictor's blind Report in the same run")
    if s["packs"]["stage1"] == s["packs"]["stage2"]:
        fail(W, "the stage-1 and stage-2 packs are different packs")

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

# ------------------------------------------------------------------ the version promise
PROMISED = ("report", "request", "receipt", "records", "snapshot", "prediction")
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

# ------------------------------------------------------------------ runtime rules on synthetic data
# These pin the behaviour of reference.py; production code is tested against the same functions.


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
# n_ind: overlapping daily calls in one 12-session block count once; Sundays are not sessions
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
