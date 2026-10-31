"""The store's SQLite schema (PHASE1 Store): append-only tables guarded by triggers, forward-only migrations.

One table per row type in goldpaper.types; JSON columns hold canonical bytes. The single writer is the security
control; the triggers stop bugs and other connections (the sqlite3 shell, a restore tool):
- BEFORE UPDATE / BEFORE DELETE abort with 'append-only: <table>';
- BEFORE INSERT refuses a duplicate of every PRIMARY KEY and UNIQUE column set, so INSERT OR REPLACE can't delete a row
  behind the triggers' back, whatever PRAGMA recursive_triggers says;
- the record chain is checked on insert: seq = last seq + 1 and prev_hash = the head's hash (NULL only for the first);
  each run's events likewise.
"""

from __future__ import annotations

import sqlite3

SCHEMA_VERSION = 1
TABLES = ("fetch_log", "observation", "news_item", "record", "run", "run_event", "state")

_COLUMNS = {
    "fetch_log": """fetch_id TEXT PRIMARY KEY, feed_id TEXT NOT NULL, source_id TEXT NOT NULL, collector TEXT NOT NULL,
        url TEXT, started_at TEXT NOT NULL, finished_at TEXT NOT NULL, outcome TEXT NOT NULL, http_status INTEGER,
        etag TEXT, last_modified TEXT, bytes INTEGER, content_sha256 TEXT, problem TEXT,
        late INTEGER NOT NULL DEFAULT 0, items_new INTEGER NOT NULL DEFAULT 0, items_updated INTEGER NOT NULL DEFAULT 0,
        items_skipped INTEGER NOT NULL DEFAULT 0, stored_at TEXT NOT NULL""",
    "observation": """observation_id TEXT PRIMARY KEY, asset TEXT, name TEXT NOT NULL, side TEXT NOT NULL,
        value TEXT NOT NULL, unit TEXT NOT NULL, source_id TEXT NOT NULL, source_tool TEXT NOT NULL, source_ts TEXT,
        observed_at TEXT NOT NULL, fetched_at TEXT NOT NULL, available_at TEXT NOT NULL, stored_at TEXT NOT NULL,
        status TEXT NOT NULL, flags TEXT NOT NULL DEFAULT '[]', reason TEXT, session_date TEXT, fetch_id TEXT,
        raw_sha256 TEXT, mode TEXT NOT NULL, extra TEXT NOT NULL DEFAULT '{}', schema_version TEXT NOT NULL""",
    "news_item": """item_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, feed_id TEXT NOT NULL, fixed_id TEXT NOT NULL,
        version INTEGER NOT NULL, fingerprint TEXT NOT NULL, title TEXT NOT NULL, url TEXT, published_at TEXT,
        modified_at TEXT, fetched_at TEXT NOT NULL, available_at TEXT NOT NULL, first_stored_at TEXT NOT NULL,
        stored_at TEXT NOT NULL, language TEXT NOT NULL, text_ref TEXT, text_sha256 TEXT,
        categories TEXT NOT NULL DEFAULT '[]', keywords_version TEXT, is_old INTEGER NOT NULL DEFAULT 0,
        late INTEGER NOT NULL DEFAULT 0, fetch_id TEXT, mode TEXT NOT NULL, kind TEXT NOT NULL,
        schema_version TEXT NOT NULL, UNIQUE (source_id, fixed_id, version)""",
    "record": """seq INTEGER PRIMARY KEY, record_type TEXT NOT NULL, record_id TEXT NOT NULL UNIQUE, body TEXT NOT NULL,
        content_hash TEXT NOT NULL, prev_hash TEXT UNIQUE, hash TEXT NOT NULL UNIQUE, run_id TEXT, root_run_id TEXT,
        mode TEXT NOT NULL, as_of TEXT, stored_at TEXT NOT NULL, available_at TEXT""",
    "run": """row_id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, root_run_id TEXT NOT NULL,
        mode TEXT NOT NULL, kind TEXT NOT NULL, scheduled_for TEXT NOT NULL, as_of TEXT, started_at TEXT,
        finished_at TEXT, status TEXT NOT NULL, reason TEXT, attempt INTEGER NOT NULL, session_id TEXT, model TEXT,
        claude_code_version TEXT, registry_stamp TEXT, stored_at TEXT NOT NULL""",
    "run_event": """run_id TEXT NOT NULL, seq INTEGER NOT NULL, ts TEXT NOT NULL, actor TEXT NOT NULL,
        type TEXT NOT NULL, payload_ref TEXT, refs TEXT NOT NULL DEFAULT '[]', data TEXT NOT NULL DEFAULT '{}',
        prev_hash TEXT, hash TEXT NOT NULL, stored_at TEXT NOT NULL, PRIMARY KEY (run_id, seq)""",
    "state": """row_id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, key TEXT NOT NULL, data TEXT NOT NULL,
        stored_at TEXT NOT NULL""",
}

