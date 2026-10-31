"""The single writer (PHASE1 flow steps 3–4, Store, Data checks, Write tools and record chain): checks before every
save, news dedupe, the one record chain, run events, state, and the Unix-socket server and client."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import replace

import pytest

from goldpaper.contracts import ContractError, chain_hash, content_hash
from goldpaper.data.dedupe import fingerprint
from goldpaper.data.writer import (WriteRefused, WriterClient, WriterServer, prune_article_texts, stage_article_text)
from goldpaper.types import FetchLog, NewsItem, PendingRecord, Run, RunEvent, RunRef, to_dict

TT, WORLD, FX = "gold.pk.rwp.tt_bar.tola_24k", "gold.world.spot.usd_oz", "fx.usdpkr.open_market"
RUN = "run_01M5Z80K90E4M2JBPP4EF0ZKYE"
REF = RunRef(run_id=RUN, root_run_id=RUN, mode="live")


# ------------------------------------------------------------------ observations: checks before every save

def test_observation_stored_with_status_and_stored_at(writer, reader, market, make_obs):
    market("2026-10-27T12:00:00Z")
    acks = writer.append_observations([make_obs(TT, "sell", "422156.0000", "2026-10-27T12:00:00Z")])
    assert acks[0].action == "stored" and acks[0].status == "unverified" and acks[0].stored_at == "2026-10-27T12:00:00Z"
    row = reader.latest_observation(TT, "sell")
    assert row.stored_at == "2026-10-27T12:00:00Z" and row.status == "unverified" and row.flags == ()
    assert row.extra["checks"]["parity_pkr_per_tola"] == "426421.8000"


def test_per_10g_price_read_as_tola_is_kept_as_suspect(writer, reader, market, make_obs):
    market("2026-10-27T12:00:00Z")
    ack = writer.append_observations([make_obs(TT, "sell", "361930.7270", "2026-10-27T12:00:00Z")])[0]
    assert ack.action == "stored" and ack.status == "suspect"           # failing rows are kept with the reason
    row = reader.latest_observation(TT, "sell")
    assert "wide_bound" in row.flags and "parity" in row.reason


def test_change_mismatch_clears_after_two_readings_30_minutes_apart(writer, reader, market, make_obs):
    market("2026-10-27T11:00:00Z", tt_sell="422156")
    seen = []
    for at in ("2026-10-27T11:30:00Z", "2026-10-27T11:45:00Z", "2026-10-27T12:00:00Z"):
        market(at)                                                      # the world and the dollar did not move
        seen.append(writer.append_observations([make_obs(TT, "sell", "435000", at)])[0].status)
    assert seen == ["suspect", "suspect", "unverified"]
    rows = reader.observations(TT, "sell")
    assert "change_mismatch" in rows[1].flags and rows[-1].extra["checks"]["change_cleared_by"] == \
        rows[1].observation_id
    # From now on 435,000 is the last usable value: an unchanged reading passes.
    market("2026-10-27T12:15:00Z")
    assert writer.append_observations([make_obs(TT, "sell", "435000", "2026-10-27T12:15:00Z")])[0].status == \
        "unverified"


def test_every_reading_is_stored_even_if_unchanged(writer, reader, market, make_obs):
    for at in ("2026-10-27T11:00:00Z", "2026-10-27T11:15:00Z"):
        market(at, tt_sell="422156")
    assert [o.value for o in reader.observations(TT, "sell")] == ["422156", "422156"]


def test_world_spot_verified_by_a_second_source(writer, reader, frozen_clock, make_obs):
    frozen_clock.set("2026-10-27T12:00:30Z")
    a = writer.append_observations([make_obs(WORLD, "spot", "4062.1000", "2026-10-27T12:00:00Z",
                                             source_id="src_gold_api", source_tool="gold_api")])[0]
    b = writer.append_observations([make_obs(WORLD, "spot", "4061.1600", "2026-10-27T12:00:30Z",
                                             source_id="src_livepriceofgold")])[0]
    assert (a.status, b.status) == ("unverified", "verified")
    frozen_clock.set("2026-10-27T12:10:00Z")                 # the other source's reading is now 10 min old
    c = writer.append_observations([make_obs(WORLD, "spot", "4061.1600", "2026-10-27T12:10:00Z",
                                             source_id="src_livepriceofgold")])[0]
    assert c.status == "unverified"


def test_old_reading_is_stale_when_stored(writer, frozen_clock, make_obs):
    frozen_clock.set("2026-10-27T12:10:00Z")                 # the world market is open
    ack = writer.append_observations([make_obs(WORLD, "spot", "4061.16", "2026-10-27T12:00:00Z",
                                               source_id="src_gold_api", source_tool="gold_api")])[0]
    assert ack.status == "stale"


def test_market_closed_is_a_flag_not_stale(writer, reader, market, make_obs, frozen_clock):
    market("2026-10-27T17:50:27Z")                            # 22:50 PKT: the counter is closed
    writer.append_observations([make_obs(TT, "sell", "422156", "2026-10-27T17:50:27Z")])
    row = reader.latest_observation(TT, "sell")
    assert row.status == "unverified" and "market_closed" in row.flags


def test_clock_offset_flags_new_rows(writer, reader, market, make_obs):
    writer.append_state("clock", "offset", {"offset_seconds": 3.0, "measured_at": "2026-10-27T11:59:00Z"})
    market("2026-10-27T12:00:00Z", tt_sell="422156")
    assert "clock_suspect" in reader.latest_observation(TT, "sell").flags


def test_batch_acks_keep_the_callers_order(writer, frozen_clock, make_obs):
    frozen_clock.set("2026-10-27T12:00:00Z")
    rows = [make_obs(TT, "sell", "422156", "2026-10-27T12:00:00Z"),
            make_obs(WORLD, "spot", "4061.16", "2026-10-27T12:00:00Z", source_id="src_livepriceofgold"),
            make_obs(FX, "sell", "280", "2026-10-27T12:00:00Z")]
    acks = writer.append_observations(rows)
    assert [a.record_id for a in acks] == [r.observation_id for r in rows]
    assert all(a.action == "stored" for a in acks)


@pytest.mark.parametrize("change,code", [
    (dict(name="gold.made.up"), "UNKNOWN_VALUE"),
    (dict(side="mid"), "UNKNOWN_VALUE"),
    (dict(unit="PKR/10g"), "UNIT_SUSPECT"),
    (dict(source_id="src_ary"), "UNKNOWN_VALUE"),              # retired source
    (dict(value=422156.0), "UNKNOWN_VALUE"),                    # a float: money is never a float
    (dict(value="4,22,156"), "UNKNOWN_VALUE"),
    (dict(observed_at="2026-10-27 12:00:00"), "UNKNOWN_VALUE"),  # not a stored UTC time
    (dict(source_ts="2026-10-27T17:00:00+05:00"), "NO_TIMEZONE"),
    (dict(flags=("looks_odd",)), "UNKNOWN_VALUE"),
    (dict(observation_id="obs-1"), "UNKNOWN_VALUE"),
])
def test_malformed_rows_are_rejected(writer, reader, make_obs, change, code):
    row = replace(make_obs(TT, "sell", "422156", "2026-10-27T12:00:00Z"), **change)
    ack = writer.append_observations([row])[0]
    assert ack.action == "rejected" and ack.problem.code == code
    assert reader.conn.execute("SELECT COUNT(*) FROM observation").fetchone()[0] == 0


def test_live_store_refuses_test_rows(live_writer, make_obs):
    ack = live_writer.append_observations([make_obs(TT, "sell", "422156", "2026-10-27T12:00:00Z", mode="test")])[0]
    assert ack.action == "rejected" and "replay store" in ack.problem.message


def test_duplicate_observation_id_is_rejected(writer, make_obs):
    row = make_obs(TT, "sell", "422156", "2026-10-27T12:00:00Z")
    writer.append_observations([row])
    assert writer.append_observations([row])[0].action == "rejected"


# ------------------------------------------------------------------ news: dedupe and versions

def news(settings, *, fixed="40446128", title="Gold price per tola falls Rs1,300 in Pakistan",
         text="The price fell.", at="2026-10-27T13:00:00Z", published=None, source="src_brecorder",
         feed="feed_brecorder_latest", **kw) -> NewsItem:
    ref, sha = stage_article_text(settings.articles_dir, text)
    from goldpaper.ids import new_id
    from goldpaper.timeutil import parse_utc
    return NewsItem(item_id=new_id("nws", parse_utc(at)), source_id=source, feed_id=feed, fixed_id=fixed, version=1,
                    fingerprint=fingerprint(title, text), title=title, url=None, published_at=published,
                    modified_at=at, fetched_at=at, available_at=at, text_ref=ref, text_sha256=sha, **kw)


def test_news_new_skipped_updated(writer, reader, frozen_clock, settings):
    first = news(settings)
    a = writer.append_news([first])[0]
    assert a.action == "stored" and a.status == "new"
    frozen_clock.advance(minutes=15)
    again = news(settings, at="2026-10-27T13:15:00Z")
    b = writer.append_news([again])[0]
    assert b.action == "skipped" and b.status == first.item_id           # known id and fingerprint
    frozen_clock.advance(minutes=15)
    edited = news(settings, text="The price fell by Rs1,300.", at="2026-10-27T13:30:00Z")
    c = writer.append_news([edited])[0]
    assert c.action == "stored" and c.status == "updated"
    versions = reader.news_versions("src_brecorder", "40446128")
    assert [v.version for v in versions] == [1, 2]
    assert versions[1].first_stored_at == versions[0].first_stored_at == "2026-10-27T13:00:00Z"
    assert versions[1].stored_at == "2026-10-27T13:30:00Z"
    # The same article number at another outlet is another item.
    assert writer.append_news([news(settings, source="src_app", feed="feed_app_business")])[0].status == "new"


def test_news_first_stored_between_uses_first_version(writer, reader, frozen_clock, settings):
    writer.append_news([news(settings)])
    frozen_clock.set("2026-10-27T14:00:00Z")
    writer.append_news([news(settings, text="Updated.", at="2026-10-27T14:00:00Z"),
                        news(settings, fixed="40446001", title="Rupee steady", text="FX.", at="2026-10-27T14:00:00Z")])
    got = reader.news_first_stored_between("2026-10-27T13:30:00Z", "2026-10-27T14:00:00Z")
    assert [i.fixed_id for i in got] == ["40446001"]                     # the update is not new news
    got = reader.news_first_stored_between(None, "2026-10-27T13:59:59Z")
    assert [(i.fixed_id, i.version) for i in got] == [("40446128", 1)]   # the latest version stored by `until`
    assert [(i.fixed_id, i.version) for i in reader.news_first_stored_between(None, "2026-10-27T14:00:00Z")] == \
        [("40446001", 1), ("40446128", 2)]                                # newest first, latest versions
    assert reader.news_first_stored_between(None, "2026-10-27T14:00:00Z", categories=["macro"]) == []


def test_article_text_is_a_verified_file_not_a_column(writer, reader, settings, conn):
    item = news(settings, text="The price of 24-karat gold fell.")
    writer.append_news([item])
    stored = reader.news_item(item.item_id)
    assert stored.text_ref == item.text_ref and (settings.articles_dir / item.text_ref).is_file()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(news_item)")]
    assert "text" not in cols
    # A text_ref whose file is missing or does not match its hash is not kept.
    bad = replace(news(settings, fixed="40446002", text="x"), text_sha256="sha256:" + "0" * 64)
    missing = replace(news(settings, fixed="40446003", text="y"), text_ref="ab/" + "a" * 64 + ".txt")
    writer.append_news([bad, missing])
    assert reader.news_item(bad.item_id).text_ref is None and reader.news_item(missing.item_id).text_ref is None


def test_old_label_decided_at_first_store(writer, reader, settings):
    item = news(settings, published="2026-10-24T08:00:00Z")
    writer.append_news([item])
    assert reader.news_item(item.item_id).is_old


@pytest.mark.parametrize("change", [dict(source_id="src_ary"), dict(feed_id="feed_fed_monetary"),
                                    dict(published_at="2026-10-27T18:00:00"), dict(fixed_id=""), dict(mode="test")])
def test_malformed_news_rejected(live_writer, settings, change):
    ack = live_writer.append_news([replace(news(settings), **change)])[0]
    assert ack.action == "rejected"


def test_news_search(writer, reader, settings):
    writer.append_news([news(settings, text="Association rate Rs422,136."),
                        news(settings, fixed="40446001", title="Rupee steady", text="interbank")])
    assert [i.fixed_id for i in reader.news_search("rupee", stored_by="2026-10-27T13:00:00Z")] == ["40446001"]
    assert [i.fixed_id for i in reader.news_search("422,136", stored_by="2026-10-27T13:00:00Z")] == ["40446128"]
    assert reader.news_search(None, stored_by="2026-10-27T12:59:59Z") == []
    assert len(reader.news_search(None, stored_by="2026-10-27T13:00:00Z", limit=1)) == 1


# ------------------------------------------------------------------ fetch logs

def test_fetch_log_url_is_stored_without_secrets(writer, reader):
    at = "2026-10-27T13:00:00Z"
    writer.append_fetch_logs([FetchLog(fetch_id="fch_01M5Z80K90E4M2JBPP4EF0ZKYE", feed_id="feed_gold_api_xau",
                                       source_id="src_gold_api", collector="gold_api",
                                       url="https://api.gold-api.com/price/XAU?apikey=s3cret", started_at=at,
                                       finished_at=at, outcome="ok")])
    assert reader.fetch_logs()[0].url == "https://api.gold-api.com/price/XAU?apikey=***"
    bad = writer.append_fetch_logs([FetchLog(fetch_id="fch_01M5Z80K90E4M2JBPP4EF0ZKYF", feed_id="f", source_id="s",
                                             collector="c", url=None, started_at=at, finished_at=at,
                                             outcome="fine")])  # type: ignore[arg-type]
    assert bad[0].action == "rejected"


# ------------------------------------------------------------------ the record chain

def test_records_chain_and_fill_their_fields(writer, reader):
    body = {"x": 1, "stored_at": None, "prev_hash": None, "hash": None}
    s1, s2 = writer.append_records([
        PendingRecord(record_type="outcome", record_id="out_01M5Z80K90E4M2JBPP4EF0ZKYE", body=body, run=REF,
                      as_of=None),
        PendingRecord(record_type="note", record_id="rpt_01M5Z80K90E4M2JBPP4EF0ZKYE", body={"y": 2}, run=None,
                      as_of=None)])
    assert s1.seq == 1 and s1.prev_hash is None and s1.body["prev_hash"] is None
    assert s1.body["stored_at"] == "2026-10-27T13:00:00Z" and s1.body["hash"] == s1.hash
    assert s1.hash == chain_hash(None, s1.body)
    assert s1.content_hash == content_hash({k: v for k, v in s1.body.items() if k != "hash"})
    assert s2.prev_hash == s1.hash and s2.hash == chain_hash(s1.hash, {"y": 2}) and s2.body == {"y": 2}
    assert reader.record(s2.record_id).hash == s2.hash and reader.chain_head().seq == 2


def test_links_pin_a_snapshot_to_its_prediction(writer):
    pred = PendingRecord(record_type="prediction", record_id="prd_01M5Z80K90E4M2JBPP4EF0ZKYE",
                         body={"call": "BUY", "stored_at": None, "prev_hash": None, "hash": None}, run=REF,
                         as_of="2026-10-27T13:00:00Z")
    snap = PendingRecord(record_type="snapshot", record_id="snp_01M5Z80K90E4M2JBPP4EF0ZKYE",
                         body={"decision_id": "prd_01M5Z80K90E4M2JBPP4EF0ZKYE", "decision_hash": None}, run=REF,
                         as_of="2026-10-27T13:00:00Z", links={"decision_hash": (0, "hash")})
    p, s = writer.append_records([pred, snap])
    assert s.body["decision_hash"] == p.hash == p.body["hash"]
    assert s.hash == chain_hash(p.hash, s.body)


def test_a_linked_field_is_not_overwritten(writer):
    a = PendingRecord(record_type="prediction", record_id="prd_01M5Z80K90E4M2JBPP4EF0ZKYE", body={"hash": None},
                      run=REF, as_of=None)
    b = PendingRecord(record_type="note", record_id="rpt_01M5Z80K90E4M2JBPP4EF0ZKYE", body={"hash": None}, run=REF,
                      as_of=None, links={"hash": (0, "hash")})
    pa, pb = writer.append_records([a, b])
    assert pb.body["hash"] == pa.hash != pb.hash


def test_record_contract_validated_all_or_nothing(writer, reader, repo_root):
    receipt = json.loads((repo_root / "contracts/examples/p1-write-prediction.receipt.json").read_text())
    ok = PendingRecord(record_type="note", record_id="rpt_01M5Z80K90E4M2JBPP4EF0ZKYE", body={"a": 1}, run=REF,
                       as_of=None)
    bad_body = {k: v for k, v in receipt.items() if k != "action"}
    bad = PendingRecord(record_type="receipt", record_id=receipt["receipt_id"], body=bad_body, run=REF, as_of=None)
    with pytest.raises(ContractError):
        writer.append_records([ok, bad])
    assert reader.chain_head() is None                       # nothing stored
    good = PendingRecord(record_type="receipt", record_id=receipt["receipt_id"], body={"receipt": receipt}, run=REF,
                         as_of=None)
    assert writer.append_records([ok, good])[1].seq == 2


def test_record_refusals(writer, live_writer, reader):
    test_ref = RunRef(run_id=RUN, root_run_id=RUN, mode="test")
    with pytest.raises(WriteRefused, match="replay store"):
        live_writer.append_records([PendingRecord(record_type="note", record_id="rpt_01M5Z80K90E4M2JBPP4EF0ZKYE",
                                                  body={}, run=test_ref, as_of=None)])
    rec = PendingRecord(record_type="note", record_id="rpt_01M5Z80K90E4M2JBPP4EF0ZKYE", body={}, run=REF, as_of=None)
    writer.append_records([rec])
    with pytest.raises(ContractError):                        # the same id twice
        writer.append_records([rec])
    with pytest.raises(ContractError, match="earlier record"):
        writer.append_records([PendingRecord(record_type="note", record_id="rpt_01M5Z80K90E4M2JBPP4EF0ZKYF",
                                             body={"h": None}, run=REF, as_of=None, links={"h": (0, "hash")})])
    with pytest.raises(ContractError, match="as_of"):
        writer.append_records([PendingRecord(record_type="note", record_id="rpt_01M5Z80K90E4M2JBPP4EF0ZKYG",
                                             body={}, run=REF, as_of="yesterday")])
    assert reader.chain_head().seq == 1
    # The replay store takes a test record.
    assert writer.append_records([PendingRecord(record_type="note", record_id="rpt_01M5Z80K90E4M2JBPP4EF0ZKYH",
                                                body={}, run=test_ref, as_of=None)])[0].run.mode == "test"


# ------------------------------------------------------------------ runs, run events, state

def test_run_events_are_chained_per_run(writer, reader):
    e1 = writer.append_run_event(RunEvent(run_id=RUN, seq=1, ts="2026-10-27T13:00:00Z", actor="runner",
                                          type="trigger", data={"kind": "daily"}))
    e2 = writer.append_run_event(RunEvent(run_id=RUN, seq=2, ts="2026-10-27T13:00:01Z", actor="runner",
                                          type="context", refs=("rpt_01M5Z80K90E4M2JBPP4EF0ZKYE",)))
    assert e1.prev_hash is None and e2.prev_hash == e1.hash
    assert e2.hash == chain_hash(e1.hash, to_dict(replace(e2, hash=None)))
    assert reader.run_events(RUN) == [e1, e2]
    with pytest.raises(WriteRefused, match="seq 4 must be 3"):
        writer.append_run_event(RunEvent(run_id=RUN, seq=4, ts="2026-10-27T13:00:02Z", actor="x", type="error"))
    other = writer.append_run_event(RunEvent(run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYF", seq=1,
                                             ts="2026-10-27T13:00:02Z", actor="x", type="trigger"))
    assert other.prev_hash is None


def test_runs_refuse_bad_rows(writer, live_writer):
    with pytest.raises(WriteRefused):
        writer.append_run(Run(run_id="r1", root_run_id="r1", mode="live", kind="daily",
                              scheduled_for="2026-10-27T13:00:00Z"))
    with pytest.raises(WriteRefused):
        live_writer.append_run(Run(run_id=RUN, root_run_id=RUN, mode="replay", kind="replay",
                                   scheduled_for="2026-10-27T13:00:00Z"))


def test_state_rules(writer):
    assert writer.append_state("budget", "usage", {"pct": 12}) == "2026-10-27T13:00:00Z"
    for kind, key, data in (("Bad Kind", "k", {}), ("alert", "", {}), ("alert", "k", ["not", "an", "object"])):
        with pytest.raises(WriteRefused):
            writer.append_state(kind, key, data)  # type: ignore[arg-type]


# ------------------------------------------------------------------ article text retention (Q6)

def test_prune_article_texts(settings, frozen_clock):
    old_ref, _ = stage_article_text(settings.articles_dir, "old article")
    new_ref, _ = stage_article_text(settings.articles_dir, "new article")
    old_time = frozen_clock.now().timestamp() - 91 * 86400
    os.utime(settings.articles_dir / old_ref, (old_time, old_time))
    os.utime(settings.articles_dir / new_ref, (frozen_clock.now().timestamp(),) * 2)
    assert prune_article_texts(settings.articles_dir, clock=frozen_clock, days=90) == 1
    assert not (settings.articles_dir / old_ref).exists() and (settings.articles_dir / new_ref).exists()
    assert stage_article_text(settings.articles_dir, "new article")[0] == new_ref       # write-once, same name


# ------------------------------------------------------------------ the writer service on its Unix socket

@pytest.fixture
def server(writer, tmp_path):
    srv = WriterServer(tmp_path / "run" / "writer.sock", writer, allowed_uids=[os.getuid()])
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    t.join(5)


def test_socket_round_trip(server, reader, make_obs, settings, frozen_clock):
    assert oct(server.socket_path.stat().st_mode & 0o777) == "0o660"
    client = WriterClient(server.socket_path, timeout_seconds=5)
    frozen_clock.set("2026-10-27T12:00:00Z")
    acks = client.append_observations([make_obs(WORLD, "spot", "4061.16", "2026-10-27T12:00:00Z",
                                                source_id="src_gold_api", source_tool="gold_api")])
    assert acks[0].action == "stored" and reader.latest_observation(WORLD, "spot").value == "4061.16"
    assert client.append_news([news(settings, at="2026-10-27T12:00:00Z")])[0].status == "new"
    logs = client.append_fetch_logs([FetchLog(fetch_id="fch_01M5Z80K90E4M2JBPP4EF0ZKYE", feed_id="feed_gold_api_xau",
                                              source_id="src_gold_api", collector="gold_api", url=None,
                                              started_at="2026-10-27T12:00:00Z", finished_at="2026-10-27T12:00:00Z",
                                              outcome="ok")])
    assert logs[0].action == "stored"
    p, s = client.append_records([
        PendingRecord(record_type="prediction", record_id="prd_01M5Z80K90E4M2JBPP4EF0ZKYE", body={"hash": None},
                      run=REF, as_of="2026-10-27T12:00:00Z"),
        PendingRecord(record_type="snapshot", record_id="snp_01M5Z80K90E4M2JBPP4EF0ZKYE",
                      body={"decision_hash": None}, run=REF, as_of="2026-10-27T12:00:00Z",
                      links={"decision_hash": (0, "hash")})])
    assert s.body["decision_hash"] == p.hash and s.run == REF
    run = Run(run_id=RUN, root_run_id=RUN, mode="live", kind="daily", scheduled_for="2026-10-27T13:00:00Z")
    assert client.append_run(run) == run
    ev = client.append_run_event(RunEvent(run_id=RUN, seq=1, ts="2026-10-27T13:00:00Z", actor="runner",
                                          type="trigger", refs=("a",)))
    assert ev.hash and ev.refs == ("a",)
    assert client.append_state("source", "src_app", {"paused": False}) == "2026-10-27T12:00:00Z"
    with pytest.raises(WriteRefused):
        client.append_run_event(RunEvent(run_id=RUN, seq=9, ts="2026-10-27T13:00:00Z", actor="r", type="error"))
    with pytest.raises(ContractError):
        client.append_records([PendingRecord(record_type="note", record_id="prd_01M5Z80K90E4M2JBPP4EF0ZKYE", body={},
                                             run=REF, as_of=None)])


def test_socket_refuses_other_users(writer, tmp_path):
    srv = WriterServer(tmp_path / "w.sock", writer, allowed_uids=[os.getuid() + 12345])
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with pytest.raises(PermissionError):
            WriterClient(srv.socket_path, timeout_seconds=5).append_state("source", "x", {})
    finally:
        srv.shutdown()
        t.join(5)


def test_server_answers_bad_requests_and_keeps_running(writer, tmp_path):
    srv = WriterServer(tmp_path / "w.sock", writer, allowed_uids=[os.getuid()])
    try:
        assert json.loads(srv.handle_line(b"not json"))["ok"] is False
        assert json.loads(srv.handle_line(b'{"op": "drop_table"}'))["error"]["message"].startswith("unknown op")
        ok = json.loads(srv.handle_line(b'{"op": "append_state", "kind": "source", "key": "k", "data": {}}'))
        assert ok == {"ok": True, "result": "2026-10-27T13:00:00Z"}
    finally:
        srv.close()


def test_server_replaces_a_stale_socket_but_not_a_file(writer, tmp_path):
    path = tmp_path / "w.sock"
    WriterServer(path, writer, allowed_uids=[]).close()
    import socket as so
    s = so.socket(so.AF_UNIX, so.SOCK_STREAM)
    s.bind(str(path))                                          # a stale socket left by a crash
    s.close()
    WriterServer(path, writer, allowed_uids=[]).close()
    other = tmp_path / "not-a-socket"
    other.write_text("data")
    with pytest.raises(RuntimeError, match="not a socket"):
        WriterServer(other, writer, allowed_uids=[])


# ------------------------------------------------------------------ review finding 4: least privilege per service

def _serve(writer, tmp_path, role_name):
    from goldpaper.data.writer import WRITER_ROLES
    srv = WriterServer(tmp_path / f"{role_name}.sock", writer, roles={os.getuid(): WRITER_ROLES[role_name]})
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, t, WriterClient(srv.socket_path, timeout_seconds=5)


def _stop(srv, t):
    srv.shutdown()
    t.join(5)


def _pending(record_type, rid):
    return PendingRecord(record_type=record_type, record_id=rid, body={}, run=REF, as_of="2026-10-27T12:00:00Z")


def test_the_agent_user_cannot_type_in_prices_news_or_clear_pauses(writer, tmp_path, make_obs, settings):
    srv, t, client = _serve(writer, tmp_path, "agent")
    try:
        with pytest.raises(PermissionError):
            client.append_observations([make_obs(TT, "sell", "400000", "2026-10-27T12:00:00Z")])
        with pytest.raises(PermissionError):
            client.append_news([news(settings, at="2026-10-27T12:00:00Z")])
        for kind, key, data in (("chain", "verify", {"ok": True}), ("source", "src_app", {"paused": False}),
                                ("budget", "stop_all", {"active": False}), ("clock", "offset", {"offset_seconds": 0}),
                                ("alert", "x", {"open": False})):
            with pytest.raises(PermissionError):
                client.append_state(kind, key, data)
        with pytest.raises(PermissionError):
            client.append_records([_pending("outcome", "out_01M5Z80K90E4M2JBPP4EF0ZKYE")])
        # what the daily run does need still works
        assert client.append_state("budget", "stop_all", {"active": True, "reason": "x"})
        assert client.append_state("budget", "usage", {"windows": {}})
        assert client.append_run(Run(run_id=RUN, root_run_id=RUN, mode="live", kind="daily",
                                     scheduled_for="2026-10-27T13:00:00Z")).run_id == RUN
    finally:
        _stop(srv, t)


def test_the_sender_user_may_write_alert_rows_only(writer, tmp_path, make_obs):
    srv, t, client = _serve(writer, tmp_path, "sender")
    try:
        assert client.append_state("alert", "health:disk_free", {"open": True, "text": "x"})
        for kind in ("source", "budget", "chain", "token"):
            with pytest.raises(PermissionError):
                client.append_state(kind, "k", {"paused": True, "active": True})
        with pytest.raises(PermissionError):
            client.append_observations([make_obs(TT, "sell", "400000", "2026-10-27T12:00:00Z")])
        with pytest.raises(PermissionError):
            client.append_records([_pending("prediction", "prd_01M5Z80K90E4M2JBPP4EF0ZKYE")])
        with pytest.raises(PermissionError):
            client.append_run(Run(run_id=RUN, root_run_id=RUN, mode="live", kind="daily",
                                  scheduled_for="2026-10-27T13:00:00Z"))
    finally:
        _stop(srv, t)


def test_the_collector_user_may_pause_but_never_resume_and_writes_no_calls(writer, tmp_path):
    srv, t, client = _serve(writer, tmp_path, "collector")
    try:
        assert client.append_state("source", "src_app", {"paused": True, "reason": "robots"})
        with pytest.raises(PermissionError):
            client.append_state("source", "src_app", {"paused": False})
        for kind in ("chain", "budget", "token"):
            with pytest.raises(PermissionError):
                client.append_state(kind, "k", {"ok": True, "active": False})
        for rt in ("prediction", "report", "snapshot", "receipt"):
            with pytest.raises(PermissionError):
                client.append_records([_pending(rt, "prd_01M5Z80K90E4M2JBPP4EF0ZKYE")])
        with pytest.raises(PermissionError):
            client.append_run_event(RunEvent(run_id=RUN, seq=1, ts="2026-10-27T13:00:00Z", actor="r", type="error"))
    finally:
        _stop(srv, t)


def test_cli_maps_each_service_user_to_its_role():
    from goldpaper import cli
    from goldpaper.data.writer import WRITER_ROLES
    assert set(cli.WRITER_USER_ROLES) == set(cli.WRITER_CLIENT_USERS)
    assert {cli.WRITER_USER_ROLES[u] for u in cli.WRITER_CLIENT_USERS} <= set(WRITER_ROLES)
    assert cli.WRITER_USER_ROLES["goldpaper-agent"] == "agent" and cli.WRITER_USER_ROLES["goldpaper-sender"] == "sender"
    assert cli._writer_roles()[os.getuid()].name == "admin"
