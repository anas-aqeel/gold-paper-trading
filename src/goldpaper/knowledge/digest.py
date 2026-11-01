"""The Digest ask() returns instead of a full Report: twin of reference.build_digest."""

from __future__ import annotations

from typing import Any, Literal, Mapping

from goldpaper.contracts import ContractError, validate

BUILD_DIGEST_VERSION = "1.0.0"
STATEMENT_DIGEST_CHARS = 300


def _cut_statement(st: str) -> str:
    if len(st) > STATEMENT_DIGEST_CHARS:
        st = st[:STATEMENT_DIGEST_CHARS].rsplit(" ", 1)[0] + "…"
    return st


def build_digest(report: Mapping[str, Any], signals: Literal["shown", "hidden"] = "shown", top_n: int = 12) -> dict:
    """reference.build_digest; validated against digest.schema.json."""
    show = signals == "shown"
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
    top = []
    for f in report["findings"][:top_n]:
        imp = f["impact"]
        top.append({
            "finding_id": f["finding_id"], "type": f["type"], "category": f["category"],
            "importance": f["importance"], "title": f["title"], "statement": _cut_statement(f["statement"]),
            "published_at": f["published_at"], "assigned_by": f["assigned_by"],
            # tool findings are other people's words: renderers fence them
            "quoted": f["assigned_by"] == "rules",
            "n_sources": len(f["evidence_ids"]),
            "impact": ({k: imp[k] for k in ("direction", "strength", "horizon", "acts_on")} if show and imp else None),
        })
    problems = ([{"level": "error", "code": p["code"], "message": p["message"][:200]} for p in report["errors"]]
                + [{"level": "warning", "code": p["code"], "message": p["message"][:200]} for p in report["warnings"]])
    digest = {
        "contract": "digest", "schema_version": "1.0", "builder_version": BUILD_DIGEST_VERSION,
        "report_id": report["report_id"], "asset": report["asset"],
        "producer": {k: report["producer"][k] for k in ("name", "kind", "version")},
        "status": report["status"], "status_reason": report["status_reason"], "as_of": report["as_of"],
        "signals": signals, "summary": report["summary"], "view": view,
        "metrics": [{k: m[k] for k in ("metric_id", "name", "side", "value", "unit", "session_date", "observed_at",
                                       "status")} for m in report["metrics"]],
        "top": top,
        "counts": {"findings": len(report["findings"]), "metrics": len(report["metrics"]),
                   "evidence": len(report["evidence"])},
        "omitted": len(report["findings"]) - len(top),
        "problems": problems,
        "children": [{"report_id": c["report_id"], "producer": c["producer"], "status": c["status"]}
                     for c in report["children"]],
    }
    if errors := validate(digest, "digest"):
        raise ContractError(f"digest of {report['report_id']} is not a valid digest: {errors[:3]}")
    return digest
