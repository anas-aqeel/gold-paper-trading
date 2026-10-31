"""The notifier (PHASE1 Notifier): every producer queues messages in a file outbox; only the sender service delivers
them, by email through Gmail, to exactly one recipient (your inbox).

    producer → compose.*_message() → OutboxNotifier.send() → outbox/queue/<UTC stamp>_<msg_id>.json + .txt
    sender (`notify retry`) → retry_queued(GmailNotifier) → sent/ (+ .sent.json) | attempts/<name>.jsonl (+ a pause)
                                                         | refused for good → attempts/held.json: nothing more is sent
                                                           until you fix the cause and run `goldpaper notify-test`

Outbox folders: queue/ (written atomically, the .json last), sent/, attempts/ (failed tries, held.json, channel.json:
the sender's failures in a row), alerts/ (one marker per open alert key), keys/ (one marker per daily/weekly key), tmp/.
The app password is only in the sender's credential (config.read_secret('gmail_app_password')).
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
HOLD_FILE, CHANNEL_FILE = "held.json", "channel.json"
NOT_STARTED = "-"
"""The hold's 'name' when the sender itself could not start: no message was tried; it lifts once the sender starts."""
SET_SECRET_COMMAND = "sudo /opt/goldpaper/current/deploy/set-secret.sh gmail_app_password"
RETRY_FIRST_MINUTES, RETRY_MAX_MINUTES = 1, 60
ALERT_REPEAT_HOURS = 24
"""An alert nobody cleared (the runner's 'agent-stopped') may be written again after 24 hours."""


def retry_pause(failures: int) -> timedelta:
    """The pause after `failures` failed tries in a row: 1, 2, 4 ... minutes, at most RETRY_MAX_MINUTES."""
    return timedelta(minutes=min(RETRY_FIRST_MINUTES * 2 ** (max(failures, 1) - 1), RETRY_MAX_MINUTES))


class NotConfigured(NotImplementedError):
    """An adapter that needs a setting or credential first; the CLI says so and exits 2; messages stay queued."""


class Notifier(Protocol):
    name: str

    def send(self, message: Notification) -> SendResult:
        """Deliver one message or queue it for retry (SendResult.queued). Never raises for a delivery failure."""
        ...


# ------------------------------------------------------------------ files (atomic, durable)

def queue_name(message: Notification) -> str:
    """'<UTC stamp>_<msg_id>': the message's file name stem in queue/, sent/ and attempts/."""
    return f"{to_utc_str(parse_utc(message.created_at)).replace('-', '').replace(':', '')}_{message.msg_id}"


def _key_file(folder: Path, key: str) -> Path:
    return folder / (hashlib.sha256(key.encode("utf-8")).hexdigest()[:40] + ".json")


