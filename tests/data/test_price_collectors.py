from __future__ import annotations

import copy
import dataclasses
import json
import urllib.request
from decimal import Decimal

from goldpaper.contracts import Problem, Registries
from goldpaper.data import http
from goldpaper.data.collectors import prices
from goldpaper.data.collectors.base import run_collector

FETCH = "fch_01M5Z80K90E4M2JBPP4EF0ZKYE"
READ_AT = "2026-10-27T17:50:28Z"
GOLD_API = "https://api.gold-api.com/price/XAU"


def page_error(raw, page, status, code="HTTP_ERROR"):
    out = copy.deepcopy(raw)
    out["sources"][page].update(status="error", http_status=status, error={"code": code, "message": "x"})
    return out


def test_live_gold_rate_rows(sample_live_gold_rate):
    rows, problems = prices.observations_from_live_gold_rate(sample_live_gold_rate, fetch_id=FETCH, fetched_at=READ_AT)
    got = {(o.name, o.side): o for o in rows}
    assert {k: o.value for k, o in got.items()} == {
        ("gold.pk.rwp.tt_bar.tola_24k", "buy"): "420956.0000", ("gold.pk.rwp.tt_bar.tola_24k", "sell"): "422156.0000",
        ("gold.pk.rwp.rawa.tola_24k", "buy"): "417456.0000", ("gold.pk.rwp.rawa.tola_24k", "sell"): "418656.0000",
        ("gold.world.spot.usd_oz", "spot"): "4061.1600",
        ("fx.usdpkr.open_market", "buy"): "277.5000", ("fx.usdpkr.open_market", "sell"): "280.0000"}
    tt = got[("gold.pk.rwp.tt_bar.tola_24k", "sell")]
    assert (tt.source_id, tt.unit, tt.source_ts, tt.observed_at, tt.fetched_at, tt.session_date, tt.stored_at) == \
        ("src_pakgold", "PKR/tola", "2026-10-27T17:50:27Z", "2026-10-27T17:50:27Z", READ_AT, "2026-10-27", None)
    assert tt.extra["base_confirmed_at"] == "2026-10-27T15:19:00Z" and tt.flags == ()     # confirmed today
    world = got[("gold.world.spot.usd_oz", "spot")]
    assert (world.source_id, world.source_ts, world.extra["cross_check"]["spot"]) == \
        ("src_livepriceofgold", "2026-10-27T17:48:00Z", "4058.7700")
    assert all(o.raw_sha256.startswith("sha256:") and o.fetch_id == FETCH for o in rows)
    assert {"IMPLAUSIBLE_CHANGE", "LOCAL_CONFIRMATION_OLD_OR_UNKNOWN"} <= \
        {p.code for p in problems if p.source == "live_gold_rate"}         # the reader's own codes, verbatim
    ids = {"local_pkr": "fch_01M5Z80K90E4M2JBPP4EF0ZKY1", "international_usd": "fch_01M5Z80K90E4M2JBPP4EF0ZKY2"}
    rows, _ = prices.observations_from_live_gold_rate(sample_live_gold_rate, fetch_id=FETCH, fetched_at=READ_AT,
                                                      page_fetch_ids=ids)   # each row points at its page's fetch
    assert {(o.name == "gold.world.spot.usd_oz", o.fetch_id) for o in rows} == {(True, ids["international_usd"]),
                                                                              (False, ids["local_pkr"])}


def test_live_gold_rate_gaps_and_flags(sample_live_gold_rate):
    raw = copy.deepcopy(sample_live_gold_rate)
    raw["local"]["base_confirmed_at"] = "2026-10-26T15:19:00Z"
    raw["local"]["tt_bar"]["buy"] = None
    rows, problems = prices.observations_from_live_gold_rate(raw, fetch_id=FETCH, fetched_at=READ_AT)
    assert ("gold.pk.rwp.tt_bar.tola_24k", "buy") not in {(o.name, o.side) for o in rows}       # never guessed
    assert any(p.field == "local.tt_bar.buy" for p in problems)
    assert {o.name: "not_confirmed_today" in o.flags for o in rows} == {
        "gold.pk.rwp.tt_bar.tola_24k": True, "gold.pk.rwp.rawa.tola_24k": True, "fx.usdpkr.open_market": False,
        "gold.world.spot.usd_oz": False}
    err = {**sample_live_gold_rate, "status": "error",
           "errors": [{"source": "local_pkr", "code": "TIMEOUT", "message": "Source request timed out."}]}
    rows, problems = prices.observations_from_live_gold_rate(err, fetch_id=FETCH, fetched_at=READ_AT)
    assert rows == [] and any(p.code == "TIMEOUT" and p.level == "error" for p in problems)


