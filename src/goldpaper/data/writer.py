"""The single store writer (PHASE1 flow 3–4, Store): checks values, sets each row's status and stored time, dedupes
news, appends records to the one chain.

- ``LocalWriter``: in-process over a sqlite3 connection (the writer service's core, tests, the installer);
- ``WriterServer``: serves a LocalWriter on settings.writer_socket (JSON lines), checking each peer's uid (SO_PEERCRED)
  against its least-privilege role;
- ``WriterClient``: the StoreWriter every other service uses, over that socket.
A writer on the live store refuses rows and records whose mode is not 'live' (they belong in the replay store).
Article text (Q6) is a content-addressed file under settings.articles_dir; rows hold only text_ref and text_sha256.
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
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Protocol, Sequence

from goldpaper.config import Rules
from goldpaper.contracts import (ContractError, Registries, bytes_hash, canonical_bytes, chain_hash, content_hash, dec,
                                 problem, validate)
from goldpaper.data import checks, dedupe
from goldpaper.data.db import SqliteStoreReader, from_plain, insert, read_article
from goldpaper.ids import is_id
from goldpaper.timeutil import Clock, MarketCalendar, is_utc_str, parse_utc, to_utc_str, world_market_open
from goldpaper.types import (OBS_FLAGS, FetchLog, NewsItem, Observation, PendingRecord, PriceQuote, Run, RunEvent,
                             StoredRecord, UtcStr, WriteAck, to_dict)

FETCH_OUTCOMES = ("ok", "not_modified", "http_error", "network_error", "bad_content", "robots_disallowed",
                  "source_inactive", "source_paused", "rate_limited", "skipped_overlap")
RUN_MODES = ("live", "replay", "backfill", "test")
STATE_KIND = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
CLOCK_OFFSET_MAX_AGE = timedelta(hours=1)   # an older clock measurement no longer flags new rows
HELD_LOOKBACK_ROWS = 200                    # how far back the 'held on two readings' rule looks
MAX_LINE_BYTES = 32 * 1024 * 1024           # one socket request at most 32 MB
RECORD_ID_FIELDS = {"prediction": "prediction_id", "report": "report_id", "snapshot": "snapshot_id",
                    "receipt": "receipt_id", "outcome": "outcome_id", "lesson_proposal": "proposal_id"}
"""The body field that must equal a record's id (goldpaper.records.chain reads it too)."""
_STORED_FIELDS = frozenset(f.name for f in dataclasses.fields(StoredRecord)) - {"body"}


class WriteRefused(ContractError):
    """The writer refused a whole request: a non-live record for the live store, a malformed run, event or state."""


class StoreWriter(Protocol):
    def append_fetch_logs(self, logs: Sequence[FetchLog]) -> list[WriteAck]: ...

    def append_observations(self, rows: Sequence[Observation]) -> list[WriteAck]:
        """Checks each row (goldpaper.data.checks) and keeps it with its status; only a malformed row is rejected."""
        ...

    def append_news(self, items: Sequence[NewsItem]) -> list[WriteAck]:
        """Known fixed_id and fingerprint → skipped; known fixed_id, new fingerprint → version n+1; else 1."""
        ...

    def append_records(self, records: Sequence[PendingRecord]) -> list[StoredRecord]:
        """Appends to the one chain in one transaction, filling stored_at, prev_hash, hash and links; all or nothing."""
        ...

    def append_run(self, run: Run) -> Run: ...

    def append_run_event(self, event: RunEvent) -> RunEvent:
        """seq must be the run's last + 1; the writer sets prev_hash and hash."""
        ...

    def append_state(self, kind: str, key: str, data: Mapping[str, Any]) -> UtcStr:
        """Operational state, the latest row wins: ('source', id) pauses, ('robots', host), ('clock', 'offset'),
        ('alert', key), ('chain', 'verify'), ('budget', ...), ('token', 'claude'), ('backoff' | 'cursor', feed)."""
        ...


