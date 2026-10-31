"""News collectors: RSS (Business Recorder, APP, Fed), APP's WordPress REST API, GDELT. Owner: builder 'data'.

PHASE1 News collector bullets:
- no web search for the model; sources are the registry feeds only (contracts/registry/feeds.json): Business Recorder,
  APP and Fed press releases every 15 min; GDELT hourly with six fixed searches, at most one request per 5 s (Q5);
- each fetch asks the site "changed since last time?" (ETag / Last-Modified); "not changed" adds only a fetch-log row;
- APP and GDELT are asked only for items since the last good fetch minus 30 min; the overlap catches late items;
- fixed id + fingerprint per item (goldpaper.data.dedupe); Business Recorder's feed date is the last-edit time, so it
  is stored as modified_at, never as published_at;
- GDELT gives title and link only, and its links are never fetched; Business Recorder's feed holds only today's items,
  so downtime past midnight is logged as a gap; a feed that is down makes news "partial", never "no news";
- article text goes to a file kept 90 days (Q6), referenced by text_ref; only hash, extracted values and fetch details
  are kept forever.
XML is parsed with xml.etree.ElementTree after refusing any DOCTYPE/ENTITY declaration (no external entities).
"""

from __future__ import annotations

import dataclasses
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Mapping
from urllib.parse import quote, urlencode, urlsplit

from goldpaper.config import RULES
from goldpaper.contracts import Registries, bytes_hash, problem, registries as default_registries
from goldpaper.data import http
from goldpaper.data.collectors.base import (CollectContext, backoff_log, backoff_until, downtime_gap, feed_active,
                                            gap_problem, note_rate_limit, refused_log, run_mode)
from goldpaper.data.dedupe import clean_url, fingerprint, fixed_id, is_old, normalise_text, tag
from goldpaper.data.writer import article_text_ref, stage_article_text
from goldpaper.ids import new_id
from goldpaper.timeutil import parse_source_time, parse_utc, to_utc_str
from goldpaper.types import CollectResult, FetchLog, NewsItem, Problem, RecordId, UtcStr

CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}encoded"
PUBDATE_IS_MODIFIED = frozenset({"src_brecorder"})
"""Sources whose RSS pubDate is the article's last-edit time (research 08), stored as modified_at."""
RSS_TYPES = ("application/rss+xml", "application/xml", "text/xml", "application/atom+xml")
JSON_TYPES = ("application/json",)
OWN_PARAMS = ("overlap_minutes",)
"""feeds.json params that are ours (the cursor overlap), never sent to the site."""
KINDS = {"rss": "rss", "wp_rest": "wp_rest", "gdelt_doc": "gdelt"}
GDELT_LANGUAGES = {"english": "en", "urdu": "ur"}
_DTD = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.I)
CURSOR_KIND = "cursor"
"""('cursor', feed_id) state: {open, since} when a fetch could not read its whole window (GDELT's maxrecords, WordPress
pages); the next fetch asks from `since` again (review finding 21)."""
MAX_REQUESTS_PER_COLLECT = 8
"""At most 8 requests per collect (each through the host throttle: GDELT 5 s apart)."""
MIN_SPLIT_WINDOW = timedelta(minutes=2)
"""A GDELT window is not split below 2 minutes (its datetimes have whole-second resolution)."""


@dataclass(frozen=True, slots=True)
class RawItem:
    """One parsed feed item before dedupe. published_at/modified_at are stored UTC strings or None (never guessed).
    language: 'en' unless the feed says otherwise (GDELT gives the article's language)."""
    fixed_id: str
    title: str
    url: str | None
    text: str | None
    published_at: UtcStr | None
    modified_at: UtcStr | None
    problems: tuple[Problem, ...] = ()
    language: str = "en"


def _body_failed(feed: Mapping[str, Any], message: str) -> Problem:
    """A problem that means the whole body was unusable (field 'body')."""
    return problem("SOURCE_FAILED", message, field="body", source=feed.get("source_id"))


