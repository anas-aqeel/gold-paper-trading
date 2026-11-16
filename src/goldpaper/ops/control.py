"""The owner's controls (plan §3.17). The dashboard only spools a request; `goldpaper control apply` (root, started by
a path unit) checks it against a fixed whitelist, carries it out, records it in the store and emails one line. The
run times' one source of truth is control/schedule.json: the code's run slots read it (scheduled()) and the run
timer's drop-in is written from it; new times take effect from the next day."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from goldpaper.config import Settings
from goldpaper.ids import new_id
from goldpaper.output import compose
from goldpaper.timeutil import fmt_day, fmt_pkt, karachi_date, parse_hhmm, to_utc_str

ACTIONS = {"run_now": "Run a full review now", "pause": "Pause all runs", "resume": "Resume runs",
           "skip_next": "Skip the next run", "set_times": "Set the run times"}
EARLIEST, LATEST, APART_MINUTES = "10:00", "21:00", 180
REQUEST = re.compile(r"^req_[0-9A-HJKMNP-TV-Z]{26}$")
MAX_BYTES = 4096
RUN_TIMER = "goldpaper-run-daily.timer"
TIMER_DROPIN = Path("/etc/systemd/system") / f"{RUN_TIMER}.d" / "times.conf"


def check(request: Any) -> dict:
    """The request as the whitelist allows it, or ValueError in plain words: an action, and for set_times the review
    and evening times (HH:MM, 10:00 to 21:00, the review first and at least 3 hours before the evening run)."""
    if not isinstance(request, Mapping) or request.get("action") not in ACTIONS:
        raise ValueError(f"The action must be one of {', '.join(ACTIONS)}.")
    keys = {"action", "review", "evening"} if request["action"] == "set_times" else {"action"}
    if set(request) != keys:
        raise ValueError(f"{request['action']} takes {', '.join(sorted(keys))} only.")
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


def slots(settings: Settings, now: datetime) -> tuple[str, ...]:
    """The run slots on now's Karachi day: the new times from their day on, the earlier ones before it."""
    s = _schedule(settings)
    if not s.get("slots"):
        return settings.rules.run_slots_pkt
    return tuple(s["slots"] if karachi_date(now).isoformat() >= s.get("from", "") else s.get("before") or s["slots"])


def scheduled(settings: Settings, now: datetime) -> Settings:
    return replace(settings, rules=replace(settings.rules, run_slots_pkt=slots(settings, now)))


def timer_dropin(times: Sequence[str], moved: str) -> str:
    """The run timer at every time the schedule names (an extra start is answered 'not due'), and the moved light
    run's."""
    return "# Written by `goldpaper control apply` from control/schedule.json.\n[Timer]\nOnCalendar=\n" + "".join(
        f"OnCalendar=Mon..Sat *-*-* {t}:00 Asia/Karachi\n" for t in sorted({*times, moved}))


def spool(folder: Path, request: Any, now: datetime) -> str:
    """The dashboard's half: a checked request written for apply (a temp file, then a rename); its id."""
    req = check(request)
    rid = new_id("req", now)
    tmp = folder / f".{rid}.tmp"
    tmp.write_text(json.dumps(req | {"requested_at": to_utc_str(now)}), encoding="utf-8")
    os.replace(tmp, folder / f"{rid}.json")
    return rid


def _take(path: Path, owner: int | None) -> dict:
    """A spooled request, read once and removed: never through a link, never one another user wrote."""
    try:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            raise ValueError("The request could not be read.") from None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_BYTES or (owner is not None and st.st_uid != owner):
                raise ValueError("The request was not written by the dashboard.")
            data = json.loads(os.read(fd, MAX_BYTES))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("The request is not valid JSON.") from None
        finally:
            os.close(fd)
    finally:
        path.unlink(missing_ok=True)
    return dict(data) if isinstance(data, dict) else {}


def apply(settings: Settings, *, writer: Any, notifier: Any, clock: Any, next_run: Callable[[], str],
          systemctl: Callable[..., Any], owner: int | None = None, dropin: Path = TIMER_DROPIN) -> int:
    """Each spooled request in turn: checked again, carried out, recorded (state 'control', its id), confirmed by
    email. Returns how many were done."""
    done = 0
    for path in sorted((Path(settings.data_dir) / "control" / "spool").glob("*.json")):
        now, rid = clock.now(), path.stem if REQUEST.match(path.stem) else new_id("req", clock.now())
        data, req, ok = {}, {"action": "unknown"}, False
        try:
            data = _take(path, owner)
            req = check({k: v for k, v in data.items() if k != "requested_at"})
            result, ok = _carry_out(req, settings, writer, now, next_run, systemctl, dropin), True
        except (ValueError, OSError, subprocess.SubprocessError) as e:
            result = str(e) or type(e).__name__
        writer.append_state("control", rid, {**req, "requested_at": str(data.get("requested_at", ""))[:20],
                                             "done_at": to_utc_str(now), "ok": ok, "result": result})
        notifier.send(compose.control_message(f"{'Done' if ok else 'Not done'}: {result}", clock=clock))
        done += ok
    return done


def _carry_out(req: Mapping[str, str], settings: Settings, writer: Any, now: datetime, next_run: Callable[[], str],
               systemctl: Callable[..., Any], dropin: Path) -> str:
    a, at = req["action"], to_utc_str(now)
    if a == "run_now":
        systemctl("start", "--no-block", "goldpaper-run@owner.service")
        return "a full review started; its email follows when it is done."
    if a == "pause":   # the existing stop-all, as `goldpaper budget` shows and clears it
        writer.append_state("budget", "stop_all", {"active": True, "error_class": "owner", "since": at,
                                                   "reason": "paused by you from the dashboard"})
        return "all runs are paused until you resume them."
    if a == "resume":
        writer.append_state("budget", "stop_all", {"active": False, "cleared_at": at,
                                                   "note": "resumed by you from the dashboard"})
        return "runs are resumed."
    if a == "skip_next":
        slot = next_run()
        writer.append_state("schedule", "skip", {"slot": slot, "at": at})
        return f"the {fmt_pkt(slot)} run will be skipped."
    tomorrow = (karachi_date(now) + timedelta(days=1)).isoformat()
    new = {"slots": [req["review"], req["evening"]], "from": tomorrow, "before": list(slots(settings, now))}
    path = Path(settings.data_dir) / "control" / "schedule.json"
    path.write_text(json.dumps(new), encoding="utf-8")
    dropin.write_text(timer_dropin(new["slots"] + new["before"], settings.rules.light_run_moved_pkt), encoding="utf-8")
    systemctl("daemon-reload")
    systemctl("restart", RUN_TIMER)
    writer.append_state("schedule", "times", new | {"at": at})
    return (f"runs at {req['review']} and {req['evening']} Karachi time, Monday to Saturday, from "
            f"{fmt_day(karachi_date(now) + timedelta(days=1))}.")


def systemctl(*args: str) -> None:
    subprocess.run(["systemctl", *args], check=True, timeout=60, capture_output=True)
