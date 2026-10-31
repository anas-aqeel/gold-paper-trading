"""The single store writer. Owner: builder 'data'.

PHASE1 flow steps 3–4 and Store: collectors send one row per price or news item to the writer; every request gets a
fetch-log row; the writer checks values, sets a status and appends each row with its stored time; a repeated news
item is skipped, a repeated price is stored as a new reading. DESIGN §3: the writer runs as its own Linux user, owns
the database, checks the caller's identity on its Unix socket (SO_PEERCRED), validates every request and writes with
BEGIN IMMEDIATE.

Three implementations of one protocol:
- ``LocalWriter``: in-process, over a sqlite3 connection (tests, the writer service's core, the installer).
- ``WriterServer``: serves a LocalWriter on settings.writer_socket (JSON lines, one request per line).
- ``WriterClient``: the StoreWriter every other service uses, over the socket.
Records with run.mode replay/test/backfill are refused by a writer whose database is the live store (they belong in
the replay store, PHASE1 Store).

Article text (Q6): a collector stages each article's text as a content-addressed file under settings.articles_dir
(``stage_article_text``: the file name is the text's SHA-256, written once); the writer stores only text_ref and
text_sha256, after checking that the file's bytes hash to text_sha256. ``prune_article_texts`` deletes texts older
than 90 days. Neither the database nor backups hold article text.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import os
import re
import socket
import socketserver
import sqlite3
import stat
import struct
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Protocol, Sequence

from goldpaper.config import Rules
from goldpaper.contracts import (ContractError, Registries, bytes_hash, canonical_bytes, chain_hash, content_hash, dec,
                                 problem, validate)
from goldpaper.data import checks, dedupe
from goldpaper.data.db import (SqliteStoreReader, observation_from_row, problem_from)
from goldpaper.ids import is_id
from goldpaper.timeutil import Clock, MarketCalendar, is_utc_str, parse_utc, to_utc_str, world_market_open
from goldpaper.data.http import strip_secrets
from goldpaper.types import (OBS_FLAGS, FetchLog, NewsItem, Observation, PendingRecord, PriceQuote, RegistryStamp, Run,
                             RunEvent, RunRef, StoredRecord, UtcStr, WriteAck, from_dict, to_dict)

FETCH_OUTCOMES = ("ok", "not_modified", "http_error", "network_error", "bad_content", "robots_disallowed",
                  "source_inactive", "source_paused", "rate_limited", "skipped_overlap")
RUN_MODES = ("live", "replay", "backfill", "test")
STATE_KIND = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
CLOCK_OFFSET_MAX_AGE = timedelta(hours=1)   # an older clock measurement no longer flags new rows
HELD_LOOKBACK_ROWS = 200                    # how far back the 'held on two readings' rule looks
MAX_LINE_BYTES = 32 * 1024 * 1024           # one socket request (a batch of rows) at most 32 MB
RECORD_ID_FIELDS = {"prediction": "prediction_id", "report": "report_id", "snapshot": "snapshot_id",
                    "receipt": "receipt_id", "outcome": "outcome_id", "lesson_proposal": "proposal_id"}
"""= goldpaper.records.chain.ID_FIELDS: the body field that must equal a record's id."""


class WriteRefused(ContractError):
    """The writer refused a whole request: a replay/test/backfill record sent to the live store, a malformed run or
    event, or a peer that is not allowed. Subclass of ContractError, so `except ContractError` catches it."""


class StoreWriter(Protocol):
    def append_fetch_logs(self, logs: Sequence[FetchLog]) -> list[WriteAck]:
        """Store fetch-log rows (stored_at set by the writer)."""
        ...

    def append_observations(self, rows: Sequence[Observation]) -> list[WriteAck]:
        """Run goldpaper.data.checks on each row, set status, flags and reason, set stored_at, append. A failing check
        keeps the row (action 'stored', status 'suspect'); only a malformed row is 'rejected' (unknown metric or
        source, float value, naive time, inactive source)."""
        ...

    def append_news(self, items: Sequence[NewsItem]) -> list[WriteAck]:
        """Dedupe (goldpaper.data.dedupe): known fixed_id with a known fingerprint → 'skipped'; known fixed_id with a
        new fingerprint → stored as version n+1 (first_stored_at kept from version 1); new fixed_id → version 1 with
        first_stored_at = stored_at. Article text is written to settings.articles_dir by hash, not to the database."""
        ...

    def append_records(self, records: Sequence[PendingRecord]) -> list[StoredRecord]:
        """Append records to the one chain in ONE transaction, filling stored_at, prev_hash, hash and links as
        PendingRecord describes. All or nothing: any invalid body raises goldpaper.contracts.ContractError and nothing
        is stored."""
        ...

    def append_run(self, run: Run) -> Run:
        """A new state row for a run (runs are never edited; the latest row wins)."""
        ...

    def append_run_event(self, event: RunEvent) -> RunEvent:
        """Append one run event: seq must be the run's last seq + 1; the writer sets prev_hash (the run's last event
        hash, None for seq 1) and hash = contracts.chain_hash(prev_hash, event without hash) and returns the event."""
        ...

    def append_state(self, kind: str, key: str, data: Mapping[str, Any]) -> UtcStr:
        """Operational state, latest row wins. Returns stored_at. The agreed kinds (writer → reader):
        ('source', source_id) {paused, reason, since}                 data (robots guard) → collectors, health
        ('robots', host) {allowed, checked_at, robots_sha256}         data → data
        ('clock', 'offset') {offset_seconds, measured_at, source}     data (HTTPS Date) → runner (≥ 2 s: no new call)
        ('alert', key) {open, text, opened_at, cleared_at}            ops → ops
        ('chain', 'verify') {ok, checked, head_hash, checked_at}      ops (verify-chain) → runner (not ok: no new call)
        ('budget', 'usage' | 'sessions' | 'stop_all') {...}            agent → agent
        ('token', 'claude') {expires_on}                              ops (you enter it on the VPS) → health"""
        ...


