"""robots.txt and source pausing (PHASE1 Price collectors, Guardrails: blocks are never worked around).

robots.txt is fetched with our user agent and its verdict kept 24 h in the store (a ('robots', host) state row), so a
restart does not refetch. Your price tools fetch with their own user agents: the URL must be allowed for those too.
Rules follow RFC 9309 (urllib.robotparser does not): groups for one agent merge, the most specific agent's group
applies, else '*', the longest matching path wins, Allow wins a tie, '*' and '$' work in paths.

- 2xx → its rules; 404/410 → everything allowed; 401/403 → the site blocks us: the source is paused and alerted;
- redirects are followed, at most 5, HTTPS only, also to another host (RFC 9309 §2.3.1.2);
- any other failure → not allowed this time (fail closed), retried next fetch; 3 in a row for a host alert you;
- a URL disallowed for any of the user agents → the source is paused and you're alerted once;
- a paused source stays paused until you clear it (`goldpaper source resume`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Sequence
from urllib.parse import unquote, urljoin, urlsplit

from goldpaper.config import Settings
from goldpaper.contracts import Registries, bytes_hash, problem
from goldpaper.data import http
from goldpaper.data.db import SqliteStoreReader
from goldpaper.data.writer import StoreWriter, alert_state
from goldpaper.ids import new_id
from goldpaper.timeutil import Clock, parse_utc, to_utc_str
from goldpaper.types import FetchLog, UtcStr

ROBOTS_MAX_AGE = timedelta(hours=24)
ROBOTS_MAX_BYTES = 512 * 1024      # RFC 9309: rules beyond 500 KiB may be ignored
ROBOTS_FEED_ID = "robots"          # FetchLog.feed_id of robots.txt fetches
ROBOTS_MAX_REDIRECTS = 5
ROBOTS_UNREACHABLE_ALERT = 3       # unreadable robots.txt results in a row before you're alerted
Rules = dict[str, list[tuple[bool, str]]]


@dataclass(frozen=True, slots=True)
class RobotsVerdict:
    """allowed: may this URL be fetched now. reason: 'allowed', 'disallowed', 'robots_unreachable', 'source_paused'
    or 'source_inactive'. robots_sha256 pins the robots.txt the verdict came from."""
    url: str
    allowed: bool
    reason: str
    checked_at: UtcStr
    robots_sha256: str | None = None


def parse_robots(text: str) -> Rules:
    """robots.txt → {user-agent token (lower case): [(allow, pattern), ...]}, groups for the same agent merged."""
    groups: list[tuple[list[str], list[tuple[bool, str]]]] = []
    in_agents = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (x.strip() for x in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if not in_agents:
                groups.append(([], []))
            groups[-1][0].append(value.lower())
            in_agents = True
        elif key in ("allow", "disallow"):
            in_agents = False
            if groups and (value or key == "allow"):     # "Disallow:" with no path allows everything
                groups[-1][1].append((key == "allow", value))
    merged: Rules = {}
    for agents, rules in groups:
        for a in agents:
            merged.setdefault(a, []).extend(rules)
    return merged


def _norm(path: str) -> str:
    """Percent-decoded for comparison, except an encoded '/'."""
    return unquote(path.replace("%2F", "%252F").replace("%2f", "%252f"))


def product_tokens(user_agent: str) -> list[str]:
    """'Mozilla/5.0 GoldMarketReader/3.0' → ['mozilla', 'goldmarketreader']."""
    return [t.lower() for t in re.findall(r"([A-Za-z0-9_.\-]+)/", user_agent)] or [user_agent.split(" ")[0].lower()]


def is_allowed(rules: Rules, url: str, user_agent: str) -> bool:
    """May user_agent fetch url? The group naming our longest product token, else '*'; the longest match wins."""
    parts = urlsplit(url)
    target = _norm((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
    if target == "/robots.txt":
        return True
    named = [a for a in rules if a != "*" and a in product_tokens(user_agent)]
    best: tuple[int, bool] | None = None
    for allow, pattern in rules[max(named, key=len)] if named else rules.get("*", []):
        pattern = pattern if pattern.startswith(("/", "*")) else "/" + pattern
        body = pattern[:-1] if pattern.endswith("$") else pattern
        rx = "".join(".*" if ch == "*" else re.escape(ch) for ch in _norm(body)) + ("$" if body != pattern else "")
        if re.match(rx, target) and (best is None or (len(pattern), allow) > best):
            best = (len(pattern), allow)
    return True if best is None else best[1]


class RobotsGuard:
    """One per collector process. ``check(url, source_id)`` is called before every fetch."""

    def __init__(self, *, settings: Settings, registries: Registries, transport: http.Transport, clock: Clock,
                 store: SqliteStoreReader, writer: StoreWriter) -> None:
        self.settings, self.registries, self.transport, self.clock = settings, registries, transport, clock
        self.store, self.writer = store, writer
        self._cache: dict[str, dict[str, Any]] = {}   # host → robots state for this process

    def is_paused(self, source_id: str) -> bool:
        return bool((self.store.state("source", source_id) or {}).get("paused"))

    def pause(self, source_id: str, reason: str, url: str | None = None) -> None:
        """Pause a source and alert you, once: an already paused source is left as it is."""
        if self.is_paused(source_id):
            return
        now = to_utc_str(self.clock.now())
        self.writer.append_state("source", source_id, {"paused": True, "reason": reason, "since": now, "url": url})
        name = (self.registries.source(source_id) or {}).get("name", source_id)
        if row := alert_state(self.store, f"source_paused:{source_id}", f"{name} is paused: {reason} Nothing is "
                              "fetched from it until you clear the pause.", is_open=True, at=now):
            self.writer.append_state(*row)

    def report_block(self, source_id: str, url: str, status: int | None) -> None:
        """A fetch answered 401 or 403: the site blocks us, so the source is paused (other failures are only logged)."""
        if status in http.BLOCK_STATUSES:
            self.pause(source_id, f"the site answered HTTP {status} to {url} (blocked).", url)

    def _fetch(self, host: str, source_id: str) -> tuple[dict[str, Any], Any]:
        """Fetch https://host/robots.txt, following up to 5 redirects; log it. → (state, response)."""
        started, url = to_utc_str(self.clock.now()), f"https://{host}/robots.txt"
        final, hops = url, 0
        while True:
            resp = http.get(final, settings=self.settings, clock=self.clock, transport=self.transport,
                            source_id=source_id)
            location = http.header(resp.headers, "Location")
            nxt = urljoin(final, location) if location else ""
            if resp.status not in (301, 302, 303, 307, 308) or hops == ROBOTS_MAX_REDIRECTS \
                    or not nxt.startswith("https://"):
                break
            hops, final = hops + 1, nxt
        ok = resp.problem is None and resp.status is not None
        status = "ok" if ok else "missing" if resp.status in (404, 410) else \
            "blocked" if resp.status in http.BLOCK_STATUSES else "unreachable"
        sha = bytes_hash(resp.body) if ok else None
        self.writer.append_fetch_logs([FetchLog(
            fetch_id=new_id("fch", self.clock.now()), feed_id=ROBOTS_FEED_ID, source_id=source_id, collector="robots",
            url=url, started_at=started, finished_at=resp.fetched_at,
            outcome="ok" if status in ("ok", "missing") else http.outcome_of(resp), http_status=resp.status,
            bytes=len(resp.body) if ok else None, content_sha256=sha,
            problem=None if status in ("ok", "missing") else resp.problem or problem(
                "SOURCE_FAILED", f"robots.txt answered HTTP {resp.status}.", source=source_id))])
        text = resp.body[:ROBOTS_MAX_BYTES].decode("utf-8", errors="replace") if ok else ""
        return {"status": status, "checked_at": resp.fetched_at, "robots_sha256": sha, "http_status": resp.status,
                "text": text, "allowed": status in ("ok", "missing"),
                "final_url": final if final != url else None}, resp

    def _robots(self, host: str, source_id: str) -> dict[str, Any]:
        """The robots state of a host: from this process, else the store (≤ 24 h old), else a fresh fetch."""
        now = self.clock.now()
        previous = self._cache.get(host) or self.store.state("robots", host) or {}
        if previous.get("status", "unreachable") != "unreachable" \
                and now - parse_utc(previous["checked_at"]) < ROBOTS_MAX_AGE:
            self._cache[host] = dict(previous)
            return self._cache[host]
        state, resp = self._fetch(host, source_id)
        key = f"robots_unreachable:{host}"
        if state["status"] == "unreachable":   # counted, never used as a verdict
            state["fails"] = int(previous.get("fails") or 0) + 1 if previous.get("status") == "unreachable" else 1
            text = (f"robots.txt of {host} cannot be read ({state['fails']} tries in a row, last HTTP "
                    f"{resp.status or 'no answer'}), so nothing is fetched from it (never guessed).")
            row = alert_state(self.store, key, text, is_open=True, at=resp.fetched_at) \
                if state["fails"] >= ROBOTS_UNREACHABLE_ALERT else None
        else:
            row = alert_state(self.store, key, f"robots.txt of {host} can be read again.", is_open=False,
                              at=resp.fetched_at)
        self.writer.append_state("robots", host, state)
        if row:
            self.writer.append_state(*row)
        self._cache[host] = state
        return state

    def check(self, url: str, source_id: str, *, user_agents: Sequence[str] = ()) -> RobotsVerdict:
        """Refuses when the source is not active, is paused, or robots.txt (≤ 24 h old) disallows the URL for our user
        agent or any of `user_agents`; a newly disallowed or blocked source is paused and alerted (once)."""
        now = to_utc_str(self.clock.now())
        if not self.registries.source_active(source_id):
            return RobotsVerdict(url, False, "source_inactive", now)
        if self.is_paused(source_id):
            return RobotsVerdict(url, False, "source_paused", now)
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            return RobotsVerdict(url, False, "disallowed", now)
        host = parts.hostname.lower()
        state = self._robots(host, source_id)
        sha, at = state.get("robots_sha256"), state["checked_at"]
        if state["status"] == "unreachable":
            return RobotsVerdict(url, False, "robots_unreachable", at, sha)
        if state["status"] == "blocked":
            self.pause(source_id, f"{host} refuses us (robots.txt answered HTTP {state['http_status']}).", url)
            return RobotsVerdict(url, False, "disallowed", at, sha)
        rules = parse_robots(state.get("text") or "")
        for ua in (self.settings.user_agent, *user_agents):
            if not is_allowed(rules, url, ua):
                self.pause(source_id, f"robots.txt of {host} disallows {url} for {ua!r}.", url)
                return RobotsVerdict(url, False, "disallowed", at, sha)
        return RobotsVerdict(url, True, "allowed", at, sha)
