from __future__ import annotations

import pytest

from goldpaper.contracts import content_hash
from goldpaper.knowledge.digest import BUILD_DIGEST_VERSION, build_digest

from kfixtures import NEXT_RUN_ID, PREV_RUN_ID, RUN_AT, full_run, make_rig, make_state, seeded_rig

YESTERDAY = "2026-10-26T13:00:00Z"


def assert_answers_match_reference(rig, reference):
    for r in rig.readers.last_reads:
        assert (reference.gateway(r["read"], rig.state.gate_run()) or "ok") == r["answer"], r


@pytest.fixture
def rig(kstore, settings):
    return seeded_rig(kstore, settings, brief=False)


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


def test_other_runs_predictor_reports_are_locked_until_the_blind_view(kstore, settings, reference):
    prev = full_run(kstore, settings, run_id=PREV_RUN_ID, as_of=YESTERDAY)
    kstore.prices()
    rig = make_rig(kstore, settings)
    out = rig.readers.get_report(prev.state.blind_report_id)
    assert out["problems"][0]["code"] == "RECORD_LOCKED_UNTIL_BLIND"
    assert_answers_match_reference(rig, reference)
    child = next(i for i in prev.state.read_ids if i.startswith("rpt_"))
    assert "report" in rig.readers.get_report(child), "another run's tool Report is not locked"
    rig.state.blind_receipt_id = "rcp_01M5Z87B3890YH3E0HGRJM6BBA"
    assert rig.readers.get_report(prev.state.blind_report_id)["report"]["opinion_stage"] == "blind"
    assert_answers_match_reference(rig, reference)


def test_get_finding_with_its_evidence(rig, reference):
    rid = rig.readers.ask("news", {})["digest"]["report_id"]
    body = rig.store.reader.record(rid).body
    f = body["findings"][0]
    out = rig.readers.get_finding(f["finding_id"])
    assert out["report_id"] == rid and out["finding"] == f
    assert [e["evidence_id"] for e in out["evidence"]] == f["evidence_ids"]
    assert rig.readers.get_finding("fnd_01M5Z80K90M4Y44N9C69NTYZYP")["problems"][0]["code"] == \
        "NOT_AVAILABLE_AT_CUTOFF"
    assert_answers_match_reference(rig, reference)


def test_a_predictor_report_from_a_later_run_is_not_available_even_before_the_blind_view(kstore, settings,
                                                                                         reference):
    nxt = full_run(kstore, settings, run_id=NEXT_RUN_ID, as_of="2026-10-28T13:00:00Z")
    rig = make_rig(kstore, settings)
    out = rig.readers.get_report(nxt.state.blind_report_id)
    assert out["problems"][0]["code"] == "NOT_AVAILABLE_AT_CUTOFF", "the gate comes before the lock"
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
