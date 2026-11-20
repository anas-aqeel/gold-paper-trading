from __future__ import annotations

import copy
import itertools
import json
import random
import re
from decimal import Decimal

import pytest
from jsonschema import Draft7Validator

from goldpaper import contracts
from goldpaper.config import REPO_ROOT
from goldpaper.data.collectors import macro
from goldpaper.knowledge import reports as rp
from goldpaper.records import write_tools as wt

from kfixtures import decide, full_run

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
    """One of every record a run produces, by contract (Reports by producer and stage): the prices Report, the draft
    and final views, the critique, reasoning, decision, snapshot, receipt, digest."""
    rig = full_run(kstore, settings)
    out = {"/".join(x for x in (r.body["contract"], r.body.get("producer", {}).get("name"), r.body.get("opinion_stage"))
                    if x): r.body for r in kstore.reader.chain() if "contract" in r.body}
    out["receipt"] = rig.tools.write_decision(decide()).contract()       # refused: one decision a run
    out["digest"] = rig.readers.ask("prices", {})["digest"]
    return out


def test_stored_records_validate_and_hash_like_the_reference(stored, reference):
    assert sorted(stored) == ["decision", "digest", "reasoning", "receipt", "report/critic", "report/predictor/draft",
                              "report/predictor/final", "report/prices", "snapshot"]
    for key, doc in stored.items():
        name = doc["contract"]
        assert contracts.validate(doc) == [], key
        assert contracts.lenient(contracts.load_schema(name)) == reference.lenient(contracts.load_schema(name))
        assert contracts.canonical_bytes(doc) == reference.canonical_bytes(doc)
        assert contracts.content_hash(doc) == reference.content_hash(doc)
        for prev in (None, "sha256:" + "0" * 64):
            assert contracts.chain_hash(prev, doc) == reference.chain_hash(prev, doc)
    d = stored["decision"]
    assert contracts.chain_hash(d["prev_hash"], d) == d["hash"]


def test_readers_read_any_1_x_and_refuse_a_new_major(stored):
    for key, doc in stored.items():
        name = doc["contract"]
        strict = Draft7Validator(contracts.load_schema(name))
        reader = Draft7Validator(contracts.lenient(contracts.load_schema(name)))
        newer = copy.deepcopy(doc) | {"schema_version": "1.9", "field_added_in_1_9": {"anything": True}}
        if name == "report":
            newer["status"] = "status_added_in_1_9"
            for f in newer["findings"]:
                f |= {"another_new_field": "x", "type": "type_added_in_1_9", "title": f["title"] + " x" * 400}
        assert not list(reader.iter_errors(newer)), key
        assert list(strict.iter_errors(newer)), key
        assert list(reader.iter_errors(dict(doc, schema_version="2.0"))), key


def test_the_order_of_a_runs_writes_is_the_reference_twin(reference):
    """Every sequence of up to 8 writes, at either critique cap: production and the reference allow the same next
    write."""
    kinds = [{"tool": "write_reasoning"}, {"tool": "write_view", "stage": "draft"}, {"tool": "write_critique"},
             {"tool": "write_view", "stage": "final", "round2": False}, {"tool": "write_view", "stage": "final",
                                                                          "round2": True}, {"tool": "write_decision"}]
    for n in range(9):
        for done in itertools.product(kinds, repeat=n) if n < 6 else (random.Random(n).choices(kinds, k=n)
                                                                    for _ in range(2000)):
            assert all(wt.next_stage(done, cap) == reference.next_stage(done, cap) for cap in (1, 2)), done
            assert all(wt.write_stage(w) == reference.write_stage(w) for w in done)
    r2 = kinds[4]
    for done, want in [((), "reasoning"), (kinds[:1], "draft"), (kinds[:2], "critique"), (kinds[:3], "final"),
                       (kinds[:4], "decision"), (kinds[:3] + [r2], "critique"),
                       (kinds[:3] + [r2, kinds[2], r2], "final"), (kinds[:4] + [kinds[5]], None)]:
        assert wt.next_stage(done) == reference.next_stage(done) == want, (done, want)
    assert wt.next_stage(kinds[:3] + [r2], 1) == reference.next_stage(kinds[:3] + [r2], 1) == "final", "round 2 cut"
    assert reference.stage_problems([{"seq": 1, "type": "decision", "write": kinds[5]}], {}) == [
        "seq 1: decision before the reasoning"]
    assert reference.stage_problems([{"seq": n, "type": "x", "write": w} for n, w in
                                     enumerate(kinds[:4] + [kinds[5], kinds[2]], 1)], {}) == [
        "seq 6: critique after the decision"]


