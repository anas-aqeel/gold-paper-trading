"""The two page readers on small hand-made pages (Illustrative; the 27 Oct sample values). No network: a fake HTTPS
handler serves the pages through urllib's real opener, so fetch_html, urllib_transport and the same-host guard run as in
production."""
from __future__ import annotations

import email.message
import io
import json
import urllib.error
import urllib.request
import urllib.response

import pytest

from goldpaper.data import http
from goldpaper.data.collectors import live_gold_rate, prices, sarafa
from goldpaper.data.collectors.base import run_collector

READ_AT = "2026-10-27T17:50:28Z"
UA = "goldpaper/0.1 (personal non-commercial research; paper trading only)"   # config.Settings.user_agent
PAKGOLD_URL = live_gold_rate.URLS["local_pkr"]
PAKGOLD = """<time datetime="2026-10-27T22:50:27+05:00"></time><i id="vRateTime">27-10-2026 20:19</i>
<b id="vRawaBuy">Rs 417,456</b><b id="vRawaSell">Rs 418,656</b><b id="vPcsBuy">420,956</b><b id="vPcsSell">422,156</b>
<b id="vPcsHigh">422,548</b><b id="vPcsLow">417,374</b><b id="vPcsDiff">▲ 3,956</b><b id="vGoldOz">$4,058.77</b>
<div id="vCurList"><div class="v2-cur-line">USD <b>277.50</b> <b>280.00</b></div></div><br/><img src="x"/>"""


def lpg(usd: bool) -> str:
    cur, k, at = ("USD", 1, "17:48") if usd else ("PKR", 280, "17:50")
    tables = "".join(f"<table><tr><th>Karat</th><th>{u}/{cur}</th><th>High</th><th>Low</th><th>Change</th></tr><tr>"
                     f"<td>24K</td><td>{ref * k:.2f}</td><td>{ref * k * 1.01:.2f}</td><td>{ref * k * .98:.2f}</td>"
                     f"<td>{ref * k * .01:.2f}</td></tr></table>"
                     for u, ref in (("Gram", 130.57), ("Ounce", 4061.16), ("Kilo", 130570), ("Tola", 1522.62)))
    return (f'<ul><li><b id="ozvalue">{4061.16 * k:.2f}</b> High: {4065.15 * k:.2f} | Low: {3991.05 * k:.2f}'
            f'<b id="XAUUSD_CHANGE">{55.42 * k:.2f}</b><b id="XAUUSD_PERCENT">1.36%</b></li></ul>'
            f"<p>Live update: 27 October 2026 {at} UTC</p>{tables}")


def sarafa_page(rate: int = 418830) -> str:
    data = {"goldCities": [{"slug": "karachi", "rate24kTola": rate}], "fetchedAt": 1793119050219,
            "currencyRates": {"PKR": {"ounce": 1123400, "tola10": 4213200}}}
    push = json.dumps([1, '0:{"ratesData":' + json.dumps(data) + "}"])
    rows = "".join(f"<p>{p} / Tola Rs. {v:,}</p>" for p, v in (("22K", 383800), ("21K", 366400), ("18K", 314000),
                                                               ("16K", 279200), ("14K", 244200), ("12K", 209400)))
    return (f"<p>Gold Rate · (24K) / Tola PKR Rs. 418,800</p>{rows}<p>Pathoor (local 24K) Rs. 413,200 / Tola</p>"
            f"<p>Last updated: 27-Oct-2026, 5:37 pm</p><h2>Pathoor Gold Rates by City</h2>"
            f"<script>self.__next_f.push({push})</script>")


