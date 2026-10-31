"""contracts/ and goldpaper.contracts against reference.py: every schema and registry file, the records a run stores
(strict for producers, lenient for readers, a new major refused), hashes, the model-facing schema and the registries."""

from __future__ import annotations

import copy
import json
import re
from decimal import Decimal

import pytest
from jsonschema import Draft7Validator

from goldpaper import contracts

from kfixtures import buy_call, full_run

SCHEMAS = sorted(contracts.CONTRACTS_DIR.glob("*.schema.json"))
PROBLEM_CALL = re.compile(r'\b(?:problem|_p|_warn|_refuse)\(\s*"([A-Z][A-Z_]*)"|\bcode="([A-Z][A-Z_]*)"')


def test_the_folder_holds_the_schemas_and_registries_only():
    assert sorted(p.name for p in contracts.CONTRACTS_DIR.iterdir()) == \
        sorted([f"{n}.json" for n in contracts.REGISTRY_FILES] + [p.name for p in SCHEMAS])
    for p in SCHEMAS:
        name, schema = p.name.removesuffix(".schema.json"), json.loads(p.read_text(encoding="utf-8"))
        Draft7Validator.check_schema(schema)
        assert contracts.load_schema(name) == schema
        assert schema.get("$id", f"contracts/{p.name}") == f"contracts/{p.name}"
        assert schema["properties"].get("contract", {}).get("const", name) == name, p.name
    with pytest.raises(contracts.ContractError):
        contracts.load_schema("../pyproject")


@pytest.fixture
def stored(kstore, settings):
    """One of every record a run produces, by contract: report, prediction, snapshot, receipt, records, digest."""
    rig = full_run(kstore, settings)
    out = {r.body["contract"]: r.body for r in kstore.reader.chain() if "contract" in r.body}
    out["receipt"] = rig.tools.write_prediction(buy_call()).contract()       # refused: one call a day
    out["records"] = rig.readers.get_prediction(rig.state.prediction_id)["records"]
    out["digest"] = rig.readers.ask("prices", {})["digest"]
    return out


def test_stored_records_validate_and_hash_like_the_reference(stored, reference):
    assert sorted(stored) == ["digest", "prediction", "receipt", "records", "report", "snapshot"]
    for name, doc in stored.items():
        assert contracts.validate(doc) == [], name
        assert contracts.lenient(contracts.load_schema(name)) == reference.lenient(contracts.load_schema(name))
        assert contracts.canonical_bytes(doc) == reference.canonical_bytes(doc)
        assert contracts.content_hash(doc) == reference.content_hash(doc)
        for prev in (None, "sha256:" + "0" * 64):
            assert contracts.chain_hash(prev, doc) == reference.chain_hash(prev, doc)
    p = stored["prediction"]
    assert contracts.chain_hash(p["prev_hash"], p) == p["hash"]


def test_readers_read_any_1_x_and_refuse_a_new_major(stored):
    for name, doc in stored.items():
        strict = Draft7Validator(contracts.load_schema(name))
        reader = Draft7Validator(contracts.lenient(contracts.load_schema(name)))
        newer = copy.deepcopy(doc) | {"schema_version": "1.9", "field_added_in_1_9": {"anything": True}}
        if name == "report":
            newer["status"] = "status_added_in_1_9"
            for f in newer["findings"]:
                f |= {"another_new_field": "x", "type": "type_added_in_1_9", "title": f["title"] + " x" * 400}
        assert not list(reader.iter_errors(newer)), name
        assert list(strict.iter_errors(newer)), name
        assert list(reader.iter_errors(dict(doc, schema_version="2.0"))), name


def test_canonical_bytes_unicode_and_order():
    a = {"b": "Rs 422,136 – ±0.5%", "a": [1, {"z": None, "y": True}]}
    assert contracts.canonical_bytes(a) == '{"a":[1,{"y":true,"z":null}],"b":"Rs 422,136 – ±0.5%"}'.encode()


def test_render_llm_schema_matches_reference_for_every_card(registries, reference):
    ref_reg, tpl = reference.Registries(registries.root), contracts.load_schema("report.llm-output")
    for card in registries.producers["producers"]:
        ours = contracts.render_llm_schema(tpl, registries, card, max_findings=8)
        assert ours == reference.render_llm_schema(tpl, ref_reg, card, max_findings=8), card["name"]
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

def test_registries_are_consistent(registries):
    cats = {c["code"]: c["status"] for c in registries.categories}
    assert all(code.rsplit(".", 1)[0] in cats for code in cats if "." in code), "every category has its parent"
    assert all(cats[k["category"]] == "active" for k in registries.keywords)
    metrics = {m["name"]: m for m in registries.metrics}
    assert all(m["unit"] in registries.vocab["units"] for m in metrics.values())
    for card in registries.producers["producers"]:
        assert set(card["categories"]) <= set(cats) and set(card["metrics"]) <= set(metrics), card["name"]
    series, side, _, rule = registries.reference_series()
    assert side in metrics[series]["sides"] and rule in {r["code"] for r in registries.rules}
    assert all(registries.source(f["source_id"]) for f in registries.feeds)
    st = registries.stamp()
    assert set(st.versions) == set(contracts.REGISTRY_FILES) and st.hash == contracts.content_hash(registries.raw)


def test_phase1_registry_entries(registries):
    for s in ("src_gold_api", "src_fed", "src_brecorder", "src_app", "src_gdelt", "src_pakgold", "src_sarafa_pk"):
        assert registries.source_active(s), s
    assert not registries.source_active("src_ary")
    assert {f["source_id"] for f in registries.active_feeds()} >= {"src_gold_api", "src_fed", "src_brecorder",
                                                                   "src_app", "src_gdelt"}
    assert len(registries.active_feeds("gdelt_doc")) == 6                       # six fixed searches (Q5)
    assert registries.metric("gold.pk.khi.association.tola_24k")["status"] == "active"
    assert registries.reference_series() == ("gold.pk.rwp.tt_bar.tola_24k", "sell", "0.5", "res.view.dir3.v1")


def test_problem_codes(registries, repo_root):
    assert contracts.problem("NOT_AVAILABLE_AT_CUTOFF", "past the gate", reg=registries).level == "error"
    assert contracts.problem("LOCAL_STALE_V3", "x", source="live_gold_rate", reg=registries).level == "warning"
    with pytest.raises(KeyError):
        contracts.problem("MADE_UP", "x", reg=registries)
    raised = {a or b for p in (repo_root / "src" / "goldpaper").rglob("*.py")
              for a, b in PROBLEM_CALL.findall(p.read_text(encoding="utf-8"))}
    assert raised and raised <= {i["code"] for i in registries.problems["items"]}, "every code src raises is registered"