def alert_state(store: Any, key: str, text: str, *, is_open: bool, at: UtcStr,
                **extra: Any) -> tuple[str, str, dict] | None:
    """The ('alert', key, data) state row that opens (is_open) or clears an alert, or None when it is already so.
    Ops relays alert rows to you (health.relay_state_alerts)."""
    current = store.state("alert", key) or {}
    if bool(current.get("open")) == is_open:
        return None
    return "alert", key, {"open": is_open, "text": text, "opened_at": at if is_open else current.get("opened_at"),
                          "cleared_at": None if is_open else at, **extra}


# ------------------------------------------------------------------ article text files (Q6)

def article_text_ref(text_sha256: str) -> str:
    """'<2 hex>/<64 hex>.txt' under settings.articles_dir."""
    hexd = text_sha256.removeprefix("sha256:")
    return f"{hexd[:2]}/{hexd}.txt"


def stage_article_text(articles_dir: Path, text: str) -> tuple[str, str]:
    """Write an article's text once, content-addressed (temp file + rename), and return (text_ref, text_sha256)."""
    data = text.encode("utf-8")
    sha = bytes_hash(data)
    path = Path(articles_dir) / article_text_ref(sha)
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
    return article_text_ref(sha), sha


def prune_article_texts(articles_dir: Path, *, clock: Clock, days: int) -> int:
    """Delete article texts older than `days` (Q6: 90) by modification time; rows are never touched. → how many."""
    cutoff = clock.now().timestamp() - days * 86400
    old = [p for p in Path(articles_dir).glob("*/*.txt") if p.stat().st_mtime < cutoff]
    for p in old:
        p.unlink()
    return len(old)


# ------------------------------------------------------------------ the in-process writer

