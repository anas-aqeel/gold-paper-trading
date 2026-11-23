from __future__ import annotations

import pytest

from goldpaper.contracts import content_hash
from goldpaper.knowledge.digest import BUILD_DIGEST_VERSION, build_digest

from kfixtures import NEXT_RUN_ID, PREV_RUN_ID, RUN_AT, fetched, make_rig, make_state, ok, reasoning, seeded_rig, shift

def assert_answers_match_reference(rig, reference):
    for r in rig.readers.last_reads:
        assert (reference.gateway(r["read"], rig.state.gate_run()) or "ok") == r["answer"], r


@pytest.fixture
def rig(kstore, settings):
    return seeded_rig(kstore, settings, shown=False)


def test_ask_returns_the_digest_and_records_what_was_seen(rig, reference):
    out = rig.readers.ask("prices", {})
    d = out["digest"]
    stored = rig.store.reader.record(d["report_id"])
    assert stored.stored_at > RUN_AT, "a child stored after the cutoff is still readable by its own cycle"
    assert d == build_digest(stored.body, signals="shown") == reference.build_digest(stored.body)
    assert rig.state.read_ids == [d["report_id"]]
    assert rig.state.seen == [{"report_id": d["report_id"], "content_hash": content_hash(stored.body),
                               "signals": "shown", "digest_builder_version": BUILD_DIGEST_VERSION}]
    assert set(out) == {"digest"}
    assert stored.body["run"]["parent_run_id"] == rig.state.cutoff.run_id
    assert stored.body["request"]["as_of"] == RUN_AT and stored.body["request"]["requested_by"] == "predictor"
    assert_answers_match_reference(rig, reference)


def test_ask_hidden_signals_setting_is_obeyed(kstore, settings):
    kstore.prices()
    rig = make_rig(kstore, settings, state=make_state(signals="hidden"))
    out = rig.readers.ask("news", {})
    assert out["digest"]["signals"] == "hidden" and rig.state.seen[0]["signals"] == "hidden"


def test_ask_drops_unknown_categories_and_reads_since_as_karachi_midnight(rig):
    out = rig.readers.ask("news", {"categories": ["local.pk", "made.up"], "since": "2026-10-27"})
    assert out["problems"][0]["code"] == "UNKNOWN_VALUE" and "made.up" in out["problems"][0]["message"]
    request = rig.store.reader.record(out["digest"]["report_id"]).body["request"]
    assert request["categories"] == ["local.pk"] and request["since"] == "2026-10-26T19:00:00Z"
    assert rig.readers.ask("news", {"since": "2026-13-45"})["problems"][0]["code"] == "LLM_OUTPUT_INVALID"


def test_get_report_of_its_own_child_and_one_section(rig, reference):
    rid = rig.readers.ask("news", {})["digest"]["report_id"]
    out = rig.readers.get_report(rid)
    assert out["report"]["report_id"] == rid
    sec = rig.readers.get_report(rid, "summary")
    assert sec == {"report_id": rid, "section": "summary", "summary": out["report"]["summary"]}
    assert_answers_match_reference(rig, reference)


def test_get_report_reads_this_runs_reasoning_never_an_earlier_run(kstore, settings, reference):
    rig = seeded_rig(kstore, settings)
    fetched(rig.state)
    rid = ok(rig.tools.write_reasoning(reasoning(rig.state))).record_id
    assert rig.readers.get_report(rid) == {"reasoning": kstore.reader.record(rid).body}
    assert_answers_match_reference(rig, reference)
    other = make_rig(kstore, settings, state=make_state(run_id=PREV_RUN_ID, as_of=shift(RUN_AT, days=-1)))
    assert other.readers.get_report(rid)["problems"][0]["code"] == "NOT_AVAILABLE_AT_CUTOFF"
    assert_answers_match_reference(other, reference)


def test_unknown_and_later_records_answer_the_same_not_available(kstore, settings, reference):
    kstore.prices()
    later = make_rig(kstore, settings, state=make_state(run_id=NEXT_RUN_ID, as_of="2026-10-28T13:00:00Z"))
    kstore.at("2026-10-28T13:00:02Z")
    later_id = later.readers.ask("prices", {})["digest"]["report_id"]
    rig = make_rig(kstore, settings)
    for rid in (later_id, "rpt_01M5Z80M88SZJGDGPC334T0FW9", "not-an-id"):
        out = rig.readers.get_report(rid)
        assert out == {"problems": [out["problems"][0]]} and out["problems"][0]["code"] == "NOT_AVAILABLE_AT_CUTOFF"
        assert_answers_match_reference(rig, reference)
    assert rig.state.read_ids == []


