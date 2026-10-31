"""robots.txt and source pausing (PHASE1 Price collectors, Guardrails): allowed; disallowed or blocked → paused and
alerted once; cached 24 h; fail closed when unreadable; a pause is cleared only by you; RFC 9309 rules."""

from __future__ import annotations

import pytest

from goldpaper.data import robots as rb

BR_FEED = "https://www.brecorder.com/feeds/latest-news"
APP_FEED, APP_ROBOTS = "https://www.app.com.pk/business/feed/", "https://www.app.com.pk/robots.txt"


def robots_fetches(fake_transport, url=None):
    return [u for u, _ in fake_transport.requests if u.endswith("/robots.txt") and url in (None, u)]


def test_allowed_feed_is_logged_and_cached_24_hours(robots, fake_transport, reader, frozen_clock, settings, registries,
                                                     writer):
    v = robots.check(BR_FEED, "src_brecorder")
    assert v.allowed and v.reason == "allowed" and v.robots_sha256.startswith("sha256:")
    logs = reader.fetch_logs(feed_id=rb.ROBOTS_FEED_ID)
    assert [(lg.outcome, lg.url) for lg in logs] == [("ok", "https://www.brecorder.com/robots.txt")]
    assert reader.state("robots", "www.brecorder.com")["status"] == "ok" and not robots.is_paused("src_brecorder")
    restarted = rb.RobotsGuard(settings=settings, registries=registries, transport=fake_transport, clock=frozen_clock,
                               store=reader, writer=writer)              # reads the cached verdict from the store
    frozen_clock.advance(hours=23)
    assert restarted.check(BR_FEED, "src_brecorder").allowed and len(robots_fetches(fake_transport)) == 1
    frozen_clock.advance(hours=1)                                       # 24 h old: fetched again
    assert restarted.check(BR_FEED, "src_brecorder").allowed and len(robots_fetches(fake_transport)) == 2


def test_disallowed_path_pauses_the_source_and_alerts_once(robots, reader, writer):
    assert not robots.check("https://www.brecorder.com/news/40446128/gold/print", "src_brecorder").allowed  # wildcard
    v = robots.check("https://www.brecorder.com/search?q=gold", "src_brecorder")
    assert (v.allowed, v.reason) == (False, "source_paused") and robots.is_paused("src_brecorder")
    alert = reader.state("alert", "source_paused:src_brecorder")
    assert alert["open"] is True and "Business Recorder is paused" in alert["text"]
    assert robots.check(BR_FEED, "src_brecorder").reason == "source_paused"
    assert reader.conn.execute("SELECT COUNT(*) FROM state WHERE kind = 'alert'").fetchone()[0] == 1
    writer.append_state("source", "src_brecorder", {"paused": False, "reason": "cleared by you"})
    assert robots.check(BR_FEED, "src_brecorder").allowed                 # only a person clears a pause


@pytest.mark.parametrize("route,allowed,paused", [
    (dict(file="robots/disallow-all.txt", headers={"Content-Type": "text/plain"}), False, True),
    (dict(status=404, body=b""), True, False),                          # no file: everything allowed
    (dict(status=403, body=b"Access Denied"), False, True),             # the site blocks us
])
def test_robots_outcomes(robots, fake_transport, route, allowed, paused):
    fake_transport.add(APP_ROBOTS, **route)
    assert robots.check(APP_FEED, "src_app").allowed is allowed and robots.is_paused("src_app") is paused


def test_unreadable_robots_fails_closed_retries_and_alerts_after_three(robots, fake_transport, reader):
    fake_transport.add(APP_ROBOTS, status=503, body=b"")
    for n in (1, 2, 3):
        robots._cache.clear()                                           # a new collector process
        v = robots.check(APP_FEED, "src_app")
        st = reader.state("robots", "www.app.com.pk")                   # counted, never used as a verdict
        assert v.reason == "robots_unreachable" and st["fails"] == n and not robots.is_paused("src_app")
        assert bool((reader.state("alert", "robots_unreachable:www.app.com.pk") or {}).get("open")) is (n == 3)
    assert len(robots_fetches(fake_transport)) == 3 and reader.fetch_logs(feed_id="robots")[-1].outcome == "http_error"
    fake_transport.routes.pop(0)
    robots._cache.clear()
    assert robots.check(APP_FEED, "src_app").allowed
    assert reader.state("alert", "robots_unreachable:www.app.com.pk")["open"] is False


