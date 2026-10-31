"""The Gmail notifier (goldpaper.output.notifier.GmailNotifier, adapter 'gmail_smtp'): the email it builds (subject per
kind, plain UTF-8 text, Message-ID from the message id), how Gmail's answers map to retry or hold, the one-recipient
rule, that the app password never shows up anywhere, the settings, and the `notify-test` command.

No network: smtplib.SMTP_SSL is replaced by a recording fake, or real smtplib talks to a tiny fake SMTP server over a
Unix socket pair. Every address is an example.com / example.org one; the password is a made-up 16-letter string."""

from __future__ import annotations

import base64
import dataclasses
import json
import logging
import re
import smtplib
import socket
import ssl
import threading
from email import message_from_bytes, policy
from pathlib import Path

import pytest

from goldpaper import cli
from goldpaper.config import load_settings, read_secret
from goldpaper.ops import health
from goldpaper.output import compose
from goldpaper.output.notifier import (ADAPTERS, GMAIL_HOST, GMAIL_PORT, GmailNotifier, NotConfigured, Outbox,
                                       OutboxNotifier, build_email, check_email_recipient, check_recipient,
                                       email_message_id, email_problem, email_subject, get_notifier, queue_name,
                                       recipient_kind, retry_queued)
from goldpaper.types import Notification, SendResult

SENDER = "ai-sender@example.com"
RECIPIENT = "you@example.org"
TYPED_PASSWORD = "abcd efgh ijkl mnop"          # as Google shows it: four groups of four letters
PASSWORD = "abcdefghijklmnop"                   # as it is sent
REPO = Path(__file__).resolve().parents[2]


def _secret_forms(sender: str = SENDER, password: str = PASSWORD) -> list[str]:
    """The password and every encoded form of it that an SMTP login puts on the wire."""
    return [password, TYPED_PASSWORD, base64.b64encode(password.encode()).decode(),
            base64.b64encode(f"\0{sender}\0{password}".encode()).decode()]


@pytest.fixture
def gmail_settings(settings):
    return dataclasses.replace(settings, notifier="gmail_smtp", notify_from=SENDER, notify_to=RECIPIENT)


@pytest.fixture
def env_password():
    return {"GOLDPAPER_GMAIL_APP_PASSWORD": TYPED_PASSWORD}


# ------------------------------------------------------------------ a recording stand-in for smtplib.SMTP_SSL

GMAIL_AUTH = "LOGIN PLAIN XOAUTH2 PLAIN-CLIENTTOKEN OAUTHBEARER XOAUTH"
"""What smtp.gmail.com:465 offers after EHLO (AUTH ...)."""


class FakeSMTP:
    """Records the connection, the login and the email; answers from `script` (stage → exception or refused dict).
    It offers AUTH as Gmail does ('auth' in script replaces that; None: no AUTH) and records the mechanisms left
    offered when login() is called (smtplib's login() tries each of them in turn)."""

    script: dict = {}
    made: list["FakeSMTP"] = []

    def __init__(self, host, port, local_hostname=None, *, timeout=None, context=None):
        self.host, self.port, self.local_hostname, self.timeout, self.context = host, port, local_hostname, timeout, \
            context
        self.logins, self.sent, self.closed, self.debuglevel = [], [], False, None
        self.esmtp_features, self.ehlo_done, self.login_mechanisms = {}, False, []
        FakeSMTP.made.append(self)
        if "connect" in self.script:
            raise self.script["connect"]

    def set_debuglevel(self, n):
        self.debuglevel = n

    def ehlo_or_helo_if_needed(self):
        if not self.ehlo_done:
            self.ehlo_done = True
            auth = self.script.get("auth", GMAIL_AUTH)
            self.esmtp_features = {"size": "35882577", "8bitmime": "", **({"auth": auth} if auth is not None else {})}

    def has_extn(self, opt):
        return opt.lower() in self.esmtp_features

    def login(self, user, password):
        self.ehlo_or_helo_if_needed()
        if not self.has_extn("auth"):
            raise smtplib.SMTPNotSupportedError("SMTP AUTH extension not supported by server.")
        self.login_mechanisms.append(self.esmtp_features["auth"].split())
        self.logins.append((user, password))
        if "login" in self.script:
            raise self.script["login"]

    def send_message(self, msg, from_addr=None, to_addrs=None):
        self.sent.append((msg.as_bytes(), from_addr, list(to_addrs)))
        if "send" in self.script:
            if isinstance(self.script["send"], dict):
                return self.script["send"]
            raise self.script["send"]
        return {}

    def quit(self):
        self.closed = True

    def close(self):
        self.closed = True


@pytest.fixture
def fake_smtp(monkeypatch):
    FakeSMTP.script, FakeSMTP.made = {}, []
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


def _notifier(gmail_settings, clock, environ, **kw) -> GmailNotifier:
    n = get_notifier(gmail_settings, clock) if not environ else GmailNotifier(settings=gmail_settings, clock=clock,
                                                                              environ=environ, **kw)
    assert isinstance(n, GmailNotifier)
    return n


def _parse(raw: bytes):
    return message_from_bytes(raw, policy=policy.default)


def _body(em) -> str:
    return em.get_content().replace("\r\n", "\n")          # on the wire every line ends in CRLF (SMTP)


def _daily(clock) -> Notification:
    return compose.daily_message(prediction={"call": "AVOID", "as_of": "2026-10-27T13:00:00Z",
                                             "rationale": "Dollar firm · TT-bar Rs 422,136."},
                                 prices=[], resolved=[], scoreboard_lines=[], clock=clock)


# ------------------------------------------------------------------ the email

def test_sends_one_plain_text_email_over_verified_implicit_tls(gmail_settings, frozen_clock, env_password, fake_smtp):
    n = _notifier(gmail_settings, frozen_clock, env_password)
    msg = _daily(frozen_clock)
    res = n.send(msg)
    assert res == SendResult(msg_id=msg.msg_id, ok=True, adapter="gmail_smtp", sent_at="2026-10-27T13:00:00Z",
                             queued=False, detail="sent by email through Gmail")
    (conn,) = fake_smtp.made
    assert (conn.host, conn.port, conn.timeout, conn.local_hostname) == ("smtp.gmail.com", 465, 30.0, "localhost")
    ctx = conn.context
    assert isinstance(ctx, ssl.SSLContext) and ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    assert ctx.minimum_version >= ssl.TLSVersion.TLSv1_2
    assert conn.logins == [(SENDER, PASSWORD)] and conn.debuglevel == 0 and conn.closed
    assert conn.login_mechanisms == [["PLAIN"]]                            # one mechanism: one login per try
    raw, from_addr, to_addrs = conn.sent[0]
    assert from_addr == SENDER and to_addrs == [RECIPIENT]
    em = _parse(raw)
    assert em["From"] == f"goldpaper <{SENDER}>" and em["To"] == RECIPIENT
    assert em["Cc"] is None and em["Bcc"] is None and em["Reply-To"] is None
    assert em["Subject"] == "goldpaper daily call, Tue 27 Oct 2026: AVOID"
    assert em["Message-ID"] == f"<goldpaper.{msg.msg_id}@example.com>"
    assert em["Date"] == "Tue, 27 Oct 2026 18:00:00 +0500"
    assert em["Auto-Submitted"] == "auto-generated"
    assert em.get_content_type() == "text/plain" and em.get_content_charset() == "utf-8"
    assert not em.is_multipart()
    assert _body(em) == msg.text + "\n"                                # UTF-8 text survives ('·')
    assert "·" in _body(em) and b"\xc2\xb7" not in raw                 # quoted-printable on the wire, 7-bit safe