@pytest.fixture
def pages(monkeypatch, frozen_clock):
    """url → a page, an exception the request raises, or (status, headers) for an answer without a page."""
    frozen_clock.set(READ_AT)
    routes = {PAKGOLD_URL: PAKGOLD, live_gold_rate.URLS["international_usd"]: lpg(True),
              live_gold_rate.URLS["converted_spot_pkr"]: lpg(False), sarafa.SOURCE_URL: sarafa_page()}

    def https_open(handler, req):
        assert (req.get_header("User-agent"), req.timeout) == (UA, 20)
        if isinstance(page := routes[req.full_url], Exception):
            raise page
        status, extra = page if isinstance(page, tuple) else (200, {})
        headers = email.message.Message()
        for k, v in {"Content-Type": "text/html", **extra}.items():
            headers[k] = v
        body = page.encode() if isinstance(page, str) else b""
        resp = urllib.response.addinfourl(io.BytesIO(body), headers, req.full_url, status)
        resp.msg = "x"
        return resp
    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", https_open)
    monkeypatch.setattr(urllib.request, "_opener", None)
    return routes


def test_live_gold_rate_reads_its_three_pages(pages, frozen_clock):
    raw = live_gold_rate.live_gold_rate(frozen_clock, list(live_gold_rate.URLS), UA)
    assert (raw["status"], raw["retrieved_at"], raw["errors"]) == ("success", READ_AT, [])
    rows, _ = prices.observations_from_live_gold_rate(raw, fetch_id="fch_1", fetched_at=READ_AT)
    assert {(o.name, o.side): o.value for o in rows} == {
        ("gold.pk.rwp.tt_bar.tola_24k", "buy"): "420956.0000", ("gold.pk.rwp.tt_bar.tola_24k", "sell"): "422156.0000",
        ("gold.pk.rwp.rawa.tola_24k", "buy"): "417456.0000", ("gold.pk.rwp.rawa.tola_24k", "sell"): "418656.0000",
        ("gold.world.spot.usd_oz", "spot"): "4061.1600",
        ("fx.usdpkr.open_market", "buy"): "277.5000", ("fx.usdpkr.open_market", "sell"): "280.0000"}
    assert (raw["local"]["source_updated_at"], raw["local"]["base_confirmed_at"],
            raw["international"]["source_updated_at"], raw["international_cross_check"]["spot"]) == \
        ("2026-10-27T17:50:27Z", "2026-10-27T15:19:00Z", "2026-10-27T17:48:00Z", "4058.7700")


@pytest.mark.parametrize("page,code,status", [
    ((403, {}), "HTTP_ERROR", 403),
    ((200, {"Content-Type": "application/json"}), "INVALID_RESPONSE", None),
    ((203, {}), "INVALID_RESPONSE", None),
    (TimeoutError("read timed out"), "TIMEOUT", None),
    ("x" * 3_000_001, "INVALID_RESPONSE", None),                              # over the size cap
    (PAKGOLD.replace("422,156", "410,000"), "EXTRACTION_FAILED", 200),          # crossed buy/sell: fail closed
    (PAKGOLD.replace("</div></div>", '</div><div class="v2-cur-line">USD <b>1</b> <b>2</b></div></div>'),
     "EXTRACTION_FAILED", 200)])                                                # two dollar rows: never pick one
def test_a_failed_pakgold_page_is_reported_never_guessed(pages, frozen_clock, page, code, status):
    pages[PAKGOLD_URL] = page
    raw = live_gold_rate.live_gold_rate(frozen_clock, list(live_gold_rate.URLS), UA)
    page_report = raw["sources"]["local_pkr"]
    assert (raw["status"], page_report["error"]["code"], page_report["http_status"], raw["local"]["status"],
            raw["international"]["spot"]) == ("partial", code, status, "unavailable", "4061.1600")


def test_parts_nothing_stores_cannot_fail_a_page(pages, frozen_clock):
    pages[PAKGOLD_URL] = PAKGOLD + '<b id="vB21">call us</b><b id="vB21">x</b>'           # an unread duplicate id
    pages[live_gold_rate.URLS["international_usd"]] = lpg(True).split("<table>")[0]       # no weight tables
    raw = live_gold_rate.live_gold_rate(frozen_clock, list(live_gold_rate.URLS), UA)
    assert (raw["status"], raw["local"]["tt_bar"]["sell"], raw["international"]["spot"]) == \
        ("success", "422156.0000", "4061.1600")
    pages[sarafa.SOURCE_URL] = sarafa_page().replace("413,200", "412,800")               # another Pathoor discount
    assert sarafa.read(frozen_clock, UA)["price"] == 418800


