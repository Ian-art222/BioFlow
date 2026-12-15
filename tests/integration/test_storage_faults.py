"""Exercise storage boundaries solely in disposable synthetic projects."""

import errno
import json
import sqlite3

import pytest

from bioflow.core.errors import SafetyError, StorageError
from bioflow.runtime import Session


def test_lost_lock_before_commit_rolls_back(session):
    rev = session.revision
    lock = session.db.lock.path
    with pytest.raises(SafetyError, match="锁"):
        with session.write() as tx:
            tx.event(action="lost_lock", actor="fixture", interface="cli")
            lock.rename(lock.with_suffix(".old"))
            lock.touch()
    assert session.revision == rev
    assert not session.db.connection.execute(
        "select 1 from events where action='lost_lock'"
    ).fetchone()
    with session.write() as tx:
        tx.event(action="reconnected", actor="fixture", interface="cli")
    assert session.revision == rev + 1


def test_database_replaced_after_open_blocks_stale_writer(session):
    path = session.db.path
    backup = path.with_suffix(".replacement")
    session.db.backup(backup)
    original = path.with_suffix(".original")
    path.rename(original)
    backup.rename(path)
    with pytest.raises(StorageError, match="变化"):
        with session.write():
            pytest.fail("write reached stale database")
    with Session.open(project=session.root, read_only=True) as fresh:
        assert not fresh.db.integrity_check()


def test_io_error_acquiring_lock_stays_structured(session, monkeypatch):
    import os

    original = os.open

    def stale(path, *args, **kwargs):
        if path == session.db.lock.path:
            raise OSError(errno.ESTALE, "stale file handle")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", stale)
    with pytest.raises(StorageError) as exc, session.write():
        pytest.fail("must never start transaction")
    assert exc.value.details["errno"] == errno.ESTALE


def test_open_does_not_recreate_disappearing_database(project_root, monkeypatch):
    db = project_root / ".bioflow/state.sqlite"
    real_connect = sqlite3.connect

    def disconnect(*args, **kwargs):
        db.rename(db.with_suffix(".old"))
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", disconnect)
    with pytest.raises(StorageError):
        Session.open(project=project_root)
    assert not db.exists()


def test_storage_fault_acceptance(tmp_path, capsys):
    from scripts.storage_fault_acceptance import verify

    verify(tmp_path)
    report = json.loads(capsys.readouterr().out)
    assert report["simulation"] and report["integrity"] == "ok"
    assert report["lost_ack"] == "unknown" and report["duplicate_commits"] == 0
    assert report["before_commit"] == "not_committed"
    assert report["lock_replaced"] == "blocked" and report["lock_service_lost"] == "blocked"
    assert report["read_after_reconnect"] and report["stale_handle"] == "blocked"
    assert not list(tmp_path.iterdir())


def test_cli_backup_preserves_legacy_before_first_write(project_root, cli_env, tmp_path):
    from contextlib import closing

    db = project_root / ".bioflow/state.sqlite"
    with closing(sqlite3.connect(db)) as con:
        con.executescript(
            "DROP TABLE external_jobs; PRAGMA user_version=3;"
            "UPDATE project_meta SET schema_version=3;"
        )
    original = db.read_bytes()
    saved = tmp_path / "legacy.sqlite"
    assert cli_env("--json", "backup", "--to", str(saved)).exit_code == 0
    assert db.read_bytes() == original and saved.stat().st_mode & 0o077 == 0
    with closing(sqlite3.connect(saved)) as con:
        assert con.execute("pragma user_version").fetchone() == (3,)
    with Session.open(project=project_root) as migrated:
        event = migrated.repo.events()[0]
        assert event["action"] == "schema_migrated"
        assert event["revision"] == migrated.revision
        auto = db.parent / event["payload"]["backup"]
        with closing(sqlite3.connect(auto)) as con:
            assert con.execute("pragma user_version").fetchone() == (3,)
    with Session.open(project=project_root) as reopened:
        assert reopened.repo.events()[0] == event


def test_failed_ddl_rolls_back_all_versions(project_root, monkeypatch, tmp_path):
    from contextlib import closing

    from bioflow.storage.database import MIGRATIONS

    db = project_root / ".bioflow/state.sqlite"
    with closing(sqlite3.connect(db)) as con:
        con.executescript(
            "DROP TABLE run_requests; DROP TABLE external_jobs;"
            "PRAGMA user_version=2; UPDATE project_meta SET schema_version=2;"
        )
        history = con.execute("select * from events").fetchall()
    broken = tmp_path / "broken.sql"
    broken.write_text("CREATE TABLE partial(a);\nINVALID;")
    monkeypatch.setitem(MIGRATIONS, 4, str(broken))
    with pytest.raises(StorageError):
        Session.open(project=project_root)
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("pragma user_version").fetchone() == (2,)
        assert not con.execute(
            "select name from sqlite_master where name in ('partial','run_requests')"
        ).fetchall()
        assert con.execute("select * from events").fetchall() == history


def test_backup_cannot_replace_or_write_protected_data(session, tmp_path):
    from bioflow.core.errors import ConflictError
    from bioflow.services.doctor import backup_database

    saved = tmp_path / "old.sqlite"
    backup_database(session, saved)
    original = saved.read_bytes()
    with session.write() as tx:
        session.event(tx, "new_event")
    with pytest.raises(ConflictError):
        backup_database(session, saved)
    assert saved.read_bytes() == original
    link = tmp_path / "link"
    link.symlink_to(saved)
    for path in (link, session.root / "Database/backup.sqlite", session.db.path.parent / "copy"):
        with pytest.raises(SafetyError):
            backup_database(session, path)
