"""The one-off backfill on recorded fixtures: World Bank Commodity Price Data (The Pink Sheet, CC BY 4.0) trimmed to
its Gold column, APP's interbank posts (two closes and a gold-price post, 3 Nov 2026) and gold-api's /history in its
documented format (Illustrative)."""
from __future__ import annotations

import io
import zipfile

from goldpaper import cli
from goldpaper.data import backfill
from goldpaper.data.collectors import news, prices
from goldpaper.data.collectors.base import run_collector
from goldpaper.types import Observation

WB_URL = ("https://thedocs.worldbank.org/en/doc/74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/"
          "CMO-Historical-Data-Monthly.xlsx")


def stored(reader, name="gold.world.spot.usd_oz"):
    return reader.select(Observation, "observation", [("name = ?", name)], "observed_at")


def test_the_pink_sheet_gives_monthly_gold_averages(fixtures_dir):
    months = backfill.pink_sheet_gold((fixtures_dir / "backfill" / "world-bank-monthly.xlsx").read_bytes())
    assert (len(months), months[0], months[-1]) == (14, ("2025-09", "3668.00"), ("2026-10", "4105.00"))


def test_world_bank_rows_stop_at_the_first_collected_row_and_a_rerun_adds_nothing(ctx, writer, reader, make_obs):
    writer.append_observations([make_obs("gold.world.spot.usd_oz", "spot", "4300.00", "2026-09-20T07:00:00Z",
                                         mode="test")])
    r = run_collector(backfill.Backfill(backfill.WORLD_BANK), ctx, writer)
    assert ([f.outcome for f in r.fetch_logs], r.problems) == (["ok"], ())
    rows = [o for o in stored(reader) if o.source_id == "src_world_bank"]
    assert [(o.observed_at, o.value) for o in rows][-2:] == [("2026-08-15T07:00:00Z", "4411.00"),
                                                             ("2026-09-15T07:00:00Z", "4319.00")]
    assert len(rows) == 13 and {o.extra["backfill"] for o in rows} == {"monthly"}
    again = run_collector(backfill.Backfill(backfill.WORLD_BANK), ctx, writer)
    assert (again.observations, again.fetch_logs[0].items_new) == ((), 0)


def test_a_changed_workbook_stores_nothing_and_says_why(ctx, writer, reader, fake_transport):
    book = io.BytesIO()
    with zipfile.ZipFile(book, "w") as z:
        z.writestr("xl/workbook.xml", "<workbook/>")
    fake_transport.add(WB_URL, body=book.getvalue(), headers={"Content-Type": backfill.XLSX})
    r = run_collector(backfill.Backfill(backfill.WORLD_BANK), ctx, writer)
    assert r.fetch_logs[0].outcome == "bad_content" and "could not be read" in r.problems[0].message
    assert stored(reader) == []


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


def test_cli_backfill_runs_world_bank_without_a_key(cli_env, monkeypatch, writer, reader, fake_transport):
    monkeypatch.setattr(cli, "_store", lambda s: reader)
    monkeypatch.setattr(cli, "_writer", lambda s: writer)
    monkeypatch.setattr(cli, "_transport", lambda: fake_transport)
    monkeypatch.setattr(cli, "read_secret", lambda name: None)
    assert cli.main(["backfill"]) == cli.OK
    assert {o.source_id for o in stored(reader)} == {"src_world_bank"} and len(stored(reader, prices.INTERBANK)) == 2