def _fsync_dir(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_atomic(tmp_dir: Path, dest: Path, data: bytes) -> None:
    """Temp file in tmp_dir, fsync, rename onto dest (same file system)."""
    tmp = tmp_dir / f".{dest.name}.{os.getpid()}.tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, dest)
    _fsync_dir(dest.parent)


def _json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


@dataclass(frozen=True, slots=True)
class QueuedMessage:
    name: str
    message: Notification
    queued_at: str | None


class Outbox:
    """The outbox folders: OutboxNotifier queues here, retry_queued (the sender) delivers from here."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def dir(self, sub: str) -> Path:
        return self.root / sub

    def ensure(self) -> None:
        for sub in (QUEUE, SENT, ATTEMPTS, ALERTS, KEYS, TMP):
            self.dir(sub).mkdir(parents=True, exist_ok=True)

    def put(self, message: Notification, *, queued_at: str) -> str:
        name, q = queue_name(message), self.dir(QUEUE)
        _write_atomic(self.dir(TMP), q / f"{name}.txt", (message.text + "\n").encode("utf-8"))
        _write_atomic(self.dir(TMP), q / f"{name}.json", _json_bytes({**to_dict(message), "queued_at": queued_at}))
        return name

    def waiting(self) -> list[QueuedMessage]:
        """Waiting messages, oldest first; an unreadable file is skipped (and stays for you to look at)."""
        out = []
        for p in sorted(self.dir(QUEUE).glob("[!.]*.json")):
            data = _read_json(p)
            try:
                out.append(QueuedMessage(p.stem, from_dict(Notification, data), data.get("queued_at")))
            except (AttributeError, TypeError):
                continue
        return out

    def close_alert(self, key: str) -> None:
        """Remove the open-alert markers of key and of every '<key>#<band>' (the token-expiry bands)."""
        for p in self.dir(ALERTS).glob("*.json"):
            k = (_read_json(p) or {}).get("key", "")
            if k == key or k.startswith(key + "#"):
                p.unlink(missing_ok=True)

    # --- failed tries and the sender's pause (failures in a row, whichever message: 1, 2, 4 ... 60 min)
    def attempts(self, name: str) -> list[dict]:
        p = self.dir(ATTEMPTS) / f"{name}.jsonl"
        return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line] if p.is_file() else []

    def due(self, name: str, now: datetime) -> bool:
        """No failed try yet, or the pause since this message's last one is over."""
        rows = self.attempts(name)
        return not rows or now >= parse_utc(rows[-1]["at"]) + retry_pause(len(rows))

    def latest_attempt(self, since: str) -> tuple[str, dict] | None:
        """The newest failed try of any message at or after `since`: (name, row), or None."""
        rows = [(p.stem, r[-1]) for p in self.dir(ATTEMPTS).glob("*.jsonl") if (r := self.attempts(p.stem))]
        rows = [x for x in rows if x[1]["at"] >= since]
        return max(rows, key=lambda x: x[1]["at"], default=None)

    def channel(self) -> dict | None:
        """{'failures': k, 'at': UTC text} while the sender pauses after k failed tries in a row, else None."""
        return _read_json(self.dir(ATTEMPTS) / CHANNEL_FILE)

    def channel_next_try(self) -> datetime | None:
        data = self.channel()
        return parse_utc(data["at"]) + retry_pause(int(data["failures"])) if data else None

    def channel_due(self, now: datetime) -> bool:
        nxt = self.channel_next_try()
        return nxt is None or now >= nxt

    def channel_failed(self, at: str) -> None:
        failures = int((self.channel() or {}).get("failures") or 0) + 1
        _write_atomic(self.dir(TMP), self.dir(ATTEMPTS) / CHANNEL_FILE, _json_bytes({"failures": failures, "at": at}))

    def channel_ok(self) -> None:
        (self.dir(ATTEMPTS) / CHANNEL_FILE).unlink(missing_ok=True)

    def record_attempt(self, name: str, result: SendResult, at: str) -> None:
        with open(self.dir(ATTEMPTS) / f"{name}.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": at, "adapter": result.adapter, "ok": result.ok, "detail": result.detail},
                                sort_keys=True) + "\n")

    # --- the hold: a refusal that retrying cannot fix stops all delivery until you fix the cause
    def held(self) -> dict | None:
        """The hold ({'at', 'adapter', 'name', 'detail'}) while delivery is on hold, else None."""
        path = self.dir(ATTEMPTS) / HOLD_FILE
        if not path.exists():
            return None
        data = _read_json(path)
        return data if isinstance(data, dict) else \
            {"at": None, "adapter": None, "name": None, "detail": "The hold file could not be read."}

    def hold(self, name: str, result: SendResult, at: str) -> None:
        _write_atomic(self.dir(TMP), self.dir(ATTEMPTS) / HOLD_FILE,
                      _json_bytes({"at": at, "adapter": result.adapter, "name": name, "detail": result.detail}))

    def hold_not_started(self, adapter: str, detail: str, at: str) -> None:
        """The sender could not start: hold delivery so health fails with the reason."""
        self.hold(NOT_STARTED, SendResult(msg_id=NOT_STARTED, ok=False, adapter=adapter, detail=detail), at)

    def release_hold(self) -> dict | None:
        """Lift the hold; returns the hold that was lifted, or None."""
        held = self.held()
        (self.dir(ATTEMPTS) / HOLD_FILE).unlink(missing_ok=True)
        return held

    def skip(self, name: str, at: str) -> None:
        """Set one waiting message aside (`notify skip NAME`): moved to sent/, marked skipped, never deleted."""
        self.mark_sent(name, SendResult(msg_id=name.split("_", 1)[-1], ok=False, adapter="skipped by admin",
                                        detail="set aside by the admin; never delivered"), at)

    def mark_sent(self, name: str, result: SendResult, at: str) -> None:
        """Write the receipt, then move .json (no longer waiting) and .txt to sent/."""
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
    """Queues each message. A repeated dedupe_key is not written again (detail 'duplicate'): an alert while it is open
    (or for ALERT_REPEAT_HOURS), any other key once; an all-clear is always written and closes its alert."""
    name = "outbox"

    def __init__(self, outbox_dir: Path, clock: Clock):
        self.outbox = Outbox(Path(outbox_dir))
        self.outbox.ensure()
        self.clock = clock

    def send(self, message: Notification) -> SendResult:
        """ok=True and queued=True when queued; a full or unwritable disk → ok=False (never raises for that)."""
        now, key = to_utc_str(self.clock.now()), message.dedupe_key
        marker = None
        if key and message.kind != "alert_cleared":
            marker = _key_file(self.outbox.dir(ALERTS if message.kind == "alert" else KEYS), key)
        try:
            if marker is not None and not self._claim(marker, message, now):
                return SendResult(msg_id=message.msg_id, ok=True, adapter=self.name, detail="duplicate")
            self.outbox.put(message, queued_at=now)
            if key and message.kind == "alert_cleared":
                self.outbox.close_alert(key)
        except OSError as e:
            if marker is not None:
                marker.unlink(missing_ok=True)
            return SendResult(msg_id=message.msg_id, ok=False, adapter=self.name,
                              detail=f"could not write to the outbox: {e.strerror or e}")
        return SendResult(msg_id=message.msg_id, ok=True, adapter=self.name, queued=True, detail="queued in the outbox")

    def _claim(self, marker: Path, message: Notification, now: str) -> bool:
        """Create the key's marker (O_EXCL: two producers can't both win); an alert's expires after a day."""
        data = {"key": message.dedupe_key, "msg_id": message.msg_id, "at": now}
        try:
            fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o660)
        except FileExistsError:
            at = (_read_json(marker) or {}).get("at")
            if message.kind != "alert" or (at and self.clock.now() < parse_utc(at) + timedelta(
                    hours=ALERT_REPEAT_HOURS)):
                return False
            _write_atomic(self.outbox.dir(TMP), marker, _json_bytes(data))
            return True
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, sort_keys=True)
        return True


