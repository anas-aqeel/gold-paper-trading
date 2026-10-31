"""News identity, fingerprints, keyword tagging and story grouping. Owner: builder 'data'.

PHASE1 News collector bullets:
- each item gets a fixed id (Business Recorder article number, APP post number, Fed item id, GDELT's cleaned link) and
  a fingerprint of title and text: known id and fingerprint → skipped; known id with a new fingerprint → stored as an
  update;
- items published 48 h or more before we first saw them are labelled "old" and listed after fresh ones;
- one story at several outlets (80%+ shared title words, within 48 h) is grouped: the earliest is shown, with "also
  reported by N";
- fixed keyword lists in the registries (contracts/registry/keywords.json) tag each item; untagged items are stored but
  left out of the brief.
Grouping is done at read time (the brief and the news reader), never stored, so it can be improved later.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from functools import lru_cache
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit, urlunsplit

from goldpaper.config import Rules
from goldpaper.contracts import Registries, content_hash
from goldpaper.timeutil import parse_utc
from goldpaper.types import NewsItem

TRACKING_PARAMS = ("fbclid", "gclid", "dclid", "msclkid", "yclid", "mc_cid", "mc_eid", "igshid", "_ga", "_gl",
                   "ocid", "cmpid", "spm", "ref_src", "s_cid", "smid", "sh")
"""Query parameters that only track the click (plus every utm_*); dropped from a link's identity."""

STOP_WORDS = frozenset("""
a an the and or but of in on at to for from by with as is are was were be been being it its this that these those
into over after before about up down out than then so per vs via amid ahead new says said will would can could has
have had not no
""".split())
"""Words ignored when comparing titles (plus 1-character tokens)."""

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
_WORD = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True, slots=True)
class StoryGroup:
    """lead: the earliest first-stored item of the story; others: the rest; also_reported_by: distinct other outlets
    (by link host, so two GDELT results from two publishers count as two)."""
    lead: NewsItem
    others: tuple[NewsItem, ...]
    also_reported_by: int


def fixed_id(item_id_rule: str, raw: Mapping[str, Any]) -> str:
    """The source's own stable id under feeds.json item_id: 'article_number' (the number in a Business Recorder
    /news/<n>/ link), 'post_id' (APP's WordPress id or ?p=<n>), 'guid' (Fed), 'clean_url' (GDELT, via clean_url).
    raw: the parsed feed item (title, link, guid, id...). Raises ValueError when no id can be formed."""
    link = str(raw.get("link") or raw.get("url") or "").strip()
    guid = str(raw.get("guid") or "").strip()
    if item_id_rule == "article_number":
        for text in (link, guid):
            m = re.search(r"/news/(\d+)(?:/|$)", text)
            if m:
                return m.group(1)
        raise ValueError(f"no article number in {link or guid!r}")
    if item_id_rule == "post_id":
        rid = raw.get("id")
        if isinstance(rid, int) and not isinstance(rid, bool) and rid > 0:
            return str(rid)
        if isinstance(rid, str) and rid.isdigit():
            return rid
        for text in (guid, link):
            m = re.search(r"[?&]p=(\d+)\b", text)
            if m:
                return m.group(1)
        raise ValueError(f"no post id in {guid or link!r}")
    if item_id_rule == "guid":
        if guid:
            return guid
        if link:
            return clean_url(link)
        raise ValueError("item has neither guid nor link")
    if item_id_rule == "clean_url":
        if not link:
            raise ValueError("item has no link")
        return clean_url(link)
    raise ValueError(f"unknown item_id rule {item_id_rule!r}")


def clean_url(url: str) -> str:
    """A canonical link: lower-case scheme and host, no fragment, no tracking parameters (utm_*, fbclid, gclid...),
    no trailing slash. GDELT links are never fetched; this is only their identity."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    port = parts.port
    if port and not ((scheme == "https" and port == 443) or (scheme == "http" and port == 80)):
        host = f"{host}:{port}"
    kept = []
    for piece in parts.query.split("&") if parts.query else []:
        name = piece.split("=", 1)[0].lower()
        if not piece or name.startswith("utm_") or name in TRACKING_PARAMS:
            continue
        kept.append(piece)
    path = parts.path.rstrip("/")
    return urlunsplit((scheme, host, path, "&".join(kept), ""))


def normalise_text(text: str) -> str:
    """NFC, HTML tags and entities removed, whitespace collapsed, stripped. Used for fingerprints only."""
    if not text:
        return ""
    s = _TAG.sub(" ", text)
    s = html.unescape(s)
    s = unicodedata.normalize("NFC", s).replace(" ", " ")
    return _WS.sub(" ", s).strip()


_WP_FOOTER = re.compile(r"\s*The post .{1,300}? (?:first )?appeared (?:first )?on .{1,120}?\.?$", re.S)
"""WordPress's RSS footer ('The post <title> first appeared on <site>.'), which its REST API leaves out."""


def fingerprint_text(text: str | None) -> str:
    """The article text as fingerprinted: normalised, without WordPress's RSS footer, so the same APP post read by
    RSS and by the REST API has one fingerprint (review finding 27: the footer made every such post a spurious
    'updated' version 2)."""
    return _WP_FOOTER.sub("", normalise_text(text or "")).strip()


def fingerprint(title: str, text: str | None) -> str:
    """contracts.content_hash({'title': normalise_text(title), 'text': fingerprint_text(text)})."""
    return content_hash({"title": normalise_text(title), "text": fingerprint_text(text)})


