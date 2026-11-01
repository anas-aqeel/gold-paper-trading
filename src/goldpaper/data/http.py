"""HTTP for collectors: HTTPS only, timeouts, conditional GET, content checks, per-host spacing, no workarounds."""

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
from urllib.parse import urlsplit

from goldpaper.config import Settings
from goldpaper.contracts import problem
from goldpaper.timeutil import Clock, to_utc_str
from goldpaper.types import FetchOutcome, HttpResponse

# (url, request headers, timeout) → (status, headers, body); raises OSError on a network failure.
Transport = Callable[[str, Mapping[str, str], float], tuple[int, Mapping[str, str], bytes]]
READ_TIMEOUT_S = 20.0
MAX_BYTES = 5_000_000
BLOCK_STATUSES = (401, 403)   # the site refuses us: the source is paused


@dataclass(frozen=True, slots=True)
class Conditional:
    etag: str | None = None
    last_modified: str | None = None


class SameHostRedirects(urllib.request.HTTPRedirectHandler):
    """Follows same-host HTTPS redirects only; others are refused and recorded (fixed in feeds.json, never followed)."""

    def __init__(self) -> None:
        super().__init__()
        self.refused: list[tuple[str, str]] = []

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if new.scheme != "https" or (new.hostname or "").lower() != (old.hostname or "").lower():
            self.refused.append((req.full_url, newurl))
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class ExtractionError(ValueError):
    """A page lacks the expected, unambiguous data."""


def fetch_html(url: str, user_agent: str, max_bytes: int) -> str:
    """One page for the price page readers, through urllib's installed opener (the collector's same-host guard)."""
    req = urllib.request.Request(url, headers={"User-Agent": user_agent, "Accept": "text/html", "Accept-Language": "en",
                                               "Accept-Encoding": "identity", "Cache-Control": "no-cache",
                                               "Pragma": "no-cache"})
    with urllib.request.urlopen(req, timeout=READ_TIMEOUT_S) as r:
        if r.status != 200 or r.headers.get_content_type() != "text/html":
            raise ValueError("Unsupported response")
        if len(body := r.read(max_bytes + 1)) > max_bytes:
            raise ValueError("Oversize response")
        return body.decode(r.headers.get_content_charset() or "utf-8", "strict")


def page_error_code(e: Exception) -> str:
    """Why a page read failed, as the page readers report it."""
    if isinstance(e, urllib.error.URLError) and not isinstance(e, urllib.error.HTTPError):
        return "TIMEOUT" if isinstance(e.reason, TimeoutError) else "NETWORK_ERROR"
    return next(code for kind, code in (
        (urllib.error.HTTPError, "HTTP_ERROR"), (TimeoutError, "TIMEOUT"), (ExtractionError, "EXTRACTION_FAILED"),
        ((ValueError, UnicodeError), "INVALID_RESPONSE"), (OSError, "NETWORK_ERROR"), (Exception, "INTERNAL_ERROR"))
        if isinstance(e, kind))


def urllib_transport(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, Mapping[str, str], bytes]:
    if urlsplit(url).scheme != "https":
        raise ValueError(f"collectors fetch over HTTPS only: {url}")
    opener = urllib.request.build_opener(SameHostRedirects(),
                                         urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    try:
        resp = opener.open(urllib.request.Request(url, headers=dict(headers), method="GET"), timeout=timeout)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers.items()) if e.headers else {}, (e.read(MAX_BYTES) if e.fp else b"")
    except urllib.error.URLError as e:
        raise OSError(f"network error: {e.reason}") from e
    with resp:
        body = resp.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise OSError(f"the response was too large (over {MAX_BYTES} bytes) and was not kept")
        return resp.status, dict(resp.headers.items()), body


def header(headers: Mapping[str, str] | None, name: str) -> str | None:
    return next((v for k, v in (headers or {}).items() if k.lower() == name.lower()), None)


def get(url: str, *, settings: Settings, clock: Clock, transport: Transport, conditional: Conditional | None = None,
        expect: tuple[str, ...] = (), expect_prefix: bytes | None = None, source_id: str | None = None) -> HttpResponse:
    """One GET; 304 → not_modified. Any failure gives body None and SOURCE_FAILED; never retried, never raises."""
    req = {"User-Agent": settings.user_agent, "Accept": ", ".join(expect) or "*/*", "Accept-Encoding": "identity"}
    if conditional and conditional.etag:
        req["If-None-Match"] = conditional.etag
    if conditional and conditional.last_modified:
        req["If-Modified-Since"] = conditional.last_modified

    def answer(status, headers, body, why=None, not_modified=False) -> HttpResponse:
        return HttpResponse(status=status, headers=dict(headers), body=body,
                            fetched_at=to_utc_str(clock.now()), not_modified=not_modified,
                            problem=problem("SOURCE_FAILED", why, source=source_id) if why else None)

    try:
        status, headers, body = transport(url, req, READ_TIMEOUT_S)
    except (OSError, ValueError) as e:
        return answer(None, {}, None, f"The source could not be reached: {str(e)[:200]}.")
    headers, body = dict(headers or {}), body or b""
    ctype = (header(headers, "Content-Type") or "").split(";")[0].strip().lower()
    if status == 304:
        return answer(304, headers, None, not_modified=True)
    if not 200 <= int(status) < 300:
        return answer(status, headers, None, f"HTTP {status}: the source did not return the page; not retried.")
    if expect and not ctype.startswith(tuple(e.lower() for e in expect)):
        return answer(status, headers, None,
                      f"Unexpected content type {ctype or 'none'!r}; expected {', '.join(expect)}.")
    if expect_prefix is not None and not body.lstrip(b"\xef\xbb\xbf").lstrip().startswith(expect_prefix):
        return answer(status, headers, None, f"The body does not start with {expect_prefix!r}; wrong format.")
    return answer(status, headers, body)


def outcome_of(resp: HttpResponse) -> FetchOutcome:
    if resp.not_modified:
        return "not_modified"
    if resp.problem is None:
        return "ok"
    if resp.status is None:
        return "network_error"
    return "rate_limited" if resp.status == 429 else "bad_content" if 200 <= resp.status < 300 else "http_error"


class HostThrottle:
    """At least `min_interval_seconds` between two requests to one host across processes (a file lock per host)."""

    def __init__(self, clock: Clock, sleep: Callable[[float], None] | None = None, *, state_dir: Path):
        self.clock, self.sleep, self.state_dir = clock, sleep or time.sleep, Path(state_dir)

    def wait(self, host: str, min_interval_seconds: float) -> None:
        now_fn = getattr(self.clock, "precise_now", self.clock.now)   # whole seconds could read 4.1 s as 5 s
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with open(self.state_dir / f"throttle-{re.sub(r'[^a-z0-9.-]', '_', host.lower()) or '_'}", "a+") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.seek(0)
            text, now = fh.read().strip(), now_fn()
            last = datetime.fromisoformat(text) if text else None
            if last is not None and (gap := (now - last).total_seconds()) < min_interval_seconds:
                self.sleep(min_interval_seconds - gap)
                now = max(now_fn(), last + timedelta(seconds=min_interval_seconds))   # a frozen clock does not move
            fh.seek(0)
            fh.truncate()
            fh.write(now.isoformat())

