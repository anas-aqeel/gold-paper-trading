"""Store connections and the read repository. Owner: builder 'data'.

PHASE1 Store: "One writer service owns it; collectors send rows over a local socket; everything else only reads."
Every other layer reads through ``StoreReader`` (ARCHITECTURE §8: "Everything goes through repository functions, not
raw SQL scattered around"). StoreReader applies NO time gate itself: the knowledge layer's gateway decides what a run
may read; StoreReader only offers the filters that make the gate cheap (stored_by, observed_by, mode).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Iterator, Mapping, Protocol, Sequence

from goldpaper.data import store_schema
from goldpaper.types import (FetchLog, NewsItem, Observation, Problem, RecordId, RegistryStamp, Run, RunEvent, RunMode,
                             RunRef, StoredRecord, UtcStr)

BUSY_TIMEOUT_MS = 30_000
NEWS_USED_STATUSES = ("decided", "no_decision_agent")
"""Run statuses that use up news (StoreReader.last_shown_cutoff): the session saw the brief and gave its own answer.
'failed', 'aborted', 'no_decision_budget' and a run left 'started' don't (PHASE1: a failed run doesn't use up news)."""


def connect_rw(path: Path) -> sqlite3.Connection:
    """The writer's connection: WAL journal, foreign keys on, busy timeout; writes use BEGIN IMMEDIATE. Creates the
    schema on a new file (store_schema.create_schema).

    The connection is in autocommit mode (isolation_level None): the writer opens every transaction itself with
    BEGIN IMMEDIATE. recursive_triggers is on so that even a REPLACE conflict would fire the delete triggers."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=BUSY_TIMEOUT_MS / 1000, check_same_thread=False)
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
    if str(mode).lower() != "wal":
        conn.close()
        raise RuntimeError(f"could not switch {path} to WAL (got {mode})")
    conn.execute("PRAGMA synchronous = FULL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA recursive_triggers = ON")
    store_schema.migrate(conn)
    return conn