# ------------------------------------------------------------------ email through Gmail (the sender's adapter)

GMAIL_HOST, GMAIL_PORT = "smtp.gmail.com", 465
"""Implicit TLS, fixed here: the app password only ever goes to Gmail over a verified connection."""
SMTP_TIMEOUT_SECONDS = 30.0
APP_PASSWORD_SECRET = "gmail_app_password"
APP_PASSWORD = re.compile(r"[A-Za-z]{16}")
SUBJECTS = {"daily": "goldpaper daily call", "weekly": "goldpaper weekly summary", "alert": "goldpaper ALERT",
            "alert_cleared": "goldpaper alert cleared", "no_decision": "goldpaper: no decision",
            "test": "goldpaper test"}
SUBJECT_MAX_CHARS, EMAIL_MAX_CHARS = 120, 254
EMAIL_ADDRESS = re.compile(
    r"[A-Za-z0-9_%+-]+(?:\.[A-Za-z0-9_%+-]+)*@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}")
"""One plain address: ASCII only, no display name, comment, quotes or list (the same rule as deploy/set-secret.sh)."""
_CONTROL = re.compile(r"[\x00-\x1f\x7f\x85  ]")
LOGIN_MECHANISMS = ("PLAIN", "LOGIN")


def email_problem(value: Any) -> str | None:
    """Why value is not exactly one plain email address, or None."""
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
    if len(v) > EMAIL_MAX_CHARS or not EMAIL_ADDRESS.fullmatch(v) or getaddresses([v]) != [("", v)]:
        return "it is not one plain email address (name@example.org)"
    return None


def check_email_recipient(to: str | Sequence[str] | None, configured: str | None = None) -> str:
    """The one recipient Phase 1 allows (your inbox), or NotConfigured. The address itself is never echoed."""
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


def _one_line(text: str, limit: int) -> str:
    t = " ".join(_CONTROL.sub(" ", text).split())
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


def email_subject(message: Notification) -> str:
    """'goldpaper daily call, Tue 27 Oct 2026: AVOID', 'goldpaper ALERT: <what>', exactly 'goldpaper test', ..."""
    base = SUBJECTS.get(message.kind, "goldpaper message")
    if message.kind == "test":
        return base
    if message.kind in ("alert", "alert_cleared"):
        what = re.sub(r"^(?:Alert|Cleared):\s*", "", _one_line((message.text or "").split("\n", 1)[0], 400))
        return _one_line(f"{base}: {what}" if what else base, SUBJECT_MAX_CHARS)
    d = karachi_date(message.created_at)
    subject = f"{base}, {d:%a} {d.day} {d:%b %Y}"
    call = re.search(r"^Call: (BUY|AVOID)\b", message.text or "", re.M) if message.kind == "daily" else None
    return _one_line(subject + (f": {call.group(1)}" if call else ""), SUBJECT_MAX_CHARS)