def test_sarafa_card(sample_sarafa_card):
    rows, problems = prices.observations_from_sarafa_card(sample_sarafa_card, fetch_id=FETCH, fetched_at=READ_AT)
    (o,) = rows
    assert (o.name, o.side, o.value, o.unit, o.source_id) == \
        ("gold.pk.khi.sarafa_card.tola_24k", "level", "418800", "PKR/tola", "src_sarafa_pk")
    assert o.source_ts is None and "no_timezone" in o.flags and o.observed_at == READ_AT    # "5:37 pm": no zone
    assert [p.code for p in problems] == ["NO_TIMEZONE"] and o.extra["source_updated_at_text"] == "27-Oct-2026, 5:37 pm"
    err = {**sample_sarafa_card, "status": "error", "price": None, "error": {"code": "HTTP_ERROR", "message": "x"}}
    rows, problems = prices.observations_from_sarafa_card(err, fetch_id=FETCH, fetched_at=READ_AT)
    assert rows == [] and (problems[0].code, problems[0].source) == ("HTTP_ERROR", "association_rate")
    assert prices.observations_from_sarafa_card({**sample_sarafa_card, "price": 418800.0}, fetch_id=FETCH,
                                                fetched_at=READ_AT)[0] == []                  # a float: never stored


def test_live_gold_rate_collector(ctx, writer, reader, frozen_clock, fake_transport, sample_live_gold_rate):
    frozen_clock.set(READ_AT)
    result = run_collector(prices.LiveGoldRateCollector(tool=lambda: sample_live_gold_rate), ctx, writer)
    assert len(result.observations) == 7
    assert sorted((f.source_id, f.outcome, f.items_new) for f in result.fetch_logs) == \
        [("src_livepriceofgold", "ok", 0), ("src_livepriceofgold", "ok", 1), ("src_pakgold", "ok", 6)]
    tt = reader.latest_observation("gold.pk.rwp.tt_bar.tola_24k", "sell", mode="test")
    assert (tt.value, tt.status) == ("422156.0000", "unverified") and "market_closed" in tt.flags    # 22:50 PKT


def test_a_blocked_page_pauses_its_source_and_the_tool_never_runs_again(ctx, writer, reader, sample_live_gold_rate):
    calls = []
    tool = prices.LiveGoldRateCollector(tool=lambda: calls.append(1) or page_error(sample_live_gold_rate, "local_pkr",
                                                                                   403))
    pak = [f for f in run_collector(tool, ctx, writer).fetch_logs if f.source_id == "src_pakgold"][0]
    assert (pak.outcome, pak.http_status) == ("http_error", 403) and reader.state("source", "src_pakgold")["paused"]
    assert reader.state("alert", "source_paused:src_pakgold")["open"] is True
    result = run_collector(tool, ctx, writer)                            # then refused as paused
    assert calls == [1] and result.observations == () and [f.outcome for f in result.fetch_logs] == ["source_paused"]


def test_page_readers_keep_the_host_spacing(ctx, writer, sample_live_gold_rate, sleeps):
    for _ in range(2):
        run_collector(prices.LiveGoldRateCollector(tool=lambda: sample_live_gold_rate), ctx, writer)
    assert sleeps == [60.0, 60.0]               # feeds.json min_interval_seconds, for each of the two hosts


def test_tool_failures_are_logged_never_guessed(ctx, writer, reader, sample_live_gold_rate, frozen_clock):
    def broken():
        raise TimeoutError("read timed out")
    result = run_collector(prices.SarafaCardCollector(tool=broken), ctx, writer)
    assert result.observations == () and [f.outcome for f in result.fetch_logs] == ["bad_content"]
    assert "TimeoutError" in result.fetch_logs[0].problem.message


