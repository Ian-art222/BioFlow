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
