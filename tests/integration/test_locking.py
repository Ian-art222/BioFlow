from __future__ import annotations

from pathlib import Path

import pytest

from bioflow.core.errors import ConflictError
from bioflow.core.locking import ProjectLock
from bioflow.storage.database import Database


def test_second_writer_is_refused(project_root: Path) -> None:
    lock_path = project_root / ".bioflow" / "lock"
    db_path = project_root / ".bioflow" / "state.sqlite"
    with ProjectLock(lock_path, timeout=0.5):
        db = Database(db_path, lock=ProjectLock(lock_path, timeout=0.2))
        with pytest.raises(ConflictError):
            with db.write():
                pass
        db.close()


def test_lock_released_after_write(project_root: Path) -> None:
    lock_path = project_root / ".bioflow" / "lock"
    db = Database(project_root / ".bioflow" / "state.sqlite", lock=ProjectLock(lock_path, timeout=1))
    with db.write() as tx:
        tx.event(action="test", actor="t", interface="cli")
    # a second acquisition must succeed
    with ProjectLock(lock_path, timeout=1):
        pass
    db.close()


def test_revision_is_monotonic(project_root: Path) -> None:
    lock_path = project_root / ".bioflow" / "lock"
    db = Database(project_root / ".bioflow" / "state.sqlite", lock=ProjectLock(lock_path, timeout=1))
    first = db.revision()
    with db.write():
        pass
    assert db.revision() == first + 1
    with db.write(bump_revision=False):
        pass
    assert db.revision() == first + 1
    db.close()
