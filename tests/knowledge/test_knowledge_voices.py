"""The voices reader on the voices fixtures (recorded 7 Nov 2026): the odds as bands (by hand), the LBMA consensus and
the analysts closest so far, each voice's newest notes with its bias; its category owned by it alone; the time gate."""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal as D

from goldpaper.contracts import covers, validate
from goldpaper.data.collectors import news, voices
from goldpaper.data.collectors.base import CollectContext, run_collector
from goldpaper.data.http import HostThrottle
from goldpaper.knowledge import reports as rp
from goldpaper.knowledge.registries import ASKABLE

from kfixtures import make_rig, make_state, shift

CUTOFF = "2026-11-07T07:00:00Z"            # 12:00 PKT, Sat 7 Nov 2026
VOICE_FEEDS = ("feed_saxo_hansen", "feed_cpm_substack", "feed_marc_to_market", "feed_robin_brooks",
               "feed_zeal_essays", "feed_kitco_podcast", "feed_ing_think")
ODDS_FEEDS = ("feed_kalshi_gold", "feed_kalshi_fed", "feed_polymarket_gold", "feed_lbma_survey")


def collected(kstore, settings, fake_transport, *, feeds=VOICE_FEEDS + ODDS_FEEDS, as_of=CUTOFF):
    """World gold on three days of 2026, the feeds collected from the fixtures 10 minutes before the run; a rig."""
    for day, value in (("02", "4100"), ("03", "4200"), ("04", "4230")):
        kstore.obs("gold.world.spot.usd_oz", "spot", value, f"2026-11-{day}T12:00:00Z")
    kstore.at(shift(CUTOFF, minutes=-10))
    ctx = CollectContext(settings=replace(settings, mode="live", articles_dir=kstore.articles_dir),
                         registries=kstore.registries, clock=kstore.clock, transport=fake_transport,
                         store=kstore.reader,
                         throttle=HostThrottle(kstore.clock, sleep=lambda s: None, state_dir=settings.locks_dir))
    for f in feeds:
        kind = kstore.registries.feed(f)["kind"]
        c = (voices.VoicesCollector if kind in voices.KINDS else news.FeedCollector)(f)
        assert run_collector(c, ctx, kstore.writer).problems == (), f
    return make_rig(kstore, settings, state=make_state(as_of=as_of),
                    article_text=rp.article_text_loader(kstore.articles_dir))


def ask(rig, producer, **tool_input):
    out = rig.readers.ask(producer, tool_input)
    body = rig.store.reader.record(out["digest"]["report_id"]).body
    assert validate(body, "report") == []
    return out, body


def test_bands_of_an_above_ladder_by_hand():
    kalshi = [(D(k), D(p)) for k, p in (("3955", "0.945"), ("4005", "0.875"), ("4045", "0.705"), ("4065", "0.59"),
                                        ("4075", "0.525"), ("4085", "0.465"), ("4105", "0.31"), ("4125", "0.21"),
                                        ("4155", "0.10"), ("4205", "0.035"))]
    bands = rp.ladder_bands(kalshi)    # cut nearest 90% (4,005), 75% (4,045), 50% (4,075), 25% (4,125), 10% (4,155)
    assert bands == [(None, D(4005), D("0.125")), (D(4005), D(4045), D("0.170")), (D(4045), D(4075), D("0.180")),
                     (D(4075), D(4125), D("0.315")), (D(4125), D(4155), D("0.11")), (D(4155), None, D("0.10"))]
    assert sum(p for _, _, p in bands) == 1
    # a strike whose chance does not fall below the last cut is skipped, so no band is negative
    assert rp.ladder_bands([(D(100), D("0.5")), (D(110), D("0.6")), (D(120), D("0.1"))]) == [
        (None, D(100), D("0.5")), (D(100), D(120), D("0.4")), (D(120), None, D("0.1"))]


