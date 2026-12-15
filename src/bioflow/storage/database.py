"""SQLite persistence: connection handling, migrations, transactions.

All writes run in ``BEGIN IMMEDIATE`` short transactions that also bump the
project revision and record events, so state changes and their audit trail can
never drift apart (TDD 8.1).
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from importlib import resources
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from .. import SCHEMA_VERSION
from ..core.errors import ConflictError, StorageError
from ..core.ids import new_id, now_iso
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
    def __init__(
        self, path: Path, *, lock: ProjectLock | None = None, read_only: bool = False
    ) -> None:
        self.read_only = read_only
        self.path = path
        self.lock = lock
        self._conn: sqlite3.Connection | None = None
        self._identity: tuple[int, int] | None = None

    # ------------------------------------------------------------------ #
    @property
    def connection(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = self._open()
        return self._conn

    @property
    def schema_version(self) -> int:
        return self.connection.execute("PRAGMA user_version").fetchone()[0]

    def _verify_file(self) -> None:
        try:
            info = self.path.stat()
        except OSError as exc:
            raise StorageError(
                "状态数据库不存在或暂不可用，请检查挂载状态",
                details={"path": str(self.path), "errno": exc.errno},
            ) from exc
        identity = (info.st_dev, info.st_ino)
        if self._identity is not None and self._identity != identity:
            raise StorageError("状态数据库文件已变化，请重新打开项目")
        self._identity = identity

    def _open(self) -> sqlite3.Connection:
        self._verify_file()
        try:
            # Existing workspaces must not silently create an empty DB after
            # a missing mount or rename between stat() and sqlite3_open().
            conn = sqlite3.connect(
                self.path.absolute().as_uri() + ("?mode=ro" if self.read_only else "?mode=rw"),
                uri=True,
                timeout=10.0,
                isolation_level=None,  # explicit BEGIN/COMMIT
                check_same_thread=False,
            )
        except sqlite3.Error as exc:
            raise StorageError("无法打开状态数据库", details={"error": str(exc)}) from exc
        try:
            self._verify_file()
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            self._check_version(conn)
            if not self.read_only:
                self._configure_journal(conn)
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if not self.read_only and version < SCHEMA_VERSION:
                # forward-only migration; a project created by an older BioFlow
                # is upgraded in place so read commands keep working.
                self._apply_migrations(conn)
        except sqlite3.Error as exc:
            conn.close()
            raise StorageError(
                "读取状态库配置失败，请核对存储连接", details={"error": str(exc)}
            ) from exc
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
            db._verify_file()
            db._apply_migrations(conn, initial=(project_id, name))
        except StorageError:
            db.close()
            raise
        except sqlite3.Error as exc:
            db.close()
            raise StorageError("初始化状态数据库失败", details={"error": str(exc)}) from exc
        return db

    def _apply_migrations(self, conn: sqlite3.Connection, *, initial=None) -> None:
        if self.read_only:
            raise StorageError("只读会话无法迁移")
        with self._maybe_lock():
            try:
                conn.execute("BEGIN IMMEDIATE")
                current = conn.execute("PRAGMA user_version").fetchone()[0]
                if current == SCHEMA_VERSION and initial is None:
                    conn.rollback()
                    return
                if not (1 <= current < SCHEMA_VERSION if initial is None else current == 0):
                    raise StorageError("状态库版本不符合迁移条件")
                if initial is None:
                    # Back up the last committed generation while writers are excluded.
                    saved = self.path.with_name(f"before-v{current}-{new_id()}.sqlite")
                    with closing(
                        sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro", uri=True)
                    ) as reader:
                        self._verify_file()
                        self._save_snapshot(reader, saved)
                self._run_scripts(conn, current)
                if initial is not None:
                    project_id, name = initial
                    conn.execute(
                        "INSERT INTO project_meta(project_id, schema_version, revision, name, created_at)"
                        " VALUES (?,?,?,?,?)",
                        (project_id, SCHEMA_VERSION, 1, name, now_iso()),
                    )
                    WriteTx(conn, 1).event(
                        action="schema_created", actor="bioflow", interface="storage"
                    )
                else:
                    if (
                        conn.execute(
                            "UPDATE project_meta SET schema_version=?, revision=revision+1",
                            (SCHEMA_VERSION,),
                        ).rowcount
                        != 1
                    ):
                        raise StorageError("项目元数据缺失或不唯一")
                    revision = conn.execute("SELECT revision FROM project_meta").fetchone()[0]
                    WriteTx(conn, revision).event(
                        action="schema_migrated",
                        actor="bioflow",
                        interface="storage",
                        payload={"from": current, "to": SCHEMA_VERSION, "backup": saved.name},
                    )
                self._verify_file()
                if self.lock is not None:
                    self.lock.verify_identity()
                conn.commit()
            except BaseException as exc:
                conn.rollback()
                if isinstance(exc, (sqlite3.Error, OSError)):
                    raise StorageError("数据库迁移失败", details={"error": str(exc)}) from exc
                raise

    @staticmethod
    def _run_scripts(conn: sqlite3.Connection, current: int) -> None:
        for version in range(current + 1, SCHEMA_VERSION + 1):
            if version not in MIGRATIONS:
                raise StorageError("数据库迁移不完整")
            script = (
                resources.files("bioflow.storage.migrations")
                .joinpath(MIGRATIONS[version])
                .read_text(encoding="utf-8")
            )
            # executescript implicitly commits the open transaction.
            statement = ""
            for line in script.splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    conn.execute(statement)
                    statement = ""
            if statement.strip():
                conn.execute(statement)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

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
        if self.read_only:
            raise StorageError("只读会话无法写入状态库")
        self._verify_file()
        conn = self.connection
        with self._maybe_lock():
            committing = False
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
                if self.lock is not None:
                    self.lock.verify_identity()
                self._verify_file()
                committing = True
                conn.execute("COMMIT")
            except BaseException as exc:
                try:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                except sqlite3.Error:
                    self.close()
                if isinstance(exc, sqlite3.OperationalError):
                    # A missing COMMIT acknowledgement cannot tell us whether
                    # a write reached the server. Never replay the transaction.
                    self.close()
                    raise StorageError(
                        "提交结果未知，请核对事件和修订号" if committing else "状态库事务未提交",
                        details={
                            "outcome": "unknown" if committing else "not_committed",
                            "sqlite_error": getattr(exc, "sqlite_errorname", None),
                        },
                        recovery_hint="先检查挂载并重新打开工作区，核对状态后再决定是否重试",
                    ) from exc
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
    def context_stamp(self) -> tuple | None:
        """Identify the physical SQLite generation, including non-revision index writes."""
        if self.connection.in_transaction:
            return None
        try:
            parts = []
            for suffix in ("", "-wal", "-journal"):
                try:
                    stat = Path(str(self.path) + suffix).stat()
                except FileNotFoundError:
                    if not suffix:
                        return None
                    parts.append(None)
                else:
                    parts.append(
                        (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                    )
            return tuple(parts)
        except OSError:
            return None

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
        self._verify_file()
        self._save_snapshot(self.connection, destination)
        return destination

    @staticmethod
    def _save_snapshot(source: sqlite3.Connection, destination: Path) -> None:
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            # Publish only complete private snapshots, never replace a prior backup.
            with NamedTemporaryFile(dir=destination.parent, prefix=".backup-") as partial:
                with closing(sqlite3.connect(partial.name)) as target:
                    source.backup(target)
                    if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                        raise StorageError("数据库备份完整性检查失败")
                os.link(partial.name, destination)
        except FileExistsError as exc:
            raise ConflictError("备份目标已存在，请指定新的文件名") from exc
        except (OSError, sqlite3.Error) as exc:
            raise StorageError("数据库备份失败", details={"error": str(exc)}) from exc

    def require_revision(self, expected: int) -> None:
        current = self.revision()
        if expected != current:
            raise ConflictError(
                "项目状态已变化，计划已过期",
                details={"expected_revision": expected, "current_revision": current},
                recovery_hint="请重新预览并生成新的计划",
            )
