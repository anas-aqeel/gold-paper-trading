"""Time: UTC storage, Karachi display, market sessions, holidays and market hours. Implemented by the scaffolder.

Rules (SCHEMA §8, PHASE1 Scheduler and Data checks):
- Every stored time is UTC, whole seconds, ending in Z (``to_utc_str``). Karachi time (PKT, +05:00, no daylight
  saving) is for display only (``fmt_pkt``).
- A source time with no time zone is stored as null with NO_TIMEZONE, never guessed (``parse_source_time``).
- A market session is a Karachi date, Monday to Saturday, that is not an active holiday in
  contracts/registry/calendar.json (``MarketCalendar``). ``sessions_between`` and ``session_deadline`` match
  tests/contract/reference.py's ``sessions_between`` and ``case_deadline``; ``session_index`` and
  ``count_independent`` match the reference's n_ind (12-session blocks), which does not subtract holidays yet.
- World gold follows New York time: open Sunday 18:00 ET to Friday 17:00 ET, with a daily break 17:00–18:00 ET
  (``world_market_open``). US clocks go back on 1 Nov 2026, so the Friday close moves to Saturday 03:00 PKT.
- Code never calls ``datetime.now`` directly: it takes a ``Clock`` (``SystemClock`` live, ``FrozenClock`` in tests).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Iterable, Protocol
from zoneinfo import ZoneInfo

from goldpaper.types import Problem

UTC = timezone.utc
PKT = timezone(timedelta(hours=5), "PKT")
NEW_YORK = ZoneInfo("America/New_York")
UTC_PATTERN = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
SESSION_EPOCH = date(2026, 1, 5)  # a Monday; the reference's epoch for session_index
SESSIONS_PER_BLOCK = 12
DEADLINE_UTC_TIME = "19:00:00Z"   # midnight in Karachi: the end of a deadline session (reference.case_deadline)


class NaiveTimeError(ValueError):
    """A datetime without a time zone reached code that stores or compares times."""


# ------------------------------------------------------------------ clocks

class Clock(Protocol):
    def now(self) -> datetime:
        """The current time, aware, UTC, whole seconds."""
        ...


class SystemClock:
    """The real clock (UTC, whole seconds)."""

    def now(self) -> datetime:
        return datetime.now(UTC).replace(microsecond=0)

    def precise_now(self) -> datetime:
        """The current time with its fraction of a second (aware, UTC). Only for waiting and spacing (the cutoff
        barrier, request throttles); never stored: stored times are whole seconds."""
        return datetime.now(UTC)


class FrozenClock:
    """A clock for tests: stays where it is put. ``FrozenClock("2026-10-27T13:00:00Z")``."""

    def __init__(self, at: datetime | str):
        self._at = parse_utc(at) if isinstance(at, str) else _aware(at).astimezone(UTC).replace(microsecond=0)

    def now(self) -> datetime:
        return self._at

    def set(self, at: datetime | str) -> None:
        self._at = parse_utc(at) if isinstance(at, str) else _aware(at).astimezone(UTC).replace(microsecond=0)

    def advance(self, **delta: float) -> datetime:
        """advance(minutes=15) etc.; returns the new time."""
        self._at = self._at + timedelta(**delta)
        return self._at


# ------------------------------------------------------------------ UTC strings and Karachi display

def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        raise NaiveTimeError(f"naive datetime {dt!r}: every time must carry a zone")
    return dt


def to_utc_str(dt: datetime) -> str:
    """'YYYY-MM-DDTHH:MM:SSZ' from an aware datetime; fractions of a second are dropped (floor)."""
    return _aware(dt).astimezone(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_utc_str(value: object) -> bool:
    return isinstance(value, str) and bool(UTC_PATTERN.match(value))


def parse_utc(value: str | datetime) -> datetime:
    """A stored time back to an aware UTC datetime. Only the strict 'YYYY-MM-DDTHH:MM:SSZ' form is accepted."""
    if isinstance(value, datetime):
        return _aware(value).astimezone(UTC)
    if not is_utc_str(value):
        raise ValueError(f"not a stored UTC time (YYYY-MM-DDTHH:MM:SSZ): {value!r}")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def utc_now_str(clock: Clock) -> str:
    return to_utc_str(clock.now())


def to_pkt(value: str | datetime) -> datetime:
    return parse_utc(value).astimezone(PKT)


def fmt_pkt(value: str | datetime, *, with_date: bool = True) -> str:
    """Karachi time for people: '27 Oct 2026, 17:58 PKT' (or '17:58 PKT')."""
    k = to_pkt(value)
    hm = k.strftime("%H:%M")
    return f"{k.day} {k.strftime('%b %Y')}, {hm} PKT" if with_date else f"{hm} PKT"


def karachi_date(value: str | datetime | date) -> date:
    """The Karachi calendar date of a time; a date or 'YYYY-MM-DD' passes through (as reference._kdate)."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, str) and len(value) == 10:
        return date.fromisoformat(value)
    return parse_utc(value).astimezone(PKT).date()