def test_the_voices_reader(kstore, settings, fake_transport):
    rig = collected(kstore, settings, fake_transport)
    out, r = ask(rig, "voices")
    assert r["status"] == "complete" and r["coverage"]["sources_failed"] == []
    odds = {f["title"]: f["statement"] for f in r["findings"][:5]}
    assert odds["Kalshi: gold's next close in bands"] == (
        "Kalshi, gold's close (world price, $ an ounce) at 10 Nov 2026, 03:00 PKT (read 7 Nov 2026, 11:50 PKT, 10 "
        "strikes): at most $4,005: 12%; $4,005 to $4,045: 17%; $4,045 to $4,075: 18%; $4,075 to $4,125: 32%; $4,125 "
        "to $4,155: 11%; above $4,155: 10%. Each band is the difference of two 'above' chances (the middle of bid and "
        "ask).")
    assert odds["Kalshi: the Fed's next decision in bands"].startswith(
        "Kalshi, the Fed's upper rate bound after its next meeting (settles 9 Dec 2026, 23:55 PKT) (read")
    assert "at most 3.50%: 2%; 3.50% to 4.00%: 21%; 4.00% to 4.25%: 76%; above 4.25%: 2%." in \
        odds["Kalshi: the Fed's next decision in bands"]
    assert odds["Polymarket: chances gold touches a level"].endswith(
        "by 1 Dec 2026, 09:59 PKT: up to $4,500: 11%, down to $3,600: 8%; by 1 Jan 2027, 09:59 PKT: up to $5,000: 6%, "
        "down to $3,500: 8%.")
    assert odds["LBMA survey 2026: the consensus"] == (
        "The mean of 3 analysts' forecasts for gold's 2026 average (survey of 20 Jan 2026): $4,154.33/oz, low "
        "$3,706.67/oz, high $4,908.33/oz; their averages run from $4,000.00/oz (Robin Bhar) to $4,250.00/oz (Bernard "
        "Dahdah). Scored on the year's average price.")
    assert odds["LBMA survey 2026: the closest analysts so far"] == (   # (4,100 + 4,200 + 4,230) / 3 = 4,176.67
        "World gold averaged $4,176.67/oz over 3 stored days of 2026 to 4 Nov 2026 (world spot, not the LBMA price). "
        "Closest averages: Bart Melek (TD Securities) $4,213.00/oz, 0.9% off; Bernard Dahdah (Natixis) $4,250.00/oz, "
        "1.8% off; Robin Bhar (Robin Bhar Metals Consulting) $4,000.00/oz, 4.2% off. The consensus is 0.5% off.")
    notes = r["findings"][5:]
    first = [f["statement"].split(" (bias: ")[0] for f in notes[:7]]
    assert len(set(first)) == 7, "one note of every voice before the second of any"
    assert {f["category"] for f in notes} == {voices.VOICES} and len(notes) == 14      # at most 3 a voice
    kitco = next(f for f in notes if f["statement"].startswith("Kitco NEWS"))
    assert kitco["statement"].startswith("Kitco NEWS (bias: guests lean bullish (dealers, miners)), 6 Nov 2026, "
                                         "21:00 PKT: Ted Oakley of Oxbow Advisors expects")
    assert kitco["published_at"] == "2026-11-06T16:00:00Z" and out["digest"]["top"][0]["quoted"]
    assert r["summary"].endswith("14 notes from 7 voices since 24 Oct 2026, 12:00 PKT; 5 odds and survey findings. "
                                 "Voices are opinions: weigh each by its record and bias, never act on one alone.")
    _, only = ask(rig, "voices", categories=["sentiment.prediction_markets"])
    assert [f["category"] for f in only["findings"]] == ["sentiment.prediction_markets"] * 3


def test_voices_are_owned_by_their_reader_alone(kstore, settings, fake_transport):
    rig = collected(kstore, settings, fake_transport, feeds=("feed_kitco_podcast", "feed_dawn_business"))
    _, r = ask(rig, "news")
    assert r["findings"] and all("Kitco" not in e["source_name"] for e in r["evidence"])
    assert {i["source"] for i in rig.readers.news_history(30)["items"]} == {"Dawn"}
    shown = {v: {i.source_id for i in rp.readable_news(kstore.reader, rig.state, since=None, categories=None,
                                                         voices=v)} for v in (False, True)}
    assert shown == {False: {"src_dawn"}, True: {"src_kitco"}}, "the brief and the hourly check read no voices"
    _, v = ask(rig, "voices")
    assert {e["source_name"] for e in v["evidence"]} == {"Kitco NEWS"}
    cards = {c["name"]: c["categories"] for c in kstore.registries.producers["producers"] if c["kind"] == "tool"}
    others = [c for n, cs in cards.items() if n != "voices" for c in cs]
    assert not [(v, o) for v in cards["voices"] for o in others if covers(v, o) or covers(o, v)]
    assert "voices" in ASKABLE["predictor"] and "voices" in ASKABLE["critic"]


def test_nothing_past_the_cutoff(kstore, settings, fake_transport):
    rig = collected(kstore, settings, fake_transport, as_of=shift(CUTOFF, minutes=-20))
    _, r = ask(rig, "voices")
    assert r["findings"] == [] and r["status"] == "failed" and r["errors"][0]["code"] == "ALL_SOURCES_FAILED"


def test_settled_odds_are_not_shown(kstore, settings, fake_transport):
    """Kalshi's gold ladder settles 10 Nov, 03:00 PKT: a run after it, with no newer fetch, shows only the open ones."""
    rig = collected(kstore, settings, fake_transport, feeds=ODDS_FEEDS, as_of="2026-11-09T23:00:00Z")
    _, r = ask(rig, "voices", categories=["sentiment.prediction_markets"])
    assert [f["title"] for f in r["findings"]] == ["Kalshi: the Fed's next decision in bands",
                                                   "Polymarket: chances gold touches a level"]
