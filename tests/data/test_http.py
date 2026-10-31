"""goldpaper.data.http: conditional GET, 304, challenge statuses, content checks, secrets, per-host spacing."""

from __future__ import annotations

import pytest

from goldpaper.data import http

BR = "https://www.brecorder.com/feeds/latest-news"
RSS = ("application/rss+xml", "application/xml", "text/xml")


def test_get_ok_sends_our_user_agent(settings, frozen_clock, fake_transport):
    r = http.get(BR, settings=settings, clock=frozen_clock, transport=fake_transport, expect=RSS, expect_prefix=b"<")
    assert r.status == 200 and r.problem is None and not r.not_modified
    assert r.body.startswith(b"<?xml") and r.fetched_at == "2026-10-27T13:00:00Z"
    url, headers = fake_transport.requests[-1]
    assert url == BR and headers["User-Agent"] == settings.user_agent
    assert "If-None-Match" not in headers and http.outcome_of(r) == "ok"


def test_conditional_get_gives_304_without_body(settings, frozen_clock, fake_transport):
    cond = http.Conditional(etag='"br-latest-1"', last_modified="Tue, 27 Oct 2026 13:41:06 GMT")
    r = http.get(BR, settings=settings, clock=frozen_clock, transport=fake_transport, conditional=cond, expect=RSS)
    assert r.not_modified and r.status == 304 and r.body is None and r.problem is None
    assert http.outcome_of(r) == "not_modified"
    _, headers = fake_transport.requests[-1]
    assert headers["If-None-Match"] == '"br-latest-1"'
    assert headers["If-Modified-Since"] == "Tue, 27 Oct 2026 13:41:06 GMT"


@pytest.mark.parametrize("status,outcome", [(403, "http_error"), (429, "rate_limited"), (503, "http_error"),
                                            (500, "http_error"), (404, "http_error")])
def test_failures_are_recorded_not_retried(settings, frozen_clock, fake_transport, status, outcome):
    fake_transport.add(BR, status=status, body=b"<html>blocked</html>")
    r = http.get(BR, settings=settings, clock=frozen_clock, transport=fake_transport, source_id="src_brecorder")
    assert r.body is None and r.problem.code == "SOURCE_FAILED" and str(status) in r.problem.message
    assert r.problem.source == "src_brecorder" and http.outcome_of(r) == outcome
    assert len(fake_transport.requests) == 1                    # never retried within the fetch


def test_network_error_never_raises(settings, frozen_clock, fake_transport):
    fake_transport.add(BR, error="timed out")
    r = http.get(BR, settings=settings, clock=frozen_clock, transport=fake_transport)
    assert r.status is None and r.body is None and "timed out" in r.problem.message
    assert http.outcome_of(r) == "network_error"


def test_too_large_is_refused(settings, frozen_clock):
    def big(url, headers, timeout):
        raise http.ResponseTooLarge("too big")
    r = http.get(BR, settings=settings, clock=frozen_clock, transport=big)
    assert r.body is None and "too large" in r.problem.message


def test_wrong_content_type_is_bad_content(settings, frozen_clock, fake_transport):
    """SBP answers a missing file with HTML and status 200 (DESIGN §1.1)."""
    fake_transport.add(BR, status=200, headers={"Content-Type": "text/html"}, body=b"<html>not found</html>")
    r = http.get(BR, settings=settings, clock=frozen_clock, transport=fake_transport, expect=RSS)
    assert r.body is None and "content type" in r.problem.message and http.outcome_of(r) == "bad_content"


def test_wrong_file_signature_is_bad_content(settings, frozen_clock, fake_transport):
    url = "https://api.gold-api.com/price/XAU"
    fake_transport.add(url, headers={"Content-Type": "application/json"}, body=b"<html>oops</html>")
    r = http.get(url, settings=settings, clock=frozen_clock, transport=fake_transport, expect=("application/json",),
                 expect_prefix=b"{")
    assert r.body is None and http.outcome_of(r) == "bad_content"
    fake_transport.add(url, headers={"Content-Type": "application/json"}, body=b"\xef\xbb\xbf  {\"price\": 1}")
    assert http.get(url, settings=settings, clock=frozen_clock, transport=fake_transport, expect=("application/json",),
                    expect_prefix=b"{").problem is None                      # BOM and spaces are fine


def test_strip_secrets():
    assert http.strip_secrets("https://x.example/p?key=abc&q=gold") == "https://x.example/p?key=***&q=gold"
    assert http.strip_secrets("https://x.example/?API_KEY=1&Token=2&sig=3") == \
        "https://x.example/?API_KEY=***&Token=***&sig=***"
    assert http.strip_secrets("https://user:pw@x.example/") == "https://user:***@x.example/"
    gdelt = "https://api.gdeltproject.org/api/v2/doc/doc?query=%22Federal%20Reserve%22&format=json"
    assert http.strip_secrets(gdelt) == gdelt                                 # untouched byte for byte
    assert http.strip_secrets("https://hc-ping.example/abc") == "https://hc-ping.example/abc"


