"""One lock per job. Owner: builder 'ops'.

PHASE1 Scheduler: "One lock per job; a start that overlaps a running job is skipped and logged." fcntl.flock on
settings.locks_dir/<job>.lock, non-blocking; the lock is released when the process exits, so a crash never leaves a
stale lock.

systemd already refuses to start a second copy of a running service; the lock also covers a job started by hand
(`goldpaper run daily` in a shell) while its timer fires, and two different units that share a job name.
"""

from __future__ import annotations

import fcntl
import os
import re
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Iterator

JOB_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")


class JobBusy(RuntimeError):
    """Another run of the same job holds the lock: skip and log."""


@contextmanager
def _lock(job: str, locks_dir: Path) -> Iterator[None]:
    if not JOB_NAME.match(job):
        raise ValueError(f"not a job name: {job!r} (lower-case letters, digits, '.', '_' and '-')")
    locks_dir = Path(locks_dir)
    locks_dir.mkdir(parents=True, exist_ok=True)
    path = locks_dir / f"{job}.lock"
    try:
        fd, writable = os.open(path, os.O_RDWR | os.O_CREAT, 0o660), True
    except PermissionError:
        # the file was made by another service user (e.g. a job you started by hand with sudo -u): flock works on a
        # read-only descriptor too, so the lock still holds; only the pid note is skipped
        fd, writable = os.open(path, os.O_RDONLY), False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise JobBusy(f"The job '{job}' is already running, so this start was skipped.") from None
        if writable:   # who holds it, for a person looking at the folder (informational only; the lock is the flock)
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def job_lock(job: str, locks_dir: Path) -> AbstractContextManager[None]:
    """`with job_lock('daily', settings.locks_dir): ...` raises JobBusy at once when the job is already running."""
    return _lock(job, locks_dir)
