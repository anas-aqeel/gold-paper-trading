"""The notifier: one interface, pluggable senders. Owner: builder 'ops'.

31 Oct 2026 decision: Telegram is replaced by WhatsApp. You will connect a second WhatsApp account used only by the AI
and have it send updates to your main number, or use a channel; the sender adapter waits for that choice. Only the
first meets PHASE1 ("posts only to you") and the Q4 default (pakgold's numbers shown only to you): a channel would
republish pakgold-derived prices, so get_notifier() refuses a channel or group recipient (check_recipient). So:
- ``Notifier`` is the interface every caller uses (the runner, the checks engine, health, the weekly job);
- ``OutboxNotifier`` (now): writes each message as files in settings.outbox_dir; nothing leaves the VPS;
- ``WhatsAppCloudNotifier`` (later): sends through the WhatsApp Cloud API with a token loaded only by the sender
  service (config.read_secret('whatsapp_token')); not implemented until you choose.
PHASE1 (was "Telegram"): send-only; posts only to you; plain text; links and any instructions inside quoted news are
removed (goldpaper.output.compose); only the message-sender service holds the token; alerts go out at once and again
when cleared; failed sends are queued and retried.

How a message travels (the outbox pattern):

    producer (runner, health, weekly; any service user)            sender service (user goldpaper-sender only)
      compose.*_message() → OutboxNotifier.send()                    `goldpaper notify retry` (path unit + timer)
        → outbox/queue/<UTC stamp>_<msg_id>.json + .txt  ───────→    retry_queued(<delivery adapter>, outbox)
                                                                       ok   → outbox/sent/ (+ .sent.json receipt)
                                                                       fail → outbox/attempts/<name>.jsonl, retried
                                                                              later with a growing pause

Producers always write to the outbox (their units pin GOLDPAPER_NOTIFIER=outbox), so no producer ever holds the
WhatsApp token. Only the sender service is configured with a delivery adapter (admin config [notifier] adapter). While
that adapter is 'outbox' (today) the outbox IS the destination: messages wait in outbox/queue/ and you can read them
on the VPS with `goldpaper notify list`.

Outbox folder layout (settings.outbox_dir):
  queue/      waiting messages: <name>.json (the Notification) and <name>.txt (its text); written atomically (temp file
              in tmp/, then rename), the .json last, so a reader never sees half a message
  sent/       delivered messages (moved here by the sender) and <name>.sent.json (when, which adapter)
  attempts/   <name>.jsonl, one line per failed delivery attempt (kept outside queue/ so a path unit watching queue/
              is not re-triggered by its own bookkeeping)
  alerts/     one marker per open alert dedupe_key: a repeated alert is not written again until it is cleared (or 24 h
              have passed); the all-clear for key K closes K and every 'K#<band>' (health raises
              'token_expiry_days#14 days' etc.)
  keys/       one marker per other dedupe_key ('daily:2026-10-27'): a daily, no-decision or weekly message is written
              once
  tmp/        temp files for atomic writes
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from goldpaper.config import Settings
from goldpaper.timeutil import Clock, parse_utc, to_utc_str
from goldpaper.types import Notification, SendResult, from_dict, to_dict

QUEUE, SENT, ATTEMPTS, ALERTS, KEYS, TMP = "queue", "sent", "attempts", "alerts", "keys", "tmp"
RETRY_FIRST_MINUTES = 1
RETRY_MAX_MINUTES = 60
"""Failed sends are retried after 1, 2, 4, ... minutes, at most every 60 minutes."""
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
        name = f"{_stamp(message.created_at)}_{message.msg_id}"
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
        pause = min(RETRY_FIRST_MINUTES * 2 ** (len(rows) - 1), RETRY_MAX_MINUTES)
        try:
            return now >= parse_utc(rows[-1]["at"]) + timedelta(minutes=pause)
        except (KeyError, ValueError):
            return True

    def record_attempt(self, name: str, result: SendResult, at: str) -> None:
        line = json.dumps({"at": at, "adapter": result.adapter, "ok": result.ok, "detail": result.detail},
                          sort_keys=True)
        with open(self.dir(ATTEMPTS) / f"{name}.jsonl", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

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


class WhatsAppCloudNotifier:
    """Pending your choice of sender (second account to your main number, or a channel). Same interface.

    It raises NotConfigured until it is built; get_notifier() then fails loudly and every message stays queued in the
    outbox. Nothing here touches the network.

    TODO (after you choose; stdlib urllib only, no new package):
    - Option A, a second number that sends to your main number: register that number with the WhatsApp Business
      Platform (Cloud API). To check before choosing: a number registered there can no longer be used in the normal
      WhatsApp app at the same time; messages started by the business outside a 24-hour window after your last reply
      need a pre-approved message template (a short 'daily update ready' template, or reply once a day to keep the
      window open); Meta's business terms apply.
    - Option B, a WhatsApp Channel: NOT allowed in Phase 1 as things stand. A channel can be followed by anyone,
      while PHASE1 says the notifier "posts only to you" and the accepted Q4 default shows pakgold's numbers "only to
      you" (pakgold's footer forbids copying or republishing); the daily message carries pakgold-derived TT-bar
      prices. get_notifier() refuses a channel or group recipient (check_recipient). If a channel is ever chosen, it
      must carry no pakgold-derived prices or other restricted figures, and Meta must offer an official way to post
      to it; unofficial WhatsApp Web automation breaks WhatsApp's terms and is not an option (rule 12).
    - Send: POST https://graph.facebook.com/<api version>/<phone number id>/messages with header
      'Authorization: Bearer <token>' and JSON {"messaging_product": "whatsapp", "to": settings.notify_to,
      "type": "text", "text": {"body": <text>, "preview_url": false}}; 10 s timeout; 2xx → SendResult(ok=True,
      sent_at); 429/5xx/network → ok=False (retried by retry_queued); 401/403 → ok=False and an alert by another route.
    - The token comes only from config.read_secret('whatsapp_token') in the sender service (LoadCredential=); never
      logged; the URL carries no secret. The sender's egress allowlist gets graph.facebook.com only.
    - Keep the text plain (compose already removes links; preview_url false) and under 4,096 characters.
    """
    name = "whatsapp_cloud"

    def __init__(self, *args, **kwargs):
        raise NotConfigured("The WhatsApp sender is not configured yet: it waits for your choice (a second WhatsApp "
                            "account sending to your main number, or a channel). Messages stay in the outbox until "
                            "then; read them with `goldpaper notify list`.")

    def send(self, message: Notification) -> SendResult:
        raise NotConfigured("The WhatsApp sender is not configured yet; the message stays in the outbox.")


ADAPTERS = {"outbox": OutboxNotifier, "whatsapp_cloud": WhatsAppCloudNotifier}


PRIVATE_NUMBER = re.compile(r"^\+?[1-9][0-9]{7,14}$")
"""A phone number in international form (E.164, optional '+'): the only recipient Phase 1 allows."""


def recipient_kind(to: str | None) -> str:
    """'number' (a private 1:1 chat with that phone number), 'channel', 'group' or 'unknown'."""
    t = (to or "").strip().replace(" ", "").replace("-", "")
    if PRIVATE_NUMBER.match(t):
        return "number"
    low = t.lower()
    if "@newsletter" in low or "whatsapp.com/channel" in low or low.startswith("channel:"):
        return "channel"
    if "@g.us" in low or "chat.whatsapp.com" in low or low.startswith("group:"):
        return "group"
    return "unknown"


def check_recipient(to: str | None) -> None:
    """Refuse any recipient but your own number (review finding 8). PHASE1: the notifier 'posts only to you', and the
    accepted Q4 default stores pakgold's numbers 'shown only to you' (pakgold's footer forbids copying or
    republishing). Daily messages carry pakgold-derived TT-bar prices, so a WhatsApp Channel (anyone can follow it)
    or a group would republish them. Until you decide otherwise, only a private 1:1 chat to your number is allowed."""
    if to is None or not str(to).strip():
        return
    kind = recipient_kind(to)
    if kind != "number":
        raise NotConfigured(
            f"The message recipient looks like a {'WhatsApp ' + kind if kind != 'unknown' else 'non-phone-number'} "
            "address. Phase 1 sends only to your own number in a private chat: messages carry pakgold's TT-bar "
            "prices, which may be shown only to you (a channel or group would republish them). Set [notifier] to "
            "to your number, e.g. +923001234567.")


def get_notifier(settings: Settings, clock: Clock) -> Notifier:
    """The adapter named by settings.notifier (default 'outbox'). Unknown name → ValueError. A recipient that is not
    a private phone number (a channel or a group) → NotConfigured (check_recipient). 'whatsapp_cloud' raises
    NotConfigured until it is built (see WhatsAppCloudNotifier)."""
    name = settings.notifier or "outbox"
    if name not in ADAPTERS:
        raise ValueError(f"Unknown notifier {name!r}. Choose one of: {', '.join(sorted(ADAPTERS))}.")
    check_recipient(settings.notify_to)
    if name == "outbox":
        return OutboxNotifier(settings.outbox_dir, clock)
    return ADAPTERS[name](settings=settings, clock=clock)


def retry_queued(notifier: Notifier, queue_dir: Path, clock: Clock) -> list[SendResult]:
    """Resend every queued message, oldest first; a message that succeeds leaves the queue.

    queue_dir is the outbox folder (settings.outbox_dir); its queue/ subfolder holds the waiting messages. This is the
    sender's job: `notifier` is the delivery adapter. A message whose last failure was too recent waits (1, 2, 4 ...
    up to 60 minutes). An adapter that raises is treated as a failed send (the message stays queued). When the
    adapter is the outbox itself there is nowhere further to send: nothing moves and [] is returned."""
    outbox = Outbox(Path(queue_dir))
    outbox.ensure()
    if getattr(notifier, "name", None) == OutboxNotifier.name:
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
        else:
            outbox.record_attempt(item.name, res, at)
            res = replace(res, queued=True)
        results.append(res)
    return results