def test_a_page_answering_429_stops_the_tool_until_the_back_off_passes(ctx, writer, reader, sample_live_gold_rate,
                                                                         frozen_clock):
    calls = []
    tool = prices.LiveGoldRateCollector(tool=lambda: calls.append(1) or page_error(sample_live_gold_rate, "local_pkr",
                                                                                   429))
    run_collector(tool, ctx, writer)
    assert reader.state("backoff", "feed_live_gold_rate")["open"] is True
    frozen_clock.advance(minutes=15)
    assert [f.outcome for f in run_collector(tool, ctx, writer).fetch_logs] == ["rate_limited"] and calls == [1]


def test_a_cross_host_redirect_inside_a_page_read_is_not_followed(ctx, writer, sample_live_gold_rate):
    """While the tool runs, urllib's default opener follows redirects only within a host; nothing is stored from a
    page that tried to leave it."""
    seen = {}

    def tool():
        guard = next(h for h in urllib.request._opener.handlers if isinstance(h, http.SameHostRedirects))
        req = urllib.request.Request("https://www.pakgold.net/")
        seen["cross"] = guard.redirect_request(req, None, 302, "Found", {}, "https://challenge.example.net/check")
        seen["same"] = guard.redirect_request(req, None, 301, "Moved", {}, "https://www.pakgold.net/index.html")
        return page_error(sample_live_gold_rate, "local_pkr", 302)

    before = urllib.request._opener
    r = run_collector(prices.LiveGoldRateCollector(tool=tool), ctx, writer)
    assert urllib.request._opener is before and seen["cross"] is None and seen["same"] is not None
    pak = [f for f in r.fetch_logs if f.source_id == "src_pakgold"][0]
    assert pak.outcome == "bad_content" and "challenge.example.net" in pak.problem.message
    assert [o.name for o in r.observations] == ["gold.world.spot.usd_oz"]      # no TT-bar, Rawa or dollar


def test_sarafa_collector_and_inactive_feed(ctx, writer, reader, fake_transport, sample_sarafa_card):
    result = run_collector(prices.SarafaCardCollector(tool=lambda: sample_sarafa_card), ctx, writer)
    assert [(f.feed_id, f.outcome, f.items_new) for f in result.fetch_logs] == [("feed_sarafa_card", "ok", 1)]
    row = reader.latest_observation("gold.pk.khi.sarafa_card.tola_24k", "level", mode="test")
    assert row.value == "418800" and "no_timezone" in row.flags
    reg = Registries()
    reg.feed("feed_sarafa_card")["status"] = "retired"
    n = len(fake_transport.requests)
    result = run_collector(prices.SarafaCardCollector(tool=lambda: sample_sarafa_card),
                           dataclasses.replace(ctx, registries=reg), writer)
    assert [f.outcome for f in result.fetch_logs] == ["source_inactive"] and len(fake_transport.requests) == n


def test_gold_api_row(fixtures_dir):
    payload = json.loads((fixtures_dir / "gold_api/price-XAU.json").read_text(), parse_float=Decimal)
    o = prices.observation_from_gold_api(payload, fetch_id=FETCH, fetched_at="2026-10-27T17:48:31Z")
    assert (o.name, o.side, o.value, o.unit, o.source_id) == \
        ("gold.world.spot.usd_oz", "spot", "4062.1000", "USD/oz", "src_gold_api")
    assert o.source_ts == o.observed_at == "2026-10-27T17:48:30Z" and o.fetched_at == "2026-10-27T17:48:31Z"
    assert prices.observation_from_gold_api({**payload, "price": 4062.1}, fetch_id=FETCH,
                                              fetched_at="2026-10-27T17:48:31Z").value == "4062.1000"
    for change in ({"price": None}, {"price": 0}, {"price": -5}, {"price": "abc"}, {"price": True}, {"symbol": "XAG"},
                   {"currency": "EUR"}):
        got = prices.observation_from_gold_api({**payload, **change}, fetch_id=FETCH, fetched_at=READ_AT)
        assert isinstance(got, Problem) and got.code == "SOURCE_FAILED", change


