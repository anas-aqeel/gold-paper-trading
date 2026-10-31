"""Health checks and the heartbeat. Owner: builder 'ops'.

PHASE1 Logs, health and backups: a health check every 15 min covers data age, disk, clock and backup age; anything
past its limit → an alert through the notifier (again when cleared); each check pings healthchecks.io (its URL is a
secret: config.read_secret('healthchecks_ping_url')); if the pings stop, healthchecks.io alerts you. Session runner:
token expiry alerts 30, 14, 7 and 1 days before (the expiry date is admin-entered state, never the token). DESIGN §8
alerts: data age per series while its market is open, disk, clock, backup or restore failures, chain-verify failures,
auth and terminal errors, governor lockouts, an unexpected Claude Code version or policy-file change.

The checks only read: the store (StoreReader), the backup folder's file names and the disk. Each check returns a
HealthCheck with a plain-English message; one check that cannot run fails on its own and never hides the others.
``alerts_for`` turns changes into messages: a newly failing check opens an alert (state row ('alert',
'health:<name>')) and sends it once; a check that passes again clears it and sends the all-clear. The Claude-token
check moves through bands (30, 14, 7, 1 days, expired), and each new band is sent once. ``relay_state_alerts``
delivers the alert rows other parts write (a paused source, clock skew seen by a collector, a re-based association
offset), once when opened and once when cleared.
(Auth errors, governor lockouts and startup-check mismatches are alerted by the runner when they happen.)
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
from goldpaper.output.compose import alert_message
from goldpaper.timeutil import (UTC, Clock, fmt_pkt, karachi_date, parse_utc, to_utc_str, world_last_close,
                                world_market_open)
from goldpaper.types import HealthCheck

log = logging.getLogger("goldpaper.health")

TT_SERIES = ("gold.pk.rwp.tt_bar.tola_24k", "sell")
WORLD_SERIES = ("gold.world.spot.usd_oz", "spot")
NEWS_KINDS = ("rss", "wp_rest", "gdelt_doc")
NEWS_LATE_FACTOR = 4
"""A news feed is late when its last good fetch is older than 4 polling intervals (1 h for the 15-min feeds, 4 h for
GDELT). News being late never stops a run (the brief says 'partial'), so this is a reminder, not a gate. The check reads
Rules.news_late_intervals (the same 4; moved into config at integration); this name stays for importers."""
CLOCK_MEASURE_MAX_HOURS = 2
"""The clock offset must have been measured (by the collectors, from HTTPS Date headers) within 2 hours."""
CHAIN_CHECK_MAX_HOURS = 26
"""verify-chain runs daily; a result older than 26 hours means the daily re-check did not run."""
NOTIFY_FAILED_ATTEMPTS = 3
"""A queued message with 3 or more failed delivery attempts counts as stuck."""
NOTIFY_WAITING_MAX_MINUTES = 30
"""With a sender set up (adapter not 'outbox'), a message still waiting 30 minutes after it was queued means email is
not going out, whether or not the sender recorded a try (a sender unit that never starts records nothing)."""
WRITER_CONNECT_SECONDS = 2.0
HEARTBEAT_TIMEOUT_SECONDS = 10.0
BACKUP_NAME = re.compile(r"^(\d{8}T\d{6}Z)\.tar\.gz\.age$")

_disk_usage: Callable[[Path], Any] = shutil.disk_usage
"""Indirection so tests can give a full disk without filling one."""


def _minutes(seconds: float) -> str:
    m = int(seconds // 60)
    if m < 120:
        return f"{m} minute{'s' if m != 1 else ''}"
    h = m // 60
    return f"{h} hours" if h < 72 else f"{h // 24} days"


def _check(name: str, ok: bool, value: str, limit: str, message: str, now: datetime) -> HealthCheck:
    return HealthCheck(name=name, ok=ok, value=value, limit=limit, message=message, checked_at=to_utc_str(now))


def _store_mode(settings: Settings) -> str:
    return settings.mode if settings.mode in ("live", "replay", "backfill", "test") else "live"


# ------------------------------------------------------------------ the checks

def _tt_bar_age(settings: Settings, store: Any, now: datetime, calendar: Any) -> HealthCheck:
    """TT-bar fresh if read ≤ 35 min ago in counter hours; outside them it is 'market closed' (PHASE1 Data checks)."""
    limit_s = settings.rules.tt_fresh_seconds
    obs = store.latest_observation(*TT_SERIES, stored_by=to_utc_str(now), mode=_store_mode(settings))
    open_now = calendar.in_counter_hours(now)
    if obs is None:
        return _check("tt_bar_age", not open_now, "none", _minutes(limit_s),
                      "No TT-bar price has been stored yet." if open_now else
                      "No TT-bar price has been stored yet; the counter is closed now.", now)
    age = (now - parse_utc(obs.observed_at)).total_seconds()
    if not open_now:
        return _check("tt_bar_age", True, _minutes(age), "market closed",
                      f"The TT-bar counter is closed; the last price was read {fmt_pkt(obs.observed_at)}.", now)
    ok = age <= limit_s
    msg = (f"TT-bar price read {_minutes(age)} ago ({fmt_pkt(obs.observed_at, with_date=False)})."
           if ok else f"TT-bar price is {_minutes(age)} old (limit {_minutes(limit_s)} in counter hours); "
                      f"last read {fmt_pkt(obs.observed_at)}. A run now would make no decision.")
    return _check("tt_bar_age", ok, _minutes(age), _minutes(limit_s), msg, now)


def _world_spot_age(settings: Settings, store: Any, now: datetime) -> HealthCheck:
    """World spot fresh if ≤ 5 min old while its market is open; when it is shut the last close counts."""
    limit_s = settings.rules.world_fresh_seconds
    obs = store.latest_observation(*WORLD_SERIES, stored_by=to_utc_str(now), mode=_store_mode(settings))
    if obs is None:
        return _check("world_spot_age", False, "none", _minutes(limit_s), "No world gold price has been stored yet.",
                      now)
    seen = parse_utc(obs.observed_at)
    age = (now - seen).total_seconds()
    if world_market_open(now):
        ok = age <= limit_s
        msg = (f"World gold read {_minutes(age)} ago." if ok else
               f"World gold is {_minutes(age)} old while its market is open (limit {_minutes(limit_s)}); "
               f"last read {fmt_pkt(obs.observed_at)}.")
        return _check("world_spot_age", ok, _minutes(age), _minutes(limit_s), msg, now)
    close = world_last_close(now)
    ok = seen >= close - timedelta(seconds=limit_s)
    msg = (f"World gold market is closed; the last close ({fmt_pkt(close)}) was read." if ok else
           f"World gold market is closed, but no price was read near its last close ({fmt_pkt(close)}); "
           f"last read {fmt_pkt(obs.observed_at)}.")
    return _check("world_spot_age", ok, _minutes(age), "last close", msg, now)


def _news_age(settings: Settings, store: Any, now: datetime) -> HealthCheck:
    reg = Registries(settings.registry_dir)
    feeds = [f for f in reg.active_feeds() if f.get("kind") in NEWS_KINDS and reg.source_active(f["source_id"])]
    late = []
    for f in feeds:
        limit_s = settings.rules.news_late_intervals * int(f.get("every_seconds") or 900)
        last = store.last_good_fetch(f["feed_id"])
        when = (last.finished_at or last.started_at) if last else None
        if when is None:
            late.append(f"{f['feed_id']} (never fetched)")
        elif (now - parse_utc(when)).total_seconds() > limit_s:
            late.append(f"{f['feed_id']} (last good fetch {fmt_pkt(when)})")
    ok = not late
    msg = (f"All {len(feeds)} news feeds fetched recently." if ok else
           f"{len(late)} of {len(feeds)} news feeds are late: {', '.join(late)}. Runs continue; the brief says news "
           f"is partial.")
    return _check("news_age", ok, f"{len(late)} late", "0 late", msg, now)


def _disk_free(settings: Settings, now: datetime) -> HealthCheck:
    limit = settings.rules.disk_free_min_pct
    usage = _disk_usage(settings.data_dir)
    pct = int(usage.free * 100 // usage.total) if usage.total else 0
    ok = pct >= limit
    msg = (f"Disk space: {pct}% free on the data disk." if ok else
           f"Disk space: only {pct}% free on the data disk (limit {limit}%). Backups and new data may fail.")
    return _check("disk_free", ok, f"{pct}%", f"{limit}%", msg, now)


def _clock_offset(settings: Settings, store: Any, now: datetime) -> HealthCheck:
    limit = settings.rules.clock_skew_alert_seconds
    st = store.state("clock", "offset")
    if not st or st.get("offset_seconds") is None:
        return _check("clock_offset", False, "unknown", f"{limit} s",
                      "The clock has not been compared with internet time yet.", now)
    off = float(st["offset_seconds"])
    measured = st.get("measured_at")
    if measured and (now - parse_utc(measured)).total_seconds() > CLOCK_MEASURE_MAX_HOURS * 3600:
        return _check("clock_offset", False, f"{off:+.1f} s", f"{limit} s",
                      f"The clock was last compared with internet time {fmt_pkt(measured)}; no newer measurement.",
                      now)
    ok = abs(off) < limit
    msg = (f"Clock is {abs(off):.1f} s from internet time." if ok else
           f"Clock is {abs(off):.1f} s off internet time (limit {limit} s); no new call is made until it is fixed.")
    return _check("clock_offset", ok, f"{off:+.1f} s", f"{limit} s", msg, now)


def newest_backup(backups_dir: Path) -> tuple[Path, datetime] | None:
    """The newest '<UTC stamp>.tar.gz.age' in backups_dir and its time (from its name, not the file's mtime)."""
    best = None
    for p in Path(backups_dir).glob("*.tar.gz.age"):
        m = BACKUP_NAME.match(p.name)
        if m:
            at = datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
            if best is None or at > best[1]:
                best = (p, at)
    return best


def _backup_age(settings: Settings, now: datetime) -> HealthCheck:
    limit_m = settings.rules.backup_max_age_minutes
    nb = newest_backup(settings.backups_dir)
    if nb is None:
        return _check("backup_age", False, "none", f"{limit_m} minutes", "No backup has been made yet.", now)
    age = (now - nb[1]).total_seconds()
    ok = age <= limit_m * 60
    msg = (f"Newest backup is {_minutes(age)} old." if ok else
           f"Newest backup is {_minutes(age)} old (limit {limit_m} minutes); made {fmt_pkt(nb[1])}.")
    return _check("backup_age", ok, _minutes(age), f"{limit_m} minutes", msg, now)


def _chain_verified(store: Any, now: datetime) -> HealthCheck:
    st = store.state("chain", "verify")
    if not st:
        return _check("chain_verified", False, "never", "ok within 26 h",
                      "The record chain has not been checked yet; run goldpaper verify-chain.", now)
    if not st.get("ok"):
        return _check("chain_verified", False, "failed", "ok",
                      f"The record chain check failed ({st.get('message') or 'a record does not match its hash'}); "
                      f"new calls are paused until you look at it.", now)
    checked = st.get("checked_at")
    if checked and (now - parse_utc(checked)).total_seconds() > CHAIN_CHECK_MAX_HOURS * 3600:
        return _check("chain_verified", False, "old", "ok within 26 h",
                      f"The record chain was last checked {fmt_pkt(checked)}; the daily re-check did not run.", now)
    return _check("chain_verified", True, "ok", "ok within 26 h",
                  f"The record chain checked out ({st.get('checked', '?')} records).", now)


def token_band(days_left: int, thresholds: Sequence[int]) -> int | None:
    """The alert band a token is in: the smallest threshold ≥ days_left (0 once expired); None when no alert is due."""
    if days_left <= 0:
        return 0
    due = [t for t in thresholds if days_left <= t]
    return min(due) if due else None


def _token_expiry(settings: Settings, store: Any, now: datetime) -> HealthCheck:
    """The Claude login token's expiry date is entered by you on the VPS (`goldpaper token expires-on YYYY-MM-DD`);
    the token itself is never read here."""
    st = store.state("token", "claude")
    if not st or not st.get("expires_on"):
        return _check("token_expiry_days", False, "unknown", "date entered",
                      "The Claude login token's expiry date has not been entered; run goldpaper token expires-on "
                      "YYYY-MM-DD on the VPS.", now)
    expires = date.fromisoformat(str(st["expires_on"]))
    days = (expires - karachi_date(now)).days
    band = token_band(days, settings.rules.token_expiry_alert_days)
    if band is None:
        return _check("token_expiry_days", True, f"{days} days", "more than 30 days",
                      f"The Claude login token is good until {expires.day} {expires:%b %Y}.", now)
    when = f"{expires.day} {expires:%b %Y}"
    msg = (f"The Claude login token has expired ({when}); runs will fail. " if band == 0 else
           f"The Claude login token expires in {days} day{'s' if days != 1 else ''} (on {when}). ")
    msg += "Make a new one with claude setup-token on your own device and enter it on the VPS."
    return _check("token_expiry_days", False, f"{days} days", f"{band} days", msg, now)


def _sender_adapter(settings: Settings) -> str:
    """The sender's adapter. The health unit pins GOLDPAPER_NOTIFIER=outbox (it only queues), so in live mode the admin
    config is read past that pin (notifier.delivery_adapter, as the CLI does); in test and replay modes, or when no pin
    is in effect, settings.notifier."""
    from goldpaper.output.notifier import delivery_adapter
    if settings.mode != "live" or (settings.notifier or "outbox") != "outbox":
        return settings.notifier or "outbox"
    return delivery_adapter()


def _notify_delivery(settings: Settings, now: datetime, adapter: str | None = None) -> HealthCheck:
    """Delivery on hold (the sender's adapter was refused for good, e.g. Gmail refused the app password, or the sender
    could not start), messages the sender has failed to deliver NOTIFY_FAILED_ATTEMPTS times or more, or, with a
    sender set up, a message still waiting NOTIFY_WAITING_MAX_MINUTES after it was queued (the sender unit never ran,
    or keeps failing before it tries). While the sender is the outbox itself (no app password entered yet) nothing is
    attempted and only a hold fails it. A failing check makes the heartbeat ping '/fail', so healthchecks.io tells
    you by its own route even when email is the thing that is broken. adapter: the sender's (default: read past the
    unit's pin, _sender_adapter)."""
    from goldpaper.output.notifier import Outbox  # local: output imports nothing from ops, keep it that way
    ob = Outbox(settings.outbox_dir)
    held = ob.held()
    if held is not None:
        try:
            since = fmt_pkt(held.get("at"))
        except (TypeError, ValueError):
            since = "an unknown time"
        return _check("notify_delivery", False, "on hold", "delivering",
                      f"Message delivery is on hold since {since}: {held.get('detail') or 'no details'} Fix the "
                      "cause, then run sudo goldpaper notify-test (it lifts the hold and sends a test email).", now)
    if not ob.dir("queue").is_dir():
        return _check("notify_delivery", True, "0 stuck", "0 stuck", "No messages are waiting.", now)
    waiting = ob.waiting()
    stuck = [w for w in waiting if len(ob.attempts(w.name)) >= NOTIFY_FAILED_ATTEMPTS]
    if adapter is None:
        adapter = _sender_adapter(settings)
    late = []
    if adapter != "outbox":
        limit = timedelta(minutes=NOTIFY_WAITING_MAX_MINUTES)
        for w in waiting:
            try:
                if now - parse_utc(w.queued_at or w.message.created_at) > limit:
                    late.append(w)
            except (TypeError, ValueError):
                continue
    ok = not stuck and not late
    parts = []
    if stuck:
        parts.append(f"{len(stuck)} message(s) could not be delivered after {NOTIFY_FAILED_ATTEMPTS} tries; the "
                     f"oldest is from {fmt_pkt(stuck[0].message.created_at)}. They stay queued and are retried.")
    if late:
        oldest = late[0]
        tries = len(ob.attempts(oldest.name))
        since = fmt_pkt(oldest.queued_at or oldest.message.created_at)
        parts.append(f"{len(late)} message(s) have waited more than {NOTIFY_WAITING_MAX_MINUTES} minutes; the oldest "
                     f"since {since}, " + (f"with {tries} failed tr{'y' if tries == 1 else 'ies'}." if tries else
                                           "and the sender has not tried it: is goldpaper-notify running? Look at: "
                                           "journalctl -u goldpaper-notify, then run sudo goldpaper notify-test."))
    msg = " ".join(parts) or "Messages are being delivered."
    value = f"{len(stuck)} stuck" + (f", {len(late)} waiting > {NOTIFY_WAITING_MAX_MINUTES} min" if late else "")
    return _check("notify_delivery", ok, value, "0 stuck", msg, now)


EGRESS_DROPINS = (Path("/etc/systemd/system/goldpaper-run-daily.service.d/egress.conf"),
                  Path("/etc/systemd/system/goldpaper-run-retry.service.d/egress.conf"))
"""The predictor's egress allowlist (deploy/egress/agent-egress.conf installed as a drop-in for both run units)."""


def _agent_egress(settings: Settings, now: datetime) -> HealthCheck:
    """A go-live blocker (review finding 7): PHASE1 Guardrails want the predictor's service to reach only Anthropic's
    hosts through a local proxy, everything else blocked. Fails while the drop-in is missing on the VPS (live mode);
    elsewhere (development, tests) there is no systemd unit to check."""
    if settings.mode != "live":
        return _check("agent_egress", True, "not checked", "installed", "Checked on the VPS only.", now)
    missing = [str(p) for p in EGRESS_DROPINS if not p.is_file()]
    if not missing:
        return _check("agent_egress", True, "installed", "installed",
                      "The predictor can reach only Anthropic's hosts through the local proxy.", now)
    return _check("agent_egress", False, "missing", "installed",
                  "The predictor's egress allowlist is not installed, so its sessions can reach the whole internet "
                  "(only its tool list and the guardrail hook keep it in). Install deploy/egress/agent-egress.conf as "
                  f"{', '.join(missing)} once the local proxy is approved.", now)


STUCK_RUN_GRACE_MINUTES = 10
"""A run still 'started' after the session timeout plus 10 minutes has lost its runner (review finding 17)."""


def _stuck_runs(settings: Settings, store: Any, now: datetime) -> HealthCheck:
    """Daily or retry runs left 'started' for longer than the session timeout + 10 min: the runner died (out of
    memory, the service timeout, a reboot). The next start closes such a run; this tells you in the meantime."""
    limit = timedelta(seconds=settings.rules.session_timeout_seconds) + timedelta(minutes=STUCK_RUN_GRACE_MINUTES)
    since = to_utc_str(now - timedelta(days=3))
    stuck = [r for r in store.runs(since=since) if r.kind in ("daily", "retry") and r.status == "started"
             and now - parse_utc(r.started_at or r.as_of) > limit]
    limit_text = _minutes(limit.total_seconds())
    if not stuck:
        return _check("stuck_runs", True, "0", "0", "No run is stuck.", now)
    r = stuck[0]
    return _check("stuck_runs", False, str(len(stuck)), "0",
                  f"The run started at {fmt_pkt(r.started_at or r.as_of)} is still marked running after more than "
                  f"{limit_text}: its runner stopped (out of memory, a timeout or a restart). The next run or retry "
                  "closes it.", now)


def _writer_alive(settings: Settings, now: datetime) -> HealthCheck:
    path = str(settings.writer_socket)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(WRITER_CONNECT_SECONDS)
    try:
        s.connect(path)
        ok, msg = True, "The store writer is answering."
    except OSError as e:
        ok, msg = False, f"The store writer is not answering on its socket ({e.strerror or type(e).__name__}); " \
                         f"no new prices or news can be saved."
    finally:
        s.close()
    return _check("writer_alive", ok, "up" if ok else "down", "up", msg, now)


def run_health(settings: Settings, *, store: Any, clock: Clock, calendar: Any) -> list[HealthCheck]:
    """Every check, each with value, limit and a plain-English message: tt_bar_age, world_spot_age (market hours
    aware), news_age, disk_free, clock_offset, backup_age, chain_verified, token_expiry_days, writer_alive,
    notify_delivery, stuck_runs (a run 'started' longer than the session timeout + 10 min), agent_egress (the
    predictor's egress drop-in, live mode only). (A paused source is alerted by the robots guard itself; relay_state_alerts delivers it.)

    store: goldpaper.data.db.StoreReader; calendar: timeutil.MarketCalendar. A check that raises becomes a failing
    check saying so; it never stops the others."""
    now = clock.now()
    plan: list[tuple[str, Callable[[], HealthCheck | list[HealthCheck]]]] = [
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
    out: list[HealthCheck] = []
    for name, fn in plan:
        try:
            r = fn()
        except Exception as e:  # noqa: BLE001 - one broken check must not hide the others
            log.warning("health check %s could not run: %s", name, type(e).__name__)
            r = _check(name, False, "error", "runs", f"The {name} check could not run ({type(e).__name__}).", now)
        out.extend(r if isinstance(r, list) else [r])
    return out


# ------------------------------------------------------------------ alerts

HEALTH_PREFIX = "health:"
RELAY_PREFIX = "relay:"


def alerts_for(checks: Sequence[HealthCheck], *, store: Any, writer: Any, notifier: Any, clock: Clock) -> int:
    """Open an alert for each newly failing check and clear each newly passing one (state rows kind 'alert'); send
    each through the notifier once. Returns the number of messages sent.

    State ('alert', 'health:<check name>'): {open, text, opened_at, cleared_at, limit, value, origin 'ops.health'}
    (prefixed so it never collides with the alert rows other parts write, such as the collectors' 'clock_offset').
    A check still failing at the same limit sends nothing; at a new limit (the token bands) it sends again. The
    alert's dedupe key is 'health:<name>#<limit>' and the all-clear's is 'health:<name>', which closes every band of
    it in the outbox.
    Order matters when something is broken: an alert is queued first and its state recorded after (a lost state write
    only means the outbox answers 'duplicate' next time; the writer being down must still raise its own alert); an
    all-clear is recorded first and queued after (so a writer outage never repeats all-clears every 15 minutes)."""
    sent = 0
    for c in checks:
        key = HEALTH_PREFIX + c.name
        st = store.state("alert", key) or {}
        is_open = bool(st.get("open"))
        now = to_utc_str(clock.now())
        if not c.ok:
            if is_open and st.get("limit") == c.limit:
                continue
            res = notifier.send(alert_message(key=f"{key}#{c.limit}", text=c.message, cleared=False, clock=clock))
            if not res.ok:
                log.warning("alert %s could not be queued: %s", c.name, res.detail)
                continue
            sent += res.detail != "duplicate"
            _record(writer, key, {"open": True, "text": c.message, "opened_at": st.get("opened_at") if is_open else now,
                                  "cleared_at": None, "limit": c.limit, "value": c.value, "origin": "ops.health"})
        elif is_open:
            if not _record(writer, key, {"open": False, "text": c.message, "opened_at": st.get("opened_at"),
                                         "cleared_at": now, "limit": c.limit, "value": c.value,
                                         "origin": "ops.health"}):
                continue
            res = notifier.send(alert_message(key=key, text=c.message, cleared=True, clock=clock))
            if res.ok:
                sent += 1
            else:
                log.warning("all-clear %s could not be queued: %s", c.name, res.detail)
    return sent


def relay_state_alerts(*, store: Any, writer: Any, notifier: Any, clock: Clock,
                       covered: Sequence[str] = ()) -> int:
    """Deliver the alert rows other parts write into the store (kind 'alert', e.g. the robots guard's
    'source_paused:<id>', the world-price collector's 'clock_offset', the rate reader's
    'association_offset_rebased:<day>'): one message when a row opens, one all-clear when it closes.

    Bookkeeping is ops' own row ('alert', 'relay:<key>') {open, opened_at, notified_at}; the other part's row is never
    written. covered: names of health checks that are failing right now; a row with the same key (the clock) is not
    relayed, because the health alert already told you. Returns the number of messages sent."""
    states = store.states("alert") or {}
    covered_keys = set(covered)
    sent = 0
    for key, st in sorted(states.items()):
        if key.startswith((HEALTH_PREFIX, RELAY_PREFIX)):
            continue
        mine = states.get(RELAY_PREFIX + key) or {}
        now = to_utc_str(clock.now())
        text = str(st.get("text") or f"Alert {key} (no details recorded).")
        if st.get("open"):
            if key in covered_keys or (mine.get("open") and mine.get("opened_at") == st.get("opened_at")):
                continue
            res = notifier.send(alert_message(key=RELAY_PREFIX + key, text=text, cleared=False, clock=clock))
            if not res.ok:
                log.warning("alert %s could not be queued: %s", key, res.detail)
                continue
            sent += res.detail != "duplicate"
            _record(writer, RELAY_PREFIX + key, {"open": True, "opened_at": st.get("opened_at"), "notified_at": now,
                                                 "origin": "ops.relay"})
        elif mine.get("open"):
            if not _record(writer, RELAY_PREFIX + key, {"open": False, "opened_at": mine.get("opened_at"),
                                                        "notified_at": now, "origin": "ops.relay"}):
                continue
            res = notifier.send(alert_message(key=RELAY_PREFIX + key, text=text, cleared=True, clock=clock))
            sent += bool(res.ok)
    return sent


def _record(writer: Any, name: str, data: dict) -> bool:
    try:
        writer.append_state("alert", name, data)
        return True
    except Exception as e:  # noqa: BLE001 - the writer may be the thing that is down
        log.warning("alert state %s could not be saved (%s)", name, type(e).__name__)
        return False


# ------------------------------------------------------------------ heartbeat

def heartbeat(ping_url: str | None, *, ok: bool, transport: Any) -> bool:
    """GET <ping_url> (or <ping_url>/fail when not ok) with a 10 s timeout; False on any failure (logged, never
    raised). No URL configured → False and a warning in the health log.

    transport: goldpaper.data.http.Transport, (url, headers, timeout) → (status, headers, body). The URL is a secret
    (healthchecks.io: 'treat check UUIDs as secrets'): it is never logged, only whether the ping worked. Only https
    URLs are pinged."""
    if not ping_url:
        log.warning("heartbeat: no ping URL configured (secret healthchecks_ping_url); nothing sent")
        return False
    if not ping_url.lower().startswith("https://"):
        log.warning("heartbeat: the ping URL is not https; nothing sent")
        return False
    url = ping_url.rstrip("/") + ("" if ok else "/fail")
    try:
        status, _headers, _body = transport(url, {"User-Agent": "goldpaper-heartbeat"}, HEARTBEAT_TIMEOUT_SECONDS)
    except Exception as e:  # noqa: BLE001 - a heartbeat never raises
        log.warning("heartbeat: ping failed (%s)", type(e).__name__)
        return False
    if not 200 <= int(status) < 300:
        log.warning("heartbeat: ping answered HTTP %s", status)
        return False
    return True
