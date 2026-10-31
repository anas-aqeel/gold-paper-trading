"""The association-rate reader (PHASE1 Price collectors, Q3; research 08): reading the rate from stored Business
Recorder and APP articles, the formula, the chain, two-outlet verification, the offset re-base alert, morning reposts."""

from __future__ import annotations

from decimal import Decimal

import pytest

from goldpaper.data.collectors import association, news
from goldpaper.data.collectors.base import run_collector
from goldpaper.data.dedupe import fingerprint, normalise_text
from goldpaper.data.writer import stage_article_text
from goldpaper.ids import new_id
from goldpaper.timeutil import parse_utc
from goldpaper.types import NewsItem

TOLA, G10 = association.TOLA, association.G10


def rate_text(rate: int, change: int, usd: int | None, verb: str = "fell") -> str:
    usd_part = f" In the international market, the price of gold was ${usd:,} per ounce." if usd else ""
    return (f"<p>Gold prices in Pakistan moved on Tuesday. The price of 24-karat gold per tola {verb} by "
            f"Rs{abs(change):,} to Rs{rate:,}, according to the All Pakistan Sarafa Gems and Jewellers Association "
            f"(APSGJA).{usd_part}</p>")


@pytest.fixture
def article(writer, settings, frozen_clock):
    """Store one article (as a collector would) first seen at `at`."""
    def put(*, source="src_brecorder", feed="feed_brecorder_latest", fixed="40446128",
            title="Gold price per tola falls in Pakistan", text: str, at: str, published=None) -> NewsItem:
        frozen_clock.set(at)
        ref, sha = stage_article_text(settings.articles_dir, normalise_text(text))
        item = NewsItem(item_id=new_id("nws", parse_utc(at)), source_id=source, feed_id=feed, fixed_id=fixed,
                        version=1, fingerprint=fingerprint(title, text), title=title, url=None, published_at=published,
                        modified_at=None, fetched_at=at, available_at=at, text_ref=ref, text_sha256=sha, mode="test")
        assert writer.append_news([item])[0].action == "stored"
        return item
    return put


def tola_rows(reader):
    return reader.observations(TOLA, "level", mode="test")


# ------------------------------------------------------------------ reading one article

def test_extract_from_business_recorder_and_app_fixtures(fixtures_dir, registries):
    for name, feed in (("brecorder-latest-news.xml", "feed_brecorder_latest"),
                       ("app-gold-prices.xml", "feed_app_gold_prices")):
        raw = news.parse_rss((fixtures_dir / "news" / name).read_bytes(), registries.feed(feed))[0][0]
        r = association.extract_association_rate(raw.title, raw.text, item_id="nws_x", source_id="s")
        assert (r.rate_tola, r.rate_10g, r.change, r.quoted_usd_oz) == \
            (Decimal("422136"), Decimal("361913"), Decimal("-1300"), Decimal("3996"))


def test_extract_from_app_wp_fixture(fixtures_dir, registries):
    raw = news.parse_wp_rest((fixtures_dir / "news/app-wp-tola.json").read_bytes(),
                             registries.feed("feed_app_wp_tola"))[0][0]
    r = association.extract_association_rate(raw.title, raw.text, item_id="nws_x", source_id="src_app")
    assert r.rate_tola == Decimal("422136") and r.source_id == "src_app"


@pytest.mark.parametrize("text,rate,change", [
    ("The price of 24 karat gold per tola increased by Rs2,000 to Rs424,136. Gold was $4,016 per ounce.",
     "424136", "2000"),
    ("The price of 24 karat gold per tola remained unchanged at Rs422,136. Gold was $3,996 an ounce.",
     "422136", "0"),
    ("The price of 24 karat gold per tola rose from Rs420,836 to Rs422,136. Gold was $3,996 per ounce.",
     "422136", None),
    ("The price of 22 karat gold per tola fell by Rs1,200 to Rs386,958. The price of 24 karat gold per tola fell by "
     "Rs1,300 to Rs422,136. Gold was $3,996/oz.", "422136", "-1300"),
])
def test_extract_phrasings(text, rate, change):
    r = association.extract_association_rate("Gold rates", text, item_id="nws_x", source_id="s")
    assert str(r.rate_tola) == rate and (str(r.change) if r.change is not None else None) == change
    assert r.quoted_usd_oz is not None


@pytest.mark.parametrize("title,text", [
    ("(Illustrative) Rupee steady against dollar in interbank market", "The rupee was little changed."),
    ("(Illustrative) Federal Reserve issues FOMC statement", "The Committee decided to maintain the range."),
    ("Gold prices up", "Gold rose by $12 to $3,996 per ounce in the international market."),   # no tola rate
])
def test_not_a_rate_report(title, text):
    assert association.extract_association_rate(title, text, item_id="nws_x", source_id="s") is None


# ------------------------------------------------------------------ the reader over stored articles

