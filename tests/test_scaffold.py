"""Tests for the scaffolder's modules: contracts, timeutil, config, ids, types. They pin production rules to
tests/contract/reference.py so the builders can rely on them."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from jsonschema import Draft7Validator

from goldpaper import config, contracts, ids, timeutil, types
from goldpaper.timeutil import FrozenClock, MarketCalendar

EXAMPLES = sorted((Path(contracts.CONTRACTS_DIR) / "examples").glob("*.json"))


# ------------------------------------------------------------------ contracts vs reference

@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_hashes_match_reference(path, reference):
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert contracts.canonical_bytes(doc) == reference.canonical_bytes(doc)
    assert contracts.content_hash(doc) == reference.content_hash(doc)
    prev = "sha256:" + "0" * 64
    assert contracts.chain_hash(prev, doc) == reference.chain_hash(prev, doc)
    assert contracts.chain_hash(None, doc) == reference.chain_hash(None, doc)


def test_canonical_bytes_unicode_and_order():
    a = {"b": "Rs 422,136 – ±0.5%", "a": [1, {"z": None, "y": True}]}
    assert contracts.canonical_bytes(a) == '{"a":[1,{"y":true,"z":null}],"b":"Rs 422,136 – ±0.5%"}'.encode()


def test_prediction_example_chain_hash_is_its_hash():
    p = json.loads((contracts.CONTRACTS_DIR / "examples/p3-decision.prediction.json").read_text())
    assert contracts.chain_hash(p["prev_hash"], p) == p["hash"]


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_examples_validate_strict_and_lenient(path, reference):
    doc = json.loads(path.read_text(encoding="utf-8"))
    if "contract" not in doc:
        pytest.skip("not a contract record")
    contract = doc["contract"]
    if contract == "report" and "llm-output" in path.name:
        pytest.skip("llm-output")
    assert contracts.validate(doc) == [], path.name
    assert contracts.read_lenient(doc) == []
    schema = contracts.load_schema(contract, doc["schema_version"])
    assert contracts.lenient(schema) == reference.lenient(schema)


def test_reader_refuses_unknown_major():
    doc = json.loads((contracts.CONTRACTS_DIR / "examples/p1-write-prediction.receipt.json").read_text())
    with pytest.raises(contracts.ContractError):
        contracts.read_lenient(dict(doc, schema_version="2.0"))
    future = dict(doc, schema_version="1.9", new_field="x")
    assert contracts.validate(future, version="1.0") != []      # strict rejects
    assert contracts.read_lenient(future) == []                  # a 1.x reader reads it


def test_render_llm_schema_matches_reference(registries, reference):
    ref_reg = reference.Registries(registries.root)
    tpl = contracts.load_schema("report", "1.1", "llm-output")
    card = registries.card("predictor")
    ours = contracts.render_llm_schema(tpl, registries, card, max_findings=8)
    assert ours == reference.render_llm_schema(tpl, ref_reg, card, max_findings=8)
    Draft7Validator.check_schema(ours)
    assert '"$comment": "enum-from-registry' not in json.dumps(ours)


def test_decimals_never_floats():
    assert contracts.q4("422136") == "422136.0000"
    assert contracts.dec_str(Decimal("0.52109"), 2) == "0.52"
    assert contracts.dec_str("2.00005", 4) == "2.0000"          # half-even
    with pytest.raises(TypeError):
        contracts.dec(4061.16)
    with pytest.raises(ValueError):
        contracts.dec("4,061.16")


# ------------------------------------------------------------------ registries

def test_every_registry_validates_and_is_loaded(registries):
    schema = json.loads((registries.root / "registry.schema.json").read_text())
    v = Draft7Validator(schema)
    files = sorted(p.stem for p in registries.root.glob("*.json") if p.name != "registry.schema.json")
    assert files == sorted(contracts.REGISTRY_FILES)
    for name in files:
        assert list(v.iter_errors(registries.raw[name])) == [], name


def test_registry_stamp(registries):
    st = registries.stamp()
    assert set(st.versions) == set(contracts.REGISTRY_FILES)
    assert st.hash.startswith("sha256:") and st.hash == registries.stamp().hash


def test_phase1_registry_entries(registries):
    for s in ("src_gold_api", "src_fed", "src_brecorder", "src_app", "src_gdelt", "src_pakgold", "src_sarafa_pk"):
        assert registries.source_active(s), s
    assert not registries.source_active("src_ary")
    feeds = registries.active_feeds()
    assert {f["source_id"] for f in feeds} >= {"src_gold_api", "src_fed", "src_brecorder", "src_app", "src_gdelt"}
    assert len(registries.active_feeds("gdelt_doc")) == 6                       # six fixed searches (Q5)
    for f in registries.feeds:
        assert registries.source(f["source_id"]) is not None
        assert f["url"] is None or f["url"].startswith("https://")
    cats = {c["code"] for c in registries.categories if c["status"] == "active"}
    for k in registries.keywords:
        assert k["category"] in cats
    assert registries.metric("gold.pk.khi.association.tola_24k")["status"] == "active"
    assert registries.reference_series() == ("gold.pk.rwp.tt_bar.tola_24k", "sell", "0.5", "res.view.dir3.v1")


def test_problem_codes(registries):
    p = contracts.problem("NOT_AVAILABLE_AT_CUTOFF", "past the gate", reg=registries)
    assert p.level == "error"
    assert contracts.problem("LOCAL_STALE_V3", "x", source="live_gold_rate", reg=registries).level == "warning"
    with pytest.raises(KeyError):
        contracts.problem("MADE_UP", "x", reg=registries)


# ------------------------------------------------------------------ time

def test_utc_strings():
    assert timeutil.to_utc_str(datetime(2026, 10, 27, 18, 41, 6, 999999, tzinfo=timeutil.PKT)) == "2026-10-27T13:41:06Z"
    with pytest.raises(timeutil.NaiveTimeError):
        timeutil.to_utc_str(datetime(2026, 10, 27, 13, 0))
    with pytest.raises(ValueError):
        timeutil.parse_utc("2026-10-27T13:00:00+00:00")
    assert timeutil.fmt_pkt("2026-10-27T12:58:41Z") == "27 Oct 2026, 17:58 PKT"
    assert timeutil.karachi_date("2026-10-27T19:30:00Z") == date(2026, 10, 28)


@pytest.mark.parametrize("text,expected,code", [
    ("Tue, 27 Oct 2026 18:41:06 +0500", "2026-10-27T13:41:06Z", None),
    ("Wed, 28 Oct 2026 18:00:00 GMT", "2026-10-28T18:00:00Z", None),
    ("2026-10-27T18:41:06+05:00", "2026-10-27T13:41:06Z", None),
    ("2026-10-27T13:41:06Z", "2026-10-27T13:41:06Z", None),
    ("20261027T113000Z", "2026-10-27T11:30:00Z", None),
    ("2026-10-27T16:09:00", None, "NO_TIMEZONE"),
    ("5:37 pm", None, "NO_TIMEZONE"),
    ("Tue, 27 Oct 2026 18:41:06 -0000", None, "NO_TIMEZONE"),
    ("", None, "NO_PUBLISH_TIME"),
    (None, None, "NO_PUBLISH_TIME"),
    ("yesterday", None, "UNKNOWN_VALUE"),
])
def test_parse_source_time_never_guesses(text, expected, code, registries):
    ts, prob = timeutil.parse_source_time(text)
    assert ts == expected
    assert (prob.code if prob else None) == code
    if prob:
        assert registries.problem_level(prob.code) == "warning"


def test_frozen_clock():
    c = FrozenClock("2026-10-27T13:00:00Z")
    assert timeutil.to_utc_str(c.advance(minutes=15)) == "2026-10-27T13:15:00Z"
    assert c.now().tzinfo is not None


def test_calendar_matches_reference(calendar, reference):
    hol = sorted(calendar.holidays)
    assert date(2026, 11, 9) in calendar.holidays and calendar.version == "1.0"
    assert date(2027, 3, 10) not in calendar.holidays      # planned estimates are not in force
    start = datetime(2026, 10, 20, 13, 0, tzinfo=timezone.utc)
    for i in range(0, 120, 3):
        a = timeutil.to_utc_str(start + timedelta(days=i))
        for j in (0, 1, 6, 13, 40):
            b = timeutil.to_utc_str(start + timedelta(days=i + j, hours=7))
            assert calendar.sessions_between(a, b) == reference.sessions_between(a, b, hol)
        for n in (1, 6, 12, 24):
            assert calendar.session_deadline(a, n) == reference.case_deadline(a, n, hol)
        assert timeutil.session_index(a) == reference.session_index(a)
    times = [timeutil.to_utc_str(start + timedelta(days=k)) for k in range(0, 90, 5)]
    assert timeutil.count_independent(times) == reference.count_independent(times)


def test_sessions_and_counter_hours(calendar):
    assert calendar.is_session("2026-10-31") and not calendar.is_session("2026-11-01")    # Sat yes, Sun no
    assert not calendar.run_day("2026-11-09")                                               # Iqbal Day
    assert calendar.in_counter_hours("2026-10-27T13:00:00Z")                                 # 18:00 PKT
    assert not calendar.in_counter_hours("2026-10-27T16:00:00Z")                             # 21:00 PKT closes
    assert calendar.nth_session_after("2026-11-07", 1) == date(2026, 11, 10)                # skips Sun and Iqbal Day
    assert calendar.sessions_up_to("2026-11-10", 3) == [date(2026, 11, 6), date(2026, 11, 7), date(2026, 11, 10)]
    cal2 = MarketCalendar(["2026-11-10"])
    assert cal2.session_deadline("2026-11-09T13:00:00Z", 1) == "2026-11-11T19:00:00Z"


def test_world_market_hours_follow_new_york():
    # Friday close is 17:00 New York: 02:00 PKT Saturday before 1 Nov 2026, 03:00 PKT after US clocks go back.
    assert timeutil.world_market_open("2026-10-30T20:59:59Z") and not timeutil.world_market_open("2026-10-30T21:00:00Z")
    assert timeutil.world_market_open("2026-11-06T21:59:59Z") and not timeutil.world_market_open("2026-11-06T22:00:00Z")
    assert not timeutil.world_market_open("2026-11-01T12:00:00Z")                        # Sunday before 18:00 ET
    assert timeutil.world_market_open("2026-11-01T23:30:00Z")                            # Sunday 18:30 EST
    assert not timeutil.world_market_open("2026-11-03T22:30:00Z")                        # Tue daily break
    assert timeutil.to_utc_str(timeutil.world_last_close("2026-11-07T10:00:00Z")) == "2026-11-06T22:00:00Z"


# ------------------------------------------------------------------ config, ids, types

def test_settings_from_env_and_no_model_default(tmp_path):
    s = config.load_settings({"GOLDPAPER_DATA_DIR": str(tmp_path), "GOLDPAPER_CONFIG": str(tmp_path / "none.toml")})
    assert s.model is None and s.notifier == "outbox" and s.mode == "live"
    assert s.db_path == tmp_path / "store" / "live.sqlite3" and s.replay_db_path != s.db_path
    assert s.for_replay().db_path == s.replay_db_path and s.for_replay().mode == "replay"
    assert s.tools_dir.name == "tools" and (s.tools_dir / "live_gold_rate.py").is_file()
    assert (s.agent_home / "CLAUDE.md").is_file()


def test_settings_from_admin_toml(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[paths]\ndata_dir = "{tmp_path}/d"\n[agent]\nmodel = "{config.EXAMPLE_MODEL_ID}"\n'
                   '[notifier]\nadapter = "outbox"\nto = "channel:test"\n')
    s = config.load_settings({"GOLDPAPER_CONFIG": str(cfg)})
    assert s.model == config.EXAMPLE_MODEL_ID and s.notify_to == "channel:test" and s.data_dir == tmp_path / "d"
    s2 = config.load_settings({"GOLDPAPER_CONFIG": str(cfg), "GOLDPAPER_MODEL": "other-placeholder"})
    assert s2.model == "other-placeholder"                        # env wins


def test_forbidden_agent_env_and_secrets(tmp_path):
    assert config.forbidden_agent_env({"ANTHROPIC_API_KEY": "x", "ANTHROPIC_BASE_URL": "", "PATH": "/bin"}) == \
        ["ANTHROPIC_API_KEY"]
    assert set(config.FORBIDDEN_AGENT_ENV) >= {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"}
    (tmp_path / "claude_oauth_token").write_text("tok-from-credential\n")
    env = {"CREDENTIALS_DIRECTORY": str(tmp_path), "CLAUDE_CODE_OAUTH_TOKEN": "tok-from-env"}
    assert config.read_secret("claude_oauth_token", env) == "tok-from-credential"
    assert config.read_secret("claude_oauth_token", {"CLAUDE_CODE_OAUTH_TOKEN": "t"}) == "t"
    assert config.read_secret("whatsapp_token", {}) is None
    with pytest.raises(KeyError):
        config.read_secret("api_key", {})


def test_rules_hash_is_stable():
    assert config.rules_hash() == config.rules_hash(config.Rules())
    assert config.rules_hash(config.Rules(weekly_usage_skip_pct=90)) != config.rules_hash()
    r = config.RULES
    assert r.packing_per_bar_pkr / r.bar_tola == r.buy_min_target_margin_per_tola        # Rs 2,000 ÷ 2 tola
    assert (r.call_horizon_sessions, r.view_horizon_days, r.max_turns, r.sessions_per_day) == (12, 14, 30, 2)


def test_ids():
    at = datetime(2026, 10, 27, 12, 58, 41, tzinfo=timezone.utc)
    a = ids.new_id("prd", at, randomness=bytes(10))
    assert ids.is_id(a, "prd") and not ids.is_id(a, "rpt")
    assert ids.id_time(a) == at
    assert ids.new_id("obs", at) < ids.new_id("obs", at + timedelta(seconds=1))
    with pytest.raises(ValueError):
        ids.new_id("xyz")
    import re
    assert re.fullmatch(r"^[a-z]{3}_[0-9A-HJKMNP-TV-Z]{26}$", ids.new_id("rcp"))


def test_types_roundtrip_and_contract_shapes(reference):
    rc = types.Receipt(receipt_id=ids.new_id("rcp"), action="write_prediction", record_type="prediction",
                       record_id=None, status="rejected", hash=None, prev_hash=None,
                       created_at="2026-10-27T13:05:00Z", run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYE",
                       errors=(types.Problem(code="LLM_OUTPUT_INVALID", message="target must be above entry",
                                             field="target", level="error"),))
    assert contracts.validate(rc.contract()) == []
    q = types.PriceQuote(observation_id=ids.new_id("obs"), name="gold.pk.rwp.tt_bar.tola_24k", side="sell",
                         value="422156.0000", unit="PKR/tola", source_id="src_pakgold",
                         observed_at="2026-10-27T12:58:00Z", stored_at="2026-10-27T12:58:02Z", status="unverified")
    d = types.to_dict(q)
    assert d["flags"] == [] and types.from_dict(types.PriceQuote, dict(d, unknown=1)) == q
    sr = types.StoredRecord(seq=1, record_type="prediction", record_id="prd_x", body={}, stored_at="2026-10-27T13:00:05Z",
                            content_hash="sha256:" + "0" * 64, prev_hash=None, hash="sha256:" + "1" * 64,
                            run=types.RunRef(run_id="run_a", root_run_id="run_a", mode="live"), as_of="2026-10-27T13:00:00Z")
    run = {"root_run_id": "run_b", "mode": "live", "as_of": "2026-10-27T13:00:04Z"}
    assert reference.readable(sr.gate_view(), run) is False                              # stored after T, other root
    assert reference.readable(sr.gate_view(), dict(run, as_of="2026-10-27T13:00:05Z")) is True
    st = types.RunState(cutoff=types.Cutoff(run_id="run_a", root_run_id="run_a", mode="live", as_of="2026-10-27T13:00:00Z"))
    assert reference.gateway({"tool": "open_items"}, st.gate_run()) == "RECORD_LOCKED_UNTIL_BLIND"
    st.blind_receipt_id = "rcp_x"
    assert reference.gateway({"tool": "open_items"}, st.gate_run()) is None
