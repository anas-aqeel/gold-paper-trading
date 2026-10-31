"""robots.txt and source pausing. Owner: builder 'data'.

PHASE1 bullets: Price collectors ("A wrapper checks robots.txt daily; a source that is disallowed or blocked is paused
and you're alerted; failures are logged, never guessed"), flow step 2 ("Each collector checks that the source is active
and allowed by robots.txt"), Guardrails ("robots.txt and site terms are obeyed; blocks are never worked around; nobody
is contacted").

robots.txt is fetched through goldpaper.data.http with our user agent. The verdict per host is cached for 24 h in the
store (a fetch-log row of the robots fetch plus a ('robots', host) state row holding the file), so a restart does not
refetch. Your two price tools fetch their own pages with their own user agents: their robots check is done here,
before the tool runs, for our user agent AND the tool's (``check(..., user_agents=...)``).

Rules are read as RFC 9309 says: groups for the same agent are merged; the most specific matching agent's group
applies, else '*'; the longest matching path wins and Allow wins a tie; '*' and '$' work in paths. (Python's
urllib.robotparser does none of these, so it is not used.)

What happens on each outcome:
- robots.txt 2xx → its rules; 404/410 (no file) → everything allowed;
- 401/403 → the site blocks us: the source is paused and you're alerted;
- a redirect (also to another host) is followed, at most 5 times, HTTPS only (RFC 9309 §2.3.1.2);
- any other failure (5xx, timeout) → not allowed this time (fail closed), never used as a verdict, not paused (retried
  next fetch); 3 in a row for a host open an alert;
- a URL disallowed for any of the user agents → the source is paused and you're alerted (once);
- a paused source stays paused until you clear it (a ('source', id) row with paused false): never automatically.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Sequence
from urllib.parse import unquote, urljoin, urlsplit

from goldpaper.config import Settings
from goldpaper.contracts import Registries, bytes_hash, problem
from goldpaper.data import http
from goldpaper.data.http import Transport
from goldpaper.ids import new_id
from goldpaper.timeutil import Clock, parse_utc, to_utc_str
from goldpaper.types import FetchLog, UtcStr

ROBOTS_MAX_AGE_HOURS = 24
ROBOTS_MAX_BYTES = 512 * 1024          # RFC 9309: crawlers may ignore rules beyond 500 KiB
ROBOTS_FEED_ID = "robots"              # FetchLog.feed_id of robots.txt fetches
ROBOTS_MAX_REDIRECTS = 5               # RFC 9309 §2.3.1.2: follow at least five redirects, across hosts too
ROBOTS_UNREACHABLE_ALERT = 3           # consecutive unreadable robots.txt results for a host before you're alerted
REDIRECT_STATUSES = (301, 302, 303, 307, 308)


@dataclass(frozen=True, slots=True)
class RobotsVerdict:
    """allowed: may this exact URL be fetched now. reason: 'allowed', 'disallowed', 'robots_unreachable' (fail closed:
    not allowed), 'source_paused' or 'source_inactive'. robots_sha256 pins the robots.txt the verdict came from."""
    url: str
    allowed: bool
    reason: str
    checked_at: UtcStr
    robots_sha256: str | None = None


# ------------------------------------------------------------------ RFC 9309 parsing and matching

@dataclass
class _Group:
    agents: list[str] = field(default_factory=list)
    rules: list[tuple[bool, str]] = field(default_factory=list)   # (allow, path pattern)


def parse_robots(text: str) -> dict[str, list[tuple[bool, str]]]:
    """robots.txt → {user-agent token (lower case): [(allow, pattern), ...]}, groups for the same agent merged."""
    groups: list[_Group] = []
    current: _Group | None = None
    in_agents = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (x.strip() for x in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if current is None or not in_agents:
                current = _Group()
                groups.append(current)
            current.agents.append(value.lower())
            in_agents = True
        elif key in ("allow", "disallow"):
            in_agents = False
            if current is None:
                continue
            if value == "" and key == "disallow":
                continue                          # "Disallow:" with no path allows everything
            current.rules.append((key == "allow", value))
        # other lines (sitemap, crawl-delay, ...) neither end nor start a group
    merged: dict[str, list[tuple[bool, str]]] = {}
    for g in groups:
        for a in g.agents:
            merged.setdefault(a, []).extend(g.rules)
    return merged


def _pattern_regex(pattern: str) -> re.Pattern:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    rx = "".join(".*" if ch == "*" else re.escape(ch) for ch in _norm(body))
    return re.compile(rx + ("$" if anchored else ""))


def _norm(path: str) -> str:
    """Percent-decoding for comparison (except an encoded '/'), so '/a%20b' and '/a b' match alike."""
    return unquote(path.replace("%2F", "%252F").replace("%2f", "%252f"))


def product_tokens(user_agent: str) -> list[str]:
    """The product names in a user agent, lower case: 'Mozilla/5.0 GoldMarketReader/3.0' → mozilla, goldmarketreader."""
    tokens = re.findall(r"([A-Za-z0-9_.\-]+)/", user_agent)
    return [t.lower() for t in tokens] or [user_agent.strip().split(" ")[0].lower()]


def _group_for(rules: dict[str, list[tuple[bool, str]]], user_agent: str) -> list[tuple[bool, str]]:
    """The rules of the group naming one of our product tokens (the longest such name), else the '*' group."""
    named = [a for a in rules if a != "*" and a in product_tokens(user_agent)]
    if named:
        return rules[max(named, key=len)]
    return rules.get("*", [])


def is_allowed(rules: dict[str, list[tuple[bool, str]]], url: str, user_agent: str) -> bool:
    """May user_agent fetch url under these rules? The longest matching pattern wins; Allow wins a tie."""
    parts = urlsplit(url)
    target = _norm((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
    if target == "/robots.txt":
        return True
    best: tuple[int, bool] | None = None
    for allow, pattern in _group_for(rules, user_agent):
        if not pattern.startswith("/") and not pattern.startswith("*"):
            pattern = "/" + pattern
        if _pattern_regex(pattern).match(target):
            key = (len(pattern), allow)
            if best is None or key > best:
                best = key
    return True if best is None else best[1]


# ------------------------------------------------------------------ the guard

class RobotsGuard:
    """One per collector process. ``check(url, source_id)`` is called before every fetch."""

    def __init__(self, *, settings: Settings, registries: Registries, transport: Transport, clock: Clock, store) -> None:
        """store: a goldpaper.data.db.StoreReader for cached verdicts and paused sources, plus a writer for new ones
        (goldpaper.data.writer.StoreWriter); passed as one object with both protocols in tests."""
        self.settings = settings
        self.registries = registries
        self.transport = transport
        self.clock = clock
        self.store = store
        self._cache: dict[str, dict[str, Any]] = {}   # host → robots state for this process

    # --- pausing
    def is_paused(self, source_id: str) -> bool:
        st = self.store.state("source", source_id)
        return bool(st and st.get("paused"))

    def pause(self, source_id: str, reason: str, url: str | None = None) -> None:
        """Pause a source and open an alert, once: a source that is already paused is left as it is."""
        if self.is_paused(source_id):
            return
        now = to_utc_str(self.clock.now())
        self.store.append_state("source", source_id, {"paused": True, "reason": reason, "since": now, "url": url})
        key = f"source_paused:{source_id}"
        current = self.store.state("alert", key)
        if not (current and current.get("open")):
            name = (self.registries.source(source_id) or {}).get("name", source_id)
            self.store.append_state("alert", key, {
                "open": True, "opened_at": now, "cleared_at": None, "origin": "data.robots",
                "text": f"{name} is paused: {reason} Nothing is fetched from it until you clear the pause."})

    def report_block(self, source_id: str, url: str, status: int | None) -> bool:
        """A fetch answered 401 or 403: the site blocks us, so the source is paused and you're alerted. Returns True
        when it paused. Other failures (429, 5xx, timeouts) are only logged by the caller."""
        if status in http.BLOCK_STATUSES:
            self.pause(source_id, f"the site answered HTTP {status} to {http.strip_secrets(url)} (blocked).", url)
            return True
        return False

    # --- robots.txt per host
    def _robots(self, scheme: str, host: str, source_id: str) -> dict[str, Any]:
        """The robots state of a host: from this process, else the store (≤ 24 h old), else a fresh fetch."""
        now = self.clock.now()
        max_age = timedelta(hours=ROBOTS_MAX_AGE_HOURS)
        for cached in (self._cache.get(host), self.store.state("robots", host)):
            if cached and cached.get("status") in ("ok", "missing", "blocked") \
                    and now - parse_utc(cached["checked_at"]) < max_age:
                self._cache[host] = dict(cached)
                return self._cache[host]
        url = f"{scheme}://{host}/robots.txt"
        started = to_utc_str(now)
        resp = http.get(url, settings=self.settings, clock=self.clock, transport=self.transport, source_id=source_id)
        # RFC 9309 §2.3.1.2: robots.txt redirects are followed (at least 5), even to another host (www ↔ apex, a CDN);
        # the rules found still apply to this host. Data fetches keep the same-host rule (review finding 25).
        final, hops = url, 0
        while resp.status in REDIRECT_STATUSES and hops < ROBOTS_MAX_REDIRECTS:
            location = http.header(resp.headers or {}, "Location")
            nxt = urljoin(final, location) if location else None
            if not nxt or urlsplit(nxt).scheme != "https":
                break
            hops, final = hops + 1, nxt
            resp = http.get(nxt, settings=self.settings, clock=self.clock, transport=self.transport,
                            source_id=source_id)
        body = resp.body or b""
        if resp.status is not None and 200 <= resp.status < 300 and resp.problem is None:
            status, text = "ok", body[:ROBOTS_MAX_BYTES].decode("utf-8", errors="replace")
        elif resp.status in (404, 410):
            status, text = "missing", ""
        elif resp.status in http.BLOCK_STATUSES:
            status, text = "blocked", ""
        else:
            status, text = "unreachable", ""
        sha = bytes_hash(body) if status == "ok" else None
        outcome = "ok" if status in ("ok", "missing") else http.outcome_of(resp)
        self.store.append_fetch_logs([FetchLog(
            fetch_id=new_id("fch", now), feed_id=ROBOTS_FEED_ID, source_id=source_id, collector="robots", url=url,
            started_at=started, finished_at=resp.fetched_at, outcome=outcome, http_status=resp.status,
            bytes=len(body) if status == "ok" else None, content_sha256=sha,
            problem=None if status in ("ok", "missing") else (
                resp.problem or problem("SOURCE_FAILED", f"robots.txt answered HTTP {resp.status}.",
                                        source=source_id, reg=self.registries)))])
        state = {"status": status, "checked_at": resp.fetched_at, "robots_sha256": sha, "http_status": resp.status,
                 "text": text, "allowed": status in ("ok", "missing"), "final_url": final if final != url else None}
        self._cache[host] = state
        previous = self.store.state("robots", host) or {}
        alert_key = f"robots_unreachable:{host}"
        if status == "unreachable":
            # Stored with a count (never used as a verdict: only ok, missing and blocked are), so that 3 failures in
            # a row alert you instead of failing closed in silence.
            fails = int(previous.get("fails") or 0) + 1 if previous.get("status") == "unreachable" else 1
            state["fails"] = fails
            self.store.append_state("robots", host, state)
            current = self.store.state("alert", alert_key) or {}
            if fails >= ROBOTS_UNREACHABLE_ALERT and not current.get("open"):
                self.store.append_state("alert", alert_key, {
                    "open": True, "opened_at": resp.fetched_at, "cleared_at": None, "origin": "data.robots",
                    "text": f"robots.txt of {host} cannot be read ({fails} tries in a row, last HTTP "
                            f"{resp.status or 'no answer'}), so nothing is fetched from it (never guessed)."})
            return state
        self.store.append_state("robots", host, state)
        current = self.store.state("alert", alert_key) or {}
        if current.get("open"):
            self.store.append_state("alert", alert_key, {
                **current, "open": False, "cleared_at": resp.fetched_at,
                "text": f"robots.txt of {host} can be read again."})
        return state

    def check(self, url: str, source_id: str, *, user_agents: Sequence[str] = ()) -> RobotsVerdict:
        """Refuses when the source is not active in sources.json, is paused, or robots.txt (≤ 24 h old) disallows the
        path for our user agent. A newly disallowed or blocked source is paused and an alert is queued (once).

        user_agents: further user agents that will fetch the URL (your price tools send their own); the URL must be
        allowed for every one of them as well as for settings.user_agent."""
        now = to_utc_str(self.clock.now())
        shown = http.strip_secrets(url)
        if not self.registries.source_active(source_id):
            return RobotsVerdict(shown, False, "source_inactive", now)
        if self.is_paused(source_id):
            return RobotsVerdict(shown, False, "source_paused", now)
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            return RobotsVerdict(shown, False, "disallowed", now)
        state = self._robots(parts.scheme, parts.hostname.lower(), source_id)
        sha = state.get("robots_sha256")
        if state["status"] == "unreachable":
            return RobotsVerdict(shown, False, "robots_unreachable", state["checked_at"], sha)
        if state["status"] == "blocked":
            self.pause(source_id, f"{parts.hostname} refuses us (robots.txt answered HTTP {state['http_status']}).",
                       shown)
            return RobotsVerdict(shown, False, "disallowed", state["checked_at"], sha)
        rules = parse_robots(state.get("text") or "")
        for ua in (self.settings.user_agent, *user_agents):
            if not is_allowed(rules, url, ua):
                self.pause(source_id, f"robots.txt of {parts.hostname} disallows {shown} for {ua!r}.", shown)
                return RobotsVerdict(shown, False, "disallowed", state["checked_at"], sha)
        return RobotsVerdict(shown, True, "allowed", state["checked_at"], sha)
