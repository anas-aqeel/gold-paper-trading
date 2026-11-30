"""The one-off backfill on recorded fixtures: NBP's gold prices and dollar rates (26 Oct to 4 Nov 2026), the
Bundesbank's USD/PKR (25 Sep to 31 Oct 2026), APP's interbank posts (two closes and a gold-price post, 3 Nov 2026) and
gold-api's /history in its documented format (Illustrative)."""
from __future__ import annotations

import json
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import pytest

from goldpaper import cli
from goldpaper.data import backfill
from goldpaper.data.collectors import news, prices
from goldpaper.data.collectors.base import run_collector
from goldpaper.data.http import HostThrottle
from goldpaper.types import Observation

NBP_GOLD = "https://api.nbp.pl/api/cenyzlota/"


def query(url):
    return parse_qs(urlsplit(url).query)


def stored(reader, name="gold.world.spot.usd_oz"):
    return reader.select(Observation, "observation", [("name = ?", name)], "observed_at")


def test_nbp_gives_daily_gold_in_dollars_a_year_a_query(ctx, writer, reader, fake_transport, frozen_clock):
    frozen_clock.set("2026-11-05T07:00:00Z")
    r = run_collector(backfill.Backfill(backfill.NBP), ctx, writer)
    asked = [u for u, _ in fake_transport.requests]
    assert r.problems == () and len(asked) == 2 * 14 and asked[:2] == [
        "https://api.nbp.pl/api/cenyzlota/2013-01-02/2013-12-31/?format=json",
        "https://api.nbp.pl/api/exchangerates/rates/a/usd/2013-01-02/2013-12-31/?format=json"]
    assert asked[-1].endswith("/usd/2026-01-01/2026-11-05/?format=json")
    rows = stored(reader)
    # NBP's price of day d is the business day before (p): PLN a gram (d) × 31.1034768 g ÷ PLN a dollar (p), dated p:
    # 27 Oct's 507.51 × 31.1034768 ÷ 26 Oct's 3.9293; 4 Nov's 496.76 × 31.1034768 ÷ 3 Nov's 3.9526; 4 Nov's market waits
    assert [(o.observed_at, o.value) for o in rows][::6] == [("2026-10-26T07:00:00Z", "4017.3378"),
                                                            ("2026-11-03T07:00:00Z", "3909.0632")]
    assert len(rows) == 7 and {(o.source_id, o.extra["backfill"]) for o in rows} == {("src_nbp", "daily")}


def test_a_years_last_market_day_is_priced_by_the_next_years_first_nbp_price(ctx, writer, reader, fake_transport,
                                                                            frozen_clock):
    frozen_clock.set("2014-01-03T07:00:00Z")
    json_ = {"Content-Type": "application/json"}
    for span, day, pln, usd in (("2013-01-02/2013-12-31", "2013-12-31", "320.00", "3.0"),
                                ("2014-01-01/2014-01-03", "2014-01-02", "421.00", "3.1")):
        fake_transport.add(f"{NBP_GOLD}{span}/?format=json", headers=json_,
                           body=f'[{{"data": "{day}", "cena": {pln}}}]'.encode())
        fake_transport.add(f"https://api.nbp.pl/api/exchangerates/rates/a/usd/{span}/?format=json", headers=json_,
                           body=f'{{"rates": [{{"effectiveDate": "{day}", "mid": {usd}}}]}}'.encode())
    run_collector(backfill.Backfill(backfill.NBP), ctx, writer)
    # 2 Jan 2014's 421.00 PLN a gram × 31.1034768 ÷ 31 Dec 2013's 3.0 = 4364.85458, dated 31 Dec; 2 Jan's market waits
    assert [(o.observed_at, o.value) for o in stored(reader)] == [("2013-12-31T07:00:00Z", "4364.8546")]


