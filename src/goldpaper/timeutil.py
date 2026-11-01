"""Time: UTC storage, Karachi display, clocks, run slots, sessions and holidays (twins of reference.py), world market
hours."""

from __future__ import annotations

import json
import re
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
DEADLINE_UTC_TIME = "19:00:00Z"   # midnight in Karachi: the end of a deadline session (reference.session_deadline)


class NaiveTimeError(ValueError):
    pass


class Clock(Protocol):
    def now(self) -> datetime:
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC).replace(microsecond=0)

    def precise_now(self) -> datetime:
        """Only for waiting and spacing, never stored."""
        return datetime.now(UTC)


class FrozenClock:
    def __init__(self, at: datetime | str):
        self.set(at)

    def now(self) -> datetime:
        return self._at

    def set(self, at: datetime | str) -> None:
        self._at = parse_utc(at).replace(microsecond=0)

    def advance(self, **delta: float) -> datetime:
        self._at = self._at + timedelta(**delta)
        return self._at


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        raise NaiveTimeError(f"naive datetime {dt!r}: every time must carry a zone")
    return dt


def to_utc_str(dt: datetime) -> str:
    """Fractions of a second are dropped (floor)."""
    return _aware(dt).astimezone(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_utc_str(value: object) -> bool:
    return isinstance(value, str) and bool(UTC_PATTERN.match(value))


def parse_utc(value: str | datetime) -> datetime:
    """Only the strict 'YYYY-MM-DDTHH:MM:SSZ' form."""
    if isinstance(value, datetime):
        return _aware(value).astimezone(UTC)
    if not is_utc_str(value):
        raise ValueError(f"not a stored UTC time (YYYY-MM-DDTHH:MM:SSZ): {value!r}")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def to_pkt(value: str | datetime) -> datetime:
    return parse_utc(value).astimezone(PKT)


def fmt_day(d: date) -> str:
    """'27 Oct 2026'."""
    return f"{d.day} {d:%b %Y}"


def fmt_pkt(value: str | datetime, *, with_date: bool = True) -> str:
    k = to_pkt(value)
    hm = k.strftime("%H:%M")
    return f"{fmt_day(k)}, {hm} PKT" if with_date else f"{hm} PKT"


def karachi_date(value: str | datetime | date) -> date:
    """A date or 'YYYY-MM-DD' passes through (reference._kdate)."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, str) and len(value) == 10:
        return date.fromisoformat(value)
    return parse_utc(value).astimezone(PKT).date()


def pkt_at(day: date, hhmm: str) -> datetime:
    return datetime.combine(day, parse_hhmm(hhmm), tzinfo=PKT)


def slot_at(ts: str | datetime, slots: Iterable[str]) -> str:
    """The latest run slot (Karachi HH:MM) at or before ts, as UTC."""
    k = parse_utc(ts).astimezone(PKT)
    return to_utc_str(max(t for d in (k.date() - timedelta(days=1), k.date()) for s in slots
                          if (t := pkt_at(d, s)) <= k))


def parse_hhmm(hhmm: str) -> time:
    if not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", hhmm):
        raise ValueError(f"not HH:MM: {hhmm!r}")
    return time(int(hhmm[:2]), int(hhmm[3:]))


_ISO_ZONED = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})$")
_ISO_NAIVE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?$")
_GDELT = re.compile(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$")


def parse_source_time(text: str | None, *, source: str | None = None, field: str | None = None
                      ) -> tuple[str | None, Problem | None]:
    """A publisher's time as UTC, or (None, problem): a time without a zone is never guessed."""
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
    try:
        dt = None if _ISO_NAIVE.match(s) else parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError):
        dt = None
    if dt is not None and dt.tzinfo is not None:
        return to_utc_str(dt), None
    if dt is not None or _ISO_NAIVE.match(s) or re.search(r"\d{1,2}:\d{2}", s):
        return None, prob("NO_TIMEZONE", f"Time {s[:40]!r} has no time zone; stored as null, never guessed.")
    return None, prob("UNKNOWN_VALUE", f"Unreadable time {s[:40]!r}; left null.")


