"""The single writer (PHASE1 flow 3–4, Store, Data checks, Write tools and record chain): checks before every save,
news dedupe, the one record chain, run events, state, alerts, and the Unix-socket server with its per-user roles."""

from __future__ import annotations

import json
import os
import socket
import threading
from dataclasses import replace

import pytest

from goldpaper.contracts import ContractError, chain_hash, content_hash
from goldpaper.data.dedupe import fingerprint
from goldpaper.data.writer import (WRITER_ROLES, WriteRefused, WriterClient, WriterServer, alert_state,
                                   prune_article_texts, stage_article_text)
from goldpaper.ids import new_id
from goldpaper.timeutil import parse_utc
from goldpaper.types import FetchLog, NewsItem, PendingRecord, Receipt, Run, RunEvent, RunRef, to_dict

TT, WORLD, FX = "gold.pk.rwp.tt_bar.tola_24k", "gold.world.spot.usd_oz", "fx.usdpkr.open_market"
RUN = "run_01M5Z80K90E4M2JBPP4EF0ZKYE"
REF = RunRef(run_id=RUN, root_run_id=RUN, mode="live")
T12 = "2026-10-27T12:00:00Z"


def pending(record_type: str, rid: str, body: dict | None = None, **kw) -> PendingRecord:
    return PendingRecord(record_type=record_type, record_id=rid, body=body or {}, run=kw.pop("run", REF),
                         as_of=kw.pop("as_of", None), **kw)


def a_run(**kw) -> Run:
    return Run(**{"run_id": RUN, "root_run_id": RUN, "mode": "live", "kind": "daily", "scheduled_for": T12, **kw})


# ------------------------------------------------------------------ observations: checks before every save

def test_observation_stored_with_status_and_parity(writer, reader, market, make_obs):
    market(T12)
    ack = writer.append_observations([make_obs(TT, "sell", "422156.0000", T12)])[0]
    assert (ack.action, ack.status, ack.stored_at) == ("stored", "unverified", T12)
    row = reader.latest_observation(TT, "sell")
    assert row.stored_at == T12 and row.flags == () and row.extra["checks"]["parity_pkr_per_tola"] == "426421.8000"
    market("2026-10-27T12:15:00Z")
    ack = writer.append_observations([make_obs(TT, "sell", "361930.7270", "2026-10-27T12:15:00Z")])[0]   # per 10 g
    assert ack.action == "stored" and ack.status == "suspect"                 # kept with its reason
    row = reader.latest_observation(TT, "sell")
    assert "wide_bound" in row.flags and "parity" in row.reason


def test_change_mismatch_clears_after_two_readings_30_minutes_apart(writer, reader, market, make_obs):
    market("2026-10-27T11:00:00Z", tt_sell="422156")
    seen = []
    for at in ("2026-10-27T11:30:00Z", "2026-10-27T11:45:00Z", T12, "2026-10-27T12:15:00Z"):
        market(at)                                                  # the world and the dollar did not move
        seen.append(writer.append_observations([make_obs(TT, "sell", "435000", at)])[0].status)
    assert seen == ["suspect", "suspect", "unverified", "unverified"]           # then 435,000 is the usable value
    rows = reader.observations(TT, "sell")
    assert "change_mismatch" in rows[1].flags and rows[3].extra["checks"]["change_cleared_by"] == rows[1].observation_id
    assert [o.value for o in rows].count("435000") == 4                          # every reading is stored


def test_world_spot_verified_by_a_second_source_while_fresh(writer, frozen_clock, make_obs):
    def put(value, at, source, now):
        frozen_clock.set(now)
        return writer.append_observations([make_obs(WORLD, "spot", value, at, source_id=source)])[0].status
    assert put("4062.1000", T12, "src_gold_api", "2026-10-27T12:00:30Z") == "unverified"
    assert put("4061.1600", "2026-10-27T12:00:30Z", "src_livepriceofgold", "2026-10-27T12:00:30Z") == "verified"
    assert put("4061.1600", "2026-10-27T12:10:00Z", "src_livepriceofgold", "2026-10-27T12:10:00Z") == "unverified"
    assert put("4061.16", "2026-10-27T12:00:00Z", "src_gold_api", "2026-10-27T12:10:00Z") == "stale"   # old when stored


