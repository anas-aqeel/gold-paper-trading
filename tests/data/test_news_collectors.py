from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from goldpaper.data.collectors import news
from goldpaper.data.collectors.base import backoff_state, run_collector
from goldpaper.timeutil import parse_utc

FETCH = "fch_01M5Z80K90E4M2JBPP4EF0ZKYE"
BR = "https://www.brecorder.com/feeds/latest-news"
WP = "https://www.app.com.pk/wp-json/wp/v2/posts"
GDELT = "https://api.gdeltproject.org/api/v2/doc/doc"


def requests_to(fake_transport, prefix):
    return [(u, h) for u, h in fake_transport.requests if u.startswith(prefix)]


def query(url):
    return parse_qs(urlsplit(url).query)


def collect(feed_id, ctx, writer):
    return run_collector(news.FeedCollector(feed_id), ctx, writer)


def test_parse_rss(fixtures_dir, registries):
    items, problems = news.parse_rss((fixtures_dir / "news/brecorder-latest-news.xml").read_bytes(),
                                     registries.feed("feed_brecorder_latest"))
    assert problems == [] and [i.fixed_id for i in items] == ["40446128", "40446001", "40446002"]
    assert (items[0].published_at, items[0].modified_at) == (None, "2026-10-27T13:41:06Z")   # pubDate = last edit
    assert "Rs422,136" in items[0].text and items[0].text.startswith("<p>")                 # content:encoded
    app, _ = news.parse_rss((fixtures_dir / "news/app-gold-prices.xml").read_bytes(),
                            registries.feed("feed_app_gold_prices"))
    assert (app[0].fixed_id, app[0].published_at, app[0].modified_at) == ("1234567", "2026-10-27T11:09:00Z", None)
    fed, _ = news.parse_rss((fixtures_dir / "news/fed-press-monetary.xml").read_bytes(),
                            registries.feed("feed_fed_monetary"))
    assert fed[0].fixed_id.endswith("monetary20261028a.htm") and fed[0].published_at == "2026-10-28T18:00:00Z"
    assert fed[0].text.startswith("(Illustrative) The Federal Open Market Committee")          # description
    assert news.parse_rss(b'<?xml version="1.0"?>\n<!-- generator -->\n<rss version="2.0"><channel/></rss>',
                          registries.feed("feed_brecorder_latest")) == ([], [])


@pytest.mark.parametrize("body,field", [
    (b'<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x SYSTEM "file:///etc/passwd">]><rss><channel/></rss>', "body"),
    (b'\xef\xbb\xbf<?xml version="1.0"?>\n<!-- <![CDATA[ --><!DOCTYPE rss [<!ENTITY x "y">]><rss><channel/></rss>',
     "body"),                                                          # after a BOM and a comment: still a DTD
    (b"<rss><channel><item><title>broken</title></channel>", "body"),
    (b'<feed xmlns="http://www.w3.org/2005/Atom"></feed>', "body"),
    (b'<rss version="2.0"><channel><item><title>No number</title><link>https://www.brecorder.com/markets</link></item>'
     b'</channel></rss>', "item"),                                     # an item without an id is skipped
])
def test_bad_feeds_and_items_are_refused(registries, body, field):
    items, problems = news.parse_rss(body, registries.feed("feed_brecorder_latest"))
    assert items == [] and problems[0].field == field