@pytest.mark.parametrize("make, subject", [
    (lambda c: _daily(c), "goldpaper daily call, Tue 27 Oct 2026: AVOID"),
    (lambda c: compose.weekly_message(calls=[], scoreboard_lines=[], data_gaps=[], lesson_proposals=[], clock=c),
     "goldpaper weekly summary, Tue 27 Oct 2026"),
    (lambda c: compose.no_decision_message(reason="data", failed_data=[], scoreboard_lines=[], clock=c),
     "goldpaper: no decision, Tue 27 Oct 2026"),
    (lambda c: compose.alert_message(key="disk_free", text="Disk space is low (9% free).", cleared=False, clock=c),
     "goldpaper ALERT: Disk space is low (9% free)."),
    (lambda c: compose.alert_message(key="disk_free", text="Disk space is fine again.", cleared=True, clock=c),
     "goldpaper alert cleared: Disk space is fine again."),
    (lambda c: Notification(msg_id="msg_01JBTEST000000000000000000", kind="test", created_at="2026-10-27T13:00:00Z",
                            text="Test message from goldpaper."), "goldpaper test"),
], ids=["daily", "weekly", "no_decision", "alert", "alert_cleared", "test"])
def test_a_clear_subject_per_kind(frozen_clock, make, subject):
    assert email_subject(make(frozen_clock)) == subject


def test_subject_is_one_short_line_whatever_the_text(frozen_clock):
    hostile = Notification(msg_id="msg_01JBTEST000000000000000000", kind="alert", created_at="2026-10-27T13:00:00Z",
                           text="Alert: disk\rBcc: evil@example.net " + "x" * 500 + "\nsecond line")
    s = email_subject(hostile)
    assert s.startswith("goldpaper ALERT: disk Bcc:") and len(s) <= 120
    assert not re.search(r"[\r\n ]", s)
    em = build_email(hostile, sender=SENDER, recipient=RECIPIENT)
    assert em["Bcc"] is None and em["To"] == RECIPIENT


def test_message_id_comes_from_the_message_id_so_retries_are_the_same_email(frozen_clock):
    a = _daily(frozen_clock)
    b = dataclasses.replace(a, msg_id="msg_01JBOTHER00000000000000000")
    assert build_email(a, sender=SENDER, recipient=RECIPIENT).as_bytes() == \
        build_email(a, sender=SENDER, recipient=RECIPIENT).as_bytes()           # byte for byte, every try
    assert email_message_id(a.msg_id, SENDER) == f"<goldpaper.{a.msg_id}@example.com>"
    assert email_message_id(a.msg_id, SENDER) != email_message_id(b.msg_id, SENDER)
    odd = email_message_id("msg with <spaces>\r\n", SENDER)
    assert re.fullmatch(r"<goldpaper\.[0-9a-f]{32}@example\.com>", odd)


def test_a_retry_after_a_lost_answer_sends_the_same_message_id(settings, gmail_settings, frozen_clock, env_password,
                                                              fake_smtp):
    """The connection drops after the data went out: the retry carries the same Message-ID (Gmail keeps one copy)."""
    OutboxNotifier(settings.outbox_dir, frozen_clock).send(_daily(frozen_clock))
    n = _notifier(gmail_settings, frozen_clock, env_password)
    fake_smtp.script = {"send": smtplib.SMTPServerDisconnected("Connection unexpectedly closed")}
    (r1,) = retry_queued(n, settings.outbox_dir, frozen_clock)
    assert not r1.ok and r1.queued and Outbox(settings.outbox_dir).held() is None
    fake_smtp.script = {}
    frozen_clock.advance(minutes=1)
    (r2,) = retry_queued(n, settings.outbox_dir, frozen_clock)
    assert r2.ok and not r2.queued
    ids = [_parse(c.sent[0][0])["Message-ID"] for c in fake_smtp.made]
    assert len(ids) == 2 and ids[0] == ids[1]
    assert list((settings.outbox_dir / "queue").glob("*.json")) == []


# ------------------------------------------------------------------ real smtplib, fake server (Unix socket pair)

class PairServer(threading.Thread):
    """A tiny SMTP server on one end of a socket pair: speaks enough of Gmail's dialogue (EHLO, AUTH PLAIN and LOGIN,
    MAIL, RCPT, DATA, QUIT) and records every line it received."""

    def __init__(self, sock, *, password=PASSWORD, rcpt_reply=b"250 2.1.5 OK", data_reply=b"250 2.0.0 OK"):
        super().__init__(daemon=True)
        self.sock, self.password = sock, password
        self.rcpt_reply, self.data_reply = rcpt_reply, data_reply
        self.lines: list[bytes] = []
        self.data = b""

    def run(self):
        f = self.sock.makefile("rwb")

        def send(b):
            f.write(b + b"\r\n")
            f.flush()

        def check(user, pw):
            ok = user == SENDER.encode() and pw == self.password.encode()
            send(b"235 2.7.0 Accepted" if ok else
                 b"535-5.7.8 Username and Password not accepted. For more information, go to\r\n"
                 b"535 5.7.8  https://support.google.com/mail/?p=BadCredentials x1-20020a.0 - gsmtp")
        send(b"220 smtp.example.org ESMTP fake")
        try:
            while True:
                line = f.readline()
                if not line:
                    break
                self.lines.append(line)
                cmd = line.strip()
                up = cmd.upper()
                if up.startswith((b"EHLO", b"HELO")):
                    send(b"250-smtp.example.org at your service\r\n250-AUTH LOGIN PLAIN\r\n250-8BITMIME\r\n"
                         b"250 ENHANCEDSTATUSCODES")
                elif up.startswith(b"AUTH PLAIN "):
                    _, user, pw = base64.b64decode(cmd.split()[2]).split(b"\0")
                    check(user, pw)
                elif up.startswith(b"AUTH LOGIN "):
                    user = base64.b64decode(cmd.split()[2])
                    send(b"334 UGFzc3dvcmQ6")
                    pw_line = f.readline()
                    self.lines.append(pw_line)
                    check(user, base64.b64decode(pw_line.strip()))
                elif up.startswith(b"MAIL FROM"):
                    send(b"250 2.1.0 OK")
                elif up.startswith(b"RCPT TO"):
                    send(self.rcpt_reply)
                elif up == b"DATA":
                    send(b"354 Go ahead")
                    while (d := f.readline()) not in (b".\r\n", b""):
                        self.data += d
                    send(self.data_reply)
                elif up == b"QUIT":
                    send(b"221 2.0.0 closing connection")
                    break
                elif up == b"RSET":
                    send(b"250 2.1.5 Flushed")
                else:
                    send(b"502 5.5.1 Unrecognized command")
        finally:
            f.close()
            self.sock.close()


