"""News collectors: RSS and Atom (conditional GET), APP's WordPress REST API, GDELT, Zeal's essay list and Kitco's news
page. APP and GDELT are asked since the last good fetch minus 30 min; an RSS feed shows only its latest items (Business
Recorder's: today's). GDELT is asked once a run; a full answer keeps its newest maxrecords. XML with a DOCTYPE or ENTITY
is refused. Business Recorder's pubDate is its last edit: stored as modified_at. A feed's own categories (the voices')
tag each of its items; its authors, when listed, are the only ones kept. ING's and Kitco's new items get their text
from their own page, read once."""

from __future__ import annotations

import dataclasses
import html
import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Mapping
from urllib.parse import quote, urlencode, urljoin, urlsplit

from goldpaper.contracts import Registries, bytes_hash, problem, registries as default_registries
from goldpaper.data import http
from goldpaper.data.collectors.base import CollectContext, Fetch, fetch, refused
from goldpaper.data.collectors.live_gold_rate import DOM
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
MAX_REQUESTS_PER_COLLECT = 8                 # WordPress pages, or new items' pages, each through the host throttle
_PROLOG = re.compile(rb"(?:\xef\xbb\xbf)?(?:\s+|<\?.*?\?>|<!--.*?-->)*", re.S)   # what may come before a DTD
NEXT_DATA = re.compile(rb'<script id="__NEXT_DATA__" type="application/json"[^>]*>(.*?)</script>', re.S)
KITCO_TYPES = ("NewsArticle", "Commentary")   # Kitco's own news and opinion; the Reuters wire is left out
STOPS = (*http.BLOCK_STATUSES, 429)          # an item page answering so: paused or backing off, the rest wait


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


def next_data(body: bytes) -> dict:
    """A Next.js page's own JSON: its buildId, and in props the data its /_next/data/<buildId>/ route serves."""
    if not (m := NEXT_DATA.search(body)):
        raise ValueError("the page has no __NEXT_DATA__")
    return json.loads(m[1], parse_float=Decimal)


def next_query(props: Mapping[str, Any], key: list) -> Any:
    """The data of the page's query whose key starts with `key`."""
    for q in props["pageProps"]["dehydratedState"]["queries"]:
        if q["queryKey"][:len(key)] == key:
            return q["state"]["data"]
    raise KeyError(f"no query {key}")


def parse_kitco(body: bytes, feed: Mapping[str, Any]) -> tuple[list[RawItem], list[Problem]]:
    """Kitco's news page: its latest Kitco News articles and commentaries, titles only (each new one's text and author
    come from its article's JSON, at the page's buildId)."""
    try:
        data = next_data(body)
        if not data.get("buildId"):
            raise KeyError("buildId")
        queue = list(next_query(data["props"], ["newsLandingPage"])["queue"]["items"])
    except (ValueError, KeyError, TypeError) as e:
        return [], _failed(feed, f"The page has no Kitco news list ({type(e).__name__}: {str(e)[:120]}).")
    items, problems = [], []
    for a in (a for a in queue if isinstance(a, Mapping) and a.get("__typename") in KITCO_TYPES and a.get("urlAlias")):
        (published, p1), (modified, p2) = (parse_source_time(a.get(k), source=feed["source_id"], field=k)
                                           for k in ("createdAt", "updatedAt"))
        _add(items, problems, feed, {"id": a.get("id")}, title=normalise_text(str(a.get("title") or "")),
             times=(p1, p2), url=urljoin(feed["url"], a["urlAlias"]), text=None, published_at=published,
             modified_at=modified)
    return items, problems


def kitco_article(body: bytes) -> str | None:
    """A Kitco article's JSON: 'By <author>. ' and its text."""
    node = next_query(json.loads(body), ["nodeByUrlAlias"])["nodeByUrlAlias"]
    author, text = (node.get("author") or {}).get("name"), (node.get("bodyWithEmbeddedMedia") or {}).get("value")
    return text and (f"By {author}. " if author else "") + text


class _Page(DOM):
    """A page's tree that counts each tag's end tags."""

    def __init__(self, html: str):
        self.ends: Counter = Counter()
        super().__init__(html)

    def handle_endtag(self, tag: str) -> None:
        self.ends[tag] += 1
        super().handle_endtag(tag)


def page_text(body: bytes, rule: Mapping[str, str]) -> str:
    """A page's article body by the feed's article_body rule (a tag and class), escaped; '' when the rule finds none or
    the page leaves a tag of its kind unclosed (the block could run on into the page's menus). Scripts, templates, nav
    and footer are left out."""
    page = _Page(body.decode("utf-8", "replace"))
    blocks = page.root.find(rule["tag"], **{"class": rule["class"]})
    if not blocks or len(page.root.find(rule["tag"])) != page.ends[rule["tag"]]:
        return ""
    for n in blocks[0].walk():
        n.children = [] if n.tag in ("nav", "footer") else n.children
    return html.escape(blocks[0].text())     # normalise_text unescapes it once


