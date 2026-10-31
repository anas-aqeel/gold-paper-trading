"""The Gmail sender (adapter 'gmail_smtp'): the email it builds, how Gmail's answers map to retry or hold, the
one-recipient rule, that the app password never shows up anywhere, and `notify retry|skip` / `notify-test`.
No network: smtplib.SMTP_SSL is replaced by a recording fake, or real smtplib talks to a tiny fake server over a
socket pair. Addresses are example.com / example.org; the password is a made-up 16-letter string."""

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
from goldpaper.output.notifier import (SET_SECRET_COMMAND, GmailNotifier, NotConfigured, Outbox, OutboxNotifier,
                                       build_email, check_email_recipient, email_message_id, email_subject,
                                       get_notifier, queue_name, retry_queued)
from goldpaper.types import Notification, SendResult

SENDER, RECIPIENT = "ai-sender@example.com", "you@example.org"
TYPED_PASSWORD, PASSWORD = "abcd efgh ijkl mnop", "abcdefghijklmnop"   # as Google shows it; as it is sent
ENV = {"GOLDPAPER_GMAIL_APP_PASSWORD": TYPED_PASSWORD}
REPO = Path(__file__).resolve().parents[2]


def _secret_forms(password: str = PASSWORD) -> list[str]:
    """The password and every encoded form an SMTP login puts on the wire."""
    return [password, base64.b64encode(password.encode()).decode(),
            base64.b64encode(f"\0{SENDER}\0{password}".encode()).decode()]


@pytest.fixture
def gmail_settings(settings):
    return dataclasses.replace(settings, notifier="gmail_smtp", notify_from=SENDER, notify_to=RECIPIENT)


class FakeSMTP:
    """Records the connection, login and email; answers from `script` (stage → exception, or a refused dict for
    'send'). Offers AUTH as Gmail does ('auth' in script replaces it; None: no AUTH)."""
    script: dict = {}
    made: list["FakeSMTP"] = []

    def __init__(self, host, port, local_hostname=None, *, timeout=None, context=None):
        self.host, self.port, self.local_hostname, self.timeout, self.context = host, port, local_hostname, timeout, \
            context
        self.logins, self.sent, self.closed, self.debuglevel, self.esmtp_features, self.mechanisms = \
            [], [], False, None, {}, []
        FakeSMTP.made.append(self)
        if "connect" in self.script:
            raise self.script["connect"]

    def set_debuglevel(self, n):
        self.debuglevel = n

    def ehlo_or_helo_if_needed(self):
        auth = self.script.get("auth", "LOGIN PLAIN XOAUTH2 PLAIN-CLIENTTOKEN OAUTHBEARER XOAUTH")
        self.esmtp_features = self.esmtp_features or {"size": "35882577", **({"auth": auth} if auth else {})}

    def has_extn(self, opt):
        return opt.lower() in self.esmtp_features

    def login(self, user, password):
        if not self.has_extn("auth"):
            raise smtplib.SMTPNotSupportedError("SMTP AUTH extension not supported by server.")
        self.mechanisms.append(self.esmtp_features["auth"].split())
        self.logins.append((user, password))
        if "login" in self.script:
            raise self.script["login"]

    def send_message(self, msg, from_addr=None, to_addrs=None):
        self.sent.append((msg.as_bytes(), from_addr, list(to_addrs)))
        answer = self.script.get("send", {})
        if isinstance(answer, dict):
            return answer
        raise answer

    def quit(self):
        self.closed = True

    close = quit


@pytest.fixture
def fake_smtp(monkeypatch):
    FakeSMTP.script, FakeSMTP.made = {}, []
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