def test_parse_wp_rest_and_gdelt(fixtures_dir, registries):
    feed = registries.feed("feed_app_wp_tola")
    items, _ = news.parse_wp_rest((fixtures_dir / "news/app-wp-tola.json").read_bytes(), feed)
    assert (items[0].fixed_id, items[0].title) == ("1234567", "Gold price decreases by Rs1,300 per tola")
    assert (items[0].published_at, items[0].modified_at) == ("2026-10-27T11:09:00Z", "2026-10-27T11:12:00Z")
    post = json.loads((fixtures_dir / "news/app-wp-tola.json").read_text())[0]
    del post["date_gmt"], post["modified_gmt"]                       # local times without a zone: null, never guessed
    items, _ = news.parse_wp_rest(json.dumps([post]).encode(), feed)
    assert items[0].published_at is None and {p.code for p in items[0].problems} == {"NO_TIMEZONE"}
    assert news.parse_wp_rest(b"{}", feed)[1][0].field == "body"
    feed = registries.feed("feed_gdelt")
    items, _ = news.parse_gdelt((fixtures_dir / "news/gdelt-gold.json").read_bytes(), feed)
    assert items[0].url == items[0].fixed_id == "https://example.org/markets/illustrative-gold-rises-as-dollar-slips"
    assert (items[0].text, items[0].published_at, items[0].language) == (None, "2026-10-27T11:30:00Z", "en")
    assert news.parse_gdelt((fixtures_dir / "news/gdelt-empty.json").read_bytes(), feed) == ([], [])
    assert news.parse_gdelt(b"Your query was too short.", feed)[1][0].field == "body"
    bad = {"articles": [{"url": u, "title": "(Illustrative) Gold rises", "seendate": "20261027T113000Z"}
                        for u in ("https://example.org:99999/a", "https://[::1/a", "https://example.org/b")]}
    items, problems = news.parse_gdelt(json.dumps(bad).encode(), feed)     # a malformed link skips only its item
    assert [i.url for i in items] == ["https://example.org/b"] and [p.code for p in problems] == ["UNKNOWN_VALUE"] * 2


def test_to_news_item_and_feed_url(fixtures_dir, registries):
    feed = registries.feed("feed_brecorder_latest")
    raw = news.parse_rss((fixtures_dir / "news/brecorder-latest-news.xml").read_bytes(), feed)[0][0]
    item = news.to_news_item(raw, feed, fetch_id=FETCH, fetched_at="2026-10-27T13:45:00Z", registries=registries)
    assert item.item_id.startswith("nws_") and (item.fixed_id, item.version, item.fetch_id) == ("40446128", 1, FETCH)
    assert item.categories == ("local.pk.gold_market", "gold") and item.keywords_version == "1.0"
    assert item.text_ref.endswith(".txt") and item.text_sha256.startswith("sha256:")
    assert item.available_at == item.fetched_at == "2026-10-27T13:45:00Z" and item.first_stored_at is None
    url = news.feed_url(registries.feed("feed_gdelt"), since=parse_utc("2026-10-27T12:30:00Z"),
                        now=parse_utc("2026-10-27T13:00:00Z"))
    q = query(url)          # one search ORs the six topics: OR only inside (), never nested; phrases in quotes
    assert q["query"] == ['("gold price" OR "gold prices" OR "Federal Reserve" OR "dollar index" OR "gold reserves" OR '
                          'war OR conflict OR missile OR sanctions OR "Pakistan economy" OR "Pakistani rupee" OR '
                          '"State Bank of Pakistan")'] and "query=%28%22gold%20price%22%20OR%20" in url
    assert q["maxrecords"] == ["250"] and "overlap_minutes" not in q
    assert (q["startdatetime"], q["enddatetime"]) == (["20261027123000"], ["20261027130000"])


def test_first_fetch_then_not_changed(ctx, writer, reader, fake_transport, frozen_clock, settings):
    log = collect("feed_brecorder_latest", ctx, writer).fetch_logs[0]
    assert (log.outcome, log.items_new, log.http_status, log.etag) == ("ok", 3, 200, '"br-latest-1"')
    assert log.last_modified == "Tue, 27 Oct 2026 13:41:06 GMT" and log.content_sha256.startswith("sha256:")
    gold = reader.news_versions("src_brecorder", "40446128")[0]
    assert (settings.articles_dir / gold.text_ref).read_text().startswith("Gold prices in Pakistan decreased")
    frozen_clock.advance(minutes=15)
    r = collect("feed_brecorder_latest", ctx, writer)
    assert r.news == () and [(f.outcome, f.items_new, f.etag) for f in r.fetch_logs] == [("not_modified", 0,
                                                                                          '"br-latest-1"')]
    assert requests_to(fake_transport, BR)[-1][1]["If-None-Match"] == '"br-latest-1"'
    assert len(reader.fetch_logs(feed_id="feed_brecorder_latest")) == 2           # every request has its row
    r = collect("feed_brecorder_markets", ctx, writer)
    assert [(f.items_new, f.items_skipped) for f in r.fetch_logs] == [(1, 1)]     # same article number and text


