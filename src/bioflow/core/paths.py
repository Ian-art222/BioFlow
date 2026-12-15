"""Path safety.

Every user supplied path is validated here before any read or write:

* no absolute paths, no ``..``, no drive letters, no NUL bytes
* no symlinked path components (a user can always move data themselves)
* the resolved target must stay inside the project root
* ``.bioflow`` metadata is off limits for ordinary artifact operations
* configured protected directories (``Database`` by default) are read-only for
  management operations
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

from .errors import NotFoundError, SafetyError, UsageError

METADATA_DIR = ".bioflow"


def _normcase(value: str) -> str:
    return os.path.normcase(value)


def normalize_relpath(rel: str | os.PathLike[str]) -> str:
    """Return a POSIX relative path, or raise :class:`SafetyError`."""
    raw = str(rel)
    if not raw or not raw.strip():
        raise UsageError("路径不能为空")
    if "\x00" in raw:
        raise SafetyError("路径包含非法字符", details={"path": raw})
    candidate = raw.replace("\\", "/")
    pure = PurePosixPath(candidate)
    if pure.is_absolute() or candidate.startswith("/"):
        raise SafetyError("不接受绝对路径，请使用项目根相对路径", details={"path": raw})
    if len(pure.parts) and pure.parts[0].endswith(":"):
        raise SafetyError("不接受盘符路径，请使用项目根相对路径", details={"path": raw})
    parts = [p for p in pure.parts if p not in ("", ".")]
    if not parts:
        raise UsageError("路径不能是项目根目录本身", details={"path": raw})
    if any(p == ".." for p in parts):
        raise SafetyError("路径不得包含 '..'", details={"path": raw})
    return PurePosixPath(*parts).as_posix()


def is_inside(root: Path, target: Path) -> bool:
    root_s = _normcase(str(root.resolve()))
    target_s = _normcase(str(target.resolve()))
    if root_s == target_s:
        return True
    return target_s.startswith(root_s.rstrip(os.sep) + os.sep)


def check_no_symlink_components(root: Path, target: Path) -> None:
    """Reject symlinks anywhere between root and target (inclusive)."""
    try:
        rel = target.relative_to(root)
    except ValueError:
        raise SafetyError("路径逃逸项目根目录", details={"path": str(target)}) from None
    current = root
    for part in rel.parts:
        current = current / part
        try:
            if current.is_symlink():
                raise SafetyError(
                    "不允许通过符号链接执行管理操作",
                    details={"path": str(current)},
                    recovery_hint="请将真实文件放入项目目录，或由用户自行管理链接",
                )
        except OSError:  # pragma: no cover - broken links on exotic filesystems
            continue


def resolve_project_path(
    root: Path,
    rel: str | os.PathLike[str],
    *,
    must_exist: bool = False,
    allow_metadata: bool = False,
    follow_symlink: bool = True,
) -> Path:
    """Resolve ``rel`` inside ``root`` and enforce all path safety rules."""
    norm = normalize_relpath(rel)
    if not allow_metadata and (norm == METADATA_DIR or norm.startswith(METADATA_DIR + "/")):
        raise SafetyError(
            "不能对 .bioflow 管理元数据执行该操作",
            details={"path": norm},
        )
    target = root.joinpath(*PurePosixPath(norm).parts)
    if not follow_symlink:
        check_no_symlink_components(root, target)
    else:
        check_no_symlink_components(root, target)
    if not is_inside(root, target):
        raise SafetyError("路径逃逸项目根目录", details={"path": norm})
    if must_exist and not target.exists():
        raise NotFoundError("文件不存在", details={"path": norm})
    return target


def relative_posix(root: Path, path: Path) -> str:
    return Path(os.path.relpath(path.resolve(), root.resolve())).as_posix()


def is_protected(rel: str, protected: list[str]) -> bool:
    norm = rel.strip("/")
    for entry in protected:
        entry_norm = entry.strip("/")
        if not entry_norm:
            continue
        if norm == entry_norm or norm.startswith(entry_norm + "/"):
            return True
    return False


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def _rename_at(source: Path, target: Path, flag: int) -> None:
    """Use the Linux atomic primitive. Never fall back to a clobbering rename."""
    import ctypes

    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename is None:
        raise SafetyError("文件系统缺少原子移动支持，保留原路径")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    at_fdcwd = -100
    if rename(at_fdcwd, os.fsencode(source), at_fdcwd, os.fsencode(target), flag):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def move_no_replace(source: Path, target: Path) -> None:
    _rename_at(source, target, 1)  # RENAME_NOREPLACE


def exchange_paths(source: Path, target: Path) -> None:
    _rename_at(source, target, 2)  # RENAME_EXCHANGE
