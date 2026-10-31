"""robots.txt and source pausing (PHASE1 Price collectors, Guardrails): allowed, disallowed → paused and alerted once,
cached 24 h, fail closed when unreachable, blocks never worked around."""

from __future__ import annotations

from goldpaper.data import robots as rb

BR_FEED = "https://www.brecorder.com/feeds/latest-news"


def robots_fetches(fake_transport):
    return [u for u, _ in fake_transport.requests if u.endswith("/robots.txt")]


def test_allowed_feed_and_fetch_log(robots, fake_transport, reader):
    v = robots.check(BR_FEED, "src_brecorder")
    assert v.allowed and v.reason == "allowed" and v.robots_sha256.startswith("sha256:")
    logs = reader.fetch_logs(feed_id=rb.ROBOTS_FEED_ID)
    assert len(logs) == 1 and logs[0].outcome == "ok" and logs[0].url == "https://www.brecorder.com/robots.txt"
    assert reader.state("robots", "www.brecorder.com")["status"] == "ok"
    assert not robots.is_paused("src_brecorder")


def test_disallowed_path_pauses_the_source_and_alerts_once(robots, reader, store):
    v = robots.check("https://www.brecorder.com/search?q=gold", "src_brecorder")
    assert not v.allowed and v.reason == "disallowed"
    assert robots.is_paused("src_brecorder")
    alerts = reader.states("alert")
    assert alerts["source_paused:src_brecorder"]["open"] is True
    assert "Business Recorder is paused" in alerts["source_paused:src_brecorder"]["text"]
    # Once paused, nothing is checked or fetched, and the alert is not repeated.
    v2 = robots.check(BR_FEED, "src_brecorder")
    assert not v2.allowed and v2.reason == "source_paused"
    rows = reader.conn.execute("SELECT COUNT(*) FROM state WHERE kind = 'alert'").fetchone()[0]
    assert rows == 1


def test_wildcard_rules_from_business_recorder(robots):
    assert not robots.check("https://www.brecorder.com/news/40446128/gold/print", "src_brecorder").allowed


def test_cached_for_24_hours_in_the_store(robots, fake_transport, frozen_clock, settings, registries, store):
    robots.check(BR_FEED, "src_brecorder")
    # A new guard (a restart) reads the cached verdict from the store: no refetch.
    again = rb.RobotsGuard(settings=settings, registries=registries, transport=fake_transport, clock=frozen_clock,
                           store=store)
    frozen_clock.advance(hours=23)
    assert again.check(BR_FEED, "src_brecorder").allowed
    assert len(robots_fetches(fake_transport)) == 1
    frozen_clock.advance(hours=1)                   # 24 h old: fetched again
    assert again.check(BR_FEED, "src_brecorder").allowed
    assert len(robots_fetches(fake_transport)) == 2


def test_disallow_all(robots, fake_transport, reader):
    fake_transport.add("https://www.pakgold.net/robots.txt", file="robots/disallow-all.txt",
                       headers={"Content-Type": "text/plain"})
    v = robots.check("https://www.pakgold.net/", "src_pakgold")
    assert not v.allowed and robots.is_paused("src_pakgold")


def test_missing_robots_allows_everything(robots, fake_transport):
    fake_transport.add("https://www.federalreserve.gov/robots.txt", status=404, body=b"")
    assert robots.check("https://www.federalreserve.gov/feeds/press_monetary.xml", "src_fed").allowed


def test_unreachable_robots_fails_closed_without_pausing(robots, fake_transport, reader):
    fake_transport.add("https://www.app.com.pk/robots.txt", status=503, body=b"")
    v = robots.check("https://www.app.com.pk/business/feed/", "src_app")
    assert not v.allowed and v.reason == "robots_unreachable"
    assert not robots.is_paused("src_app")
    st = reader.state("robots", "www.app.com.pk")                       # counted, never used as a verdict
    assert st["status"] == "unreachable" and st["fails"] == 1 and st["allowed"] is False
    assert reader.fetch_logs(feed_id="robots")[-1].outcome == "http_error"
    n = len(reader.fetch_logs(feed_id="robots"))
    robots._cache.clear()
    assert robots.check("https://www.app.com.pk/business/feed/", "src_app").reason == "robots_unreachable"
    assert len(reader.fetch_logs(feed_id="robots")) == n + 1                 # retried, not cached


def test_robots_redirected_to_another_host_is_followed(robots, fake_transport, reader):
    """Review finding 25 (RFC 9309 §2.3.1.2): www ↔ apex or CDN redirects of /robots.txt are followed, up to 5."""
    fake_transport.add("https://www.app.com.pk/robots.txt", status=301,
                       headers={"Location": "https://app.com.pk/robots.txt"}, body=b"")
    fake_transport.add("https://app.com.pk/robots.txt", status=302,
                       headers={"Location": "https://cdn.example.net/app/robots.txt"}, body=b"")
    fake_transport.add("https://cdn.example.net/app/robots.txt", file="robots/disallow-all.txt",
                       headers={"Content-Type": "text/plain"})
    v = robots.check("https://www.app.com.pk/business/feed/", "src_app")
    assert not v.allowed and v.reason == "disallowed"           # the CDN's file governs www.app.com.pk
    st = reader.state("robots", "www.app.com.pk")
    assert st["status"] == "ok" and st["final_url"] == "https://cdn.example.net/app/robots.txt"


