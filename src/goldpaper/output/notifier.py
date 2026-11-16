"""The notifier: every producer queues messages in a file outbox; only the sender service delivers them, by Gmail to
your one inbox, with retries, a pause after repeated failures and a hold on a refusal for good."""

from __future__ import annotations

import base64
import contextlib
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
from typing import Any, Callable, Mapping, Protocol

from goldpaper.config import Settings, load_settings, read_secret
from goldpaper.timeutil import Clock, parse_utc, to_pkt, to_utc_str
from goldpaper.types import Notification, SendResult, from_plain, to_dict

log = logging.getLogger("goldpaper.output.notifier")

QUEUE, SENT, ATTEMPTS, ALERTS, KEYS = "queue", "sent", "attempts", "alerts", "keys"
HOLD_FILE, CHANNEL_FILE = "held.json", "channel.json"
NOT_STARTED = "-"
SET_SECRET_COMMAND = "sudo /opt/goldpaper/current/deploy/set-secret.sh gmail_app_password"
RETRY_FIRST_MINUTES, RETRY_MAX_MINUTES = 1, 60
ALERT_REPEAT_HOURS = 24


def retry_pause(failures: int) -> timedelta:
    """1, 2, 4 ... minutes, at most RETRY_MAX_MINUTES."""
    return timedelta(minutes=min(RETRY_FIRST_MINUTES * 2 ** (max(failures, 1) - 1), RETRY_MAX_MINUTES))


class NotConfigured(NotImplementedError):
    """The CLI says so and exits 2; messages stay queued."""


class Notifier(Protocol):
    name: str

    def send(self, message: Notification) -> SendResult:
        """Deliver one message or queue it for retry (SendResult.queued). Never raises for a delivery failure."""
        ...


def queue_name(message: Notification) -> str:
    return f"{to_utc_str(parse_utc(message.created_at)).replace('-', '').replace(':', '')}_{message.msg_id}"


def _key_file(folder: Path, key: str) -> Path:
    return folder / (hashlib.sha256(key.encode("utf-8")).hexdigest()[:40] + ".json")


def _fsync_dir(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_atomic(dest: Path, data: bytes) -> None:
    """A temp file beside dest, then a rename: units mount the outbox's folders apart, so a rename between them fails."""
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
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

    def __init__(self, root: Path):
        self.root = Path(root)

    def dir(self, sub: str) -> Path:
        return self.root / sub

    def ensure(self) -> None:
        for sub in (QUEUE, SENT, ATTEMPTS, ALERTS, KEYS):
            self.dir(sub).mkdir(parents=True, exist_ok=True)

    def put(self, message: Notification, *, queued_at: str) -> str:
        name, q = queue_name(message), self.dir(QUEUE)
        _write_atomic(q / f"{name}.txt", (message.text + "\n").encode("utf-8"))
        _write_atomic(q / f"{name}.json", _json_bytes({**to_dict(message), "queued_at": queued_at}))
        return name

    def waiting(self) -> list[QueuedMessage]:
        out = []
        for p in sorted(self.dir(QUEUE).glob("[!.]*.json")):
            data = _read_json(p)
            try:
                out.append(QueuedMessage(p.stem, from_plain(Notification, data), data.get("queued_at")))
            except (AttributeError, TypeError):
                continue
        return out

    def close_alert(self, key: str) -> None:
        for p in self.dir(ALERTS).glob("*.json"):
            k = (_read_json(p) or {}).get("key", "")
            if k == key or k.startswith(key + "#"):
                p.unlink(missing_ok=True)

    # --- failed tries and the sender's pause (failures in a row, whichever message: 1, 2, 4 ... 60 min)
    def attempts(self, name: str) -> list[dict]:
        p = self.dir(ATTEMPTS) / f"{name}.jsonl"
        return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line] if p.is_file() else []

    def due(self, name: str, now: datetime) -> bool:
        rows = self.attempts(name)
        return not rows or now >= parse_utc(rows[-1]["at"]) + retry_pause(len(rows))

    def latest_attempt(self, since: str) -> tuple[str, dict] | None:
        rows = [(p.stem, r[-1]) for p in self.dir(ATTEMPTS).glob("*.jsonl") if (r := self.attempts(p.stem))]
        rows = [x for x in rows if x[1]["at"] >= since]
        return max(rows, key=lambda x: x[1]["at"], default=None)

    def channel(self) -> dict | None:
        return _read_json(self.dir(ATTEMPTS) / CHANNEL_FILE)

    def channel_next_try(self) -> datetime | None:
        data = self.channel()
        return parse_utc(data["at"]) + retry_pause(int(data["failures"])) if data else None

    def channel_due(self, now: datetime) -> bool:
        nxt = self.channel_next_try()
        return nxt is None or now >= nxt

    def channel_failed(self, at: str) -> None:
        failures = int((self.channel() or {}).get("failures") or 0) + 1
        _write_atomic(self.dir(ATTEMPTS) / CHANNEL_FILE, _json_bytes({"failures": failures, "at": at}))

    def channel_ok(self) -> None:
        (self.dir(ATTEMPTS) / CHANNEL_FILE).unlink(missing_ok=True)

    def record_attempt(self, name: str, result: SendResult, at: str) -> None:
        with open(self.dir(ATTEMPTS) / f"{name}.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": at, "adapter": result.adapter, "ok": result.ok, "detail": result.detail},
                                sort_keys=True) + "\n")

    # --- the hold: a refusal that retrying cannot fix stops all delivery until you fix the cause
    def held(self) -> dict | None:
        path = self.dir(ATTEMPTS) / HOLD_FILE
        if not path.exists():
            return None
        data = _read_json(path)
        return data if isinstance(data, dict) else \
            {"at": None, "adapter": None, "name": None, "detail": "The hold file could not be read."}

    def hold(self, name: str, result: SendResult, at: str) -> None:
        _write_atomic(self.dir(ATTEMPTS) / HOLD_FILE,
                      _json_bytes({"at": at, "adapter": result.adapter, "name": name, "detail": result.detail}))

    def hold_not_started(self, adapter: str, detail: str, at: str) -> None:
        self.hold(NOT_STARTED, SendResult(msg_id=NOT_STARTED, ok=False, adapter=adapter, detail=detail), at)

    def release_hold(self) -> dict | None:
        held = self.held()
        (self.dir(ATTEMPTS) / HOLD_FILE).unlink(missing_ok=True)
        return held

    def skip(self, name: str, at: str) -> None:
        """Moved to sent/, marked skipped, never deleted."""
        self.mark_sent(name, SendResult(msg_id=name.split("_", 1)[-1], ok=False, adapter="skipped by admin",
                                        detail="set aside by the admin; never delivered"), at)

    def mark_sent(self, name: str, result: SendResult, at: str) -> None:
        sent, q = self.dir(SENT), self.dir(QUEUE)
        _write_atomic(sent / f"{name}.sent.json",
                      _json_bytes({"msg_id": result.msg_id, "sent_at": result.sent_at or at, "adapter": result.adapter,
                                   "detail": result.detail}))
        os.replace(q / f"{name}.json", sent / f"{name}.json")
        if (q / f"{name}.txt").exists():
            os.replace(q / f"{name}.txt", sent / f"{name}.txt")
        _fsync_dir(q)
        _fsync_dir(sent)