def test_changed_text_is_stored_as_an_update(ctx, writer, reader, frozen_clock, fake_transport, fixtures_dir):
    collect("feed_app_gold_prices", ctx, writer)
    frozen_clock.advance(minutes=15)
    r = collect("feed_app_wp_tola", ctx, writer)                     # the same post by the REST API: no update
    assert [(f.items_new, f.items_updated, f.items_skipped) for f in r.fetch_logs] == [(0, 0, 1)]
    posts = json.loads((fixtures_dir / "news/app-wp-tola.json").read_bytes())
    posts[0]["content"]["rendered"] = posts[0]["content"]["rendered"].replace("Rs1,115", "Rs1,116")   # an edit
    fake_transport.add(WP, match="prefix", headers={"Content-Type": "application/json"},
                       body=json.dumps(posts).encode())
    frozen_clock.advance(minutes=15)
    assert [(f.items_new, f.items_updated) for f in collect("feed_app_wp_tola", ctx, writer).fetch_logs] == [(0, 1)]
    v1, v2 = reader.news_versions("src_app", "1234567")
    assert v2.version == 2 and v2.first_stored_at == v1.first_stored_at


def test_cursors_overlap_30_minutes_and_gdelt_is_spaced(ctx, writer, fake_transport, frozen_clock, sleeps):
    collect("feed_app_wp_tola", ctx, writer)
    assert query(requests_to(fake_transport, WP)[-1][0])["modified_after"] == ["2026-10-26T13:00:00Z"]   # last 24 h
    r1, r2 = collect("feed_gdelt", ctx, writer), collect("feed_gdelt", ctx, writer)
    assert sleeps == [5.0]                                            # at most one GDELT request per 5 s
    assert r1.fetch_logs[0].items_new == 3 and r2.fetch_logs[0].items_skipped == 3     # same links, same titles
    frozen_clock.advance(minutes=15)
    collect("feed_app_wp_tola", ctx, writer)
    q = query(requests_to(fake_transport, WP)[-1][0])
    assert q["modified_after"] == ["2026-10-27T12:30:00Z"] and q["search"] == ["tola"] and "overlap_minutes" not in q
    frozen_clock.advance(minutes=45)
    collect("feed_gdelt", ctx, writer)
    q = query(requests_to(fake_transport, GDELT)[-1][0])
    assert (q["startdatetime"], q["enddatetime"]) == (["20261027123000"], ["20261027140000"])


def test_old_items_and_the_next_run_asks_back_to_the_last_good_fetch(ctx, writer, reader, frozen_clock,
                                                                       fake_transport):
    collect("feed_gdelt", ctx, writer)
    old = [i.title for i in reader.news_first_stored_between(None, "2026-10-27T13:00:00Z", mode="test") if i.is_old]
    assert old == ["(Illustrative) Central banks keep buying gold"]     # seen 77 h after publishing
    frozen_clock.advance(hours=6)                                        # the next run, 6 h later
    log = collect("feed_gdelt", ctx, writer).fetch_logs[0]
    assert (log.outcome, log.problem) == ("ok", None)
    q = query(requests_to(fake_transport, GDELT)[-1][0])
    assert (q["startdatetime"], q["enddatetime"]) == (["20261027123000"], ["20261027190000"])   # minus 30 min


@pytest.mark.parametrize("route,outcome,paused", [
    (dict(status=503, body=b""), "http_error", False), (dict(status=403, body=b""), "http_error", True),
    (dict(status=401, body=b""), "http_error", True),
    (dict(headers={"Content-Type": "text/html"}, body=b"<html>Just a moment...</html>"), "bad_content", False)])
def test_feed_failures_are_logged_never_retried(ctx, writer, reader, fake_transport, route, outcome, paused):
    fake_transport.add(BR, **route)
    r = collect("feed_brecorder_latest", ctx, writer)
    assert [f.outcome for f in r.fetch_logs] == [outcome] and r.news == () and len(requests_to(fake_transport, BR)) == 1
    assert bool((reader.state("source", "src_brecorder") or {}).get("paused")) is paused