class PairFactory:
    """smtp_factory for GmailNotifier: real smtplib.SMTP over a socket pair to a PairServer (no TLS, no network)."""

    def __init__(self, **server_kw):
        self.server_kw, self.servers, self.calls = server_kw, [], []

    def __call__(self, host, port, local_hostname=None, *, timeout=None, context=None):
        self.calls.append((host, port, local_hostname, timeout, context))
        client, server_end = socket.socketpair()
        client.settimeout(5)
        server = PairServer(server_end, **self.server_kw)
        server.start()
        self.servers.append(server)

        class PairSMTP(smtplib.SMTP):
            def _get_socket(self, host, port, timeout):
                return client
        return PairSMTP(host, port, local_hostname=local_hostname, timeout=timeout)


def test_real_smtplib_login_and_send_against_a_fake_server(gmail_settings, frozen_clock, env_password):
    factory = PairFactory()
    n = _notifier(gmail_settings, frozen_clock, env_password, smtp_factory=factory)
    msg = compose.alert_message(key="disk_free", text="Disk space is low · 9% free.", cleared=False,
                                clock=frozen_clock)
    res = n.send(msg)
    assert res.ok and not res.queued, res.detail
    (server,) = factory.servers
    server.join(5)
    assert factory.calls[0][:3] == (GMAIL_HOST, GMAIL_PORT, "localhost")
    auth = [x for x in server.lines if x.upper().startswith(b"AUTH")]
    assert len(auth) == 1 and base64.b64decode(auth[0].split()[2]) == f"\0{SENDER}\0{PASSWORD}".encode()
    assert any(x.strip().upper() == f"RCPT TO:<{RECIPIENT}>".upper().encode() for x in server.lines)
    assert sum(x.upper().startswith(b"RCPT") for x in server.lines) == 1          # exactly one recipient
    em = _parse(server.data)
    assert em["Subject"] == "goldpaper ALERT: Disk space is low · 9% free."
    assert em["Importance"] == "high" and _body(em).startswith("Alert: Disk space is low · 9% free.")


def test_a_wrong_password_is_refused_held_and_never_leaks(settings, gmail_settings, frozen_clock, caplog, capsys):
    """Gmail answers 535: the message stays queued, delivery goes on hold, nothing more is tried, and the password
    (or any base64 form of it, or either address) appears in no result, file, log line or printed text."""
    wrong = "zyxw vuts rqpo nmlk"
    environ = {"GOLDPAPER_GMAIL_APP_PASSWORD": wrong}
    caplog.set_level(logging.DEBUG)
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    first = _daily(frozen_clock)
    ob.send(first)
    frozen_clock.advance(seconds=1)                                              # oldest first: a fixed order
    ob.send(compose.alert_message(key="k", text="x", cleared=False, clock=frozen_clock))
    factory = PairFactory()
    n = _notifier(gmail_settings, frozen_clock, environ, smtp_factory=factory)
    results = retry_queued(n, settings.outbox_dir, frozen_clock)
    assert len(results) == 1 and not results[0].ok and results[0].queued        # the second was never tried
    assert "refused the sender's login (535" in results[0].detail and \
        "sudo /opt/goldpaper/current/deploy/set-secret.sh gmail_app_password" in results[0].detail
    outbox = Outbox(settings.outbox_dir)
    held = outbox.held()
    assert held and held["adapter"] == "gmail_smtp" and held["name"] == queue_name(first)
    assert len(outbox.waiting()) == 2                                            # nothing lost
    frozen_clock.advance(hours=3)
    assert retry_queued(n, settings.outbox_dir, frozen_clock) == []              # held: no new login attempt
    assert len(factory.servers) == 1
    check = health._notify_delivery(settings, frozen_clock.now())
    assert not check.ok and check.value == "on hold" and "notify-test" in check.message
    # nothing anywhere carries the password, an encoded form of it, or an address
    for s in factory.servers:
        s.join(5)
    auth = [x for x in factory.servers[0].lines if x.upper().startswith(b"AUTH")]
    assert len(auth) == 1 and auth[0].upper().startswith(b"AUTH PLAIN ")       # one failed login, not PLAIN + LOGIN
    files = "".join(p.read_text(encoding="utf-8") for p in (settings.outbox_dir / "attempts").iterdir())
    out = capsys.readouterr()
    places = {"results": repr(results), "files": files, "log": caplog.text, "stdout": out.out, "stderr": out.err,
              "repr": repr(n), "health": check.message}
    for where, text in places.items():
        for form in _secret_forms(password=wrong.replace(" ", "")) + [wrong]:
            assert form.lower() not in text.lower(), f"{where} leaks the password"
        assert RECIPIENT not in text and SENDER not in text, f"{where} names an address"
    # fixing it: the hold (and the sender's pause) is lifted and delivery resumes
    outbox.release_hold()
    outbox.channel_ok()
    good = PairFactory()
    n2 = _notifier(gmail_settings, frozen_clock, {"GOLDPAPER_GMAIL_APP_PASSWORD": TYPED_PASSWORD}, smtp_factory=good)
    assert [r.ok for r in retry_queued(n2, settings.outbox_dir, frozen_clock)] == [True, True]
    assert health._notify_delivery(settings, frozen_clock.now()).ok


@pytest.mark.parametrize("make", [smtplib.SMTPServerDisconnected, RuntimeError, OSError],
                         ids=["disconnected", "unexpected", "network"])
def test_password_in_an_error_text_is_scrubbed(gmail_settings, frozen_clock, env_password, fake_smtp, caplog, make):
    caplog.set_level(logging.DEBUG)
    leaky = base64.b64encode(f"\0{SENDER}\0{PASSWORD}".encode()).decode()
    fake_smtp.script = {"send": make(f"lost after AUTH PLAIN {leaky} ({PASSWORD}) for {RECIPIENT}")}
    res = _notifier(gmail_settings, frozen_clock, env_password).send(_daily(frozen_clock))
    assert not res.ok and res.queued and "[hidden]" in res.detail and "[your address]" in res.detail
    for form in _secret_forms():
        assert form not in res.detail and form not in caplog.text
    assert RECIPIENT not in res.detail and RECIPIENT not in caplog.text


# ------------------------------------------------------------------ answers → retry or hold

TEMPORARY = {
    "dropped": {"send": smtplib.SMTPServerDisconnected("Connection unexpectedly closed")},
    "timeout": {"connect": TimeoutError("timed out")},
    "refused": {"connect": ConnectionRefusedError(111, "Connection refused")},
    "dns": {"connect": socket.gaierror(-3, "Temporary failure in name resolution")},
    "tls": {"connect": ssl.SSLError(1, "record layer failure")},
    "421": {"connect": smtplib.SMTPConnectError(421, b"4.7.0 Try again later, closing connection.")},
    "454 login": {"login": smtplib.SMTPAuthenticationError(454, b"4.7.0 Too many login attempts, please try again "
                                                                b"later.")},
    "451 data": {"send": smtplib.SMTPDataError(451, b"4.3.0 Mail server temporarily rejected message.")},
    "450 rcpt": {"send": smtplib.SMTPRecipientsRefused({RECIPIENT: (450, b"4.2.1 The user you are trying to "
                                                                          b"contact is receiving mail too quickly")})},
}