def test_gold_api_collector_and_clock(ctx, writer, reader, frozen_clock, fake_transport, sleeps):
    frozen_clock.set("2026-10-27T17:48:31Z")                   # the Date header says 17:48:31 GMT

    def slow(*request):                                        # the answer arrives at 17:48:33
        frozen_clock.advance(seconds=2)
        return fake_transport(*request)
    result = run_collector(prices.GoldApiCollector(), dataclasses.replace(ctx, transport=slow), writer)
    assert [(f.outcome, f.items_new, f.http_status) for f in result.fetch_logs] == [("ok", 1, 200)]
    assert reader.state("clock", "offset")["offset_seconds"] == 0.0 and reader.state("alert", "clock_offset") is None
    frozen_clock.set("2026-10-27T17:48:34Z")                   # our clock 3 s ahead: the alert opens once
    run_collector(prices.GoldApiCollector(), ctx, writer)
    run_collector(prices.GoldApiCollector(), ctx, writer)
    assert sleeps[0] == 27.0                                   # 30 s apart (feeds.json min_interval_seconds)
    assert reader.conn.execute("SELECT COUNT(*) FROM state WHERE kind = 'alert'").fetchone()[0] == 1
    assert [r[0] for r in reader.conn.execute("SELECT flags FROM observation ORDER BY rowid")] == \
        ["[]", '["clock_suspect"]', '["clock_suspect"]']      # the fetch that measured it is flagged
    fake_transport.add(GOLD_API, file="gold_api/price-XAU.json",
                       headers={"Content-Type": "application/json", "Date": "Tue, 27 Oct 2026 17:48:34 GMT"})
    run_collector(prices.GoldApiCollector(), ctx, writer)
    assert reader.state("alert", "clock_offset")["open"] is False
    fake_transport.add(GOLD_API, headers={"Content-Type": "text/html"}, body=b"<html>rate limited</html>")
    result = run_collector(prices.GoldApiCollector(), ctx, writer)
    assert result.observations == () and result.fetch_logs[0].outcome == "bad_content"
    fake_transport.add(GOLD_API, status=429, headers={"Retry-After": "300"}, body=b"")
    run_collector(prices.GoldApiCollector(), ctx, writer)
    frozen_clock.advance(minutes=1)
    n = len(fake_transport.requests)
    assert run_collector(prices.GoldApiCollector(), ctx, writer).fetch_logs[0].outcome == "rate_limited"
    assert len(fake_transport.requests) == n                    # backing off: no request


def test_gold_api_reads_world_silver_without_measuring_the_clock_again(ctx, writer, reader, frozen_clock,
                                                                       fixtures_dir, make_obs):
    """30 Nov: XAG from its own feed, as world silver (the dashboard's only); gold's read measures the clock. A weekend
    reading is market_closed, as world gold's."""
    frozen_clock.set("2026-11-30T14:09:00Z")
    result = run_collector(prices.GoldApiCollector(prices.GOLD_API_XAG), ctx, writer)
    (o,) = result.observations
    assert (o.name, o.side, o.value, o.unit, o.observed_at, result.fetch_logs[0].feed_id) == (
        "silver.world.spot.usd_oz", "spot", "43.1800", "USD/oz", "2026-11-30T14:08:59Z", "feed_gold_api_xag")
    assert reader.state("clock", "offset") is None
    payload = json.loads((fixtures_dir / "gold_api/price-XAU.json").read_text())
    assert prices.observation_from_gold_api(payload, fetch_id=FETCH, fetched_at=READ_AT, symbol="XAG").code == \
        "SOURCE_FAILED", "gold's answer is never stored as silver"
    frozen_clock.set("2026-11-28T12:00:00Z")                   # Saturday
    writer.append_observations([make_obs("silver.world.spot.usd_oz", "spot", "43.10", "2026-11-28T12:00:00Z",
                                         source_id="src_gold_api", source_tool="gold_api", mode="test")])
    assert reader.latest_observation("silver.world.spot.usd_oz", "spot", mode="test",
                                     observed_by="2026-11-28T12:00:00Z").flags == ("market_closed",)
