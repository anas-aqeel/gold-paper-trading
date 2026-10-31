"""The association-rate reader (PHASE1 Price collectors, Q3): the rate from stored Business Recorder and APP articles,
the formula, the chain, two-outlet verification, the offset re-base alert, morning reposts."""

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
APP = dict(source="src_app", feed="feed_app_gold_prices", fixed="1234567")


def rate_text(rate: int, change: int, usd: int | None = 3996, verb: str = "fell") -> str:
    usd_part = f" In the international market, the price of gold was ${usd:,} per ounce." if usd else ""
    return (f"<p>Gold prices in Pakistan moved on Tuesday. The price of 24-karat gold per tola {verb} by "
            f"Rs{abs(change):,} to Rs{rate:,}, according to the All Pakistan Sarafa Gems and Jewellers Association "
            f"(APSGJA).{usd_part}</p>")


@pytest.fixture
def article(writer, settings, frozen_clock):
    """Store one article (as a collector would) first seen at `at`."""
    def put(*, text: str, at: str, source="src_brecorder", feed="feed_brecorder_latest", fixed="40446128",
            published=None, title="Gold price per tola falls in Pakistan") -> None:
        frozen_clock.set(at)
        ref, sha = stage_article_text(settings.articles_dir, normalise_text(text))
        assert writer.append_news([NewsItem(
            item_id=new_id("nws", parse_utc(at)), source_id=source, feed_id=feed, fixed_id=fixed, version=1,
            fingerprint=fingerprint(title, text), title=title, url=None, published_at=published, modified_at=None,
            fetched_at=at, available_at=at, text_ref=ref, text_sha256=sha, mode="test")])[0].action == "stored"
    return put


def read(ctx, writer, reader, **kw):
    result = run_collector(association.AssociationReader(**kw), ctx, writer)
    return result, reader.observations(TOLA, "level", mode="test")


# ------------------------------------------------------------------ reading one article

def test_extract_from_the_fixtures(fixtures_dir, registries):
    for name, feed in (("brecorder-latest-news.xml", "feed_brecorder_latest"),
                       ("app-gold-prices.xml", "feed_app_gold_prices")):
        raw = news.parse_rss((fixtures_dir / "news" / name).read_bytes(), registries.feed(feed))[0][0]
        r = association.extract_association_rate(raw.title, raw.text, item_id="nws_x", source_id="s")
        assert (r.rate_tola, r.rate_10g, r.change, r.quoted_usd_oz) == \
            (Decimal("422136"), Decimal("361913"), Decimal("-1300"), Decimal("3996"))
    raw = news.parse_wp_rest((fixtures_dir / "news/app-wp-tola.json").read_bytes(),
                             registries.feed("feed_app_wp_tola"))[0][0]
    assert association.extract_association_rate(raw.title, raw.text, item_id="x", source_id="s").rate_tola == 422136


@pytest.mark.parametrize("text,rate,change", [
    ("The price of 24 karat gold per tola increased by Rs2,000 to Rs424,136. Gold was $4,016 per ounce.",
     "424136", "2000"),
    ("The price of 24 karat gold per tola remained unchanged at Rs422,136. Gold was $3,996 an ounce.", "422136", "0"),
    ("The price of 24 karat gold per tola rose from Rs420,836 to Rs422,136. Gold was $3,996 per ounce.", "422136",
     None),
    ("The price of 22 karat gold per tola fell by Rs1,200 to Rs386,958. The price of 24 karat gold per tola fell by "
     "Rs1,300 to Rs422,136. Gold was $3,996/oz.", "422136", "-1300"),
    ("Gold rose by $12 to $3,996 per ounce in the international market.", None, None),   # no tola rate
    ("The rupee was little changed against the dollar.", None, None),
])
def test_extract_phrasings(text, rate, change):
    r = association.extract_association_rate("Gold rates per tola", text, item_id="nws_x", source_id="s")
    assert (r and str(r.rate_tola), r and (str(r.change) if r.change is not None else None)) == (rate, change)
    assert r is None or r.quoted_usd_oz is not None


# ------------------------------------------------------------------ the reader over stored articles

