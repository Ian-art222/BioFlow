"""Runtime wiring: project discovery and the session object shared by CLI/MCP.

A :class:`Session` is the only thing services need:

* ``root``    project root (absolute, fixed for the whole process)
* ``policy``  validated policy bundle
* ``db``      SQLite connection holder
* ``repo``    read access
* ``write()`` short write transaction with revision bump + audit events

MCP fixes the root at startup and never accepts a path from a tool argument.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .core.errors import NotFoundError, UsageError
from .core.ids import current_actor
from .core.locking import ProjectLock
from .core.policy import PolicyBundle, load_policy
from .storage.database import Database, WriteTx
from .storage.repositories import Repository

CONFIG_FILE = "bioflow.yaml"
STATE_DIR = ".bioflow"
STATE_DB = "state.sqlite"


def find_project_root(start: Path) -> Path | None:
    """Walk upwards looking for an initialised project."""
    current = start.resolve()
    if current.is_file():
        current = current.parent
    for candidate in [current, *current.parents]:
        if (candidate / CONFIG_FILE).is_file() and (candidate / STATE_DIR / STATE_DB).is_file():
            return candidate
    return None


class Session:
    def __init__(
        self,
        root: Path,
        bundle: PolicyBundle,
        db: Database,
        *,
        interface: str = "cli",
        actor: str | None = None,
    ) -> None:
        self.root = root
        self.bundle = bundle
        self.db = db
        self.interface = interface
        self.actor = actor or current_actor(interface)

    # -- construction -------------------------------------------------------
    @classmethod
    def open(
        cls,
        *,
        project: str | Path | None = None,
        start: Path | None = None,
        interface: str = "cli",
        actor: str | None = None,
        read_only: bool = False,
    ) -> Session:
        root = resolve_root(project=project, start=start)
        bundle = load_policy(root)
        lock = ProjectLock(root / STATE_DIR / "lock", timeout=bundle.base.project.write_lock_timeout_s)
        db = Database(root / STATE_DIR / STATE_DB, lock=lock, read_only=read_only)
        session = cls(root, bundle, db, interface=interface, actor=actor)
        # touch the connection early so schema/project errors surface immediately
        session.db.connection  # noqa: B018
        return session

    # -- access -------------------------------------------------------------
    @property
    def repo(self) -> Repository:
        return Repository(self.db.connection)

    @property
    def revision(self) -> int:
        return self.db.revision()

    @property
    def meta(self) -> dict[str, Any]:
        return self.db.meta()

    @property
    def project_id(self) -> str:
        return str(self.meta["project_id"])

    @property
    def policy(self):
        return self.bundle.base

    def protected_paths(self, module: dict[str, Any] | None = None) -> list[str]:
        return self.bundle.protected_paths(module)

    def is_protected(self, relpath: str, module: dict[str, Any] | None = None) -> bool:
        return self.bundle.is_protected(relpath, module)

    # -- writes -------------------------------------------------------------
    @contextmanager
    def write(self, *, bump_revision: bool = True) -> Iterator[WriteTx]:
        with self.db.write(bump_revision=bump_revision) as tx:
            yield tx

    def event(
        self,
        tx: WriteTx,
        action: str,
        *,
        target_type: str | None = None,
        target_id: str | None = None,
        reason: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> str:
        return tx.event(
            action=action,
            actor=self.actor,
            interface=self.interface,
            target_type=target_type,
            target_id=target_id,
            reason=reason,
            payload=payload,
        )

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Session:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def resolve_root(*, project: str | Path | None = None, start: Path | None = None) -> Path:
    if project is not None:
        path = Path(project).expanduser()
        if not path.is_absolute():
            raise UsageError(
                "--project 必须是绝对路径",
                details={"project": str(project)},
                recovery_hint="例如 --project /data/Project/Safflower_scRNAseq",
            )
        if not path.is_dir():
            raise NotFoundError("项目目录不存在", details={"project": str(path)})
        if not (path / CONFIG_FILE).is_file() or not (path / STATE_DIR / STATE_DB).is_file():
            raise NotFoundError(
                "目标目录不是已初始化的 BioFlow 项目",
                details={"project": str(path)},
                recovery_hint="请先执行 bioflow init --project <绝对路径>",
            )
        return path.resolve()
    root = find_project_root(start or Path.cwd())
    if root is None:
        raise NotFoundError(
            "未找到 BioFlow 项目",
            details={"cwd": str(start or Path.cwd())},
            recovery_hint="在项目根目录执行 bioflow init，或使用 --project 指定绝对路径",
        )
    return root
