"""Regression tests for the review findings on the data layer: back-off after a 429 and redirects inside your tools
(13), GDELT / WordPress truncation (21), cross-host robots.txt redirects (25), opposite headlines kept apart (26) and
the WordPress footer in fingerprints (27)."""

from __future__ import annotations

import copy
import urllib.request

import pytest

from goldpaper.data.collectors import gold_api, news, prices
from goldpaper.data.collectors.base import BACKOFF_KIND, retry_after_seconds, run_collector
from goldpaper.timeutil import parse_utc

GDELT = "https://api.gdeltproject.org/api/v2/doc/doc"
WP = "https://www.app.com.pk/wp-json/wp/v2/posts"
GOLD_API = "https://api.gold-api.com/price/XAU"


def requests_to(fake_transport, prefix):
    return [u for u, _ in fake_transport.requests if u.startswith(prefix)]


# ------------------------------------------------------------------ finding 13: back off after HTTP 429

def test_retry_after_forms():
    now = parse_utc("2026-10-27T13:00:00Z")
    assert retry_after_seconds({"Retry-After": "120"}, now) == 120
    assert retry_after_seconds({"retry-after": "Tue, 27 Oct 2026 13:05:00 GMT"}, now) == 300
    assert retry_after_seconds({"Retry-After": "soon"}, now) is None and retry_after_seconds({}, now) is None
    assert retry_after_seconds({"Retry-After": "999999999"}, now) == 24 * 3600


def test_a_429_with_retry_after_pauses_that_feed_until_then(ctx, writer, reader, fake_transport, frozen_clock):
    fake_transport.add(GDELT, status=429, headers={"Retry-After": "7200"}, body=b"", match="prefix")
    r = run_collector(news.FeedCollector("feed_gdelt_gold"), ctx, writer)
    assert [f.outcome for f in r.fetch_logs] == ["rate_limited"]
    st = reader.state(BACKOFF_KIND, "feed_gdelt_gold")
    assert st["open"] and st["until"] == "2026-10-27T15:00:00Z" and st["retry_after_seconds"] == 7200
    frozen_clock.advance(hours=1)                    # the next hourly poll: skipped, no request at all
    n = len(requests_to(fake_transport, GDELT))
    r2 = run_collector(news.FeedCollector("feed_gdelt_gold"), ctx, writer)
    assert len(requests_to(fake_transport, GDELT)) == n
    assert [f.outcome for f in r2.fetch_logs] == ["rate_limited"] and r2.fetch_logs[0].http_status is None
    assert "2026-10-27T15:00:00Z" in r2.fetch_logs[0].problem.message
    fake_transport.routes.pop(0)                     # the site answers normally again
    frozen_clock.advance(hours=1)
    r3 = run_collector(news.FeedCollector("feed_gdelt_gold"), ctx, writer)
    assert [f.outcome for f in r3.fetch_logs] == ["ok"] and len(requests_to(fake_transport, GDELT)) == n + 1
    assert reader.state(BACKOFF_KIND, "feed_gdelt_gold")["open"] is False


def test_without_retry_after_the_wait_doubles(ctx, writer, reader, fake_transport, frozen_clock):
    fake_transport.add(WP, status=429, body=b"", match="prefix")
    run_collector(news.FeedCollector("feed_app_wp_tola"), ctx, writer)
    first = reader.state(BACKOFF_KIND, "feed_app_wp_tola")
    assert first["strikes"] == 1 and first["until"] == "2026-10-27T13:30:00Z"     # 2 × 15 min
    frozen_clock.set(first["until"])
    run_collector(news.FeedCollector("feed_app_wp_tola"), ctx, writer)
    second = reader.state(BACKOFF_KIND, "feed_app_wp_tola")
    assert second["strikes"] == 2 and second["until"] == "2026-10-27T14:30:00Z"   # 4 × 15 min


def test_gold_api_backs_off_too(ctx, writer, reader, fake_transport, frozen_clock):
    fake_transport.add(GOLD_API, status=429, headers={"Retry-After": "300"}, body=b"")
    run_collector(gold_api.GoldApiCollector(), ctx, writer)
    frozen_clock.advance(minutes=1)
    n = len(requests_to(fake_transport, GOLD_API))
    r = run_collector(gold_api.GoldApiCollector(), ctx, writer)
    assert len(requests_to(fake_transport, GOLD_API)) == n and r.fetch_logs[0].outcome == "rate_limited"


