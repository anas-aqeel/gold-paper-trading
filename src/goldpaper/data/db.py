"""The store: append-only SQLite schema guarded by triggers, connections, the row mapper and the read repository.
Triggers abort UPDATE and DELETE, refuse a duplicate key (so INSERT OR REPLACE cannot delete) and check both chains."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from pathlib import Path
from typing import Any, Mapping, Sequence, TypeVar

from goldpaper.contracts import canonical_bytes
from goldpaper.types import (FetchLog, NewsItem, Observation, RecordId, Run, RunEvent, RunMode, RunRef, StoredRecord,
                             UtcStr, from_plain, to_dict)

T = TypeVar("T")
BUSY_TIMEOUT_MS = 30_000
NEWS_USED_STATUSES = ("decided", "no_decision_agent")   # runs that use up news; a failed run leaves it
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
_UNIQUE_KEYS = {"fetch_log": (("fetch_id",),), "observation": (("observation_id",),),
                "news_item": (("item_id",), ("source_id", "fixed_id", "version")),
                "record": (("record_id",), ("seq",), ("hash",), ("prev_hash",)),
                "run": (("row_id",),), "run_event": (("run_id", "seq"),), "state": (("row_id",),)}
_CHAIN_TRIGGERS = (
    "record_chain_seq BEFORE INSERT ON record WHEN NEW.seq IS NOT (SELECT IFNULL(MAX(seq), 0) + 1 FROM record) "
    "BEGIN SELECT RAISE(ABORT, 'chain: seq must be the next number'); END",
    "record_chain_prev BEFORE INSERT ON record WHEN NEW.prev_hash IS NOT "
    "(SELECT hash FROM record ORDER BY seq DESC LIMIT 1) BEGIN SELECT RAISE(ABORT, 'chain: prev_hash must be the head "
    "hash'); END",
    "run_event_chain_seq BEFORE INSERT ON run_event WHEN NEW.seq IS NOT (SELECT IFNULL(MAX(seq), 0) + 1 FROM run_event "
    "WHERE run_id = NEW.run_id) BEGIN SELECT RAISE(ABORT, 'run log: seq must be the next number'); END",
    "run_event_chain_prev BEFORE INSERT ON run_event WHEN NEW.prev_hash IS NOT (SELECT hash FROM run_event WHERE "
    "run_id = NEW.run_id ORDER BY seq DESC LIMIT 1) BEGIN SELECT RAISE(ABORT, 'run log: prev_hash must be the last "
    "event hash'); END",
)


def ddl() -> list[str]:
    out = [f"CREATE TABLE IF NOT EXISTS {t} ({_COLUMNS[t]})" for t in TABLES]
    out += [f"CREATE INDEX IF NOT EXISTS ix_{n} ON {i}" for n, i in enumerate(_INDEXES)]
    for t in TABLES:
        out += [f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t} "
                f"BEGIN SELECT RAISE(ABORT, 'append-only: {t}'); END" for op in ("UPDATE", "DELETE")]
        out += [f"CREATE TRIGGER IF NOT EXISTS {t}_no_replace_{'_'.join(keys)} BEFORE INSERT ON {t} "
                f"WHEN EXISTS (SELECT 1 FROM {t} x WHERE {' AND '.join(f'x.{k} = NEW.{k}' for k in keys)}) "
                f"BEGIN SELECT RAISE(ABORT, 'append-only: {t} (duplicate key)'); END" for keys in _UNIQUE_KEYS[t]]
    return out + [f"CREATE TRIGGER IF NOT EXISTS {t}" for t in _CHAIN_TRIGGERS]


def migrate(conn: sqlite3.Connection) -> int:
    """Create the schema in an empty database; refuse one with tables but no version, or another version."""
    v = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if v == 0:
        if conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                        ).fetchone()[0]:
            raise RuntimeError("database has tables but no schema version: refusing to touch it")
        conn.execute("BEGIN IMMEDIATE")
        try:
            for s in ddl() + [f"PRAGMA user_version = {SCHEMA_VERSION}"]:
                conn.execute(s)
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
    elif v != SCHEMA_VERSION:
        raise RuntimeError(f"database schema version {v} is not this code's ({SCHEMA_VERSION}): refusing")
    return SCHEMA_VERSION


def connect_rw(path: Path) -> sqlite3.Connection:
    """The writer's connection: WAL, synchronous FULL, autocommit, recursive_triggers; creates the schema."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=BUSY_TIMEOUT_MS / 1000, check_same_thread=False)
    if str(conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]).lower() != "wal":
        conn.close()
        raise RuntimeError(f"could not switch {path} to WAL")
    for pragma in ("synchronous = FULL", "foreign_keys = ON", "recursive_triggers = ON"):
        conn.execute(f"PRAGMA {pragma}")
    migrate(conn)
    return conn