def test_rows_stop_at_the_first_collected_row_one_a_day_and_a_rerun_adds_nothing(ctx, writer, reader, make_obs,
                                                                                  frozen_clock):
    writer.append_observations([make_obs("gold.world.spot.usd_oz", "spot", "4000.00", "2026-10-28T09:00:00Z",
                                         mode="test")])
    frozen_clock.set("2026-11-05T07:00:00Z")
    run_collector(backfill.Backfill(backfill.NBP), ctx, writer)
    assert [(o.observed_at, o.value) for o in stored(reader) if o.source_id == "src_nbp"] == [
        ("2026-10-26T07:00:00Z", "4017.3378"), ("2026-10-27T07:00:00Z", "4002.4233")]
    again = run_collector(backfill.Backfill(backfill.NBP), ctx, writer)
    assert (again.observations, sum(f.items_new for f in again.fetch_logs)) == ((), 0)


def test_a_changed_nbp_answer_stores_nothing_and_says_why(ctx, writer, reader, fake_transport, frozen_clock):
    frozen_clock.set("2026-11-05T07:00:00Z")
    fake_transport.add(NBP_GOLD, body=b'[{"date": "2026-11-04", "price": 496.76}]',
                       headers={"Content-Type": "application/json"}, match="prefix")
    r = run_collector(backfill.Backfill(backfill.NBP), ctx, writer)
    assert [f.outcome for f in r.fetch_logs] == ["bad_content"] and "could not be read" in r.problems[0].message
    assert stored(reader) == []


def test_bundesbank_fills_the_rupee_days_app_has_not(ctx, writer, reader, fake_transport, frozen_clock):
    frozen_clock.set("2026-11-04T04:00:00Z")
    run_collector(backfill.Backfill(backfill.APP), ctx, writer)
    r = run_collector(backfill.Backfill(backfill.BUNDESBANK), ctx, writer)
    assert r.problems == () and "startPeriod=2013-01-02" in fake_transport.requests[-1][0]
    assert [(o.observed_at, o.value, o.source_id) for o in stored(reader, prices.INTERBANK)] == [
        ("2026-09-30T07:00:00Z", "277.2500", "src_bundesbank"), ("2026-10-15T07:00:00Z", "277.1000", "src_bundesbank"),
        ("2026-10-30T11:22:47Z", "276.75", "src_app"), ("2026-11-03T11:50:09Z", "276.71", "src_app")]


def test_gold_api_history_sends_the_key_in_a_header_only(ctx, writer, reader, fake_transport):
    r = run_collector(backfill.Backfill(backfill.GOLD_API, "test-key"), ctx, writer)
    asked = [(u, h) for u, h in fake_transport.requests if "/history" in u]
    assert len(asked) == backfill.GOLD_API_CALLS and all(h["x-api-key"] == "test-key" for _, h in asked)
    assert not any("test-key" in u for u, _ in asked) and not any("test-key" in (f.url or "") for f in r.fetch_logs)
    assert "groupBy=day" in asked[0][0] and "aggregation=avg" in asked[0][0]
    assert [(o.observed_at, o.value, o.source_id, o.extra["backfill"]) for o in stored(reader)] == [
        ("2025-11-05T07:00:00Z", "3990.2500", "src_gold_api", "daily"),
        ("2025-11-06T07:00:00Z", "3975.8000", "src_gold_api", "daily"),
        ("2026-10-26T07:00:00Z", "4012.4000", "src_gold_api", "daily")]


def test_gold_api_history_gives_world_silver_from_its_own_feed(ctx, writer, reader, fake_transport):
    """30 Nov: XAG's daily averages as world silver (the dashboard's chart and the gold/silver ratio)."""
    fake_transport.add("https://api.gold-api.com/history?symbol=XAG", match="prefix", body=b'[{"day": "2026-10-26", '
                       b'"avg_price": 48.25}]', headers={"Content-Type": "application/json"})
    run_collector(backfill.Backfill(backfill.GOLD_API_XAG, "test-key"), ctx, writer)
    assert [(o.observed_at, o.value, o.unit) for o in stored(reader, "silver.world.spot.usd_oz")] == [
        ("2026-10-26T07:00:00Z", "48.2500", "USD/oz")] and stored(reader) == []
    assert [b.feed_id for b in backfill.collectors("k")][:2] == [backfill.GOLD_API, backfill.GOLD_API_XAG]