def test_two_outlets_agree_verified(ctx, writer, reader, frozen_clock):
    run_collector(news.FeedCollector("feed_app_gold_prices"), ctx, writer)      # APP published 16:09 PKT
    frozen_clock.advance(minutes=1)
    run_collector(news.FeedCollector("feed_brecorder_latest"), ctx, writer)     # BR: no publish time (feed date
    result = run_collector(association.AssociationReader(), ctx, writer)       # is the last edit)
    rows = tola_rows(reader)
    assert [(o.source_id, o.value, o.status) for o in rows] == [("src_app", "422136", "unverified"),
                                                                 ("src_brecorder", "422136", "verified")]
    app, br = rows
    assert app.observed_at == app.source_ts == "2026-10-27T11:09:00Z" and app.session_date == "2026-10-27"
    assert br.source_ts is None and br.observed_at == "2026-10-27T13:01:00Z"   # first stored, never guessed
    assert br.extra["quoted_usd_oz"] == "3996" and br.extra["formula_ok"] is True and br.source_tool == \
        "association_press"
    assert [o.value for o in reader.observations(G10, "level", mode="test")] == ["361913", "361913"]
    # Re-running stores nothing twice; the injected instruction article has no $/oz and is not kept.
    again = run_collector(association.AssociationReader(), ctx, writer)
    assert again.observations == () and len(tola_rows(reader)) == 2
    assert any("40446002" in p.message and "not kept" in p.message for p in result.problems)
    assert result.fetch_logs == ()                                              # it fetches nothing


def test_one_outlet_is_unverified(ctx, writer, reader, article):
    article(text=rate_text(422136, -1300, 3996), at="2026-10-27T10:00:00Z")    # 15:00 PKT
    run_collector(association.AssociationReader(), ctx, writer)
    assert [(o.value, o.status) for o in tola_rows(reader)] == [("422136", "unverified")]


def test_formula_break_is_kept_as_suspect(ctx, writer, reader, article):
    article(text=rate_text(422236, -1200, 3996), at="2026-10-27T10:00:00Z")    # 100 × 3,996 + 22,536 = 422,136
    r = run_collector(association.AssociationReader(), ctx, writer)
    row = tola_rows(reader)[0]
    assert row.status == "suspect" and "formula_break" in row.flags and row.extra["formula_ok"] is False
    assert reader.state("alert", "association_offset_rebased:2026-10-27") is None
    assert r.fetch_logs == ()


def test_two_outlets_breaking_the_formula_alike_rebase_alert(ctx, writer, reader, article):
    article(text=rate_text(423136, -300, 3996), at="2026-10-27T10:00:00Z")
    article(source="src_app", feed="feed_app_gold_prices", fixed="1234567",
            text=rate_text(423136, -300, 3996), at="2026-10-27T10:05:00Z")
    run_collector(association.AssociationReader(), ctx, writer)
    rows = tola_rows(reader)
    assert [o.status for o in rows] == ["unverified", "unverified"]              # held as one-source
    assert all({"formula_break", "offset_rebased"} <= set(o.flags) for o in rows)
    alert = reader.state("alert", "association_offset_rebased:2026-10-27")
    assert alert["open"] is True and "re-based" in alert["text"]


def test_chain_check_only_flags(ctx, writer, reader, article, make_obs, frozen_clock):
    frozen_clock.set("2026-10-26T10:00:00Z")
    writer.append_observations([make_obs(TOLA, "level", "423436", "2026-10-26T10:00:00Z", source_id="src_brecorder",
                                         source_tool="association_press", mode="test", session_date="2026-10-26",
                                         extra={"quoted_usd_oz": "4009"})])
    article(text=rate_text(422136, -1300, 3996), at="2026-10-27T10:00:00Z")
    article(source="src_app", feed="feed_app_gold_prices", fixed="1234567", text=rate_text(422136, -1200, 3996),
            at="2026-10-27T10:05:00Z")                                          # a wrong stated change
    run_collector(association.AssociationReader(), ctx, writer)
    today = [o for o in tola_rows(reader) if o.session_date == "2026-10-27"]
    assert [o.extra["chain_ok"] for o in today] == [True, False]
    assert "chain_break" in today[1].flags and today[1].status == "verified"   # a chain break never rejects


def test_morning_repost_and_yesterdays_article_are_ignored(ctx, writer, reader, article):
    article(text=rate_text(423436, 500, 4009), at="2026-10-27T05:00:00Z")      # 10:00 PKT: yesterday's rate repeated
    article(source="src_app", feed="feed_app_gold_prices", fixed="1234560", text=rate_text(423436, 500, 4009),
            at="2026-10-27T07:00:00Z", published="2026-10-26T11:00:00Z")       # published yesterday, seen today
    r = run_collector(association.AssociationReader(), ctx, writer)
    assert tola_rows(reader) == [] and any(p.code == "NO_SESSION" for p in r.problems)


def test_only_carrier_feeds_are_read(ctx, writer, reader, article):
    article(source="src_fed", feed="feed_fed_monetary", fixed="https://www.federalreserve.gov/x",
            text=rate_text(422136, -1300, 3996), at="2026-10-27T10:00:00Z")
    run_collector(association.AssociationReader(), ctx, writer)
    assert tola_rows(reader) == []


def test_reader_for_a_given_day(ctx, writer, reader, article, frozen_clock):
    article(text=rate_text(422136, -1300, 3996), at="2026-10-27T10:00:00Z")
    frozen_clock.set("2026-10-28T10:00:00Z")
    assert run_collector(association.AssociationReader(), ctx, writer).observations == ()          # today: nothing
    rows = run_collector(association.AssociationReader(day=parse_utc("2026-10-27T10:00:00Z").date()), ctx, writer)
    assert [o.session_date for o in rows.observations] == ["2026-10-27"]
