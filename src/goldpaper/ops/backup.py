"""Encrypted backups and the restore test. Owner: builder 'ops'.

PHASE1 Logs, health and backups: backups hourly, encrypted with age to a key the VPS doesn't hold (Q8, Q16); every 3 h
a GitHub job in a separate private repo pulls the latest backup over Tailscale (the VPS has no GitHub write access); a
daily GitHub job restores the newest backup and re-checks the record chain. Store: article text is left out of backups
and run archives (Q6). DESIGN §8: SQLite backup API (or VACUUM INTO), plus raw files and timestamp proofs, compressed,
encrypted to a PUBLIC key (config.read_secret('backup_age_recipient')).
age (BSD-3) is an external binary approved with Q8; it is called with subprocess and an explicit argument list, never
through a shell. The restore test runs anywhere with the private key (the GitHub job), not on the VPS.

A backup file, backups_dir/<YYYYMMDDTHHMMSSZ>.tar.gz.age, decrypts to a gzip tar with one folder:
  goldpaper-backup/store.sqlite3      a consistent copy of the live store (online backup API, quick_check passed)
  goldpaper-backup/raw/ packs/ runs/  the raw-value files, prompt packs and run archives (never articles/)
  goldpaper-backup/MANIFEST.json      what is inside, with the SHA-256 of every file, the release and the time
backups_dir/latest.tar.gz.age is a hard link to the newest one (what the GitHub pull job copies). Only the newest
LOCAL_KEEP backups stay on the VPS; long-term copies live in the backup repo, pruned there, never by the VPS.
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
from typing import Any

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
    """A consistent copy with the SQLite online backup API (sqlite3.Connection.backup).

    The source is opened read-only; the copy must not exist yet. The copy is checked with PRAGMA quick_check and
    raises BackupError if it fails."""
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


def _prune(backups_dir: Path, keep: int) -> list[Path]:
    stamped = sorted(p for p in backups_dir.iterdir() if STAMPED.match(p.name))
    old = stamped[:-keep] if keep > 0 else []
    for p in old:
        p.unlink(missing_ok=True)
    return old


def make_backup(settings: Settings, clock: Clock, *, age_binary: str = "age") -> Path:
    """Build backups_dir/<UTC stamp>.tar.gz.age: the database copy, raw_dir, packs_dir and runs_dir (never
    articles_dir), encrypted to the recipient; update backups_dir/latest.tar.gz.age atomically. Raises when no
    recipient is configured (a backup is never written unencrypted).

    The unencrypted tar only ever exists inside a private (0700) temp folder in backups_dir, removed at the end
    whatever happens. Old local backups beyond LOCAL_KEEP are removed after a successful one."""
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
    _prune(backups_dir, LOCAL_KEEP)
    return final


# ------------------------------------------------------------------ the restore test

def _verify_chain(conn: sqlite3.Connection) -> tuple[bool, str | None, str]:
    """(ok, head_hash, message) from the knowledge builder's verifier over the restored store."""
    from goldpaper.data.db import SqliteStoreReader
    from goldpaper.records.chain import verify_chain
    v = verify_chain(SqliteStoreReader(conn))
    return bool(v.ok), v.head_hash, (v.message or (f"{v.checked} records checked" if v.ok else
                                                   f"chain breaks at record {v.first_bad_seq}"))


def _tables(conn: sqlite3.Connection) -> dict[str, int]:
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {n: conn.execute(f'SELECT count(*) FROM "{n}"').fetchone()[0] for n in names}


def _newest_price_at(conn: sqlite3.Connection) -> str | None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(observation)")}
    if "observed_at" not in cols:
        return None
    row = conn.execute("SELECT max(observed_at) FROM observation").fetchone()
    return row[0] if row else None


def restore_test(backup: Path, identity_file: Path, work_dir: Path, *, age_binary: str = "age") -> RestoreReport:
    """Decrypt into work_dir, PRAGMA integrity_check, re-verify the record chain (goldpaper.records.chain), count rows,
    and report the newest price time.

    Also checks every file against MANIFEST.json. The tar is extracted with Python's 'data' filter (no absolute
    paths, no '..', no links out of work_dir). Never raises for a bad backup: the report says what failed."""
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
        rows = _tables(conn)
        newest = _newest_price_at(conn)
        try:
            chain_ok, head, chain_msg = _verify_chain(conn)
        except NotImplementedError as e:
            chain_ok, head, chain_msg = False, None, f"chain verifier not built yet ({e})"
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


def _report_dict(r: RestoreReport) -> dict[str, Any]:
    return {"ok": r.ok, "integrity_ok": r.integrity_ok, "chain_ok": r.chain_ok, "manifest_ok": r.manifest_ok,
            "head_hash": r.head_hash, "newest_price_at": r.newest_price_at, "rows": r.rows, "message": r.message,
            "problems": list(r.problems)}
