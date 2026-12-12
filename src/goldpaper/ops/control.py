"""The owner's controls (plan §3.17). The dashboard only spools a request; `goldpaper control apply` (root, started by
a path unit) checks it against a fixed whitelist, carries it out, records it in the store and emails one line. The
run times' one source of truth is control/schedule.json: the code's run slots read it (scheduled()) and the run
timer's drop-in is written from it first; new times take effect from the next day."""

from __future__ import annotations

import contextlib
import json
import os
import re
import stat
import subprocess
import sys
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from goldpaper.config import Settings
from goldpaper.decision import reviews
from goldpaper.ids import new_id
from goldpaper.output import compose
from goldpaper.timeutil import fmt_day, fmt_pkt, is_utc_str, karachi_date, parse_hhmm, to_utc_str

ACTIONS = ("run_now", "pause", "resume", "skip_next", "set_times", "review_run", "review_dates")
KEYS = {"set_times": {"review", "evening"}, "review_run": {"run_id"}, "review_dates": {"from", "to"}}
EARLIEST, LATEST, APART_MINUTES = "10:00", "21:00", 180
REQUEST = re.compile(r"^req_[0-9A-HJKMNP-TV-Z]{26}$")
MAX_BYTES = 4096
RUN_TIMER = "goldpaper-run-daily.timer"
TIMER_DROPIN = Path("/etc/systemd/system") / f"{RUN_TIMER}.d" / "times.conf"


def check(request: Any) -> dict:
    """The request as the whitelist allows it, or ValueError in plain words: an action, and for set_times the review
    and evening times (HH:MM, 10:00 to 21:00, the review first and at least 3 hours before the evening run); a
    review of a run (its run id) or of dates (from ≤ to, at most 31 days)."""
    if not isinstance(request, Mapping) or not isinstance(request.get("action"), str) or \
            request["action"] not in ACTIONS:
        raise ValueError(f"The action must be one of {', '.join(ACTIONS)}.")
    keys = {"action", *KEYS.get(request["action"], ())}
    if set(request) != keys:
        raise ValueError(f"{request['action']} takes {', '.join(sorted(keys))} only.")
    if request["action"] == "review_run":
        if not (isinstance(request["run_id"], str) and re.fullmatch(r"run_[0-9A-HJKMNP-TV-Z]{26}", request["run_id"])):
            raise ValueError("A review names a run by its run id.")
        return dict(request)
    if request["action"] == "review_dates":
        try:
            a, b = (date.fromisoformat(request[k]) for k in ("from", "to"))
        except (TypeError, ValueError):
            raise ValueError("Review dates are YYYY-MM-DD.") from None
        if not timedelta(0) <= b - a <= timedelta(days=31):
            raise ValueError("Review dates run forward, at most 31 days.")
        return dict(request)
    if request["action"] != "set_times":
        return {"action": request["action"]}
    times = [request["review"], request["evening"]]
    try:
        mins = [parse_hhmm(t).hour * 60 + parse_hhmm(t).minute for t in times]
    except (TypeError, ValueError):
        raise ValueError("Each time is HH:MM, Karachi time.") from None
    if not all(EARLIEST <= t <= LATEST for t in times):
        raise ValueError(f"Run times are between {EARLIEST} and {LATEST}.")
    if mins[1] - mins[0] < APART_MINUTES:
        raise ValueError("The review comes first, at least 3 hours before the evening run.")
    return {"action": "set_times", "review": times[0], "evening": times[1]}