REFUSED = {
    "535 login": ({"login": smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted.")},
                  "refused the sender's login"),
    "534 login": ({"login": smtplib.SMTPAuthenticationError(534, b"5.7.9 Application-specific password "
                                                                b"required.")}, "refused the sender's login"),
    "550 rcpt": ({"send": smtplib.SMTPRecipientsRefused({RECIPIENT: (550, b"5.1.1 The email account that you "
                                                                          b"tried to reach does not exist.")})},
                 "refused the recipient address"),
    "553 sender": ({"send": smtplib.SMTPSenderRefused(553, b"5.1.8 Sender address rejected", SENDER)},
                   "refused the sender address ([notifier] from) for good"),
    "554 data": ({"send": smtplib.SMTPDataError(554, b"5.7.0 Message rejected.")}, "refused this message ("),
    "554 greeting": ({"connect": smtplib.SMTPConnectError(554, b"5.7.1 Client host rejected")},
                     "refused the connection for good"),
    "partial": ({"send": {RECIPIENT: (550, b"5.1.1 no such user")}}, "refused the recipient address"),
    "certificate": ({"connect": ssl.SSLCertVerificationError(1, "certificate verify failed")},
                    "did not verify"),
    "no auth": ({"auth": None}, "did not offer a login"),
    "no plain or login": ({"auth": "XOAUTH2 OAUTHBEARER"}, "did not offer a login"),
}


@pytest.mark.parametrize("script", TEMPORARY.values(), ids=TEMPORARY.keys())
def test_temporary_failures_are_retried(settings, gmail_settings, frozen_clock, env_password, fake_smtp, script):
    OutboxNotifier(settings.outbox_dir, frozen_clock).send(_daily(frozen_clock))
    fake_smtp.script = script
    n = _notifier(gmail_settings, frozen_clock, env_password)
    (res,) = retry_queued(n, settings.outbox_dir, frozen_clock)
    assert not res.ok and res.queued and "retried" in res.detail
    outbox = Outbox(settings.outbox_dir)
    assert outbox.held() is None and len(outbox.waiting()) == 1
    assert retry_queued(n, settings.outbox_dir, frozen_clock) == []              # pause before the next try
    fake_smtp.script = {}
    frozen_clock.advance(minutes=1)
    (again,) = retry_queued(n, settings.outbox_dir, frozen_clock)
    assert again.ok and outbox.waiting() == []


@pytest.mark.parametrize("script, says", REFUSED.values(), ids=REFUSED.keys())
def test_refusals_are_not_retried_and_hold_delivery(settings, gmail_settings, frozen_clock, env_password, fake_smtp,
                                                   script, says):
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    ob.send(_daily(frozen_clock))
    ob.send(compose.alert_message(key="k", text="x", cleared=False, clock=frozen_clock))
    fake_smtp.script = script
    n = _notifier(gmail_settings, frozen_clock, env_password)
    assert n.send(_daily(frozen_clock)).queued is False                          # the adapter says: do not retry
    fake_smtp.made.clear()
    (res,) = retry_queued(n, settings.outbox_dir, frozen_clock)
    assert not res.ok and says in res.detail and "notify-test" in res.detail
    assert len(fake_smtp.made) == 1                                              # the pass stopped there
    outbox = Outbox(settings.outbox_dir)
    assert outbox.held() is not None and len(outbox.waiting()) == 2
    fake_smtp.script = {}
    frozen_clock.advance(hours=2)
    assert retry_queued(n, settings.outbox_dir, frozen_clock) == [] and len(fake_smtp.made) == 1


def test_retry_command_reports_a_hold(settings, monkeypatch, frozen_clock, capsys):
    outbox = Outbox(settings.outbox_dir)
    outbox.ensure()
    outbox.hold("x", SendResult(msg_id="m", ok=False, adapter="gmail_smtp", detail="Gmail refused the login."),
                "2026-10-27T13:00:00Z")
    monkeypatch.setenv("GOLDPAPER_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(settings.data_dir / "none.toml"))
    monkeypatch.setattr(cli, "_clock", lambda: frozen_clock)
    monkeypatch.setattr(GmailNotifier, "__init__", lambda self, **kw: None)
    monkeypatch.setenv("GOLDPAPER_NOTIFIER", "gmail_smtp")
    monkeypatch.setenv("GOLDPAPER_NOTIFY_TO", RECIPIENT)
    assert cli.main(["notify", "retry"]) == 3                                    # skipped, not a failed unit
    err = capsys.readouterr().err
    assert "Delivery is on hold since 27 Oct 2026, 18:00 PKT: Gmail refused the login." in err and "notify-test" in err


# ------------------------------------------------------------------ the one recipient

@pytest.mark.parametrize("to, why", [
    ("you@example.org, me@example.org", "more than one address"),
    ("you@example.org;me@example.org", "more than one address"),
    (["you@example.org", "me@example.org"], "exactly one recipient"),
    ([], "exactly one recipient"),
    ("Me <you@example.org>", "display name"),
    ('"you@example.org" <evil@example.net>', "more than one address"),
    ("you@example.org (me)", "display name"),
    ("friends: you@example.org;", "more than one address"),
    ("you@example.org\r\nBcc: evil@example.net", "line break"),
    ("you@example.org\nBcc: evil@example.net", "line break"),
    ("you@example.org\x00", "line break"),
    ("you@exampleorg", "not one plain email address"),
    ("yoü@example.org", "not one plain email address"),
    ("+923001234567", "not one plain email address"),
    ("", "not set"),
    (None, "not set"),
])
def test_the_email_recipient_must_be_exactly_one_plain_address(to, why):
    with pytest.raises(NotConfigured, match=why) as e:
        check_email_recipient(to)
    assert "evil@example.net" not in str(e.value)                                # the address is never echoed


def test_the_recipient_must_be_the_configured_one():
    assert check_email_recipient(" you@example.org ", configured="You@Example.org") == RECIPIENT
    with pytest.raises(NotConfigured, match="other than the configured recipient"):
        check_email_recipient("someone@example.net", configured=RECIPIENT)
    with pytest.raises(NotConfigured, match="exactly one recipient"):
        check_email_recipient([RECIPIENT, RECIPIENT], configured=RECIPIENT)


@pytest.mark.parametrize("to", ["you@example.org, me@example.org", "Me <you@example.org>", "+923001234567",
                                "120363012345678901@newsletter", "1203630@g.us",
                                "you@example.org\r\nBcc: x@example.net", None])
def test_get_notifier_refuses_a_bad_email_recipient(gmail_settings, frozen_clock, monkeypatch, to):
    monkeypatch.setenv("GOLDPAPER_GMAIL_APP_PASSWORD", TYPED_PASSWORD)
    with pytest.raises(NotConfigured):
        get_notifier(dataclasses.replace(gmail_settings, notify_to=to), frozen_clock)


def test_recipient_kinds_and_the_other_adapters():
    assert recipient_kind(RECIPIENT) == "email" and email_problem(RECIPIENT) is None
    assert recipient_kind("a@example.org, b@example.org") == "unknown"
    assert recipient_kind("1203630@g.us") == "group"                             # a WhatsApp group, not an email
    check_recipient(RECIPIENT, "outbox")                                         # the outbox waits for email
    with pytest.raises(NotConfigured, match="only to your own number"):
        check_recipient(RECIPIENT, "whatsapp_cloud")                             # the stub keeps its rule
    for to in ("a@example.org, b@example.org", "Me <a@example.org>"):
        with pytest.raises(NotConfigured):
            check_recipient(to, "outbox")


def test_get_notifier_builds_the_gmail_adapter(gmail_settings, frozen_clock, monkeypatch):
    monkeypatch.setenv("GOLDPAPER_GMAIL_APP_PASSWORD", TYPED_PASSWORD)
    n = get_notifier(gmail_settings, frozen_clock)
    assert isinstance(n, GmailNotifier) and ADAPTERS["gmail_smtp"] is GmailNotifier
    assert n.sender == SENDER and n.recipient == RECIPIENT
    assert PASSWORD not in repr(n) and SENDER not in repr(n) and RECIPIENT not in repr(n)


# ------------------------------------------------------------------ not configured

def test_not_configured_without_the_app_password_or_an_address(gmail_settings, frozen_clock, tmp_path):
    with pytest.raises(NotConfigured, match="set-secret.sh gmail_app_password"):
        GmailNotifier(settings=gmail_settings, clock=frozen_clock, environ={})
    with pytest.raises(NotConfigured, match="not 16 letters") as e:
        GmailNotifier(settings=gmail_settings, clock=frozen_clock,
                      environ={"GOLDPAPER_GMAIL_APP_PASSWORD": "abcd efgh ijkl mno7"})
    assert "mno7" not in str(e.value)
    with pytest.raises(NotConfigured, match=r"\[notifier\] from"):
        GmailNotifier(settings=dataclasses.replace(gmail_settings, notify_from=None), clock=frozen_clock,
                      environ={"GOLDPAPER_GMAIL_APP_PASSWORD": TYPED_PASSWORD})
    with pytest.raises(NotConfigured, match=r"\[notifier\] from\) is refused"):
        GmailNotifier(settings=dataclasses.replace(gmail_settings, notify_from="AI <ai@example.com>"),
                      clock=frozen_clock, environ={"GOLDPAPER_GMAIL_APP_PASSWORD": TYPED_PASSWORD})
    # the systemd credential file comes first (LoadCredential=), the environment variable second
    creds = tmp_path / "creds"
    creds.mkdir()
    (creds / "gmail_app_password").write_text(TYPED_PASSWORD + "\n")
    env = {"CREDENTIALS_DIRECTORY": str(creds), "GOLDPAPER_GMAIL_APP_PASSWORD": "wrong"}
    assert read_secret("gmail_app_password", env) == TYPED_PASSWORD
    assert GmailNotifier(settings=gmail_settings, clock=frozen_clock, environ=env)._password == PASSWORD


def test_settings_read_both_addresses_from_the_admin_config(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[notifier]\nadapter = "gmail_smtp"\nfrom = "{SENDER}"\nto = "{RECIPIENT}"\n')
    s = load_settings({"GOLDPAPER_CONFIG": str(cfg), "GOLDPAPER_DATA_DIR": str(tmp_path / "d")})
    assert (s.notifier, s.notify_from, s.notify_to) == ("gmail_smtp", SENDER, RECIPIENT)
    s = load_settings({"GOLDPAPER_CONFIG": str(cfg), "GOLDPAPER_DATA_DIR": str(tmp_path / "d"),
                       "GOLDPAPER_NOTIFIER": "outbox", "GOLDPAPER_NOTIFY_FROM": "other@example.com",
                       "GOLDPAPER_NOTIFY_TO": "me@example.org"})
    assert (s.notifier, s.notify_from, s.notify_to) == ("outbox", "other@example.com", "me@example.org")
    s = load_settings({"GOLDPAPER_CONFIG": str(tmp_path / "none.toml"), "GOLDPAPER_DATA_DIR": str(tmp_path / "d")})
    assert (s.notifier, s.notify_from, s.notify_to) == ("outbox", None, None)


def test_the_example_admin_config_has_only_placeholders():
    import tomllib
    text = (REPO / "deploy" / "config.example.toml").read_text(encoding="utf-8")
    cfg = tomllib.loads(text)
    assert cfg["notifier"] == {"adapter": "outbox"}                              # email starts with the password
    assert '# from = "ai-sender@example.com"' in text and '# to = "you@example.org"' in text


def test_no_real_email_address_in_the_repo():
    """The real addresses are personal data: only the VPS admin config holds them. Code, tests, deploy files and the
    plan documents use example.com / example.org / example.net (research notes quoting published contacts aside)."""
    allowed = re.compile(r"@(?:[\w-]+\.)*example\.(?:com|org|net)$|@[\w.-]+\.example$|@g\.us$|@newsletter$", re.I)
    found = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
    roots = [REPO / r for r in ("src", "tests", "deploy", "agent_home", "contracts")]
    files = [p for r in roots for p in r.rglob("*") if p.is_file() and p.suffix in (".py", ".sh", ".toml", ".json",
                                                                                 ".md", ".service", ".txt", "")]
    files += [REPO / "README.md"] + sorted((REPO / "docs").glob("*.md"))
    bad = [f"{p.relative_to(REPO)}: {m}" for p in files if "__pycache__" not in p.parts
           for m in found.findall(p.read_text(encoding="utf-8", errors="replace")) if not allowed.search(m)]
    assert bad == []


# ------------------------------------------------------------------ the notify-test command

@pytest.fixture
def cli_env(settings, monkeypatch, frozen_clock):
    monkeypatch.setenv("GOLDPAPER_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("GOLDPAPER_DB", str(settings.db_path))
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(settings.data_dir / "no-admin-config.toml"))
    monkeypatch.setattr(cli, "_clock", lambda: frozen_clock)
    return settings


def _admin_config(settings, adapter="gmail_smtp") -> Path:
    cfg = settings.data_dir / "admin.toml"
    cfg.write_text(f'[notifier]\nadapter = "{adapter}"\nfrom = "{SENDER}"\nto = "{RECIPIENT}"\n')
    return cfg


def test_notify_test_without_a_sender_says_how_to_set_it_up(cli_env, capsys):
    assert cli.main(["notify-test"]) == 2
    assert "sudo /opt/goldpaper/current/deploy/set-secret.sh gmail_app_password" in capsys.readouterr().err
    assert list((cli_env.outbox_dir / "queue").glob("*.json")) == []             # nothing queued for nobody


def test_notify_test_queues_and_reports_the_delivery(cli_env, monkeypatch, frozen_clock, fake_smtp, capsys):
    """As the admin wrapper: the outbox is pinned and no password is at hand. The test message is queued, the sender
    (here: retry_queued with the Gmail adapter, run while the command waits) delivers it, the command says so."""
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(_admin_config(cli_env)))
    monkeypatch.setenv("GOLDPAPER_NOTIFIER", "outbox")                           # the wrapper's pin
    outbox = Outbox(cli_env.outbox_dir)
    outbox.ensure()
    outbox.hold("old", SendResult(msg_id="m", ok=False, adapter="gmail_smtp", detail="Gmail refused the login."),
                "2026-10-27T12:00:00Z")
    sender_settings = dataclasses.replace(cli_env, notifier="gmail_smtp", notify_from=SENDER, notify_to=RECIPIENT)

    def sender_runs(seconds):
        n = GmailNotifier(settings=sender_settings, clock=frozen_clock,
                          environ={"GOLDPAPER_GMAIL_APP_PASSWORD": TYPED_PASSWORD})
        retry_queued(n, cli_env.outbox_dir, frozen_clock)
    monkeypatch.setattr(cli, "_sleep", sender_runs)
    assert cli.main(["notify-test"]) == 0
    err = capsys.readouterr().err
    assert "Lifted the hold on delivery" in err and "Delivered by gmail_smtp at 27 Oct 2026, 18:00 PKT" in err
    assert "subject 'goldpaper test'" in err
    em = _parse(fake_smtp.made[0].sent[0][0])
    assert em["Subject"] == "goldpaper test" and "If you can read this, email delivery works." in _body(em)
    assert outbox.held() is None


def test_notify_test_reports_a_failed_delivery(cli_env, monkeypatch, frozen_clock, capsys):
    """Run without the wrapper's pin: the admin config names gmail_smtp, but this process has no app password, so it
    queues for the sender instead of trying (and failing) to send itself."""
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(_admin_config(cli_env)))

    class Refusing:
        name = "gmail_smtp"

        def send(self, m):
            return SendResult(msg_id=m.msg_id, ok=False, adapter=self.name, queued=False,
                              detail="Gmail refused the sender's login (535 5.7.8 ...).")
    monkeypatch.setattr(cli, "_sleep", lambda s: retry_queued(Refusing(), cli_env.outbox_dir, frozen_clock))
    assert cli.main(["notify-test"]) == 1
    assert "Not delivered: Gmail refused the sender's login (535" in capsys.readouterr().err
    assert Outbox(cli_env.outbox_dir).held() is not None


def test_notify_test_gives_up_after_the_wait(cli_env, monkeypatch, capsys):
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(_admin_config(cli_env)))
    monkeypatch.setenv("GOLDPAPER_NOTIFIER", "outbox")                           # the wrapper's pin
    naps = []
    monkeypatch.setattr(cli, "_sleep", naps.append)
    assert cli.main(["notify-test", "--wait", "6"]) == 1
    assert len(naps) == 3 and "Not delivered within 6 s" in capsys.readouterr().err
    assert len(list((cli_env.outbox_dir / "queue").glob("*.json"))) == 1         # it stays queued for the sender


