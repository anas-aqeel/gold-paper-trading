"""HTTP for collectors only: timeouts, conditional GET, content checks, per-host spacing, no workarounds.

Every function takes a ``Transport``; tests pass the ``fake_transport`` fixture (tests/conftest.py), never the network.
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
from urllib.parse import urlsplit

from goldpaper.config import Settings
from goldpaper.contracts import problem
from goldpaper.timeutil import Clock, to_utc_str
from goldpaper.types import FetchOutcome, HttpResponse

Transport = Callable[[str, Mapping[str, str], float], tuple[int, Mapping[str, str], bytes]]
"""(url, request headers, timeout seconds) → (status, response headers, body). Raises OSError on a network failure and
never follows a redirect to another host. The live one is ``urllib_transport``."""

READ_TIMEOUT_S = 20.0
MAX_BYTES = 5_000_000
BLOCK_STATUSES = (401, 403)   # the site refuses us: the robots guard pauses the source


@dataclass(frozen=True, slots=True)
class Conditional:
    """What the last good fetch of a URL returned, for "changed since last time?"."""
    etag: str | None = None
    last_modified: str | None = None


class SameHostRedirects(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to the same host over HTTPS. Any other redirect is not followed (urllib returns the 3xx
    as an error) and is recorded in ``refused``: a moved feed is fixed in feeds.json, never followed blindly."""

    def __init__(self) -> None:
        super().__init__()
        self.refused: list[tuple[str, str]] = []

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401 (urllib's signature)
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if new.scheme != "https" or (new.hostname or "").lower() != (old.hostname or "").lower():
            self.refused.append((req.full_url, newurl))
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def urllib_transport(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, Mapping[str, str], bytes]:
    """The live Transport: HTTPS only, system CA store, no cross-host redirects, at most MAX_BYTES, HTTP errors returned
    as (status, headers, body)."""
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
    """A response header by case-insensitive name."""
    return next((v for k, v in (headers or {}).items() if k.lower() == name.lower()), None)


def get(url: str, *, settings: Settings, clock: Clock, transport: Transport, conditional: Conditional | None = None,
        expect: tuple[str, ...] = (), expect_prefix: bytes | None = None, source_id: str | None = None) -> HttpResponse:
    """One GET with our user agent and the conditional headers; 304 → not_modified with no body. Any failure (network,
    non-2xx, a content type not in `expect`, a body not starting with `expect_prefix`) gives body None and problem
    SOURCE_FAILED; it is never retried here and never raises."""
    req = {"User-Agent": settings.user_agent, "Accept": ", ".join(expect) or "*/*", "Accept-Encoding": "identity"}
    if conditional and conditional.etag:
        req["If-None-Match"] = conditional.etag
    if conditional and conditional.last_modified:
        req["If-Modified-Since"] = conditional.last_modified

    def answer(status: int | None, headers: Mapping[str, str], body: bytes | None, why: str | None = None,
               not_modified: bool = False) -> HttpResponse:
        return HttpResponse(url=url, final_url=url, status=status, headers=dict(headers), body=body,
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
        return answer(status, headers, None, f"The body does not start with {expect_prefix!r}; not the expected "
                                             "format.")
    return answer(status, headers, body)


def outcome_of(resp: HttpResponse) -> FetchOutcome:
    """The FetchLog outcome of one response."""
    if resp.not_modified:
        return "not_modified"
    if resp.problem is None:
        return "ok"
    if resp.status is None:
        return "network_error"
    return "rate_limited" if resp.status == 429 else "bad_content" if 200 <= resp.status < 300 else "http_error"


class HostThrottle:
    """At least `min_interval_seconds` between two requests to one host (GDELT 5 s), across processes: each timer runs
    its own collector, so the last request time per host is kept in state_dir/throttle-<host> under an exclusive file
    lock held while waiting. sleep is injectable so tests don't wait."""

    def __init__(self, clock: Clock, sleep: Callable[[float], None] | None = None, *, state_dir: Path):
        self.clock, self.sleep, self.state_dir = clock, sleep or time.sleep, Path(state_dir)

    def _now(self) -> datetime:
        # Sub-second time where the clock has it: whole seconds can make a 4.1 s gap read as 5 s.
        return getattr(self.clock, "precise_now", self.clock.now)()

    def wait(self, host: str, min_interval_seconds: float) -> None:
        """Block until a request to host is allowed, then record it."""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^a-z0-9.\-]", "_", host.lower()) or "_"
        with open(self.state_dir / f"throttle-{safe}", "a+", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.seek(0)
            text = fh.read().strip()
            last, now = (datetime.fromisoformat(text) if text else None), self._now()
            if last is not None and (gap := (now - last).total_seconds()) < min_interval_seconds:
                self.sleep(min_interval_seconds - gap)
                # a frozen test clock does not move: the request counts as made at the earliest allowed moment
                now = max(self._now(), last + timedelta(seconds=min_interval_seconds))
            fh.seek(0)
            fh.truncate()
            fh.write(now.isoformat())
