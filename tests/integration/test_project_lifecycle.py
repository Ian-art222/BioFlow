from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from bioflow.core.errors import ConflictError
from bioflow.runtime import Session
from bioflow.services import modules as modules_service
from bioflow.services import project as project_service


def _hash_tree(root: Path) -> dict[str, str]:
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and ".bioflow" not in path.parts:
            result[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def test_init_is_idempotent_and_preserves_files(tmp_path: Path) -> None:
    root = tmp_path / "Proj"
    root.mkdir()
    (root / "1.分析模块").mkdir()
    (root / "agent.md").write_text("原有约束", encoding="utf-8")
    (root / "Project_Progress.txt").write_text("# 进度模块速览\n\n# 模块分析记录\n", encoding="utf-8")
    before = _hash_tree(root)
    project_service.init_project(root, name="p")
    after = _hash_tree(root)
    # no pre-existing user file changed
    for relpath, digest in before.items():
        assert after[relpath] == digest
    assert set(after) - set(before) == {"bioflow.yaml"}
    assert (root / "bioflow.yaml").exists()
    assert (root / ".bioflow" / "state.sqlite").exists()

    second = project_service.init_project(root, name="p")
    assert second["already_initialized"] is True
    assert _hash_tree(root) == after


def test_init_does_not_create_top_level_modules(tmp_path: Path) -> None:
    root = tmp_path / "P2"
    root.mkdir()
    project_service.init_project(root, name="p")
    dirs = [p.name for p in root.iterdir() if p.is_dir()]
    assert dirs == [".bioflow"]


@pytest.mark.parametrize("old_version", [1, 2, 3])
def test_old_project_is_migrated_to_v4(tmp_path: Path, old_version: int) -> None:
    import sqlite3

    root = tmp_path / "P-upgrade"
    root.mkdir()
    project_service.init_project(root, name="p")
    db_path = root / ".bioflow" / "state.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute("DROP TABLE external_jobs")
    if old_version < 3:
        conn.execute("DROP TABLE run_requests")
    if old_version == 1:
        conn.executescript("DROP TABLE environment_observations; DROP TABLE context_index_meta;")
    conn.execute(f"PRAGMA user_version = {old_version}")
    conn.execute("UPDATE project_meta SET schema_version = ?", (old_version,))
    conn.commit()
    conn.close()

    session = Session.open(project=str(root))
    version = session.db.connection.execute("PRAGMA user_version").fetchone()[0]
    assert version == 4
    tables = {
        row[0]
        for row in session.db.connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    assert {"environment_observations", "context_index_meta", "run_requests", "external_jobs"} <= tables
    assert session.meta["schema_version"] == 4
    assert session.meta["name"] == "p"
    session.close()


def test_corrupt_database_is_not_overwritten(tmp_path: Path) -> None:
    from bioflow.core.errors import StorageError

    root = tmp_path / "P-broken"
    root.mkdir()
    project_service.init_project(root, name="p")
    db_path = root / ".bioflow" / "state.sqlite"
    db_path.write_bytes(b"this is not a sqlite database")
    with pytest.raises(StorageError):
        Session.open(project=str(root))
    assert db_path.read_bytes() == b"this is not a sqlite database"


def test_init_refuses_foreign_config(tmp_path: Path) -> None:
    root = tmp_path / "P3"
    root.mkdir()
    (root / "bioflow.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    with pytest.raises(ConflictError):
        project_service.init_project(root, name="p")


def test_module_register_requires_existing_dir(session: Session) -> None:
    from bioflow.core.errors import NotFoundError

    with pytest.raises(NotFoundError):
        modules_service.register_module(session, path="9.不存在")


def test_module_register_rejects_protected_and_nested(session: Session) -> None:
    from bioflow.core.errors import SafetyError, UsageError

    with pytest.raises(SafetyError):
        modules_service.register_module(session, path="Database")
    with pytest.raises(UsageError):
        modules_service.register_module(session, path="1.数据质控/1.Script")


def test_module_prepare_creates_standard_subdirs(session: Session) -> None:
    module = session.repo.module_by_relpath("1.数据质控")
    modules_service.prepare_module(session, module_id=module["id"])
    for sub in ("1.Script", "2.Figure", "3.Table", "4.Result"):
        assert (session.root / "1.数据质控" / sub).is_dir()


def test_status_reports_counts(session: Session, qc_chain: dict[str, str]) -> None:
    status = project_service.project_status(session)
    assert status["counts"]["runs"] == 5
    assert status["counts"]["valid_runs"] == 5
    assert status["counts"]["modules"] == 2