_INDEXES = ("observation (name, side, observed_at)", "observation (name, side, stored_at)",
            "observation (name, session_date)", "news_item (first_stored_at)", "news_item (source_id, fixed_id)",
            "record (record_type, stored_at)", "record (root_run_id)", "fetch_log (feed_id, started_at)",
            "run (run_id)", "run (as_of)", "state (kind, key)")

_UNIQUE_KEYS = {
    "fetch_log": (("fetch_id",),), "observation": (("observation_id",),),
    "news_item": (("item_id",), ("source_id", "fixed_id", "version")),
    "record": (("record_id",), ("seq",), ("hash",), ("prev_hash",)),
    "run": (("row_id",),), "run_event": (("run_id", "seq"),), "state": (("row_id",),),
}

_CHAIN_TRIGGERS = (
    "record_chain_seq BEFORE INSERT ON record WHEN NEW.seq IS NOT (SELECT IFNULL(MAX(seq), 0) + 1 FROM record) "
    "BEGIN SELECT RAISE(ABORT, 'chain: seq must be the next number'); END",
    "record_chain_prev BEFORE INSERT ON record WHEN NEW.prev_hash IS NOT "
    "(SELECT hash FROM record ORDER BY seq DESC LIMIT 1) "
    "BEGIN SELECT RAISE(ABORT, 'chain: prev_hash must be the head hash'); END",
    "run_event_chain_seq BEFORE INSERT ON run_event WHEN NEW.seq IS NOT "
    "(SELECT IFNULL(MAX(seq), 0) + 1 FROM run_event WHERE run_id = NEW.run_id) "
    "BEGIN SELECT RAISE(ABORT, 'run log: seq must be the next number'); END",
    "run_event_chain_prev BEFORE INSERT ON run_event WHEN NEW.prev_hash IS NOT "
    "(SELECT hash FROM run_event WHERE run_id = NEW.run_id ORDER BY seq DESC LIMIT 1) "
    "BEGIN SELECT RAISE(ABORT, 'run log: prev_hash must be the last event hash'); END",
)

MIGRATIONS: dict[int, list[str]] = {}
"""MIGRATIONS[n] takes a store from user_version n to n + 1: new tables or columns with defaults, never a rewrite."""


def ddl() -> list[str]:
    """Every CREATE TABLE / INDEX / TRIGGER statement of SCHEMA_VERSION, in order."""
    out = [f"CREATE TABLE IF NOT EXISTS {t} ({_COLUMNS[t]})" for t in TABLES]
    out += [f"CREATE INDEX IF NOT EXISTS ix_{n} ON {i}" for n, i in enumerate(_INDEXES)]
    for t in TABLES:
        out += [f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t} "
                f"BEGIN SELECT RAISE(ABORT, 'append-only: {t}'); END" for op in ("UPDATE", "DELETE")]
        for keys in _UNIQUE_KEYS[t]:   # NULL never equals: a NULL key is not a duplicate
            out.append(f"CREATE TRIGGER IF NOT EXISTS {t}_no_replace_{'_'.join(keys)} BEFORE INSERT ON {t} "
                       f"WHEN EXISTS (SELECT 1 FROM {t} x WHERE {' AND '.join(f'x.{k} = NEW.{k}' for k in keys)}) "
                       f"BEGIN SELECT RAISE(ABORT, 'append-only: {t} (duplicate key)'); END")
    return out + [f"CREATE TRIGGER IF NOT EXISTS {t}" for t in _CHAIN_TRIGGERS]


def user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def migrate(conn: sqlite3.Connection) -> int:
    """Create the schema on an empty database, or apply MIGRATIONS up to SCHEMA_VERSION; returns the version. Refuses a
    newer store, and a database with tables but no version."""
    v = user_version(conn)
    if v == 0:
        if conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                        ).fetchone()[0]:
            raise RuntimeError("database has tables but no schema version: refusing to touch it")
        _run_script(conn, ddl() + [f"PRAGMA user_version = {SCHEMA_VERSION}"])
        return SCHEMA_VERSION
    if v > SCHEMA_VERSION:
        raise RuntimeError(f"database schema version {v} is newer than this code ({SCHEMA_VERSION}): refusing")
    for n in range(v, SCHEMA_VERSION):
        _run_script(conn, MIGRATIONS[n] + [f"PRAGMA user_version = {n + 1}"])
    return user_version(conn)


def _run_script(conn: sqlite3.Connection, statements: list[str]) -> None:
    """Run statements in one transaction (all or nothing)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        for s in statements:
            conn.execute(s)
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
