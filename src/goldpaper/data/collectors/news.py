"""News collectors: RSS and Atom (conditional GET), APP's WordPress REST API, GDELT and Zeal's essay list. APP and
GDELT are asked since the last good fetch minus 30 min; an RSS feed shows only its latest items (Business Recorder's:
today's). GDELT is asked once a run; a full answer keeps its newest maxrecords. XML with a DOCTYPE or ENTITY is refused.
Business Recorder's pubDate is its last edit: stored as modified_at. A feed's own categories (the voices') tag each of
its items; its authors, when listed, are the only ones kept."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Mapping
from urllib.parse import quote, urlencode, urljoin

from goldpaper.contracts import Registries, bytes_hash, problem, registries as default_registries
from goldpaper.data import http
from goldpaper.data.collectors.base import CollectContext, Fetch, fetch, refused
from goldpaper.data.dedupe import clean_url, fingerprint, fixed_id, normalise_text, tag
from goldpaper.data.writer import article_text_ref, stage_article_text
from goldpaper.ids import new_id
from goldpaper.timeutil import parse_source_time, parse_utc, to_utc_str
from goldpaper.types import CollectResult, NewsItem, Problem, RecordId, RunMode, UtcStr

CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}encoded"
DC_DATE = "{http://purl.org/dc/elements/1.1/}date"      # ING THINK dates its items this way, not by pubDate
ATOM = "{http://www.w3.org/2005/Atom}"                   # Marc to Market's feed; Saxo's item authors
PUBDATE_IS_MODIFIED = frozenset({"src_brecorder"})
RSS_TYPES = ("application/rss+xml", "application/xml", "text/xml", "application/atom+xml")
ZEAL_ESSAY = re.compile(r'<a href="(\d{4}/\w+\.htm)">([^<]+)</a>(?:(?!<a ).){0,300}?#999999">'
                        r'(\d{1,2})\.(\d{1,2})\.(\d{2})<', re.S)
GDELT_LANGUAGES = {"english": "en", "urdu": "ur"}
CURSOR_KIND = "cursor"
MAX_REQUESTS_PER_COLLECT = 8                 # WordPress pages, each through the host throttle
_PROLOG = re.compile(rb"(?:\xef\xbb\xbf)?(?:\s+|<\?.*?\?>|<!--.*?-->)*", re.S)   # what may come before a DTD


@dataclass(frozen=True, slots=True)
class RawItem:
    fixed_id: str
    title: str
    url: str | None
    text: str | None
    published_at: UtcStr | None
    modified_at: UtcStr | None
    problems: tuple[Problem, ...] = ()
    language: str = "en"


def _failed(feed: Mapping[str, Any], message: str) -> list[Problem]:
    return [problem("SOURCE_FAILED", message, field="body", source=feed["source_id"])]


def _add(items: list[RawItem], problems: list[Problem], feed: Mapping[str, Any], ids: Mapping[str, Any], *,
         title: str, times: tuple[Problem | None, ...] = (), **raw: Any) -> None:
    try:
        fid = fixed_id(feed["item_id"], ids)
        if not title:
            raise ValueError(f"item {fid} has no title")
    except ValueError as e:
        problems.append(problem("UNKNOWN_VALUE", f"An item was skipped: {e}.", field="item", source=feed["source_id"]))
        return
    items.append(RawItem(fixed_id=fid, title=title, problems=tuple(p for p in times if p), **raw))


def parse_rss(body: bytes, feed: Mapping[str, Any]) -> tuple[list[RawItem], list[Problem]]:
    if body.startswith(b"<!", _PROLOG.match(body).end()):     # a DTD only comes before the root, never in CDATA
        return [], _failed(feed, "The feed declares a DOCTYPE or ENTITY; refused (never expanded).")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        return [], _failed(feed, f"The feed is not valid XML: {e}.")
    if root.tag == ATOM + "feed":       # (title, link, guid, text, time, author)
        entries = [(e.findtext(ATOM + "title"), next((a.get("href") for a in e.findall(ATOM + "link")
                                                      if a.get("rel", "alternate") == "alternate"), None),
                    e.findtext(ATOM + "id"), e.findtext(ATOM + "content") or e.findtext(ATOM + "summary"),
                    e.findtext(ATOM + "published") or e.findtext(ATOM + "updated"), None)
                   for e in root.findall(ATOM + "entry")]
    elif root.tag == "rss" and root.find("channel") is not None:
        entries = [(el.findtext("title"), el.findtext("link"), el.findtext("guid"),
                    el.findtext(CONTENT_NS) or el.findtext("description"),
                    el.findtext("pubDate") or el.findtext(DC_DATE), el.findtext(f"{ATOM}author/{ATOM}name"))
                   for el in root.find("channel").findall("item")]
    else:
        return [], _failed(feed, "The body is not an RSS 2.0 or Atom feed.")
    items, problems = [], []
    edited = feed["source_id"] in PUBDATE_IS_MODIFIED
    for title, link, guid, text, when, author in entries:
        if feed.get("authors") and (author or "").strip() not in feed["authors"]:
            continue
        link = (link or "").strip() or None
        ts, p = parse_source_time(when, source=feed["source_id"], field="pubDate")
        _add(items, problems, feed, {"link": link, "guid": (guid or "").strip()}, title=(title or "").strip(),
             times=(p,), url=link, text=text, published_at=None if edited else ts, modified_at=ts if edited else None)
    return items, problems


def parse_zeal(body: bytes, feed: Mapping[str, Any]) -> tuple[list[RawItem], list[Problem]]:
    """Zeal's home page (Latin-1): its latest essays' links, titles and m.d.yy dates, each stamped at noon Karachi time
    (07:00 UTC), as the macro sources' days are."""
    items, problems = [], []
    for href, title, m, d, y in ZEAL_ESSAY.findall(body.decode("latin-1")):
        url, (ts, p) = urljoin(feed["url"], href), parse_source_time(f"20{y}-{int(m):02}-{int(d):02}T07:00:00Z",
                                                                     source=feed["source_id"], field="date")
        _add(items, problems, feed, {"link": url}, title=normalise_text(title), times=(p,), url=url, text=None,
             published_at=ts, modified_at=None)
    return (items, problems) if items else ([], _failed(feed, "No dated essay was found on the page."))