def test_a_block_pauses_the_source_and_no_further_call_is_made(ctx, writer, reader, fake_transport):
    fake_transport.add("https://api.gold-api.com/history", status=403, match="prefix")
    r = run_collector(backfill.Backfill(backfill.GOLD_API, "test-key"), ctx, writer)
    assert [f.http_status for f in r.fetch_logs] == [403] and reader.state("source", "src_gold_api")["paused"]
    assert run_collector(backfill.Backfill(backfill.GOLD_API, "test-key"), ctx, writer).fetch_logs[0].outcome == \
        "source_paused"


def test_app_interbank_closes_one_a_day(ctx, writer, reader, fake_transport, frozen_clock):
    frozen_clock.set("2026-11-04T04:00:00Z")
    r = run_collector(backfill.Backfill(backfill.APP), ctx, writer)
    assert r.problems == () and "search=interbank" in fake_transport.requests[0][0] and \
        "after=" in fake_transport.requests[0][0]
    assert [(o.observed_at, o.value, o.unit, o.extra["backfill"]) for o in stored(reader, prices.INTERBANK)] == [
        ("2026-10-30T11:22:47Z", "276.75", "PKR/USD", "daily"), ("2026-11-03T11:50:09Z", "276.71", "PKR/USD", "daily")]


def test_a_changed_app_post_fails_closed(registries):
    feed = registries.feed(backfill.APP)
    post = (b'[{"id": 1, "date_gmt": "2026-11-04T11:50:09", "link": "https://example.org/illustrative", '
            b'"title": {"rendered": "Rupee gains 02 paisa against Dollar"}, "content": {"rendered": "<p>(Illustrative)'
            b' The rupee closed the interbank day at 276.69 to the dollar.</p>"}}]')
    rows, problems = prices.observations_from_app_interbank(news.parse_wp_rest(post, feed)[0], fetch_id="fch_1",
                                                            fetched_at="2026-11-04T12:00:00Z")
    assert rows == [] and problems[0].code == "UNKNOWN_VALUE" and "example.org" in problems[0].message


def test_cli_backfill_runs_nbp_app_and_the_bundesbank_without_a_key(cli_env, monkeypatch, writer, reader,
                                                                    fake_transport, frozen_clock, capsys):
    frozen_clock.set("2026-11-05T07:00:00Z")
    monkeypatch.setattr(cli, "_store", lambda s: reader)
    monkeypatch.setattr(cli, "_writer", lambda s: writer)
    monkeypatch.setattr(cli, "_transport", lambda: fake_transport)
    monkeypatch.setattr(cli, "read_secret", lambda name: None)
    monkeypatch.setattr(cli, "HostThrottle", lambda clock, state_dir: HostThrottle(clock, sleep=lambda s: None,
                                                                                state_dir=state_dir))
    assert cli.main(["backfill"]) == cli.OK
    assert {o.source_id for o in stored(reader)} == {"src_nbp"} and len(stored(reader, prices.INTERBANK)) == 4
    assert "No gold_api_key: world gold and silver history skipped" in capsys.readouterr().err


GOLD = "gold.pk.association.tola_24k"


def gold_posts(fixtures_dir, registries):
    return news.parse_wp_rest((fixtures_dir / "backfill/app-gold.json").read_bytes(),
                              registries.feed(backfill.APP_GOLD))[0]