# ------------------------------------------------------------------ article text files (Q6)

def article_text_ref(text_sha256: str) -> str:
    """The relative path of an article text file: '<2 hex>/<64 hex>.txt' under settings.articles_dir."""
    hexd = text_sha256.removeprefix("sha256:")
    if not re.fullmatch(r"[0-9a-f]{64}", hexd):
        raise ValueError(f"not a sha256: {text_sha256!r}")
    return f"{hexd[:2]}/{hexd}.txt"


def stage_article_text(articles_dir: Path, text: str) -> tuple[str, str]:
    """Write an article's (normalised) text once, content-addressed, and return (text_ref, text_sha256). Writing the
    same text again changes nothing. The file is written to a temporary name and renamed, so a reader never sees half
    a file."""
    data = text.encode("utf-8")
    sha = bytes_hash(data)
    ref = article_text_ref(sha)
    path = Path(articles_dir) / ref
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
    return ref, sha


def prune_article_texts(articles_dir: Path, *, clock: Clock, days: int) -> int:
    """Delete article text files older than `days` (by modification time) and return how many (Q6: 90 days; only
    title, link, fingerprint and numbers stay). Records and rows are never touched."""
    cutoff = clock.now().timestamp() - days * 86400
    n = 0
    root = Path(articles_dir)
    if not root.is_dir():
        return 0
    for p in root.glob("*/*.txt"):
        if p.stat().st_mtime < cutoff:
            p.unlink()
            n += 1
    return n


# ------------------------------------------------------------------ the in-process writer

def _is_utc(v: Any) -> bool:
    return isinstance(v, str) and is_utc_str(v)


def _json_text(obj: Any) -> str:
    return canonical_bytes(obj).decode("utf-8")


