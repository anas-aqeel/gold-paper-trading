"""The macro and technicals Reports and the prices Report's premium over parity, on the macro fixtures (recorded 5 Nov
2026) and hand-made daily closes; the time gate and category scoping of ask."""
from __future__ import annotations

from dataclasses import replace

import pytest

from goldpaper.contracts import validate
from goldpaper.data.collectors import macro
from goldpaper.data.collectors.base import CollectContext, run_collector
from goldpaper.data.http import HostThrottle
from goldpaper.ids import new_id
from goldpaper.timeutil import parse_utc
from goldpaper.types import Observation

from kfixtures import RUN_AT, make_rig, make_state, shift

CUTOFF = "2026-11-05T13:00:00Z"            # 18:00 PKT, Thu 5 Nov 2026
MACRO_FEEDS = ("feed_treasury_nominal", "feed_treasury_real", "feed_ecb_rates", "feed_cftc_gold", "feed_app_interbank")
TT = "gold.pk.rwp.tt_bar.tola_24k"


def collected(kstore, settings, fake_transport, at=shift(CUTOFF, minutes=-10)):
    """Every macro feed collected from the fixtures at `at`, then a rig for the 5 Nov 18:00 run."""
    kstore.at(at)
    ctx = CollectContext(settings=replace(settings, mode="live"), registries=kstore.registries, clock=kstore.clock,
                         transport=fake_transport, store=kstore.reader,
                         throttle=HostThrottle(kstore.clock, sleep=lambda s: None, state_dir=settings.locks_dir))
    for feed_id in MACRO_FEEDS:
        assert run_collector(macro.MacroCollector(feed_id), ctx, kstore.writer).problems == (), feed_id
    return make_rig(kstore, settings, state=make_state(as_of=CUTOFF))


def ask(rig, producer, **tool_input):
    out = rig.readers.ask(producer, tool_input)
    body = rig.store.reader.record(out["digest"]["report_id"]).body
    assert validate(body, "report") == [] and body["request"]["requested_by"] == rig.state.role
    return out, body


def test_macro_gives_each_series_with_its_week_and_the_calendar_by_horizon(kstore, settings, fake_transport):
    rig = collected(kstore, settings, fake_transport)
    out, r = ask(rig, "macro")
    got = {(m["name"], m["side"]): (m["value"], m["change"] and m["change"]["abs"]) for m in r["metrics"]}
    assert got == {("rates.us.yield_3m", "level"): ("4.21", "0.03"), ("rates.us.yield_1y", "level"): ("4.39", "-0.08"),
                   ("rates.us.yield_10y", "level"): ("4.90", "-0.15"),
                   ("rates.us.real_yield_10y", "level"): ("2.64", "-0.03"),
                   ("fx.usd_index.ecb", "level"): ("101.2548", "-1.0932"),        # 4 Nov against 28 Oct
                   ("fx.usdpkr.interbank", "level"): ("276.7100", None),          # no close a week before 3 Nov
                   (macro.COT, "long"): ("122508", "1538"), (macro.COT, "short"): ("16946", "182")}
    assert r["status"] == "complete" and out["digest"]["metrics"] and "problems" not in out
    assert "US 10-year Treasury yield 4.90% (4 Nov 2026), down 0.15 points since 28 Oct 2026" in r["summary"]
    assert "COMEX gold managed money (CFTC) long 122,508 contracts (27 Oct 2026), up 1,538 contracts" in r["summary"]
    assert r["summary"].endswith("Calendar events: 3 in the days (7 days), 0 in the weeks (28 days), 7 in the months "
                                 "(91 days).")
    events = [(f["title"], f["category"], f["occurred_at"]) for f in r["findings"]]
    assert events[:4] == [("US jobs report for October", "macro.us.labour", "2026-11-06T13:30:00Z"),
                          ("Iqbal Day", "local.pk.market_calendar", "2026-11-08T19:00:00Z"),
                          ("US CPI for October", "macro.us.inflation", "2026-11-10T13:30:00Z"),
                          ("US jobs report for November", "macro.us.labour", "2026-12-04T13:30:00Z")]
    assert r["findings"][0]["statement"] == "6 Nov 2026, 18:30 PKT: in the days horizon (the next 7 days)."
    fomc = next(f for f in r["findings"] if f["title"].startswith("FOMC rate decision (tentative"))
    assert fomc["occurred_at"] == "2027-01-27T19:00:00Z" and fomc["statement"].endswith("Not yet confirmed.")
    assert events[-1] == (fomc["title"], "macro.us.monetary_policy", fomc["occurred_at"]), "Kashmir Day: 91.25 days"
    assert {(f["type"], f["assigned_by"]) for f in r["findings"]} == {("scheduled", "rules")}


def test_macro_and_news_keep_to_their_categories(kstore, settings, fake_transport):
    rig = collected(kstore, settings, fake_transport)
    _, rates = ask(rig, "macro", categories=["markets.rates"])
    assert {m["name"] for m in rates["metrics"]} == {"rates.us.yield_3m", "rates.us.yield_1y", "rates.us.yield_10y",
                                                       "rates.us.real_yield_10y"} and rates["findings"] == []
    _, cpi = ask(rig, "macro", categories=["macro.us.inflation"])
    assert cpi["metrics"] == [] and {f["title"] for f in cpi["findings"]} == {"US CPI for October",
                                                                               "US CPI for November",
                                                                               "US CPI for December"}
    _, local = ask(rig, "macro", categories=["local"])          # a parent covers its children
    assert [m["name"] for m in local["metrics"]] == ["fx.usdpkr.interbank"] and [f["title"] for f in local[
        "findings"]] == ["Iqbal Day", "Quaid-e-Azam Day"]
    out, wide = ask(rig, "macro", categories=["geopolitics", "markets.rates"])
    assert out["problems"][0]["message"].startswith("macro does not cover 'geopolitics' (it covers macro, ")
    assert wide["request"]["categories"] == ["markets.rates"]
    out, _ = ask(rig, "news", categories=["technicals.world"])
    assert "news does not cover 'technicals.world'" in out["problems"][0]["message"]


