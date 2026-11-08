"""The one-off backfill on recorded fixtures: NBP's gold prices and dollar rates (26 Oct to 4 Nov 2026), the
Bundesbank's USD/PKR (25 Sep to 31 Oct 2026), APP's interbank posts (two closes and a gold-price post, 3 Nov 2026) and
gold-api's /history in its documented format (Illustrative)."""
from __future__ import annotations

from goldpaper import cli
from goldpaper.data import backfill
from goldpaper.data.collectors import news, prices
from goldpaper.data.collectors.base import run_collector
from goldpaper.data.http import HostThrottle
from goldpaper.types import Observation

NBP_GOLD = "https://api.nbp.pl/api/cenyzlota/"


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
                                                                    fake_transport, frozen_clock):
    frozen_clock.set("2026-11-05T07:00:00Z")
    monkeypatch.setattr(cli, "_store", lambda s: reader)
    monkeypatch.setattr(cli, "_writer", lambda s: writer)
    monkeypatch.setattr(cli, "_transport", lambda: fake_transport)
    monkeypatch.setattr(cli, "read_secret", lambda name: None)
    monkeypatch.setattr(cli, "HostThrottle", lambda clock, state_dir: HostThrottle(clock, sleep=lambda s: None,
                                                                                state_dir=state_dir))
    assert cli.main(["backfill"]) == cli.OK
    assert {o.source_id for o in stored(reader)} == {"src_nbp"} and len(stored(reader, prices.INTERBANK)) == 4