class LocalWriter:
    """StoreWriter over one read-write sqlite3 connection (goldpaper.data.db.connect_rw).

    live_store: True when the database is the live store; then rows and records whose mode is not 'live' are refused
    (they belong in the replay store). The connection is switched to autocommit: every write is its own
    BEGIN IMMEDIATE transaction. Thread-safe (one lock): the WriterServer serves several clients through one writer.
    ``reader`` is a SqliteStoreReader over the same connection."""

    def __init__(self, conn: sqlite3.Connection, *, clock: Clock, registries: Registries, rules: Rules,
                 calendar: MarketCalendar, articles_dir: Path, live_store: bool = True):
        if conn.isolation_level is not None:
            conn.isolation_level = None
        self.conn = conn
        self.clock = clock
        self.registries = registries
        self.rules = rules
        self.calendar = calendar
        self.articles_dir = Path(articles_dir)
        self.live_store = live_store
        self.reader = SqliteStoreReader(conn, articles_dir=self.articles_dir)
        self._lock = threading.RLock()

    # --- plumbing
    @contextmanager
    def _tx(self) -> Iterator[None]:
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            self.conn.execute("COMMIT")

    def _now(self) -> UtcStr:
        return to_utc_str(self.clock.now())

    def _mode_problem(self, mode: str) -> str | None:
        if mode not in RUN_MODES:
            return f"unknown mode {mode!r}"
        if self.live_store and mode != "live":
            return f"a {mode} row or record never goes to the live store (use the replay store)"
        return None

    def _reject(self, record_id: str, code: str, message: str, field: str | None = None) -> WriteAck:
        return WriteAck(record_id=record_id, action="rejected",
                        problem=problem(code, message, field=field, reg=self.registries))

    # --- fetch logs
    def append_fetch_logs(self, logs: Sequence[FetchLog]) -> list[WriteAck]:
        acks: list[WriteAck] = []
        with self._tx():
            stored_at = self._now()
            for log in logs:
                bad = self._fetch_log_problem(log)
                if bad:
                    acks.append(self._reject(log.fetch_id, "UNKNOWN_VALUE", bad))
                    continue
                try:
                    self.conn.execute(
                        "INSERT INTO fetch_log (fetch_id, feed_id, source_id, collector, url, started_at, finished_at,"
                        " outcome, http_status, etag, last_modified, bytes, content_sha256, problem, late, items_new,"
                        " items_updated, items_skipped, stored_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (log.fetch_id, log.feed_id, log.source_id, log.collector,
                         strip_secrets(log.url) if log.url else None, log.started_at, log.finished_at, log.outcome,
                         log.http_status, log.etag, log.last_modified, log.bytes, log.content_sha256,
                         _json_text(dataclasses.asdict(log.problem)) if log.problem else None, int(log.late),
                         log.items_new, log.items_updated, log.items_skipped, stored_at))
                except sqlite3.IntegrityError as e:
                    acks.append(self._reject(log.fetch_id, "UNKNOWN_VALUE", f"not stored: {e}"))
                    continue
                acks.append(WriteAck(record_id=log.fetch_id, action="stored", stored_at=stored_at))
        return acks

    def _fetch_log_problem(self, log: FetchLog) -> str | None:
        if not is_id(log.fetch_id, "fch"):
            return f"fetch_id {log.fetch_id!r} is not a fch_ id"
        if not log.feed_id or not log.source_id or not log.collector:
            return "feed_id, source_id and collector are required"
        if log.outcome not in FETCH_OUTCOMES:
            return f"unknown outcome {log.outcome!r}"
        if not (_is_utc(log.started_at) and _is_utc(log.finished_at)):
            return "started_at and finished_at must be UTC 'YYYY-MM-DDTHH:MM:SSZ'"
        return None

    # --- observations
    def append_observations(self, rows: Sequence[Observation]) -> list[WriteAck]:
        rows = list(rows)
        acks: list[WriteAck | None] = [None] * len(rows)
        # World spot and the dollar first, so local prices in the same batch are checked against the same read.
        first = {checks.WORLD_SERIES, checks.FX_SERIES}
        order = sorted(range(len(rows)), key=lambda i: (0 if (rows[i].name, rows[i].side) in first else 1, i))
        with self._tx():
            stored_at = self._now()
            now = parse_utc(stored_at)
            for i in order:
                obs = rows[i]
                bad = self._observation_problem(obs)
                if bad:
                    acks[i] = self._reject(obs.observation_id, bad[0], bad[1], bad[2])
                    continue
                final = self._checked(obs, stored_at, now)
                try:
                    self._insert_observation(final)
                except sqlite3.IntegrityError as e:
                    acks[i] = self._reject(obs.observation_id, "UNKNOWN_VALUE", f"not stored: {e}")
                    continue
                acks[i] = WriteAck(record_id=obs.observation_id, action="stored", stored_at=stored_at,
                                   status=final.status)
        return [a for a in acks if a is not None]

    def _observation_problem(self, obs: Observation) -> tuple[str, str, str | None] | None:
        """(code, message, field) when the row is malformed and must be rejected, else None."""
        if not is_id(obs.observation_id, "obs"):
            return "UNKNOWN_VALUE", f"observation_id {obs.observation_id!r} is not an obs_ id", "observation_id"
        metric = self.registries.metric(obs.name)
        if metric is None or metric.get("status") != "active":
            return "UNKNOWN_VALUE", f"{obs.name} is not an active metric in metrics.json", "name"
        if obs.side not in metric["sides"]:
            return "UNKNOWN_VALUE", f"side {obs.side!r} is not one of {metric['sides']} for {obs.name}", "side"
        if obs.unit != metric["unit"]:
            return "UNIT_SUSPECT", f"unit {obs.unit!r} is not {metric['unit']!r} for {obs.name}", "unit"
        if not self.registries.source_active(obs.source_id):
            return "UNKNOWN_VALUE", f"source {obs.source_id!r} is not active in sources.json", "source_id"
        if not isinstance(obs.value, str):
            return "UNKNOWN_VALUE", f"value must be a decimal string, not {type(obs.value).__name__}", "value"
        try:
            dec(obs.value)
        except (TypeError, ValueError):
            return "UNKNOWN_VALUE", f"value {obs.value!r} is not a decimal string", "value"
        for f in ("observed_at", "fetched_at", "available_at"):
            if not _is_utc(getattr(obs, f)):
                return "UNKNOWN_VALUE", f"{f} must be UTC 'YYYY-MM-DDTHH:MM:SSZ'", f
        if obs.source_ts is not None and not _is_utc(obs.source_ts):
            return "NO_TIMEZONE", "source_ts must be a UTC time or null (never a guessed zone)", "source_ts"
        unknown = [f for f in obs.flags if f not in _OBS_FLAGS]
        if unknown:
            return "UNKNOWN_VALUE", f"unknown flags {unknown}", "flags"
        mp = self._mode_problem(obs.mode)
        if mp:
            return "UNKNOWN_VALUE", mp, "mode"
        return None

    def _usable(self, name: str, side: str, mode: str, *, observed_by: str | None = None,
                other_source: str | None = None, observed_from: str | None = None,
                session_date: str | None = None) -> Observation | None:
        """The latest stored row of a series that is not suspect (its last usable value), with optional bounds."""
        sql = "SELECT * FROM observation WHERE name = ? AND side = ? AND mode = ? AND status != 'suspect'"
        params: list[Any] = [name, side, mode]
        if observed_by is not None:
            sql += " AND observed_at <= ?"
            params.append(observed_by)
        if observed_from is not None:
            sql += " AND observed_at >= ?"
            params.append(observed_from)
        if other_source is not None:
            sql += " AND source_id != ?"
            params.append(other_source)
        if session_date is not None:
            sql += " AND session_date = ?"
            params.append(session_date)
        cur = self.conn.cursor()
        cur.row_factory = sqlite3.Row
        row = cur.execute(sql + " ORDER BY observed_at DESC, stored_at DESC, observation_id DESC LIMIT 1",
                          params).fetchone()
        return observation_from_row(row) if row else None

    def _held_since(self, obs: Observation) -> Observation | None:
        """The earliest reading of an unbroken run of the same value from the same source, if it is at least
        change_hold_minutes older than this one (the 'holds on two readings 30 min apart' rule)."""
        cur = self.conn.cursor()
        cur.row_factory = sqlite3.Row
        rows = cur.execute("SELECT * FROM observation WHERE name = ? AND side = ? AND source_id = ? AND mode = ? "
                           "AND observed_at <= ? ORDER BY observed_at DESC, stored_at DESC LIMIT ?",
                           (obs.name, obs.side, obs.source_id, obs.mode, obs.observed_at,
                            HELD_LOOKBACK_ROWS)).fetchall()
        value, earliest = dec(obs.value), None
        for r in rows:
            if dec(r["value"]) != value:
                break
            earliest = r
        if earliest is None:
            return None
        if parse_utc(earliest["observed_at"]) > parse_utc(obs.observed_at) - timedelta(
                minutes=self.rules.change_hold_minutes):
            return None
        return observation_from_row(earliest)

    def _clock_offset(self, now: datetime) -> float | None:
        st = self.reader.state("clock", "offset")
        if not st or st.get("offset_seconds") is None or not _is_utc(st.get("measured_at")):
            return None
        if now - parse_utc(st["measured_at"]) > CLOCK_OFFSET_MAX_AGE:
            return None
        return float(st["offset_seconds"])

    def _checked(self, obs: Observation, stored_at: UtcStr, now: datetime) -> Observation:
        """The row as stored: checks, market-closed flags, freshness at the write time, stored_at."""
        mode = obs.mode
        previous = self._usable(obs.name, obs.side, mode, observed_by=obs.observed_at)
        world = self._usable(*checks.WORLD_SERIES, mode, observed_by=obs.observed_at)
        fx = self._usable(*checks.FX_SERIES, mode, observed_by=obs.observed_at)
        prev_world = prev_fx = None
        if previous is not None:
            prev_world = self._usable(*checks.WORLD_SERIES, mode, observed_by=previous.observed_at)
            prev_fx = self._usable(*checks.FX_SERIES, mode, observed_by=previous.observed_at)
        second = None
        if (obs.name, obs.side) == checks.WORLD_SERIES:
            window = timedelta(seconds=self.rules.world_fresh_seconds)
            second = self._usable(obs.name, obs.side, mode, other_source=obs.source_id,
                                  observed_from=to_utc_str(parse_utc(obs.observed_at) - window),
                                  observed_by=to_utc_str(parse_utc(obs.observed_at) + window))
        elif obs.name in checks.ASSOCIATION_SERIES and obs.session_date:
            second = self._usable(obs.name, obs.side, mode, other_source=obs.source_id,
                                  session_date=obs.session_date)
        verdict = checks.check_observation(
            obs, previous=previous, world=world, fx=fx, prev_world=prev_world, prev_fx=prev_fx,
            second_source=second, held_since=self._held_since(obs), now=now,
            clock_skew_seconds=self._clock_offset(now), rules=self.rules)
        flags = list(verdict.flags)
        if obs.name in checks.COUNTER_SERIES and not self.calendar.in_counter_hours(obs.observed_at):
            flags.append("market_closed")
        if obs.name == checks.WORLD_SERIES[0] and not world_market_open(obs.observed_at):
            flags.append("market_closed")
        status, reason = verdict.status, verdict.reason
        if status != "suspect":
            quote = PriceQuote(observation_id=obs.observation_id, name=obs.name, side=obs.side, value=obs.value,
                               unit=obs.unit, source_id=obs.source_id, observed_at=obs.observed_at,
                               stored_at=stored_at, status=status, flags=tuple(flags))
            if checks.freshness(quote, at=now, calendar=self.calendar, rules=self.rules) == "stale":
                status = "stale"
                reason = ((reason + " ") if reason else "") + \
                    f"Already older than its freshness limit when stored (value time {obs.observed_at})."
        extra = dict(obs.extra or {})
        if verdict.details:
            extra["checks"] = dict(verdict.details)
        return dataclasses.replace(obs, stored_at=stored_at, status=status, flags=tuple(dict.fromkeys(flags)),
                                   reason=reason, extra=extra)

    def _insert_observation(self, o: Observation) -> None:
        self.conn.execute(
            "INSERT INTO observation (observation_id, asset, name, side, value, unit, source_id, source_tool,"
            " source_ts, observed_at, fetched_at, available_at, stored_at, status, flags, reason, session_date,"
            " fetch_id, raw_sha256, mode, extra, schema_version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (o.observation_id, o.asset, o.name, o.side, o.value, o.unit, o.source_id, o.source_tool, o.source_ts,
             o.observed_at, o.fetched_at, o.available_at, o.stored_at, o.status, _json_text(list(o.flags)), o.reason,
             o.session_date, o.fetch_id, o.raw_sha256, o.mode, _json_text(dict(o.extra)), o.schema_version))

    # --- news
    def append_news(self, items: Sequence[NewsItem]) -> list[WriteAck]:
        acks: list[WriteAck] = []
        with self._tx():
            stored_at = self._now()
            for item in items:
                bad = self._news_problem(item)
                if bad:
                    acks.append(self._reject(item.item_id, "UNKNOWN_VALUE", bad))
                    continue
                cur = self.conn.cursor()
                cur.row_factory = sqlite3.Row
                versions = cur.execute("SELECT item_id, version, fingerprint, first_stored_at FROM news_item "
                                       "WHERE source_id = ? AND fixed_id = ? AND mode = ? ORDER BY version",
                                       (item.source_id, item.fixed_id, item.mode)).fetchall()
                known = next((v for v in versions if v["fingerprint"] == item.fingerprint), None)
                if known is not None:
                    acks.append(WriteAck(record_id=item.item_id, action="skipped", status=known["item_id"]))
                    continue
                version = (versions[-1]["version"] + 1) if versions else 1
                first_stored_at = versions[0]["first_stored_at"] if versions else stored_at
                text_ref = self._verified_text_ref(item)
                final = dataclasses.replace(item, version=version, first_stored_at=first_stored_at,
                                            stored_at=stored_at, text_ref=text_ref)
                final = dataclasses.replace(final, is_old=dedupe.is_old(final, self.rules))
                try:
                    self._insert_news(final)
                except sqlite3.IntegrityError as e:
                    acks.append(self._reject(item.item_id, "UNKNOWN_VALUE", f"not stored: {e}"))
                    continue
                acks.append(WriteAck(record_id=item.item_id, action="stored", stored_at=stored_at,
                                     status="new" if version == 1 else "updated"))
        return acks

    def _news_problem(self, item: NewsItem) -> str | None:
        if not is_id(item.item_id, "nws"):
            return f"item_id {item.item_id!r} is not a nws_ id"
        if not self.registries.source_active(item.source_id):
            return f"source {item.source_id!r} is not active in sources.json"
        feed = self.registries.feed(item.feed_id)
        if feed is None or feed["source_id"] != item.source_id:
            return f"feed {item.feed_id!r} is not a feed of {item.source_id!r} in feeds.json"
        if not item.fixed_id or not item.fingerprint or not item.title:
            return "fixed_id, fingerprint and title are required"
        for f in ("fetched_at", "available_at"):
            if not _is_utc(getattr(item, f)):
                return f"{f} must be UTC 'YYYY-MM-DDTHH:MM:SSZ'"
        for f in ("published_at", "modified_at"):
            v = getattr(item, f)
            if v is not None and not _is_utc(v):
                return f"{f} must be a UTC time or null (never a guessed zone)"
        return self._mode_problem(item.mode)

    def _verified_text_ref(self, item: NewsItem) -> str | None:
        """text_ref only when the staged file exists inside articles_dir and hashes to text_sha256."""
        if not item.text_ref or not item.text_sha256:
            return None
        root = self.articles_dir.resolve()
        p = (root / item.text_ref).resolve()
        if not p.is_relative_to(root) or not p.is_file():
            return None
        return item.text_ref if bytes_hash(p.read_bytes()) == item.text_sha256 else None

    def _insert_news(self, n: NewsItem) -> None:
        self.conn.execute(
            "INSERT INTO news_item (item_id, source_id, feed_id, fixed_id, version, fingerprint, title, url,"
            " published_at, modified_at, fetched_at, available_at, first_stored_at, stored_at, language, text_ref,"
            " text_sha256, categories, keywords_version, is_old, late, fetch_id, mode, kind, schema_version)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (n.item_id, n.source_id, n.feed_id, n.fixed_id, n.version, n.fingerprint, n.title, n.url, n.published_at,
             n.modified_at, n.fetched_at, n.available_at, n.first_stored_at, n.stored_at, n.language, n.text_ref,
             n.text_sha256, _json_text(list(n.categories)), n.keywords_version, int(n.is_old), int(n.late),
             n.fetch_id, n.mode, n.kind, n.schema_version))

    # --- records: the one chain
    def append_records(self, records: Sequence[PendingRecord]) -> list[StoredRecord]:
        records = list(records)
        if not records:
            return []
        out: list[StoredRecord] = []
        with self._tx():
            head = self.reader.chain_head()
            prev, seq = (head.hash, head.seq) if head else (None, 0)
            stored_at = self._now()
            for i, rec in enumerate(records):
                if not rec.record_type or not rec.record_id:
                    raise ContractError(f"record {i}: record_type and record_id are required")
                mode = rec.run.mode if rec.run else "live"
                mp = self._mode_problem(mode)
                if mp:
                    raise WriteRefused(f"record {rec.record_id}: {mp}")
                if rec.as_of is not None and not _is_utc(rec.as_of):
                    raise ContractError(f"record {rec.record_id}: as_of must be UTC 'YYYY-MM-DDTHH:MM:SSZ'")
                id_field = RECORD_ID_FIELDS.get(rec.record_type)
                if id_field and id_field in rec.body and rec.body[id_field] != rec.record_id:
                    raise ContractError(f"record {rec.record_id}: its body's {id_field} must be the record id "
                                        "(verify-chain checks the row against it)")
                body = copy.deepcopy(dict(rec.body))
                for field_name, (idx, attr) in dict(rec.links).items():
                    if not isinstance(idx, int) or not 0 <= idx < i:
                        raise ContractError(f"record {rec.record_id}: link {field_name} must point to an earlier "
                                            f"record of the same batch")
                    src = out[idx]
                    if attr in _STORED_RECORD_FIELDS:
                        body[field_name] = getattr(src, attr)
                    elif attr in src.body:
                        body[field_name] = copy.deepcopy(src.body[attr])
                    else:
                        raise ContractError(f"record {rec.record_id}: link {field_name} names unknown field {attr!r}")
                linked = set(rec.links)              # a field filled by a link is never overwritten below
                if "stored_at" in body and "stored_at" not in linked:
                    body["stored_at"] = stored_at
                if "prev_hash" in body and "prev_hash" not in linked:
                    body["prev_hash"] = prev
                h = chain_hash(prev, body)
                if "hash" in body and "hash" not in linked:
                    body["hash"] = h
                if body.get("contract") and body.get("schema_version"):
                    errors = validate(body)
                    if errors:
                        raise ContractError(f"{rec.record_type} {rec.record_id}: " + "; ".join(errors[:5]))
                seq += 1
                chash = content_hash({k: v for k, v in body.items() if k != "hash"})
                run = rec.run
                try:
                    self.conn.execute(
                        "INSERT INTO record (seq, record_type, record_id, body, content_hash, prev_hash, hash, run_id,"
                        " root_run_id, mode, as_of, stored_at, available_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (seq, rec.record_type, rec.record_id, _json_text(body), chash, prev, h,
                         run.run_id if run else None, run.root_run_id if run else None, mode, rec.as_of, stored_at,
                         stored_at))
                except sqlite3.IntegrityError as e:
                    raise ContractError(f"record {rec.record_id} not stored: {e}") from e
                out.append(StoredRecord(seq=seq, record_type=rec.record_type, record_id=rec.record_id, body=body,
                                        stored_at=stored_at, content_hash=chash, prev_hash=prev, hash=h, run=run,
                                        as_of=rec.as_of, available_at=stored_at))
                prev = h
        return out

    # --- runs and the run log
    def append_run(self, run: Run) -> Run:
        if not is_id(run.run_id, "run") or not is_id(run.root_run_id, "run"):
            raise WriteRefused("run_id and root_run_id must be run_ ids")
        mp = self._mode_problem(run.mode)
        if mp:
            raise WriteRefused(f"run {run.run_id}: {mp}")
        for f in ("scheduled_for", "as_of", "started_at", "finished_at"):
            v = getattr(run, f)
            if (v is not None or f == "scheduled_for") and not _is_utc(v):
                raise WriteRefused(f"run {run.run_id}: {f} must be UTC 'YYYY-MM-DDTHH:MM:SSZ'")
        with self._tx():
            self.conn.execute(
                "INSERT INTO run (run_id, root_run_id, mode, kind, scheduled_for, as_of, started_at, finished_at,"
                " status, reason, attempt, session_id, model, claude_code_version, registry_stamp, stored_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (run.run_id, run.root_run_id, run.mode, run.kind, run.scheduled_for, run.as_of, run.started_at,
                 run.finished_at, run.status, run.reason, run.attempt, run.session_id, run.model,
                 run.claude_code_version,
                 _json_text(to_dict(run.registry_stamp)) if run.registry_stamp else None, self._now()))
        return run

    def append_run_event(self, event: RunEvent) -> RunEvent:
        if not _is_utc(event.ts):
            raise WriteRefused(f"run event {event.run_id}#{event.seq}: ts must be UTC 'YYYY-MM-DDTHH:MM:SSZ'")
        with self._tx():
            last = self.conn.execute("SELECT seq, hash FROM run_event WHERE run_id = ? ORDER BY seq DESC LIMIT 1",
                                     (event.run_id,)).fetchone()
            expected = (last[0] if last else 0) + 1
            if event.seq != expected:
                raise WriteRefused(f"run log {event.run_id}: seq {event.seq} must be {expected}")
            prev = last[1] if last else None
            ev = dataclasses.replace(event, prev_hash=prev, hash=None)
            ev = dataclasses.replace(ev, hash=chain_hash(prev, to_dict(ev)))
            self.conn.execute(
                "INSERT INTO run_event (run_id, seq, ts, actor, type, payload_ref, refs, data, prev_hash, hash,"
                " stored_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (ev.run_id, ev.seq, ev.ts, ev.actor, ev.type, ev.payload_ref, _json_text(list(ev.refs)),
                 _json_text(dict(ev.data)), ev.prev_hash, ev.hash, self._now()))
        return ev

    # --- operational state
    def append_state(self, kind: str, key: str, data: Mapping[str, Any]) -> UtcStr:
        if not isinstance(kind, str) or not STATE_KIND.match(kind):
            raise WriteRefused(f"state kind {kind!r} must be a short lower-case name")
        if not isinstance(key, str) or not key or len(key) > 200:
            raise WriteRefused("state key must be a non-empty string of at most 200 characters")
        if not isinstance(data, Mapping):
            raise WriteRefused("state data must be an object")
        with self._tx():
            stored_at = self._now()
            self.conn.execute("INSERT INTO state (kind, key, data, stored_at) VALUES (?,?,?,?)",
                              (kind, key, _json_text(dict(data)), stored_at))
        return stored_at


