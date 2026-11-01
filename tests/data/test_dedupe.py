from __future__ import annotations

from dataclasses import replace

import pytest

from goldpaper.config import RULES
from goldpaper.contracts import content_hash
from goldpaper.data import dedupe
from goldpaper.data.collectors import news
from goldpaper.types import NewsItem

SAME = "Gold hits record high in Karachi market"


def item(title: str, first: str, *, url="https://example.org/a", source="src_gdelt", published=None):
    return NewsItem(item_id="nws_01M5Z80K90E4M2JBPP4EF0ZKYE", source_id=source, feed_id="feed_gdelt_gold",
                    fixed_id=url, version=1, fingerprint=dedupe.fingerprint(title, None), title=title, url=url,
                    published_at=published, modified_at=None, fetched_at=first, available_at=first,
                    first_stored_at=first, stored_at=first)


def test_fixed_id_rules():
    br = "https://www.brecorder.com/news/40446128/gold-price-per-tola-falls-rs1300-in-pakistan"
    assert dedupe.fixed_id("article_number", {"link": br}) == "40446128"
    assert dedupe.fixed_id("post_id", {"id": 1234567}) == "1234567"
    assert dedupe.fixed_id("post_id", {"guid": "https://www.app.com.pk/?p=1234500", "link": "x"}) == "1234500"
    fed = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261028a.htm"
    assert dedupe.fixed_id("guid", {"guid": fed, "link": fed}) == fed
    assert dedupe.fixed_id("clean_url", {"url": "https://Example.org/a/?utm_source=x#top"}) == "https://example.org/a"
    for rule, raw in (("article_number", {"link": "https://www.brecorder.com/markets"}), ("guid", {}),
                      ("post_id", {"link": "https://www.app.com.pk/business/x/"}), ("clean_url", {}),
                      ("made_up", {"link": "x"})):
        with pytest.raises(ValueError):
            dedupe.fixed_id(rule, raw)


def test_clean_url_and_normalise_text():
    assert dedupe.clean_url("HTTPS://WWW.Example.ORG:443/Path/?b=2&utm_medium=x&fbclid=1&a=1#frag") == \
        "https://www.example.org/Path?b=2&a=1"
    assert dedupe.clean_url("https://example.org:8443/x/") == "https://example.org:8443/x"
    assert dedupe.normalise_text("<p>Rs422,136&nbsp;per&#8217;s  <b>tola</b></p>\n") == "Rs422,136 per’s tola"


def test_fingerprint_is_stable_over_markup_and_changes_with_words():
    a = dedupe.fingerprint("Gold price per tola falls Rs1,300 in Pakistan", "<p>The price fell.</p>")
    assert a == dedupe.fingerprint("Gold price per tola falls Rs1,300 in  Pakistan", "The price  fell.")
    assert a == content_hash({"title": "Gold price per tola falls Rs1,300 in Pakistan", "text": "The price fell."})
    assert a != dedupe.fingerprint("Gold price per tola falls Rs1,300 in Pakistan", "The price rose.")
    assert dedupe.fingerprint("t", None) == dedupe.fingerprint("t", "")


def test_the_same_app_post_by_rss_and_by_rest_has_one_fingerprint(fixtures_dir, registries):
    """WordPress's RSS footer ('The post ... first appeared on ...') is not part of the fingerprint."""
    rss = news.parse_rss((fixtures_dir / "news/app-gold-prices.xml").read_bytes(),
                         registries.feed("feed_app_gold_prices"))[0]
    wp = news.parse_wp_rest((fixtures_dir / "news/app-wp-tola.json").read_bytes(),
                            registries.feed("feed_app_wp_tola"))[0]
    rss, wp = (next(i for i in items if i.fixed_id == "1234567") for items in (rss, wp))
    assert "first appeared on" in rss.text and "first appeared on" not in wp.text
    assert dedupe.fingerprint(rss.title, rss.text) == dedupe.fingerprint(wp.title, wp.text)


