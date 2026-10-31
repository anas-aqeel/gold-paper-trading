"""The notifier: one interface, pluggable senders. Owner: builder 'ops'.

31 Oct 2026 decision: messages go by EMAIL through Gmail. A dedicated sender account (the AI's own Gmail) logs in to
smtp.gmail.com with a Google app password and sends each message as a plain-text email to ONE recipient, your main
inbox. WhatsApp is skipped for now and may come later (its stub and its channel/group refusal stay). The two
addresses live only in the VPS admin config ([notifier] from, to); the app password only in the sender service's
credential (config.read_secret('gmail_app_password'), systemd LoadCredential=). So:
- ``Notifier`` is the interface every caller uses (the runner, the checks engine, health, the weekly job);
- ``OutboxNotifier``: writes each message as files in settings.outbox_dir; every producer uses it;
- ``GmailNotifier`` ('gmail_smtp'): the sender service's delivery adapter (standard library smtplib, implicit TLS to
  smtp.gmail.com:465 with a verified certificate); see its docstring for how answers map to retries;
- ``WhatsAppCloudNotifier`` (maybe later): a stub that says "not configured".
PHASE1 (was "Telegram"): send-only; posts only to you (check_recipient: exactly one address, the configured one);
plain text; links and any instructions inside quoted news are removed (goldpaper.output.compose); only the
message-sender service holds the credential; alerts go out at once and again when cleared; failed sends are queued
and retried.

How a message travels (the outbox pattern):

    producer (runner, health, weekly; any service user)            sender service (user goldpaper-sender only)
      compose.*_message() → OutboxNotifier.send()                    `goldpaper notify retry` (path unit + timer)
        → outbox/queue/<UTC stamp>_<msg_id>.json + .txt  ───────→    retry_queued(<delivery adapter>, outbox)
                                                                       ok      → outbox/sent/ (+ .sent.json receipt)
                                                                       not now → outbox/attempts/<name>.jsonl,
                                                                                 and the sender pauses (1, 2, 4 ... 60
                                                                                 min) before its next try
                                                                       refused → the same, plus a hold: nothing more
                                                                                 is sent until you fix the cause and
                                                                                 run `goldpaper notify-test`

Producers always write to the outbox (their units pin GOLDPAPER_NOTIFIER=outbox), so no producer ever holds the app
password. Only the sender service is configured with a delivery adapter (admin config [notifier] adapter). While that
adapter is 'outbox' (until the app password is entered) the outbox IS the destination: messages wait in outbox/queue/
and you can read them on the VPS with `goldpaper notify list`.

Outbox folder layout (settings.outbox_dir):
  queue/      waiting messages: <name>.json (the Notification) and <name>.txt (its text); written atomically (temp file
              in tmp/, then rename), the .json last, so a reader never sees half a message
  sent/       delivered messages (moved here by the sender) and <name>.sent.json (when, which adapter)
  attempts/   <name>.jsonl, one line per failed delivery attempt (kept outside queue/ so a path unit watching queue/
              is not re-triggered by its own bookkeeping); held.json while delivery is on hold (a refusal that
              retrying cannot fix, such as a wrong app password, or a sender that cannot start); health fails while
              it exists; channel.json while the sender pauses after failed tries in a row ({"failures", "at"})
  alerts/     one marker per open alert dedupe_key: a repeated alert is not written again until it is cleared (or 24 h
              have passed); the all-clear for key K closes K and every 'K#<band>' (health raises
              'token_expiry_days#14 days' etc.)
  keys/       one marker per other dedupe_key ('daily:2026-10-27'): a daily, no-decision or weekly message is written
              once
  tmp/        temp files for atomic writes
"""

from __future__ import annotations

import base64
import email.policy
import hashlib
import json
import logging
import os
import re
import smtplib
import ssl
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, getaddresses
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

from goldpaper.config import Settings, read_secret
from goldpaper.timeutil import Clock, karachi_date, parse_utc, to_pkt, to_utc_str
from goldpaper.types import Notification, SendResult, from_dict, to_dict

log = logging.getLogger("goldpaper.output.notifier")

QUEUE, SENT, ATTEMPTS, ALERTS, KEYS, TMP = "queue", "sent", "attempts", "alerts", "keys", "tmp"
HOLD_FILE = "held.json"
"""In attempts/ (the sender's own folder): present while delivery is on hold (see retry_queued)."""
CHANNEL_FILE = "channel.json"
"""In attempts/: the sender's failures in a row and when the last one was; while it exists the sender pauses."""
NOT_STARTED = "-"
"""The hold's 'name' when the sender itself could not start (a missing or refused setting or password): no message
was tried. Such a hold lifts itself once the sender starts again (cli `notify retry`)."""
SET_SECRET_COMMAND = "sudo /opt/goldpaper/current/deploy/set-secret.sh gmail_app_password"
"""How you enter a new app password on the VPS (the installed release's copy: works from any folder)."""
RETRY_FIRST_MINUTES = 1
RETRY_MAX_MINUTES = 60
"""After a failed send the sender pauses 1, 2, 4, ... minutes, at most 60, before it tries again (any message: the
pause is the sender's, so a busy queue or a new message does not bring the next login forward); each message also
keeps the same pause since its own last failure."""


def retry_pause(failures: int) -> timedelta:
    """The pause after `failures` failed tries in a row: 1, 2, 4 ... minutes, at most RETRY_MAX_MINUTES."""
    return timedelta(minutes=min(RETRY_FIRST_MINUTES * 2 ** (max(failures, 1) - 1), RETRY_MAX_MINUTES))
ALERT_REPEAT_HOURS = 24
"""An alert with the same key is not written again for 24 hours unless an all-clear closed it first. Health alerts
only send on a change anyway; this lets an event alert that is never cleared (the runner's 'agent-stopped') come back
the next day instead of being silenced for good."""