_OBS_FLAGS = frozenset(OBS_FLAGS)
_STORED_RECORD_FIELDS = frozenset(f.name for f in dataclasses.fields(StoredRecord)) - {"body"}


# ------------------------------------------------------------------ one object with both protocols

class ReadWriteStore:
    """A StoreReader and a StoreWriter as one object (what RobotsGuard takes as `store`): reads go to `reader`,
    append_* calls to `writer`. In production: SqliteStoreReader(connect_ro(db)) + WriterClient(socket)."""

    def __init__(self, reader: Any, writer: Any):
        self.reader = reader
        self.writer = writer

    def __getattr__(self, name: str) -> Any:
        if name.startswith("append_"):
            return getattr(self.writer, name)
        return getattr(self.reader, name)


# ------------------------------------------------------------------ the wire format (JSON lines)

def _dumps(obj: Any) -> bytes:
    def default(o: Any) -> Any:
        if isinstance(o, Decimal):
            return str(o)
        raise TypeError(f"{type(o).__name__} is not JSON")
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=default).encode("utf-8") + b"\n"


def _fetch_log(d: Mapping[str, Any]) -> FetchLog:
    return from_dict(FetchLog, {**d, "problem": problem_from(d.get("problem"))})


def _run_ref(d: Mapping[str, Any] | None) -> RunRef | None:
    return from_dict(RunRef, d) if d else None


