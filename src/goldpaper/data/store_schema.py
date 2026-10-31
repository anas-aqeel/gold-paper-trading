"""The store's SQLite schema: append-only tables, triggers that abort any edit or delete, forward-only migrations.

Owner: builder 'data'. PHASE1 bullets: Store ("SQLite plus raw files, append-only; database triggers abort any edit or
delete"; "Holds every fetch attempt, prices (one row per buy or sell figure), news (one row per version), views,
calls, outcomes and run steps"; "Every row has its source, the source's time, our fetch time and our stored time";
"Replays and tests use a separate database file"). DESIGN §3: seq and prev_hash are both UNIQUE, so the chain can't
fork; migrations are forward-only (PRAGMA user_version).

Tables (one per row type in goldpaper.types; JSON columns hold canonical bytes):
  fetch_log(fetch_id PK, feed_id, source_id, ..., stored_at)
  observation(observation_id PK, name, side, value TEXT, ..., status, flags JSON, stored_at, mode)
  news_item(item_id PK, source_id, fixed_id, version, fingerprint, ..., first_stored_at, stored_at, UNIQUE(source_id,
            fixed_id, version))
  record(seq INTEGER PK, record_type, record_id UNIQUE, body JSON, content_hash, prev_hash UNIQUE, hash UNIQUE,
         root_run_id, run_id, mode, as_of, stored_at)          -- the one record chain
  run(row_id PK, run_id, ..., status, stored_at)            -- one row per state change; the latest row wins
  run_event(run_id, seq, ..., prev_hash, hash, PRIMARY KEY(run_id, seq))
  state(row_id PK, kind, key, data JSON, stored_at)         -- source pauses, robots verdicts, alerts, budget; latest wins
Indexes on (name, side, observed_at), (name, side, stored_at), (first_stored_at), (record_type, stored_at),
(root_run_id).

Protection against bugs (the single writer is the security control, DESIGN §3):
- BEFORE UPDATE and BEFORE DELETE triggers on every table abort with 'append-only: <table>';
- BEFORE INSERT triggers refuse a duplicate of every PRIMARY KEY and UNIQUE column set, so INSERT OR REPLACE can't
  delete a row behind the triggers' back on any connection (the sqlite3 shell, a restore tool), with or without
  PRAGMA recursive_triggers;
- the record chain is checked on insert: seq = last seq + 1 and prev_hash = the last record's hash (NULL only for the
  first record); run events likewise per run.
"""

from __future__ import annotations

import sqlite3

SCHEMA_VERSION = 2
TABLES = ("fetch_log", "observation", "news_item", "record", "run", "run_event", "state")