KINDS = {  # kind: (the FetchLog's collector, content types, how the body starts, parser)
    "rss": ("rss", RSS_TYPES, b"<", parse_rss), "wp_rest": ("wp_rest", ("application/json",), b"[", parse_wp_rest),
    "gdelt_doc": ("gdelt", ("application/json",), b"{", parse_gdelt),
    "zeal_html": ("html", ("text/html",), b"<", parse_zeal), "kitco_next": ("kitco", ("text/html",), b"<", parse_kitco)}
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
    outcome: str | None = None          # an item page's 401/403/429: the feed read is then no good fetch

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
        if (kind == "kitco_next" or "article_body" in feed) and reads[0].usable:
            reads += self._articles(ctx, feed, reads[0], interval)
        return self._result(ctx, feed, reads, conditional)

    def _articles(self, ctx: CollectContext, feed: Mapping[str, Any], r: _Read, interval: float) -> list[_Read]:
        """Each new item's own page on the feed's host, read once (a stored item is left out: its feed text would make
        a new version; an item off the host is kept as the feed gives it, unread). A 404 or no body keeps the item as
        the feed gives it (Kitco's: title only), with its problem. A 401/403/429 (paused or backing off; the feed read
        is then no good fetch), a 5xx, no answer or MAX_REQUESTS_PER_COLLECT pages read: that item and the rest wait
        for the next collection, the feed's validators not kept."""
        new = [raw for raw in r.raws if not ctx.store.news_versions(feed["source_id"], raw.fixed_id)]
        build = feed["kind"] == "kitco_next" and next_data(r.f.resp.body)["buildId"]
        host, pages, kept = urlsplit(feed["url"]).hostname, [], []
        for n, raw in enumerate(new):
            if urlsplit(raw.url or "").hostname != host:         # never off the feed's host (DEV.md rule 12)
                kept.append(raw)
                continue
            if len(pages) < MAX_REQUESTS_PER_COLLECT:
                page, text = self._page(ctx, feed, raw, build, interval)
                pages.append(page)
                if (status := page.f.resp.status) is not None and status < 500 and status not in STOPS:
                    kept.append(dataclasses.replace(raw, text=text) if text else raw)
                    continue
                r.outcome = http.outcome_of(page.f.resp) if status in STOPS else None
            r.truncated = (f"{len(new) - n} new items wait for the next collection (at most {MAX_REQUESTS_PER_COLLECT} "
                           "article pages a collection, none after a 401, 403, 429, 5xx or no answer).")
            break
        r.raws = kept
        return pages

    def _page(self, ctx: CollectContext, feed: Mapping[str, Any], raw: RawItem, build: str | bool,
              interval: float) -> tuple[_Read, str | None]:
        """One item's page (logged as '<feed>:article', apart from its feed's coverage and validators) and its text:
        Kitco's article JSON, else the page by the feed's article_body rule."""
        path = urlsplit(raw.url).path
        url = urljoin(feed["url"], f"/_next/data/{build}{path}.json" if build else path)
        f = fetch(self, ctx, feed, url, expect=("application/json",) if build else ("text/html",),
                  prefix=b"{" if build else b"<", interval=interval)
        page = _Read(dataclasses.replace(f, feed={**feed, "feed_id": feed["feed_id"] + ":article"}))
        if f.resp.body is None:
            return page, None
        try:
            text = kitco_article(f.resp.body) if build else page_text(f.resp.body, feed["article_body"])
            why = None if text else "no article body found"
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            text, why = None, f"the page could not be read ({type(e).__name__}: {str(e)[:120]})"
        if why:
            page.fatal = problem("SOURCE_FAILED", f"{raw.url}: {why}; kept as the feed gives it.", field="item",
                                 source=feed["source_id"])
        return page, text or None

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
            keep = not r.truncated        # items left for next time: the next fetch must not answer 'not modified'
            outcome = r.outcome or ("bad_content" if r.fatal else http.outcome_of(resp))
            logs.append(r.f.log(outcome=outcome, problem=prob,
                                etag=keep and http.header(resp.headers, "ETag") or old.etag,
                                last_modified=keep and http.header(resp.headers, "Last-Modified") or old.last_modified))
        return CollectResult(news=tuple(news), fetch_logs=tuple(logs), problems=tuple(head + problems))