def connect_ro(path: Path) -> sqlite3.Connection:
    if not Path(path).is_file():
        raise FileNotFoundError(f"no store at {path}")
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, isolation_level=None,
                           timeout=BUSY_TIMEOUT_MS / 1000, check_same_thread=False)
    conn.execute("PRAGMA query_only = ON")
    return conn


def to_row(obj: Any) -> dict[str, Any]:
    """Column → SQL value: bools as 0/1, structures as canonical JSON, a StoredRecord's run as three columns."""
    row = {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)}
    if isinstance(obj, StoredRecord):
        run = row.pop("run")
        row.update(run_id=run and run.run_id, root_run_id=run and run.root_run_id, mode=run.mode if run else "live")
    return {k: int(v) if isinstance(v, bool) else v if v is None or isinstance(v, (str, int, float))
            else canonical_bytes(to_dict(v)).decode("utf-8") for k, v in row.items()}


def record_from_row(row: Mapping[str, Any]) -> StoredRecord:
    run = None if (row["run_id"], row["root_run_id"], row["mode"]) == (None, None, "live") else \
        RunRef(run_id=row["run_id"], root_run_id=row["root_run_id"], mode=row["mode"])
    return from_plain(StoredRecord, {**dict(row), "run": run})


def insert(conn: sqlite3.Connection, table: str, obj: Any, **extra: Any) -> None:
    row = {**to_row(obj), **extra}
    conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))


def read_article(articles_dir: Path, text_ref: str | None) -> str | None:
    """The stored article text; None when there is none, it was pruned, or text_ref leaves articles_dir."""
    root = Path(articles_dir).resolve()
    p = (root / (text_ref or "")).resolve()
    return p.read_bytes().decode("utf-8") if text_ref and p.is_relative_to(root) and p.is_file() else None


_LATEST_NEWS = ("SELECT n.* FROM news_item n WHERE n.mode = ? AND n.stored_at <= ? AND n.version = "
                "(SELECT MAX(m.version) FROM news_item m WHERE m.source_id = n.source_id AND m.fixed_id = n.fixed_id "
                "AND m.mode = n.mode AND m.stored_at <= ?)")
_LATEST_RUN = "r.row_id = (SELECT MAX(x.row_id) FROM run x WHERE x.run_id = r.run_id)"