def test_robots_redirects_are_followed_across_hosts_at_most_five(robots, fake_transport, reader):
    """RFC 9309 §2.3.1.2: www ↔ apex or CDN redirects of /robots.txt are followed."""
    fake_transport.add(APP_ROBOTS, status=301, headers={"Location": "https://app.com.pk/robots.txt"}, body=b"")
    fake_transport.add("https://app.com.pk/robots.txt", status=302,
                       headers={"Location": "https://cdn.example.net/app/robots.txt"}, body=b"")
    fake_transport.add("https://cdn.example.net/app/robots.txt", file="robots/disallow-all.txt",
                       headers={"Content-Type": "text/plain"})
    assert robots.check(APP_FEED, "src_app").reason == "disallowed"       # the CDN's file governs www.app.com.pk
    assert reader.state("robots", "www.app.com.pk")["final_url"] == "https://cdn.example.net/app/robots.txt"
    fake_transport.add("https://www.federalreserve.gov/robots.txt", status=301,
                       headers={"Location": "https://www.federalreserve.gov/robots.txt"}, body=b"")
    assert robots.check("https://www.federalreserve.gov/feeds/x.xml", "src_fed").reason == "robots_unreachable"
    assert len(robots_fetches(fake_transport, "https://www.federalreserve.gov/robots.txt")) == 6


def test_inactive_source_and_blocks(robots, fake_transport):
    assert robots.check("https://arynews.tv/feed/", "src_ary").reason == "source_inactive"   # retired
    assert fake_transport.requests == []
    robots.report_block("src_gdelt", "https://api.gdeltproject.org/x", 429)
    robots.report_block("src_gdelt", "https://api.gdeltproject.org/x", 503)
    assert not robots.is_paused("src_gdelt")                            # slow down or down: only logged
    robots.report_block("src_gdelt", "https://api.gdeltproject.org/x", 403)
    assert robots.is_paused("src_gdelt")


def test_every_user_agent_must_be_allowed(robots, fake_transport):
    fake_transport.add("https://sarafa.pk/robots.txt", headers={"Content-Type": "text/plain"},
                       body=b"User-agent: GoldPriceReader\nDisallow: /\n\nUser-agent: *\nAllow: /\n")
    assert robots.check("https://sarafa.pk/en/", "src_sarafa_pk").allowed                       # ours alone
    assert not robots.check("https://sarafa.pk/en/", "src_sarafa_pk", user_agents=("GoldPriceReader/1.0",)).allowed


def test_rfc_9309_rules(fixtures_dir):
    app = rb.parse_robots((fixtures_dir / "robots/app.txt").read_text())
    assert len(app["*"]) == 2                                           # the two '*' groups are merged
    assert rb.is_allowed(app, APP_FEED, "goldpaper/0.1")
    assert not rb.is_allowed(app, "https://www.app.com.pk/wp-content/uploads/wp-import-export-lite/x", "goldpaper/0.1")
    rules = rb.parse_robots("User-agent: *\nDisallow: /private\nAllow: /private/ok$\nDisallow: /*.pdf$\nDisallow:\n\n"
                            "User-agent: goldpaper\nDisallow: /feeds\n")
    ua, ours = "Mozilla/5.0 Other/1.0", "goldpaper/0.1 (research)"
    for path, ok in (("/private/a", False), ("/private/ok", True), ("/private/ok/more", False), ("/a/b.pdf", False),
                     ("/a/b.pdf?x=1", True), ("/robots.txt", True)):
        assert rb.is_allowed(rules, "https://x.example" + path, ua) is ok, path
    assert not rb.is_allowed(rules, "https://x.example/feeds/latest", ours)   # our group replaces '*'
    assert rb.is_allowed(rules, "https://x.example/private/a", ours)
    assert rb.product_tokens("Mozilla/5.0 GoldMarketReader/3.0") == ["mozilla", "goldmarketreader"]
