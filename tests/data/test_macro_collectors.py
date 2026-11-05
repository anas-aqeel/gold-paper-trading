"""The macro collectors and the new news feeds on fixtures recorded on 5 Nov 2026 (trimmed): Treasury's par and real
yield curve CSVs, ECB's 90-day reference rates, CFTC's disaggregated report for COMEX gold, APP's interbank posts (the
backfill's fixture), and the Dawn, Express Tribune and ING THINK RSS feeds."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from goldpaper import cli
from goldpaper.data.collectors import macro, news
from goldpaper.data.collectors.base import run_collector
from goldpaper.data.collectors.prices import INTERBANK
from goldpaper.types import Observation

NOW = "2026-11-05T07:00:00Z"        # 12:00 PKT, Thu 5 Nov 2026
ECB = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"
CFTC = "https://publicreporting.cftc.gov/resource/72hh-3qpy.json"
TREASURY = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/2026/"
            "all?type=daily_treasury_yield_curve&")


@pytest.fixture(autouse=True)
def _now(frozen_clock):
    frozen_clock.set(NOW)


def collect(feed_id, ctx, writer):
    return run_collector(macro.MacroCollector(feed_id), ctx, writer)


def stored(reader, name):
    return [(o.observed_at, o.side, o.value) for o in
            reader.select(Observation, "observation", [("name = ?", name)], "observed_at, side")]


def test_treasury_yields_once_a_day(ctx, writer, reader, fake_transport):
    r = collect("feed_treasury_nominal", ctx, writer)
    assert r.problems == () and r.fetch_logs[0].items_new == 24
    url = fake_transport.requests[0][0]
    assert url.startswith(TREASURY) and "field_tdr_date_value=2026" in url and "_format=csv" in url
    assert stored(reader, "rates.us.yield_10y")[-2:] == [("2026-11-03T07:00:00Z", "level", "4.95"),
                                                         ("2026-11-04T07:00:00Z", "level", "4.90")]
    assert stored(reader, "rates.us.yield_3m")[-1] == ("2026-11-04T07:00:00Z", "level", "4.21")
    assert stored(reader, "rates.us.yield_1y")[-1] == ("2026-11-04T07:00:00Z", "level", "4.39")
    collect("feed_treasury_real", ctx, writer)
    assert stored(reader, "rates.us.real_yield_10y")[-1] == ("2026-11-04T07:00:00Z", "level", "2.64")
    again = collect("feed_treasury_nominal", ctx, writer)
    assert again.observations == () and again.fetch_logs[0].items_new == 0


def test_the_csv_of_early_january_is_still_last_years():
    """A new year's file is empty (an HTTP 200 with no body, read for 2027 on 5 Nov 2026) until its first close."""
    feed = {"url": "https://x.org/{year}/all", "params": {"field_tdr_date_value": "{year}"}, "kind": "treasury_csv"}
    for day, year in ((7, "2026"), (8, "2027")):
        assert macro.feed_url(feed, datetime(2027, 1, day, tzinfo=timezone.utc)).endswith(
            f"/{year}/all?field_tdr_date_value={year}")


def test_the_dollar_index_matches_the_hand_value(ctx, writer, reader):
    r = collect("feed_ecb_rates", ctx, writer)
    assert r.problems == () and [v for _, _, v in stored(reader, macro.DXY)] == [
        "102.3480", "101.8474", "101.8687", "101.2548"]   # 28 and 30 Oct, 3 and 4 Nov
    oct30 = reader.select(Observation, "observation", [("name = ?", macro.DXY)], "observed_at")[1]
    assert oct30.observed_at == "2026-10-30T07:00:00Z" and Decimal(oct30.value).quantize(Decimal("0.01")) == \
        Decimal("101.85")                                  # the plan's hand value for 30 Oct 2026
    assert oct30.extra["ecb_rates"] == {"CAD": "1.5606", "CHF": "0.9194", "GBP": "0.8338", "JPY": "175.68",
                                        "SEK": "10.978", "USD": "1.1172"}
    rates = {k: Decimal(v) for k, v in oct30.extra["ecb_rates"].items()}
    by_hand = (Decimal("50.14348112") * rates["USD"] ** Decimal("-0.576") * (rates["JPY"] / rates["USD"]) **
               Decimal("0.136") * (rates["USD"] / rates["GBP"]) ** Decimal("-0.119") * (rates["CAD"] / rates["USD"])
               ** Decimal("0.091") * (rates["SEK"] / rates["USD"]) ** Decimal("0.042") * (rates["CHF"] / rates["USD"])
               ** Decimal("0.036"))
    assert macro.dollar_index(rates).quantize(Decimal("1e-20")) == by_hand.quantize(Decimal("1e-20"))


def test_cftc_managed_money_and_a_second_fetch_is_conditional(ctx, writer, reader, fake_transport):
    r = collect("feed_cftc_gold", ctx, writer)
    assert r.problems == () and stored(reader, macro.COT)[-2:] == [("2026-10-27T07:00:00Z", "long", "122508"),
                                                                    ("2026-10-27T07:00:00Z", "short", "16946")]
    assert "088691" in fake_transport.requests[0][0] and len(stored(reader, macro.COT)) == 6
    again = collect("feed_cftc_gold", ctx, writer)
    assert fake_transport.requests[1][1]["If-None-Match"] == 'W/"cftc-gold-2026-10-27"'
    assert again.fetch_logs[0].outcome == "not_modified" and again.observations == ()


