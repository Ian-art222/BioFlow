"""SQLite persistence: connection handling, migrations, transactions.

All writes run in ``BEGIN IMMEDIATE`` short transactions that also bump the
project revision and record events, so state changes and their audit trail can
never drift apart (TDD 8.1).
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from typing import Any

from .. import SCHEMA_VERSION
from ..core.errors import ConflictError, StorageError
from ..core.ids import now_iso
from ..core.locking import ProjectLock

MIGRATIONS = {
    1: "0001_initial.sql",
    2: "0002_p1_features.sql",
    3: "0003_run_requests.sql",
    4: "0004_external_jobs.sql",
}


class WriteTx:
    """Handle yielded inside a write transaction."""

    def __init__(self, conn: sqlite3.Connection, revision: int) -> None:
        self.conn = conn
        self.revision = revision
        self.unchanged = False

    def event(
        self,
        *,
        action: str,
        actor: str,
        interface: str,
        target_type: str | None = None,
        target_id: str | None = None,
        reason: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> str:
        from ..storage.repositories import Repository  # local import: avoid cycle

        return Repository(self.conn).insert_event(
            revision=self.revision,
            action=action,
            actor=actor,
            interface=interface,
            target_type=target_type,
            target_id=target_id,
            reason=reason,
            payload=payload or {},
        )


class Database:
    def __init__(self, path: Path, *, lock: ProjectLock | None = None) -> None:
        self.path = path
        self.lock = lock
        self._conn: sqlite3.Connection | None = None

    # ------------------------------------------------------------------ #
    @property
    def connection(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = self._open()
        return self._conn

    def _open(self) -> sqlite3.Connection:
        if not self.path.exists():
            raise StorageError(
                "状态数据库不存在，请先执行 bioflow init",
                details={"path": str(self.path)},
            )
        try:
            conn = sqlite3.connect(
                str(self.path),
                timeout=10.0,
                isolation_level=None,  # explicit BEGIN/COMMIT
                check_same_thread=False,
            )
        except sqlite3.Error as exc:
            raise StorageError("无法打开状态数据库", details={"error": str(exc)}) from exc
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            self._configure_journal(conn)
            self._check_version(conn)
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version < SCHEMA_VERSION:
                # forward-only migration; a project created by an older BioFlow
                # is upgraded in place so read commands keep working.
                self._apply_migrations(conn)
        except BaseException:
            conn.close()  # never leak a handle when post-open checks fail
            raise
        return conn

    def _configure_journal(self, conn: sqlite3.Connection) -> None:
        mode = os.environ.get("BIOFLOW_JOURNAL_MODE", "delete").upper()
        if mode not in {"DELETE", "WAL", "TRUNCATE", "PERSIST"}:
            mode = "DELETE"
        try:
            conn.execute(f"PRAGMA journal_mode = {mode}")
        except sqlite3.Error:  # NFS / exotic FS may refuse WAL
            try:
                conn.execute("PRAGMA journal_mode = DELETE")
            except sqlite3.Error as exc:
                raise StorageError(
                    "状态数据库无法读取或不是有效的 SQLite 文件",
                    details={"path": str(self.path), "error": str(exc)},
                    recovery_hint="请从 bioflow backup 的备份恢复，不要覆盖原文件",
                ) from exc

    def _check_version(self, conn: sqlite3.Connection) -> None:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise StorageError(
                "项目状态数据库由更高版本的 BioFlow 创建，拒绝写入",
                details={"db_schema": version, "supported": SCHEMA_VERSION},
                recovery_hint="请升级 BioFlow 或使用旧版本导出后迁移",
            )

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    # ------------------------------------------------------------------ #
    @classmethod
    def create(cls, path: Path, *, project_id: str, name: str) -> Database:
        """Create a brand new state database and apply all migrations."""
        path.parent.mkdir(parents=True, exist_ok=True)
        db = cls(path)
        try:
            conn = sqlite3.connect(str(path), isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            db._conn = conn
            db._apply_migrations(conn)
            conn.execute(
                "INSERT INTO project_meta(project_id, schema_version, revision, name, created_at)"
                " VALUES (?,?,?,?,?)",
                (project_id, SCHEMA_VERSION, 1, name, now_iso()),
            )
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        except sqlite3.Error as exc:
            db.close()
            raise StorageError("初始化状态数据库失败", details={"error": str(exc)}) from exc
        return db

    def _apply_migrations(self, conn: sqlite3.Connection) -> None:
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        for version in sorted(MIGRATIONS):
            if version <= current:
                continue
            script = resources.files("bioflow.storage.migrations").joinpath(
                MIGRATIONS[version]
            ).read_text(encoding="utf-8")
            try:
                conn.executescript(script)
            except sqlite3.Error as exc:
                conn.rollback()
                raise StorageError(
                    "数据库迁移失败",
                    details={"version": version, "error": str(exc)},
                ) from exc
            conn.execute(f"PRAGMA user_version = {version}")
        if conn.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
            raise StorageError("数据库迁移不完整")
        conn.execute(
            "UPDATE project_meta SET schema_version = ?", (SCHEMA_VERSION,)
        )

    def migrate(self) -> int:
        before = self.connection.execute("PRAGMA user_version").fetchone()[0]
        self._apply_migrations(self.connection)
        after = self.connection.execute("PRAGMA user_version").fetchone()[0]
        return after - before

    # ------------------------------------------------------------------ #
    @contextmanager
    def write(self, *, bump_revision: bool = True) -> Iterator[WriteTx]:
        """Short write transaction.

        ``bump_revision=False`` is used for bookkeeping that does not change
        project state (issuing/consuming an authorisation token), so that
        confirming a plan cannot invalidate the plan it authorises.
        """
        with self._maybe_lock():
            conn = self.connection
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute("SELECT revision FROM project_meta").fetchone()
                if row is None:
                    raise StorageError("项目元数据缺失，请运行 bioflow doctor")
                revision = int(row["revision"]) + (1 if bump_revision else 0)
                tx = WriteTx(conn, revision)
                yield tx
                if bump_revision and not tx.unchanged:
                    conn.execute(
                        "UPDATE project_meta SET revision = ?, schema_version = ?",
                        (revision, SCHEMA_VERSION),
                    )
                conn.execute("COMMIT")
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:  # pragma: no cover
                    pass
                raise

    @contextmanager
    def _maybe_lock(self) -> Iterator[None]:
        if self.lock is None:
            yield
            return
        self.lock.acquire()
        try:
            yield
        finally:
            self.lock.release()

    # ------------------------------------------------------------------ #
    def revision(self) -> int:
        row = self.connection.execute("SELECT revision FROM project_meta").fetchone()
        return int(row["revision"]) if row else 0

    def meta(self) -> dict[str, Any]:
        row = self.connection.execute("SELECT * FROM project_meta").fetchone()
        if row is None:
            raise StorageError("项目元数据缺失，请运行 bioflow doctor")
        return dict(row)

    def integrity_check(self) -> list[str]:
        rows = self.connection.execute("PRAGMA integrity_check").fetchall()
        return [row[0] for row in rows if row[0] != "ok"]

    def foreign_key_violations(self) -> list[dict[str, Any]]:
        rows = self.connection.execute("PRAGMA foreign_key_check").fetchall()
        return [dict(row) for row in rows]

    def backup(self, destination: Path) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        target = sqlite3.connect(str(destination))
        try:
            self.connection.backup(target)
        except sqlite3.Error as exc:
            raise StorageError("数据库备份失败", details={"error": str(exc)}) from exc
        finally:
            target.close()
        return destination

    def require_revision(self, expected: int) -> None:
        current = self.revision()
        if expected != current:
            raise ConflictError(
                "项目状态已变化，计划已过期",
                details={"expected_revision": expected, "current_revision": current},
                recovery_hint="请重新预览并生成新的计划",
            )
