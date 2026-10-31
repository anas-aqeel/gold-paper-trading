"""Encrypted backups and the restore test (goldpaper.ops.backup). Uses the real `age` program when it is installed
(the OS package; never vendored); those tests are skipped without it. No network."""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import tarfile

import pytest

from goldpaper.ops import backup
from goldpaper.ops.backup import BackupError, make_backup, restore_test, snapshot_database

AGE = shutil.which("age")
AGE_KEYGEN = shutil.which("age-keygen")
needs_age = pytest.mark.skipif(not (AGE and AGE_KEYGEN), reason="age is not installed (apt install age)")


def _make_store(path, *, rows=3):
    """A small WAL-mode SQLite file with an observation table (stand-in for the live store)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE observation (observation_id TEXT PRIMARY KEY, observed_at TEXT, value TEXT)")
    conn.execute("CREATE TABLE record (seq INTEGER PRIMARY KEY, hash TEXT)")
    for i in range(rows):
        conn.execute("INSERT INTO observation VALUES (?, ?, ?)", (f"obs_{i}", f"2026-10-27T12:5{i}:00Z", "1"))
    conn.execute("INSERT INTO record VALUES (1, 'sha256:aa')")
    conn.commit()
    return conn   # left open: the backup must work while the writer holds the store


@pytest.fixture
def age_keys(tmp_path):
    if not (AGE and AGE_KEYGEN):
        pytest.skip("age is not installed")
    identity = tmp_path / "keys" / "backup.key"
    identity.parent.mkdir()
    subprocess.run([AGE_KEYGEN, "-o", str(identity)], check=True, capture_output=True)
    recipient = subprocess.run([AGE_KEYGEN, "-y", str(identity)], check=True, capture_output=True,
                               text=True).stdout.strip()
    return identity, recipient


@pytest.fixture
def populated(settings):
    conn = _make_store(settings.db_path)
    (settings.raw_dir / "2026-10-27").mkdir(parents=True)
    (settings.raw_dir / "2026-10-27" / "fch_1.json").write_text('{"sha256": "x"}')
    (settings.packs_dir / "sha256-abc").write_text("stage 1 brief")
    (settings.runs_dir / "run_1").mkdir()
    (settings.runs_dir / "run_1" / "transcript.jsonl").write_text("{}\n")
    (settings.articles_dir / "art_1.txt").write_text("FULL ARTICLE TEXT")
    os.symlink(settings.articles_dir / "art_1.txt", settings.runs_dir / "run_1" / "article-link.txt")
    yield settings
    conn.close()


def _members(path):
    with tarfile.open(path, "r:gz") as tf:
        return sorted(m.name for m in tf.getmembers())


# ------------------------------------------------------------------ snapshot

def test_snapshot_copies_a_store_in_use(settings, tmp_path):
    conn = _make_store(settings.db_path, rows=5)
    try:
        dest = tmp_path / "copy.sqlite3"
        snapshot_database(settings.db_path, dest)
        c = sqlite3.connect(dest)
        assert c.execute("SELECT count(*) FROM observation").fetchone()[0] == 5
        c.close()
        with pytest.raises(BackupError, match="Refusing to overwrite"):
            snapshot_database(settings.db_path, dest)
    finally:
        conn.close()


def test_snapshot_missing_store(tmp_path):
    with pytest.raises(BackupError, match="no store"):
        snapshot_database(tmp_path / "none.sqlite3", tmp_path / "copy.sqlite3")


# ------------------------------------------------------------------ make_backup

def test_backup_refuses_without_a_key(populated, frozen_clock):
    with pytest.raises(BackupError, match="never written unencrypted"):
        make_backup(populated, frozen_clock)
    assert list(populated.backups_dir.iterdir()) == []


def test_backup_refuses_a_bad_key(populated, frozen_clock, monkeypatch):
    monkeypatch.setenv("GOLDPAPER_BACKUP_RECIPIENT", "AGE-SECRET-KEY-1THISISNOTAPUBLICKEY")
    with pytest.raises(BackupError, match="does not look like an age public key"):
        make_backup(populated, frozen_clock)


def test_backup_reports_a_missing_age_program(populated, frozen_clock, monkeypatch, age_keys):
    monkeypatch.setenv("GOLDPAPER_BACKUP_RECIPIENT", age_keys[1])
    with pytest.raises(BackupError, match="apt install age"):
        make_backup(populated, frozen_clock, age_binary="/nonexistent/age")
    assert [p.name for p in populated.backups_dir.iterdir()] == []   # temp folder removed, nothing plain left


@needs_age
def test_backup_is_encrypted_and_leaves_out_articles(populated, frozen_clock, monkeypatch, age_keys, tmp_path):
    identity, recipient = age_keys
    monkeypatch.setenv("GOLDPAPER_BACKUP_RECIPIENT", recipient)
    out = make_backup(populated, frozen_clock, age_binary=AGE)
    assert out == populated.backups_dir / "20261027T130000Z.tar.gz.age"
    latest = populated.backups_dir / "latest.tar.gz.age"
    assert os.path.samefile(out, latest)
    assert sorted(p.name for p in populated.backups_dir.iterdir()) == ["20261027T130000Z.tar.gz.age",
                                                                       "latest.tar.gz.age"]
    assert out.read_bytes().startswith(b"age-encryption.org/v1")      # never a plain archive
    plain = tmp_path / "plain.tar.gz"
    subprocess.run([AGE, "--decrypt", "--identity", str(identity), "--output", str(plain), str(out)], check=True)
    names = _members(plain)
    assert names == ["goldpaper-backup/MANIFEST.json", "goldpaper-backup/packs/sha256-abc",
                     "goldpaper-backup/raw/2026-10-27/fch_1.json", "goldpaper-backup/runs/run_1/transcript.jsonl",
                     "goldpaper-backup/store.sqlite3"]
    assert not any("art" in n for n in names)                          # article text never backed up (Q6)


@needs_age
def test_backup_prunes_old_local_copies(populated, frozen_clock, monkeypatch, age_keys):
    monkeypatch.setenv("GOLDPAPER_BACKUP_RECIPIENT", age_keys[1])
    for h in range(50):
        (populated.backups_dir / f"202610{25 + h // 24:02d}T{h % 24:02d}0700Z.tar.gz.age").write_bytes(b"old")
    make_backup(populated, frozen_clock, age_binary=AGE)
    stamped = sorted(p.name for p in populated.backups_dir.iterdir() if p.name[0].isdigit())
    assert len(stamped) == backup.LOCAL_KEEP and stamped[-1] == "20261027T130000Z.tar.gz.age"
    with pytest.raises(BackupError, match="already exists"):
        make_backup(populated, frozen_clock, age_binary=AGE)            # same second: never overwritten


# ------------------------------------------------------------------ restore_test

@pytest.fixture
def made(populated, frozen_clock, monkeypatch, age_keys):
    if not AGE:
        pytest.skip("age is not installed")
    monkeypatch.setenv("GOLDPAPER_BACKUP_RECIPIENT", age_keys[1])
    return make_backup(populated, frozen_clock, age_binary=AGE), age_keys[0]


@needs_age
def test_restore_test_passes(made, tmp_path, monkeypatch):
    out, identity = made
    monkeypatch.setattr(backup, "_verify_chain", lambda conn: (True, "sha256:aa", "1 records checked"))
    r = restore_test(out, identity, tmp_path / "restore", age_binary=AGE)
    assert r.ok and r.integrity_ok and r.chain_ok and r.manifest_ok, r.message
    assert r.rows == {"observation": 3, "record": 1}
    assert r.newest_price_at == "2026-10-27T12:52:00Z" and r.head_hash == "sha256:aa"
    assert r.message.startswith("Restore test passed: 4 rows in 2 tables")


@needs_age
def test_restore_test_reports_a_broken_chain(made, tmp_path, monkeypatch):
    out, identity = made
    monkeypatch.setattr(backup, "_verify_chain", lambda conn: (False, None, "chain breaks at record 1"))
    r = restore_test(out, identity, tmp_path / "restore", age_binary=AGE)
    assert not r.ok and r.integrity_ok and not r.chain_ok
    assert "record chain: chain breaks at record 1" in r.message


@needs_age
def test_restore_test_runs_the_real_chain_verifier(made, tmp_path):
    """Without the fake, the knowledge builder's verify_chain runs (or says it is not built yet). The hand-made store
    here has no real record table, so either way the chain cannot be confirmed: the report must say so, not crash."""
    out, identity = made
    r = restore_test(out, identity, tmp_path / "restore", age_binary=AGE)
    assert r.integrity_ok and not r.chain_ok and not r.ok and "record chain" in r.message


@needs_age
def test_restore_test_wrong_key(made, tmp_path):
    out, _ = made
    other = tmp_path / "other.key"
    subprocess.run([AGE_KEYGEN, "-o", str(other)], check=True, capture_output=True)
    r = restore_test(out, other, tmp_path / "restore", age_binary=AGE)
    assert not r.ok and "could not be decrypted" in r.message


@needs_age
def test_restore_test_tampered_archive(made, tmp_path, monkeypatch, age_keys):
    """A backup whose files don't match its manifest fails, even if it decrypts."""
    out, identity = made
    monkeypatch.setattr(backup, "_verify_chain", lambda conn: (True, "sha256:aa", "ok"))
    plain = tmp_path / "plain.tar.gz"
    subprocess.run([AGE, "-d", "-i", str(identity), "-o", str(plain), str(out)], check=True)
    work = tmp_path / "x"
    with tarfile.open(plain) as tf:
        tf.extractall(work, filter="data")
    (work / "goldpaper-backup" / "packs" / "sha256-abc").write_text("edited brief")
    rebuilt = tmp_path / "rebuilt.tar.gz"
    with tarfile.open(rebuilt, "w:gz") as tf:
        tf.add(work / "goldpaper-backup", arcname="goldpaper-backup")
    bad = tmp_path / "bad.tar.gz.age"
    subprocess.run([AGE, "-r", age_keys[1], "-o", str(bad), str(rebuilt)], check=True)
    r = restore_test(bad, identity, tmp_path / "restore", age_binary=AGE)
    assert not r.ok and not r.manifest_ok and "does not match the manifest" in r.message


