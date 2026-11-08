"""The voices' collectors on fixtures recorded on 7 Nov 2026, Kitco's and ING's article pages on 8 Nov (trimmed): the
text voices through the news collector (RSS, Blogger's Atom, Zeal's essay list, Kitco's news page; ING's and Kitco's
new items read on their own page), the odds and the survey through the voices collector (Kalshi's gold and Fed ladders,
the LBMA forecast survey), and Kitco's gold quote."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from goldpaper.data.collectors import macro, news, voices
from goldpaper.data.collectors.base import run_collector
from goldpaper.data.db import read_article
from goldpaper.data.dedupe import normalise_text
from goldpaper.types import NewsItem, Observation

NOW = "2026-11-07T07:00:00Z"        # 12:00 PKT, Sat 7 Nov 2026
KALSHI = "https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker=KXGOLDD&status=open&limit=1000"
LBMA = "https://www.lbma.org.uk/forecast-survey-2026/analysts-forecasts"
KITCO, BUILD = "https://www.kitco.com/news", "-Q4aBKto1rNqRTzLpAOLL"
ROUTE = f"https://www.kitco.com/_next/data/{BUILD}/"
KITCO_PATHS = ["/news/article/2026-11-06/democrats-midterm-sweep-gives-gold-boost-federal-reserve-still-holds-cards",
               "/news/article/2026-11-06/wall-street-split-gold-following-dems-midterm-rout-main-street-bulls",
               "/opinion/2026-11-06/bond-market-telling-two-stories-and-gold-listening"]
ING = "https://think.ing.com/articles/national-bank-of-poland-holds-rates-despite-higher-2027-inflation-forecast/"
CHALLENGE = dict(headers={"Content-Type": "text/html"}, body=b"<html>Just a moment...</html>")


@pytest.fixture(autouse=True)
def _now(frozen_clock):
    frozen_clock.set(NOW)


def collect(feed_id, ctx, writer):
    kind = ctx.registries.feed(feed_id)["kind"]
    return run_collector((voices.KitcoSpotCollector if kind == "kitco_spot" else voices.VoicesCollector
                          if kind in voices.KINDS else news.FeedCollector)(feed_id), ctx, writer)


def urls(fake_transport):
    return [u for u, _ in fake_transport.requests]


def stored(reader):
    return reader.select(NewsItem, "news_item", [], "item_id")


def rows(reader, name):
    return reader.select(Observation, "observation", [("name = ?", name)], "observed_at, observation_id")


@pytest.mark.parametrize("feed_id, ids, first", [
    ("feed_saxo_hansen", ["{90C331B6-9FA2-443E-8081-EDF010FC2E8B}", "{968C1170-457F-4305-9043-C9F3BB45DAA6}"],
     "2026-11-06T11:00:00Z"),                        # Ole Hansen's two notes; the podcast by another author is left out
    ("feed_cpm_substack", ["https://cpmgroup.substack.com/p/gold-and-silver-what-could-bring",
                           "https://cpmgroup.substack.com/p/gold-and-silvers-wild-ride-what-investor"],
     "2026-11-05T17:49:27Z"),
    ("feed_marc_to_market", ["https://www.marctomarket.com/2026/11/us-jobs-report-competes-with-unsettled.html",
                             "https://www.marctomarket.com/2026/11/boe-initiates-tightening-cycle-with.html"],
     "2026-11-06T11:47:41Z"),                        # Atom: the alternate link, published at -05:00
    ("feed_robin_brooks", ["https://robinjbrooks.substack.com/p/how-the-war-with-iran-ends"], "2026-11-06T10:01:09Z"),
    ("feed_zeal_essays", ["https://www.zealllc.com/2026/gldelcrb.htm", "https://www.zealllc.com/2026/gdskhtsp.htm",
                          "https://www.zealllc.com/2026/gdskwr26.htm"], "2026-11-06T07:00:00Z"),   # a date: noon PKT
    ("feed_kitco_podcast", ["Buzzsprout-20084321", "Buzzsprout-20074423"], "2026-11-06T16:00:00Z"),
    ("feed_ing_think", ["https://think.ing.com/articles/national-bank-of-poland-holds-rates-despite-higher-2027-"
                        "inflation-forecast", "https://think.ing.com/snaps/tech-now-accounts-for-two-thirds-of-the-"
                        "us-trade-deficit"], "2026-11-04T16:45:00Z"),
])
def test_text_voices_are_news_items_of_the_voices_category(ctx, writer, feed_id, ids, first):
    r = collect(feed_id, ctx, writer)
    assert r.problems == () and [i.fixed_id for i in r.news] == ids and r.news[0].published_at == first
    assert all(i.categories[0] == voices.VOICES for i in r.news), "the feed's own category comes first"


def test_kitco_text_older_than_its_30_days_is_not_written_again(ctx, writer, frozen_clock, settings, fake_transport):
    """Kitco's feeds list items published more than 30 days ago (an episode of 4 Nov, 18:00 UTC; a commentary of 6 Nov,
    20:41 UTC): they get no text file, so a pruned text stays pruned."""
    frozen_clock.set("2026-12-05T07:00:00Z")
    new, old = collect("feed_kitco_podcast", ctx, writer).news
    assert [(settings.articles_dir / i.text_ref).is_file() for i in (new, old)] == [True, False]
    body = (fake_transport.root / "voices/kitco-article.json").read_bytes()      # the commentary's own text
    fake_transport.add(ROUTE + "opinion/", match="prefix", headers={"Content-Type": "application/json"},
                       body=body.replace(b"Ernest Hoffman", b"(Illustrative) A commentator"))
    frozen_clock.set("2026-12-06T21:00:00Z")
    items = collect("feed_kitco_news", ctx, writer).news
    assert [(settings.articles_dir / i.text_ref).is_file() for i in items] == [True, True, False]


def test_kitco_news_page_and_article_parsers(fixtures_dir, registries):
    feed = registries.feed("feed_kitco_news")
    items, problems = news.parse_kitco((fixtures_dir / "voices/kitco-news.html").read_bytes(), feed)
    assert problems == [] and [i.fixed_id for i in items] == ["237064", "237063", "237052"], "no Reuters wire"
    assert [i.url for i in items] == ["https://www.kitco.com" + p for p in KITCO_PATHS]
    assert (items[1].published_at, items[1].modified_at) == ("2026-11-06T22:33:36Z", "2026-11-06T22:42:52Z")  # -05:00
    assert items[1].title.startswith("Wall Street split on gold") and items[1].text is None, "titles only"
    for page in (b"<html>no data</html>", b'<script id="__NEXT_DATA__" type="application/json">{"props": {}}</script>'):
        assert news.parse_kitco(page, feed)[1][0].field == "body"                     # no list, or no buildId
    text = news.kitco_article((fixtures_dir / "voices/kitco-article.json").read_bytes())
    assert text.startswith('By Ernest Hoffman. <p><meta charset="utf-8">(Kitco News) – Gold prices staged')
    assert "Four experts, or 31%, expected" in text, "the survey's counts are only prose, never JSON fields"


def test_kitco_news_reads_each_new_article_once(ctx, writer, reader, fake_transport, settings, sleeps):
    r = collect("feed_kitco_news", ctx, writer)
    assert r.problems == () and [i.fixed_id for i in r.news] == ["237064", "237063", "237052"]
    assert urls(fake_transport) == [KITCO] + [f"{ROUTE[:-1]}{p}.json" for p in KITCO_PATHS]
    assert {h["User-Agent"] for _, h in fake_transport.requests} == {settings.user_agent}
    assert sleeps == [10.0, 20.0, 30.0], "10 s apart on the host (the frozen clock does not move)"
    assert [(lg.feed_id, lg.outcome) for lg in r.fetch_logs] == [("feed_kitco_news", "ok")] + [
        ("feed_kitco_news:article", "ok")] * 3, "an article's row stays out of the feed's coverage and validators"
    text = read_article(settings.articles_dir, reader.news_versions("src_kitco", "237063")[0].text_ref)
    assert text.startswith("By Ernest Hoffman. (Kitco News) – Gold prices staged") and "212 votes were cast" in text
    again = collect("feed_kitco_news", ctx, writer)
    assert again.news == () and len(fake_transport.requests) == 5, "a stored item's article is never read again"
    assert len(stored(reader)) == 3


@pytest.mark.parametrize("route, why", [
    (dict(status=404, headers={"Content-Type": "text/html"}, body=b"Not found"), "HTTP 404"),   # e.g. a new buildId
    (CHALLENGE, "Unexpected content type"),
    (dict(headers={"Content-Type": "application/json"}, body=b'{"pageProps": {"dehydratedState": {"queries": []}}}'),
     "could not be read"),
    (dict(headers={"Content-Type": "application/json"}, body=b'{"pageProps": {"dehydratedState": {"queries": [{'
                                                              b'"queryKey": ["nodeByUrlAlias"], "state": {"data": {'
                                                              b'"nodeByUrlAlias": {"title": "x"}}}}]}}}'),
     "no article body found")])
def test_a_kitco_article_not_read_keeps_its_title_once(ctx, writer, reader, fake_transport, route, why):
    """No stall, no buildId re-read (the next collection reads a fresh page): the item is stored by its title, with
    the problem, and its article is never asked again."""
    fake_transport.add(ROUTE + "opinion/", match="prefix", **route)
    r = collect("feed_kitco_news", ctx, writer)
    assert len(stored(reader)) == 3 and [p.code for p in r.problems] == ["SOURCE_FAILED"]
    assert why in r.problems[0].message
    assert reader.news_versions("src_kitco", "237052")[0].text_ref is None and r.fetch_logs[0].outcome == "ok"
    collect("feed_kitco_news", ctx, writer)
    assert len(fake_transport.requests) == 5 and reader.state("source", "src_kitco") is None


@pytest.mark.parametrize("route", [dict(status=403), CHALLENGE])
def test_a_blocked_or_changed_kitco_page_stores_nothing(ctx, writer, reader, fake_transport, route):
    fake_transport.add(KITCO, **route)
    r = collect("feed_kitco_news", ctx, writer)
    assert r.news == () and stored(reader) == [] and len(fake_transport.requests) == 1
    assert bool((reader.state("source", "src_kitco") or {}).get("paused")) is (route.get("status") == 403)


@pytest.mark.parametrize("route, outcome", [(dict(status=403), "http_error"), (dict(status=429), "rate_limited"),
                                            (dict(status=503), "ok"), (dict(error="timed out"), "ok")])
def test_a_block_or_no_answer_leaves_that_article_and_the_rest_for_next_time(ctx, writer, reader, fake_transport,
                                                                            frozen_clock, route, outcome):
    """What was read is kept; a 401/403/429 pauses or backs off and its feed read is no good fetch; the feed's
    validators are not kept, so the next collection reads the rest."""
    fake_transport.add(ROUTE + KITCO_PATHS[1][1:], match="prefix", **route)          # the second article
    r = collect("feed_kitco_news", ctx, writer)
    assert [i.fixed_id for i in stored(reader)] == ["237064"] and len(fake_transport.requests) == 3
    log = r.fetch_logs[0]
    assert (log.outcome, log.problem.code, log.etag) == (outcome, "TRUNCATED", None)
    assert "2 new items wait" in log.problem.message
    assert (reader.last_good_fetch("feed_kitco_news") is None) is (outcome != "ok"), "a block's feed read is no good"
    assert bool((reader.state("source", "src_kitco") or {}).get("paused")) is (route.get("status") == 403)
    assert bool((reader.state("backoff", "feed_kitco_news") or {}).get("open")) is (route.get("status") == 429)
    fake_transport.routes.pop(0)
    writer.append_state("source", "src_kitco", {"paused": False, "reason": "resumed by you"})
    frozen_clock.advance(hours=7)                                                      # past any back-off
    collect("feed_kitco_news", ctx, writer)
    assert len(stored(reader)) == 3 and len(fake_transport.requests) == 6


def test_ing_stores_each_new_notes_body_once(ctx, writer, reader, fake_transport, settings):
    r = collect("feed_ing_think", ctx, writer)
    assert r.problems == () and urls(fake_transport)[1:] == [ING, "https://think.ing.com/snaps/tech-now-accounts-for-"
                                                             "two-thirds-of-the-us-trade-deficit/"]
    text = read_article(settings.articles_dir, reader.news_versions("src_ing", ING[:-1])[0].text_ref)
    assert text.startswith("NBP leaves rates unchanged despite high inflation expected in 2027 In line with our")
    assert text.endswith("from 4.1% YoY in the second quarter.") and "National Bank of Poland's" in text
    assert "Home" not in text and "Rafal Benecki" not in text, "the page's menus and author cards stay out"
    again = collect("feed_ing_think", ctx, writer)
    assert len(fake_transport.requests) == 4 and again.news == () and len(stored(reader)) == 2


@pytest.mark.parametrize("route, why", [
    (dict(headers={"Content-Type": "text/html"}, body=b"<html><nav>Home</nav><p>Moved</p></html>"),
     "no article body found; kept as the feed gives it."),
    (dict(headers={"Content-Type": "text/html"}, body=b'<div class="content_builder"><p>Body</p><div>Share'),
     "no article body found"),                                                # a missing </div>: no certain body
    (dict(status=404, headers={"Content-Type": "text/html"}, body=b""), "HTTP 404")])
def test_ing_keeps_the_feed_text_when_the_rule_finds_no_body(ctx, writer, reader, fake_transport, settings, route,
                                                             why):
    fake_transport.add(ING, **route)
    r = collect("feed_ing_think", ctx, writer)
    assert [(p.code, why in p.message) for p in r.problems] == [("SOURCE_FAILED", True)]
    text = read_article(settings.articles_dir, reader.news_versions("src_ing", ING[:-1])[0].text_ref)
    assert text.startswith("CENTRAL AND EASTERN EUROPE: The National Bank of Poland (NBP) kept rates unchanged")
    assert len(stored(reader)) == 2 and r.fetch_logs[0].outcome == "ok"
    collect("feed_ing_think", ctx, writer)
    assert len(fake_transport.requests) == 4, "never asked again"


def test_a_429_on_an_ing_page_leaves_its_notes_for_the_next_collection(ctx, writer, reader, fake_transport,
                                                                      frozen_clock):
    """The feed read is no good fetch, so its ETag is not sent next time and the notes are not lost to a 304."""
    fake_transport.add("https://think.ing.com/rss/", file="news/ing-think.xml",
                       headers={"Content-Type": "text/xml", "ETag": '"ing-1"'})
    fake_transport.add(ING, status=429, headers={"Retry-After": "60"})
    r = collect("feed_ing_think", ctx, writer)
    assert stored(reader) == [] and r.fetch_logs[0].outcome == "rate_limited"
    assert reader.last_good_fetch("feed_ing_think") is None
    fake_transport.routes.pop(0)
    frozen_clock.advance(minutes=120)
    collect("feed_ing_think", ctx, writer)
    assert len(stored(reader)) == 2 and "If-None-Match" not in fake_transport.requests[2][1]


def test_an_item_off_the_feeds_host_is_never_fetched(ctx, writer, reader, fake_transport, fixtures_dir):
    rss = (fixtures_dir / "news/ing-think.xml").read_text().replace("https://think.ing.com/articles/national-bank",
                                                                    "https://example.org/articles/national-bank", 1)
    fake_transport.add("https://think.ing.com/rss/", body=rss.encode(), headers={"Content-Type": "text/xml"})
    r = collect("feed_ing_think", ctx, writer)
    assert r.problems == () and len(stored(reader)) == 2 and not any("example.org" in u for u in urls(fake_transport))


def test_at_most_eight_pages_a_collect_the_rest_next_time(ctx, writer, reader, fake_transport, fixtures_dir):
    rss = (fixtures_dir / "news/ing-think.xml").read_text()
    item = rss[rss.index("<item>"):rss.index("</item>") + 7]
    many = rss.replace(item, "".join(item.replace("bank-of-poland", f"bank-of-poland-{n}") for n in range(10)), 1)
    fake_transport.add("https://think.ing.com/rss/", body=many.encode(),
                       headers={"Content-Type": "text/xml", "ETag": '"ing-1"'})
    r = collect("feed_ing_think", ctx, writer)
    assert len(stored(reader)) == 8 and len(fake_transport.requests) == 9 and r.fetch_logs[0].etag is None
    assert r.fetch_logs[0].problem.code == "TRUNCATED" and "3 new items wait" in r.fetch_logs[0].problem.message
    collect("feed_ing_think", ctx, writer)          # asked without its ETag, so not 'not modified'
    assert len(stored(reader)) == 11 and "If-None-Match" not in fake_transport.requests[9][1]


@pytest.mark.parametrize("page, body", [
    (b'<nav>Menu</nav><div class="content_builder"><p>A &lt;b&gt; &amp; <b>c</b></p><noscript>Turn on JS</noscript>'
     b'<template>T</template><script>var x = "<div>";</script><style>p {}</style><nav>Jump to</nav><footer>Share'
     b'</footer>d</div><div class="share">Share X LinkedIn</div>', "A <b> & c d"),
    (b'<div class="content_builder"><p>Body</p><div class="share">Share X LinkedIn</div>', ""),   # a missing </div>
    (b'<div class="col"><div class="content_builder"><div class="row"><p>Body</p></div><div class="share">Share X'
     b'</div></div>', ""),                     # an unclosed inner div: the block would run on into the share links
    (b'<div class="other">x</div>', "")])
def test_the_page_rule_finds_the_body_only_or_none(registries, page, body):
    assert normalise_text(news.page_text(page, registries.feed("feed_ing_think")["article_body"])) == body


def test_kitcos_gold_quote_is_its_own_series(ctx, writer, reader, fake_transport, registries, frozen_clock):
    frozen_clock.set("2026-11-08T03:10:00Z")
    r = collect("feed_kitco_spot", ctx, writer)
    (o,) = r.observations
    assert (o.name, o.side, o.value, o.unit, o.source_id) == ("gold.world.spot.usd_oz.kitco", "spot", "4071.1000",
                                                              "USD/oz", "src_kitco")
    assert o.source_ts == o.observed_at == "2026-11-08T03:09:00Z", "its epoch timestamp, 1794107340"
    assert o.extra == {"bid": "4070.1", "ask": "4072.1"} and reader.latest_observation(
        "gold.world.spot.usd_oz", "spot") is None, "it never sets world spot"
    assert not voices.is_voice(registries.feed("feed_kitco_spot"))
    silver = (fake_transport.root / "voices/kitco-precious-metals.html").read_bytes().replace(b'"AU"', b'"AG"')
    fake_transport.add("https://www.kitco.com/price/precious-metals", body=silver,
                       headers={"Content-Type": "text/html"})
    r = collect("feed_kitco_spot", ctx, writer)
    assert r.fetch_logs[0].outcome == "bad_content" and "nothing was stored" in r.problems[0].message


def test_saxo_keeps_only_ole_hansen_and_zeal_reads_latin_1(registries):
    saxo = registries.feed("feed_saxo_hansen")
    item = (b'<rss version="2.0" xmlns:a10="http://www.w3.org/2005/Atom"><channel><item><guid>%s</guid><title>'
            b'(Illustrative) A note</title><a10:author><a10:name>%s</a10:name></a10:author></item></channel></rss>')
    for author, kept in ((b"Ole Hansen", 1), (b"John J. Hardy", 0), (b"", 0)):
        assert len(news.parse_rss(item % (b"{A}", author), saxo)[0]) == kept, author
    zeal = registries.feed("feed_zeal_essays")
    items, problems = news.parse_zeal(b'<a href="2026/cafe.htm">Caf\xe9 Gold (Illustrative)</a></font>\n'
                                      b'<font size="1" color="#999999">11.6.26</font>', zeal)
    assert problems == [] and [(i.title, i.url) for i in items] == [("Café Gold (Illustrative)",
                                                                    "https://www.zealllc.com/2026/cafe.htm")]
    assert news.parse_zeal(b"<html>no essays</html>", zeal)[1][0].field == "body"


def test_kalshi_keeps_the_nearest_settlement_with_a_two_sided_price(ctx, writer, reader):
    r = collect("feed_kalshi_gold", ctx, writer)
    got = [(o.extra["strike"], o.value, o.extra["bid"], o.extra["ask"]) for o in r.observations]
    assert r.problems == () and len(got) == 10 and got[:2] == [("4205", "0.0350", "0.0200", "0.0500"),
                                                               ("4155", "0.1000", "0.0800", "0.1200")]
    o = r.observations[0]
    assert (o.name, o.side, o.unit, o.source_ts, o.observed_at) == ("odds.gold.kalshi", "above", "prob", None, NOW)
    assert o.extra["settles_at"] == "2026-11-09T22:00:00Z" and o.extra["market"] == "KXGOLDD-26NOV0917-T4205"
    fed = collect("feed_kalshi_fed", ctx, writer).observations    # 9 Dec's five strikes, not 27 Jan's two
    assert [(o.extra["strike"], o.value) for o in fed] == [("4.5", "0.0050"), ("4.25", "0.0150"), ("4", "0.7750"),
                                                           ("3.75", "0.9850"), ("3.5", "0.9850")]
    assert {o.extra["settles_at"] for o in fed} == {"2026-12-09T18:55:00Z"}
    again = collect("feed_kalshi_gold", ctx, writer)
    assert again.fetch_logs[0].items_new == 10 and len(rows(reader, "odds.gold.kalshi")) == 20, "odds at every fetch"


@pytest.mark.parametrize("bid, ask, price", [
    ("0.51", "0.54", Decimal("0.525")), ("0", "0.01", Decimal("0.005")), (Decimal("0.08"), Decimal("0.09"),
                                                                          Decimal("0.085")),
    ("0.52", "0.84", None), (None, "0.99", None), ("0", "0", None), ("0.99", "1.01", None),   # wide, one-sided, empty
])
def test_a_chance_is_the_middle_of_a_tight_two_sided_quote(bid, ask, price):
    assert voices._price(bid, ask) == price


def test_the_lbma_survey_once_per_analyst_and_page_date(ctx, writer, reader):
    r = collect("feed_lbma_survey", ctx, writer)
    assert r.problems == () and r.fetch_logs[0].url == LBMA
    got = {(o.extra["analyst"], o.side): o.value for o in r.observations}
    assert len(got) == 12 and got["Bart Melek", "average"] == "4213.00" and got["Bart Melek", "low"] == "3920.00"
    assert got["LBMA consensus", "average"] == "4154.33"      # (4,000 + 4,213 + 4,250) / 3; silver left out
    assert (got["LBMA consensus", "high"], got["LBMA consensus", "low"]) == ("4908.33", "3706.67")
    assert {(o.observed_at, o.unit, o.extra["year"]) for o in r.observations} == {("2026-01-20T12:49:34Z", "USD/oz",
                                                                                     "2026")}
    assert collect("feed_lbma_survey", ctx, writer).observations == () and len(rows(reader, "forecast.gold.lbma")) == 12


def test_the_survey_page_of_the_year_a_month_on():
    feed = {"url": "https://x.org/forecast-survey-{year}/analysts-forecasts", "params": {}, "kind": "lbma_html",
            "year_lag_days": 31}
    for day, year in (((2027, 1, 31), "2026"), ((2027, 2, 1), "2027")):
        assert macro.feed_url(feed, datetime(*day, tzinfo=timezone.utc)).endswith(f"-{year}/analysts-forecasts")


@pytest.mark.parametrize("feed_id, url, body, ctype, why", [
    ("feed_kalshi_gold", KALSHI, b'{"cursor": "", "markets": [', "application/json", "JSONDecodeError"),   # cut off
    ("feed_kalshi_gold", KALSHI, b'{"cursor": "", "markets": []}', "application/json", "no open 'above' market"),
    ("feed_lbma_survey", LBMA, b"<html><body>Survey coming soon</body></html>", "text/html", "no gold forecasts"),
    ("feed_lbma_survey", LBMA, b"<html>x-show=\"selectedPanel == 'gold'\" x-show=\"selectedPanel == 'silver'\" "
     b"forecast-survey-2027/ \"dateModified\":\"2027-01-20T12:49:34\"</html>", "text/html", "has no time zone"),
])
def test_a_failed_or_reset_fetch_stores_nothing(ctx, writer, reader, fake_transport, feed_id, url, body, ctype, why):
    fake_transport.add(url, body=body, headers={"Content-Type": ctype})
    r = collect(feed_id, ctx, writer)
    assert r.fetch_logs[0].outcome == "bad_content" and why in r.problems[0].message
    assert "nothing was stored" in r.problems[0].message
    assert reader.select(Observation, "observation", [], "observed_at") == []
    fake_transport.add(url, error="connection reset by peer")
    r = collect(feed_id, ctx, writer)
    assert r.fetch_logs[0].outcome == "network_error" and r.observations == ()


def test_a_403_pauses_kalshi_for_both_series(ctx, writer, reader, fake_transport):
    fake_transport.add(KALSHI, status=403)
    assert collect("feed_kalshi_gold", ctx, writer).fetch_logs[0].http_status == 403
    assert reader.state("source", "src_kalshi")["paused"]
    assert collect("feed_kalshi_fed", ctx, writer).fetch_logs[0].outcome == "source_paused"
    assert len(fake_transport.requests) == 1