def test_app_gold_rates_from_real_posts_2019_to_2026(fixtures_dir, registries):
    """APP's own posts (fetched 23 Nov 2026, cut to their first paragraphs), each year's wording: the 24-karat price
    a tola and the 10-gram one when it agrees; the twin cities' bullion table and a theft story are not rates."""
    got = {p.fixed_id: backfill.app_gold_rate(p.title, p.text) for p in gold_posts(fixtures_dir, registries)}
    assert got == {
        "169979": (Decimal("87200"), Decimal("74760"), None),       # 2019: 'traded at Rs 87, 200 per tola'
        "170226": (None, None, "not a gold-rate post"),             # 2019: a 24K/22K table, no price sentence
        "173959": (Decimal("86150"), None, None),       # its 10 g price, Rs 73,960, is 0.13% off: left out
        "267571": (Decimal("108850"), Decimal("93321"), None),      # 2020: 'traded at 108,850', no Rs
        "324632": (Decimal("104100"), None, None),                  # 2021: 'remained unchanged at'; 10 g with 22K
        "432669": (Decimal("125750"), Decimal("107810"), None),     # 2022: All Sindh Sarafa Jewellers Association
        "715181": (Decimal("215850"), Decimal("185057"), None),     # 2023, Lahore: 'to settle at'
        "900218": (Decimal("278400"), Decimal("238683"), None),     # 2024: 'new price settled at', no karat there
        "1128049": (Decimal("454262"), Decimal("389456"), None),    # 2025: 'by Rs10,700 to Rs454,262 compared to'
        "1250771": (None, None, "not a gold-rate post"),            # 2026: '17 tola gold ornaments' recovered
        "1306632": (Decimal("430836"), Decimal("369372"), None)}    # 2026: 'falling by Rs1,500 to Rs430,836'


@pytest.mark.parametrize("title, text, why", [
    ("(Illustrative) Gold steady, silver up", "<p>The price of per tola silver rose by Rs 20 to Rs 16,400.</p>",
     "no level"),
    ("(Illustrative) Gold rates for 22 karat", "<p>The price of 22 karat gold per tola rose to Rs 400,000.</p>",
     "no 24-karat tola rate"),
    ("(Illustrative) Gold price per 10 grams", "<p>The price of 10 grams of 24-karat gold rose to Rs 370,000.</p>",
     "no 24-karat tola rate"),
    ("(Illustrative) Gold price rises by Rs 2,000 per tola",
     "<p>The price of 24 karat gold per tola rose by Rs 2,000 on Monday.</p>", "no level"),
    ("(Illustrative) Gold prices differ", "<p>The price of 24 karat gold per tola was sold at Rs 430,000 in Karachi "
     "and traded at Rs 431,500 in Lahore.</p>", "two rates"),
    ("Gold rates up by Rs 400 to Rs 217,200 per tola", "<p>ISLAMABAD, Dec 19 (APP):The per tola price of 24 karat "
     "gold increased by Rs 400 and was sold at Rs 217,600 on Tuesday.</p>", "two rates"),   # APP, 19 Dec 2023
    ("Gold prices up by Rs.2,200 per tola", "<p>ISLAMABAD, Nov 23 (APP): The price of 24 karat per tola gold increased "
     "further by Rs.2,200 and was sold at Rs.182,700 on Saturday against its sale at Rs. 280,500. The price of 10 "
     "grams of 24 karat gold also went up by Rs.1,857 to Rs.242,370 from Rs.240,483.</p>", "two rates")])   # 2024
def test_anything_ambiguous_is_skipped_with_why(title, text, why):
    assert backfill.app_gold_rate(title, text) == (None, None, why)