def test_restore_test_missing_file(tmp_path):
    r = restore_test(tmp_path / "none.tar.gz.age", tmp_path / "k", tmp_path / "w")
    assert not r.ok and "does not exist" in r.message


@needs_age
def test_backup_and_restore_with_the_real_store_and_chain(settings, frozen_clock, monkeypatch, age_keys, tmp_path,
                                                          registries, calendar):
    """End to end: records appended by the data builder's writer, backed up, restored, and the record chain
    re-verified by the knowledge builder's verify_chain on the restored copy."""
    try:
        from goldpaper.data.db import connect_rw
        from goldpaper.data.writer import LocalWriter
        conn = connect_rw(settings.db_path)
    except NotImplementedError:
        pytest.skip("the data builder's store is not built yet")
    from goldpaper.types import PendingRecord, RunRef
    w = LocalWriter(conn, clock=frozen_clock, registries=registries, rules=settings.rules, calendar=calendar,
                    articles_dir=settings.articles_dir, live_store=True)
    run = RunRef(run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYE", root_run_id="run_01M5Z80K90E4M2JBPP4EF0ZKYE", mode="live")
    stored = w.append_records([PendingRecord(record_type="lesson_proposal", record_id=f"prp_01M5Z80K90E4M2JBPP4EF0ZK{i}0",
                                             body={"proposal_id": f"prp_01M5Z80K90E4M2JBPP4EF0ZK{i}0", "text": f"(Illustrative) lesson {i}",
                                                   "stored_at": None}, run=run, as_of="2026-10-27T13:00:00Z")
                               for i in range(3)])
    conn.close()
    monkeypatch.setenv("GOLDPAPER_BACKUP_RECIPIENT", age_keys[1])
    out = make_backup(settings, frozen_clock, age_binary=AGE)
    r = restore_test(out, age_keys[0], tmp_path / "restore", age_binary=AGE)
    assert r.ok and r.chain_ok and r.integrity_ok and r.manifest_ok, r.message
    assert r.head_hash == stored[-1].hash and r.rows["record"] == 3