class LocalWriter:
    """StoreWriter over one read-write connection (db.connect_rw); every write is its own BEGIN IMMEDIATE transaction,
    under one lock (the WriterServer serves several clients). live_store: refuse every mode but 'live'."""

    def __init__(self, conn: sqlite3.Connection, *, clock: Clock, registries: Registries, rules: Rules,
                 calendar: MarketCalendar, articles_dir: Path, live_store: bool = True):
        conn.isolation_level = None
        self.conn, self.clock, self.registries, self.rules, self.calendar = conn, clock, registries, rules, calendar
        self.articles_dir, self.live_store = Path(articles_dir), live_store
        self.reader = SqliteStoreReader(conn, articles_dir=self.articles_dir)
        self._lock = threading.RLock()

    @contextmanager
    def _tx(self) -> Iterator[UtcStr]:
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield to_utc_str(self.clock.now())
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            self.conn.execute("COMMIT")

    def _mode_problem(self, mode: str) -> str | None:
        if mode not in RUN_MODES:
            return f"unknown mode {mode!r}"
        return f"a {mode} row or record never goes to the live store (use the replay store)" \
            if self.live_store and mode != "live" else None

    def _reject(self, row: Any, code: str, message: str, field: str | None = None) -> WriteAck:
        return WriteAck(record_id=getattr(row, dataclasses.fields(row)[0].name), action="rejected",
                        problem=problem(code, message, field=field, reg=self.registries))

    def _append_rows(self, rows: Sequence[Any], table: str,
                     check: Callable[[Any, UtcStr], WriteAck | tuple[Any, str | None]]) -> list[WriteAck]:
        """One transaction. check(row, stored_at) → a WriteAck (rejected, skipped) or (the row as stored, status)."""
        acks = []
        with self._tx() as stored_at:
            for row in rows:
                got = check(row, stored_at)
                if isinstance(got, tuple):
                    try:
                        insert(self.conn, table, got[0])
                        got = WriteAck(record_id=getattr(row, dataclasses.fields(row)[0].name), action="stored",
                                       stored_at=stored_at, status=got[1])
                    except sqlite3.IntegrityError as e:
                        got = self._reject(row, "UNKNOWN_VALUE", f"not stored: {e}")
                acks.append(got)
        return acks

    # --- fetch logs
    def append_fetch_logs(self, logs: Sequence[FetchLog]) -> list[WriteAck]:
        def check(log: FetchLog, stored_at: UtcStr) -> WriteAck | tuple[FetchLog, None]:
            if not (is_id(log.fetch_id, "fch") and log.feed_id and log.source_id and log.collector
                    and log.outcome in FETCH_OUTCOMES and is_utc_str(log.started_at) and is_utc_str(log.finished_at)):
                return self._reject(log, "UNKNOWN_VALUE", "a fch_ id, feed_id, source_id, collector, a known outcome "
                                                          "and UTC started_at and finished_at are required")
            return dataclasses.replace(log, stored_at=stored_at), None
        return self._append_rows(logs, "fetch_log", check)

    # --- observations
    def append_observations(self, rows: Sequence[Observation]) -> list[WriteAck]:
        # World spot and the dollar first, so local prices in the same batch are checked against the same read.
        first = (checks.WORLD_SERIES, checks.FX_SERIES)
        order = sorted(range(len(rows)), key=lambda i: ((rows[i].name, rows[i].side) not in first, i))
        acks = self._append_rows([rows[i] for i in order], "observation", self._check_observation)
        return [acks[order.index(i)] for i in range(len(rows))]

    def _check_observation(self, obs: Observation, stored_at: UtcStr) -> WriteAck | tuple[Observation, str]:
        if bad := self._observation_problem(obs):
            return self._reject(obs, *bad)
        final = self._checked(obs, stored_at)
        return final, final.status

    def _observation_problem(self, obs: Observation) -> tuple[str, str, str] | None:
        """(code, message, field) when the row is malformed and must be rejected, else None."""
        metric = self.registries.metric(obs.name) or {}
        if not is_id(obs.observation_id, "obs"):
            return "UNKNOWN_VALUE", f"observation_id {obs.observation_id!r} is not an obs_ id", "observation_id"
        if metric.get("status") != "active":
            return "UNKNOWN_VALUE", f"{obs.name} is not an active metric in metrics.json", "name"
        if obs.side not in metric["sides"]:
            return "UNKNOWN_VALUE", f"side {obs.side!r} is not one of {metric['sides']} for {obs.name}", "side"
        if obs.unit != metric["unit"]:
            return "UNIT_SUSPECT", f"unit {obs.unit!r} is not {metric['unit']!r} for {obs.name}", "unit"
        if not self.registries.source_active(obs.source_id):
            return "UNKNOWN_VALUE", f"source {obs.source_id!r} is not active in sources.json", "source_id"
        try:
            dec(obs.value if isinstance(obs.value, str) else None)
        except (TypeError, ValueError):
            return "UNKNOWN_VALUE", f"value {obs.value!r} is not a decimal string", "value"
        for f in ("observed_at", "fetched_at", "available_at"):
            if not is_utc_str(getattr(obs, f)):
                return "UNKNOWN_VALUE", f"{f} must be UTC 'YYYY-MM-DDTHH:MM:SSZ'", f
        if obs.source_ts is not None and not is_utc_str(obs.source_ts):
            return "NO_TIMEZONE", "source_ts must be a UTC time or null (never a guessed zone)", "source_ts"
        if unknown := [f for f in obs.flags if f not in OBS_FLAGS]:
            return "UNKNOWN_VALUE", f"unknown flags {unknown}", "flags"
        return ("UNKNOWN_VALUE", mp, "mode") if (mp := self._mode_problem(obs.mode)) else None

    def _held_since(self, obs: Observation) -> Observation | None:
        """The earliest reading of an unbroken run of this value from this source, if ≥ change_hold_minutes older
        (the 'holds on two readings 30 min apart' rule)."""
        rows = self.reader.select(Observation, "observation", [
            ("name = ?", obs.name), ("side = ?", obs.side), ("source_id = ?", obs.source_id), ("mode = ?", obs.mode),
            ("observed_at <= ?", obs.observed_at)], "observed_at DESC, stored_at DESC", HELD_LOOKBACK_ROWS)
        earliest = None
        for r in rows:
            if dec(r.value) != dec(obs.value):
                break
            earliest = r
        hold = timedelta(minutes=self.rules.change_hold_minutes)
        return earliest if earliest and parse_utc(earliest.observed_at) <= parse_utc(obs.observed_at) - hold else None

    def _clock_offset(self, now: datetime) -> float | None:
        st = self.reader.state("clock", "offset") or {}
        if st.get("offset_seconds") is None or now - parse_utc(st["measured_at"]) > CLOCK_OFFSET_MAX_AGE:
            return None
        return float(st["offset_seconds"])

    def _context(self, obs: Observation) -> dict[str, Observation | None]:
        """What the checks compare a new row with: its series' last usable value, world spot and the dollar now and
        at that value, and another source's reading of the same thing."""
        def usable(name: str, side: str, **kw: Any) -> Observation | None:
            return self.reader.latest_observation(name, side, mode=obs.mode, usable=True, **kw)
        previous = usable(obs.name, obs.side, observed_by=obs.observed_at)
        at = previous.observed_at if previous else None
        second, t = None, parse_utc(obs.observed_at)
        if (obs.name, obs.side) == checks.WORLD_SERIES:
            window = timedelta(seconds=self.rules.world_fresh_seconds)
            second = usable(obs.name, obs.side, other_source=obs.source_id, observed_from=to_utc_str(t - window),
                            observed_by=to_utc_str(t + window))
        elif obs.name in checks.ASSOCIATION_SERIES and obs.session_date:
            second = usable(obs.name, obs.side, other_source=obs.source_id, session_date=obs.session_date)
        return {"previous": previous, "world": usable(*checks.WORLD_SERIES, observed_by=obs.observed_at),
                "fx": usable(*checks.FX_SERIES, observed_by=obs.observed_at),
                "prev_world": usable(*checks.WORLD_SERIES, observed_by=at) if at else None,
                "prev_fx": usable(*checks.FX_SERIES, observed_by=at) if at else None, "second_source": second}

    def _checked(self, obs: Observation, stored_at: UtcStr) -> Observation:
        """The row as stored: the checks, market-closed flags, freshness at the write time, stored_at."""
        now = parse_utc(stored_at)
        verdict = checks.check_observation(obs, **self._context(obs), held_since=self._held_since(obs), now=now,
                                           clock_skew_seconds=self._clock_offset(now), rules=self.rules)
        flags, status, reason = list(verdict.flags), verdict.status, verdict.reason
        if (obs.name in checks.COUNTER_SERIES and not self.calendar.in_counter_hours(obs.observed_at)) or \
                (obs.name == checks.WORLD_SERIES[0] and not world_market_open(obs.observed_at)):
            flags.append("market_closed")
        quote = PriceQuote(observation_id=obs.observation_id, name=obs.name, side=obs.side, value=obs.value,
                           unit=obs.unit, source_id=obs.source_id, observed_at=obs.observed_at, stored_at=stored_at,
                           status=status, flags=tuple(flags))
        if status != "suspect" and checks.freshness(quote, at=now, calendar=self.calendar, rules=self.rules) == "stale":
            status = "stale"
            reason = f"{reason + ' ' if reason else ''}Already older than its freshness limit when stored " \
                     f"(value time {obs.observed_at})."
        extra = {**obs.extra, "checks": dict(verdict.details)} if verdict.details else dict(obs.extra)
        return dataclasses.replace(obs, stored_at=stored_at, status=status, flags=tuple(dict.fromkeys(flags)),
                                   reason=reason, extra=extra)

    # --- news
    def append_news(self, items: Sequence[NewsItem]) -> list[WriteAck]:
        return self._append_rows(items, "news_item", self._check_news)

    def _check_news(self, item: NewsItem, stored_at: UtcStr) -> WriteAck | tuple[NewsItem, str]:
        if bad := self._news_problem(item):
            return self._reject(item, "UNKNOWN_VALUE", bad)
        versions = [v for v in self.reader.news_versions(item.source_id, item.fixed_id) if v.mode == item.mode]
        if known := next((v for v in versions if v.fingerprint == item.fingerprint), None):
            return WriteAck(record_id=item.item_id, action="skipped", status=known.item_id)
        text = read_article(self.articles_dir, item.text_ref)     # kept only when the staged file matches its hash
        text_ok = text is not None and bytes_hash(text.encode("utf-8")) == item.text_sha256
        final = dataclasses.replace(item, version=len(versions) + 1, stored_at=stored_at,
                                    first_stored_at=versions[0].first_stored_at if versions else stored_at,
                                    text_ref=item.text_ref if text_ok else None)
        return dataclasses.replace(final, is_old=dedupe.is_old(final, self.rules)), "updated" if versions else "new"

    def _news_problem(self, item: NewsItem) -> str | None:
        feed = self.registries.feed(item.feed_id) or {}
        if not is_id(item.item_id, "nws"):
            return f"item_id {item.item_id!r} is not a nws_ id"
        if not self.registries.source_active(item.source_id):
            return f"source {item.source_id!r} is not active in sources.json"
        if feed.get("source_id") != item.source_id:
            return f"feed {item.feed_id!r} is not a feed of {item.source_id!r} in feeds.json"
        if not (item.fixed_id and item.fingerprint and item.title):
            return "fixed_id, fingerprint and title are required"
        if not (is_utc_str(item.fetched_at) and is_utc_str(item.available_at)) or \
                any(v is not None and not is_utc_str(v) for v in (item.published_at, item.modified_at)):
            return "times must be UTC 'YYYY-MM-DDTHH:MM:SSZ' (published and modified may be null, never guessed)"
        return self._mode_problem(item.mode)

    # --- records: the one chain
    def append_records(self, records: Sequence[PendingRecord]) -> list[StoredRecord]:
        out: list[StoredRecord] = []
        if not records:
            return out
        with self._tx() as stored_at:
            head = self.reader.chain_head()
            prev, seq = (head.hash, head.seq) if head else (None, 0)
            for rec in records:
                body = self._record_body(rec, out, stored_at, prev)
                h = chain_hash(prev, body)
                if "hash" in body and "hash" not in rec.links:
                    body["hash"] = h
                if body.get("contract") and body.get("schema_version") and (errors := validate(body)):
                    raise ContractError(f"{rec.record_type} {rec.record_id}: " + "; ".join(errors[:5]))
                seq += 1
                stored = StoredRecord(seq=seq, record_type=rec.record_type, record_id=rec.record_id, body=body,
                                      stored_at=stored_at, prev_hash=prev, hash=h, run=rec.run, as_of=rec.as_of,
                                      content_hash=content_hash({k: v for k, v in body.items() if k != "hash"}),
                                      available_at=stored_at)
                try:
                    insert(self.conn, "record", stored)
                except sqlite3.IntegrityError as e:
                    raise ContractError(f"record {rec.record_id} not stored: {e}") from e
                out.append(stored)
                prev = h
        return out

    def _record_body(self, rec: PendingRecord, earlier: list[StoredRecord], stored_at: UtcStr,
                     prev: str | None) -> dict:
        """The body as chained: links filled from earlier records of the batch, then stored_at and prev_hash."""
        if not rec.record_type or not rec.record_id:
            raise ContractError("record_type and record_id are required")
        if mp := self._mode_problem(rec.run.mode if rec.run else "live"):
            raise WriteRefused(f"record {rec.record_id}: {mp}")
        if rec.as_of is not None and not is_utc_str(rec.as_of):
            raise ContractError(f"record {rec.record_id}: as_of must be UTC 'YYYY-MM-DDTHH:MM:SSZ'")
        id_field = RECORD_ID_FIELDS.get(rec.record_type)
        if id_field in rec.body and rec.body[id_field] != rec.record_id:
            raise ContractError(f"record {rec.record_id}: its body's {id_field} must be the record id")
        body = copy.deepcopy(dict(rec.body))
        for name, (idx, attr) in rec.links.items():
            if not (isinstance(idx, int) and 0 <= idx < len(earlier)):
                raise ContractError(f"record {rec.record_id}: link {name} must point to an earlier record of the batch")
            src = earlier[idx]
            if attr not in _STORED_FIELDS and attr not in src.body:
                raise ContractError(f"record {rec.record_id}: link {name} names unknown field {attr!r}")
            body[name] = getattr(src, attr) if attr in _STORED_FIELDS else copy.deepcopy(src.body[attr])
        for name, value in (("stored_at", stored_at), ("prev_hash", prev)):
            if name in body and name not in rec.links:      # a field filled by a link is never overwritten
                body[name] = value
        return body

    # --- runs, the run log, state
    def append_run(self, run: Run) -> Run:
        if not (is_id(run.run_id, "run") and is_id(run.root_run_id, "run")):
            raise WriteRefused("run_id and root_run_id must be run_ ids")
        if mp := self._mode_problem(run.mode):
            raise WriteRefused(f"run {run.run_id}: {mp}")
        times = (run.scheduled_for, run.as_of, run.started_at, run.finished_at)
        if not is_utc_str(run.scheduled_for) or any(t is not None and not is_utc_str(t) for t in times):
            raise WriteRefused(f"run {run.run_id}: times must be UTC 'YYYY-MM-DDTHH:MM:SSZ'")
        with self._tx() as stored_at:
            insert(self.conn, "run", run, stored_at=stored_at)
        return run

    def append_run_event(self, event: RunEvent) -> RunEvent:
        if not is_utc_str(event.ts):
            raise WriteRefused(f"run event {event.run_id}#{event.seq}: ts must be UTC 'YYYY-MM-DDTHH:MM:SSZ'")
        with self._tx() as stored_at:
            last = self.conn.execute("SELECT seq, hash FROM run_event WHERE run_id = ? ORDER BY seq DESC LIMIT 1",
                                     (event.run_id,)).fetchone() or (0, None)
            if event.seq != last[0] + 1:
                raise WriteRefused(f"run log {event.run_id}: seq {event.seq} must be {last[0] + 1}")
            ev = dataclasses.replace(event, prev_hash=last[1], hash=None)
            ev = dataclasses.replace(ev, hash=chain_hash(last[1], to_dict(ev)))
            insert(self.conn, "run_event", ev, stored_at=stored_at)
        return ev

    def append_state(self, kind: str, key: str, data: Mapping[str, Any]) -> UtcStr:
        if not (isinstance(kind, str) and STATE_KIND.match(kind) and isinstance(key, str) and 0 < len(key) <= 200
                and isinstance(data, Mapping)):
            raise WriteRefused("state needs a short lower-case kind, a key of 1–200 characters and an object")
        with self._tx() as stored_at:
            self.conn.execute("INSERT INTO state (kind, key, data, stored_at) VALUES (?,?,?,?)",
                              (kind, key, canonical_bytes(dict(data)).decode("utf-8"), stored_at))
        return stored_at


