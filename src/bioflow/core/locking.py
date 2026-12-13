"""Advisory project lock.

BioFlow assumes a single writer per project directory (TDD 8.1). On NFS or
parallel filesystems advisory locks may be unreliable; in that case the user is
expected to configure the state database on reliable local storage. We never
pretend the lock is a security boundary - it only prevents two BioFlow
processes from interleaving writes.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from .errors import ConflictError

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
        except OSError:
            return False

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
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        if os.name == "nt" and os.fstat(fd).st_size == 0:  # pragma: no cover
            os.write(fd, b"\0")
        deadline = time.monotonic() + self.timeout
        while True:
            if self._try_lock(fd):
                self._fd = fd
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    os.ftruncate(fd, 0)
                    os.write(fd, f"pid={os.getpid()} at={time.time():.0f}\n".encode())
                    os.fsync(fd)
                except OSError:  # pragma: no cover - logging must never block work
                    pass
                return self
            if time.monotonic() >= deadline:
                os.close(fd)
                raise ConflictError(
                    "另一个 BioFlow 进程正在写该项目",
                    details={"lock": str(self.path)},
                    recovery_hint="等待其他命令结束后重试；如确认无进程占用，可删除 .bioflow/lock",
                )
            time.sleep(0.05)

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
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return text or None
