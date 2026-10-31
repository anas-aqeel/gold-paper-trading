"""The store (PHASE1 Store): schema and migrations, WAL and read-only connections, append-only triggers on every table
and every connection, the chain checked on insert, and the read repository."""

from __future__ import annotations

import sqlite3

import pytest

from goldpaper.data import db, store_schema
from goldpaper.data.dedupe import fingerprint
from goldpaper.data.writer import stage_article_text
from goldpaper.types import FetchLog, NewsItem, PendingRecord, Run, RunEvent, RunRef

RUN, RUN2 = "run_01M5Z80K90E4M2JBPP4EF0ZKYE", "run_01M62QKZ80E4M2JBPP4EF0ZKYE"
AT = "2026-10-27T13:00:00Z"
TT = "gold.pk.rwp.tt_bar.tola_24k"


def test_schema_versions(tmp_path, conn, settings):
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert store_schema.migrate(conn) == store_schema.user_version(conn) == store_schema.SCHEMA_VERSION   # idempotent
    newer = sqlite3.connect(tmp_path / "n.sqlite3", isolation_level=None)
    newer.execute(f"PRAGMA user_version = {store_schema.SCHEMA_VERSION + 1}")
    with pytest.raises(RuntimeError, match="newer"):
        store_schema.migrate(newer)
    stranger = sqlite3.connect(tmp_path / "o.sqlite3", isolation_level=None)
    stranger.execute("CREATE TABLE stranger (x)")
    with pytest.raises(RuntimeError, match="no schema version"):
        store_schema.migrate(stranger)
    ro = db.connect_ro(settings.db_path)
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("INSERT INTO state (kind, key, data, stored_at) VALUES ('a', 'b', '{}', 'c')")
    with pytest.raises(FileNotFoundError):
        db.connect_ro(tmp_path / "nothing.sqlite3")


def test_replay_store_is_a_separate_file(settings):
    assert settings.for_replay().db_path == settings.replay_db_path != settings.db_path
    live, replay = db.connect_rw(settings.db_path), db.connect_rw(settings.replay_db_path)
    replay.execute("INSERT INTO state (kind, key, data, stored_at) VALUES ('x', 'y', '{}', ?)", (AT,))
    assert live.execute("SELECT COUNT(*) FROM state").fetchone()[0] == 0


@pytest.fixture
def filled(writer, make_obs, settings):
    """One row in every table, written by the writer."""
    writer.append_observations([make_obs("gold.world.spot.usd_oz", "spot", "4061.16", AT, source_id="src_gold_api")])
    writer.append_fetch_logs([FetchLog(fetch_id="fch_01M5Z80K90E4M2JBPP4EF0ZKYE", feed_id="feed_gold_api_xau",
                                       source_id="src_gold_api", collector="gold_api", url="https://x", started_at=AT,
                                       finished_at=AT, outcome="ok")])
    writer.append_news([NewsItem(item_id="nws_01M5Z80K90E4M2JBPP4EF0ZKYE", source_id="src_fed",
                                 feed_id="feed_fed_monetary", fixed_id="g1", version=1, title="t", url=None,
                                 fingerprint=fingerprint("t", None), published_at=None, modified_at=None,
                                 fetched_at=AT, available_at=AT)])
    writer.append_records([PendingRecord(record_type="note", record_id="rpt_01M5Z80K90E4M2JBPP4EF0ZKYE", body={"x": 1},
                                         run=RunRef(run_id=RUN, root_run_id=RUN, mode="live"), as_of=AT)])
    writer.append_run(Run(run_id=RUN, root_run_id=RUN, mode="live", kind="daily", scheduled_for=AT))
    writer.append_run_event(RunEvent(run_id=RUN, seq=1, ts=AT, actor="runner", type="trigger"))
    writer.append_state("source", "src_gdelt", {"paused": False})
    return settings.db_path


@pytest.mark.parametrize("table", store_schema.TABLES)
def test_update_delete_and_replace_abort_on_every_table_and_connection(filled, conn, table):
    plain = sqlite3.connect(filled, isolation_level=None)       # as the sqlite3 shell or a restore tool opens it
    assert plain.execute("PRAGMA recursive_triggers").fetchone()[0] == 0
    row = conn.execute(f"SELECT * FROM {table}").fetchone()
    for c in (conn, plain):
        for sql in (f"UPDATE {table} SET stored_at = 'x'", f"DELETE FROM {table}",
                    f"INSERT OR REPLACE INTO {table} VALUES ({','.join('?' * len(row))})"):
            with pytest.raises(sqlite3.IntegrityError, match=f"append-only: {table}|chain:|run log:"):
                c.execute(sql, row if "REPLACE" in sql else ())
    assert conn.execute(f"SELECT * FROM {table}").fetchall() == [row]


@pytest.mark.parametrize("seq,prev,hash_,match", [(2, "'sha256:wrong'", "'h2'", "prev_hash"), (2, "NULL", "'h2'",
                                                  "prev_hash"), (5, "HEAD", "'h2'", "seq"), (2, "HEAD", "HEAD",
                                                                                             "duplicate")])
def test_the_chain_cannot_fork_skip_or_collide(filled, conn, seq, prev, hash_, match):
    head = repr(conn.execute("SELECT hash FROM record").fetchone()[0])
    with pytest.raises(sqlite3.IntegrityError, match=match):
        conn.execute("INSERT OR REPLACE INTO record (seq, record_type, record_id, body, content_hash, prev_hash, hash, "
                     f"mode, stored_at) VALUES ({seq}, 'note', 'r2', '{{}}', 'c', {prev.replace('HEAD', head)}, "
                     f"{hash_.replace('HEAD', head)}, 'live', 's')")