@pytest.mark.parametrize("feed_id, url, body", [
    ("feed_treasury_nominal", TREASURY, b'Date,"1 Mo","3 Mo","1 Yr"\n11/04/2026,4.01,4.21,4.39\n'),   # no 10 Yr
    ("feed_treasury_nominal", TREASURY, b'Date,"3 Mo","1 Yr","10 Yr"\n11/04/2026,4.21,N/A,4.90\n'),
    ("feed_ecb_rates", ECB, b'<?xml version="1.0"?><gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01"'
     b' xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref"><Cube><Cube time="2026-11-04"><Cube currency="USD" '
     b'rate="1.1267"/></Cube></Cube></gesmes:Envelope>'),                                            # no JPY and others
    ("feed_cftc_gold", CFTC, b'[{"report_date_as_yyyy_mm_dd": "2026-10-27T00:00:00.000", "market_and_exchange_names": '
     b'"SILVER - COMMODITY EXCHANGE INC.", "cftc_contract_market_code": "084691", "m_money_positions_long_all": "1", '
     b'"m_money_positions_short_all": "2"}]'),
])
def test_a_body_that_does_not_parse_stores_nothing(ctx, writer, reader, fake_transport, feed_id, url, body):
    ctype = {"feed_ecb_rates": "text/xml", "feed_cftc_gold": "application/json"}.get(feed_id, "text/csv")
    fake_transport.add(url, body=body, headers={"Content-Type": ctype}, match="prefix")
    r = collect(feed_id, ctx, writer)
    assert r.fetch_logs[0].outcome == "bad_content" and "nothing was stored" in r.problems[0].message
    assert r.observations == () and reader.select(Observation, "observation", [], "observed_at") == []


def test_a_403_pauses_the_source(ctx, writer, reader, fake_transport):
    fake_transport.add(ECB, status=403)
    assert collect("feed_ecb_rates", ctx, writer).fetch_logs[0].http_status == 403
    assert reader.state("source", "src_ecb")["paused"]
    assert collect("feed_ecb_rates", ctx, writer).fetch_logs[0].outcome == "source_paused"
    assert len(fake_transport.requests) == 1


def test_app_interbank_live_after_the_backfill(ctx, writer, reader, fake_transport, make_obs):
    writer.append_observations([make_obs(INTERBANK, "level", "276.75", "2026-10-30T11:22:47Z", source_id="src_app",
                                         source_tool="app_interbank", mode="test", extra={"backfill": "daily"})])
    r = collect("feed_app_interbank", ctx, writer)
    assert "after=2026-10-29T07%3A00%3A00Z" in fake_transport.requests[0][0]
    assert r.problems == () and [(o.observed_at, o.value, o.extra) for o in r.observations] == [
        ("2026-11-03T11:50:09Z", "276.71", {"url": "https://www.app.com.pk/business/rupee-gains-01-paisa-against-"
                                                   "dollar-49/"})]


def test_a_changed_app_post_fails_closed(ctx, writer, reader, fake_transport):
    fake_transport.add("https://www.app.com.pk/wp-json/wp/v2/posts?search=interbank", match="prefix", body=(
        b'[{"id": 9, "date_gmt": "2026-11-04T11:50:09", "link": "https://example.org/illustrative", "title": '
        b'{"rendered": "Rupee gains 02 paisa against Dollar"}, "content": {"rendered": "<p>(Illustrative) The rupee '
        b'ended the interbank day at 276.69.</p>"}}]'), headers={"Content-Type": "application/json"})
    r = collect("feed_app_interbank", ctx, writer)
    assert r.observations == () and r.problems[0].code == "UNKNOWN_VALUE" and "example.org" in r.problems[0].message


def test_a_yield_below_zero_is_not_suspect(writer, reader, make_obs):
    writer.append_observations([make_obs("rates.us.real_yield_10y", "level", "-0.25", "2026-11-04T07:00:00Z",
                                         source_id="src_us_treasury", source_tool="treasury_csv", mode="test")])
    assert reader.select(Observation, "observation", [], "observed_at")[0].status == "unverified"


def test_dawn_tribune_and_ing_feeds(ctx, writer):
    for feed_id, ids, first in [
        ("feed_dawn_business", ["2041620", "2042261"], "2026-11-02T12:08:35Z"),
        ("feed_tribune_business", ["2638670", "2638585"], "2026-11-04T12:43:21Z"),   # a two-digit year: 26 is 2026
        ("feed_ing_think", ["https://think.ing.com/articles/national-bank-of-poland-holds-rates-despite-higher-2027-"
                            "inflation-forecast", "https://think.ing.com/snaps/tech-now-accounts-for-two-thirds-of-the-"
                            "us-trade-deficit"], "2026-11-04T16:45:00Z")]:                 # dated by dc:date
        r = run_collector(news.FeedCollector(feed_id), ctx, writer)
        assert r.problems == () and [i.fixed_id for i in r.news] == ids and r.news[0].published_at == first, feed_id


def test_collect_all_runs_the_macro_feeds():
    names = [(type(c).__name__, getattr(c, "feed_id", None)) for c in cli._collectors("all")]
    assert [f for n, f in names if n == "MacroCollector"] == [
        "feed_app_interbank", "feed_treasury_nominal", "feed_treasury_real", "feed_ecb_rates", "feed_cftc_gold"]
    assert ("FeedCollector", "feed_ing_think") in names and [type(c).__name__ for c in cli._collectors("src_cftc")] == [
        "MacroCollector"]