def email_message_id(msg_id: str, sender: str) -> str:
    """'<goldpaper.<msg_id>@<sender's domain>>': the same for every try, so a retry is the same email."""
    token = msg_id if re.fullmatch(r"[A-Za-z0-9_-]{1,100}", msg_id or "") else \
        hashlib.sha256(str(msg_id).encode("utf-8")).hexdigest()[:32]
    return f"<goldpaper.{token}@{sender.rsplit('@', 1)[-1].lower()}>"


def build_email(message: Notification, *, sender: str, recipient: str) -> EmailMessage:
    """The plain-text UTF-8 email: From the sender ('goldpaper'), To the one recipient; no Cc, Bcc, HTML or file."""
    if problem := email_problem(sender):
        raise NotConfigured(f"The Gmail sender address ([notifier] from) is refused: {problem}.")
    em = EmailMessage(policy=email.policy.SMTP)
    em["From"] = formataddr(("goldpaper", sender.strip()))
    em["To"] = check_email_recipient(recipient)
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
    text = _one_line(raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw or ""), 200)
    return f"{code} {text}".strip() if code else text


RETRY = "it stays queued and is retried"
REFUSED_FIX = {
    "recipient": "Nothing more is sent until you check [notifier] to (your own inbox, one plain address) in "
                 "/etc/goldpaper/config.toml, then run sudo goldpaper notify-test.",
    "sender": "Nothing more is sent until you check [notifier] from (the AI's own Gmail address, the account the app "
              "password belongs to) in /etc/goldpaper/config.toml, then run sudo goldpaper notify-test.",
    "message": "Nothing more is sent until you act: run sudo goldpaper notify-test; if Gmail refuses this message "
               "again, set it aside with: sudo goldpaper notify skip {name} (it is kept, marked skipped, and the rest "
               "go out).",
    "connection": "Nothing more is sent until you check that the VPS may send mail to Gmail (its address may be "
                  "blocked), then run sudo goldpaper notify-test.",
}


