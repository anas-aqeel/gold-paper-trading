"""News identity, fingerprints, tagging and story grouping (PHASE1 News collector)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from goldpaper.config import RULES
from goldpaper.contracts import content_hash
from goldpaper.data import dedupe
from goldpaper.types import NewsItem


def item(title: str, first: str, *, source="src_gdelt", url="https://example.org/a", published=None, fid=None):
    return NewsItem(item_id="nws_01M5Z80K90E4M2JBPP4EF0ZKYE", source_id=source, feed_id="feed_gdelt_gold",
                    fixed_id=fid or url, version=1, fingerprint=dedupe.fingerprint(title, None), title=title, url=url,
                    published_at=published, modified_at=None, fetched_at=first, available_at=first,
                    first_stored_at=first, stored_at=first)


# ------------------------------------------------------------------ fixed ids

def test_fixed_id_rules():
    br = "https://www.brecorder.com/news/40446128/gold-price-per-tola-falls-rs1300-in-pakistan"
    assert dedupe.fixed_id("article_number", {"link": br}) == "40446128"
    assert dedupe.fixed_id("post_id", {"id": 1234567}) == "1234567"
    assert dedupe.fixed_id("post_id", {"guid": "https://www.app.com.pk/?p=1234500", "link": "x"}) == "1234500"
    fed = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261028a.htm"
    assert dedupe.fixed_id("guid", {"guid": fed, "link": fed}) == fed
    assert dedupe.fixed_id("clean_url", {"url": "https://Example.org/a/?utm_source=feed#top"}) == "https://example.org/a"


@pytest.mark.parametrize("rule,raw", [("article_number", {"link": "https://www.brecorder.com/markets"}),
                                      ("post_id", {"link": "https://www.app.com.pk/business/x/"}),
                                      ("guid", {}), ("clean_url", {}), ("made_up", {"link": "x"})])
def test_fixed_id_refuses_when_no_id(rule, raw):
    with pytest.raises(ValueError):
        dedupe.fixed_id(rule, raw)


def test_clean_url():
    assert dedupe.clean_url("HTTPS://WWW.Example.ORG:443/Path/?b=2&utm_medium=x&fbclid=1&a=1#frag") == \
        "https://www.example.org/Path?b=2&a=1"
    assert dedupe.clean_url("https://example.org/") == "https://example.org"
    assert dedupe.clean_url("https://example.org:8443/x") == "https://example.org:8443/x"


# ------------------------------------------------------------------ fingerprints

def test_normalise_text():
    assert dedupe.normalise_text("<p>Rs422,136&nbsp;per&#8217;s  <b>tola</b></p>\n") == "Rs422,136 per’s tola"
    assert dedupe.normalise_text("") == ""


def test_fingerprint_is_stable_over_markup_and_changes_with_words():
    a = dedupe.fingerprint("Gold price per tola falls Rs1,300 in Pakistan", "<p>The price fell.</p>")
    assert a == dedupe.fingerprint("Gold price per tola falls Rs1,300 in  Pakistan", "The price  fell.")
    assert a == content_hash({"title": "Gold price per tola falls Rs1,300 in Pakistan", "text": "The price fell."})
    assert a != dedupe.fingerprint("Gold price per tola falls Rs1,300 in Pakistan", "The price rose.")
    assert dedupe.fingerprint("t", None) == dedupe.fingerprint("t", "")


# ------------------------------------------------------------------ keyword tags

def test_tag_most_specific_first(registries):
    assert dedupe.tag("Gold price per tola falls Rs1,300 in Pakistan", None, registries) == \
        ("local.pk.gold_market", "gold")


def test_tag_whole_words_and_phrases(registries):
    assert dedupe.tag("Golden years ahead", None, registries) == ()                 # 'gold' is not a word here
    assert "macro.us.monetary_policy" in dedupe.tag("Fed signals a RATE CUT", None, registries)
    assert "markets.fx.usd" in dedupe.tag("The US\ndollar firms", None, registries)  # phrase across a line break
    assert dedupe.tag("(Illustrative) KSE-100 closes higher", "Stocks closed higher.", registries) == ()


def test_tag_reads_text_too(registries):
    cats = dedupe.tag("Remittances rise", "the State Bank of Pakistan said", registries)
    assert cats == ("local.pk.monetary_policy", "local.pk.economy")      # same depth: registry order


# ------------------------------------------------------------------ story groups

def test_title_overlap():
    a = "(Illustrative) Gold rises as dollar slips ahead of Fed meeting"
    b = "(Illustrative) Gold rises as the dollar slips ahead of Fed meeting"
    assert dedupe.title_overlap(a, b) == 1.0
    assert dedupe.title_overlap("Gold rises", "Rupee falls") == 0.0
    assert dedupe.title_overlap("", "x") == 0.0
    # 4 of 5 content words shared = 0.8 exactly (the threshold)
    assert dedupe.title_overlap("gold price rises sharply today", "gold price rises sharply tomorrow") == 0.8


def test_group_stories_gdelt_fixture(fixtures_dir, registries):
    from goldpaper.data.collectors.news import parse_gdelt
    raws, _ = parse_gdelt((fixtures_dir / "news/gdelt-gold.json").read_bytes(), registries.feed("feed_gdelt_gold"))
    items = [item(r.title, first, url=r.url) for r, first in
             zip(raws, ("2026-10-27T11:35:00Z", "2026-10-27T12:10:00Z", "2026-10-27T12:15:00Z"))]
    groups = dedupe.group_stories(items, RULES)
    assert len(groups) == 2
    assert groups[0].lead is items[0] and groups[0].others == (items[1],)
    assert groups[0].also_reported_by == 1                 # example.net is a second outlet
    assert groups[1].lead is items[2] and groups[1].also_reported_by == 0


def test_group_lead_is_the_earliest_and_order_follows_leads():
    late = item("Gold hits record high in Karachi market", "2026-10-27T12:00:00Z", url="https://a.example/1")
    early = item("Gold hits record high in Karachi market", "2026-10-27T09:00:00Z", url="https://b.example/1",
                 source="src_brecorder")
    other = item("Rupee steady against dollar", "2026-10-27T10:00:00Z", url="https://c.example/1")
    groups = dedupe.group_stories([late, other, early], RULES)
    assert [g.lead for g in groups] == [other, early]      # ordered as the leads were in the input
    assert groups[1].others == (late,) and groups[1].also_reported_by == 1


def test_group_window_is_48_hours():
    a = item("Gold hits record high in Karachi market", "2026-10-25T09:00:00Z", url="https://a.example/1")
    b = item("Gold hits record high in Karachi market", "2026-10-27T09:00:00Z", url="https://b.example/1")
    c = item("Gold hits record high in Karachi market", "2026-10-27T09:00:01Z", url="https://c.example/1")
    assert len(dedupe.group_stories([a, b], RULES)) == 1
    assert len(dedupe.group_stories([a, c], RULES)) == 2


def test_same_outlet_is_not_counted_twice():
    a = item("Gold hits record high in Karachi market", "2026-10-27T09:00:00Z", url="https://a.example/1")
    b = item("Gold hits record high in Karachi market", "2026-10-27T10:00:00Z", url="https://a.example/2")
    assert dedupe.group_stories([a, b], RULES)[0].also_reported_by == 0


def test_is_old():
    fresh = item("t", "2026-10-27T13:00:00Z", published="2026-10-25T13:00:01Z")
    assert not dedupe.is_old(fresh, RULES)
    assert dedupe.is_old(replace(fresh, published_at="2026-10-25T13:00:00Z"), RULES)   # exactly 48 h
    assert not dedupe.is_old(replace(fresh, published_at=None), RULES)