_TABLE_DDL = {
    "fetch_log": """
CREATE TABLE IF NOT EXISTS fetch_log (
    fetch_id        TEXT PRIMARY KEY,
    feed_id         TEXT NOT NULL,
    source_id       TEXT NOT NULL,
    collector       TEXT NOT NULL,
    url             TEXT,
    started_at      TEXT NOT NULL,
    finished_at     TEXT NOT NULL,
    outcome         TEXT NOT NULL,
    http_status     INTEGER,
    etag            TEXT,
    last_modified   TEXT,
    bytes           INTEGER,
    content_sha256  TEXT,
    problem         TEXT,
    late            INTEGER NOT NULL DEFAULT 0,
    items_new       INTEGER NOT NULL DEFAULT 0,
    items_updated   INTEGER NOT NULL DEFAULT 0,
    items_skipped   INTEGER NOT NULL DEFAULT 0,
    stored_at       TEXT NOT NULL
)""",
    "observation": """
CREATE TABLE IF NOT EXISTS observation (
    observation_id  TEXT PRIMARY KEY,
    asset           TEXT,
    name            TEXT NOT NULL,
    side            TEXT NOT NULL,
    value           TEXT NOT NULL,
    unit            TEXT NOT NULL,
    source_id       TEXT NOT NULL,
    source_tool     TEXT NOT NULL,
    source_ts       TEXT,
    observed_at     TEXT NOT NULL,
    fetched_at      TEXT NOT NULL,
    available_at    TEXT NOT NULL,
    stored_at       TEXT NOT NULL,
    status          TEXT NOT NULL,
    flags           TEXT NOT NULL DEFAULT '[]',
    reason          TEXT,
    session_date    TEXT,
    fetch_id        TEXT,
    raw_sha256      TEXT,
    mode            TEXT NOT NULL,
    extra           TEXT NOT NULL DEFAULT '{}',
    schema_version  TEXT NOT NULL
)""",
    "news_item": """
CREATE TABLE IF NOT EXISTS news_item (
    item_id          TEXT PRIMARY KEY,
    source_id        TEXT NOT NULL,
    feed_id          TEXT NOT NULL,
    fixed_id         TEXT NOT NULL,
    version          INTEGER NOT NULL,
    fingerprint      TEXT NOT NULL,
    title            TEXT NOT NULL,
    url              TEXT,
    published_at     TEXT,
    modified_at      TEXT,
    fetched_at       TEXT NOT NULL,
    available_at     TEXT NOT NULL,
    first_stored_at  TEXT NOT NULL,
    stored_at        TEXT NOT NULL,
    language         TEXT NOT NULL,
    text_ref         TEXT,
    text_sha256      TEXT,
    categories       TEXT NOT NULL DEFAULT '[]',
    keywords_version TEXT,
    is_old           INTEGER NOT NULL DEFAULT 0,
    late             INTEGER NOT NULL DEFAULT 0,
    fetch_id         TEXT,
    mode             TEXT NOT NULL,
    kind             TEXT NOT NULL,
    schema_version   TEXT NOT NULL,
    UNIQUE (source_id, fixed_id, version)
)""",
    "record": """
CREATE TABLE IF NOT EXISTS record (
    seq           INTEGER PRIMARY KEY,
    record_type   TEXT NOT NULL,
    record_id     TEXT NOT NULL UNIQUE,
    body          TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    prev_hash     TEXT UNIQUE,
    hash          TEXT NOT NULL UNIQUE,
    run_id        TEXT,
    root_run_id   TEXT,
    mode          TEXT NOT NULL,
    as_of         TEXT,
    stored_at     TEXT NOT NULL,
    available_at  TEXT
)""",
    "run": """
CREATE TABLE IF NOT EXISTS run (
    row_id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id              TEXT NOT NULL,
    root_run_id         TEXT NOT NULL,
    mode                TEXT NOT NULL,
    kind                TEXT NOT NULL,
    scheduled_for       TEXT NOT NULL,
    as_of               TEXT,
    started_at          TEXT,
    finished_at         TEXT,
    status              TEXT NOT NULL,
    reason              TEXT,
    attempt             INTEGER NOT NULL,
    session_id          TEXT,
    model               TEXT,
    claude_code_version TEXT,
    registry_stamp      TEXT,
    stored_at           TEXT NOT NULL
)""",
    "run_event": """
CREATE TABLE IF NOT EXISTS run_event (
    run_id       TEXT NOT NULL,
    seq          INTEGER NOT NULL,
    ts           TEXT NOT NULL,
    actor        TEXT NOT NULL,
    type         TEXT NOT NULL,
    payload_ref  TEXT,
    refs         TEXT NOT NULL DEFAULT '[]',
    data         TEXT NOT NULL DEFAULT '{}',
    prev_hash    TEXT,
    hash         TEXT NOT NULL,
    stored_at    TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
)""",
    "state": """
CREATE TABLE IF NOT EXISTS state (
    row_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL,
    key        TEXT NOT NULL,
    data       TEXT NOT NULL,
    stored_at  TEXT NOT NULL
)""",
}

