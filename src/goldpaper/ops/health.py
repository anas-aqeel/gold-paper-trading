"""Health checks, alerts and the heartbeat (PHASE1 Logs, health and backups).

Every 15 minutes: data age (TT-bar in counter hours, world spot while its market is open, news feeds), disk, clock,
backup age, the record chain, the Claude token's expiry (30, 14, 7, 1 days; the date is admin-entered), the writer,
message delivery, stuck runs and the predictor's egress drop-in. Each check reads only and gives a plain-English
message; one that cannot run fails on its own. ``relay`` sends every alert once when it opens (again at a new limit)
and once when it clears; the heartbeat pings healthchecks.io ('/fail' while a check fails).
"""

from __future__ import annotations

import logging
import re
import shutil
import socket
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Sequence

from goldpaper.config import Settings
from goldpaper.contracts import Registries
from goldpaper.knowledge.reports import NEWS_FEED_KINDS
from goldpaper.output.compose import alert_message
from goldpaper.output.notifier import Outbox, delivery_adapter
from goldpaper.timeutil import (UTC, Clock, fmt_pkt, karachi_date, parse_utc, to_utc_str, world_last_close,
                                world_market_open)
from goldpaper.types import HealthCheck

log = logging.getLogger("goldpaper.health")

TT_SERIES = ("gold.pk.rwp.tt_bar.tola_24k", "sell")
WORLD_SERIES = ("gold.world.spot.usd_oz", "spot")
CLOCK_MEASURE_MAX_HOURS = 2
CHAIN_CHECK_MAX_HOURS = 26
NOTIFY_FAILED_ATTEMPTS = 3
NOTIFY_WAITING_MAX_MINUTES = 30
STUCK_RUN_GRACE_MINUTES = 10
HEARTBEAT_TIMEOUT_SECONDS = 10.0
BACKUP_NAME = re.compile(r"^(\d{8}T\d{6}Z)\.tar\.gz\.age$")
EGRESS_DROPINS = (Path("/etc/systemd/system/goldpaper-run@.service.d/egress.conf"),)
"""The predictor's egress allowlist (deploy/agent-egress.conf), installed as a drop-in for both run instances."""
RELAY = "relay:"

_disk_usage: Callable[[Path], Any] = shutil.disk_usage
"""Indirection so tests can give a full disk without filling one."""