def test_latest_observation_matches_the_reference(writer, reader, make_obs, frozen_clock, reference):
    rows = [make_obs(TT, "sell", v, at) for v, at in
            (("422000", "2026-10-27T10:00:00Z"), ("422156", "2026-10-27T12:30:00Z"),
             ("421000", "2026-10-27T11:00:00Z"))]
    frozen_clock.set("2026-10-27T12:31:00Z")
    writer.append_observations(rows[:2])
    frozen_clock.set("2026-10-27T13:30:00Z")                     # a late-stored row with an older observed_at
    writer.append_observations(rows[2:])
    stored = reader.observations(TT, "sell")
    assert [o.value for o in stored] == ["422000", "421000", "422156"]
    ref_rows = [{k: getattr(o, k) for k in ("observation_id", "name", "side", "value", "observed_at", "stored_at",
                                            "mode")} for o in stored]
    for cutoff in ("2026-10-27T12:31:00Z", "2026-10-27T13:30:00Z", "2026-10-27T12:00:00Z"):
        ref = reference.latest_observation(ref_rows, TT, "sell", {"root_run_id": RUN, "mode": "live", "as_of": cutoff})
        got = reader.latest_observation(TT, "sell", stored_by=cutoff)
        assert (got.observation_id if got else None) == (ref["observation_id"] if ref else None)
    assert reader.latest_observation(TT, "sell", observed_by="2026-10-27T11:30:00Z").value == "421000"
    assert reader.latest_observation(TT, "sell", mode="test") is None
    assert len(reader.observations(TT, "sell", observed_from="2026-10-27T11:00:00Z",
                                   observed_to="2026-10-27T12:30:00Z")) == 2


def test_fetch_logs_and_last_good_fetch(writer, reader):
    writer.append_fetch_logs([FetchLog(fetch_id=f"fch_01M5Z80K90E4M2JBPP4EF0ZKY{c}", feed_id="feed_app_wp_tola",
                                       source_id="src_app", collector="wp_rest", url=None, started_at=at,
                                       finished_at=at, outcome=outcome)
                              for c, at, outcome in (("E", "2026-10-27T10:00:00Z", "ok"),
                                                     ("F", "2026-10-27T10:15:00Z", "not_modified"),
                                                     ("G", "2026-10-27T10:30:00Z", "http_error"))])
    assert reader.last_good_fetch("feed_app_wp_tola").started_at == "2026-10-27T10:15:00Z"
    assert reader.last_good_fetch("feed_gdelt_gold") is None
    assert len(reader.fetch_logs(feed_id="feed_app_wp_tola", since="2026-10-27T10:15:00Z")) == 2


def test_records_runs_events_and_state(writer, reader):
    ref = RunRef(run_id=RUN, root_run_id=RUN, mode="live")
    stored = writer.append_records([PendingRecord(record_type="prediction", body={"call": call}, run=ref, as_of=AT,
                                                  record_id=f"prd_01M5Z80K90E4M2JBPP4EF0ZKY{c}")
                                    for c, call in (("E", "BUY"), ("F", "AVOID"))])
    assert [r.record_id for r in reader.records("prediction", where={"call": "AVOID"})] == [stored[1].record_id]
    assert reader.records("prediction", root_run_id=RUN2) == [] and reader.chain_head() == stored[1]
    assert [r.seq for r in reader.chain()] == [1, 2] and [r.seq for r in reader.chain(after_seq=1)] == [2]
    assert reader.record(stored[0].record_id) == stored[0] and stored[0].gate_view()["root_run_id"] == RUN

    def run(run_id: str, day: str, status: str) -> None:
        at = f"2026-10-{day}T13:00:00Z"
        writer.append_run(Run(run_id=run_id, root_run_id=run_id, mode="live", kind="daily", scheduled_for=at, as_of=at,
                              status=status))

    def shown(run_id: str) -> None:
        writer.append_run_event(RunEvent(run_id=run_id, seq=1, ts=AT, actor="runner", type="session_start"))

    run(RUN, "26", "started")
    run(RUN, "26", "decided")
    run(RUN2, "27", "no_decision_data")
    assert reader.run(RUN).status == "decided" and [r.run_id for r in reader.runs(kind="daily")] == [RUN, RUN2]
    before = "2026-10-28T13:00:00Z"
    assert reader.last_shown_cutoff(before) is None                    # no brief shown yet
    shown(RUN)
    assert reader.last_shown_cutoff(before) == "2026-10-26T13:00:00Z"
    assert reader.last_shown_cutoff("2026-10-26T13:00:00Z") is None    # strictly before
    shown(RUN2)
    for status, used in (("started", "26"), ("failed", "26"), ("no_decision_agent", "27")):
        run(RUN2, "27", status)                     # a crash leaves the news; the model's own answer uses it
        assert reader.last_shown_cutoff(before) == f"2026-10-{used}T13:00:00Z"
    assert [e.type for e in reader.run_events(RUN)] == ["session_start"]
    for key, paused in (("src_app", True), ("src_app", False), ("src_fed", True)):
        writer.append_state("source", key, {"paused": paused})
    assert reader.state("source", "src_app") == {"paused": False} and reader.state("source", "nothing") is None
    assert reader.states("source") == {"src_app": {"paused": False}, "src_fed": {"paused": True}}
    assert reader.state_as_of("source", "src_app", "2026-10-27T12:59:59Z") is None


def test_read_article_stays_inside_its_folder(settings):
    ref, _ = stage_article_text(settings.articles_dir, "The price fell.")
    assert db.read_article(settings.articles_dir, ref) == "The price fell."
    assert db.read_article(settings.articles_dir, "../../etc/passwd") is None
    assert db.read_article(settings.articles_dir, None) is None