_INDEXES = (
    "CREATE INDEX IF NOT EXISTS ix_observation_series_observed ON observation (name, side, observed_at)",
    "CREATE INDEX IF NOT EXISTS ix_observation_series_stored ON observation (name, side, stored_at)",
    "CREATE INDEX IF NOT EXISTS ix_observation_session ON observation (name, session_date)",
    "CREATE INDEX IF NOT EXISTS ix_news_first_stored ON news_item (first_stored_at)",
    "CREATE INDEX IF NOT EXISTS ix_news_fixed ON news_item (source_id, fixed_id)",
    "CREATE INDEX IF NOT EXISTS ix_record_type_stored ON record (record_type, stored_at)",
    "CREATE INDEX IF NOT EXISTS ix_record_root ON record (root_run_id)",
    "CREATE INDEX IF NOT EXISTS ix_fetch_feed_started ON fetch_log (feed_id, started_at)",
    "CREATE INDEX IF NOT EXISTS ix_run_run ON run (run_id)",
    "CREATE INDEX IF NOT EXISTS ix_run_as_of ON run (as_of)",
    "CREATE INDEX IF NOT EXISTS ix_state_kind_key ON state (kind, key)",
)

# Every PRIMARY KEY and UNIQUE column set, each of which must never repeat: a BEFORE INSERT trigger refuses a
# duplicate, so INSERT OR REPLACE can't delete the old row on ANY connection, whatever PRAGMA recursive_triggers says
# (review finding 5: without recursive_triggers, REPLACE deletes the conflicting row without firing the delete trigger).
_UNIQUE_KEYS: dict[str, tuple[tuple[str, ...], ...]] = {
    "fetch_log": (("fetch_id",),),
    "observation": (("observation_id",),),
    "news_item": (("item_id",), ("source_id", "fixed_id", "version")),
    "record": (("record_id",), ("seq",), ("hash",), ("prev_hash",)),
    "run": (("row_id",),),
    "run_event": (("run_id", "seq"),),
    "state": (("row_id",),),
}
_V1_UNIQUE_KEYS = {"fetch_log": ("fetch_id",), "observation": ("observation_id",), "news_item": ("item_id",),
                   "record": ("record_id",), "run_event": ("run_id", "seq")}
"""The key set each table's '<table>_no_replace' trigger used in schema version 1 (its name is kept)."""


def _no_replace_triggers(table: str) -> list[str]:
    out = []
    for keys in _UNIQUE_KEYS.get(table, ()):
        name = f"{table}_no_replace" if keys == _V1_UNIQUE_KEYS.get(table) else \
            f"{table}_no_replace_{'_'.join(keys)}"
        cond = " AND ".join(f"t.{k} = NEW.{k}" for k in keys)   # NULL never equals: a NULL key is not a duplicate
        out.append(f"CREATE TRIGGER IF NOT EXISTS {name} BEFORE INSERT ON {table} "
                   f"WHEN EXISTS (SELECT 1 FROM {table} t WHERE {cond}) "
                   f"BEGIN SELECT RAISE(ABORT, 'append-only: {table} (duplicate key)'); END")
    return out


def _append_only_triggers(table: str) -> list[str]:
    out = [
        f"CREATE TRIGGER IF NOT EXISTS {table}_no_update BEFORE UPDATE ON {table} "
        f"BEGIN SELECT RAISE(ABORT, 'append-only: {table}'); END",
        f"CREATE TRIGGER IF NOT EXISTS {table}_no_delete BEFORE DELETE ON {table} "
        f"BEGIN SELECT RAISE(ABORT, 'append-only: {table}'); END",
    ]
    return out + _no_replace_triggers(table)


