"""Price collectors over your tools (wrapped, never rewritten) and gold-api.com (PHASE1 Price collectors)."""

from __future__ import annotations

import copy
import json
from decimal import Decimal

import pytest

from goldpaper.contracts import Problem, Registries
from goldpaper.data.collectors import gold_api, prices
from goldpaper.data.collectors.base import CollectContext, run_collector

FETCH = "fch_01M5Z80K90E4M2JBPP4EF0ZKYE"
READ_AT = "2026-10-27T17:50:28Z"


# ------------------------------------------------------------------ your live gold rate tool (v3)

def test_live_gold_rate_rows(sample_live_gold_rate):
    rows, problems = prices.observations_from_live_gold_rate(sample_live_gold_rate, fetch_id=FETCH,
                                                             fetched_at=READ_AT)
    got = {(o.name, o.side): o for o in rows}
    assert {k: o.value for k, o in got.items()} == {
        ("gold.pk.rwp.tt_bar.tola_24k", "buy"): "420956.0000", ("gold.pk.rwp.tt_bar.tola_24k", "sell"): "422156.0000",
        ("gold.pk.rwp.rawa.tola_24k", "buy"): "417456.0000", ("gold.pk.rwp.rawa.tola_24k", "sell"): "418656.0000",
        ("gold.world.spot.usd_oz", "spot"): "4061.1600",
        ("fx.usdpkr.open_market", "buy"): "277.5000", ("fx.usdpkr.open_market", "sell"): "280.0000"}
    tt = got[("gold.pk.rwp.tt_bar.tola_24k", "sell")]
    assert (tt.source_id, tt.unit, tt.source_ts, tt.observed_at, tt.fetched_at) == \
        ("src_pakgold", "PKR/tola", "2026-10-27T17:50:27Z", "2026-10-27T17:50:27Z", READ_AT)
    assert tt.session_date == "2026-10-27" and tt.asset == "gold.pk.24k" and tt.stored_at is None
    assert tt.extra["base_confirmed_at"] == "2026-10-27T15:19:00Z" and tt.flags == ()     # confirmed 20:19 PKT today
    world = got[("gold.world.spot.usd_oz", "spot")]
    assert world.source_id == "src_livepriceofgold" and world.unit == "USD/oz"
    assert world.source_ts == "2026-10-27T17:48:00Z" and world.extra["cross_check"]["spot"] == "4058.7700"
    assert all(o.raw_sha256 and o.raw_sha256.startswith("sha256:") and o.fetch_id == FETCH for o in rows)
    # Your tool's own warning codes pass through verbatim, under its name.
    passed = {p.code for p in problems if p.source == "live_gold_rate"}
    assert {"IMPLAUSIBLE_CHANGE", "LOCAL_CONFIRMATION_OLD_OR_UNKNOWN"} <= passed


def test_not_confirmed_today(sample_live_gold_rate):
    raw = copy.deepcopy(sample_live_gold_rate)
    raw["local"]["base_confirmed_at"] = "2026-10-26T15:19:00Z"
    rows, _ = prices.observations_from_live_gold_rate(raw, fetch_id=FETCH, fetched_at=READ_AT)
    local = [o for o in rows if o.name.startswith("gold.pk.")]
    assert local and all("not_confirmed_today" in o.flags for o in local)
    assert all("not_confirmed_today" not in o.flags for o in rows if o.name == "fx.usdpkr.open_market")


def test_null_value_gives_no_row_and_a_problem(sample_live_gold_rate):
    raw = copy.deepcopy(sample_live_gold_rate)
    raw["local"]["tt_bar"]["buy"] = None
    rows, problems = prices.observations_from_live_gold_rate(raw, fetch_id=FETCH, fetched_at=READ_AT)
    assert ("gold.pk.rwp.tt_bar.tola_24k", "buy") not in {(o.name, o.side) for o in rows}
    assert any(p.field == "local.tt_bar.buy" for p in problems)


def test_tool_error_or_other_contract_gives_no_rows(sample_live_gold_rate):
    err = {**sample_live_gold_rate, "status": "error", "errors": [{"source": "local_pkr", "code": "TIMEOUT",
                                                                   "message": "Source request timed out."}]}
    rows, problems = prices.observations_from_live_gold_rate(err, fetch_id=FETCH, fetched_at=READ_AT)
    assert rows == [] and any(p.code == "TIMEOUT" and p.level == "error" for p in problems)
    v2 = {**sample_live_gold_rate, "schema_version": "2.0"}
    assert prices.observations_from_live_gold_rate(v2, fetch_id=FETCH, fetched_at=READ_AT)[0] == []


