"""News identity (fixed ids, fingerprints), keyword tags and same-story grouping."""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from datetime import timedelta
from functools import lru_cache
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit, urlunsplit

from goldpaper.config import Rules
from goldpaper.contracts import Registries, content_hash
from goldpaper.timeutil import parse_utc
from goldpaper.types import NewsItem

TRACKING_PARAMS = ("fbclid", "gclid", "dclid", "msclkid", "yclid", "mc_cid", "mc_eid", "igshid", "_ga", "_gl",
                   "ocid", "cmpid", "spm", "ref_src", "s_cid", "smid", "sh")   # plus every utm_*
STOP_WORDS = frozenset("""a an the and or but of in on at to for from by with as is are was were be been being it its
this that these those into over after before about up down out than then so per vs via amid ahead new says said will
would can could has have had not no""".split())
_WP_FOOTER = re.compile(r"\s*The post .{1,300}? (?:first )?appeared (?:first )?on .{1,120}?\.?$", re.S)   # RSS only
_MOVES = {
    "up": re.compile(r"\b(rise|rises|rose|risen|rising|increas\w*|gain\w*|jump\w*|surg\w*|climb\w*|soar\w*|"
                     r"rall\w*|up|higher|advanc\w*)\b"),
    "down": re.compile(r"\b(fall|falls|fell|fallen|falling|decreas\w*|declin\w*|drop\w*|dip|dips|dipped|lose|loses|"
                       r"lost|plung\w*|slid\w*|slump\w*|tumbl\w*|down|lower|retreat\w*|eas(?:e|es|ed|ing))\b"),
    "flat": re.compile(r"\b(unchanged|steady|stable|flat)\b"),
}


@dataclass(frozen=True, slots=True)
class StoryGroup:
    lead: NewsItem
    others: tuple[NewsItem, ...]
    also_reported_by: int   # distinct other outlets


def fixed_id(item_id_rule: str, raw: Mapping[str, Any]) -> str:
    """The source's own stable id under the feed's item_id rule; ValueError when none can be formed."""
    link, guid = str(raw.get("link") or raw.get("url") or "").strip(), str(raw.get("guid") or "").strip()
    rid = raw.get("id")
    if item_id_rule == "article_number":
        found = [m.group(1) for t in (link, guid) if (m := re.search(r"/news/(\d+)(?:/|$)", t))]
    elif item_id_rule == "post_id":
        found = [str(rid)] if str(rid).isdigit() and not isinstance(rid, bool) and int(rid) > 0 else \
            [m.group(1) for t in (guid, link) if (m := re.search(r"[?&]p=(\d+)\b", t))]
    elif item_id_rule in ("guid", "clean_url"):
        found = [guid] if guid and item_id_rule == "guid" else [clean_url(link)] if link else []
    else:
        raise ValueError(f"unknown item_id rule {item_id_rule!r}")
    if not found:
        raise ValueError(f"no {item_id_rule} in {link or guid!r}")
    return found[0]


def clean_url(url: str) -> str:
    """Lower-case scheme and host; no default port, fragment, tracking parameters or trailing slash."""
    parts = urlsplit(url.strip())
    scheme, host, port = parts.scheme.lower(), (parts.hostname or "").lower(), parts.port
    if port and (scheme, port) not in (("https", 443), ("http", 80)):
        host = f"{host}:{port}"
    kept = [p for p in parts.query.split("&") if p and not p.split("=", 1)[0].lower().startswith("utm_")
            and p.split("=", 1)[0].lower() not in TRACKING_PARAMS]
    return urlunsplit((scheme, host, parts.path.rstrip("/"), "&".join(kept), ""))


def normalise_text(text: str | None) -> str:
    s = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", s).replace("\xa0", " ")).strip()


def fingerprint(title: str, text: str | None) -> str:
    return content_hash({"title": normalise_text(title), "text": _WP_FOOTER.sub("", normalise_text(text)).strip()})


@lru_cache(maxsize=8)
def _keyword_patterns(items_key: tuple) -> list[tuple[str, re.Pattern]]:
    return [(category, re.compile(r"(?<![a-z0-9])(?:" + "|".join(r"\s+".join(re.escape(w) for w in p.lower().split())
                                                                  for p in phrases) + r")(?![a-z0-9])"))
            for category, phrases in items_key]


def tag(title: str, text: str | None, registries: Registries) -> tuple[str, ...]:
    """Whole-word keyword matches on title and text, most specific category first."""
    hay = f"{normalise_text(title)} \n {normalise_text(text)}".lower()
    key = tuple((k["category"], tuple(k["any"])) for k in registries.keywords if k.get("status") == "active")
    hits = list(dict.fromkeys(c for c, rx in _keyword_patterns(key) if rx.search(hay)))
    return tuple(sorted(hits, key=lambda c: (-c.count("."), hits.index(c))))


def _words(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", normalise_text(title).lower()) if len(w) > 1 and w not in STOP_WORDS}


def title_overlap(a: str, b: str) -> float:
    wa, wb = _words(a), _words(b)
    return len(wa & wb) / max(len(wa), len(wb)) if wa and wb else 0.0


def conflicting_titles(a: str, b: str) -> bool:
    """Different moves, or each names a number the other doesn't."""
    ma, mb = ({k for k, rx in _MOVES.items() if rx.search(normalise_text(t).lower())} for t in (a, b))
    na, nb = ({m.replace(",", "").rstrip(".") for m in re.findall(r"\d[\d,]*(?:\.\d+)?", normalise_text(t))}
              for t in (a, b))
    return bool(ma and mb and ma != mb) or bool(na and nb and not (na <= nb or nb <= na))


def outlet(item: NewsItem) -> str:
    try:
        host = urlsplit(item.url or "").hostname or ""
    except ValueError:          # a malformed link
        host = ""
    return host.lower().removeprefix("www.") or item.source_id


def group_stories(items: Sequence[NewsItem], rules: Rules) -> list[StoryGroup]:
    """Earliest first, each item joins the first group whose lead it overlaps within the window, not conflicting."""
    threshold, window = float(rules.story_title_overlap), timedelta(hours=rules.story_window_hours)
    seen = [parse_utc(i.first_stored_at or i.stored_at or i.fetched_at) for i in items]
    groups: list[list[int]] = []
    for i in sorted(range(len(items)), key=lambda i: (seen[i], i)):
        g = next((g for g in groups if abs(seen[i] - seen[g[0]]) <= window
                  and title_overlap(items[i].title, items[g[0]].title) >= threshold
                  and not conflicting_titles(items[i].title, items[g[0]].title)), None)
        if g is None:
            groups.append(g := [])
        g.append(i)
    return [StoryGroup(lead=items[g[0]], others=tuple(items[i] for i in g[1:]),
                       also_reported_by=len({outlet(items[i]) for i in g[1:]} - {outlet(items[g[0]])}))
            for g in sorted(groups, key=lambda g: g[0])]


def is_old(item: NewsItem, rules: Rules) -> bool:
    seen = item.first_stored_at or item.fetched_at
    return bool(item.published_at) and \
        parse_utc(item.published_at) <= parse_utc(seen) - timedelta(hours=rules.news_old_hours)