_CHAIN_TRIGGERS = (
    # The one record chain: seq is the next number and prev_hash is the head's hash (NULL only for the first record).
    "CREATE TRIGGER IF NOT EXISTS record_chain_seq BEFORE INSERT ON record "
    "WHEN NEW.seq IS NOT (SELECT IFNULL(MAX(seq), 0) + 1 FROM record) "
    "BEGIN SELECT RAISE(ABORT, 'chain: seq must be the next number'); END",
    "CREATE TRIGGER IF NOT EXISTS record_chain_prev BEFORE INSERT ON record "
    "WHEN NEW.prev_hash IS NOT (SELECT hash FROM record ORDER BY seq DESC LIMIT 1) "
    "BEGIN SELECT RAISE(ABORT, 'chain: prev_hash must be the head hash'); END",
    # Each run's event log is its own chain.
    "CREATE TRIGGER IF NOT EXISTS run_event_chain_seq BEFORE INSERT ON run_event "
    "WHEN NEW.seq IS NOT (SELECT IFNULL(MAX(seq), 0) + 1 FROM run_event WHERE run_id = NEW.run_id) "
    "BEGIN SELECT RAISE(ABORT, 'run log: seq must be the next number'); END",
    "CREATE TRIGGER IF NOT EXISTS run_event_chain_prev BEFORE INSERT ON run_event "
    "WHEN NEW.prev_hash IS NOT (SELECT hash FROM run_event WHERE run_id = NEW.run_id ORDER BY seq DESC LIMIT 1) "
    "BEGIN SELECT RAISE(ABORT, 'run log: prev_hash must be the last event hash'); END",
)

# Forward-only migrations: MIGRATIONS[n] takes a database from user_version n to n + 1. New facts are new tables or
# new columns with defaults; old rows are never rewritten (DESIGN §3 Migrations).
# 1 → 2: a duplicate-key trigger on every PRIMARY KEY and UNIQUE column set (review finding 5); no row changes.
MIGRATIONS: dict[int, list[str]] = {1: [t for table in TABLES for t in _no_replace_triggers(table)]}


def ddl() -> list[str]:
    """CREATE TABLE / INDEX / TRIGGER statements for SCHEMA_VERSION, in order. Every table gets
    BEFORE UPDATE and BEFORE DELETE triggers that RAISE(ABORT, 'append-only: <table>')."""
    out = [_TABLE_DDL[t].strip() for t in TABLES]
    out += list(_INDEXES)
    for t in TABLES:
        out += _append_only_triggers(t)
    out += list(_CHAIN_TRIGGERS)
    return out


def user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _has_tables(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                        ).fetchone()[0] > 0


def create_schema(conn: sqlite3.Connection) -> None:
    """Create every table, index and trigger on an empty database and set PRAGMA user_version = SCHEMA_VERSION.
    Refuses (RuntimeError) a database whose user_version is set and different."""
    v = user_version(conn)
    if v not in (0, SCHEMA_VERSION):
        raise RuntimeError(f"database schema version {v} is not {SCHEMA_VERSION}; use migrate()")
    if v == 0 and _has_tables(conn):
        raise RuntimeError("database has tables but no schema version: refusing to touch it")
    _run_script(conn, ddl() + [f"PRAGMA user_version = {SCHEMA_VERSION}"])


def migrate(conn: sqlite3.Connection) -> int:
    """Apply forward-only migrations up to SCHEMA_VERSION and return the new user_version. Never rewrites old rows;
    new facts are new tables or columns with defaults (DESIGN §3 Migrations)."""
    v = user_version(conn)
    if v == 0:
        create_schema(conn)
        return user_version(conn)
    if v > SCHEMA_VERSION:
        raise RuntimeError(f"database schema version {v} is newer than this code ({SCHEMA_VERSION}): refusing")
    while v < SCHEMA_VERSION:
        steps = MIGRATIONS.get(v)
        if steps is None:
            raise RuntimeError(f"no migration from schema version {v}")
        _run_script(conn, list(steps) + [f"PRAGMA user_version = {v + 1}"])
        v = user_version(conn)
    return v


def _run_script(conn: sqlite3.Connection, statements: list[str]) -> None:
    """Run statements in one transaction (all or nothing)."""
    in_tx = conn.in_transaction
    if not in_tx:
        conn.execute("BEGIN IMMEDIATE")
    try:
        for s in statements:
            conn.execute(s)
    except BaseException:
        if not in_tx:
            conn.execute("ROLLBACK")
        raise
    if not in_tx:
        conn.execute("COMMIT")