def test_notify_test_sends_directly_where_the_adapter_is_at_hand(cli_env, monkeypatch, fake_smtp, capsys):
    monkeypatch.setenv("GOLDPAPER_NOTIFIER", "gmail_smtp")
    monkeypatch.setenv("GOLDPAPER_NOTIFY_FROM", SENDER)
    monkeypatch.setenv("GOLDPAPER_NOTIFY_TO", RECIPIENT)
    monkeypatch.setenv("GOLDPAPER_GMAIL_APP_PASSWORD", TYPED_PASSWORD)
    assert cli.main(["notify-test"]) == 0
    assert "Sent the test email through gmail_smtp" in capsys.readouterr().err
    assert _parse(fake_smtp.made[0].sent[0][0])["Subject"] == "goldpaper test"
    monkeypatch.setenv("GOLDPAPER_NOTIFY_TO", "you@example.org, me@example.org")
    assert cli.main(["notify-test"]) == 2                                        # a bad recipient: never sent
    err = capsys.readouterr().err
    assert "Not configured: The email recipient ([notifier] to) is refused" in err and PASSWORD not in err
    assert len(fake_smtp.made) == 1


# ------------------------------------------------------------------ review fixes (31 Oct 2026)

def _gmail_from_env(settings, frozen_clock) -> GmailNotifier:
    s = dataclasses.replace(settings, notifier="gmail_smtp", notify_from=SENDER, notify_to=RECIPIENT)
    return GmailNotifier(settings=s, clock=frozen_clock, environ={"GOLDPAPER_GMAIL_APP_PASSWORD": TYPED_PASSWORD})