class PairServer(threading.Thread):
    """Enough of Gmail's dialogue (EHLO, AUTH PLAIN, MAIL, RCPT, DATA, QUIT) on one end of a socket pair."""

    def __init__(self, sock, password):
        super().__init__(daemon=True)
        self.sock, self.password, self.lines, self.data = sock, password, [], b""

    def run(self):
        f = self.sock.makefile("rwb")

        def send(b):
            f.write(b + b"\r\n")
            f.flush()
        send(b"220 smtp.example.org ESMTP fake")
        replies = {b"MAIL": b"250 2.1.0 OK", b"RCPT": b"250 2.1.5 OK", b"QUIT": b"221 2.0.0 closing connection"}
        while line := f.readline():
            self.lines.append(line)
            cmd = line.strip().upper()
            if cmd.startswith((b"EHLO", b"HELO")):
                send(b"250-smtp.example.org at your service\r\n250-AUTH LOGIN PLAIN\r\n250 8BITMIME")
            elif cmd.startswith(b"AUTH PLAIN "):
                _, user, pw = base64.b64decode(line.split()[2]).split(b"\0")
                send(b"235 2.7.0 Accepted" if (user, pw) == (SENDER.encode(), self.password.encode()) else
                     b"535 5.7.8  Username and Password not accepted. https://support.google.com/mail/?p=BadCred")
            elif cmd == b"DATA":
                send(b"354 Go ahead")
                while (d := f.readline()) not in (b".\r\n", b""):
                    self.data += d
                send(b"250 2.0.0 OK")
            else:
                send(replies.get(cmd[:4], b"502 5.5.1 Unrecognized command"))
                if cmd == b"QUIT":
                    break
        f.close()
        self.sock.close()


def pair_factory(password=PASSWORD):
    """smtp_factory: real smtplib.SMTP over a socket pair to a PairServer (no TLS, no network)."""
    servers = []

    def make(host, port, local_hostname=None, *, timeout=None, context=None):
        client, server_end = socket.socketpair()
        client.settimeout(5)
        servers.append(PairServer(server_end, password))
        servers[-1].start()

        class PairSMTP(smtplib.SMTP):
            def _get_socket(self, host, port, timeout):
                return client
        return PairSMTP(host, port, local_hostname=local_hostname, timeout=timeout)
    make.servers = servers
    return make


def _gmail(gmail_settings, clock, environ=ENV, **kw) -> GmailNotifier:
    return GmailNotifier(settings=gmail_settings, clock=clock, environ=environ, **kw)


def _parse(raw: bytes):
    return message_from_bytes(raw, policy=policy.default)


def _alert(clock, key="disk_free", text="Disk space is low · 9% free.") -> Notification:
    return compose.alert_message(key=key, text=text, cleared=False, clock=clock)


# ------------------------------------------------------------------ the email

def test_sends_one_plain_text_email_over_verified_implicit_tls(gmail_settings, frozen_clock, fake_smtp):
    msg = _alert(frozen_clock)
    assert _gmail(gmail_settings, frozen_clock).send(msg) == SendResult(msg_id=msg.msg_id, ok=True, adapter="gmail_smtp",
                                                                        sent_at="2026-10-27T13:00:00Z",
                                                                        detail="sent by email through Gmail")
    (conn,) = fake_smtp.made
    assert (conn.host, conn.port, conn.timeout, conn.local_hostname) == ("smtp.gmail.com", 465, 30.0, "localhost")
    ctx = conn.context
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname and ctx.minimum_version >= ssl.TLSVersion.TLSv1_2
    assert conn.logins == [(SENDER, PASSWORD)] and conn.debuglevel == 0 and conn.closed
    assert conn.mechanisms == [["PLAIN"]]                                     # one mechanism: one login per try
    raw, from_addr, to_addrs = conn.sent[0]
    em = _parse(raw)
    assert (from_addr, to_addrs, em["From"], em["To"]) == (SENDER, [RECIPIENT], f"goldpaper <{SENDER}>", RECIPIENT)
    assert em["Cc"] is None and em["Bcc"] is None and em["Reply-To"] is None and not em.is_multipart()
    assert em["Message-ID"] == f"<goldpaper.{msg.msg_id}@example.com>" and em["Importance"] == "high"
    assert em["Date"] == "Tue, 27 Oct 2026 18:00:00 +0500" and em["Auto-Submitted"] == "auto-generated"
    assert em.get_content_type() == "text/plain" and em.get_content_charset() == "utf-8"
    assert em.get_content().replace("\r\n", "\n") == msg.text + "\n" and b"\xc2\xb7" not in raw   # 7-bit on the wire


