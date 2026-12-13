from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from bioflow.core import fingerprints, ids
from bioflow.core.errors import (
    ConflictError,
    NotFoundError,
    SafetyError,
    StorageError,
    UsageError,
    ValidationFailure,
)
from bioflow.core.graph import DependencyGraph
from bioflow.core.locking import ProjectLock
from bioflow.core.paths import ensure_dir, relative_posix, resolve_project_path
from bioflow.core.policy import deep_merge, load_policy, read_package_template, template_config_text
from bioflow.runtime import Session, find_project_root
from bioflow.storage.database import Database


def test_fingerprints_strong_and_drift(tmp_path: Path) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"hello")
    weak = fingerprints.file_fingerprint(path)
    assert weak["strength"] == "metadata"
    assert fingerprints.fingerprint_matches(weak, path)
    strong = fingerprints.file_fingerprint(path, strong=True)
    assert strong["strength"] == "sha256"
    assert strong["sha256"] == fingerprints.sha256_file(path)
    assert fingerprints.fingerprint_differs_reason(strong, path) == "unchanged"
    assert fingerprints.fingerprint_differs_reason(None, path) == "no_fingerprint"
    assert fingerprints.fingerprint_differs_reason(strong, tmp_path / "missing") == "missing"
    path.write_bytes(b"hello world!")
    assert not fingerprints.fingerprint_matches(strong, path)
    assert fingerprints.fingerprint_differs_reason(strong, path) == "size_changed"
    assert not fingerprints.fingerprint_matches({}, path)
    assert not fingerprints.fingerprint_matches(strong, tmp_path)  # directory


def test_ids_helpers(monkeypatch) -> None:
    assert ids.parse_iso("2026-01-02T03:04:05Z").year == 2026
    assert ids.parse_iso("2026-01-02T03:04:05").tzinfo is not None
    assert ids.loads(None) == {}
    assert ids.loads(None, []) == []
    assert ids.canonical_json({"b": 1, "a": "中文"}) == '{"a":"中文","b":1}'
    assert len(ids.json_digest({"x": 1})) == 64
    assert len(ids.new_id()) == 36
    monkeypatch.setenv("BIOFLOW_ACTOR", "tester")
    assert ids.current_actor() == "tester"


def test_graph_helpers() -> None:
    graph = DependencyGraph()
    assert graph.has_node("x") is False
    assert graph.would_cycle("a", "b") is False  # unknown nodes cannot form a cycle yet
    graph.add_edge("a", "b")
    graph.add_edge("b", "c")
    assert graph.has_node("a")
    assert graph.edges() == [("a", "b"), ("b", "c")]
    assert graph.topological(["c", "a", "b"]) == ["a", "b", "c"]
    assert list(graph.subgraph_for(["a", "b"]).edges) == [("a", "b")]
    assert graph.descendants("zzz") == set()
    assert graph.ancestors("zzz") == set()
    with pytest.raises(ConflictError):
        graph.add_edge("c", "a", allow_missing=True)


def test_paths_helpers(tmp_path: Path) -> None:
    assert ensure_dir(tmp_path / "x" / "y").is_dir()
    assert relative_posix(tmp_path, tmp_path / "a" / "b.txt") == "a/b.txt"
    with pytest.raises(SafetyError):
        resolve_project_path(tmp_path, "a/../b")
    with pytest.raises(UsageError):
        resolve_project_path(tmp_path, ".")


def test_lock_holder(tmp_path: Path) -> None:
    lock_path = tmp_path / "lock"
    with ProjectLock(lock_path, timeout=1):
        pass  # while held, the pid record is locked on some platforms
    assert "pid=" in (ProjectLock.holder(lock_path) or "")
    assert ProjectLock.holder(tmp_path / "none") is None
    lock = ProjectLock(lock_path, timeout=0.1)
    lock.release()  # releasing an unacquired lock is a no-op


def test_policy_helpers(project_root: Path) -> None:
    text = template_config_text("demo")
    assert "name: demo" in text
    assert "# BioFlow 项目接入指引" in read_package_template("AGENTS.md")
    assert deep_merge({"a": {"b": 1}}, {"a": {"c": 2}}) == {"a": {"b": 1, "c": 2}}

    config = project_root / "bioflow.yaml"
    config.write_text("- just a list\n", encoding="utf-8")
    with pytest.raises(ValidationFailure):
        load_policy(project_root)
    config.write_text("schema_version: [\n", encoding="utf-8")
    with pytest.raises(ValidationFailure):
        load_policy(project_root)
    config.write_text(
        "schema_version: 1\nproject:\n  profile: bad\nprofiles:\n  bad:\n    figure:\n      dpi: high\n",
        encoding="utf-8",
    )
    bundle = load_policy(project_root)
    with pytest.raises(ValidationFailure):
        bundle.for_profile("bad")


def test_project_discovery_from_cwd(project_root: Path, monkeypatch) -> None:
    nested = project_root / "1.数据质控"
    monkeypatch.chdir(nested)
    assert find_project_root(Path.cwd()) == project_root.resolve()
    assert find_project_root(nested / "some_file.txt") == project_root.resolve()
    with Session.open() as session:
        assert session.root == project_root.resolve()
    monkeypatch.chdir(project_root.parent)
    with pytest.raises(NotFoundError):
        Session.open()
    with pytest.raises(UsageError):
        Session.open(project="relative/path")
    with pytest.raises(NotFoundError):
        Session.open(project=str(project_root / "missing"))


def test_database_version_guard_and_rollback(project_root: Path) -> None:
    db_path = project_root / ".bioflow" / "state.sqlite"
    db = Database(db_path)
    assert db.migrate() == 0
    revision = db.revision()
    with pytest.raises(RuntimeError):
        with db.write():
            raise RuntimeError("boom")
    assert db.revision() == revision  # rolled back
    assert db.integrity_check() == []
    assert db.foreign_key_violations() == []
    with pytest.raises(ConflictError):
        db.require_revision(revision + 99)
    db.close()

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA user_version = 99")
    conn.commit()
    conn.close()
    newer = Database(db_path)
    with pytest.raises(StorageError):
        newer.connection
    newer.close()
    with pytest.raises(StorageError):
        Database(project_root / ".bioflow" / "absent.sqlite").connection