def _schedule(settings: Settings) -> dict:
    try:
        return json.loads((Path(settings.data_dir) / "control" / "schedule.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def scheduled(settings: Settings, now: datetime) -> Settings:
    """Settings with the owner's run times: run_slots_pkt now's Karachi day's, run_slots_later the new ones from
    their day on (Rules.slots_on)."""
    s = _schedule(settings)
    if not s.get("slots"):
        return settings
    r = replace(settings.rules, run_slots_pkt=tuple(s.get("before") or s["slots"]), run_slots_later=tuple(s["slots"]),
                run_slots_from=s.get("from", ""))
    return replace(settings, rules=replace(r, run_slots_pkt=r.slots_on(karachi_date(now))))


def timer_dropin(slots: Sequence[str], before: Sequence[str], day: date, moved: str) -> str:
    """The run timer at the new times and the moved light run's, Monday to Saturday, and at the earlier times on the
    change's own day only (an extra start is answered 'not due')."""
    return ("# Written by `goldpaper control apply` from control/schedule.json.\n[Timer]\nOnCalendar=\n"
            + "".join(f"OnCalendar=Mon..Sat *-*-* {t}:00 Asia/Karachi\n" for t in sorted({*slots, moved}))
            + "".join(f"OnCalendar=Mon..Sat {day} {t}:00 Asia/Karachi\n" for t in sorted(before)))


def _put(path: Path, text: str | None) -> None:
    """Written whole (a temp file, then a rename) and readable by every job's user (0644 under any UMask), or removed
    for None."""
    if text is None:
        return path.unlink(missing_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.chmod(0o644)
    os.replace(tmp, path)


def spool(folder: Path, request: Any, now: datetime) -> str:
    """The dashboard's half: a checked request written for apply; its id."""
    rid = new_id("req", now)
    _put(folder / f"{rid}.json", json.dumps(check(request) | {"requested_at": to_utc_str(now)}))
    return rid


def _remove(path: Path) -> None:
    """Out of the spool, so the path unit does not start again: a folder with files in it is renamed aside."""
    try:
        path.unlink(missing_ok=True)
    except IsADirectoryError:
        try:
            path.rmdir()
        except OSError:
            path.rename(path.with_name(f".{path.name}.left"))


def _take(path: Path, owner: int | None) -> dict:
    """A spooled request, read once and removed: never through a link, never waiting on a pipe, never one another
    user wrote."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        _remove(path)
        raise ValueError("The request could not be read.") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_BYTES or (owner is not None and st.st_uid != owner):
            raise ValueError("The request was not written by the dashboard.")
        try:
            data = json.loads(os.read(fd, MAX_BYTES))
        except (OSError, ValueError, RecursionError):
            raise ValueError("The request is not valid JSON.") from None
    finally:
        os.close(fd)
        _remove(path)
    return dict(data) if isinstance(data, dict) else {}


def apply(settings: Settings, *, store: Any, writer: Any, notifier: Any, clock: Any, next_run: Callable[[], str],
          systemctl: Callable[..., Any], owner: int | None = None, dropin: Path = TIMER_DROPIN) -> int:
    """Each spooled request in turn: checked again, carried out, recorded (state 'control', its id), confirmed by
    email in one plain sentence (a failure's detail goes to the journal). Returns how many were done."""
    done = 0
    for path in sorted((Path(settings.data_dir) / "control" / "spool").glob("*.json")):
        now, rid = clock.now(), path.stem if REQUEST.match(path.stem) else new_id("req", clock.now())
        data, req, ok = {}, {"action": "unknown"}, False
        try:
            data = _take(path, owner)
            if isinstance(a := data.get("action"), str) and a in ACTIONS:   # a refusal names what was asked
                req = {"action": a}
            req = check({k: v for k, v in data.items() if k != "requested_at"})
            if not is_utc_str(data.get("requested_at")):
                raise ValueError("The request has no valid time it was sent.")
            result, ok = _carry_out(req, settings, store, writer, now, next_run, systemctl, dropin), True
        except ValueError as e:
            result = str(e)
        except Exception as e:  # noqa: BLE001 - the owner gets one plain sentence, the journal the detail
            print(f"control: {req['action']}: {type(e).__name__}: {e}", file=sys.stderr)
            result = "The system could not carry it out, so nothing changed."
        at = data.get("requested_at")
        writer.append_state("control", rid, {**req, "requested_at": at if is_utc_str(at) else None,
                                             "done_at": to_utc_str(now), "ok": ok, "result": result})
        notifier.send(compose.control_message(f"{'Done' if ok else 'Not done'}: {result}", clock=clock))
        done += ok
    return done


def _reload(systemctl: Callable[..., Any]) -> None:
    systemctl("daemon-reload")
    systemctl("restart", RUN_TIMER)


def _carry_out(req: Mapping[str, str], settings: Settings, store: Any, writer: Any, now: datetime,
               next_run: Callable[[], str], systemctl: Callable[..., Any], dropin: Path) -> str:
    a, at = req["action"], to_utc_str(now)
    if a == "run_now":
        if (store.state("budget", "stop_all") or {}).get("active"):
            raise ValueError("Runs are paused; resume them first.")
        systemctl("start", "--no-block", "goldpaper-run@owner.service")
        return "a full review started; its email follows when it is done."
    if a == "pause":   # the existing stop-all, as `goldpaper budget` shows and clears it
        writer.append_state("budget", "stop_all", {"active": True, "error_class": "owner", "since": at,
                                                   "reason": "Paused by you from the dashboard."})
        return "all runs are paused until you resume them."
    if a == "resume":
        writer.append_state("budget", "stop_all", {"active": False, "cleared_at": at,
                                                   "note": "resumed by you from the dashboard"})
        return "runs are resumed."
    if a in ("review_run", "review_dates"):   # Stage 17: queued for the nightly reviews, yours first
        days = None if "run_id" in req else tuple(date.fromisoformat(req[k]) for k in ("from", "to"))
        keys = reviews.requested(store, writer, at, run_id=req.get("run_id"), days=days)
        if not keys:
            raise ValueError("No decision there to review, or its review is queued already.")
        return f"{len(keys)} review{'s' * (len(keys) != 1)} queued: up to 3 run each night at 22:30, yours first."
    if a == "skip_next":
        slot = next_run()
        writer.append_state("schedule", "skip", {"slot": slot, "at": at})
        return f"the {fmt_pkt(slot)} run will be skipped."
    today = karachi_date(now)
    new = {"slots": [req["review"], req["evening"]], "from": (today + timedelta(days=1)).isoformat(),
           "before": list(scheduled(settings, now).rules.run_slots_pkt)}
    sched = Path(settings.data_dir) / "control" / "schedule.json"
    old = [p.read_text(encoding="utf-8") if p.exists() else None for p in (dropin, sched)]
    try:   # the timer first; the code reads the new times only once the timer has them
        _put(dropin, timer_dropin(new["slots"], new["before"], today, settings.rules.light_run_moved_pkt))
        _reload(systemctl)
        _put(sched, json.dumps(new))
        writer.append_state("schedule", "times", new | {"at": at})
    except Exception:
        _put(dropin, old[0])
        _put(sched, old[1])
        with contextlib.suppress(Exception):
            _reload(systemctl)
        raise
    return (f"runs at {req['review']} and {req['evening']} Karachi time, Monday to Saturday, from "
            f"{fmt_day(today + timedelta(days=1))}.")


def systemctl(*args: str) -> None:
    subprocess.run(["systemctl", *args], check=True, timeout=60, capture_output=True)
