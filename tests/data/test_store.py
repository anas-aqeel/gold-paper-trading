"""The store (PHASE1 Store): schema and forward-only migrations, WAL, read-only connections, append-only triggers on
every table, the chain checked on insert, and the read repository (SqliteStoreReader)."""

from __future__ import annotations

import sqlite3

import pytest

from goldpaper.data import db, store_schema
from goldpaper.types import FetchLog, PendingRecord, Run, RunEvent, RunRef

RUN = "run_01M5Z80K90E4M2JBPP4EF0ZKYE"
RUN2 = "run_01M62QKZ80E4M2JBPP4EF0ZKYE"


# ------------------------------------------------------------------ schema and connections

def test_ddl_has_every_table_and_append_only_triggers():
    text = "\n".join(store_schema.ddl())
    for t in store_schema.TABLES:
        assert f"CREATE TABLE IF NOT EXISTS {t} " in text
        assert f"{t}_no_update BEFORE UPDATE ON {t}" in text and f"RAISE(ABORT, 'append-only: {t}')" in text
        assert f"{t}_no_delete BEFORE DELETE ON {t}" in text


def test_create_and_migrate(tmp_path):
    conn = sqlite3.connect(tmp_path / "s.sqlite3")
    assert store_schema.migrate(conn) == store_schema.SCHEMA_VERSION
    assert store_schema.migrate(conn) == store_schema.SCHEMA_VERSION          # idempotent
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert set(store_schema.TABLES) <= names


def test_refuses_other_versions(tmp_path):
    conn = sqlite3.connect(tmp_path / "s.sqlite3")
    conn.execute("PRAGMA user_version = 7")
    with pytest.raises(RuntimeError, match="newer"):
        store_schema.migrate(conn)
    with pytest.raises(RuntimeError):
        store_schema.create_schema(conn)
    other = sqlite3.connect(tmp_path / "o.sqlite3")
    other.execute("CREATE TABLE stranger (x)")
    with pytest.raises(RuntimeError, match="no schema version"):
        store_schema.create_schema(other)


def test_connect_rw_is_wal_and_creates_the_schema(conn):
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA user_version").fetchone()[0] == store_schema.SCHEMA_VERSION
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_connect_ro_cannot_write(conn, settings):
    ro = db.connect_ro(settings.db_path)
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("INSERT INTO state (kind, key, data, stored_at) VALUES ('a', 'b', '{}', 'c')")
    with pytest.raises(FileNotFoundError):
        db.connect_ro(settings.db_path.parent / "nothing.sqlite3")


def test_replay_store_is_a_separate_file(settings):
    assert settings.for_replay().db_path == settings.replay_db_path != settings.db_path
    live, replay = db.connect_rw(settings.db_path), db.connect_rw(settings.replay_db_path)
    replay.execute("INSERT INTO state (kind, key, data, stored_at) VALUES ('x', 'y', '{}', '2026-10-27T13:00:00Z')")
    assert live.execute("SELECT COUNT(*) FROM state").fetchone()[0] == 0


# ------------------------------------------------------------------ append-only enforcement

@pytest.fixture
def filled(writer, make_obs, frozen_clock):
    """One row in every table."""
    at = "2026-10-27T13:00:00Z"
    writer.append_observations([make_obs("gold.world.spot.usd_oz", "spot", "4061.16", at,
                                         source_id="src_gold_api")])
    writer.append_fetch_logs([FetchLog(fetch_id="fch_01M5Z80K90E4M2JBPP4EF0ZKYE", feed_id="feed_gold_api_xau",
                                       source_id="src_gold_api", collector="gold_api", url="https://x", started_at=at,
                                       finished_at=at, outcome="ok")])
    from goldpaper.data.dedupe import fingerprint
    from goldpaper.types import NewsItem
    writer.append_news([NewsItem(item_id="nws_01M5Z80K90E4M2JBPP4EF0ZKYE", source_id="src_fed",
                                 feed_id="feed_fed_monetary", fixed_id="g1", version=1, fingerprint=fingerprint("t", None),
                                 title="t", url=None, published_at=None, modified_at=None, fetched_at=at,
                                 available_at=at)])
    writer.append_records([PendingRecord(record_type="note", record_id="rpt_01M5Z80K90E4M2JBPP4EF0ZKYE",
                                         body={"x": 1}, run=RunRef(run_id=RUN, root_run_id=RUN, mode="live"),
                                         as_of=at)])
    writer.append_run(Run(run_id=RUN, root_run_id=RUN, mode="live", kind="daily", scheduled_for=at))
    writer.append_run_event(RunEvent(run_id=RUN, seq=1, ts=at, actor="runner", type="trigger"))
    writer.append_state("source", "src_gdelt", {"paused": False})
    return writer