def test_a_paused_second_site_still_lets_pakgold_be_read(pages, ctx, writer):
    writer.append_state("source", "src_livepriceofgold", {"paused": True})
    result = run_collector(prices.LiveGoldRateCollector(), ctx, writer)
    assert sorted((f.source_id, f.outcome) for f in result.fetch_logs) == \
        [("src_livepriceofgold", "source_paused")] * 2 + [("src_pakgold", "ok")]
    spot = next(o for o in result.observations if o.name == "gold.world.spot.usd_oz")
    assert (len(result.observations), spot.source_id, spot.value, spot.extra["tool_status"]) == \
        (7, "src_pakgold", "4058.7700", "partial")              # pakgold's world spot card: nothing fetched there


def test_a_429_on_the_second_site_still_lets_the_next_run_read_pakgold(pages, ctx, writer):
    pages[live_gold_rate.URLS["international_usd"]] = (429, {})
    run_collector(prices.LiveGoldRateCollector(), ctx, writer)
    result = run_collector(prices.LiveGoldRateCollector(), ctx, writer)
    assert sorted((f.source_id, f.outcome) for f in result.fetch_logs) == \
        [("src_livepriceofgold", "rate_limited")] * 2 + [("src_pakgold", "ok")]


def test_the_shared_transport_keeps_its_guards(pages):
    """urllib_transport (gold-api, every news feed): the handler checks the 20 s timeout; no other host is asked."""
    ua = {"User-Agent": UA}
    pages[PAKGOLD_URL] = (302, {"Location": live_gold_rate.URLS["international_usd"]})
    assert http.urllib_transport(PAKGOLD_URL, ua, 20.0)[0] == 302
    pages[PAKGOLD_URL] = "x" * (http.MAX_BYTES + 1)
    with pytest.raises(OSError, match="too large"):
        http.urllib_transport(PAKGOLD_URL, ua, 20.0)


def test_a_cross_host_redirect_on_a_real_read_stores_nothing_from_that_page(pages, ctx, writer):
    pages[PAKGOLD_URL] = (302, {"Location": "https://challenge.example.net/"})
    result = run_collector(prices.LiveGoldRateCollector(), ctx, writer)
    pak = next(f for f in result.fetch_logs if f.source_id == "src_pakgold")
    assert pak.outcome == "bad_content" and "challenge.example.net" in pak.problem.message
    assert [o.name for o in result.observations] == ["gold.world.spot.usd_oz"]


def test_sarafa_card(pages, frozen_clock, ctx, writer):
    raw = sarafa.read(frozen_clock, UA)
    assert (raw["status"], raw["price"], raw["pathoor_price_per_tola"], raw["source_updated_at"], raw["retrieved_at"]) \
        == ("success", 418800, 413200, "27-Oct-2026, 5:37 pm", READ_AT)
    assert [o.value for o in run_collector(prices.SarafaCardCollector(), ctx, writer).observations] == ["418800"]
    pages[sarafa.SOURCE_URL] = sarafa_page(rate=428830)                       # the embedded data disagrees
    assert sarafa.read(frozen_clock, UA)["error"]["code"] == "EXTRACTION_FAILED"


@pytest.mark.parametrize("error,code", [
    (urllib.error.URLError(TimeoutError()), "TIMEOUT"), (urllib.error.URLError("dns"), "NETWORK_ERROR"),
    (urllib.error.HTTPError("u", 500, "x", {}, None), "HTTP_ERROR"), (http.ExtractionError("x"), "EXTRACTION_FAILED"),
    (UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"), "INVALID_RESPONSE"), (ValueError("x"), "INVALID_RESPONSE"),
    (OSError("x"), "NETWORK_ERROR"), (RuntimeError("x"), "INTERNAL_ERROR")])
def test_page_error_codes(error, code):
    assert http.page_error_code(error) == code