def test_a_sender_that_cannot_start_holds_delivery_and_health_says_why(cli_env, monkeypatch, frozen_clock, fake_smtp,
                                                                      capsys):
    """Review finding 1: the adapter is gmail_smtp but the sender cannot be built (a WhatsApp number left in
    [notifier] to, then no app password). `notify retry` exits 2 as before, and now also holds delivery with the
    reason, so notify_delivery (and healthchecks.io) fails. Once it starts, it lifts that hold itself."""
    monkeypatch.setenv("GOLDPAPER_NOTIFIER", "gmail_smtp")
    monkeypatch.setenv("GOLDPAPER_NOTIFY_FROM", SENDER)
    monkeypatch.setenv("GOLDPAPER_NOTIFY_TO", "+923001234567")
    OutboxNotifier(cli_env.outbox_dir, frozen_clock).send(_daily(frozen_clock))
    outbox = Outbox(cli_env.outbox_dir)
    assert cli.main(["notify", "retry"]) == 2
    held = outbox.held()
    assert held["name"] == "-" and held["adapter"] == "gmail_smtp"
    assert "The sender (gmail_smtp) cannot start: The email recipient ([notifier] to) is refused" in held["detail"]
    hold_file = (cli_env.outbox_dir / "attempts" / "held.json").read_text()
    assert "+923001234567" not in hold_file and SENDER not in hold_file
    check = health._notify_delivery(cli_env, frozen_clock.now())
    assert not check.ok and check.value == "on hold" and "cannot start" in check.message
    # still not startable, for another reason: the reason is updated, the time it started is kept
    monkeypatch.setenv("GOLDPAPER_NOTIFY_TO", RECIPIENT)
    frozen_clock.advance(minutes=5)
    assert cli.main(["notify", "retry"]) == 2
    again = outbox.held()
    assert again["at"] == held["at"] and "The Gmail app password is not set" in again["detail"]
    assert fake_smtp.made == []                                                  # nothing was ever tried
    # fixed: it starts, lifts its own hold and delivers
    monkeypatch.setenv("GOLDPAPER_GMAIL_APP_PASSWORD", TYPED_PASSWORD)
    capsys.readouterr()
    assert cli.main(["notify", "retry"]) == 0
    err = capsys.readouterr().err
    assert "The sender starts again; lifted the hold" in err and "Delivered 1 of 1 message(s) via gmail_smtp" in err
    assert outbox.held() is None and outbox.waiting() == []
    assert health._notify_delivery(cli_env, frozen_clock.now()).ok


def test_a_refusal_hold_is_not_replaced_or_lifted_by_the_start_check(cli_env, monkeypatch, frozen_clock):
    outbox = Outbox(cli_env.outbox_dir)
    outbox.ensure()
    outbox.hold("x", SendResult(msg_id="m", ok=False, adapter="gmail_smtp", detail="Gmail refused the login."),
                "2026-10-27T12:00:00Z")
    monkeypatch.setenv("GOLDPAPER_NOTIFIER", "gmail_smtp")
    monkeypatch.setenv("GOLDPAPER_NOTIFY_FROM", SENDER)
    monkeypatch.setenv("GOLDPAPER_NOTIFY_TO", RECIPIENT)
    assert cli.main(["notify", "retry"]) == 2                                    # no password here
    assert outbox.held()["name"] == "x"
    monkeypatch.setenv("GOLDPAPER_GMAIL_APP_PASSWORD", TYPED_PASSWORD)
    assert cli.main(["notify", "retry"]) == 3 and outbox.held()["name"] == "x"   # only you lift a refusal hold