@pytest.mark.parametrize("table", store_schema.TABLES)
def test_update_and_delete_abort_on_every_table(filled, conn, table):
    assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 1
    col = {"fetch_log": "url", "observation": "value", "news_item": "title", "record": "body", "run": "status",
           "run_event": "actor", "state": "data"}[table]
    with pytest.raises(sqlite3.IntegrityError, match=f"append-only: {table}"):
        conn.execute(f"UPDATE {table} SET {col} = 'x'")
    with pytest.raises(sqlite3.IntegrityError, match=f"append-only: {table}"):
        conn.execute(f"DELETE FROM {table}")
    assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 1


def test_insert_or_replace_cannot_delete(filled, conn):
    row = conn.execute("SELECT * FROM observation").fetchone()
    cols = ",".join("?" * len(row))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute(f"INSERT OR REPLACE INTO observation VALUES ({cols})", row)
    # Also with a plain connection that never set recursive_triggers.
    plain = sqlite3.connect(conn.execute("PRAGMA database_list").fetchone()[2])
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        plain.execute(f"INSERT OR REPLACE INTO observation VALUES ({cols})", row)


def test_chain_cannot_fork_or_skip(filled, conn):
    head = conn.execute("SELECT seq, hash FROM record").fetchone()
    with pytest.raises(sqlite3.IntegrityError, match="prev_hash"):
        conn.execute("INSERT INTO record (seq, record_type, record_id, body, content_hash, prev_hash, hash, mode, "
                     "stored_at) VALUES (2, 'note', 'r2', '{}', 'c', 'sha256:wrong', 'h2', 'live', 's')")
    with pytest.raises(sqlite3.IntegrityError, match="seq"):
        conn.execute("INSERT INTO record (seq, record_type, record_id, body, content_hash, prev_hash, hash, mode, "
                     "stored_at) VALUES (5, 'note', 'r2', '{}', 'c', ?, 'h2', 'live', 's')", (head[1],))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO record (seq, record_type, record_id, body, content_hash, prev_hash, hash, mode, "
                     "stored_at) VALUES (2, 'note', 'r2', '{}', 'c', NULL, 'h2', 'live', 's')")


# ------------------------------------------------------------------ the read repository