# ------------------------------------------------------------------ least privilege per service user

@dataclass(frozen=True)
class WriterRole:
    """What one service user may write: ops (writer methods), record_types / state_kinds (None = any), and guard,
    an extra rule on append_state's (kind, key, data) returning a refusal or None."""
    name: str
    ops: frozenset[str]
    record_types: frozenset[str] | None = None
    state_kinds: frozenset[str] | None = None
    guard: Callable[[str, str, Mapping[str, Any]], str | None] | None = None


_OPS = {"append_fetch_logs": FetchLog, "append_observations": Observation, "append_news": NewsItem,
        "append_records": PendingRecord, "append_run": Run, "append_run_event": RunEvent, "append_state": None}
_ERRORS: dict[str, type[Exception]] = {"WriteRefused": WriteRefused, "ContractError": ContractError,
                                       "ValueError": ValueError, "PermissionError": PermissionError}
WRITER_ROLES: dict[str, WriterRole] = {
    # collectors and the checks engine: fetch logs, prices, news, outcomes, and the state they keep
    "collector": WriterRole("collector", frozenset(set(_OPS) - {"append_run", "append_run_event"}),
                            frozenset({"outcome"}), frozenset({"source", "robots", "clock", "alert", "backoff",
                                                               "cursor"}),
                            lambda k, _key, d: "a collector may pause a source, never resume one (you resume it with "
                            "`goldpaper source resume`)" if k == "source" and not d.get("paused") else None),
    # the daily run: its run rows and events, the predictor's records, the budget governor's state
    "agent": WriterRole("agent", frozenset({"append_records", "append_run", "append_run_event", "append_state"}),
                        frozenset({"report", "prediction", "snapshot", "receipt", "lesson_proposal"}),
                        frozenset({"budget"}),
                        lambda k, key, d: "the agent may stop all runs, never lift a stop (you clear it with "
                        "`goldpaper budget clear-stop`)" if (k, key) == ("budget", "stop_all") and not d.get("active")
                        else None),
    # health, weekly and the notifier (internet-facing): alert rows only
    "sender": WriterRole("sender", frozenset({"append_state"}), frozenset(), frozenset({"alert"})),
    # the writer's own user (verify-chain, backups, your admin commands): everything
    "admin": WriterRole("admin", frozenset(_OPS)),
}