def test_market_closed_is_a_flag_and_clock_offset_flags_rows(writer, reader, market, make_obs):
    market("2026-10-27T17:50:27Z", tt_sell="422156")               # 22:50 PKT: the counter is closed
    row = reader.latest_observation(TT, "sell")
    assert row.status == "unverified" and "market_closed" in row.flags
    writer.append_state("clock", "offset", {"offset_seconds": 3.0, "measured_at": "2026-10-27T17:55:00Z"})
    market("2026-10-27T18:00:00Z", tt_sell="422156")
    assert "clock_suspect" in reader.latest_observation(TT, "sell").flags


def test_batch_acks_keep_the_callers_order(writer, frozen_clock, make_obs):
    frozen_clock.set(T12)
    rows = [make_obs(TT, "sell", "422156", T12), make_obs(FX, "sell", "280", T12),
            make_obs(WORLD, "spot", "4061.16", T12, source_id="src_livepriceofgold")]
    acks = writer.append_observations(rows)
    assert [a.record_id for a in acks] == [r.observation_id for r in rows] and {a.action for a in acks} == {"stored"}
    assert writer.append_observations(rows[:1])[0].action == "rejected"        # the same id twice


@pytest.mark.parametrize("change,code", [
    (dict(name="gold.made.up"), "UNKNOWN_VALUE"), (dict(side="mid"), "UNKNOWN_VALUE"),
    (dict(unit="PKR/10g"), "UNIT_SUSPECT"), (dict(source_id="src_ary"), "UNKNOWN_VALUE"),    # a retired source
    (dict(value=422156.0), "UNKNOWN_VALUE"), (dict(value="4,22,156"), "UNKNOWN_VALUE"),      # money is never a float
    (dict(observed_at="2026-10-27 12:00:00"), "UNKNOWN_VALUE"), (dict(source_ts="2026-10-27T17:00:00+05:00"),
                                                                 "NO_TIMEZONE"),
    (dict(flags=("looks_odd",)), "UNKNOWN_VALUE"), (dict(observation_id="obs-1"), "UNKNOWN_VALUE"),
])
def test_malformed_rows_are_rejected(writer, reader, make_obs, change, code):
    ack = writer.append_observations([replace(make_obs(TT, "sell", "422156", T12), **change)])[0]
    assert ack.action == "rejected" and ack.problem.code == code
    assert reader.conn.execute("SELECT COUNT(*) FROM observation").fetchone()[0] == 0


def test_live_store_refuses_other_modes(live_writer, make_obs):
    ack = live_writer.append_observations([make_obs(TT, "sell", "422156", T12, mode="test")])[0]
    assert ack.action == "rejected" and "never goes to the live store" in ack.problem.message
    with pytest.raises(WriteRefused, match="never goes to the live store"):
        live_writer.append_records([pending("note", "rpt_01M5Z80K90E4M2JBPP4EF0ZKYE",
                                            run=RunRef(run_id=RUN, root_run_id=RUN, mode="test"))])
    with pytest.raises(WriteRefused):
        live_writer.append_run(a_run(mode="replay", kind="replay"))


# ------------------------------------------------------------------ news: dedupe and versions

def news(settings, *, fixed="40446128", title="Gold price per tola falls Rs1,300 in Pakistan", text="The price fell.",
         at="2026-10-27T13:00:00Z", source="src_brecorder", feed="feed_brecorder_latest", published=None,
         **kw) -> NewsItem:
    ref, sha = stage_article_text(settings.articles_dir, text)
    return NewsItem(item_id=new_id("nws", parse_utc(at)), source_id=source, feed_id=feed, fixed_id=fixed, version=1,
                    fingerprint=fingerprint(title, text), title=title, url=None, published_at=published,
                    modified_at=at, fetched_at=at, available_at=at, text_ref=ref, text_sha256=sha, **kw)


