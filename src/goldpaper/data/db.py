"""Store connections, the row mapper and the read repository (PHASE1 Store: one writer, everything else only reads).
The reader applies no time gate itself; it offers the filters that make the knowledge layer's gate cheap."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from pathlib import Path
from typing import Any, Mapping, Sequence, TypeVar

from goldpaper.contracts import canonical_bytes
from goldpaper.data import store_schema
from goldpaper.types import (FetchLog, NewsItem, Observation, Problem, RecordId, RegistryStamp, Run, RunEvent, RunMode,
                             RunRef, StoredRecord, UtcStr, to_dict)

T = TypeVar("T")
BUSY_TIMEOUT_MS = 30_000
NEWS_USED_STATUSES = ("decided", "no_decision_agent")
"""Run statuses that use up news: the session saw the brief and gave its own answer (a failed run leaves it)."""
_NESTED = {"Problem": Problem, "RegistryStamp": RegistryStamp, "RunRef": RunRef}


def connect_rw(path: Path) -> sqlite3.Connection:
    """The writer's connection: WAL, synchronous FULL, autocommit (the writer opens every BEGIN IMMEDIATE itself),
    recursive_triggers on; creates or migrates the schema."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=BUSY_TIMEOUT_MS / 1000, check_same_thread=False)
    if str(conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]).lower() != "wal":
        conn.close()
        raise RuntimeError(f"could not switch {path} to WAL")
    for pragma in ("synchronous = FULL", "foreign_keys = ON", "recursive_triggers = ON"):
        conn.execute(f"PRAGMA {pragma}")
    store_schema.migrate(conn)
    return conn


def connect_ro(path: Path) -> sqlite3.Connection:
    """A read-only connection (URI mode=ro, query_only). Writes raise sqlite3.OperationalError."""
    if not Path(path).is_file():
        raise FileNotFoundError(f"no store at {path}")
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, isolation_level=None,
                           timeout=BUSY_TIMEOUT_MS / 1000, check_same_thread=False)
    conn.execute("PRAGMA query_only = ON")
    return conn


# ------------------------------------------------------------------ dataclass ↔ row and wire form

def to_row(obj: Any) -> dict[str, Any]:
    """A row dataclass as column → SQL value: bools as 0/1, tuples, mappings and nested dataclasses as canonical JSON;
    a StoredRecord's run as run_id, root_run_id and mode."""
    row = {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)}
    if isinstance(obj, StoredRecord):
        run = row.pop("run")
        row.update(run_id=run and run.run_id, root_run_id=run and run.root_run_id, mode=run.mode if run else "live")
    return {k: int(v) if isinstance(v, bool) else v if v is None or isinstance(v, (str, int, float))
            else canonical_bytes(to_dict(v)).decode("utf-8") for k, v in row.items()}


def from_plain(cls: type[T], data: Mapping[str, Any]) -> T:
    """A dataclass from a store row or its JSON wire form: JSON text columns parsed, tuples, bools and nested
    dataclasses (Problem, RegistryStamp, RunRef) rebuilt, unknown keys ignored."""
    out = {}
    for f in dataclasses.fields(cls):  # type: ignore[arg-type]
        if f.name not in data.keys():
            continue
        v, tp = data[f.name], str(f.type)
        if isinstance(v, str) and tp.startswith(("tuple", "Mapping", *_NESTED)):
            v = json.loads(v)
        if v is not None and tp.startswith("tuple"):
            v = tuple(v)
        elif v is not None and tp.startswith("bool"):
            v = bool(v)
        elif isinstance(v, Mapping) and tp.split(" ")[0] in _NESTED:
            v = from_plain(_NESTED[tp.split(" ")[0]], v)
        out[f.name] = v
    return cls(**out)


def record_from_row(row: Mapping[str, Any]) -> StoredRecord:
    run = None if (row["run_id"], row["root_run_id"], row["mode"]) == (None, None, "live") else \
        RunRef(run_id=row["run_id"], root_run_id=row["root_run_id"], mode=row["mode"])
    return from_plain(StoredRecord, {**dict(row), "run": run})


def insert(conn: sqlite3.Connection, table: str, obj: Any, **extra: Any) -> None:
    row = {**to_row(obj), **extra}
    conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))


def read_article(articles_dir: Path, text_ref: str | None) -> str | None:
    """The stored article text (kept 90 days, Q6), or None when there is none, it was pruned, or text_ref leaves
    articles_dir."""
    root = Path(articles_dir).resolve()
    p = (root / (text_ref or "")).resolve()
    return p.read_bytes().decode("utf-8") if text_ref and p.is_relative_to(root) and p.is_file() else None


# ------------------------------------------------------------------ the read repository

