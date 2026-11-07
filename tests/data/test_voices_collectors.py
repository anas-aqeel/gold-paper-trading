"""The voices' collectors on fixtures recorded on 7 Nov 2026 (trimmed): the text voices through the news collector (RSS,
Blogger's Atom, Zeal's essay list) and the odds and the survey through the voices collector (Kalshi's gold and Fed
ladders, Polymarket's gold events, the LBMA forecast survey)."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from goldpaper.data.collectors import macro, news, voices
from goldpaper.data.collectors.base import run_collector
from goldpaper.types import Observation

NOW = "2026-11-07T07:00:00Z"        # 12:00 PKT, Sat 7 Nov 2026
KALSHI = "https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker=KXGOLDD&status=open&limit=1000"
LBMA = "https://www.lbma.org.uk/forecast-survey-2026/analysts-forecasts"


@pytest.fixture(autouse=True)
def _now(frozen_clock):
    frozen_clock.set(NOW)


def collect(feed_id, ctx, writer):
    kind = ctx.registries.feed(feed_id)["kind"]
    return run_collector((voices.VoicesCollector if kind in voices.KINDS else news.FeedCollector)(feed_id), ctx, writer)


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


def test_polymarket_keeps_open_priced_hit_markets(ctx, writer):
    r = collect("feed_polymarket_gold", ctx, writer)
    assert r.problems == () and [(o.side, o.extra["strike"], o.value, o.extra["settles_at"]) for o in r.observations] \
        == [("low", "3500", "0.0850", "2027-01-01T04:59:00Z"), ("high", "5000", "0.0615", "2027-01-01T04:59:00Z"),
            ("high", "4500", "0.1060", "2026-12-01T04:59:59Z"), ("low", "3600", "0.0850", "2026-12-01T04:59:59Z")]
    # left out: no bid ($4,500 by December), wide ($4,200 and $3,800), closed ($4,100), not a level (up or down,
    # alchemy)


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