@pytest.mark.parametrize("make, subject", [
    (lambda c: compose.weekly_message(calls=[], scoreboard_lines=[], data_gaps=[], lesson_proposals=[], clock=c),
     "goldpaper weekly summary, Tue 27 Oct 2026"),
    (lambda c: compose.no_decision_message(reason="data", failed_data=[], scoreboard_lines=[], clock=c),
     "goldpaper: no decision, Tue 27 Oct 2026"),
    (lambda c: _alert(c, text="Disk space is low (9% free)."), "goldpaper ALERT: Disk space is low (9% free)."),
    (lambda c: compose.alert_message(key="k", text="Disk space is fine again.", cleared=True, clock=c),
     "goldpaper alert cleared: Disk space is fine again."),
    (lambda c: Notification(msg_id="msg_01JBTEST000000000000000000", kind="test", created_at="2026-10-27T13:00:00Z",
                            text="x"), "goldpaper test"),
    (lambda c: Notification(msg_id="msg_01JBTEST000000000000000000", kind="daily", created_at="2026-10-27T13:00:00Z",
                            text="x\nCall: AVOID. Do not buy."), "goldpaper daily call, Tue 27 Oct 2026: AVOID"),
])
def test_a_clear_subject_per_kind(frozen_clock, make, subject):
    assert email_subject(make(frozen_clock)) == subject


def test_subject_is_one_line_and_retries_are_the_same_email(frozen_clock):
    hostile = Notification(msg_id="msg_01JBTEST000000000000000000", kind="alert", created_at="2026-10-27T13:00:00Z",
                           text="Alert: disk\rBcc: evil@example.net " + "x" * 500 + "\nsecond line")
    s = email_subject(hostile)
    assert s.startswith("goldpaper ALERT: disk Bcc:") and len(s) <= 120 and not re.search(r"[\r\n ]", s)
    em = build_email(hostile, sender=SENDER, recipient=RECIPIENT)
    assert em["Bcc"] is None and em.as_bytes() == build_email(hostile, sender=SENDER, recipient=RECIPIENT).as_bytes()
    assert re.fullmatch(r"<goldpaper\.[0-9a-f]{32}@example\.com>", email_message_id("msg with <spaces>\r\n", SENDER))


def test_a_wrong_password_is_refused_held_and_never_leaks(settings, gmail_settings, frozen_clock, caplog, capsys):
    """Real smtplib: Gmail answers 535 to the one AUTH PLAIN. The message stays queued, delivery goes on hold, nothing
    more is tried, and neither the password (in any encoding) nor an address appears anywhere."""
    wrong = "zyxw vuts rqpo nmlk"
    caplog.set_level(logging.DEBUG)
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    first = _alert(frozen_clock)
    ob.send(first)
    frozen_clock.advance(seconds=1)
    ob.send(_alert(frozen_clock, key="k"))
    factory = pair_factory()
    n = _gmail(gmail_settings, frozen_clock, {"GOLDPAPER_GMAIL_APP_PASSWORD": wrong}, smtp_factory=factory)
    results = retry_queued(n, settings.outbox_dir, frozen_clock)
    assert len(results) == 1 and not results[0].ok and "refused the sender's login (535" in results[0].detail
    assert SET_SECRET_COMMAND in results[0].detail
    outbox = Outbox(settings.outbox_dir)
    assert outbox.held()["name"] == queue_name(first) and len(outbox.waiting()) == 2
    frozen_clock.advance(hours=3)
    assert retry_queued(n, settings.outbox_dir, frozen_clock) == [] and len(factory.servers) == 1
    check = health._notify_delivery(settings, frozen_clock.now())
    assert not check.ok and check.value == "on hold" and "notify-test" in check.message
    factory.servers[0].join(5)
    assert [x[:11] for x in factory.servers[0].lines if x.upper().startswith(b"AUTH")] == [b"AUTH PLAIN "]
    files = "".join(p.read_text(encoding="utf-8") for p in (settings.outbox_dir / "attempts").iterdir())
    out = capsys.readouterr()
    for text in (repr(results), files, caplog.text, out.out, out.err, repr(n), check.message):
        assert not any(f.lower() in text.lower() for f in _secret_forms(wrong.replace(" ", "")) + [wrong])
        assert RECIPIENT not in text and SENDER not in text
    outbox.release_hold()                                                        # fixed: delivery resumes
    outbox.channel_ok()
    good = pair_factory()
    assert [r.ok for r in retry_queued(_gmail(gmail_settings, frozen_clock, smtp_factory=good), settings.outbox_dir,
                                       frozen_clock)] == [True, True]
    good.servers[0].join(5)
    assert _parse(good.servers[0].data)["Subject"] == "goldpaper ALERT: Disk space is low · 9% free."