def test_robots_redirect_loops_stop_after_five(robots, fake_transport):
    fake_transport.add("https://www.app.com.pk/robots.txt", status=301,
                       headers={"Location": "https://www.app.com.pk/robots.txt"}, body=b"")
    v = robots.check("https://www.app.com.pk/business/feed/", "src_app")
    assert not v.allowed and v.reason == "robots_unreachable"
    assert len([u for u, _ in fake_transport.requests if u == "https://www.app.com.pk/robots.txt"]) == 6


def test_three_unreadable_robots_in_a_row_open_an_alert_and_a_good_one_clears_it(robots, fake_transport, reader):
    fake_transport.add("https://www.app.com.pk/robots.txt", status=503, body=b"")
    for n in range(3):
        robots._cache.clear()
        robots.check("https://www.app.com.pk/business/feed/", "src_app")
        alert = reader.state("alert", "robots_unreachable:www.app.com.pk")
        assert bool(alert and alert["open"]) is (n == 2)
    assert "cannot be read" in alert["text"] and not robots.is_paused("src_app")
    fake_transport.routes.pop(0)
    robots._cache.clear()
    assert robots.check("https://www.app.com.pk/business/feed/", "src_app").allowed
    assert reader.state("alert", "robots_unreachable:www.app.com.pk")["open"] is False


def test_robots_403_is_a_block(robots, fake_transport):
    fake_transport.add("https://www.app.com.pk/robots.txt", status=403, body=b"Access Denied")
    v = robots.check("https://www.app.com.pk/business/feed/", "src_app")
    assert not v.allowed and robots.is_paused("src_app")


def test_inactive_source_is_refused_without_any_fetch(robots, fake_transport):
    v = robots.check("https://arynews.tv/feed/", "src_ary")               # retired: robots forbids scraping
    assert not v.allowed and v.reason == "source_inactive"
    assert fake_transport.requests == []


def test_report_block_pauses_on_401_and_403_only(robots):
    assert not robots.report_block("src_gdelt", "https://api.gdeltproject.org/x", 429)
    assert not robots.report_block("src_gdelt", "https://api.gdeltproject.org/x", 503)
    assert not robots.is_paused("src_gdelt")
    assert robots.report_block("src_gdelt", "https://api.gdeltproject.org/x?key=1", 403)
    assert robots.is_paused("src_gdelt")


def test_pause_is_cleared_only_by_a_person(robots, writer):
    robots.pause("src_gdelt", "test.")
    assert robots.is_paused("src_gdelt")
    writer.append_state("source", "src_gdelt", {"paused": False, "reason": "cleared by you", "since": None})
    assert not robots.is_paused("src_gdelt")


def test_every_user_agent_must_be_allowed(robots, fake_transport):
    fake_transport.add("https://sarafa.pk/robots.txt", headers={"Content-Type": "text/plain"},
                       body=b"User-agent: GoldPriceReader\nDisallow: /\n\nUser-agent: *\nAllow: /\n")
    assert robots.check("https://sarafa.pk/en/", "src_sarafa_pk").allowed                     # our agent alone
    assert not robots.check("https://sarafa.pk/en/", "src_sarafa_pk",
                            user_agents=("GoldPriceReader/1.0",)).allowed                     # the tool's agent


# ------------------------------------------------------------------ RFC 9309 rules

def test_parse_merges_groups_and_longest_match_wins(fixtures_dir):
    rules = rb.parse_robots((fixtures_dir / "robots/app.txt").read_text())
    assert len(rules["*"]) == 2                                  # the two '*' groups are merged
    assert rb.is_allowed(rules, "https://www.app.com.pk/business/feed/", "goldpaper/0.1")
    assert not rb.is_allowed(rules, "https://www.app.com.pk/wp-content/uploads/wp-import-export-lite/x", "goldpaper/0.1")


def test_rules_patterns():
    rules = rb.parse_robots("User-agent: *\nDisallow: /private\nAllow: /private/ok$\nDisallow: /*.pdf$\n"
                            "Disallow:\n\nUser-agent: goldpaper\nDisallow: /feeds\n")
    ua = "Mozilla/5.0 Other/1.0"
    assert not rb.is_allowed(rules, "https://x.example/private/a", ua)
    assert rb.is_allowed(rules, "https://x.example/private/ok", ua)
    assert not rb.is_allowed(rules, "https://x.example/private/ok/more", ua)
    assert not rb.is_allowed(rules, "https://x.example/a/b.pdf", ua)
    assert rb.is_allowed(rules, "https://x.example/a/b.pdf?x=1", ua)
    assert rb.is_allowed(rules, "https://x.example/robots.txt", ua)
    # A group naming our product token replaces '*' for us.
    assert not rb.is_allowed(rules, "https://x.example/feeds/latest", "goldpaper/0.1 (research)")
    assert rb.is_allowed(rules, "https://x.example/private/a", "goldpaper/0.1 (research)")


def test_product_tokens():
    assert rb.product_tokens("Mozilla/5.0 GoldMarketReader/3.0") == ["mozilla", "goldmarketreader"]
    assert rb.product_tokens("goldpaper/0.1 (personal non-commercial research; paper trading only)") == ["goldpaper"]
