"""Encrypted backups and the restore test (PHASE1 Logs, health and backups; Q6, Q8, Q16).

Hourly, encrypted with age (an external binary, run with an argument list, never a shell) to a PUBLIC key
(config.read_secret('backup_age_recipient')); the private key never is on the VPS. backups_dir/<UTC stamp>.tar.gz.age
holds goldpaper-backup/store.sqlite3 (online backup API, quick_check passed), raw/, packs/, runs/ (never articles/)
and MANIFEST.json (SHA-256 of every file). latest.tar.gz.age is a hard link to the newest (what the GitHub job pulls);
the newest LOCAL_KEEP stay on the VPS. The restore test runs where the private key is (the GitHub job).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from goldpaper import RELEASE_TAG, __version__
from goldpaper.config import Settings, read_secret
from goldpaper.timeutil import Clock, to_utc_str

ARCHIVE_ROOT = "goldpaper-backup"
LATEST = "latest.tar.gz.age"
LOCAL_KEEP = 48
"""Two days of hourly backups stay on the VPS."""
AGE_TIMEOUT_SECONDS = 900
RECIPIENT = re.compile(r"^(age1[02-9ac-hj-np-z]{58}|ssh-ed25519 [A-Za-z0-9+/=]{20,}( \S+)?|ssh-rsa [A-Za-z0-9+/=]{100,}"
                       r"( \S+)?)$")
STAMPED = re.compile(r"^\d{8}T\d{6}Z\.tar\.gz\.age$")


class BackupError(RuntimeError):
    """A backup could not be made; nothing unencrypted was left behind."""


@dataclass(frozen=True, slots=True)
class RestoreReport:
    ok: bool
    integrity_ok: bool
    chain_ok: bool
    head_hash: str | None
    newest_price_at: str | None
    rows: dict
    message: str
    manifest_ok: bool = True
    problems: tuple[str, ...] = field(default_factory=tuple)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot_database(src: Path, dest: Path) -> None:
    """A consistent copy with the SQLite online backup API from a read-only source; checked with quick_check."""
    src, dest = Path(src), Path(dest)
    if not src.is_file():
        raise BackupError(f"There is no store at {src} to back up.")
    if dest.exists():
        raise BackupError(f"Refusing to overwrite {dest}.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True)
    try:
        copy = sqlite3.connect(dest)
        try:
            source.backup(copy)
            result = copy.execute("PRAGMA quick_check").fetchone()
        finally:
            copy.close()
    finally:
        source.close()
    if not result or result[0] != "ok":
        dest.unlink(missing_ok=True)
        raise BackupError(f"The store copy failed its quick check: {result[0] if result else 'no answer'}.")


def _age(age_binary: str, args: list[str]) -> subprocess.CompletedProcess:
    """Run age with an explicit argument list (never a shell); its stderr is kept for the message, never a key."""
    try:
        return subprocess.run([age_binary, *args], capture_output=True, text=True, timeout=AGE_TIMEOUT_SECONDS,
                              check=False)
    except FileNotFoundError:
        raise BackupError(f"The age program was not found ({age_binary!r}); install it with the OS package manager "
                          f"(Ubuntu: apt install age).") from None


def _plain_member(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    """tarfile filter: regular files and folders only (no links, sockets or devices), with no owner names."""
    if not (info.isfile() or info.isdir()):
        return None
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info


def _add_tree(tf: tarfile.TarFile, folder: Path, arcname: str, articles_dir: Path, files: list[dict]) -> None:
    """Add a folder file by file (sorted, so the archive is reproducible), skipping links and articles_dir."""
    if not folder.is_dir():
        return
    art = articles_dir.resolve()
    for p in sorted(folder.rglob("*")):
        if p.is_symlink() or not p.is_file():
            continue
        rp = p.resolve()
        if rp == art or art in rp.parents:
            continue
        rel = p.relative_to(folder).as_posix()
        tf.add(p, arcname=f"{arcname}/{rel}", recursive=False, filter=_plain_member)
        files.append({"path": f"{arcname}/{rel}", "sha256": _sha256(p), "bytes": p.stat().st_size})


def make_backup(settings: Settings, clock: Clock, *, age_binary: str = "age") -> Path:
    """Build, encrypt and link the backup; never written unencrypted (no key → BackupError). The plain tar only exists
    in a private (0700) temp folder in backups_dir, removed whatever happens."""
    recipient = read_secret("backup_age_recipient")
    if not recipient:
        raise BackupError("No backup key is configured (secret backup_age_recipient, an age public key); a backup is "
                          "never written unencrypted.")
    if not RECIPIENT.match(recipient):
        raise BackupError("The backup key does not look like an age public key (age1...) or an SSH public key.")
    backups_dir = Path(settings.backups_dir)
    backups_dir.mkdir(parents=True, exist_ok=True)
    now = clock.now()
    stamp = to_utc_str(now).replace("-", "").replace(":", "")
    final = backups_dir / f"{stamp}.tar.gz.age"
    if final.exists():
        raise BackupError(f"A backup named {final.name} already exists; not overwritten.")
    work = Path(tempfile.mkdtemp(prefix=".backup-", dir=backups_dir))   # mode 0700
    try:
        files: list[dict] = []
        db_copy = work / "store.sqlite3"
        snapshot_database(settings.db_path, db_copy)
        tar_path = work / f"{stamp}.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tf:
            tf.add(db_copy, arcname=f"{ARCHIVE_ROOT}/store.sqlite3", filter=_plain_member)
            files.append({"path": f"{ARCHIVE_ROOT}/store.sqlite3", "sha256": _sha256(db_copy),
                          "bytes": db_copy.stat().st_size})
            for name, folder in (("raw", settings.raw_dir), ("packs", settings.packs_dir), ("runs", settings.runs_dir)):
                _add_tree(tf, Path(folder), f"{ARCHIVE_ROOT}/{name}", Path(settings.articles_dir), files)
            manifest = {"format": "goldpaper-backup/1", "created_at": to_utc_str(now), "goldpaper": __version__,
                        "release_tag": RELEASE_TAG, "files": files,
                        "excluded": ["articles (article text is never backed up, Q6)"]}
            data = json.dumps(manifest, indent=1, sort_keys=True).encode("utf-8")
            info = tarfile.TarInfo(f"{ARCHIVE_ROOT}/MANIFEST.json")
            info.size, info.mtime, info.mode = len(data), int(now.timestamp()), 0o640
            tf.addfile(info, io.BytesIO(data))
        encrypted = work / "out.age"
        r = _age(age_binary, ["--encrypt", "--recipient", recipient, "--output", str(encrypted), str(tar_path)])
        if r.returncode != 0 or not encrypted.is_file() or encrypted.stat().st_size == 0:
            raise BackupError(f"age could not encrypt the backup: {r.stderr.strip()[:300] or 'no message'}")
        tar_path.unlink()
        db_copy.unlink()
        os.replace(encrypted, final)
        tmp_latest = backups_dir / f".{LATEST}.tmp"
        tmp_latest.unlink(missing_ok=True)
        os.link(final, tmp_latest)
        os.replace(tmp_latest, backups_dir / LATEST)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    for old in sorted(p for p in backups_dir.iterdir() if STAMPED.match(p.name))[:-LOCAL_KEEP]:
        old.unlink(missing_ok=True)
    return final


# ------------------------------------------------------------------ the restore test

def _verify_chain(conn: sqlite3.Connection) -> tuple[bool, str | None, str]:
    """(ok, head_hash, message) from records.chain over the restored store."""
    from goldpaper.data.db import SqliteStoreReader
    from goldpaper.records.chain import verify_chain
    v = verify_chain(SqliteStoreReader(conn))
    return bool(v.ok), v.head_hash, (v.message or (f"{v.checked} records checked" if v.ok else
                                                   f"chain breaks at record {v.first_bad_seq}"))


def restore_test(backup: Path, identity_file: Path, work_dir: Path, *, age_binary: str = "age") -> RestoreReport:
    """Decrypt into work_dir (tar 'data' filter: no absolute paths, '..' or links out), check every file against
    MANIFEST.json, PRAGMA integrity_check, re-verify the record chain, count rows. Never raises for a bad backup."""
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    def fail(msg: str) -> RestoreReport:
        return RestoreReport(ok=False, integrity_ok=False, chain_ok=False, head_hash=None, newest_price_at=None,
                             rows={}, message=f"Restore test FAILED: {msg}", manifest_ok=False, problems=(msg,))
    if not Path(backup).is_file():
        return fail(f"The backup file {backup} does not exist.")
    tar_path = work_dir / "restore.tar.gz"
    try:
        r = _age(age_binary, ["--decrypt", "--identity", str(identity_file), "--output", str(tar_path), str(backup)])
    except BackupError as e:
        return fail(str(e))
    if r.returncode != 0:
        return fail(f"The backup could not be decrypted: {r.stderr.strip()[:300] or 'no message'}")
    try:
        with tarfile.open(tar_path, "r:gz") as tf:
            tf.extractall(work_dir, filter="data")
    except (tarfile.TarError, OSError) as e:
        return fail(f"The decrypted backup is not a readable archive: {e}")
    finally:
        tar_path.unlink(missing_ok=True)
    root = work_dir / ARCHIVE_ROOT
    problems: list[str] = []
    manifest_ok = True
    try:
        manifest = json.loads((root / "MANIFEST.json").read_text(encoding="utf-8"))
        for f in manifest.get("files", []):
            p = work_dir / f["path"]
            if not p.is_file() or _sha256(p) != f["sha256"]:
                manifest_ok = False
                problems.append(f"{f['path']} is missing or does not match the manifest")
    except (OSError, ValueError, KeyError) as e:
        manifest_ok = False
        problems.append(f"MANIFEST.json is missing or unreadable ({type(e).__name__})")
    db = root / "store.sqlite3"
    if not db.is_file():
        return fail("The backup holds no store.")
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchall()
        integrity_ok = integrity == [("ok",)]
        if not integrity_ok:
            problems.append(f"integrity check: {integrity[0][0] if integrity else 'no answer'}")
        rows = {n: conn.execute(f'SELECT count(*) FROM "{n}"').fetchone()[0] for (n,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")}
        newest = conn.execute("SELECT max(observed_at) FROM observation").fetchone()[0]
        try:
            chain_ok, head, chain_msg = _verify_chain(conn)
        except Exception as e:  # noqa: BLE001 - a broken store must give a report, not a crash
            chain_ok, head, chain_msg = False, None, f"chain verify could not run ({type(e).__name__}: {e})"
        if not chain_ok:
            problems.append(f"record chain: {chain_msg}")
    finally:
        conn.close()
    ok = integrity_ok and chain_ok and manifest_ok
    total = sum(rows.values())
    message = (f"Restore test passed: {total} rows in {len(rows)} tables, record chain {chain_msg}, newest price "
               f"{newest or 'none'}." if ok else "Restore test FAILED: " + "; ".join(problems) + ".")
    return RestoreReport(ok=ok, integrity_ok=integrity_ok, chain_ok=chain_ok, head_hash=head, newest_price_at=newest,
                         rows=rows, message=message, manifest_ok=manifest_ok, problems=tuple(problems))