class NotConfigured(NotImplementedError):
    """A notifier adapter that needs your choice or a credential before it can send. The CLI reports it in plain
    English and exits 2; queued messages stay in the outbox."""


class Notifier(Protocol):
    name: str

    def send(self, message: Notification) -> SendResult:
        """Deliver one message or queue it for retry (SendResult.queued). Never raises for a delivery failure."""
        ...


# ------------------------------------------------------------------ small file helpers (atomic, durable)

def _stamp(created_at: str) -> str:
    """'2026-10-27T13:00:00Z' → '20261027T130000Z' (safe in file names; sorts by time)."""
    return to_utc_str(parse_utc(created_at)).replace("-", "").replace(":", "")


def queue_name(message: Notification) -> str:
    """The message's file name stem in the outbox: '<UTC stamp>_<msg_id>' (queue/, sent/, attempts/)."""
    return f"{_stamp(message.created_at)}_{message.msg_id}"


def _key_file(folder: Path, key: str) -> Path:
    return folder / (hashlib.sha256(key.encode("utf-8")).hexdigest()[:40] + ".json")


def _fsync_dir(folder: Path) -> None:
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write_atomic(tmp_dir: Path, dest: Path, data: bytes) -> None:
    """Write to a temp file in tmp_dir, fsync, then rename onto dest (same file system)."""
    tmp = tmp_dir / f".{dest.name}.{os.getpid()}.tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, dest)
    _fsync_dir(dest.parent)


