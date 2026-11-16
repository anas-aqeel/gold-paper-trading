from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from goldpaper import config, contracts, ids, timeutil, types
from goldpaper.knowledge.gate import record_gate
from goldpaper.timeutil import FrozenClock
from goldpaper.units import GRAMS, convert_currency, convert_units, fx_mid, parity


def test_utc_strings():
    assert timeutil.to_utc_str(datetime(2026, 10, 27, 18, 41, 6, 999999, tzinfo=timeutil.PKT)) == "2026-10-27T13:41:06Z"
    with pytest.raises(timeutil.NaiveTimeError):
        timeutil.to_utc_str(datetime(2026, 10, 27, 13, 0))
    with pytest.raises(ValueError):
        timeutil.parse_utc("2026-10-27T13:00:00+00:00")
    assert timeutil.fmt_pkt("2026-10-27T12:58:41Z") == "27 Oct 2026, 17:58 PKT"
    assert timeutil.karachi_date("2026-10-27T19:30:00Z") == date(2026, 10, 28)
    assert timeutil.to_utc_str(FrozenClock("2026-10-27T13:00:00Z").advance(minutes=15)) == "2026-10-27T13:15:00Z"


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


def test_run_days_and_counter_hours(calendar):
    assert date(2026, 11, 9) in calendar.holidays and calendar.version == "1.2"
    assert date(2027, 3, 10) not in calendar.holidays      # planned estimates are not in force
    assert calendar.is_session("2026-10-31") and not calendar.is_session("2026-11-01")    # Sat yes, Sun no
    assert not calendar.is_session("2026-11-09")                                            # Iqbal Day
    assert calendar.in_counter_hours("2026-10-27T13:00:00Z")                                 # 18:00 PKT
    assert not calendar.in_counter_hours("2026-10-27T16:00:00Z")                             # 21:00 PKT closes


def test_world_market_hours_follow_new_york():
    # Friday close is 17:00 New York: 02:00 PKT Saturday before 1 Nov 2026, 03:00 PKT after US clocks go back.
    assert timeutil.world_market_open("2026-10-30T20:59:59Z") and not timeutil.world_market_open("2026-10-30T21:00:00Z")
    assert timeutil.world_market_open("2026-11-06T21:59:59Z") and not timeutil.world_market_open("2026-11-06T22:00:00Z")
    assert not timeutil.world_market_open("2026-11-01T12:00:00Z")                        # Sunday before 18:00 ET
    assert timeutil.world_market_open("2026-11-01T23:30:00Z")                            # Sunday 18:30 EST
    assert not timeutil.world_market_open("2026-11-03T22:30:00Z")                        # Tue daily break


@pytest.mark.parametrize("at,slot", [
    ("2026-10-27T07:00:00Z", "2026-10-27T07:00:00Z"),     # 12:00 PKT
    ("2026-10-27T12:59:59Z", "2026-10-27T07:00:00Z"),     # 17:59 PKT: still the 12:00 slot
    ("2026-10-27T13:30:00Z", "2026-10-27T13:00:00Z"),     # 18:30 PKT
    ("2026-10-28T06:59:59Z", "2026-10-27T13:00:00Z"),     # 11:59 PKT: yesterday's 18:00 slot
])
def test_slot_is_the_latest_run_time_at_or_before(at, slot):
    assert timeutil.slot_at(at, config.RULES.run_slots_pkt) == slot


def test_settings_from_env_and_no_model_default(tmp_path):
    s = config.load_settings({"GOLDPAPER_DATA_DIR": str(tmp_path), "GOLDPAPER_CONFIG": str(tmp_path / "none.toml")})
    assert s.model is None and s.notifier == "outbox" and s.mode == "live" and s.effort == "high"
    assert s.db_path == tmp_path / "store" / "live.sqlite3"
    assert (s.agent_home / "predictor" / "CLAUDE.md").is_file() and (s.agent_home / "critic" / "CLAUDE.md").is_file()