def _time(text: Any, feed: Mapping[str, Any], field: str) -> tuple[str | None, list[Problem]]:
    ts, p = parse_source_time(text if text is None else str(text), source=feed.get("source_id"), field=field)
    return ts, ([p] if p is not None else [])


def parse_rss(body: bytes, feed: Mapping[str, Any]) -> tuple[list[RawItem], list[Problem]]:
    """RSS 2.0 → items. Text from content:encoded, else description. For Business Recorder, pubDate is the last-edit
    time (modified_at); for APP and the Fed, pubDate is published_at. Bad XML → ([], [SOURCE_FAILED])."""
    if _DTD.search(body or b""):
        return [], [_body_failed(feed, "The feed declares a DOCTYPE or ENTITY; refused (never expanded).")]
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        return [], [_body_failed(feed, f"The feed is not valid XML: {e}.")]
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        return [], [_body_failed(feed, "The body is not an RSS 2.0 feed.")]
    items: list[RawItem] = []
    problems: list[Problem] = []
    modified_only = feed.get("source_id") in PUBDATE_IS_MODIFIED
    for el in channel.findall("item"):
        title = (el.findtext("title") or "").strip()
        link = (el.findtext("link") or "").strip() or None
        guid = (el.findtext("guid") or "").strip()
        text = el.findtext(CONTENT_NS) or el.findtext("description")
        try:
            fid = fixed_id(feed["item_id"], {"title": title, "link": link, "guid": guid})
        except ValueError as e:
            problems.append(problem("UNKNOWN_VALUE", f"An item without a usable id was skipped: {e}.",
                                    field="item", source=feed.get("source_id")))
            continue
        if not title:
            problems.append(problem("UNKNOWN_VALUE", f"Item {fid} has no title; skipped.", field="title",
                                    source=feed.get("source_id")))
            continue
        ts, probs = _time(el.findtext("pubDate"), feed, "pubDate")
        items.append(RawItem(fixed_id=fid, title=title, url=link, text=text,
                             published_at=None if modified_only else ts, modified_at=ts if modified_only else None,
                             problems=tuple(probs)))
    return items, problems


