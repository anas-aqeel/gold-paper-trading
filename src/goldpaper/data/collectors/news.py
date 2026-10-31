"""News collectors: RSS (Business Recorder, APP, Fed), APP's WordPress REST API and GDELT (PHASE1 News collector).

- feeds.json feeds only; each fetch asks "changed since last time?" (ETag / Last-Modified); "not changed" adds only a
  fetch-log row;
- APP and GDELT are asked for items since the last good fetch minus 30 min (the overlap catches late items); after
  downtime they are asked back to it (marked late); Business Recorder's today-only feed logs the gap instead;
- a window GDELT answers with its maximum is halved until it fits, and what is left unread (also WordPress pages past
  the request budget) is kept in a ('cursor', feed) row for the next fetch;
- Business Recorder's pubDate is its last-edit time: stored as modified_at, never published_at;
- GDELT links are never fetched; article text goes to a file kept 90 days (Q6);
- XML with a DOCTYPE or ENTITY declaration is refused (no entity expansion).
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Mapping
from urllib.parse import quote, urlencode

from goldpaper.contracts import Registries, bytes_hash, problem, registries as default_registries
from goldpaper.data import http
from goldpaper.data.collectors.base import CollectContext, Fetch, fetch, interval_seconds, refused
from goldpaper.data.dedupe import clean_url, fingerprint, fixed_id, normalise_text, tag
from goldpaper.data.writer import article_text_ref, stage_article_text
from goldpaper.ids import new_id
from goldpaper.timeutil import age_seconds, parse_source_time, parse_utc, to_utc_str
from goldpaper.types import CollectResult, FetchLog, NewsItem, Problem, RecordId, RunMode, UtcStr

CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}encoded"
PUBDATE_IS_MODIFIED = frozenset({"src_brecorder"})
RSS_TYPES = ("application/rss+xml", "application/xml", "text/xml", "application/atom+xml")
KINDS = {"rss": "rss", "wp_rest": "wp_rest", "gdelt_doc": "gdelt"}
NEWS_FEED_KINDS = tuple(KINDS)
GDELT_LANGUAGES = {"english": "en", "urdu": "ur"}
CURSOR_KIND = "cursor"
MAX_REQUESTS_PER_COLLECT = 8                 # each through the host throttle (GDELT 5 s apart)
MIN_SPLIT_WINDOW = timedelta(minutes=2)      # a GDELT window is not halved below 2 minutes
GAP_FACTOR = 2                               # a last good fetch older than 2 polling intervals means downtime
_DTD = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.I)


@dataclass(frozen=True, slots=True)
class RawItem:
    """One parsed feed item before dedupe; times are stored UTC strings or None (never guessed)."""
    fixed_id: str
    title: str
    url: str | None
    text: str | None
    published_at: UtcStr | None
    modified_at: UtcStr | None
    problems: tuple[Problem, ...] = ()
    language: str = "en"


def _failed(feed: Mapping[str, Any], message: str) -> list[Problem]:
    """The whole body was unusable (field 'body')."""
    return [problem("SOURCE_FAILED", message, field="body", source=feed["source_id"])]


def _add(items: list[RawItem], problems: list[Problem], feed: Mapping[str, Any], ids: Mapping[str, Any], *,
         title: str, times: tuple[Problem | None, ...] = (), **raw: Any) -> None:
    """Append one item, or a problem (field 'item') when it has no usable id or title."""
    try:
        fid = fixed_id(feed["item_id"], ids)
        if not title:
            raise ValueError(f"item {fid} has no title")
    except ValueError as e:
        problems.append(problem("UNKNOWN_VALUE", f"An item was skipped: {e}.", field="item", source=feed["source_id"]))
        return
    items.append(RawItem(fixed_id=fid, title=title, problems=tuple(p for p in times if p), **raw))


def parse_rss(body: bytes, feed: Mapping[str, Any]) -> tuple[list[RawItem], list[Problem]]:
    """RSS 2.0 → items; text from content:encoded, else description."""
    if _DTD.search(body):
        return [], _failed(feed, "The feed declares a DOCTYPE or ENTITY; refused (never expanded).")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        return [], _failed(feed, f"The feed is not valid XML: {e}.")
    if root.tag != "rss" or root.find("channel") is None:
        return [], _failed(feed, "The body is not an RSS 2.0 feed.")
    items: list[RawItem] = []
    problems: list[Problem] = []
    edited = feed["source_id"] in PUBDATE_IS_MODIFIED
    for el in root.find("channel").findall("item"):
        link = (el.findtext("link") or "").strip() or None
        ts, p = parse_source_time(el.findtext("pubDate"), source=feed["source_id"], field="pubDate")
        _add(items, problems, feed, {"link": link, "guid": (el.findtext("guid") or "").strip()},
             title=(el.findtext("title") or "").strip(), times=(p,), url=link,
             text=el.findtext(CONTENT_NS) or el.findtext("description"),
             published_at=None if edited else ts, modified_at=ts if edited else None)
    return items, problems


def _wp_time(post: Mapping[str, Any], key: str, feed: Mapping[str, Any]) -> tuple[str | None, Problem | None]:
    """WordPress *_gmt fields are UTC by definition (their text has no zone); the local one counts only with a zone."""
    gmt = str(post.get(f"{key}_gmt") or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", gmt):
        return parse_source_time(gmt + "Z", source=feed["source_id"], field=f"{key}_gmt")
    return parse_source_time(post.get(key), source=feed["source_id"], field=key)


def parse_wp_rest(body: bytes, feed: Mapping[str, Any]) -> tuple[list[RawItem], list[Problem]]:
    """WordPress /wp-json/wp/v2/posts JSON → items."""
    try:
        posts = json.loads(body)
    except (ValueError, UnicodeDecodeError) as e:
        return [], _failed(feed, f"The answer is not valid JSON: {str(e)[:120]}.")
    if not isinstance(posts, list):
        return [], _failed(feed, "The answer is not a list of posts.")
    items: list[RawItem] = []
    problems: list[Problem] = []
    for post in (p for p in posts if isinstance(p, Mapping)):
        guid = post.get("guid")
        (published, p1), (modified, p2) = _wp_time(post, "date", feed), _wp_time(post, "modified", feed)
        _add(items, problems, feed, {"id": post.get("id"), "link": post.get("link"),
                                     "guid": guid.get("rendered") if isinstance(guid, Mapping) else guid},
             title=normalise_text(str((post.get("title") or {}).get("rendered") or "")), times=(p1, p2),
             url=post.get("link"), text=(post.get("content") or {}).get("rendered"), published_at=published,
             modified_at=modified)
    return items, problems


def parse_gdelt(body: bytes, feed: Mapping[str, Any]) -> tuple[list[RawItem], list[Problem]]:
    """GDELT DOC 2.0 artlist JSON → items: title, cleaned link, seendate as published_at, no text."""
    try:
        doc = json.loads(body)
    except (ValueError, UnicodeDecodeError) as e:
        return [], _failed(feed, f"GDELT did not answer with JSON: {str(e)[:120]}.")
    if not isinstance(doc, Mapping):
        return [], _failed(feed, "GDELT's answer is not a JSON object.")
    items: list[RawItem] = []
    problems: list[Problem] = []
    for art in (a for a in doc.get("articles") or [] if isinstance(a, Mapping)):
        url = str(art.get("url") or "").strip()
        url = url if url.startswith(("https://", "http://")) else ""
        ts, p = parse_source_time(art.get("seendate"), source=feed["source_id"], field="seendate")
        lang = str(art.get("language") or "English").strip().lower()
        _add(items, problems, feed, {"url": url}, title=normalise_text(str(art.get("title") or "")), times=(p,),
             url=clean_url(url), text=None, published_at=ts, modified_at=None,
             language=GDELT_LANGUAGES.get(lang, lang[:16] or "und"))
    return items, problems


def to_news_item(raw: RawItem, feed: Mapping[str, Any], *, fetch_id: RecordId, fetched_at: UtcStr,
                 registries: Registries, late: bool = False, mode: RunMode = "live") -> NewsItem:
    """A NewsItem with fingerprint, categories and keywords_version; the writer sets version, first_stored_at and
    is_old. The text is referenced by its content-addressed file (text_ref, text_sha256 of the normalised text)."""
    text, title = normalise_text(raw.text), normalise_text(raw.title)
    sha = bytes_hash(text.encode("utf-8")) if text else None
    return NewsItem(
        item_id=new_id("nws", parse_utc(fetched_at)), source_id=feed["source_id"], feed_id=feed["feed_id"],
        fixed_id=raw.fixed_id, version=1, fingerprint=fingerprint(raw.title, raw.text), title=title, url=raw.url,
        published_at=raw.published_at, modified_at=raw.modified_at, fetched_at=fetched_at, available_at=fetched_at,
        language=raw.language, text_ref=article_text_ref(sha) if sha else None, text_sha256=sha,
        categories=tag(title, text, registries), keywords_version=str(registries.raw["categories"]["version"]),
        late=late, fetch_id=fetch_id, mode=mode)


def feed_url(feed: Mapping[str, Any], *, since: datetime | None, now: datetime, page: int | None = None) -> str:
    """One fetch's URL: the feeds.json URL and params (overlap_minutes is ours, never sent), plus the window for
    wp_rest (modified_after, page from 2 on) and gdelt_doc (startdatetime, enddatetime)."""
    params = {k: v for k, v in (feed.get("params") or {}).items() if k != "overlap_minutes"}
    if since is not None and feed["kind"] == "wp_rest":
        params["modified_after"] = to_utc_str(since)
    if page and page > 1:
        params["page"] = str(page)
    if since is not None and feed["kind"] == "gdelt_doc":
        params.update(startdatetime=since.strftime("%Y%m%d%H%M%S"), enddatetime=now.strftime("%Y%m%d%H%M%S"))
    return feed["url"] + ("?" + urlencode(params, quote_via=quote) if params else "")


@dataclass
class _Read:
    """One request of a collect and its parse."""
    f: Fetch
    raws: list[RawItem] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    fatal: Problem | None = None
    truncated: str | None = None
    superseded: bool = False        # a full GDELT answer replaced by its two halves

    @property
    def usable(self) -> bool:
        return self.f.resp.body is not None and self.fatal is None

    @property
    def count(self) -> int:         # entries in the answer, kept or skipped
        return len(self.raws) + sum(p.field == "item" for p in self.problems)


class FeedCollector:
    """One collector for one feeds.json feed of kind rss, wp_rest or gdelt_doc."""

    def __init__(self, feed_id: str):
        self.feed_id = feed_id
        self.name = KINDS.get((default_registries().feed(feed_id) or {}).get("kind", ""), "feed")
        self.pending_states: list[tuple[str, str, dict]] = []

    def collect(self, ctx: CollectContext) -> CollectResult:
        feed, rules, now = ctx.registries.feed(self.feed_id), ctx.settings.rules, ctx.clock.now()
        if feed is None or feed.get("kind") not in KINDS:
            raise ValueError(f"{self.feed_id!r} is not a news feed in feeds.json")
        kind, last = feed["kind"], ctx.store.last_good_fetch(self.feed_id)
        cursor = ctx.store.state(CURSOR_KIND, self.feed_id) or {}
        since = None
        if kind != "rss":
            overlap = int(feed["params"].get("overlap_minutes") or rules.news_overlap_minutes)
            since = now - timedelta(hours=rules.first_run_news_hours) if last is None else \
                parse_utc(last.started_at) - timedelta(minutes=overlap)
            if cursor.get("open"):          # an earlier fetch left part of its window unread
                since = min(since, parse_utc(cursor["since"]))
        url = feed_url(feed, since=since, now=now)
        if no := refused(ctx, feed, self.name, [(url, feed["source_id"])]):
            return no
        gap = last is not None and age_seconds(last.started_at, now) > GAP_FACTOR * interval_seconds(feed, now)
        late = gap and kind != "rss"
        gap_problem = None if not gap else problem("SOURCE_FAILED", (
            f"Catching up after downtime: asking {self.feed_id} for items since the last good fetch at "
            f"{last.started_at} (marked late)." if late else f"Gap: {self.feed_id} was not read since "
            f"{last.started_at}; what was published meanwhile can't be recovered."), source=feed["source_id"])
        interval = max(float(feed["min_interval_seconds"]),
                       float(rules.gdelt_min_interval_seconds) if kind == "gdelt_doc" else 0)
        conditional = http.Conditional(last.etag, last.last_modified) if kind == "rss" and last else None
        reads, uncovered = (self._gdelt(ctx, feed, since, now, interval) if kind == "gdelt_doc" else
                            self._wp(ctx, feed, since, now, interval) if kind == "wp_rest" else
                            ([self._read(ctx, feed, url, interval, conditional)], []))
        if since is not None and uncovered and any(r.usable for r in reads):   # last-good moved: keep what it missed
            self.pending_states.append((CURSOR_KIND, self.feed_id, {"open": True, "since": to_utc_str(min(uncovered)),
                                                                    "set_at": to_utc_str(ctx.clock.now())}))
        elif since is not None and cursor.get("open") and all(r.usable for r in reads):
            self.pending_states.append((CURSOR_KIND, self.feed_id, {"open": False, "since": None,
                                                                    "set_at": to_utc_str(ctx.clock.now())}))
        return self._result(ctx, feed, reads, late, gap_problem, conditional)

    def _read(self, ctx: CollectContext, feed: Mapping[str, Any], url: str, interval: float,
              conditional: http.Conditional | None = None) -> _Read:
        kind = feed["kind"]
        r = _Read(fetch(self, ctx, feed, url, expect=RSS_TYPES if kind == "rss" else ("application/json",),
                        prefix={"rss": b"<", "wp_rest": b"["}.get(kind, b"{"), interval=interval,
                        conditional=conditional))
        if r.f.resp.body is not None:
            r.raws, found = {"rss": parse_rss, "wp_rest": parse_wp_rest, "gdelt_doc": parse_gdelt}[kind](
                r.f.resp.body, feed)
            r.fatal = next((p for p in found if p.field == "body"), None)
            r.problems = [p for p in found if p.field != "body"]
        return r

    def _gdelt(self, ctx: CollectContext, feed: Mapping[str, Any], since: datetime, now: datetime,
               interval: float) -> tuple[list[_Read], list[datetime]]:
        """A window answered with GDELT's maximum is halved (oldest half first) until each part fits."""
        limit, reads, uncovered = int(feed["params"].get("maxrecords") or 250), [], []
        queue = [(since, now)]
        while queue:
            a, b = queue.pop(0)
            if len(reads) >= MAX_REQUESTS_PER_COLLECT:
                uncovered.append(a)
                continue
            r = self._read(ctx, feed, feed_url(feed, since=a, now=b), interval)
            reads.append(r)
            if not r.usable:
                uncovered += [a] + [w[0] for w in queue]
                break
            if r.count < limit:
                continue
            if b - a > MIN_SPLIT_WINDOW and len(reads) + 2 <= MAX_REQUESTS_PER_COLLECT:
                mid = (a + (b - a) / 2).replace(microsecond=0)
                r.superseded = True
                queue[:0] = [(a, mid), (mid, b)]
            elif b - a > MIN_SPLIT_WINDOW:
                r.truncated = (f"GDELT returned its maximum of {limit} articles for {to_utc_str(a)} to "
                               f"{to_utc_str(b)}; older ones in that window are read next time.")
                uncovered.append(a)
            else:
                r.truncated = (f"GDELT returned its maximum of {limit} articles for a window of "
                               f"{int((b - a).total_seconds())} s; articles beyond that can't be read.")
        return reads, uncovered

    def _wp(self, ctx: CollectContext, feed: Mapping[str, Any], since: datetime, now: datetime,
            interval: float) -> tuple[list[_Read], list[datetime]]:
        """Every page WordPress reports (X-WP-TotalPages), within the request budget."""
        reads = [self._read(ctx, feed, feed_url(feed, since=since, now=now), interval)]
        pages = (http.header(reads[0].f.resp.headers, "X-WP-TotalPages") or "").strip()
        for page in range(2, int(pages) + 1 if reads[0].usable and pages.isdigit() else 2):
            if len(reads) >= MAX_REQUESTS_PER_COLLECT:
                reads[-1].truncated = (f"WordPress has {pages} pages of posts for this window; only "
                                       f"{MAX_REQUESTS_PER_COLLECT} were read, the oldest are read next time.")
                return reads, [since]
            reads.append(self._read(ctx, feed, feed_url(feed, since=since, now=now, page=page), interval))
            if not reads[-1].usable:
                return reads, [since]
        return reads, []

    def _result(self, ctx: CollectContext, feed: Mapping[str, Any], reads: list[_Read], late: bool,
                gap_problem: Problem | None, conditional: http.Conditional | None) -> CollectResult:
        """The items of every read that was not superseded (texts staged), one FetchLog per read."""
        news: list[NewsItem] = []
        logs: list[FetchLog] = []
        head: list[Problem] = []
        problems = [gap_problem] if gap_problem else []
        for n, r in enumerate(reads):
            resp = r.f.resp
            problems += r.problems
            for raw in [] if r.superseded else r.raws:
                problems += raw.problems
                if raw.text:
                    stage_article_text(ctx.settings.articles_dir, normalise_text(raw.text))
                news.append(to_news_item(raw, feed, fetch_id=r.f.fetch_id, fetched_at=resp.fetched_at,
                                         registries=ctx.registries, late=late, mode=ctx.settings.mode))
            prob = r.fatal or resp.problem or (problem("TRUNCATED", r.truncated, source=feed["source_id"])
                                               if r.truncated else None)
            head += [prob] if prob else []
            old = conditional if resp.not_modified and conditional else http.Conditional()
            logs.append(r.f.log(outcome="bad_content" if r.fatal else http.outcome_of(resp),
                                problem=prob or (gap_problem if n == 0 else None), late=late,
                                etag=http.header(resp.headers, "ETag") or old.etag,
                                last_modified=http.header(resp.headers, "Last-Modified") or old.last_modified))
        return CollectResult(news=tuple(news), fetch_logs=tuple(logs), problems=tuple(head + problems))