def test_the_scoring_rules_are_the_reference_twins(reference):
    from goldpaper.decision import scoreboard as sb
    for start, end, band in itertools.product((Decimal("420000"),), (Decimal(x) for x in ("416800", "416799",
                                                                                          "423200", "423201")),
                                              (Decimal("3200"), Decimal("0"))):
        assert sb.dir3(start, end, band) == reference.dir3(start, end, band), (end, band)
    assert [sb.dir3(Decimal(420000), Decimal(e), Decimal(3200)) for e in ("423201", "423200", "416799")] == [
        "up", "flat", "down"]
    for chances in ({"up": "0.5", "flat": "0.3", "down": "0.2"}, {"up": "1", "flat": "0", "down": "0"}):
        for outcome in ("up", "flat", "down"):
            assert sb.brier(chances, outcome) == reference.brier(chances, outcome)
            assert sb.log_score(chances, outcome, Decimal("0.01")) == reference.log_score(chances, outcome, "0.01")
    # 0.5² + 0.7² + 0.2² = 0.78 when it ended flat; ln 0.3; a chance of 0 scores as ln 0.01
    assert sb.brier({"up": "0.5", "flat": "0.3", "down": "0.2"}, "flat") == Decimal("0.78")
    assert str(sb.log_score({"up": "1", "flat": "0", "down": "0"}, "down", Decimal("0.01")))[:7] == "-4.6051"


def test_the_level_call_voice_call_and_trimmed_mean_rules_are_the_reference_twins(reference):
    from goldpaper.decision import scoreboard as sb
    from goldpaper.knowledge import reports as rp
    d = Decimal
    for closes, sup, res in itertools.product(([d(421000), d(431000)], [d(415000), d(432000)], [d(420000)], []),
                                              (d(415000), None), (d(431000), None)):
        assert sb.level_outcome(closes, sup, res) == reference.level_outcome(closes, sup, res), (closes, sup, res)
    assert sb.level_outcome([d(425000), d(415000), d(431000)], d(415000), d(431000)) == "down", "the first reached"
    calls = [(d(4000), d(4100), [d(4050), d(4120)], d(4100), "up"), (d(4000), d(4030), [d(4030)], d(4100), "up"),
             (d(4000), d(3900), [d(3950)], d(3950), "down"), (d(4000), d(4010), [], None, "flat")]
    for c in calls:
        assert sb.score_call(*c, d(1)) == reference.score_call(*c, d(1)), c
    # within the 1% dead band ($40 of $4,000) a move of $30 is flat: the up call is wrong; $4,100 never reached
    assert sb.score_call(*calls[1], d(1)) == {"right": False, "target_reached": False,
                                              "level_error_pct": d(70) / d(4100) * 100}
    views = [{"up": u, "flat": "0.2", "down": str(d("0.8") - d(u))} for u in ("0.6", "0.1", "0.5", "0.3")]
    for n in range(5):
        assert rp.trimmed_mean(views[:n]) == reference.trimmed_mean(views[:n]), n
    # news, voices, macro, local: each chance's highest and lowest dropped from three views on, scaled to sum to 1
    four = [dict(zip(("up", "flat", "down"), c)) for c in (("0.6", "0.2", "0.2"), ("0.1", "0.2", "0.7"),
                                                           ("0.5", "0.3", "0.2"), ("0.4", "0.4", "0.2"))]
    assert [rp.trimmed_mean(four[:n]) for n in (0, 1, 3, 4)] == [
        None, {"up": "0.6000", "flat": "0.2000", "down": "0.2000"},
        {"up": "0.5556", "flat": "0.2222", "down": "0.2222"}, {"up": "0.5000", "flat": "0.2778", "down": "0.2222"}]


def test_canonical_bytes_unicode_and_order():
    a = {"b": "Rs 422,136 – ±0.5%", "a": [1, {"z": None, "y": True}]}
    assert contracts.canonical_bytes(a) == '{"a":[1,{"y":true,"z":null}],"b":"Rs 422,136 – ±0.5%"}'.encode()


