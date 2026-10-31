"""One lock per job (goldpaper.ops.locks): a start that overlaps a running job is refused at once."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from goldpaper.ops.locks import JobBusy, job_lock


def test_second_start_is_refused_and_lock_is_released(settings):
    with job_lock("daily", settings.locks_dir):
        assert (settings.locks_dir / "daily.lock").is_file()
        with pytest.raises(JobBusy, match="'daily' is already running"):
            with job_lock("daily", settings.locks_dir):
                pass
        with job_lock("backup", settings.locks_dir):    # another job is independent
            pass
    with job_lock("daily", settings.locks_dir):          # released on exit
        pass


def test_lock_is_released_when_the_job_fails(settings):
    with pytest.raises(RuntimeError):
        with job_lock("resolve", settings.locks_dir):
            raise RuntimeError("job crashed")
    with job_lock("resolve", settings.locks_dir):
        pass


def test_lock_held_by_another_process(settings, tmp_path):
    """A second process sees the lock; when the holder exits (even killed) the lock is gone: no stale lock."""
    script = ("import fcntl, os, sys, time\n"
              f"fd = os.open({str(settings.locks_dir / 'collect-gold-api.lock')!r}, os.O_RDWR | os.O_CREAT)\n"
              "fcntl.flock(fd, fcntl.LOCK_EX)\nprint('locked', flush=True)\ntime.sleep(30)\n")
    p = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "locked"
        with pytest.raises(JobBusy):
            with job_lock("collect-gold-api", settings.locks_dir):
                pass
    finally:
        p.kill()
        p.wait()
    with job_lock("collect-gold-api", settings.locks_dir):
        pass


@pytest.mark.parametrize("bad", ["", "../etc/passwd", "Daily", "a/b", "x" * 81, ".hidden"])
def test_job_names_are_checked(settings, bad):
    with pytest.raises(ValueError):
        with job_lock(bad, settings.locks_dir):
            pass


def test_lock_folder_is_created(tmp_path):
    d = tmp_path / "new" / "locks"
    with job_lock("collect-source-src_app", d):
        assert d.is_dir()


def test_lock_file_of_another_user_is_opened_read_only(settings, monkeypatch):
    """A lock file made by another service user can't be opened for writing; flock on a read-only open still locks."""
    from goldpaper.ops import locks
    real_open = os.open
    (settings.locks_dir / "weekly.lock").write_text("123\n")

    def no_write(path, flags, *mode):
        if flags & os.O_RDWR:
            raise PermissionError(13, "Permission denied")
        return real_open(path, flags, *mode)
    monkeypatch.setattr(locks.os, "open", no_write)
    with job_lock("weekly", settings.locks_dir):
        with pytest.raises(JobBusy):
            with job_lock("weekly", settings.locks_dir):
                pass
    assert (settings.locks_dir / "weekly.lock").read_text() == "123\n"