class OutboxNotifier:
    """Queues each message; a repeated dedupe_key is not written again."""
    name = "outbox"

    def __init__(self, outbox_dir: Path, clock: Clock, shorten: Callable[[Notification], Notification] | None = None):
        self.outbox = Outbox(Path(outbox_dir))
        self.outbox.ensure()
        self.clock, self.shorten = clock, shorten

    def send(self, message: Notification) -> SendResult:
        """ok=True and queued=True when queued; a full or unwritable disk → ok=False (never raises for that). With
        shorten ([notifier] style short), the message as compose.short() cuts it."""
        message = self.shorten(message) if self.shorten else message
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
            _write_atomic(marker, _json_bytes(data))
            return True
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, sort_keys=True)
        return True


GMAIL_HOST, GMAIL_PORT = "smtp.gmail.com", 465
SMTP_TIMEOUT_SECONDS = 30.0
APP_PASSWORD_SECRET = "gmail_app_password"
APP_PASSWORD = re.compile(r"[A-Za-z]{16}")
SUBJECTS = {"alert": "goldpaper ALERT", "alert_cleared": "goldpaper alert cleared", "event": "goldpaper EVENT",
            "test": "goldpaper test"}
OWN_SUBJECT = ("run", "no_decision")   # kinds whose first line is the subject, left out of the body
SUBJECT_MAX_CHARS, EMAIL_MAX_CHARS = 120, 254
EMAIL_ADDRESS = re.compile(
    r"[A-Za-z0-9_%+-]+(?:\.[A-Za-z0-9_%+-]+)*@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f\x85  ]")
LOGIN_MECHANISMS = ("PLAIN", "LOGIN")


def email_problem(value: Any) -> str | None:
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


def check_email_recipient(to: str | None) -> str:
    """The one recipient Phase 1 allows; the address is never echoed."""
    if not (to or "").strip():
        raise NotConfigured("The email recipient is not set: put your own address in [notifier] to in "
                            "/etc/goldpaper/config.toml (exactly one plain address).")
    if problem := email_problem(to):
        raise NotConfigured(f"The email recipient ([notifier] to) is refused: {problem}. Phase 1 sends only to your "
                            "own inbox, one address: messages carry pakgold's TT-bar prices, which may be shown only "
                            "to you (a list, group or channel would republish them).")
    return to.strip()


def hide_addresses(text: str, recipient: str | None, sender: str | None) -> str:
    for address, label in ((recipient, "[your address]"), (sender, "[sender address]")):
        if address and address.strip():
            text = re.sub(re.escape(address.strip()), label, text, flags=re.I)
    return text


def _one_line(text: str, limit: int) -> str:
    t = " ".join(_CONTROL.sub(" ", text).split())
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