class GmailNotifier:
    """One plain-text email per message through smtp.gmail.com:465 (verified TLS 1.2+, 30 s), logged in with the
    sender's app password (kept in this object only; every detail is scrubbed of it and of the two addresses).
    Answers → SendResult: sent → ok; "not now" (4xx, no connection, a timeout, a dropped connection) → queued, retried;
    refused for good (535/534 login, other 5xx, a certificate that does not verify, no AUTH) → ok=False, queued=False:
    retry_queued holds all delivery. Missing settings or password → NotConfigured when it is built."""
    name = "gmail_smtp"
    secret_name = APP_PASSWORD_SECRET

    def __init__(self, *, settings: Settings, clock: Clock, environ: Mapping[str, str] | None = None,
                 smtp_factory: Callable[..., Any] | None = None, timeout: float = SMTP_TIMEOUT_SECONDS):
        self.clock = clock
        self.recipient = check_email_recipient(settings.notify_to)
        sender = settings.notify_from
        if sender is None or not str(sender).strip():
            raise NotConfigured("The Gmail sender address is not set: put the AI's own Gmail address in [notifier] "
                                "from in /etc/goldpaper/config.toml.")
        if problem := email_problem(sender):
            raise NotConfigured(f"The Gmail sender address ([notifier] from) is refused: {problem}.")
        self.sender = str(sender).strip()
        secret = read_secret(APP_PASSWORD_SECRET, environ)
        if not secret:
            raise NotConfigured(f"The Gmail app password is not set. Enter it on the VPS with `{SET_SECRET_COMMAND}`; "
                                "until then messages stay in the outbox (`sudo goldpaper notify list`).")
        password = "".join(secret.split())          # Google shows four groups of four letters
        if not APP_PASSWORD.fullmatch(password):
            raise NotConfigured("The stored Gmail app password is not 16 letters. Make a new app password for the "
                                f"sender account and enter it with `{SET_SECRET_COMMAND}`.")
        self._password = password
        login = f"\0{self.sender}\0{password}".encode("utf-8")
        self._hidden = tuple(sorted({password, base64.b64encode(password.encode()).decode(),
                                     base64.b64encode(login).decode()}, key=len, reverse=True))
        self._smtp_factory, self.timeout = smtp_factory, timeout

    def __repr__(self) -> str:
        return f"GmailNotifier(host={GMAIL_HOST!r}, port={GMAIL_PORT})"   # never the password or the addresses

    def _result(self, message: Notification, *, ok: bool, queued: bool, detail: str) -> SendResult:
        for form in self._hidden:
            detail = re.sub(re.escape(form), "[hidden]", detail, flags=re.I)
        for address, label in ((self.recipient, "[your address]"), (self.sender, "[sender address]")):
            detail = re.sub(re.escape(address), label, detail, flags=re.I)
        if not ok:
            log.warning("Email %s (%s) not sent: %s", message.msg_id, message.kind, detail)
        return SendResult(msg_id=message.msg_id, ok=ok, adapter=self.name, queued=queued, detail=detail,
                          sent_at=to_utc_str(self.clock.now()) if ok else None)

    def send(self, message: Notification) -> SendResult:
        try:
            em = build_email(message, sender=self.sender, recipient=self.recipient)
        except NotConfigured as e:                      # an address is refused: never send, hold delivery
            return self._result(message, ok=False, queued=False, detail=f"Nothing was sent: {e}")
        except (ValueError, TypeError) as e:
            return self._result(message, ok=False, queued=True, detail=f"The email could not be built: {e}")
        try:
            refused = self._deliver(em)
        except Exception as e:  # noqa: BLE001 - every failure becomes a scrubbed SendResult, never raised with it
            return self._failure(message, e)
        if refused:
            code, raw = next(iter(refused.values()))
            return self._refused_or_later(message, code, raw, "recipient")
        log.info("Email %s (%s) sent through Gmail.", message.msg_id, message.kind)
        return self._result(message, ok=True, queued=False, detail="sent by email through Gmail")

    def _deliver(self, em: EmailMessage) -> dict:
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        smtp = (self._smtp_factory or smtplib.SMTP_SSL)(GMAIL_HOST, GMAIL_PORT, local_hostname="localhost",
                                                        timeout=self.timeout, context=context)
        try:
            smtp.set_debuglevel(0)            # never echo the session (the AUTH line carries the password)
            _one_login_mechanism(smtp)        # one login per try, never PLAIN then LOGIN with the same password
            smtp.login(self.sender, self._password)
            return smtp.send_message(em, from_addr=self.sender, to_addrs=[self.recipient])
        finally:
            try:
                smtp.quit()
            except (smtplib.SMTPException, OSError):
                try:
                    smtp.close()
                except OSError:
                    pass

    def _failure(self, message: Notification, e: Exception) -> SendResult:
        """An exception from the SMTP session → 'not now' (queued) or 'refused for good' (a hold)."""
        later = lambda detail: self._result(message, ok=False, queued=True, detail=detail)  # noqa: E731
        refused = lambda detail: self._result(message, ok=False, queued=False, detail=detail)  # noqa: E731
        if isinstance(e, smtplib.SMTPAuthenticationError):
            answer = _code_text(e.smtp_code, e.smtp_error)
            if 400 <= (e.smtp_code or 0) < 500:
                return later(f"Gmail did not take the login now ({answer}); {RETRY}.")
            return refused(f"Gmail refused the sender's login ({answer}). The app password is wrong or was revoked "
                           "(changing the AI account's Google password revokes its app passwords), or the account's "
                           "2-Step Verification is off. Nothing more is sent until you make a new app password and "
                           f"enter it: {SET_SECRET_COMMAND}, then sudo goldpaper notify-test.")
        if isinstance(e, smtplib.SMTPNotSupportedError):
            return refused(f"Gmail did not offer a login ({e}); nothing was sent. Check that the sender is a Gmail "
                           "account, then run sudo goldpaper notify-test.")
        if isinstance(e, smtplib.SMTPRecipientsRefused):
            code, raw = next(iter(e.recipients.values()), (None, b""))
            return self._refused_or_later(message, code, raw, "recipient")
        for kind, what in ((smtplib.SMTPSenderRefused, "sender"), (smtplib.SMTPDataError, "message"),
                           (smtplib.SMTPResponseException, "connection")):
            if isinstance(e, kind):
                return self._refused_or_later(message, e.smtp_code, e.smtp_error, what)  # type: ignore[attr-defined]
        if isinstance(e, smtplib.SMTPServerDisconnected):
            return later(f"Gmail closed the connection ({_one_line(str(e), 200)}); {RETRY}.")
        if isinstance(e, smtplib.SMTPException):
            return later(f"Gmail could not take the message now ({type(e).__name__}: {_one_line(str(e), 200)}); "
                         f"{RETRY}.")
        if isinstance(e, ssl.SSLCertVerificationError):
            return refused(f"The certificate of {GMAIL_HOST} did not verify "
                           f"({_one_line(str(getattr(e, 'verify_message', None) or e), 200)}), so nothing was sent "
                           "and the password was not used. Check the VPS's clock and its CA certificates (the "
                           "ca-certificates package), then run sudo goldpaper notify-test.")
        what = "Gmail is not reachable now" if isinstance(e, OSError) else "The email failed unexpectedly"
        return later(f"{what} ({type(e).__name__}: {_one_line(str(e), 200) or 'no details'}); {RETRY}.")

    def _refused_or_later(self, message: Notification, code: int | None, raw: Any, what: str) -> SendResult:
        """5xx is a refusal for good (a hold, with what to do); anything else is 'not now'."""
        answer, name = _code_text(code, raw), queue_name(message)
        subject = {"recipient": "the recipient address ([notifier] to)",
                   "sender": "the sender address ([notifier] from)",
                   "message": f"this message ({name})", "connection": "the connection"}[what]
        if code is not None and 500 <= code < 600:
            return self._result(message, ok=False, queued=False,
                                detail=f"Gmail refused {subject} for good ({answer}). "
                                       f"{REFUSED_FIX[what].format(name=name)}")
        return self._result(message, ok=False, queued=True,
                            detail=f"Gmail did not take {subject} now ({answer or 'no answer'}); {RETRY}.")