def test_settings_from_admin_toml(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[paths]\ndata_dir = "{tmp_path}/d"\n[agent]\nmodel = "{config.EXAMPLE_MODEL_ID}"\neffort = "max"\n'
                   '[notifier]\nadapter = "outbox"\nto = "channel:test"\n')
    s = config.load_settings({"GOLDPAPER_CONFIG": str(cfg)})
    assert s.model == config.EXAMPLE_MODEL_ID and s.notify_to == "channel:test" and s.data_dir == tmp_path / "d"
    assert s.effort == "max" and config.load_settings({"GOLDPAPER_CONFIG": str(cfg), "GOLDPAPER_EFFORT": "xhigh"}
                                                      ).effort == "xhigh"
    s2 = config.load_settings({"GOLDPAPER_CONFIG": str(cfg), "GOLDPAPER_MODEL": "other-placeholder"})
    assert s2.model == "other-placeholder"                        # env wins
    assert (s.fast_model, s.surface_model) == (None, None)
    cfg.write_text(f'[agent]\nmodel = "{config.EXAMPLE_MODEL_ID}"\nsurface_model = "surface-placeholder"\n'
                   '[agent.critic]\nmodel = "top-placeholder"\n[budget.weekly]\n"top-placeholder" = "40"\n')
    s3 = config.load_settings({"GOLDPAPER_CONFIG": str(cfg)})
    assert (s3.fast_model, s3.surface_model) == (None, "surface-placeholder"), "the specialists' surface passes"
    assert (s3.model_for("predictor"), s3.model_for("critic")) == (config.EXAMPLE_MODEL_ID, "top-placeholder")
    assert s3.effort_for("critic") == "high" and s3.weekly_budget == {"top-placeholder": Decimal("40")}


def test_forbidden_agent_env_and_secrets(tmp_path):
    assert config.forbidden_agent_env({"ANTHROPIC_API_KEY": "x", "ANTHROPIC_BASE_URL": "", "PATH": "/bin",
                                       "CLAUDE_CODE_OAUTH_TOKEN": "t", "CLAUDE_X_BASE_URL": "y"}) == \
        ["ANTHROPIC_API_KEY", "CLAUDE_X_BASE_URL"]
    (tmp_path / "claude_oauth_token").write_text("tok-from-credential\n")
    env = {"CREDENTIALS_DIRECTORY": str(tmp_path), "CLAUDE_CODE_OAUTH_TOKEN": "tok-from-env"}
    assert config.read_secret("claude_oauth_token", env) == "tok-from-credential"
    assert config.read_secret("claude_oauth_token", {"CLAUDE_CODE_OAUTH_TOKEN": "t"}) == "t"
    with pytest.raises(KeyError):
        config.read_secret("api_key", {})


def test_rules_hash_is_stable():
    assert config.rules_hash() == config.rules_hash(config.Rules())
    assert config.rules_hash(config.Rules(weekly_usage_skip_pct=90)) != config.rules_hash()
    r = config.RULES
    assert (r.start_cash_pkr, r.packing_per_tola_pkr) == (Decimal(1000000), Decimal(2000))
    assert (r.recent_decisions_shown, r.max_turns, r.cycle_cap_minutes) == (5, 60, 70)
    assert r.run_slots_pkt == ("12:00", "18:00") and config.RULES_VERSION == "p2.0"


def test_ids():
    at = datetime(2026, 10, 27, 12, 58, 41, tzinfo=timezone.utc)
    a = ids.new_id("dcn", at, randomness=bytes(10))
    assert ids.is_id(a, "dcn") and not ids.is_id(a, "rpt") and a == "dcn_01M5YQ20Z80000000000000000"
    assert ids.new_id("obs", at) < ids.new_id("obs", at + timedelta(seconds=1))
    for gone in ("xyz", "prd", "out", "prp", "viw"):
        with pytest.raises(ValueError):
            ids.new_id(gone, at)
    with pytest.raises(TypeError):
        ids.new_id("rcp")                    # rule 7: the time comes from a Clock, never datetime.now()