def test_a_blocked_source_stays_paused_until_you_resume_it(ctx, writer, reader, fake_transport):
    fed = "https://www.federalreserve.gov/feeds"
    fake_transport.add(fed + "/press_monetary.xml", status=403, body=b"")
    assert [f.outcome for f in collect("feed_fed_monetary", ctx, writer).fetch_logs] == ["http_error"]
    alert = reader.state("alert", "source_paused:src_fed")
    assert alert["open"] and "is paused: the site answered HTTP 403" in alert["text"]
    r = collect("feed_fed_monetary", ctx, writer)                       # no request while paused; one alert
    assert [f.outcome for f in r.fetch_logs] == ["source_paused"] and len(requests_to(fake_transport, fed)) == 1
    assert reader.conn.execute("SELECT COUNT(*) FROM state WHERE kind = 'alert'").fetchone()[0] == 1
    writer.append_state("source", "src_fed", {"paused": False, "reason": "resumed by you"})
    fake_transport.routes.pop(0)
    assert [f.outcome for f in collect("feed_fed_monetary", ctx, writer).fetch_logs] == ["ok"]
    with pytest.raises(ValueError):
        news.FeedCollector("feed_gold_api_xau").collect(ctx)           # not a news feed
    assert [news.FeedCollector(f).name for f in ("feed_gdelt", "feed_app_wp_tola", "feed_fed_monetary")] == \
        ["gdelt", "wp_rest", "rss"]


@pytest.mark.parametrize("headers,wait", [({"Retry-After": "120"}, 120), ({}, None),
                                          ({"retry-after": "Tue, 27 Oct 2026 13:05:00 GMT"}, 300),
                                          ({"Retry-After": "999999999"}, 24 * 3600)])
def test_retry_after_forms(reader, registries, headers, wait):
    _, _, st = backoff_state(registries.feed("feed_gdelt"), reader, parse_utc("2026-10-27T13:00:00Z"), 429,
                             headers)
    assert st["retry_after_seconds"] == wait and st["strikes"] == 1


def test_a_429_backs_the_feed_off(ctx, writer, reader, fake_transport, frozen_clock):
    fake_transport.add(GDELT, status=429, headers={"Retry-After": "7200"}, body=b"", match="prefix")
    assert [f.outcome for f in collect("feed_gdelt", ctx, writer).fetch_logs] == ["rate_limited"]
    assert reader.state("backoff", "feed_gdelt")["until"] == "2026-10-27T15:00:00Z"
    assert reader.state("source", "src_gdelt") is None                   # slow down is not a block
    frozen_clock.advance(hours=1)                                        # the next poll: no request at all
    n = len(requests_to(fake_transport, GDELT))
    log = collect("feed_gdelt", ctx, writer).fetch_logs[0]
    assert len(requests_to(fake_transport, GDELT)) == n and (log.outcome, log.http_status) == ("rate_limited", None)
    assert "2026-10-27T15:00:00Z" in log.problem.message
    fake_transport.routes.pop(0)                                         # the site answers normally again
    frozen_clock.advance(hours=1)
    assert [f.outcome for f in collect("feed_gdelt", ctx, writer).fetch_logs] == ["ok"]
    assert reader.state("backoff", "feed_gdelt")["open"] is False
    fake_transport.add(WP, status=429, body=b"", match="prefix")       # without Retry-After the wait doubles
    collect("feed_app_wp_tola", ctx, writer)
    first = reader.state("backoff", "feed_app_wp_tola")
    frozen_clock.set(first["until"])
    collect("feed_app_wp_tola", ctx, writer)
    assert (first["until"], reader.state("backoff", "feed_app_wp_tola")["until"]) == \
        ("2026-10-27T15:30:00Z", "2026-10-27T16:30:00Z")                 # 2 × 15 min, then 4 × 15 min