def _create_marker(path: Path, data: dict) -> bool:
    """Create a marker file only if it does not exist (O_EXCL, so two producers can't both win). False if it exists."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o660)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, sort_keys=True)
    return True


def _marker_expired(marker: Path, now: datetime) -> bool:
    """An open-alert marker stops repeats for ALERT_REPEAT_HOURS; after that the same alert may be sent again."""
    try:
        at = parse_utc(json.loads(marker.read_text(encoding="utf-8"))["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return True
    return now >= at + timedelta(hours=ALERT_REPEAT_HOURS)


def _json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8")


# ------------------------------------------------------------------ the outbox

@dataclass(frozen=True, slots=True)
class QueuedMessage:
    """One waiting message in outbox/queue/."""
    name: str
    message: Notification
    queued_at: str | None


class Outbox:
    """The outbox folders. Used by OutboxNotifier (to queue) and by retry_queued (the sender, to deliver)."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def dir(self, sub: str) -> Path:
        return self.root / sub

    def ensure(self) -> None:
        for sub in (QUEUE, SENT, ATTEMPTS, ALERTS, KEYS, TMP):
            self.dir(sub).mkdir(parents=True, exist_ok=True)

    # --- queueing
    def put(self, message: Notification, *, queued_at: str) -> str:
        name = queue_name(message)
        q = self.dir(QUEUE)
        _write_atomic(self.dir(TMP), q / f"{name}.txt", (message.text + "\n").encode("utf-8"))
        _write_atomic(self.dir(TMP), q / f"{name}.json", _json_bytes({**to_dict(message), "queued_at": queued_at}))
        return name

    def waiting(self) -> list[QueuedMessage]:
        """Waiting messages, oldest first. An unreadable file is skipped (and stays for you to look at)."""
        out = []
        for p in sorted(self.dir(QUEUE).glob("*.json")):
            if p.name.startswith("."):
                continue
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                out.append(QueuedMessage(name=p.stem, message=from_dict(Notification, data),
                                         queued_at=data.get("queued_at")))
            except (OSError, ValueError, TypeError):
                continue
        return out

    def close_alert(self, key: str) -> int:
        """Remove the open-alert markers for key and for every '<key>#<band>' (an alert raised again at a new limit,
        such as the token-expiry bands). Returns how many were open."""
        closed = 0
        for p in self.dir(ALERTS).glob("*.json"):
            try:
                k = json.loads(p.read_text(encoding="utf-8")).get("key", "")
            except (OSError, ValueError):
                continue
            if k == key or k.startswith(key + "#"):
                p.unlink(missing_ok=True)
                closed += 1
        return closed

    # --- delivery bookkeeping
    def attempts(self, name: str) -> list[dict]:
        p = self.dir(ATTEMPTS) / f"{name}.jsonl"
        if not p.is_file():
            return []
        rows = []
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
        return rows

    def due(self, name: str, now: datetime) -> bool:
        """True when the message has no failed attempt yet, or its pause since the last one is over."""
        rows = self.attempts(name)
        if not rows:
            return True
        try:
            return now >= parse_utc(rows[-1]["at"]) + retry_pause(len(rows))
        except (KeyError, ValueError, TypeError):
            return True

    def latest_attempt(self, since: str) -> tuple[str, dict] | None:
        """The newest failed attempt of any message at or after `since` (UTC text): (name, row), or None."""
        best: tuple[str, dict] | None = None
        for p in self.dir(ATTEMPTS).glob("*.jsonl"):
            rows = self.attempts(p.stem)
            if not rows or not isinstance(rows[-1], dict):
                continue
            at = str(rows[-1].get("at") or "")
            if at >= since and (best is None or at > str(best[1].get("at") or "")):
                best = (p.stem, rows[-1])
        return best

    # --- the sender's pause: failures in a row, whichever message, push the next try back (1, 2, 4 ... 60 min)
    def channel(self) -> dict | None:
        """{'failures': k, 'at': UTC text} while the sender pauses after k failed tries in a row, else None."""
        try:
            data = json.loads((self.dir(ATTEMPTS) / CHANNEL_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def channel_next_try(self) -> datetime | None:
        """When the sender may try again (None: now)."""
        data = self.channel()
        if data is None:
            return None
        try:
            return parse_utc(data["at"]) + retry_pause(int(data.get("failures") or 1))
        except (KeyError, ValueError, TypeError):
            return None

    def channel_due(self, now: datetime) -> bool:
        """True when the sender has no recent failure, or its pause is over."""
        nxt = self.channel_next_try()
        return nxt is None or now >= nxt

    def channel_failed(self, at: str) -> int:
        """One more failed try in a row; returns how many there are now."""
        failures = int((self.channel() or {}).get("failures") or 0) + 1
        _write_atomic(self.dir(TMP), self.dir(ATTEMPTS) / CHANNEL_FILE, _json_bytes({"failures": failures, "at": at}))
        return failures

    def channel_ok(self) -> None:
        """A message went out: the sender no longer pauses."""
        (self.dir(ATTEMPTS) / CHANNEL_FILE).unlink(missing_ok=True)

    def record_attempt(self, name: str, result: SendResult, at: str) -> None:
        line = json.dumps({"at": at, "adapter": result.adapter, "ok": result.ok, "detail": result.detail},
                          sort_keys=True)
        with open(self.dir(ATTEMPTS) / f"{name}.jsonl", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    # --- the hold: a refusal that retrying cannot fix stops all delivery until you have fixed the cause
    def held(self) -> dict | None:
        """The hold ({'at', 'adapter', 'name', 'detail'}) while delivery is on hold, else None."""
        try:
            data = json.loads((self.dir(ATTEMPTS) / HOLD_FILE).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict):
            return {"at": None, "adapter": None, "name": None, "detail": "The hold file could not be read."}
        return data

    def hold(self, name: str, result: SendResult, at: str) -> None:
        _write_atomic(self.dir(TMP), self.dir(ATTEMPTS) / HOLD_FILE,
                      _json_bytes({"at": at, "adapter": result.adapter, "name": name, "detail": result.detail}))

    def hold_not_started(self, adapter: str, detail: str, at: str) -> None:
        """The sender could not start (its settings or password are missing or refused): hold delivery so health
        fails with the reason (name NOT_STARTED: no message was tried)."""
        self.hold(NOT_STARTED, SendResult(msg_id=NOT_STARTED, ok=False, adapter=adapter, detail=detail), at)

    def release_hold(self) -> dict | None:
        """Lift the hold (you fixed the cause). Returns the hold that was lifted, or None."""
        held = self.held()
        (self.dir(ATTEMPTS) / HOLD_FILE).unlink(missing_ok=True)
        return held

    def skip(self, name: str, at: str) -> None:
        """You set one waiting message aside (`goldpaper notify skip NAME`, e.g. one Gmail keeps refusing): it moves to
        sent/ with a receipt that says it was skipped, never delivered. Nothing is deleted."""
        self.mark_sent(name, SendResult(msg_id=name.split("_", 1)[-1], ok=False, adapter="skipped by admin",
                                        detail="set aside by the admin; never delivered"), at)

    def mark_sent(self, name: str, result: SendResult, at: str) -> None:
        """A sender delivered the message: write its receipt, then move .json (so it is no longer waiting) and .txt."""
        sent, q = self.dir(SENT), self.dir(QUEUE)
        _write_atomic(self.dir(TMP), sent / f"{name}.sent.json",
                      _json_bytes({"msg_id": result.msg_id, "sent_at": result.sent_at or at, "adapter": result.adapter,
                                   "detail": result.detail}))
        os.replace(q / f"{name}.json", sent / f"{name}.json")
        if (q / f"{name}.txt").exists():
            os.replace(q / f"{name}.txt", sent / f"{name}.txt")
        _fsync_dir(q)
        _fsync_dir(sent)


class OutboxNotifier:
    """Writes <created_at>_<msg_id>.json (the Notification) and .txt (its text) into outbox_dir atomically (write to a
    temp name, then rename). Repeated dedupe_key within an open alert → not written again (SendResult ok, detail
    'duplicate'); an alert left open for ALERT_REPEAT_HOURS may be written again."""
    name = "outbox"

    def __init__(self, outbox_dir: Path, clock: Clock):
        self.outbox = Outbox(Path(outbox_dir))
        self.outbox.ensure()
        self.clock = clock

    def send(self, message: Notification) -> SendResult:
        """Queue one message. ok=True and queued=True: it waits in outbox/queue/ for the sender. A duplicate (an alert
        already open, or a daily/weekly/no-decision message already written for its key) → ok=True, detail
        'duplicate', nothing written. A full or unwritable disk → ok=False (never raises for that)."""
        now = to_utc_str(self.clock.now())
        key, marker = message.dedupe_key, None
        try:
            if key and message.kind == "alert":
                marker = _key_file(self.outbox.dir(ALERTS), key)
            elif key and message.kind != "alert_cleared":
                marker = _key_file(self.outbox.dir(KEYS), key)
            if marker is not None and not _create_marker(marker, {"key": key, "msg_id": message.msg_id, "at": now}):
                if not (message.kind == "alert" and _marker_expired(marker, self.clock.now())):
                    return SendResult(msg_id=message.msg_id, ok=True, adapter=self.name, detail="duplicate")
                # an alert nobody cleared (a runner event such as 'agent-stopped') may go out again once a day
                _write_atomic(self.outbox.dir(TMP), marker,
                              _json_bytes({"key": key, "msg_id": message.msg_id, "at": now}))
            self.outbox.put(message, queued_at=now)
            if key and message.kind == "alert_cleared":
                # the all-clear is always written; it closes the alert so the next failure alerts again
                self.outbox.close_alert(key)
        except OSError as e:
            if marker is not None:
                marker.unlink(missing_ok=True)
            return SendResult(msg_id=message.msg_id, ok=False, adapter=self.name,
                              detail=f"could not write to the outbox: {e.strerror or e}")
        return SendResult(msg_id=message.msg_id, ok=True, adapter=self.name, queued=True,
                          detail="queued in the outbox")


# ------------------------------------------------------------------ email through Gmail (the sender's adapter)

GMAIL_HOST = "smtp.gmail.com"
GMAIL_PORT = 465
"""SMTP over implicit TLS (port 465): the connection is encrypted before the first byte, so nothing can strip the
encryption the way it can before STARTTLS on 587. Host and port are fixed here, not configurable, so the app password
can only ever go to Gmail's own host over a verified connection (the sender's egress: smtp.gmail.com:465 only)."""
SMTP_TIMEOUT_SECONDS = 30.0
EHLO_NAME = "localhost"
"""The name given in EHLO: fixed, so the VPS's host name is not sent and no DNS lookup is needed."""
APP_PASSWORD_SECRET = "gmail_app_password"
APP_PASSWORD = re.compile(r"[A-Za-z]{16}")
"""A Google app password: 16 letters. Google shows it as four groups of four; the spaces are dropped."""
SUBJECTS = {
    "daily": "goldpaper daily call",
    "weekly": "goldpaper weekly summary",
    "alert": "goldpaper ALERT",
    "alert_cleared": "goldpaper alert cleared",
    "no_decision": "goldpaper: no decision",
    "test": "goldpaper test",
}
SUBJECT_MAX_CHARS = 120
EMAIL_MAX_CHARS = 254
EMAIL_ADDRESS = re.compile(
    r"[A-Za-z0-9_%+-]+(?:\.[A-Za-z0-9_%+-]+)*@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}")
"""One plain address (name@example.org): ASCII only, no display name, no comment, no quotes, no list."""
_CONTROL = re.compile(r"[\x00-\x1f\x7f\x85  ]")


def email_problem(value: Any) -> str | None:
    """Why value is not exactly one plain email address (None when it is). Refuses lists ('a@example.org,
    b@example.org'), display names and comments ('Me <a@example.org>', '"a@example.org" <b@example.net>'), groups,
    line breaks (header injection), spaces and non-ASCII look-alikes."""
    if isinstance(value, (list, tuple, set, frozenset)):
        return "it is a list; give exactly one address"
    if not isinstance(value, str):
        return "it is not text"
    if re.search(r"[\r\n\x00]", value):
        return "it contains a line break"
    v = value.strip()
    if not v:
        return "it is empty"
    if re.search(r"[,;]", v) or v.count("@") > 1:
        return "it holds more than one address"
    if re.search(r"[<>\"'()\[\]:\\\s]", v) or _CONTROL.search(v):
        return "it has a display name, comment, group or spaces; give the plain address only (name@example.org)"
    if len(v) > EMAIL_MAX_CHARS or not EMAIL_ADDRESS.fullmatch(v):
        return "it is not one plain email address (name@example.org)"
    if getaddresses([v]) != [("", v)]:          # what a mail library would read from it: exactly this one address
        return "it does not read as exactly one address"
    return None


def check_email_recipient(to: str | Sequence[str] | None, configured: str | None = None) -> str:
    """The one email recipient Phase 1 allows, or NotConfigured. `to` must be exactly one plain address; with
    `configured` it must also be that address (the sender re-checks every envelope against [notifier] to). The
    address itself is never echoed (it is personal data)."""
    if isinstance(to, (list, tuple, set, frozenset)):
        if len(to) != 1:
            raise NotConfigured(f"An email may go to exactly one recipient, your own inbox; {len(to)} were given. "
                                "Nothing was sent.")
        (to,) = tuple(to)
    if to is None or (isinstance(to, str) and not to.strip()):
        raise NotConfigured("The email recipient is not set: put your own address in [notifier] to in "
                            "/etc/goldpaper/config.toml (exactly one plain address).")
    problem = email_problem(to)
    if not problem and to.strip().lower().endswith(("@g.us", "@newsletter", "@broadcast")):
        problem = "it is a WhatsApp group or channel id, not your inbox"
    if problem:
        raise NotConfigured(f"The email recipient ([notifier] to) is refused: {problem}. Phase 1 sends only to your "
                            "own inbox, one address: messages carry pakgold's TT-bar prices, which may be shown only "
                            "to you (a list, group or channel would republish them).")
    if configured is not None and to.strip().lower() != str(configured).strip().lower():
        raise NotConfigured("The email would go to an address other than the configured recipient ([notifier] to); "
                            "refused. Nothing was sent.")
    return to.strip()


def normalise_app_password(value: str) -> str:
    """The app password as Gmail takes it: Google shows four groups of four letters; spaces are dropped."""
    return "".join(value.split())


def _one_line(text: str, limit: int) -> str:
    t = " ".join(_CONTROL.sub(" ", text).split())
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


def _subject_day(created_at: str) -> str:
    try:
        d = karachi_date(created_at)
    except (TypeError, ValueError):
        return ""
    return f"{d:%a} {d.day} {d:%b %Y}"


def email_subject(message: Notification) -> str:
    """A clear subject per message kind: 'goldpaper daily call, Tue 27 Oct 2026: AVOID', 'goldpaper weekly summary,
    Sun 1 Nov 2026', 'goldpaper: no decision, Tue 27 Oct 2026', 'goldpaper ALERT: <what>', 'goldpaper alert cleared:
    <what>', and exactly 'goldpaper test'. One line, no control characters, at most SUBJECT_MAX_CHARS."""
    base = SUBJECTS.get(message.kind, "goldpaper message")
    if message.kind == "test":
        return base
    if message.kind in ("alert", "alert_cleared"):
        first = _one_line((message.text or "").split("\n", 1)[0], 400)
        what = re.sub(r"^(?:Alert|Cleared):\s*", "", first)
        subject = f"{base}: {what}" if what else base
    else:
        day = _subject_day(message.created_at)
        subject = f"{base}, {day}" if day else base
        call = re.search(r"^Call: (BUY|AVOID)\b", message.text or "", re.M) if message.kind == "daily" else None
        if call:
            subject += f": {call.group(1)}"
    return _one_line(subject, SUBJECT_MAX_CHARS)


def email_message_id(msg_id: str, sender: str) -> str:
    """'<goldpaper.<msg_id>@<sender's domain>>': the same for every try of one message, so a retry after a lost
    answer is the same email (Gmail keeps one copy of a Message-ID per mailbox) and never a second, different one."""
    token = msg_id if re.fullmatch(r"[A-Za-z0-9_-]{1,100}", msg_id or "") else \
        hashlib.sha256(str(msg_id).encode("utf-8")).hexdigest()[:32]
    return f"<goldpaper.{token}@{sender.rsplit('@', 1)[-1].lower()}>"


def build_email(message: Notification, *, sender: str, recipient: str) -> EmailMessage:
    """The plain-text UTF-8 email for one message: From the sender (shown as 'goldpaper'), To the one recipient,
    a subject per kind, Date = when the message was composed (Karachi time), Message-ID from msg_id. Built the same
    way on every try (idempotent). No Cc, no Bcc, no attachment, no HTML."""
    sender_problem = email_problem(sender)
    if sender_problem:
        raise NotConfigured(f"The Gmail sender address ([notifier] from) is refused: {sender_problem}.")
    recipient = check_email_recipient(recipient)
    em = EmailMessage(policy=email.policy.SMTP)
    em["From"] = formataddr(("goldpaper", sender.strip()))
    em["To"] = recipient
    em["Subject"] = email_subject(message)
    em["Date"] = format_datetime(to_pkt(message.created_at))
    em["Message-ID"] = email_message_id(message.msg_id, sender.strip())
    em["Auto-Submitted"] = "auto-generated"          # RFC 3834: no auto-replies to it
    if message.priority == "high":
        em["Importance"] = "high"
    body = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", (message.text or "").replace("\r\n", "\n").replace("\r", "\n"))
    em.set_content(body.rstrip("\n") + "\n", subtype="plain", charset="utf-8", cte="quoted-printable")
    return em


def _code_text(code: int | None, raw: Any) -> str:
    text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
    text = _one_line(text, 200)
    return f"{code} {text}".strip() if code else text


class GmailNotifier:
    """Sends each message as one plain-text email through Gmail (adapter 'gmail_smtp'). Standard library only.

    - Connection: SMTP over implicit TLS to smtp.gmail.com:465 (GMAIL_HOST/GMAIL_PORT, fixed) with
      ssl.create_default_context() (certificate and host name verified, TLS 1.2 or newer), a 30 s timeout.
    - Login: [notifier] from (the AI's own Gmail address) and the app password from
      config.read_secret('gmail_app_password'), which only the sender service loads (LoadCredential=). The password is
      kept in this object only, never logged, printed or written; every detail text is scrubbed of it (and of its
      base64 forms) before it leaves this class.
    - Recipient: exactly one address, [notifier] to; every envelope is re-checked against it (check_email_recipient).
    - Message: build_email (subject per kind, Message-ID from msg_id, so retries are the same email).
    - Answers → SendResult:
      - sent → ok=True, sent_at.
      - "not now" (a 4xx answer, 454 too many logins included; no connection; a timeout; a dropped connection; a TLS
        error other than the certificate) → ok=False, queued=True: retry_queued tries again after 1, 2, 4 ... 60 min.
      - refused for good (the login: 535 wrong or revoked app password, 534 sign-in blocked; any other 5xx; a
        certificate that does not verify; no AUTH offered; an address that fails the checks) → ok=False,
        queued=False: not retried; retry_queued holds all delivery and health alerts (through healthchecks.io too,
        since email is the thing that is broken).
    Missing or malformed settings or password → NotConfigured when it is built (get_notifier), so `notify retry`
    exits 2 and every message stays queued."""
    name = "gmail_smtp"
    secret_name = APP_PASSWORD_SECRET

    def __init__(self, *, settings: Settings, clock: Clock, environ: Mapping[str, str] | None = None,
                 smtp_factory: Callable[..., Any] | None = None, timeout: float = SMTP_TIMEOUT_SECONDS):
        self.clock = clock
        self._configured = settings.notify_to          # every envelope is checked against this, at every send
        self.recipient = check_email_recipient(settings.notify_to)
        sender = settings.notify_from
        if sender is None or not str(sender).strip():
            raise NotConfigured("The Gmail sender address is not set: put the AI's own Gmail address in [notifier] "
                                "from in /etc/goldpaper/config.toml.")
        problem = email_problem(sender)
        if problem:
            raise NotConfigured(f"The Gmail sender address ([notifier] from) is refused: {problem}.")
        self.sender = str(sender).strip()
        secret = read_secret(APP_PASSWORD_SECRET, environ)
        if not secret:
            raise NotConfigured(f"The Gmail app password is not set. Enter it on the VPS with `{SET_SECRET_COMMAND}`; "
                                "until then messages stay in the outbox (`sudo goldpaper notify list`).")
        password = normalise_app_password(secret)
        if not APP_PASSWORD.fullmatch(password):
            raise NotConfigured("The stored Gmail app password is not 16 letters. Make a new app password for the "
                                f"sender account and enter it with `{SET_SECRET_COMMAND}`.")
        self._password = password
        login = f"\0{self.sender}\0{password}".encode("utf-8")
        self._hidden = tuple(sorted({password, base64.b64encode(password.encode()).decode(),
                                     base64.b64encode(login).decode()}, key=len, reverse=True))
        self._smtp_factory = smtp_factory
        self.timeout = timeout

    def __repr__(self) -> str:
        return f"GmailNotifier(host={GMAIL_HOST!r}, port={GMAIL_PORT})"   # never the password or the addresses

    def _scrub(self, text: str) -> str:
        """Every detail text leaves this class without the password (or its base64 forms) or the two addresses."""
        for form in self._hidden:
            text = re.sub(re.escape(form), "[hidden]", text, flags=re.I)
        for address, label in ((self.recipient, "[your address]"), (self.sender, "[sender address]")):
            text = re.sub(re.escape(address), label, text, flags=re.I)
        return text

    def _result(self, message: Notification, *, ok: bool, queued: bool, detail: str) -> SendResult:
        detail = self._scrub(detail)
        if not ok:
            log.warning("Email %s (%s) not sent: %s", message.msg_id, message.kind, detail)
        return SendResult(msg_id=message.msg_id, ok=ok, adapter=self.name, queued=queued, detail=detail,
                          sent_at=to_utc_str(self.clock.now()) if ok else None)

    def _connect(self) -> Any:
        factory = self._smtp_factory or smtplib.SMTP_SSL
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        return factory(GMAIL_HOST, GMAIL_PORT, local_hostname=EHLO_NAME, timeout=self.timeout, context=context)

    def send(self, message: Notification) -> SendResult:
        try:
            em = build_email(message, sender=self.sender, recipient=self.recipient)
            to_addrs = [check_email_recipient(self.recipient, configured=self._configured)]
            check_email_recipient(str(em["To"]), configured=self._configured)
            if em["Cc"] is not None or em["Bcc"] is not None:
                raise NotConfigured("An email may go to exactly one recipient; it had Cc or Bcc.")
        except NotConfigured as e:                      # an address is refused: never send, hold delivery
            return self._result(message, ok=False, queued=False, detail=f"Nothing was sent: {e}")
        except (ValueError, TypeError) as e:
            return self._result(message, ok=False, queued=True, detail=f"The email could not be built: {e}")
        retry = "it stays queued and is retried"
        try:
            smtp = self._connect()
            try:
                smtp.set_debuglevel(0)            # never echo the session (the AUTH line carries the password)
                _one_login_mechanism(smtp)        # one login per try, never PLAIN then LOGIN with the same password
                smtp.login(self.sender, self._password)
                refused = smtp.send_message(em, from_addr=self.sender, to_addrs=to_addrs)
            finally:
                _close_quietly(smtp)
        except smtplib.SMTPAuthenticationError as e:
            if 400 <= (e.smtp_code or 0) < 500:
                answer = _code_text(e.smtp_code, e.smtp_error)
                return self._result(message, ok=False, queued=True,
                                    detail=f"Gmail did not take the login now ({answer}); {retry}.")
            return self._result(message, ok=False, queued=False, detail=(
                f"Gmail refused the sender's login ({_code_text(e.smtp_code, e.smtp_error)}). The app password is "
                "wrong or was revoked (changing the AI account's Google password revokes its app passwords), or the "
                "account's 2-Step Verification is off. Nothing more is sent until you make a new app password and "
                f"enter it: {SET_SECRET_COMMAND}, then sudo goldpaper notify-test."))
        except smtplib.SMTPNotSupportedError as e:
            return self._result(message, ok=False, queued=False, detail=(
                f"Gmail did not offer a login ({e}); nothing was sent. Check that the sender is a Gmail account, "
                "then run sudo goldpaper notify-test."))
        except smtplib.SMTPRecipientsRefused as e:
            answers = list(e.recipients.values())
            code, raw = answers[0] if answers else (None, b"")
            return self._refused_or_later(message, code, raw, "recipient")
        except smtplib.SMTPSenderRefused as e:
            return self._refused_or_later(message, e.smtp_code, e.smtp_error, "sender")
        except smtplib.SMTPDataError as e:             # this one message (its content, size or a policy)
            return self._refused_or_later(message, e.smtp_code, e.smtp_error, "message")
        except smtplib.SMTPResponseException as e:     # the greeting or EHLO
            return self._refused_or_later(message, e.smtp_code, e.smtp_error, "connection")
        except smtplib.SMTPServerDisconnected as e:
            return self._result(message, ok=False, queued=True,
                                detail=f"Gmail closed the connection ({_one_line(str(e), 200)}); {retry}.")
        except smtplib.SMTPException as e:
            return self._result(message, ok=False, queued=True,
                                detail=f"Gmail could not take the message now ({type(e).__name__}: "
                                       f"{_one_line(str(e), 200)}); {retry}.")
        except ssl.SSLCertVerificationError as e:
            return self._result(message, ok=False, queued=False, detail=(
                f"The certificate of {GMAIL_HOST} did not verify "
                f"({_one_line(str(getattr(e, 'verify_message', None) or e), 200)}), so "
                "nothing was sent and the password was not used. Check the VPS's clock and its CA certificates "
                "(the ca-certificates package), then run sudo goldpaper notify-test."))
        except OSError as e:                           # no network, DNS, refused, timeout, other TLS errors
            return self._result(message, ok=False, queued=True,
                                detail=f"Gmail is not reachable now ({type(e).__name__}: "
                                       f"{_one_line(str(e), 200) or 'no details'}); {retry}.")
        except Exception as e:  # noqa: BLE001 - anything else: its text is scrubbed here, never raised with it
            return self._result(message, ok=False, queued=True,
                                detail=f"The email failed unexpectedly ({type(e).__name__}: "
                                       f"{_one_line(str(e), 200) or 'no details'}); {retry}.")
        if refused:
            code, raw = next(iter(refused.values()))
            return self._refused_or_later(message, code, raw, "recipient")
        log.info("Email %s (%s) sent through Gmail.", message.msg_id, message.kind)
        return self._result(message, ok=True, queued=False, detail="sent by email through Gmail")

    def _refused_or_later(self, message: Notification, code: int | None, raw: Any, what: str) -> SendResult:
        """A 5xx answer is a refusal for good (a hold, with what to do about it); anything else is 'not now'.
        what: 'recipient', 'sender', 'message' (DATA: this one message) or 'connection' (greeting, EHLO)."""
        answer = _code_text(code, raw)
        name = queue_name(message)
        subject = {"recipient": "the recipient address ([notifier] to)",
                   "sender": "the sender address ([notifier] from)",
                   "message": f"this message ({name})", "connection": "the connection"}[what]
        if code is not None and 500 <= code < 600:
            fix = {
                "recipient": "Nothing more is sent until you check [notifier] to (your own inbox, one plain address) "
                             "in /etc/goldpaper/config.toml, then run sudo goldpaper notify-test.",
                "sender": "Nothing more is sent until you check [notifier] from (the AI's own Gmail address, the "
                          "account the app password belongs to) in /etc/goldpaper/config.toml, then run sudo "
                          "goldpaper notify-test.",
                "message": "Nothing more is sent until you act: run sudo goldpaper notify-test; if Gmail refuses this "
                           f"message again, set it aside with: sudo goldpaper notify skip {name} (it is kept, marked "
                           "skipped, and the rest go out).",
                "connection": "Nothing more is sent until you check that the VPS may send mail to Gmail (its address "
                              "may be blocked), then run sudo goldpaper notify-test.",
            }[what]
            return self._result(message, ok=False, queued=False, detail=f"Gmail refused {subject} for good ({answer}). "
                                                                        f"{fix}")
        return self._result(message, ok=False, queued=True,
                            detail=f"Gmail did not take {subject} now ({answer or 'no answer'}); it stays queued and "
                                   "is retried.")


LOGIN_MECHANISMS = ("PLAIN", "LOGIN")
"""The sign-in mechanisms used, in order (Gmail offers both on 465); exactly one is tried per connection."""


def _one_login_mechanism(smtp: Any) -> None:
    """smtplib's login() tries every mechanism the server offers, one after another, until one works: with Gmail
    (AUTH LOGIN PLAIN ...) a wrong app password would count as two failed logins per try. Leave it exactly one
    (PLAIN, else LOGIN). No AUTH offered → login() raises SMTPNotSupportedError (a hold); AUTH without PLAIN or LOGIN
    → SMTPNotSupportedError here."""
    smtp.ehlo_or_helo_if_needed()
    if not smtp.has_extn("auth"):
        return
    offered = str(smtp.esmtp_features.get("auth", "")).upper().split()
    for mechanism in LOGIN_MECHANISMS:
        if mechanism in offered:
            smtp.esmtp_features["auth"] = mechanism
            return
    raise smtplib.SMTPNotSupportedError("no PLAIN or LOGIN sign-in offered")


def _close_quietly(smtp: Any) -> None:
    """QUIT politely; after a send (or a failure) an error here changes nothing, so it is ignored."""
    try:
        smtp.quit()
    except (smtplib.SMTPException, OSError):
        try:
            smtp.close()
        except OSError:
            pass


class WhatsAppCloudNotifier:
    """Maybe later: WhatsApp was skipped on 31 Oct 2026 (messages go by email through Gmail). Same interface.

    It raises NotConfigured; get_notifier() then fails loudly and every message stays queued in the outbox. Nothing
    here touches the network. Kept, with its channel/group refusal (check_recipient), in case WhatsApp is chosen later.

    Notes for then (stdlib urllib only, no new package):
    - A second number that sends to your main number: register it with the WhatsApp Business Platform (Cloud API).
      A number registered there can no longer be used in the normal WhatsApp app at the same time; messages started
      by the business outside a 24-hour window after your last reply need a pre-approved template; Meta's business
      terms apply.
    - A WhatsApp Channel is NOT allowed as things stand: anyone can follow it, while PHASE1 says the notifier "posts
      only to you" and the accepted Q4 default shows pakgold's numbers "only to you" (pakgold's footer forbids copying
      or republishing). check_recipient refuses a channel or group. Unofficial WhatsApp Web automation breaks
      WhatsApp's terms and is not an option (rule 12).
    - Send: POST https://graph.facebook.com/<api version>/<phone number id>/messages with 'Authorization: Bearer
      <token>' and {"messaging_product": "whatsapp", "to": settings.notify_to, "type": "text", "text": {"body":
      <text>, "preview_url": false}}; 2xx → ok; 429/5xx/network → retried; 401/403 → refused for good (a hold).
    - The token: config.read_secret('whatsapp_token'), loaded only by the sender (LoadCredential=); never logged.
    """
    name = "whatsapp_cloud"

    def __init__(self, *args, **kwargs):
        raise NotConfigured("The WhatsApp sender is not configured yet: WhatsApp was skipped for now (messages go by "
                            "email through Gmail, adapter 'gmail_smtp'). Messages stay in the outbox; read them with "
                            "`goldpaper notify list`.")

    def send(self, message: Notification) -> SendResult:
        raise NotConfigured("The WhatsApp sender is not configured yet; the message stays in the outbox.")


ADAPTERS = {"outbox": OutboxNotifier, "gmail_smtp": GmailNotifier, "whatsapp_cloud": WhatsAppCloudNotifier}


PRIVATE_NUMBER = re.compile(r"^\+?[1-9][0-9]{7,14}$")
"""A phone number in international form (E.164, optional '+'): the only WhatsApp recipient Phase 1 would allow."""


def recipient_kind(to: str | None) -> str:
    """'email' (exactly one plain address), 'number' (a private 1:1 chat with that phone number), 'channel',
    'group' or 'unknown' (anything else, a list of addresses included)."""
    raw = str(to or "").strip()
    t = raw.replace(" ", "").replace("-", "")
    if PRIVATE_NUMBER.match(t):
        return "number"
    low = t.lower()
    if "@newsletter" in low or "whatsapp.com/channel" in low or low.startswith("channel:"):
        return "channel"
    if "@g.us" in low or "chat.whatsapp.com" in low or low.startswith("group:"):
        return "group"
    if email_problem(raw) is None:
        return "email"
    return "unknown"


def check_recipient(to: str | None, adapter: str = "outbox") -> None:
    """Refuse any recipient but your own (review finding 8). PHASE1: the notifier 'posts only to you', and the accepted
    Q4 default stores pakgold's numbers 'shown only to you' (pakgold's footer forbids copying or republishing). Daily
    messages carry pakgold-derived TT-bar prices, so a list of addresses, a WhatsApp Channel (anyone can follow it) or
    a group would republish them.
    - 'gmail_smtp': exactly one plain email address (check_email_recipient); missing → NotConfigured.
    - 'whatsapp_cloud' (maybe later): only a phone number, a private 1:1 chat.
    - 'outbox' (nothing is delivered): your email address or your number; a channel, group or list is refused here too,
      so a wrong recipient is caught before a sender is ever switched on.
    An empty recipient is allowed for the outbox and the WhatsApp stub (nothing is sent)."""
    if adapter == GmailNotifier.name:
        check_email_recipient(to)
        return
    if to is None or not str(to).strip():
        return
    kind = recipient_kind(to)
    if kind == "number" or (kind == "email" and adapter == OutboxNotifier.name):
        return
    if kind == "email":
        raise NotConfigured("The WhatsApp sender sends only to your own number in a private chat; [notifier] to is "
                            "an email address. Messages go by email through Gmail: set [notifier] adapter = "
                            "\"gmail_smtp\".")
    looks = {"channel": "a WhatsApp channel", "group": "a WhatsApp group"}.get(kind, "neither one email address nor "
                                                                                     "a phone number")
    raise NotConfigured(
        f"The message recipient ([notifier] to) looks like {looks}. Phase 1 sends only to your own number or your "
        "own email address, privately: messages carry pakgold's TT-bar prices, which may be shown only to you (a "
        "channel, group or list would republish them). Set [notifier] to to your own email address, e.g. "
        "you@example.org.")


def get_notifier(settings: Settings, clock: Clock) -> Notifier:
    """The adapter named by settings.notifier (default 'outbox'). Unknown name → ValueError. A recipient that is not
    yours alone (a list, a channel, a group, a wrong kind for the adapter) → NotConfigured (check_recipient).
    'gmail_smtp' without its sender address or app password → NotConfigured; 'whatsapp_cloud' always (a stub)."""
    name = settings.notifier or "outbox"
    if name not in ADAPTERS:
        raise ValueError(f"Unknown notifier {name!r}. Choose one of: {', '.join(sorted(ADAPTERS))}.")
    check_recipient(settings.notify_to, name)
    if name == "outbox":
        return OutboxNotifier(settings.outbox_dir, clock)
    return ADAPTERS[name](settings=settings, clock=clock)


def delivery_adapter(environ: Mapping[str, str] | None = None) -> str:
    """The sender service's adapter: [notifier] adapter in the admin config. The admin wrapper and every producer
    (health included) pin GOLDPAPER_NOTIFIER=outbox for themselves, so this reads past that pin."""
    from goldpaper.config import load_settings
    env = {k: v for k, v in (os.environ if environ is None else environ).items() if k != "GOLDPAPER_NOTIFIER"}
    return load_settings(env).notifier or OutboxNotifier.name


def retry_queued(notifier: Notifier, queue_dir: Path, clock: Clock) -> list[SendResult]:
    """Resend queued messages, oldest first; a message that succeeds leaves the queue.

    queue_dir is the outbox folder (settings.outbox_dir); its queue/ subfolder holds the waiting messages. This is the
    sender's job: `notifier` is the delivery adapter. An adapter that raises is treated as a failed send (the message
    stays queued). When the adapter is the outbox itself there is nowhere further to send: nothing moves and [] is
    returned.

    The first failure ends the pass: the next message would most likely fail the same way (the network, Gmail) and
    each try can take the adapter's whole timeout; the rest wait for the next run. Every failure also makes the sender
    pause (attempts/channel.json): after k failures in a row nothing is tried for 1, 2, 4 ... up to 60 minutes,
    however many messages wait or arrive, so a Gmail that says "too many logins" really gets fewer; a delivered
    message ends the pause. A message whose own last failure was too recent also waits. A failure the adapter marks
    as not to be retried (ok=False and queued=False: Gmail refused the login, an address, the message or the
    certificate) also puts delivery on hold (attempts/held.json): while held, nothing is tried and [] is returned,
    the messages stay queued, and the notify_delivery health check fails. `goldpaper notify-test` (after you fix the
    cause) or set-secret.sh gmail_app_password lifts the hold and the pause. Messages are never deleted."""
    outbox = Outbox(Path(queue_dir))
    outbox.ensure()
    if getattr(notifier, "name", None) == OutboxNotifier.name or outbox.held() is not None:
        return []
    if not outbox.channel_due(clock.now()):
        return []
    results: list[SendResult] = []
    for item in outbox.waiting():
        now = clock.now()
        if not outbox.due(item.name, now):
            continue
        adapter = str(getattr(notifier, "name", type(notifier).__name__))
        try:
            res = notifier.send(item.message)
        except Exception as e:  # noqa: BLE001 - a broken adapter must never lose a message
            res = SendResult(msg_id=item.message.msg_id, ok=False, adapter=adapter, queued=True,
                             detail=f"{type(e).__name__}: {e}"[:300])
        at = to_utc_str(clock.now())
        if res.ok and not res.queued:
            outbox.mark_sent(item.name, res, at)
            outbox.channel_ok()
            results.append(res)
            continue
        outbox.record_attempt(item.name, res, at)
        outbox.channel_failed(at)
        if not res.ok and not res.queued:
            outbox.hold(item.name, res, at)
        results.append(replace(res, queued=True))
        break
    return results