def _pending(d: Mapping[str, Any]) -> PendingRecord:
    links = {k: (int(v[0]), str(v[1])) for k, v in (d.get("links") or {}).items()}
    return PendingRecord(record_type=d["record_type"], record_id=d["record_id"], body=d["body"],
                         run=_run_ref(d.get("run")), as_of=d.get("as_of"), links=links)


def _run(d: Mapping[str, Any]) -> Run:
    st = d.get("registry_stamp")
    return from_dict(Run, {**d, "registry_stamp": RegistryStamp(versions=st["versions"], hash=st["hash"])
                           if st else None})


def _stored(d: Mapping[str, Any]) -> StoredRecord:
    return from_dict(StoredRecord, {**d, "run": _run_ref(d.get("run"))})


def _ack(d: Mapping[str, Any]) -> WriteAck:
    return from_dict(WriteAck, {**d, "problem": problem_from(d.get("problem"))})


# op → how to decode the request's arguments (the writer method has the op's name)
_OPS: dict[str, Callable[[Mapping[str, Any]], Any]] = {
    "append_fetch_logs": lambda a: [_fetch_log(x) for x in a["items"]],
    "append_observations": lambda a: [from_dict(Observation, x) for x in a["items"]],
    "append_news": lambda a: [from_dict(NewsItem, x) for x in a["items"]],
    "append_records": lambda a: [_pending(x) for x in a["items"]],
    "append_run": lambda a: _run(a["item"]),
    "append_run_event": lambda a: from_dict(RunEvent, a["item"]),
    "append_state": lambda a: (a["kind"], a["key"], a["data"]),
}