_LATEST_NEWS = ("SELECT n.* FROM news_item n WHERE n.mode = ? AND n.stored_at <= ? AND n.version = "
                "(SELECT MAX(m.version) FROM news_item m WHERE m.source_id = n.source_id AND m.fixed_id = n.fixed_id "
                "AND m.mode = n.mode AND m.stored_at <= ?)")
_LATEST_RUN = "r.row_id = (SELECT MAX(x.row_id) FROM run x WHERE x.run_id = r.run_id)"


class SqliteStoreReader:
    """The read repository every layer uses, over a read-only (or the writer's) connection. articles_dir lets
    news_search also match the stored article text."""

    def __init__(self, conn: sqlite3.Connection, *, articles_dir: Path | None = None):
        self.conn = conn
        self.articles_dir = Path(articles_dir) if articles_dir else None

    def _rows(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        cur = self.conn.cursor()
        cur.row_factory = sqlite3.Row
        return cur.execute(sql, tuple(params)).fetchall()

    def select(self, cls: type[T], table: str, conds: Sequence[tuple[str, Any]], order: str,
               limit: int | None = None) -> list[T]:
        """Rows of `table` as `cls`, where every (clause, value) holds; a None value drops its clause, a tuple value
        fills several '?'."""
        conds = [(c, v) for c, v in conds if v is not None]
        params = [x for _, v in conds for x in (v if isinstance(v, tuple) else (v,))]
        sql = f"SELECT * FROM {table} WHERE {' AND '.join(c for c, _ in conds) or '1'} ORDER BY {order}"
        rows = self._rows(sql + (f" LIMIT {int(limit)}" if limit else ""), params)
        return [record_from_row(r) if cls is StoredRecord else from_plain(cls, r) for r in rows]

    def _one(self, cls: type[T], table: str, conds: Sequence[tuple[str, Any]], order: str) -> T | None:
        return next(iter(self.select(cls, table, conds, order, 1)), None)

    # --- prices
    def latest_observation(self, name: str, side: str, *, stored_by: UtcStr | None = None,
                           observed_by: UtcStr | None = None, observed_from: UtcStr | None = None,
                           mode: RunMode = "live", usable: bool = False, other_source: str | None = None,
                           session_date: str | None = None) -> Observation | None:
        """The latest row of (name, side) by (observed_at, stored_at, observation_id) within the bounds
        (reference.latest_observation). usable: not suspect; other_source: from another source."""
        return self._one(Observation, "observation", [
            ("name = ?", name), ("side = ?", side), ("mode = ?", mode), ("stored_at <= ?", stored_by),
            ("observed_at <= ?", observed_by), ("observed_at >= ?", observed_from),
            ("status != ?", "suspect" if usable else None), ("source_id != ?", other_source),
            ("session_date = ?", session_date)], "observed_at DESC, stored_at DESC, observation_id DESC")

    def observations(self, name: str, side: str, *, observed_from: UtcStr | None = None,
                     observed_to: UtcStr | None = None, stored_by: UtcStr | None = None,
                     mode: RunMode = "live") -> list[Observation]:
        """Rows of (name, side) in observed_at order (then stored_at), within the bounds (inclusive)."""
        return self.select(Observation, "observation", [
            ("name = ?", name), ("side = ?", side), ("mode = ?", mode), ("observed_at >= ?", observed_from),
            ("observed_at <= ?", observed_to), ("stored_at <= ?", stored_by)],
            "observed_at, stored_at, observation_id")

    # --- news
    def news_first_stored_between(self, after: UtcStr | None, until: UtcStr, *,
                                  categories: Sequence[str] | None = None, mode: RunMode = "live") -> list[NewsItem]:
        """The latest version (stored by `until`) of every item first stored in (after, until], newest first (PHASE1:
        "new since the last shown cutoff"); categories keeps items tagged with one of them or a child."""
        sql = _LATEST_NEWS + " AND n.first_stored_at <= ?" + (" AND n.first_stored_at > ?" if after else "")
        rows = self._rows(sql + " ORDER BY n.first_stored_at DESC, n.item_id DESC",
                          [mode, until, until, until] + ([after] if after else []))
        items = [from_plain(NewsItem, r) for r in rows]
        return [i for i in items if not categories or any(c == w or c.startswith(w + ".")
                                                          for c in i.categories for w in categories)]

    def news_item(self, item_id: RecordId) -> NewsItem | None:
        return self._one(NewsItem, "news_item", [("item_id = ?", item_id)], "item_id")

    def news_versions(self, source_id: str, fixed_id: str) -> list[NewsItem]:
        """Every stored version of one item, oldest first."""
        return self.select(NewsItem, "news_item", [("source_id = ?", source_id), ("fixed_id = ?", fixed_id)],
                           "version")

    def news_search(self, query: str | None, *, stored_by: UtcStr, since: UtcStr | None = None,
                    limit: int = 20) -> list[NewsItem]:
        """Older stored items on request (PHASE1 Readers): the latest version stored by stored_by of items first stored
        since `since`, newest first, whose title (or stored text) holds every word of `query`."""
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

    # --- fetches
    def last_good_fetch(self, feed_id: str) -> FetchLog | None:
        """The latest fetch with outcome 'ok' or 'not_modified' (APP and GDELT ask from it minus 30 min)."""
        return self._one(FetchLog, "fetch_log", [("feed_id = ?", feed_id),
                                                 ("outcome IN (?, ?)", ("ok", "not_modified"))],
                         "started_at DESC, stored_at DESC, fetch_id DESC")

    def fetch_logs(self, *, feed_id: str | None = None, since: UtcStr | None = None,
                   until: UtcStr | None = None) -> list[FetchLog]:
        return self.select(FetchLog, "fetch_log", [("feed_id = ?", feed_id), ("started_at >= ?", since),
                                                   ("started_at <= ?", until)], "started_at, stored_at, fetch_id")

    # --- records (the chain)
    def record(self, record_id: RecordId) -> StoredRecord | None:
        return self._one(StoredRecord, "record", [("record_id = ?", record_id)], "seq")

    def records(self, record_type: str, *, stored_by: UtcStr | None = None, root_run_id: RecordId | None = None,
                where: Mapping[str, Any] | None = None) -> list[StoredRecord]:
        """Records of one type in seq order. where: equality on top-level body fields, e.g. {'call': 'BUY'}."""
        out = self.select(StoredRecord, "record", [("record_type = ?", record_type), ("stored_at <= ?", stored_by),
                                                   ("root_run_id = ?", root_run_id)], "seq")
        return [r for r in out if all(k in r.body and r.body[k] == v for k, v in (where or {}).items())]

    def chain(self, after_seq: int = 0) -> list[StoredRecord]:
        """Every record after after_seq in seq order (verify_chain, backups)."""
        return self.select(StoredRecord, "record", [("seq > ?", after_seq)], "seq")

    def chain_head(self) -> StoredRecord | None:
        return self._one(StoredRecord, "record", [], "seq DESC")

    # --- runs and the run log
    def run(self, run_id: RecordId) -> Run | None:
        """The latest state row of a run."""
        return self._one(Run, "run", [("run_id = ?", run_id)], "row_id DESC")

    def runs(self, *, kind: str | None = None, since: UtcStr | None = None) -> list[Run]:
        """The latest state row of every run in scheduled_for order; since: scheduled_for ≥ since."""
        return self.select(Run, "run r", [(_LATEST_RUN, ()), ("r.kind = ?", kind), ("r.scheduled_for >= ?", since)],
                           "r.scheduled_for, r.row_id")

    def run_events(self, run_id: RecordId) -> list[RunEvent]:
        return self.select(RunEvent, "run_event", [("run_id = ?", run_id)], "seq")

    def last_shown_cutoff(self, before: UtcStr) -> UtcStr | None:
        """The as_of of the latest run before `before` whose brief was shown (a 'session_start' event) and that ended
        with the session's own answer (NEWS_USED_STATUSES). None → the first run (last 24 h)."""
        rows = self._rows(f"SELECT MAX(r.as_of) FROM run r WHERE {_LATEST_RUN} AND r.as_of < ? AND r.status IN (?, ?)"
                          " AND EXISTS (SELECT 1 FROM run_event e WHERE e.run_id = r.run_id AND e.type = "
                          "'session_start')", (before, *NEWS_USED_STATUSES))
        return rows[0][0]

    # --- operational state (the latest row wins)
    def state(self, kind: str, key: str) -> Mapping[str, Any] | None:
        return self.state_as_of(kind, key, None)

    def state_as_of(self, kind: str, key: str, stored_by: UtcStr | None) -> Mapping[str, Any] | None:
        """The latest state row of (kind, key) stored at or before stored_by (the time gate for state)."""
        rows = self._rows("SELECT data FROM state WHERE kind = ? AND key = ? AND (? IS NULL OR stored_at <= ?) "
                          "ORDER BY row_id DESC LIMIT 1", (kind, key, stored_by, stored_by))
        return json.loads(rows[0]["data"]) if rows else None

    def states(self, kind: str) -> dict[str, Mapping[str, Any]]:
        rows = self._rows("SELECT s.key, s.data FROM state s WHERE s.kind = ? AND s.row_id = (SELECT MAX(t.row_id) "
                          "FROM state t WHERE t.kind = s.kind AND t.key = s.key) ORDER BY s.key", (kind,))
        return {r["key"]: json.loads(r["data"]) for r in rows}