def pkt_at(day: date, hhmm: str) -> datetime:
    """An aware datetime for a Karachi date and 'HH:MM'."""
    return datetime.combine(day, parse_hhmm(hhmm), tzinfo=PKT)


def parse_hhmm(hhmm: str) -> time:
    if not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", hhmm):
        raise ValueError(f"not HH:MM: {hhmm!r}")
    return time(int(hhmm[:2]), int(hhmm[3:]))


_ISO_ZONED = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})$")
_ISO_NAIVE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?$")
_GDELT = re.compile(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$")


def parse_source_time(text: str | None, *, source: str | None = None, field: str | None = None
                      ) -> tuple[str | None, Problem | None]:
    """A publisher's time to a stored UTC string, or (None, problem). Never guesses a zone.

    Accepts ISO 8601 with Z or an offset ('2026-10-27T18:41:06+05:00'), RFC 2822 as in RSS pubDate
    ('Tue, 27 Oct 2026 18:41:06 +0500') and GDELT's seendate ('20261027T134106Z').
    - missing or empty → (None, NO_PUBLISH_TIME)
    - no zone (ISO without offset, RFC 2822 with -0000, '5:37 pm') → (None, NO_TIMEZONE)
    - anything unparseable → (None, UNKNOWN_VALUE)
    A time in the future is returned as is; the caller compares it with its clock (``is_future``) and marks the row
    suspect (PHASE1 Data checks)."""
    def prob(code: str, msg: str) -> Problem:
        return Problem(code=code, message=msg, field=field, source=source, level="warning")

    if text is None or not str(text).strip():
        return None, prob("NO_PUBLISH_TIME", "The source gives no time; left null.")
    s = str(text).strip()
    m = _GDELT.match(s)
    if m:
        y, mo, d, h, mi, se = map(int, m.groups())
        return to_utc_str(datetime(y, mo, d, h, mi, se, tzinfo=UTC)), None
    if _ISO_ZONED.match(s):
        try:
            return to_utc_str(datetime.fromisoformat(s.replace("Z", "+00:00"))), None
        except ValueError:
            return None, prob("UNKNOWN_VALUE", f"Unreadable time {s[:40]!r}; left null.")
    if _ISO_NAIVE.match(s):
        return None, prob("NO_TIMEZONE", f"Time {s[:40]!r} has no time zone; stored as null, never guessed.")
    try:
        dt = parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError):
        dt = None
    if dt is None:
        if re.search(r"\d{1,2}:\d{2}", s):
            return None, prob("NO_TIMEZONE", f"Time {s[:40]!r} has no time zone; stored as null, never guessed.")
        return None, prob("UNKNOWN_VALUE", f"Unreadable time {s[:40]!r}; left null.")
    if dt.tzinfo is None:
        return None, prob("NO_TIMEZONE", f"Time {s[:40]!r} has no time zone; stored as null, never guessed.")
    return to_utc_str(dt), None


def is_future(ts: str, now: datetime, tolerance_seconds: int = 0) -> bool:
    return parse_utc(ts) > _aware(now) + timedelta(seconds=tolerance_seconds)


def age_seconds(ts: str, now: datetime | str) -> int:
    """Whole seconds from ts to now (negative when ts is in the future)."""
    n = parse_utc(now) if isinstance(now, str) else _aware(now)
    return int((n - parse_utc(ts)).total_seconds())


# ------------------------------------------------------------------ the market calendar

@dataclass(frozen=True, slots=True)
class Holiday:
    day: date
    name: str
    kind: str
    estimated: bool
    status: str