def test_tags(registries):
    assert dedupe.tag("Gold price per tola falls Rs1,300 in Pakistan", None, registries) == \
        ("local.pk.gold_market", "gold")                                 # most specific first
    assert dedupe.tag("Golden years ahead", None, registries) == ()      # 'gold' is not a word here
    assert "macro.us.monetary_policy" in dedupe.tag("Fed signals a RATE CUT", None, registries)
    assert "markets.fx.usd" in dedupe.tag("The US\ndollar firms", None, registries)   # a phrase across a line break
    assert dedupe.tag("(Illustrative) KSE-100 closes higher", "Stocks closed higher.", registries) == ()
    assert dedupe.tag("Remittances rise", "the State Bank of Pakistan said", registries) == \
        ("local.pk.monetary_policy", "local.pk.economy")                 # text too; same depth: registry order


def test_title_overlap():
    a = "(Illustrative) Gold rises as dollar slips ahead of Fed meeting"
    assert dedupe.title_overlap(a, a.replace("as dollar", "as the dollar")) == 1.0
    assert dedupe.title_overlap("Gold rises", "Rupee falls") == dedupe.title_overlap("", "x") == 0.0
    assert dedupe.title_overlap("gold price rises sharply today", "gold price rises sharply tomorrow") == 0.8


def test_group_stories_gdelt_fixture(fixtures_dir, registries):
    raws, _ = news.parse_gdelt((fixtures_dir / "news/gdelt-gold.json").read_bytes(), registries.feed("feed_gdelt_gold"))
    items = [item(r.title, first, url=r.url) for r, first in
             zip(raws, ("2026-10-27T11:35:00Z", "2026-10-27T12:10:00Z", "2026-10-27T12:15:00Z"))]
    groups = dedupe.group_stories(items, RULES)
    assert [(g.lead, g.others, g.also_reported_by) for g in groups] == [(items[0], (items[1],), 1), (items[2], (), 0)]


def test_group_lead_window_and_outlets():
    late = item(SAME, "2026-10-27T12:00:00Z", url="https://a.example/1")
    early = item(SAME, "2026-10-27T09:00:00Z", url="https://b.example/1", source="src_brecorder")
    other = item("Rupee steady against dollar", "2026-10-27T10:00:00Z", url="https://c.example/1")
    groups = dedupe.group_stories([late, other, early], RULES)
    assert [g.lead for g in groups] == [other, early] and groups[1].others == (late,)   # leads in input order
    a = item(SAME, "2026-10-25T09:00:00Z", url="https://a.example/1")
    assert len(dedupe.group_stories([a, item(SAME, "2026-10-27T09:00:00Z", url="https://b.example/1")], RULES)) == 1
    assert len(dedupe.group_stories([a, item(SAME, "2026-10-27T09:00:01Z", url="https://c.example/1")], RULES)) == 2
    same_outlet = [item(SAME, "2026-10-27T09:00:00Z", url="https://a.example/1"),
                   item(SAME, "2026-10-27T10:00:00Z", url="https://a.example/2")]
    assert dedupe.group_stories(same_outlet, RULES)[0].also_reported_by == 0
    assert dedupe.outlet(item(SAME, "2026-10-27T09:00:00Z", url="https://[::1/a")) == "src_gdelt"   # a malformed link


@pytest.mark.parametrize("a, b", [
    ("Gold price increases by Rs2,500 per tola", "Gold price decreases by Rs2,500 per tola"),
    ("Gold prices in Pakistan rise as world market climbs", "Gold prices in Pakistan fall as world market climbs"),
    ("Gold price falls by Rs1,300 per tola", "Gold price falls by Rs2,500 per tola"),
    ("Gold price unchanged at Rs422,156 per tola", "Gold price rises to Rs422,156 per tola"),
])
def test_opposite_or_different_moves_are_never_one_story(a, b):
    assert dedupe.conflicting_titles(a, b)
    assert len(dedupe.group_stories([item(a, "2026-10-27T10:00:00Z", url="https://a.example/1"),
                                     item(b, "2026-10-27T11:00:00Z", url="https://b.example/1")], RULES)) == 2
    assert not dedupe.conflicting_titles(a, a + ": APP")


def test_is_old():
    fresh = item("t", "2026-10-27T13:00:00Z", published="2026-10-25T13:00:01Z")
    assert not dedupe.is_old(fresh, RULES) and not dedupe.is_old(replace(fresh, published_at=None), RULES)
    assert dedupe.is_old(replace(fresh, published_at="2026-10-25T13:00:00Z"), RULES)    # exactly 48 h