_ERRORS: dict[str, type[Exception]] = {"WriteRefused": WriteRefused, "ContractError": ContractError,
                                       "ValueError": ValueError, "PermissionError": PermissionError}


def _peer_uid(sock: socket.socket) -> int | None:
    """The connecting process's uid (SO_PEERCRED, Linux). None where the platform has no such option."""
    opt = getattr(socket, "SO_PEERCRED", None)
    if opt is None:
        return None
    raw = sock.getsockopt(socket.SOL_SOCKET, opt, struct.calcsize("3i"))
    _pid, uid, _gid = struct.unpack("3i", raw)
    return uid


@dataclass(frozen=True)
class WriterRole:
    """What one service user may write through the socket (least privilege per service; DESIGN §3: the single writer
    is the security control). ops: the writer methods it may call; record_types / state_kinds: None = any. guard:
    an extra rule on (kind, key, data) of append_state, returning a refusal message or None."""
    name: str
    ops: frozenset[str]
    record_types: frozenset[str] | None = None
    state_kinds: frozenset[str] | None = None
    guard: Callable[[str, str, Mapping[str, Any]], str | None] | None = None


def _collector_guard(kind: str, key: str, data: Mapping[str, Any]) -> str | None:
    if kind == "source" and not data.get("paused"):
        return "a collector may pause a source, never resume one (you resume it with `goldpaper source resume`)"
    return None