def test_logged_url_has_no_secret(settings, frozen_clock, fake_transport):
    url = "https://api.gold-api.com/price/XAU?token=s3cret"
    fake_transport.add("https://api.gold-api.com/price/XAU", match="prefix", file="gold_api/price-XAU.json",
                       headers={"Content-Type": "application/json"})
    r = http.get(url, settings=settings, clock=frozen_clock, transport=fake_transport)
    assert "s3cret" not in r.url and "s3cret" not in r.final_url


def test_urllib_transport_refuses_plain_http():
    with pytest.raises(ValueError, match="HTTPS only"):
        http.urllib_transport("http://www.brecorder.com/feeds/latest-news", {}, 1.0)


def test_redirects_only_to_the_same_host():
    import urllib.request
    handler = http._SameHostRedirects()
    req = urllib.request.Request("https://www.brecorder.com/feeds/latest-news")
    assert handler.redirect_request(req, None, 301, "Moved", {}, "https://evil.example/feed") is None
    assert handler.redirect_request(req, None, 301, "Moved", {}, "http://www.brecorder.com/feed") is None
    same = handler.redirect_request(req, None, 301, "Moved", {}, "https://www.brecorder.com/feeds/latest")
    assert same is not None and same.full_url == "https://www.brecorder.com/feeds/latest"


def test_host_throttle_spaces_requests(frozen_clock):
    sleeps = []
    t = http.HostThrottle(frozen_clock, sleep=sleeps.append)
    t.wait("api.gdeltproject.org", 5)
    t.wait("api.gdeltproject.org", 5)          # same instant: waits 5 s
    t.wait("api.gdeltproject.org", 5)          # counted from the previous allowed moment: waits 10 s
    t.wait("www.brecorder.com", 5)             # another host: no wait
    assert sleeps == [5, 10]
    frozen_clock.advance(seconds=30)
    t.wait("API.gdeltproject.org", 5)          # long enough ago (host names are case-insensitive)
    assert sleeps == [5, 10]
    frozen_clock.advance(seconds=2)
    t.wait("api.gdeltproject.org", 5)
    assert sleeps == [5, 10, 3]


def test_host_throttle_shared_between_processes(frozen_clock, tmp_path):
    """Two throttles (two collector processes) on one state folder keep the gap between them."""
    sleeps_a, sleeps_b = [], []
    a = http.HostThrottle(frozen_clock, sleep=sleeps_a.append, state_dir=tmp_path)
    b = http.HostThrottle(frozen_clock, sleep=sleeps_b.append, state_dir=tmp_path)
    a.wait("api.gdeltproject.org", 5)
    b.wait("api.gdeltproject.org", 5)
    assert sleeps_a == [] and sleeps_b == [5]
    assert (tmp_path / "throttle-api.gdeltproject.org").read_text().startswith("2026-10-27T13:00:05")
    frozen_clock.advance(seconds=60)
    a.wait("api.gdeltproject.org", 5)
    assert sleeps_a == []


class _WallClock:
    """Whole-second now() (like SystemClock) plus the real fraction in precise_now(); sleep moves both."""

    def __init__(self, at: str):
        from goldpaper.timeutil import parse_utc
        self.t = parse_utc(at)

    def now(self):
        return self.t.replace(microsecond=0)

    def precise_now(self):
        return self.t

    def sleep(self, seconds):
        from datetime import timedelta
        self.t += timedelta(seconds=seconds)


@pytest.mark.parametrize("shared", [False, True])
def test_host_throttle_measures_real_gaps_not_whole_seconds(tmp_path, shared):
    """Review finding 22: a request at 13:00:00.9 and the next at 13:00:05.0 are 4.1 s apart, though whole seconds
    say 5. The throttle must wait the missing 0.9 s."""
    from datetime import timedelta
    clock = _WallClock("2026-10-27T13:00:00Z")
    clock.t += timedelta(seconds=0.9)
    t = http.HostThrottle(clock, sleep=clock.sleep, state_dir=tmp_path if shared else None)
    t.wait("api.gdeltproject.org", 5)
    first = clock.precise_now()
    clock.t = first.replace(microsecond=0) + timedelta(seconds=5)       # 13:00:05.0: 4.1 s later
    assert (clock.t - first).total_seconds() == pytest.approx(4.1)
    t.wait("api.gdeltproject.org", 5)
    assert (clock.precise_now() - first).total_seconds() >= 5.0 - 1e-6
