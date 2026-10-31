"""HTTP for collectors only: timeouts, conditional GET, content checks, per-host spacing, no workarounds.

Owner: builder 'data'. PHASE1 bullets: News collector ("Each fetch asks the site 'changed since last time?'; 'not
changed' adds only a fetch-log row"), Price collectors ("failures are logged, never guessed"), Guardrails ("robots.txt
and site terms are obeyed; blocks are never worked around"), DESIGN §1.1 collector rules (content type and file
signature must match), §8 (every HTTP call has connect and read timeouts; secrets stripped from logged URLs).

Tests never touch the network: every function takes a ``Transport``; tests pass the ``fake_transport`` fixture
(tests/conftest.py), which serves files from tests/fixtures/.
"""

from __future__ import annotations

import fcntl
import re
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Mapping
from urllib.parse import unquote, urlsplit, urlunsplit

from goldpaper.config import Settings
from goldpaper.contracts import problem
from goldpaper.timeutil import Clock, to_utc_str
from goldpaper.types import FetchOutcome, HttpResponse

Transport = Callable[[str, Mapping[str, str], float], tuple[int, Mapping[str, str], bytes]]
"""(url, request headers, timeout seconds) → (status, response headers, body). Raises OSError on a network failure.
Must not follow redirects to another host. The live one is ``urllib_transport``."""

CONNECT_TIMEOUT_S = 10.0
READ_TIMEOUT_S = 20.0
MAX_BYTES = 5_000_000
SECRET_PARAMS = ("key", "apikey", "api_key", "token", "access_token", "sig", "signature", "password")
CHALLENGE_STATUSES = (401, 403, 407, 429, 503)  # recorded and NOT retried within the fetch (no workaround)
BLOCK_STATUSES = (401, 403)                      # the site refuses us: the robots guard pauses the source
FINAL_URL_HEADER = "X-Goldpaper-Final-Url"       # set by urllib_transport when a same-host redirect was followed


class ResponseTooLarge(OSError):
    """The body was larger than MAX_BYTES; nothing is kept."""


@dataclass(frozen=True, slots=True)
class Conditional:
    """What the last good fetch of this URL returned, for "changed since last time?" (If-None-Match / If-Modified-Since)."""
    etag: str | None = None
    last_modified: str | None = None