def _minutes(seconds: float) -> str:
    m = int(seconds // 60)
    return f"{m} minute{'s' if m != 1 else ''}" if m < 120 else f"{m // 60} hours" if m < 72 * 60 else \
        f"{m // 1440} days"


def _check(name: str, ok: bool, value: str, limit: str, message: str, now: datetime) -> HealthCheck:
    return HealthCheck(name=name, ok=ok, value=value, limit=limit, message=message, checked_at=to_utc_str(now))


# ------------------------------------------------------------------ the checks

def _tt_bar_age(settings: Settings, store: Any, now: datetime, calendar: Any) -> HealthCheck:
    """Fresh if read ≤ 35 min ago in counter hours; outside them the counter is closed (PHASE1 Data checks)."""
    limit_s, open_now = settings.rules.tt_fresh_seconds, calendar.in_counter_hours(now)
    obs = store.latest_observation(*TT_SERIES, stored_by=to_utc_str(now))
    if obs is None:
        return _check("tt_bar_age", not open_now, "none", _minutes(limit_s), "No TT-bar price has been stored yet."
                      + ("" if open_now else " The counter is closed now."), now)
    age = (now - parse_utc(obs.observed_at)).total_seconds()
    if not open_now:
        return _check("tt_bar_age", True, _minutes(age), "market closed",
                      f"The TT-bar counter is closed; the last price was read {fmt_pkt(obs.observed_at)}.", now)
    ok = age <= limit_s
    return _check("tt_bar_age", ok, _minutes(age), _minutes(limit_s),
                  f"TT-bar price read {_minutes(age)} ago ({fmt_pkt(obs.observed_at, with_date=False)})." if ok else
                  f"TT-bar price is {_minutes(age)} old (limit {_minutes(limit_s)} in counter hours); last read "
                  f"{fmt_pkt(obs.observed_at)}. A run now would make no decision.", now)


def _world_spot_age(settings: Settings, store: Any, now: datetime) -> HealthCheck:
    """Fresh if ≤ 5 min old while its market is open; when it is shut the last close counts."""
    limit_s = settings.rules.world_fresh_seconds
    obs = store.latest_observation(*WORLD_SERIES, stored_by=to_utc_str(now))
    if obs is None:
        return _check("world_spot_age", False, "none", _minutes(limit_s), "No world gold price has been stored yet.",
                      now)
    seen = parse_utc(obs.observed_at)
    age = (now - seen).total_seconds()
    if world_market_open(now):
        ok = age <= limit_s
        return _check("world_spot_age", ok, _minutes(age), _minutes(limit_s),
                      f"World gold read {_minutes(age)} ago." if ok else
                      f"World gold is {_minutes(age)} old while its market is open (limit {_minutes(limit_s)}); "
                      f"last read {fmt_pkt(obs.observed_at)}.", now)
    close = world_last_close(now)
    ok = seen >= close - timedelta(seconds=limit_s)
    return _check("world_spot_age", ok, _minutes(age), "last close",
                  f"World gold market is closed; the last close ({fmt_pkt(close)}) was read." if ok else
                  f"World gold market is closed, but no price was read near its last close ({fmt_pkt(close)}); "
                  f"last read {fmt_pkt(obs.observed_at)}.", now)


def _news_age(settings: Settings, store: Any, now: datetime) -> HealthCheck:
    """A feed is late after news_late_intervals polling intervals: a reminder; late news never stops a run."""
    reg = Registries()
    feeds = [f for f in reg.active_feeds() if f.get("kind") in NEWS_FEED_KINDS and reg.source_active(f["source_id"])]
    late = []
    for f in feeds:
        last = store.last_good_fetch(f["feed_id"])
        if last is None:
            late.append(f"{f['feed_id']} (never fetched)")
        elif (now - parse_utc(last.finished_at)).total_seconds() > \
                settings.rules.news_late_intervals * int(f.get("every_seconds") or 900):
            late.append(f"{f['feed_id']} (last good fetch {fmt_pkt(last.finished_at)})")
    return _check("news_age", not late, f"{len(late)} late", "0 late",
                  f"{len(late)} of {len(feeds)} news feeds are late: {', '.join(late)}. Runs continue; the brief says "
                  f"news is partial." if late else f"All {len(feeds)} news feeds fetched recently.", now)


def _disk_free(settings: Settings, now: datetime) -> HealthCheck:
    limit, usage = settings.rules.disk_free_min_pct, _disk_usage(settings.data_dir)
    pct = int(usage.free * 100 // usage.total) if usage.total else 0
    return _check("disk_free", pct >= limit, f"{pct}%", f"{limit}%",
                  f"Disk space: {pct}% free on the data disk." if pct >= limit else
                  f"Disk space: only {pct}% free on the data disk (limit {limit}%). Backups and new data may "
                  "fail.", now)


def _clock_offset(settings: Settings, store: Any, now: datetime) -> HealthCheck:
    limit, st = settings.rules.clock_skew_alert_seconds, store.state("clock", "offset") or {}
    if st.get("offset_seconds") is None:
        return _check("clock_offset", False, "unknown", f"{limit} s",
                      "The clock has not been compared with internet time yet.", now)
    off, measured = float(st["offset_seconds"]), st["measured_at"]
    if (now - parse_utc(measured)).total_seconds() > CLOCK_MEASURE_MAX_HOURS * 3600:
        return _check("clock_offset", False, f"{off:+.1f} s", f"{limit} s",
                      f"The clock was last compared with internet time {fmt_pkt(measured)}; no newer measurement.", now)
    ok = abs(off) < limit
    return _check("clock_offset", ok, f"{off:+.1f} s", f"{limit} s",
                  f"Clock is {abs(off):.1f} s from internet time." if ok else
                  f"Clock is {abs(off):.1f} s off internet time (limit {limit} s); no new call is made until it is "
                  f"fixed.", now)


def newest_backup(backups_dir: Path) -> tuple[Path, datetime] | None:
    """The newest '<UTC stamp>.tar.gz.age' and its time (from its name, not the file's mtime)."""
    found = [(p, datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC))
             for p in Path(backups_dir).glob("*.tar.gz.age") if (m := BACKUP_NAME.match(p.name))]
    return max(found, key=lambda x: x[1], default=None)


def _backup_age(settings: Settings, now: datetime) -> HealthCheck:
    limit_m, nb = settings.rules.backup_max_age_minutes, newest_backup(settings.backups_dir)
    if nb is None:
        return _check("backup_age", False, "none", f"{limit_m} minutes", "No backup has been made yet.", now)
    age = (now - nb[1]).total_seconds()
    return _check("backup_age", age <= limit_m * 60, _minutes(age), f"{limit_m} minutes",
                  f"Newest backup is {_minutes(age)} old." if age <= limit_m * 60 else
                  f"Newest backup is {_minutes(age)} old (limit {limit_m} minutes); made {fmt_pkt(nb[1])}.", now)


def _chain_verified(store: Any, now: datetime) -> HealthCheck:
    st = store.state("chain", "verify")
    if not st:
        return _check("chain_verified", False, "never", "ok within 26 h",
                      "The record chain has not been checked yet; run goldpaper verify-chain.", now)
    if not st["ok"]:
        return _check("chain_verified", False, "failed", "ok",
                      f"The record chain check failed ({st.get('message') or 'a record does not match its hash'}); "
                      f"new calls are paused until you look at it.", now)
    if (now - parse_utc(st["checked_at"])).total_seconds() > CHAIN_CHECK_MAX_HOURS * 3600:
        return _check("chain_verified", False, "old", "ok within 26 h",
                      f"The record chain was last checked {fmt_pkt(st['checked_at'])}; the daily re-check did not "
                      f"run.", now)
    return _check("chain_verified", True, "ok", "ok within 26 h",
                  f"The record chain checked out ({st['checked']} records).", now)


def token_band(days_left: int, thresholds: Sequence[int]) -> int | None:
    """The alert band: the smallest threshold ≥ days_left (0 once expired); None when no alert is due."""
    return 0 if days_left <= 0 else min((t for t in thresholds if days_left <= t), default=None)


def _token_expiry(settings: Settings, store: Any, now: datetime) -> HealthCheck:
    """The token's expiry date is entered by you (`goldpaper token expires-on`); the token itself is never read."""
    st = store.state("token", "claude")
    if not st:
        return _check("token_expiry_days", False, "unknown", "date entered",
                      "The Claude login token's expiry date has not been entered; run goldpaper token expires-on "
                      "YYYY-MM-DD on the VPS.", now)
    expires = date.fromisoformat(st["expires_on"])
    days, when = (expires - karachi_date(now)).days, f"{expires.day} {expires:%b %Y}"
    band = token_band(days, settings.rules.token_expiry_alert_days)
    if band is None:
        return _check("token_expiry_days", True, f"{days} days", "more than 30 days",
                      f"The Claude login token is good until {when}.", now)
    return _check("token_expiry_days", False, f"{days} days", f"{band} days",
                  (f"The Claude login token has expired ({when}); runs will fail. " if band == 0 else
                   f"The Claude login token expires in {days} day{'s' if days != 1 else ''} (on {when}). ")
                  + "Make a new one with claude setup-token on your own device and enter it on the VPS.", now)


def _notify_delivery(settings: Settings, now: datetime, adapter: str | None = None) -> HealthCheck:
    """Delivery on hold, a message that failed NOTIFY_FAILED_ATTEMPTS times, or (with a sender set up) one waiting
    NOTIFY_WAITING_MAX_MINUTES. A failing check pings '/fail', so healthchecks.io tells you when email is broken.
    adapter: the sender's (default: read past the unit's GOLDPAPER_NOTIFIER=outbox pin, in live mode)."""
    ob = Outbox(settings.outbox_dir)
    if (held := ob.held()) is not None:
        since = fmt_pkt(held["at"]) if held.get("at") else "an unknown time"
        return _check("notify_delivery", False, "on hold", "delivering",
                      f"Message delivery is on hold since {since}: {held.get('detail') or 'no details'} Fix the "
                      "cause, then run sudo goldpaper notify-test (it lifts the hold and sends a test email).", now)
    if not ob.dir("queue").is_dir():
        return _check("notify_delivery", True, "0 stuck", "0 stuck", "No messages are waiting.", now)
    if adapter is None:
        adapter = settings.notifier if settings.mode != "live" or settings.notifier != "outbox" else delivery_adapter()
    waiting = ob.waiting()
    stuck = [w for w in waiting if len(ob.attempts(w.name)) >= NOTIFY_FAILED_ATTEMPTS]
    late = [w for w in waiting if adapter != "outbox"
            and now - parse_utc(w.queued_at or w.message.created_at) > timedelta(minutes=NOTIFY_WAITING_MAX_MINUTES)]
    parts = []
    if stuck:
        parts.append(f"{len(stuck)} message(s) could not be delivered after {NOTIFY_FAILED_ATTEMPTS} tries; the "
                     f"oldest is from {fmt_pkt(stuck[0].message.created_at)}. They stay queued and are retried.")
    if late:
        tries = len(ob.attempts(late[0].name))
        parts.append(f"{len(late)} message(s) have waited more than {NOTIFY_WAITING_MAX_MINUTES} minutes; the oldest "
                     f"since {fmt_pkt(late[0].queued_at or late[0].message.created_at)}, "
                     + (f"with {tries} failed tr{'y' if tries == 1 else 'ies'}." if tries else
                        "and the sender has not tried it: is goldpaper-notify running? Look at: journalctl -u "
                        "goldpaper-notify, then run sudo goldpaper notify-test."))
    value = f"{len(stuck)} stuck" + (f", {len(late)} waiting > {NOTIFY_WAITING_MAX_MINUTES} min" if late else "")
    return _check("notify_delivery", not parts, value, "0 stuck", " ".join(parts) or "Messages are being delivered.",
                  now)


def _agent_egress(settings: Settings, now: datetime) -> HealthCheck:
    """A go-live blocker (PHASE1 Guardrails): the predictor reaches only Anthropic's hosts through a local proxy.
    Checked on the VPS (live mode) only."""
    if settings.mode != "live":
        return _check("agent_egress", True, "not checked", "installed", "Checked on the VPS only.", now)
    missing = [str(p) for p in EGRESS_DROPINS if not p.is_file()]
    if not missing:
        return _check("agent_egress", True, "installed", "installed",
                      "The predictor can reach only Anthropic's hosts through the local proxy.", now)
    return _check("agent_egress", False, "missing", "installed",
                  "The predictor's egress allowlist is not installed, so its sessions can reach the whole internet "
                  "(only its tool list and the guardrail hook keep it in). Install deploy/agent-egress.conf as "
                  f"{', '.join(missing)} once the local proxy is approved.", now)


def _stuck_runs(settings: Settings, store: Any, now: datetime) -> HealthCheck:
    """A daily or retry run still 'started' after the session timeout + 10 min: its runner died. The next start
    closes it; this tells you in the meantime."""
    limit = timedelta(seconds=settings.rules.session_timeout_seconds, minutes=STUCK_RUN_GRACE_MINUTES)
    stuck = [r for r in store.runs(since=to_utc_str(now - timedelta(days=3))) if r.kind in ("daily", "retry")
             and r.status == "started" and now - parse_utc(r.started_at or r.as_of) > limit]
    if not stuck:
        return _check("stuck_runs", True, "0", "0", "No run is stuck.", now)
    return _check("stuck_runs", False, str(len(stuck)), "0",
                  f"The run started at {fmt_pkt(stuck[0].started_at or stuck[0].as_of)} is still marked running after "
                  f"more than {_minutes(limit.total_seconds())}: its runner stopped (out of memory, a timeout or a "
                  "restart). The next run or retry closes it.", now)


def _writer_alive(settings: Settings, now: datetime) -> HealthCheck:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(2.0)
    try:
        s.connect(str(settings.writer_socket))
        ok, msg = True, "The store writer is answering."
    except OSError as e:
        ok, msg = False, (f"The store writer is not answering on its socket ({e.strerror or type(e).__name__}); "
                          "no new prices or news can be saved.")
    finally:
        s.close()
    return _check("writer_alive", ok, "up" if ok else "down", "up", msg, now)


def run_health(settings: Settings, *, store: Any, clock: Clock, calendar: Any) -> list[HealthCheck]:
    """Every check; one that raises becomes a failing check saying so and never hides the others.
    store: data.db.SqliteStoreReader; calendar: timeutil.MarketCalendar."""
    now = clock.now()
    plan: list[tuple[str, Callable[[], HealthCheck]]] = [
        ("tt_bar_age", lambda: _tt_bar_age(settings, store, now, calendar)),
        ("world_spot_age", lambda: _world_spot_age(settings, store, now)),
        ("news_age", lambda: _news_age(settings, store, now)),
        ("disk_free", lambda: _disk_free(settings, now)),
        ("clock_offset", lambda: _clock_offset(settings, store, now)),
        ("backup_age", lambda: _backup_age(settings, now)),
        ("chain_verified", lambda: _chain_verified(store, now)),
        ("token_expiry_days", lambda: _token_expiry(settings, store, now)),
        ("writer_alive", lambda: _writer_alive(settings, now)),
        ("notify_delivery", lambda: _notify_delivery(settings, now)),
        ("stuck_runs", lambda: _stuck_runs(settings, store, now)),
        ("agent_egress", lambda: _agent_egress(settings, now)),
    ]
    out = []
    for name, fn in plan:
        try:
            out.append(fn())
        except Exception as e:  # noqa: BLE001 - one broken check must not hide the others
            log.warning("health check %s could not run: %s", name, type(e).__name__)
            out.append(_check(name, False, "error", "runs", f"The {name} check could not run ({type(e).__name__}).",
                              now))
    return out


# ------------------------------------------------------------------ the one relay

def relay(checks: Sequence[HealthCheck], *, store: Any, writer: Any, notifier: Any, clock: Clock) -> int:
    """Send every alert once when it opens (again at a new limit, e.g. the token bands) and once when it clears: the
    health checks ('health:<name>') and the alert rows other parts write with writer.alert_state (a paused source,
    clock skew seen by a collector, a re-based offset). Rows the runner sent itself (notified_at) are left to it; a row
    a failing check of the same name already covers is not sent twice. Bookkeeping: ('alert', 'relay:<key>').
    An alert is queued before it is recorded (the writer may be the thing that is down); an all-clear is recorded
    first (a writer outage never repeats all-clears). Returns the number of messages queued."""
    states = store.states("alert") or {}
    failing = {c.name for c in checks if not c.ok}
    rows = {k: v for k, v in states.items() if not k.startswith(RELAY) and not v.get("notified_at")
            and k not in failing}
    rows |= {f"health:{c.name}": {"open": not c.ok, "text": c.message, "limit": c.limit} for c in checks}
    sent = 0
    for key, row in sorted(rows.items()):
        mine, now = states.get(RELAY + key) or {}, to_utc_str(clock.now())
        text, limit = row.get("text") or f"Alert {key} (no details recorded).", row.get("limit")
        if row.get("open"):
            if mine.get("open") and (mine.get("opened_at"), mine.get("limit")) == (row.get("opened_at"), limit):
                continue
            res = notifier.send(alert_message(key=f"{key}#{limit}" if limit else key, text=text, cleared=False,
                                              clock=clock))
            if not res.ok:
                log.warning("alert %s could not be queued: %s", key, res.detail)
                continue
            sent += res.detail != "duplicate"
            _record(writer, RELAY + key, {"open": True, "opened_at": row.get("opened_at"), "limit": limit,
                                          "notified_at": now})
        elif mine.get("open") and _record(writer, RELAY + key, {"open": False, "opened_at": mine.get("opened_at"),
                                                                "limit": None, "notified_at": now}):
            sent += bool(notifier.send(alert_message(key=key, text=text, cleared=True, clock=clock)).ok)
    return sent


def _record(writer: Any, key: str, data: dict) -> bool:
    try:
        writer.append_state("alert", key, data)
        return True
    except Exception as e:  # noqa: BLE001 - the writer may be the thing that is down
        log.warning("alert state %s could not be saved (%s)", key, type(e).__name__)
        return False


def heartbeat(ping_url: str | None, *, ok: bool, transport: Any) -> bool:
    """GET <ping_url> (or <ping_url>/fail), 10 s timeout; False on any failure (logged, never raised). The URL is a
    secret: never logged. Only https URLs are pinged."""
    if not ping_url or not ping_url.lower().startswith("https://"):
        log.warning("heartbeat: no https ping URL configured (secret healthchecks_ping_url); nothing sent")
        return False
    try:
        status, _, _ = transport(ping_url.rstrip("/") + ("" if ok else "/fail"),
                                 {"User-Agent": "goldpaper-heartbeat"}, HEARTBEAT_TIMEOUT_SECONDS)
    except Exception as e:  # noqa: BLE001 - a heartbeat never raises
        log.warning("heartbeat: ping failed (%s)", type(e).__name__)
        return False
    if not 200 <= int(status) < 300:
        log.warning("heartbeat: ping answered HTTP %s", status)
        return False
    return True