@pytest.mark.parametrize("make", [smtplib.SMTPServerDisconnected, RuntimeError, OSError])
def test_password_in_an_error_text_is_scrubbed(gmail_settings, frozen_clock, fake_smtp, caplog, make):
    caplog.set_level(logging.DEBUG)
    fake_smtp.script = {"send": make(f"lost after AUTH PLAIN {_secret_forms()[2]} ({PASSWORD}) for {RECIPIENT}")}
    res = _gmail(gmail_settings, frozen_clock).send(_alert(frozen_clock))
    assert not res.ok and res.queued and "[hidden]" in res.detail and "[your address]" in res.detail
    assert not any(f in res.detail + caplog.text for f in _secret_forms() + [RECIPIENT])


# ------------------------------------------------------------------ answers → retry or hold

TEMPORARY = {
    "dropped": {"send": smtplib.SMTPServerDisconnected("Connection unexpectedly closed")},
    "timeout": {"connect": TimeoutError("timed out")},
    "dns": {"connect": socket.gaierror(-3, "Temporary failure in name resolution")},
    "tls": {"connect": ssl.SSLError(1, "record layer failure")},
    "421": {"connect": smtplib.SMTPConnectError(421, b"4.7.0 Try again later, closing connection.")},
    "454 login": {"login": smtplib.SMTPAuthenticationError(454, b"4.7.0 Too many login attempts.")},
    "451 data": {"send": smtplib.SMTPDataError(451, b"4.3.0 Mail server temporarily rejected message.")},
    "450 rcpt": {"send": smtplib.SMTPRecipientsRefused({RECIPIENT: (450, b"4.2.1 receiving mail too quickly")})},
}
REFUSED = {
    "535 login": ({"login": smtplib.SMTPAuthenticationError(535, b"5.7.8 Not accepted.")},
                  "refused the sender's login"),
    "534 login": ({"login": smtplib.SMTPAuthenticationError(534, b"5.7.9 Application-specific password required.")},
                  "refused the sender's login"),
    "550 rcpt": ({"send": smtplib.SMTPRecipientsRefused({RECIPIENT: (550, b"5.1.1 no such account")})},
                 "refused the recipient address"),
    "553 sender": ({"send": smtplib.SMTPSenderRefused(553, b"5.1.8 Sender address rejected", SENDER)},
                   "refused the sender address ([notifier] from) for good"),
    "554 data": ({"send": smtplib.SMTPDataError(554, b"5.7.0 Message rejected.")}, "refused this message ("),
    "554 greeting": ({"connect": smtplib.SMTPConnectError(554, b"5.7.1 Client host rejected")},
                     "refused the connection for good"),
    "partial": ({"send": {RECIPIENT: (550, b"5.1.1 no such user")}}, "refused the recipient address"),
    "certificate": ({"connect": ssl.SSLCertVerificationError(1, "certificate verify failed")}, "did not verify"),
    "no auth": ({"auth": None}, "did not offer a login"),
    "no plain or login": ({"auth": "XOAUTH2 OAUTHBEARER"}, "did not offer a login"),
}


@pytest.mark.parametrize("script", TEMPORARY.values(), ids=TEMPORARY.keys())
def test_temporary_failures_are_retried(settings, gmail_settings, frozen_clock, fake_smtp, script):
    OutboxNotifier(settings.outbox_dir, frozen_clock).send(_alert(frozen_clock))
    fake_smtp.script = script
    n = _gmail(gmail_settings, frozen_clock)
    (res,) = retry_queued(n, settings.outbox_dir, frozen_clock)
    assert not res.ok and res.queued and "retried" in res.detail and Outbox(settings.outbox_dir).held() is None
    assert retry_queued(n, settings.outbox_dir, frozen_clock) == []              # pause before the next try
    fake_smtp.script = {}
    frozen_clock.advance(minutes=1)
    (again,) = retry_queued(n, settings.outbox_dir, frozen_clock)
    assert again.ok and Outbox(settings.outbox_dir).waiting() == []
    ids = {_parse(c.sent[0][0])["Message-ID"] for c in fake_smtp.made if c.sent}
    assert len(ids) == 1                                                         # a retry is the same email


@pytest.mark.parametrize("script, says", REFUSED.values(), ids=REFUSED.keys())
def test_refusals_are_not_retried_and_hold_delivery(settings, gmail_settings, frozen_clock, fake_smtp, script, says):
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    ob.send(_alert(frozen_clock))
    ob.send(_alert(frozen_clock, key="k"))
    fake_smtp.script = script
    (res,) = retry_queued(_gmail(gmail_settings, frozen_clock), settings.outbox_dir, frozen_clock)
    assert not res.ok and says in res.detail and "notify-test" in res.detail and len(fake_smtp.made) == 1
    outbox = Outbox(settings.outbox_dir)
    assert outbox.held() is not None and len(outbox.waiting()) == 2
    frozen_clock.advance(hours=2)
    assert retry_queued(_gmail(gmail_settings, frozen_clock), settings.outbox_dir, frozen_clock) == []