def test_get_finding_with_its_evidence(rig, reference):
    rid = rig.readers.ask("news", {})["digest"]["report_id"]
    body = rig.store.reader.record(rid).body
    f = body["findings"][0]
    out = rig.readers.get_finding(f["finding_id"])
    assert out["report_id"] == rid and out["finding"] == f
    assert [e["evidence_id"] for e in out["evidence"]] == f["evidence_ids"]
    missing = rig.readers.get_finding("fnd_01M5Z80K90M4Y44N9C69NTYZYP")["problems"][0]
    assert (missing["code"], missing["message"]) == ("NOT_AVAILABLE_AT_CUTOFF", "fnd_01M5Z80K90M4Y44N9C69NTYZYP is in "
                                                     "no Report you have read: read the Report that holds it with "
                                                     "get_report first."), "says what to do, never just 'not available'"
    assert_answers_match_reference(rig, reference)


def test_price_history_keeps_each_days_last_reading_per_side_up_to_the_cutoff(kstore, settings, reference):
    tt = "gold.pk.rwp.tt_bar.tola_24k"
    for day, sell in (("2026-10-25", "419000"), ("2026-10-26", "420500")):
        kstore.prices(f"{day}T07:00:00Z", overrides={(tt, "sell"): "418000"})        # 12:00 PKT
        kstore.prices(f"{day}T13:00:00Z", overrides={(tt, "sell"): sell})            # 18:00 PKT: the day's last
    kstore.prices("2025-10-01T13:00:00Z")                                              # older than the window
    kstore.prices(shift(RUN_AT, minutes=-10))
    kstore.obs(tt, "sell", "430000", shift(RUN_AT, minutes=1))                         # after the cutoff: unseen
    rig = make_rig(kstore, settings)
    out = rig.readers.price_history(tt, 30)
    assert out["columns"] == ["date", "side", "value", "status", "source", "read_at", "observation_id"]
    assert (out["label"], out["unit"]) == ("TT-bar (Rawalpindi/Islamabad)", "PKR/tola") and "WebSearch" in out["note"]
    assert [r[:6] for r in out["rows"]] == [
        [d, s, v, "unverified", "pakgold.net", "18:00 PKT" if d != "2026-10-27" else "17:50 PKT"]
        for d, ss in (("2026-10-25", "419000"), ("2026-10-26", "420500"), ("2026-10-27", "422156"))
        for s, v in (("buy", "420956"), ("sell", ss))]
    assert rig.state.read_ids == [r[6] for r in out["rows"]] and all(i.startswith("obs_") for i in rig.state.read_ids)
    assert [r[0] for r in rig.readers.price_history(tt, 1)["rows"]] == ["2026-10-26"] * 2 + ["2026-10-27"] * 2, \
        "one day back: 24 hours, to yesterday's 18:00 reading"
    assert_answers_match_reference(rig, reference)


def test_news_history_lists_tagged_items_newest_first_and_matches_words(kstore, settings, reference):
    kstore.news("(Illustrative) Fed holds rates steady", source_id="src_fed", categories=("macro.us",),
                stored_at="2026-10-20T10:00:00Z")
    kstore.news("(Illustrative) Gold price falls by Rs1,300 per tola", categories=("local.pk.gold_market",))
    kstore.news("(Illustrative) Untagged sports item", categories=())
    kstore.news("(Illustrative) Gold after the cutoff", stored_at=shift(RUN_AT, minutes=1))
    kstore.news("(Illustrative) Gold two months ago", stored_at="2026-08-20T10:00:00Z")
    rig = make_rig(kstore, settings)
    out = rig.readers.news_history(30)
    assert [i["title"] for i in out["items"]] == ["(Illustrative) Gold price falls by Rs1,300 per tola",
                                                  "(Illustrative) Fed holds rates steady"] and out["count"] == 2
    first = out["items"][0]
    assert first["source"] == "Business Recorder" and first["categories"] == ["local.pk.gold_market"]
    assert first["first_stored_at"] == "27 Oct 2026, 15:50 PKT" and first["url"].startswith("https://example.org/")
    assert rig.state.read_ids == [i["item_id"] for i in out["items"]]
    assert [i["title"] for i in rig.readers.news_history(120, "gold")["items"]] == [
        "(Illustrative) Gold price falls by Rs1,300 per tola", "(Illustrative) Gold two months ago"]
    assert_answers_match_reference(rig, reference)


def test_convert_units_is_exact_and_rounded_only_in_its_answer(rig):
    c = rig.readers.convert_units
    assert c({"value": "4061.16", "from_unit": "troy_ounce", "to_unit": "tola", "kind": "price_per_unit"}) == \
        {"result": "1522.935", "unit": "tola", "kind": "price_per_unit"}
    assert c({"value": "1", "from_unit": "tola", "to_unit": "gram", "kind": "amount"})["result"] == "11.6638038"
    assert c({"value": "422156", "from_unit": "tola", "to_unit": "10g", "kind": "price_per_unit"})["result"] == \
        "361936.815158019"                                       # 4,221,560 / 11.6638038, half-even to 10 places
    assert rig.state.read_ids == [], "a calculator reads nothing"