def test_latest_observation_matches_the_reference(writer, reader, make_obs, frozen_clock, reference):
    rows = [make_obs("gold.pk.rwp.tt_bar.tola_24k", "sell", v, at) for v, at in
            (("422000", "2026-10-27T10:00:00Z"), ("422156", "2026-10-27T12:30:00Z"), ("421000", "2026-10-27T11:00:00Z"))]
    frozen_clock.set("2026-10-27T12:31:00Z")
    writer.append_observations(rows[:2])
    frozen_clock.set("2026-10-27T13:30:00Z")                     # a late-stored row with an older observed_at
    writer.append_observations(rows[2:])
    stored = reader.observations("gold.pk.rwp.tt_bar.tola_24k", "sell")
    assert [o.value for o in stored] == ["422000", "421000", "422156"]
    ref_rows = [{"observation_id": o.observation_id, "name": o.name, "side": o.side, "value": o.value,
                 "observed_at": o.observed_at, "stored_at": o.stored_at, "mode": o.mode} for o in stored]
    for cutoff in ("2026-10-27T12:31:00Z", "2026-10-27T13:30:00Z", "2026-10-27T12:00:00Z"):
        run = {"root_run_id": RUN, "mode": "live", "as_of": cutoff}
        ref = reference.latest_observation(ref_rows, "gold.pk.rwp.tt_bar.tola_24k", "sell", run)
        got = reader.latest_observation("gold.pk.rwp.tt_bar.tola_24k", "sell", stored_by=cutoff)
        assert (got.observation_id if got else None) == (ref["observation_id"] if ref else None)
    got = reader.latest_observation("gold.pk.rwp.tt_bar.tola_24k", "sell", observed_by="2026-10-27T11:30:00Z")
    assert got.value == "421000"
    assert reader.latest_observation("gold.pk.rwp.tt_bar.tola_24k", "sell", mode="test") is None
    assert len(reader.observations("gold.pk.rwp.tt_bar.tola_24k", "sell", observed_from="2026-10-27T11:00:00Z",
                                   observed_to="2026-10-27T12:30:00Z")) == 2


def test_fetch_logs_and_last_good_fetch(writer, reader):
    def log(fid, at, outcome):
        return FetchLog(fetch_id=fid, feed_id="feed_app_wp_tola", source_id="src_app", collector="wp_rest",
                        url="https://www.app.com.pk/wp-json/wp/v2/posts?search=tola", started_at=at, finished_at=at,
                        outcome=outcome)
    writer.append_fetch_logs([log("fch_01M5Z80K90E4M2JBPP4EF0ZKYE", "2026-10-27T10:00:00Z", "ok"),
                              log("fch_01M5Z80K90E4M2JBPP4EF0ZKYF", "2026-10-27T10:15:00Z", "not_modified"),
                              log("fch_01M5Z80K90E4M2JBPP4EF0ZKYG", "2026-10-27T10:30:00Z", "http_error")])
    assert reader.last_good_fetch("feed_app_wp_tola").started_at == "2026-10-27T10:15:00Z"
    assert reader.last_good_fetch("feed_gdelt_gold") is None
    assert len(reader.fetch_logs(feed_id="feed_app_wp_tola", since="2026-10-27T10:15:00Z")) == 2