def test_turning_email_off_lifts_a_cannot_start_hold(cli_env, monkeypatch, frozen_clock, capsys):
    """Review finding 1 (second review, 31 Oct 2026): the sender could not start (gmail_smtp, no app password) and held
    delivery; you then turned email off ([notifier] adapter 'outbox'). The sender's runs said 'no sender' and kept
    the hold, so notify_delivery (and healthchecks.io) failed for good. Now its next run lifts the hold. Under the
    admin wrapper's pin, with email still on in the admin config, the hold stays."""
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(_admin_config(cli_env)))
    OutboxNotifier(cli_env.outbox_dir, frozen_clock).send(_daily(frozen_clock))
    outbox = Outbox(cli_env.outbox_dir)
    assert cli.main(["notify", "retry"]) == 2                                    # gmail_smtp, no password: held
    assert outbox.held()["name"] == "-"
    monkeypatch.setenv("GOLDPAPER_NOTIFIER", "outbox")                           # the wrapper's pin: email still on
    assert cli.main(["notify", "retry"]) == 0 and outbox.held()["name"] == "-"
    monkeypatch.delenv("GOLDPAPER_NOTIFIER")
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(_admin_config(cli_env, adapter="outbox")))   # email turned off
    capsys.readouterr()
    assert cli.main(["notify", "retry"]) == 0
    err = capsys.readouterr().err
    assert "Email is off ([notifier] adapter 'outbox'): lifted the hold of 27 Oct 2026, 18:00 PKT" in err
    assert "No sender is configured yet" in err
    assert outbox.held() is None and len(outbox.waiting()) == 1                  # the message still waits
    assert health._notify_delivery(cli_env, frozen_clock.now()).ok
    assert health._notify_delivery(cli_env, frozen_clock.now(), adapter="outbox").ok


def test_notify_test_with_email_off_lifts_a_hold(cli_env, monkeypatch, frozen_clock, capsys):
    """The same, through `sudo goldpaper notify-test` (the wrapper's pin): with email off it lifts the hold, then
    says no sender is set up (exit 2)."""
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(_admin_config(cli_env)))
    outbox = Outbox(cli_env.outbox_dir)
    assert cli.main(["notify", "retry"]) == 2 and outbox.held()["name"] == "-"
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(_admin_config(cli_env, adapter="outbox")))
    monkeypatch.setenv("GOLDPAPER_NOTIFIER", "outbox")
    capsys.readouterr()
    assert cli.main(["notify-test"]) == 2
    err = capsys.readouterr().err
    assert "Email is off: lifted the hold on delivery (since 27 Oct 2026, 18:00 PKT: The sender (gmail_smtp)" in err
    assert "No sender is set up yet" in err
    assert outbox.held() is None and outbox.waiting() == []                      # nothing queued for nobody
    assert health._notify_delivery(cli_env, frozen_clock.now()).ok


def test_health_fails_when_a_message_waits_too_long_with_a_sender(settings, frozen_clock):
    """Review finding 1, part 2: a sender unit that never starts records nothing; a message still waiting 30 minutes
    after it was queued fails the check (only once a sender is set up)."""
    OutboxNotifier(settings.outbox_dir, frozen_clock).send(_daily(frozen_clock))
    frozen_clock.advance(minutes=30)
    assert health._notify_delivery(settings, frozen_clock.now(), adapter="gmail_smtp").ok
    frozen_clock.advance(minutes=1)
    c = health._notify_delivery(settings, frozen_clock.now(), adapter="gmail_smtp")
    assert not c.ok and "1 message(s) have waited more than 30 minutes" in c.message
    assert "the sender has not tried it" in c.message and "journalctl -u goldpaper-notify" in c.message
    assert health._notify_delivery(settings, frozen_clock.now(), adapter="outbox").ok   # no sender yet: it waits
    assert health._notify_delivery(settings, frozen_clock.now()).ok              # test mode: settings.notifier


def test_health_reads_the_sender_adapter_past_the_units_pin(settings, frozen_clock, monkeypatch):
    """The health unit pins GOLDPAPER_NOTIFIER=outbox; in live mode the check reads [notifier] adapter itself."""
    cfg = settings.data_dir / "admin.toml"
    cfg.write_text(f'[notifier]\nadapter = "gmail_smtp"\nfrom = "{SENDER}"\nto = "{RECIPIENT}"\n')
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(cfg))
    monkeypatch.setenv("GOLDPAPER_NOTIFIER", "outbox")
    monkeypatch.setenv("GOLDPAPER_DATA_DIR", str(settings.data_dir))
    live = load_settings()
    assert (live.mode, live.notifier) == ("live", "outbox")
    assert health._sender_adapter(live) == "gmail_smtp"
    assert health._sender_adapter(settings) == "outbox"                          # test mode: never the real config
    OutboxNotifier(live.outbox_dir, frozen_clock).send(_daily(frozen_clock))
    frozen_clock.advance(minutes=31)
    assert not health._notify_delivery(live, frozen_clock.now()).ok


def test_gmail_saying_too_many_logins_gets_fewer_logins(settings, gmail_settings, frozen_clock, env_password,
                                                        fake_smtp):
    """Review finding 2: Gmail answers every login '454 Too many login attempts'. Six messages wait, one more arrives
    every hour (which starts the sender at once, as the path unit does) and the timer starts it every 5 minutes. The
    pause is the sender's, not each message's, so the logins thin out: at most 2 in hour 4 (it was 12 an hour)."""
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    for i in range(6):
        ob.send(compose.alert_message(key=f"k{i}", text=f"alert {i}", cleared=False, clock=frozen_clock))
        frozen_clock.advance(seconds=1)
    fake_smtp.script = {"login": smtplib.SMTPAuthenticationError(454, b"4.7.0 Too many login attempts, please try "
                                                                      b"again later.")}
    n = _notifier(gmail_settings, frozen_clock, env_password)
    per_hour = []
    for hour in range(4):
        before = len(fake_smtp.made)
        for tick in range(12):
            if tick == 0:
                ob.send(compose.alert_message(key=f"h{hour}", text=f"new {hour}", cleared=False, clock=frozen_clock))
                retry_queued(n, settings.outbox_dir, frozen_clock)               # the path unit
            retry_queued(n, settings.outbox_dir, frozen_clock)                   # the timer
            frozen_clock.advance(minutes=5)
        per_hour.append(len(fake_smtp.made) - before)
    assert per_hour[3] <= 2 and per_hour == sorted(per_hour, reverse=True), per_hour
    outbox = Outbox(settings.outbox_dir)
    assert outbox.held() is None and len(outbox.waiting()) == 10 and outbox.channel()["failures"] == sum(per_hour)
    # Gmail takes logins again: the next try delivers, the pause ends, everything goes out
    fake_smtp.script = {}
    frozen_clock.advance(minutes=60)
    results = retry_queued(n, settings.outbox_dir, frozen_clock)
    assert [r.ok for r in results] == [True] * 10 and outbox.channel() is None and outbox.waiting() == []


