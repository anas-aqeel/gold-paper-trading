"""robots.txt (RFC 9309) and source pausing. Verdicts are kept 24 h as ('robots', host) state rows; an unreadable
robots.txt allows nothing (alert after 3 in a row); a disallowed or blocked source stays paused until you resume it."""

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
from goldpaper.types import FetchLog

ROBOTS_MAX_AGE = timedelta(hours=24)
ROBOTS_MAX_BYTES = 512 * 1024
ROBOTS_MAX_REDIRECTS = 5
ROBOTS_UNREACHABLE_ALERT = 3
Rules = dict[str, list[tuple[bool, str]]]


@dataclass(frozen=True, slots=True)
class RobotsVerdict:
    url: str
    allowed: bool
    reason: str   # allowed, disallowed, robots_unreachable, source_paused, source_inactive


def parse_robots(text: str) -> Rules:
    """robots.txt → {agent token: [(allow, pattern)]}, groups for the same agent merged."""
    groups: list[tuple[list[str], list[tuple[bool, str]]]] = []
    in_agents = False
    for raw in text.splitlines():
        key, sep, value = raw.split("#", 1)[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if not sep:
            continue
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
    return unquote(path.replace("%2F", "%252F").replace("%2f", "%252f"))   # an encoded '/' stays encoded


def product_tokens(user_agent: str) -> list[str]:
    return [t.lower() for t in re.findall(r"([A-Za-z0-9_.\-]+)/", user_agent)] or [user_agent.split(" ")[0].lower()]


def is_allowed(rules: Rules, url: str, user_agent: str) -> bool:
    """The group naming our longest product token, else '*'; the longest match wins, Allow wins a tie."""
    parts = urlsplit(url)
    target = _norm((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
    if target == "/robots.txt":
        return True
    named = [a for a in rules if a != "*" and a in product_tokens(user_agent)]
    best: tuple[int, bool] | None = None
    for allow, pattern in rules[max(named, key=len)] if named else rules.get("*", []):
        pattern = pattern if pattern.startswith(("/", "*")) else "/" + pattern
        body = pattern.removesuffix("$")
        rx = "".join(".*" if ch == "*" else re.escape(ch) for ch in _norm(body)) + ("$" if body != pattern else "")
        if re.match(rx, target) and (best is None or (len(pattern), allow) > best):
            best = (len(pattern), allow)
    return True if best is None else best[1]


class RobotsGuard:
    """One per collector process; check(url, source_id) runs before every fetch."""

    def __init__(self, *, settings: Settings, registries: Registries, transport: http.Transport, clock: Clock,
                 store: SqliteStoreReader, writer: StoreWriter) -> None:
        self.settings, self.registries, self.transport, self.clock = settings, registries, transport, clock
        self.store, self.writer = store, writer
        self._cache: dict[str, dict[str, Any]] = {}

    def is_paused(self, source_id: str) -> bool:
        return bool((self.store.state("source", source_id) or {}).get("paused"))

    def pause(self, source_id: str, reason: str, url: str | None = None) -> None:
        if self.is_paused(source_id):
            return
        now = to_utc_str(self.clock.now())
        self.writer.append_state("source", source_id, {"paused": True, "reason": reason, "since": now, "url": url})
        name = (self.registries.source(source_id) or {}).get("name", source_id)
        if row := alert_state(self.store, f"source_paused:{source_id}", f"{name} is paused: {reason} Nothing is "
                              "fetched from it until you clear the pause.", is_open=True, at=now):
            self.writer.append_state(*row)

    def report_block(self, source_id: str, url: str, status: int | None) -> None:
        if status in http.BLOCK_STATUSES:
            self.pause(source_id, f"the site answered HTTP {status} to {url} (blocked).", url)

    def _fetch(self, host: str, source_id: str) -> tuple[dict[str, Any], Any]:
        started, url = to_utc_str(self.clock.now()), f"https://{host}/robots.txt"
        final = url
        for _ in range(ROBOTS_MAX_REDIRECTS + 1):   # redirects may leave the host (RFC 9309 §2.3.1.2), HTTPS only
            resp = http.get(final, settings=self.settings, clock=self.clock, transport=self.transport,
                            source_id=source_id)
            location = http.header(resp.headers, "Location") if resp.status in (301, 302, 303, 307, 308) else None
            nxt = urljoin(final, location) if location else ""
            if not nxt.startswith("https://"):
                break
            final = nxt
        ok = resp.problem is None and resp.status is not None
        status = "ok" if ok else "missing" if resp.status in (404, 410) else \
            "blocked" if resp.status in http.BLOCK_STATUSES else "unreachable"
        usable, sha = status in ("ok", "missing"), bytes_hash(resp.body) if ok else None
        self.writer.append_fetch_logs([FetchLog(
            fetch_id=new_id("fch", self.clock.now()), feed_id="robots", source_id=source_id, collector="robots",
            url=url, started_at=started, finished_at=resp.fetched_at, outcome="ok" if usable else http.outcome_of(resp),
            http_status=resp.status, bytes=len(resp.body) if ok else None, content_sha256=sha,
            problem=None if usable else resp.problem or problem(
                "SOURCE_FAILED", f"robots.txt answered HTTP {resp.status}.", source=source_id))])
        text = resp.body[:ROBOTS_MAX_BYTES].decode("utf-8", errors="replace") if ok else ""
        return {"status": status, "checked_at": resp.fetched_at, "robots_sha256": sha, "http_status": resp.status,
                "text": text, "allowed": usable}, resp

    def _robots(self, host: str, source_id: str) -> dict[str, Any]:
        """From this process, else the store (≤ 24 h old), else a fresh fetch."""
        previous = self._cache.get(host) or self.store.state("robots", host) or {}
        if previous.get("status", "unreachable") != "unreachable" \
                and self.clock.now() - parse_utc(previous["checked_at"]) < ROBOTS_MAX_AGE:
            self._cache[host] = dict(previous)
            return self._cache[host]
        state, resp = self._fetch(host, source_id)
        key, at = f"robots_unreachable:{host}", resp.fetched_at
        if state["status"] == "unreachable":
            state["fails"] = int(previous.get("fails") or 0) + 1 if previous.get("status") == "unreachable" else 1
            row = alert_state(self.store, key, f"robots.txt of {host} cannot be read ({state['fails']} tries in a "
                              f"row, last HTTP {resp.status or 'no answer'}), so nothing is fetched from it (never "
                              "guessed).", is_open=True, at=at) if state["fails"] >= ROBOTS_UNREACHABLE_ALERT else None
        else:
            row = alert_state(self.store, key, f"robots.txt of {host} can be read again.", is_open=False, at=at)
        self.writer.append_state("robots", host, state)
        if row:
            self.writer.append_state(*row)
        self._cache[host] = state
        return state

    def check(self, url: str, source_id: str, *, user_agents: Sequence[str] = ()) -> RobotsVerdict:
        """The URL must be allowed for our user agent and every one in `user_agents` (your tools' own)."""
        if not self.registries.source_active(source_id):
            return RobotsVerdict(url, False, "source_inactive")
        if self.is_paused(source_id):
            return RobotsVerdict(url, False, "source_paused")
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            return RobotsVerdict(url, False, "disallowed")
        host = parts.hostname.lower()
        state = self._robots(host, source_id)
        if state["status"] == "unreachable":
            return RobotsVerdict(url, False, "robots_unreachable")
        if state["status"] == "blocked":
            self.pause(source_id, f"{host} refuses us (robots.txt answered HTTP {state['http_status']}).", url)
            return RobotsVerdict(url, False, "disallowed")
        rules = parse_robots(state.get("text") or "")
        for ua in (self.settings.user_agent, *user_agents):
            if not is_allowed(rules, url, ua):
                self.pause(source_id, f"robots.txt of {host} disallows {url} for {ua!r}.", url)
                return RobotsVerdict(url, False, "disallowed")
        return RobotsVerdict(url, True, "allowed")