def test_gmail_saying_too_many_logins_gets_fewer_logins(settings, gmail_settings, frozen_clock, fake_smtp):
    """Every login answered '454 Too many login attempts', one new message an hour, the timer every 5 minutes: the
    pause is the sender's, so the logins thin out (at most 2 in hour 4), and one success ends it."""
    ob = OutboxNotifier(settings.outbox_dir, frozen_clock)
    fake_smtp.script = TEMPORARY["454 login"]
    n, per_hour = _gmail(gmail_settings, frozen_clock), []
    for hour in range(4):
        before = len(fake_smtp.made)
        ob.send(_alert(frozen_clock, key=f"h{hour}"))
        for _ in range(12):
            retry_queued(n, settings.outbox_dir, frozen_clock)
            frozen_clock.advance(minutes=5)
        per_hour.append(len(fake_smtp.made) - before)
    assert per_hour[3] <= 2 and per_hour == sorted(per_hour, reverse=True), per_hour
    fake_smtp.script = {}
    frozen_clock.advance(minutes=60)
    assert [r.ok for r in retry_queued(n, settings.outbox_dir, frozen_clock)] == [True] * 4
    assert Outbox(settings.outbox_dir).channel() is None


# ------------------------------------------------------------------ the one recipient and the settings

@pytest.mark.parametrize("to, why", [
    ("you@example.org, me@example.org", "more than one address"), (["you@example.org", "me@example.org"], "exactly"),
    ([], "exactly one recipient"), ("Me <you@example.org>", "display name"), ("you@example.org (me)", "display name"),
    ('"you@example.org" <evil@example.net>', "more than one address"), ("friends: a@example.org;", "more than one"),
    ("you@example.org\r\nBcc: evil@example.net", "line break"), ("you@exampleorg", "not one plain email address"),
    ("yoü@example.org", "not one plain email address"), ("+923001234567", "not one plain email address"),
    ("1203630@g.us", "WhatsApp group"), ("", "not set"), (None, "not set"),
])
def test_the_email_recipient_must_be_exactly_one_plain_address(gmail_settings, frozen_clock, to, why):
    with pytest.raises(NotConfigured, match=why) as e:
        check_email_recipient(to)
    assert "evil@example.net" not in str(e.value)                                # the address is never echoed
    with pytest.raises(NotConfigured):
        _gmail(dataclasses.replace(gmail_settings, notify_to=to), frozen_clock)
    assert check_email_recipient(" you@example.org ", configured="You@Example.org") == RECIPIENT
    with pytest.raises(NotConfigured, match="other than the configured recipient"):
        check_email_recipient("someone@example.net", configured=RECIPIENT)


def test_not_configured_without_the_app_password_or_a_sender(gmail_settings, frozen_clock, tmp_path, monkeypatch):
    with pytest.raises(NotConfigured, match="set-secret.sh gmail_app_password"):
        _gmail(gmail_settings, frozen_clock, {})
    with pytest.raises(NotConfigured, match="not 16 letters") as e:
        _gmail(gmail_settings, frozen_clock, {"GOLDPAPER_GMAIL_APP_PASSWORD": "abcd efgh ijkl mno7"})
    assert "mno7" not in str(e.value)
    for sender, says in ((None, r"\[notifier\] from in"), ("AI <ai@example.com>", r"from\) is refused")):
        with pytest.raises(NotConfigured, match=says):
            _gmail(dataclasses.replace(gmail_settings, notify_from=sender), frozen_clock)
    (tmp_path / "gmail_app_password").write_text(TYPED_PASSWORD + "\n")          # the systemd credential first
    env = {"CREDENTIALS_DIRECTORY": str(tmp_path), "GOLDPAPER_GMAIL_APP_PASSWORD": "wrong"}
    assert read_secret("gmail_app_password", env) == TYPED_PASSWORD
    monkeypatch.setenv("GOLDPAPER_GMAIL_APP_PASSWORD", TYPED_PASSWORD)
    n = get_notifier(gmail_settings, frozen_clock)
    assert isinstance(n, GmailNotifier) and n._password == PASSWORD and SENDER not in repr(n)
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[notifier]\nadapter = "gmail_smtp"\nfrom = "{SENDER}"\nto = "{RECIPIENT}"\n')
    s = load_settings({"GOLDPAPER_CONFIG": str(cfg), "GOLDPAPER_NOTIFY_TO": "me@example.org"})
    assert (s.notifier, s.notify_from, s.notify_to) == ("gmail_smtp", SENDER, "me@example.org")   # env wins