def test_each_row_points_at_its_page_fetch(sample_live_gold_rate):
    ids = {"local_pkr": "fch_01M5Z80K90E4M2JBPP4EF0ZKY1", "international_usd": "fch_01M5Z80K90E4M2JBPP4EF0ZKY2",
           "converted_spot_pkr": "fch_01M5Z80K90E4M2JBPP4EF0ZKY3"}
    rows, _ = prices.observations_from_live_gold_rate(sample_live_gold_rate, fetch_id=FETCH, fetched_at=READ_AT,
                                                      page_fetch_ids=ids)
    assert {o.fetch_id for o in rows if o.name == "gold.world.spot.usd_oz"} == {ids["international_usd"]}
    assert {o.fetch_id for o in rows if o.name != "gold.world.spot.usd_oz"} == {ids["local_pkr"]}


# ------------------------------------------------------------------ your sarafa.pk tool (v2)

def test_sarafa_card_row(sample_sarafa_card):
    rows, problems = prices.observations_from_sarafa_card(sample_sarafa_card, fetch_id=FETCH, fetched_at=READ_AT)
    assert len(rows) == 1
    o = rows[0]
    assert (o.name, o.side, o.value, o.unit, o.source_id) == \
        ("gold.pk.khi.sarafa_card.tola_24k", "level", "418800", "PKR/tola", "src_sarafa_pk")
    assert o.source_ts is None and "no_timezone" in o.flags and o.observed_at == READ_AT    # "5:37 pm": no zone
    assert [p.code for p in problems] == ["NO_TIMEZONE"]
    assert o.extra["source_updated_at_text"] == "27-Oct-2026, 5:37 pm"


def test_sarafa_card_error(sample_sarafa_card):
    raw = {**sample_sarafa_card, "status": "error", "price": None,
           "error": {"code": "HTTP_ERROR", "message": "The source returned an unsuccessful HTTP status."}}
    rows, problems = prices.observations_from_sarafa_card(raw, fetch_id=FETCH, fetched_at=READ_AT)
    assert rows == [] and problems[0].code == "HTTP_ERROR" and problems[0].source == "association_rate"


def test_sarafa_card_refuses_a_float_or_other_unit(sample_sarafa_card):
    assert prices.observations_from_sarafa_card({**sample_sarafa_card, "price": 418800.0}, fetch_id=FETCH,
                                                fetched_at=READ_AT)[0] == []
    assert prices.observations_from_sarafa_card({**sample_sarafa_card, "unit": "gram_10"}, fetch_id=FETCH,
                                                fetched_at=READ_AT)[0] == []


# ------------------------------------------------------------------ loading your tools (read, never changed)

def test_load_user_tools_and_pages_match(settings):
    pycache = settings.tools_dir / "__pycache__"
    before = sorted(pycache.iterdir()) if pycache.exists() else None
    fn = prices.load_user_tool(settings.tools_dir, prices.LIVE_GOLD_RATE_FILE, prices.LIVE_GOLD_RATE_FN)
    assert callable(fn) and fn.__name__ == "live_gold_rate"
    assert {u for u, _ in prices.LIVE_GOLD_RATE_PAGES.values()} == set(fn.__globals__["URLS"].values())
    sarafa = prices.load_user_tool(settings.tools_dir, prices.SARAFA_CARD_FILE, prices.SARAFA_CARD_FN)
    assert [u for u, _ in prices.SARAFA_CARD_PAGES.values()] == [sarafa.__globals__["SOURCE_URL"]]
    after = sorted(pycache.iterdir()) if pycache.exists() else None
    assert before == after                                       # no bytecode written next to your tools
    text = (settings.tools_dir / prices.LIVE_GOLD_RATE_FILE).read_text()
    assert f'"User-Agent":"{prices.LIVE_GOLD_RATE_UA}"' in text
    assert f'"User-Agent": "{prices.SARAFA_CARD_UA}"' in (settings.tools_dir / prices.SARAFA_CARD_FILE).read_text()
    with pytest.raises(ImportError):
        prices.load_user_tool(settings.tools_dir, prices.LIVE_GOLD_RATE_FILE, "no_such_function")