def _wp_time(post: Mapping[str, Any], gmt_key: str, local_key: str, feed: Mapping[str, Any]
             ) -> tuple[str | None, list[Problem]]:
    """WordPress *_gmt fields are UTC by definition (their text carries no zone); the local fields only count when
    they carry a zone themselves (never guessed)."""
    gmt = post.get(gmt_key)
    if isinstance(gmt, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", gmt.strip()):
        return _time(gmt.strip() + "Z", feed, gmt_key)
    return _time(post.get(local_key), feed, local_key)


def parse_wp_rest(body: bytes, feed: Mapping[str, Any]) -> tuple[list[RawItem], list[Problem]]:
    """WordPress /wp-json/wp/v2/posts JSON → items (id, date_gmt or date with the site's zone only when given, modified,
    link, title.rendered, content.rendered)."""
    try:
        posts = json.loads(body)
    except (ValueError, UnicodeDecodeError) as e:
        return [], [_body_failed(feed, f"The answer is not valid JSON: {str(e)[:120]}.")]
    if not isinstance(posts, list):
        return [], [_body_failed(feed, "The answer is not a list of posts.")]
    items: list[RawItem] = []
    problems: list[Problem] = []
    for post in posts:
        if not isinstance(post, Mapping):
            continue
        title = normalise_text(str((post.get("title") or {}).get("rendered") or ""))
        text = (post.get("content") or {}).get("rendered")
        guid = post.get("guid")
        guid = guid.get("rendered") if isinstance(guid, Mapping) else guid
        try:
            fid = fixed_id(feed["item_id"], {"id": post.get("id"), "link": post.get("link"), "guid": guid})
        except ValueError as e:
            problems.append(problem("UNKNOWN_VALUE", f"A post without a usable id was skipped: {e}.",
                                    field="id", source=feed.get("source_id")))
            continue
        if not title:
            problems.append(problem("UNKNOWN_VALUE", f"Post {fid} has no title; skipped.", field="title",
                                    source=feed.get("source_id")))
            continue
        published, p1 = _wp_time(post, "date_gmt", "date", feed)
        modified, p2 = _wp_time(post, "modified_gmt", "modified", feed)
        items.append(RawItem(fixed_id=fid, title=title, url=post.get("link"), text=text, published_at=published,
                             modified_at=modified, problems=tuple(p1 + p2)))
    return items, problems


def parse_gdelt(body: bytes, feed: Mapping[str, Any]) -> tuple[list[RawItem], list[Problem]]:
    """GDELT DOC 2.0 artlist JSON → items with title, url (cleaned), seendate as published_at, text None."""
    try:
        doc = json.loads(body)
    except (ValueError, UnicodeDecodeError) as e:
        return [], [_body_failed(feed, f"GDELT did not answer with JSON: {str(e)[:120]}.")]
    if not isinstance(doc, Mapping):
        return [], [_body_failed(feed, "GDELT's answer is not a JSON object.")]
    items: list[RawItem] = []
    problems: list[Problem] = []
    for art in doc.get("articles") or []:
        if not isinstance(art, Mapping):
            continue
        url = str(art.get("url") or "").strip()
        title = normalise_text(str(art.get("title") or ""))
        if not url.startswith(("https://", "http://")) or not title:
            problems.append(problem("UNKNOWN_VALUE", "A GDELT result without a link or title was skipped.",
                                    field="articles", source=feed.get("source_id")))
            continue
        cleaned = clean_url(url)
        ts, probs = _time(art.get("seendate"), feed, "seendate")
        lang = str(art.get("language") or "English").strip().lower()
        items.append(RawItem(fixed_id=fixed_id("clean_url", {"url": url}), title=title, url=cleaned, text=None,
                             published_at=ts, modified_at=None, problems=tuple(probs),
                             language=GDELT_LANGUAGES.get(lang, lang[:16] or "und")))
    return items, problems


def to_news_item(raw: RawItem, feed: Mapping[str, Any], *, fetch_id: RecordId, fetched_at: UtcStr,
                 registries: Registries, late: bool = False) -> NewsItem:
    """A NewsItem (version and first_stored_at are set by the writer) with fingerprint, categories (keywords.json) and
    keywords_version.

    The stored title is the normalised title (tags and entities removed); the article text is referenced by its
    content-addressed file (text_ref, text_sha256 of the normalised text), which the collector stages with
    writer.stage_article_text. Links are kept with any secret parameters stripped; GDELT links are already clean."""
    text = normalise_text(raw.text) if raw.text else ""
    text_sha = bytes_hash(text.encode("utf-8")) if text else None
    title = normalise_text(raw.title)
    item = NewsItem(
        item_id=new_id("nws", parse_utc(fetched_at)), source_id=feed["source_id"], feed_id=feed["feed_id"],
        fixed_id=raw.fixed_id, version=1, fingerprint=fingerprint(raw.title, raw.text), title=title,
        url=http.strip_secrets(raw.url) if raw.url else None, published_at=raw.published_at,
        modified_at=raw.modified_at, fetched_at=fetched_at, available_at=fetched_at, language=raw.language,
        text_ref=article_text_ref(text_sha) if text_sha else None, text_sha256=text_sha,
        categories=tag(title, text, registries), keywords_version=str(registries.raw["keywords"]["version"]),
        late=late, fetch_id=fetch_id)
    return dataclasses.replace(item, is_old=is_old(item, RULES))   # preliminary; the writer decides at first store


# ------------------------------------------------------------------ the collector

def _since(last_good_started: str | None, now: datetime, overlap_minutes: int, first_hours: int) -> datetime:
    """Ask for items since the last good fetch minus the overlap; the first fetch asks for the last `first_hours`."""
    if last_good_started is None:
        return now - timedelta(hours=first_hours)
    return parse_utc(last_good_started) - timedelta(minutes=overlap_minutes)


def feed_url(feed: Mapping[str, Any], *, since: datetime | None, now: datetime, page: int | None = None) -> str:
    """The exact URL of one fetch: the feeds.json URL and params (ours removed), plus the cursor for wp_rest
    (modified_after, and page from 2 on) and gdelt_doc (startdatetime/enddatetime)."""
    params = {k: v for k, v in (feed.get("params") or {}).items() if k not in OWN_PARAMS}
    if feed["kind"] == "wp_rest" and since is not None:
        params["modified_after"] = to_utc_str(since)
    if feed["kind"] == "wp_rest" and page is not None and page > 1:
        params["page"] = str(page)
    if feed["kind"] == "gdelt_doc" and since is not None:
        params["startdatetime"] = since.strftime("%Y%m%d%H%M%S")
        params["enddatetime"] = now.strftime("%Y%m%d%H%M%S")
    if not params:
        return feed["url"]
    return feed["url"] + "?" + urlencode(params, quote_via=quote)


class FeedCollector:
    """One collector for one feeds.json item of kind rss, wp_rest or gdelt_doc."""

    def __init__(self, feed_id: str):
        self.feed_id = feed_id
        self.pending_states: list[tuple[str, str, dict]] = []

    @property
    def name(self) -> str:
        feed = default_registries().feed(self.feed_id) or {}
        return KINDS.get(feed.get("kind", ""), "feed")

    def collect(self, ctx: CollectContext) -> CollectResult:
        reg = ctx.registries
        feed = reg.feed(self.feed_id)
        if feed is None or feed.get("kind") not in KINDS:
            raise ValueError(f"{self.feed_id!r} is not a news feed in feeds.json")
        name = KINDS[feed["kind"]]
        if not feed_active(feed, reg):
            log = refused_log(feed=feed, url=feed.get("url"), collector=name, verdict=None, clock=ctx.clock,
                              registries=reg, outcome="source_inactive")
            return CollectResult(fetch_logs=(log,))
        rules = ctx.settings.rules
        now = ctx.clock.now()
        until = backoff_until(ctx.store, self.feed_id, now)
        if until is not None:
            log = backoff_log(feed=feed, url=feed.get("url"), collector=name, until=until, clock=ctx.clock,
                              registries=reg)
            return CollectResult(fetch_logs=(log,))
        last = ctx.store.last_good_fetch(self.feed_id)
        problems: list[Problem] = []
        late = False
        gap_prob: Problem | None = None
        gap = downtime_gap(feed, ctx.store, now)
        if gap is not None:
            # APP and GDELT can be asked back to the last good fetch (marked late); RSS feeds can't (a logged gap).
            late = feed["kind"] in ("wp_rest", "gdelt_doc")
            gap_prob = gap_problem(feed, gap[0], recoverable=late, registries=reg)
            problems.append(gap_prob)
        overlap = int((feed.get("params") or {}).get("overlap_minutes") or rules.news_overlap_minutes)
        since = None if feed["kind"] == "rss" else _since(last.started_at if last else None, now, overlap,
                                                         rules.first_run_news_hours)
        cursor = ctx.store.state(CURSOR_KIND, self.feed_id) or {}
        if since is not None and cursor.get("open") and cursor.get("since"):
            since = min(since, parse_utc(cursor["since"]))      # an earlier fetch left part of its window unread
        url = feed_url(feed, since=since, now=now)
        verdict = ctx.robots.check(url, feed["source_id"])
        if not verdict.allowed:
            log = refused_log(feed=feed, url=url, collector=name, verdict=verdict, clock=ctx.clock, registries=reg)
            return CollectResult(fetch_logs=(log,), problems=tuple(problems + ([log.problem] if log.problem else [])))
        interval = float(feed.get("min_interval_seconds") or 0)
        if feed["kind"] == "gdelt_doc":
            interval = max(interval, float(rules.gdelt_min_interval_seconds))
        conditional = None
        if feed["kind"] == "rss" and last is not None and (last.etag or last.last_modified):
            conditional = http.Conditional(etag=last.etag, last_modified=last.last_modified)

        fetches: list[_Fetch] = []
        uncovered: list[datetime] = []        # starts of windows left unread (the cursor for the next fetch)
        if feed["kind"] == "gdelt_doc":
            limit = int((feed.get("params") or {}).get("maxrecords") or 250)
            queue: list[tuple[datetime, datetime]] = [(since, now)]   # oldest first, split depth-first
            while queue:
                a, b = queue.pop(0)
                if len(fetches) >= MAX_REQUESTS_PER_COLLECT:
                    uncovered.append(a)
                    continue
                f = self._fetch(ctx, feed, feed_url(feed, since=a, now=b), interval, None)
                fetches.append(f)
                if not f.usable:
                    uncovered += [a] + [w[0] for w in queue]
                    break
                if f.count >= limit:
                    if b - a > MIN_SPLIT_WINDOW and len(fetches) + 2 <= MAX_REQUESTS_PER_COLLECT:
                        mid = a + (b - a) / 2
                        f.superseded = True       # its newest-only answer is replaced by the two halves
                        queue[:0] = [(a, mid.replace(microsecond=0)), (mid.replace(microsecond=0), b)]
                    elif b - a > MIN_SPLIT_WINDOW:
                        f.truncated = f"GDELT returned its maximum of {limit} articles for {to_utc_str(a)} to " \
                                      f"{to_utc_str(b)}; older ones in that window are read next time."
                        uncovered.append(a)
                    else:
                        f.truncated = f"GDELT returned its maximum of {limit} articles for a window of " \
                                      f"{int((b - a).total_seconds())} s; articles beyond that can't be read."
        elif feed["kind"] == "wp_rest":
            f = self._fetch(ctx, feed, url, interval, None)
            fetches.append(f)
            pages = _int(http.header(f.resp.headers or {}, "X-WP-TotalPages")) if f.usable else None
            for page in range(2, (pages or 1) + 1):
                if len(fetches) >= MAX_REQUESTS_PER_COLLECT:
                    fetches[-1].truncated = (f"WordPress has {pages} pages of posts for this window; only "
                                             f"{MAX_REQUESTS_PER_COLLECT} were read, the oldest are read next time.")
                    uncovered.append(since)
                    break
                more = self._fetch(ctx, feed, feed_url(feed, since=since, now=now, page=page), interval, None)
                fetches.append(more)
                if not more.usable:
                    uncovered.append(since)
                    break
        else:
            fetches.append(self._fetch(ctx, feed, url, interval, conditional))

        if since is not None and feed["kind"] != "rss":
            if uncovered and any(f.usable for f in fetches):   # the fetch moved last-good: keep what it missed
                self.pending_states.append((CURSOR_KIND, self.feed_id, {
                    "open": True, "since": to_utc_str(min(uncovered)), "set_at": to_utc_str(ctx.clock.now())}))
            elif cursor.get("open") and all(f.usable for f in fetches):
                self.pending_states.append((CURSOR_KIND, self.feed_id, {
                    "open": False, "since": None, "set_at": to_utc_str(ctx.clock.now())}))

        mode = run_mode(ctx.settings)
        news: list[NewsItem] = []
        logs: list[FetchLog] = []
        head_problems: list[Problem] = []
        for n, f in enumerate(fetches):
            resp = f.resp
            outcome = http.outcome_of(resp)
            prob = resp.problem
            if f.fatal is not None:
                outcome, prob = "bad_content", f.fatal
            problems += f.item_problems
            if not f.superseded:
                for raw in f.raws:
                    problems += list(raw.problems)
                    if raw.text:
                        stage_article_text(ctx.settings.articles_dir, normalise_text(raw.text))
                    item = to_news_item(raw, feed, fetch_id=f.fetch_id, fetched_at=resp.fetched_at, registries=reg,
                                        late=late)
                    news.append(dataclasses.replace(item, mode=mode))
            if f.truncated and prob is None:
                prob = problem("TRUNCATED", f.truncated, source=feed["source_id"], reg=reg)
            if prob is not None:
                head_problems.append(prob)
            etag = http.header(resp.headers or {}, "ETag")
            last_modified = http.header(resp.headers or {}, "Last-Modified")
            if resp.not_modified and f.conditional is not None:
                etag, last_modified = etag or f.conditional.etag, last_modified or f.conditional.last_modified
            logs.append(FetchLog(fetch_id=f.fetch_id, feed_id=self.feed_id, source_id=feed["source_id"],
                                 collector=name, url=http.strip_secrets(f.url), started_at=to_utc_str(f.started),
                                 finished_at=resp.fetched_at, outcome=outcome, http_status=resp.status, etag=etag,
                                 last_modified=last_modified, bytes=len(resp.body) if resp.body is not None else None,
                                 content_sha256=bytes_hash(resp.body) if resp.body is not None else None,
                                 problem=prob or (gap_prob if n == 0 else None), late=late))
        problems[:0] = head_problems
        return CollectResult(news=tuple(news), fetch_logs=tuple(logs), problems=tuple(problems))

    def _fetch(self, ctx: CollectContext, feed: Mapping[str, Any], url: str, interval: float,
               conditional: http.Conditional | None) -> "_Fetch":
        """One throttled request and its parse. Every request gets its own FetchLog (built by collect)."""
        ctx.throttle.wait(urlsplit(url).hostname or "", interval)
        started = ctx.clock.now()
        fetch_id = new_id("fch", started)
        kind = feed["kind"]
        resp = http.get(url, settings=ctx.settings, clock=ctx.clock, transport=ctx.transport, conditional=conditional,
                        expect=RSS_TYPES if kind == "rss" else JSON_TYPES,
                        expect_prefix=b"<" if kind == "rss" else (b"[" if kind == "wp_rest" else b"{"),
                        source_id=feed["source_id"])
        if resp.problem is not None:
            ctx.robots.report_block(feed["source_id"], url, resp.status)
        note_rate_limit(self.pending_states, feed, ctx.store, ctx.clock.now(), resp.status, resp.headers)
        f = _Fetch(url=url, started=started, fetch_id=fetch_id, resp=resp, conditional=conditional)
        if resp.body is not None:
            parser = {"rss": parse_rss, "wp_rest": parse_wp_rest, "gdelt_doc": parse_gdelt}[kind]
            raws, parse_problems = parser(resp.body, feed)
            fatal = [p for p in parse_problems if p.field == "body"]
            f.fatal = fatal[0] if fatal else None
            f.raws = raws
            f.item_problems = [p for p in parse_problems if p.field != "body"]
            f.count = len(raws) + sum(1 for p in parse_problems if p.field in ("articles", "item", "id", "title"))
        return f


@dataclass
class _Fetch:
    """One request of a collect: its response, parsed items, and whether it was cut short."""
    url: str
    started: datetime
    fetch_id: RecordId
    resp: Any
    conditional: http.Conditional | None = None
    raws: list = dataclasses.field(default_factory=list)
    item_problems: list = dataclasses.field(default_factory=list)
    fatal: Problem | None = None
    count: int = 0
    truncated: str | None = None
    superseded: bool = False

    @property
    def usable(self) -> bool:
        return self.resp.body is not None and self.fatal is None


def _int(text: str | None) -> int | None:
    try:
        return int(str(text).strip()) if text is not None else None
    except ValueError:
        return None