def test_decimals_never_floats():
    assert contracts.dec_str("422136") == "422136.0000" and contracts.dec_str("2.5", 0) == "2"
    assert contracts.dec_str(Decimal("0.52109"), 2) == "0.52"
    assert contracts.dec_str("2.00005", 4) == "2.0000"          # half-even
    with pytest.raises(TypeError):
        contracts.dec(4061.16)
    with pytest.raises(ValueError):
        contracts.dec("4,061.16")


def test_registries_are_consistent(registries):
    cats = {c["code"]: c["status"] for c in registries.categories}
    assert all(code.rsplit(".", 1)[0] in cats for code in cats if "." in code), "every category has its parent"
    assert all(cats[k["category"]] == "active" for k in registries.keywords)
    metrics = {m["name"]: m for m in registries.metrics}
    assert all(m["unit"] in registries.vocab["units"] for m in metrics.values())
    for card in registries.producers["producers"]:
        assert set(card["categories"]) <= set(cats) and set(card["metrics"]) <= set(metrics), card["name"]
    assert all(registries.source(f["source_id"]) for f in registries.feeds)
    st = registries.stamp()
    assert set(st.versions) == set(contracts.REGISTRY_FILES) and st.hash == contracts.content_hash(registries.raw)


def test_stage2_registry_entries(registries):
    cats = {c["code"] for c in registries.categories}
    series = {m["name"]: m["category"] for m in registries.metrics if "category" in m}
    assert set(series) == {*registries.card("macro")["metrics"], *registries.card("voices")["metrics"]}
    assert set(series.values()) <= cats
    assert set(rp.EVENT_CATEGORY.values()) <= cats
    events = {(e["kind"], e["at"][:10]): e["at"] for e in rp.calendar_events(registries)}
    assert {k for k, _ in events} <= set(rp.EVENT_CATEGORY)
    assert events["us_cpi", "2026-12-10"] == "2026-12-10T13:30:00Z"      # 18:30 PKT in winter...
    assert events["us_cpi", "2027-04-13"] == "2027-04-13T12:30:00Z"      # ...17:30 PKT in summer
    assert events["fomc", "2026-12-09"] == "2026-12-09T19:00:00Z"        # midnight PKT
    assert {f["feed_id"] for f in registries.active_feeds() if f["kind"] in macro.KINDS} == {
        "feed_app_interbank", "feed_treasury_nominal", "feed_treasury_real", "feed_ecb_rates", "feed_cftc_gold"}


def test_phase1_registry_entries(registries):
    for s in ("src_gold_api", "src_fed", "src_brecorder", "src_app", "src_gdelt", "src_pakgold", "src_sarafa_pk"):
        assert registries.source_active(s), s
    assert not registries.source_active("src_ary")
    assert {f["source_id"] for f in registries.active_feeds()} >= {"src_gold_api", "src_fed", "src_brecorder",
                                                                   "src_app", "src_gdelt"}
    assert len(registries.active_feeds("gdelt_doc")) == 1                       # one fixed search (Q5)
    assert registries.metric("gold.pk.khi.association.tola_24k") is None          # the sarafa.pk card only (Q3)


def test_problem_codes(registries):
    assert contracts.problem("NOT_AVAILABLE_AT_CUTOFF", "past the gate", reg=registries).level == "error"
    assert contracts.problem("LOCAL_STALE_V3", "x", source="live_gold_rate", reg=registries).level == "warning"
    with pytest.raises(KeyError):
        contracts.problem("MADE_UP", "x", reg=registries)
    raised = {a or b for p in (REPO_ROOT / "src" / "goldpaper").rglob("*.py")
              for a, b in PROBLEM_CALL.findall(p.read_text(encoding="utf-8"))}
    assert raised and raised <= {i["code"] for i in registries.problems["items"]}, "every code src raises is registered"


