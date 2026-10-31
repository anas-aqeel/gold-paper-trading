"""News collectors (PHASE1 News collector): parsing, "changed since last time?", the cursor with its 30-minute overlap,
stable ids and fingerprints, updates, GDELT's spacing, late items after downtime, gaps, robots and failures."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest

from goldpaper.data.collectors import news
from goldpaper.data.collectors.base import run_collector

FETCH = "fch_01M5Z80K90E4M2JBPP4EF0ZKYE"
BR = "https://www.brecorder.com/feeds/latest-news"
WP = "https://www.app.com.pk/wp-json/wp/v2/posts"
GDELT = "https://api.gdeltproject.org/api/v2/doc/doc"


def feed_requests(fake_transport, prefix):
    return [(u, h) for u, h in fake_transport.requests if u.startswith(prefix)]


# ------------------------------------------------------------------ parsers

def test_parse_business_recorder(fixtures_dir, registries):
    items, problems = news.parse_rss((fixtures_dir / "news/brecorder-latest-news.xml").read_bytes(),
                                     registries.feed("feed_brecorder_latest"))
    assert problems == [] and [i.fixed_id for i in items] == ["40446128", "40446001", "40446002"]
    gold = items[0]
    assert gold.published_at is None and gold.modified_at == "2026-10-27T13:41:06Z"   # pubDate = last edit
    assert "Rs422,136" in gold.text and gold.text.startswith("<p>")                  # content:encoded preferred


def test_parse_app_and_fed(fixtures_dir, registries):
    app, _ = news.parse_rss((fixtures_dir / "news/app-gold-prices.xml").read_bytes(),
                            registries.feed("feed_app_gold_prices"))
    assert app[0].fixed_id == "1234567" and app[0].published_at == "2026-10-27T11:09:00Z" and app[0].modified_at is None
    fed, _ = news.parse_rss((fixtures_dir / "news/fed-press-monetary.xml").read_bytes(),
                            registries.feed("feed_fed_monetary"))
    assert fed[0].fixed_id.endswith("monetary20261028a.htm") and fed[0].published_at == "2026-10-28T18:00:00Z"
    assert fed[0].text.startswith("(Illustrative) The Federal Open Market Committee")          # description


@pytest.mark.parametrize("body", [
    b'<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x SYSTEM "file:///etc/passwd">]><rss><channel/></rss>',
    b"<rss><channel><item><title>broken</title></channel>",
    b'<feed xmlns="http://www.w3.org/2005/Atom"></feed>',
])
def test_bad_feeds_are_refused(registries, body):
    items, problems = news.parse_rss(body, registries.feed("feed_brecorder_latest"))
    assert items == [] and problems[0].code == "SOURCE_FAILED" and problems[0].field == "body"


def test_item_without_id_is_skipped_with_a_problem(registries):
    body = (b'<rss version="2.0"><channel><item><title>No number</title>'
            b'<link>https://www.brecorder.com/markets</link></item></channel></rss>')
    items, problems = news.parse_rss(body, registries.feed("feed_brecorder_latest"))
    assert items == [] and problems[0].code == "UNKNOWN_VALUE"


def test_parse_wp_rest(fixtures_dir, registries):
    feed = registries.feed("feed_app_wp_tola")
    items, _ = news.parse_wp_rest((fixtures_dir / "news/app-wp-tola.json").read_bytes(), feed)
    assert items[0].fixed_id == "1234567" and items[0].title == "Gold price decreases by Rs1,300 per tola"
    assert (items[0].published_at, items[0].modified_at) == ("2026-10-27T11:09:00Z", "2026-10-27T11:12:00Z")
    # Without the _gmt fields the local times have no zone: null with NO_TIMEZONE, never guessed.
    post = json.loads((fixtures_dir / "news/app-wp-tola.json").read_text())[0]
    del post["date_gmt"], post["modified_gmt"]
    items, _ = news.parse_wp_rest(json.dumps([post]).encode(), feed)
    assert items[0].published_at is None and {p.code for p in items[0].problems} == {"NO_TIMEZONE"}
    assert news.parse_wp_rest(b"{}", feed)[1][0].field == "body"


def test_parse_gdelt(fixtures_dir, registries):
    feed = registries.feed("feed_gdelt_gold")
    items, _ = news.parse_gdelt((fixtures_dir / "news/gdelt-gold.json").read_bytes(), feed)
    assert items[0].url == "https://example.org/markets/illustrative-gold-rises-as-dollar-slips"   # utm_ dropped
    assert items[0].fixed_id == items[0].url and items[0].text is None
    assert items[0].published_at == "2026-10-27T11:30:00Z" and items[0].language == "en"
    assert news.parse_gdelt((fixtures_dir / "news/gdelt-empty.json").read_bytes(), feed) == ([], [])
    assert news.parse_gdelt(b"Your query was too short.", feed)[1][0].field == "body"


def test_to_news_item(fixtures_dir, registries):
    feed = registries.feed("feed_brecorder_latest")
    raw = news.parse_rss((fixtures_dir / "news/brecorder-latest-news.xml").read_bytes(), feed)[0][0]
    item = news.to_news_item(raw, feed, fetch_id=FETCH, fetched_at="2026-10-27T13:45:00Z", registries=registries)
    assert item.item_id.startswith("nws_") and item.fixed_id == "40446128" and item.version == 1
    assert item.categories == ("local.pk.gold_market", "gold") and item.keywords_version == "1.0"
    assert item.text_ref.endswith(".txt") and item.text_sha256.startswith("sha256:")
    assert item.available_at == item.fetched_at == "2026-10-27T13:45:00Z" and item.first_stored_at is None
    assert not item.is_old and item.fetch_id == FETCH


def test_feed_url_drops_our_own_params(registries):
    from goldpaper.timeutil import parse_utc
    url = news.feed_url(registries.feed("feed_gdelt_fed"), since=parse_utc("2026-10-27T12:30:00Z"),
                        now=parse_utc("2026-10-27T13:00:00Z"))
    q = parse_qs(urlsplit(url).query)
    assert q["query"] == ['"Federal Reserve" interest rates'] and "overlap_minutes" not in q
    assert q["startdatetime"] == ["20261027123000"] and q["enddatetime"] == ["20261027130000"]


# ------------------------------------------------------------------ the collector

def test_first_fetch_then_not_changed(ctx, writer, reader, fake_transport, frozen_clock, settings):
    r1 = run_collector(news.FeedCollector("feed_brecorder_latest"), ctx, writer)
    log = r1.fetch_logs[0]
    assert (log.outcome, log.items_new, log.http_status, log.etag) == ("ok", 3, 200, '"br-latest-1"')
    assert log.last_modified == "Tue, 27 Oct 2026 13:41:06 GMT" and log.content_sha256.startswith("sha256:")
    assert len(reader.news_first_stored_between(None, "2026-10-27T13:00:00Z", mode="test")) == 3
    gold = reader.news_versions("src_brecorder", "40446128")[0]
    assert (settings.articles_dir / gold.text_ref).read_text().startswith("Gold prices in Pakistan decreased")
    frozen_clock.advance(minutes=15)
    r2 = run_collector(news.FeedCollector("feed_brecorder_latest"), ctx, writer)
    assert r2.news == () and [(f.outcome, f.items_new, f.etag) for f in r2.fetch_logs] == \
        [("not_modified", 0, '"br-latest-1"')]
    _, headers = feed_requests(fake_transport, BR)[-1]
    assert headers["If-None-Match"] == '"br-latest-1"'
    assert len(reader.fetch_logs(feed_id="feed_brecorder_latest")) == 2          # every request has its row


def test_same_story_in_two_feeds_is_skipped(ctx, writer):
    run_collector(news.FeedCollector("feed_brecorder_latest"), ctx, writer)
    r = run_collector(news.FeedCollector("feed_brecorder_markets"), ctx, writer)
    assert [(f.items_new, f.items_skipped) for f in r.fetch_logs] == [(1, 1)]    # same article number and text


def test_changed_text_is_stored_as_an_update(ctx, writer, reader, frozen_clock, fake_transport, fixtures_dir):
    run_collector(news.FeedCollector("feed_app_gold_prices"), ctx, writer)
    frozen_clock.advance(minutes=15)
    r = run_collector(news.FeedCollector("feed_app_wp_tola"), ctx, writer)        # same post by the REST API: only
    assert [(f.items_new, f.items_updated) for f in r.fetch_logs] == [(0, 0)]     # WordPress's RSS footer differs
    posts = json.loads((fixtures_dir / "news/app-wp-tola.json").read_bytes())
    posts[0]["content"]["rendered"] = posts[0]["content"]["rendered"].replace("Rs1,115", "Rs1,116")   # an edit
    fake_transport.add(WP, match="prefix", headers={"Content-Type": "application/json"}, body=json.dumps(posts).encode())
    frozen_clock.advance(minutes=15)
    r = run_collector(news.FeedCollector("feed_app_wp_tola"), ctx, writer)
    assert [(f.items_new, f.items_updated) for f in r.fetch_logs] == [(0, 1)]
    versions = reader.news_versions("src_app", "1234567")
    assert [v.version for v in versions] == [1, 2] and versions[1].first_stored_at == versions[0].first_stored_at


def test_wp_cursor_overlaps_30_minutes(ctx, writer, fake_transport, frozen_clock):
    run_collector(news.FeedCollector("feed_app_wp_tola"), ctx, writer)
    first = feed_requests(fake_transport, WP)[-1][0]
    assert parse_qs(urlsplit(first).query)["modified_after"] == ["2026-10-26T13:00:00Z"]   # first run: last 24 h
    frozen_clock.advance(minutes=15)
    run_collector(news.FeedCollector("feed_app_wp_tola"), ctx, writer)
    second = feed_requests(fake_transport, WP)[-1][0]
    q = parse_qs(urlsplit(second).query)
    assert q["modified_after"] == ["2026-10-27T12:30:00Z"]           # last good fetch 13:00 minus 30 min
    assert q["search"] == ["tola"] and "date_gmt" in q["_fields"][0] and "overlap_minutes" not in q


def test_gdelt_cursor_spacing_and_dedupe(ctx, writer, fake_transport, frozen_clock, sleeps):
    r1 = run_collector(news.FeedCollector("feed_gdelt_gold"), ctx, writer)
    r2 = run_collector(news.FeedCollector("feed_gdelt_fed"), ctx, writer)
    assert sleeps == [5.0]                                           # at most one GDELT request per 5 s
    assert r1.fetch_logs[0].items_new == 3 and r2.fetch_logs[0].items_skipped == 3      # same links, same titles
    q = parse_qs(urlsplit(feed_requests(fake_transport, GDELT)[0][0]).query)
    assert q["startdatetime"] == ["20261026130000"] and q["mode"] == ["artlist"]
    frozen_clock.advance(hours=1)
    run_collector(news.FeedCollector("feed_gdelt_gold"), ctx, writer)
    q = parse_qs(urlsplit(feed_requests(fake_transport, GDELT)[-1][0]).query)
    assert q["startdatetime"] == ["20261027123000"] and q["enddatetime"] == ["20261027140000"]


def test_old_items_are_labelled(ctx, writer, reader):
    run_collector(news.FeedCollector("feed_gdelt_gold"), ctx, writer)
    old = [i for i in reader.news_first_stored_between(None, "2026-10-27T13:00:00Z", mode="test") if i.is_old]
    assert [i.title for i in old] == ["(Illustrative) Central banks keep buying gold"]   # seen 77 h after publishing


def test_catch_up_after_downtime_is_marked_late(ctx, writer, reader, frozen_clock):
    run_collector(news.FeedCollector("feed_gdelt_gold"), ctx, writer)
    frozen_clock.advance(hours=6)                                     # hourly feed, down for 6 h
    r = run_collector(news.FeedCollector("feed_gdelt_gold"), ctx, writer)
    log = r.fetch_logs[0]
    assert log.late and log.problem.message.startswith("Catching up") and log.outcome == "ok"


def test_business_recorder_gap_is_logged(ctx, writer, frozen_clock, fake_transport):
    run_collector(news.FeedCollector("feed_brecorder_latest"), ctx, writer)
    frozen_clock.advance(hours=3)
    r = run_collector(news.FeedCollector("feed_brecorder_latest"), ctx, writer)
    log = r.fetch_logs[0]
    assert not log.late and log.problem.message.startswith("Gap:") and "can't be recovered" in log.problem.message


def test_robots_disallow_means_no_feed_request(ctx, writer, reader, fake_transport):
    fake_transport.add("https://www.federalreserve.gov/robots.txt", file="robots/disallow-all.txt",
                       headers={"Content-Type": "text/plain"})
    r = run_collector(news.FeedCollector("feed_fed_monetary"), ctx, writer)
    assert [f.outcome for f in r.fetch_logs] == ["robots_disallowed"] and r.news == ()
    assert feed_requests(fake_transport, "https://www.federalreserve.gov/feeds") == []
    assert reader.state("source", "src_fed")["paused"] is True


@pytest.mark.parametrize("status,outcome,paused", [(503, "http_error", False), (429, "rate_limited", False),
                                                   (403, "http_error", True)])
def test_feed_failures(ctx, writer, reader, fake_transport, status, outcome, paused):
    fake_transport.add(GDELT, status=status, body=b"", match="prefix")
    r = run_collector(news.FeedCollector("feed_gdelt_gold"), ctx, writer)
    assert [f.outcome for f in r.fetch_logs] == [outcome] and r.news == ()
    assert bool((reader.state("source", "src_gdelt") or {}).get("paused")) is paused
    assert len(feed_requests(fake_transport, GDELT)) == 1             # never retried


def test_html_instead_of_rss_is_bad_content(ctx, writer, fake_transport):
    fake_transport.add(BR, headers={"Content-Type": "text/html"}, body=b"<html>Just a moment...</html>")
    r = run_collector(news.FeedCollector("feed_brecorder_latest"), ctx, writer)
    assert r.fetch_logs[0].outcome == "bad_content" and r.news == ()


def test_unknown_or_non_news_feed(ctx):
    with pytest.raises(ValueError):
        news.FeedCollector("feed_made_up").collect(ctx)
    with pytest.raises(ValueError):
        news.FeedCollector("feed_gold_api_xau").collect(ctx)
    assert news.FeedCollector("feed_gdelt_gold").name == "gdelt"
    assert news.FeedCollector("feed_app_wp_tola").name == "wp_rest"
    assert news.FeedCollector("feed_fed_monetary").name == "rss"
