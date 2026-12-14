"""Advisory project lock.

BioFlow assumes a single writer per project directory (TDD 8.1). On NFS or
parallel filesystems advisory locks may be unreliable; in that case the user is
expected to configure the state database on reliable local storage. We never
pretend the lock is a security boundary - it only prevents two BioFlow
processes from interleaving writes.
"""

from __future__ import annotations

import errno
import os
import stat
import time
from pathlib import Path

from .errors import ConflictError, SafetyError, StorageError

_LOCK_BYTES = 1


class ProjectLock:
    def __init__(self, path: Path, *, timeout: float = 5.0) -> None:
        self.path = path
        self.timeout = timeout
        self._fd: int | None = None

    # -- platform primitives ------------------------------------------------
    def _try_lock(self, fd: int) -> bool:
        if os.name == "nt":  # pragma: no cover - exercised on Windows only
            import msvcrt

            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, _LOCK_BYTES)
                return True
            except OSError:
                return False
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                return False
            raise SafetyError(
                "无法获得项目锁，请检查存储是否支持文件锁", details={"errno": exc.errno}
            ) from exc

    def _unlock(self, fd: int) -> None:
        if os.name == "nt":  # pragma: no cover
            import msvcrt

            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, _LOCK_BYTES)
            except OSError:
                pass
            return
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass

    # -- public API ---------------------------------------------------------
    def acquire(self) -> ProjectLock:
        try:
            return self._acquire()
        except OSError as exc:
            raise StorageError(
                "项目锁不可访问，请核对挂载状态", details={"errno": exc.errno}
            ) from exc

    def _acquire(self) -> ProjectLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(self.path, flags, 0o644)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise SafetyError("项目锁不能是符号链接") from exc
            raise
        try:
            meta = os.fstat(fd)
            if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
                raise SafetyError("项目锁必须是无硬链接的普通文件")
            if os.name == "nt" and meta.st_size == 0:  # pragma: no cover
                os.write(fd, b"\0")
            deadline = time.monotonic() + self.timeout
            while not self._try_lock(fd):
                if time.monotonic() >= deadline:
                    raise ConflictError(
                        "另一个 BioFlow 进程正在写该项目",
                        details={"lock": str(self.path)},
                        recovery_hint="等待其他命令结束后重试，请勿删除锁文件",
                    )
                time.sleep(0.05)
            if not os.path.samestat(meta, self.path.lstat()) or os.fstat(fd).st_nlink != 1:
                raise SafetyError("等待期间项目锁文件已变化，请重新打开项目")
            # Advisory lock lifetime follows the descriptor. PID text is diagnostic
            # only and does not require durable writes on a busy shared volume.
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                os.ftruncate(fd, 0)
                os.write(fd, f"pid={os.getpid()} at={time.time():.0f}\n".encode())
            except OSError as exc:
                if exc.errno in {errno.EIO, errno.ESTALE, errno.ETIMEDOUT}:
                    raise
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd
        return self

    def verify_identity(self) -> None:
        """Detect a removed/replaced lock path before committing local state."""
        if self._fd is None:
            raise SafetyError("当前未持有项目锁")
        try:
            meta = os.fstat(self._fd)
            current = self.path.lstat()
        except OSError as exc:
            raise StorageError(
                "无法复核项目锁，请检查挂载状态", details={"errno": exc.errno}
            ) from exc
        if meta.st_nlink != 1 or not os.path.samestat(meta, current):
            raise SafetyError("事务期间项目锁已变化，请重新打开项目")

    def release(self) -> None:
        if self._fd is not None:
            self._unlock(self._fd)
            os.close(self._fd)
            self._fd = None

    def __enter__(self) -> ProjectLock:
        return self.acquire()

    def __exit__(self, *exc: object) -> None:
        self.release()

    # -- diagnostics --------------------------------------------------------
    @staticmethod
    def holder(path: Path) -> str | None:
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            with os.fdopen(os.open(path, flags), "rb") as f:
                meta = os.fstat(f.fileno())
                if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > 256:
                    return None
                text = f.read(256).decode("utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return None
        return text or None
