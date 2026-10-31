"""build_digest equals reference.build_digest byte for byte for every Report a run stores, in both signal settings;
BUILD_DIGEST_VERSION equals the reference's."""

from __future__ import annotations

import copy

import pytest

from goldpaper.contracts import ContractError, canonical_bytes
from goldpaper.knowledge import digest

from kfixtures import full_run


@pytest.fixture
def reports(kstore, settings):
    """{producer name: Report body}: prices, news and the predictor's final view of one whole run."""
    kstore.news("(Illustrative) Gold price falls by Rs1,300 per tola", categories=("local.pk.gold_market",))
    kstore.fetches()
    full_run(kstore, settings).readers.ask("news", {})
    return {r.body["producer"]["name"]: r.body for r in kstore.reader.records("report")}


@pytest.mark.parametrize("signals", ["shown", "hidden"])
def test_every_stored_report_digests_exactly_like_the_reference(reports, reference, signals):
    assert (digest.BUILD_DIGEST_VERSION, digest.STATEMENT_DIGEST_CHARS) == \
        (reference.BUILD_DIGEST_VERSION, reference.STATEMENT_DIGEST_CHARS)
    assert set(reports) == {"prices", "news", "predictor"} and reports["predictor"]["view"]
    for name, r in reports.items():
        ours = digest.build_digest(r, signals=signals)
        assert canonical_bytes(ours) == canonical_bytes(reference.build_digest(r, signals=signals)), name
        if signals == "hidden":
            assert ours["view"] is None and all(t["impact"] is None and t["forecast"] is None for t in ours["top"])


def test_top_n_cuts_and_long_statements_end_at_a_word(reports, reference):
    r = copy.deepcopy(reports["news"])
    r["findings"][0]["statement"] = "word " * 100
    d = digest.build_digest(r, top_n=1)
    assert len(d["top"]) == 1 and d["omitted"] == len(r["findings"]) - 1
    assert d["top"][0]["statement"].endswith("…") and len(d["top"][0]["statement"]) <= 301
    assert d == reference.build_digest(r, top_n=1)
    assert d["top"][0]["quoted"] is True, "tool findings are other people's words"


def test_an_invalid_digest_is_refused(reports):
    r = copy.deepcopy(reports["prices"])
    r["report_id"] = "not-an-id"
    with pytest.raises(ContractError):
        digest.build_digest(r)