# ------------------------------------------------------------------ the collectors

def test_live_gold_rate_collector(ctx, writer, reader, frozen_clock, fake_transport, sample_live_gold_rate):
    frozen_clock.set(READ_AT)
    calls = []

    def tool():
        calls.append(1)
        return sample_live_gold_rate
    result = run_collector(prices.LiveGoldRateCollector(tool=tool), ctx, writer)
    assert calls == [1] and len(result.observations) == 7
    assert sorted((f.source_id, f.outcome, f.items_new) for f in result.fetch_logs) == [
        ("src_livepriceofgold", "ok", 0), ("src_livepriceofgold", "ok", 1), ("src_pakgold", "ok", 6)]
    robots = {u for u, _ in fake_transport.requests}
    assert {"https://www.livepriceofgold.com/robots.txt", "https://www.pakgold.net/robots.txt"} <= robots
    tt = reader.latest_observation("gold.pk.rwp.tt_bar.tola_24k", "sell", mode="test")
    assert tt.value == "422156.0000" and tt.status == "unverified" and "market_closed" in tt.flags  # 22:50 PKT


def test_disallowed_page_means_the_tool_never_runs(ctx, writer, reader, fake_transport, sample_live_gold_rate):
    fake_transport.add("https://www.pakgold.net/robots.txt", file="robots/disallow-all.txt",
                       headers={"Content-Type": "text/plain"})
    calls = []
    result = run_collector(prices.LiveGoldRateCollector(tool=lambda: calls.append(1) or sample_live_gold_rate), ctx,
                           writer)
    assert calls == [] and result.observations == ()
    assert [f.outcome for f in result.fetch_logs] == ["robots_disallowed"]
    assert reader.state("source", "src_pakgold")["paused"] is True
    assert reader.state("alert", "source_paused:src_pakgold")["open"] is True
    # Next time it is refused as paused, still without running the tool.
    again = run_collector(prices.LiveGoldRateCollector(tool=lambda: calls.append(1) or sample_live_gold_rate), ctx,
                          writer)
    assert calls == [] and [f.outcome for f in again.fetch_logs] == ["source_paused"]


def test_tool_crash_is_logged_never_guessed(ctx, writer):
    def broken():
        raise TimeoutError("read timed out")
    result = run_collector(prices.SarafaCardCollector(tool=broken), ctx, writer)
    assert result.observations == () and [f.outcome for f in result.fetch_logs] == ["bad_content"]
    assert "TimeoutError" in result.fetch_logs[0].problem.message


def test_tool_reporting_403_pauses_that_source(ctx, writer, reader, sample_live_gold_rate):
    raw = copy.deepcopy(sample_live_gold_rate)
    raw["sources"]["local_pkr"].update(status="error", http_status=403,
                                       error={"code": "HTTP_ERROR", "message": "Forbidden"})
    result = run_collector(prices.LiveGoldRateCollector(tool=lambda: raw), ctx, writer)
    pak = [f for f in result.fetch_logs if f.source_id == "src_pakgold"][0]
    assert pak.outcome == "http_error" and pak.http_status == 403
    assert reader.state("source", "src_pakgold")["paused"] is True


def test_sarafa_collector(ctx, writer, reader, sample_sarafa_card):
    result = run_collector(prices.SarafaCardCollector(tool=lambda: sample_sarafa_card), ctx, writer)
    assert [(f.feed_id, f.outcome, f.items_new) for f in result.fetch_logs] == [("feed_sarafa_card", "ok", 1)]
    row = reader.latest_observation("gold.pk.khi.sarafa_card.tola_24k", "level", mode="test")
    assert row.value == "418800" and "no_timezone" in row.flags


def test_inactive_feed_is_refused(settings, calendar, frozen_clock, fake_transport, robots, reader, sleeps,
                                  writer, sample_sarafa_card):
    from goldpaper.data.http import HostThrottle
    reg = Registries()
    next(f for f in reg.feeds if f["feed_id"] == "feed_sarafa_card")["status"] = "retired"
    ctx = CollectContext(settings=settings, registries=reg, calendar=calendar, clock=frozen_clock,
                         transport=fake_transport, robots=robots, store=reader, throttle=HostThrottle(frozen_clock))
    result = run_collector(prices.SarafaCardCollector(tool=lambda: sample_sarafa_card), ctx, writer)
    assert [f.outcome for f in result.fetch_logs] == ["source_inactive"] and fake_transport.requests == []