def test_two_outlets_agree_verified(ctx, writer, reader, frozen_clock):
    run_collector(news.FeedCollector("feed_app_gold_prices"), ctx, writer)      # APP published 16:09 PKT
    frozen_clock.advance(minutes=1)
    run_collector(news.FeedCollector("feed_brecorder_latest"), ctx, writer)     # BR: the feed date is the last edit
    result, rows = read(ctx, writer, reader)
    assert [(o.source_id, o.value, o.status) for o in rows] == [("src_app", "422136", "unverified"),
                                                                 ("src_brecorder", "422136", "verified")]
    app, br = rows
    assert app.observed_at == app.source_ts == "2026-10-27T11:09:00Z" and app.session_date == "2026-10-27"
    assert br.source_ts is None and br.observed_at == "2026-10-27T13:01:00Z"   # first stored, never guessed
    assert (br.extra["quoted_usd_oz"], br.extra["formula_ok"], br.source_tool) == ("3996", True, "association_press")
    assert [o.value for o in reader.observations(G10, "level", mode="test")] == ["361913", "361913"]
    assert any("40446002" in p.message and "not kept" in p.message for p in result.problems)   # no $/oz: not kept
    again, rows = read(ctx, writer, reader)
    assert again.observations == () and len(rows) == 2 and again.fetch_logs == ()   # nothing twice, nothing fetched


@pytest.mark.parametrize("app_rate,statuses,flags", [
    (None, ["unverified"], set()),                                         # one outlet
    (None, ["suspect"], {"formula_break"}),                                # 100 × 3,996 + 22,536 = 422,136
    (423136, ["unverified", "unverified"], {"formula_break", "offset_rebased"}),   # held as one-source
])
def test_one_outlet_formula_break_and_rebase(ctx, writer, reader, article, app_rate, statuses, flags):
    rate = 422136 if not flags else 422236 if app_rate is None else app_rate
    article(text=rate_text(rate, -1300), at="2026-10-27T10:00:00Z")            # 15:00 PKT
    if app_rate:
        article(text=rate_text(app_rate, -300), at="2026-10-27T10:05:00Z", **APP)
    _, rows = read(ctx, writer, reader)
    assert [o.status for o in rows] == statuses and all(set(o.flags) == flags for o in rows)
    alert = reader.state("alert", "association_offset_rebased:2026-10-27")
    assert bool(alert and alert["open"] and "re-based" in alert["text"]) is (app_rate is not None)


def test_chain_check_only_flags(ctx, writer, reader, article, make_obs, frozen_clock):
    frozen_clock.set("2026-10-26T10:00:00Z")
    writer.append_observations([make_obs(TOLA, "level", "423436", "2026-10-26T10:00:00Z", source_id="src_brecorder",
                                         source_tool="association_press", mode="test", session_date="2026-10-26",
                                         extra={"quoted_usd_oz": "4009"})])
    article(text=rate_text(422136, -1300), at="2026-10-27T10:00:00Z")
    article(text=rate_text(422136, -1200), at="2026-10-27T10:05:00Z", **APP)    # a wrong stated change
    _, rows = read(ctx, writer, reader)
    today = [o for o in rows if o.session_date == "2026-10-27"]
    assert [o.extra["chain_ok"] for o in today] == [True, False]
    assert "chain_break" in today[1].flags and today[1].status == "verified"   # a chain break never rejects


def test_morning_reposts_other_feeds_and_other_days_are_ignored(ctx, writer, reader, article, frozen_clock):
    article(text=rate_text(423436, 500, 4009), at="2026-10-27T05:00:00Z")      # 10:00 PKT: yesterday's rate repeated
    article(text=rate_text(423436, 500, 4009), at="2026-10-27T07:00:00Z", published="2026-10-26T11:00:00Z",
            **dict(APP, fixed="1234560"))                                     # published yesterday, seen today
    article(text=rate_text(422136, -1300), at="2026-10-27T10:00:00Z", source="src_fed", feed="feed_fed_monetary",
            fixed="https://www.federalreserve.gov/x")                         # not a carrier feed
    result, rows = read(ctx, writer, reader)
    assert rows == [] and any(p.code == "NO_SESSION" for p in result.problems)
    article(text=rate_text(422136, -1300), at="2026-10-27T10:30:00Z", fixed="40446999")
    frozen_clock.set("2026-10-28T10:00:00Z")
    assert read(ctx, writer, reader)[0].observations == ()                     # today: nothing
    result, _ = read(ctx, writer, reader, day=parse_utc("2026-10-27T10:00:00Z").date())
    assert [o.session_date for o in result.observations] == ["2026-10-27"]
