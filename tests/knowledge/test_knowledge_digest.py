"""build_digest equals reference.build_digest byte for byte for every Report in contracts/examples, in both signal
settings; BUILD_DIGEST_VERSION equals the reference's."""

from __future__ import annotations

import copy
import json

import pytest

from goldpaper.contracts import ContractError, canonical_bytes
from goldpaper.knowledge import digest


def example_reports(repo_root):
    docs = [(p.name, json.loads(p.read_text())) for p in sorted((repo_root / "contracts" / "examples").glob("*.json"))]
    return [(n, d) for n, d in docs if d.get("contract") == "report"]


@pytest.mark.parametrize("signals", ["shown", "hidden"])
def test_every_example_report_digests_exactly_like_the_reference(repo_root, reference, signals):
    assert (digest.BUILD_DIGEST_VERSION, digest.STATEMENT_DIGEST_CHARS) == \
        (reference.BUILD_DIGEST_VERSION, reference.STATEMENT_DIGEST_CHARS)
    reports = example_reports(repo_root)
    assert len(reports) >= 10
    for name, r in reports:
        ours = digest.build_digest(r, signals=signals)
        assert canonical_bytes(ours) == canonical_bytes(reference.build_digest(r, signals=signals)), name
        if signals == "hidden":
            assert ours["view"] is None and all(t["impact"] is None and t["forecast"] is None for t in ours["top"])


def test_top_n_cuts_and_long_statements_end_at_a_word(repo_root, reference):
    r = copy.deepcopy(dict(example_reports(repo_root))["p1-news.report.json"])
    r["findings"][0]["statement"] = "word " * 100
    d = digest.build_digest(r, top_n=1)
    assert len(d["top"]) == 1 and d["omitted"] == len(r["findings"]) - 1
    assert d["top"][0]["statement"].endswith("…") and len(d["top"][0]["statement"]) <= 301
    assert d == reference.build_digest(r, top_n=1)
    assert d["top"][0]["quoted"] is True, "tool findings are other people's words"


def test_an_invalid_digest_is_refused(repo_root):
    r = copy.deepcopy(dict(example_reports(repo_root))["p1-prices.report.json"])
    r["report_id"] = "not-an-id"
    with pytest.raises(ContractError):
        digest.build_digest(r)