# ------------------------------------------------------------------ gold-api.com

def test_gold_api_row(fixtures_dir):
    payload = json.loads((fixtures_dir / "gold_api/price-XAU.json").read_text(), parse_float=Decimal)
    o = gold_api.observation_from_gold_api(payload, fetch_id=FETCH, fetched_at="2026-10-27T17:48:31Z")
    assert (o.name, o.side, o.value, o.unit, o.source_id) == \
        ("gold.world.spot.usd_oz", "spot", "4062.1000", "USD/oz", "src_gold_api")
    assert o.source_ts == o.observed_at == "2026-10-27T17:48:30Z" and o.fetched_at == "2026-10-27T17:48:31Z"
    assert gold_api.observation_from_gold_api({**payload, "price": 4062.1}, fetch_id=FETCH,
                                              fetched_at="2026-10-27T17:48:31Z").value == "4062.1000"


@pytest.mark.parametrize("change", [{"price": None}, {"price": 0}, {"price": -5}, {"price": "abc"}, {"price": True},
                                    {"symbol": "XAG"}, {"currency": "EUR"}])
def test_gold_api_bad_payload_is_a_problem(fixtures_dir, change):
    payload = {**json.loads((fixtures_dir / "gold_api/price-XAU.json").read_text()), **change}
    got = gold_api.observation_from_gold_api(payload, fetch_id=FETCH, fetched_at="2026-10-27T17:48:31Z")
    assert isinstance(got, Problem) and got.code == "SOURCE_FAILED"


def test_gold_api_collector_and_clock(ctx, writer, reader, frozen_clock, fake_transport):
    frozen_clock.set("2026-10-27T17:48:31Z")                   # the Date header says 17:48:31 GMT
    result = run_collector(gold_api.GoldApiCollector(), ctx, writer)
    assert [(f.outcome, f.items_new, f.http_status) for f in result.fetch_logs] == [("ok", 1, 200)]
    assert reader.latest_observation("gold.world.spot.usd_oz", "spot", mode="test").value == "4062.1000"
    assert reader.state("clock", "offset")["offset_seconds"] == 0.0
    assert reader.state("alert", gold_api.CLOCK_ALERT_KEY) is None
    # Our clock 3 s ahead: the alert opens once, then clears when the clock is back.
    frozen_clock.set("2026-10-27T17:48:34Z")
    run_collector(gold_api.GoldApiCollector(), ctx, writer)
    run_collector(gold_api.GoldApiCollector(), ctx, writer)
    alerts = reader.conn.execute("SELECT COUNT(*) FROM state WHERE kind = 'alert'").fetchone()[0]
    assert alerts == 1 and reader.state("alert", "clock_offset")["open"] is True
    flags = [r[0] for r in reader.conn.execute("SELECT flags FROM observation ORDER BY rowid")]
    assert flags == ["[]", '["clock_suspect"]', '["clock_suspect"]']      # the fetch that measured it is flagged
    fake_transport.add("https://api.gold-api.com/price/XAU", file="gold_api/price-XAU.json",
                       headers={"Content-Type": "application/json", "Date": "Tue, 27 Oct 2026 17:48:34 GMT"})
    run_collector(gold_api.GoldApiCollector(), ctx, writer)
    assert reader.state("alert", "clock_offset")["open"] is False


def test_gold_api_html_answer_is_bad_content(ctx, writer, fake_transport):
    fake_transport.add("https://api.gold-api.com/price/XAU", headers={"Content-Type": "text/html"},
                       body=b"<html>rate limited</html>")
    result = run_collector(gold_api.GoldApiCollector(), ctx, writer)
    assert result.observations == () and result.fetch_logs[0].outcome == "bad_content"


def test_gold_api_is_throttled(ctx, writer, sleeps):
    run_collector(gold_api.GoldApiCollector(), ctx, writer)
    run_collector(gold_api.GoldApiCollector(), ctx, writer)
    assert sleeps == [30.0]                                    # feeds.json min_interval_seconds