def check_role(role: WriterRole, op: str, args: Any) -> None:
    """Raise PermissionError when `role` may not make this request (op and its decoded arguments)."""
    if op not in role.ops:
        raise PermissionError(f"the {role.name} service may not call {op}")
    if op == "append_records" and role.record_types is not None:
        if bad := sorted({p.record_type for p in args} - role.record_types):
            raise PermissionError(f"the {role.name} service may not write {', '.join(bad)} records")
    if op == "append_state":
        kind, key, data = args
        if role.state_kinds is not None and kind not in role.state_kinds:
            raise PermissionError(f"the {role.name} service may not write {kind!r} state")
        if role.guard and (why := role.guard(kind, key, data if isinstance(data, Mapping) else {})):
            raise PermissionError(why)


# ------------------------------------------------------------------ the socket service (JSON lines)

def _dumps(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8") + b"\n"


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        owner: WriterServer = self.server.owner  # type: ignore[attr-defined]
        opt = getattr(socket, "SO_PEERCRED", None)
        uid = struct.unpack("3i", self.connection.getsockopt(socket.SOL_SOCKET, opt, struct.calcsize("3i")))[1] \
            if opt else None
        role = owner.roles.get(uid) if uid is not None else None
        if role is None:
            self.wfile.write(_dumps({"ok": False, "error": {"type": "PermissionError",
                                                            "message": "this user may not write to the store"}}))
            return
        while line := self.rfile.readline(MAX_LINE_BYTES + 1):
            if len(line) > MAX_LINE_BYTES:
                self.wfile.write(_dumps({"ok": False, "error": {"type": "ValueError", "message": "request too large"}}))
                return
            self.wfile.write(owner.handle_line(line, role=role))
            self.wfile.flush()


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class WriterServer:
    """Serves a LocalWriter on a Unix socket (mode 0660) to peers whose uid has a role. One JSON request per line:
    {"op": ..., "items": [...]} ("item" for a run or event; "kind", "key", "data" for state) → {"ok": true, "result"}
    or {"ok": false, "error": {"type", "message"}}. A stale socket file is replaced, any other file refused."""

    def __init__(self, socket_path: Path, writer: LocalWriter, allowed_uids: Sequence[int] = (),
                 roles: Mapping[int, WriterRole] | None = None):
        """roles: peer uid → WriterRole (production, from the service users); allowed_uids get the admin role."""
        self.socket_path, self.writer = Path(socket_path), writer
        self.roles = {int(u): WRITER_ROLES["admin"] for u in allowed_uids} | \
            {int(u): r for u, r in (roles or {}).items()}
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self.socket_path.is_symlink() or self.socket_path.exists():
            if not stat.S_ISSOCK(self.socket_path.lstat().st_mode):
                raise RuntimeError(f"{self.socket_path} exists and is not a socket: refusing to replace it")
            self.socket_path.unlink()
        self._server = _Server(str(self.socket_path), _Handler)
        self._server.owner = self  # type: ignore[attr-defined]
        os.chmod(self.socket_path, 0o660)

    def handle_line(self, line: bytes, role: WriterRole | None = None) -> bytes:
        """One request line → one answer line; role None is an in-process caller (admin)."""
        try:
            req = json.loads(line)
            op = req.get("op") if isinstance(req, dict) else None
            if op not in _OPS:
                raise ValueError(f"unknown op {op!r}")
            cls = _OPS[op]
            args = (req["kind"], req["key"], req["data"]) if cls is None else \
                [from_plain(cls, x) for x in req["items"]] if "items" in req else from_plain(cls, req["item"])
            check_role(role or WRITER_ROLES["admin"], op, args)
            fn = getattr(self.writer, op)
            return _dumps({"ok": True, "result": to_dict(fn(*args) if cls is None else fn(args))})
        except Exception as e:  # noqa: BLE001 (every failure becomes an answer; the server keeps running)
            kind = type(e).__name__ if type(e).__name__ in _ERRORS else "ContractError" \
                if isinstance(e, ContractError) else "ValueError" if isinstance(e, (ValueError, KeyError, TypeError)) \
                else "RuntimeError"
            return _dumps({"ok": False, "error": {"type": kind, "message": str(e)[:2000]}})

    def serve_forever(self) -> None:
        self._server.serve_forever(poll_interval=0.5)

    def shutdown(self) -> None:
        """Stop serve_forever (from another thread), close the socket and remove its file."""
        self._server.shutdown()
        self.close()

    def close(self) -> None:
        self._server.server_close()
        if self.socket_path.exists() and stat.S_ISSOCK(self.socket_path.lstat().st_mode):
            self.socket_path.unlink()


class WriterClient:
    """StoreWriter over the writer's socket; one connection per call. A refusal raises the writer's own error type
    (ContractError, WriteRefused, ValueError, PermissionError) or RuntimeError."""

    def __init__(self, socket_path: Path, timeout_seconds: float = 30.0):
        self.socket_path, self.timeout_seconds = Path(socket_path), timeout_seconds

    def _call(self, payload: Mapping[str, Any]) -> Any:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(self.timeout_seconds)
            s.connect(str(self.socket_path))
            s.sendall(_dumps(payload))
            buf = bytearray()
            while not buf.endswith(b"\n") and (chunk := s.recv(65536)):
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

    def _items(self, op: str, items: Sequence[Any], cls: type) -> list:
        return [from_plain(cls, x) for x in self._call({"op": op, "items": [to_dict(i) for i in items]})]

    def append_fetch_logs(self, logs: Sequence[FetchLog]) -> list[WriteAck]:
        return self._items("append_fetch_logs", logs, WriteAck)

    def append_observations(self, rows: Sequence[Observation]) -> list[WriteAck]:
        return self._items("append_observations", rows, WriteAck)

    def append_news(self, items: Sequence[NewsItem]) -> list[WriteAck]:
        return self._items("append_news", items, WriteAck)

    def append_records(self, records: Sequence[PendingRecord]) -> list[StoredRecord]:
        return self._items("append_records", records, StoredRecord)

    def append_run(self, run: Run) -> Run:
        return from_plain(Run, self._call({"op": "append_run", "item": to_dict(run)}))

    def append_run_event(self, event: RunEvent) -> RunEvent:
        return from_plain(RunEvent, self._call({"op": "append_run_event", "item": to_dict(event)}))

    def append_state(self, kind: str, key: str, data: Mapping[str, Any]) -> UtcStr:
        return self._call({"op": "append_state", "kind": kind, "key": key, "data": dict(data)})