def test_macro_sees_nothing_stored_after_the_cutoff(kstore, settings, fake_transport):
    rig = collected(kstore, settings, fake_transport)
    later = Observation(observation_id=new_id("obs", parse_utc(CUTOFF)), asset=None, name="rates.us.yield_10y",
                        side="level", value="5.10", unit="pct", source_id="src_us_treasury", source_tool="test",
                        source_ts="2026-11-05T07:00:00Z", observed_at="2026-11-05T07:00:00Z",
                        fetched_at=shift(CUTOFF, minutes=5), available_at=shift(CUTOFF, minutes=5))
    assert kstore.at(shift(CUTOFF, minutes=5)).writer.append_observations([later])[0].action == "stored"
    _, r = ask(rig, "macro", categories=["markets.rates"])
    assert next(m["value"] for m in r["metrics"] if m["name"] == "rates.us.yield_10y") == "4.90"
    early = make_rig(kstore, settings, state=make_state(as_of=shift(CUTOFF, minutes=-20)))
    _, r = ask(early, "macro", categories=["markets.rates", "sentiment.positioning"])
    assert r["metrics"] == [] and r["status"] == "partial" and len(r["coverage"]["gaps"]) == 6
    assert {f["source"] for f in r["coverage"]["sources_failed"]} == {"src_us_treasury", "src_ecb", "src_cftc",
                                                                       "src_app"}, "not fetched by this run"
    assert r["warnings"][0]["code"] == "SOURCE_FAILED"
    assert "No US 10-year real yield reading was stored by the cutoff." in r["coverage"]["gaps"]


@pytest.fixture
def closes(kstore):
    """25 TT-bar buy closes, 1 to 25 Oct 2026, rising in swings; the last 411,000."""
    values = [400, 401, 403, 402, 400, 398, 399, 401, 404, 406, 405, 403, 404, 407, 409, 408, 406, 405, 407, 410, 412,
              411, 409, 410, 411]
    for day, v in enumerate(values, 1):
        kstore.obs(TT, "buy", str(v * 1000), f"2026-10-{day:02d}T10:00:00Z")
    return values


def test_technicals_report_on_stored_closes(kstore, settings, closes):
    rig = make_rig(kstore, settings)
    rig.state.role = "critic"
    out, r = ask(rig, "technicals")
    facts = {f["title"]: f["statement"] for f in r["findings"]}
    assert facts["20-day average"] == ("Rs 406,250 over the 20 daily closes from 6 Oct 2026; the last close is 1.17% "
                                       "above it.")                       # 8,125,000 / 20
    assert facts["Average daily range over 30 days"].startswith("Rs 1,708 (0.42%) a day, the largest Rs 3,000, over "
                                                                "24 day-to-day changes")   # 41,000 / 24
    assert facts["Drawdown from the 365-day high"] == ("The last close is 0.24% below the high of Rs 412,000 on 21 Oct "
                                                       "2026 (stored from 1 Oct 2026).")
    assert facts["Swing highs above the last close, last 91 days"] == "Rs 412,000 (21 Oct 2026) (the nearest first)."
    assert facts["Swing lows below the last close, last 91 days"] == ("Rs 409,000 (23 Oct 2026), Rs 405,000 (18 Oct "
                                                                      "2026) (the nearest first).")
    assert facts["RSI 14"] == "63.5 (Wilder's, over 25 daily closes from 1 Oct 2026)."
    assert r["status"] == "partial" and r["coverage"]["gaps"] == [
        "The 50-day average needs 50 daily closes; 25 are stored.",
        "The 200-day average needs 200 daily closes; 25 are stored."]
    assert {f["category"] for f in r["findings"]} == {"technicals.local"} and out["digest"]["counts"]["findings"] == 6


def test_technicals_time_gate_series_choice_and_refusals(kstore, settings, closes):
    kstore.obs(TT, "buy", "300000", "2026-10-26T10:00:00Z", stored_at=shift(RUN_AT, minutes=1))   # after the cutoff
    rig = make_rig(kstore, settings)
    _, r = ask(rig, "technicals")
    assert "the last close Rs 411,000" in r["summary"] and "25 daily closes" in r["summary"]
    _, world = ask(rig, "technicals", params={"series": "world"})
    assert world["status"] == "failed" and world["errors"][0]["code"] == "NOT_AVAILABLE_AT_CUTOFF"
    bad = rig.readers.ask("technicals", {"params": {"series": "gold.pk.rwp.tt_bar.tola_24k"}})
    assert bad["problems"][0]["code"] == "LLM_OUTPUT_INVALID" and "tt_bar_buy, tt_bar_sell" in bad["problems"][0][
        "message"]


def test_prices_shows_the_premium_over_parity(kstore, settings):
    kstore.prices()
    _, r = ask(make_rig(kstore, settings), "prices")
    # parity 4,061.16 × the open-market mid 278.75 × 0.375 = 424,518.13; TT-bar buy 420,956, sell 422,156
    assert [(f["title"], f["statement"]) for f in r["findings"]] == [(
        "TT-bar premium over parity", "TT-bar buy Rs 420,956 is Rs 3,562 (0.84%) below parity; TT-bar sell Rs 422,156 "
        "is Rs 2,362 (0.56%) below parity. Parity Rs 424,518 on 27 Oct 2026: world spot × the interbank dollar (else "
        "the open-market mid) × 0.375 tola an ounce.")]
