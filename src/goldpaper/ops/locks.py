"""One lock per job (PHASE1 Scheduler: a start that overlaps a running job is skipped and logged).

A non-blocking fcntl.flock on settings.locks_dir/<job>.lock, released when the process exits (a crash never leaves a
stale lock). It also covers a job started by hand while its timer fires.
"""

from __future__ import annotations

import fcntl
import os
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

JOB_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")


class JobBusy(RuntimeError):
    """Another run of the same job holds the lock: skip and log."""


@contextmanager
def job_lock(job: str, locks_dir: Path) -> Iterator[None]:
    """`with job_lock('run', settings.locks_dir): ...` raises JobBusy at once when the job is already running."""
    if not JOB_NAME.match(job):
        raise ValueError(f"not a job name: {job!r} (lower-case letters, digits, '.', '_' and '-')")
    Path(locks_dir).mkdir(parents=True, exist_ok=True)
    path = Path(locks_dir) / f"{job}.lock"
    try:
        fd, writable = os.open(path, os.O_RDWR | os.O_CREAT, 0o660), True
    except PermissionError:    # made by another service user: flock works on a read-only descriptor too
        fd, writable = os.open(path, os.O_RDONLY), False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise JobBusy(f"The job '{job}' is already running, so this start was skipped.") from None
        if writable:           # who holds it, for a person looking at the folder
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