class SqliteStoreReader:
    """The read repository; it applies no time gate itself, only the filters the knowledge layer's gate uses."""

    def __init__(self, conn: sqlite3.Connection, *, articles_dir: Path | None = None):
        self.conn = conn
        self.articles_dir = Path(articles_dir) if articles_dir else None

    def _rows(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        cur = self.conn.cursor()
        cur.row_factory = sqlite3.Row
        return cur.execute(sql, tuple(params)).fetchall()

    def select(self, cls: type[T], table: str, conds: Sequence[tuple[str, Any]], order: str,
               limit: int | None = None) -> list[T]:
        """Rows where every (clause, value) holds; a None value drops its clause, a tuple fills several '?'."""
        conds = [(c, v) for c, v in conds if v is not None]
        params = [x for _, v in conds for x in (v if isinstance(v, tuple) else (v,))]
        sql = f"SELECT * FROM {table} WHERE {' AND '.join(c for c, _ in conds) or '1'} ORDER BY {order}"
        rows = self._rows(sql + (f" LIMIT {int(limit)}" if limit else ""), params)
        return [record_from_row(r) if cls is StoredRecord else from_plain(cls, r) for r in rows]

    def _one(self, cls: type[T], table: str, conds: Sequence[tuple[str, Any]], order: str) -> T | None:
        return next(iter(self.select(cls, table, conds, order, 1)), None)

    def latest_observation(self, name: str, side: str, *, stored_by: UtcStr | None = None,
                           observed_by: UtcStr | None = None, observed_from: UtcStr | None = None,
                           mode: RunMode = "live", usable: bool = False, other_source: str | None = None,
                           session_date: str | None = None) -> Observation | None:
        """reference.latest_observation; usable: not suspect; other_source: from another source."""
        return self._one(Observation, "observation", [
            ("name = ?", name), ("side = ?", side), ("mode = ?", mode), ("stored_at <= ?", stored_by),
            ("observed_at <= ?", observed_by), ("observed_at >= ?", observed_from),
            ("status != ?", "suspect" if usable else None), ("source_id != ?", other_source),
            ("session_date = ?", session_date)], "observed_at DESC, stored_at DESC, observation_id DESC")

    def observations(self, name: str, side: str, *, observed_from: UtcStr | None = None,
                     observed_to: UtcStr | None = None, stored_by: UtcStr | None = None,
                     mode: RunMode = "live") -> list[Observation]:
        return self.select(Observation, "observation", [
            ("name = ?", name), ("side = ?", side), ("mode = ?", mode), ("observed_at >= ?", observed_from),
            ("observed_at <= ?", observed_to), ("stored_at <= ?", stored_by)],
            "observed_at, stored_at, observation_id")

    def news_first_stored_between(self, after: UtcStr | None, until: UtcStr, *, mode: RunMode = "live"
                                  ) -> list[NewsItem]:
        """The latest version (stored by `until`) of every item first stored in (after, until], newest first."""
        sql = _LATEST_NEWS + " AND n.first_stored_at <= ?" + (" AND n.first_stored_at > ?" if after else "")
        rows = self._rows(sql + " ORDER BY n.first_stored_at DESC, n.item_id DESC",
                          [mode, until, until, until] + ([after] if after else []))
        return [from_plain(NewsItem, r) for r in rows]

    def news_item(self, item_id: RecordId) -> NewsItem | None:
        return self._one(NewsItem, "news_item", [("item_id = ?", item_id)], "item_id")

    def news_versions(self, source_id: str, fixed_id: str) -> list[NewsItem]:
        return self.select(NewsItem, "news_item", [("source_id = ?", source_id), ("fixed_id = ?", fixed_id)],
                           "version")

    def news_search(self, query: str | None, *, stored_by: UtcStr, since: UtcStr | None = None,
                    limit: int = 20) -> list[NewsItem]:
        """Items first stored since `since` whose title (or stored text) holds every word of `query`, newest first."""
        sql = _LATEST_NEWS + (" AND n.first_stored_at >= ?" if since else "")
        rows = self._rows(sql + " ORDER BY n.first_stored_at DESC, n.item_id DESC",
                          ["live", stored_by, stored_by] + ([since] if since else []))
        words, out = (query or "").lower().split(), []
        for item in (from_plain(NewsItem, r) for r in rows):
            hay = item.title.lower()
            if self.articles_dir and not all(w in hay for w in words):
                hay += " " + (read_article(self.articles_dir, item.text_ref) or "").lower()
            if all(w in hay for w in words):
                out.append(item)
            if len(out) >= limit:
                break
        return out

    def last_good_fetch(self, feed_id: str) -> FetchLog | None:
        return self._one(FetchLog, "fetch_log", [("feed_id = ?", feed_id),
                                                 ("outcome IN (?, ?)", ("ok", "not_modified"))],
                         "started_at DESC, stored_at DESC, fetch_id DESC")

    def fetch_logs(self, *, feed_id: str | None = None, since: UtcStr | None = None,
                   until: UtcStr | None = None) -> list[FetchLog]:
        return self.select(FetchLog, "fetch_log", [("feed_id = ?", feed_id), ("started_at >= ?", since),
                                                   ("started_at <= ?", until)], "started_at, stored_at, fetch_id")

    def record(self, record_id: RecordId) -> StoredRecord | None:
        return self._one(StoredRecord, "record", [("record_id = ?", record_id)], "seq")

    def records(self, record_type: str, *, stored_by: UtcStr | None = None, root_run_id: RecordId | None = None,
                where: Mapping[str, Any] | None = None) -> list[StoredRecord]:
        """Records of one type in seq order; where: equality on top-level body fields."""
        out = self.select(StoredRecord, "record", [("record_type = ?", record_type), ("stored_at <= ?", stored_by),
                                                   ("root_run_id = ?", root_run_id)], "seq")
        return [r for r in out if all(k in r.body and r.body[k] == v for k, v in (where or {}).items())]

    def chain(self, after_seq: int = 0) -> list[StoredRecord]:
        return self.select(StoredRecord, "record", [("seq > ?", after_seq)], "seq")

    def chain_head(self) -> StoredRecord | None:
        return self._one(StoredRecord, "record", [], "seq DESC")

    def run(self, run_id: RecordId) -> Run | None:
        return self._one(Run, "run", [("run_id = ?", run_id)], "row_id DESC")

    def runs(self, *, kind: str | None = None, since: UtcStr | None = None) -> list[Run]:
        """The latest row of every run in scheduled_for order."""
        return self.select(Run, "run r", [(_LATEST_RUN, ()), ("r.kind = ?", kind), ("r.scheduled_for >= ?", since)],
                           "r.scheduled_for, r.row_id")

    def run_events(self, run_id: RecordId) -> list[RunEvent]:
        return self.select(RunEvent, "run_event", [("run_id = ?", run_id)], "seq")

    def last_shown_cutoff(self, before: UtcStr) -> UtcStr | None:
        """as_of of the latest run before `before` that showed its brief and gave its own answer; None → first run."""
        rows = self._rows(f"SELECT MAX(r.as_of) FROM run r WHERE {_LATEST_RUN} AND r.as_of < ? AND r.status IN (?, ?)"
                          " AND EXISTS (SELECT 1 FROM run_event e WHERE e.run_id = r.run_id AND e.type = "
                          "'session_start')", (before, *NEWS_USED_STATUSES))
        return rows[0][0]

    def state(self, kind: str, key: str) -> Mapping[str, Any] | None:
        return self.state_as_of(kind, key, None)

    def state_as_of(self, kind: str, key: str, stored_by: UtcStr | None) -> Mapping[str, Any] | None:
        """The latest state row of (kind, key) stored by stored_by (None: ever)."""
        rows = self._rows("SELECT data FROM state WHERE kind = ? AND key = ? AND (? IS NULL OR stored_at <= ?) "
                          "ORDER BY row_id DESC LIMIT 1", (kind, key, stored_by, stored_by))
        return json.loads(rows[0]["data"]) if rows else None

    def states(self, kind: str) -> dict[str, Mapping[str, Any]]:
        rows = self._rows("SELECT s.key, s.data FROM state s WHERE s.kind = ? AND s.row_id = (SELECT MAX(t.row_id) "
                          "FROM state t WHERE t.kind = s.kind AND t.key = s.key) ORDER BY s.key", (kind,))
        return {r["key"]: json.loads(r["data"]) for r in rows}