def test_a_tool_page_answering_429_stops_the_tool_until_the_back_off_passes(ctx, writer, reader,
                                                                              sample_live_gold_rate, frozen_clock):
    raw = copy.deepcopy(sample_live_gold_rate)
    raw["sources"]["local_pkr"].update(status="error", http_status=429,
                                       error={"code": "HTTP_ERROR", "message": "Too Many Requests"})
    calls = []
    run_collector(prices.LiveGoldRateCollector(tool=lambda: calls.append(1) or raw), ctx, writer)
    assert reader.state(BACKOFF_KIND, "feed_live_gold_rate")["open"] is True
    frozen_clock.advance(minutes=15)
    r = run_collector(prices.LiveGoldRateCollector(tool=lambda: calls.append(1) or raw), ctx, writer)
    assert calls == [1] and [f.outcome for f in r.fetch_logs] == ["rate_limited"]


# ------------------------------------------------------------------ finding 13: redirects inside your tools

def test_a_cross_host_redirect_inside_your_tool_is_not_followed_and_nothing_from_that_page_is_stored(
        ctx, writer, reader, sample_live_gold_rate):
    """The tool calls urllib's urlopen; while it runs the wrapper's guard is urllib's opener. Here the 'tool' does
    what urllib does on a 302 from pakgold to a challenge host: it asks the installed redirect handler."""
    seen = {}

    def tool():
        opener = urllib.request._opener
        guard = next(h for h in opener.handlers if isinstance(h, prices.ToolRedirectGuard))
        req = urllib.request.Request("https://www.pakgold.net/")
        seen["cross"] = guard.redirect_request(req, None, 302, "Found", {}, "https://challenge.example.net/check")
        seen["same"] = guard.redirect_request(req, None, 301, "Moved", {}, "https://www.pakgold.net/index.html")
        out = copy.deepcopy(sample_live_gold_rate)
        out["sources"]["local_pkr"].update(status="error", http_status=302,
                                           error={"code": "HTTP_ERROR", "message": "Found"})
        return out

    before = urllib.request._opener
    r = run_collector(prices.LiveGoldRateCollector(tool=tool), ctx, writer)
    assert urllib.request._opener is before                     # the previous opener is put back
    assert seen["cross"] is None and seen["same"] is not None   # cross-host refused, same host followed
    pak = [f for f in r.fetch_logs if f.source_id == "src_pakgold"][0]
    assert pak.outcome == "bad_content" and "challenge.example.net" in pak.problem.message
    assert not [o for o in r.observations if o.fetch_id == pak.fetch_id]      # no TT-bar, Rawa or dollar stored
    assert [o.name for o in r.observations] == ["gold.world.spot.usd_oz"]


# ------------------------------------------------------------------ finding 21: GDELT maxrecords, WordPress pages