class _SameHostRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to the same scheme and host (https). Anything else is returned as the 3xx response
    itself, which get() records as a failure: a moved feed is fixed in feeds.json, never followed blindly."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401 (urllib's signature)
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if new.scheme != "https" or (new.hostname or "").lower() != (old.hostname or "").lower():
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def urllib_transport(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, Mapping[str, str], bytes]:
    """The live Transport over urllib.request: HTTPS only, no cross-host redirects, at most MAX_BYTES read, HTTP
    errors returned as (status, headers, body) rather than raised. Uses the system CA store."""
    if urlsplit(url).scheme != "https":
        raise ValueError(f"collectors fetch over HTTPS only: {strip_secrets(url)}")
    opener = urllib.request.build_opener(_SameHostRedirects(),
                                         urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    req = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        resp = opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as e:              # 4xx/5xx and refused redirects: a response, not an exception
        body = e.read(MAX_BYTES + 1) if e.fp is not None else b""
        return e.code, dict(e.headers.items()) if e.headers else {}, body[:MAX_BYTES]
    except urllib.error.URLError as e:
        raise OSError(f"network error: {e.reason}") from e
    with resp:
        body = resp.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ResponseTooLarge(f"response larger than {MAX_BYTES} bytes")
        out_headers = dict(resp.headers.items())
        if resp.geturl() != url:
            out_headers[FINAL_URL_HEADER] = resp.geturl()
        return resp.status, out_headers, body


def strip_secrets(url: str) -> str:
    """The URL with any SECRET_PARAMS query values replaced by '***' (stored and logged URLs never carry secrets).
    A password in the user-info part is masked too. Everything else is kept byte for byte."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    netloc = parts.netloc
    if "@" in netloc:
        userinfo, host = netloc.rsplit("@", 1)
        netloc = (userinfo.split(":", 1)[0] + ":***@" + host) if ":" in userinfo else netloc
    query = parts.query
    if query:
        out = []
        for piece in query.split("&"):
            name, sep, _ = piece.partition("=")
            if unquote(name).strip().lower() in SECRET_PARAMS:
                out.append(f"{name}=***")
            else:
                out.append(piece)
        query = "&".join(out)
    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))


def header(headers: Mapping[str, str], name: str) -> str | None:
    """A response header by case-insensitive name."""
    low = name.lower()
    for k, v in headers.items():
        if k.lower() == low:
            return v
    return None


def get(url: str, *, settings: Settings, clock: Clock, transport: Transport,
        conditional: Conditional | None = None, expect: tuple[str, ...] = (),
        expect_prefix: bytes | None = None, source_id: str | None = None) -> HttpResponse:
    """One GET. Sends settings.user_agent and the conditional headers; 304 → HttpResponse(not_modified=True, body=None).
    expect: allowed content-type prefixes (e.g. ('application/rss+xml', 'application/xml', 'text/xml')); a mismatch, or
    a body not starting with expect_prefix (e.g. b'{' for JSON), gives problem SOURCE_FAILED and body None (DESIGN §1.1:
    SBP answers a missing file with HTML and status 200). A status in CHALLENGE_STATUSES or any other failure gives
    problem SOURCE_FAILED with the status in the message; it is never retried here (the caller logs it; the robots guard
    may pause the source). fetched_at is clock.now(). Never raises for HTTP or network failures."""
    shown = strip_secrets(url)
    req_headers = {"User-Agent": settings.user_agent,
                   "Accept": ", ".join(expect) if expect else "*/*",
                   "Accept-Encoding": "identity"}
    if conditional is not None:
        if conditional.etag:
            req_headers["If-None-Match"] = conditional.etag
        if conditional.last_modified:
            req_headers["If-Modified-Since"] = conditional.last_modified

    def failed(status: int | None, headers: Mapping[str, str], message: str) -> HttpResponse:
        return HttpResponse(url=shown, final_url=shown, status=status, headers=dict(headers), body=None,
                            fetched_at=to_utc_str(clock.now()),
                            problem=problem("SOURCE_FAILED", message, source=source_id))

    try:
        status, headers, body = transport(url, req_headers, READ_TIMEOUT_S)
    except ResponseTooLarge as e:
        return failed(None, {}, f"The response was too large and was not kept ({e}).")
    except (OSError, ValueError) as e:
        return failed(None, {}, f"The source could not be reached: {str(e)[:200]}.")
    headers = dict(headers or {})
    final = strip_secrets(header(headers, FINAL_URL_HEADER) or url)
    fetched_at = to_utc_str(clock.now())
    if status == 304:
        return HttpResponse(url=shown, final_url=final, status=304, headers=headers, body=None,
                            fetched_at=fetched_at, not_modified=True)
    if status in CHALLENGE_STATUSES:
        return failed(status, headers, f"HTTP {status}: the source refused or limited the request; not retried.")
    if not 200 <= int(status) < 300:
        return failed(status, headers, f"HTTP {status}: the source did not return the page.")
    body = body or b""
    if expect:
        ctype = (header(headers, "Content-Type") or "").split(";")[0].strip().lower()
        if not any(ctype.startswith(e.lower()) for e in expect):
            return failed(status, headers, f"Unexpected content type {ctype or 'none'!r}; expected {', '.join(expect)}.")
    if expect_prefix is not None:
        head = body.lstrip(b"\xef\xbb\xbf").lstrip()
        if not head.startswith(expect_prefix):
            return failed(status, headers, f"The body does not start with {expect_prefix!r}; not the expected format.")
    return HttpResponse(url=shown, final_url=final, status=status, headers=headers, body=body, fetched_at=fetched_at)


def outcome_of(resp: HttpResponse) -> FetchOutcome:
    """The FetchLog outcome for one response."""
    if resp.not_modified:
        return "not_modified"
    if resp.problem is None:
        return "ok"
    if resp.status is None:
        return "network_error"
    if resp.status == 429:
        return "rate_limited"
    if 200 <= resp.status < 300:
        return "bad_content"
    return "http_error"


class HostThrottle:
    """Keeps at least `min_interval_seconds` between two requests to the same host (GDELT: 5 s; feeds.json
    min_interval_seconds). sleep is injectable so tests don't wait.

    state_dir (optional): share the spacing between processes (each timer runs its own `goldpaper collect`). The last
    request time per host is kept in state_dir/throttle-<host>, under an exclusive file lock held while waiting, so
    two collectors started at once still keep the gap. Without it the spacing holds within one process only."""

    def __init__(self, clock: Clock, sleep: Callable[[float], None] | None = None, *,
                 state_dir: Path | None = None):
        self.clock = clock
        self.sleep = sleep if sleep is not None else time.sleep
        self.state_dir = Path(state_dir) if state_dir is not None else None
        self._last: dict[str, datetime] = {}

    def _now(self) -> datetime:
        """Sub-second time when the clock has it (SystemClock.precise_now): whole seconds floor both ends of a gap,
        so a gap measured in whole seconds can be up to 1 s shorter than it reads (review finding 22: GDELT got
        requests 4.4 s apart under its 5 s rule)."""
        precise = getattr(self.clock, "precise_now", None)
        return precise() if precise is not None else self.clock.now()

    def _next(self, last: datetime | None, min_interval_seconds: float) -> datetime:
        """Sleep as needed after `last` and return the moment this request counts as made."""
        now = self._now()
        if last is not None:
            gap = (now - last).total_seconds()
            if gap < min_interval_seconds:
                self.sleep(min_interval_seconds - gap)
                # The clock may be frozen in tests: count the request as made at the earliest allowed moment, so the
                # next one is spaced from it.
                now = max(self._now(), last + timedelta(seconds=min_interval_seconds))
        return now

    def wait(self, host: str, min_interval_seconds: float) -> None:
        """Block until a request to host is allowed, then record it."""
        host = host.lower()
        if self.state_dir is None:
            self._last[host] = self._next(self._last.get(host), min_interval_seconds)
            return
        self.state_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^a-z0-9.\-]", "_", host) or "_"
        with open(self.state_dir / f"throttle-{safe}", "a+", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                fh.seek(0)
                text = fh.read().strip()
                last = None
                if text:
                    try:
                        last = datetime.fromisoformat(text)
                    except ValueError:
                        last = None
                last = max(filter(None, (last, self._last.get(host))), default=None)
                now = self._next(last, min_interval_seconds)
                fh.seek(0)
                fh.truncate()
                fh.write(now.isoformat())
                fh.flush()
                self._last[host] = now
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