def _agent_guard(kind: str, key: str, data: Mapping[str, Any]) -> str | None:
    if kind == "budget" and key == "stop_all" and not data.get("active"):
        return "the agent may stop all runs, never lift a stop (you clear it with `goldpaper budget clear-stop`)"
    return None


ALL_OPS = frozenset(("append_fetch_logs", "append_observations", "append_news", "append_records", "append_run",
                     "append_run_event", "append_state"))
WRITER_ROLES: dict[str, WriterRole] = {
    # collectors and the checks engine (resolve runs as the collector): fetch logs, prices, news, outcomes, and the
    # source / robots / clock / back-off / cursor / alert state they keep
    "collector": WriterRole("collector", frozenset(("append_fetch_logs", "append_observations", "append_news",
                                                    "append_records", "append_state")),
                            record_types=frozenset(("outcome",)),
                            state_kinds=frozenset(("source", "robots", "clock", "alert", "backoff", "cursor")),
                            guard=_collector_guard),
    # the daily run: its run rows and events, the predictor's records, and the budget governor's state
    "agent": WriterRole("agent", frozenset(("append_records", "append_run", "append_run_event", "append_state")),
                        record_types=frozenset(("report", "prediction", "snapshot", "receipt", "lesson_proposal")),
                        state_kinds=frozenset(("budget",)), guard=_agent_guard),
    # health, weekly and the notifier (internet-facing): alert rows only
    "sender": WriterRole("sender", frozenset(("append_state",)), record_types=frozenset(),
                         state_kinds=frozenset(("alert",))),
    # the writer's own user (verify-chain, backups, your admin commands): everything
    "admin": WriterRole("admin", ALL_OPS),
}


def check_role(role: WriterRole, op: str, args: Any) -> None:
    """Raise PermissionError when `role` may not make this request (op and its decoded arguments)."""
    if op not in role.ops:
        raise PermissionError(f"the {role.name} service may not call {op}")
    if op == "append_records" and role.record_types is not None:
        bad = sorted({p.record_type for p in args if p.record_type not in role.record_types})
        if bad:
            raise PermissionError(f"the {role.name} service may not write {', '.join(bad)} records")
    if op == "append_state":
        kind, key, data = args
        if role.state_kinds is not None and kind not in role.state_kinds:
            raise PermissionError(f"the {role.name} service may not write {kind!r} state")
        why = role.guard(kind, key, data if isinstance(data, Mapping) else {}) if role.guard else None
        if why:
            raise PermissionError(why)


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        owner: WriterServer = self.server.owner  # type: ignore[attr-defined]
        uid = _peer_uid(self.connection)
        role = owner.role_for(uid)
        if role is None:
            self.wfile.write(_dumps({"ok": False, "error": {"type": "PermissionError",
                                                            "message": "this user may not write to the store"}}))
            return
        while True:
            line = self.rfile.readline(MAX_LINE_BYTES + 1)
            if not line:
                return
            if len(line) > MAX_LINE_BYTES:
                self.wfile.write(_dumps({"ok": False, "error": {"type": "ValueError", "message": "request too large"}}))
                return
            self.wfile.write(owner.handle_line(line, role=role))
            self.wfile.flush()


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = False