def _one_login_mechanism(smtp: Any) -> None:
    """smtplib's login() tries every offered mechanism in turn: a wrong password would count as two failed logins.
    Leave exactly one (PLAIN, else LOGIN); AUTH without either → SMTPNotSupportedError."""
    smtp.ehlo_or_helo_if_needed()
    if not smtp.has_extn("auth"):
        return
    offered = str(smtp.esmtp_features.get("auth", "")).upper().split()
    for mechanism in LOGIN_MECHANISMS:
        if mechanism in offered:
            smtp.esmtp_features["auth"] = mechanism
            return
    raise smtplib.SMTPNotSupportedError("no PLAIN or LOGIN sign-in offered")


ADAPTERS = {"outbox": OutboxNotifier, "gmail_smtp": GmailNotifier}


def get_notifier(settings: Settings, clock: Clock) -> Notifier:
    """The adapter named by settings.notifier. Unknown → ValueError. A recipient that is not one plain address (a list,
    a channel, a group) → NotConfigured, for the outbox too, so it is caught before a sender is switched on."""
    name = settings.notifier or "outbox"
    if name not in ADAPTERS:
        raise ValueError(f"Unknown notifier {name!r}. Choose one of: {', '.join(sorted(ADAPTERS))}.")
    if name == "outbox":
        if settings.notify_to and str(settings.notify_to).strip():
            check_email_recipient(str(settings.notify_to))
        return OutboxNotifier(settings.outbox_dir, clock)
    return GmailNotifier(settings=settings, clock=clock)


def delivery_adapter(environ: Mapping[str, str] | None = None) -> str:
    """The sender's adapter ([notifier] adapter in the admin config), read past the producers' outbox pin."""
    from goldpaper.config import load_settings
    env = {k: v for k, v in (os.environ if environ is None else environ).items() if k != "GOLDPAPER_NOTIFIER"}
    return load_settings(env).notifier or OutboxNotifier.name


def retry_queued(notifier: Notifier, queue_dir: Path, clock: Clock) -> list[SendResult]:
    """The sender's pass: deliver waiting messages oldest first. Nothing while held, while the sender pauses, or when
    the adapter is the outbox itself. The first failure ends the pass (the next would most likely fail the same way),
    records the try and pauses the sender; a refusal for good also holds delivery. Messages are never deleted."""
    outbox = Outbox(Path(queue_dir))
    outbox.ensure()
    if notifier.name == OutboxNotifier.name or outbox.held() is not None or not outbox.channel_due(clock.now()):
        return []
    results: list[SendResult] = []
    for item in outbox.waiting():
        if not outbox.due(item.name, clock.now()):
            continue
        try:
            res = notifier.send(item.message)
        except Exception as e:  # noqa: BLE001 - a broken adapter must never lose a message
            res = SendResult(msg_id=item.message.msg_id, ok=False, adapter=notifier.name, queued=True,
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