@lru_cache(maxsize=8)
def _keyword_patterns(items_key: tuple) -> list[tuple[str, re.Pattern]]:
    out = []
    for category, phrases in items_key:
        alts = "|".join(r"\s+".join(re.escape(w) for w in p.lower().split()) for p in phrases)
        out.append((category, re.compile(rf"(?<![a-z0-9])(?:{alts})(?![a-z0-9])")))
    return out


def tag(title: str, text: str | None, registries: Registries) -> tuple[str, ...]:
    """Categories from keywords.json: case-insensitive whole-word (or phrase) match on title and text, active lists
    only, most specific category first, no duplicates. () when nothing matches."""
    hay = (normalise_text(title) + " \n " + normalise_text(text or "")).lower()
    key = tuple((k["category"], tuple(k["any"])) for k in registries.keywords if k.get("status") == "active")
    hits: list[str] = []
    for category, pattern in _keyword_patterns(key):
        if category not in hits and pattern.search(hay):
            hits.append(category)
    order = {c: i for i, c in enumerate(hits)}
    return tuple(sorted(hits, key=lambda c: (-c.count("."), order[c])))


def _title_words(title: str) -> set[str]:
    return {w for w in _WORD.findall(normalise_text(title).lower()) if len(w) > 1 and w not in STOP_WORDS}


def title_overlap(a: str, b: str) -> float:
    """Shared title words: |A ∩ B| / max(|A|, |B|) over lower-cased word sets without stop words (0.0–1.0)."""
    wa, wb = _title_words(a), _title_words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / max(len(wa), len(wb))


_MOVES = {
    "up": re.compile(r"\b(rise|rises|rose|risen|rising|increas\w*|gain\w*|jump\w*|surg\w*|climb\w*|soar\w*|"
                     r"rall\w*|up|higher|advanc\w*)\b"),
    "down": re.compile(r"\b(fall|falls|fell|fallen|falling|decreas\w*|declin\w*|drop\w*|dip|dips|dipped|lose|loses|"
                       r"lost|plung\w*|slid\w*|slump\w*|tumbl\w*|down|lower|retreat\w*|eas(?:e|es|ed|ing))\b"),
    "flat": re.compile(r"\b(unchanged|steady|stable|flat)\b"),
}
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _moves(title: str) -> set[str]:
    low = normalise_text(title).lower()
    return {k for k, rx in _MOVES.items() if rx.search(low)}


def _numbers(title: str) -> set[str]:
    return {m.group(0).replace(",", "").rstrip(".") for m in _NUMBER.finditer(normalise_text(title))}


def conflicting_titles(a: str, b: str) -> bool:
    """Two titles that can't be one story however many words they share (review finding 26): they report different
    moves ('increases' vs 'decreases', a move vs 'unchanged'), or different amounts (each names a number the other
    doesn't). 'Gold price increases by Rs2,500 per tola' and 'Gold price decreases by Rs2,500 per tola' share 83% of
    their words."""
    ma, mb = _moves(a), _moves(b)
    if ma and mb and ma != mb:
        return True
    na, nb = _numbers(a), _numbers(b)
    return bool(na and nb and not (na <= nb or nb <= na))


def outlet(item: NewsItem) -> str:
    """Who published an item: its link's host without 'www.' (GDELT items are other publishers' articles), else its
    source id."""
    host = (urlsplit(item.url).hostname or "") if item.url else ""
    host = host.lower().removeprefix("www.")
    return host or item.source_id


def _first_seen(item: NewsItem) -> str:
    return item.first_stored_at or item.stored_at or item.fetched_at


def group_stories(items: Sequence[NewsItem], rules: Rules) -> list[StoryGroup]:
    """Group items whose titles overlap ≥ rules.story_title_overlap and whose first_stored_at are within
    rules.story_window_hours of the group's lead, unless the titles report different moves or amounts
    (conflicting_titles). Groups are ordered as the leads were in `items`.

    Items are taken earliest first, so each group's lead is its earliest item; an item joins the first group (by
    lead time) it matches, else starts its own."""
    threshold = float(Decimal(str(rules.story_title_overlap)))
    window = timedelta(hours=rules.story_window_hours)
    order = sorted(range(len(items)), key=lambda i: (_first_seen(items[i]), i))
    groups: list[list[int]] = []
    for i in order:
        t = parse_utc(_first_seen(items[i]))
        for g in groups:
            lead = items[g[0]]
            if (abs(t - parse_utc(_first_seen(lead))) <= window
                    and title_overlap(items[i].title, lead.title) >= threshold
                    and not conflicting_titles(items[i].title, lead.title)):
                g.append(i)
                break
        else:
            groups.append([i])
    groups.sort(key=lambda g: g[0])
    out = []
    for g in groups:
        lead, others = items[g[0]], tuple(items[i] for i in g[1:])
        sources = {outlet(o) for o in others} - {outlet(lead)}
        out.append(StoryGroup(lead=lead, others=others, also_reported_by=len(sources)))
    return out


def is_old(item: NewsItem, rules: Rules) -> bool:
    """published_at is 48 h or more before first_stored_at (False when published_at is unknown)."""
    if not item.published_at:
        return False
    seen = item.first_stored_at or item.fetched_at
    return parse_utc(item.published_at) <= parse_utc(seen) - timedelta(hours=rules.news_old_hours)
