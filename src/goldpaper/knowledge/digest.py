"""The one Digest builder (SCHEMA §9). Owner: builder 'knowledge'.

A model never reads a full Report: ask() returns its Digest, built by this one fixed function. It must equal
tests/contract/reference.py's build_digest byte for byte (canonical bytes) for every Report in contracts/examples, and
BUILD_DIGEST_VERSION must equal the reference's (a decision snapshot lists it for every Digest the model saw).
"""

from __future__ import annotations

from typing import Any, Literal, Mapping

from goldpaper.contracts import ContractError, validate

BUILD_DIGEST_VERSION = "1.2.0"
STATEMENT_DIGEST_CHARS = 300
DIGEST_CONTINUITY_FIELDS = ("pass", "pass_reason", "view_status", "change_size", "deep_age_hours", "new_items_seen")
CASE_SIGNAL_METRICS = ("move.expected_pct", "move.share_done_pct", "move.remaining_pct", "move.remaining_net_pct")
"""remaining_move_after_costs's specialist-class metrics (metrics.json signal_class): hidden with the other signals
when the Report answers a case (builder 1.2.0)."""


def _cut_statement(st: str) -> str:
    """A statement cut to 300 characters at a word boundary, marked with an ellipsis (reference rule)."""
    if len(st) > STATEMENT_DIGEST_CHARS:
        st = st[:STATEMENT_DIGEST_CHARS].rsplit(" ", 1)[0] + "…"
    return st


def build_digest(report: Mapping[str, Any], signals: Literal["shown", "hidden"] = "shown", top_n: int = 12,
                 schema_version: str = "1.1") -> dict:
    """reference.build_digest: status, summary, view (signals shown only), every metric, the top findings with
    statements cut to 300 characters at a word boundary, counts, problems, children; Digest 1.1 adds builder_version
    and the continuity line. Validates against contracts/digest/<schema_version> (ContractError if it doesn't)."""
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
    readable_findings = [f for f in report["findings"] if show or f["type"] != "forecast"]
    top = []
    for f in readable_findings[:top_n]:
        imp = f["impact"]
        fc = f["forecast"]
        top.append({
            "finding_id": f["finding_id"], "type": f["type"], "category": f["category"],
            "importance": f["importance"], "title": f["title"], "statement": _cut_statement(f["statement"]),
            "published_at": f["published_at"], "assigned_by": f["assigned_by"],
            # tool findings are other people's words: renderers fence them (SCHEMA §9 "Quoted text is data")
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
    head: dict[str, Any] = {"contract": "digest", "schema_version": schema_version}
    if schema_version != "1.0":
        head["builder_version"] = BUILD_DIGEST_VERSION
    body: dict[str, Any] = {
        "report_id": report["report_id"], "asset": report["asset"],
        "producer": {k: report["producer"][k] for k in ("name", "kind", "version")},
        "status": report["status"], "status_reason": report["status_reason"], "as_of": report["as_of"],
        "signals": signals, "summary": report["summary"], "view": view,
    }
    if schema_version != "1.0":
        c = report.get("continuity")
        body["continuity"] = {k: c[k] for k in DIGEST_CONTINUITY_FIELDS} if c else None
    digest = head | body | {
        "metrics": [{k: m[k] for k in ("metric_id", "name", "side", "value", "unit", "session_date", "observed_at",
                                       "status")}
                    for m in report["metrics"] if not (hide_case and m["name"] in CASE_SIGNAL_METRICS)],
        "top": top,
        "counts": {"findings": len(report["findings"]), "metrics": len(report["metrics"]),
                   "evidence": len(report["evidence"])},
        "omitted": len(report["findings"]) - len(top),
        "problems": problems,
        "children": [{"report_id": c["report_id"], "producer": c["producer"], "status": c["status"]}
                     for c in report["children"]],
    }
    errors = validate(digest, "digest", schema_version)
    if errors:
        raise ContractError(f"digest of {report['report_id']} is not valid digest {schema_version}: {errors[:3]}")
    return digest