def test_open_case_rules_are_the_reference_twins(reference):
    """Rule 10: the deadline (holidays skipped, never moved), the expected move, the from-today conversion, the fold
    (opens, updates, resolved, the deadline) and the scores."""
    from goldpaper.knowledge import cases
    from goldpaper.timeutil import MarketCalendar
    for as_of, n, hol in (("2026-10-29T17:20:00Z", 12, ["2026-11-09"]), ("2026-10-31T20:30:00Z", 1, []),
                          ("2026-11-07T06:00:00Z", 2, ["2026-11-09"]), ("2027-02-13T05:30:00Z", 10, [])):
        assert cases.deadline(as_of, n, MarketCalendar(hol)) == reference.case_deadline(as_of, n, hol)
    # 12 run days after Thu 29 Oct, Sundays and the 9 Nov holiday skipped; Sat 31 Oct 20:30Z is Sunday in Karachi
    assert cases.deadline("2026-10-29T17:20:00Z", 12, MarketCalendar(["2026-11-09"])) == "2026-11-13T18:59:59Z"
    assert cases.deadline("2026-10-31T20:30:00Z", 1, MarketCalendar()) == "2026-11-02T18:59:59Z"
    geo = [{"label": "a", "probability": "0.2", "move_low_pct": "4", "move_high_pct": "7"},
           {"label": "b", "probability": "0.6", "move_low_pct": "1.5", "move_high_pct": "3.5"},
           {"label": "c", "probability": "0.2", "move_low_pct": "-1.5", "move_high_pct": "0.5"}]
    assert cases.expected(geo) == reference.expected_move(geo) == "2.5000"
    local = Decimal(431250) / Decimal(422690) * 100 - 100
    today = [{"label": "a", "probability": "1", "move_low_pct": "0.5", "move_high_pct": "1.0"}]
    assert cases.to_open(today, local) == reference.to_open_terms(today, local)
    assert [(s["move_low_pct"], s["move_high_pct"]) for s in cases.to_open(today, local)] == [("2.5353", "3.0454")]
    opened = {"case_id": "cas_A", "label": "GEO-1", "status": "escalating", "scenarios": geo, "note": None,
              "expected_move_pct": "2.5000", "deadline_at": "2026-11-13T18:59:59Z"}

    def upd(case_id, status, sc=None):
        return {"case_id": case_id, "label": "GEO-1", "status": status, "note": None, "reweight": None,
                "scenarios_from_today": None, "scenarios": sc, "expected_move_pct": sc and cases.expected(sc),
                "local_pct": None}

    def body(rid, as_of, opens=(), updates=()):
        return {"report_id": rid, "as_of": as_of, "extensions": {cases.CASES: {"opens": list(opens),
                                                                              "updates": list(updates)}}}
    reports = [("news", body("rpt_1", "2026-10-29T17:20:00Z", [opened])),
               ("news", body("rpt_2", "2026-11-02T07:00:00Z", updates=[upd("cas_A", "fading", geo[1:])])),
               ("news", body("rpt_3", "2026-11-03T07:00:00Z", updates=[upd("cas_B", "resolved")]))]
    for as_of in ("2026-11-02T08:00:00Z", "2026-11-13T18:59:59Z"):
        mine, ref = cases.folded(reports, as_of)["cas_A"], reference.fold_cases(reports, as_of)["cas_A"]
        assert {k: mine[k] for k in ref} == ref
    assert cases.folded(reports, "2026-11-13T18:59:58Z")["cas_A"]["open"], "open to its last second"
    closed = cases.folded(reports + [("news", body("rpt_4", "2026-11-04T07:00:00Z", updates=[
        upd("cas_A", "resolved")])), ("news", body("rpt_5", "2026-11-05T07:00:00Z", updates=[
            upd("cas_A", "developing", geo)]))], "2026-11-06T00:00:00Z")["cas_A"]
    assert (closed["open"], closed["status"], closed["expected_move_pct"]) == (False, "resolved", "1.4000"), \
        "resolved closes it: nothing after counts"
    rows = [("news", Decimal("-2.1"), Decimal("-0.9")), ("news", Decimal("1.0"), Decimal("0.5")),
            ("macro", Decimal("0"), Decimal("0.4"))]
    assert cases.tally(rows) == reference.case_scores(rows)
    assert cases.tally(rows)["news"] == (2, Decimal("-0.35"), 1 - Decimal("1.7") / Decimal("3.1"))
    reg, defs = contracts.Registries(), contracts.load_schema("report")["definitions"]
    assert reg.vocab["case_status"] == defs["case_update"]["properties"]["status"]["enum"]
    prefixes = {x["category"] for x in reg.vocab["case_prefixes"]}
    assert {c.split(".")[0] for n in cases.OWNERS for c in reg.card(n, "agent")["categories"]} - prefixes == {
        "other"}, "every owned category but other has a label prefix"