def _wp_time(post: Mapping[str, Any], key: str, feed: Mapping[str, Any]) -> tuple[str | None, Problem | None]:
    """*_gmt fields are UTC by definition; the local one counts only with a zone."""
    gmt = str(post.get(f"{key}_gmt") or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", gmt):
        return parse_source_time(gmt + "Z", source=feed["source_id"], field=f"{key}_gmt")
    return parse_source_time(post.get(key), source=feed["source_id"], field=key)


def parse_wp_rest(body: bytes, feed: Mapping[str, Any]) -> tuple[list[RawItem], list[Problem]]:
    try:
        posts = json.loads(body)
    except (ValueError, UnicodeDecodeError) as e:
        return [], _failed(feed, f"The answer is not valid JSON: {str(e)[:120]}.")
    if not isinstance(posts, list):
        return [], _failed(feed, "The answer is not a list of posts.")
    items, problems = [], []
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
    try:
        doc = json.loads(body)
    except (ValueError, UnicodeDecodeError) as e:
        return [], _failed(feed, f"GDELT did not answer with JSON: {str(e)[:120]}.")
    if not isinstance(doc, Mapping):
        return [], _failed(feed, "GDELT's answer is not a JSON object.")
    items, problems = [], []
    for art in (a for a in doc.get("articles") or [] if isinstance(a, Mapping)):
        url = str(art.get("url") or "").strip()
        try:
            url = clean_url(url) if url.startswith(("https://", "http://")) else ""
        except ValueError:      # a malformed link (bad port, broken host): the item is skipped, the rest kept
            url = ""
        ts, p = parse_source_time(art.get("seendate"), source=feed["source_id"], field="seendate")
        lang = str(art.get("language") or "English").strip().lower()
        _add(items, problems, feed, {"url": url}, title=normalise_text(str(art.get("title") or "")), times=(p,),
             url=url, text=None, published_at=ts, modified_at=None,
             language=GDELT_LANGUAGES.get(lang, lang[:16] or "und"))
    return items, problems


KINDS = {  # kind: (the FetchLog's collector, content types, how the body starts, parser)
    "rss": ("rss", RSS_TYPES, b"<", parse_rss), "wp_rest": ("wp_rest", ("application/json",), b"[", parse_wp_rest),
    "gdelt_doc": ("gdelt", ("application/json",), b"{", parse_gdelt),
    "zeal_html": ("html", ("text/html",), b"<", parse_zeal)}
NEWS_FEED_KINDS = tuple(KINDS)
CONDITIONAL_KINDS = ("rss", "zeal_html")      # read whole, with the last validators; the others by time window


def to_news_item(raw: RawItem, feed: Mapping[str, Any], *, fetch_id: RecordId, fetched_at: UtcStr,
                 registries: Registries, mode: RunMode = "live") -> NewsItem:
    text, title = normalise_text(raw.text), normalise_text(raw.title)
    sha = bytes_hash(text.encode("utf-8")) if text else None
    return NewsItem(
        item_id=new_id("nws", parse_utc(fetched_at)), source_id=feed["source_id"], feed_id=feed["feed_id"],
        fixed_id=raw.fixed_id, version=1, fingerprint=fingerprint(raw.title, raw.text), title=title, url=raw.url,
        published_at=raw.published_at, modified_at=raw.modified_at, fetched_at=fetched_at, available_at=fetched_at,
        language=raw.language, text_ref=article_text_ref(sha) if sha else None, text_sha256=sha,
        categories=tuple(dict.fromkeys((*feed.get("categories", ()), *tag(title, text, registries)))),
        keywords_version=str(registries.raw["categories"]["version"]),
        fetch_id=fetch_id, mode=mode)


def feed_url(feed: Mapping[str, Any], *, since: datetime | None, now: datetime, page: int | None = None) -> str:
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
    f: Fetch
    raws: list[RawItem] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    fatal: Problem | None = None
    truncated: str | None = None

    @property
    def usable(self) -> bool:
        return self.f.resp.body is not None and self.fatal is None


class FeedCollector:
    def __init__(self, feed_id: str):
        self.feed_id = feed_id
        self.name = KINDS.get((default_registries().feed(feed_id) or {}).get("kind", ""), ("feed",))[0]
        self.pending_states: list[tuple[str, str, dict]] = []

    def collect(self, ctx: CollectContext) -> CollectResult:
        feed, rules, now = ctx.registries.feed(self.feed_id), ctx.settings.rules, ctx.clock.now()
        if feed is None or feed.get("kind") not in KINDS:
            raise ValueError(f"{self.feed_id!r} is not a news feed in feeds.json")
        kind, last = feed["kind"], ctx.store.last_good_fetch(self.feed_id)
        cursor = ctx.store.state(CURSOR_KIND, self.feed_id) or {}
        since = None
        if kind not in CONDITIONAL_KINDS:
            overlap = int(feed["params"].get("overlap_minutes") or rules.news_overlap_minutes)
            since = now - timedelta(hours=rules.first_run_news_hours) if last is None else \
                parse_utc(last.started_at) - timedelta(minutes=overlap)
            if cursor.get("open"):          # an earlier fetch left part of its window unread
                since = min(since, parse_utc(cursor["since"]))
        url = feed_url(feed, since=since, now=now)
        if no := refused(ctx, feed, self.name, [(url, feed["source_id"])]):
            return no
        interval = max(float(feed["min_interval_seconds"]),
                       float(rules.gdelt_min_interval_seconds) if kind == "gdelt_doc" else 0)
        conditional = http.Conditional(last.etag, last.last_modified) if kind in CONDITIONAL_KINDS and last else None
        reads, uncovered = (self._wp(ctx, feed, since, now, interval) if kind == "wp_rest" else
                            ([self._read(ctx, feed, url, interval, conditional)], []))
        if since is not None and uncovered and any(r.usable for r in reads):   # last-good moved: keep what it missed
            self.pending_states.append((CURSOR_KIND, self.feed_id, {"open": True, "since": to_utc_str(min(uncovered)),
                                                                    "set_at": to_utc_str(ctx.clock.now())}))
        elif since is not None and cursor.get("open") and all(r.usable for r in reads):
            self.pending_states.append((CURSOR_KIND, self.feed_id, {"open": False, "since": None,
                                                                    "set_at": to_utc_str(ctx.clock.now())}))
        return self._result(ctx, feed, reads, conditional)

    def _read(self, ctx: CollectContext, feed: Mapping[str, Any], url: str, interval: float,
              conditional: http.Conditional | None = None) -> _Read:
        kind = feed["kind"]
        _, expect, prefix, parse = KINDS[kind]
        r = _Read(fetch(self, ctx, feed, url, expect=expect, prefix=prefix, interval=interval, conditional=conditional))
        if r.f.resp.body is not None:
            r.raws, found = parse(r.f.resp.body, feed)
            r.fatal = next((p for p in found if p.field == "body"), None)
            r.problems = [p for p in found if p.field != "body"]
            if kind == "gdelt_doc" and len(r.raws) + sum(p.field == "item" for p in r.problems) >= \
                    (limit := int(feed["params"]["maxrecords"])):      # one request a run: the newest are kept
                r.truncated = f"GDELT returned its maximum of {limit} articles; older ones in this window are skipped."
        return r

    def _wp(self, ctx: CollectContext, feed: Mapping[str, Any], since: datetime, now: datetime,
            interval: float) -> tuple[list[_Read], list[datetime]]:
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

    def _result(self, ctx: CollectContext, feed: Mapping[str, Any], reads: list[_Read],
                conditional: http.Conditional | None) -> CollectResult:
        news, logs, head, problems = [], [], [], []
        for r in reads:
            resp = r.f.resp
            problems += r.problems
            kept_from = feed.get("text_days") and to_utc_str(parse_utc(resp.fetched_at)
                                                             - timedelta(days=feed["text_days"]))
            for raw in r.raws:
                problems += raw.problems
                if raw.text and not (kept_from and (raw.published_at or "") < kept_from):   # a pruned text stays out
                    stage_article_text(ctx.settings.articles_dir, normalise_text(raw.text))
                news.append(to_news_item(raw, feed, fetch_id=r.f.fetch_id, fetched_at=resp.fetched_at,
                                         registries=ctx.registries, mode=ctx.settings.mode))
            prob = r.fatal or resp.problem or (problem("TRUNCATED", r.truncated, source=feed["source_id"])
                                               if r.truncated else None)
            head += [prob] if prob else []
            old = conditional if resp.not_modified and conditional else http.Conditional()
            logs.append(r.f.log(outcome="bad_content" if r.fatal else http.outcome_of(resp), problem=prob,
                                etag=http.header(resp.headers, "ETag") or old.etag,
                                last_modified=http.header(resp.headers, "Last-Modified") or old.last_modified))
        return CollectResult(news=tuple(news), fetch_logs=tuple(logs), problems=tuple(head + problems))