def test_no_real_email_address_in_the_repo():
    """The real addresses are personal data: only the VPS admin config holds them."""
    allowed = re.compile(r"@(?:[\w-]+\.)*example\.(?:com|org|net)$|@[\w.-]+\.example$|@g\.us$|@newsletter$|"
                         r"\.(?:service|timer)$", re.I)                       # systemd template instances
    found = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
    files = [p for r in ("src", "tests", "deploy", "agent_home", "contracts", "docs") for p in (REPO / r).rglob("*")
             if p.is_file() and "__pycache__" not in p.parts] + [REPO / "README.md"]
    assert [f"{p.relative_to(REPO)}: {m}" for p in files for m in found.findall(p.read_text(errors="replace"))
            if not allowed.search(m)] == []
    assert SET_SECRET_COMMAND == "sudo /opt/goldpaper/current/deploy/set-secret.sh gmail_app_password"


# ------------------------------------------------------------------ notify retry, skip and notify-test

@pytest.fixture
def cli_env(settings, monkeypatch, frozen_clock):
    monkeypatch.setenv("GOLDPAPER_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(settings.data_dir / "no-admin-config.toml"))
    monkeypatch.setattr(cli, "_clock", lambda: frozen_clock)
    return settings


def _admin(monkeypatch, settings, adapter="gmail_smtp", pin=False) -> None:
    cfg = settings.data_dir / f"admin-{adapter}.toml"
    cfg.write_text(f'[notifier]\nadapter = "{adapter}"\nfrom = "{SENDER}"\nto = "{RECIPIENT}"\n')
    monkeypatch.setenv("GOLDPAPER_CONFIG", str(cfg))
    if pin:
        monkeypatch.setenv("GOLDPAPER_NOTIFIER", "outbox")                       # the admin wrapper's pin
    else:
        monkeypatch.delenv("GOLDPAPER_NOTIFIER", raising=False)


def test_a_sender_that_cannot_start_holds_delivery_until_it_starts(cli_env, monkeypatch, frozen_clock, fake_smtp,
                                                                  capsys):
    """`notify retry` exits 2 and holds delivery with the reason (so health fails); the time is kept while it still
    cannot start; once it starts it lifts its own hold and delivers. A refusal hold is only lifted by you."""
    monkeypatch.setenv("GOLDPAPER_NOTIFIER", "gmail_smtp")
    monkeypatch.setenv("GOLDPAPER_NOTIFY_FROM", SENDER)
    monkeypatch.setenv("GOLDPAPER_NOTIFY_TO", "+923001234567")
    OutboxNotifier(cli_env.outbox_dir, frozen_clock).send(_alert(frozen_clock))
    outbox = Outbox(cli_env.outbox_dir)
    assert cli.main(["notify", "retry"]) == 2
    held = outbox.held()
    assert held["name"] == "-" and "cannot start: The email recipient ([notifier] to) is refused" in held["detail"]
    assert "+923001234567" not in json.dumps(held) and SENDER not in json.dumps(held)
    assert not health._notify_delivery(cli_env, frozen_clock.now()).ok
    monkeypatch.setenv("GOLDPAPER_NOTIFY_TO", RECIPIENT)
    frozen_clock.advance(minutes=5)
    assert cli.main(["notify", "retry"]) == 2
    assert outbox.held()["at"] == held["at"] and "app password is not set" in outbox.held()["detail"]
    monkeypatch.setenv("GOLDPAPER_GMAIL_APP_PASSWORD", TYPED_PASSWORD)
    capsys.readouterr()
    assert cli.main(["notify", "retry"]) == 0
    assert "The sender starts again; lifted the hold" in capsys.readouterr().err and outbox.held() is None
    outbox.hold("x", SendResult(msg_id="m", ok=False, adapter="gmail_smtp", detail="Gmail refused the login."),
                "2026-10-27T12:00:00Z")
    assert cli.main(["notify", "retry"]) == 3 and outbox.held()["name"] == "x"   # skipped, not a failed unit
    assert "Delivery is on hold since 27 Oct 2026, 17:00 PKT: Gmail refused the login." in capsys.readouterr().err


def test_turning_email_off_lifts_a_hold(cli_env, monkeypatch, frozen_clock, capsys):
    _admin(monkeypatch, cli_env)
    OutboxNotifier(cli_env.outbox_dir, frozen_clock).send(_alert(frozen_clock))
    outbox = Outbox(cli_env.outbox_dir)
    assert cli.main(["notify", "retry"]) == 2 and outbox.held()["name"] == "-"   # gmail_smtp, no password
    _admin(monkeypatch, cli_env, pin=True)                                       # the wrapper's pin: email still on
    assert cli.main(["notify", "retry"]) == 0 and outbox.held() is not None
    _admin(monkeypatch, cli_env, adapter="outbox")                               # email turned off
    capsys.readouterr()
    assert cli.main(["notify", "retry"]) == 0
    assert "Email is off ([notifier] adapter 'outbox'): lifted the hold" in capsys.readouterr().err
    assert outbox.held() is None and len(outbox.waiting()) == 1
    assert health._notify_delivery(cli_env, frozen_clock.now()).ok
    _admin(monkeypatch, cli_env)
    assert cli.main(["notify", "retry"]) == 2 and outbox.held() is not None
    _admin(monkeypatch, cli_env, adapter="outbox", pin=True)
    assert cli.main(["notify-test"]) == 2 and outbox.held() is None              # notify-test with email off: same
    assert "No sender is set up yet" in capsys.readouterr().err and len(outbox.waiting()) == 1


def test_notify_retry_says_when_the_sender_pauses(cli_env, monkeypatch, frozen_clock, capsys):
    from goldpaper.output import notifier as nt
    sent = []

    class Sender:
        name = "fake"

        def send(self, m):
            sent.append(m)
            return SendResult(msg_id=m.msg_id, ok=True, adapter="fake", sent_at="2026-10-27T13:00:00Z")
    OutboxNotifier(cli_env.outbox_dir, frozen_clock).send(_alert(frozen_clock))
    for _ in range(3):
        Outbox(cli_env.outbox_dir).channel_failed("2026-10-27T13:00:00Z")      # 3 in a row: a 4-minute pause
    monkeypatch.setattr(nt, "get_notifier", lambda s, c: Sender())
    assert cli.main(["notify", "retry"]) == 0 and sent == []
    assert "pauses after 3 failed tries in a row; the next try is after 27 Oct 2026, 18:04 PKT" in \
        capsys.readouterr().err
    frozen_clock.advance(minutes=4)
    assert cli.main(["notify", "retry"]) == 0 and len(sent) == 1


def test_a_message_gmail_keeps_refusing_can_be_set_aside(cli_env, frozen_clock, gmail_settings, fake_smtp, capsys):
    """A 5xx on DATA is about this one message: the hold names it; `notify skip NAME` sets it aside (kept in sent/,
    marked skipped) and lifts the hold it caused; skipping by msg_id leaves another message's hold in place."""
    ob = OutboxNotifier(cli_env.outbox_dir, frozen_clock)
    first = _alert(frozen_clock)
    ob.send(first)
    frozen_clock.advance(seconds=1)
    second = _alert(frozen_clock, key="k")
    ob.send(second)
    name, n = queue_name(first), _gmail(gmail_settings, frozen_clock)
    fake_smtp.script = REFUSED["554 data"][0]
    (res,) = retry_queued(n, cli_env.outbox_dir, frozen_clock)
    assert f"Gmail refused this message ({name}) for good" in res.detail and f"notify skip {name}" in res.detail
    assert cli.main(["notify", "list"]) == 0 and f"· {name}\n" in capsys.readouterr().out
    for wrong in ("nope", "../attempts/held", "", "*"):
        assert cli.main(["notify", "skip", wrong]) == 2
    assert cli.main(["notify", "skip", name]) == 0
    assert "Lifted the hold on delivery (this message caused it)" in capsys.readouterr().err
    assert json.loads((cli_env.outbox_dir / "sent" / f"{name}.sent.json").read_text())["adapter"] == "skipped by admin"
    outbox = Outbox(cli_env.outbox_dir)
    outbox.hold("other", SendResult(msg_id="m", ok=False, adapter="gmail_smtp", detail="x"), "2026-10-27T12:00:00Z")
    assert cli.main(["notify", "skip", second.msg_id]) == 0
    assert outbox.waiting() == [] and outbox.held()["name"] == "other"


def test_notify_test_queues_and_reports_the_delivery(cli_env, monkeypatch, frozen_clock, gmail_settings, fake_smtp,
                                                     capsys):
    """As the admin wrapper (outbox pinned, no password): it lifts the hold, queues the test message and waits for the
    sender (here retry_queued while the command waits)."""
    _admin(monkeypatch, cli_env, pin=True)
    Outbox(cli_env.outbox_dir).ensure()
    Outbox(cli_env.outbox_dir).hold("old", SendResult(msg_id="m", ok=False, adapter="gmail_smtp", detail="x"),
                                    "2026-10-27T12:00:00Z")
    monkeypatch.setattr(cli, "_sleep", lambda s: retry_queued(_gmail(gmail_settings, frozen_clock),
                                                              cli_env.outbox_dir, frozen_clock))
    assert cli.main(["notify-test"]) == 0
    err = capsys.readouterr().err
    assert "Lifted the hold on delivery" in err and "Delivered by gmail_smtp at 27 Oct 2026, 18:00 PKT" in err
    em = _parse(fake_smtp.made[0].sent[0][0])
    assert em["Subject"] == "goldpaper test" and "email delivery works" in em.get_content()


@pytest.mark.parametrize("answer, says", [
    ("refuse", "Not delivered: Gmail refused this message ("),
    ("later", "goes first) failed: Gmail did not take this message"),         # an older message failed first
    ("nothing", "Not delivered within 6 s"),
])
def test_notify_test_reports_what_happened(cli_env, monkeypatch, frozen_clock, gmail_settings, fake_smtp, answer,
                                           says, capsys):
    _admin(monkeypatch, cli_env, pin=True)
    if answer == "later":
        OutboxNotifier(cli_env.outbox_dir, frozen_clock).send(_alert(frozen_clock))
        frozen_clock.advance(minutes=1)
    fake_smtp.script = {"refuse": REFUSED["554 data"][0], "later": TEMPORARY["451 data"]}.get(answer, {})
    naps = []
    monkeypatch.setattr(cli, "_sleep", naps.append if answer == "nothing" else lambda s: retry_queued(
        _gmail(gmail_settings, frozen_clock), cli_env.outbox_dir, frozen_clock))
    assert cli.main(["notify-test", "--wait", "6"]) == 1
    assert says in capsys.readouterr().err and Outbox(cli_env.outbox_dir).waiting()   # it stays queued


def test_notify_test_sends_directly_where_the_adapter_is_at_hand(cli_env, monkeypatch, fake_smtp, capsys):
    for k, v in (("NOTIFIER", "gmail_smtp"), ("NOTIFY_FROM", SENDER), ("NOTIFY_TO", RECIPIENT),
                 ("GMAIL_APP_PASSWORD", TYPED_PASSWORD)):
        monkeypatch.setenv(f"GOLDPAPER_{k}", v)
    assert cli.main(["notify-test"]) == 0 and "Sent the test email through gmail_smtp" in capsys.readouterr().err
    monkeypatch.setenv("GOLDPAPER_NOTIFY_TO", "you@example.org, me@example.org")
    assert cli.main(["notify-test"]) == 2 and len(fake_smtp.made) == 1          # a bad recipient: never sent
    err = capsys.readouterr().err
    assert "Not configured: The email recipient ([notifier] to) is refused" in err and PASSWORD not in err


def test_health_fails_when_a_message_waits_too_long_with_a_sender(cli_env, monkeypatch, frozen_clock):
    """A sender unit that never starts records nothing: a message waiting 30+ minutes fails the check once a sender is
    set up; in live mode the check reads [notifier] adapter past the unit's GOLDPAPER_NOTIFIER=outbox pin."""
    OutboxNotifier(cli_env.outbox_dir, frozen_clock).send(_alert(frozen_clock))
    frozen_clock.advance(minutes=31)
    c = health._notify_delivery(cli_env, frozen_clock.now(), adapter="gmail_smtp")
    assert not c.ok and "have waited more than 30 minutes" in c.message and "journalctl -u goldpaper-notify" in \
        c.message
    assert health._notify_delivery(cli_env, frozen_clock.now(), adapter="outbox").ok   # no sender yet: it waits
    _admin(monkeypatch, cli_env, pin=True)
    live = load_settings()
    assert (live.mode, live.notifier) == ("live", "outbox") and not health._notify_delivery(live, frozen_clock.now()).ok