def test_news_new_skipped_updated(writer, reader, frozen_clock, settings):
    first = news(settings)
    assert writer.append_news([first])[0].status == "new"
    frozen_clock.advance(minutes=15)
    again = writer.append_news([news(settings, at="2026-10-27T13:15:00Z")])[0]
    assert again.action == "skipped" and again.status == first.item_id           # known id and fingerprint
    frozen_clock.advance(minutes=15)
    assert writer.append_news([news(settings, text="Fell by Rs1,300.", at="2026-10-27T13:30:00Z")])[0].status == \
        "updated"
    v1, v2 = reader.news_versions("src_brecorder", "40446128")
    assert (v1.version, v2.version, v2.stored_at) == (1, 2, "2026-10-27T13:30:00Z")
    assert v2.first_stored_at == v1.first_stored_at == "2026-10-27T13:00:00Z"
    assert writer.append_news([news(settings, source="src_app", feed="feed_app_business")])[0].status == "new"


def test_news_first_stored_between_uses_the_first_version(writer, reader, frozen_clock, settings):
    writer.append_news([news(settings)])
    frozen_clock.set("2026-10-27T14:00:00Z")
    writer.append_news([news(settings, text="Updated.", at="2026-10-27T14:00:00Z"),
                        news(settings, fixed="40446001", title="Rupee steady", text="FX.", at="2026-10-27T14:00:00Z")])
    got = reader.news_first_stored_between
    assert [i.fixed_id for i in got("2026-10-27T13:30:00Z", "2026-10-27T14:00:00Z")] == ["40446001"]   # not the update
    assert [(i.fixed_id, i.version) for i in got(None, "2026-10-27T13:59:59Z")] == [("40446128", 1)]
    assert [(i.fixed_id, i.version) for i in got(None, "2026-10-27T14:00:00Z")] == [("40446001", 1), ("40446128", 2)]
    assert [i.fixed_id for i in reader.news_search("rupee", stored_by="2026-10-27T14:00:00Z")] == ["40446001"]
    assert [i.fixed_id for i in reader.news_search("updated", stored_by="2026-10-27T14:00:00Z")] == ["40446128"]
    assert reader.news_search(None, stored_by="2026-10-27T12:59:59Z") == []
    assert len(reader.news_search(None, stored_by="2026-10-27T14:00:00Z", limit=1)) == 1


def test_article_text_is_a_verified_file_and_old_items_are_labelled(writer, reader, settings, conn):
    item = news(settings, published="2026-10-24T08:00:00Z")
    writer.append_news([item])
    stored = reader.news_item(item.item_id)
    assert stored.text_ref == item.text_ref and stored.is_old
    assert "text" not in [r[1] for r in conn.execute("PRAGMA table_info(news_item)")]
    bad = replace(news(settings, fixed="40446002", text="x"), text_sha256="sha256:" + "0" * 64)
    missing = replace(news(settings, fixed="40446003", text="y"), text_ref="ab/" + "a" * 64 + ".txt")
    writer.append_news([bad, missing])                              # kept, without a text it can't vouch for
    assert reader.news_item(bad.item_id).text_ref is None and reader.news_item(missing.item_id).text_ref is None


@pytest.mark.parametrize("change", [dict(source_id="src_ary"), dict(feed_id="feed_fed_monetary"), dict(fixed_id=""),
                                    dict(published_at="2026-10-27T18:00:00"), dict(mode="test")])
def test_malformed_news_rejected(live_writer, settings, change):
    assert live_writer.append_news([replace(news(settings), **change)])[0].action == "rejected"


def test_fetch_logs_are_checked(writer):
    log = FetchLog(fetch_id="fch_01M5Z80K90E4M2JBPP4EF0ZKYF", feed_id="f", source_id="s", collector="c", url=None,
                   started_at=T12, finished_at=T12, outcome="ok")
    assert writer.append_fetch_logs([log])[0].action == "stored"
    assert writer.append_fetch_logs([replace(log, fetch_id="fch_01M5Z80K90E4M2JBPP4EF0ZKYG", outcome="fine")])[0] \
        .action == "rejected"