def test_notify_retry_says_when_the_sender_pauses(settings, cli_env, monkeypatch, frozen_clock, capsys):
    from goldpaper.output import notifier as nt
    calls = []

    class Sender:
        name = "fake"

        def send(self, m):
            calls.append(m)
            return SendResult(msg_id=m.msg_id, ok=True, adapter="fake", sent_at="2026-10-27T13:00:00Z")
    OutboxNotifier(cli_env.outbox_dir, frozen_clock).send(_daily(frozen_clock))
    outbox = Outbox(cli_env.outbox_dir)
    for _ in range(3):
        outbox.channel_failed("2026-10-27T13:00:00Z")                           # 3 in a row: a 4-minute pause
    monkeypatch.setattr(nt, "get_notifier", lambda s, c: Sender())
    assert cli.main(["notify", "retry"]) == 0 and calls == []
    assert "The sender pauses after 3 failed tries in a row; the next try is after 27 Oct 2026, 18:04 PKT" in \
        capsys.readouterr().err
    frozen_clock.advance(minutes=4)
    assert cli.main(["notify", "retry"]) == 0 and len(calls) == 1 and outbox.channel() is None


def test_a_message_gmail_keeps_refusing_can_be_set_aside(cli_env, monkeypatch, frozen_clock, fake_smtp, capsys):
    """Review finding 5: a 5xx on DATA is about this one message. The hold says so and names it, and `notify skip
    NAME` sets it aside (kept in sent/, marked skipped), lifts the hold it caused, and the rest go out."""
    ob = OutboxNotifier(cli_env.outbox_dir, frozen_clock)
    first = _daily(frozen_clock)
    ob.send(first)
    frozen_clock.advance(seconds=1)
    second = compose.alert_message(key="disk_free", text="Disk space is low.", cleared=False, clock=frozen_clock)
    ob.send(second)
    name = queue_name(first)
    n = _gmail_from_env(cli_env, frozen_clock)
    fake_smtp.script = {"send": smtplib.SMTPDataError(554, b"5.7.0 Message rejected.")}
    (res,) = retry_queued(n, cli_env.outbox_dir, frozen_clock)
    assert f"Gmail refused this message ({name}) for good (554 5.7.0 Message rejected.)" in res.detail
    assert f"sudo goldpaper notify skip {name}" in res.detail and "[notifier] from" not in res.detail
    outbox = Outbox(cli_env.outbox_dir)
    assert outbox.held()["name"] == name
    capsys.readouterr()
    assert cli.main(["notify", "list"]) == 0 and f"· {name}\n" in capsys.readouterr().out   # list shows the name
    for wrong in ("nope", "../attempts/held", "", "*"):
        assert cli.main(["notify", "skip", wrong]) == 2
    assert len(outbox.waiting()) == 2
    assert cli.main(["notify", "skip", name]) == 0
    err = capsys.readouterr().err
    assert f"Set aside {name} (daily)" in err and "Lifted the hold on delivery (this message caused it)" in err
    receipt = json.loads((cli_env.outbox_dir / "sent" / f"{name}.sent.json").read_text())
    assert receipt["adapter"] == "skipped by admin" and receipt["msg_id"] == first.msg_id
    assert (cli_env.outbox_dir / "sent" / f"{name}.txt").is_file()               # kept, never deleted
    assert outbox.held() is None and outbox.channel() is None
    fake_smtp.script = {}
    (sent,) = retry_queued(n, cli_env.outbox_dir, frozen_clock)
    assert sent.ok and sent.msg_id == second.msg_id and outbox.waiting() == []


def test_skip_by_message_id_leaves_another_hold_in_place(cli_env, frozen_clock, capsys):
    ob = OutboxNotifier(cli_env.outbox_dir, frozen_clock)
    msg = _daily(frozen_clock)
    ob.send(msg)
    outbox = Outbox(cli_env.outbox_dir)
    outbox.hold("other", SendResult(msg_id="m", ok=False, adapter="gmail_smtp", detail="Gmail refused the login."),
                "2026-10-27T12:00:00Z")
    assert cli.main(["notify", "skip", msg.msg_id]) == 0
    assert outbox.waiting() == [] and outbox.held()["name"] == "other"           # not this message's hold


def test_notify_test_names_an_older_message_that_failed_first(cli_env, monkeypatch, frozen_clock, fake_smtp, capsys):
    """Review finding 6: a pass ends at its first failure; an older message goes first. notify-test now says that
    try failed and why, instead of a bare timeout. It also ends the sender's pause: you asked for a try now."""
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(_admin_config(cli_env)))
    monkeypatch.setenv("GOLDPAPER_NOTIFIER", "outbox")                           # the wrapper's pin
    older = _daily(frozen_clock)
    OutboxNotifier(cli_env.outbox_dir, frozen_clock).send(older)
    outbox = Outbox(cli_env.outbox_dir)
    outbox.channel_failed("2026-10-27T13:00:00Z")
    frozen_clock.advance(minutes=1)
    fake_smtp.script = {"send": smtplib.SMTPDataError(451, b"4.3.0 Mail server temporarily rejected message.")}
    monkeypatch.setattr(cli, "_sleep", lambda s: retry_queued(_gmail_from_env(cli_env, frozen_clock),
                                                              cli_env.outbox_dir, frozen_clock))
    assert cli.main(["notify-test"]) == 1
    err = capsys.readouterr().err
    assert "The sender was pausing after 1 failed tries in a row; it tries again now." in err
    assert f"Not delivered: the sender's last try (an older message, {queue_name(older)}, goes first) failed: " \
           "Gmail did not take this message" in err and "The test message stays queued" in err
    assert len(fake_smtp.made) == 1 and len(outbox.waiting()) == 2


def test_recovery_texts_use_the_installed_set_secret_path():
    """Review finding 7: texts read weeks after install, from any folder, name the installed script."""
    texts = {p: p.read_text(encoding="utf-8") for p in [*sorted((REPO / "src" / "goldpaper").rglob("*.py")),
                                                        REPO / "deploy" / "install.sh", REPO / "deploy" / "README.md"]}
    for p, text in texts.items():
        assert "sudo deploy/set-secret.sh" not in text, p
    from goldpaper.output.notifier import SET_SECRET_COMMAND
    assert SET_SECRET_COMMAND == "sudo /opt/goldpaper/current/deploy/set-secret.sh gmail_app_password"
    assert "SET_SECRET_COMMAND" in texts[REPO / "src/goldpaper/cli.py"]
    install = texts[REPO / "deploy/install.sh"]
    assert "PREFIX=/opt/goldpaper\n" in install and install.count("sudo $PREFIX/current/deploy/set-secret.sh") == 2
    assert "sudo /opt/goldpaper/current/deploy/set-secret.sh gmail_app_password" in texts[REPO / "deploy/README.md"]
    readme = texts[REPO / "deploy" / "README.md"]
    messages = readme[readme.index("## Messages"):readme.index("## Health and heartbeat")]
    assert "https://myaccount.google.com/apppasswords" in messages
    assert "revokes" in messages and "notify skip" in messages
