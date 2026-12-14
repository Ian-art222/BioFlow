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
    db = Database(
        project_root / ".bioflow" / "state.sqlite", lock=ProjectLock(lock_path, timeout=1)
    )
    with db.write() as tx:
        tx.event(action="test", actor="t", interface="cli")
    # a second acquisition must succeed
    with ProjectLock(lock_path, timeout=1):
        pass
    db.close()


def test_revision_is_monotonic(project_root: Path) -> None:
    lock_path = project_root / ".bioflow" / "lock"
    db = Database(
        project_root / ".bioflow" / "state.sqlite", lock=ProjectLock(lock_path, timeout=1)
    )
    first = db.revision()
    with db.write():
        pass
    assert db.revision() == first + 1
    with db.write(bump_revision=False):
        pass
    assert db.revision() == first + 1
    db.close()


def test_lock_io_error_is_not_reported_as_contention(tmp_path, monkeypatch):
    import errno
    import fcntl

    from bioflow.core.errors import SafetyError

    def unavailable(*args):
        raise OSError(errno.ENOLCK, "no lock service")

    monkeypatch.setattr(fcntl, "flock", unavailable)
    with pytest.raises(SafetyError, match="锁"):
        ProjectLock(tmp_path / "lock", timeout=0).acquire()


def test_lock_diagnostics_do_not_require_storage_flush(tmp_path, monkeypatch):
    import os

    def fail(*args):
        raise AssertionError("holder diagnostics must not block on disk flush")

    monkeypatch.setattr(os, "fsync", fail)
    path = tmp_path / "lock"
    with ProjectLock(path):
        assert ProjectLock.holder(path).startswith("pid=")


def test_lock_never_truncates_link_target(tmp_path):
    from bioflow.core.errors import SafetyError

    target = tmp_path / "other"
    target.write_text("keep")
    for kind in ("symlink", "hardlink"):
        lock = tmp_path / kind
        if kind == "symlink":
            lock.symlink_to(target)
        else:
            lock.hardlink_to(target)
        with pytest.raises(SafetyError):
            with ProjectLock(lock):
                pass
        assert target.read_text() == "keep"


def test_lock_holder_ignores_links_and_binary_data(tmp_path):
    other = tmp_path / "file"
    other.write_text("secret")
    link = tmp_path / "link"
    link.symlink_to(other)
    assert ProjectLock.holder(link) is None
    other.write_bytes(b"\xff")
    assert ProjectLock.holder(other) is None


def test_project_lock_timeout_is_opt_in_and_bounded(project_root):
    import yaml

    from bioflow.core.errors import ValidationFailure
    from bioflow.runtime import Session

    config = project_root / "bioflow.yaml"
    policy = yaml.safe_load(config.read_text())
    with Session.open(project=project_root) as s:
        assert s.db.lock.timeout == 5
    policy["project"]["write_lock_timeout_s"] = 60
    config.write_text(yaml.safe_dump(policy))
    with Session.open(project=project_root) as s:
        assert s.db.lock.timeout == 60
    for bad in [0, -1, 301, True, "invalid"]:
        policy["project"]["write_lock_timeout_s"] = bad
        config.write_text(yaml.safe_dump(policy))
        with pytest.raises(ValidationFailure):
            Session.open(project=project_root)