# ------------------------------------------------------------------ the record chain

def test_records_chain_and_fill_their_fields(writer, reader):
    s1, s2 = writer.append_records([
        pending("outcome", "out_01M5Z80K90E4M2JBPP4EF0ZKYE", {"x": 1, "stored_at": None, "prev_hash": None,
                                                              "hash": None}),
        pending("note", "rpt_01M5Z80K90E4M2JBPP4EF0ZKYE", {"y": 2}, run=None)])
    assert (s1.seq, s1.prev_hash, s1.body["prev_hash"], s1.body["stored_at"]) == (1, None, None, "2026-10-27T13:00:00Z")
    assert s1.body["hash"] == s1.hash == chain_hash(None, s1.body)
    assert s1.content_hash == content_hash({k: v for k, v in s1.body.items() if k != "hash"})
    assert s2.prev_hash == s1.hash and s2.hash == chain_hash(s1.hash, {"y": 2}) and reader.chain_head() == s2


def test_links_pin_a_snapshot_to_its_prediction(writer):
    p, s, n = writer.append_records([
        pending("prediction", "prd_01M5Z80K90E4M2JBPP4EF0ZKYE", {"call": "BUY", "stored_at": None, "hash": None}),
        pending("snapshot", "snp_01M5Z80K90E4M2JBPP4EF0ZKYE", {"decision_hash": None},
                links={"decision_hash": (0, "hash")}),
        pending("note", "rpt_01M5Z80K90E4M2JBPP4EF0ZKYE", {"hash": None}, links={"hash": (0, "hash")})])
    assert s.body["decision_hash"] == p.hash == p.body["hash"] and s.hash == chain_hash(p.hash, s.body)
    assert n.body["hash"] == p.hash != n.hash                                # a linked field is never overwritten