class MarketCalendar:
    """Sessions of the TT-bar counter: Karachi dates Monday to Saturday minus active holidays (calendar.json).

    Build with ``MarketCalendar.from_registry(registry_dir)``; pass ``holidays=`` directly in unit tests. ``version``
    is the calendar registry version; a call stores it, and its deadline never moves when the list changes later."""

    def __init__(self, holidays: Iterable[date | str] = (), *, weekdays: Iterable[int] = range(6),
                 open_hhmm: str = "11:00", close_hhmm: str = "21:00", version: str = "test",
                 items: Iterable[Holiday] = ()):
        self.holidays = frozenset(karachi_date(h) for h in holidays)
        self.weekdays = frozenset(weekdays)
        self.open = parse_hhmm(open_hhmm)
        self.close = parse_hhmm(close_hhmm)
        self.version = version
        self.items = tuple(items)

    @classmethod
    def from_registry(cls, registry_dir: Path) -> "MarketCalendar":
        """Load contracts/registry/calendar.json. Only items with status 'active' are holidays; 'planned' estimates are
        listed in ``items`` but not in force."""
        data = json.loads((Path(registry_dir) / "calendar.json").read_text(encoding="utf-8"))
        items = tuple(Holiday(day=date.fromisoformat(i["date"]), name=i["name"], kind=i["kind"],
                              estimated=bool(i["estimated"]), status=i["status"]) for i in data["items"])
        ch = data["counter_hours"]
        return cls((h.day for h in items if h.status == "active"), weekdays=ch["weekdays"], open_hhmm=ch["open"],
                   close_hhmm=ch["close"], version=data["version"], items=items)

    # --- days
    def is_holiday(self, day: date | str) -> bool:
        return karachi_date(day) in self.holidays

    def is_session(self, day: date | str) -> bool:
        """A trading session: one of the counter's weekdays (Mon–Sat) and not an active holiday."""
        d = karachi_date(day)
        return d.weekday() in self.weekdays and d not in self.holidays

    def run_day(self, day: date | str) -> bool:
        """Does the daily run happen on this Karachi date? Mon–Sat except listed holidays (PHASE1 Scheduler, Q1, Q2)."""
        return self.is_session(day)

    def sessions_between(self, start: str | date | datetime, end: str | date | datetime) -> int:
        """Sessions after the Karachi date of start, up to and including the Karachi date of end; 0 when end is not on a
        later date. Identical to reference.sessions_between(start, end, holidays)."""
        d, last, n = karachi_date(start), karachi_date(end), 0
        while d < last:
            d += timedelta(days=1)
            if self.is_session(d):
                n += 1
        return n

    def nth_session_after(self, start: str | date | datetime, n: int) -> date:
        """The n-th session after the Karachi date of start (n ≥ 1)."""
        if n < 1:
            raise ValueError("n must be at least 1")
        d, k = karachi_date(start), 0
        while k < n:
            d += timedelta(days=1)
            if self.is_session(d):
                k += 1
        return d

    def sessions_up_to(self, day: str | date | datetime, n: int) -> list[date]:
        """The last n sessions up to and including the Karachi date of `day` (if it is a session), oldest first. The
        checks engine uses n = 3: no TT-bar price in the last 3 trading days before a deadline → unresolved."""
        d, out = karachi_date(day), []
        while len(out) < n:
            if self.is_session(d):
                out.append(d)
            d -= timedelta(days=1)
        return list(reversed(out))

    def session_deadline(self, as_of: str | datetime, n_sessions: int) -> str:
        """19:00:00Z (midnight in Karachi) on the n-th session after the Karachi date of as_of: the stored, fixed
        deadline. Same rule as reference.case_deadline (without the case window's 1–24 limit)."""
        return f"{self.nth_session_after(as_of, n_sessions).isoformat()}T{DEADLINE_UTC_TIME}"

    # --- hours
    def counter_open_at(self, day: date) -> datetime:
        return datetime.combine(day, self.open, tzinfo=PKT)

    def counter_close_at(self, day: date) -> datetime:
        return datetime.combine(day, self.close, tzinfo=PKT)

    def in_counter_hours(self, ts: str | datetime) -> bool:
        """Is the TT-bar counter open at ts? A session day and open ≤ Karachi time < close (Q1 default 11:00–21:00)."""
        k = parse_utc(ts).astimezone(PKT)
        return self.is_session(k.date()) and self.open <= k.time().replace(tzinfo=None) < self.close


def session_index(ts: str | datetime) -> int:
    """Market sessions (Mon–Sat, Karachi date) from SESSION_EPOCH to ts; a Sunday counts with Saturday. Identical to
    reference.session_index (holidays are not subtracted there yet; keep them equal until the reference changes)."""
    weeks, rest = divmod((parse_utc(ts).astimezone(PKT).date() - SESSION_EPOCH).days, 7)
    return weeks * 6 + min(rest, 5)


def count_independent(times: Iterable[str]) -> int:
    """n_ind: the number of distinct 12-session blocks the times fall in (reference.count_independent)."""
    return len({session_index(t) // SESSIONS_PER_BLOCK for t in times})


# ------------------------------------------------------------------ world gold hours (New York)

def world_market_open(ts: str | datetime) -> bool:
    """Is the world gold market open? Sunday 18:00 ET to Friday 17:00 ET, closed daily 17:00–18:00 ET."""
    ny = parse_utc(ts).astimezone(NEW_YORK)
    wd, t = ny.weekday(), ny.time()
    if wd == 5:                                   # Saturday
        return False
    if wd == 6:                                   # Sunday: opens 18:00
        return t >= time(18, 0)
    if wd == 4:                                   # Friday: closes 17:00 for the weekend
        return t < time(17, 0)
    return not (time(17, 0) <= t < time(18, 0))   # Mon–Thu daily break


def world_last_close(ts: str | datetime) -> datetime:
    """The most recent 17:00 ET close at or before ts (UTC). While the market is open this is the previous close."""
    ny = parse_utc(ts).astimezone(NEW_YORK)
    d = ny.date()
    for _ in range(8):
        close = datetime.combine(d, time(17, 0), tzinfo=NEW_YORK)
        if close <= ny and d.weekday() <= 4:
            return close.astimezone(UTC)
        d -= timedelta(days=1)
    raise AssertionError("no close in the last week")  # unreachable