def test_app_gold_pages_apps_whole_archive_one_rate_a_day(ctx, writer, reader, fake_transport, frozen_clock,
                                                         fixtures_dir, registries):
    frozen_clock.set("2026-11-23T08:00:00Z")
    first = backfill._urls(registries.feed(backfill.APP_GOLD), frozen_clock.now())[0]
    later = json.loads((fixtures_dir / "backfill/app-gold.json").read_bytes())[-1:]
    later[0] |= {"id": 1310802, "date_gmt": "2026-11-18T11:00:00", "content": {"rendered": later[0]["content"][
        "rendered"].replace("Rs430,836", "Rs420,836").replace("Rs369,372", "Rs360,798")}}   # (Illustrative)
    fake_transport.add(first, headers={"Content-Type": "application/json", "X-WP-TotalPages": "2"},
                       file="backfill/app-gold.json")
    fake_transport.add(first + "&page=2", headers={"Content-Type": "application/json"}, body=json.dumps(later).encode())
    r = run_collector(backfill.Backfill(backfill.APP_GOLD), ctx, writer)
    assert [u for u, _ in fake_transport.requests] == [first, first + "&page=2"]
    assert {k: v for k, v in query(first).items()} == {"search": ["tola"], "orderby": ["date"], "order": ["asc"],
                                                       "per_page": ["100"], "_fields": [
                                                           "id,date,date_gmt,modified,modified_gmt,link,title,content"]}
    rows = stored(reader, GOLD)
    assert [(o.observed_at, o.value, o.extra["post"], o.extra["per_10g"]) for o in rows] == [
        ("2019-10-21T12:58:16Z", "87200", "169979", "74760"), ("2019-11-16T13:38:39Z", "86150", "173959", None),
        ("2020-11-30T12:54:52Z", "108850", "267571", "93321"),
        ("2021-05-04T15:54:56Z", "104100", "324632", None), ("2022-02-16T14:13:11Z", "125750", "432669", "107810"),
        ("2023-11-23T17:50:10Z", "215850", "715181", "185057"), ("2024-11-25T17:34:28Z", "278400", "900218", "238683"),
        ("2025-12-12T10:46:31Z", "454262", "1128049", "389456"),
        ("2026-11-10T11:27:42Z", "430836", "1306632", "369372"),
        ("2026-11-18T11:00:00Z", "420836", "1310802", "360798")]
    o = rows[0]
    assert (o.source_id, o.unit, o.extra["backfill"], o.available_at, o.status) == (
        "src_app", "PKR/tola", "app_archive", "2026-11-23T08:00:00Z", "unverified"), "readable from now on, as stored"
    assert [p.message for p in r.problems] == ["APP posts not stored as a rate: 2 not a gold-rate post; 2 stored "
                                               "without its 10-gram price."]
    again = run_collector(backfill.Backfill(backfill.APP_GOLD), ctx, writer)
    assert sum(f.items_new for f in again.fetch_logs) == 0 and len(stored(reader, GOLD)) == 10, "a re-run adds nothing"


@pytest.mark.parametrize("status", [401, 403, 429])
def test_app_gold_stops_at_a_block_or_a_slow_down(ctx, writer, reader, fake_transport, frozen_clock, registries,
                                                 status):
    frozen_clock.set("2026-11-23T08:00:00Z")
    first = backfill._urls(registries.feed(backfill.APP_GOLD), frozen_clock.now())[0]
    fake_transport.add(first, headers={"Content-Type": "application/json", "X-WP-TotalPages": "3"},
                       file="backfill/app-gold.json")
    fake_transport.add(first + "&page=2", status=status, body=b"")
    r = run_collector(backfill.Backfill(backfill.APP_GOLD), ctx, writer)
    assert [u for u, _ in fake_transport.requests] == [first, first + "&page=2"], "no page 3, no retry"
    assert [f.http_status for f in r.fetch_logs] == [200, status] and len(stored(reader, GOLD)) == 9
    held = reader.state("source", "src_app") if status != 429 else reader.state("backoff", backfill.APP_GOLD)
    assert held["paused" if status != 429 else "open"], "paused until you resume it, or backing off"
    assert run_collector(backfill.Backfill(backfill.APP_GOLD), ctx, writer).fetch_logs[0].http_status is None
    assert len(fake_transport.requests) == 2, "the next run asks nothing"


def test_cli_backfill_app_gold_runs_only_apps_gold_archive(cli_env, monkeypatch, writer, reader, fake_transport,
                                                           frozen_clock, capsys):
    frozen_clock.set("2026-11-23T08:00:00Z")
    monkeypatch.setattr(cli, "_store", lambda s: reader)
    monkeypatch.setattr(cli, "_writer", lambda s: writer)
    monkeypatch.setattr(cli, "_transport", lambda: fake_transport)
    monkeypatch.setattr(cli, "HostThrottle", lambda clock, state_dir: HostThrottle(clock, sleep=lambda s: None,
                                                                                state_dir=state_dir))
    assert cli.main(["backfill", "app-gold"]) == cli.OK
    assert [u.split("?")[1][:11] for u, _ in fake_transport.requests] == ["search=tola"]
    assert "feed_app_gold_history: 9 rows stored from 1 fetches." in capsys.readouterr().err