def is_future(ts: str, now: datetime, tolerance_seconds: int) -> bool:
    return parse_utc(ts) > _aware(now) + timedelta(seconds=tolerance_seconds)


def age_seconds(ts: str, now: datetime | str) -> int:
    n = parse_utc(now) if isinstance(now, str) else _aware(now)
    return int((n - parse_utc(ts)).total_seconds())


class MarketCalendar:
    """Sessions of the TT-bar counter; version is calendar.json's."""

    def __init__(self, holidays: Iterable[date | str] = (), *, weekdays: Iterable[int] = range(6),
                 open_hhmm: str = "11:00", close_hhmm: str = "21:00", version: str = "test"):
        self.holidays = frozenset(karachi_date(h) for h in holidays)
        self.weekdays = frozenset(weekdays)
        self.open = parse_hhmm(open_hhmm)
        self.close = parse_hhmm(close_hhmm)
        self.version = version

    @classmethod
    def from_registry(cls, registry_dir: Path) -> "MarketCalendar":
        """Only 'active' items are holidays."""
        data = json.loads((Path(registry_dir) / "calendar.json").read_text(encoding="utf-8"))
        ch = data["counter_hours"]
        return cls((i["date"] for i in data["items"] if i["status"] == "active"), weekdays=ch["weekdays"],
                   open_hhmm=ch["open"], close_hhmm=ch["close"], version=data["version"])

    # --- days
    def is_session(self, day: date | str) -> bool:
        """Mon–Sat, not an active holiday (Q1, Q2)."""
        d = karachi_date(day)
        return d.weekday() in self.weekdays and d not in self.holidays

    def sessions_between(self, start: str | date | datetime, end: str | date | datetime) -> int:
        """reference.sessions_between."""
        d, last, n = karachi_date(start), karachi_date(end), 0
        while d < last:
            d += timedelta(days=1)
            if self.is_session(d):
                n += 1
        return n

    def nth_session_after(self, start: str | date | datetime, n: int) -> date:
        if n < 1:
            raise ValueError("n must be at least 1")
        d, k = karachi_date(start), 0
        while k < n:
            d += timedelta(days=1)
            if self.is_session(d):
                k += 1
        return d

    def session_deadline(self, as_of: str | datetime, n_sessions: int) -> str:
        """reference.session_deadline: 19:00:00Z (Karachi midnight) on the n-th session after as_of."""
        return f"{self.nth_session_after(as_of, n_sessions).isoformat()}T{DEADLINE_UTC_TIME}"

    # --- hours
    def counter_close_at(self, day: date) -> datetime:
        return datetime.combine(day, self.close, tzinfo=PKT)

    def in_counter_hours(self, ts: str | datetime) -> bool:
        k = parse_utc(ts).astimezone(PKT)
        return self.is_session(k.date()) and self.open <= k.time().replace(tzinfo=None) < self.close


def session_index(ts: str | datetime) -> int:
    """Mon–Sat Karachi dates from SESSION_EPOCH to ts, a Sunday with Saturday (reference.session_index: no holidays)."""
    weeks, rest = divmod((parse_utc(ts).astimezone(PKT).date() - SESSION_EPOCH).days, 7)
    return weeks * 6 + min(rest, 5)


def count_independent(times: Iterable[str]) -> int:
    """n_ind: the number of distinct 12-session blocks the times fall in (reference.count_independent)."""
    return len({session_index(t) // SESSIONS_PER_BLOCK for t in times})


def world_market_open(ts: str | datetime) -> bool:
    """Sunday 18:00 ET to Friday 17:00 ET, closed daily 17:00–18:00 ET."""
    ny = parse_utc(ts).astimezone(NEW_YORK)
    wd, t = ny.weekday(), ny.time()
    if wd == 5:                                   # Saturday
        return False
    if wd == 6:                                   # Sunday: opens 18:00
        return t >= time(18, 0)
    if wd == 4:                                   # Friday: closes 17:00 for the weekend
        return t < time(17, 0)
    return not (time(17, 0) <= t < time(18, 0))   # Mon–Thu daily break
