"""build_digest equals reference.build_digest byte for byte (canonical bytes) for every Report in contracts/examples,
in both signal settings and both Digest versions; BUILD_DIGEST_VERSION equals the reference's (SCHEMA §9)."""

from __future__ import annotations

import copy
import json

import pytest

from goldpaper.contracts import ContractError, canonical_bytes
from goldpaper.knowledge import digest


def example_reports(repo_root):
    out = []
    for p in sorted((repo_root / "contracts" / "examples").glob("*.json")):
        doc = json.loads(p.read_text())
        if doc.get("contract") == "report":
            out.append((p.name, doc))
    return out


def test_version_and_constants_match_the_reference(reference):
    assert digest.BUILD_DIGEST_VERSION == reference.BUILD_DIGEST_VERSION
    assert digest.STATEMENT_DIGEST_CHARS == reference.STATEMENT_DIGEST_CHARS
    assert digest.CASE_SIGNAL_METRICS == reference.CASE_SIGNAL_METRICS
    assert digest.DIGEST_CONTINUITY_FIELDS == reference.DIGEST_CONTINUITY_FIELDS


@pytest.mark.parametrize("signals", ["shown", "hidden"])
def test_every_example_report_digests_exactly_like_the_reference(repo_root, reference, signals):
    reports = example_reports(repo_root)
    assert len(reports) >= 10
    for name, r in reports:
        ours = digest.build_digest(r, signals=signals)
        assert canonical_bytes(ours) == canonical_bytes(reference.build_digest(r, signals=signals)), name


def test_stored_digest_examples_rebuild_exactly(repo_root):
    reports = {r["report_id"]: r for _, r in example_reports(repo_root)}
    n = 0
    for p in sorted((repo_root / "contracts" / "examples").glob("*.json")):
        d = json.loads(p.read_text())
        if d.get("contract") == "digest" and d["report_id"] in reports:
            assert digest.build_digest(reports[d["report_id"]], signals=d["signals"],
                                       schema_version=d["schema_version"]) == d, p.name
            n += 1
    assert n >= 2


def test_top_n_cuts_and_long_statements_end_at_a_word(repo_root, reference):
    _, r = next((n, r) for n, r in example_reports(repo_root) if n == "p1-news.report.json")
    r = copy.deepcopy(r)
    r["findings"][0]["statement"] = "word " * 100
    d = digest.build_digest(r, top_n=1)
    assert len(d["top"]) == 1 and d["omitted"] == len(r["findings"]) - 1
    assert d["top"][0]["statement"].endswith("…") and len(d["top"][0]["statement"]) <= 301
    assert d == reference.build_digest(r, top_n=1)
    assert d["top"][0]["quoted"] is True, "tool findings are other people's words"


def test_hidden_signals_drop_views_impacts_and_forecasts(repo_root):
    for name, r in example_reports(repo_root):
        d = digest.build_digest(r, signals="hidden")
        assert d["view"] is None and all(t["impact"] is None and t["forecast"] is None for t in d["top"]), name


def test_an_invalid_digest_is_refused(repo_root):
    _, r = next((n, r) for n, r in example_reports(repo_root) if n == "p1-prices.report.json")
    r = copy.deepcopy(r)
    r["report_id"] = "not-an-id"
    with pytest.raises(ContractError):
        digest.build_digest(r)