def test_record_contract_validated_all_or_nothing(writer, reader):
    receipt = Receipt(receipt_id="rcp_01M5Z80K90E4M2JBPP4EF0ZKYE", action="write_prediction", record_type="prediction",
                      record_id="prd_01M5Z80K90E4M2JBPP4EF0ZKYE", status="accepted", hash="sha256:" + "1" * 64,
                      prev_hash=None, created_at="2026-10-27T13:05:00Z",
                      run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYE").contract()
    ok = pending("note", "rpt_01M5Z80K90E4M2JBPP4EF0ZKYE", {"a": 1})
    bad = pending("receipt", receipt["receipt_id"], {k: v for k, v in receipt.items() if k != "action"})
    with pytest.raises(ContractError):
        writer.append_records([ok, bad])
    assert reader.chain_head() is None                                       # nothing stored
    assert writer.append_records([ok, pending("receipt", receipt["receipt_id"], {"receipt": receipt})])[1].seq == 2


@pytest.mark.parametrize("rec,match", [
    (pending("note", "rpt_01M5Z80K90E4M2JBPP4EF0ZKYE"), "not stored"),                  # the same id twice
    (pending("note", "rpt_01M5Z80K90E4M2JBPP4EF0ZKYF", {"h": None}, links={"h": (0, "hash")}), "earlier record"),
    (pending("note", "rpt_01M5Z80K90E4M2JBPP4EF0ZKYG", as_of="yesterday"), "as_of"),
    (pending("prediction", "prd_01M5Z80K90E4M2JBPP4EF0ZKYH", {"prediction_id": "prd_other"}), "record id"),
])
def test_record_refusals(writer, reader, rec, match):
    writer.append_records([pending("note", "rpt_01M5Z80K90E4M2JBPP4EF0ZKYE")])
    with pytest.raises(ContractError, match=match):
        writer.append_records([rec])
    assert reader.chain_head().seq == 1


# ------------------------------------------------------------------ runs, run events, state, alerts, article texts

def test_runs_events_and_state(writer, reader):
    e1 = writer.append_run_event(RunEvent(run_id=RUN, seq=1, ts=T12, actor="runner", type="trigger"))
    e2 = writer.append_run_event(RunEvent(run_id=RUN, seq=2, ts=T12, actor="runner", type="context", refs=("a",)))
    assert e1.prev_hash is None and e2.prev_hash == e1.hash == reader.run_events(RUN)[0].hash
    assert e2.hash == chain_hash(e1.hash, to_dict(replace(e2, hash=None))) and reader.run_events(RUN) == [e1, e2]
    with pytest.raises(WriteRefused, match="seq 4 must be 3"):
        writer.append_run_event(RunEvent(run_id=RUN, seq=4, ts=T12, actor="x", type="error"))
    with pytest.raises(WriteRefused):
        writer.append_run(a_run(run_id="r1", root_run_id="r1"))
    assert writer.append_state("budget", "usage", {"pct": 12}) == "2026-10-27T13:00:00Z"
    for kind, key, data in (("Bad Kind", "k", {}), ("alert", "", {}), ("alert", "k", ["not", "an", "object"])):
        with pytest.raises(WriteRefused):
            writer.append_state(kind, key, data)  # type: ignore[arg-type]


def test_alert_state_opens_and_clears_once(writer, reader):
    row = alert_state(reader, "k", "broken", is_open=True, at=T12)
    assert row == ("alert", "k", {"open": True, "text": "broken", "opened_at": T12, "cleared_at": None})
    writer.append_state(*row)
    assert alert_state(reader, "k", "broken", is_open=True, at=T12) is None
    assert alert_state(reader, "k", "fixed", is_open=False, at="2026-10-27T13:00:00Z")[2] == {
        "open": False, "text": "fixed", "opened_at": T12, "cleared_at": "2026-10-27T13:00:00Z"}


def test_prune_article_texts(settings, frozen_clock):
    old_ref, _ = stage_article_text(settings.articles_dir, "old article")
    new_ref, _ = stage_article_text(settings.articles_dir, "new article")
    os.utime(settings.articles_dir / old_ref, (frozen_clock.now().timestamp() - 91 * 86400,) * 2)
    assert prune_article_texts(settings.articles_dir, clock=frozen_clock, days=90) == 1
    assert not (settings.articles_dir / old_ref).exists() and (settings.articles_dir / new_ref).exists()
    assert stage_article_text(settings.articles_dir, "new article")[0] == new_ref       # write-once, same name


# ------------------------------------------------------------------ the writer service on its Unix socket

@pytest.fixture
def serve(writer, tmp_path):
    """serve(role or None) → a client of a running server; None: this uid has no role."""
    started = []

    def start(role: str | None) -> WriterClient:
        uid = os.getuid() if role else os.getuid() + 12345
        srv = WriterServer(tmp_path / "run" / f"w{len(started)}.sock", writer,
                           roles={uid: WRITER_ROLES[role or "admin"]})
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        started.append((srv, t))
        return WriterClient(srv.socket_path, timeout_seconds=5)
    yield start
    for srv, t in started:
        srv.shutdown()
        t.join(5)


def test_socket_round_trip(serve, reader, make_obs, settings, frozen_clock):
    client = serve("admin")
    assert oct(client.socket_path.stat().st_mode & 0o777) == "0o660"
    frozen_clock.set(T12)
    assert client.append_observations([make_obs(WORLD, "spot", "4061.16", T12, source_id="src_gold_api")])[0].status \
        == "unverified" and reader.latest_observation(WORLD, "spot").value == "4061.16"
    assert client.append_news([news(settings, at=T12)])[0].status == "new"
    assert client.append_fetch_logs([FetchLog(fetch_id="fch_01M5Z80K90E4M2JBPP4EF0ZKYE", feed_id="f", source_id="s",
                                              collector="c", url=None, started_at=T12, finished_at=T12,
                                              outcome="ok")])[0].action == "stored"
    p, s = client.append_records([pending("prediction", "prd_01M5Z80K90E4M2JBPP4EF0ZKYE", {"hash": None}),
                                  pending("snapshot", "snp_01M5Z80K90E4M2JBPP4EF0ZKYE", {"decision_hash": None},
                                          links={"decision_hash": (0, "hash")})])
    assert s.body["decision_hash"] == p.hash and s.run == REF and reader.record(s.record_id) == s
    assert client.append_run(a_run()) == a_run()
    assert client.append_run_event(RunEvent(run_id=RUN, seq=1, ts=T12, actor="r", type="trigger", refs=("a",))).refs \
        == ("a",)
    assert client.append_state("source", "src_app", {"paused": False}) == T12
    with pytest.raises(WriteRefused):
        client.append_run_event(RunEvent(run_id=RUN, seq=9, ts=T12, actor="r", type="error"))
    with pytest.raises(ContractError):
        client.append_records([pending("note", "prd_01M5Z80K90E4M2JBPP4EF0ZKYE")])
    with pytest.raises(PermissionError):
        serve(None).append_state("source", "x", {})                          # a user with no role


def test_server_answers_bad_requests_and_replaces_only_a_stale_socket(writer, tmp_path):
    path = tmp_path / "w.sock"
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(str(path))                                               # a stale socket left by a crash
    s.close()
    srv = WriterServer(path, writer, roles={os.getuid(): WRITER_ROLES["admin"]})
    assert json.loads(srv.handle_line(b"not json"))["ok"] is False
    assert json.loads(srv.handle_line(b'{"op": "drop_table"}'))["error"]["message"].startswith("unknown op")
    assert json.loads(srv.handle_line(b'{"op": "append_state", "kind": "source", "key": "k", "data": {}}')) == \
        {"ok": True, "result": "2026-10-27T13:00:00Z"}
    srv.close()
    (tmp_path / "file").write_text("data")
    with pytest.raises(RuntimeError, match="not a socket"):
        WriterServer(tmp_path / "file", writer, roles={})


@pytest.mark.parametrize("role,allowed,refused", [
    ("agent", [("budget", "stop_all", {"active": True}), ("budget", "usage", {})],
     [("chain", "verify", {"ok": True}), ("source", "src_app", {"paused": False}), ("budget", "stop_all", {}),
      ("clock", "offset", {}), ("alert", "x", {"open": False})]),
    ("sender", [("alert", "health:disk_free", {"open": True})], [(k, "k", {"paused": True, "active": True})
                                                                   for k in ("source", "budget", "chain", "token")]),
    ("collector", [("source", "src_app", {"paused": True})],
     [("source", "src_app", {"paused": False})] + [(k, "k", {"ok": True}) for k in ("chain", "budget", "token")]),
])
def test_each_service_user_writes_only_what_it_needs(serve, make_obs, settings, role, allowed, refused):
    client = serve(role)
    for row in allowed:
        assert client.append_state(*row)
    for row in refused:
        with pytest.raises(PermissionError):
            client.append_state(*row)
    may_write = {"agent": {"report", "prediction", "snapshot", "receipt"}, "collector": {"outcome"}, "sender": set()}
    for rt in ("prediction", "report", "snapshot", "receipt", "outcome"):
        if rt not in may_write[role]:
            with pytest.raises(PermissionError):
                client.append_records([pending(rt, "prd_01M5Z80K90E4M2JBPP4EF0ZKYE")])
    if role != "collector":                                         # nobody else types in prices or news
        for call in (lambda: client.append_observations([make_obs(TT, "sell", "400000", T12)]),
                     lambda: client.append_news([news(settings, at=T12)])):
            with pytest.raises(PermissionError):
                call()
    if role != "agent":
        with pytest.raises(PermissionError):
            client.append_run_event(RunEvent(run_id=RUN, seq=1, ts=T12, actor="r", type="error"))


def test_cli_maps_each_service_user_to_its_role():
    from goldpaper import cli
    assert set(cli.WRITER_USER_ROLES.values()) <= set(WRITER_ROLES)
    assert cli.WRITER_USER_ROLES["goldpaper-agent"] == "agent" and cli.WRITER_USER_ROLES["goldpaper-sender"] == "sender"
    assert cli._writer_roles()[os.getuid()].name == "admin"