class WindowedGdelt:
    """GDELT stand-in: one article every `every` seconds in [start, end], newest first, at most maxrecords; those at a
    multiple of `untitled` seconds have no title."""

    def __init__(self, inner, every: int, untitled: int = 0):
        self.inner, self.every, self.untitled, self.windows = inner, every, untitled, []

    def __call__(self, url, headers, timeout):
        if not url.startswith(GDELT):
            return self.inner(url, headers, timeout)
        q = query(url)
        a, b = (datetime.strptime(q[k][0], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
                for k in ("startdatetime", "enddatetime"))
        self.windows.append((a, b))
        times = range(int(a.timestamp()) // self.every * self.every + self.every, int(b.timestamp()) + 1, self.every)
        arts = [{"url": f"https://example.com/a/{t}", "language": "English",
                 "title": "" if self.untitled and t % self.untitled == 0 else f"(Illustrative) story {t}",
                 "seendate": datetime.fromtimestamp(t, timezone.utc).strftime("%Y%m%dT%H%M%SZ")}
                for t in sorted(times, reverse=True)[:int(q["maxrecords"][0])]]
        return 200, {"Content-Type": "application/json"}, json.dumps({"articles": arts}).encode()


def test_a_full_gdelt_answer_is_halved_until_nothing_is_cut(ctx, writer, reader, fake_transport, frozen_clock):
    collect("feed_gdelt", ctx, writer)                              # 13:00: the recorded answer
    t = WindowedGdelt(fake_transport, every=20)
    frozen_clock.advance(hours=1)
    r = collect("feed_gdelt", dataclasses.replace(ctx, transport=t), writer)   # 12:30 to 14:00: 270 > 250
    assert [(a.strftime("%H:%M"), b.strftime("%H:%M")) for a, b in t.windows] == [
        ("12:30", "14:00"), ("12:30", "13:15"), ("13:15", "14:00")]
    assert len(r.news) == 270 and {(f.outcome, f.problem) for f in r.fetch_logs} == {("ok", None)}
    assert r.fetch_logs[0].items_new == 0                                # its cut answer is replaced by the halves
    assert not (reader.state("cursor", "feed_gdelt") or {}).get("open")


def test_refused_items_count_toward_a_full_gdelt_answer(ctx, writer, fake_transport, frozen_clock):
    collect("feed_gdelt", ctx, writer)
    t = WindowedGdelt(fake_transport, every=20, untitled=200)            # every tenth article is refused
    frozen_clock.advance(hours=1)
    collect("feed_gdelt", dataclasses.replace(ctx, transport=t), writer)
    assert len(t.windows) == 3, "250 articles, some refused, is still GDELT's maximum: the window is halved"


def test_when_the_request_budget_runs_out_the_rest_is_read_next_time(ctx, writer, reader, fake_transport,
                                                                       frozen_clock):
    t = WindowedGdelt(fake_transport, every=5)                           # a busy query: 12 a minute
    c = dataclasses.replace(ctx, transport=t)
    r = collect("feed_gdelt", c, writer)                            # 24 h window
    truncated = [f for f in r.fetch_logs if f.problem is not None and f.problem.code == "TRUNCATED"]
    assert len(r.fetch_logs) == news.MAX_REQUESTS_PER_COLLECT and len(truncated) == 2
    assert "read next time" in truncated[0].problem.message
    assert reader.state("cursor", "feed_gdelt")["since"] == "2026-10-26T13:00:00Z"
    frozen_clock.advance(hours=1)
    t.windows.clear()
    collect("feed_gdelt", c, writer)
    assert t.windows[0][0].strftime("%Y-%m-%dT%H:%M:%SZ") == "2026-10-26T13:00:00Z"    # asked from the cursor again


def test_wordpress_pages_are_all_read(ctx, writer, fake_transport):
    page1 = json.loads((fake_transport.root / "news/app-wp-tola.json").read_bytes())
    page2 = [dict(p, id=int(p["id"]) + 100000, link=p["link"] + "?p2", title={"rendered": f"(Illustrative) Two {n}"})
             for n, p in enumerate(page1)]
    seen = []

    def transport(url, headers, timeout):
        if not url.startswith(WP):
            return fake_transport(url, headers, timeout)
        seen.append(url)
        return 200, {"Content-Type": "application/json", "X-WP-TotalPages": "2"}, \
            json.dumps(page2 if query(url).get("page") == ["2"] else page1).encode()

    r = collect("feed_app_wp_tola", dataclasses.replace(ctx, transport=transport), writer)
    assert ["page" in query(u) for u in seen] == [False, True] and query(seen[1])["page"] == ["2"]
    assert len(r.fetch_logs) == 2 and len(r.news) == len(page1) * 2