def test_types_roundtrip_and_contract_shapes(reference):
    at = datetime(2026, 10, 27, 13, 5, tzinfo=timezone.utc)
    rc = types.Receipt(receipt_id=ids.new_id("rcp", at), action="write_decision", record_type="decision",
                       record_id=None, status="rejected", hash=None, prev_hash=None,
                       created_at="2026-10-27T13:05:00Z", run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYE",
                       errors=(types.Problem(code="LLM_OUTPUT_INVALID", message="You hold 0 tolas.",
                                             field="tolas", level="error"),))
    assert contracts.validate(rc.contract()) == []
    q = types.PriceQuote(observation_id=ids.new_id("obs", at), name="gold.pk.rwp.tt_bar.tola_24k", side="sell",
                         value="422156.0000", unit="PKR/tola", source_id="src_pakgold",
                         observed_at="2026-10-27T12:58:00Z", status="unverified")
    d = types.to_dict(q)
    assert d["flags"] == [] and types.from_plain(types.PriceQuote, dict(d, unknown=1)) == q
    sr = types.StoredRecord(seq=1, record_type="decision", record_id="dcn_x", body={},
                            stored_at="2026-10-27T13:00:05Z",
                            content_hash="sha256:" + "0" * 64, prev_hash=None, hash="sha256:" + "1" * 64,
                            run=types.RunRef(run_id="run_a", root_run_id="run_a", mode="live"),
                            as_of="2026-10-27T13:00:00Z")
    run = {"root_run_id": "run_b", "mode": "live", "as_of": "2026-10-27T13:00:04Z"}
    assert reference.readable(record_gate(sr), run) is False                             # stored after T, other root
    assert reference.readable(record_gate(sr), dict(run, as_of="2026-10-27T13:00:05Z")) is True
    st = types.RunState(cutoff=types.Cutoff(run_id="run_b", root_run_id="run_b", mode="live",
                                            as_of="2026-10-27T13:00:04Z", slot="2026-10-27T13:00:00Z"))
    assert st.gate_run() == run | {"run_id": "run_b"}
    assert reference.gateway({"tool": "get_report", "gate": record_gate(sr)}, st.gate_run()) == \
        "NOT_AVAILABLE_AT_CUTOFF"


# --- units: exact Decimal, never rounded inside
T, OZ = Decimal("11.6638038"), Decimal("31.1034768")


@pytest.mark.parametrize("unit,grams", [("tola", T), ("gram", 1), ("10g", 10), ("troy_ounce", OZ), ("kg", 1000)])
def test_every_unit_pair_both_kinds(unit, grams):
    assert GRAMS[unit] == grams
    for other, g in GRAMS.items():
        assert convert_units("2", unit, other, "amount") == Decimal(2) * grams / g
        assert convert_units("2", unit, other, "price_per_unit") == Decimal(2) * g / grams
        there = convert_units("422156.25", unit, other, "price_per_unit")
        back = convert_units(there, other, unit, "price_per_unit")
        assert back.quantize(Decimal("0.0001")) == Decimal("422156.2500")


def test_exact_values_and_parity():
    assert convert_units("1", "tola", "troy_ounce", "amount") == Decimal("0.375")
    assert convert_units("1", "tola", "kg", "amount") == Decimal("0.0116638038")
    assert convert_units("4061.16", "troy_ounce", "tola", "price_per_unit") == Decimal("1522.935")
    assert convert_units("422156", "tola", "10g", "price_per_unit") == Decimal("422156") * 10 / T
    assert fx_mid("277.50", "280.00") == Decimal("278.75")
    assert parity("4061.16", "278.75") == Decimal("4061.16") * Decimal("0.375") * Decimal("278.75")
    assert convert_currency("100", "USD", "PKR", "278.75") == Decimal("27875.00")
    assert convert_currency("27875", "PKR", "USD", "278.75") == Decimal("100")
    assert convert_currency("1", "PKR", "USD", "278.75").quantize(Decimal("1e-10")) == Decimal("0.0035874439")
    for bad in (("1", "USD", "USD"), ("1", "PKR", "EUR"), (1.5, "USD", "PKR")):
        with pytest.raises((TypeError, ValueError)):
            convert_currency(*bad, "278.75")


@pytest.mark.parametrize("args", [(4061.16, "tola", "gram", "amount"), ("1", "ounce", "gram", "amount"),
                                  ("1", "tola", "lb", "amount"), ("1", "tola", "gram", "price")])
def test_floats_and_unknown_units_or_kinds_are_refused(args):
    with pytest.raises((TypeError, ValueError)):
        convert_units(*args)
