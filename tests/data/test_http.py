"""goldpaper.data.http: conditional GET, failures recorded never retried, content checks, same-host redirects, the
per-host spacing across processes; feeds.json addresses carry no secrets."""

from __future__ import annotations

import urllib.request
from datetime import timedelta
from urllib.parse import urlsplit

import pytest

from goldpaper.data import http
from goldpaper.timeutil import parse_utc

BR = "https://www.brecorder.com/feeds/latest-news"
GOLD_API = "https://api.gold-api.com/price/XAU"
RSS = ("application/rss+xml", "application/xml", "text/xml")


def get(settings, clock, transport, url=BR, **kw):
    return http.get(url, settings=settings, clock=clock, transport=transport, **kw)


def test_get_then_not_modified(settings, frozen_clock, fake_transport):
    r = get(settings, frozen_clock, fake_transport, expect=RSS, expect_prefix=b"<")
    assert (r.status, r.problem, r.not_modified, http.outcome_of(r)) == (200, None, False, "ok")
    assert r.body.startswith(b"<?xml") and r.fetched_at == "2026-10-27T13:00:00Z"
    assert fake_transport.requests[-1][1]["User-Agent"] == settings.user_agent
    cond = http.Conditional(etag='"br-latest-1"', last_modified="Tue, 27 Oct 2026 13:41:06 GMT")
    r = get(settings, frozen_clock, fake_transport, conditional=cond, expect=RSS)
    assert r.not_modified and r.status == 304 and r.body is None and http.outcome_of(r) == "not_modified"
    sent = fake_transport.requests[-1][1]
    assert (sent["If-None-Match"], sent["If-Modified-Since"]) == (cond.etag, cond.last_modified)


@pytest.mark.parametrize("status,outcome", [(403, "http_error"), (429, "rate_limited"), (503, "http_error"),
                                            (404, "http_error")])
def test_failures_are_recorded_not_retried(settings, frozen_clock, fake_transport, status, outcome):
    fake_transport.add(BR, status=status, body=b"<html>blocked</html>")
    r = get(settings, frozen_clock, fake_transport, source_id="src_brecorder")
    assert r.body is None and r.problem.code == "SOURCE_FAILED" and str(status) in r.problem.message
    assert r.problem.source == "src_brecorder" and http.outcome_of(r) == outcome and len(fake_transport.requests) == 1


@pytest.mark.parametrize("route,kw,words,outcome", [
    (dict(error="timed out"), {}, "timed out", "network_error"),
    (dict(headers={"Content-Type": "text/html"}, body=b"<html>not found</html>"), dict(expect=RSS), "content type",
     "bad_content"),                                    # a missing file answered with HTML and status 200
    (dict(headers={"Content-Type": "application/json"}, body=b"<html>oops</html>"),
     dict(expect=("application/json",), expect_prefix=b"{"), "does not start", "bad_content"),
])
def test_bad_answers_never_raise(settings, frozen_clock, fake_transport, route, kw, words, outcome):
    fake_transport.add(BR, **route)
    r = get(settings, frozen_clock, fake_transport, **kw)
    assert r.body is None and words in r.problem.message and http.outcome_of(r) == outcome


def test_a_bom_and_spaces_before_json_are_fine(settings, frozen_clock, fake_transport):
    fake_transport.add(GOLD_API, headers={"Content-Type": "application/json"}, body=b"\xef\xbb\xbf  {\"price\": 1}")
    assert get(settings, frozen_clock, fake_transport, GOLD_API, expect=("application/json",),
               expect_prefix=b"{").problem is None


def test_https_only_and_redirects_only_to_the_same_host():
    with pytest.raises(ValueError, match="HTTPS only"):
        http.urllib_transport("http://www.brecorder.com/feeds/latest-news", {}, 1.0)
    handler, req = http.SameHostRedirects(), urllib.request.Request(BR)
    assert handler.redirect_request(req, None, 301, "Moved", {}, "https://evil.example/feed") is None
    assert handler.redirect_request(req, None, 301, "Moved", {}, "http://www.brecorder.com/feed") is None
    assert handler.redirect_request(req, None, 301, "Moved", {}, "https://www.brecorder.com/x").full_url == \
        "https://www.brecorder.com/x"
    assert [new for _, new in handler.refused] == ["https://evil.example/feed", "http://www.brecorder.com/feed"]


def test_feed_addresses_carry_no_secrets(registries):
    for feed in registries.feeds:
        if feed["url"]:
            parts = urlsplit(feed["url"])
            assert parts.scheme == "https" and not parts.username and not parts.password and not parts.query, feed


def test_host_throttle_spaces_requests_across_processes(frozen_clock, tmp_path):
    sleeps_a, sleeps_b = [], []
    a = http.HostThrottle(frozen_clock, sleep=sleeps_a.append, state_dir=tmp_path)
    b = http.HostThrottle(frozen_clock, sleep=sleeps_b.append, state_dir=tmp_path)    # another collector process
    a.wait("api.gdeltproject.org", 5)
    b.wait("api.gdeltproject.org", 5)          # same instant: waits 5 s
    a.wait("api.gdeltproject.org", 5)          # counted from the previous allowed moment: waits 10 s
    a.wait("www.brecorder.com", 5)             # another host: no wait
    assert (sleeps_a, sleeps_b) == ([10], [5])
    frozen_clock.advance(seconds=30)
    b.wait("API.gdeltproject.org", 5)          # long enough ago (host names are case-insensitive)
    frozen_clock.advance(seconds=2)
    b.wait("api.gdeltproject.org", 5)
    assert sleeps_b == [5, 3]


class _WallClock:
    """Whole-second now() (like SystemClock) plus the real fraction in precise_now(); sleep moves both."""

    def __init__(self, at: str):
        self.t = parse_utc(at) + timedelta(seconds=0.9)

    def now(self):
        return self.t.replace(microsecond=0)

    def precise_now(self):
        return self.t

    def sleep(self, seconds):
        self.t += timedelta(seconds=seconds)


def test_host_throttle_measures_real_gaps_not_whole_seconds(tmp_path):
    """A request at 13:00:00.9 and the next at 13:00:05.0 are 4.1 s apart, though whole seconds say 5."""
    clock = _WallClock("2026-10-27T13:00:00Z")
    t = http.HostThrottle(clock, sleep=clock.sleep, state_dir=tmp_path)
    t.wait("api.gdeltproject.org", 5)
    first = clock.precise_now()
    clock.t = first.replace(microsecond=0) + timedelta(seconds=5)
    t.wait("api.gdeltproject.org", 5)
    assert (clock.precise_now() - first).total_seconds() >= 5.0 - 1e-6
