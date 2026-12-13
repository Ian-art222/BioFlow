from __future__ import annotations

import os
from pathlib import Path

import pytest

from bioflow.core.errors import SafetyError, UsageError
from bioflow.core.paths import is_protected, normalize_relpath, resolve_project_path


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1.数据质控/1.Script/a.R", "1.数据质控/1.Script/a.R"),
        ("a\\b\\c.txt", "a/b/c.txt"),
        ("./a/b", "a/b"),
        ("a//b", "a/b"),
    ],
)
def test_normalize_relpath_ok(raw: str, expected: str) -> None:
    assert normalize_relpath(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["/abs/path", "C:\\data\\x", "../escape", "a/../../b", "", "a\x00b"],
)
def test_normalize_relpath_rejects(raw: str) -> None:
    with pytest.raises((SafetyError, UsageError)):
        normalize_relpath(raw)


def test_resolve_rejects_metadata(tmp_path: Path) -> None:
    (tmp_path / ".bioflow").mkdir()
    with pytest.raises(SafetyError):
        resolve_project_path(tmp_path, ".bioflow/state.sqlite", allow_metadata=False)


def test_resolve_missing_file(tmp_path: Path) -> None:
    from bioflow.core.errors import NotFoundError

    with pytest.raises(NotFoundError):
        resolve_project_path(tmp_path, "nope.txt", must_exist=True)


def test_symlink_escape_rejected(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("x", encoding="utf-8")
    root = tmp_path / "root"
    root.mkdir()
    link = root / "link"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):  # pragma: no cover - Windows without privilege
        pytest.skip("symlink not available")
    with pytest.raises(SafetyError):
        resolve_project_path(root, "link/secret.txt")


def test_is_protected() -> None:
    assert is_protected("Database/RawData/x.txt", ["Database"])
    assert not is_protected("1.Script/a.R", ["Database"])
    assert is_protected("Database", ["Database"])
