from __future__ import annotations

from pathlib import Path

import pytest

from bioflow.core.errors import SafetyError, UsageError
from bioflow.runtime import Session
from bioflow.services import modules as modules_service


def test_list_and_resolve_modules(session: Session, qc_chain: dict) -> None:
    rows = modules_service.list_modules(session)
    by_path = {row["relpath"]: row for row in rows}
    assert by_path["1.数据质控"]["runs"] == 1
    assert by_path["2.细胞聚类"]["valid"] == 4
    (session.root / "3.富集分析").mkdir()
    modules_service.register_module(session, path="3.富集分析", name="富集")
    assert modules_service.resolve_module(session, "富集")["name"] == "富集"
    assert modules_service.resolve_module(session, by_path["1.数据质控"]["id"])["id"]
    module = modules_service.ensure_module_exists(session, by_path["1.数据质控"]["id"])
    assert module["relpath"] == "1.数据质控"


def test_register_rejects_hidden_directory_and_plain_file(session: Session) -> None:
    (session.root / ".hidden").mkdir()
    with pytest.raises(SafetyError):
        modules_service.register_module(session, path=".hidden")
    (session.root / "notes.txt").write_text("x", encoding="utf-8")
    with pytest.raises(UsageError):
        modules_service.register_module(session, path="notes.txt")


def test_register_dry_run_does_not_write(session: Session) -> None:
    (session.root / "4.新模块").mkdir()
    result = modules_service.register_module(session, path="4.新模块", name="新模块", dry_run=True)
    assert result["action"] == "would_register"
    assert result["dry_run"] is True
    assert session.repo.module_by_relpath("4.新模块") is None
    real = modules_service.register_module(session, path="4.新模块", name="新模块")
    assert real["module"]["name"] == "新模块"
    assert real["already_registered"] is False


def test_register_existing_keeps_original_name(session: Session) -> None:
    again = modules_service.register_module(session, path="1.数据质控", name="改名")
    assert again["module"]["name"] == "1.数据质控"  # never renames what the user owns


def test_prepare_rejects_symlinked_subdir(session: Session, project_root: Path) -> None:
    module = session.repo.module_by_relpath("1.数据质控")
    modules_service.prepare_module(session, module_id=module["id"])
    real = session.root / "elsewhere"
    real.mkdir()
    link = session.root / "1.数据质控" / "5.Linked"
    try:
        link.symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):  # pragma: no cover - Windows without privilege
        pytest.skip("symlink not available")
    # a configured sub-directory name that resolves outside the module is refused
    session.bundle.base.directories.result = "5.Linked"
    with pytest.raises(SafetyError):
        modules_service.prepare_module(session, module_id=module["id"])