class WriterServer:
    """Serves a LocalWriter on a Unix socket (mode 0660, group goldpaper-writers). Accepts only peers whose uid is in
    allowed_uids (SO_PEERCRED). One JSON object per line in, one per line out.

    Request: {"op": "append_observations", "items": [...]} (append_run / append_run_event: "item"; append_state:
    "kind", "key", "data"). Answer: {"ok": true, "result": ...} or {"ok": false, "error": {"type", "message"}}.
    The socket is bound when the server is made; a stale socket file is replaced, any other file is refused."""

    def __init__(self, socket_path: Path, writer: LocalWriter, allowed_uids: Sequence[int] = (),
                 roles: Mapping[int, WriterRole] | None = None):
        """roles: peer uid → WriterRole (what that service may write). A uid only in allowed_uids gets the admin role
        (tests and single-user development); production passes roles (goldpaper.cli builds them from the service
        users)."""
        self.socket_path = Path(socket_path)
        self.writer = writer
        self.roles: dict[int, WriterRole] = {int(u): WRITER_ROLES["admin"] for u in allowed_uids}
        self.roles.update({int(u): r for u, r in (roles or {}).items()})
        self.allowed_uids = frozenset(self.roles)
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self.socket_path.exists() or self.socket_path.is_symlink():
            if not stat.S_ISSOCK(self.socket_path.lstat().st_mode):
                raise RuntimeError(f"{self.socket_path} exists and is not a socket: refusing to replace it")
            self.socket_path.unlink()
        self._server = _Server(str(self.socket_path), _Handler)
        self._server.owner = self  # type: ignore[attr-defined]
        os.chmod(self.socket_path, 0o660)

    def role_for(self, uid: int | None) -> WriterRole | None:
        return None if uid is None else self.roles.get(uid)

    def handle_line(self, line: bytes, role: WriterRole | None = None) -> bytes:
        """One request line → one answer line (also used directly in tests). role: the peer's WriterRole (None: an
        in-process caller, the admin role)."""
        try:
            req = json.loads(line)
            op = req.get("op") if isinstance(req, dict) else None
            if op not in _OPS:
                raise ValueError(f"unknown op {op!r}")
            args = _OPS[op](req)
            check_role(role or WRITER_ROLES["admin"], op, args)
            fn = getattr(self.writer, op)
            result = fn(*args) if op == "append_state" else fn(args)
            return _dumps({"ok": True, "result": to_dict(result)})
        except Exception as e:  # noqa: BLE001 (every failure becomes an answer; the server keeps running)
            kind = type(e).__name__ if type(e).__name__ in _ERRORS else (
                "ContractError" if isinstance(e, ContractError) else
                "ValueError" if isinstance(e, (ValueError, KeyError, TypeError)) else "RuntimeError")
            return _dumps({"ok": False, "error": {"type": kind, "message": str(e)[:2000]}})

    def serve_forever(self) -> None:
        self._server.serve_forever(poll_interval=0.5)

    def shutdown(self) -> None:
        """Stop serve_forever (from another thread), close the socket and remove its file."""
        self._server.shutdown()
        self.close()

    def close(self) -> None:
        self._server.server_close()
        try:
            if self.socket_path.exists() and stat.S_ISSOCK(self.socket_path.lstat().st_mode):
                self.socket_path.unlink()
        except FileNotFoundError:
            pass


class WriterClient:
    """StoreWriter over the writer's Unix socket. Same methods and return types as LocalWriter. One connection per
    call; a refused or failed request raises the writer's own error type (ContractError, WriteRefused, ValueError,
    PermissionError) or RuntimeError."""

    def __init__(self, socket_path: Path, timeout_seconds: float = 30.0):
        self.socket_path = Path(socket_path)
        self.timeout_seconds = timeout_seconds

    def _call(self, payload: Mapping[str, Any]) -> Any:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(self.timeout_seconds)
            s.connect(str(self.socket_path))
            s.sendall(_dumps(payload))
            buf = bytearray()
            while not buf.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > MAX_LINE_BYTES:
                    raise RuntimeError("answer from the writer too large")
        if not buf:
            raise RuntimeError("the writer closed the connection without an answer")
        resp = json.loads(bytes(buf))
        if not resp.get("ok"):
            err = resp.get("error") or {}
            raise _ERRORS.get(err.get("type"), RuntimeError)(err.get("message", "writer error"))
        return resp["result"]

    def append_fetch_logs(self, logs: Sequence[FetchLog]) -> list[WriteAck]:
        return [_ack(a) for a in self._call({"op": "append_fetch_logs", "items": [to_dict(x) for x in logs]})]

    def append_observations(self, rows: Sequence[Observation]) -> list[WriteAck]:
        return [_ack(a) for a in self._call({"op": "append_observations", "items": [to_dict(x) for x in rows]})]

    def append_news(self, items: Sequence[NewsItem]) -> list[WriteAck]:
        return [_ack(a) for a in self._call({"op": "append_news", "items": [to_dict(x) for x in items]})]

    def append_records(self, records: Sequence[PendingRecord]) -> list[StoredRecord]:
        return [_stored(r) for r in self._call({"op": "append_records", "items": [to_dict(x) for x in records]})]

    def append_run(self, run: Run) -> Run:
        return _run(self._call({"op": "append_run", "item": to_dict(run)}))

    def append_run_event(self, event: RunEvent) -> RunEvent:
        return from_dict(RunEvent, self._call({"op": "append_run_event", "item": to_dict(event)}))

    def append_state(self, kind: str, key: str, data: Mapping[str, Any]) -> UtcStr:
        return self._call({"op": "append_state", "kind": kind, "key": key, "data": dict(data)})