def test_records_runs_events_and_state(writer, reader, frozen_clock):
    ref = RunRef(run_id=RUN, root_run_id=RUN, mode="live")
    stored = writer.append_records([
        PendingRecord(record_type="prediction", record_id="prd_01M5Z80K90E4M2JBPP4EF0ZKYE", body={"call": "BUY"},
                      run=ref, as_of="2026-10-27T13:00:00Z"),
        PendingRecord(record_type="prediction", record_id="prd_01M5Z80K90E4M2JBPP4EF0ZKYF", body={"call": "AVOID"},
                      run=ref, as_of="2026-10-27T13:00:00Z")])
    assert [r.record_id for r in reader.records("prediction", where={"call": "AVOID"})] == [stored[1].record_id]
    assert reader.records("prediction", root_run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYF") == []
    assert reader.chain_head().record_id == stored[1].record_id
    assert [r.seq for r in reader.chain()] == [1, 2] and [r.seq for r in reader.chain(after_seq=1)] == [2]
    assert reader.record(stored[0].record_id).body == {"call": "BUY"}
    assert reader.record(stored[0].record_id).gate_view()["root_run_id"] == RUN

    # Runs: the latest row wins; last_shown_cutoff skips a run whose brief was never shown.
    writer.append_run(Run(run_id=RUN, root_run_id=RUN, mode="live", kind="daily",
                          scheduled_for="2026-10-26T13:00:00Z", as_of="2026-10-26T13:00:00Z"))
    writer.append_run(Run(run_id=RUN, root_run_id=RUN, mode="live", kind="daily",
                          scheduled_for="2026-10-26T13:00:00Z", as_of="2026-10-26T13:00:00Z", status="decided"))
    writer.append_run(Run(run_id=RUN2, root_run_id=RUN2, mode="live", kind="daily",
                          scheduled_for="2026-10-27T13:00:00Z", as_of="2026-10-27T13:00:00Z",
                          status="no_decision_data"))
    assert reader.run(RUN).status == "decided"
    assert [r.run_id for r in reader.runs(kind="daily")] == [RUN, RUN2]
    assert reader.last_shown_cutoff("2026-10-28T13:00:00Z") is None             # no session started yet
    writer.append_run_event(RunEvent(run_id=RUN, seq=1, ts="2026-10-26T13:00:05Z", actor="runner",
                                     type="session_start"))
    assert reader.last_shown_cutoff("2026-10-28T13:00:00Z") == "2026-10-26T13:00:00Z"
    assert reader.last_shown_cutoff("2026-10-26T13:00:00Z") is None             # strictly before
    # A run whose session crashed doesn't use up news, even though its brief was shown (PHASE1 News collector).
    writer.append_run(Run(run_id=RUN2, root_run_id=RUN2, mode="live", kind="daily",
                          scheduled_for="2026-10-27T13:00:00Z", as_of="2026-10-27T13:00:00Z", status="started"))
    writer.append_run_event(RunEvent(run_id=RUN2, seq=1, ts="2026-10-27T13:00:05Z", actor="runner",
                                     type="session_start"))
    assert reader.last_shown_cutoff("2026-10-28T13:00:00Z") == "2026-10-26T13:00:00Z"   # still running: not yet
    writer.append_run(Run(run_id=RUN2, root_run_id=RUN2, mode="live", kind="daily",
                          scheduled_for="2026-10-27T13:00:00Z", as_of="2026-10-27T13:00:00Z", status="failed"))
    assert reader.last_shown_cutoff("2026-10-28T13:00:00Z") == "2026-10-26T13:00:00Z"   # crashed: news kept
    writer.append_run(Run(run_id=RUN2, root_run_id=RUN2, mode="live", kind="daily",
                          scheduled_for="2026-10-27T13:00:00Z", as_of="2026-10-27T13:00:00Z",
                          status="no_decision_agent"))
    assert reader.last_shown_cutoff("2026-10-28T13:00:00Z") == "2026-10-27T13:00:00Z"   # the model's own answer
    assert [e.type for e in reader.run_events(RUN)] == ["session_start"]

    writer.append_state("source", "src_app", {"paused": True})
    writer.append_state("source", "src_app", {"paused": False})
    writer.append_state("source", "src_fed", {"paused": True})
    assert reader.state("source", "src_app") == {"paused": False}
    assert reader.states("source") == {"src_app": {"paused": False}, "src_fed": {"paused": True}}
    assert reader.state("source", "nothing") is None


def test_read_article_stays_inside_its_folder(settings):
    from goldpaper.data.writer import stage_article_text
    ref, sha = stage_article_text(settings.articles_dir, "The price fell.")
    assert db.read_article(settings.articles_dir, ref) == "The price fell."
    assert db.read_article(settings.articles_dir, "../../etc/passwd") is None
    assert db.read_article(settings.articles_dir, None) is None


# ------------------------------------------------------------------ review finding 5: REPLACE on any connection

def _seeded(path, writer_factory=None):
    """A store with one row in every table, written the normal way, then a PLAIN sqlite3 connection (no
    recursive_triggers, as the sqlite3 shell or a restore tool would open it)."""
    conn = db.connect_rw(path)
    conn.execute("INSERT INTO state (kind, key, data, stored_at) VALUES ('chain', 'verify', '{\"ok\":false}', 't')")
    conn.execute("INSERT INTO run (run_id, root_run_id, mode, kind, scheduled_for, status, attempt, stored_at) "
                 "VALUES ('r1', 'r1', 'live', 'daily', 's', 'decided', 1, 't')")
    conn.execute("INSERT INTO record (seq, record_type, record_id, body, content_hash, prev_hash, hash, mode, "
                 "stored_at) VALUES (1, 'prediction', 'prd_1', '{}', 'c', NULL, 'h1', 'live', 't')")
    conn.execute("INSERT INTO record (seq, record_type, record_id, body, content_hash, prev_hash, hash, mode, "
                 "stored_at) VALUES (2, 'snapshot', 'snp_1', '{}', 'c', 'h1', 'h2', 'live', 't')")
    conn.execute("INSERT INTO news_item (item_id, source_id, feed_id, fixed_id, version, fingerprint, title, "
                 "fetched_at, available_at, first_stored_at, stored_at, language, mode, kind, schema_version) "
                 "VALUES ('nws_1', 'src_app', 'f', 'x', 1, 'fp', 't', 't', 't', 't', 't', 'en', 'live', 'news', '1')")
    conn.close()
    plain = sqlite3.connect(path, isolation_level=None)
    assert plain.execute("PRAGMA recursive_triggers").fetchone()[0] == 0
    return plain


@pytest.mark.parametrize("sql", [
    "INSERT OR REPLACE INTO state (row_id, kind, key, data, stored_at) VALUES (1, 'chain', 'verify', '{\"ok\":true}', 't')",
    "INSERT OR REPLACE INTO run (row_id, run_id, root_run_id, mode, kind, scheduled_for, status, attempt, stored_at) "
    "VALUES (1, 'r1', 'r1', 'live', 'daily', 's', 'failed', 1, 't')",
    # a new head that collides with prd_1 on the UNIQUE hash column
    "INSERT OR REPLACE INTO record (seq, record_type, record_id, body, content_hash, prev_hash, hash, mode, stored_at) "
    "VALUES (3, 'prediction', 'prd_2', '{}', 'c', 'h2', 'h1', 'live', 't')",
    # ... or on prev_hash, or on seq
    "INSERT OR REPLACE INTO record (seq, record_type, record_id, body, content_hash, prev_hash, hash, mode, stored_at) "
    "VALUES (3, 'prediction', 'prd_3', '{}', 'c', 'h1', 'h9', 'live', 't')",
    "INSERT OR REPLACE INTO record (seq, record_type, record_id, body, content_hash, prev_hash, hash, mode, stored_at) "
    "VALUES (2, 'prediction', 'prd_4', '{}', 'c', 'h1', 'h8', 'live', 't')",
    "INSERT OR REPLACE INTO news_item (item_id, source_id, feed_id, fixed_id, version, fingerprint, title, fetched_at, "
    "available_at, first_stored_at, stored_at, language, mode, kind, schema_version) "
    "VALUES ('nws_2', 'src_app', 'f', 'x', 1, 'fp2', 'forged', 't', 't', 't', 't', 'en', 'live', 'news', '1')",
])
def test_insert_or_replace_is_refused_on_a_plain_connection(tmp_path, sql):
    plain = _seeded(tmp_path / "s.sqlite3")
    before = {t: plain.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall() for t in store_schema.TABLES}
    with pytest.raises(sqlite3.DatabaseError, match="append-only|chain:"):
        plain.execute(sql)
    after = {t: plain.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall() for t in store_schema.TABLES}
    assert after == before


def test_an_old_store_gets_the_new_triggers_by_migration(tmp_path):
    path = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(path, isolation_level=None)
    store_schema.create_schema(conn)
    new = [n for (n,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE "
                                      "'%_no_replace_%'")]
    assert "state_no_replace_row_id" in new and "record_no_replace_hash" in new
    for n in new:                                   # what a schema-1 store looked like
        conn.execute(f"DROP TRIGGER {n}")
    conn.execute("PRAGMA user_version = 1")
    assert store_schema.migrate(conn) == store_schema.SCHEMA_VERSION == 2
    again = {n for (n,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE "
                                        "'%_no_replace_%'")}
    assert again == set(new)