def connect_ro(path: Path) -> sqlite3.Connection:
    """A read-only connection (URI mode=ro). Writes raise sqlite3.OperationalError."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"no store at {path}")
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, isolation_level=None,
                           timeout=BUSY_TIMEOUT_MS / 1000, check_same_thread=False)
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA query_only = ON")
    return conn


class StoreReader(Protocol):
    """The read repository every layer uses. Implemented by ``SqliteStoreReader``."""

    # --- prices
    def latest_observation(self, name: str, side: str, *, stored_by: UtcStr | None = None,
                           observed_by: UtcStr | None = None, mode: RunMode = "live") -> Observation | None:
        """The latest row of (name, side) by (observed_at, stored_at, observation_id), counting only rows with
        stored_at ≤ stored_by and observed_at ≤ observed_by when given (reference.latest_observation's ordering)."""
        ...

    def observations(self, name: str, side: str, *, observed_from: UtcStr | None = None,
                     observed_to: UtcStr | None = None, stored_by: UtcStr | None = None,
                     mode: RunMode = "live") -> list[Observation]:
        """Rows of (name, side) in observed_at order (then stored_at), within the bounds (inclusive)."""
        ...

    # --- news
    def news_first_stored_between(self, after: UtcStr | None, until: UtcStr, *,
                                  categories: Sequence[str] | None = None, mode: RunMode = "live") -> list[NewsItem]:
        """The latest version (stored by `until`) of every item whose FIRST version was stored in (after, until].
        after None = no lower bound. categories: keep items tagged with one of them or a child. Newest first by
        first_stored_at (PHASE1 News collector: "new" means first stored by us after the last shown run's cutoff)."""
        ...

    def news_item(self, item_id: RecordId) -> NewsItem | None: ...

    def news_versions(self, source_id: str, fixed_id: str) -> list[NewsItem]:
        """Every stored version of one item, oldest first."""
        ...

    def news_search(self, query: str | None, *, stored_by: UtcStr, since: UtcStr | None = None,
                    limit: int = 20) -> list[NewsItem]:
        """Older stored items on request (PHASE1 Readers): title/text match, stored by the cutoff, newest first."""
        ...

    # --- fetches
    def last_good_fetch(self, feed_id: str) -> FetchLog | None:
        """The latest fetch with outcome 'ok' or 'not_modified' (APP and GDELT ask for items since it minus 30 min)."""
        ...

    def fetch_logs(self, *, feed_id: str | None = None, since: UtcStr | None = None,
                   until: UtcStr | None = None) -> list[FetchLog]: ...

    # --- records (the chain)
    def record(self, record_id: RecordId) -> StoredRecord | None: ...

    def records(self, record_type: str, *, stored_by: UtcStr | None = None, root_run_id: RecordId | None = None,
                where: Mapping[str, Any] | None = None) -> list[StoredRecord]:
        """Records of one type in seq order. where: equality on top-level body fields, e.g. {'call': 'BUY'}."""
        ...

    def chain(self, after_seq: int = 0) -> Iterator[StoredRecord]:
        """Every record in seq order (for verify_chain and backups)."""
        ...

    def chain_head(self) -> StoredRecord | None: ...

    # --- runs and run log
    def run(self, run_id: RecordId) -> Run | None:
        """The latest state row of a run."""
        ...

    def runs(self, *, kind: str | None = None, since: UtcStr | None = None) -> list[Run]: ...

    def run_events(self, run_id: RecordId) -> list[RunEvent]: ...

    def last_shown_cutoff(self, before: UtcStr) -> UtcStr | None:
        """The as_of of the latest run before `before` whose stage-1 brief was shown to a session (it has a
        'session_start' run event) and that ended with the session's own answer: its latest status is one of
        NEWS_USED_STATUSES ('decided', 'no_decision_agent'). A failed or skipped run doesn't use up news (PHASE1 News
        collector): a crash, a usage-limit stop or a startup mismatch leaves the news for the retry or the next day.
        None → the first run (last 24 h)."""
        ...

    # --- operational state (latest row wins)
    def state(self, kind: str, key: str) -> Mapping[str, Any] | None: ...

    def state_as_of(self, kind: str, key: str, stored_by: UtcStr) -> Mapping[str, Any] | None:
        """The latest state row of (kind, key) stored at or before stored_by (the time gate for state)."""
        ...

    def states(self, kind: str) -> dict[str, Mapping[str, Any]]: ...


# ------------------------------------------------------------------ the replay store's source rows

REPLAY_SEED_TABLES = ("fetch_log", "observation", "news_item")
"""What a replay store is seeded with: the source rows only (fetch attempts, prices, news). Never runs, run events,
records or state: a replay writes its own records (mode 'replay') and never reads a live run's. The one exception is
SHOWN_CUTOFF_KIND below: when each live brief was shown, so a replay's news window is the live run's."""
SHOWN_CUTOFF_KIND = "shown_cutoff"
"""State rows ('shown_cutoff', live run_id, {as_of}) in a REPLAY store: the cutoffs of the live runs whose brief was
shown (NEWS_USED_STATUSES with a session_start). last_shown_cutoff reads them instead of the replay's own runs, so a
replayed brief asks for news 'since the last shown live run' exactly as the live one did (review finding 28: 48 h on
Mondays and after a no-decision day, not the replay store's own history)."""


def _db_file(conn: sqlite3.Connection) -> Path | None:
    for _seq, name, file in conn.execute("PRAGMA database_list").fetchall():
        if name == "main" and file:
            return Path(file).resolve()
    return None


def copy_live_rows(live_db: Path, replay: sqlite3.Connection) -> dict[str, int]:
    """Seed a replay store (settings.replay_db_path, opened with connect_rw) with the live store's source rows, copied
    verbatim with their stored_at: the time gate reads stored_at, so a replay at a past cutoff T sees exactly the rows
    stored by T and nothing stored after it, although the later rows are in its file (PHASE1 Store: replays use a
    separate database file; research 10 §8). Only live-mode observations and news are copied (the readers read 'live'
    rows; a replay's own rows would be 'replay'), plus the shown cutoffs of the live runs (SHOWN_CUTOFF_KIND) so each
    replayed brief has the live run's news window. Rows already in the replay store are skipped, so it can run again.
    Refuses to copy a store into itself. Returns the number of rows copied per table (and 'shown_cutoff')."""
    src_path = Path(live_db).resolve()
    if _db_file(replay) == src_path:
        raise ValueError("a replay store must be a separate database file, not the live store itself")
    src = connect_ro(src_path)
    keys = {"fetch_log": "fetch_id", "observation": "observation_id", "news_item": "item_id"}
    copied: dict[str, int] = {}
    try:
        replay.execute("BEGIN IMMEDIATE")
        try:
            for table in REPLAY_SEED_TABLES:
                cols = [r[1] for r in replay.execute(f"PRAGMA table_info({table})").fetchall()]
                have = {r[0] for r in replay.execute(f"SELECT {keys[table]} FROM {table}")}
                where = " WHERE mode = 'live'" if "mode" in cols else ""
                rows = src.execute(f"SELECT {', '.join(cols)} FROM {table}{where} ORDER BY rowid").fetchall()
                new = [r for r in rows if r[cols.index(keys[table])] not in have]
                replay.executemany(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                                   new)
                copied[table] = len(new)
            marks = ", ".join("?" for _ in NEWS_USED_STATUSES)
            shown = src.execute(
                "SELECT r.run_id, r.as_of, r.stored_at FROM run r WHERE r.row_id = (SELECT MAX(x.row_id) FROM run x "
                f"WHERE x.run_id = r.run_id) AND r.mode = 'live' AND r.as_of IS NOT NULL AND r.status IN ({marks}) "
                "AND EXISTS (SELECT 1 FROM run_event e WHERE e.run_id = r.run_id AND e.type = 'session_start') "
                "ORDER BY r.as_of", NEWS_USED_STATUSES).fetchall()
            have = {r[0] for r in replay.execute("SELECT key FROM state WHERE kind = ?", (SHOWN_CUTOFF_KIND,))}
            fresh = [(SHOWN_CUTOFF_KIND, run_id, json.dumps({"run_id": run_id, "as_of": as_of}, sort_keys=True),
                      stored_at) for run_id, as_of, stored_at in shown if run_id not in have]
            replay.executemany("INSERT INTO state (kind, key, data, stored_at) VALUES (?,?,?,?)", fresh)
            copied[SHOWN_CUTOFF_KIND] = len(fresh)
        except BaseException:
            replay.execute("ROLLBACK")
            raise
        replay.execute("COMMIT")
    finally:
        src.close()
    return copied


# ------------------------------------------------------------------ row conversion (also used by the writer)

def _json(text: str | None, default: Any) -> Any:
    return default if text in (None, "") else json.loads(text)


def problem_from(data: Mapping[str, Any] | None) -> Problem | None:
    if not data:
        return None
    return Problem(code=data["code"], message=data.get("message", ""), field=data.get("field"),
                   source=data.get("source"), level=data.get("level", "warning"))


def observation_from_row(r: sqlite3.Row) -> Observation:
    return Observation(
        observation_id=r["observation_id"], asset=r["asset"], name=r["name"], side=r["side"], value=r["value"],
        unit=r["unit"], source_id=r["source_id"], source_tool=r["source_tool"], source_ts=r["source_ts"],
        observed_at=r["observed_at"], fetched_at=r["fetched_at"], available_at=r["available_at"],
        stored_at=r["stored_at"], status=r["status"], flags=tuple(_json(r["flags"], [])), reason=r["reason"],
        session_date=r["session_date"], fetch_id=r["fetch_id"], raw_sha256=r["raw_sha256"], mode=r["mode"],
        extra=_json(r["extra"], {}), schema_version=r["schema_version"])


def news_from_row(r: sqlite3.Row) -> NewsItem:
    return NewsItem(
        item_id=r["item_id"], source_id=r["source_id"], feed_id=r["feed_id"], fixed_id=r["fixed_id"],
        version=r["version"], fingerprint=r["fingerprint"], title=r["title"], url=r["url"],
        published_at=r["published_at"], modified_at=r["modified_at"], fetched_at=r["fetched_at"],
        available_at=r["available_at"], first_stored_at=r["first_stored_at"], stored_at=r["stored_at"],
        language=r["language"], text_ref=r["text_ref"], text_sha256=r["text_sha256"],
        categories=tuple(_json(r["categories"], [])), keywords_version=r["keywords_version"],
        is_old=bool(r["is_old"]), late=bool(r["late"]), fetch_id=r["fetch_id"], mode=r["mode"], kind=r["kind"],
        schema_version=r["schema_version"])


def fetch_log_from_row(r: sqlite3.Row) -> FetchLog:
    return FetchLog(
        fetch_id=r["fetch_id"], feed_id=r["feed_id"], source_id=r["source_id"], collector=r["collector"],
        url=r["url"], started_at=r["started_at"], finished_at=r["finished_at"], outcome=r["outcome"],
        http_status=r["http_status"], etag=r["etag"], last_modified=r["last_modified"], bytes=r["bytes"],
        content_sha256=r["content_sha256"], problem=problem_from(_json(r["problem"], None)), late=bool(r["late"]),
        items_new=r["items_new"], items_updated=r["items_updated"], items_skipped=r["items_skipped"],
        stored_at=r["stored_at"])


def record_from_row(r: sqlite3.Row) -> StoredRecord:
    run = None
    if r["run_id"] is not None or r["root_run_id"] is not None or r["mode"] != "live":
        run = RunRef(run_id=r["run_id"], root_run_id=r["root_run_id"], mode=r["mode"])
    return StoredRecord(seq=r["seq"], record_type=r["record_type"], record_id=r["record_id"],
                        body=json.loads(r["body"]), stored_at=r["stored_at"], content_hash=r["content_hash"],
                        prev_hash=r["prev_hash"], hash=r["hash"], run=run, as_of=r["as_of"],
                        available_at=r["available_at"])


def run_from_row(r: sqlite3.Row) -> Run:
    stamp = _json(r["registry_stamp"], None)
    return Run(run_id=r["run_id"], root_run_id=r["root_run_id"], mode=r["mode"], kind=r["kind"],
               scheduled_for=r["scheduled_for"], as_of=r["as_of"], started_at=r["started_at"],
               finished_at=r["finished_at"], status=r["status"], reason=r["reason"], attempt=r["attempt"],
               session_id=r["session_id"], model=r["model"], claude_code_version=r["claude_code_version"],
               registry_stamp=RegistryStamp(versions=stamp["versions"], hash=stamp["hash"]) if stamp else None)


def run_event_from_row(r: sqlite3.Row) -> RunEvent:
    return RunEvent(run_id=r["run_id"], seq=r["seq"], ts=r["ts"], actor=r["actor"], type=r["type"],
                    payload_ref=r["payload_ref"], refs=tuple(_json(r["refs"], [])), data=_json(r["data"], {}),
                    prev_hash=r["prev_hash"], hash=r["hash"])


def read_article(articles_dir: Path, text_ref: str | None) -> str | None:
    """The stored article text of a news item (kept 90 days, Q6), or None when it has none or it was pruned.
    text_ref is a path relative to settings.articles_dir; anything that escapes that folder is refused."""
    if not text_ref:
        return None
    root = Path(articles_dir).resolve()
    p = (root / text_ref).resolve()
    if not p.is_relative_to(root) or not p.is_file():
        return None
    return p.read_text(encoding="utf-8")


def _in_categories(item_categories: Sequence[str], wanted: Sequence[str]) -> bool:
    return any(c == w or c.startswith(w + ".") for c in item_categories for w in wanted)


# ------------------------------------------------------------------ the SQLite reader

class SqliteStoreReader:
    """StoreReader over a read-only (or the writer's) sqlite3 connection.

    articles_dir (optional) lets news_search also match the stored article text, not only the title."""

    def __init__(self, conn: sqlite3.Connection, *, articles_dir: Path | None = None):
        self.conn = conn
        self.articles_dir = Path(articles_dir) if articles_dir else None

    def _rows(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        cur = self.conn.cursor()
        cur.row_factory = sqlite3.Row
        return cur.execute(sql, tuple(params)).fetchall()

    # --- prices
    def latest_observation(self, name: str, side: str, *, stored_by: UtcStr | None = None,
                           observed_by: UtcStr | None = None, mode: RunMode = "live") -> Observation | None:
        sql, params = "SELECT * FROM observation WHERE name = ? AND side = ? AND mode = ?", [name, side, mode]
        if stored_by is not None:
            sql += " AND stored_at <= ?"
            params.append(stored_by)
        if observed_by is not None:
            sql += " AND observed_at <= ?"
            params.append(observed_by)
        rows = self._rows(sql + " ORDER BY observed_at DESC, stored_at DESC, observation_id DESC LIMIT 1", params)
        return observation_from_row(rows[0]) if rows else None

    def observations(self, name: str, side: str, *, observed_from: UtcStr | None = None,
                     observed_to: UtcStr | None = None, stored_by: UtcStr | None = None,
                     mode: RunMode = "live") -> list[Observation]:
        sql, params = "SELECT * FROM observation WHERE name = ? AND side = ? AND mode = ?", [name, side, mode]
        for col, op, val in (("observed_at", ">=", observed_from), ("observed_at", "<=", observed_to),
                             ("stored_at", "<=", stored_by)):
            if val is not None:
                sql += f" AND {col} {op} ?"
                params.append(val)
        rows = self._rows(sql + " ORDER BY observed_at, stored_at, observation_id", params)
        return [observation_from_row(r) for r in rows]

    # --- news
    def news_first_stored_between(self, after: UtcStr | None, until: UtcStr, *,
                                  categories: Sequence[str] | None = None, mode: RunMode = "live") -> list[NewsItem]:
        sql = ("SELECT n.* FROM news_item n WHERE n.mode = ? AND n.first_stored_at <= ? AND n.stored_at <= ? "
               "AND n.version = (SELECT MAX(m.version) FROM news_item m WHERE m.source_id = n.source_id "
               "AND m.fixed_id = n.fixed_id AND m.mode = n.mode AND m.stored_at <= ?)")
        params: list[Any] = [mode, until, until, until]
        if after is not None:
            sql += " AND n.first_stored_at > ?"
            params.append(after)
        items = [news_from_row(r) for r in self._rows(sql + " ORDER BY n.first_stored_at DESC, n.item_id DESC",
                                                      params)]
        if categories:
            items = [i for i in items if _in_categories(i.categories, categories)]
        return items

    def news_item(self, item_id: RecordId) -> NewsItem | None:
        rows = self._rows("SELECT * FROM news_item WHERE item_id = ?", (item_id,))
        return news_from_row(rows[0]) if rows else None

    def news_versions(self, source_id: str, fixed_id: str) -> list[NewsItem]:
        rows = self._rows("SELECT * FROM news_item WHERE source_id = ? AND fixed_id = ? ORDER BY version",
                          (source_id, fixed_id))
        return [news_from_row(r) for r in rows]

    def news_search(self, query: str | None, *, stored_by: UtcStr, since: UtcStr | None = None,
                    limit: int = 20) -> list[NewsItem]:
        """Latest version (stored by stored_by) of items first stored since `since` (inclusive), newest first.
        query: case-insensitive words, all of which must appear in the title or (with articles_dir) the text."""
        sql = ("SELECT n.* FROM news_item n WHERE n.mode = 'live' AND n.stored_at <= ? "
               "AND n.version = (SELECT MAX(m.version) FROM news_item m WHERE m.source_id = n.source_id "
               "AND m.fixed_id = n.fixed_id AND m.mode = n.mode AND m.stored_at <= ?)")
        params: list[Any] = [stored_by, stored_by]
        if since is not None:
            sql += " AND n.first_stored_at >= ?"
            params.append(since)
        words = [w for w in (query or "").lower().split() if w]
        out: list[NewsItem] = []
        for r in self._rows(sql + " ORDER BY n.first_stored_at DESC, n.item_id DESC", params):
            item = news_from_row(r)
            if words:
                hay = item.title.lower()
                if self.articles_dir is not None and not all(w in hay for w in words):
                    hay += " " + (read_article(self.articles_dir, item.text_ref) or "").lower()
                if not all(w in hay for w in words):
                    continue
            out.append(item)
            if len(out) >= limit:
                break
        return out

    # --- fetches
    def last_good_fetch(self, feed_id: str) -> FetchLog | None:
        rows = self._rows("SELECT * FROM fetch_log WHERE feed_id = ? AND outcome IN ('ok', 'not_modified') "
                          "ORDER BY started_at DESC, stored_at DESC, fetch_id DESC LIMIT 1", (feed_id,))
        return fetch_log_from_row(rows[0]) if rows else None

    def fetch_logs(self, *, feed_id: str | None = None, since: UtcStr | None = None,
                   until: UtcStr | None = None) -> list[FetchLog]:
        sql, params = "SELECT * FROM fetch_log WHERE 1 = 1", []
        for col, op, val in (("feed_id", "=", feed_id), ("started_at", ">=", since), ("started_at", "<=", until)):
            if val is not None:
                sql += f" AND {col} {op} ?"
                params.append(val)
        return [fetch_log_from_row(r) for r in self._rows(sql + " ORDER BY started_at, stored_at, fetch_id", params)]

    # --- records
    def record(self, record_id: RecordId) -> StoredRecord | None:
        rows = self._rows("SELECT * FROM record WHERE record_id = ?", (record_id,))
        return record_from_row(rows[0]) if rows else None

    def records(self, record_type: str, *, stored_by: UtcStr | None = None, root_run_id: RecordId | None = None,
                where: Mapping[str, Any] | None = None) -> list[StoredRecord]:
        sql, params = "SELECT * FROM record WHERE record_type = ?", [record_type]
        if stored_by is not None:
            sql += " AND stored_at <= ?"
            params.append(stored_by)
        if root_run_id is not None:
            sql += " AND root_run_id = ?"
            params.append(root_run_id)
        out = [record_from_row(r) for r in self._rows(sql + " ORDER BY seq", params)]
        if where:
            out = [r for r in out if all(k in r.body and r.body[k] == v for k, v in where.items())]
        return out

    def chain(self, after_seq: int = 0) -> Iterator[StoredRecord]:
        cur = self.conn.cursor()
        cur.row_factory = sqlite3.Row
        for r in cur.execute("SELECT * FROM record WHERE seq > ? ORDER BY seq", (after_seq,)):
            yield record_from_row(r)

    def chain_head(self) -> StoredRecord | None:
        rows = self._rows("SELECT * FROM record ORDER BY seq DESC LIMIT 1")
        return record_from_row(rows[0]) if rows else None

    # --- runs
    def run(self, run_id: RecordId) -> Run | None:
        rows = self._rows("SELECT * FROM run WHERE run_id = ? ORDER BY row_id DESC LIMIT 1", (run_id,))
        return run_from_row(rows[0]) if rows else None

    def runs(self, *, kind: str | None = None, since: UtcStr | None = None) -> list[Run]:
        """The latest state row of every run, in scheduled_for order. since: scheduled_for ≥ since."""
        sql = "SELECT r.* FROM run r WHERE r.row_id = (SELECT MAX(x.row_id) FROM run x WHERE x.run_id = r.run_id)"
        params: list[Any] = []
        if kind is not None:
            sql += " AND r.kind = ?"
            params.append(kind)
        if since is not None:
            sql += " AND r.scheduled_for >= ?"
            params.append(since)
        return [run_from_row(r) for r in self._rows(sql + " ORDER BY r.scheduled_for, r.row_id", params)]

    def run_events(self, run_id: RecordId) -> list[RunEvent]:
        return [run_event_from_row(r) for r in
                self._rows("SELECT * FROM run_event WHERE run_id = ? ORDER BY seq", (run_id,))]

    def last_shown_cutoff(self, before: UtcStr) -> UtcStr | None:
        seeded = [json.loads(r["data"]).get("as_of") for r in
                  self._rows("SELECT data FROM state WHERE kind = ?", (SHOWN_CUTOFF_KIND,))]
        if seeded:   # a replay store seeded from the live one: the live runs' windows (SHOWN_CUTOFF_KIND)
            earlier = [a for a in seeded if a and a < before]
            return max(earlier) if earlier else None
        marks = ", ".join("?" for _ in NEWS_USED_STATUSES)
        rows = self._rows(
            "SELECT MAX(r.as_of) FROM run r WHERE r.row_id = (SELECT MAX(x.row_id) FROM run x WHERE x.run_id = r.run_id)"
            f" AND r.as_of IS NOT NULL AND r.as_of < ? AND r.status IN ({marks}) "
            "AND EXISTS (SELECT 1 FROM run_event e WHERE e.run_id = r.run_id AND e.type = 'session_start')",
            (before, *NEWS_USED_STATUSES))
        return rows[0][0] if rows and rows[0][0] is not None else None

    # --- state
    def state(self, kind: str, key: str) -> Mapping[str, Any] | None:
        rows = self._rows("SELECT data FROM state WHERE kind = ? AND key = ? ORDER BY row_id DESC LIMIT 1",
                          (kind, key))
        return json.loads(rows[0]["data"]) if rows else None

    def state_as_of(self, kind: str, key: str, stored_by: UtcStr) -> Mapping[str, Any] | None:
        rows = self._rows("SELECT data FROM state WHERE kind = ? AND key = ? AND stored_at <= ? "
                          "ORDER BY row_id DESC LIMIT 1", (kind, key, stored_by))
        return json.loads(rows[0]["data"]) if rows else None

    def states(self, kind: str) -> dict[str, Mapping[str, Any]]:
        rows = self._rows("SELECT s.key, s.data FROM state s WHERE s.kind = ? AND s.row_id = "
                          "(SELECT MAX(t.row_id) FROM state t WHERE t.kind = s.kind AND t.key = s.key) ORDER BY s.key",
                          (kind,))
        return {r["key"]: json.loads(r["data"]) for r in rows}