class WindowedGdelt:
    """GDELT stand-in: one article every `every` seconds in [start, end], newest first, at most maxrecords."""

    def __init__(self, inner, every: int = 20, cap: int | None = None):
        self.inner, self.every, self.cap, self.windows = inner, every, cap, []

    def __call__(self, url, headers, timeout):
        import json
        from datetime import datetime, timedelta, timezone
        from urllib.parse import parse_qs, urlsplit
        if not url.startswith(GDELT):
            return self.inner(url, headers, timeout)
        q = parse_qs(urlsplit(url).query)
        a = datetime.strptime(q["startdatetime"][0], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        b = datetime.strptime(q["enddatetime"][0], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        self.windows.append((a, b))
        limit = int(q["maxrecords"][0]) if self.cap is None else self.cap
        start = int(a.timestamp()) // self.every * self.every + self.every
        times = [datetime.fromtimestamp(t, timezone.utc) for t in range(start, int(b.timestamp()) + 1, self.every)]
        times = sorted(times, reverse=True)[:limit]
        arts = [{"url": f"https://example.com/a/{int(t.timestamp())}", "title": f"(Illustrative) story {int(t.timestamp())}",
                 "seendate": t.strftime("%Y%m%dT%H%M%SZ"), "language": "English"} for t in times]
        return 200, {"Content-Type": "application/json"}, json.dumps({"articles": arts}).encode()


def test_a_full_gdelt_answer_is_split_until_nothing_is_cut(ctx, writer, reader, fake_transport, frozen_clock):
    """Review finding 21: 75 articles back for one window means older ones were dropped. The window is halved and
    re-asked until each half fits, so every article in the window is stored."""
    import dataclasses
    from goldpaper.data.collectors.news import CURSOR_KIND
    run_collector(news.FeedCollector("feed_gdelt_gold"), ctx, writer)          # 13:00: the recorded 3-item answer
    t = WindowedGdelt(fake_transport, every=60)
    c = dataclasses.replace(ctx, transport=t)
    frozen_clock.advance(hours=1)
    r = run_collector(news.FeedCollector("feed_gdelt_gold"), c, writer)        # 12:30 to 14:00: 90 items > 75
    assert [(a.strftime("%H:%M"), b.strftime("%H:%M")) for a, b in t.windows] == [
        ("12:30", "14:00"), ("12:30", "13:15"), ("13:15", "14:00")]
    assert len(r.fetch_logs) == 3 and all(f.outcome == "ok" and f.problem is None for f in r.fetch_logs)
    assert len(r.news) == 90                      # every article; the cut first answer is replaced by the halves
    assert r.fetch_logs[0].items_new == 0
    assert not (reader.state(CURSOR_KIND, "feed_gdelt_gold") or {}).get("open")


def test_when_the_request_budget_runs_out_the_rest_is_read_next_time(ctx, writer, reader, fake_transport,
                                                                       frozen_clock):
    import dataclasses
    from goldpaper.data.collectors.news import CURSOR_KIND, MAX_REQUESTS_PER_COLLECT
    t = WindowedGdelt(fake_transport, every=5)                # a busy query: 12 a minute
    c = dataclasses.replace(ctx, transport=t)
    r = run_collector(news.FeedCollector("feed_gdelt_gold"), c, writer)        # 24 h window
    assert len(r.fetch_logs) == MAX_REQUESTS_PER_COLLECT
    truncated = [f for f in r.fetch_logs if f.problem is not None and f.problem.code == "TRUNCATED"]
    cur = reader.state(CURSOR_KIND, "feed_gdelt_gold")
    assert cur["open"] and cur["since"] == "2026-10-26T13:00:00Z"
    frozen_clock.advance(hours=1)
    t.windows.clear()
    run_collector(news.FeedCollector("feed_gdelt_gold"), c, writer)
    assert t.windows[0][0].strftime("%Y-%m-%dT%H:%M:%SZ") == "2026-10-26T13:00:00Z"   # asked from the cursor again
    assert len(truncated) == 2 and "read next time" in truncated[0].problem.message


def test_wordpress_pages_are_all_read(ctx, writer, fake_transport):
    import json
    from urllib.parse import parse_qs, urlsplit
    page1 = (fake_transport.root / "news/app-wp-tola.json").read_bytes()
    posts = json.loads(page1)
    page2 = [dict(p, id=int(p["id"]) + 100000, link=p["link"] + "?p2",
                  title={"rendered": "(Illustrative) Page two " + str(n)}) for n, p in enumerate(posts)]
    fake_transport.add(WP + "?", match="prefix", headers={"Content-Type": "application/json", "X-WP-TotalPages": "2"},
                       body=page1)
    seen = []
    inner = fake_transport

    def transport(url, headers, timeout):
        if url.startswith(WP):
            seen.append(url)
            if parse_qs(urlsplit(url).query).get("page") == ["2"]:
                return 200, {"Content-Type": "application/json", "X-WP-TotalPages": "2"}, json.dumps(page2).encode()
        return inner(url, headers, timeout)

    import dataclasses
    r = run_collector(news.FeedCollector("feed_app_wp_tola"), dataclasses.replace(ctx, transport=transport), writer)
    assert len(seen) == 2 and parse_qs(urlsplit(seen[1]).query)["page"] == ["2"]
    assert "page" not in parse_qs(urlsplit(seen[0]).query)
    assert len(r.fetch_logs) == 2 and len(r.news) == len(posts) * 2


# ------------------------------------------------------------------ finding 26: opposite moves are not one story

def _item(title, at, n, url="https://www.app.com.pk/x"):
    from goldpaper.types import NewsItem
    return NewsItem(item_id=f"nws_01M5Z80K90E4M2JBPP4EF0ZK{n:02d}", source_id="src_app", feed_id="f", fixed_id=str(n),
                    version=1, fingerprint="sha256:" + "0" * 64, title=title, url=f"{url}/{n}", published_at=at,
                    modified_at=None, fetched_at=at, available_at=at, first_stored_at=at, stored_at=at)


@pytest.mark.parametrize("a, b", [
    ("Gold price increases by Rs2,500 per tola", "Gold price decreases by Rs2,500 per tola"),
    ("Gold prices in Pakistan rise as world market climbs", "Gold prices in Pakistan fall as world market climbs"),
    ("Gold price falls by Rs1,300 per tola", "Gold price falls by Rs2,500 per tola"),
    ("Gold price unchanged at Rs422,156 per tola", "Gold price rises to Rs422,156 per tola"),
])
def test_opposite_or_different_moves_are_never_one_story(a, b):
    from goldpaper.config import RULES
    from goldpaper.data.dedupe import conflicting_titles, group_stories, title_overlap
    assert conflicting_titles(a, b)
    groups = group_stories([_item(a, "2026-10-27T10:00:00Z", 1), _item(b, "2026-10-27T11:00:00Z", 2)], RULES)
    assert len(groups) == 2, (a, b, title_overlap(a, b))


def test_the_same_story_still_groups():
    from goldpaper.config import RULES
    from goldpaper.data.dedupe import conflicting_titles, group_stories
    a = "Gold price decreases by Rs1,300 per tola"
    b = "Gold price decreases by Rs1,300 per tola: APP"
    assert not conflicting_titles(a, b)
    groups = group_stories([_item(a, "2026-10-27T10:00:00Z", 1),
                            _item(b, "2026-10-27T11:00:00Z", 2, url="https://www.brecorder.com/news")], RULES)
    assert len(groups) == 1 and groups[0].also_reported_by == 1


# ------------------------------------------------------------------ finding 27: WordPress's RSS footer

def test_the_same_app_post_by_rss_and_by_rest_has_one_fingerprint(fixtures_dir, registries):
    rss_items, _ = news.parse_rss((fixtures_dir / "news/app-gold-prices.xml").read_bytes(),
                                  registries.feed("feed_app_gold_prices"))
    wp_items, _ = news.parse_wp_rest((fixtures_dir / "news/app-wp-tola.json").read_bytes(),
                                     registries.feed("feed_app_wp_tola"))
    from goldpaper.data.dedupe import fingerprint, normalise_text
    rss = next(i for i in rss_items if i.fixed_id == "1234567")
    wp = next(i for i in wp_items if i.fixed_id == "1234567")
    assert "first appeared on" in normalise_text(rss.text) and "first appeared on" not in normalise_text(wp.text)
    assert fingerprint(rss.title, rss.text) == fingerprint(wp.title, wp.text)


def test_rss_then_rest_stores_no_spurious_update(ctx, writer, reader):
    r1 = run_collector(news.FeedCollector("feed_app_gold_prices"), ctx, writer)
    r2 = run_collector(news.FeedCollector("feed_app_wp_tola"), ctx, writer)
    assert r1.fetch_logs[0].items_new >= 1
    assert r2.fetch_logs[0].items_updated == 0 and r2.fetch_logs[0].items_skipped >= 1
    assert [v.version for v in reader.news_versions("src_app", "1234567")] == [1]


# ------------------------------------------------------------------ finding 28: a replay's news window is the live one

def test_a_replay_store_uses_the_live_runs_news_windows(tmp_path):
    """Live: Sat 31 Oct decided (brief shown), Mon 2 Nov no decision (data: no session). So Tuesday's live brief asks
    for news since Saturday's cutoff. The replay store's own runs (a replay of Monday that did decide) must not
    change that."""
    from goldpaper.data import db
    from goldpaper.data.writer import LocalWriter  # noqa: F401  (the schema comes with connect_rw)
    live = db.connect_rw(tmp_path / "live.sqlite3")

    def run(conn, run_id, as_of, status, mode, session):
        conn.execute("INSERT INTO run (run_id, root_run_id, mode, kind, scheduled_for, as_of, status, attempt, "
                     "stored_at) VALUES (?,?,?,?,?,?,?,1,?)", (run_id, run_id, mode, "daily", as_of, as_of, status,
                                                                as_of))
        if session:
            conn.execute("INSERT INTO run_event (run_id, seq, ts, actor, type, prev_hash, hash, stored_at) "
                         "VALUES (?, 1, ?, 'runner', 'session_start', NULL, ?, ?)", (run_id, as_of, "h" + run_id, as_of))

    run(live, "run_sat", "2026-10-31T13:00:00Z", "decided", "live", True)
    run(live, "run_mon", "2026-11-02T13:00:00Z", "no_decision_data", "live", False)
    tue = "2026-11-03T13:00:00Z"
    live_reader = db.SqliteStoreReader(live)
    assert live_reader.last_shown_cutoff(tue) == "2026-10-31T13:00:00Z"
    replay = db.connect_rw(tmp_path / "replay.sqlite3")
    run(replay, "run_rmon", "2026-11-02T13:00:00Z", "decided", "replay", True)    # the replay store's own history
    unseeded = db.SqliteStoreReader(replay).last_shown_cutoff(tue)
    assert unseeded == "2026-11-02T13:00:00Z"                                       # what went wrong before
    copied = db.copy_live_rows(tmp_path / "live.sqlite3", replay)
    assert copied["shown_cutoff"] == 1
    r = db.SqliteStoreReader(replay)
    assert r.last_shown_cutoff(tue) == live_reader.last_shown_cutoff(tue) == "2026-10-31T13:00:00Z"
    assert r.last_shown_cutoff("2026-10-31T13:00:00Z") is None                       # strictly before the cutoff