def email_subject(message: Notification) -> str:
    """The message's first line: a run's or no-decision's as it is (its own subject), others after the kind's
    prefix."""
    base = SUBJECTS.get(message.kind, "goldpaper")
    if message.kind == "test":
        return base
    first = _one_line((message.text or "").split("\n", 1)[0], 400)
    if message.kind in OWN_SUBJECT:
        return _one_line(first or base, SUBJECT_MAX_CHARS)
    what = re.sub(r"^(?:Alert|Cleared):\s*", "", first)
    return _one_line(f"{base}: {what}" if what else base, SUBJECT_MAX_CHARS)


def email_message_id(msg_id: str, sender: str) -> str:
    """The same for every try, so a retry is the same email."""
    token = msg_id if re.fullmatch(r"[A-Za-z0-9_-]{1,100}", msg_id or "") else \
        hashlib.sha256(str(msg_id).encode("utf-8")).hexdigest()[:32]
    return f"<goldpaper.{token}@{sender.rsplit('@', 1)[-1].lower()}>"


def build_email(message: Notification, *, sender: str, recipient: str) -> EmailMessage:
    em = EmailMessage(policy=email.policy.SMTP)
    em["From"] = formataddr(("goldpaper", sender.strip()))
    em["To"] = recipient
    em["Subject"] = email_subject(message)
    em["Date"] = format_datetime(to_pkt(message.created_at))
    em["Message-ID"] = email_message_id(message.msg_id, sender.strip())
    em["Auto-Submitted"] = "auto-generated"          # RFC 3834: no auto-replies to it
    if message.priority == "high":
        em["Importance"] = "high"
    text = message.text or ""
    text = text.partition("\n")[2].lstrip("\n") if message.kind in OWN_SUBJECT else text   # the subject goes once
    body = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text.replace("\r\n", "\n").replace("\r", "\n"))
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
    """One plain-text email per message via smtp.gmail.com:465 (verified TLS 1.2+), app password login."""
    name = "gmail_smtp"
    secret_name = APP_PASSWORD_SECRET

    def __init__(self, *, settings: Settings, clock: Clock, environ: Mapping[str, str] | None = None,
                 smtp_factory: Callable[..., Any] | None = None):
        self.clock = clock
        self.recipient = check_email_recipient(settings.notify_to)
        sender = settings.notify_from
        if problem := email_problem(sender):
            raise NotConfigured("The Gmail sender address is not set: put the AI's own Gmail address in [notifier] "
                                "from in /etc/goldpaper/config.toml." if sender is None else
                                f"The Gmail sender address ([notifier] from) is refused: {problem}.")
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
        self._smtp_factory = smtp_factory

    def __repr__(self) -> str:
        return f"GmailNotifier(host={GMAIL_HOST!r}, port={GMAIL_PORT})"   # never the password or the addresses

    def _result(self, message: Notification, *, ok: bool, queued: bool, detail: str) -> SendResult:
        for form in self._hidden:
            detail = re.sub(re.escape(form), "[hidden]", detail, flags=re.I)
        detail = hide_addresses(detail, self.recipient, self.sender)
        if not ok:
            log.warning("Email %s (%s) not sent: %s", message.msg_id, message.kind, detail)
        return SendResult(msg_id=message.msg_id, ok=ok, adapter=self.name, queued=queued, detail=detail,
                          sent_at=to_utc_str(self.clock.now()) if ok else None)

    def send(self, message: Notification) -> SendResult:
        try:
            em = build_email(message, sender=self.sender, recipient=self.recipient)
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
                                                        timeout=SMTP_TIMEOUT_SECONDS, context=context)
        try:
            smtp.set_debuglevel(0)            # never echo the session (the AUTH line carries the password)
            _one_login_mechanism(smtp)        # one login per try, never PLAIN then LOGIN with the same password
            smtp.login(self.sender, self._password)
            return smtp.send_message(em, from_addr=self.sender, to_addrs=[self.recipient])
        finally:
            try:
                smtp.quit()
            except (smtplib.SMTPException, OSError):
                with contextlib.suppress(OSError):
                    smtp.close()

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
    name = settings.notifier or "outbox"
    if name not in ADAPTERS:
        raise ValueError(f"Unknown notifier {name!r}. Choose one of: {', '.join(sorted(ADAPTERS))}.")
    if name == "outbox":
        if settings.notify_to and str(settings.notify_to).strip():
            check_email_recipient(str(settings.notify_to))
        return OutboxNotifier(settings.outbox_dir, clock)
    return GmailNotifier(settings=settings, clock=clock)


def delivery_adapter() -> str:
    env = {k: v for k, v in os.environ.items() if k != "GOLDPAPER_NOTIFIER"}   # past a unit's outbox pin
    return load_settings(env).notifier or OutboxNotifier.name


def retry_queued(notifier: Notifier, queue_dir: Path, clock: Clock) -> list[SendResult]:
    """The sender's pass: deliver waiting messages oldest first, unless held or paused."""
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