def test_convert_currency_uses_the_dollar_stored_by_the_cutoff_at_its_mid(rig):
    rig.store.obs("fx.usdpkr.open_market", "buy", "300.00", "2026-10-27T13:00:01Z")    # after the cutoff: unseen
    out = rig.readers.convert_currency({"amount": "100", "from": "USD", "to": "PKR"})
    assert out == {"result": "27875", "currency": "PKR", "mid_rate": "278.75",
                   "buy": {"rate": "277.50", "read_at": "27 Oct 2026, 17:50 PKT", "status": "unverified"},
                   "sell": {"rate": "280.00", "read_at": "27 Oct 2026, 17:50 PKT", "status": "unverified"},
                   "source": "pakgold.net"}
    fx = [rig.store.reader.latest_observation("fx.usdpkr.open_market", s, stored_by=RUN_AT).observation_id
          for s in ("buy", "sell")]
    assert rig.state.read_ids == fx
    assert rig.readers.convert_currency({"amount": "1000000", "from": "PKR", "to": "USD"})["result"] == \
        "3587.4439461883"
    (same,) = rig.readers.convert_currency({"amount": "1", "from": "USD", "to": "USD"})["problems"]
    assert same["code"] == "LLM_OUTPUT_INVALID" and same["message"] == \
        "Convert USD to PKR or PKR to USD, not USD to USD."


def test_convert_currency_without_a_stored_dollar_is_a_plain_refusal(kstore, settings):
    kstore.prices(skip=[("fx.usdpkr.open_market", "sell")])
    rig = make_rig(kstore, settings)
    (p,) = rig.readers.convert_currency({"amount": "100", "from": "USD", "to": "PKR"})["problems"]
    assert p["code"] == "NOT_AVAILABLE_AT_CUTOFF" and p["message"] == (
        "No open-market dollar buy and sell were stored by the cutoff, so nothing can be converted.")
    assert rig.state.read_ids == []


def test_read_news_gives_the_stored_text_bounded_and_gated(kstore, settings, reference):
    from goldpaper.knowledge.readers import NEWS_TEXT_CHARS
    from goldpaper.knowledge.reports import article_text_loader
    long = "(Illustrative) Gold rose as the dollar fell. " * 200
    item = kstore.news("(Illustrative) Gold rises on a weaker dollar", text=long)
    later = kstore.news("(Illustrative) Gold after the cutoff", stored_at=shift(RUN_AT, minutes=1), text="later")
    rig = make_rig(kstore, settings, article_text=article_text_loader(kstore.articles_dir))
    out = rig.readers.read_news(item.item_id)
    assert (out["title"], out["source"], out["url"]) == (item.title, "Business Recorder", item.url)
    assert len(out["text"]) <= NEWS_TEXT_CHARS and out["text"].endswith("…")
    assert rig.state.read_ids == [item.item_id]
    for gone in (later.item_id, "nws_01M5Z80K90E4M2JBPP4EF0ZKYE"):
        assert rig.readers.read_news(gone)["problems"][0]["code"] == "NOT_AVAILABLE_AT_CUTOFF"
    assert rig.state.read_ids == [item.item_id]
    excerpt = rig.readers.news_history(30)["items"][0]["excerpt"]
    assert len(excerpt) <= 300 and long.startswith(excerpt[:-1])
    assert_answers_match_reference(rig, reference)


def test_analysis_tools_read_the_stored_history_as_of_the_cutoff(rig, reference):
    (p,) = rig.readers.move_odds("tt_bar_buy", 7, "0.76")["problems"]
    assert p["code"] == "NOT_AVAILABLE_AT_CUTOFF" and p["message"].startswith("Only 0 windows of 7 days fit")
    assert rig.readers.daily_range("parity", 14)["problems"][0]["message"].startswith("Only 0 day-to-day changes")
    (p,) = rig.readers.bracket_odds("430000", "410000")["problems"]
    assert p["code"] == "NOT_AVAILABLE_AT_CUTOFF" and "91 days" in p["message"] and p["message"].startswith(
        "7 days: too little daily history, tt_bar_buy 0.0 and parity 0.0 effective windows")
    out = rig.readers.remaining_move_after_costs(1, [{"price": "430000", "chance": "1"}], "days")
    assert (out["tt_bar_sell"], out["tt_bar_buy"], out["round_trip_per_tola"], out["if_bought_now"]["worst_pkr"]) == \
        ("422156", "420956", "3200", "5844")
    assert rig.state.read_ids == out["ids"] and len(out["ids"]) == 2
    (bad,) = rig.readers.remaining_move_after_costs(1, [{"price": "430000", "chance": "0.5"}], "days")["problems"]
    assert bad["code"] == "LLM_OUTPUT_INVALID" and bad["field"] == "scenarios"
    assert_answers_match_reference(rig, reference)
